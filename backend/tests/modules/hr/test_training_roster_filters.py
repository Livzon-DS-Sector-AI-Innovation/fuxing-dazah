"""培训人员名单的列头筛选：筛选参数、选项聚合、数据范围、导出同口径、权限。

名单页列头筛选仿员工档案——选项是各列在名单上的现有取值，筛选在服务端做
（名单是服务端分页的）。这组用例盯三件事：筛出来的行与 total 一致、筛选结果与
行上显示的值对得上（计算列「报表用职级」有 SQL / Python 两套判定）、「下载名单」
与列表同口径。
"""

from datetime import date
from io import BytesIO
from typing import Any, cast

from httpx import AsyncClient
from openpyxl import load_workbook
from sqlalchemy import null
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import get_hr_scope
from app.modules.hr.employee_sync.config import ROSTER_WORK_STATUSES
from app.modules.hr.employee_sync.report_level import (
    LEVEL_DIRECTOR,
    LEVEL_GM,
    LEVEL_MANAGER,
    LEVEL_OTHER,
    compute_report_level,
)
from app.modules.hr.employee_sync.roster_filters import (
    ROSTER_DATE_FILTER_FIELDS,
    ROSTER_EXACT_FILTER_FIELDS,
    ROSTER_QUALIFICATION_FILTER_FIELD,
)
from app.modules.hr.models import TrainingRosterProfile
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import as_role, scoped_override

_LIST = "/api/v1/hr/employee-sync/training-roster"
_OPTIONS = "/api/v1/hr/employee-sync/training-roster/filter-options"
_EXPORT = "/api/v1/hr/employee-sync/training-roster/export"
# 名单列表单页上限（routes._ROSTER_PAGE_SIZE_CAP）：按部门取人时用它拿全，断言不受分页截断
_PAGE_SIZE = 500


async def _add(db_session: AsyncSession, dept: str, **overrides: Any) -> TrainingRosterProfile:
    """在指定体现部门下造一名单行；工号默认随机，体现部门同时是各用例之间的隔离条件。"""
    values: dict[str, Any] = dict(
        employee_number=_rand("FLT"), name="筛选员工", department=dept, position="操作工",
    )
    values.update(overrides)
    profile = TrainingRosterProfile(**values)
    db_session.add(profile)
    await db_session.flush()
    return profile


async def _list(client: AsyncClient, params: dict[str, Any]) -> tuple[set[str], int]:
    """按参数取名单，返回 (工号集合, total)。"""
    res = await client.get(_LIST, params={"page_size": _PAGE_SIZE, **params})
    assert res.status_code == 200, res.text
    body = res.json()
    return {r["employee_number"] for r in body["data"]}, body["meta"]["total"]


async def _options(client: AsyncClient) -> dict[str, list[str]]:
    res = await client.get(_OPTIONS)
    assert res.status_code == 200, res.text
    return cast("dict[str, list[str]]", res.json()["data"])


# ─── 筛选参数 ───


