"""候选人管理接口"""

import asyncio
import os
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas import (
    CandidateAnalysisReportOut,
    CandidateCreate,
    CandidateResponse,
    CandidateStatusTransition,
    CandidateUpdate,
    DecideReviewRequest,
    OnboardingTaskUpdate,
    PushReviewRequest,
)
from app.modules.hr.schemas.recruitment import CandidateAnalysisReportIn
from app.modules.hr.service import CandidateAnalysisService, CandidateService
from app.modules.hr.service.recruitment import RecruitmentStatsService
from app.shared.schemas import PageParams

router = APIRouter(tags=["HR-候选人"])

# 简历 PDF 大小上限：整个文件进内存 + pdfplumber 解析，无限制会被超大文件拖垮
_RESUME_MAX_BYTES = 10 * 1024 * 1024


def get_service(session: AsyncSession = Depends(get_db)) -> CandidateService:
    return CandidateService(session)


def get_candidate_analysis_service(session: AsyncSession = Depends(get_db)) -> CandidateAnalysisService:
    return CandidateAnalysisService(session)


# ─── 简历解析 ───


@router.post("/candidates/parse-resume", summary="解析简历")
async def parse_cv(file: UploadFile = Form(..., alias="resume")) -> JSONResponse:
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(400, "仅支持PDF")
    from app.core.storage import is_enabled, upload_object
    from app.modules.hr.service.resume_parser import parse_resume_pdf

    content = bytes(await file.read())
    if not content:
        raise HTTPException(400, "文件内容为空")
    if len(content) > _RESUME_MAX_BYTES:
        raise HTTPException(400, "简历文件过大（上限 10MB），请压缩或拆分后重试")
    # 文件名白名单化：只保留纯文件名，防止 ../ 路径穿越
    safe_name = os.path.basename(file.filename).replace("\\", "_").replace("/", "_")
    if not safe_name or safe_name in (".", ".."):
        safe_name = "resume.pdf"
    # 先解析后存储：畸形/加密 PDF 直接 400，不落垃圾文件。
    # pdfplumber 是同步 CPU 活（大 PDF 秒级），放线程池防卡住事件循环（其他用户请求全停）
    try:
        r = await asyncio.to_thread(parse_resume_pdf, content)
    except Exception as e:
        # 固定文案：不把内部异常细节回传客户端
        raise HTTPException(400, "简历解析失败：文件损坏、加密或非标准 PDF") from e
    # 学校/专业低置信或缺失时交 LLM 复核（失败静默保留规则值，不阻断上传）
    from app.modules.hr.service.resume_parser import enhance_parsed_with_llm
    r = await enhance_parsed_with_llm(r)
    # 文件名加 uuid 前缀，避免同名简历互相覆盖
    object_key = f"resumes/{uuid4().hex[:8]}_{safe_name}"
    if is_enabled():
        # 服务器部署：存 MinIO（模块 bucket：hr），本地不落盘
        upload_object("hr", object_key, content, len(content), "application/pdf")
        r["resume_file_path"] = f"minio://hr/{object_key}"
    else:
        # 本地开发兜底：存 uploads/resumes（该目录已 gitignore）
        os.makedirs("uploads/resumes", exist_ok=True)
        path = f"uploads/resumes/{uuid4().hex[:8]}_{safe_name}"
        open(path, "wb").write(content)
        r["resume_file_path"] = path
    return success_response(data=r)


# ─── 候选人 CRUD ───


