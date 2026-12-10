"""招聘服务：岗位需求、招聘岗位信息、候选人、入职任务、面试反馈。"""

from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, ForbiddenException, NotFoundException
from app.modules.hr.models.employee import Employee
from app.modules.hr.models.organization import HrPosition
from app.modules.hr.models.records import OnboardingRecord
from app.modules.hr.models.recruitment import (
    Candidate,
    CandidateStatusLog,
    InterviewFeedback,
    JobRequirement,
    OnboardingTask,
)
from app.modules.hr.repository.recruitment import (
    CandidateAiEvaluationRepository,
    CandidateRepository,
    CandidateReviewRepository,
    CandidateStatusLogRepository,
    InterviewFeedbackRepository,
    InterviewRepository,
    JobRequirementRepository,
    RecruitmentPositionInfoRepository,
)
from app.modules.hr.schemas.recruitment import (
    AiEvaluationResponse,
    CandidateCreate,
    CandidateResponse,
    CandidateUpdate,
    InterviewFeedbackIn,
    InterviewResponse,
    JobRequirementCreate,
    JobRequirementUpdate,
    RecruitmentPositionInfoResponse,
    RecruitmentPositionInfoSummary,
    RecruitmentPositionInfoUpdate,
)
from app.modules.hr.service.employee import EmployeeService

if TYPE_CHECKING:
    from app.modules.hr.deps import HrAccessContext


# 候选人状态流转规则
_CANDIDATE_TRANSITIONS: dict[str, set[str]] = {
    "待筛选": {"已筛选", "已拒绝"},
    "已筛选": {"待部门审核", "已拒绝"},
    "待部门审核": {"面试中", "已拒绝"},
    "面试中": {"已面试", "已拒绝"},
    "已面试": {"录用中", "已拒绝"},
    "录用中": {"已录用", "已拒绝"},
    "已录用": {"待入职审批", "已拒绝"},
    # 已入职只能由 onboard() 完成（创建入职记录/工号/子任务），
    # 不允许裸状态流转绕过入职链
    "待入职审批": {"已录用", "已拒绝"},
    "已拒绝": set(),
}


# 岗位需求的两个描述字段：空串一律按「没填」存
_DESCRIPTION_FIELDS = ("duties", "requirements")


