"""共享题库路由：加题、检索、按文件编号计数、docx 导入。"""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response

router = APIRouter()


class AddQuestionItems(BaseModel):
    items: list[dict[str, Any]]
    source: str = "手工录入"


@router.post("/question-bank", summary="添加题目")
async def add_question_bank_items(
    payload: AddQuestionItems,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """手动添加题目到题库。"""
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
    return success_response(data={"inserted": inserted}, message=f"已添加 {inserted} 题")


@router.get("/question-bank", summary="题库检索")
async def qbank_search(file_no: str | None = Query(None), keyword: str | None = Query(None), page: int = Query(1, ge=1), page_size: int = Query(200, ge=1, le=500), session: AsyncSession = Depends(get_db)) -> JSONResponse:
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
    return success_response(
        data=[{"id":str(row[0]),"file_no":row[1],"question":row[2],"answer":row[3],"score":row[4],"source":row[5],"usage_count":row[6]} for row in r],
        meta={"total": total, "page": page, "page_size": page_size},
    )


@router.get("/question-bank/counts", summary="按文件编号批量统计题库题数")
async def qbank_counts(
    file_nos: str = Query("", description="逗号分隔的文件编号（精确匹配，同材料打包口径）"),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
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
    return success_response(data={"counts": counts})


@router.delete("/question-bank/{item_id}", summary="删除题目")
async def delete_question_bank_item(
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    from app.modules.hr.models import QuestionBank
    q = (await session.execute(
        select(QuestionBank).where(QuestionBank.id == item_id, QuestionBank.is_deleted == False)  # noqa: E712
    )).scalar_one_or_none()
    if not q:
        raise HTTPException(404, "题目不存在")
    q.is_deleted = True
    await session.flush()
    return success_response(message="已删除")


@router.post("/question-bank/import-docx", summary="从培训记录/问答题库 docx 导入题库")
async def qbank_import_docx(
    file: UploadFile,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """上传 .docx（培训记录表或段落式问答题库），自动提取问答题目并导入题库。"""
    if not file.filename or not file.filename.endswith(".docx"):
        raise HTTPException(400, "仅支持 .docx 格式")
    try:
        content = await file.read()
    except Exception:
        raise HTTPException(400, "读取文件失败")

    from app.modules.hr.service.qa_docx_importer import parse_qbank_docx

    try:
        subject, questions = parse_qbank_docx(content, file.filename or "")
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
    return success_response(
        data={"subject": subject, "total": len(questions), "imported": imported, "skipped": len(questions) - imported},
        message=f"导入完成：新增 {imported} 题，跳过 {len(questions) - imported} 题（重复）",
        status_code=201,
    )
