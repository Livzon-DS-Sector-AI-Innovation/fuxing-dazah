"""招聘域数据访问。"""

from collections.abc import Iterable
from datetime import date, time
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, and_, desc, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models.organization import HrDepartment, HrPosition
from app.modules.hr.models.recruitment import (
    Candidate,
    CandidateAiEvaluation,
    CandidateAnalysisReport,
    CandidateReview,
    CandidateStatusLog,
    Interview,
    InterviewFeedback,
    JobRequirement,
)


class JobRequirementRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_all(
        self, *, status: str | None = None, departments: list[str] | None = None,
    ) -> list[JobRequirement]:
        stmt = select(JobRequirement).where(JobRequirement.is_deleted.is_(False))
        if status:
            stmt = stmt.where(JobRequirement.status == status)
        # 数据范围收敛（用人部门视角）：只看授权部门下的岗位需求
        if departments is not None:
            stmt = stmt.where(JobRequirement.department.in_(departments))
        stmt = stmt.order_by(desc(JobRequirement.created_at))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_by_id(self, req_id: UUID) -> JobRequirement | None:
        result = await self.session.execute(
            select(JobRequirement).where(JobRequirement.id == req_id, JobRequirement.is_deleted.is_(False))
        )
        return result.scalar_one_or_none()

    async def get_by_ids(self, req_ids: list[UUID]) -> list[JobRequirement]:
        """批量按ID查询岗位需求。"""
        if not req_ids:
            return []
        result = await self.session.execute(
            select(JobRequirement).where(JobRequirement.id.in_(req_ids), JobRequirement.is_deleted.is_(False))
        )
        return list(result.scalars().all())

    async def create(self, req: JobRequirement) -> JobRequirement:
        self.session.add(req)
        await self.session.flush()
        return req

    async def update(self, req: JobRequirement) -> JobRequirement:
        await self.session.flush()
        result = await self.session.execute(select(JobRequirement).where(JobRequirement.id == req.id))
        return result.scalar_one()

    async def soft_delete_with_candidates(self, req_id: UUID) -> dict[str, int]:
        """级联软删岗位及其名下候选人。

        已入职候选人不清理——已生成员工档案与入职记录，需留作员工来源溯源。
        返回 {candidates_removed, kept_hired} 供接口回显。
        """
        rows = list((await self.session.execute(
            select(Candidate).where(
                Candidate.job_requirement_id == req_id,
                Candidate.is_deleted.is_(False),
            )
        )).scalars().all())
        kept_hired = [c for c in rows if c.status == "已入职"]
        removed = [c for c in rows if c.status != "已入职"]
        if removed:
            await self.session.execute(
                update(Candidate).where(Candidate.id.in_([c.id for c in removed])).values(is_deleted=True)
            )
        await self.session.execute(text("UPDATE hr.job_requirements SET is_deleted = true WHERE id = :id"), {"id": req_id})
        await self.session.flush()
        return {"candidates_removed": len(removed), "kept_hired": len(kept_hired)}

    async def increment_hired_count(self, req_id: UUID) -> None:
        await self.session.execute(text("UPDATE hr.job_requirements SET hired_count = hired_count + 1 WHERE id = :id"), {"id": req_id})
        await self.session.flush()

    async def count_active(self) -> int:
        result = await self.session.execute(
            select(func.count()).select_from(JobRequirement).where(
                JobRequirement.is_deleted.is_(False), JobRequirement.status == "招聘中"
            )
        )
        return result.scalar() or 0


def _has_recruitment_info() -> ColumnElement[bool]:
    """岗位是否已配置招聘岗位信息（岗位职责或任职要求任一有内容）。"""
    return or_(
        func.coalesce(HrPosition.recruitment_duties, "") != "",
        func.coalesce(HrPosition.recruitment_requirements, "") != "",
    )


