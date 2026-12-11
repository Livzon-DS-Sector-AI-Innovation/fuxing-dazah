"""培训系统的部门顺序：培训管理里的部门下拉、页签、按部门的分组都按人事定的顺序排。

业务背景：人事定了培训系统的部门顺序（高管、QA、QC、菌种、发一、发二、提一…行政）。
系统里存的是部门全名，且新旧组织架构并存（名单的体现部门还是「发酵工程一部」，
员工档案已经是「发酵工程部」），所以按关键字匹配；不在清单里的部门排在清单之后，
「未分类」固定垫底。分页列表靠数据库排序，SQL 表达式必须与 Python 排序始终一致。
共享开发库有真实名单和部门，接口用例自己造的部门名都带随机后缀，
断言只看自己造的那几个部门之间的先后。
"""

import uuid
from collections.abc import Sequence
from datetime import date

from httpx import AsyncClient
from sqlalchemy import String, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.employee_sync.service import EmployeeSyncService
from app.modules.hr.models import (
    HrDepartment,
    HrTrainer,
    SopCatalog,
    TrainingLedger,
    TrainingRosterProfile,
)
from app.modules.hr.service.factory_training import compute_level1_roster
from app.modules.hr.service.training_department_order import (
    _UNLISTED_RANK,
    TRAINING_DEPARTMENT_ORDER,
    sort_by_training_department,
    sort_training_departments,
    training_department_order_sql,
    training_department_rank,
)


def _rand() -> str:
    return uuid.uuid4().hex[:8].upper()


# 人事给的那 24 个顺序位，换成系统里的部门全名（新旧架构各写一种）
_HR_ORDER_IN_FULL_NAMES = [
    "高管",
    "质量保证部（QA部）",
    "质量控制部（QC部）",
    "菌种中心",
    "发酵工程一部",
    "发酵工程二部",
    "提炼工程一部",
    "提炼工程二部",
    "提炼工程四部",
    "提炼工程五部",
    "提炼工程六部",
    "精制工程一部",
    "法规注册部",
    "生产部",
    "仓储部",
    "发酵工程中心",
    "提炼半合成工程中心",
    "提炼技术精进中心",
    "安全工程中心",
    "环保工程中心",
    "设备动力部",
    "财务部",
    "采购部",
    "人力资源部",
    "行政后勤部",
]


