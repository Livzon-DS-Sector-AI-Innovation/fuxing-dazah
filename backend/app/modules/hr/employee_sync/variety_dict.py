"""培训品种字典：名单「品种 / 兼任品种」下拉与授权「品种限定」的选项维护入口。

品种只在名单维护（员工档案没有这一列、同步不覆盖），名单编辑弹窗的下拉此前只能选
「名单上出现过的值」——新品种进不来。字典补上这个入口（2026-12-18 用户需求）：

- 选项池 = 启用中的字典名 ∪ 名单上「字典里根本没有」的值（回填迁移 206162149e06 已把
  存量品种自动收纳进字典，兜底段只剩「——」保留写法与直接改库的异类值）：
  停用/删除的品种从选项里消失，名单上已填的值原样保留展示。
- 改名连带更新名单品种/兼任品种（顿号拆项精确替换）与授权品种限定（JSON 列表）；
- 删除仅限无人使用的品种：名单或授权还在引用时报错，引导先改名或停用；
- 「——」是名单「没有品种」的既成写法，字典不允许把它当品种名建。

名单筛选/签到表筛选等「描述数据里有什么」的下拉继续用 roster_variety_options
（数据里没有的品种筛不出人，选项跟着数据走），不并入字典。
"""

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.hr.employee_sync.roster_varieties import (
    roster_variety_options,
    split_varieties,
)
from app.modules.hr.employee_sync.variety_scope import NO_VARIETY_MARK
from app.modules.hr.models import (
    HrUserDepartmentAccess,
    TrainingRosterProfile,
    TrainingVariety,
)


async def _get(session: AsyncSession, variety_id: UUID) -> TrainingVariety:
    row = (await session.execute(
        select(TrainingVariety).where(
            TrainingVariety.id == variety_id,
            TrainingVariety.is_deleted.is_(False),
        )
    )).scalar_one_or_none()
    if row is None:
        raise AppException(status_code=404, message="品种不存在或已删除")
    return row


async def _find_active_by_name(session: AsyncSession, name: str) -> TrainingVariety | None:
    return (await session.execute(
        select(TrainingVariety).where(
            TrainingVariety.name == name,
            TrainingVariety.is_deleted.is_(False),
        )
    )).scalar_one_or_none()


async def list_varieties(session: AsyncSession) -> list[TrainingVariety]:
    """字典全量（含停用），按名称排。"""
    return list((await session.execute(
        select(TrainingVariety)
        .where(TrainingVariety.is_deleted.is_(False))
        .order_by(TrainingVariety.name)
    )).scalars().all())


def variety_dict(variety: TrainingVariety) -> dict[str, object]:
    return {
        "id": str(variety.id),
        "name": variety.name,
        "is_active": variety.is_active,
    }


def _clean_variety_name(name: str) -> str:
    """新品种名的统一校验：去空白、限 64 字、不能是「——」占位（新增与改名共用）。"""
    clean = name.strip()
    if not clean:
        raise AppException(status_code=422, message="品种名不能为空")
    if len(clean) > 64:
        raise AppException(status_code=422, message="品种名过长（最多 64 字）")
    if clean == NO_VARIETY_MARK:
        raise AppException(
            status_code=422,
            message=f"「{NO_VARIETY_MARK}」是「没有品种」的保留写法，不能作为品种名",
        )
    return clean


async def create_variety(
    session: AsyncSession, name: str, updated_by: UUID | None = None,
) -> TrainingVariety:
    """新增品种；重名（未删除行）或撞「——」占位报 422。"""
    clean = _clean_variety_name(name)
    if await _find_active_by_name(session, clean):
        raise AppException(status_code=422, message=f"品种「{clean}」已存在")
    row = TrainingVariety(name=clean, is_active=True, updated_by=updated_by)
    session.add(row)
    await session.flush()
    return row


async def _usage_stats(session: AsyncSession, name: str) -> dict[str, int]:
    """某品种名在名单与授权里的使用情况（改名删除的口径提示用）。"""
    roster = (await session.execute(
        select(TrainingRosterProfile.variety, TrainingRosterProfile.concurrent_variety)
        .where(TrainingRosterProfile.is_deleted.is_(False))
    )).all()
    roster_count = sum(
        1 for variety, concurrent in roster
        if name in split_varieties(variety, concurrent)
    )
    grants = (await session.execute(
        select(HrUserDepartmentAccess.varieties)
        .where(HrUserDepartmentAccess.is_deleted.is_(False))
    )).all()
    grant_count = sum(
        1 for (varieties,) in grants
        if name in (varieties or [])
    )
    return {"roster": roster_count, "grants": grant_count}


