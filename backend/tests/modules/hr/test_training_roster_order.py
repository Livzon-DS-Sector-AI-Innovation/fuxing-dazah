"""培训人员名单排序：部门按培训系统的部门顺序，部门内按职位由高到低、同小组排在一起。

业务背景（2026-12-11 用户口径，当天两轮）：名单按职位由高到低排；部门内分多个小组的
（如 QC 分仪器组、理化组），同一个组要排在一起，组长排在各组最前面——
报表用职级 → 小组（按组里职位最高的人）→ 组长 / 班长在前 → 职级 → 工号。
名单页、下载名单、花名册 / 个人培训登记表取人都走同一个名单查询。排序在数据库侧做
（分页列表），SQL 表达式必须与 Python 排序位始终一致。共享开发库有真实名单，
用例自己造的部门名、工号都带随机串，断言只看自己造的那几个人之间的先后；
小组之间的高低用职级拉开，不依赖数据库的中文排序规则。
"""

from io import BytesIO
from typing import Any

from docx import Document
from httpx import AsyncClient
from openpyxl import load_workbook
from sqlalchemy import String, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.employee_sync.report_level import (
    LEVEL_DIRECTOR,
    LEVEL_MANAGER,
    LEVEL_OTHER,
    REPORT_LEVEL_RANK,
    compute_report_level,
    group_leader_rank,
    group_leader_rank_sql,
    level_rank,
    level_rank_sql,
    position_rank,
    position_rank_sql,
    report_level_rank,
    report_level_rank_sql,
    report_level_sql,
)
from app.modules.hr.models import TrainingRosterProfile
from tests.modules.hr.conftest import _rand

_LIST_URL = "/api/v1/hr/employee-sync/training-roster"
_EXPORT_URL = "/api/v1/hr/employee-sync/training-roster/export"
_REORDER_URL = "/api/v1/hr/employee-sync/training-roster/reorder"


async def _add_person(
    db_session: AsyncSession, *,
    number: str, name: str, department: str, level: str | None,
    duty: str | None = None, job_category: str | None = None,
) -> None:
    """往培训人员名单里放一个人；职级 / 职务 / 岗位类别决定排序位。"""
    db_session.add(TrainingRosterProfile(
        employee_number=number, name=name, department=department, position="操作工",
        duty=duty, job_category=job_category, level=level, status="在职",
    ))
    await db_session.flush()


async def _numbers(client: AsyncClient, params: dict[str, Any]) -> list[str]:
    """名单接口返回的工号先后（即名单页的行序）。"""
    res = await client.get(_LIST_URL, params={**params, "page_size": 500})
    assert res.status_code == 200, res.text
    return [row["employee_number"] for row in res.json()["data"]]


def _seed(tag: str, index: int) -> str:
    """同一个人的工号 / 姓名：工号带序号，数字越小越靠前（与职位高低无关，用来区分排序依据）。"""
    return f"SO{tag}{index:02d}"


# ─── 排序位（纯函数） ───


