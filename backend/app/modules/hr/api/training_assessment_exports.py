"""考核材料导出路由：实操记录表、成绩单、效果评估表。"""

from collections.abc import Iterator
from datetime import date
from typing import Any
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.hr.api.qa_assessments import _ensure_qa_assessment_access
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.service.training_template_store import render_training_document

router = APIRouter()


class QaRecordExportRequest(BaseModel):
    training_content: str = ""
    training_date: str = ""
    training_method: str = ""
    training_department: str = ""
    questions_json: str = "[]"
    trainee_names_json: str = "[]"
    scores_json: str = "[]"
    trainer_name: str = ""
    # 培训对象全文：厂级一级培训写「发起部门、勾选部门全体员工，及其余部门带出的角色」，四份材料同一句
    trainee_target: str = ""


@router.post("/training-notification/export-qa-record-with-scores", summary="导出含错题的完整实操记录表")
async def export_training_qa_record_with_scores(
    body: QaRecordExportRequest,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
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
    filename = f"问答实操记录表_{body.training_date}.docx"
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.post("/training-notification/export-score-report", summary="导出成绩单")
async def export_score_report(
    body: QaRecordExportRequest,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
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
            roster_rows = (await session.execute(
                text("SELECT name, employee_number FROM hr.training_roster_profiles "
                     "WHERE name = ANY(:names) AND is_deleted = false "
                     "AND (CAST(:dept AS VARCHAR) IS NULL OR department = :dept OR actual_department = :dept) "
                     "ORDER BY CASE WHEN status = '在职' THEN 0 ELSE 1 END, employee_number"),
                {"names": missing_names, "dept": body.training_department or None},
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
    filename = f"成绩单_{body.training_date}.docx"
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.post("/training-notification/export-qa-record", summary="导出问答实操记录表")
async def export_training_qa_record(
    training_content: str = Form("", description="培训内容"),
    training_purpose: str = Form("", description="培训目的"),
    training_date: str = Form("", description="培训日期"),
    training_method: str = Form("", description="培训方式"),
    training_department: str = Form("", description="受训部门"),
    questions_json: str = Form("[]", description="题目JSON"),
    trainee_names_json: str = Form("[]", description="学员姓名JSON"),
    trainee_target: str = Form("", description="培训对象全文（厂级一级培训：发起部门、勾选部门全体员工，及其余部门带出的角色）"),
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """从培训通知页直接导出问答实操记录表（有题目时得分情况自动随机生成，见 qa_auto_scores）。"""
    import json as _json

    from app.modules.hr.service.qa_record_generator import generate_qa_record

    questions = _json.loads(questions_json) if questions_json else []
    trainee_names = _json.loads(trainee_names_json) if trainee_names_json else []
    training_date_val = date.fromisoformat(training_date) if training_date else None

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
            auto_fill_scores=True,
            trainee_target=trainee_target or None,
            template_bytes=tb,
        ),
    )
    filename = f"问答实操记录表_{training_date}.docx"
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.get("/qa-assessments/{assessment_id}/export-record", summary="导出问答记录表")
async def export_qa_record(
    assessment_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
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
            "total_score": str(s[3]) if s[3] is not None else "",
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

    def _iter() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()
    return StreamingResponse(_iter(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": "attachment; filename=qa_record.docx"})


@router.get("/qa-assessments/{assessment_id}/export-evaluation", summary="导出培训效果评估表")
async def export_qa_evaluation(
    assessment_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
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

    # 应到人数 = 部门总人数
    dept_count = (await session.execute(
        text("SELECT count(*) FROM hr.training_roster_profiles WHERE department = :d AND is_deleted = false AND status = '在职'"),
        {"d": row[1] or ""},
    )).scalar()
    expected = dept_count if dept_count else None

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
    )
    try:
        buffer = await render_training_document(
            session, "training_evaluation",
            lambda tb: generate_training_evaluation(payload, template_bytes=tb),
        )
    except Exception as e:
        raise HTTPException(400, f"生成评估表失败: {e}")

    def _iter() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()
    return StreamingResponse(_iter(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": "attachment; filename=qa_evaluation.docx"})


@router.get("/qa-assessments/{assessment_id}/export-scores", summary="导出成绩单")
async def export_qa_scores(
    assessment_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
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
        roster_rows = (await session.execute(
            text("SELECT name, employee_number FROM hr.training_roster_profiles "
                 "WHERE name = ANY(:names) AND is_deleted = false "
                 "AND (CAST(:dept AS VARCHAR) IS NULL OR department = :dept OR actual_department = :dept) "
                 "ORDER BY CASE WHEN status = '在职' THEN 0 ELSE 1 END, employee_number"),
            {"names": missing_names, "dept": dept or None},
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
                    "ar": str(score), "tm": method, "t": trainer,
                    "id": existing_ledger[emp_no],
                })
            else:
                ledger_inserts.append({
                    "en": emp_no, "td": td, "ts": subj,
                    "tm": method, "t": trainer, "ar": str(score),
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

    def _iter() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()
    return StreamingResponse(_iter(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": "attachment; filename=score_report.docx"})
