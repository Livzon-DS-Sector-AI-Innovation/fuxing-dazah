"""候选人审核服务：推送审核、审批决定、推进入职。"""

import logging
from datetime import datetime
from typing import TypedDict
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundException
from app.modules.hr.models.recruitment import (
    Candidate,
    CandidateReview,
    CandidateStatusLog,
    JobRequirement,
)
from app.modules.hr.repository.recruitment import (
    CandidateRepository,
    CandidateReviewRepository,
    JobRequirementRepository,
)
from app.modules.hr.service.recruitment import _CANDIDATE_TRANSITIONS

logger = logging.getLogger(__name__)


class PendingReviewRow(TypedDict):
    """待审列表行：审核记录 + 候选人 + 关联岗位需求（未关联时为 None）。"""
    review: CandidateReview
    candidate: Candidate
    job_requirement: JobRequirement | None


class CandidateReviewService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = CandidateReviewRepository(session)
        self.candidate_repo = CandidateRepository(session)
        self.jd_repo = JobRequirementRepository(session)

    async def list_pending(self, *, reviewer: str | None = None) -> list[PendingReviewRow]:
        reviews = await self.repo.list_pending(reviewer=reviewer)
        # 批量预取候选人 + 岗位需求，避免 N+1
        candidate_ids = [rv.candidate_id for rv in reviews]
        jd_ids = [rv.job_requirement_id for rv in reviews if rv.job_requirement_id]
        candidate_map: dict[UUID, Candidate] = {}
        jd_map: dict[UUID, JobRequirement] = {}
        if candidate_ids:
            candidates = await self.candidate_repo.get_by_ids(candidate_ids)
            candidate_map = {c.id: c for c in candidates}
        if jd_ids:
            jds = await self.jd_repo.get_by_ids(jd_ids)
            jd_map = {j.id: j for j in jds}
        result: list[PendingReviewRow] = []
        for rv in reviews:
            c = candidate_map.get(rv.candidate_id)
            if not c:
                continue
            result.append({
                "review": rv,
                "candidate": c,
                "job_requirement": jd_map.get(rv.job_requirement_id) if rv.job_requirement_id else None,
            })
        return result

    async def push(
        self, candidate_id: UUID, pushed_by: str, push_note: str | None = None,
        reviewer: str | None = None, operator: str | None = None,
    ) -> CandidateReview:
        c = await self.candidate_repo.get_by_id(candidate_id)
        if not c:
            raise NotFoundException("候选人", str(candidate_id))
        if not c.job_requirement_id:
            raise ValueError("该候选人未关联岗位需求，无法推送审核")

        jd = await self.jd_repo.get_by_id(c.job_requirement_id)
        # 优先用传入的 reviewer，其次用岗位负责人，最后报错
        final_reviewer = reviewer or (jd.owner if jd and jd.owner else None)
        if not final_reviewer:
            raise ValueError("请填写审核人姓名，或为岗位需求设置负责人")

        # 状态机校验：走 _CANDIDATE_TRANSITIONS，防止「已面试/录用中」等
        # 后段状态直接回推部门审核（旧逻辑只挡了三个终态）
        if "待部门审核" not in _CANDIDATE_TRANSITIONS.get(c.status, set()):
            raise ValueError(f"候选人状态为「{c.status}」，无法推送审核")

        rv = CandidateReview(
            candidate_id=candidate_id,
            job_requirement_id=c.job_requirement_id,
            pushed_by=pushed_by,
            push_note=push_note,
            reviewer=final_reviewer,
            status="待审核",
        )
        result = await self.repo.create(rv)

        # 候选人状态流转
        old_status = c.status
        c.status = "待部门审核"
        await self.candidate_repo.update(c)
        self.candidate_repo.session.add(CandidateStatusLog(
            candidate_id=candidate_id,
            from_status=old_status,
            to_status="待部门审核",
            remark=f"推送至{final_reviewer}审核",
            operator=operator or pushed_by,
        ))

        # 发送飞书消息卡片给审核人
        await self._send_review_card(result, c, jd, push_note)

        return result

    async def find_pending_review_id(self, candidate_id: UUID) -> UUID:
        """按候选人查找待审核记录的ID（用于审核决策时自动查找）。"""
        rv = await self.repo.get_by_candidate(candidate_id)
        if not rv:
            raise ValueError("未找到审核记录")
        if rv.status != "待审核":
            raise ValueError("该审核已处理")
        return rv.id

    async def decide(
        self, review_id: UUID, decision: str, review_comment: str | None = None,
        operator: str | None = None,
    ) -> CandidateReview:
        rv = await self.repo.get_by_id(review_id)
        if not rv:
            raise NotFoundException("审核记录", str(review_id))
        if rv.status != "待审核":
            raise ValueError("该审核已处理")

        # 先校验候选人状态，再落库审核结果——避免校验失败时审核记录已被
        # flush 且随路由 commit（候选人卡死、审核无法重做）
        is_onboarding = rv.review_type == "入职审批"
        c = await self.candidate_repo.get_by_id(rv.candidate_id)
        new_status: str | None = None
        if c:
            if is_onboarding:
                if c.status != "待入职审批":
                    raise ValueError(f"候选人状态为「{c.status}」，与入职审批不匹配")
                # 同意后保持「待入职审批」：实际入职由 HR 执行 onboard()
                # （创建入职记录/工号/子任务），避免状态直接跳「已入职」导致入职链断裂
                new_status = None if decision == "已同意" else "已录用"
            else:
                if c.status not in ("待部门审核", "面试中"):
                    raise ValueError(f"候选人状态为「{c.status}」，与当前审核不匹配，无法更新状态")
                new_status = "面试中" if decision == "已同意" else "已拒绝"

        rv.status = decision
        rv.review_comment = review_comment
        rv.reviewed_at = datetime.now()
        result = await self.repo.update(rv)

        # 候选人状态更新
        if c and new_status:
            old_status = c.status
            c.status = new_status
            await self.candidate_repo.update(c)
            self.candidate_repo.session.add(CandidateStatusLog(
                candidate_id=c.id,
                from_status=old_status,
                to_status=new_status,
                remark=f"审核人{decision}" + (f"：{review_comment}" if review_comment else ""),
                operator=operator or rv.reviewer,
            ))

        # 通知HR审核结果
        if rv.pushed_by:
            await self._send_decision_notification(result, c, decision, review_comment)

        return result

    async def _send_review_card(self, review: CandidateReview, candidate: Candidate, jd: JobRequirement | None, push_note: str | None) -> None:
        """发送飞书消息卡片给审核人"""
        try:
            from app.modules.hr.feishu_review_service import send_review_card
            await send_review_card(review, candidate, jd, push_note)
        except Exception as e:
            logger.warning(f"发送飞书审核卡片失败: {e}")

    async def push_onboarding(
        self, candidate_id: UUID, pushed_by: str, push_note: str | None = None,
        reviewer: str | None = None, operator: str | None = None,
    ) -> CandidateReview:
        """发起入职审批"""
        c = await self.candidate_repo.get_by_id(candidate_id)
        if not c:
            raise NotFoundException("候选人", str(candidate_id))
        if c.status != "已录用":
            raise ValueError(f"候选人状态必须为「已录用」才能发起入职审批，当前状态：「{c.status}」")

        # 审批人优先级：显式指定 > 岗位负责人 > 发起人
        final_reviewer = reviewer
        if not final_reviewer and c.job_requirement_id:
            jd = await self.jd_repo.get_by_id(c.job_requirement_id)
            if jd and jd.owner:
                final_reviewer = jd.owner
        if not final_reviewer:
            final_reviewer = pushed_by

        rv = CandidateReview(
            candidate_id=candidate_id,
            job_requirement_id=c.job_requirement_id,
            pushed_by=pushed_by,
            push_note=push_note,
            reviewer=final_reviewer,
            status="待审核",
            review_type="入职审批",
        )
        result = await self.repo.create(rv)

        old_status = c.status
        c.status = "待入职审批"
        await self.candidate_repo.update(c)
        self.candidate_repo.session.add(CandidateStatusLog(
            candidate_id=candidate_id,
            from_status=old_status,
            to_status="待入职审批",
            remark=f"发起入职审批，审批人：{final_reviewer}",
            operator=operator or pushed_by,
        ))

        # 通知审批人（与部门审核 push 行为一致）
        jd = await self.jd_repo.get_by_id(c.job_requirement_id) if c.job_requirement_id else None
        await self._send_review_card(result, c, jd, push_note)

        return result

    async def _send_decision_notification(self, review: CandidateReview, candidate: Candidate | None, decision: str, comment: str | None) -> None:
        """通知HR审核结果"""
        try:
            from app.modules.hr.feishu_review_service import send_decision_notification
            await send_decision_notification(review, candidate, decision, comment)
        except Exception as e:
            logger.warning(f"发送飞书审核通知失败: {e}")