@router.get("/candidates", summary="候选人列表")
async def list_candidates(
    job_requirement_id: UUID | None = Query(None, description="按岗位需求筛选"),
    status: str | None = Query(None, description="按状态筛选"),
    keyword: str | None = Query(None, description="按姓名/手机搜索"),
    candidate_type: str | None = Query(None, description="按类型筛选: 普工/职能"),
    page_params: PageParams = Depends(),
    service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    # 数据范围收敛（用人部门视角）：非 all 范围只看授权部门岗位下 + 本人审核的候选人
    scope_kwargs: dict[str, Any] = {}
    if not hr_scope.is_unrestricted:
        scope_kwargs = {
            "departments": sorted(hr_scope.scoped_departments),
            "reviewer": hr_scope.user.name,
        }
    rows, total = await service.list_all(
        job_requirement_id=job_requirement_id,
        status=status,
        keyword=keyword,
        candidate_type=candidate_type,
        page=page_params.page,
        page_size=page_params.page_size,
        **scope_kwargs,
    )
    return success_response(
        data=[CandidateResponse.model_validate(r).model_dump(mode="json") for r in rows],
        meta={"page": page_params.page, "page_size": page_params.page_size, "total": total},
    )


@router.post("/candidates", summary="创建候选人")
async def create_candidate(
    payload: CandidateCreate,
    service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    r = await service.create(payload, operator=hr_scope.user.name)
    return success_response(data=CandidateResponse.model_validate(r).model_dump(mode="json"), message="创建成功", status_code=201)


# ─── 推送审核（必须在 /candidates/{cid} 之前，避免路径冲突）───


@router.get("/candidates/pending-review", summary="待我审核的候选人列表")
async def list_pending_review(
    reviewer: str | None = Query(None, description="审核人姓名"),
    service: CandidateService = Depends(get_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    from app.modules.hr.schemas import CandidateReviewResponse
    from app.modules.hr.service import CandidateReviewService
    from app.platform.permission.deps import get_user_permissions
    rv_service = CandidateReviewService(session)
    # 缺省按当前用户过滤（“待我审核”语义）；显式 reviewer 仅管理权限可用（代查），
    # 防止任意 read 权限者枚举他人待审列表
    if reviewer:
        perms = await get_user_permissions(str(hr_scope.user.id), session)
        if "hr:recruitment:manage" not in perms:
            reviewer = None
    target = reviewer or hr_scope.user.name
    # 用户无名时 fail-closed 返回空，而不是放开成全公司待审列表
    rows = await rv_service.list_pending(reviewer=target) if target else []
    data: list[dict[str, Any]] = []
    for row in rows:
        jd = row["job_requirement"]
        data.append({
            "review": CandidateReviewResponse.model_validate(row["review"]).model_dump(mode="json"),
            "candidate": CandidateResponse.model_validate(row["candidate"]).model_dump(mode="json"),
            "job_requirement": {
                "id": str(jd.id), "position_name": jd.position_name, "department": jd.department,
            } if jd else None,
        })
    return success_response(data=data)


# ─── 候选人详情（动态路径放后面）───


@router.get("/candidates/{cid}", summary="候选人详情")
async def get_candidate(
    cid: UUID,
    service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    r = await service.get(cid)
    await service.ensure_accessible(r, hr_scope)
    return success_response(data=CandidateResponse.model_validate(r).model_dump(mode="json"))


async def _ensure_candidate_in_scope(
    service: CandidateService, cid: UUID, hr_scope: HrAccessContext,
) -> None:
    """候选人数据范围校验（与详情路由同口径；审核深链命中审核人即放行）。

    改/删/流转/日志/报告等路由与详情同一套范围规则，防跨部门操作与信息外泄。
    """
    await service.ensure_accessible(await service.get(cid), hr_scope)



@router.put("/candidates/{cid}", summary="更新候选人")
async def update_candidate(
    cid: UUID, payload: CandidateUpdate, service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await _ensure_candidate_in_scope(service, cid, hr_scope)
    r = await service.update(cid, payload)
    return success_response(data=CandidateResponse.model_validate(r).model_dump(mode="json"), message="已更新")


@router.delete("/candidates/{cid}", summary="删除候选人")
async def delete_candidate(
    cid: UUID, service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await _ensure_candidate_in_scope(service, cid, hr_scope)
    try:
        await service.delete(cid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(message="已删除")


@router.post("/candidates/{cid}/push-review", summary="推送候选人给用人部门审核")
async def push_review(
    cid: UUID,
    payload: PushReviewRequest,
    service: CandidateService = Depends(get_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    from app.modules.hr.service import CandidateReviewService
    rv_service = CandidateReviewService(session)
    await _ensure_candidate_in_scope(service, cid, hr_scope)
    try:
        # 发起人取当前用户（前端占位 'HR' 时用真实姓名，保证审核结果通知能找到推送人）
        pushed_by = payload.pushed_by
        if not pushed_by or pushed_by == "HR":
            pushed_by = hr_scope.user.name or "HR"
        r = await rv_service.push(
            cid, pushed_by, payload.push_note, payload.reviewer,
            operator=hr_scope.user.name,
        )
        return success_response(data={"id": str(r.id), "status": r.status}, message="已推送至用人部门审核")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/recruitment/stats", summary="招聘统计概览")
async def recruitment_stats(session: AsyncSession = Depends(get_db)) -> JSONResponse:
    service = RecruitmentStatsService(session)
    return success_response(data=await service.stats_overview())


@router.post("/candidates/{cid}/onboard", summary="一键入职")
async def onboard_candidate(
    cid: UUID,
    service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    from app.core.exceptions import NotFoundException

    await _ensure_candidate_in_scope(service, cid, hr_scope)
    try:
        onboarding, emp_no = await service.onboard_and_commit(cid, operator=hr_scope.user.name)
    except NotFoundException as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))

    # 入职落库成功后自动发信息收集表单：不在上面的 404/400 映射范围内（独立事务，失败不影响已提交的入职结果）
    info_sent, info_note = await service.start_info_collection(emp_no, operator=hr_scope.user.name)

    message = f"入职成功，工号 {emp_no}"
    message += "；信息收集表单已发送至员工飞书" if info_sent else f"；信息收集未发送（{info_note}）"
    return success_response(
        data={"id": str(onboarding.id), "employee_number": emp_no, "info_collection_sent": info_sent},
        message=message,
    )


@router.post("/candidates/{cid}/decide-review", summary="审核候选人")
async def decide_review(
    cid: UUID,
    payload: DecideReviewRequest,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    from app.modules.hr.schemas import CandidateReviewResponse
    from app.modules.hr.service import CandidateReviewService
    from app.platform.permission.deps import get_user_permissions

    rv_service = CandidateReviewService(session)
    try:
        # 支持通过 review_id 或自动按 candidate_id 查找待审核记录
        if payload.review_id:
            review_id = UUID(payload.review_id)
        else:
            review_id = await rv_service.find_pending_review_id(cid)
        # 仅审核人（或管理权限）可做审核决策
        rv = await rv_service.repo.get_by_id(review_id)
        perms = await get_user_permissions(str(hr_scope.user.id), session)
        is_manager = "hr:recruitment:manage" in perms
        if not is_manager and rv and rv.reviewer and rv.reviewer != hr_scope.user.name:
            raise HTTPException(403, f"该审核由 {rv.reviewer} 负责，您无权操作")
        r = await rv_service.decide(
            review_id, payload.decision, payload.review_comment,
            operator=hr_scope.user.name,
        )
        return success_response(data=CandidateReviewResponse.model_validate(r).model_dump(mode="json"), message="审核完成")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/candidates/{cid}/push-onboarding-review", summary="发起入职审批")
async def push_onboarding_review(
    cid: UUID,
    payload: PushReviewRequest,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    from app.modules.hr.schemas import CandidateReviewResponse
    from app.modules.hr.service import CandidateReviewService
    await _ensure_candidate_in_scope(CandidateService(session), cid, hr_scope)
    rv_service = CandidateReviewService(session)
    try:
        # 发起人取当前用户（前端占位 'HR' 时用真实姓名，保证审核卡/结果通知能找到人）
        pushed_by = payload.pushed_by
        if not pushed_by or pushed_by == "HR":
            pushed_by = hr_scope.user.name or "HR"
        r = await rv_service.push_onboarding(
            cid, pushed_by, payload.push_note,
            reviewer=payload.reviewer, operator=hr_scope.user.name,
        )
        return success_response(data=CandidateReviewResponse.model_validate(r).model_dump(mode="json"), message="入职审批已发起")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/candidates/{cid}/onboarding-tasks", summary="获取入职子任务列表")
async def get_onboarding_tasks(
    cid: UUID,
    session: AsyncSession = Depends(get_db),
    service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await _ensure_candidate_in_scope(service, cid, hr_scope)
    from app.modules.hr.schemas import OnboardingTaskResponse
    from app.modules.hr.service import OnboardingTaskService
    tasks = await OnboardingTaskService(session).list_by_candidate(cid)
    return success_response(data=[OnboardingTaskResponse.model_validate(t).model_dump(mode="json") for t in tasks])


@router.put("/candidates/{cid}/onboarding-tasks/{task_id}", summary="更新入职子任务")
async def update_onboarding_task(
    cid: UUID,
    task_id: UUID,
    payload: OnboardingTaskUpdate,
    session: AsyncSession = Depends(get_db),
    service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await _ensure_candidate_in_scope(service, cid, hr_scope)
    from app.modules.hr.schemas import OnboardingTaskResponse
    from app.modules.hr.service import OnboardingTaskService
    task = await OnboardingTaskService(session).update(
        task_id, payload.model_dump(exclude_unset=True), cid,
    )
    return success_response(data=OnboardingTaskResponse.model_validate(task).model_dump(mode="json"), message="任务已更新")


@router.put("/candidates/{cid}/status", summary="候选人状态流转")
async def transition_status(
    cid: UUID,
    payload: CandidateStatusTransition,
    service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await _ensure_candidate_in_scope(service, cid, hr_scope)
    try:
        r = await service.transition_status(
            cid, payload.status, payload.remark, operator=hr_scope.user.name,
        )
        return success_response(data=CandidateResponse.model_validate(r).model_dump(mode="json"), message=f"状态已变更为「{payload.status}」")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/candidates/{cid}/status-logs", summary="候选人状态流转日志")
async def get_status_logs(
    cid: UUID, service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await _ensure_candidate_in_scope(service, cid, hr_scope)
    logs = await service.get_status_logs(cid)
    return success_response(data=[{
        "id": str(log.id),
        "from_status": log.from_status,
        "to_status": log.to_status,
        "operator": log.operator,
        "remark": log.remark,
        "created_at": log.created_at.isoformat() if log.created_at else None,
    } for log in logs])


@router.get("/candidates/{cid}/reviews", summary="候选人审核记录列表")
async def list_candidate_reviews(
    cid: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """历次部门审核 / 入职审批记录（推给了谁、备注、结果）。"""
    from app.modules.hr.repository import CandidateReviewRepository
    from app.modules.hr.schemas import CandidateReviewResponse

    # 复用详情校验：候选人不存在时 get 抛 404，而不是返回空列表
    await _ensure_candidate_in_scope(CandidateService(session), cid, hr_scope)
    reviews = await CandidateReviewRepository(session).list_by_candidate(cid)
    return success_response(data=[
        CandidateReviewResponse.model_validate(rv).model_dump(mode="json") for rv in reviews
    ])


# ─── 简历预览 ───


@router.get("/candidates/{cid}/resume-preview", summary="简历预览")
async def resume_preview(
    cid: UUID,
    service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> Response:
    r = await service.get(cid)
    await service.ensure_accessible(r, hr_scope)
    if not r.resume_url:
        raise HTTPException(404, "无简历文件")
    if r.resume_url.startswith("minio://"):
        # 服务器部署：从 MinIO 读取（模块 bucket：hr）
        from app.core.storage import get_object, parse_minio_uri

        parsed = parse_minio_uri(r.resume_url)
        if parsed is None:
            raise HTTPException(404, "简历文件不存在")
        obj = get_object(parsed[0], parsed[1])
        if obj is None:
            raise HTTPException(404, "简历文件不存在")
        data, content_type = obj
        return Response(content=data, media_type=content_type or "application/pdf")
    # 本地路径：只允许 uploads/resumes 下，防任意文件读取
    path = os.path.normpath(r.resume_url)
    if not path.startswith("uploads/resumes/"):
        raise HTTPException(404, "无简历文件")
    if not os.path.exists(path):
        raise HTTPException(404, "无简历文件")
    return FileResponse(path, media_type="application/pdf")


# ─── Offer 发送与预览 ───


@router.post("/candidates/{cid}/send-offer", summary="发送Offer")
async def send_offer(
    cid: UUID,
    candidate_email: str = Form(...),
    candidate_name: str = Form(""),
    position: str = Form(""),
    department: str = Form(""),
    base_salary: str = Form(""),
    salary_range: str = Form(""),
    medical_date: str = Form(""),
    report_date: str = Form(""),
    offer_expire_date: str = Form(""),
    additional_terms: str = Form(""),
    service: CandidateService = Depends(get_service),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await _ensure_candidate_in_scope(service, cid, hr_scope)
    from datetime import date as date_type

    from app.modules.hr.mail_service import send_email
    from app.modules.hr.models import EmailLog
    from app.modules.hr.service.offer_generator import generate_offer_pdf

    # 前置校验：候选人须进入录用阶段才能发 Offer（待筛选/面试中直接发不合流程）
    candidate = await service.get(cid)
    if candidate.status not in ("已面试", "录用中", "已录用", "待入职审批"):
        raise HTTPException(400, f"候选人状态为「{candidate.status}」，至少需通过面试（已面试）后才能发送 Offer")
    if "@" not in candidate_email or "." not in candidate_email.rsplit("@", 1)[-1]:
        raise HTTPException(400, "收件邮箱格式不正确")

    n = candidate_name or "候选人"
    pdf_buf = generate_offer_pdf(
        name=n, department=department, position=position,
        base_salary=base_salary, salary_range=salary_range,
        medical_date=medical_date, report_date=report_date,
        offer_expire_date=offer_expire_date,
        additional_terms=additional_terms,
    )
    filename = f"入职Offer_{n}.pdf"
    html = (
        f"<html><body style=\"font-family:sans-serif;padding:20px;\">"
        f"<h2>入职 Offer</h2><p>{n}，您好！</p>"
        f"<p>部门：{department} 岗位：{position}</p>"
        f"<p>请查看附件中的 Offer 通知书，并在3个工作日内<b>回复此邮件</b>确认是否接受。</p>"
        f"</body></html>"
    )
    subj = f"入职 Offer — {position}" if position else "入职 Offer"
    try:
        await send_email(to=candidate_email, subject=subj, html_body=html, attachments=[(filename, pdf_buf.read())], session=session)
        st, err = "sent", None
    except Exception as e:
        st, err = "failed", str(e)
    session.add(EmailLog(email_type="offer", employee_name=n, recipient=candidate_email, subject=subj, status=st, error_message=err))
    if st == "sent":
        await service.update(cid, CandidateUpdate(offer_status="已发送", offer_sent_at=date_type.today()))
    await session.commit()
    if st == "failed":
        raise HTTPException(500, f"Offer 邮件发送失败（请检查 SMTP 配置与收件地址）: {err}")
    return success_response(message="Offer已发送")


@router.post("/candidates/{cid}/preview-offer", summary="预览Offer")
async def preview_offer(
    cid: UUID,
    candidate_name: str = Form(""),
    position: str = Form(""),
    department: str = Form(""),
    base_salary: str = Form(""),
    salary_range: str = Form(""),
    medical_date: str = Form(""),
    report_date: str = Form(""),
    offer_expire_date: str = Form(""),
    additional_terms: str = Form(""),
) -> HTMLResponse:
    from app.modules.hr.service.offer_generator import generate_offer_html
    html = generate_offer_html(
        name=candidate_name or "候选人", department=department, position=position,
        base_salary=base_salary, salary_range=salary_range,
        medical_date=medical_date, report_date=report_date,
        offer_expire_date=offer_expire_date,
        additional_terms=additional_terms,
    )
    return HTMLResponse(content=html)


# ─── 候选人胜任度多维分析报告 ───


@router.get("/candidates/{candidate_id}/analysis-reports", summary="候选人胜任度分析报告列表")
async def list_analysis_reports(
    candidate_id: UUID,
    service: CandidateAnalysisService = Depends(get_candidate_analysis_service),
    cand_service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    await _ensure_candidate_in_scope(cand_service, candidate_id, hr_scope)
    reports = await service.list_by_candidate(candidate_id)
    return success_response(data=[
        CandidateAnalysisReportOut.model_validate(r).model_dump(mode="json") for r in reports
    ])


@router.post("/candidates/{candidate_id}/analysis-reports", summary="生成胜任度分析报告")
async def generate_analysis_report(
    candidate_id: UUID,
    payload: CandidateAnalysisReportIn,
    service: CandidateAnalysisService = Depends(get_candidate_analysis_service),
    cand_service: CandidateService = Depends(get_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """基于面试记录自动生成多维度胜任度报告（面试建议自动联动写入面试备注）。"""
    await _ensure_candidate_in_scope(cand_service, candidate_id, hr_scope)
    interview_id = payload.interview_id
    if not interview_id:
        raise HTTPException(400, "请提供面试记录ID")
    try:
        report = await service.generate(candidate_id, UUID(str(interview_id)))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(
        data=CandidateAnalysisReportOut.model_validate(report).model_dump(mode="json"),
        message="报告已生成",
    )