async def test_exact_filters_keep_matching_rows_and_total(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：每个下拉筛选（精确匹配）只留下取值相等的行，行上的值不被改写，meta.total
    与行数一致——分页组件显示的人数要和筛出来的人对得上。报表用职级是计算列，单独有用例。"""
    dept = _rand("筛选部")
    hits = {
        "actual_department": "发酵一部", "team": "一班", "position": "操作工", "duty": "班长",
        "job_category": "生产", "variety": "万古", "concurrent_variety": "雷帕",
        "education": "本科", "status_category": "转正员工", "work_status": "在岗",
        "certificates": "焊工证", "training_id": "T-0001",
        "dept_head_trainer": "一级培训师", "safety_training_score": "95.5",
    }
    others = {
        "actual_department": "动力部", "team": "二班", "position": "维修工", "duty": "组员",
        "job_category": "后勤辅助", "variety": "达托", "concurrent_variety": "米贝",
        "education": "大专", "status_category": "试用期", "work_status": "产假",
        "certificates": "电工证", "training_id": "T-0002",
        "dept_head_trainer": "部门负责人", "safety_training_score": "88",
    }
    hit_row = await _add(db_session, dept, name="命中甲", **hits)
    other_row = await _add(db_session, dept, name="命中乙", **others)
    # 可筛的列都在这份清单里：以后往清单里加列而这个用例没跟上，会在这里暴露
    assert set(hits) == set(others) == set(ROSTER_EXACT_FILTER_FIELDS) - {"report_level"}

    for field in hits:
        numbers, total = await _list(client, {"department": dept, field: hits[field]})
        assert numbers == {hit_row.employee_number}, field
        assert total == 1, field
        numbers, total = await _list(client, {"department": dept, field: others[field]})
        assert numbers == {other_row.employee_number}, field
        assert total == 1, field


async def test_filters_combine_with_each_other_and_keyword(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：多个筛选之间、与部门页签和搜索关键词之间都是「并且」；条件凑不到一起的人
    （互斥的取值、库里没有的取值）返回空列表且 total 为 0，而不是报错或回到未筛的全量。"""
    dept = _rand("组合部")
    both = await _add(db_session, dept, name="组合甲", position="操作工", education="本科")
    await _add(db_session, dept, name="组合乙", position="操作工", education="大专")
    await _add(db_session, dept, name="组合丙", position="维修工", education="本科")

    assert await _list(client, {"department": dept, "position": "操作工", "education": "本科"}) == (
        {both.employee_number}, 1,
    )
    assert await _list(client, {"department": dept, "position": "组合甲"}) == (set(), 0)
    assert await _list(client, {"department": dept, "position": "操作工", "education": "大专",
                                "work_status": "产假"}) == (set(), 0)
    # 部门页签 + 关键词照常生效：筛选只在它们的范围之内再收
    assert await _list(client, {"department": dept, "keyword": "组合甲", "education": "本科"}) == (
        {both.employee_number}, 1,
    )
    assert await _list(client, {"keyword": "组合甲", "education": "大专"}) == (set(), 0)


async def test_blank_filter_values_are_ignored(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：清空筛选后前端会带上空串（清空的下拉在表单值里是空串而不是消失），接口按
    「不筛」处理，不能把名单筛空。"""
    dept = _rand("清空部")
    row = await _add(db_session, dept, position="操作工", variety="万古")

    numbers, total = await _list(client, {"department": dept, "position": "", "variety": "",
                                          "work_status": "", "report_level": ""})
    assert numbers == {row.employee_number}
    assert total == 1


async def test_date_range_filters_are_inclusive_and_work_one_sided(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：日期列按区间筛，起止两端都含当天；只填一端时按单边筛（某天之后 / 某天之前）；
    没填日期的人不出现在任何区间里。入职日期与另外五个日期列口径相同。"""
    dept = _rand("日期部")
    first = await _add(db_session, dept, name="日期甲", hire_date=date(2020, 1, 1))
    middle = await _add(db_session, dept, name="日期乙", hire_date=date(2021, 6, 15))
    last = await _add(db_session, dept, name="日期丙", hire_date=date(2023, 12, 31))
    undated = await _add(db_session, dept, name="日期丁", hire_date=None)

    async def hire(**params: str) -> tuple[set[str], int]:
        return await _list(client, {"department": dept, **params})

    assert await hire(hire_date_after="2020-01-01", hire_date_before="2021-06-15") == (
        {first.employee_number, middle.employee_number}, 2,
    )
    assert await hire(hire_date_after="2021-01-01") == (
        {middle.employee_number, last.employee_number}, 2,
    )
    assert await hire(hire_date_before="2021-06-15") == (
        {first.employee_number, middle.employee_number}, 2,
    )
    assert undated.employee_number not in (await hire(hire_date_after="2000-01-01"))[0]

    dates = {
        "hire_date": "2020-01-05", "graduation_date": "2019-06-30",
        "departure_date": "2024-03-01", "safety_training_date": "2020-02-01",
        "culture_training_date": "2020-02-02", "gmp_training_date": "2020-02-03",
    }
    assert set(dates) == set(ROSTER_DATE_FILTER_FIELDS)
    dated = await _add(
        db_session, dept, name="六项齐全",
        **{field: date.fromisoformat(day) for field, day in dates.items()},
    )
    for field, day in dates.items():
        assert await hire(**{f"{field}_after": day, f"{field}_before": day}) == (
            {dated.employee_number}, 1,
        ), field
        assert await hire(**{f"{field}_after": "2030-01-01"}) == (set(), 0), field


# ─── 报表用职级（计算列） ───


async def test_report_level_filter_matches_displayed_value(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：按「报表用职级」筛出来的人 = 行上显示的分级等于该档的人。行上的分级是
    Python 即时算的，筛选在数据库里判（两套实现）；这里造一批覆盖各分支的级别 / 职务 /
    岗位类别组合（含首尾空白、小写序列、S13 临界值、非纯序列），逐档比对两边的判定，
    防止以后改分级规则只改了一处、筛选和显示对不上。"""
    dept = _rand("分级部")
    levels = [None, "S12", "S13", "M1", "m2", "实习转试用S7", "\u3000M4", "M3\t", " P15 "]
    duties = [None, "总经理", "副总经理", "总经理助理", "生产总监兼六部经理", "工程师",
              "经理", "班长", " 经理 ", "总经理 "]
    categories = [None, "管理", "技术", " 管理 "]
    profiles = [
        TrainingRosterProfile(
            employee_number=_rand("FLTL"), name="分级员工", department=dept,
            position="操作工", level=level, duty=duty, job_category=category,
        )
        for level in levels for duty in duties for category in categories
    ]
    db_session.add_all(profiles)
    await db_session.flush()
    expected: dict[str, set[str]] = {}
    for profile in profiles:
        expected.setdefault(
            compute_report_level(profile.level, profile.duty, profile.job_category), set(),
        ).add(profile.employee_number)
    # 四档都有人才算比过
    assert set(expected) == {LEVEL_GM, LEVEL_DIRECTOR, LEVEL_MANAGER, LEVEL_OTHER}

    for level_name, numbers in expected.items():
        assert await _list(client, {"department": dept, "report_level": level_name}) == (
            numbers, len(numbers),
        ), level_name

    # 选项按高 → 低排
    assert (await _options(client))["report_level"] == [
        LEVEL_GM, LEVEL_DIRECTOR, LEVEL_MANAGER, LEVEL_OTHER,
    ]


async def test_qualification_filter_matches_any_item(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：「资格」是多选列，按「包含其中一项」筛。历史数据里有 JSON null、空数组，
    甚至存成字符串的，这些行不能让查询报错、也不能被误命中。选项是出现过的单项。"""
    dept = _rand("资格部")
    both = await _add(db_session, dept, qualifications=["执业药师", "中级工程师"])
    welder = await _add(db_session, dept, qualifications=["焊工证"])
    await _add(db_session, dept, qualifications=[])
    await _add(db_session, dept, qualifications=None)
    await _add(db_session, dept, qualifications="执业药师")
    await _add(db_session, dept, qualifications=null())

    for item, numbers in (("执业药师", {both.employee_number}),
                          ("中级工程师", {both.employee_number}),
                          ("焊工证", {welder.employee_number}),
                          ("不存在", set())):
        assert await _list(client, {"department": dept,
                                    ROSTER_QUALIFICATION_FILTER_FIELD: item}) == (
            numbers, len(numbers),
        ), item
    assert (await _options(client))[ROSTER_QUALIFICATION_FILTER_FIELD] == [
        "中级工程师", "执业药师", "焊工证",
    ]


# ─── 选项聚合 ───


async def test_filter_options_are_existing_values_per_column(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：下拉选项 = 各列在名单上出现过的取值——空值不成选项、选项原样取库里的值
    （筛选用它精确匹配）、人数多的排前面；体现部门按培训顺序、报表用职级由高到低；
    员工状态是固定四种、没人处于某种状态时也给全；日期列不出选项。"""
    dept = _rand("选项部")
    common, rare = f"常见岗{_rand()}", f"少见岗{_rand()}"
    for _ in range(3):
        await _add(db_session, dept, position=common)
    for work_status in ("产假", "病假"):
        await _add(db_session, dept, position=common, work_status=work_status)
    await _add(db_session, dept, position=rare, actual_department="行政后勤", team="   ")
    await _add(db_session, dept, position="", actual_department="高管")
    # 四个分级各造一个人：选项里四档齐全不依赖库里的真实数据
    for level, duty in (("M8", "总经理"), ("M6", "人力资源总监"), ("M3", "经理"), ("S11", "主管")):
        await _add(db_session, dept, position=common, level=level, duty=duty, job_category="管理")

    options = await _options(client)
    assert set(options) == set(ROSTER_EXACT_FILTER_FIELDS) | {ROSTER_QUALIFICATION_FILTER_FIELD}
    for field in ROSTER_DATE_FILTER_FIELDS:
        assert field not in options, field

    positions = options["position"]
    assert common in positions and rare in positions
    assert positions.index(common) < positions.index(rare)
    assert "" not in positions
    assert "   " not in options["team"]
    assert options["actual_department"].index("高管") < options["actual_department"].index("行政后勤")
    assert options["report_level"] == [LEVEL_GM, LEVEL_DIRECTOR, LEVEL_MANAGER, LEVEL_OTHER]
    assert options["work_status"][:len(ROSTER_WORK_STATUSES)] == list(ROSTER_WORK_STATUSES)


async def test_work_status_options_always_list_all_four(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：选项通常只给「出现过」的取值，员工状态例外——新环境里人人都是在岗时，
    产假 / 病假 / 事假也要能选（筛出「没有人」也是个答案），且保持固定顺序。"""
    dept = _rand("在岗部")
    await _add(db_session, dept, work_status="在岗")

    options = await _options(client)
    assert options["work_status"][:4] == ["在岗", "产假", "病假", "事假"]
    assert await _list(client, {"department": dept, "work_status": "产假"}) == (set(), 0)


async def test_soft_deleted_rows_supply_no_options(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：已移出名单（软删）的人不在名单上出现，他们身上的取值也不能进下拉选项。"""
    dept = _rand("移出部")
    gone = f"移出岗{_rand()}"
    await _add(db_session, dept, position=gone, is_deleted=True)

    assert gone not in (await _options(client))["position"]


# ─── 数据范围与权限 ───


async def test_filters_and_options_respect_data_scope(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：范围受限的培训管理员，下拉选项只来自授权部门的人，带着筛选查也带不出
    范围外的人（体现部门在范围外、实际部门在范围内的照常算范围内，与名单页同口径）。"""
    mine, other = _rand("授权部"), _rand("范围外")
    inside_position, outside_position = f"范围内岗{_rand()}", f"范围外岗{_rand()}"
    inside = await _add(db_session, mine, position=inside_position, actual_department=mine)
    await _add(db_session, other, position=outside_position, actual_department=other)
    cross = await _add(db_session, other, position=f"跨部门岗{_rand()}", actual_department=mine)

    app.dependency_overrides[get_hr_scope] = scoped_override(test_user, frozenset({mine}))
    try:
        options = (await _options(client))["position"]
        assert inside_position in options
        assert cross.position in options
        assert outside_position not in options
        assert await _list(client, {"position": outside_position}) == (set(), 0)
        # 体现部门在范围内 / 实际部门在范围内的两个人都算
        both = {inside.employee_number, cross.employee_number}
        assert await _list(client, {"actual_department": mine}) == (both, 2)
        # 谁都会命中的筛选（在岗）也带不出范围外的人：只剩范围内的两个
        assert await _list(client, {"work_status": "在岗"}) == (both, 2)
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_options_need_no_permission_beyond_viewing_the_roster(
    client: AsyncClient,
) -> None:
    """测试目标：筛选选项接口与名单列表同一个门禁——纯培训角色（只有培训查看权限、没有
    组织架构 / 培训管理权限）能打开名单就能取到选项；一点 HR 权限都没有的人 403。"""
    with as_role({"hr:training:read"}):
        options = await client.get(_OPTIONS)
        assert options.status_code == 200, options.text
        listed = await client.get(_LIST, params={"position": "操作工"})
        assert listed.status_code == 200, listed.text
    with as_role({"qa:batch:read"}):
        denied = await client.get(_OPTIONS)
    assert denied.status_code == 403, denied.text


# ─── 导出同口径 ───


async def test_export_uses_the_same_filters_as_list(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：「下载名单」沿用列表的列头筛选——同一组参数下，导出的 Excel 里的行就是
    列表里的行（所见即所得），包括计算列筛选和日期区间。"""
    dept = _rand("导出部")
    hit = await _add(db_session, dept, name="导出甲", position="操作工", education="本科",
                     level="M3", duty="经理", hire_date=date(2020, 5, 1))
    await _add(db_session, dept, name="导出乙", position="操作工", education="大专",
               level="S10", duty="班长", hire_date=date(2020, 5, 2))
    await _add(db_session, dept, name="导出丙", position="操作工", education="本科",
               level="S10", duty="班长", hire_date=date(2024, 5, 1))

    params = {"department": dept, "position": "操作工", "education": "本科",
              "report_level": LEVEL_MANAGER, "hire_date_before": "2021-12-31"}
    assert await _list(client, params) == ({hit.employee_number}, 1)

    res = await client.get(_EXPORT, params=params)
    assert res.status_code == 200, res.text
    ws = load_workbook(BytesIO(res.content)).worksheets[0]
    rows = list(ws.iter_rows(min_row=2, values_only=True))
    assert ws.cell(row=1, column=1).value == "工号"
    assert [row[0] for row in rows] == [hit.employee_number]


async def test_export_includes_gender_from_archive_and_roster_school_major(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """「下载名单」的教育信息口径（2026-12-18）：学校/专业是名单列（紧跟「毕业时间」、
    取名单上的值——培训管理可编辑），「性别」不在名单白名单里、按工号回查员工档案
    补上（紧跟「姓名」）；档案里没有这个工号的性别留空。"""
    from app.modules.hr.models import Employee

    dept = _rand("导出部")
    hit = await _add(db_session, dept, name="有档案甲", school="丽珠大学", major="药学")
    no_archive = await _add(db_session, dept, name="无档案乙", school="高中肄业", major=None)
    db_session.add(Employee(
        employee_number=hit.employee_number, name="有档案甲",
        department=dept, position="操作工", gender="女", major="药学(档案值)",
        school="档案学校",  # 名单已有值：导出应取名单的「丽珠大学/药学」，不是档案值
        hire_date=date(2023, 1, 1),  # 库里 hire_date 是 NOT NULL
    ))
    await db_session.flush()

    res = await client.get(_EXPORT, params={"department": dept})
    assert res.status_code == 200, res.text
    ws = load_workbook(BytesIO(res.content)).worksheets[0]
    header = [cell.value for cell in ws[1]]
    assert header.index("性别") == header.index("姓名") + 1, "「性别」紧跟「姓名」"
    assert header.index("学校") == header.index("毕业时间") + 1, "「学校」紧跟「毕业时间」"
    assert header.index("专业") == header.index("学校") + 1, "「专业」紧跟「学校」"
    by_number = {row[0]: row for row in ws.iter_rows(min_row=2, values_only=True)}
    gender_idx, school_idx, major_idx = (
        header.index("性别"), header.index("学校"), header.index("专业"),
    )
    assert by_number[hit.employee_number][gender_idx] == "女"
    assert by_number[hit.employee_number][school_idx] == "丽珠大学"
    assert by_number[hit.employee_number][major_idx] == "药学"
    assert by_number[no_archive.employee_number][gender_idx] in (None, "")
    assert by_number[no_archive.employee_number][school_idx] == "高中肄业"
    assert by_number[no_archive.employee_number][major_idx] in (None, ""), "专业可留空"
