"""共享题库业务逻辑：加题、检索、按文件编号计数、docx 导入、培训时带出关联题库。

从 api/question_bank.py 下沉的路由逻辑：HTTP 层（格式校验、读上传文件、响应构造）
留在 api，这里只做题库的读写与导入编排。

一份题库的基础信息 = 主题 + SOP号（选填）+ 关联的年度计划明细（主题从厂级培训计划 /
年度培训计划的培训内容里选时才有）。主题和 SOP号 写在每一道题上（题库是按题存的），
关联计划记在 plan_item_id：培训时（厂级一级 / 二级选题）按它带出和这份计划关联的题库。
"""

from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenException
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import (
    AnnualTrainingPlan,
    AnnualTrainingPlanItem,
    QuestionBank,
    SopTrainingRecord,
)
from app.modules.hr.schemas.question_bank import AddQuestionItems
from app.modules.hr.service.annual_training_plans import (
    list_all_annual_plan_items,
    plan_item_in_scope,
)
from app.modules.hr.service.qa_docx_importer import parse_qbank_docx

# 库里 hr.question_bank 的真实约束和 ORM 模型有出入（12-16 实测）：answer / source 是 NOT NULL，
# file_no 是 varchar(64)（模型写的是可空 / 128）。写入按库的约束来，别照模型。
# score 列已随 0649ee423da7 删除：分值在选题时赋，不属于题库。
_FILE_NO_MAX = 64


def _clean_file_no(value: Any) -> str | None:
    """编号规整：去首尾空格、按库里 file_no 的长度截断；空的存 NULL（去重按空值比对）。"""
    return str(value or "").strip()[:_FILE_NO_MAX] or None


