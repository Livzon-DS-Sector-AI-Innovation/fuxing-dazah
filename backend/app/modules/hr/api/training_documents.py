"""培训文档生成路由：入职/新员工培训记录、上岗证、岗前培训计划、培训通知/签到表/评估表、效果评估补录。"""

from collections.abc import Iterator
from datetime import date
from io import BytesIO
from typing import TYPE_CHECKING, Any
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.api._deps import (
    _require_training_person,
    get_training_ledger_service,
)
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.training import (
    TrainingNotificationInput,
    TrainingSignInSheetInput,
)
from app.modules.hr.service.document_generator import (
    generate_onboarding_training_record,
)
from app.modules.hr.service.evaluation_document_generator import (
    TrainingEvaluationInput,
    generate_training_evaluation,
)
from app.modules.hr.service.notification_document_generator import (
    generate_training_notification,
)
from app.modules.hr.service.prejob_document_generator import (
    generate_prejob_training_plan,
)
from app.modules.hr.service.signin_document_generator import (
    generate_training_sign_in_sheet,
)
from app.modules.hr.service.training import TrainingLedgerService
from app.modules.hr.service.training_template_store import render_training_document

if TYPE_CHECKING:
    from app.modules.hr.models import TransferRecord
    from app.modules.hr.service.training_person import TrainingPerson

router = APIRouter()