class TestTrainingDepartmentOrder:
    def test_departments_come_out_in_hr_order(self) -> None:
        """打乱的部门按人事给的 24 个顺序位排，一个不漏、不多。"""
        shuffled = list(reversed(_HR_ORDER_IN_FULL_NAMES))
        assert shuffled != _HR_ORDER_IN_FULL_NAMES
        assert sort_training_departments(shuffled) == _HR_ORDER_IN_FULL_NAMES
        assert len(TRAINING_DEPARTMENT_ORDER) == len(_HR_ORDER_IN_FULL_NAMES)

    def test_new_and_old_department_names_share_one_position(self) -> None:
        """同一个顺序位下的新旧部门名先后一致：档案改名不改顺序。"""
        assert sort_training_departments(["动力部", "仓储部", "设备工程部", "生产管理部"]) == [
            "生产管理部", "仓储部", "动力部", "设备工程部",
        ]
        # 生产管理部（生产）在仓储前，动力部 / 设备工程部（设备）在仓储后
        assert training_department_rank("生产管理部") == training_department_rank("生产部")
        assert training_department_rank("动力部") == training_department_rank("设备动力部")
        assert training_department_rank("发酵工程部") == training_department_rank("发酵工程中心")

    def test_numbered_department_ranks_before_the_generic_one(self) -> None:
        """「发酵工程一部 / 二部」各占发一、发二的位，不被并进后面的「发酵工程」。"""
        ordered = sort_training_departments(
            ["发酵工程中心", "发酵工程二部", "仓储部", "发酵工程一部", "提炼半合成工程中心"]
        )
        assert ordered == [
            "发酵工程一部", "发酵工程二部", "仓储部", "发酵工程中心", "提炼半合成工程中心",
        ]
        assert sort_training_departments(
            ["提炼半合成工程中心", "提炼工程二部", "提炼技术精进中心", "提炼工程一部"]
        ) == ["提炼工程一部", "提炼工程二部", "提炼半合成工程中心", "提炼技术精进中心"]

    def test_unlisted_departments_go_after_the_list_in_original_order(self) -> None:
        """清单里没有的部门排在最后，彼此保持传进来的先后（不乱序、不丢）。"""
        assert sort_training_departments(["甲部门", "财务部", "乙部门", "高管", "丙部门"]) == [
            "高管", "财务部", "甲部门", "乙部门", "丙部门",
        ]
        assert training_department_rank("甲部门") == _UNLISTED_RANK
        assert training_department_rank(None) == _UNLISTED_RANK
        assert training_department_rank("") == _UNLISTED_RANK

    def test_uncategorized_is_always_last(self) -> None:
        """「未分类」不是真实部门：排在所有部门（包括清单外的）后面。"""
        assert sort_training_departments(["未分类", "甲部门", "行政后勤部"]) == [
            "行政后勤部", "甲部门", "未分类",
        ]
        # 名单里带「未分类」字样的真实部门名不算「未分类」
        assert training_department_rank("未分类人员") == _UNLISTED_RANK

    def test_duplicates_and_blanks_are_dropped(self) -> None:
        """下拉里同名部门只出现一次，空值不出现在下拉里。"""
        assert sort_training_departments(["仓储部", None, "", "仓储部", "  ", "高管"]) == [
            "高管", "仓储部",
        ]

    def test_sort_objects_keeps_original_order_within_a_department(self) -> None:
        """按部门给一组对象排序：同部门 / 同顺序位的保持原有先后。"""
        rows = [
            {"department": "仓储部", "employee_number": "3"},
            {"department": "高管", "employee_number": "9"},
            {"department": "仓储部", "employee_number": "1"},
            {"department": "财务部", "employee_number": "5"},
        ]
        ordered = sort_by_training_department(rows, key=lambda r: r["department"])
        assert [r["employee_number"] for r in ordered] == ["9", "3", "1", "5"]


class TestSqlOrderMatchesPython:
    """内训师、部门培训人员是分页列表，排序在数据库里做；两边必须是同一个顺序。"""

    @staticmethod
    async def _sql_ranks(db_session: AsyncSession, names: Sequence[str | None]) -> list[int]:
        source = union_all(*(
            select(literal(name, String).label("department")) for name in names
        )).subquery()
        column = source.c.department
        rows = await db_session.execute(
            select(training_department_order_sql(column).label("rank")).select_from(source)
        )
        return [row[0] for row in rows.all()]

    async def test_sql_expression_ranks_like_python(self, db_session: AsyncSession) -> None:
        """每个部门名在 SQL 里算出的顺序位与 Python 一致：含新旧写法、清单外、空值。"""
        names: list[str | None] = [
            *_HR_ORDER_IN_FULL_NAMES,
            "发酵工程部", "设备工程部", "动力部", "生产管理部",
            "qa中心", "Qc室",  # 关键字不分大小写
            "未分类", "甲部门", "AI创新部", None,
        ]
        assert await self._sql_ranks(db_session, names) == [
            training_department_rank(name) for name in names
        ]

    async def test_sql_and_python_agree_on_every_department_in_the_database(
        self, db_session: AsyncSession,
    ) -> None:
        """部门表与培训人员名单里现存的全部部门名（含已撤销的旧名），两边顺序位逐一相同。"""
        names = [name for name in await _department_names_in_database(db_session) if name]
        assert names, "开发库里应有部门数据，空库跑不出这条守护"
        assert await self._sql_ranks(db_session, names) == [
            training_department_rank(name) for name in names
        ]

    async def test_sql_orders_rows_like_python(self, db_session: AsyncSession) -> None:
        """用 SQL 表达式排序的结果，与 Python 排序的结果一致（这些名字顺序位各不相同）。"""
        names = sorted(_HR_ORDER_IN_FULL_NAMES + ["未分类", "甲部门"], reverse=True)
        source = union_all(*(
            select(literal(name, String).label("department")) for name in names
        )).subquery()
        sql_ordered = await db_session.execute(
            select(source.c.department).order_by(training_department_order_sql(source.c.department))
        )
        assert [row[0] for row in sql_ordered.all()] == sort_training_departments(names)