async def find_plan_item(session: AsyncSession, plan_item_id: str | None) -> AnnualTrainingPlanItem | None:
    """按 ID 找没删除的年度计划明细（所属计划也没删）。

    没传、ID 不是 UUID、查不到都返回 None——给「顺带存题库」这类非关键路径用，别因为计划明细
    被删了就让主流程失败。
    """
    cleaned = (plan_item_id or "").strip()
    if not cleaned:
        return None
    try:
        item_id = UUID(cleaned)
    except ValueError:
        return None
    return (await session.execute(
        select(AnnualTrainingPlanItem)
        .join(AnnualTrainingPlan, AnnualTrainingPlanItem.plan_id == AnnualTrainingPlan.id)
        .where(
            AnnualTrainingPlanItem.id == item_id,
            AnnualTrainingPlanItem.is_deleted == False,  # noqa: E712
            AnnualTrainingPlan.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()


async def _linked_plan_item(
    session: AsyncSession, plan_item_id: str | None, hr_scope: HrAccessContext,
) -> AnnualTrainingPlanItem | None:
    """取题库要关联的年度计划明细（厂级培训计划 / 部门年度培训计划的培训内容）。

    没传返回 None；传了但找不到是 400（别静默存成没关联）。还得在当前用户的可见范围内——
    口径同年度计划明细列表（主题下拉只列得出看得见的，接口不能传别人的明细 ID 也收，
    否则导入接口会把那条明细的培训内容当主题回出来）。
    """
    if not (plan_item_id or "").strip():
        return None
    item = await find_plan_item(session, plan_item_id)
    if not item:
        raise HTTPException(400, "关联的培训计划不存在，请重新选择主题")
    if not await plan_item_in_scope(session, hr_scope, item.id):
        raise ForbiddenException("数据范围限制：这条培训计划不在你的可见范围内，请重新选择主题")
    return item


async def _linked_sop_record(
    session: AsyncSession, sop_record_id: str | None, hr_scope: HrAccessContext,
) -> SopTrainingRecord | None:
    """取题库要关联的 SOP 培训登记表记录（12-18 题库关联登记记录）。

    没传返回 None；传了但找不到是 400（别静默存成没关联）。还得在当前用户的数据范围内
    （按发起部门判，与编辑/删除登记同口径）：受限培训管理员不能把题绑到别的部门发起的
    登记上——发起部门为空的记录对受限用户拒绝（fail-closed），全量范围不受影响。
    """
    cleaned = (sop_record_id or "").strip()
    if not cleaned:
        return None
    try:
        record_id = UUID(cleaned)
    except ValueError:
        raise HTTPException(400, "关联的登记表记录不存在，请重新选择")
    record = (await session.execute(
        select(SopTrainingRecord).where(
            SopTrainingRecord.id == record_id,
            SopTrainingRecord.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()
    if not record:
        raise HTTPException(400, "关联的登记表记录不存在，请重新选择")
    hr_scope.ensure_can_access_department(record.initiator_department)
    return record


async def add_question_bank_items(
    session: AsyncSession, payload: AddQuestionItems, hr_scope: HrAccessContext,
) -> int:
    """手动添加题目到题库。返回插入的题数。

    关联了计划明细的，主题以它的培训内容为准（这一批题共用）；没关联的用各题自带的主题；
    关联的明细须在当前用户的可见范围内（_linked_plan_item）。挂了登记记录的，题目严格绑定
    该条登记（_linked_sop_record）。
    """
    plan_item = await _linked_plan_item(session, payload.plan_item_id, hr_scope)
    sop_record = await _linked_sop_record(session, payload.sop_record_id, hr_scope)
    linked_subject = (plan_item.content_and_textbook or "").strip()[:256] if plan_item else ""
    inserted = 0
    for q in payload.items:
        if not q.get("question"):
            continue
        await session.execute(
            text(
                "INSERT INTO hr.question_bank "
                "(id, file_no, question, answer, subject, plan_item_id, source, sop_record_id) "
                "VALUES (gen_random_uuid(), :fn, :q, :a, :subj, :pid, :src, :rid)"
            ),
            {
                "fn": _clean_file_no(q.get("file_no")),
                "q": q["question"],
                "a": str(q.get("answer") or ""),
                "subj": linked_subject or (str(q.get("subject") or "").strip()[:256] or None),
                "pid": str(plan_item.id) if plan_item else None,
                "src": payload.source,
                "rid": str(sop_record.id) if sop_record else None,
            },
        )
        inserted += 1
    await session.commit()
    return inserted


def _bank_row(row: Any) -> dict[str, Any]:
    """题库查询结果的一行 → 接口返回的题目（列顺序见各处 SELECT）。"""
    plan_department = row[8] if len(row) > 8 else None
    return {
        "id": str(row[0]),
        "file_no": row[1],
        "question": row[2],
        "answer": row[3],
        "source": row[4],
        "usage_count": row[5],
        "subject": row[6],
        "plan_item_id": row[7],
        # 归属板块：计划明细的部门（「厂级」那份=厂级计划）；file_no / sop_record_id 有值是 SOP培训
        "plan_kind": "factory" if plan_department == "厂级" else "annual" if row[7] else None,
        "sop_record_id": row[9] if len(row) > 9 else None,
    }


_SEARCH_COLUMNS = (
    "b.id, b.file_no, b.question, b.answer, b.source, b.usage_count, b.subject, b.plan_item_id, "
    "pl.department, b.sop_record_id"
)


async def qbank_search(
    session: AsyncSession,
    file_no: str | None,
    keyword: str | None,
    page: int,
    page_size: int,
    subject: str | None = None,
    plan_item_id: str | None = None,
    scope: str | None = None,
    sop_record_id: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """题库检索分页（按使用次数倒序）。返回 (题目列表, 总数)。

    file_no / keyword 是模糊匹配；subject（主题）与 plan_item_id（关联的计划明细）是精确匹配；
    scope 是归属板块（sop=SOP培训、factory=厂级计划、annual=年度计划、other=手输主题）。
    sop_record_id 是登记记录精确筛选（登记选题用）：限定在该条登记绑定的题 + 没挂任何登记、
    且满足其余条件的存量题——挂了其他登记的题不会漏进来（严格绑定口径）。file_no 只用来筛
    未绑定的存量题：绑定题的归属看记录不看编号（合并登记的题存的是拼接串、改过编号也对不上，
    按编号筛会把登记自己的绑定题筛丢）。
    """
    where = "WHERE b.is_deleted = false"
    params: dict[str, Any] = {"lim": page_size, "off": (page - 1) * page_size}
    if sop_record_id and sop_record_id.strip():
        where += " AND (b.sop_record_id = :rid OR b.sop_record_id IS NULL)"
        params["rid"] = sop_record_id.strip()
    if file_no:
        if sop_record_id and sop_record_id.strip():
            where += " AND (b.sop_record_id = :rid OR b.file_no ILIKE :fn)"
        else:
            where += " AND b.file_no ILIKE :fn"
        params["fn"] = f"%{file_no}%"
    if keyword:
        where += " AND (b.question ILIKE :kw OR b.subject ILIKE :kw)"
        params["kw"] = f"%{keyword}%"
    if subject and subject.strip():
        where += " AND b.subject = :subj"
        params["subj"] = subject.strip()
    if plan_item_id and plan_item_id.strip():
        where += " AND b.plan_item_id = :pid"
        params["pid"] = plan_item_id.strip()
    if scope == "sop":
        where += " AND ((b.file_no IS NOT NULL AND b.file_no <> '') OR b.sop_record_id IS NOT NULL)"
    elif scope == "factory":
        where += " AND b.plan_item_id IS NOT NULL AND pl.department = '厂级'"
    elif scope == "annual":
        where += " AND b.plan_item_id IS NOT NULL AND pl.department IS NOT NULL AND pl.department <> '厂级'"
    elif scope == "other":
        where += " AND (b.file_no IS NULL OR b.file_no = '') AND b.plan_item_id IS NULL AND b.sop_record_id IS NULL"
    # plan_item_id 是字符串列（历史遗留），计划明细 id 是 UUID：按文本比对
    # plan_item_id 是字符串列（历史遗留），计划明细 id 是 UUID：按文本比对；
    # 部门在计划主表上（「厂级」那份计划=厂级计划），再联一层取 department
    join = (
        "LEFT JOIN hr.annual_training_plan_items p ON p.id::text = b.plan_item_id AND p.is_deleted = false "
        "LEFT JOIN hr.annual_training_plans pl ON pl.id = p.plan_id AND pl.is_deleted = false"
    )
    r = await session.execute(
        text(f"SELECT {_SEARCH_COLUMNS} FROM hr.question_bank b {join} {where} "
             "ORDER BY b.usage_count DESC LIMIT :lim OFFSET :off"),
        params,
    )
    total = (await session.execute(
        text(f"SELECT COUNT(*) FROM hr.question_bank b {join} {where}"),
        {k: v for k, v in params.items() if k != "lim" and k != "off"},
    )).scalar() or 0
    return [_bank_row(row) for row in r], total


def linked_conditions(plan_item_id: str | None, subject: str | None) -> list[Any]:
    """和一场培训关联的题库题的匹配条件：关联到同一条计划明细，或主题与这场培训的主题一致。

    两个口径都认——关联计划是明确登记的关系（这条培训的主题后来改过也带得出）；主题一致
    管住没关联计划的存量题库，以及其它年份 / 部门计划里的同主题题库。两个都空返回空列表，
    调用方据此不查（别当成没有限制条件）。
    """
    conditions: list[Any] = []
    linked_id = (plan_item_id or "").strip()
    topic = (subject or "").strip()
    if linked_id:
        conditions.append(QuestionBank.plan_item_id == linked_id)
    if topic:
        conditions.append(QuestionBank.subject == topic)
    return conditions


async def linked_bank_rows(
    session: AsyncSession, plan_item_id: str | None, subject: str | None,
    sop_record_id: str | None = None,
) -> list[QuestionBank]:
    """和一场培训关联的题库题（没删的），按使用次数倒序；两个条件都空返回空列表。

    sop_record_id（SOP 登记选题上下文）：带上时 = 该登记绑定的题（不看计划/主题条件，登记
    自己的题库恒在）+ 没挂任何登记、命中计划/主题的兜底题——挂在其它登记上的题不进这份
    关联题库（严格绑定：同一 SOP 编号跨年重新登记，两条登记不互相串题）。没有计划/主题
    条件时只剩该登记自己绑定的题。
    """
    conditions = linked_conditions(plan_item_id, subject)
    rid = (sop_record_id or "").strip()
    if not conditions and not rid:
        return []
    stmt = select(QuestionBank).where(QuestionBank.is_deleted == False)  # noqa: E712
    if conditions and rid:
        stmt = stmt.where(or_(
            QuestionBank.sop_record_id == rid,
            and_(QuestionBank.sop_record_id.is_(None), or_(*conditions)),
        ))
    elif conditions:
        stmt = stmt.where(or_(*conditions))
    else:
        stmt = stmt.where(QuestionBank.sop_record_id == rid)
    return list((await session.execute(
        stmt.order_by(QuestionBank.usage_count.desc(), QuestionBank.id)
    )).scalars().all())


async def qbank_linked(
    session: AsyncSession, plan_item_id: str | None, subject: str | None,
    sop_record_id: str | None = None,
) -> dict[str, Any]:
    """培训时自动带出的题库：和这场培训关联的题，按题库（主题 + SOP号）分组计数。

    返回 {questions: 题目列表, banks: [{subject, file_no, question_count}], total}。
    sop_record_id 的口径见 linked_bank_rows（严格绑定：别的登记绑定的题不串进来）。
    """
    rows = await linked_bank_rows(session, plan_item_id, subject, sop_record_id)
    questions = [_bank_row((
        row.id, row.file_no, row.question, row.answer, row.source,
        row.usage_count, row.subject, row.plan_item_id,
    )) for row in rows]
    banks: dict[tuple[str | None, str | None], int] = {}
    for row in rows:
        key = (row.subject, (row.file_no or "").strip() or None)
        banks[key] = banks.get(key, 0) + 1
    return {
        "questions": questions,
        "banks": [
            {"subject": subject_, "file_no": file_no, "question_count": count}
            for (subject_, file_no), count in banks.items()
        ],
        "total": len(questions),
    }


async def qbank_counts(session: AsyncSession, file_nos: str, record_ids: str = "") -> dict[str, int]:
    """SOP 培训总表/登记表单展示「题库已有几题」用；编号无题也返回 0，不跳过。

    严格绑定口径（12-18）：绑定题一律以 sop_record_id 判归属——传了记录 ID 时按记录各数一份
    （record_counts，题上存的编号是什么都不影响），file_no 只数没挂任何登记的存量题
    （counts）。「该登记绑定的 N 题 + 这些编号下未绑定的 M 题」加起来才是这行登记可用的题数，
    合并登记存的「A；B」拼接编号、后来改过的编号都不会把绑定题数丢掉。
    """
    nos = list(dict.fromkeys(s.strip() for s in file_nos.split(",") if s.strip()))
    rids = list(dict.fromkeys(s.strip() for s in record_ids.split(",") if s.strip()))
    counts = {n: 0 for n in nos}
    if not nos and not rids:
        return counts
    conditions = ["is_deleted = false", "sop_record_id IS NULL"]
    params: dict[str, Any] = {}
    if nos:
        conditions.append("file_no = ANY(:nos)")
        params["nos"] = nos
    if nos and not rids:
        rows = (await session.execute(
            text(
                f"SELECT file_no, COUNT(*) FROM hr.question_bank WHERE {' AND '.join(conditions)} GROUP BY file_no"
            ),
            params,
        )).all()
        for file_no, cnt in rows:
            if file_no in counts:
                counts[file_no] = int(cnt)
        return counts
    if rids:
        params["rids"] = rids
        # 未绑定题按编号数
        unbound = (await session.execute(
            text(
                f"SELECT file_no, COUNT(*) FROM hr.question_bank WHERE {' AND '.join(conditions)} GROUP BY file_no"
            ),
            params,
        )).all() if nos else []
        for file_no, cnt in unbound:
            if file_no in counts:
                counts[file_no] = int(cnt)
        # 绑定题按记录数（归属不看编号）
        by_record = (await session.execute(
            text(
                "SELECT sop_record_id, COUNT(*) FROM hr.question_bank "
                "WHERE is_deleted = false AND sop_record_id = ANY(:rids) GROUP BY sop_record_id"
            ),
            params,
        )).all()
        for record_id, cnt in by_record:
            counts[str(record_id)] = counts.get(str(record_id), 0) + int(cnt)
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


def parse_bank_docx(content: bytes, filename: str) -> dict[str, Any]:
    """解析上传的题库文档，不入库：给上传者完善基础信息前看的预览。

    subject 是文档里认出的主题（培训记录表的「培训内容」/ 段落式题库的首段），用来给主题下拉
    预选；file_no 是全部题共用的文件编号——没有、或各题编号不一致（一张培训记录表里多个
    SOP）时为 None，SOP号由上传者自己填。
    """
    try:
        subject, questions = parse_qbank_docx(content, filename)
    except Exception as e:
        raise HTTPException(400, f"解析文档失败: {e}")

    if not questions:
        raise HTTPException(400, "未从文档中提取到问答题目，请确认文件为培训记录表或问答题库格式")

    file_nos = {str(q.get("file_no") or "").strip() for q in questions}
    file_nos.discard("")
    return {
        "subject": subject,
        "file_no": file_nos.pop() if len(file_nos) == 1 else None,
        "questions": questions,
        "total": len(questions),
    }


async def qbank_import_docx(
    session: AsyncSession,
    content: bytes,
    filename: str,
    *,
    subject: str = "",
    file_no: str | None = None,
    plan_item_id: str | None = None,
    sop_record_id: str | None = None,
    hr_scope: HrAccessContext,
) -> dict[str, Any]:
    """上传 .docx 题库文档入库：基础信息由上传者完善后才调这里，整份题库共用。

    主题必填；关联了计划明细的主题以它的培训内容为准，明细须在当前用户的可见范围内
    （hr_scope 必传，口径见 _linked_plan_item）。SOP号（选填）填了写进每一道题，
    没填保留文档里各题自带的文件编号。挂了登记记录的整份题库严格绑定该条登记（12-18）。
    同一编号 + 同题干（没编号按空值比）+ 同一登记记录（没挂按空值比）已存在的不重复入库。
    """
    preview = parse_bank_docx(content, filename)
    plan_item = await _linked_plan_item(session, plan_item_id, hr_scope)
    sop_record = await _linked_sop_record(session, sop_record_id, hr_scope)
    bank_subject = ((plan_item.content_and_textbook if plan_item else None) or subject or "").strip()[:256]
    if not bank_subject:
        raise HTTPException(400, "请完善题库主题")
    # SOP号按库里 file_no 的列宽截断（_clean_file_no，手工添加同一口径）：预检带的 / 接口传的
    # 超长编号不截会撞 varchar 长度、500
    bank_file_no = _clean_file_no(file_no)
    linked_id = str(plan_item.id) if plan_item else None
    record_id = str(sop_record.id) if sop_record else None

    imported = 0
    for q in preview["questions"]:
        # 检查去重：同 file_no + question + 登记记录（file_no / 记录为空时用 IS NOT DISTINCT FROM 匹配 NULL）
        row_file_no = bank_file_no or _clean_file_no(q.get("file_no"))
        existing = (await session.execute(
            text(
                "SELECT 1 FROM hr.question_bank "
                "WHERE file_no IS NOT DISTINCT FROM :fn AND question = :q "
                "AND sop_record_id IS NOT DISTINCT FROM :rid AND is_deleted = false"
            ),
            {"fn": row_file_no, "q": q["question"], "rid": record_id},
        )).first()
        if existing:
            continue
        await session.execute(
            text(
                "INSERT INTO hr.question_bank "
                "(id, file_no, question, answer, subject, plan_item_id, source, sop_record_id) "
                "VALUES (gen_random_uuid(), :fn, :q, :a, :subj, :pid, :src, :rid)"
            ),
            {
                "fn": row_file_no,
                "q": q["question"],
                "a": q["answer"] or "",
                "subj": bank_subject,
                "pid": linked_id,
                "src": "docx_import",
                "rid": record_id,
            },
        )
        imported += 1

    await session.flush()
    total = preview["total"]
    return {
        "subject": bank_subject,
        "file_no": bank_file_no,
        "plan_item_id": linked_id,
        "sop_record_id": record_id,
        "total": total,
        "imported": imported,
        "skipped": total - imported,
    }


async def qbank_plan_topics(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    year: int | None = None,
    keyword: str | None = None,
) -> list[dict[str, Any]]:
    """题库主题的可选项：年度培训计划的培训内容——「厂级」那份就是厂级培训计划，其余是年度培训计划。

    可见范围与年度计划页同口径（厂级 / 自己上传 / 授权部门的存量计划）；受限又没有授权部门的
    返回空列表而不是报错：计划里没有的主题还能手输。
    """
    if not hr_scope.is_unrestricted and not hr_scope.scoped_departments:
        return []
    rows = await list_all_annual_plan_items(session, hr_scope, year, None, keyword)
    topics: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        item_id = str(row.get("id") or "")
        content = str(row.get("content_and_textbook") or "").strip()
        if not item_id or not content or item_id in seen:
            continue
        seen.add(item_id)
        department = str(row.get("department") or "")
        topics.append({
            "id": item_id,
            "subject": content,
            "year": row.get("year"),
            "month": row.get("month"),
            "department": department,
            "plan_kind": "factory" if department == "厂级" else "annual",
        })
    return topics
