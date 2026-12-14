"""试用期转正评估接口：发起 / 列表 / 兜底生效 / 取消 / 安全考试结果。"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr import feishu_identity
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.repository.employee import EmployeeRepository
from app.modules.hr.schemas.probation import (
    FinalizePayload,
    ProbationCreatePayload,
    SafetyExamPayload,
)
from app.modules.hr.service.probation import (
    add_safety_exam,
    cancel_review,
    create_review,
    delete_safety_exam,
    finalize_review,
    list_reviews,
    list_safety_exams,
)

router = APIRouter(tags=["HR-试用期转正"])


@router.post("/probation-reviews", summary="发起转正评估（三级审批：直属上级→部门经理→分管领导）")
async def create_probation_review(
    payload: ProbationCreatePayload,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    try:
        review = await create_review(
            session, payload.employee_id, operator=hr_scope.user.name,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(
        data={"id": str(review.id)},
        message=f"评估卡片已发送给直属上级 {review.direct_manager_name}，将依次经部门经理、分管领导审批",
    )


@router.get("/probation-reviews", summary="转正评估列表（按数据范围收敛）")
async def list_probation_reviews(
    status: str | None = Query(None, description="pending_step1/pending_step2/pending_step3/pending/extend_pending/effective/rejected/cancelled"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    rows = await list_reviews(session, status=status, ctx=hr_scope)
    from app.modules.hr.service.probation_approval import feishu_instance_url

    # 飞书头像：按工号对齐通讯录同步的账号表，没对齐到的为空
    avatars = await feishu_identity.load_feishu_profiles(
        session, [row.get("employee_number") for row in rows],
    )
    for row in rows:
        row["feishu_url"] = feishu_instance_url(row.get("feishu_instance_code"))
        row["avatar_url"] = feishu_identity.avatar_url_of(avatars, row.get("employee_number"))
    return success_response(data=rows)


@router.post("/employees/{employee_id}/notify-probation-start", summary="推送「请发起转正申请」通知给员工本人")
async def notify_probation_start(
    employee_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """转正流程由员工在飞书发起：HR 从这里推送提醒卡片给待转正员工。"""
    from app.modules.hr.service.probation_approval import notify_start_regularization

    employee = await EmployeeRepository(session).get_by_id(employee_id)
    if employee is None:
        raise HTTPException(404, "员工不存在")
    hr_scope.ensure_can_access_employee(employee)
    await hr_scope.ensure_person_visible(session, employee.employee_number)
    failure = await notify_start_regularization(session, employee)
    if failure:
        raise HTTPException(400, failure)
    return success_response(message=f"已推送转正发起通知给 {employee.name}")


async def _review_employee_in_scope(
    session: AsyncSession, hr_scope: HrAccessContext, review_id: UUID,
) -> None:
    """按 review.employee_id 查员工并校验数据范围与品种可见性（review 9：finalize/cancel 共用）。"""
    from app.modules.hr.models.probation import ProbationReview

    review = (await session.execute(
        select(ProbationReview).where(
            ProbationReview.id == review_id, ProbationReview.is_deleted.is_(False),
        )
    )).scalar_one_or_none()
    if review is None:
        raise HTTPException(404, "评估记录不存在")
    employee = await EmployeeRepository(session).get_by_id(review.employee_id)
    if employee is None:
        raise HTTPException(404, "员工不存在")
    hr_scope.ensure_can_access_employee(employee)
    await hr_scope.ensure_person_visible(session, employee.employee_number)


@router.post("/probation-reviews/{review_id}/finalize", summary="HR 确认生效（兜底重试 / 线下沟通完毕直接生效 / 办结「建议延长待处理」）")
async def finalize_probation_review(
    review_id: UUID,
    payload: FinalizePayload,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    # review 9：确认生效会改写员工性质——按 review 的 employee_id 校验数据范围与品种可见性
    # （口径同「推送转正通知」；此前这两个最敏感的写口只认 review_id，范围外员工可被改状态）
    await _review_employee_in_scope(session, hr_scope, review_id)
    try:
        result = await finalize_review(
            session, review_id, payload.hr_note, reviewer=hr_scope.user.name,
            action=payload.action,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    if result["conclusion"] == "通过":
        message = "已转正生效：源表员工性质已改为「正式」，本地状态已更新"
    elif result["conclusion"] == "延长":
        message = (
            f"已延长试用期至 {result['extended_to']}；到期前系统会再次提醒，"
            "届时请员工重新在飞书发起转正申请"
        )
    else:
        message = "已确认不通过（未改动员工状态），请按需走离职流程"
    return success_response(data=result, message=message)


@router.post("/probation-reviews/{review_id}/cancel", summary="取消进行中的评估")
async def cancel_probation_review(
    review_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    # review 9：同 finalize，取消评估也要校验数据范围与品种可见性
    await _review_employee_in_scope(session, hr_scope, review_id)
    try:
        await cancel_review(session, review_id, operator=hr_scope.user.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(message="已取消")


# ── 安全考试结果（安全办录入）──


@router.get("/probation-safety-exams", summary="安全考试结果列表（重点岗位 60 天节点）")
async def list_probation_safety_exams(
    employee_id: UUID | None = Query(None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    return success_response(data=await list_safety_exams(
        session, employee_id=employee_id, hr_scope=hr_scope,
    ))


@router.post("/probation-safety-exams", summary="录入安全考试结果（安全办）")
async def create_probation_safety_exam(
    payload: SafetyExamPayload,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    try:
        row = await add_safety_exam(
            session,
            employee_id=payload.employee_id, exam_date=payload.exam_date,
            passed=payload.passed, score=payload.score,
            entered_by=hr_scope.user.name, remark=payload.remark,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(data=row, message="已录入")


@router.delete("/probation-safety-exams/{exam_id}", summary="删除安全考试记录（软删）")
async def delete_probation_safety_exam(
    exam_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    # 删除按员工部门做数据范围校验（与列表同口径）
    if not hr_scope.is_unrestricted:
        from app.modules.hr.models import Employee, ProbationSafetyExam

        exam = (await session.execute(
            select(ProbationSafetyExam).where(
                ProbationSafetyExam.id == exam_id,
                ProbationSafetyExam.is_deleted.is_(False),
            )
        )).scalar_one_or_none()
        if exam is None:
            raise HTTPException(404, "考试记录不存在")
        employee = await session.get(Employee, exam.employee_id)
        if employee is not None:
            hr_scope.ensure_can_access_employee(employee)
    try:
        await delete_safety_exam(session, exam_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(message="已删除")
