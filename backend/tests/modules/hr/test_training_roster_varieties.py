"""培训人员名单的「品种 / 兼任品种」选项：收敛口径、随编辑选项下发、编辑落库。

名单编辑弹窗里这两列是下拉，选项是同一份——名单上出现过的值（两列合并去重，空白不算，
「——」保留），不另建品种字典。这组用例盯：两列共用一份、组合值拆成单项、「——」是选项、
已删除的人不贡献选项、范围受限的培训管理员拿到的也是全厂品种、选中「——」/ 清空都存得对。
"""

from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.employee_sync.roster_varieties import (
    roster_variety_options,
    split_varieties,
)
from app.modules.hr.models import TrainingRosterProfile
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand

_EDIT_OPTIONS = "/api/v1/hr/employee-sync/training-roster/edit-options"
_ROSTER = "/api/v1/hr/employee-sync/training-roster"


async def _add(db_session: AsyncSession, **overrides: object) -> TrainingRosterProfile:
    """造一名单行：工号、体现部门默认随机，各用例的数据互不干扰。"""
    values: dict[str, object] = dict(
        employee_number=_rand("VAR"), name="品种员工", department=_rand("品种部"),
        position="操作工", status="在职",
    )
    values.update(overrides)
    profile = TrainingRosterProfile(**values)
    db_session.add(profile)
    await db_session.flush()
    return profile


def _scoped(test_user: User, departments: frozenset[str]) -> Callable[[], Awaitable[HrAccessContext]]:
    """把当前用户的数据范围限成这几个部门。"""
    async def _override() -> HrAccessContext:
        return HrAccessContext(
            user=test_user,
            data_scope="department",
            department=next(iter(departments)) if departments else None,
            employee_number=test_user.employee_no,
            scoped_departments=departments,
        )
    return _override


def _as_role(perms: set[str]) -> AbstractContextManager[MagicMock | AsyncMock]:
    """把当前用户临时换成只有这些权限码的角色（with 内生效）。"""

    async def _perms(user_id: str, db: object) -> set[str]:
        return set(perms)

    return patch("app.platform.permission.deps.get_user_permissions", new=_perms)


# ─── 收敛口径 ───


def test_combined_cell_is_split_into_items() -> None:
    """测试目标：一个单元格里写了多个品种（顿号分隔）时拆成单项，下拉里不会出现
    「A、B」这种组合项；重复的只留一个，顺序按第一次出现，空白的那一段丢掉。"""
    assert split_varieties("胶囊、颗粒", "颗粒、片剂") == ["胶囊", "颗粒", "片剂"]
    assert split_varieties("胶囊、", None, "", "  ") == ["胶囊"]


async def test_variety_and_concurrent_variety_share_one_option_list(db_session: AsyncSession) -> None:
    """测试目标：品种与兼任品种共用同一份选项。只在兼任品种里出现过的品种也要能选成
    品种（反过来同理）——两列各去各的重，下拉里就会缺掉另一列才有的品种。"""
    only_main, only_concurrent, both = _rand("主品种"), _rand("兼品种"), _rand("两列品种")
    await _add(db_session, variety=only_main)
    await _add(db_session, concurrent_variety=only_concurrent)
    await _add(db_session, variety=both, concurrent_variety=both)

    options = await roster_variety_options(db_session)

    assert {only_main, only_concurrent, both} <= set(options)


async def test_dash_option_is_kept_and_blanks_are_not(db_session: AsyncSession) -> None:
    """测试目标：「——」是保留下来的选项（2026-12-10 用户口径）——名单上「没有品种」写的就是它，
    不生产部门的人占了大半，选它和留空是同一个意思；以前把它当占位符剔掉，这些人打开编辑
    会显示成未选、一保存就被改成空。空白（空串 / 纯空格）不成选项，否则下拉里有几项看不见的东西。"""
    real = _rand("真品种")
    await _add(db_session, variety="——", concurrent_variety="——")
    await _add(db_session, variety="", concurrent_variety="   ")
    await _add(db_session, variety=real)

    options = await roster_variety_options(db_session)

    assert "——" in options
    assert real in options
    assert all(item.strip() for item in options)


