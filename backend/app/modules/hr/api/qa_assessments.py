"""问答考核场次路由：场次、成绩保存、随机赋分、同步台账。"""

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.qa_assessments import (
    QaAssessmentCreateBody,
    QaScoreSaveBody,
)
from app.modules.hr.service import qa_assessments as svc

router = APIRouter()


@router.post("/qa-assessments", summary="创建考核场次")
async def create_qa_assessment(
    payload: QaAssessmentCreateBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """创建问答考核场次，含选题快照和受训人员名单（受限用户仅可建授权部门场次）。"""
    data = await svc.create_qa_assessment(session, hr_scope, payload)
    return success_response(data=data, message="考核场次创建成功", status_code=201)


@router.get("/qa-assessments", summary="考核场次列表")
async def list_qa_assessments(
    department: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """按部门查询考核场次列表。"""
    data, total = await svc.list_qa_assessments(session, hr_scope, department, page, page_size)
    return paginated_response(data=data, page=page, page_size=page_size, total=total)


@router.get("/qa-assessments/{assessment_id}", summary="考核场次详情")
async def get_qa_assessment(
    assessment_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """获取考核详情，含题目和成绩。"""
    data = await svc.get_qa_assessment(session, hr_scope, assessment_id)
    return success_response(data=data)


@router.put("/qa-assessments/{assessment_id}/scores", summary="保存考核成绩")
async def save_qa_scores(
    assessment_id: UUID,
    payload: QaScoreSaveBody,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """保存或更新考核成绩。"""
    await svc.save_qa_scores(session, hr_scope, assessment_id, payload)
    return success_response(message="成绩保存成功，已同步培训台账")


@router.post("/qa-assessments/{assessment_id}/random-scores", summary="随机生成考核成绩")
async def random_qa_scores(
    assessment_id: UUID,
    excellent_ratio: float = Query(0.3, ge=0, le=1, description="优秀比例，默认30%"),
    pass_ratio: float | None = Query(None, ge=0, le=1, description="合格比例（缺省余量全为合格）"),
    excellent_line: int | None = Query(None, description="优秀线，缺省取场次配置"),
    pass_line: int | None = Query(None, description="合格线，缺省取场次配置"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """按优秀/合格比例随机赋分。

    优秀率+合格率由人员自行填写，余量自动为不合格（分数落在合格线以下）。
    """
    scores = await svc.random_qa_scores(
        session, hr_scope, assessment_id, excellent_ratio, pass_ratio, excellent_line, pass_line,
    )
    return success_response(data={"generated": len(scores), "scores": scores}, message=f"已随机生成 {len(scores)} 人成绩")


@router.post("/qa-assessments/{assessment_id}/sync-ledger", summary="同步成绩到培训台账")
async def sync_qa_to_ledger(
    assessment_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """将考核场次的成绩批量同步到培训台账。"""
    data, message = await svc.sync_qa_to_ledger(session, hr_scope, assessment_id)
    return success_response(data=data, message=message)


@router.delete("/qa-assessments/{assessment_id}", summary="删除考核场次")
async def delete_qa_assessment(
    assessment_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """软删除考核场次及关联成绩（受限用户仅可删除授权部门场次）。"""
    await svc.delete_qa_assessment(session, hr_scope, assessment_id)
    return success_response(message="考核场次已删除")