async def rename_variety(
    session: AsyncSession, variety_id: UUID, new_name: str,
    updated_by: UUID | None = None,
) -> tuple[TrainingVariety, dict[str, int]]:
    """改名并连带更新名单品种/兼任品种与授权品种限定；重名报 422。返回 (行, 受影响行数)。"""
    clean = _clean_variety_name(new_name)
    row = await _get(session, variety_id)
    if clean == row.name:
        return row, {"roster": 0, "grants": 0}
    clash = await _find_active_by_name(session, clean)
    if clash is not None and clash.id != row.id:
        raise AppException(status_code=422, message=f"品种「{clean}」已存在")

    # ── 名单：品种/兼任品种两列都按顿号拆项精确替换（权限匹配、选项池同口径），
    # 同一行无论命中几列只计一次（2026-12-21 评审修复）──
    roster_rows = (await session.execute(
        select(TrainingRosterProfile)
        .where(TrainingRosterProfile.is_deleted.is_(False))
    )).scalars().all()
    roster_changed = 0
    for profile in roster_rows:
        changed = False
        if profile.variety:
            items = split_varieties(profile.variety)
            if row.name in items:
                profile.variety = "、".join(
                    clean if item == row.name else item for item in items
                )
                changed = True
        if profile.concurrent_variety:
            items = split_varieties(profile.concurrent_variety)
            if row.name in items:
                profile.concurrent_variety = "、".join(
                    clean if item == row.name else item for item in items
                )
                changed = True
        if changed:
            profile.updated_by = updated_by
            roster_changed += 1

    # ── 授权品种限定：JSON 列表逐项替换 ──
    grants = (await session.execute(
        select(HrUserDepartmentAccess)
        .where(HrUserDepartmentAccess.is_deleted.is_(False))
    )).scalars().all()
    grants_changed = 0
    for grant in grants:
        if row.name in (grant.varieties or []):
            grant.varieties = [
                clean if item == row.name else item
                for item in (grant.varieties or [])
            ]
            grant.updated_by = updated_by
            grants_changed += 1

    row.name = clean
    row.updated_by = updated_by
    await session.flush()
    return row, {"roster": roster_changed, "grants": grants_changed}


async def set_variety_active(
    session: AsyncSession, variety_id: UUID, is_active: bool,
    updated_by: UUID | None = None,
) -> TrainingVariety:
    """启用/停用；停用只影响下拉选项，不动名单存量值。"""
    row = await _get(session, variety_id)
    if row.is_active != is_active:
        row.is_active = is_active
        row.updated_by = updated_by
        await session.flush()
    return row


async def delete_variety(
    session: AsyncSession, variety_id: UUID,
    updated_by: UUID | None = None,
) -> None:
    """删除（软删）；名单或授权还在引用时报 422，引导先改名或停用。"""
    row = await _get(session, variety_id)
    usage = await _usage_stats(session, row.name)
    if usage["roster"] or usage["grants"]:
        raise AppException(
            status_code=422,
            message=(
                f"品种「{row.name}」还在使用（名单 {usage['roster']} 人、"
                f"授权品种限定 {usage['grants']} 条），不能删除；"
                "请先改名或停用（停用后不再出现在下拉里）"
            ),
        )
    row.is_deleted = True
    row.updated_by = updated_by
    await session.flush()


async def variety_option_pool(session: AsyncSession) -> list[str]:
    """编辑/授权下拉的选项池 = 启用中的字典名 ∪ 名单上字典里没有的存量值，按名称排。

    存量品种在品种管理面板「全部收录」后进字典（迁移不写数据，2026-12-21 评审口径）；
    兜底段覆盖「字典里根本没有的值」（收录前的存量值、「——」保留写法、直接改库的
    异类值），保证字典为空时下拉照常可选——字典里停用的品种不会再从兜底路径复活，
    停用 = 真从下拉消失（名单上已填的人原样保留展示）。
    """
    dict_names = set((await session.execute(
        select(TrainingVariety.name)
        .where(TrainingVariety.is_deleted.is_(False))
    )).scalars().all())
    active_names = set((await session.execute(
        select(TrainingVariety.name)
        .where(
            TrainingVariety.is_deleted.is_(False),
            TrainingVariety.is_active.is_(True),
        )
    )).scalars().all())
    fallback = {
        name for name in await roster_variety_options(session)
        if name and name not in dict_names
    }
    return sorted(active_names | fallback)


async def variety_scope_options(session: AsyncSession) -> list[str]:
    """授权「品种限定」下拉：启用字典 ∪ 名单存量，另加「——」（= 没填品种的行）。

    「——」只在培训人员名单页的管理口径生效（见 variety_scope.dash_matches_none）：
    选了它的管理员可以在名单页看见并修改没填品种的人；SOP/厂级/花名册等场景的
    品种取人规则不变。
    """
    pool = await variety_option_pool(session)
    return [name for name in pool if name != NO_VARIETY_MARK] + [NO_VARIETY_MARK]


