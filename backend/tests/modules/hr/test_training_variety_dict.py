"""培训品种字典：增删改停用、改名级联、选项池口径与权限。

品种字典是名单「品种 / 兼任品种」下拉与授权「品种限定」的选项维护入口
（2026-12-18 用户需求：此前下拉只有名单存量值，新品种进不来）。
这组用例盯：选项池 = 启用字典 ∪ 名单存量、改名连带名单与授权、
删除仅限无人使用的品种、「——」占位不能当品种名、软删后可重加同名。
"""

from typing import Any
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.employee_sync.variety_dict import (
    create_variety,
    delete_variety,
    list_varieties,
    rename_variety,
    set_variety_active,
    variety_option_pool,
    variety_scope_options,
)
from app.modules.hr.models import (
    HrUserDepartmentAccess,
    TrainingRosterProfile,
)
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import as_role

_VARIETIES = "/api/v1/hr/training-varieties"
_EDIT_OPTIONS = "/api/v1/hr/employee-sync/training-roster/edit-options"
_UDA = "/api/v1/hr/user-department-access"


async def _add_roster(db_session: AsyncSession, **overrides: Any) -> TrainingRosterProfile:
    values: dict[str, Any] = dict(
        employee_number=_rand("VD"), name="字典员工", department=_rand("字典部"),
        position="操作工", status="在职",
    )
    values.update(overrides)
    profile = TrainingRosterProfile(**values)
    db_session.add(profile)
    await db_session.flush()
    return profile


async def _add_grant(
    db_session: AsyncSession, varieties: list[str],
) -> HrUserDepartmentAccess:
    grant = HrUserDepartmentAccess(
        user_id=uuid4(), department=_rand("授权部"), varieties=varieties,
    )
    db_session.add(grant)
    await db_session.flush()
    return grant


async def _refetch(db_session: AsyncSession, model: type[Any], row_id: Any) -> Any:
    """写操作后按项目铁律 select 重取（不用 db.refresh）。"""
    return (await db_session.execute(
        select(model).where(model.id == row_id)
    )).scalar_one()


# ─── 增删改 ───


async def test_create_and_list(db_session: AsyncSession) -> None:
    """新增的品种进入字典列表，默认启用。"""
    name = _rand("新品类")
    row = await create_variety(db_session, name)
    await db_session.flush()
    rows = await list_varieties(db_session)
    assert any(r.name == name and r.is_active for r in rows)
    assert row.is_active is True


async def test_create_duplicate_rejected(db_session: AsyncSession) -> None:
    """重名（未删除行）报 422；软删后可重加同名（部分唯一索引只约束未删除行）。"""
    name = _rand("重名品")
    await create_variety(db_session, name)
    await db_session.flush()
    try:
        await create_variety(db_session, name)
        raise AssertionError("重名应被拒绝")
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 422

    first = next(r for r in await list_varieties(db_session) if r.name == name)
    await delete_variety(db_session, first.id)
    await db_session.flush()
    again = await create_variety(db_session, name)
    await db_session.flush()
    assert again.id != first.id


async def test_create_rejects_dash_mark_and_blank(db_session: AsyncSession) -> None:
    """「——」是「没有品种」的保留写法、空白没意义，都不能当品种名。"""
    for bad in ("——", "", "   "):
        try:
            await create_variety(db_session, bad)
            raise AssertionError(f"品种名 {bad!r} 应被拒绝")
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 422


async def test_delete_blocked_while_used(db_session: AsyncSession) -> None:
    """名单或授权还在引用的品种不能删除（引导先改名或停用）；无人使用才可删。"""
    used_by_roster = await create_variety(db_session, _rand("名单用品种"))
    used_by_grant = await create_variety(db_session, _rand("授权用品种"))
    free = await create_variety(db_session, _rand("无人用品种"))
    await db_session.flush()
    await _add_roster(db_session, variety=used_by_roster.name)
    await _add_grant(db_session, [used_by_grant.name])
    await db_session.flush()

    for row, used in ((used_by_roster, "名单"), (used_by_grant, "授权品种限定")):
        try:
            await delete_variety(db_session, row.id)
            raise AssertionError(f"{used}引用的品种应拒绝删除")
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 422
            assert "不能删除" in str(exc)

    await delete_variety(db_session, free.id)
    await db_session.flush()
    remaining = {r.name for r in await list_varieties(db_session)}
    assert free.name not in remaining
    assert {used_by_grant.name, used_by_roster.name} <= remaining


