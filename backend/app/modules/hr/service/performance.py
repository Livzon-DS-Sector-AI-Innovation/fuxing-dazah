"""月度绩效考核服务（含飞书通知）。"""

import logging
from datetime import UTC, datetime
from io import BytesIO
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenException
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models.performance import MonthlyPerformanceEvaluation
from app.modules.hr.models.training import DeptTrainingPersonnel
from app.modules.hr.repository.performance import PerformanceEvaluationRepository
from app.modules.hr.schemas.performance import (
    CategoryScoreBatchInput,
    PerformanceEvaluationCreate,
    PerformanceEvaluationUpdate,
    PerformanceListParams,
)
from app.modules.hr.service.notify_settings import _get_base_url, _is_notify_enabled

logger = logging.getLogger(__name__)


class PerformanceEvaluationService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.repo = PerformanceEvaluationRepository(db)

    async def list_evaluations(
        self, params: PerformanceListParams, departments: frozenset[str] | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        evals, total = await self.repo.list_evaluations(
            month=params.evaluation_month,
            department=params.department,
            status=params.status,
            departments=departments,
            page=params.page,
            page_size=params.page_size,
        )
        items = []
        for e in evals:
            items.append(self._to_response_dict(e))
        return items, total

    async def get_evaluation(self, evaluation_id: UUID) -> dict[str, Any] | None:
        e = await self.repo.get_by_id(evaluation_id)
        if e is None:
            return None
        return self._to_response_dict(e)

    async def create_evaluation(self, data: PerformanceEvaluationCreate) -> dict[str, Any]:
        existing = await self.repo.get_by_month_dept(data.evaluation_month, data.department)
        if existing:
            raise ValueError(f"部门 {data.department} 在 {data.evaluation_month} 已有考核记录")

        # 如果未提供部门负责人，从部门培训人员表拉取
        dept_head = data.department_head
        if not dept_head:
            dtp = (await self.db.execute(
                select(DeptTrainingPersonnel).where(
                    DeptTrainingPersonnel.department == data.department,
                    DeptTrainingPersonnel.is_deleted == False,  # noqa: E712
                )
            )).scalars().first()
            if dtp and dtp.department_head:
                dept_head = dtp.department_head

        evaluation = MonthlyPerformanceEvaluation(
            department=data.department,
            department_head=dept_head or "",
            evaluator_leader=data.evaluator_leader,
            evaluation_month=data.evaluation_month,
            headcount=data.headcount,
        )
        evaluation = await self.repo.create(evaluation)

        if data.items:
            await self.repo.upsert_items(evaluation.id, [
                it.model_dump() for it in data.items
            ])
        reloaded = await self.repo.get_by_id(evaluation.id)
        assert reloaded is not None
        return self._to_response_dict(reloaded)

    async def update_evaluation(
        self, evaluation_id: UUID, data: PerformanceEvaluationUpdate,
    ) -> dict[str, Any]:
        e = await self.repo.get_by_id(evaluation_id)
        if e is None:
            raise ValueError("考核记录不存在")
        if e.status not in ("draft", "self_submitted"):
            # 自评提交后进入领导评分阶段，允许继续编辑指标项（leader_score）；
            # leader_scored 终态后不可再改
            raise ValueError("仅草稿或待领导评分状态可编辑")

        if data.department_head is not None:
            e.department_head = data.department_head
        if data.evaluator_leader is not None:
            e.evaluator_leader = data.evaluator_leader
        if data.headcount is not None:
            e.headcount = data.headcount
        e = await self.repo.update(e)

        if data.items is not None:
            await self.repo.upsert_items(e.id, [
                it.model_dump() for it in data.items
            ])
        e = await self.repo.get_by_id(evaluation_id)
        assert e is not None
        return self._to_response_dict(e)

    async def submit_self(self, evaluation_id: UUID, user_name: str) -> dict[str, Any]:
        e = await self.repo.get_by_id(evaluation_id)
        if e is None:
            raise ValueError("考核记录不存在")
        if e.status != "draft":
            raise ValueError("仅草稿状态可提交自评")
        if not e.department_head:
            raise PermissionError("考核未配置部门负责人，无法提交自评")
        if user_name and user_name != e.department_head:
            raise PermissionError("仅部门负责人可提交自评")
        e.status = "self_submitted"
        e.self_submitted_at = datetime.now(UTC)
        await self.repo.update(e)
        if _is_notify_enabled():
            await self._notify_leader(e)
        refreshed = await self.repo.get_by_id(evaluation_id)
        assert refreshed is not None
        return self._to_response_dict(refreshed)

    async def submit_leader(self, evaluation_id: UUID, user_name: str | None = None) -> dict[str, Any]:
        e = await self.repo.get_by_id(evaluation_id)
        if e is None:
            raise ValueError("考核记录不存在")
        if e.status not in ("draft", "self_submitted"):
            raise ValueError("仅草稿或已自评状态可提交领导评分")
        if not e.evaluator_leader:
            raise PermissionError("考核未配置分管领导，无法提交领导评分")
        if user_name and user_name != e.evaluator_leader:
            raise PermissionError("仅分管领导可提交领导评分")
        e.status = "leader_scored"
        e.leader_submitted_at = datetime.now(UTC)
        await self.repo.update(e)
        if _is_notify_enabled():
            await self._notify_dept_head(e)
        refreshed = await self.repo.get_by_id(evaluation_id)
        assert refreshed is not None
        return self._to_response_dict(refreshed)

    async def auto_create_for_month(self, month: str, departments: list[str]) -> list[dict[str, Any]]:
        created: list[dict[str, Any]] = []
        for dept in departments:
            existing = await self.repo.get_by_month_dept(month, dept)
            if existing:
                continue
            dtp = (await self.db.execute(
                select(DeptTrainingPersonnel).where(
                    DeptTrainingPersonnel.department == dept,
                    DeptTrainingPersonnel.is_deleted == False,  # noqa: E712
                )
            )).scalars().first()
            dept_head = dtp.department_head if dtp and dtp.department_head else ""
            evaluation = MonthlyPerformanceEvaluation(
                department=dept,
                department_head=dept_head,
                evaluation_month=month,
            )
            await self.repo.create(evaluation)
            # 为每个启用的考核项目预填空评分记录
            active_cats = await self.repo.list_categories()
            for cat in active_cats:
                if cat.is_active:
                    await self.repo.upsert_category_score(
                        evaluation.id, cat.id, None, None, cat.weight,
                    )
            # 添加默认考核项目
            default_items = [
                {"category": "key_work", "indicator": "月度重点工作1", "weight": 20, "sort_order": 0},
                {"category": "key_work", "indicator": "月度重点工作2", "weight": 20, "sort_order": 1},
                {"category": "key_work", "indicator": "月度重点工作3", "weight": 20, "sort_order": 2},
                {"category": "routine_work", "indicator": "月度常规工作", "weight": 30, "sort_order": 3},
                {"category": "reward_penalty", "indicator": "奖惩项目", "standard": "造成重大事故可否决绩效总分；获得省级以上奖项可加分", "weight": 10, "sort_order": 4},
            ]
            await self.repo.upsert_items(evaluation.id, default_items)
            # re-fetch 避免 MissingGreenlet（items 是 lazy relationship）
            reloaded = await self.repo.get_by_id(evaluation.id)
            assert reloaded is not None
            # 通知部门负责人（测试阶段默认关闭）
            if dept_head and _is_notify_enabled():
                await self._notify_self_required(reloaded)
            created.append(self._to_response_dict(reloaded))
        # 通知所有项目负责人（仅 PERFORMANCE_NOTIFY=true 时发送）
        if created and _is_notify_enabled():
            await self._notify_evaluators(month, created)
        return created

    async def auto_create_for_scoped_month(self, month: str, hr_scope: HrAccessContext) -> list[dict[str, Any]]:
        """为授权范围内部门生成当月考核记录：先取全部未删除部门，再按数据范围收敛（已有则跳过）。"""
        depts = await self.repo.list_active_department_names()
        if not hr_scope.is_unrestricted:
            depts = [d for d in depts if d in hr_scope.scoped_departments]
        return await self.auto_create_for_month(month, list(depts))

    async def get_score_matrix(self, evaluation_id: UUID, hr_scope: HrAccessContext) -> list[dict[str, Any]]:
        """评分矩阵数据：每行带 can_edit（当前用户是否为该项目负责人/管理权限）。"""
        from app.platform.permission.deps import get_user_permissions

        # 获取考核所属部门
        ev = await self.repo.get_evaluation_by_id(evaluation_id)
        dept = ev.department if ev else ""
        perms = await get_user_permissions(str(hr_scope.user.id), self.db)
        is_manager = "hr:performance:manage" in perms
        scores = await self.repo.get_category_scores(evaluation_id)
        cats = await self.repo.list_categories()
        score_map = {s.category_id: s for s in scores}
        result = []
        for cat in cats:
            if not cat.is_active:
                continue
            # 部门权重优先，否则用项目默认权重
            dw = await self.repo.get_dept_weight(cat.id, dept)
            weight = dw.weight if dw else cat.weight
            s = score_map.get(cat.id)
            result.append({
                "id": str(s.id) if s else "",
                "evaluation_id": str(evaluation_id),
                "category_id": str(cat.id),
                "category_name": cat.name,
                "evaluator": cat.evaluator,
                "can_edit": is_manager or (bool(cat.evaluator) and cat.evaluator == hr_scope.user.name),
                "weight": weight,
                "score": s.score if s else None,
                "scored_by": s.scored_by if s else None,
                "scored_at": s.scored_at.isoformat() if s and s.scored_at else None,
            })
        return result

    async def save_category_scores(
        self, evaluation_id: UUID, payload: CategoryScoreBatchInput, hr_scope: HrAccessContext,
    ) -> None:
        """仅项目负责人（或 hr:performance:manage 权限）可保存本项目评分。

        多人评分模型：每个考核项目有独立负责人，评分对象是部门；部门×项目
        子集由 PerformanceDeptWeight 决定（有的项目 A 部门有、B 部门没有）。
        权重一律以部门权重配置为准（忽略客户端传入值）。
        保存后自动重算该考核的部门加权总分 final_score。
        """
        from app.platform.permission.deps import get_user_permissions

        ev = await self.repo.get_active_evaluation_by_id(evaluation_id)
        if not ev:
            raise HTTPException(404, "考核记录不存在")
        # 数据范围：受限用户仅可评授权部门的考核
        hr_scope.ensure_dept_writable([ev.department])

        perms = await get_user_permissions(str(hr_scope.user.id), self.db)
        is_manager = "hr:performance:manage" in perms
        category_ids = {s.category_id for s in payload.scores}
        categories = await self.repo.get_categories_by_ids(category_ids)
        cat_map = {c.id: c for c in categories}
        for s in payload.scores:
            cat = cat_map.get(s.category_id)
            if not cat:
                raise HTTPException(400, f"考核项目不存在: {s.category_id}")
            if not is_manager:
                if not cat.evaluator:
                    raise HTTPException(403, f"「{cat.name}」未配置评分人，请联系管理员")
                if cat.evaluator != hr_scope.user.name:
                    raise HTTPException(
                        403, f"「{cat.name}」由 {cat.evaluator} 负责评分，您无权提交"
                    )
            # 权重以 PerformanceDeptWeight 配置为准，忽略客户端传入的 weight
            dw = await self.repo.get_dept_weight(s.category_id, ev.department)
            weight = dw.weight if dw else cat.weight
            await self.repo.upsert_category_score(
                evaluation_id, s.category_id, s.score, hr_scope.user.name, weight,
            )
        await self._recalc_evaluation_total(evaluation_id)

    async def _recalc_evaluation_total(self, evaluation_id: UUID) -> None:
        """重算月度考核部门加权总分：Σ(权重×分数)/Σ(权重)，仅统计已评分项目。

        部门×项目子集不同（A 部门有环保项目、B 部门没有），权重即该部门该
        项目的 PerformanceDeptWeight；未评分的项目不参与计算。
        """
        rows = await self.repo.list_scored_scores(evaluation_id)
        total_weight = 0.0
        weighted_sum = 0.0
        for r in rows:
            w = float(r.weight or 0)
            if w <= 0:
                continue
            total_weight += w
            weighted_sum += w * float(r.score or 0)
        final = round(weighted_sum / total_weight, 2) if total_weight > 0 else None
        ev = await self.repo.get_evaluation_by_id(evaluation_id)
        if ev:
            ev.final_score = final
            await self.db.flush()

    async def export_report_workbook(self, month: str, hr_scope: HrAccessContext) -> BytesIO:
        """汇总报表：一个工作簿，每个考核项目一个工作表（行=部门评分明细），
        另有「部门总分」总表。适配多人评分模型：部门×项目子集各不相同。
        数据范围受限用户只导出授权部门。"""
        from openpyxl import Workbook

        # 考核主表没有员工字段（actual_department/employee_number），
        # 不能用 apply_list_scope（会 AttributeError）；按部门手动收敛
        if not hr_scope.is_unrestricted:
            if hr_scope.data_scope == "self_only":
                raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
            if not hr_scope.scoped_departments:
                raise ForbiddenException("数据范围限制：无法确定您的授权部门，请联系管理员")
        scoped = None if hr_scope.is_unrestricted else hr_scope.scoped_departments
        evs = await self.repo.list_evaluations_by_month(month, scoped)
        if not evs:
            raise HTTPException(404, f"{month} 无考核数据")
        ev_by_id = {e.id: e for e in evs}
        scores = await self.repo.list_scores_by_evaluation_ids(ev_by_id.keys())
        cats = await self.repo.list_all_categories()

        wb = Workbook()
        ws_total = wb.active
        assert ws_total is not None
        ws_total.title = "部门总分"
        ws_total.append(["部门", "部门负责人", "加权总分"])
        for ev in evs:
            ws_total.append([ev.department, ev.department_head, ev.final_score])
        for cat in cats:
            ws = wb.create_sheet(title=_safe_sheet_name(cat.name))
            ws.append(["部门", "权重%", "分数", "评分人", "评分时间"])
            for s in scores:
                if s.category_id != cat.id:
                    continue
                ev_row = ev_by_id.get(s.evaluation_id)
                ws.append([
                    ev_row.department if ev_row else "",
                    s.weight,
                    s.score,
                    s.scored_by,
                    s.scored_at.strftime("%Y-%m-%d %H:%M") if s.scored_at else "",
                ])
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf

    async def _notify_evaluators(self, month: str, evaluations: list[dict[str, Any]]) -> None:
        """通知各项目负责人：本月有 N 个部门需要评分"""
        cats = await self.repo.list_categories()
        # evaluator → list of departments
        evaluator_depts: dict[str, list[str]] = {}
        for cat in cats:
            if not cat.is_active or not cat.evaluator:
                continue
            evaluator_depts.setdefault(cat.evaluator, []).extend(
                [e["department"] for e in evaluations]
            )
        for evaluator, depts in evaluator_depts.items():
            unique_depts = list(dict.fromkeys(depts))  # 去重保序
            try:
                from app.modules.hr.feishu_review_service import (
                    _lookup_open_id,
                    _send_card,
                )
                open_id = await _lookup_open_id(evaluator)
                if open_id:
                    card = {
                        "config": {"wide_screen_mode": True},
                        "header": {"title": {"tag": "plain_text", "content": f"📋 {month} 月度考核 - 待评分"}, "template": "blue"},
                        "elements": [
                            {"tag": "markdown", "content": f"您负责的考核项目需要为 **{len(unique_depts)}** 个部门评分：\n\n" + "\n".join(f"• {d}" for d in unique_depts[:10]) + ("\n..." if len(unique_depts) > 10 else "")},
                            {"tag": "hr"},
                            *([{"tag": "action", "actions": [{"tag": "button", "text": {"tag": "plain_text", "content": "前往评分"}, "type": "primary", "url": f"{_get_base_url()}/hr/performance/score?month={month}"}]}] if _get_base_url() else []),
                        ],
                    }
                    await _send_card(open_id, card)
            except Exception as exc:
                logger.warning(f"通知项目负责人 {evaluator} 失败: {exc}")

    async def _notify_self_required(self, evaluation: MonthlyPerformanceEvaluation) -> None:
        try:
            from app.modules.hr.feishu_review_service import _lookup_open_id, _send_card
            open_id = await _lookup_open_id(evaluation.department_head)
            if open_id:
                card = {
                    "config": {"wide_screen_mode": True},
                    "header": {"title": {"tag": "plain_text", "content": "📋 月度绩效考核 - 待自评"}, "template": "blue"},
                    "elements": [
                        {"tag": "markdown", "content": f"**{evaluation.evaluation_month}** 月度绩效考核已生成，请及时完成自评。\n\n部门：{evaluation.department}\n负责人：{evaluation.department_head}"},
                        {"tag": "hr"},
                        *([{"tag": "action", "actions": [{"tag": "button", "text": {"tag": "plain_text", "content": "前往填写自评"}, "type": "primary", "url": f"{_get_base_url()}/hr/performance/{evaluation.id}"}]}] if _get_base_url() else []),
                    ],
                }
                await _send_card(open_id, card)
        except Exception as exc:
            logger.warning(f"发送绩效考核自评提醒失败: {exc}")

    async def _notify_leader(self, evaluation: MonthlyPerformanceEvaluation) -> None:
        if not evaluation.evaluator_leader:
            return
        try:
            from app.modules.hr.feishu_review_service import _lookup_open_id, _send_card
            open_id = await _lookup_open_id(evaluation.evaluator_leader)
            if open_id:
                card = {
                    "config": {"wide_screen_mode": True},
                    "header": {"title": {"tag": "plain_text", "content": "📋 月度绩效考核 - 待领导评分"}, "template": "blue"},
                    "elements": [
                        {"tag": "markdown", "content": f"**{evaluation.evaluation_month}** 部门负责人已完成自评，请进行分管领导评分。\n\n部门：{evaluation.department}\n负责人：{evaluation.department_head}"},
                        {"tag": "hr"},
                        *([{"tag": "action", "actions": [{"tag": "button", "text": {"tag": "plain_text", "content": "前往评分"}, "type": "primary", "url": f"{_get_base_url()}/hr/performance/{evaluation.id}"}]}] if _get_base_url() else []),
                    ],
                }
                await _send_card(open_id, card)
        except Exception as exc:
            logger.warning(f"发送绩效考核领导评分提醒失败: {exc}")

    async def _notify_dept_head(self, evaluation: MonthlyPerformanceEvaluation) -> None:
        try:
            from app.modules.hr.feishu_review_service import _lookup_open_id, _send_card
            open_id = await _lookup_open_id(evaluation.department_head)
            if open_id:
                card = {
                    "config": {"wide_screen_mode": True},
                    "header": {"title": {"tag": "plain_text", "content": "📋 月度绩效考核 - 领导已评分"}, "template": "green"},
                    "elements": [
                        {"tag": "markdown", "content": f"**{evaluation.evaluation_month}** 绩效考核领导评分已完成，请查看结果。\n\n部门：{evaluation.department}"},
                        {"tag": "hr"},
                        *([{"tag": "action", "actions": [{"tag": "button", "text": {"tag": "plain_text", "content": "查看考核结果"}, "type": "primary", "url": f"{_get_base_url()}/hr/performance/{evaluation.id}"}]}] if _get_base_url() else []),
                    ],
                }
                await _send_card(open_id, card)
        except Exception as exc:
            logger.warning(f"发送绩效考核结果通知失败: {exc}")

    @staticmethod
    def _to_response_dict(e: MonthlyPerformanceEvaluation) -> dict[str, Any]:
        sorted_items = sorted(e.items or [], key=lambda x: x.sort_order)
        return {
            "id": str(e.id),
            "department": e.department,
            "department_head": e.department_head,
            "evaluator_leader": e.evaluator_leader,
            "evaluation_month": e.evaluation_month,
            "headcount": e.headcount,
            "status": e.status,
            "self_submitted_at": e.self_submitted_at.isoformat() if e.self_submitted_at else None,
            "leader_submitted_at": e.leader_submitted_at.isoformat() if e.leader_submitted_at else None,
            "created_at": e.created_at.isoformat() if e.created_at else None,
            "updated_at": e.updated_at.isoformat() if e.updated_at else None,
            "items": [
                {
                    "id": str(it.id),
                    "category": it.category,
                    "indicator": it.indicator,
                    "standard": it.standard,
                    "weight": it.weight,
                    "self_score": it.self_score,
                    "leader_score": it.leader_score,
                    "final_score": it.final_score,
                    "completion": it.completion,
                    "sort_order": it.sort_order,
                }
                for it in sorted_items
            ],
        }


def _safe_sheet_name(name: str) -> str:
    """Excel 工作表名去非法字符并截断（≤31 字符）。"""
    import re as _re

    name = _re.sub(r"[\\/*?:\[\]]", "", name)[:31].strip()
    return name or "项目"