class JobRequirementService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = JobRequirementRepository(session)

    async def list_all(
        self, *, status: str | None = None, departments: list[str] | None = None,
    ) -> list[JobRequirement]:
        return await self.repo.list_all(status=status, departments=departments)

    async def get(self, req_id: UUID) -> JobRequirement:
        req = await self.repo.get_by_id(req_id)
        if not req:
            raise NotFoundException("岗位需求", str(req_id))
        return req

    async def create(self, data: JobRequirementCreate) -> JobRequirement:
        values = data.model_dump()
        # 两个描述字段都没传才带出岗位库里配置的招聘岗位信息；传了任意一个（哪怕是空串）就完全按传入的来
        if not {"duties", "requirements"} & data.model_fields_set:
            configured = await RecruitmentPositionInfoRepository(self.repo.session).get_by_name(
                values["department"], values["position_name"],
            )
            if configured:
                values["duties"] = configured.recruitment_duties
                values["requirements"] = configured.recruitment_requirements
        for field in _DESCRIPTION_FIELDS:
            values[field] = values.get(field) or None
        req = JobRequirement(**values)
        return await self.repo.create(req)

    async def update(self, req_id: UUID, data: JobRequirementUpdate) -> JobRequirement:
        req = await self.get(req_id)
        for k, v in data.model_dump(exclude_unset=True).items():
            # 岗位描述传空串 = 清空（表单里删光再保存要能生效）；没传才是「不改」
            setattr(req, k, None if k in _DESCRIPTION_FIELDS and v == "" else v)
        return await self.repo.update(req)

    async def delete(self, req_id: UUID) -> dict[str, int]:
        """删除岗位需求（仅限已关闭）：级联清理名下未入职候选人。

        招聘中岗位必须先关闭再删——防止误删进行中的需求及其候选人；
        已入职候选人不清理（已生成员工档案与入职记录，留作溯源）。
        """
        req = await self.get(req_id)
        if req.status == "招聘中":
            raise ValueError("岗位仍在招聘中，请先在「编辑」中改为已关闭，再删除")
        return await self.repo.soft_delete_with_candidates(req.id)

    async def compare_candidates(self, jd: JobRequirement) -> list[dict[str, Any]]:
        """岗位下候选人横向对比：候选人档案 + AI 评价 + 面试记录，按 AI 综合评分降序（无评分排最后）。

        jd 由路由取好传入（路由需先拿 jd.department 做数据范围校验，避免重复查询）。
        """
        candidate_repo = CandidateRepository(self.repo.session)
        eval_repo = CandidateAiEvaluationRepository(self.repo.session)
        interview_repo = InterviewRepository(self.repo.session)

        candidates, _ = await candidate_repo.list_all(job_requirement_id=jd.id, page_size=200)
        # 批量预取评价和面试记录，避免 N+1
        candidate_ids = [c.id for c in candidates]
        eval_map = await eval_repo.get_by_candidate_ids(candidate_ids) if candidate_ids else {}
        interview_map = await interview_repo.list_by_candidate_ids(candidate_ids) if candidate_ids else {}
        result: list[dict[str, Any]] = []
        for c in candidates:
            ev = eval_map.get(c.id)
            interviews = interview_map.get(c.id, [])
            result.append({
                "candidate": CandidateResponse.model_validate(c).model_dump(mode="json"),
                "evaluation": AiEvaluationResponse.model_validate(ev).model_dump(mode="json") if ev else None,
                "interviews": [InterviewResponse.model_validate(iv).model_dump(mode="json") for iv in interviews],
            })

        # 按AI综合评分降序，无评分排最后
        def _score(item: dict[str, Any]) -> float:
            ev = item.get("evaluation")
            if not ev:
                return -1.0
            try:
                return float(ev.get("overall_score", 0) or 0)
            except (ValueError, TypeError):
                return -1.0
        result.sort(key=_score, reverse=True)
        return result


def _recruitment_excerpt(position: HrPosition, limit: int = 60) -> str | None:
    """描述开头的一小段：职责优先、其次任职要求；换行和多余空白压成空格。没配置返回 None。"""
    for value in (position.recruitment_duties, position.recruitment_requirements):
        collapsed = " ".join((value or "").split())
        if collapsed:
            return collapsed if len(collapsed) <= limit else collapsed[:limit] + "…"
    return None


class RecruitmentPositionInfoService:
    """招聘岗位信息：岗位库上的岗位职责 / 任职要求，新建岗位需求时带出复用。"""

    def __init__(self, session: AsyncSession) -> None:
        self.repo = RecruitmentPositionInfoRepository(session)

    @staticmethod
    def _is_configured(position: HrPosition) -> bool:
        return bool(position.recruitment_duties or position.recruitment_requirements)

    async def list(
        self, *, departments: list[str] | None = None, keyword: str | None = None,
        only_missing: bool = False,
    ) -> list[RecruitmentPositionInfoSummary]:
        positions = await self.repo.list_positions(
            departments=departments, keyword=keyword, only_missing=only_missing,
        )
        names = await self.repo.get_user_names({p.updated_by for p in positions if p.updated_by})
        return [
            RecruitmentPositionInfoSummary(
                position_id=p.id,
                department=p.department,
                position_name=p.name,
                configured=self._is_configured(p),
                duties_length=len(p.recruitment_duties or ""),
                requirements_length=len(p.recruitment_requirements or ""),
                excerpt=_recruitment_excerpt(p),
                updated_at=p.updated_at,
                updated_by_name=names.get(p.updated_by) if p.updated_by else None,
            )
            for p in positions
        ]

    async def get(self, position_id: UUID) -> RecruitmentPositionInfoResponse:
        position = await self._get_position(position_id)
        return self._to_info(position, await self._editor_name(position))

    async def save(
        self, position_id: UUID, data: RecruitmentPositionInfoUpdate, *, user_id: UUID,
    ) -> RecruitmentPositionInfoResponse:
        position = await self._get_position(position_id)
        position.recruitment_duties = data.duties
        position.recruitment_requirements = data.requirements
        position.updated_by = user_id
        await self.repo.session.flush()
        refreshed = await self.repo.refresh(position)
        if refreshed is None:
            raise NotFoundException("岗位", str(position_id))
        return self._to_info(refreshed, await self._editor_name(refreshed))

    async def _get_position(self, position_id: UUID) -> HrPosition:
        position = await self.repo.get_by_id(position_id)
        if not position:
            raise NotFoundException("岗位", str(position_id))
        return position

    async def _editor_name(self, position: HrPosition) -> str | None:
        if not position.updated_by:
            return None
        names = await self.repo.get_user_names([position.updated_by])
        return names.get(position.updated_by)

    def _to_info(self, position: HrPosition, editor_name: str | None) -> RecruitmentPositionInfoResponse:
        return RecruitmentPositionInfoResponse(
            position_id=position.id,
            department=position.department,
            position_name=position.name,
            duties=position.recruitment_duties,
            requirements=position.recruitment_requirements,
            configured=self._is_configured(position),
            updated_at=position.updated_at,
            updated_by_name=editor_name,
        )


