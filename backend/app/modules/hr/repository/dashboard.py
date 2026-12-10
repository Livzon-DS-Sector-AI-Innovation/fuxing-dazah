"""人事看板统计数据访问：仪表盘全部统计 SQL（逐字搬迁自原 api/dashboard.py 路由）。"""

from collections.abc import Sequence
from datetime import date
from typing import TYPE_CHECKING, Any

from sqlalchemy import ColumnElement, func, select
from sqlalchemy import Text as SAText
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenException
from app.modules.hr.models import DepartureRecord as DepModel
from app.modules.hr.models import Employee as EmpModel
from app.modules.hr.models import (
    HeadcountPlan,
    HrIncidentRecord,
    HrPosition,
)
from app.modules.hr.models import (
    Interview as IvModel,
)
from app.modules.hr.models import (
    MonthlyPerformanceEvaluation as PerfEval,
)

if TYPE_CHECKING:
    from app.modules.hr.deps import HrAccessContext


class DashboardRepository:
    """人事看板统计查询集合：每节口径见对应方法 docstring。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ── 数据范围条件（原路由内联闭包，逻辑与异常文案逐字保留） ──
    def _scoped(self, hr_scope: "HrAccessContext") -> list[ColumnElement[bool]]:
        """数据范围过滤（未分类按实际部门归属），unrestricted 返回 []。

        self_only：按工号过滤到本人（与 apply_list_scope 语义一致）。
        部门范围解析失败时 fail-closed 抛 403，而不是放开成全公司数据。
        """
        if hr_scope.is_unrestricted:
            return []
        if hr_scope.data_scope == "self_only":
            return [EmpModel.employee_number == hr_scope.employee_number]
        if not hr_scope.scoped_departments:
            raise ForbiddenException("数据范围限制：无法确定您的授权部门，请联系管理员")
        return [EmpModel.department.in_(hr_scope.scoped_departments)]

    def _dep_scope_conds(self, hr_scope: "HrAccessContext") -> list[ColumnElement[bool]]:
        """离职记录数据范围：部门快照落在授权范围；unrestricted 返回 []。"""
        if hr_scope.is_unrestricted:
            return []
        if hr_scope.data_scope == "self_only":
            return [DepModel.name == ""]  # self_only 不看离职明细
        return [DepModel.department.in_(hr_scope.scoped_departments)]

    # ── KPI 汇总 ──
    async def count_total_employees(self, hr_scope: "HrAccessContext") -> int:
        """档案总人数：不做人员状态过滤，仅排除软删行。"""
        return (await self.session.execute(
            select(func.count(EmpModel.id)).where(
                *self._scoped(hr_scope),
                EmpModel.is_deleted == False,  # noqa: E712
            )
        )).scalar() or 0

    async def list_new_hire_details(
        self, hr_scope: "HrAccessContext", month_start: date, month_end: date,
    ) -> Sequence[Row[Any]]:
        """本月入职名单行（姓名+部门，按部门、姓名排序），悬停明细数据源。"""
        rows = (await self.session.execute(
            select(EmpModel.name, EmpModel.department).where(
                *self._scoped(hr_scope),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.hire_date >= month_start,
                EmpModel.hire_date < month_end,
            )
            .order_by(EmpModel.department, EmpModel.name)
        )).all()
        return rows

    async def list_month_departure_details(
        self, hr_scope: "HrAccessContext", month_start: date, month_end: date,
    ) -> Sequence[Row[Any]]:
        """本月离职名单行（离职台账口径：部门快照在授权范围、未软删）。"""
        rows = (await self.session.execute(
            select(DepModel.name, DepModel.department).where(
                *self._dep_scope_conds(hr_scope),
                DepModel.is_deleted == False,  # noqa: E712
                DepModel.offboarding_date >= month_start,
                DepModel.offboarding_date < month_end,
            )
            .order_by(DepModel.department, DepModel.name)
        )).all()
        return rows

    async def list_today_hire_details(
        self, hr_scope: "HrAccessContext", today: date,
    ) -> Sequence[Row[Any]]:
        """今日入职名单行（姓名+部门）。"""
        rows = (await self.session.execute(
            select(EmpModel.name, EmpModel.department).where(
                *self._scoped(hr_scope),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.hire_date == today,
            )
            .order_by(EmpModel.department, EmpModel.name)
        )).all()
        return rows

    async def list_today_departure_details(
        self, hr_scope: "HrAccessContext", today: date,
    ) -> Sequence[Row[Any]]:
        """今日离职名单行（离职台账口径）。"""
        rows = (await self.session.execute(
            select(DepModel.name, DepModel.department).where(
                *self._dep_scope_conds(hr_scope),
                DepModel.is_deleted == False,  # noqa: E712
                DepModel.offboarding_date == today,
            )
            .order_by(DepModel.department, DepModel.name)
        )).all()
        return rows

    # ── 学历分布 ──
    async def list_education_counts(self, hr_scope: "HrAccessContext") -> Sequence[Row[Any]]:
        """学历分布计数（按 education 分组，含空值组）。"""
        rows = (await self.session.execute(
            select(EmpModel.education, func.count(EmpModel.id))
            .where(*self._scoped(hr_scope), EmpModel.is_deleted == False)  # noqa: E712
            .group_by(EmpModel.education)
        )).all()
        return rows

    # ── 部门人数分布 ──
    async def list_department_counts(self, hr_scope: "HrAccessContext") -> Sequence[Row[Any]]:
        """部门人数分布（按 department 分组，人数降序）。"""
        rows = (await self.session.execute(
            select(EmpModel.department, func.count(EmpModel.id))
            .where(*self._scoped(hr_scope), EmpModel.is_deleted == False)  # noqa: E712
            .group_by(EmpModel.department)
            .order_by(func.count(EmpModel.id).desc())
        )).all()
        return rows

    # ── 本年度入职各部门月度统计 ──
    async def list_monthly_hires_by_dept(
        self, hr_scope: "HrAccessContext", year_start: date, next_year_start: date,
    ) -> Sequence[Row[Any]]:
        """本年度入职按部门×月份分组计数（月份升序）。"""
        rows = (await self.session.execute(
            select(
                func.to_char(EmpModel.hire_date, "YYYY-MM").label("month"),
                EmpModel.department,
                func.count(EmpModel.id),
            )
            .where(
                *self._scoped(hr_scope),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.hire_date >= year_start,
                EmpModel.hire_date < next_year_start,
            )
            .group_by("month", EmpModel.department)
            .order_by("month")
        )).all()
        return rows

    # ── 按员工性质（status_category）分组的月度入职统计（null 归"未填写"）──
    async def list_monthly_hires_by_category(
        self, hr_scope: "HrAccessContext", year_start: date, next_year_start: date,
    ) -> Sequence[Row[Any]]:
        """本年度入职按员工性质×月份分组计数；性质空串归「未填写」。

        原实现为按日期列/附加状态条件参数化的通用查询，此处按唯一调用点
        （hire_date、无附加状态条件）内联，生成的 SQL 与原实现完全一致。
        """
        category_expr = func.coalesce(func.nullif(EmpModel.status_category, ""), "未填写")
        rows = (await self.session.execute(
            select(
                func.to_char(EmpModel.hire_date, "YYYY-MM").label("month"),
                category_expr.label("category"),
                func.count(EmpModel.id),
            )
            .where(
                *self._scoped(hr_scope),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.hire_date >= year_start,
                EmpModel.hire_date < next_year_start,
            )
            .group_by("month", "category")
            .order_by("month")
        )).all()
        return rows

    # 按用工性质分组的月度离职：离职台账口径（employee_category=员工性质快照）
    async def list_monthly_departures_by_category(
        self, hr_scope: "HrAccessContext", year_start: date, next_year_start: date,
    ) -> Sequence[Row[Any]]:
        """本年度离职按用工性质×月份分组计数（离职台账口径）。"""
        rows = (await self.session.execute(
            select(
                func.to_char(DepModel.offboarding_date, "YYYY-MM").label("month"),
                func.coalesce(
                    func.nullif(DepModel.employee_category, ""), "未填写",
                ).label("category"),
                func.count(DepModel.id),
            )
            .where(
                *self._dep_scope_conds(hr_scope),
                DepModel.is_deleted == False,  # noqa: E712
                DepModel.offboarding_date >= year_start,
                DepModel.offboarding_date < next_year_start,
            )
            .group_by("month", "category")
            .order_by("month")
        )).all()
        return rows

    # ── 本年度入职各部门总量（与 monthly_hires_by_dept 同口径，不过滤当前状态）──
    async def list_hires_by_dept_year(
        self, hr_scope: "HrAccessContext", year_start: date, next_year_start: date,
    ) -> Sequence[Row[Any]]:
        """本年度入职各部门总量（按部门分组，计数降序）。"""
        rows = (await self.session.execute(
            select(
                EmpModel.department,
                func.count(EmpModel.id),
            )
            .where(
                *self._scoped(hr_scope),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.hire_date >= year_start,
                EmpModel.hire_date < next_year_start,
            )
            .group_by(EmpModel.department)
            .order_by(func.count(EmpModel.id).desc())
        )).all()
        return rows

    # ── 本年度离职月度统计（离职台账口径） ──
    async def list_monthly_departures(
        self, hr_scope: "HrAccessContext", year_start: date, next_year_start: date,
    ) -> Sequence[Row[Any]]:
        """本年度每月离职人数（离职台账口径，月份升序）。"""
        rows = (await self.session.execute(
            select(
                func.to_char(DepModel.offboarding_date, "YYYY-MM").label("month"),
                func.count(DepModel.id),
            )
            .where(
                *self._dep_scope_conds(hr_scope),
                DepModel.is_deleted == False,  # noqa: E712
                DepModel.offboarding_date >= year_start,
                DepModel.offboarding_date < next_year_start,
            )
            .group_by("month")
            .order_by("month")
        )).all()
        return rows

    # ── 离职月度对比（当年 vs 去年；统一离职台账口径。台账 2026 年建立，
    # 去年为 0 属事实——档案口径的历史离职同样缺失，且今年侧档案数据滞后严重） ──
    async def list_departures_by_month_num(
        self, hr_scope: "HrAccessContext", lo: date, hi: date,
    ) -> Sequence[Row[Any]]:
        """按 2 位月份数字（MM）分组的离职计数，统计区间为 [lo, hi)。

        原「当年」「去年」两条查询仅日期区间参数不同，合并为本方法：
        传 (year_start, next_year_start) 即当年、(last_year_start, last_year_end) 即去年，
        两条 SQL 与原实现完全一致。
        """
        rows = (await self.session.execute(
            select(
                func.to_char(DepModel.offboarding_date, "MM").label("month_num"),
                func.count(DepModel.id),
            )
            .where(
                *self._dep_scope_conds(hr_scope),
                DepModel.is_deleted == False,  # noqa: E712
                DepModel.offboarding_date >= lo,
                DepModel.offboarding_date < hi,
            )
            .group_by("month_num")
            .order_by("month_num")
        )).all()
        return rows

    # ── 通用分布查询辅助 ──
    async def list_field_counts(
        self, hr_scope: "HrAccessContext", field_name: str,
    ) -> Sequence[Row[Any]]:
        """员工字段分布计数（按指定字段分组，计数降序，含空值组）。"""
        col = getattr(EmpModel, field_name)
        rows = (await self.session.execute(
            select(col, func.count(EmpModel.id))
            .where(*self._scoped(hr_scope), EmpModel.is_deleted == False)  # noqa: E712
            .group_by(col)
            .order_by(func.count(EmpModel.id).desc())
        )).all()
        return rows

    # ── 年龄区间分布（从出生年份动态计算，4 段区间与看板设计稿对齐）──
    async def count_age_range(
        self, hr_scope: "HrAccessContext", current_year: int, lo: int, hi: int,
    ) -> int:
        """单一年龄段人数：近似年龄 = 当前年 - 出生年，仅统计出生年有效（>0）者。"""
        dynamic_age = current_year - EmpModel.birth_year  # 近似年龄，用于区间统计
        return (await self.session.execute(
            select(func.count(EmpModel.id)).where(
                *self._scoped(hr_scope),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.birth_year > 0,
                dynamic_age >= lo,
                dynamic_age < hi,
            )
        )).scalar() or 0

    # ── 入职时长（司龄）分布 ──
    async def count_tenure_range(
        self, hr_scope: "HrAccessContext", lo_date: date, hi_date: date,
    ) -> int:
        """单档司龄人数：按自然年近似切分，区间为 (lo_date, hi_date]。"""
        return (await self.session.execute(
            select(func.count(EmpModel.id)).where(
                *self._scoped(hr_scope),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.hire_date > lo_date,
                EmpModel.hire_date <= hi_date,
            )
        )).scalar() or 0

    # ── 每月入职人数（总计，不分部门）──
    async def list_monthly_hires(
        self, hr_scope: "HrAccessContext", year_start: date, next_year_start: date,
    ) -> Sequence[Row[Any]]:
        """本年度每月入职总人数（不分部门，月份升序）。"""
        rows = (await self.session.execute(
            select(
                func.to_char(EmpModel.hire_date, "YYYY-MM").label("month"),
                func.count(EmpModel.id),
            )
            .where(
                *self._scoped(hr_scope),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.hire_date >= year_start,
                EmpModel.hire_date < next_year_start,
            )
            .group_by("month")
            .order_by("month")
        )).all()
        return rows

    # ── 2026年离职各部门统计（离职台账口径） ──
    async def list_departures_by_dept(
        self, hr_scope: "HrAccessContext", year_start: date, next_year_start: date,
    ) -> Sequence[Row[Any]]:
        """本年度离职各部门人数（离职台账口径，计数降序）。"""
        rows = (await self.session.execute(
            select(
                DepModel.department,
                func.count(DepModel.id),
            )
            .where(
                *self._dep_scope_conds(hr_scope),
                DepModel.is_deleted == False,  # noqa: E712
                DepModel.offboarding_date >= year_start,
                DepModel.offboarding_date < next_year_start,
            )
            .group_by(DepModel.department)
            .order_by(func.count(DepModel.id).desc())
        )).all()
        return rows

    # ── 扩展指标：试用期/司龄/合同预警/留存/离职深度分析 ──
    # 试用期人数
    async def count_probation_employees(self, hr_scope: "HrAccessContext") -> int:
        """试用期在职人数（status=试用期）。"""
        return (await self.session.execute(
            select(func.count(EmpModel.id)).where(
                *self._scoped(hr_scope), EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.status == "试用期",
            )
        )).scalar() or 0

    # 平均司龄（年，按入职日期动态计算）
    async def list_hire_dates(self, hr_scope: "HrAccessContext") -> Sequence[date]:
        """在职档案全部入职日期（司龄均值计算数据源，查询已排除 NULL）。

        返回类型按查询条件收窄为非空日期：列表过滤仅为通过静态检查，
        运行时不会剔除任何行（SQL 条件保证 hire_date 非空）。
        """
        rows = (await self.session.execute(
            select(EmpModel.hire_date).where(
                *self._scoped(hr_scope), EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.hire_date.is_not(None),
            )
        )).scalars().all()
        return [h for h in rows if h is not None]

    # 编制维度：部门定编表（hr.headcount_plans，飞书定编数表同步）为权威源；
    # 未绑定定编表（空表，如生产未配置时）回退旧的岗位级 positions.headcount 合计。
    # 达成率分子用在编（status != 离职），与编制管理页口径一致——总人数 KPI
    # 仍按用户拍板的全量镜像口径（含离职），两者语义不同互不影响。
    async def list_headcount_plans(self, hr_scope: "HrAccessContext") -> Sequence[Row[Any]]:
        """部门定编表行（部门 + 定编数）；受限范围按授权部门过滤定编表。"""
        plan_q = select(HeadcountPlan.department, HeadcountPlan.department_quota).where(
            HeadcountPlan.is_deleted == False,  # noqa: E712
        )
        if not hr_scope.is_unrestricted and hr_scope.data_scope != "self_only":
            plan_q = plan_q.where(HeadcountPlan.department.in_(hr_scope.scoped_departments))
        rows = (await self.session.execute(plan_q)).all()
        return rows

    async def list_active_counts_by_dept(self, hr_scope: "HrAccessContext") -> Sequence[Row[Any]]:
        """各部门在编人数（status != 离职），与编制管理页口径一致。"""
        rows = (await self.session.execute(
            select(EmpModel.department, func.count(EmpModel.id))
            .where(
                *self._scoped(hr_scope),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.status != "离职",
            )
            .group_by(EmpModel.department)
        )).all()
        return rows

    async def sum_position_headcount(self, hr_scope: "HrAccessContext") -> int:
        """岗位级定编回退口径：positions.headcount 合计（未绑定定编表时使用）。"""
        quota_q = select(func.coalesce(func.sum(HrPosition.headcount), 0)).where(
            HrPosition.is_deleted == False, HrPosition.headcount.is_not(None)  # noqa: E712
        )
        if not hr_scope.is_unrestricted and hr_scope.data_scope != "self_only":
            quota_q = quota_q.where(HrPosition.department.in_(hr_scope.scoped_departments))
        return int((await self.session.execute(quota_q)).scalar() or 0)

    # 工伤/劳动纠纷年度计数
    async def count_incidents(
        self, hr_scope: "HrAccessContext", i_type: str, current_year: int,
    ) -> int:
        """指定类型的年度事件计数（occurred_date 按年份前缀匹配；受限范围按授权部门过滤）。"""
        q = select(func.count(HrIncidentRecord.id)).where(
            HrIncidentRecord.is_deleted == False,  # noqa: E712
            HrIncidentRecord.incident_type == i_type,
            HrIncidentRecord.occurred_date.like(f"{current_year}%"),
        )
        if not hr_scope.is_unrestricted and hr_scope.data_scope != "self_only":
            q = q.where(HrIncidentRecord.department.in_(hr_scope.scoped_departments))
        return int((await self.session.execute(q)).scalar() or 0)

    # 绩效等级分布（按部门月度评估 final_score：优秀≥90/佳≥80/尚可≥70/差<70）
    async def list_performance_scores(self, hr_scope: "HrAccessContext") -> Sequence[Row[Any]]:
        """部门月度评估 final_score 行（含部门，仅非空分数；受限范围按授权部门过滤）。"""
        perf_q = select(PerfEval.final_score, PerfEval.department).where(
            PerfEval.is_deleted == False, PerfEval.final_score.is_not(None)  # noqa: E712
        )
        if not hr_scope.is_unrestricted and hr_scope.data_scope != "self_only":
            perf_q = perf_q.where(PerfEval.department.in_(hr_scope.scoped_departments))
        rows = (await self.session.execute(perf_q)).all()
        return rows

    # 合同到期预警（30/60/90 天三档）
    async def count_contracts_expiring(
        self, hr_scope: "HrAccessContext", lo: date, hi: date,
    ) -> int:
        """合同到期日在 [lo, hi] 窗口内的人数（三档窗口有重叠为既有口径，保持原样）。"""
        return (await self.session.execute(
            select(func.count(EmpModel.id)).where(
                *self._scoped(hr_scope), EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.contract_end_date >= lo,
                EmpModel.contract_end_date <= hi,
            )
        )).scalar() or 0

    # 离职类型分布（offboarding_type）
    async def list_departure_type_counts(self, hr_scope: "HrAccessContext") -> Sequence[Row[Any]]:
        """离职类型分布计数（离职台账口径，含空值组）。"""
        rows = (await self.session.execute(
            select(DepModel.offboarding_type, func.count(DepModel.id))
            .where(*self._dep_scope_conds(hr_scope), DepModel.is_deleted == False)  # noqa: E712
            .group_by(DepModel.offboarding_type)
        )).all()
        return rows

    # 离职原因分布（JSON 列需投影为文本才能 GROUP BY；归一化 null/"null"/空 → 未填写）
    async def list_departure_reason_counts(self, hr_scope: "HrAccessContext") -> Sequence[Row[Any]]:
        """离职原因分布计数（JSON 列投影为文本后分组；归一化在 service 完成）。"""
        reason_expr = func.cast(DepModel.offboarding_reason, SAText)
        rows = (await self.session.execute(
            select(reason_expr, func.count(DepModel.id))
            .where(*self._dep_scope_conds(hr_scope), DepModel.is_deleted == False)  # noqa: E712
            .group_by(reason_expr)
        )).all()
        return rows

    # 离职司龄分布（工作起始→离职日期，年）
    async def list_departure_work_spans(self, hr_scope: "HrAccessContext") -> Sequence[tuple[date, date]]:
        """离职人员（工作起始日期, 离职日期）明细行，两列均非空。

        返回类型按查询条件收窄为非空日期：列表过滤仅为通过静态检查，
        运行时不会剔除任何行（SQL 条件保证两列非空）。
        """
        rows = (await self.session.execute(
            select(DepModel.work_start_date, DepModel.offboarding_date)
            .where(*self._dep_scope_conds(hr_scope), DepModel.is_deleted == False,  # noqa: E712
                   DepModel.work_start_date.is_not(None), DepModel.offboarding_date.is_not(None))
        )).all()
        return [(ws, off) for ws, off in rows if ws is not None and off is not None]

    # 岗位离职 TOP10
    async def list_position_departure_top(self, hr_scope: "HrAccessContext") -> Sequence[Row[Any]]:
        """岗位离职人数 TOP10（离职台账口径，计数降序，limit 10）。"""
        rows = (await self.session.execute(
            select(DepModel.position, func.count(DepModel.id))
            .where(*self._dep_scope_conds(hr_scope), DepModel.is_deleted == False)  # noqa: E712
            .group_by(DepModel.position)
            .order_by(func.count(DepModel.id).desc())
            .limit(10)
        )).all()
        return rows

    # 各部门离职率（2026 离职人数 / 当前部门人数，%；分母为全体未软删人员，口径与总人数一致）
    async def list_department_headcounts(self, hr_scope: "HrAccessContext") -> Sequence[Row[Any]]:
        """各部门现有人数（离职率分母：全体未软删人员，口径与总人数一致）。"""
        rows = (await self.session.execute(
            select(EmpModel.department, func.count(EmpModel.id))
            .where(*self._scoped(hr_scope), EmpModel.is_deleted == False)  # noqa: E712
            .group_by(EmpModel.department)
        )).all()
        return rows

    async def list_year_departures_by_dept(
        self, hr_scope: "HrAccessContext", year_start: date,
    ) -> Sequence[Row[Any]]:
        """本年度各部门离职人数（离职台账口径，按部门分组）。"""
        rows = (await self.session.execute(
            select(DepModel.department, func.count(DepModel.id))
            .where(*self._dep_scope_conds(hr_scope), DepModel.is_deleted == False,  # noqa: E712
                   DepModel.offboarding_date >= year_start)
            .group_by(DepModel.department)
        )).all()
        return rows

    # 月度离职率（2026 每月离职 / 当前在职总数，%）
    async def count_departures_between(
        self, hr_scope: "HrAccessContext", lo: date, hi: date,
    ) -> int:
        """单月离职人数（离职台账口径，区间 [lo, hi)）。"""
        return (await self.session.execute(
            select(func.count(DepModel.id)).where(
                *self._dep_scope_conds(hr_scope), DepModel.is_deleted == False,  # noqa: E712
                DepModel.offboarding_date >= lo, DepModel.offboarding_date < hi,
            )
        )).scalar() or 0

    # 新员工 3/6 个月留存率（入职满 N 个月仍在职 / 入职满 N 个月总数）
    async def list_retention_hire_pairs(
        self, hr_scope: "HrAccessContext", boundary: date,
    ) -> Sequence[tuple[date, date | None]]:
        """入职日期早于等于 boundary 的（入职日期, 离职日期）明细行。

        入职日期按查询条件收窄为非空；离职日期本身可为空（仍在职），
        过滤仅为通过静态检查，运行时不会剔除任何行。
        """
        rows = (await self.session.execute(
            select(EmpModel.hire_date, EmpModel.departure_date).where(
                *self._scoped(hr_scope), EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.hire_date.is_not(None), EmpModel.hire_date <= boundary,
            )
        )).all()
        return [(h, d) for h, d in rows if h is not None]

    # ── 在职员工平均年龄（从出生年份动态计算）──
    async def avg_employee_age(
        self, hr_scope: "HrAccessContext", current_year: int,
    ) -> float | None:
        """在职员工平均近似年龄（当前年 - 出生年），仅统计出生年有效（>0）者。"""
        return (await self.session.execute(
            select(func.avg(current_year - EmpModel.birth_year)).where(
                *self._scoped(hr_scope),
                EmpModel.is_deleted == False,  # noqa: E712
                EmpModel.birth_year > 0,
            )
        )).scalar()

    # 面试统计：今日/本周（周一至周日）未取消面试场数（招聘漏斗参考）
    async def count_interviews_today(self, day: date) -> int:
        """今日未取消面试场数（招聘模块口径，不做数据范围过滤）。"""
        return (await self.session.execute(
            select(func.count(IvModel.id)).where(
                IvModel.is_deleted == False,  # noqa: E712
                IvModel.interview_date == day,
                IvModel.status != "已取消",
            )
        )).scalar() or 0

    async def count_interviews_this_week(self, lo: date, hi: date) -> int:
        """本周（今日至周日）未取消面试场数（招聘模块口径，不做数据范围过滤）。"""
        return (await self.session.execute(
            select(func.count(IvModel.id)).where(
                IvModel.is_deleted == False,  # noqa: E712
                IvModel.interview_date >= lo,
                IvModel.interview_date <= hi,
                IvModel.status != "已取消",
            )
        )).scalar() or 0