class RecruitmentPositionInfoRepository:
    """招聘岗位信息：存放在 hr.positions 上的岗位职责 / 任职要求（每个岗位一份）。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_positions(
        self, *, departments: list[str] | None = None, keyword: str | None = None,
        only_missing: bool = False,
    ) -> list[HrPosition]:
        """在用岗位列表（带招聘岗位信息），按组织架构的部门顺序排。departments=None 表示不限部门。"""
        stmt = select(HrPosition).where(HrPosition.is_deleted.is_(False))
        if departments is not None:
            stmt = stmt.where(HrPosition.department.in_(departments))
        kw = (keyword or "").strip()
        if kw:
            pattern = f"%{kw}%"
            stmt = stmt.where(or_(HrPosition.name.ilike(pattern), HrPosition.department.ilike(pattern)))
        if only_missing:
            stmt = stmt.where(~_has_recruitment_info())
        rows = list((await self.session.execute(stmt)).scalars().all())
        return await self._sort_by_org(rows)

    async def _sort_by_org(self, rows: list[HrPosition]) -> list[HrPosition]:
        """部门按组织架构顺序排（同「岗位管理」页），只在岗位表里出现的历史部门名排在最后。"""
        departments = (await self.session.execute(
            select(HrDepartment.name)
            .where(HrDepartment.is_deleted.is_(False))
            .order_by(HrDepartment.created_at, HrDepartment.id)
        )).scalars().all()
        rank = {name: index for index, name in enumerate(departments)}
        return sorted(rows, key=lambda p: (rank.get(p.department, len(rank)), p.sort_order, p.name))

    async def get_by_id(self, position_id: UUID) -> HrPosition | None:
        return (await self.session.execute(
            select(HrPosition).where(HrPosition.id == position_id, HrPosition.is_deleted.is_(False))
        )).scalar_one_or_none()

    async def get_by_name(self, department: str, position_name: str) -> HrPosition | None:
        """按（部门, 岗位名）取在用岗位；同部门同名有多行时取最新的一条。"""
        return (await self.session.execute(
            select(HrPosition)
            .where(
                HrPosition.department == department,
                HrPosition.name == position_name,
                HrPosition.is_deleted.is_(False),
            )
            .order_by(HrPosition.created_at.desc().nulls_last())
            .limit(1)
        )).scalar_one_or_none()

    async def refresh(self, position: HrPosition) -> HrPosition | None:
        """保存后重新读取：UPDATE 不会把 onupdate 的 updated_at 回填到内存对象，要用库里的行覆盖。"""
        return (await self.session.execute(
            select(HrPosition)
            .where(HrPosition.id == position.id, HrPosition.is_deleted.is_(False))
            .execution_options(populate_existing=True)
        )).scalar_one_or_none()

    async def get_user_names(self, user_ids: Iterable[UUID]) -> dict[UUID, str]:
        """批量解析用户姓名（identity.users），用于显示「最后修改人」。"""
        ids = set(user_ids)
        if not ids:
            return {}
        from app.platform.identity.models import User

        pairs = (
            await self.session.execute(select(User.id, User.name).where(User.id.in_(ids)))
        ).all()
        return {uid: name for uid, name in pairs}


class CandidateRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_all(
        self, *, job_requirement_id: UUID | None = None, status: str | None = None,
        keyword: str | None = None, candidate_type: str | None = None,
        departments: list[str] | None = None, reviewer: str | None = None,
        page: int = 1, page_size: int = 100,
    ) -> tuple[list[Candidate], int]:
        stmt = select(Candidate).where(Candidate.is_deleted.is_(False))
        if job_requirement_id:
            stmt = stmt.where(Candidate.job_requirement_id == job_requirement_id)
        if status:
            stmt = stmt.where(Candidate.status == status)
        if candidate_type:
            stmt = stmt.where(Candidate.candidate_type == candidate_type)
        if keyword:
            stmt = stmt.where(or_(
                Candidate.name.ilike(f"%{keyword}%"),
                Candidate.phone.ilike(f"%{keyword}%"),
            ))
        # 数据范围收敛（用人部门视角）：授权部门岗位下的候选人 ∪ 本人任审核人的候选人。
        # departments 传空列表（self_only 等无部门范围）时仅剩 reviewer 条件。
        scope_conds = []
        if departments:
            dept_jd_ids = select(JobRequirement.id).where(
                JobRequirement.department.in_(departments),
                JobRequirement.is_deleted.is_(False),
            )
            scope_conds.append(or_(
                Candidate.department.in_(departments),
                Candidate.job_requirement_id.in_(dept_jd_ids),
            ))
        if reviewer:
            reviewed_ids = select(CandidateReview.candidate_id).where(
                CandidateReview.reviewer == reviewer,
                CandidateReview.is_deleted.is_(False),
            )
            scope_conds.append(Candidate.id.in_(reviewed_ids))
        if scope_conds:
            stmt = stmt.where(or_(*scope_conds))
        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = (await self.session.execute(count_stmt)).scalar() or 0
        data_stmt = stmt.order_by(desc(Candidate.created_at)).offset((page - 1) * page_size).limit(page_size)
        return list((await self.session.execute(data_stmt)).scalars().all()), total

    async def get_by_id(self, candidate_id: UUID) -> Candidate | None:
        result = await self.session.execute(
            select(Candidate).where(Candidate.id == candidate_id, Candidate.is_deleted.is_(False))
        )
        return result.scalar_one_or_none()

    async def get_by_ids(self, candidate_ids: list[UUID]) -> list[Candidate]:
        """批量按ID查询候选人。"""
        if not candidate_ids:
            return []
        result = await self.session.execute(
            select(Candidate).where(Candidate.id.in_(candidate_ids), Candidate.is_deleted.is_(False))
        )
        return list(result.scalars().all())

    async def create(self, candidate: Candidate) -> Candidate:
        self.session.add(candidate)
        await self.session.flush()
        return candidate

    async def update(self, candidate: Candidate) -> Candidate:
        await self.session.flush()
        result = await self.session.execute(select(Candidate).where(Candidate.id == candidate.id))
        return result.scalar_one()

    async def soft_delete(self, candidate_id: UUID) -> None:
        await self.session.execute(text("UPDATE hr.candidates SET is_deleted = true WHERE id = :id"), {"id": candidate_id})
        await self.session.flush()

    async def count_by_status(self, status: str) -> int:
        result = await self.session.execute(
            select(func.count()).select_from(Candidate).where(Candidate.status == status, Candidate.is_deleted.is_(False))
        )
        return result.scalar() or 0

    async def count_group_by_status(self) -> dict[str, int]:
        """一次查询返回各状态的候选人数量。"""
        result = await self.session.execute(
            select(Candidate.status, func.count())
            .where(Candidate.is_deleted.is_(False))
            .group_by(Candidate.status)
        )
        return {row[0]: row[1] for row in result.all()}

    async def get_by_id_for_update(self, candidate_id: UUID) -> Candidate | None:
        """SELECT ... FOR UPDATE，用于并发安全的入职操作。"""
        result = await self.session.execute(
            select(Candidate).where(Candidate.id == candidate_id, Candidate.is_deleted.is_(False))
            .with_for_update()
        )
        return result.scalar_one_or_none()

    async def count_total(self) -> int:
        result = await self.session.execute(
            select(func.count()).select_from(Candidate).where(Candidate.is_deleted.is_(False))
        )
        return result.scalar() or 0

    async def count_monthly_hires(self, months: int = 12) -> list[dict[str, int]]:
        """统计近N个月每月入职人数。

        入职时间取「状态变更为已入职」的状态日志时间（备注/简历编辑不再干扰统计）；
        无日志的历史数据回退用 updated_at。
        """
        from datetime import timedelta
        cutoff = date.today() - timedelta(days=months * 31)
        hired_at = (
            select(
                CandidateStatusLog.candidate_id,
                func.min(CandidateStatusLog.created_at).label("hired_at"),
            )
            .where(
                CandidateStatusLog.to_status == "已入职",
                CandidateStatusLog.is_deleted == False,  # noqa: E712
            )
            .group_by(CandidateStatusLog.candidate_id)
            .subquery()
        )
        event_time = func.coalesce(hired_at.c.hired_at, Candidate.updated_at)
        stmt = (
            select(
                func.extract('year', event_time).label('year'),
                func.extract('month', event_time).label('month'),
                func.count().label('count'),
            )
            .select_from(Candidate)
            .outerjoin(hired_at, hired_at.c.candidate_id == Candidate.id)
            .where(
                Candidate.status == '已入职',
                Candidate.is_deleted == False,  # noqa: E712
                event_time >= cutoff,
            )
            .group_by(func.extract('year', event_time), func.extract('month', event_time))
            .order_by(func.extract('year', event_time), func.extract('month', event_time))
        )
        result = await self.session.execute(stmt)
        return [
            # count 用 _mapping 取值：Row.count 的类型标注是 tuple.count（namedtuple 协议），
            # 运行时属性访问返回的才是列值
            {"year": int(r.year), "month": int(r.month), "count": r._mapping["count"]}
            for r in result.all()
        ]

    async def count_by_source(self) -> list[dict[str, Any]]:
        """按简历来源统计候选人数量。"""
        stmt = (
            select(Candidate.source, func.count().label('count'))
            .where(Candidate.is_deleted == False, Candidate.source.isnot(None), Candidate.source != '')  # noqa: E712
            .group_by(Candidate.source)
            .order_by(func.count().desc())
        )
        result = await self.session.execute(stmt)
        return [{"source": r.source, "count": r.count} for r in result.all()]

    async def count_reached_by_status(self, pipeline: list[str]) -> dict[str, int]:
        """按「曾到达」口径统计各阶段人数（状态日志 UNION 当前状态）。

        存量口径在人员向下游流动后分母会失真，相邻相比可能 >100%；
        日志 UNION 当前状态兜底历史数据。
        """
        log_reach = select(
            CandidateStatusLog.to_status.label("st"),
            CandidateStatusLog.candidate_id.label("cid"),
        ).where(
            CandidateStatusLog.to_status.in_(pipeline),
            CandidateStatusLog.is_deleted == False,  # noqa: E712
        )
        cur_reach = select(
            Candidate.status.label("st"),
            Candidate.id.label("cid"),
        ).where(
            Candidate.status.in_(pipeline),
            Candidate.is_deleted == False,  # noqa: E712
        )
        reached_query = log_reach.union(cur_reach)
        reached_rows = (await self.session.execute(
            select(reached_query.c.st, func.count(func.distinct(reached_query.c.cid)))
            .group_by(reached_query.c.st)
        )).all()
        return {row[0]: row[1] for row in reached_rows}

    async def avg_hire_cycle_days(self) -> float | None:
        """平均招聘周期（天）：创建 → 状态日志的「已入职」事件时间。

        updated_at 会被改备注/AI 回写等任意编辑刷新，口径失真；
        无日志的历史数据回退 updated_at。
        """
        hired_at_sq = (
            select(
                CandidateStatusLog.candidate_id,
                func.min(CandidateStatusLog.created_at).label("hired_at"),
            ).where(
                CandidateStatusLog.to_status == "已入职",
                CandidateStatusLog.is_deleted == False,  # noqa: E712
            ).group_by(CandidateStatusLog.candidate_id)
        ).subquery()
        cycle_result = (await self.session.execute(
            select(func.avg(
                func.extract(
                    "epoch",
                    func.coalesce(hired_at_sq.c.hired_at, Candidate.updated_at) - Candidate.created_at,
                ) / 86400
            ))
            .join(hired_at_sq, hired_at_sq.c.candidate_id == Candidate.id, isouter=True)
            .where(Candidate.status == "已入职", Candidate.is_deleted == False)  # noqa: E712
        )).scalar()
        return round(float(cycle_result), 1) if cycle_result else None


class InterviewRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_by_candidate(self, candidate_id: UUID) -> list[Interview]:
        result = await self.session.execute(
            select(Interview).where(Interview.candidate_id == candidate_id, Interview.is_deleted.is_(False))
            .order_by(desc(Interview.interview_date))
        )
        return list(result.scalars().all())

    async def list_by_candidate_ids(self, candidate_ids: list[UUID]) -> dict[UUID, list[Interview]]:
        """批量查询多个候选人的面试记录。"""
        if not candidate_ids:
            return {}
        result = await self.session.execute(
            select(Interview).where(Interview.candidate_id.in_(candidate_ids), Interview.is_deleted.is_(False))
            .order_by(desc(Interview.interview_date))
        )
        by_candidate: dict[UUID, list[Interview]] = {}
        for iv in result.scalars().all():
            by_candidate.setdefault(iv.candidate_id, []).append(iv)
        return by_candidate

    async def get_by_id(self, interview_id: UUID) -> Interview | None:
        result = await self.session.execute(
            select(Interview).where(Interview.id == interview_id, Interview.is_deleted.is_(False))
        )
        return result.scalar_one_or_none()

    async def find_time_conflicts(
        self,
        interviewer: str,
        interview_date: date,
        start_time: time,
        end_time: time,
        exclude_id: UUID | None = None,
    ) -> list[Interview]:
        """查同面试官同日时段重叠的未取消面试（双方起止时间齐全才参与判定）。"""
        stmt = select(Interview).where(
            Interview.is_deleted.is_(False),
            Interview.interviewer == interviewer,
            Interview.interview_date == interview_date,
            Interview.status != "已取消",
            Interview.start_time.isnot(None),
            Interview.end_time.isnot(None),
            # 区间重叠：起点早于对方结束 且 结点晚于对方开始（端点相接不算冲突）
            Interview.start_time < end_time,
            Interview.end_time > start_time,
        )
        if exclude_id is not None:
            stmt = stmt.where(Interview.id != exclude_id)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def search_overview(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        candidate_name: str | None = None,
        status: str | None = None,
        candidate_id: UUID | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[tuple[Interview, str | None, str | None, InterviewFeedback | None, CandidateAnalysisReport | None]], int]:
        """跨候选人面试总览：join 候选人姓名/岗位 + 人工评价 + AI 胜任度报告，返回 (行, 总数)。"""
        conds: list[ColumnElement[bool]] = [Interview.is_deleted.is_(False)]
        # 日期范围过滤：时间未定的面试（日期为空）始终保留——它们正需要在总览里被盯住
        if date_from or date_to:
            date_conds = []
            if date_from:
                date_conds.append(Interview.interview_date >= date_from)
            if date_to:
                date_conds.append(Interview.interview_date <= date_to)
            conds.append(or_(Interview.interview_date.is_(None), and_(*date_conds)))
        if candidate_name:
            conds.append(Candidate.name.ilike(f"%{candidate_name}%"))
        if status:
            conds.append(Interview.status == status)
        if candidate_id:
            conds.append(Interview.candidate_id == candidate_id)

        base = (
            select(
                Interview, Candidate.name, Candidate.position,
                InterviewFeedback, CandidateAnalysisReport,
            )
            .outerjoin(Candidate, Interview.candidate_id == Candidate.id)
            .outerjoin(InterviewFeedback, and_(
                InterviewFeedback.interview_id == Interview.id,
                InterviewFeedback.is_deleted.is_(False),
            ))
            .outerjoin(CandidateAnalysisReport, and_(
                CandidateAnalysisReport.interview_id == Interview.id,
                CandidateAnalysisReport.is_deleted.is_(False),
            ))
            .where(*conds)
        )
        total = (await self.session.execute(
            select(func.count()).select_from(base.subquery())
        )).scalar() or 0
        rows = (await self.session.execute(
            base.order_by(desc(Interview.interview_date), desc(Interview.start_time))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )).all()
        return [(r[0], r[1], r[2], r[3], r[4]) for r in rows], int(total)

    async def create(self, interview: Interview) -> Interview:
        self.session.add(interview)
        await self.session.flush()
        return interview

    async def update(self, interview: Interview) -> Interview:
        await self.session.flush()
        result = await self.session.execute(select(Interview).where(Interview.id == interview.id))
        return result.scalar_one()

    async def soft_delete(self, interview_id: UUID) -> None:
        """软删除（ORM 方式，随 UPDATE 触发 updated_at onupdate；取消面试已不走此方法，仅兜底保留）。"""
        iv = await self.get_by_id(interview_id)
        if iv:
            iv.is_deleted = True
            await self.session.flush()


class InterviewFeedbackRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_interview(self, interview_id: UUID) -> InterviewFeedback | None:
        result = await self.session.execute(
            select(InterviewFeedback).where(
                InterviewFeedback.interview_id == interview_id,
                InterviewFeedback.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()


class CandidateAiEvaluationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_interview(self, interview_id: UUID) -> CandidateAiEvaluation | None:
        result = await self.session.execute(
            select(CandidateAiEvaluation).where(
                CandidateAiEvaluation.interview_id == interview_id, CandidateAiEvaluation.is_deleted.is_(False)
            )
        )
        return result.scalar_one_or_none()

    async def get_by_candidate(self, candidate_id: UUID) -> CandidateAiEvaluation | None:
        result = await self.session.execute(
            select(CandidateAiEvaluation).where(
                CandidateAiEvaluation.candidate_id == candidate_id, CandidateAiEvaluation.is_deleted.is_(False)
            ).order_by(desc(CandidateAiEvaluation.created_at))
        )
        return result.scalars().first()

    async def get_by_candidate_ids(self, candidate_ids: list[UUID]) -> dict[UUID, CandidateAiEvaluation]:
        """批量查询多个候选人的AI评价（每人取最新一条）。"""
        if not candidate_ids:
            return {}
        # 使用子查询获取每个候选人最新的 evaluation
        subq = (
            select(CandidateAiEvaluation.candidate_id, func.max(CandidateAiEvaluation.created_at).label("max_created"))
            .where(CandidateAiEvaluation.candidate_id.in_(candidate_ids), CandidateAiEvaluation.is_deleted.is_(False))
            .group_by(CandidateAiEvaluation.candidate_id)
            .subquery()
        )
        result = await self.session.execute(
            select(CandidateAiEvaluation).join(
                subq,
                (CandidateAiEvaluation.candidate_id == subq.c.candidate_id)
                & (CandidateAiEvaluation.created_at == subq.c.max_created),
            )
        )
        by_candidate: dict[UUID, CandidateAiEvaluation] = {}
        for ev in result.scalars().all():
            # 同一候选人可能有多条相同时间的，取第一条
            if ev.candidate_id not in by_candidate:
                by_candidate[ev.candidate_id] = ev
        return by_candidate

    async def create(self, evaluation: CandidateAiEvaluation) -> CandidateAiEvaluation:
        self.session.add(evaluation)
        await self.session.flush()
        return evaluation

    async def update(self, evaluation: CandidateAiEvaluation) -> CandidateAiEvaluation:
        await self.session.flush()
        result = await self.session.execute(
            select(CandidateAiEvaluation).where(CandidateAiEvaluation.id == evaluation.id)
        )
        return result.scalar_one()


class CandidateReviewRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_pending(self, *, reviewer: str | None = None) -> list[CandidateReview]:
        stmt = select(CandidateReview).where(CandidateReview.is_deleted.is_(False), CandidateReview.status == "待审核")
        if reviewer:
            stmt = stmt.where(CandidateReview.reviewer == reviewer)
        stmt = stmt.order_by(desc(CandidateReview.created_at))
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_by_candidate(self, candidate_id: UUID) -> CandidateReview | None:
        result = await self.session.execute(
            select(CandidateReview).where(CandidateReview.candidate_id == candidate_id, CandidateReview.is_deleted.is_(False))
            .order_by(desc(CandidateReview.created_at))
        )
        return result.scalars().first()

    async def exists_reviewer(self, candidate_id: UUID, reviewer: str | None) -> bool:
        """该候选人是否存在指定审核人的审核记录（含已审结，用于详情访问校验）。"""
        if not reviewer:
            return False
        result = await self.session.execute(
            select(CandidateReview.id).where(
                CandidateReview.candidate_id == candidate_id,
                CandidateReview.reviewer == reviewer,
                CandidateReview.is_deleted.is_(False),
            ).limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def list_by_candidate(self, candidate_id: UUID) -> list[CandidateReview]:
        result = await self.session.execute(
            select(CandidateReview).where(CandidateReview.candidate_id == candidate_id, CandidateReview.is_deleted.is_(False))
            .order_by(desc(CandidateReview.created_at))
        )
        return list(result.scalars().all())

    async def get_by_id(self, review_id: UUID) -> CandidateReview | None:
        result = await self.session.execute(
            select(CandidateReview).where(CandidateReview.id == review_id, CandidateReview.is_deleted.is_(False))
        )
        return result.scalar_one_or_none()

    async def create(self, review: CandidateReview) -> CandidateReview:
        self.session.add(review)
        await self.session.flush()
        return review

    async def update(self, review: CandidateReview) -> CandidateReview:
        await self.session.flush()
        result = await self.session.execute(select(CandidateReview).where(CandidateReview.id == review.id))
        return result.scalar_one()


class CandidateStatusLogRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, log: CandidateStatusLog) -> CandidateStatusLog:
        self.session.add(log)
        await self.session.flush()
        return log

    async def list_by_candidate(self, candidate_id: UUID) -> list[CandidateStatusLog]:
        result = await self.session.execute(
            select(CandidateStatusLog).where(CandidateStatusLog.candidate_id == candidate_id)
            .order_by(desc(CandidateStatusLog.created_at))
        )
        return list(result.scalars().all())


class CandidateAnalysisReportRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_interview(self, interview_id: UUID) -> CandidateAnalysisReport | None:
        result = await self.session.execute(
            select(CandidateAnalysisReport).where(
                CandidateAnalysisReport.interview_id == interview_id,
                CandidateAnalysisReport.is_deleted == False,  # noqa: E712
            )
        )
        return result.scalar_one_or_none()

    async def list_by_candidate(self, candidate_id: UUID) -> list[CandidateAnalysisReport]:
        result = await self.session.execute(
            select(CandidateAnalysisReport)
            .where(
                CandidateAnalysisReport.candidate_id == candidate_id,
                CandidateAnalysisReport.is_deleted == False,  # noqa: E712
            )
            .order_by(desc(CandidateAnalysisReport.generated_at))
        )
        return list(result.scalars().all())

    async def create(self, report: CandidateAnalysisReport) -> CandidateAnalysisReport:
        self.session.add(report)
        await self.session.flush()
        return report

    async def update(self, report: CandidateAnalysisReport) -> CandidateAnalysisReport:
        await self.session.flush()
        result = await self.session.execute(
            select(CandidateAnalysisReport).where(CandidateAnalysisReport.id == report.id)
        )
        return result.scalar_one()
