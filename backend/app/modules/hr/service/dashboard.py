"""人事看板统计服务：按原路由分节统计并组装仪表盘数据（结构与原实现完全一致）。"""

from calendar import month_abbr
from collections.abc import Sequence
from datetime import date
from datetime import timedelta as _td
from typing import Any

from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.repository.dashboard import DashboardRepository

# 主动/被动口径：主动 = 员工个人意愿离职（辞职/个人原因）；
# 被动/其他 = 辞退/合同到期/退休/退休返聘到期等（飞书源表离职原因选项）
_ACTIVE_TYPES = {"辞职", "个人原因"}


class DashboardService:
    """人事看板统计服务：路由薄壳之下负责分节统计与响应数据组装。"""

    def __init__(self, session: AsyncSession) -> None:
        self.repo = DashboardRepository(session)

    async def get_dashboard_stats(self, hr_scope: HrAccessContext) -> dict[str, Any]:
        """组装仪表盘全部统计数据（键 / 嵌套 / 类型与原路由返回完全一致）。"""
        current_year = date.today().year
        current_month = date.today().month

        # 当前月份起止
        month_start = date(current_year, current_month, 1)
        if current_month == 12:
            month_end = date(current_year + 1, 1, 1)
        else:
            month_end = date(current_year, current_month + 1, 1)

        # 本年度起止（原「本年度入职各部门月度统计」节引入，多个分节共用同一对边界）
        year_start = date(current_year, 1, 1)
        next_year_start = date(current_year + 1, 1, 1)

        # 「今日」原在「今日入职 / 今日离职」节引入，扩展指标各节复用同一值
        today = date.today()

        # ── KPI 汇总 ──
        (
            total_employees,
            new_hires_this_month, new_hires_this_month_detail,
            departures_this_month, departures_this_month_detail,
        ) = await self._get_kpi_summary(hr_scope, month_start, month_end)

        # ── 今日入职 / 今日离职 ──
        (
            today_hires, today_hires_detail,
            today_departures, today_departures_detail,
        ) = await self._get_today_flows(hr_scope, today)

        # ── 学历分布 ──
        education_distribution = await self._get_education_distribution(hr_scope)

        # ── 部门人数分布 ──
        department_distribution = await self._get_department_distribution(hr_scope)

        # ── 本年度入职各部门月度统计 ──
        monthly_hires_by_dept = await self._get_monthly_hires_by_dept(
            hr_scope, year_start, next_year_start,
        )

        # ── 按员工性质（status_category）分组的月度入职/离职统计（null 归"未填写"）──
        monthly_hires_by_category, monthly_departures_by_category = await self._get_monthly_by_category(
            hr_scope, year_start, next_year_start,
        )

        # ── 本年度入职各部门总量（与 monthly_hires_by_dept 同口径，不过滤当前状态）──
        hires_by_dept_year = await self._get_hires_by_dept_year(
            hr_scope, year_start, next_year_start,
        )

        # ── 本年度离职月度统计（离职台账口径） ──
        monthly_departures = await self._get_monthly_departures(
            hr_scope, year_start, next_year_start,
        )

        # ── 离职月度对比（当年 vs 去年；统一离职台账口径。台账 2026 年建立，
        # 去年为 0 属事实——档案口径的历史离职同样缺失，且今年侧档案数据滞后严重） ──
        monthly_departure_comparison = await self._get_monthly_departure_comparison(
            hr_scope, current_year, year_start, next_year_start,
        )

        # 通用分布查询：与原执行顺序一致（年龄区间 → 司龄分布 → 通用字段分布）
        # ── 年龄区间分布（从出生年份动态计算，4 段区间与看板设计稿对齐）──
        age_distribution = await self._get_age_distribution(hr_scope, current_year)

        # ── 入职时长（司龄）分布 ──
        tenure_distribution = await self._get_tenure_distribution(hr_scope, current_year)

        # ── 通用分布查询辅助 ──
        gender_distribution = await self._query_distribution(hr_scope, "gender")
        level_distribution = await self._query_distribution(hr_scope, "level")
        position_distribution = await self._query_distribution(hr_scope, "position")
        job_category_distribution = await self._query_distribution(hr_scope, "job_category")
        marital_status_distribution = await self._query_distribution(hr_scope, "marital_status")
        household_type_distribution = await self._query_distribution(hr_scope, "household_type")
        hr_analysis_distribution = await self._query_distribution(hr_scope, "hr_analysis")

        # ── 每月入职人数（总计，不分部门）──
        monthly_hires = await self._get_monthly_hires(hr_scope, year_start, next_year_start)

        # ── 2026年离职各部门统计（离职台账口径） ──
        departures_by_dept = await self._get_departures_by_dept(
            hr_scope, year_start, next_year_start,
        )

        # ── 扩展指标：试用期/司龄/合同预警/留存/离职深度分析 ──
        probation_count, avg_tenure, net_growth = await self._get_extended_kpis(
            hr_scope, today, new_hires_this_month, departures_this_month,
        )
        quota_total, quota_rate, headcount_by_dept = await self._get_headcount_overview(
            hr_scope, total_employees,
        )
        work_injury_count, labor_dispute_count = await self._get_incident_counts(
            hr_scope, current_year,
        )
        (
            performance_grade_distribution,
            underperforming_count, performance_submitted_count,
        ) = await self._get_performance_grades(hr_scope)
        contract_expiry = await self._get_contract_expiry(hr_scope, today)
        (
            departure_type_distribution, passive_departures,
            active_departure_rate, passive_departure_rate,
        ) = await self._get_departure_types(hr_scope)
        departure_reason_distribution = await self._get_departure_reasons(hr_scope)
        departure_tenure_distribution = await self._get_departure_tenure(hr_scope)
        position_departure_top = await self._get_position_departure_top(hr_scope)
        dept_departure_rate = await self._get_dept_departure_rates(hr_scope, year_start)
        monthly_dep_rate = await self._get_monthly_departure_rate(
            hr_scope, current_year, total_employees,
        )
        retention_distribution = await self._get_retention(hr_scope, today)

        # ── 在职员工平均年龄（从出生年份动态计算）──
        age_avg = await self._get_age_avg(hr_scope, current_year)

        # 面试统计：今日/本周（周一至周日）未取消面试场数（招聘漏斗参考）
        interviews_today, interviews_this_week = await self._get_interview_counts()

        return {
            "summary": {
                "interviews_today": interviews_today,
                "interviews_this_week": interviews_this_week,
                "total_employees": total_employees,
                "new_hires_this_month": new_hires_this_month,
                "new_hires_this_month_detail": new_hires_this_month_detail,
                "departures_this_month": departures_this_month,
                "departures_this_month_detail": departures_this_month_detail,
                "today_hires": today_hires,
                "today_hires_detail": today_hires_detail,
                "today_departures": today_departures,
                "today_departures_detail": today_departures_detail,
                "age_avg": age_avg,
                "probation_count": probation_count,
                "avg_tenure": avg_tenure,
                "net_growth_this_month": net_growth,
                "passive_departures": passive_departures,
                "contract_expiry_90": sum(x["value"] for x in contract_expiry),
                "quota_total": quota_total,
                "quota_rate": quota_rate,
                "work_injury_count": work_injury_count,
                "labor_dispute_count": labor_dispute_count,
                "underperforming_count": underperforming_count,
                "performance_submitted_count": performance_submitted_count,
                "active_departure_rate": active_departure_rate,
                "passive_departure_rate": passive_departure_rate,
            },
            "education_distribution": education_distribution,
            "department_distribution": department_distribution,
            "monthly_hires_by_dept": monthly_hires_by_dept,
            "monthly_hires_by_category": monthly_hires_by_category,
            "monthly_departures_by_category": monthly_departures_by_category,
            "hires_by_dept_year": hires_by_dept_year,
            "monthly_hires": monthly_hires,
            "monthly_departures": monthly_departures,
            "monthly_departure_comparison": monthly_departure_comparison,
            "departures_by_dept": departures_by_dept,
            # 各部门编制 vs 在编（部门定编表同步后；空=未绑定定编表）
            "headcount_by_dept": headcount_by_dept,
            "distributions": {
                "gender": gender_distribution,
                "age": age_distribution,
                "level": level_distribution,
                "position": position_distribution,
                "job_category": job_category_distribution,
                "marital_status": marital_status_distribution,
                "household_type": household_type_distribution,
                "hr_analysis": hr_analysis_distribution,
                "tenure": tenure_distribution,
                "departure_type": departure_type_distribution,
                "departure_reason": departure_reason_distribution,
                "departure_tenure": departure_tenure_distribution,
                "dept_departure_rate": dept_departure_rate,
                "retention": retention_distribution,
                "performance_grade": performance_grade_distribution,
            },
            "position_departure_top": position_departure_top,
            "monthly_departure_rate": monthly_dep_rate,
            "contract_expiry": contract_expiry,
        }

    # ── KPI 汇总 ──
    async def _get_kpi_summary(
        self, hr_scope: HrAccessContext, month_start: date, month_end: date,
    ) -> tuple[int, int, list[dict[str, Any]], int, list[dict[str, Any]]]:
        """总人数 + 本月入职/离职计数与悬停明细。

        返回 (total_employees, new_hires_this_month, new_hires_this_month_detail,
        departures_this_month, departures_this_month_detail)。
        """
        total_employees = await self.repo.count_total_employees(hr_scope)

        # 本月/今日入职离职均直接查名单（KPI 悬停展示姓名+部门），计数取名单长度
        new_hires_this_month_detail = self._emp_detail(
            await self.repo.list_new_hire_details(hr_scope, month_start, month_end),
        )
        new_hires_this_month = len(new_hires_this_month_detail)

        # 本月离职/今日离职：以离职台账（hr.departure_records，飞书离职人员管理表同步）
        # 为权威源——员工档案的 status/departure_date 更新滞后时两边口径不再分裂
        departures_this_month_detail = self._dep_detail(
            await self.repo.list_month_departure_details(hr_scope, month_start, month_end),
        )
        departures_this_month = len(departures_this_month_detail)

        return (
            total_employees,
            new_hires_this_month, new_hires_this_month_detail,
            departures_this_month, departures_this_month_detail,
        )

    def _emp_detail(self, rows: Sequence[Row[Any]]) -> list[dict[str, Any]]:
        """员工名单行 → KPI 悬停明细条目（部门空值显示「未分类」）。"""
        return [{"name": r.name, "department": r.department or "未分类"} for r in rows]

    def _dep_detail(self, rows: Sequence[Row[Any]]) -> list[dict[str, Any]]:
        """离职台账名单行 → KPI 悬停明细条目（部门空值显示「未知部门」）。"""
        return [{"name": r.name, "department": r.department or "未知部门"} for r in rows]

    # ── 今日入职 / 今日离职 ──
    async def _get_today_flows(
        self, hr_scope: HrAccessContext, today: date,
    ) -> tuple[int, list[dict[str, Any]], int, list[dict[str, Any]]]:
        """今日入职/离职计数与悬停明细（计数取名单长度，离职走台账口径）。

        返回 (today_hires, today_hires_detail, today_departures, today_departures_detail)。
        """
        today_hires_detail = self._emp_detail(
            await self.repo.list_today_hire_details(hr_scope, today),
        )
        today_hires = len(today_hires_detail)

        today_departures_detail = self._dep_detail(
            await self.repo.list_today_departure_details(hr_scope, today),
        )
        today_departures = len(today_departures_detail)

        return today_hires, today_hires_detail, today_departures, today_departures_detail

    # ── 学历分布 ──
    async def _get_education_distribution(self, hr_scope: HrAccessContext) -> list[dict[str, Any]]:
        """学历分布条目（空值归「未知」）。"""
        edu_rows = await self.repo.list_education_counts(hr_scope)
        return [
            {"name": r[0] if r[0] else "未知", "value": r[1]}
            for r in edu_rows
        ]

    # ── 部门人数分布 ──
    async def _get_department_distribution(self, hr_scope: HrAccessContext) -> list[dict[str, Any]]:
        """部门人数分布条目（人数降序）。"""
        dept_rows = await self.repo.list_department_counts(hr_scope)
        return [
            {"name": r[0], "value": r[1]} for r in dept_rows
        ]

    # ── 本年度入职各部门月度统计 ──
    async def _get_monthly_hires_by_dept(
        self, hr_scope: HrAccessContext, year_start: date, next_year_start: date,
    ) -> list[dict[str, Any]]:
        """本年度入职各部门月度统计条目（month/department/value）。"""
        hires_by_dept_rows = await self.repo.list_monthly_hires_by_dept(
            hr_scope, year_start, next_year_start,
        )
        return [
            {"month": r.month, "department": r.department, "value": r[2]}
            for r in hires_by_dept_rows
        ]

    # ── 按员工性质（status_category）分组的月度入职/离职统计（null 归"未填写"）──
    async def _get_monthly_by_category(
        self, hr_scope: HrAccessContext, year_start: date, next_year_start: date,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """入职侧按员工性质、离职侧按用工性质快照（离职台账口径）的月度分组。

        返回 (monthly_hires_by_category, monthly_departures_by_category)。
        """
        monthly_hires_by_category = [
            {"month": r.month, "category": r.category, "value": r[2]}
            for r in await self.repo.list_monthly_hires_by_category(
                hr_scope, year_start, next_year_start,
            )
        ]

        # 按用工性质分组的月度离职：离职台账口径（employee_category=员工性质快照）
        dep_cat_rows = await self.repo.list_monthly_departures_by_category(
            hr_scope, year_start, next_year_start,
        )
        monthly_departures_by_category = [
            {"month": r.month, "category": r.category, "value": r[2]} for r in dep_cat_rows
        ]
        return monthly_hires_by_category, monthly_departures_by_category

    # ── 本年度入职各部门总量（与 monthly_hires_by_dept 同口径，不过滤当前状态）──
    async def _get_hires_by_dept_year(
        self, hr_scope: HrAccessContext, year_start: date, next_year_start: date,
    ) -> list[dict[str, Any]]:
        """年度入职各部门总量条目（name/value，人数降序）。"""
        hires_dept_year_rows = await self.repo.list_hires_by_dept_year(
            hr_scope, year_start, next_year_start,
        )
        return [
            {"name": r[0], "value": r[1]} for r in hires_dept_year_rows
        ]

    # ── 本年度离职月度统计（离职台账口径） ──
    async def _get_monthly_departures(
        self, hr_scope: HrAccessContext, year_start: date, next_year_start: date,
    ) -> list[dict[str, Any]]:
        """本年度每月离职人数条目（month/value）。"""
        dep_rows = await self.repo.list_monthly_departures(hr_scope, year_start, next_year_start)
        return [
            {"month": r.month, "value": r[1]} for r in dep_rows
        ]

    # ── 离职月度对比（当年 vs 去年；统一离职台账口径。台账 2026 年建立，
    # 去年为 0 属事实——档案口径的历史离职同样缺失，且今年侧档案数据滞后严重） ──
    async def _get_monthly_departure_comparison(
        self, hr_scope: HrAccessContext,
        current_year: int, year_start: date, next_year_start: date,
    ) -> list[dict[str, Any]]:
        """1~12 月逐月对比条目（中文月份 + 英文缩写 + 去年/当年计数）。"""
        dep_cur_rows = await self.repo.list_departures_by_month_num(
            hr_scope, year_start, next_year_start,
        )

        last_year_start = date(current_year - 1, 1, 1)
        last_year_end = date(current_year, 1, 1)
        dep_last_rows = await self.repo.list_departures_by_month_num(
            hr_scope, last_year_start, last_year_end,
        )

        cur_map = {int(r.month_num): r[1] for r in dep_cur_rows}
        last_map = {int(r.month_num): r[1] for r in dep_last_rows}

        monthly_departure_comparison: list[dict[str, Any]] = []
        for m in range(1, 13):
            monthly_departure_comparison.append({
                "month": f"{m:02d}月",
                "label": month_abbr[m],
                "last_year": last_map.get(m, 0),
                "current_year": cur_map.get(m, 0),
            })
        return monthly_departure_comparison

    # ── 通用分布查询辅助 ──
    async def _query_distribution(
        self, hr_scope: HrAccessContext, field_name: str,
    ) -> list[dict[str, Any]]:
        """员工字段通用分布条目（计数降序，空值归「未知」）。"""
        rows = await self.repo.list_field_counts(hr_scope, field_name)
        return [{"name": r[0] if r[0] else "未知", "value": r[1]} for r in rows]

    # ── 年龄区间分布（从出生年份动态计算，4 段区间与看板设计稿对齐）──
    async def _get_age_distribution(
        self, hr_scope: HrAccessContext, current_year: int,
    ) -> list[dict[str, Any]]:
        """4 段年龄区间分布（近似年龄 = 当前年 - 出生年）。"""
        age_ranges = [(0, 25, "18-25岁"), (25, 35, "26-35岁"), (35, 45, "36-45岁"), (45, 999, "46岁以上")]
        age_distribution: list[dict[str, Any]] = []
        for lo, hi, label in age_ranges:
            cnt = await self.repo.count_age_range(hr_scope, current_year, lo, hi)
            age_distribution.append({"name": label, "value": cnt})
        return age_distribution

    # ── 入职时长（司龄）分布 ──
    async def _get_tenure_distribution(
        self, hr_scope: HrAccessContext, current_year: int,
    ) -> list[dict[str, Any]]:
        """7 档司龄分布（按自然年近似切分入职日期窗口）。"""
        tenure_ranges = [
            (0, 1, "不足1年"), (1, 3, "1~3年"), (3, 5, "3~5年"),
            (5, 10, "5~10年"), (10, 15, "10~15年"), (15, 20, "15~20年"),
            (20, 999, "20年以上"),
        ]
        tenure_distribution: list[dict[str, Any]] = []
        for lo, hi, label in tenure_ranges:
            lo_date = date(current_year - hi + 1, 1, 1)
            hi_date = date(current_year - lo + 1, 1, 1)
            cnt = await self.repo.count_tenure_range(hr_scope, lo_date, hi_date)
            tenure_distribution.append({"name": label, "value": cnt})
        return tenure_distribution

    # ── 每月入职人数（总计，不分部门）──
    async def _get_monthly_hires(
        self, hr_scope: HrAccessContext, year_start: date, next_year_start: date,
    ) -> list[dict[str, Any]]:
        """每月入职总人数条目（month/value，不分部门）。"""
        monthly_hires_rows = await self.repo.list_monthly_hires(
            hr_scope, year_start, next_year_start,
        )
        return [
            {"month": r.month, "value": r[1]} for r in monthly_hires_rows
        ]

    # ── 2026年离职各部门统计（离职台账口径） ──
    async def _get_departures_by_dept(
        self, hr_scope: HrAccessContext, year_start: date, next_year_start: date,
    ) -> list[dict[str, Any]]:
        """年度离职各部门条目（name/value，人数降序）。"""
        dep_by_dept_rows = await self.repo.list_departures_by_dept(
            hr_scope, year_start, next_year_start,
        )
        return [
            {"name": r[0], "value": r[1]} for r in dep_by_dept_rows
        ]

    # ── 扩展指标：试用期/司龄/合同预警/留存/离职深度分析 ──
    async def _get_extended_kpis(
        self, hr_scope: HrAccessContext, today: date,
        new_hires_this_month: int, departures_this_month: int,
    ) -> tuple[int, float, int]:
        """试用期人数 / 平均司龄 / 本月净增。

        返回 (probation_count, avg_tenure, net_growth)。
        """
        # 试用期人数
        probation_count = await self.repo.count_probation_employees(hr_scope)

        # 平均司龄（年，按入职日期动态计算）
        avg_tenure = 0.0
        hire_rows = await self.repo.list_hire_dates(hr_scope)
        if hire_rows:
            avg_tenure = round(sum((today - h).days for h in hire_rows) / len(hire_rows) / 365, 1)

        # 本月净增
        net_growth = (new_hires_this_month or 0) - (departures_this_month or 0)

        return probation_count, avg_tenure, net_growth

    async def _get_headcount_overview(
        self, hr_scope: HrAccessContext, total_employees: int,
    ) -> tuple[int, float, list[dict[str, Any]]]:
        """编制维度：定编总数 / 达成率 / 各部门编制 vs 在编。

        返回 (quota_total, quota_rate, headcount_by_dept)。
        """
        # 编制维度：部门定编表（hr.headcount_plans，飞书定编数表同步）为权威源；
        # 未绑定定编表（空表，如生产未配置时）回退旧的岗位级 positions.headcount 合计。
        # 达成率分子用在编（status != 离职），与编制管理页口径一致——总人数 KPI
        # 仍按用户拍板的全量镜像口径（含离职），两者语义不同互不影响。
        plan_rows = await self.repo.list_headcount_plans(hr_scope)

        active_counts: dict[str, int] = {}
        if plan_rows:
            active_rows = await self.repo.list_active_counts_by_dept(hr_scope)
            active_counts = {dept: int(cnt) for dept, cnt in active_rows}

        if plan_rows:
            quota_total = sum(int(q or 0) for _, q in plan_rows)
            total_active = sum(
                active_counts.get(dept, 0) for dept, _q in plan_rows
            )
            headcount_by_dept = [
                {
                    "name": dept,
                    "quota": int(q or 0),
                    "actual": active_counts.get(dept, 0),
                }
                for dept, q in plan_rows
            ]
            headcount_by_dept.sort(key=lambda r: r["quota"], reverse=True)
        else:
            quota_total = await self.repo.sum_position_headcount(hr_scope)
            total_active = total_employees
            headcount_by_dept = []
        quota_rate = round(total_active / quota_total * 100, 1) if quota_total else 0.0

        return quota_total, quota_rate, headcount_by_dept

    async def _get_incident_counts(
        self, hr_scope: HrAccessContext, current_year: int,
    ) -> tuple[int, int]:
        """工伤/劳动纠纷年度计数。

        返回 (work_injury_count, labor_dispute_count)。
        """
        # 工伤/劳动纠纷年度计数
        work_injury_count = await self.repo.count_incidents(hr_scope, "work_injury", current_year)
        labor_dispute_count = await self.repo.count_incidents(hr_scope, "labor_dispute", current_year)
        return work_injury_count, labor_dispute_count

    async def _get_performance_grades(
        self, hr_scope: HrAccessContext,
    ) -> tuple[list[dict[str, Any]], int, int]:
        """绩效等级分布与统计（按部门月度评估 final_score）。

        返回 (performance_grade_distribution, underperforming_count,
        performance_submitted_count)。
        """
        # 绩效等级分布（按部门月度评估 final_score：优秀≥90/佳≥80/尚可≥70/差<70）
        perf_rows = await self.repo.list_performance_scores(hr_scope)
        perf_grades = {"优秀(≥90)": 0, "佳(≥80)": 0, "尚可(≥70)": 0, "差(<70)": 0}
        for score, _dept in perf_rows:
            s = float(score or 0)
            if s >= 90:
                perf_grades["优秀(≥90)"] += 1
            elif s >= 80:
                perf_grades["佳(≥80)"] += 1
            elif s >= 70:
                perf_grades["尚可(≥70)"] += 1
            else:
                perf_grades["差(<70)"] += 1
        performance_grade_distribution = [{"name": k, "value": v} for k, v in perf_grades.items()]
        underperforming_count = perf_grades["差(<70)"]

        # 已完成绩效评估的部门数（有 final_score 的评估数，去重按评估记录计）
        performance_submitted_count = len(perf_rows)

        return performance_grade_distribution, underperforming_count, performance_submitted_count

    async def _get_contract_expiry(
        self, hr_scope: HrAccessContext, today: date,
    ) -> list[dict[str, Any]]:
        """合同到期预警 30/60/90 天三档条目。

        已知口径（保持原样不修）：「恰好今天+30 天」的合同会同时计入
        「30天内」与「31-60天」两档。
        """
        # 合同到期预警（30/60/90 天三档）
        contract_expiry: list[dict[str, Any]] = []
        for days, label in [(30, "30天内"), (60, "31-60天"), (90, "61-90天")]:
            lo = today + _td(days=(0 if days == 30 else (30 if days == 60 else 61)))
            hi = today + _td(days=days)
            cnt = await self.repo.count_contracts_expiring(hr_scope, lo, hi)
            contract_expiry.append({"name": label, "value": cnt})
        return contract_expiry

    async def _get_departure_types(
        self, hr_scope: HrAccessContext,
    ) -> tuple[list[dict[str, Any]], int, float, float]:
        """离职类型分布 + 主动/被动离职占比（口径见 _ACTIVE_TYPES 注释）。

        返回 (departure_type_distribution, passive_departures,
        active_departure_rate, passive_departure_rate)。
        """
        # 离职类型分布（offboarding_type）
        dep_type_rows = await self.repo.list_departure_type_counts(hr_scope)
        departure_type_distribution = [
            {"name": r[0] or "未填写", "value": r[1]} for r in dep_type_rows
        ]
        active_departures = sum(r[1] for r in dep_type_rows if r[0] and r[0] in _ACTIVE_TYPES)
        passive_departures = sum(r[1] for r in dep_type_rows if r[0] and r[0] not in _ACTIVE_TYPES)
        dep_total = active_departures + passive_departures
        active_departure_rate = round(active_departures / dep_total * 100, 1) if dep_total else 0.0
        passive_departure_rate = round(passive_departures / dep_total * 100, 1) if dep_total else 0.0
        return (
            departure_type_distribution,
            passive_departures, active_departure_rate, passive_departure_rate,
        )

    async def _get_departure_reasons(self, hr_scope: HrAccessContext) -> list[dict[str, Any]]:
        """离职原因分布条目（JSON 文本归一化后按计数降序）。"""
        # 离职原因分布（JSON 列需投影为文本才能 GROUP BY；归一化 null/"null"/空 → 未填写）
        dep_reason_rows = await self.repo.list_departure_reason_counts(hr_scope)
        reason_map: dict[str, int] = {}
        for raw, cnt in dep_reason_rows:
            text = str(raw) if raw is not None else ""
            text = text.strip().strip('"')
            if text in ("", "null", "None"):
                text = "未填写"
            reason_map[text] = reason_map.get(text, 0) + int(cnt)
        departure_reason_distribution = [
            {"name": k, "value": v} for k, v in sorted(reason_map.items(), key=lambda x: -x[1])
        ]
        return departure_reason_distribution

    async def _get_departure_tenure(self, hr_scope: HrAccessContext) -> list[dict[str, Any]]:
        """离职司龄分布条目（工作起始→离职日期，年，5 档互斥归档）。"""
        # 离职司龄分布（工作起始→离职日期，年）
        dep_tenure_rows = await self.repo.list_departure_work_spans(hr_scope)
        tenure_buckets = [("1年以内", 0, 1), ("1-3年", 1, 3), ("3-5年", 3, 5), ("5-10年", 5, 10), ("10年以上", 10, 99)]
        tenure_counts = {label: 0 for label, _, _ in tenure_buckets}
        for ws, off in dep_tenure_rows:
            years = (off - ws).days / 365
            for label, lo, hi in tenure_buckets:
                if lo <= years < hi:
                    tenure_counts[label] += 1
                    break
        departure_tenure_distribution = [{"name": k, "value": v} for k, v in tenure_counts.items()]
        return departure_tenure_distribution

    async def _get_position_departure_top(self, hr_scope: HrAccessContext) -> list[dict[str, Any]]:
        """岗位离职人数 TOP10 条目（空值归「未填写」）。"""
        # 岗位离职 TOP10
        dep_pos_rows = await self.repo.list_position_departure_top(hr_scope)
        return [{"name": r[0] or "未填写", "value": r[1]} for r in dep_pos_rows]

    async def _get_dept_departure_rates(
        self, hr_scope: HrAccessContext, year_start: date,
    ) -> list[dict[str, Any]]:
        """各部门年度离职率条目（%；部门为空归「未填写」）。"""
        # 各部门离职率（2026 离职人数 / 当前部门人数，%；分母为全体未软删人员，口径与总人数一致）
        dept_headcount_rows = await self.repo.list_department_headcounts(hr_scope)
        dept_headcount = {r[0]: r[1] for r in dept_headcount_rows}
        dept_dep_rate_rows = await self.repo.list_year_departures_by_dept(hr_scope, year_start)
        dept_departure_rate: list[dict[str, Any]] = []
        for dept, cnt in dept_dep_rate_rows:
            headcount = dept_headcount.get(dept, 0)
            rate = round(cnt / headcount * 100, 1) if headcount else 0.0
            dept_departure_rate.append({"name": dept or "未填写", "value": rate})
        return dept_departure_rate

    async def _get_monthly_departure_rate(
        self, hr_scope: HrAccessContext, current_year: int, total_employees: int,
    ) -> list[dict[str, Any]]:
        """月度离职率条目（2026 每月离职 / 当前在职总数，%，两位小数）。"""
        # 月度离职率（2026 每月离职 / 当前在职总数，%）
        monthly_dep_rate: list[dict[str, Any]] = []
        for m in range(1, 13):
            lo = date(current_year, m, 1)
            hi = date(current_year, m + 1, 1) if m < 12 else date(current_year + 1, 1, 1)
            cnt = await self.repo.count_departures_between(hr_scope, lo, hi)
            monthly_dep_rate.append({
                "month": f"{m}月",
                "value": round(cnt / total_employees * 100, 2) if total_employees else 0.0,
            })
        return monthly_dep_rate

    async def _get_retention(self, hr_scope: HrAccessContext, today: date) -> list[dict[str, Any]]:
        """新员工 3/6 个月留存率条目（按 30 天近似一个月）。"""
        # 新员工 3/6 个月留存率（入职满 N 个月仍在职 / 入职满 N 个月总数）
        retention_distribution = [
            {"name": "3个月留存率(%)", "value": await self._retention(hr_scope, today, 3)},
            {"name": "6个月留存率(%)", "value": await self._retention(hr_scope, today, 6)},
        ]
        return retention_distribution

    async def _retention(self, hr_scope: HrAccessContext, today: date, months: int) -> float:
        """N 个月留存率：分母=入职满 N 个月的人，满期时仍在职（未离职或满 N*30 天后才走）算留存。"""
        boundary = today - _td(days=months * 30)
        hired_rows = await self.repo.list_retention_hire_pairs(hr_scope, boundary)
        if not hired_rows:
            return 0.0
        retained = sum(
            1 for h, d in hired_rows
            if d is None or (d - h).days >= months * 30
        )
        return round(retained / len(hired_rows) * 100, 1)

    # ── 在职员工平均年龄（从出生年份动态计算）──
    async def _get_age_avg(self, hr_scope: HrAccessContext, current_year: int) -> float:
        """在职员工平均近似年龄（无有效出生年数据时为 0.0）。"""
        age_avg_result = await self.repo.avg_employee_age(hr_scope, current_year)
        return round(float(age_avg_result), 1) if age_avg_result else 0.0

    async def _get_interview_counts(self) -> tuple[int, int]:
        """面试统计：今日/本周（周一至周日）未取消面试场数（招聘漏斗参考）。

        返回 (interviews_today, interviews_this_week)。
        """
        # 面试统计：今日/本周（周一至周日）未取消面试场数（招聘漏斗参考）
        _today = date.today()
        _week_end = _today + _td(days=(6 - _today.weekday()))
        interviews_today = await self.repo.count_interviews_today(_today)
        interviews_this_week = await self.repo.count_interviews_this_week(_today, _week_end)
        return interviews_today, interviews_this_week