class TestRankFunctions:
    def test_management_track_ranks_before_specialist_track(self) -> None:
        """职级排序位：M 序列整体排在 S 序列之前（M1 也高于 S13），同序列数字大的在前。"""
        assert level_rank("M3") > level_rank("M1")
        assert level_rank("M1") > level_rank("S13")
        assert level_rank("S13") > level_rank("S12") > level_rank("S7") > level_rank("S1")

    def test_unrecognized_levels_are_lowest(self) -> None:
        """实习生 / 空值 / 认不出的写法排序位为 0，排在所有 S 职级之后、彼此不分先后。"""
        assert level_rank("S1") > level_rank("实习生")
        assert level_rank("实习生") == level_rank(None) == level_rank("") == level_rank("实习转试用S7")
        assert level_rank("实习生") == 0

    def test_report_level_rank_orders_general_manager_first(self) -> None:
        """报表用职级排序位：总经理级及以上 > 总监级 > 经理级 > 其他人员；认不出的按其他人员。"""
        assert report_level_rank("总经理级及以上") > report_level_rank("总监级")
        assert report_level_rank("总监级") > report_level_rank("经理级")
        assert report_level_rank("经理级") > report_level_rank("其他人员")
        assert report_level_rank(None) == report_level_rank("其他人员")
        assert report_level_rank("不认识的取值") == REPORT_LEVEL_RANK["其他人员"]

    def test_position_rank_reports_report_level_before_level(self) -> None:
        """报表用职级 + 职级合成的排序位：报表用职级高一级就压过所有职级（其他人员的 M2 排在经理级的 M1 之后），
        同级再比职级——小组之间比「组里职位最高的人」用的是它。"""
        assert position_rank(LEVEL_DIRECTOR, "S3") > position_rank(LEVEL_MANAGER, "M9")
        assert position_rank(LEVEL_MANAGER, "M1") > position_rank(LEVEL_OTHER, "M2")
        assert position_rank(LEVEL_OTHER, "S9") > position_rank(LEVEL_OTHER, "S8")
        assert position_rank(LEVEL_OTHER, "S9") > position_rank(LEVEL_OTHER, "实习生")

    def test_group_leader_rank_puts_leader_first_deputy_second(self) -> None:
        """小组负责人的排序位：组长 / 班长（含带前缀的「仪器组组长」「机修班长」）0，
        副组长 / 副班长（含「仪表副班长」）1，其余 2；首尾的半角 / 全角空格不影响判断。"""
        assert group_leader_rank("组长") == 0
        assert group_leader_rank("仪器组组长") == group_leader_rank("机修班长") == 0
        assert group_leader_rank("\u3000叉车组长 ") == 0
        assert group_leader_rank("副组长") == group_leader_rank("仪表副班长") == 1
        assert group_leader_rank("仪器组组员") == group_leader_rank("主管") == 2
        assert group_leader_rank("常务副总经理") == 2  # 不是小组负责人
        assert group_leader_rank("") == group_leader_rank(None) == 2


# ─── SQL 与 Python 一致 ───


class TestSqlMatchesPython:
    async def test_sql_ranks_match_python_ranks(self, db_session: AsyncSession) -> None:
        """测试目标：名单在数据库侧排序，两个排序位的 SQL 表达式必须与 Python 规则逐个输入一致，
        否则页面顺序与规则对不上。输入覆盖小写 / 首尾空白（含全角空格）/ 空值 / 认不出的写法——
        认不出的职级不能在 SQL 里被拿去转整数而报错。"""
        cases: list[tuple[str | None, str | None, str | None]] = [
            ("M8", "总经理", "管理"),
            ("M6", "人力资源总监", "管理"),
            ("M4", "财务总监", "管理"),
            ("M3", "经理", "管理"),
            ("M1", "高级工程师", "管理"),
            ("m2", "副经理", "管理"),
            ("\u3000M2\u3000", "副经理", "管理"),
            ("S13", "高级经理", "管理"),
            ("S13", "主管", "管理"),
            ("S12", "主管", "管理"),
            ("s7", "操作工", "生产"),
            ("S1", None, None),
            ("实习转试用S7", "工艺员", "工艺"),
            ("实习生", "工艺员", "工艺"),
            (None, None, None),
            ("", "", ""),
        ]
        stmt = union_all(*[
            select(
                literal(level, String).label("level"),
                literal(duty, String).label("duty"),
                literal(category, String).label("category"),
                level_rank_sql(literal(level, String)).label("level_rank"),
                report_level_rank_sql(report_level_sql(
                    literal(level, String), literal(duty, String), literal(category, String),
                )).label("report_rank"),
                position_rank_sql(
                    report_level_rank_sql(report_level_sql(
                        literal(level, String), literal(duty, String), literal(category, String),
                    )),
                    level_rank_sql(literal(level, String)),
                ).label("position_rank"),
            )
            for level, duty, category in cases
        ])
        rows = (await db_session.execute(stmt)).all()

        assert len(rows) == len(cases)
        for (level, duty, category), row in zip(cases, rows, strict=True):
            report_level = compute_report_level(level, duty, category)
            assert row.level_rank == level_rank(level), (level, duty, category)
            assert row.report_rank == report_level_rank(report_level), (level, duty, category)
            assert row.report_rank == REPORT_LEVEL_RANK[report_level]
            assert row.position_rank == position_rank(report_level, level), (level, duty, category)

    async def test_sql_group_leader_ranks_match_python(self, db_session: AsyncSession) -> None:
        """测试目标：「小组负责人在前」在数据库侧（排序用）与 Python 规则逐个输入一致，
        覆盖正职、带前缀的职务、副职、首尾全角空格、空值——否则页面上组长会排错位置。"""
        duties: list[str | None] = [
            "组长", "仪器组组长", "叉车组长", "机修班长", "\u3000仪表副班长 ", "副组长",
            "仪表副班长", "仪器组组员", "主管", "副经理", "", None,
        ]
        stmt = union_all(*[
            select(
                literal(duty, String).label("duty"),
                group_leader_rank_sql(literal(duty, String)).label("leader_rank"),
            )
            for duty in duties
        ])
        rows = (await db_session.execute(stmt)).all()

        assert len(rows) == len(duties)
        for duty, row in zip(duties, rows, strict=True):
            assert row.leader_rank == group_leader_rank(duty), duty
        assert [row.leader_rank for row in rows] == [0, 0, 0, 0, 1, 1, 1, 2, 2, 2, 2, 2]