class RecruitmentStatsService:
    """招聘统计概览：总量、漏斗、转化率、平均周期、岗位进度、月度趋势、来源分布。"""

    # 漏斗固定输出全部阶段（含待入职审批/已入职）
    _FUNNEL_STATUSES = [
        "待筛选", "已筛选", "待部门审核", "面试中", "已面试", "录用中", "已录用", "待入职审批", "已入职", "已拒绝",
    ]
    # 转化率/周期用的线性主流程（已拒绝是分支终点，不进转化链）
    _PIPELINE = [
        "待筛选", "已筛选", "待部门审核", "面试中", "已面试", "录用中", "已录用", "待入职审批", "已入职",
    ]

    def __init__(self, session: AsyncSession) -> None:
        self.candidate_repo = CandidateRepository(session)
        self.jd_repo = JobRequirementRepository(session)

    async def stats_overview(self) -> dict[str, Any]:
        total_candidates = await self.candidate_repo.count_total()
        active_jobs = await self.jd_repo.count_active()

        # 一次 GROUP BY 查询代替 8 次顺序 count_by_status
        status_counts = await self.candidate_repo.count_group_by_status()
        funnel = [{"status": s, "count": status_counts.get(s, 0)} for s in self._FUNNEL_STATUSES]

        # 转化率：基于状态日志事件流的「曾到达」口径（存量口径在人员向下游流动后
        # 分母会失真，相邻相比可能 >100%）
        pipeline = self._PIPELINE
        reached = await self.candidate_repo.count_reached_by_status(pipeline)
        rates = []
        for i in range(len(pipeline) - 1):
            this_count = reached.get(pipeline[i], 0)
            next_count = reached.get(pipeline[i + 1], 0)
            rate = round(next_count / this_count * 100, 1) if this_count > 0 else 0
            rates.append({"from": pipeline[i], "to": pipeline[i + 1], "rate": rate})

        # 平均招聘周期：创建 → 状态日志的「已入职」事件时间
        cycle_days = await self.candidate_repo.avg_hire_cycle_days()

        # 各岗位招聘进度
        jd_list = await self.jd_repo.list_all(status=None)
        job_progress = [{
            "id": str(j.id),
            "position_name": j.position_name,
            "department": j.department,
            "headcount": j.headcount,
            "hired_count": j.hired_count or 0,
        } for j in jd_list]

        # 月度入职趋势（近12个月）
        monthly_hires_raw = await self.candidate_repo.count_monthly_hires(months=12)
        monthly_hires = [
            {"month": f"{h['year']}-{h['month']:02d}", "count": h['count']}
            for h in monthly_hires_raw
        ]

        # 来源渠道分析
        source_stats = await self.candidate_repo.count_by_source()

        return {
            "total_candidates": total_candidates,
            "active_jobs": active_jobs,
            "funnel": funnel,
            "conversion_rates": rates,
            "avg_cycle_days": cycle_days,
            "job_progress": job_progress,
            "monthly_hires": monthly_hires,
            "source_stats": source_stats,
        }


