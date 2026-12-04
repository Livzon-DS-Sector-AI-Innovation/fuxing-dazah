"""HR database queries live here."""

import logging
from collections.abc import Iterable
from datetime import UTC, date, datetime, time
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import ColumnElement, and_, asc, delete, desc, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.sql.selectable import Exists

logger = logging.getLogger(__name__)

from app.modules.hr.models import (
    AnnualTrainingPlan,
    AnnualTrainingPlanItem,
    Candidate,
    CandidateAiEvaluation,
    CandidateAnalysisReport,
    CandidateReview,
    CandidateStatusLog,
    DepartureRecord,
    EmailLog,
    Employee,
    HrDepartment,
    HrPosition,
    Interview,
    InterviewFeedback,
    JobRequirement,
    MonthlyPerformanceEvaluation,
    OffboardingRecord,
    OnboardingRecord,
    PerformanceCategory,
    PerformanceCategoryScore,
    PerformanceDeptWeight,
    PerformanceEvaluationItem,
    PositionTraining,
    SopCatalog,
    TrainingLedger,
    TrainingLedgerPage,
    TransferRecord,
)

if TYPE_CHECKING:
    from app.modules.hr.deps import HrAccessContext

# 本地维护的人员状态（源表无法表达）：同步派生值不得覆盖（离职除外）
_LEAVE_STATUSES = {"病假", "产假", "产假复岗"}


class EmployeeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, employee_id: UUID) -> Employee | None:
        result = await self.session.execute(
            select(Employee).where(Employee.id == employee_id, Employee.is_deleted.is_(False))
        )
        return result.scalar_one_or_none()

    async def get_by_employee_number(
        self, employee_number: str, *, include_deleted: bool = False
    ) -> Employee | None:
        stmt = select(Employee).where(
            Employee.employee_number == employee_number,
        )
        if not include_deleted:
            stmt = stmt.where(Employee.is_deleted.is_(False))
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_feishu_record_id(self, record_id: str) -> Employee | None:
        """按飞书多维表格 record_id 查未删除员工（事件路由用）。

        record_id 无唯一约束：源表改工号会遗留同 record_id 多行，取最新一行
        避免 MultipleResultsFound；历史脏行由 upsert_from_bitable 的归属收敛清理。
        """
        result = await self.session.execute(
            select(Employee)
            .where(
                Employee.feishu_record_id == record_id,
                Employee.is_deleted.is_(False),
            )
            .order_by(Employee.updated_at.desc())
            .limit(1)
        )
        return result.scalars().first()

    async def upsert_from_bitable(
        self,
        data: dict[str, Any],
        record_id: str,
        *,
        by_number: dict[str, "Employee"] | None = None,
        by_record_id: dict[str, list["Employee"]] | None = None,
        flush: bool = True,
    ) -> tuple[Employee, bool]:
        """飞书多维表格同步专用 upsert，按工号匹配（含软删除行并复活）。

        与 upsert_by_employee_number 的差异：
        - 匹配范围含软删除行：工号在飞书表中重现视为有效数据，复活该行
          （避免软删→重加触发 employee_number 唯一约束）；
        - 同步写入 feishu_record_id / feishu_synced_at（无变化的行不刷新）；
        - 源表改工号时 record_id 归属随之迁移：仍持有该 record_id 的旧工号行
          视为源表身份已被顶替，按删除处理（否则旧行永不被清理且 record_id 重复）；
        - "以表为准"（对账，缺列补 None）还是"增量补丁"（事件）由调用方
          在 data 中体现（见 employee_sync.mapping.convert_source_fields）。

        批量对账可传入预加载索引（by_number / by_record_id）规避逐行 SELECT，
        并传 flush=False 由调用方按批落库。返回 (员工对象, 是否新建)。
        """
        employee_number = str(data.get("employee_number") or "").strip()
        if not employee_number:
            raise ValueError("记录缺少工号，无法同步")

        # record_id 归属迁移：清掉仍挂着该 record_id 的其他工号行
        if by_record_id is not None:
            stale_rows = [
                row for row in (by_record_id.get(record_id) or [])
                if row.employee_number != employee_number and not row.is_deleted
            ]
        else:
            stale_rows = list((await self.session.execute(
                select(Employee).where(
                    Employee.feishu_record_id == record_id,
                    Employee.employee_number != employee_number,
                    Employee.is_deleted.is_(False),
                )
            )).scalars().all())
        for stale in stale_rows:
            stale.is_deleted = True
            stale.feishu_record_id = None

        existing = (
            by_number.get(employee_number)
            if by_number is not None
            else await self.get_by_employee_number(employee_number, include_deleted=True)
        )
        today = date.today()
        if existing is not None:
            # hire_date 列 NOT NULL：源表缺失（对账 reset_missing 置 None）时保留
            # 本地值——既不能写 None（库拒绝），更不能刷成当天（司龄/转正失真）
            if data.get("hire_date") is None:
                data.pop("hire_date", None)
            changed = False
            for key, value in data.items():
                if key in ("id", "employee_number", "created_at"):
                    continue
                if (
                    key == "status"
                    and existing.status in _LEAVE_STATUSES
                    and value in ("在职", "试用期")
                ):
                    # 病假/产假是本地维护的状态，源表派生值（在职/试用期）
                    # 不得覆盖；离职始终生效（源表离职日期为权威事实）
                    continue
                if getattr(existing, key) != value:
                    setattr(existing, key, value)
                    changed = True
            if existing.is_deleted:
                existing.is_deleted = False
                changed = True
            if existing.feishu_record_id != record_id:
                existing.feishu_record_id = record_id
                changed = True
            # 无变化不刷新时间戳：否则每晚对全部员工产生无谓 UPDATE
            # （updated_at 同步漂移）。feishu_synced_at 语义=最近一次变更同步时间。
            if changed:
                existing.feishu_synced_at = today
            if flush:
                await self.session.flush()
            return existing, False

        insert_data = {k: v for k, v in data.items() if v is not None}
        insert_data.setdefault("department", "未分类")
        insert_data.setdefault("position", "")
        insert_data.setdefault("name", "")
        insert_data.setdefault("hire_date", today)
        insert_data.setdefault("status", "在职")
        employee = Employee(**insert_data)
        employee.feishu_record_id = record_id
        employee.feishu_synced_at = today
        self.session.add(employee)
        if by_number is not None:
            # 同工号在源表重复出现时，后续行必须走更新分支（不能重复插入）
            by_number[employee_number] = employee
        if flush:
            await self.session.flush()  # INSERT 走 RETURNING，id/时间戳已回填
        return employee, True

    async def soft_delete_by_feishu_record_id(self, record_id: str) -> bool:
        """按 record_id 软删除本地员工（飞书侧删行）。返回是否有行被删除。"""
        employee = await self.get_by_feishu_record_id(record_id)
        if employee is None:
            return False
        employee.is_deleted = True
        await self.session.flush()
        return True

    # 可枚举字段：筛选下拉选项从现有数据聚合（filter-options 端点与此处保持一致）
    ENUM_FILTER_FIELDS: tuple[str, ...] = (
        "department", "position", "duty", "job_category", "level", "report_grade",
        "status_category", "gender", "ethnicity", "native_place", "marital_status",
        "household_type", "education", "degree_type", "classification",
        "school", "major", "hr_analysis",
    )

    async def list_employees(
        self,
        *,
        department: str | None = None,
        status: str | None = None,
        keyword: str | None = None,
        position: str | None = None,
        duty: str | None = None,
        job_category: str | None = None,
        level: str | None = None,
        report_grade: str | None = None,
        status_category: str | None = None,
        gender: str | None = None,
        ethnicity: str | None = None,
        native_place: str | None = None,
        marital_status: str | None = None,
        household_type: str | None = None,
        education: str | None = None,
        degree_type: str | None = None,
        classification: str | None = None,
        school: str | None = None,
        major: str | None = None,
        hr_analysis: str | None = None,
        domain_account: str | None = None,
        departure_reason: str | None = None,
        age_min: int | None = None,
        age_max: int | None = None,
        birth_year_min: int | None = None,
        birth_year_max: int | None = None,
        hire_date_after: date | None = None,
        hire_date_before: date | None = None,
        work_start_date_after: date | None = None,
        work_start_date_before: date | None = None,
        graduation_date_after: date | None = None,
        graduation_date_before: date | None = None,
        departure_date_after: date | None = None,
        departure_date_before: date | None = None,
        contract_start_date_after: date | None = None,
        contract_start_date_before: date | None = None,
        contract_end_date_after: date | None = None,
        contract_end_date_before: date | None = None,
        include_uncategorized: bool = False,
        uncategorized_only: bool = False,
        departments: set[str] | None = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "department",
        sort_order: str = "asc",
    ) -> tuple[list[Employee], int]:
        stmt = select(Employee).where(Employee.is_deleted.is_(False))

        if departments:
            # 多部门数据范围：SQL 层过滤（先过滤后分页，避免页内容稀疏/为空）
            stmt = stmt.where(Employee.department.in_(departments))
        elif department:
            stmt = stmt.where(Employee.department.ilike(f"{department}%"))
        if uncategorized_only:
            # 「未归类」版面：部门为空，或部门名不在部门表中（含部门已删除）。
            # 仅当未指定具体部门时生效，避免与部门筛选互相打架。
            if not departments and not department:
                categorized = select(HrDepartment.name).where(HrDepartment.is_deleted.is_(False))
                stmt = stmt.where(
                    or_(
                        Employee.department.is_(None),
                        Employee.department == "",
                        Employee.department.not_in(categorized),
                    )
                )
        if status:
            stmt = stmt.where(Employee.status == status)
        # 无显式状态筛选时不过滤状态：与源表全量对齐（仅软删不计，口径同看板）
        if keyword:
            stmt = stmt.where(
                Employee.name.ilike(f"{keyword}%")
                | Employee.employee_number.ilike(f"{keyword}%")
            )
        if position:
            # 筛选下拉传精确值（选项来自 filter-options 聚合的现有数据）
            stmt = stmt.where(Employee.position == position)
        if duty:
            stmt = stmt.where(Employee.duty == duty)
        if job_category:
            stmt = stmt.where(Employee.job_category == job_category)
        if level:
            stmt = stmt.where(Employee.level == level)
        if report_grade:
            stmt = stmt.where(Employee.report_grade == report_grade)
        if status_category:
            stmt = stmt.where(Employee.status_category == status_category)
        if gender:
            stmt = stmt.where(Employee.gender == gender)
        if ethnicity:
            stmt = stmt.where(Employee.ethnicity == ethnicity)
        if native_place:
            stmt = stmt.where(Employee.native_place == native_place)
        if marital_status:
            stmt = stmt.where(Employee.marital_status == marital_status)
        if household_type:
            stmt = stmt.where(Employee.household_type == household_type)
        if education:
            stmt = stmt.where(Employee.education == education)
        if degree_type:
            stmt = stmt.where(Employee.degree_type == degree_type)
        if classification:
            stmt = stmt.where(Employee.classification == classification)
        if school:
            stmt = stmt.where(Employee.school == school)
        if major:
            stmt = stmt.where(Employee.major == major)
        if hr_analysis:
            stmt = stmt.where(Employee.hr_analysis == hr_analysis)
        if domain_account:
            stmt = stmt.where(Employee.domain_account.ilike(f"{domain_account}%"))
        if departure_reason:
            stmt = stmt.where(Employee.departure_reason.ilike(f"%{departure_reason}%"))
        # age 列已下线：年龄筛选换算为出生年份区间（近似年龄，与看板口径一致）
        if age_min is not None:
            stmt = stmt.where(Employee.birth_year <= date.today().year - age_min)
        if age_max is not None:
            stmt = stmt.where(Employee.birth_year >= date.today().year - age_max)
        if birth_year_min is not None:
            stmt = stmt.where(Employee.birth_year >= birth_year_min)
        if birth_year_max is not None:
            stmt = stmt.where(Employee.birth_year <= birth_year_max)
        if hire_date_after:
            stmt = stmt.where(Employee.hire_date >= hire_date_after)
        if hire_date_before:
            stmt = stmt.where(Employee.hire_date <= hire_date_before)
        if work_start_date_after:
            stmt = stmt.where(Employee.work_start_date >= work_start_date_after)
        if work_start_date_before:
            stmt = stmt.where(Employee.work_start_date <= work_start_date_before)
        if graduation_date_after:
            stmt = stmt.where(Employee.graduation_date >= graduation_date_after)
        if graduation_date_before:
            stmt = stmt.where(Employee.graduation_date <= graduation_date_before)
        if departure_date_after:
            stmt = stmt.where(Employee.departure_date >= departure_date_after)
        if departure_date_before:
            stmt = stmt.where(Employee.departure_date <= departure_date_before)
        if contract_start_date_after:
            stmt = stmt.where(Employee.contract_start_date >= contract_start_date_after)
        if contract_start_date_before:
            stmt = stmt.where(Employee.contract_start_date <= contract_start_date_before)
        if contract_end_date_after:
            stmt = stmt.where(Employee.contract_end_date >= contract_end_date_after)
        if contract_end_date_before:
            stmt = stmt.where(Employee.contract_end_date <= contract_end_date_before)

        # 并行执行 COUNT 和数据查询，减少 TTFB
        count_stmt = select(func.count()).select_from(stmt.subquery())
        sort_column = getattr(Employee, sort_by, Employee.created_at)
        order_func = desc if sort_order == "desc" else asc

        data_stmt = (
            stmt.order_by(order_func(sort_column))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )

        # NOTE: asyncio.gather 在共享 AsyncSession 下可能无法真正并行，
        # 且小数据量时顺序执行更稳定。保留顺序执行。
        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        data_result = await self.session.execute(data_stmt)
        return list(data_result.scalars().all()), total

    async def get_filter_options(
        self,
        *,
        departments: set[str] | None = None,
        employee_number: str | None = None,
    ) -> dict[str, list[str]]:
        """聚合各可枚举字段的现有取值，作为筛选下拉选项。

        员工表体量小（数百行），一次查询拉所需列后内存去重即可；
        选项跟随数据变化，避免硬编码枚举过期。
        """
        cols = [getattr(Employee, f) for f in self.ENUM_FILTER_FIELDS]
        stmt = select(*cols).where(Employee.is_deleted.is_(False))
        if departments:
            stmt = stmt.where(Employee.department.in_(departments))
        if employee_number:
            # self_only：选项收敛到本人档案的字段值
            stmt = stmt.where(Employee.employee_number == employee_number)
        rows = (await self.session.execute(stmt)).all()
        options: dict[str, list[str]] = {}
        for field in self.ENUM_FILTER_FIELDS:
            values = {getattr(row, field) for row in rows} - {None, ""}
            options[field] = sorted(values)
        return options

    async def create(self, employee: Employee) -> Employee:
        self.session.add(employee)
        await self.session.flush()
        return employee

    async def update(self, employee: Employee) -> Employee:
        await self.session.flush()
        result = await self.session.execute(select(Employee).where(Employee.id == employee.id))
        return result.scalar_one()

    async def get_by_name_and_department(self, name: str, department: str) -> Employee | None:
        """按姓名+部门精确匹配一位员工（多人同名时返回 None，不做猜测）。"""
        result = await self.session.execute(
            select(Employee).where(
                Employee.name == name,
                Employee.department == department,
                Employee.is_deleted.is_(False),
            )
        )
        rows = list(result.scalars().all())
        if len(rows) > 1:
            logger.warning(
                "按姓名+部门命中 %d 名员工，无法唯一定位: name=%s department=%s",
                len(rows), name, department,
            )
            return None
        return rows[0] if rows else None

    async def upsert_by_employee_number(self, data: dict) -> bool:
        """UPDATE-then-INSERT 策略：先 UPDATE，成功则完成；否则 INSERT。

        UPDATE 永远不会触发 UniqueViolationError。
        即使 INSERT 与并发请求产生极低概率的竞态，也会捕获异常后回退到 UPDATE。

        UPDATE 使用原始 data（含 None → 设为 NULL），INSERT 过滤掉 None。
        Returns True if a new record was created, False if updated.
        """
        from sqlalchemy.exc import IntegrityError

        insert_data = {k: v for k, v in data.items() if v is not None}
        # 新员工无状态字段时默认「在职」（Excel 导入缺状态列的场景；更新路径不写该字段以保留原状态）
        insert_data.setdefault("status", "在职")

        # ── 构建 SET 子句（UPDATE 含 None 值 → NULL）──
        # 注意：不在此处复活软删除员工（is_deleted=false 由显式恢复流程处理）
        skip_update = {"id", "employee_number", "created_at"}
        set_parts = []
        for c in data:  # 用原始 data，包含 None → NULL
            if c not in skip_update:
                set_parts.append(f"{c} = :{c}")
        set_parts.append("updated_at = now()")

        sql_update = text(
            f"UPDATE hr.employees SET {', '.join(set_parts)} "
            f"WHERE employee_number = :employee_number AND is_deleted = false"
        )

        conn = await self.session.connection()

        # ── Step 1: 先 UPDATE（含 None → NULL）──
        result = await conn.execute(sql_update, data)
        if result.rowcount and result.rowcount > 0:
            return False  # 更新成功

        # ── Step 2: 确认不存在，INSERT（过滤 None）──
        columns = list(insert_data.keys())
        col_names = "id, " + ", ".join(columns) + ", created_at"
        placeholders = "gen_random_uuid(), " + ", ".join(f":{c}" for c in columns) + ", now()"
        sql_insert = text(
            f"INSERT INTO hr.employees ({col_names}) "
            f"VALUES ({placeholders})"
        )

        try:
            # SAVEPOINT 包裹 INSERT：唯一约束冲突后事务仍是可用状态，
            # 兜底 UPDATE 才能在已中止事务之外正常执行
            async with self.session.begin_nested():
                await conn.execute(sql_insert, insert_data)
            return True
        except IntegrityError:
            # 竞态或工号属于软删除员工：回退到 UPDATE（仅限未删除行）
            result = await conn.execute(sql_update, data)
            if result.rowcount and result.rowcount > 0:
                return False
            raise ValueError(
                f"工号 {data.get('employee_number')} 已存在且处于删除状态，无法导入"
            )

    async def count_total(self) -> int:
        result = await self.session.execute(
            select(func.count()).where(Employee.is_deleted.is_(False))
        )
        return result.scalar() or 0

    def _apply_filters(self, stmt, **filters) -> Any:
        """Apply common filters to a select statement."""
        if filters.get("department"):
            stmt = stmt.where(Employee.department.ilike(f"{filters['department']}%"))
        if filters.get("status"):
            stmt = stmt.where(Employee.status == filters["status"])
        # 无显式状态筛选时不过滤状态（口径同列表/看板：与源表全量对齐）
        if filters.get("keyword"):
            stmt = stmt.where(
                Employee.name.ilike(f"{filters['keyword']}%")
                | Employee.employee_number.ilike(f"{filters['keyword']}%")
            )
        if filters.get("position"):
            stmt = stmt.where(Employee.position.ilike(f"{filters['position']}%"))
        if filters.get("job_category"):
            stmt = stmt.where(Employee.job_category == filters["job_category"])
        if filters.get("level"):
            stmt = stmt.where(Employee.level == filters["level"])
        if filters.get("gender"):
            stmt = stmt.where(Employee.gender == filters["gender"])
        if filters.get("education"):
            stmt = stmt.where(Employee.education == filters["education"])
        if filters.get("marital_status"):
            stmt = stmt.where(Employee.marital_status == filters["marital_status"])
        if filters.get("status_category"):
            stmt = stmt.where(Employee.status_category == filters["status_category"])
        # age 列已下线：年龄筛选换算为出生年份区间（近似年龄，与看板口径一致）
        if filters.get("age_min") is not None:
            stmt = stmt.where(Employee.birth_year <= date.today().year - filters["age_min"])
        if filters.get("age_max") is not None:
            stmt = stmt.where(Employee.birth_year >= date.today().year - filters["age_max"])
        if filters.get("birth_year_min") is not None:
            stmt = stmt.where(Employee.birth_year >= filters["birth_year_min"])
        if filters.get("birth_year_max") is not None:
            stmt = stmt.where(Employee.birth_year <= filters["birth_year_max"])
        if filters.get("hire_date_after"):
            stmt = stmt.where(Employee.hire_date >= filters["hire_date_after"])
        if filters.get("hire_date_before"):
            stmt = stmt.where(Employee.hire_date <= filters["hire_date_before"])
        if filters.get("work_start_date_after"):
            stmt = stmt.where(
                Employee.work_start_date >= filters["work_start_date_after"]
            )
        if filters.get("work_start_date_before"):
            stmt = stmt.where(
                Employee.work_start_date <= filters["work_start_date_before"]
            )
        return stmt

    async def group_count(self, field_name: str, **filters) -> list[dict]:
        """Group employees by a field and count occurrences.

        Returns:
            List of {"value": field_value, "count": int} sorted by count descending.
        """
        field = getattr(Employee, field_name, None)
        if field is None:
            return []

        stmt = select(field, func.count().label("count")).where(
            Employee.is_deleted.is_(False)
        )
        stmt = self._apply_filters(stmt, **filters)
        stmt = stmt.group_by(field).order_by(desc("count"))
        result = await self.session.execute(stmt)
        rows = result.all()
        return [
            {"value": row[0], "count": row[1]}
            for row in rows
            if row[0] is not None
        ]

    async def get_distinct_values(self, field_name: str, **filters) -> list[str]:
        """Get distinct non-null values for a field.

        Returns:
            List of distinct values.
        """
        field = getattr(Employee, field_name, None)
        if field is None:
            return []

        stmt = select(field).where(Employee.is_deleted.is_(False)).distinct()
        stmt = self._apply_filters(stmt, **filters)
        result = await self.session.execute(stmt)
        rows = result.all()
        return [row[0] for row in rows if row[0] is not None]

    async def soft_delete(self, employee: Employee) -> None:
        employee.is_deleted = True
        await self.session.flush()

class DepartmentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, department_id: UUID) -> HrDepartment | None:
        result = await self.session.execute(
            select(HrDepartment).where(HrDepartment.id == department_id, HrDepartment.is_deleted.is_(False))
        )
        return result.scalar_one_or_none()

    async def get_by_code(self, code: str) -> HrDepartment | None:
        # 包含已删除记录，确保唯一性检查覆盖软删除数据
        result = await self.session.execute(
            select(HrDepartment).where(HrDepartment.code == code)
        )
        return result.scalar_one_or_none()

    async def list_departments(
        self,
        *,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[HrDepartment], int]:
        stmt = select(HrDepartment).where(HrDepartment.is_deleted.is_(False))

        if keyword:
            stmt = stmt.where(
                HrDepartment.name.ilike(f"%{keyword}%")
                | HrDepartment.code.ilike(f"%{keyword}%")
            )

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        stmt = stmt.order_by(asc(HrDepartment.created_at))
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)

        result = await self.session.execute(stmt)
        return list(result.scalars().all()), total

    async def create(self, department: HrDepartment) -> HrDepartment:
        self.session.add(department)
        await self.session.flush()
        return department

    async def update(self, department: HrDepartment) -> HrDepartment:
        await self.session.flush()
        result = await self.session.execute(select(HrDepartment).where(HrDepartment.id == department.id))
        return result.scalar_one()

    async def soft_delete(self, department: HrDepartment) -> None:
        department.is_deleted = True
        await self.session.flush()

class OffboardingRecordRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, record_id: UUID) -> OffboardingRecord | None:
        result = await self.session.execute(
            select(OffboardingRecord)
            .where(OffboardingRecord.id == record_id, OffboardingRecord.is_deleted.is_(False))
            .options(selectinload(OffboardingRecord.employee))
        )
        return result.scalar_one_or_none()

    async def list_records(
        self,
        *,
        employee_id: UUID | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[OffboardingRecord], int]:
        stmt = (
            select(OffboardingRecord)
            .where(OffboardingRecord.is_deleted.is_(False))
            .options(selectinload(OffboardingRecord.employee))
        )

        if employee_id:
            stmt = stmt.where(OffboardingRecord.employee_id == employee_id)
        if keyword:
            stmt = stmt.join(Employee).where(
                Employee.name.ilike(f"%{keyword}%")
                | Employee.employee_number.ilike(f"%{keyword}%")
            )

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        stmt = stmt.order_by(desc(OffboardingRecord.created_at))
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)

        result = await self.session.execute(stmt)
        return list(result.scalars().all()), total

    async def create(self, record: OffboardingRecord) -> OffboardingRecord:
        self.session.add(record)
        await self.session.flush()
        return record

    async def update(self, record: OffboardingRecord) -> OffboardingRecord:
        await self.session.flush()
        result = await self.session.execute(select(OffboardingRecord).where(OffboardingRecord.id == record.id))
        return result.scalar_one()

    async def soft_delete(self, record: OffboardingRecord) -> None:
        record.is_deleted = True
        await self.session.flush()

class OnboardingRecordRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, record_id: UUID) -> OnboardingRecord | None:
        result = await self.session.execute(
            select(OnboardingRecord).where(
                OnboardingRecord.id == record_id,
                OnboardingRecord.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()

    async def list_records(
        self,
        *,
        department: str | None = None,
        position: str | None = None,
        is_employed: str | None = None,
        year: int | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "hire_date",
        sort_order: str = "desc",
    ) -> tuple[list[Any], int]:
        """入职台账列表视图：数据源=员工档案（飞书全量镜像，按入职年份自动归类），
        台账表只按工号补充 source（系统审批/飞书同步/招聘入职）。"""
        stmt = select(Employee).where(Employee.is_deleted.is_(False))

        # 年份归类：按入职日期所在年份筛选
        if year:
            stmt = stmt.where(func.extract("year", Employee.hire_date) == year)

        if department:
            stmt = stmt.where(Employee.department == department)
        if position:
            stmt = stmt.where(Employee.position.ilike(f"%{position}%"))
        if is_employed:
            # 员工档案无 is_employed 列，按 status 派生：非「离职」即在职
            if is_employed == "是":
                stmt = stmt.where(or_(Employee.status != "离职", Employee.status.is_(None)))
            else:
                stmt = stmt.where(Employee.status == "离职")
        if keyword:
            stmt = stmt.where(
                Employee.name.ilike(f"%{keyword}%")
                | Employee.employee_number.ilike(f"%{keyword}%")
            )

        count_stmt = select(func.count()).select_from(stmt.subquery())
        sort_column = getattr(Employee, sort_by, Employee.hire_date)
        order_func = desc if sort_order == "desc" else asc
        data_stmt = (
            stmt.order_by(order_func(sort_column).nulls_last())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )

        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        data_result = await self.session.execute(data_stmt)
        employees = list(data_result.scalars().all())
        return employees, total

    async def ledger_sources(self, employee_numbers: list[str]) -> dict[str, str]:
        """按工号聚合台账记录的 source（每工号取 created_at 最新一条）。"""
        if not employee_numbers:
            return {}
        latest = (
            select(
                OnboardingRecord.employee_number,
                OnboardingRecord.source,
            )
            .where(
                OnboardingRecord.is_deleted.is_(False),
                OnboardingRecord.employee_number.in_(employee_numbers),
            )
            .order_by(OnboardingRecord.employee_number, OnboardingRecord.created_at.desc())
            .subquery()
        )
        result = await self.session.execute(
            select(latest.c.employee_number, latest.c.source).distinct(latest.c.employee_number)
        )
        return {row[0]: row[1] for row in result.all() if row[1]}

    @staticmethod
    def _last_transfer_date_sq():
        """该员工最近一次职位变动（晋升/转岗/产假复岗，不筛类型）的生效日期；无异动为 NULL。"""
        return (
            select(func.max(TransferRecord.effective_date))
            .where(
                TransferRecord.employee_id == Employee.id,
                TransferRecord.is_deleted.is_(False),
            )
            .correlate(Employee)
            .scalar_subquery()
        )

    @classmethod
    def _prejob_completed_exists(cls) -> Exists:
        """该员工培训台账存在入职培训记录表导出写入的记录（即入职培训已完成）。

        转岗/晋升等职位变动后需重新培训：完成记录的培训日期不得早于最近一次
        职位变动生效日期（异动当日重训也算完成）；无异动者兜底到 1900-01-01、
        判定行为与原口径完全一致。
        """
        return (
            select(TrainingLedger.id)
            .where(
                TrainingLedger.employee_number == Employee.employee_number,
                TrainingLedger.is_deleted.is_(False),
                TrainingLedger.source_type == TrainingLedger.SOURCE_PREJOB_EXPORT,
                TrainingLedger.training_date >= func.coalesce(
                    cls._last_transfer_date_sq(), date(1900, 1, 1),
                ),
            )
            .correlate(Employee)
            .exists()
        )

    async def list_training_candidates(
        self,
        *,
        hr_scope: "HrAccessContext",
        keyword: str | None = None,
        year: int | None = None,
        include_completed: bool = False,
    ) -> tuple[list[tuple[Employee, bool]], dict[str, list[dict[str, Any]]]]:
        """入职培训下拉候选：与入职台账列表同源（员工档案 + 在职=非离职）。

        员工附带是否已完成入职培训，已完成的默认不返回。转岗/晋升等职位变动后
        需重新培训：完成判定只认最近一次异动生效日期之后的完成记录（见
        _prejob_completed_exists），因此异动过的老员工会重新进入待培训名单。
        第二个返回值是按工号聚合的异动记录。
        """
        stmt = select(
            Employee, self._prejob_completed_exists().label("prejob_completed")
        ).where(
            Employee.is_deleted.is_(False),
            or_(Employee.status != "离职", Employee.status.is_(None)),
        )
        if year:
            # 年份命中入职年份或最近异动年份：按异动年份重训的老员工（hire_date
            # 在往年）也能进入默认「当年」视图
            stmt = stmt.where(or_(
                func.extract("year", Employee.hire_date) == year,
                func.extract("year", self._last_transfer_date_sq()) == year,
            ))
        if keyword:
            stmt = stmt.where(
                Employee.name.ilike(f"%{keyword}%")
                | Employee.employee_number.ilike(f"%{keyword}%")
            )
        if not include_completed:
            stmt = stmt.where(~self._prejob_completed_exists())
        # apply_list_scope 自身未标注类型（deps.py），与模块内其余调用点一致地定向忽略
        stmt = hr_scope.apply_list_scope(stmt, Employee)  # type: ignore[no-untyped-call]
        # 最近活动时间（入职或最近异动，取较晚者）倒序：当年异动的老员工不沉底
        last_activity = func.greatest(
            Employee.hire_date,
            func.coalesce(self._last_transfer_date_sq(), Employee.hire_date),
        )
        rows = (await self.session.execute(
            stmt.order_by(last_activity.desc().nulls_last(), Employee.employee_number)
        )).all()
        candidates = [(row[0], bool(row[1])) for row in rows]

        transfer_map: dict[str, list[dict[str, Any]]] = {}
        number_by_id = {e.id: e.employee_number for e, _ in candidates}
        if number_by_id:
            t_rows = (await self.session.execute(
                select(TransferRecord).where(
                    TransferRecord.employee_id.in_(number_by_id),
                    TransferRecord.is_deleted.is_(False),
                ).order_by(TransferRecord.effective_date.desc())
            )).scalars().all()
            for t in t_rows:
                en = number_by_id.get(t.employee_id)
                if en:
                    transfer_map.setdefault(en, []).append({
                        "id": str(t.id), "transfer_type": t.transfer_type,
                        "from_department": t.from_department, "to_department": t.to_department,
                        "from_position": t.from_position, "to_position": t.to_position,
                        "effective_date": str(t.effective_date) if t.effective_date else None,
                        "reason": t.reason,
                    })
        return candidates, transfer_map

    async def create(self, record: OnboardingRecord) -> OnboardingRecord:
        self.session.add(record)
        await self.session.flush()
        return record

    async def update(self, record: OnboardingRecord) -> OnboardingRecord:
        await self.session.flush()
        result = await self.session.execute(select(OnboardingRecord).where(OnboardingRecord.id == record.id))
        return result.scalar_one()

    async def list_hire_years(self, departments: set[str] | None = None) -> list[int]:
        """聚合员工档案中入职日期的可用年份（降序），供筛选下拉。"""
        stmt = select(func.extract("year", Employee.hire_date).label("year")).where(
            Employee.is_deleted.is_(False),
            Employee.hire_date.isnot(None),
        )
        if departments is not None:
            stmt = stmt.where(Employee.department.in_(departments))
        stmt = stmt.distinct().order_by(func.extract("year", Employee.hire_date).desc())
        result = await self.session.execute(stmt)
        return [int(row.year) for row in result.all()]

    async def count_total(self) -> int:
        result = await self.session.execute(
            select(func.count()).where(OnboardingRecord.is_deleted.is_(False))
        )
        return result.scalar() or 0

    async def soft_delete(self, record: OnboardingRecord) -> None:
        record.is_deleted = True
        await self.session.flush()

class DepartureRecordRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, record_id: UUID) -> DepartureRecord | None:
        result = await self.session.execute(
            select(DepartureRecord).where(
                DepartureRecord.id == record_id,
                DepartureRecord.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()

    async def list_records(
        self,
        *,
        department: str | None = None,
        departments: set[str] | None = None,
        offboarding_type: str | None = None,
        keyword: str | None = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "offboarding_date",
        sort_order: str = "desc",
    ) -> tuple[list[DepartureRecord], int]:
        stmt = select(DepartureRecord).where(DepartureRecord.is_deleted.is_(False))

        if departments:
            # 多部门数据范围：SQL 层过滤（先过滤后分页）
            stmt = stmt.where(DepartureRecord.department.in_(departments))
        elif department:
            stmt = stmt.where(DepartureRecord.department == department)
        if offboarding_type:
            stmt = stmt.where(DepartureRecord.offboarding_type == offboarding_type)
        if keyword:
            stmt = stmt.where(
                DepartureRecord.name.ilike(f"%{keyword}%")
                | DepartureRecord.department.ilike(f"%{keyword}%")
                | DepartureRecord.position.ilike(f"%{keyword}%")
            )

        count_stmt = select(func.count()).select_from(stmt.subquery())
        sort_column = getattr(DepartureRecord, sort_by, DepartureRecord.offboarding_date)
        order_func = desc if sort_order == "desc" else asc
        data_stmt = (
            stmt.order_by(order_func(sort_column))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )

        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        data_result = await self.session.execute(data_stmt)
        return list(data_result.scalars().all()), total

    async def get_filter_options(
        self, *, departments: set[str] | None = None
    ) -> dict[str, list[str]]:
        """聚合部门/离职类型的现有取值，作为筛选下拉选项（跟随飞书源表变化）。"""
        stmt = (
            select(DepartureRecord.department, DepartureRecord.offboarding_type)
            .where(DepartureRecord.is_deleted.is_(False))
        )
        if departments:
            stmt = stmt.where(DepartureRecord.department.in_(departments))
        rows = (await self.session.execute(stmt)).all()
        dept_values = {r.department for r in rows} - {None, ""}
        type_values = {r.offboarding_type for r in rows} - {None, ""}
        return {
            "departments": sorted(dept_values),
            "offboarding_types": sorted(type_values),
        }

    async def create(self, record: DepartureRecord) -> DepartureRecord:
        self.session.add(record)
        await self.session.flush()
        return record

    async def update(self, record: DepartureRecord) -> DepartureRecord:
        await self.session.flush()
        result = await self.session.execute(select(DepartureRecord).where(DepartureRecord.id == record.id))
        return result.scalar_one()

    async def count_total(self) -> int:
        result = await self.session.execute(
            select(func.count()).where(DepartureRecord.is_deleted.is_(False))
        )
        return result.scalar() or 0

    async def soft_delete(self, record: DepartureRecord) -> None:
        record.is_deleted = True
        await self.session.flush()

class TrainingLedgerRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, record_id: UUID) -> TrainingLedger | None:
        result = await self.session.execute(
            select(TrainingLedger).where(
                TrainingLedger.id == record_id,
                TrainingLedger.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()

    async def list_records(
        self,
        *,
        employee_number: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "training_date",
        sort_order: str = "desc",
        exclude_employee_numbers: Any | None = None,
    ) -> tuple[list[TrainingLedger], int]:
        stmt = select(TrainingLedger).where(TrainingLedger.is_deleted.is_(False))

        if employee_number:
            stmt = stmt.where(TrainingLedger.employee_number == employee_number)
        if date_from:
            stmt = stmt.where(TrainingLedger.training_date >= date_from)
        if date_to:
            stmt = stmt.where(TrainingLedger.training_date <= date_to)
        if exclude_employee_numbers is not None:
            stmt = stmt.where(TrainingLedger.employee_number.not_in(exclude_employee_numbers))

        count_stmt = select(func.count()).select_from(stmt.subquery())
        sort_column = getattr(TrainingLedger, sort_by, TrainingLedger.training_date)
        order_func = desc if sort_order == "desc" else asc
        data_stmt = (
            stmt.order_by(order_func(sort_column))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )

        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        data_result = await self.session.execute(data_stmt)
        return list(data_result.scalars().all()), total

    async def create(self, record: TrainingLedger) -> TrainingLedger:
        self.session.add(record)
        await self.session.flush()
        return record

    async def update(self, record: TrainingLedger) -> TrainingLedger:
        await self.session.flush()
        result = await self.session.execute(select(TrainingLedger).where(TrainingLedger.id == record.id))
        return result.scalar_one()

    async def soft_delete(self, record: TrainingLedger) -> None:
        record.is_deleted = True
        await self.session.flush()

    async def get_by_source(self, source_type: str, source_id: str) -> TrainingLedger | None:
        result = await self.session.execute(
            select(TrainingLedger).where(
                TrainingLedger.source_type == source_type,
                TrainingLedger.source_id == source_id,
                TrainingLedger.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()

class TrainingLedgerPageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_pages(self) -> list[TrainingLedgerPage]:
        result = await self.session.execute(
            select(TrainingLedgerPage).where(TrainingLedgerPage.is_deleted.is_(False))
        )
        return list(result.scalars().all())

    async def get_by_employee_number(self, employee_number: str) -> TrainingLedgerPage | None:
        result = await self.session.execute(
            select(TrainingLedgerPage).where(
                TrainingLedgerPage.employee_number == employee_number,
                TrainingLedgerPage.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()

    async def list_pages_with_department(self) -> list[tuple[TrainingLedgerPage, str | None]]:
        """List all training ledger pages joined with roster department（培训名单口径）."""
        from app.modules.hr.models import TrainingRosterProfile
        result = await self.session.execute(
            select(TrainingLedgerPage, TrainingRosterProfile.department)
            .outerjoin(
                TrainingRosterProfile,
                and_(
                    TrainingLedgerPage.employee_number == TrainingRosterProfile.employee_number,
                    TrainingRosterProfile.is_deleted.is_(False),
                ),
            )
            .where(TrainingLedgerPage.is_deleted.is_(False))
        )
        return [(row[0], row[1]) for row in result.all()]

    async def create(self, page: TrainingLedgerPage) -> TrainingLedgerPage:
        self.session.add(page)
        await self.session.flush()
        return page

class AnnualTrainingPlanRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, plan_id: UUID) -> AnnualTrainingPlan | None:
        result = await self.session.execute(
            select(AnnualTrainingPlan)
            .where(AnnualTrainingPlan.id == plan_id, AnnualTrainingPlan.is_deleted.is_(False))
            .options(selectinload(AnnualTrainingPlan.items))
        )
        return result.scalar_one_or_none()

    async def get_by_year_and_department(self, year: int, department: str) -> AnnualTrainingPlan | None:
        result = await self.session.execute(
            select(AnnualTrainingPlan).where(
                AnnualTrainingPlan.year == year,
                AnnualTrainingPlan.department == department,
                AnnualTrainingPlan.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()

    async def list_plans(
        self,
        *,
        year: int | None = None,
        department: str | None = None,
        departments: set[str] | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[AnnualTrainingPlan], int]:
        stmt = select(AnnualTrainingPlan).where(AnnualTrainingPlan.is_deleted.is_(False))

        if year is not None:
            stmt = stmt.where(AnnualTrainingPlan.year == year)
        if departments is not None:
            # 数据范围：授权部门 + 「厂级」（厂级培训所有部门可见）
            # 空集合必须 fail-closed（in_([]) 生成恒假条件），不能退化为不过滤
            stmt = stmt.where(AnnualTrainingPlan.department.in_(departments))
        elif department:
            stmt = stmt.where(AnnualTrainingPlan.department.ilike(f"%{department}%"))

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total_result = await self.session.execute(count_stmt)
        total = total_result.scalar() or 0

        stmt = stmt.order_by(desc(AnnualTrainingPlan.year), asc(AnnualTrainingPlan.department))
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)

        result = await self.session.execute(stmt)
        return list(result.scalars().all()), total

    async def create(self, plan: AnnualTrainingPlan) -> AnnualTrainingPlan:
        self.session.add(plan)
        await self.session.flush()
        return plan

    async def update(self, plan: AnnualTrainingPlan) -> AnnualTrainingPlan:
        await self.session.flush()
        result = await self.session.execute(select(AnnualTrainingPlan).where(AnnualTrainingPlan.id == plan.id))
        return result.scalar_one()

    async def soft_delete(self, plan: AnnualTrainingPlan) -> None:
        plan.is_deleted = True
        await self.session.flush()

class AnnualTrainingPlanItemRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_items(self, plan_id: UUID) -> list[AnnualTrainingPlanItem]:
        result = await self.session.execute(
            select(AnnualTrainingPlanItem)
            .where(
                AnnualTrainingPlanItem.plan_id == plan_id,
                AnnualTrainingPlanItem.is_deleted.is_(False),
            )
            .order_by(asc(AnnualTrainingPlanItem.sort_order), asc(AnnualTrainingPlanItem.created_at))
        )
        return list(result.scalars().all())

    async def get_by_id(self, item_id: UUID) -> AnnualTrainingPlanItem | None:
        result = await self.session.execute(
            select(AnnualTrainingPlanItem).where(
                AnnualTrainingPlanItem.id == item_id,
                AnnualTrainingPlanItem.is_deleted.is_(False),
            )
        )
        return result.scalar_one_or_none()

    async def create(self, item: AnnualTrainingPlanItem) -> AnnualTrainingPlanItem:
        self.session.add(item)
        await self.session.flush()
        return item

    async def update(self, item: AnnualTrainingPlanItem) -> AnnualTrainingPlanItem:
        await self.session.flush()
        result = await self.session.execute(select(AnnualTrainingPlanItem).where(AnnualTrainingPlanItem.id == item.id))
        return result.scalar_one()

    async def delete(self, item: AnnualTrainingPlanItem) -> None:
        await self.session.delete(item)
        await self.session.flush()

    async def delete_by_plan_id(self, plan_id: UUID) -> None:
        await self.session.execute(
            delete(AnnualTrainingPlanItem).where(AnnualTrainingPlanItem.plan_id == plan_id)
        )
        await self.session.flush()


# ─── Recruitment Repositories ───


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

    async def soft_delete_with_candidates(self, req_id: UUID) -> dict:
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

    async def count_monthly_hires(self, months: int = 12) -> list[dict]:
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
                CandidateStatusLog.is_deleted == False,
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
                Candidate.is_deleted == False,
                event_time >= cutoff,
            )
            .group_by(func.extract('year', event_time), func.extract('month', event_time))
            .order_by(func.extract('year', event_time), func.extract('month', event_time))
        )
        result = await self.session.execute(stmt)
        return [
            {"year": int(r.year), "month": int(r.month), "count": r.count}
            for r in result.all()
        ]

    async def count_by_source(self) -> list[dict]:
        """按简历来源统计候选人数量。"""
        stmt = (
            select(Candidate.source, func.count().label('count'))
            .where(Candidate.is_deleted == False, Candidate.source.isnot(None), Candidate.source != '')
            .group_by(Candidate.source)
            .order_by(func.count().desc())
        )
        result = await self.session.execute(stmt)
        return [{"source": r.source, "count": r.count} for r in result.all()]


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
        conds = [Interview.is_deleted.is_(False)]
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


class PerformanceEvaluationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_evaluations(
        self, *, month: str | None = None, department: str | None = None,
        status: str | None = None, departments: frozenset[str] | None = None,
        page: int = 1, page_size: int = 20,
    ) -> tuple[list[MonthlyPerformanceEvaluation], int]:
        stmt = select(MonthlyPerformanceEvaluation).where(
            MonthlyPerformanceEvaluation.is_deleted == False  # noqa: E712
        ).options(selectinload(MonthlyPerformanceEvaluation.items))
        count_stmt = select(func.count()).select_from(MonthlyPerformanceEvaluation).where(
            MonthlyPerformanceEvaluation.is_deleted == False  # noqa: E712
        )
        if month:
            stmt = stmt.where(MonthlyPerformanceEvaluation.evaluation_month == month)
            count_stmt = count_stmt.where(MonthlyPerformanceEvaluation.evaluation_month == month)
        if department:
            stmt = stmt.where(MonthlyPerformanceEvaluation.department == department)
            count_stmt = count_stmt.where(MonthlyPerformanceEvaluation.department == department)
        if status:
            stmt = stmt.where(MonthlyPerformanceEvaluation.status == status)
            count_stmt = count_stmt.where(MonthlyPerformanceEvaluation.status == status)
        if departments is not None:
            stmt = stmt.where(MonthlyPerformanceEvaluation.department.in_(departments))
            count_stmt = count_stmt.where(MonthlyPerformanceEvaluation.department.in_(departments))
        stmt = stmt.order_by(desc(MonthlyPerformanceEvaluation.evaluation_month), MonthlyPerformanceEvaluation.department)
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)
        result = await self.session.execute(stmt)
        total = (await self.session.execute(count_stmt)).scalar() or 0
        return list(result.unique().scalars().all()), total

    async def get_by_id(self, evaluation_id: UUID) -> MonthlyPerformanceEvaluation | None:
        result = await self.session.execute(
            select(MonthlyPerformanceEvaluation)
            .where(MonthlyPerformanceEvaluation.id == evaluation_id)
            .where(MonthlyPerformanceEvaluation.is_deleted == False)  # noqa: E712
            .options(selectinload(MonthlyPerformanceEvaluation.items))
        )
        return result.unique().scalar_one_or_none()

    async def get_by_month_dept(self, month: str, department: str) -> MonthlyPerformanceEvaluation | None:
        result = await self.session.execute(
            select(MonthlyPerformanceEvaluation)
            .where(MonthlyPerformanceEvaluation.evaluation_month == month)
            .where(MonthlyPerformanceEvaluation.department == department)
            .where(MonthlyPerformanceEvaluation.is_deleted == False)  # noqa: E712
            .options(selectinload(MonthlyPerformanceEvaluation.items))
        )
        return result.unique().scalar_one_or_none()

    async def create(self, evaluation: MonthlyPerformanceEvaluation) -> MonthlyPerformanceEvaluation:
        self.session.add(evaluation)
        await self.session.flush()
        return evaluation

    async def update(self, evaluation: MonthlyPerformanceEvaluation) -> MonthlyPerformanceEvaluation:
        await self.session.flush()
        result = await self.session.execute(
            select(MonthlyPerformanceEvaluation)
            .where(MonthlyPerformanceEvaluation.id == evaluation.id)
            .options(selectinload(MonthlyPerformanceEvaluation.items))
        )
        return result.unique().scalar_one()

    async def delete_items(self, evaluation_id: UUID) -> None:
        await self.session.execute(
            delete(PerformanceEvaluationItem).where(
                PerformanceEvaluationItem.evaluation_id == evaluation_id
            )
        )

    async def upsert_items(self, evaluation_id: UUID, items: list[dict]) -> list[PerformanceEvaluationItem]:
        await self.delete_items(evaluation_id)
        new_items: list[PerformanceEvaluationItem] = []
        for i, item_data in enumerate(items):
            item = PerformanceEvaluationItem(
                evaluation_id=evaluation_id,
                category=item_data.get("category", "key_work"),
                indicator=item_data.get("indicator", ""),
                standard=item_data.get("standard"),
                weight=item_data.get("weight", 0),
                self_score=item_data.get("self_score"),
                leader_score=item_data.get("leader_score"),
                final_score=item_data.get("final_score"),
                completion=item_data.get("completion"),
                sort_order=item_data.get("sort_order", i),
            )
            self.session.add(item)
            new_items.append(item)
        await self.session.flush()
        return new_items

    # ─── 考核项目配置 ───

    async def list_categories(self) -> list[PerformanceCategory]:
        result = await self.session.execute(
            select(PerformanceCategory).where(PerformanceCategory.is_deleted == False)  # noqa: E712
            .order_by(PerformanceCategory.sort_order)
        )
        return list(result.scalars().all())

    async def get_category_by_id(self, cid: UUID) -> PerformanceCategory | None:
        result = await self.session.execute(
            select(PerformanceCategory).where(
                PerformanceCategory.id == cid,
                PerformanceCategory.is_deleted == False,  # noqa: E712
            )
        )
        return result.scalar_one_or_none()

    async def create_category(self, cat: PerformanceCategory) -> PerformanceCategory:
        self.session.add(cat)
        await self.session.flush()
        return cat

    async def update_category(self, cat: PerformanceCategory) -> PerformanceCategory:
        await self.session.flush()
        result = await self.session.execute(
            select(PerformanceCategory).where(PerformanceCategory.id == cat.id)
        )
        return result.scalar_one()

    async def delete_category(self, cid: UUID) -> None:
        cat = await self.get_category_by_id(cid)
        if cat:
            cat.is_deleted = True
            await self.session.flush()

    # ─── 考核项目评分 ───

    async def get_category_scores(self, evaluation_id: UUID) -> list[PerformanceCategoryScore]:
        result = await self.session.execute(
            select(PerformanceCategoryScore).where(
                PerformanceCategoryScore.evaluation_id == evaluation_id,
                PerformanceCategoryScore.is_deleted == False,  # noqa: E712
            )
        )
        return list(result.scalars().all())

    async def upsert_category_score(
        self, evaluation_id: UUID, category_id: UUID, score: float | None,
        scored_by: str | None, weight: float = 0,
    ) -> PerformanceCategoryScore:
        result = await self.session.execute(
            select(PerformanceCategoryScore).where(
                PerformanceCategoryScore.evaluation_id == evaluation_id,
                PerformanceCategoryScore.category_id == category_id,
                PerformanceCategoryScore.is_deleted == False,  # noqa: E712
            )
        )
        existing = result.scalar_one_or_none()
        if existing:
            existing.score = score
            existing.weight = weight
            existing.scored_by = scored_by
            existing.scored_at = datetime.now(UTC)
            await self.session.flush()
            return existing
        new_score = PerformanceCategoryScore(
            evaluation_id=evaluation_id,
            category_id=category_id,
            score=score,
            weight=weight,
            scored_by=scored_by,
            scored_at=datetime.now(UTC),
        )
        self.session.add(new_score)
        await self.session.flush()
        return new_score

    # ─── 部门权重配置 ───

    async def get_dept_weights(self, category_id: UUID) -> list[PerformanceDeptWeight]:
        result = await self.session.execute(
            select(PerformanceDeptWeight).where(
                PerformanceDeptWeight.category_id == category_id,
                PerformanceDeptWeight.is_deleted == False,  # noqa: E712
            )
        )
        return list(result.scalars().all())

    async def get_dept_weight(self, category_id: UUID, department: str) -> PerformanceDeptWeight | None:
        result = await self.session.execute(
            select(PerformanceDeptWeight).where(
                PerformanceDeptWeight.category_id == category_id,
                PerformanceDeptWeight.department == department,
                PerformanceDeptWeight.is_deleted == False,  # noqa: E712
            )
        )
        return result.scalar_one_or_none()

    async def upsert_dept_weight(self, category_id: UUID, department: str, weight: float) -> PerformanceDeptWeight:
        existing = await self.get_dept_weight(category_id, department)
        if existing:
            existing.weight = weight
            await self.session.flush()
            return existing
        dw = PerformanceDeptWeight(category_id=category_id, department=department, weight=weight)
        self.session.add(dw)
        await self.session.flush()
        return dw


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


class PositionTrainingRepository:
    """岗位培训内容：岗位培训关联表与 SOP 目录的只读查询。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_by_department(self, department: str) -> list[dict[str, Any]]:
        """部门下配置过培训内容的岗位，以及各自的培训大类。

        岗位培训关联表本应由 SOP 目录上传时派生，但历史数据可能只落在其中一张表，
        所以两表取并集；培训师、培训方式以关联表为准。
        SOP 目录里没填适用岗位的条目不构成培训岗位。
        """
        linked = (await self.session.execute(
            select(PositionTraining).where(
                PositionTraining.department == department,
                PositionTraining.is_deleted.is_(False),
            ).order_by(PositionTraining.sort_order, PositionTraining.training_category)
        )).scalars().all()
        catalog = (await self.session.execute(
            select(SopCatalog).where(
                SopCatalog.department == department,
                SopCatalog.is_deleted.is_(False),
            ).order_by(SopCatalog.category, SopCatalog.sop_number, SopCatalog.file_name)
        )).scalars().all()

        categories_by_position: dict[str, dict[str, dict[str, str | None]]] = {}
        for linked_row in linked:
            category = categories_by_position.setdefault(linked_row.position_name, {}).setdefault(
                linked_row.training_category,
                {"training_category": linked_row.training_category, "trainer": None, "training_method": None},
            )
            category["trainer"] = category["trainer"] or linked_row.trainer
            category["training_method"] = category["training_method"] or linked_row.training_method
        for catalog_row in catalog:
            if not catalog_row.position_name:
                continue
            name = catalog_row.category or catalog_row.file_name
            categories_by_position.setdefault(catalog_row.position_name, {}).setdefault(
                name,
                {"training_category": name, "trainer": None, "training_method": None},
            )
        return [
            {"position_name": position, "categories": list(categories.values())}
            for position, categories in sorted(categories_by_position.items())
        ]


class EmailLogRepository:
    """email_logs 查询（通知记录页）。"""

    @staticmethod
    async def list_logs(
        session: AsyncSession,
        page: int,
        page_size: int,
        hr_scope: "HrAccessContext | None" = None,
    ) -> tuple[int, list[EmailLog]]:
        stmt = select(EmailLog).where(EmailLog.is_deleted.is_(False))
        if hr_scope is not None and not hr_scope.is_unrestricted:
            # 范围受限：离职证明按 employee_id 关联员工部门过滤；
            # offer 邮件无员工归属（employee_id 为空），对受限用户隐藏
            stmt = hr_scope.apply_list_scope(stmt, Employee).where(
                EmailLog.employee_id == Employee.id
            )
        total = (
            await session.execute(select(func.count()).select_from(stmt.subquery()))
        ).scalar() or 0
        rows = (
            await session.execute(
                stmt.order_by(EmailLog.created_at.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).scalars().all()
        return total, rows
