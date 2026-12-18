"""员工档案数据访问。"""

import logging
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Select, asc, desc, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.employee_sync.variety_scope import number_visible_condition
from app.modules.hr.models.employee import Employee
from app.modules.hr.models.organization import HrDepartment
from app.modules.hr.models.training import TrainingRosterProfile

logger = logging.getLogger(__name__)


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
        visible_employee_numbers: frozenset[str] | None = None,
        restricted_departments: frozenset[str] = frozenset(),
        named_employee_numbers: frozenset[str] = frozenset(),
        page: int = 1,
        page_size: int = 20,
        sort_by: str = "department",
        sort_order: str = "asc",
    ) -> tuple[list[Employee], int]:
        stmt = select(Employee).where(Employee.is_deleted.is_(False))

        scope_cond: ColumnElement[bool] | None = None
        if departments:
            # 多部门数据范围：SQL 层过滤（先过滤后分页，避免页内容稀疏/为空）
            scope_cond = Employee.department.in_(departments)
        elif department:
            scope_cond = Employee.department.ilike(f"{department}%")
        if named_employee_numbers:
            # 授权「指定人员」（部门数据权限）：不受部门范围限制，OR 在部门条件上
            named_cond = Employee.employee_number.in_(named_employee_numbers)
            scope_cond = named_cond if scope_cond is None else or_(scope_cond, named_cond)
        if scope_cond is not None:
            stmt = stmt.where(scope_cond)
        if visible_employee_numbers is not None:
            # 品种限定（部门数据权限）：不在可见工号集里的人隐藏；不在名单上的人按档案
            # 部门判——落在 restricted_departments（带品种限定的范围部门）里一并收窄
            stmt = stmt.where(number_visible_condition(
                Employee.employee_number, visible_employee_numbers,
                department_column=Employee.department,
                restricted_departments=restricted_departments,
            ))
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
        visible_employee_numbers: frozenset[str] | None = None,
        restricted_departments: frozenset[str] = frozenset(),
        named_employee_numbers: frozenset[str] = frozenset(),
    ) -> dict[str, list[str]]:
        """聚合各可枚举字段的现有取值，作为筛选下拉选项。

        员工表体量小（数百行），一次查询拉所需列后内存去重即可；
        选项跟随数据变化，避免硬编码枚举过期。
        visible_employee_numbers 非空时按品种限定收窄（与员工列表同口径，名单外的人
        按 restricted_departments 判归属）；
        named_employee_numbers 是授权「指定人员」，不受部门范围限制（与员工列表同口径）。
        """
        cols = [getattr(Employee, f) for f in self.ENUM_FILTER_FIELDS]
        stmt = select(*cols).where(Employee.is_deleted.is_(False))
        scope_cond: ColumnElement[bool] | None = None
        if departments:
            scope_cond = Employee.department.in_(departments)
        if employee_number:
            # self_only：选项收敛到本人档案的字段值
            scope_cond = Employee.employee_number == employee_number
        if named_employee_numbers:
            named_cond = Employee.employee_number.in_(named_employee_numbers)
            scope_cond = named_cond if scope_cond is None else or_(scope_cond, named_cond)
        if scope_cond is not None:
            stmt = stmt.where(scope_cond)
        if visible_employee_numbers is not None:
            stmt = stmt.where(number_visible_condition(
                Employee.employee_number, visible_employee_numbers,
                department_column=Employee.department,
                restricted_departments=restricted_departments,
            ))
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

    async def upsert_by_employee_number(self, data: dict[str, Any]) -> bool:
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

    def _apply_filters(self, stmt: Select[Any], **filters: Any) -> Select[Any]:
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

    async def group_count(self, field_name: str, **filters: Any) -> list[dict[str, Any]]:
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

    async def get_distinct_values(self, field_name: str, **filters: Any) -> list[str]:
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

    async def list_roster_variety_rows(
        self, department: str,
    ) -> list[tuple[str | None, str | None]]:
        """培训名单上指定部门人员的（品种, 兼任品种）原始行（异动种类字典聚合用）。

        人员口径 = 培训人员名单（脱敏独立数据集），只认体现部门
        （与按部门带入人员的口径一致，兼任部门不参与）；
        「厂级」= 全厂培训，取写了真实体现部门的人（「未分类」不是体现部门、不算）。
        """
        conditions = [
            TrainingRosterProfile.is_deleted == False,  # noqa: E712
            TrainingRosterProfile.status == '在职',
        ]
        if department == "厂级":
            conditions += [
                TrainingRosterProfile.department.isnot(None),
                TrainingRosterProfile.department != "",
                TrainingRosterProfile.department != "未分类",
            ]
        else:
            conditions.append(TrainingRosterProfile.department == department)
        rows = (await self.session.execute(
            select(TrainingRosterProfile.variety, TrainingRosterProfile.concurrent_variety)
            .where(*conditions)
        )).all()
        return [(row[0], row[1]) for row in rows]