class CandidateService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = CandidateRepository(session)
        self.log_repo = CandidateStatusLogRepository(session)

    async def list_all(
        self, *, job_requirement_id: UUID | None = None, status: str | None = None,
        keyword: str | None = None, candidate_type: str | None = None,
        departments: list[str] | None = None, reviewer: str | None = None,
        page: int = 1, page_size: int = 100,
    ) -> tuple[list[Candidate], int]:
        return await self.repo.list_all(
            job_requirement_id=job_requirement_id, status=status,
            keyword=keyword, candidate_type=candidate_type,
            departments=departments, reviewer=reviewer,
            page=page, page_size=page_size,
        )

    async def get(self, candidate_id: UUID) -> Candidate:
        c = await self.repo.get_by_id(candidate_id)
        if not c:
            raise NotFoundException("候选人", str(candidate_id))
        return c

    async def ensure_accessible(self, candidate: Candidate, hr_scope: "HrAccessContext") -> None:
        """招聘数据范围校验：非 all 范围用户仅可访问授权部门岗位下、或本人审核过的候选人。

        飞书审核卡片深链直达候选人详情，审核人（含历史审核人）命中即放行。
        """
        if hr_scope.is_unrestricted:
            return
        if hr_scope.scoped_departments:
            if candidate.department in hr_scope.scoped_departments:
                return
            if candidate.job_requirement_id:
                jd = await JobRequirementRepository(self.repo.session).get_by_id(candidate.job_requirement_id)
                if jd and jd.department in hr_scope.scoped_departments:
                    return
        if await CandidateReviewRepository(self.repo.session).exists_reviewer(
            candidate.id, hr_scope.user.name,
        ):
            return
        raise ForbiddenException("数据范围限制：仅可访问本部门岗位或您审核的候选人")

    async def create(self, data: CandidateCreate, operator: str | None = None) -> Candidate:
        c = Candidate(**data.model_dump())
        result = await self.repo.create(c)
        # 记录初始状态
        self.repo.session.add(CandidateStatusLog(
            candidate_id=result.id, from_status=None, to_status=result.status,
            remark="创建候选人", operator=operator,
        ))
        await self.repo.session.flush()
        return result

    async def update(self, candidate_id: UUID, data: CandidateUpdate) -> Candidate:
        c = await self.get(candidate_id)
        for k, v in data.model_dump(exclude_unset=True).items():
            setattr(c, k, v)
        return await self.repo.update(c)

    async def delete(self, candidate_id: UUID) -> None:
        c = await self.get(candidate_id)
        if c.status == "已入职":
            raise ValueError("已入职候选人不可删除（已生成员工档案与入职记录），如需处理请走离职流程")
        await self.repo.soft_delete(c.id)

    async def transition_status(
        self, candidate_id: UUID, new_status: str, remark: str | None = None,
        operator: str | None = None,
    ) -> Candidate:
        c = await self.get(candidate_id)
        allowed = _CANDIDATE_TRANSITIONS.get(c.status, set())
        if new_status not in allowed:
            raise ValueError(f"不允许从「{c.status}」变更为「{new_status}」")
        old_status = c.status
        c.status = new_status
        result = await self.repo.update(c)
        self.repo.session.add(CandidateStatusLog(
            candidate_id=result.id, from_status=old_status, to_status=new_status,
            remark=remark, operator=operator,
        ))
        await self.repo.session.flush()
        return result

    async def get_status_logs(self, candidate_id: UUID) -> list[CandidateStatusLog]:
        return await self.log_repo.list_by_candidate(candidate_id)

    async def onboard(self, candidate_id: UUID, operator: str | None = None) -> tuple[Candidate, OnboardingRecord, str]:
        """候选人入职：校验状态、生成工号、创建入职记录、更新岗位需求 hired_count。"""
        import uuid as _uuid
        from datetime import date as date_type

        from app.modules.hr.models import OnboardingRecord
        from app.modules.hr.repository import (
            CandidateRepository,
            JobRequirementRepository,
        )
        from app.modules.hr.schemas import CandidateUpdate

        # SELECT FOR UPDATE 防止并发入职
        candidate_repo = CandidateRepository(self.repo.session)
        c = await candidate_repo.get_by_id_for_update(candidate_id)
        if not c:
            raise NotFoundException("候选人", str(candidate_id))
        if c.status != "待入职审批":
            raise ValueError("候选人状态必须为「待入职审批」才能入职（请先通过入职审批）")

        # 生成工号
        emp_no = f"ZP{date_type.today().strftime('%y%m%d')}{str(_uuid.uuid4())[:4].upper()}"

        onboarding = OnboardingRecord(
            employee_number=emp_no,
            name=c.name or "",
            department=c.department or "未分配",
            position=c.position or "未分配",
            hire_date=date_type.today(),
            phone=c.phone,
            email=c.email,
            education=c.education,
            school=c.school,
            major=c.major,
            is_employed="是",
            source="recruitment",
        )
        self.repo.session.add(onboarding)
        await self.repo.session.flush()

        # 与 create_employee 副作用对齐：同步建员工档案 + 培训台账页 +
        # 培训名单行，否则招聘入职者游离于培训名单/台账体系外
        #（HR 后续在员工总台账正式建档时可按工号合并）
        # 字段带出：候选人档案已有的基本信息（性别/毕业时间等）随入职落档，
        # 避免入职后档案大面积空缺等员工自填补录；candidate_id 回链供溯源
        employee = Employee(
            employee_number=emp_no,
            name=c.name or "",
            department=c.department or "未分配",
            position=c.position or "未分配",
            hire_date=date_type.today(),
            phone=c.phone,
            gender=c.gender,
            education=c.education,
            school=c.school,
            major=c.major,
            graduation_date=c.graduation_date,
            candidate_id=candidate_id,
            status="在职",
        )
        self.repo.session.add(employee)
        await self.repo.session.flush()
        employee_service = EmployeeService(self.repo.session)
        await employee_service._sync_employee_training(employee)
        await employee_service._ensure_roster_for_new_employee(employee)

        # 自动创建入职子任务
        task_types = [
            ("体检确认", 0), ("资料审核", 1), ("合同签署", 2), ("入职培训", 3),
        ]
        for task_type, sort_order in task_types:
            task = OnboardingTask(
                candidate_id=candidate_id,
                task_type=task_type,
                sort_order=sort_order,
                status="待完成",
            )
            self.repo.session.add(task)
        await self.repo.session.flush()

        # 更新候选人状态（update() 不写状态日志，此处显式补记，
        # 供月度入职统计与招聘周期计算取事件时间）
        await self.update(candidate_id, CandidateUpdate(status="已入职", offer_status="已接受"))
        self.repo.session.add(CandidateStatusLog(
            candidate_id=candidate_id, from_status="待入职审批", to_status="已入职",
            remark=f"一键入职，工号 {emp_no}", operator=operator,
        ))

        # 更新岗位需求 hired_count
        if c.job_requirement_id:
            jd_repo = JobRequirementRepository(self.repo.session)
            await jd_repo.increment_hired_count(c.job_requirement_id)

        # UPDATE 后 re-fetch，确保返回最新状态
        c = await candidate_repo.get_by_id(candidate_id) or c

        return c, onboarding, emp_no

    async def onboard_and_commit(
        self, candidate_id: UUID, *, operator: str,
    ) -> tuple[OnboardingRecord, str]:
        """一键入职并提交事务；返回 (入职记录, 新员工工号)。

        候选人不存在抛 NotFoundException，状态不允许入职抛 ValueError（由路由映射为 404 / 400）。
        """
        _, onboarding, emp_no = await self.onboard(candidate_id, operator=operator)
        await self.repo.session.commit()
        return onboarding, emp_no

    async def start_info_collection(self, emp_no: str, *, operator: str) -> tuple[bool, str]:
        """入职落库后，自动给新员工飞书发信息收集表单。

        独立事务，失败不影响已提交的入职结果；返回 (表单是否已发送, 未发送原因)。
        """
        from app.modules.hr.repository.employee import EmployeeRepository
        from app.modules.hr.service.employee_info_collection import create_collections

        session = self.repo.session
        emp = await EmployeeRepository(session).get_by_employee_number(emp_no)
        info_sent, info_note = False, "未发起"
        if emp is not None:
            result = await create_collections(session, [emp.id], operator=operator)
            if result["created"] > 0:
                info_sent, info_note = True, "已发送"
            else:
                info_note = result["skipped"][0]["reason"] if result["skipped"] else "未发起"

        return info_sent, info_note


