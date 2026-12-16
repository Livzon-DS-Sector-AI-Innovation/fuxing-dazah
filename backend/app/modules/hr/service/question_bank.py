"""共享题库业务逻辑：加题、检索、按文件编号计数、docx 导入。

从 api/question_bank.py 下沉的路由逻辑：HTTP 层（格式校验、读上传文件、响应构造）
留在 api，这里只做题库的读写与导入编排。
"""

from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import QuestionBank
from app.modules.hr.schemas.question_bank import AddQuestionItems
from app.modules.hr.service.qa_docx_importer import parse_qbank_docx


async def add_question_bank_items(session: AsyncSession, payload: AddQuestionItems) -> int:
    """手动添加题目到题库。返回插入的题数。"""
    inserted = 0
    for q in payload.items:
        if not q.get("question"):
            continue
        await session.execute(
            text("INSERT INTO hr.question_bank (id, file_no, question, answer, score, source) VALUES (gen_random_uuid(), :fn, :q, :a, :s, :src)"),
            {"fn": q.get("file_no"), "q": q["question"], "a": q.get("answer"), "s": q.get("score", 10), "src": payload.source},
        )
        inserted += 1
    await session.commit()
    return inserted


async def qbank_search(
    session: AsyncSession,
    file_no: str | None,
    keyword: str | None,
    page: int,
    page_size: int,
) -> tuple[list[dict[str, Any]], int]:
    """题库检索分页（按使用次数倒序）。返回 (题目列表, 总数)。"""
    where = "WHERE is_deleted = false"
    params: dict[str, Any] = {"lim": page_size, "off": (page - 1) * page_size}
    if file_no:
        where += " AND file_no ILIKE :fn"
        params["fn"] = f"%{file_no}%"
    if keyword:
        where += " AND (question ILIKE :kw OR subject ILIKE :kw)"
        params["kw"] = f"%{keyword}%"
    r = await session.execute(text(f"SELECT id, file_no, question, answer, score, source, usage_count FROM hr.question_bank {where} ORDER BY usage_count DESC LIMIT :lim OFFSET :off"), params)
    total = (await session.execute(
        text(f"SELECT COUNT(*) FROM hr.question_bank {where}"),
        {k: v for k, v in params.items() if k != "lim" and k != "off"},
    )).scalar() or 0
    return (
        [{"id":str(row[0]),"file_no":row[1],"question":row[2],"answer":row[3],"score":row[4],"source":row[5],"usage_count":row[6]} for row in r],
        total,
    )


async def qbank_counts(session: AsyncSession, file_nos: str) -> dict[str, int]:
    """SOP 培训总表/登记表单展示「题库已有几题」用；编号无题也返回 0，不跳过。"""
    nos = list(dict.fromkeys(s.strip() for s in file_nos.split(",") if s.strip()))
    counts = {n: 0 for n in nos}
    if nos:
        rows = (await session.execute(
            text(
                "SELECT file_no, COUNT(*) FROM hr.question_bank "
                "WHERE is_deleted = false AND file_no = ANY(:nos) GROUP BY file_no"
            ),
            {"nos": nos},
        )).all()
        for file_no, cnt in rows:
            if file_no in counts:
                counts[file_no] = int(cnt)
    return counts


async def delete_question_bank_item(session: AsyncSession, item_id: UUID) -> None:
    """软删除题目。"""
    q = (await session.execute(
        select(QuestionBank).where(QuestionBank.id == item_id, QuestionBank.is_deleted == False)  # noqa: E712
    )).scalar_one_or_none()
    if not q:
        raise HTTPException(404, "题目不存在")
    q.is_deleted = True
    await session.flush()


async def qbank_import_docx(
    session: AsyncSession,
    content: bytes,
    filename: str,
) -> tuple[str, list[dict[str, Any]], int]:
    """上传 .docx（培训记录表或段落式问答题库），自动提取问答题目并导入题库。

    返回 (主题, 提取到的题目列表, 新增题数)，data 与 message 由 api 用同样的表达式拼。
    """
    try:
        subject, questions = parse_qbank_docx(content, filename)
    except Exception as e:
        raise HTTPException(400, f"解析文档失败: {e}")

    if not questions:
        raise HTTPException(400, "未从文档中提取到问答题目，请确认文件为培训记录表或问答题库格式")

    imported = 0
    for q in questions:
        # 检查去重：同 file_no + question（file_no 为空时用 IS NOT DISTINCT FROM 匹配 NULL）
        existing = (await session.execute(
            text("SELECT 1 FROM hr.question_bank WHERE file_no IS NOT DISTINCT FROM :fn AND question = :q AND is_deleted = false"),
            {"fn": q["file_no"], "q": q["question"]},
        )).first()
        if existing:
            continue
        await session.execute(
            text("INSERT INTO hr.question_bank (id, file_no, question, answer, score, subject, source) VALUES (gen_random_uuid(), :fn, :q, :a, :s, :subj, :src)"),
            {"fn": q["file_no"], "q": q["question"], "a": q["answer"], "s": q["score"], "subj": q.get("subject"), "src": "docx_import"},
        )
        imported += 1

    await session.flush()
    return subject, questions, imported