@router.get(
    "/employees/{employee_number}/onboarding-training-record",
    summary="导出员工入职培训记录",
)
async def export_onboarding_training_record(
    employee_number: str,
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """根据工号自动生成并下载入职培训记录 Word 文档（人员信息取自培训人员名单）。"""
    person = await _require_training_person(session, hr_scope, employee_number)
    try:
        buffer: BytesIO = await render_training_document(
            session, "training_record",
            lambda tb: generate_onboarding_training_record(person, template_bytes=tb),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    def _iterfile() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()

    filename = f"onboarding_training_record_{person.employee_number}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


class TrainingItem(BaseModel):
    sop_number: str = ""
    file_name: str = ""
    content: str = ""
    method: str = ""
    trainer: str = ""
    plan_date: str = ""


class TrainingExportRequest(BaseModel):
    training_items: list[TrainingItem] = []
    # 培训岗位：传入时文档里的「体现岗位」写它，而不是员工实际岗位
    training_position: str | None = None


@router.post(
    "/employees/{employee_number}/onboarding-training-record",
    summary="导出员工入职培训记录（带培训项）",
)
async def export_onboarding_training_record_with_items(
    employee_number: str,
    body: TrainingExportRequest,
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """根据工号和前端选中的培训项，生成入职培训记录 Word 文档（人员信息取自培训人员名单）。"""
    person = await _require_training_person(session, hr_scope, employee_number)
    items = [it.model_dump() for it in body.training_items]
    try:
        buffer: BytesIO = await render_training_document(
            session, "training_record",
            lambda tb: generate_onboarding_training_record(person, training_items=items, template_bytes=tb),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    def _iterfile() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()

    filename = f"onboarding_training_record_{person.employee_number}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/employees/{employee_number}/training-record",
    summary="导出新员工培训记录",
)
async def export_training_record(
    employee_number: str,
    body: TrainingExportRequest,
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """根据工号和培训项，生成新员工培训记录 Word 文档（人员信息取自培训人员名单）。"""
    from app.modules.hr.service.training_record_generator import (
        generate_training_record,
    )


    person = await _require_training_person(session, hr_scope, employee_number)
    items = [it.model_dump() for it in body.training_items]
    # 转岗/晋升员工按最近一次异动的目标部门/岗位出文档（HR 显式选的培训岗位优先）
    eff_dept, eff_pos = await _effective_position_fields(session, person)
    try:
        buffer: BytesIO = await render_training_document(
            session, "training_record",
            lambda tb: generate_training_record(
                person, training_items=items,
                training_position=body.training_position or eff_pos,
                department=eff_dept,
                template_bytes=tb,
            ),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    def _iterfile() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()

    filename = f"training_record_{person.employee_number}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/employees/{employee_number}/work-permit",
    summary="导出员工上岗证",
)
async def export_work_permit(
    employee_number: str,
    body: TrainingExportRequest,
    hr_scope: HrAccessContext = Depends(get_hr_scope),
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """根据工号和培训项，生成上岗证 Word 文档（人员信息取自培训人员名单）。"""
    from app.modules.hr.service.work_permit_generator import generate_work_permit

    person = await _require_training_person(session, hr_scope, employee_number)
    items = [it.model_dump() for it in body.training_items]
    # 转岗/晋升员工上岗证的「体现部门」按最近一次异动的目标部门
    eff_dept, _ = await _effective_position_fields(session, person)
    try:
        buffer: BytesIO = await render_training_document(
            session, "work_permit",
            lambda tb: generate_work_permit(
                person, training_items=items, department=eff_dept, template_bytes=tb,
            ),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    def _iterfile() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()

    filename = f"work_permit_{person.employee_number}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


class PrejobTrainingItems(BaseModel):
    training_items: list[dict[str, Any]] = []
    # 培训岗位：传入时文档里的「体现岗位」写它，而不是员工实际岗位
    training_position: str | None = None


async def _latest_transfer(
    session: AsyncSession, employee: "TrainingPerson",
) -> "TransferRecord | None":
    """员工最近一次异动记录（晋升/转岗/产假复岗，按生效日期取最新）；无则 None。"""
    from app.modules.hr.models import TransferRecord
    return (await session.execute(
        select(TransferRecord).where(
            TransferRecord.employee_id == employee.id,
            TransferRecord.is_deleted == False,  # noqa: E712
        ).order_by(TransferRecord.effective_date.desc()).limit(1)
    )).scalar_one_or_none()


async def _effective_position_fields(
    session: AsyncSession, employee: "TrainingPerson",
) -> tuple[str | None, str | None]:
    """转岗/晋升员工的「有效部门/岗位」：最近一次异动的目标部门/岗位优先。

    异动记录只落历史、不回写档案（档案部门靠飞书同步/手工更新），同步跟进前
    培训内容与导出文档应按异动后的岗位口径取值。无异动记录返回 (None, None)。
    """
    t = await _latest_transfer(session, employee)
    if not t:
        return None, None
    return t.to_department or None, t.to_position or None


async def _sync_prejob_plan_to_ledger(
    session: AsyncSession, emp_no: str, training_items: list[dict[str, Any]]
) -> int:
    """岗前培训计划导出时同步到培训台账。

    幂等：同员工 + 同课程 + 来源 prejob 只建一条（重复导出不重复建）。
    计划日期不可解析时用当天。
    """
    synced = 0
    for item in training_items:
        subject = str(item.get("training_category") or "").strip()
        if not subject:
            continue
        exist = (await session.execute(
            text(
                "SELECT 1 FROM hr.training_ledgers "
                "WHERE employee_number = :en AND training_subject = :sub "
                "AND source_type = 'prejob' AND is_deleted = false LIMIT 1"
            ),
            {"en": emp_no, "sub": subject},
        )).first()
        if exist:
            continue
        plan_date_raw = str(item.get("plan_date") or "").strip()
        try:
            train_date = date.fromisoformat(plan_date_raw[:10])
        except ValueError:
            train_date = date.today()
        await session.execute(
            text(
                "INSERT INTO hr.training_ledgers "
                "(id, employee_number, training_date, training_subject, training_method, trainer, source_type) "
                "VALUES (gen_random_uuid(), :en, :d, :sub, :method, :trainer, 'prejob')"
            ),
            {
                "en": emp_no,
                "d": train_date,
                "sub": subject,
                "method": str(item.get("training_method") or "") or None,
                "trainer": str(item.get("trainer") or "") or None,
            },
        )
        synced += 1
    if synced:
        await session.commit()
    return synced


@router.post(
    "/employees/{employee_id}/prejob-training-plan",
    summary="导出员工岗前培训计划",
)
async def export_prejob_training_plan(
    employee_id: str,
    payload: PrejobTrainingItems | None = None,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """生成并下载岗前培训计划 Word 文档。

    人员信息（姓名 / 体现部门 / 岗位 / 入职日期 / 学历 / 毕业时间）取自培训人员名单；
    「证书」栏（人员分类）优先取入职台账记录，没有再取员工档案。
    支持 POST 传入前端填写的培训项（含计划完成日期、培训师、培训方式）。
    """
    from dataclasses import replace

    from app.modules.hr.models import Employee, OnboardingRecord, PositionTraining
    from app.modules.hr.service.training_person import (
        ensure_training_person_in_scope,
        load_training_person,
    )

    # 兼容 UUID（旧入口，员工档案主键）与工号（培训名单选人）：统一解析成工号
    employee_number = employee_id
    try:
        emp_uuid = UUID(employee_id)
    except (TypeError, ValueError):
        emp_uuid = None
    if emp_uuid is not None:
        looked_up = (await session.execute(
            select(Employee.employee_number).where(
                Employee.id == emp_uuid, Employee.is_deleted == False,  # noqa: E712
            )
        )).scalar_one_or_none()
        if not looked_up:
            raise HTTPException(404, f"员工不存在：{employee_id}")
        employee_number = looked_up
    person = await load_training_person(session, employee_number)
    if person is None:
        raise HTTPException(404, f"培训人员名单里没有工号：{employee_number}")
    ensure_training_person_in_scope(hr_scope, person)

    # 「证书」栏写人员分类：入职台账记录优先，没有入职台账行时取员工档案
    record = (await session.execute(
        select(OnboardingRecord).where(
            OnboardingRecord.employee_number == person.employee_number,
            OnboardingRecord.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()
    if record is not None and record.classification:
        person = replace(
            person, archive=replace(person.archive, classification=record.classification),
        )
    emp_no = person.employee_number
    dept = person.department
    pos = person.position

    # 转岗/晋升员工按最近一次异动的目标部门/岗位（异动记录不回写档案，
    # 档案/入职台账同步跟进前按异动口径取培训内容与文档字段）；
    # 类别同步用异动类型（如 转岗/产假复岗），不再写「新员工」
    latest_t = await _latest_transfer(session, person)
    eff_dept = latest_t.to_department if latest_t else None
    eff_pos = latest_t.to_position if latest_t else None
    transfer_category = latest_t.transfer_type if latest_t else None
    dept = eff_dept or dept
    pos = eff_pos or pos

    # 指定了培训岗位时，后面按培训岗位查关联培训内容
    if payload and payload.training_position:
        pos = payload.training_position

    # 前端传了培训项则优先用，否则查数据库
    if payload and payload.training_items:
        training_items = [
            {
                "training_category": item.get("content", "") or item.get("file_name", ""),
                "trainer": item.get("trainer", ""),
                "training_method": item.get("method", ""),
                "plan_date": item.get("plan_date", ""),
            }
            for item in payload.training_items
        ]
    else:
        # 查询岗位培训内容（精确匹配优先，无结果时模糊匹配）
        training_rows = (await session.execute(
            select(PositionTraining).where(
                PositionTraining.department == dept,
                PositionTraining.position_name == pos,
                PositionTraining.is_deleted == False,  # noqa: E712
            ).order_by(PositionTraining.sort_order)
        )).scalars().all()

        if not training_rows:
            training_rows = (await session.execute(
                select(PositionTraining).where(
                    PositionTraining.department == dept,
                    PositionTraining.position_name.ilike(f"%{pos}%"),
                    PositionTraining.is_deleted == False,  # noqa: E712
                ).order_by(PositionTraining.sort_order)
            )).scalars().all()

        training_items = [
            {
                "training_category": t.training_category or "",
                "trainer": t.trainer or "",
                "training_method": t.training_method or "",
                "plan_date": "",
            }
            for t in training_rows
        ]

    try:
        buffer: BytesIO = await render_training_document(
            session, "prejob_plan",
            lambda tb: generate_prejob_training_plan(
                person, training_items, pos,
                department=dept, transfer_type=transfer_category,
                template_bytes=tb,
            ),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # 导出时自动同步培训台账（幂等：同员工同课程同来源只建一条）
    synced = await _sync_prejob_plan_to_ledger(
        session, emp_no, training_items
    )

    def _iterfile() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()

    filename = f"prejob_training_plan_{emp_no}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Synced-Count": str(synced),
        },
    )


async def _query_leave_counts(
    session: AsyncSession,
    department: str,
    employee_numbers: list[str] | None = None,
) -> tuple[int, int]:
    """统计部门病假/产假人数（无则 0），供通知/签到表人数栏展示。

    人员口径 = 培训人员名单（脱敏独立数据集），只认体现部门；
    「厂级」= 全厂培训，取写了真实体现部门的人（「未分类」不是体现部门、不算）。
    employee_numbers 提供时只统计名单内的人——厂级一级培训的应出席名单是
    合成名单（勾选部门全员+三角色），按全厂统计口径不再适用。
    """
    sick = maternity = 0
    try:
        if employee_numbers:
            from app.modules.hr.models import TrainingRosterProfile

            result = await session.execute(
                select(TrainingRosterProfile.status, func.count())
                .where(
                    TrainingRosterProfile.is_deleted == False,  # noqa: E712
                    TrainingRosterProfile.employee_number.in_(employee_numbers),
                    TrainingRosterProfile.status.in_(("病假", "产假")),
                )
                .group_by(TrainingRosterProfile.status)
            )
        else:
            result = await session.execute(
                text(
                    "SELECT status, count(*) FROM hr.training_roster_profiles "
                    "WHERE ((:dept = '厂级' AND department IS NOT NULL "
                    "AND department NOT IN ('', '未分类')) OR department = :dept) "
                    "AND is_deleted = false "
                    "AND status IN ('病假', '产假') GROUP BY status"
                ),
                {"dept": department},
            )
        for row in result.fetchall():
            if row[0] == "病假":
                sick = row[1]
            elif row[0] == "产假":
                maternity = row[1]
    except Exception:
        pass
    return sick, maternity


@router.post("/training-sign-in-sheet", summary="生成培训签到表")
async def export_training_sign_in_sheet(
    payload: TrainingSignInSheetInput,
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """根据填写的培训信息自动生成培训签到表 Word 文档。

    超过一页时表格自动续页（表头行每页重复），全部人在同一个 docx 里。
    """
    sick, maternity = await _query_leave_counts(
        session, payload.department, employee_numbers=payload.employee_numbers or None
    )
    payload.sick_count = sick
    payload.maternity_count = maternity
    safe_date = str(payload.training_date).replace("-", "")
    try:
        buffer: BytesIO = await render_training_document(
            session, "training_signin_sheet",
            lambda tb: generate_training_sign_in_sheet(payload, template_bytes=tb),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    def _iterfile() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()

    safe_filename = f"training_sign_in_sheet_{safe_date}.docx"

    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename=\"{safe_filename}\"; filename*=utf-8''{quote('培训签到表_' + safe_date + '.docx')}"
        },
    )


class AssessmentScoreInput(BaseModel):
    training_content: str = ""
    training_date: str = ""
    department: str = ""
    scores: list[dict[str, Any]] = []


@router.post("/training-assessment-scores/export", summary="导出实操考核成绩单")
async def export_assessment_scores(payload: AssessmentScoreInput) -> StreamingResponse:
    """根据填写的培训信息和员工成绩，生成实操考核成绩单 Word 文档。"""
    from app.modules.hr.service.assessment_score_generator import (
        generate_assessment_score_sheet,
    )

    buf = generate_assessment_score_sheet(
        training_content=payload.training_content,
        training_date=payload.training_date,
        department=payload.department,
        scores=payload.scores,
    )
    safe_date = payload.training_date.replace("-", "") if payload.training_date else "nodate"

    return StreamingResponse(
        iter([buf.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename*=utf-8''{quote(f'考核成绩单_{safe_date}.docx')}"
        },
    )


@router.post("/training-notification", summary="生成培训通知")
async def export_training_notification(
    payload: TrainingNotificationInput,
    service: TrainingLedgerService = Depends(get_training_ledger_service),
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """根据填写的培训信息生成培训通知 Word 文档。培训台账需通过「添加到培训台账」按钮手动录入。"""
    sick, maternity = await _query_leave_counts(
        session, payload.department, employee_numbers=payload.employee_numbers or None
    )
    payload.sick_count = sick
    payload.maternity_count = maternity
    try:
        buffer: BytesIO = await render_training_document(
            session, "training_notification",
            lambda tb: generate_training_notification(payload, template_bytes=tb),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))

    def _iterfile() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()

    safe_date = str(payload.training_date).replace("-", "")
    filename = f"training_notification_{safe_date}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/training-notification/generate-assessment", summary="AI生成考核题目（仅笔试）")
async def generate_assessment_questions(
    file: UploadFile,
    assessment_method: str = Form("笔试"),
    subject: str = Form(""),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """上传培训材料文件，AI 自动生成笔试试卷（结果同步入共享题库）。问答考核不再 AI 出题，改从题库选题。"""
    if not file.filename:
        raise HTTPException(400, "请上传文件")
    if assessment_method != "笔试":
        raise HTTPException(400, "问答考核已停用 AI 出题，请从题库选题")
    try:
        content = await file.read()
        # 尝试解码文件内容（入平台文件统一 .docx；旧版 .doc 不处理，提示另存）
        text = ""
        if file.filename.endswith(".txt"):
            text = content.decode("utf-8")
        elif file.filename.endswith(".docx"):
            from io import BytesIO

            from docx import Document
            doc = Document(BytesIO(content))
            text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
        elif file.filename.endswith(".doc"):
            raise HTTPException(400, "暂不支持旧版 .doc：请用 Word 另存为 .docx（或 .txt）后上传")
        else:
            text = content.decode("utf-8", errors="ignore")

        if not text.strip():
            raise HTTPException(400, "无法提取文件内容，请确认文件不为空")

        # 截断过长文本
        text = text[:8000]

        # 使用 AI 生成题目
        from app.modules.hr.ai_service import AiChatService
        from app.modules.hr.config import HR_AI_API_KEY, HR_AI_MODEL
        api_key = HR_AI_API_KEY
        model = HR_AI_MODEL or "deepseek-chat"

        if api_key:
            service = AiChatService(api_key=api_key, model=model)
            prompt = f"""你是一个药厂培训考核出题人。根据以下培训材料生成4道选择题，参考题库风格：

风格要求（非常重要）：
1. 题目简短精炼，10-20字以内，直接问操作要点或关键知识
2. 答案简洁明了，15字以内，一句话说清
3. 参考示例：问"调平依据什么工具？"答"使用水平尺"、问"拿取砝码需佩戴什么？"答"佩戴手套操作"
4. 每题10分，总计40分
5. 题目必须基于材料内容，不要编造

请以JSON格式返回：
{{
  "title": "考核标题",
  "total_score": 40,
  "questions": [
    {{"type": "问答", "question": "简短题目", "answer": "简短答案", "score": 10}}
  ]
}}

培训主题：{subject}
培训材料：
{text}"""

            messages = [{"role": "user", "content": prompt}]
            full_response = ""
            async for chunk in service.stream_chat(messages):
                if chunk.get("type") == "content":
                    full_response += chunk["text"]

            import json
            json_start = full_response.find("{")
            json_end = full_response.rfind("}") + 1
            if json_start >= 0 and json_end > json_start:
                result = json.loads(full_response[json_start:json_end])
            else:
                raise ValueError("AI 返回格式无法解析")
        else:
            raise HTTPException(400, "服务端未配置 HR_AI_API_KEY，无法生成笔试试卷")

        # 生成结果同步入共享题库（AI生成来源），考核矩阵/题库选题可复用；
        # 题库写入失败不连累生成结果
        from app.modules.hr.service.ai_exam import save_questions_to_bank

        questions = result.get("questions") or []
        try:
            bank_inserted = await save_questions_to_bank(
                session, questions, subject or "培训考核", subject=subject or ""
            )
        except Exception:
            import logging
            logging.getLogger(__name__).warning("题库写入失败，不影响生成结果", exc_info=True)
            await session.rollback()
            bank_inserted = 0
        return success_response(data={**result, "bank_inserted": bank_inserted}, message=f"生成成功，{bank_inserted} 题已入题库")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"生成失败: {str(e)}")


@router.post("/training-evaluations/export-admin", summary="导出培训效果评估表（台账管理端）")
async def export_training_evaluation_admin(
    department: str = Form(""),
    training_subject: str = Form(""),
    training_date: str = Form(""),
    training_method: str = Form(""),
    trainer_name: str = Form(""),
    assessment_method: str = Form(""),
    expected_count: int = Form(0),
    actual_count: int = Form(0),
    exam_count: int = Form(0),
    excellent_count: int = Form(0),
    qualified_count: int = Form(0),
    unqualified_count: int = Form(0),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """导出培训效果评估表，自动关联年度计划和台账成绩。"""
    # 导出会带出员工姓名/成绩，按数据范围收敛部门参数
    department = hr_scope.resolve_export_department(department or None) or ""
    from app.modules.hr.service.evaluation_document_generator import (
        TrainingEvaluationInput,
        generate_training_evaluation,
    )

    training_date_val = date.fromisoformat(training_date) if training_date else None
    plan_expected = expected_count
    plan_method = training_method or None
    plan_trainer = trainer_name or None
    plan_assessment = assessment_method or None
    plan_duration = None

    # 从年度计划补全空缺数据
    plan_target = None
    if department and training_subject:
        for subj_pat in (training_subject, f"%{training_subject}%", "%"):
            plan_row = (await session.execute(
                text("SELECT pi.trainee_count, pi.assessment_method, pi.training_method, pi.duration_hours, pi.content_and_textbook, pi.target_audience FROM hr.annual_training_plan_items pi JOIN hr.annual_training_plans p ON pi.plan_id = p.id WHERE p.department = :dept AND pi.content_and_textbook ILIKE :subj AND pi.is_deleted = false AND p.is_deleted = false LIMIT 1"),
                {"dept": department, "subj": subj_pat},
            )).fetchone()
            if plan_row:
                if not plan_expected and plan_row[0]:
                    plan_expected = int(plan_row[0])
                plan_assessment = plan_assessment or plan_row[1]
                plan_method = plan_method or plan_row[2]
                plan_duration = plan_duration or plan_row[3]
                plan_target = plan_row[5]  # target_audience
                break

    # 从台账统计成绩（混合文字+数字）
    scores: list[Any] = []
    if department and training_subject:
        if department and training_subject:
            scores_result = await session.execute(
                text("SELECT tl.assessment_result FROM hr.training_ledgers tl JOIN hr.training_roster_profiles p ON tl.employee_number = p.employee_number AND p.is_deleted = false WHERE tl.is_deleted = false AND p.department = :dept AND tl.training_subject ILIKE :subj AND tl.assessment_result IS NOT NULL AND tl.assessment_result != ''"),
                {"dept": department, "subj": f"%{training_subject}%"},
            )
            scores = [row[0] for row in scores_result.fetchall() if row[0]]
            if scores:
                exam_count = len(scores)
                excellent = qualified = unqualified = 0
                for s in scores:
                    try:
                        n = float(s)
                        if n >= 90:
                            excellent += 1
                        elif n >= 80:
                            qualified += 1
                        else:
                            unqualified += 1
                    except ValueError:
                        if s in ("不合格", "unqualified", "fail"):
                            unqualified += 1
                        elif s in ("合格", "qualified", "pass"):
                            qualified += 1
                        elif s in ("优秀", "优", "excellent"):
                            excellent += 1
                excellent_count = excellent
                qualified_count = qualified
                unqualified_count = unqualified

    # 从台账查培训对象（学员姓名列表），无则从年度计划取 target_audience
    trainee_names: list[str] = []
    if department and training_subject:
        names_result = await session.execute(
            text("SELECT p.name FROM hr.training_ledgers tl JOIN hr.training_roster_profiles p ON tl.employee_number = p.employee_number AND p.is_deleted = false WHERE tl.is_deleted = false AND p.department = :dept AND tl.training_subject ILIKE :subj"),
            {"dept": department, "subj": f"%{training_subject}%"},
        )
        trainee_names = list(dict.fromkeys(row[0] for row in names_result.fetchall() if row[0]))
    if not trainee_names and plan_target:
        trainee_names = [plan_target]

    # 应到人数：部门在职员工数，排除病假/产假
    sick_count = maternity_count = 0
    if department:
        emp_count = (await session.execute(
            text("SELECT count(*) FROM hr.training_roster_profiles "
                 "WHERE department = :dept "
                 "AND is_deleted = false AND status = '在职'"),
            {"dept": department},
        )).scalar()
        sick_count, maternity_count = await _query_leave_counts(session, department)
        if not emp_count:
            emp_count = (await session.execute(
                text("SELECT count(*) FROM hr.onboarding_records WHERE department = :dept AND is_deleted = false AND is_employed = '是'"),
                {"dept": department},
            )).scalar()
        plan_expected = emp_count or 0

    # 实到人数 = 有成绩的人数（参加考核才算实到）
    actual_count = exam_count

    # 计算参与率和合格率
    participation_rate = None
    pass_rate = None
    if plan_expected and plan_expected > 0:
        participation_rate = f"{round(actual_count / plan_expected * 100)}%"
    if exam_count and exam_count > 0:
        pass_count = (excellent_count or 0) + (qualified_count or 0)
        pass_rate = f"{round(pass_count / exam_count * 100)}%"

    payload = TrainingEvaluationInput(
        subject=training_subject or "培训",
        training_date=training_date_val,
        training_method=plan_method,
        trainer=plan_trainer,
        assessment_method=plan_assessment,
        duration_hours=plan_duration,
        expected_count=plan_expected or None,
        actual_count=actual_count or None,
        # 台账有成绩时统计如实呈现（0 也写 0）；无成绩时统计区留空
        exam_count=exam_count if scores else None,
        excellent_count=excellent_count if scores else None,
        qualified_count=qualified_count if scores else None,
        unqualified_count=unqualified_count if scores else None,
        trainee_names=trainee_names,
        participation_rate=participation_rate,
        pass_rate=pass_rate,
        department=department or None,
        # 没有病假/产假时自动填 0；未按部门统计时才留空
        sick_leave=sick_count if department else None,
        maternity_leave=maternity_count if department else None,
    )
    buffer: BytesIO = await render_training_document(
        session, "training_evaluation",
        lambda tb: generate_training_evaluation(payload, template_bytes=tb),
    )
    safe_date = training_date.replace("-", "") if training_date else "nodate"
    filename = f"training_evaluation_{safe_date}.docx"
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.post("/training-evaluation", summary="生成培训效果评估表")
async def export_training_evaluation(
    payload: TrainingEvaluationInput,
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """根据填写的培训信息自动生成培训效果评估表 Word 文档。"""
    buffer: BytesIO = await render_training_document(
        session, "training_evaluation",
        lambda tb: generate_training_evaluation(payload, template_bytes=tb),
    )

    def _iterfile() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()

    safe_date = str(payload.training_date).replace("-", "") if payload.training_date else "nodate"
    safe_filename = f"training_evaluation_{safe_date}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename=\"{safe_filename}\"; filename*=utf-8''{quote('培训效果评估表_' + safe_date + '.docx')}"
        },
    )


@router.post("/training-evaluations/upsert", summary="同步评估补录的记录（培训内容+部门+应到人数）")
async def upsert_training_evaluation(
    training_content: str = Form(...),
    department: str = Form(...),
    expected_count: int = Form(0),
    training_method: str = Form(""),
    trainer_name: str = Form(""),
    assessment_method: str = Form(""),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """从培训通知面板同步：按培训内容+部门 upsert。"""
    existing = (await session.execute(
        text("SELECT id FROM hr.training_evaluations WHERE training_content = :c AND department = :d AND is_deleted = false"),
        {"c": training_content, "d": department}
    )).fetchone()
    if existing:
        await session.execute(
            text("UPDATE hr.training_evaluations SET expected_count = :n, training_method = :tm, trainer_name = :tn, assessment_method = :am, updated_at = now() WHERE id = :id"),
            {"n": expected_count, "id": existing[0], "tm": training_method, "tn": trainer_name, "am": assessment_method}
        )
        msg = "updated"
    else:
        await session.execute(
            text("INSERT INTO hr.training_evaluations (id, training_content, department, expected_count, training_method, trainer_name, assessment_method) VALUES (gen_random_uuid(), :c, :d, :n, :tm, :tn, :am)"),
            {"c": training_content, "d": department, "n": expected_count, "tm": training_method, "tn": trainer_name, "am": assessment_method}
        )
        msg = "created"
    await session.commit()
    return success_response(data={"status": msg}, message="同步成功")