# ─── 名单接口 / 下载名单 / 花名册 ───


class TestRosterOrder:
    async def test_department_lists_positions_high_to_low(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：同一部门内按 报表用职级 → 职级 由高到低排；工号小的基层员工不再因为工号
        排在领导前面。工号故意按职位从低到高编（职位越高工号越大），排出来必须是倒序。"""
        tag = _rand()
        dept = f"名单排序部{tag}"
        people: list[tuple[int, str, str | None, str | None]] = [
            (1, "S3", "操作工", "生产"),      # 最基层，工号最小
            (2, "S7", "操作工", "生产"),
            (3, "S9", "班长", "生产"),
            (4, "S12", "主管", "管理"),
            (5, "M2", "副经理", "管理"),
            (6, "M6", "总监", "管理"),
            (7, "M8", "总经理", "管理"),
            (8, "实习生", None, None),        # 实习生排在所有职级之后
        ]
        for index, level, duty, category in people:
            await _add_person(
                db_session, number=_seed(tag, index), name=f"排序人{tag}{index}",
                department=dept, level=level, duty=duty, job_category=category,
            )

        numbers = await _numbers(client, {"department": dept})

        assert numbers == [
            _seed(tag, 7),  # 总经理级及以上
            _seed(tag, 6),  # 总监级
            _seed(tag, 5),  # 经理级
            _seed(tag, 4),  # 其他人员 S12
            _seed(tag, 3),  # 其他人员 S9
            _seed(tag, 2),  # 其他人员 S7
            _seed(tag, 1),  # 其他人员 S3
            _seed(tag, 8),  # 实习生
        ]

    async def test_same_position_falls_back_to_employee_number(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：报表用职级和职级都相同的人按工号排，顺序稳定（翻页不会来回跳）。"""
        tag = _rand()
        dept = f"同职级部{tag}"
        for index, (level, duty, category) in enumerate(
            [("S9", "工艺员", "工艺"), ("S9", "班长", "生产"), ("S9", "组长", "生产")], start=1,
        ):
            # 姓名故意倒着编：并列时不按姓名排
            await _add_person(
                db_session, number=_seed(tag, index), name=f"并列人{tag}{9 - index}",
                department=dept, level=level, duty=duty, job_category=category,
            )

        assert await _numbers(client, {"department": dept}) == [
            _seed(tag, 1), _seed(tag, 2), _seed(tag, 3),
        ]

    async def test_management_track_ranks_before_specialist_within_same_report_level(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：同为「经理级」时 M 序列排在 S 序列之前，同序列数字大的在前——
        S13 及以上、岗位类别管理、职务含「经理」的人也是经理级，不能因为数字大就排到 M 序列前面。"""
        tag = _rand()
        dept = f"经理级部{tag}"
        for index, (level, duty) in enumerate(
            [("S13", "高级经理"), ("S14", "经理"), ("M1", "副经理"), ("M3", "经理")], start=1,
        ):
            await _add_person(
                db_session, number=_seed(tag, index), name=f"经理级人{tag}{index}",
                department=dept, level=level, duty=duty, job_category="管理",
            )

        assert await _numbers(client, {"department": dept}) == [
            _seed(tag, 4),  # M3
            _seed(tag, 3),  # M1
            _seed(tag, 2),  # S14
            _seed(tag, 1),  # S13
        ]

    async def test_department_order_still_comes_first(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：部门顺序仍在最前——人事定的部门顺序（QA 在 QC 前）不受部门内排序影响，
        QC 的领导不会排到 QA 的基层员工前面。"""
        tag = _rand()
        qa, qc = f"质量保证部（QA部）{tag}", f"质量控制部（QC部）{tag}"
        await _add_person(
            db_session, number=_seed(tag, 1), name=f"顺序人{tag}1",
            department=qa, level="S3", duty="操作工", job_category="生产",
        )
        await _add_person(
            db_session, number=_seed(tag, 2), name=f"顺序人{tag}2",
            department=qc, level="M6", duty="总监", job_category="管理",
        )

        assert await _numbers(client, {"keyword": tag}) == [_seed(tag, 1), _seed(tag, 2)]

    async def test_export_follows_the_list_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：「下载名单」Excel 与名单页同一个顺序（两处共用一个查询）。"""
        tag = _rand()
        dept = f"下载排序部{tag}"
        for index, level in [(1, "S3"), (2, "S8"), (3, "S12"), (4, "M2")]:
            await _add_person(
                db_session, number=_seed(tag, index), name=f"下载人{tag}{index}",
                department=dept, level=level, duty="副经理" if level == "M2" else "操作工",
                job_category="管理" if level == "M2" else "生产",
            )

        res = await client.get(_EXPORT_URL, params={"keyword": tag})
        assert res.status_code == 200, res.text
        ws = load_workbook(BytesIO(res.content)).active
        assert ws is not None
        header = [cell.value for cell in ws[1]]
        number_col = header.index("工号")
        numbers = [row[number_col] for row in ws.iter_rows(min_row=2, values_only=True)]

        assert numbers == [_seed(tag, 4), _seed(tag, 3), _seed(tag, 2), _seed(tag, 1)]

    async def test_roster_word_follows_the_list_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：员工花名册（Word）里部门内的人也按这个顺序排——花名册取人走的是同一个名单查询。"""
        tag = _rand()
        dept = f"花名册排序部{tag}"
        for index, level in [(1, "S3"), (2, "S8"), (3, "M3")]:
            await _add_person(
                db_session, number=_seed(tag, index), name=f"花名册人{tag}{index}",
                department=dept, level=level, duty="经理" if level == "M3" else "操作工",
                job_category="管理" if level == "M3" else "生产",
            )

        res = await client.get("/api/v1/hr/roster", params={"department": dept})
        assert res.status_code == 200, res.text
        table = Document(BytesIO(res.content)).tables[0]
        header = [cell.text.strip() for cell in table.rows[0].cells]
        # 表头格写的是「姓名\nName」（合并单元格会重复出现），取第一格
        name_col = next(i for i, text in enumerate(header) if text.startswith("姓名"))
        names = [
            row.cells[name_col].text.strip()
            for row in table.rows[1:]
            if row.cells[name_col].text.strip().startswith(f"花名册人{tag}")
        ]

        assert names == [f"花名册人{tag}3", f"花名册人{tag}2", f"花名册人{tag}1"]


# ─── 小组：同组连在一起、组长 / 班长在前 ───


async def _seed_group(
    db_session: AsyncSession, tag: str, dept: str,
    people: list[tuple[int, str | None, str | None, str | None]],
) -> None:
    """按 (序号, 职级, 职务, 岗位类别) 造一个部门的人；序号即工号先后，与职位高低无关。"""
    for index, level, duty, category in people:
        await _add_person(
            db_session, number=_seed(tag, index), name=f"小组人{tag}{index}",
            department=dept, level=level, duty=duty, job_category=category,
        )


class TestGroupOrder:
    async def test_same_group_stays_together_with_leader_first(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：同一个小组的人连在一起、组长排在组内最前——只按职级排时工号 1（S9 组员）、
        工号 2（S8 组长）、仪器组两个人会交错在一起；现在理化组三个人必须连着，职级低的组长在最前，
        仪器组（组里最高 S8）整体排在理化组（组里最高 S9）之后。"""
        tag = _rand()
        dept = f"小组排序部{tag}"
        await _seed_group(db_session, tag, dept, [
            (1, "S9", "理化组组员", "理化组"),
            (2, "S8", "理化组组长", "理化组"),
            (3, "S7", "理化组组员", "理化组"),
            (4, "S8", "仪器组组长", "仪器组"),
            (5, "S8", "仪器组组员", "仪器组"),
        ])

        assert await _numbers(client, {"department": dept}) == [
            _seed(tag, 2),  # 理化组组长
            _seed(tag, 1),
            _seed(tag, 3),
            _seed(tag, 4),  # 仪器组组长
            _seed(tag, 5),
        ]

    async def test_deputy_leader_ranks_after_leader(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：组内正职在前、副职其次（「仪表副班长」这类带前缀的副职也算副职），然后才是组员——
        副班长职级（S9）比班长（S8）高也排在班长后面。"""
        tag = _rand()
        dept = f"副职排序部{tag}"
        await _seed_group(db_session, tag, dept, [
            (1, "S9", "仪表副班长", "仪表班组"),
            (2, "S8", "仪表班长", "仪表班组"),
            (3, "S8", "仪表工", "仪表班组"),
            (4, "S8", "仪表工", "仪表班组"),
        ])

        assert await _numbers(client, {"department": dept}) == [
            _seed(tag, 2), _seed(tag, 1), _seed(tag, 3), _seed(tag, 4),
        ]

    async def test_groups_ordered_by_highest_position_inside(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：组与组之间按「组里职位最高的人」排——有 S12 工程师的验证组整体排在组长 S9 的体系组之前
        （只按职级排时体系组组长会插到验证组两个人中间）；组里最高只到 S6 的事务统计排在最后。"""
        tag = _rand()
        dept = f"组间排序部{tag}"
        await _seed_group(db_session, tag, dept, [
            (1, "S9", "体系组组长", "体系组"),
            (2, "S7", "体系组组员", "体系组"),
            (3, "S12", "验证工程师", "验证组"),
            (4, "S8", "验证组组员", "验证组"),
            (5, "S6", "统计员", "事务统计"),
        ])

        assert await _numbers(client, {"department": dept}) == [
            _seed(tag, 3), _seed(tag, 4), _seed(tag, 1), _seed(tag, 2), _seed(tag, 5),
        ]

    async def test_department_leaders_stay_before_every_group(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：部门领导仍在最前——经理级排第一；同一个报表用职级里，领导所在的「管理」组
        （主管 S11）排在有 S12 工程师的小组之前，因为比的是组里职位最高的人。"""
        tag = _rand()
        dept = f"领导在前部{tag}"
        await _seed_group(db_session, tag, dept, [
            (1, "M2", "副经理", "管理"),
            (2, "S11", "主管", "管理"),
            (3, "S12", "验证工程师", "验证组"),
        ])

        assert await _numbers(client, {"department": dept}) == [
            _seed(tag, 1), _seed(tag, 2), _seed(tag, 3),
        ]

    async def test_group_order_does_not_change_with_filters(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：小组之间的先后按名单上整个组的人算，不随筛选变——只看「其他人员」时经理被筛掉，
        主管所在的「管理」组仍排在有 S12 工程师的小组之前，和完整名单里的先后一致
        （否则勾一个筛选，各组的顺序会跳）。"""
        tag = _rand()
        dept = f"筛选稳定部{tag}"
        await _seed_group(db_session, tag, dept, [
            (1, "M2", "副经理", "管理"),
            (2, "S11", "主管", "管理"),
            (3, "S12", "验证工程师", "验证组"),
        ])

        assert await _numbers(client, {"department": dept}) == [
            _seed(tag, 1), _seed(tag, 2), _seed(tag, 3),
        ]
        assert await _numbers(client, {"department": dept, "report_level": LEVEL_OTHER}) == [
            _seed(tag, 2), _seed(tag, 3),
        ]

    async def test_people_without_job_category_form_one_group(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：没填岗位类别的人（空值和空串算同一组）也连在一起，按他们里职位最高的人参与排序——
        只按职级排时 S3 的那个人会被甩到最后，现在他跟着同组的 S9 排在仪器组之前。"""
        tag = _rand()
        dept = f"未分组部{tag}"
        await _seed_group(db_session, tag, dept, [
            (1, "S3", "操作工", None),
            (2, "S9", "操作工", ""),
            (3, "S7", "仪器组组员", "仪器组"),
            (4, "S7", "仪器组组长", "仪器组"),
        ])

        assert await _numbers(client, {"department": dept}) == [
            _seed(tag, 2), _seed(tag, 1), _seed(tag, 4), _seed(tag, 3),
        ]

    async def test_export_keeps_groups_together(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：「下载名单」Excel 里小组同样连在一起、组长在前（与名单页共用一个查询）。"""
        tag = _rand()
        dept = f"小组下载部{tag}"
        await _seed_group(db_session, tag, dept, [
            (1, "S9", "理化组组员", "理化组"),
            (2, "S8", "理化组组长", "理化组"),
            (3, "S8", "仪器组组长", "仪器组"),
        ])

        res = await client.get(_EXPORT_URL, params={"department": dept})
        assert res.status_code == 200, res.text
        ws = load_workbook(BytesIO(res.content)).active
        assert ws is not None
        header = [cell.value for cell in ws[1]]
        number_col = header.index("工号")
        numbers = [row[number_col] for row in ws.iter_rows(min_row=2, values_only=True)]

        assert numbers == [_seed(tag, 2), _seed(tag, 1), _seed(tag, 3)]


# ─── 手动顺序（「调整顺序」抽屉保存后） ───


async def _reorder(
    client: AsyncClient, department: str, numbers: list[str],
) -> None:
    """调「调整顺序」接口保存整部门手动顺序（名单页抽屉保存走的同一条）。"""
    res = await client.put(_REORDER_URL, json={
        "department": department, "employee_numbers": numbers,
    })
    assert res.status_code == 200, res.text


class TestManualOrder:
    async def test_manual_order_overrides_position_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：「调整顺序」保存后，部门内完全按保存的手动顺序排——职级再高也压不过
        手动顺序（总经理被拖到组员后面也认）。没调过的部门照旧自动序（上一批用例守护）。"""
        tag = _rand()
        dept = f"手动排序部{tag}"
        await _seed_group(db_session, tag, dept, [
            (1, "S3", "操作工", "生产"),
            (2, "S12", "主管", "管理"),
            (3, "M8", "总经理", "管理"),
        ])
        # 故意保存成与自动序相反的顺序
        manual = [_seed(tag, 3), _seed(tag, 1), _seed(tag, 2)]
        await _reorder(client, dept, manual)

        assert await _numbers(client, {"department": dept}) == manual

    async def test_person_without_manual_order_sorts_last(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：保存过顺序的部门里，之后才进名单的人（没有手动顺序号）排部门末尾、
        彼此再按职位自动序——新来的领导不会凭职级插到中间。"""
        tag = _rand()
        dept = f"后来者排序部{tag}"
        await _seed_group(db_session, tag, dept, [
            (1, "S3", "操作工", "生产"),
            (2, "S12", "主管", "管理"),
        ])
        await _reorder(client, dept, [_seed(tag, 2), _seed(tag, 1)])
        # 保存之后才进名单的两个人：职级一个最高、一个最低，都只能排在末尾、彼此自动序
        await _add_person(
            db_session, number=_seed(tag, 3), name=f"后来人{tag}3",
            department=dept, level="M8", duty="总经理", job_category="管理",
        )
        await _add_person(
            db_session, number=_seed(tag, 4), name=f"后来人{tag}4",
            department=dept, level="S7", duty="操作工", job_category="生产",
        )

        assert await _numbers(client, {"department": dept}) == [
            _seed(tag, 2), _seed(tag, 1), _seed(tag, 3), _seed(tag, 4),
        ]

    async def test_roster_and_registration_word_follow_manual_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：手动顺序保存后，员工花名册与个人培训登记表（按部门整包）都按它排——
        HR 调完序，导出的两份文件就是调完的顺序（本需求的核心验收点）。"""
        tag = _rand()
        dept = f"手动导出部{tag}"
        await _seed_group(db_session, tag, dept, [
            (1, "S3", "操作工", "生产"),
            (2, "M3", "经理", "管理"),
            (3, "S12", "主管", "管理"),
        ])
        manual = [_seed(tag, 2), _seed(tag, 3), _seed(tag, 1)]
        await _reorder(client, dept, manual)

        res = await client.get("/api/v1/hr/roster", params={"department": dept})
        assert res.status_code == 200, res.text
        table = Document(BytesIO(res.content)).tables[0]
        header = [cell.text.strip() for cell in table.rows[0].cells]
        name_col = next(i for i, text in enumerate(header) if text.startswith("姓名"))
        names = [
            row.cells[name_col].text.strip()
            for row in table.rows[1:]
            if row.cells[name_col].text.strip().startswith(f"小组人{tag}")
        ]
        assert names == [f"小组人{tag}2", f"小组人{tag}3", f"小组人{tag}1"]

        res = await client.get("/api/v1/hr/training-registration", params={"department": dept})
        assert res.status_code == 200, res.text
        # 登记表一人一页一张表，按文档里出现的先后取每张表的姓名格
        doc = Document(BytesIO(res.content))
        assert [t.cell(0, 1).text for t in doc.tables] == [
            f"小组人{tag}2", f"小组人{tag}3", f"小组人{tag}1",
        ]