async def test_options_are_sorted_and_deduped(db_session: AsyncSession) -> None:
    """测试目标：选项按名称排序、不重复，与培训通知页的品种筛选同一个顺序——
    同一个品种在两个页面排得不一样，会让人以为是两份名单。"""
    first, second = _rand("A品种"), _rand("B品种")
    await _add(db_session, variety=second)
    await _add(db_session, variety=first, concurrent_variety=second)
    await _add(db_session, variety=first)

    options = await roster_variety_options(db_session)

    assert options == sorted(set(options))
    assert options.index(first) < options.index(second)


async def test_deleted_rows_do_not_contribute_but_departed_do(db_session: AsyncSession) -> None:
    """测试目标：已从名单删除的人身上的品种不再出现在选项里；离职的人还在名单上，
    他身上的品种照样是选项——品种是厂里的事实，不因为唯一持有它的人离职就该消失。"""
    deleted, departed = _rand("已删品种"), _rand("离职品种")
    row = await _add(db_session, variety=deleted)
    row.is_deleted = True
    await _add(db_session, variety=departed, status="离职")
    await db_session.flush()

    options = await roster_variety_options(db_session)

    assert deleted not in options
    assert departed in options


# ─── 随编辑选项下发 / 编辑落库 ───


async def test_edit_options_carry_varieties_for_scoped_training_admin(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：编辑弹窗一次取全选项——品种随部门 / 职位一起下发，只认培训管理权限；
    范围限本部门的培训管理员拿到的也是全厂的品种（数据范围只管能改谁，不管能改成什么），
    否则他给人选品种时下拉里只有本部门的人写过的品种。"""
    own, other = _rand("授权部"), _rand("范围外部")
    outside = _rand("范围外品种")
    test_user.department = own
    await _add(db_session, department=own)
    await _add(db_session, department=other, variety=outside)

    # 只读的培训角色不编辑名单，拿不到这份选项
    with _as_role({"hr:training:read"}):
        res = await client.get(_EDIT_OPTIONS)
    assert res.status_code == 403, res.text

    # 换数据范围前记下夹具的默认覆盖，用完赋回去：弹掉的话后面的请求会走真的 get_hr_scope
    default_scope = app.dependency_overrides[get_hr_scope]
    app.dependency_overrides[get_hr_scope] = _scoped(test_user, frozenset({own}))
    try:
        with _as_role({"hr:training:manage"}):
            res = await client.get(_EDIT_OPTIONS)
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert outside in data["varieties"]
        assert {"departments", "positions", "varieties"} <= set(data)
    finally:
        app.dependency_overrides[get_hr_scope] = default_scope


async def test_edit_saves_chosen_variety_dash_option_and_clear(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：下拉选中的品种原样存上（两列可以选同一个品种）；选「——」也原样存成「——」
    ——它是保留下来的选项，不能被转成空；清空后存成空，不是空串。"""
    number = _rand("VAR")
    await _add(db_session, employee_number=number, variety="——", concurrent_variety="——")
    url = f"{_ROSTER}/{number}"
    chosen, only_concurrent = _rand("选中品种"), _rand("兼任品种")

    async def saved() -> Any:
        listed = await client.get(_ROSTER, params={"keyword": number})
        assert listed.status_code == 200, listed.text
        rows = listed.json()["data"]
        assert len(rows) == 1
        return rows[0]

    res = await client.put(url, json={"variety": chosen, "concurrent_variety": chosen})
    assert res.status_code == 200, res.text
    row = await saved()
    assert (row["variety"], row["concurrent_variety"]) == (chosen, chosen)

    res = await client.put(url, json={"variety": "——"})
    assert res.status_code == 200, res.text
    row = await saved()
    assert row["variety"] == "——"
    assert row["concurrent_variety"] == chosen

    res = await client.put(url, json={"variety": None, "concurrent_variety": only_concurrent})
    assert res.status_code == 200, res.text
    row = await saved()
    assert row["variety"] is None
    assert row["concurrent_variety"] == only_concurrent
