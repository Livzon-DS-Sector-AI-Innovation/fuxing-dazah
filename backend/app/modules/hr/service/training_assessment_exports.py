"""考核材料导出的业务逻辑：问答实操记录表、成绩单、效果评估表的生成与落库。

路由契约（HTTP 层与文件流响应）见 ``app.modules.hr.api.training_assessment_exports``；
本模块负责数据范围校验、导出前的成绩落库 / 培训台账同步，以及按模板生成文档字节流。
"""

from datetime import date
from io import BytesIO
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import QaScoreBlock
from app.modules.hr.schemas.training_assessment_exports import QaRecordExportRequest
from app.modules.hr.service.assessment_questions import format_score
from app.modules.hr.service.qa_assessments import _ensure_qa_assessment_access
from app.modules.hr.service.qa_auto_scores import (
    ensure_stored_score_rows,
    score_block_key,
)
from app.modules.hr.service.training_attendees import (
    FACTORY_LEVEL_DEPARTMENT,
    LeaveCounts,
    attendee_sql,
    name_lookup_scope,
    query_leave_counts,
)
from app.modules.hr.service.training_template_store import render_training_document


async def _load_score_block(session: AsyncSession, key: str) -> dict[str, Any] | None:
    """按内容指纹取已定稿的成绩块（没有或已软删返回 None）。"""
    stored = (await session.execute(
        select(QaScoreBlock.score_rows).where(
            QaScoreBlock.block_key == key,
            QaScoreBlock.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()
    return stored if isinstance(stored, dict) else None


async def _save_score_block(
    session: AsyncSession,
    key: str,
    block: dict[str, Any],
    *,
    training_content: str,
    training_department: str,
    operator_id: UUID | None,
) -> dict[str, Any]:
    """存新定稿的成绩块并提交，返回最终沿用的块。

    同一指纹并发导出会撞部分唯一索引：撞上的一方沿用先存的那份（先入为准）。
    add 必须在保存点里面——begin_nested 进入时会先把挂起的对象 flush 出去，
    在保存点外 flush 撞了唯一索引，整笔事务就废了。
    """
    try:
        async with session.begin_nested():
            session.add(QaScoreBlock(
                block_key=key, score_rows=block,
                training_content=(training_content or "")[:256] or None,
                training_department=(training_department or "")[:128] or None,
                created_by=operator_id,
            ))
            await session.flush()
    except IntegrityError:
        await session.commit()
        return await _load_score_block(session, key) or block
    await session.commit()
    return block


async def export_training_qa_record_with_scores(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    body: QaRecordExportRequest,
) -> BytesIO:
    """导出含学员错题记录和评分的完整问答实操记录表。"""
    import json as _json

    _ensure_qa_assessment_access(hr_scope, body.training_department or None)

    from app.modules.hr.service.qa_record_generator import generate_qa_record

    questions = _json.loads(body.questions_json) if body.questions_json else []
    trainee_names = _json.loads(body.trainee_names_json) if body.trainee_names_json else []
    scores_raw = _json.loads(body.scores_json) if body.scores_json else []
    training_date_val = date.fromisoformat(body.training_date) if body.training_date else None

    # 构建带错题描述的 score entries
    score_entries = []
    for s in scores_raw:
        wrong_indices = s.get("wrong_questions", []) or []
        total_q = len(questions)
        if wrong_indices and total_q:
            # wrong_questions 约定为 1 基序号（与保存路径一致）
            wrong_nums = "、".join(str(i) for i in wrong_indices if isinstance(i, int) and 1 <= i <= total_q)
            result_text = f"第{wrong_nums}题错误，其他题目正确"
        else:
            result_text = "全对，所有题目回答正确"
        score_entries.append({
            "name": s.get("name", ""),
            "employee_number": "",
            "total_score": str(s.get("total_score", "")),
            "assessed_date": str(training_date_val) if training_date_val else "",
            "result_text": result_text,
        })

    # 尝试保存考核记录到数据库（失败不影响导出；同场次幂等，不重复插入）
    try:
        import uuid as _uuid
        # 同科目+部门+日期按最新场次复用（历史重复场次取最近一条，避免错题对不上题集）
        existing_row = (await session.execute(
            text(
                "SELECT id, excellent_line, pass_line FROM hr.qa_assessments "
                "WHERE subject = :s AND department = :d AND training_date = :date AND is_deleted = false "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"s": body.training_content or "问答考核", "d": body.training_department, "date": training_date_val},
        )).fetchone()
        if existing_row:
            assessment_id = existing_row[0]
            el = existing_row[1] or 90
            pl = existing_row[2] or 80
            # 复用已有场次时同样把本次成绩写入（幂等：按姓名 upsert，不静默丢成绩）
            for s in scores_raw:
                name = s.get("name", "")
                if not name:
                    continue
                score = s.get("total_score", 0)
                wrong = _json.dumps(s.get("wrong_questions", []) or [])
                grade = "优秀" if score >= el else ("合格" if score >= pl else "不合格")
                prev = (await session.execute(
                    text("SELECT id FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND employee_name = :nm AND is_deleted = false"),
                    {"aid": str(assessment_id), "nm": name},
                )).fetchone()
                if prev:
                    await session.execute(
                        text("UPDATE hr.qa_assessment_scores SET wrong_questions = :wrong, total_score = :score, assessed_date = :date, grade = :g WHERE id = :id"),
                        {"wrong": wrong, "score": score, "date": training_date_val, "g": grade, "id": prev[0]},
                    )
                else:
                    await session.execute(
                        text("INSERT INTO hr.qa_assessment_scores (id, assessment_id, employee_name, wrong_questions, total_score, assessed_date) VALUES (gen_random_uuid(), :aid, :name, :wrong, :score, :date)"),
                        {"aid": assessment_id, "name": name, "wrong": _json.dumps(s.get("wrong_questions", [])), "score": s.get("total_score", 0), "date": training_date_val},
                    )
        else:
            assessment_id = _uuid.uuid4()
            await session.execute(
                text("INSERT INTO hr.qa_assessments (id, subject, department, training_date, training_method, trainer, questions, trainee_names, trainee_target) VALUES (:id, :subject, :dept, :date, :method, :trainer, :questions, :trainees, :target)"),
                {"id": assessment_id, "subject": body.training_content or "问答考核", "dept": body.training_department, "date": training_date_val, "method": body.training_method, "trainer": body.trainer_name, "questions": _json.dumps(questions), "trainees": _json.dumps(trainee_names), "target": body.trainee_target.strip() or None},
            )
            for s in scores_raw:
                name = s.get("name", "")
                if not name:
                    continue
                score = s.get("total_score", 0)
                grade = "优秀" if score >= 90 else ("合格" if score >= 80 else "不合格")
                await session.execute(
                    text("INSERT INTO hr.qa_assessment_scores (id, assessment_id, employee_name, wrong_questions, total_score, grade, assessed_date) VALUES (gen_random_uuid(), :aid, :name, :wrong, :score, :g, :date)"),
                    {"aid": assessment_id, "name": name, "wrong": _json.dumps(s.get("wrong_questions", [])), "score": score, "g": grade, "date": training_date_val},
                )
        await session.commit()
    except Exception:
        import logging
        logging.getLogger(__name__).warning(
            "问答记录落库失败，已回滚（文档仍返回）", exc_info=True,
        )
        await session.rollback()

    buffer = generate_qa_record(
        training_content=body.training_content,
        training_date=training_date_val,
        training_method=body.training_method,
        training_department=body.training_department,
        questions=questions,
        trainee_names=trainee_names,
        scores=score_entries,
        trainer_name=body.trainer_name,
        trainee_target=body.trainee_target or None,
    )
    return buffer


async def export_score_report(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    body: QaRecordExportRequest,
) -> BytesIO:
    """导出考核成绩单，同时自动录入培训台账。"""
    import json as _json

    # 自动写台账属于跨部门写操作，按部门授权校验
    _ensure_qa_assessment_access(hr_scope, body.training_department or None)

    from app.modules.hr.service.score_report_generator import generate_score_report

    scores_raw = _json.loads(body.scores_json) if body.scores_json else []
    training_date_val = date.fromisoformat(body.training_date) if body.training_date else None
    scores = [{"name": s.get("name", ""), "department": body.training_department, "total_score": s.get("total_score", 0)} for s in scores_raw]

    # 自动将成绩写入培训台账（批量预载；日期为空时跳过落库，保证文档仍可导出）
    if training_date_val is not None:
        missing_names = sorted({
            s.get("name", "") for s in scores_raw
            if s.get("name") and not s.get("employee_number")
        })
        name_to_no: dict[str, str] = {}
        if missing_names:
            dept_sql, dept_params = name_lookup_scope(hr_scope, body.training_department or None)
            roster_rows = (await session.execute(
                text("SELECT name, employee_number FROM hr.training_roster_profiles "
                     "WHERE name = ANY(:names) AND is_deleted = false "
                     + dept_sql +
                     "ORDER BY CASE WHEN status = '在职' THEN 0 ELSE 1 END, employee_number"),
                {"names": missing_names, **dept_params},
            )).fetchall()
            grouped: dict[str, list[str]] = {}
            for nm, no in roster_rows:
                if no:
                    grouped.setdefault(nm, []).append(no)
            name_to_no = {nm: nos[0] for nm, nos in grouped.items() if len(nos) == 1}

        resolved: dict[str, str] = {}
        for s in scores_raw:
            name = s.get("name", "")
            if not name:
                continue
            emp_no = str(s.get("employee_number") or "").strip() or name_to_no.get(name, "")
            if emp_no:
                resolved[emp_no] = str(s.get("total_score", 0))

        if resolved:
            ledger_rows = (await session.execute(
                text("SELECT id, employee_number FROM hr.training_ledgers "
                     "WHERE employee_number = ANY(:nos) AND training_subject = :subj "
                     "AND training_date = :date AND is_deleted = false"),
                {"nos": list(resolved), "subj": body.training_content, "date": training_date_val},
            )).fetchall()
            existing_ledger = {r[1]: r[0] for r in ledger_rows}
            ledger_updates, ledger_inserts = [], []
            for emp_no, score in resolved.items():
                if emp_no in existing_ledger:
                    ledger_updates.append({"r": score, "id": existing_ledger[emp_no]})
                else:
                    ledger_inserts.append({
                        "en": emp_no, "subj": body.training_content,
                        "date": training_date_val, "r": score,
                    })
            if ledger_updates:
                await session.execute(
                    text("UPDATE hr.training_ledgers SET assessment_result = :r, "
                         "updated_at = now() WHERE id = :id"),
                    ledger_updates,
                )
            if ledger_inserts:
                await session.execute(
                    text("INSERT INTO hr.training_ledgers (id, employee_number, training_subject, "
                         "training_date, assessment_result, source_type) "
                         "VALUES (gen_random_uuid(), :en, :subj, :date, :r, 'manual')"),
                    ledger_inserts,
                )
    await session.commit()

    buffer = await render_training_document(
        session, "score_report",
        lambda tb: generate_score_report(
            training_content=body.training_content, training_date=body.training_date,
            department=body.training_department, scores=scores, template_bytes=tb,
        ),
    )
    return buffer


async def export_training_qa_record(
    session: AsyncSession,
    training_content: str,
    training_purpose: str,
    training_date: str,
    training_method: str,
    training_department: str,
    questions_json: str,
    trainee_names_json: str,
    trainee_target: str,
    operator_id: UUID | None = None,
) -> BytesIO:
    """从培训通知页直接导出问答实操记录表（有题目时得分情况随机生成并定稿，见 qa_auto_scores）。

    定稿与厂级同口径（12-15 用户）：通知页直接导出没有可挂的记录，成绩块按
    「题目 + 名单 + 培训日期」的内容指纹存取——同一场培训重导拿到同一份分数。
    """
    import json as _json

    from app.modules.hr.service.qa_record_generator import generate_qa_record

    questions = _json.loads(questions_json) if questions_json else []
    trainee_names = _json.loads(trainee_names_json) if trainee_names_json else []
    training_date_val = date.fromisoformat(training_date) if training_date else None

    key = score_block_key(questions, trainee_names, training_date_val)
    stored = await _load_score_block(session, key)
    score_rows = ensure_stored_score_rows(stored, questions, trainee_names, training_date_val)
    if score_rows is not None and stored is None:
        score_rows = await _save_score_block(
            session, key, score_rows,
            training_content=training_content, training_department=training_department,
            operator_id=operator_id,
        )

    buffer = await render_training_document(
        session, "qa_record",
        lambda tb: generate_qa_record(
            training_content=training_content,
            training_purpose=training_purpose,
            training_date=training_date_val,
            training_method=training_method,
            training_department=training_department,
            questions=questions,
            trainee_names=trainee_names,
            scores=(score_rows or {}).get("rows") or None,
            auto_fill_scores=not score_rows,
            trainee_target=trainee_target or None,
            template_bytes=tb,
        ),
    )
    return buffer


async def export_qa_record(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    assessment_id: UUID,
) -> BytesIO:
    """导出问答实操记录表 docx。"""
    import json as _json

    from app.modules.hr.service.qa_record_generator import generate_qa_record

    row = (await session.execute(
        text("SELECT subject, department, training_date, training_method, trainer, questions, trainee_names, trainee_target FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not row:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, row[1])

    scores = (await session.execute(
        text("SELECT employee_name, employee_number, wrong_questions, total_score, assessed_date FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND is_deleted = false"),
        {"aid": assessment_id},
    )).fetchall()

    questions = row[5] if isinstance(row[5], list) else (_json.loads(row[5]) if row[5] else [])
    trainee_names = row[6] if isinstance(row[6], list) else (_json.loads(row[6]) if row[6] else [])
    # 建场次时存过的培训对象全文（厂级一级培训）照那句写；没存过的按部门口径
    trainee_target = (row[7] or "").strip() or None

    score_entries = []
    for s in scores:
        wrong = s[2] if isinstance(s[2], list) else (_json.loads(s[2]) if s[2] else [])
        wrong_set = set(wrong)
        total_q = len(questions)
        # wrong_questions 存储为 1 基序号，渲染需用 1 基比较（原 0 基比较整体错位一位）
        wrong_nums = "、".join(str(i) for i in range(1, total_q + 1) if i in wrong_set) if total_q else ""
        result_text = f"第{wrong_nums}题错误，其他题目正确" if wrong_nums else "全对，所有题目回答正确"
        score_entries.append({
            "name": s[0],
            "employee_number": s[1] or "",
            "total_score": format_score(s[3]),
            "assessed_date": str(s[4]) if s[4] else "",
            "result_text": result_text,
        })

    try:
        buffer = await render_training_document(
            session, "qa_record",
            lambda tb: generate_qa_record(
                training_content=row[0] or "",
                training_department=row[1] or "",
                training_date=row[2],
                training_method=row[3] or "",
                trainer_name=row[4] or "",
                questions=questions,
                trainee_names=trainee_names,
                scores=score_entries,
                trainee_target=trainee_target,
                template_bytes=tb,
            ),
        )
    except Exception as e:
        raise HTTPException(400, f"生成记录表失败: {e}")
    return buffer


async def export_qa_evaluation(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    assessment_id: UUID,
) -> BytesIO:
    """导出培训效果评估表 docx。自动从成绩数据汇总统计。"""
    from app.modules.hr.service.evaluation_document_generator import (
        TrainingEvaluationInput,
        generate_training_evaluation,
    )

    row = (await session.execute(
        text("SELECT subject, department, training_date, training_method, trainer, assessment_method, excellent_line, pass_line, trainee_target FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not row:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, row[1])

    scores = (await session.execute(
        text("SELECT employee_name, total_score FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND is_deleted = false"),
        {"aid": assessment_id},
    )).fetchall()

    # 从成绩汇总统计（等级线取场次配置，缺省 90/80）
    excellent_line = row[6] or 90
    pass_line = row[7] or 80
    total = len(scores)
    excellent = sum(1 for s in scores if (s[1] or 0) >= excellent_line)
    qualified = sum(1 for s in scores if pass_line <= (s[1] or 0) < excellent_line)
    unqualified = sum(1 for s in scores if (s[1] or 0) < pass_line)

    # 应到人数 = 部门里能出席的人数：非离职 / 待审批且员工状态在岗——试用期的人也在岗、同样算
    # （2026-12-16 用户口径：算不算应到只看员工状态，与人员状态是在职还是试用期无关），口径同
    # 台账管理端评估表、培训通知 / 签到表的名单。请假的（员工状态非在岗）不占应到，人数写进
    # 「缺席原因」栏。（这条授权里指定的人员算这个部门的成员，一并算上）
    dept_name = row[1] or ""
    if dept_name:
        dept_sql, dept_params = hr_scope.department_member_sql(dept_name, param="d")
    else:
        dept_sql, dept_params = "department = :d", {"d": ""}
    dept_count = (await session.execute(
        text(f"SELECT count(*) FROM hr.training_roster_profiles WHERE {dept_sql} AND is_deleted = false AND {attendee_sql()}"),
        dept_params,
    )).scalar()
    expected = dept_count if dept_count else None
    # 厂级场次的应到是一份合成名单（勾选部门全员 + 三角色），不按部门算，请假人数同样留空
    by_department = bool(dept_name) and dept_name != FACTORY_LEVEL_DEPARTMENT
    leave = await query_leave_counts(session, dept_name, hr_scope=hr_scope) if by_department else LeaveCounts()

    pass_rate = f"{(excellent + qualified) / max(total, 1) * 100:.0f}%" if total > 0 else ""
    participation = f"{total / max(expected or total, 1) * 100:.0f}%" if total > 0 else ""

    payload = TrainingEvaluationInput(
        subject=row[0] or "",
        training_date=row[2],
        training_method=row[3] or "",
        trainer=row[4] or "",
        assessment_method=row[5] or "",
        trainee_names=[s[0] for s in scores],
        expected_count=expected,
        actual_count=total if total > 0 else None,
        exam_count=total if total > 0 else None,
        excellent_count=excellent if total > 0 else None,
        qualified_count=qualified if total > 0 else None,
        unqualified_count=unqualified if total > 0 else None,
        pass_rate=pass_rate or None,
        participation_rate=participation or None,
        # 厂级一级培训建场次时存过培训对象全文：照那句写（与通知/签到/记录表同一句）；
        # 没存过的场次不带，仍按原口径写受训人姓名
        trainee_target=(row[8] or "").strip() or None,
        # 按部门统计时没有请假的人也写 0；厂级 / 没部门的场次留空（同台账管理端评估表）。
        # 实到人数来自成绩，事假栏只写名单上标了事假的人数
        sick_leave=leave.sick if by_department else None,
        maternity_leave=leave.maternity if by_department else None,
        personal_leave=leave.personal if by_department else None,
    )
    try:
        buffer = await render_training_document(
            session, "training_evaluation",
            lambda tb: generate_training_evaluation(payload, template_bytes=tb),
        )
    except Exception as e:
        raise HTTPException(400, f"生成评估表失败: {e}")
    return buffer


async def export_qa_scores(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    assessment_id: UUID,
) -> BytesIO:
    """导出成绩单 docx（使用成绩单模板），并自动同步成绩到培训台账。"""
    from datetime import date as _date

    from app.modules.hr.service.score_report_generator import generate_score_report

    row = (await session.execute(
        text("SELECT subject, department, training_date, training_method, trainer FROM hr.qa_assessments WHERE id = :id AND is_deleted = false"),
        {"id": assessment_id},
    )).fetchone()
    if not row:
        raise HTTPException(404, "考核场次不存在")
    _ensure_qa_assessment_access(hr_scope, row[1])

    subj, dept, train_date, method, trainer = row

    scores = (await session.execute(
        text("SELECT employee_name, employee_number, total_score FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND is_deleted = false ORDER BY employee_name"),
        {"aid": assessment_id},
    )).fetchall()

    dept = dept or ""
    score_list = [{"name": s[0], "total_score": s[2] or 0, "department": dept} for s in scores]

    # 同步到培训台账
    def _d(v: Any) -> date | None:
        if not v:
            return None
        try:
            return _date.fromisoformat(str(v))
        except BaseException:
            return None

    td = _d(train_date) or _date.today()
    # 没工号时按本场次部门反查（同名多人不猜测）
    missing_names = sorted({s[0] for s in scores if s[0] and not s[1]})
    name_to_no: dict[str, str] = {}
    if missing_names:
        dept_sql, dept_params = name_lookup_scope(hr_scope, dept or None)
        roster_rows = (await session.execute(
            text("SELECT name, employee_number FROM hr.training_roster_profiles "
                 "WHERE name = ANY(:names) AND is_deleted = false "
                 + dept_sql +
                 "ORDER BY CASE WHEN status = '在职' THEN 0 ELSE 1 END, employee_number"),
            {"names": missing_names, **dept_params},
        )).fetchall()
        grouped: dict[str, list[str]] = {}
        for nm, no in roster_rows:
            if no:
                grouped.setdefault(nm, []).append(no)
        name_to_no = {nm: nos[0] for nm, nos in grouped.items() if len(nos) == 1}

    resolved: dict[str, int] = {}
    for s in scores:
        emp_no = s[1] or name_to_no.get(s[0], "")
        if emp_no:
            resolved[emp_no] = s[2] or 0
    if resolved:
        ledger_rows = (await session.execute(
            text("SELECT id, employee_number FROM hr.training_ledgers "
                 "WHERE employee_number = ANY(:nos) AND training_date = :td "
                 "AND training_subject = :ts AND is_deleted = false"),
            {"nos": list(resolved), "td": td, "ts": subj},
        )).fetchall()
        existing_ledger = {r[1]: r[0] for r in ledger_rows}
        ledger_updates, ledger_inserts = [], []
        for emp_no, score in resolved.items():
            if emp_no in existing_ledger:
                ledger_updates.append({
                    "ar": format_score(score), "tm": method, "t": trainer,
                    "id": existing_ledger[emp_no],
                })
            else:
                ledger_inserts.append({
                    "en": emp_no, "td": td, "ts": subj,
                    "tm": method, "t": trainer, "ar": format_score(score),
                })
        if ledger_updates:
            await session.execute(
                text("UPDATE hr.training_ledgers SET assessment_result = :ar, "
                     "training_method = :tm, trainer = :t, updated_at = now() WHERE id = :id"),
                ledger_updates,
            )
        if ledger_inserts:
            await session.execute(
                text("INSERT INTO hr.training_ledgers (id, employee_number, training_date, "
                     "training_subject, training_method, trainer, assessment_result, source_type) "
                     "VALUES (gen_random_uuid(), :en, :td, :ts, :tm, :t, :ar, 'qa_assessment')"),
                ledger_inserts,
            )
    await session.commit()

    try:
        buffer = await render_training_document(
            session, "score_report",
            lambda tb: generate_score_report(
                training_content=row[0] or "",
                training_date=str(row[2] or ""),
                department=row[1] or "",
                scores=score_list,
                template_bytes=tb,
            ),
        )
    except FileNotFoundError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"生成成绩单失败: {e}")
    return buffer
