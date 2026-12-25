"""二级场次的登记认领归属（2026-12-24 口径，取代 12-22 的品种场次互相屏蔽）。

厂级二级转训场次（FactoryTrainingDeptRecord）与 SOP 二级表条目（SopTrainingEntry）的
可见性不再按参训人员的品种推断，改按「谁登记的」归属（12-24 用户口径）：

- 受限管理员看得到授权部门的全部二级场次，除了其他受限管理员登记认领的——
  大家的记录互相独立；
- 公共场次对所有人可见：自动同步生成的空壳、全量数据权限账号登记的（不写认领人）、
  存量无归属的旧场次（created_by 恒 NULL）、认领人账号已软删（离职停用）的；
- 品种限定只收窄「人」：名单屏蔽、选人池、材料/台账收窄照旧（见 variety_scope），
  不再参与场次可见性。

认领复用两张表基类现成的 created_by（identity.users.id UUID 外键，此前恒 NULL，
零迁移）：
- 仅受限管理员认领；全量账号登记不写认领人（场次恒公共）；
- 新建具名场次行创建即认领；已有空壳场次在「空壳 → 有内容」的首次保存时认领
  （编辑公共已登记场次不夺归属，空壳判据在各 service 里按自己的字段判）；
- 自动同步生成的空壳行（sync_dept_records / _sync_entries）不认领。

判定分两档：record_claim_visible 给直达守卫（只在「别人认领的」时查一次认领人
是否软删）；records_claim_visible 给列表/批量路径（一次批量查失效认领人再过滤）。
403 由调用方各自抛（厂级 ForbiddenException / SOP HTTPException），本模块只判不改。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from app.modules.hr.deps import HrAccessContext


async def _inactive_claimants(
    session: AsyncSession, ids: Iterable[uuid.UUID],
) -> frozenset[uuid.UUID]:
    """认领人里已软删（离职停用）的账号 id 集——这些场次视为公共，别的管理员能接手。"""
    wanted = {i for i in ids if i}
    if not wanted:
        return frozenset()
    from app.platform.identity.models import User

    rows = (await session.execute(
        select(User.id).where(User.id.in_(wanted), User.is_deleted.is_(True))
    )).scalars().all()
    return frozenset(rows)


def _claim_visible(
    claimed_by: uuid.UUID | None,
    hr_scope: HrAccessContext,
    inactive: frozenset[uuid.UUID],
) -> bool:
    """可见性核心：全量全见；未认领（公共）可见；自己认领的可见；
    认领人已软删的视为公共可见；其余（其他受限管理员认领的）不可见。"""
    if hr_scope.is_unrestricted:
        return True
    if claimed_by is None:
        return True
    me = getattr(hr_scope.user, "id", None)
    return claimed_by == me or claimed_by in inactive


async def record_claim_visible(
    session: AsyncSession, hr_scope: HrAccessContext, record: Any,
) -> bool:
    """单条二级场次对当前用户是否可见（直达接口守卫用）。

    只在「被其他受限管理员认领」这一种情形查一次认领人是否软删，其余情形零查询。
    """
    claimed_by = getattr(record, "created_by", None)
    if hr_scope.is_unrestricted or claimed_by is None:
        return True
    me = getattr(hr_scope.user, "id", None)
    if claimed_by == me:
        return True
    inactive = await _inactive_claimants(session, [claimed_by])
    return claimed_by in inactive


async def records_claim_visible(
    session: AsyncSession, hr_scope: HrAccessContext, records: Sequence[Any],
) -> list[Any]:
    """按认领归属过滤场次列表（厂级二级记录 / SOP 二级表条目通用，凭 created_by 判）。

    未受限原样返回；受限时一次批量查「别人认领的场次」的认领人是否软删，再逐条过滤。
    """
    if hr_scope.is_unrestricted:
        return list(records)
    me = getattr(hr_scope.user, "id", None)
    inactive = await _inactive_claimants(session, {
        r.created_by for r in records
        if getattr(r, "created_by", None) is not None and r.created_by != me
    })
    return [
        r for r in records
        if _claim_visible(getattr(r, "created_by", None), hr_scope, inactive)
    ]


def claim_new_session(hr_scope: HrAccessContext) -> uuid.UUID | None:
    """新建场次行的认领人：受限管理员登记的归自己，全量账号登记的恒公共（None）。"""
    return None if hr_scope.is_unrestricted else hr_scope.user.id