class OnboardingTaskService:
    """入职子任务管理"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_by_candidate(self, candidate_id: UUID) -> list[OnboardingTask]:
        from sqlalchemy import select as _select
        result = await self.session.execute(
            _select(OnboardingTask)
            .where(OnboardingTask.candidate_id == candidate_id, OnboardingTask.is_deleted == False)  # noqa: E712
            .order_by(OnboardingTask.sort_order)
        )
        return list(result.scalars().all())

    async def update(self, task_id: UUID, data: dict[str, Any], candidate_id: UUID) -> OnboardingTask:
        result = await self.session.execute(
            select(OnboardingTask).where(OnboardingTask.id == task_id, OnboardingTask.is_deleted == False)  # noqa: E712
        )
        task = result.scalar_one_or_none()
        if not task:
            raise NotFoundException("入职任务", str(task_id))
        # 任务必须归属路径中的候选人，防止把任务挪到别的候选人名下
        if task.candidate_id != candidate_id:
            raise NotFoundException("入职任务", str(task_id))
        # 字段白名单：只允许更新状态/完成人/备注，防客户端覆盖归属等内部字段
        allowed = {"status", "completed_by", "notes"}
        for k, v in data.items():
            if k not in allowed:
                continue
            setattr(task, k, v)
        if data.get("status") == "已完成" and not task.completed_at:
            task.completed_at = datetime.now()
        await self.session.flush()
        return task


class InterviewFeedbackService:
    """人工面试评价：每场面试一条，重复提交覆盖更新。"""

    def __init__(self, session: AsyncSession) -> None:
        self.repo = InterviewFeedbackRepository(session)

    async def get_by_interview(self, interview_id: UUID) -> InterviewFeedback | None:
        return await self.repo.get_by_interview(interview_id)

    async def upsert(
        self, interview_id: UUID, data: InterviewFeedbackIn, operator: UUID | None = None,
    ) -> InterviewFeedback:
        interview = await InterviewRepository(self.repo.session).get_by_id(interview_id)
        if not interview:
            raise NotFoundException("面试记录", str(interview_id))
        if data.result not in ("通过", "待定", "不通过"):
            raise AppException(status_code=400, message="面试结论仅支持：通过/待定/不通过")

        dimensions = [d.model_dump() for d in data.dimensions]
        existing = await self.repo.get_by_interview(interview_id)
        if existing:
            existing.evaluator = data.evaluator
            existing.dimensions = dimensions
            existing.overall_comment = data.overall_comment
            existing.result = data.result
            existing.updated_by = operator
            await self.repo.session.flush()
            # UPDATE 后 re-fetch（铁律：flush 不回填 updated_at，避免懒加载）
            r = await self.repo.session.execute(
                select(InterviewFeedback).where(InterviewFeedback.id == existing.id)
            )
            return r.scalar_one()

        fb = InterviewFeedback(
            interview_id=interview_id,
            candidate_id=interview.candidate_id,
            evaluator=data.evaluator,
            dimensions=dimensions,
            overall_comment=data.overall_comment,
            result=data.result,
            created_by=operator,
        )
        self.repo.session.add(fb)
        await self.repo.session.flush()
        return fb