async def legacy_variety_names(session: AsyncSession) -> list[str]:
    """还没进字典的存量品种名（品种管理页「存量」项）：名单「品种/兼任品种」（顿号拆项）
    ∪ 授权品种限定里出现、但字典未删除行里没有的名字，「——」与空白除外，按名称排。

    迁移不回填数据（仓库规则）：存量名靠这份清单在页面上展示，管理员逐个「收录」
    （create_variety）后即可改名/停用/删除；收录前选项池照常可选（启用字典 ∪ 存量值）。
    """
    dict_names = set((await session.execute(
        select(TrainingVariety.name)
        .where(TrainingVariety.is_deleted.is_(False))
    )).scalars().all())
    names = set(await roster_variety_options(session))
    grants = (await session.execute(
        select(HrUserDepartmentAccess.varieties)
        .where(HrUserDepartmentAccess.is_deleted.is_(False))
    )).all()
    for (varieties,) in grants:
        names.update(split_varieties(*(varieties or [])))
    return sorted(
        name for name in names
        if name and name != NO_VARIETY_MARK and name not in dict_names
    )


async def collect_legacy_varieties(
    session: AsyncSession, updated_by: UUID | None = None,
) -> int:
    """一键把全部存量品种收录进字典（幂等，由管理员在品种管理面板触发）。

    迁移不写数据的替代方案（2026-12-21 评审口径）：存量名逐个插入字典行（启用），
    已在字典里的跳过；返回本次新增的行数。收录后这些品种即可改名/停用/删除。
    """
    names = await legacy_variety_names(session)
    added = 0
    for name in names:
        if await _find_active_by_name(session, name):
            continue
        session.add(TrainingVariety(name=name, is_active=True, updated_by=updated_by))
        added += 1
    await session.flush()
    return added


async def import_varieties(
    session: AsyncSession, names: list[str], updated_by: UUID | None = None,
) -> dict[str, list[str]]:
    """批量导入品种名（服务器恢复品种数据用）：去空白、去重保序。

    合法且字典里没有的插入（启用）；已存在（未删除行）进 skipped；
    非法值（空/超 64 字/「——」占位）进 invalid。返回 {imported, skipped, invalid} 三个清单。
    """
    imported: list[str] = []
    skipped: list[str] = []
    invalid: list[str] = []
    seen: set[str] = set()
    for raw in names:
        item = (raw or "").strip()
        if not item or item in seen:
            continue
        seen.add(item)
        try:
            clean = _clean_variety_name(item)
        except AppException:
            invalid.append(item)
            continue
        if await _find_active_by_name(session, clean):
            skipped.append(clean)
            continue
        session.add(TrainingVariety(name=clean, is_active=True, updated_by=updated_by))
        imported.append(clean)
    await session.flush()
    return {"imported": imported, "skipped": skipped, "invalid": invalid}


async def import_roster_varieties(
    session: AsyncSession,
    rows: list[dict[str, str]],
    updated_by: UUID | None = None,
) -> dict[str, Any]:
    """按工号把品种 / 兼任品种写回名单（服务器恢复品种数据用）。

    rows 每项含 employee_number，可选 variety / concurrent_variety：
    - 文件里有内容的列才更新（空白不动）；「——」按"没有品种"原样写回；
    - 工号不在名单（未删除行）进 not_found；品种值超 64 字进 invalid 且该行不更新；
    - 文件里出现的品种名（两列顿号拆项、去「——」）自动补进品种字典（幂等）。
    返回 {updated, blank, not_found, invalid, varieties_added}。
    """
    numbers = [str(r.get("employee_number") or "").strip() for r in rows]
    profiles = {
        p.employee_number: p
        for p in (await session.execute(
            select(TrainingRosterProfile).where(
                TrainingRosterProfile.employee_number.in_(numbers),
                TrainingRosterProfile.is_deleted.is_(False),
            )
        )).scalars().all()
    }
    updated = 0
    blank = 0
    not_found: list[str] = []
    invalid: list[dict[str, str]] = []
    collected: list[str] = []
    for r in rows:
        number = str(r.get("employee_number") or "").strip()
        profile = profiles.get(number)
        if profile is None:
            not_found.append(number)
            continue
        variety = (r.get("variety") or "").strip()
        concurrent = (r.get("concurrent_variety") or "").strip()
        if not variety and not concurrent:
            blank += 1
            continue
        if len(variety) > 64 or len(concurrent) > 256:
            invalid.append({"employee_number": number, "reason": "品种值过长"})
            continue
        changed = False
        if variety:
            profile.variety = variety
            changed = True
        if concurrent:
            profile.concurrent_variety = concurrent
            changed = True
        if changed:
            profile.updated_by = updated_by
            updated += 1
        for cell in (variety, concurrent):
            for item in split_varieties(cell):
                if item and item != NO_VARIETY_MARK and item not in collected:
                    collected.append(item)
    result = await import_varieties(session, collected, updated_by=updated_by)
    return {
        "updated": updated,
        "blank": blank,
        "not_found": not_found,
        "invalid": invalid,
        "varieties_added": result["imported"],
    }