async def _department_names_in_database(db_session: AsyncSession) -> list[str | None]:
    """部门表与培训人员名单（体现部门、实际部门）里现存的全部部门名，去重后按名称排。"""
    names: list[str | None] = list((await db_session.execute(
        select(HrDepartment.name).where(HrDepartment.is_deleted.is_(False))
    )).scalars().all())
    for column in (TrainingRosterProfile.department, TrainingRosterProfile.actual_department):
        names += list((await db_session.execute(
            select(column).where(
                TrainingRosterProfile.is_deleted.is_(False), column.isnot(None), column != "",
            ).distinct()
        )).scalars().all())
    return sorted(set(names), key=lambda name: name or "")


async def _add_roster_person(
    db_session: AsyncSession, department: str
) -> TrainingRosterProfile:
    """在名单上造一个在职的人（工号、姓名、部门都带随机后缀）。"""
    profile = TrainingRosterProfile(
        employee_number=f"DO{_rand()}",
        name=f"顺序人{_rand()}",
        department=department,
        position="操作工",
        status="在职",
    )
    db_session.add(profile)
    await db_session.flush()
    return profile


def _ranks(names: list[str]) -> list[int]:
    return [training_department_rank(name) for name in names]


class TestRosterRowsOrder:
    """培训人员名单「全部」页签的表格、下载名单、花名册共用同一个名单查询，人员按部门分组。"""

    async def test_people_are_grouped_in_hr_order(
        self, db_session: AsyncSession,
    ) -> None:
        """名单查询按部门分组：部门按人事顺序、同一部门内按工号（不再按部门名的字符序）。"""
        executive, warehouse, admin = (
            f"高管{_rand()}", f"仓储部{_rand()}", f"行政后勤部{_rand()}",
        )
        first = await _add_roster_person(db_session, warehouse)
        second = await _add_roster_person(db_session, warehouse)
        await _add_roster_person(db_session, admin)
        await _add_roster_person(db_session, executive)
        # 造的人工号是随机的：把仓储部两个人固定成先后两个工号，断言同部门内按工号
        first.employee_number, second.employee_number = f"DOA{_rand()}", f"DOB{_rand()}"
        await db_session.flush()

        rows, _total = await EmployeeSyncService(db_session).training_roster(
            page=1, page_size=1_000_000,
        )
        grouped: list[str] = []
        for row in rows:
            if not grouped or grouped[-1] != row["department"]:
                grouped.append(row["department"])
        assert _ranks(grouped) == sorted(_ranks(grouped)), grouped
        assert [d for d in grouped if d in {executive, warehouse, admin}] == [
            executive, warehouse, admin,
        ]
        warehouse_numbers = [r["employee_number"] for r in rows if r["department"] == warehouse]
        assert warehouse_numbers == [first.employee_number, second.employee_number]
        assert warehouse_numbers == sorted(warehouse_numbers)