async def test_set_active_toggles(db_session: AsyncSession) -> None:
    """停用只影响选项池，字典行还在、可再启用。"""
    name = _rand("启停品")
    row = await create_variety(db_session, name)
    await db_session.flush()
    await set_variety_active(db_session, row.id, False)
    await db_session.flush()
    rows = await list_varieties(db_session)
    assert any(r.name == name and r.is_active is False for r in rows)
    assert name not in await variety_option_pool(db_session)

    await set_variety_active(db_session, row.id, True)
    await db_session.flush()
    assert name in await variety_option_pool(db_session)


# ─── 改名级联 ───


async def test_rename_cascades_to_roster_and_grants(db_session: AsyncSession) -> None:
    """改名连带更新：名单品种列、兼任品种顿号拆项、授权品种限定列表；不相关的人不动。"""
    old_name, new_name = _rand("旧名"), _rand("新名")
    old = await create_variety(db_session, old_name)
    await db_session.flush()
    main = await _add_roster(db_session, variety=old_name)
    concurrent = await _add_roster(
        db_session, variety="别的", concurrent_variety=f"{old_name}、胶囊",
    )
    untouched = await _add_roster(db_session, variety="别的", concurrent_variety="胶囊")
    grant = await _add_grant(db_session, [old_name, "胶囊"])
    await db_session.flush()

    row, stats = await rename_variety(db_session, old.id, new_name)
    await db_session.flush()

    assert stats == {"roster": 2, "grants": 1}
    assert row.name == new_name
    main = await _refetch(db_session, TrainingRosterProfile, main.id)
    concurrent = await _refetch(db_session, TrainingRosterProfile, concurrent.id)
    untouched = await _refetch(db_session, TrainingRosterProfile, untouched.id)
    grant = await _refetch(db_session, HrUserDepartmentAccess, grant.id)
    assert main.variety == new_name
    assert concurrent.concurrent_variety == f"{new_name}、胶囊"
    assert untouched.variety == "别的" and untouched.concurrent_variety == "胶囊"
    assert grant.varieties == [new_name, "胶囊"]


async def test_rename_to_existing_name_rejected(db_session: AsyncSession) -> None:
    """改成已有的品种名报 422；改成自己当前名字是空操作不报错。"""
    a_name, b_name = _rand("甲名"), _rand("乙名")
    a = await create_variety(db_session, a_name)
    await create_variety(db_session, b_name)
    await db_session.flush()
    try:
        await rename_variety(db_session, a.id, b_name)
        raise AssertionError("改成已有名字应被拒绝")
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 422

    row, stats = await rename_variety(db_session, a.id, a_name)
    assert row.name == a_name and stats == {"roster": 0, "grants": 0}


# ─── 选项池口径 ───


async def test_option_pool_union_of_active_dict_and_roster_values(db_session: AsyncSession) -> None:
    """选项池 = 启用字典 ∪ 名单存量：字典里的新品种没名单行也在下拉里；
    停用品种消失；名单上的旧值（不在字典里）原样保留。"""
    new_v = _rand("新品")
    inactive_v = _rand("停用品")
    legacy = _rand("存量品")
    await create_variety(db_session, new_v)
    inactive = await create_variety(db_session, inactive_v)
    await db_session.flush()
    await set_variety_active(db_session, inactive.id, False)
    await _add_roster(db_session, variety=legacy, concurrent_variety=f"{new_v}、——")
    await db_session.flush()

    pool = await variety_option_pool(db_session)
    assert new_v in pool
    assert legacy in pool
    assert "——" in pool
    assert inactive_v not in pool
    assert pool == sorted(set(pool))
    # 授权限定同池且带「——」（= 没填品种的行，仅名单页管理口径生效，2026-12-21）
    scope = await variety_scope_options(db_session)
    assert {new_v, legacy} <= set(scope)
    assert inactive_v not in scope
    assert "——" in scope


