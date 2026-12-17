"""培训文档生成路由：入职/新员工培训记录、上岗证、岗前培训计划、培训通知/签到表/评估表、效果评估补录。"""

from collections.abc import Iterator
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.api._deps import get_training_ledger_service
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.training import (
    TrainingNotificationInput,
    TrainingSignInSheetInput,
)
from app.modules.hr.schemas.training_documents import (
    AssessmentScoreInput,
    PrejobTrainingItems,
    TrainingExportRequest,
)
from app.modules.hr.service import training_documents as svc
from app.modules.hr.service.evaluation_document_generator import (
    TrainingEvaluationInput,
)
from app.modules.hr.service.training import TrainingLedgerService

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
    buffer, person = await svc.export_onboarding_training_record(session, hr_scope, employee_number)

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
    buffer, person = await svc.export_onboarding_training_record_with_items(
        session, hr_scope, employee_number, body,
    )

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
    buffer, person = await svc.export_training_record(session, hr_scope, employee_number, body)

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
    buffer, person = await svc.export_work_permit(session, hr_scope, employee_number, body)

    def _iterfile() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()

    filename = f"work_permit_{person.employee_number}.docx"
    return StreamingResponse(
        _iterfile(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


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
    buffer, emp_no, synced = await svc.export_prejob_training_plan(
        session, hr_scope, employee_id, payload,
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


@router.post("/training-sign-in-sheet", summary="生成培训签到表")
async def export_training_sign_in_sheet(
    payload: TrainingSignInSheetInput,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """根据填写的培训信息自动生成培训签到表 Word 文档。

    超过一页时表格自动续页（表头行每页重复），全部人在同一个 docx 里。
    """
    buffer, safe_date = await svc.export_training_sign_in_sheet(session, payload, hr_scope)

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


@router.post("/training-assessment-scores/export", summary="导出实操考核成绩单")
async def export_assessment_scores(payload: AssessmentScoreInput) -> StreamingResponse:
    """根据填写的培训信息和员工成绩，生成实操考核成绩单 Word 文档。"""
    buf, safe_date = await svc.export_assessment_scores(payload)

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
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """根据填写的培训信息生成培训通知 Word 文档。培训台账需通过「添加到培训台账」按钮手动录入。"""
    buffer, safe_date = await svc.export_training_notification(session, payload, hr_scope)

    def _iterfile() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()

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
    result, bank_inserted = await svc.generate_assessment_questions(session, file, assessment_method, subject)
    return success_response(data={**result, "bank_inserted": bank_inserted}, message=f"生成成功，{bank_inserted} 题已入题库")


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
    buffer, safe_date = await svc.export_training_evaluation_admin(
        session, hr_scope,
        department, training_subject, training_date, training_method, trainer_name,
        assessment_method, expected_count, actual_count, exam_count,
        excellent_count, qualified_count, unqualified_count,
    )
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
    buffer, safe_date = await svc.export_training_evaluation(session, payload)

    def _iterfile() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()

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
    msg = await svc.upsert_training_evaluation(
        session, training_content, department, expected_count,
        training_method, trainer_name, assessment_method,
    )
    return success_response(data={"status": msg}, message="同步成功")