class TestDepartmentDropdownEndpoints:
    """培训管理里「选部门」的几个下拉：接口返回的顺序就是页面下拉的顺序。"""

    async def test_roster_departments_follow_hr_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """培训通知 / 台账新建 / 资料下载 / SOP 登记的部门下拉 = 名单体现部门，按人事顺序排。"""
        executive, warehouse, admin = (
            f"高管{_rand()}", f"仓储部{_rand()}", f"行政后勤部{_rand()}",
        )
        for department in (admin, executive, warehouse, "未分类"):
            await _add_roster_person(db_session, department)

        res = await client.get("/api/v1/hr/employee-sync/training-roster/departments")
        assert res.status_code == 200, res.text
        names = [item["department"] for item in res.json()["data"]]
        assert _ranks(names) == sorted(_ranks(names)), names
        assert names.index(executive) < names.index(warehouse) < names.index(admin)
        assert names[-1] == "未分类"
        # 同一顺序位的新旧部门名挨在一起：自己造的「高管X」紧跟真实的高管
        assert abs(names.index(executive) - names.index("高管")) == 1

    async def test_ledger_departments_follow_hr_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """培训台账筛选的部门下拉（台账里出现过的部门）按人事顺序排。"""
        executive, admin = f"高管{_rand()}", f"行政后勤部{_rand()}"
        for department in (admin, executive):
            person = await _add_roster_person(db_session, department)
            db_session.add(TrainingLedger(
                employee_number=person.employee_number, training_date=date(2026, 12, 1),
                training_subject=f"顺序课{_rand()}",
            ))
        await db_session.flush()

        res = await client.get("/api/v1/hr/training-ledgers/admin/departments")
        assert res.status_code == 200, res.text
        names = res.json()["data"]
        assert _ranks(names) == sorted(_ranks(names)), names
        assert names.index(executive) < names.index(admin)

    async def test_sop_catalog_departments_follow_hr_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """年度计划新建明细的部门下拉取 SOP 目录部门，按人事顺序排。"""
        warehouse, admin = f"仓储部{_rand()}", f"行政后勤部{_rand()}"
        for department in (admin, warehouse):
            db_session.add(SopCatalog(file_name=f"顺序文件{_rand()}.docx", department=department))
        await db_session.flush()

        res = await client.get("/api/v1/hr/sop-catalog/departments")
        assert res.status_code == 200, res.text
        names = res.json()["data"]
        assert _ranks(names) == sorted(_ranks(names)), names
        assert names.index(warehouse) < names.index(admin)

    async def test_trainers_list_groups_departments_in_hr_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """内训师台账按部门分组、部门按人事顺序排（分页在数据库里排，不是只排当前页）。"""
        tag = _rand()
        executive, warehouse, admin = (
            f"高管{tag}", f"仓储部{tag}", f"行政后勤部{tag}",
        )
        # 姓名故意反着排：部门的先后不能被姓名带跑
        for name, department in (("丙", admin), ("乙", warehouse), ("甲", executive)):
            db_session.add(HrTrainer(name=f"讲师{tag}{name}", department=department))
        await db_session.flush()

        res = await client.get("/api/v1/hr/trainers", params={"keyword": tag})
        assert res.status_code == 200, res.text
        assert [row["department"] for row in res.json()["data"]] == [
            executive, warehouse, admin,
        ]

    async def test_factory_level1_departments_follow_hr_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """厂级培训「发起部门 / 全员参加一级培训的部门」下拉按人事顺序排。"""
        executive, warehouse, admin = (
            f"高管{_rand()}", f"仓储部{_rand()}", f"行政后勤部{_rand()}",
        )
        for department in (admin, executive, warehouse):
            await _add_roster_person(db_session, department)

        res = await client.get("/api/v1/hr/factory-training/suggest-level1-departments")
        assert res.status_code == 200, res.text
        names = res.json()["data"]["departments"]
        assert _ranks(names) == sorted(_ranks(names)), names
        assert names.index(executive) < names.index(warehouse) < names.index(admin)


class TestLevel1RosterOrder:
    async def test_rows_are_grouped_in_hr_order(
        self, db_session: AsyncSession,
    ) -> None:
        """一级名单按部门分组出签到表：发起部门排在人事顺序里它该在的位置，不固定排第一。"""
        executive, warehouse, admin = (
            f"高管{_rand()}", f"仓储部{_rand()}", f"行政后勤部{_rand()}",
        )
        first = await _add_roster_person(db_session, warehouse)
        second = await _add_roster_person(db_session, warehouse)
        await _add_roster_person(db_session, admin)
        await _add_roster_person(db_session, executive)

        result = await compute_level1_roster(
            db_session, initiator_department=warehouse,
            level1_all_departments=[admin, executive],
        )
        departments: list[str] = []
        for row in result["rows"]:
            if row["department"] in {executive, warehouse, admin} and (
                not departments or departments[-1] != row["department"]
            ):
                departments.append(row["department"])
        assert departments == [executive, warehouse, admin]
        # 同一部门内保持工号先后
        warehouse_numbers = [
            r["employee_number"] for r in result["rows"] if r["department"] == warehouse
        ]
        assert warehouse_numbers == sorted([first.employee_number, second.employee_number])
        assert list(result["dept_plan"]) == sort_training_departments(result["dept_plan"])