async def test_deactivated_variety_stays_hidden_when_used_on_roster(db_session: AsyncSession) -> None:
    """停用的字典品种即使名单上还有人用，也不从兜底路径复活回下拉（回填迁移后
    兜底只覆盖字典里根本没有的值）；名单上已填的值原样保留。"""
    name = _rand("停用仍用")
    row = await create_variety(db_session, name)
    await db_session.flush()
    await _add_roster(db_session, variety=name)
    await set_variety_active(db_session, row.id, False)
    await db_session.flush()

    assert name not in await variety_option_pool(db_session)
    assert name not in await variety_scope_options(db_session)


# ─── HTTP 端点与权限 ───


async def test_crud_endpoints_and_permissions(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """管理端点：培训管理或品种字典权限可写；培训只读只能看不能改。"""
    with as_role({"hr:training:read"}):
        res = await client.get(_VARIETIES)
        assert res.status_code == 200, res.text
        res = await client.post(_VARIETIES, json={"name": "新品"})
        assert res.status_code == 403, res.text

    with as_role({"hr:training:manage"}):
        res = await client.post(_VARIETIES, json={"name": "新品"})
        assert res.status_code == 201, res.text
        variety_id = res.json()["data"]["id"]
        res = await client.put(
            f"{_VARIETIES}/{variety_id}", json={"is_active": False},
        )
        assert res.status_code == 200, res.text
        assert res.json()["data"]["is_active"] is False
        res = await client.delete(f"{_VARIETIES}/{variety_id}")
        assert res.status_code == 200, res.text

    with as_role({"hr:training:variety:manage"}):
        res = await client.post(_VARIETIES, json={"name": "新品"})
        assert res.status_code == 201, res.text


async def test_edit_options_carry_dict_varieties(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """名单编辑弹窗的品种下拉带出字典里的新品种（无需任何名单行先出现该值）。"""
    from app.main import app
    from app.modules.hr.deps import get_hr_scope
    from tests.modules.hr.support import scoped_override

    await create_variety(db_session, _rand("字典品种"))
    await db_session.flush()
    own = _rand("授权部")
    test_user.department = own
    await _add_roster(db_session, department=own)

    default_scope = app.dependency_overrides[get_hr_scope]
    app.dependency_overrides[get_hr_scope] = scoped_override(test_user, frozenset({own}))
    try:
        with as_role({"hr:training:manage"}):
            res = await client.get(_EDIT_OPTIONS)
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert any("字典品种" in v for v in data["varieties"])
    finally:
        app.dependency_overrides[get_hr_scope] = default_scope


async def test_uda_grant_varieties_include_dict_values(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """授权设置页的品种限定下拉带出字典新品种，并含「——」（= 没填品种的行，
    2026-12-21 用户口径：仅名单页管理口径生效）。"""
    await create_variety(db_session, _rand("字典品种B"))
    await db_session.flush()
    await _add_roster(db_session, variety="——")

    with as_role({"hr:settings:manage"}):
        res = await client.get(_UDA)
    assert res.status_code == 200, res.text
    grant_varieties = res.json()["meta"]["grant_varieties"]
    assert any("字典品种B" in v for v in grant_varieties)
    assert "——" in grant_varieties


async def test_rename_splits_multi_value_variety_column(db_session: AsyncSession) -> None:
    """品种列的多值单元格（「A、B」）与兼任品种同口径拆项替换（2026-12-21 评审修复）：
    两列命中同一行只计一次。"""
    old_name, new_name = _rand("旧名"), _rand("新名")
    row = await create_variety(db_session, old_name)
    await db_session.flush()
    both = await _add_roster(db_session, variety=f"{old_name}、胶囊", concurrent_variety=f"{old_name}、片剂")
    await db_session.flush()

    _, stats = await rename_variety(db_session, row.id, new_name)
    await db_session.flush()

    assert stats == {"roster": 1, "grants": 0}
    both = await _refetch(db_session, TrainingRosterProfile, both.id)
    assert both.variety == f"{new_name}、胶囊"
    assert both.concurrent_variety == f"{new_name}、片剂"


async def test_legacy_names_listed_and_collected(db_session: AsyncSession, client: AsyncClient) -> None:
    """存量品种（名单/授权里出现、没进字典的旧值）随字典列表的 meta.legacy 下发，
    「收录」（POST create）后从存量清单消失、进入字典（迁移不做数据回填，2026-12-21 评审）。"""
    legacy_a, legacy_b = _rand("存量甲"), _rand("存量乙")
    await _add_roster(db_session, variety=legacy_a)
    await _add_grant(db_session, [legacy_b])
    await db_session.flush()

    with as_role({"hr:training:manage", "hr:training:read"}):
        res = await client.get(_VARIETIES)
        assert res.status_code == 200, res.text
        assert {legacy_a, legacy_b} <= set(res.json()["meta"]["legacy"])
        assert all(item["name"] not in (legacy_a, legacy_b) for item in res.json()["data"])

        res = await client.post(_VARIETIES, json={"name": legacy_a})
        assert res.status_code == 201, res.text

        res = await client.get(_VARIETIES)
        legacy = res.json()["meta"]["legacy"]
        assert legacy_a not in legacy and legacy_b in legacy
        assert any(item["name"] == legacy_a for item in res.json()["data"])


async def test_collect_legacy_endpoint(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """一键收录全部存量品种（管理员触发、幂等，迁移不写数据的替代方案）：
    全量范围的管理员一次收齐，重复执行不新增；受限管理员 403。"""
    from app.main import app
    from app.modules.hr.deps import get_hr_scope
    from tests.modules.hr.support import scoped_override

    legacy_a, legacy_b = _rand("存量甲"), _rand("存量乙")
    await _add_roster(db_session, variety=legacy_a, concurrent_variety=legacy_b)
    await db_session.flush()

    with as_role({"hr:training:manage", "hr:training:read"}):
        res = await client.post("/api/v1/hr/training-varieties/collect-legacy")
        assert res.status_code == 200, res.text
        assert res.json()["data"]["collected"] == 2

        res = await client.get(_VARIETIES)
        assert legacy_a not in res.json()["meta"]["legacy"]
        assert legacy_b not in res.json()["meta"]["legacy"]

        # 幂等：再跑一次没有新增
        res = await client.post("/api/v1/hr/training-varieties/collect-legacy")
        assert res.status_code == 200, res.text
        assert res.json()["data"]["collected"] == 0

    # 受限管理员 403（全局数据，同新增/改名口径）
    test_user.department = _rand("受限本部")
    app.dependency_overrides[get_hr_scope] = scoped_override(
        test_user, frozenset({test_user.department}),
    )
    try:
        with as_role({"hr:training:manage", "hr:training:read"}):
            res = await client.post("/api/v1/hr/training-varieties/collect-legacy")
            assert res.status_code == 403, res.text
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)



async def test_import_varieties_from_text_and_excel(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """批量导入品种（服务器恢复品种数据用）：文本粘贴与 Excel 第一列均可；
    已存在跳过、非法值（「——」）单独列出、幂等可重复导入；受限管理员 403。"""
    from app.main import app
    from app.modules.hr.deps import get_hr_scope
    from tests.modules.hr.support import scoped_override

    existing = await create_variety(db_session, _rand("已存在"))
    await db_session.flush()
    new_a, new_b = _rand("导入甲"), _rand("导入乙")

    with as_role({"hr:training:manage", "hr:training:read"}):
        # 文本粘贴：换行 / 顿号 / 逗号混合分隔
        res = await client.post(
            "/api/v1/hr/training-varieties/import",
            data={"text": f"{new_a}\n{new_b}，{existing.name}、——\n"},
        )
        assert res.status_code == 200, res.text
        result = res.json()["data"]
        assert sorted(result["imported"]) == sorted([new_a, new_b])
        assert result["skipped"] == [existing.name]
        assert result["invalid"] == ["——"]

        # 幂等：再导一次全部跳过
        res = await client.post(
            "/api/v1/hr/training-varieties/import",
            data={"text": f"{new_a}、{new_b}"},
        )
        assert res.status_code == 200, res.text
        assert res.json()["data"]["imported"] == []
        assert sorted(res.json()["data"]["skipped"]) == sorted([new_a, new_b])

        # Excel 第一列（带「品种」表头）
        from io import BytesIO

        from openpyxl import Workbook

        x1, x2 = _rand("表甲"), _rand("表乙")
        wb = Workbook()
        ws = wb.active
        ws.append(["品种"])
        ws.append([x1])
        ws.append([x2])
        buf = BytesIO()
        wb.save(buf)
        res = await client.post(
            "/api/v1/hr/training-varieties/import",
            files={"file": (
                "varieties.xlsx", buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )},
        )
        assert res.status_code == 200, res.text
        assert sorted(res.json()["data"]["imported"]) == sorted([x1, x2])

        res = await client.get(_VARIETIES)
        names = {item["name"] for item in res.json()["data"]}
        assert {new_a, new_b, x1, x2, existing.name} <= names

    # 受限管理员 403
    test_user.department = _rand("受限本部")
    app.dependency_overrides[get_hr_scope] = scoped_override(
        test_user, frozenset({test_user.department}),
    )
    try:
        with as_role({"hr:training:manage", "hr:training:read"}):
            res = await client.post(
                "/api/v1/hr/training-varieties/import",
                data={"text": "另一个品种"},
            )
            assert res.status_code == 403, res.text
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_import_roster_varieties_by_employee_number(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """按工号批量导入名单品种（服务器恢复数据用）：品种/兼任品种写回名单，
    空白列不动、「——」原样写回、工号不在名单单独列出、出现的品种名自动补进字典；
    受限管理员 403。"""
    from app.main import app
    from app.modules.hr.deps import get_hr_scope
    from tests.modules.hr.support import scoped_override

    va, vb, vc = _rand("万甲"), _rand("雷乙"), _rand("达丙")
    hit = await _add_roster(db_session, variety=None, concurrent_variety=None)
    keep = await _add_roster(db_session, variety="存量旧值")
    missing_no = f"RX{_rand()}"
    await db_session.flush()

    from io import BytesIO

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["工号", "姓名", "部门", "品种", "兼任品种"])
    ws.append([hit.employee_number, hit.name, hit.department, va, vb])
    ws.append([keep.employee_number, keep.name, keep.department, "", vc])
    ws.append([missing_no, "不存在的人", "某部门", va, ""])
    ws.append(["", "没工号", "某部门", va, ""])
    buf = BytesIO()
    wb.save(buf)

    with as_role({"hr:training:manage", "hr:training:read"}):
        res = await client.post(
            "/api/v1/hr/employee-sync/training-roster/import-varieties",
            files={"file": (
                "roster.xlsx", buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )},
        )
        assert res.status_code == 200, res.text
        result = res.json()["data"]
        assert result["updated"] == 2
        assert result["not_found"] == [missing_no]
        assert sorted(result["varieties_added"]) == sorted([va, vb, vc])

        hit_ref = await _refetch(db_session, TrainingRosterProfile, hit.id)
        keep_ref = await _refetch(db_session, TrainingRosterProfile, keep.id)
        assert (hit_ref.variety, hit_ref.concurrent_variety) == (va, vb)
        # 空白品种列不动旧值，兼任品种照写
        assert (keep_ref.variety, keep_ref.concurrent_variety) == ("存量旧值", vc)

        # 字典补进品种名（幂等）
        res = await client.get(_VARIETIES)
        names = {item["name"] for item in res.json()["data"]}
        assert {va, vb, vc} <= names

    # 受限管理员 403
    test_user.department = _rand("受限本部")
    app.dependency_overrides[get_hr_scope] = scoped_override(
        test_user, frozenset({test_user.department}),
    )
    try:
        with as_role({"hr:training:manage", "hr:training:read"}):
            res = await client.post(
                "/api/v1/hr/employee-sync/training-roster/import-varieties",
                files={"file": ("r.xlsx", buf.getvalue(),
                                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            )
            assert res.status_code == 403, res.text
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)
