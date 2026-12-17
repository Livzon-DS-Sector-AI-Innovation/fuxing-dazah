"""考核材料导出路由：实操记录表、成绩单、效果评估表。"""

from collections.abc import Iterator
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Form
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.training_assessment_exports import QaRecordExportRequest
from app.modules.hr.service import training_assessment_exports as svc

router = APIRouter()


@router.post("/training-notification/export-qa-record-with-scores", summary="导出含错题的完整实操记录表")
async def export_training_qa_record_with_scores(
    body: QaRecordExportRequest,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """导出含学员错题记录和评分的完整问答实操记录表。"""
    buffer = await svc.export_training_qa_record_with_scores(session, hr_scope, body)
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
    buffer = await svc.export_score_report(session, hr_scope, body)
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
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """从培训通知页直接导出问答实操记录表（有题目时得分情况随机生成并定稿，重导同一份，见 qa_auto_scores）。"""
    buffer = await svc.export_training_qa_record(
        session, training_content, training_purpose, training_date, training_method,
        training_department, questions_json, trainee_names_json, trainee_target,
        operator_id=hr_scope.user.id,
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
    buffer = await svc.export_qa_record(session, hr_scope, assessment_id)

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
    buffer = await svc.export_qa_evaluation(session, hr_scope, assessment_id)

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
    buffer = await svc.export_qa_scores(session, hr_scope, assessment_id)

    def _iter() -> Iterator[bytes]:
        buffer.seek(0)
        yield buffer.read()
    return StreamingResponse(_iter(),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": "attachment; filename=score_report.docx"})
