"""五金库物资目录镜像同步器（平台→Bitable 单向，2026-11-17 T1）。

镜像表「五金库物资目录（平台镜像·单向）」（领/退料审批表单的引用数据源）：
平台 hardware_materials 为唯一权威，本模块把平台态单向刷到 Bitable——
员工在审批表单里选到的永远是平台在册物资 + 近实时库存三值。

同步范围 = 在册共用类（is_deleted=false AND active AND managed_class=stocked，
与 service.list_stock_rows 缺省口径一致）：direct 类不占库存、不经领料表单，
不进镜像。镜像行锚点 = 「平台ID」列（UUID 文本）；平台行软删/停用后镜像行
由全量对账删除（表单不再可选）。

三值口径 = service.list_stock_rows：库存量=accepted 批次 remaining 合计、
预扣量=RESERVING 单 need_qty 合计、可领量=在手−预扣（复用同两个子查询，
防两处口径漂移）。类别为镜像表单选（7 类），平台值域已核实与选项一致。

触发三路：
- 物资增/改钩子（service.create_material_manual / update_material）→ 即时
  best-effort 单行 upsert（失败只记日志，不阻断管理端操作）；
- 库存变动钩子（入账/预扣/释放/发料/盘点/退库验收）→ mark_stock_dirty 登记，
  由定时任务批量刷三值（防高频入库逐行打 Bitable）；
- 定时全量对账兜底 warehouse.hardware_mirror_reconcile（30 分钟）：先清
  dirty 队列再全量 diff（补建/更正/删孤儿），事件丢失与漂移最终一致。

幂等：平台ID→record_id 映射缓存（进程内，list_all_records 拉全表构建）；
重复 upsert 写同值无副作用。测试全部 mock 本模块导入的平台 bitable 函数，
不打真飞书。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Coroutine
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.warehouse.bitable_cells import unwrap

# ── 平台 bitable 客户端缺口的本地补位（2026-11-30）──
# main 重构后 app.platform.integrations.feishu.bitable 只剩只读 + 创建/更新，
# 删掉了 delete_record / create_field（仓储镜像同步依赖）。为不改平台公共模块，
# 在仓储侧用其 _request 直接拼同等调用（同一 token/错误包装链路）。


async def _delete_record(
    app_token: str, table_id: str, record_id: str, *,
    app_id: str | None = None, app_secret: str | None = None,
) -> None:
    """删除单条记录（镜像孤儿清理用）。"""
    from app.platform.integrations.feishu.bitable import BITABLE_BASE, _request

    await _request(
        "DELETE",
        f"{BITABLE_BASE}/apps/{app_token}/tables/{table_id}/records/{record_id}",
        app_id=app_id,
        app_secret=app_secret,
    )


async def _batch_delete_records(
    app_token: str, table_id: str, record_ids: list[str], *,
    app_id: str | None = None, app_secret: str | None = None,
) -> int:
    """批量删除记录（单次上限 500）。返回成功条数。

    逐条 DELETE 每个要一次 HTTP 往返（约 1s），孤儿一多就必然撞上调度器
    600s 超时（2026-12-01 实测：183 条孤儿把任务卡死，且超时杀进程时
    删除只做了一半，留下半脏表）。批量接口一次 500 条。
    """
    from app.platform.integrations.feishu.bitable import BITABLE_BASE, _request

    if not record_ids:
        return 0
    data = await _request(
        "POST",
        f"{BITABLE_BASE}/apps/{app_token}/tables/{table_id}/records/batch_delete",
        json_body={"records": record_ids},
        app_id=app_id,
        app_secret=app_secret,
    )
    return len((data or {}).get("records") or [])


async def _create_field(
    app_token: str, table_id: str, field_name: str, field_type: int, *,
    app_id: str | None = None, app_secret: str | None = None,
) -> dict[str, Any]:
    """创建字段（位号列补建用），返回 data 段（含 field_id）。"""
    from app.platform.integrations.feishu.bitable import BITABLE_BASE, _request

    return await _request(
        "POST",
        f"{BITABLE_BASE}/apps/{app_token}/tables/{table_id}/fields",
        json_body={"field_name": field_name, "type": field_type},
        app_id=app_id,
        app_secret=app_secret,
    )


logger = logging.getLogger(__name__)

# 镜像表列（2026-11-17 list_fields 实测字段名；2026-11-25 清单翻新增「位号」）
F_NAME = "物资名称"
F_PLATFORM_ID = "平台ID"
F_SPEC = "规格型号"
F_UNIT = "计量单位"
F_CATEGORY = "类别"
F_ON_HAND = "库存量"
F_RESERVED = "预扣量"
F_AVAILABLE = "可领量"
F_CODE = "编码"
F_LOCATION_NO = "位号"
# 位号列位（文本类型）；表里缺列时由 ensure_location_no_field 补建
FIELD_TYPE_TEXT = 1

ZERO = Decimal("0")

# 库存变动钩子登记的待刷三值物料（进程内；定时任务批量清空）
_pending_stock_ids: set[str] = set()

# 平台ID → record_id 映射缓存（进程内；None=未加载，出错置失效重拉）
_record_map: dict[str, str] | None = None

# 全量对账互斥锁（2026-12-01）：对账的「删旧建新」与即时刷新的「按映射更新」
# 并发执行会互相踩——即时刷新拿着旧 record_id 去 update 已删行，1254043 后
# 降级新建，于是同一平台ID 出现两行、表持续膨胀（实测 394→793）。
# 用一把进程内锁把两者串行化：谁拿到锁谁做，另一个等或跳过。
_reconcile_lock: Any = None


def _get_reconcile_lock() -> Any:
    """惰性创建 asyncio.Lock（必须在有事件循环时创建）。"""
    global _reconcile_lock
    if _reconcile_lock is None:
        import asyncio

        _reconcile_lock = asyncio.Lock()
    return _reconcile_lock


def _mirror_target() -> tuple[str, str] | None:
    """镜像表坐标（base, table）；任一未配置返回 None（同步自空转）。

    2026-11-30 起走运行参数（页面可改，60s 生效），DB 缺行回落同名 env。
    """
    from app.modules.warehouse.ops_config.runtime_store import runtime_store

    base = str(runtime_store.get_value("hardware_mirror_base_token") or "").strip()
    table = str(runtime_store.get_value("hardware_mirror_table_id") or "").strip()
    return (base, table) if base and table else None


def _credentials() -> tuple[str | None, str | None]:
    """仓储应用凭证（镜像表由仓储应用创建，许康福已授 full_access）。"""
    s = get_settings()
    return s.WAREHOUSE_FEISHU_APP_ID or None, s.WAREHOUSE_FEISHU_APP_SECRET or None


def invalidate_record_map() -> None:
    """失效映射缓存（测试隔离用；下轮同步重拉全表）。"""
    global _record_map
    _record_map = None


def mark_stock_dirty(*material_ids: UUID | str) -> None:
    """库存变动钩子：登记待刷三值的物料（service/stocktake 各动账点调用）。

    除登记外，还会**安排一次延迟数秒的即时刷新**（2026-12-01 新增）：
    飞书审批表单的「可领量」列读的就是镜像表，仅靠定时轮询（现 1 分钟）
    用户填单时仍可能看到旧值。这里在动账后 ~3 秒触发一次快刷，把常见
    「审批通过后立刻去填下一张单」的场景压到接近实时。定时任务仍是兜底。
    """
    for mid in material_ids:
        _pending_stock_ids.add(str(mid))
    _schedule_immediate_flush()


#: 即时刷新去抖窗口（秒）：动账很密集时不要每次都打飞书 API
_IMMEDIATE_FLUSH_DELAY = 3.0
_immediate_flush_task: Any = None


def _schedule_immediate_flush() -> None:
    """安排一次延迟 3 秒的 dirty 快刷（已有未执行的则不重复排）。

    只在事件循环可用时生效（service 在异步请求/事件处理中调用）；
    无运行循环（纯单测/同步上下文）时静默跳过，交给定时任务。
    """
    global _immediate_flush_task
    try:
        import asyncio

        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _immediate_flush_task is not None and not _immediate_flush_task.done():
        return  # 已排了一个，等它跑完即可（dirty 集合会累积）

    async def _flush() -> None:
        await asyncio.sleep(_IMMEDIATE_FLUSH_DELAY)
        try:
            from app.core.database import async_session_factory

            ids = take_dirty_ids()
            if not ids:
                return
            async with async_session_factory() as session:
                n = await refresh_stock_values(session, sorted(ids))
                await session.commit()
            if n:
                logger.info("五金镜像三值即时刷新: %d 行", n)
        except Exception:  # noqa: BLE001 — 即时刷失败由定时任务兜底
            logger.warning("五金镜像即时刷新失败（定时任务兜底）", exc_info=True)

    _immediate_flush_task = loop.create_task(_flush())


def take_dirty_ids() -> set[str]:
    """取走并清空 dirty 集合（定时任务批量刷新）。"""
    ids = set(_pending_stock_ids)
    _pending_stock_ids.clear()
    return ids


def build_material_fields(
    material: Any, on_hand: Decimal, reserved: Decimal
) -> dict[str, Any]:
    """平台行 → 镜像 fields dict（纯函数，测试直接断言）。

    编码、规格、位号均为文本列，空值统一写空串：确保平台清空编码/规格/位号
    时，飞书 PUT 能同步清空对应单元格，而不是保留旧值。
    """
    available = (on_hand or ZERO) - (reserved or ZERO)
    return {
        F_NAME: material.name,
        F_PLATFORM_ID: str(material.id),
        F_SPEC: material.spec or "",
        F_UNIT: material.unit or "",
        F_CATEGORY: material.category or "",
        F_ON_HAND: float(on_hand or ZERO),
        F_RESERVED: float(reserved or ZERO),
        F_AVAILABLE: float(available),
        F_LOCATION_NO: getattr(material, "location_no", None) or "",
        F_CODE: getattr(material, "code", None) or "",
    }


def _is_mirror_eligible(material: Any) -> bool:
    """是否属于镜像表范围：未删 ∧ 启用 ∧ 共用类 stocked ∧ 有非空位号。"""
    return (
        material is not None
        and not bool(getattr(material, "is_deleted", False))
        and bool(getattr(material, "active", False))
        and getattr(material, "managed_class", None) == "stocked"
        and bool(str(getattr(material, "location_no", None) or "").strip())
    )


async def ensure_location_no_field() -> bool:
    """镜像表缺「位号」列时补建（幂等；列已存在/建成功=True，未配置镜像=False）。

    镜像表由仓储应用创建且许康福已授 full_access，可 API 加列（2026-11-25
    清单翻新配套）。翻新脚本/运维在首次同步前调用一次即可。
    """
    target = _mirror_target()
    if target is None:
        return False
    base, table = target
    app_id, app_secret = _credentials()
    if not (app_id and app_secret):
        return False
    from app.platform.integrations.feishu.bitable import list_fields

    existing = await list_fields(
        base, table, app_id=app_id, app_secret=app_secret
    )
    if any(f.get("field_name") == F_LOCATION_NO for f in existing):
        return True
    field = await _create_field(
        base, table, F_LOCATION_NO, FIELD_TYPE_TEXT,
        app_id=app_id, app_secret=app_secret,
    )
    logger.info("镜像表补建「位号」列: %s", field.get("field_id") or "失败")
    return bool(field)


def build_stock_fields(on_hand: Decimal, reserved: Decimal) -> dict[str, Any]:
    """三值 fields dict（库存变动批量刷新只 PATCH 这三列）。"""
    available = (on_hand or ZERO) - (reserved or ZERO)
    return {
        F_ON_HAND: float(on_hand or ZERO),
        F_RESERVED: float(reserved or ZERO),
        F_AVAILABLE: float(available),
    }


async def _load_record_map(db: AsyncSession | None = None) -> dict[str, str]:
    """平台ID → record_id（缓存；缺省拉全表——全量对账同源数据）。"""
    global _record_map
    if _record_map is not None:
        return _record_map
    from app.platform.integrations.feishu.bitable import list_all_records

    target = _mirror_target()
    if target is None:
        return {}
    base, table = target
    app_id, app_secret = _credentials()
    records = await list_all_records(
        base, table, app_id=app_id, app_secret=app_secret
    )
    mapping: dict[str, str] = {}
    for rec in records:
        pid = str(unwrap((rec.get("fields") or {}).get(F_PLATFORM_ID)) or "").strip()
        if pid:
            mapping[pid] = str(rec.get("record_id") or "")
    _record_map = mapping
    return mapping


async def _stock_values(
    db: AsyncSession, material_ids: list[str]
) -> dict[str, tuple[Decimal, Decimal]]:
    """批量三值（口径=list_stock_rows：复用 service 的 on_hand/reserved 子查询）。

    非 UUID 锚点（镜像缓存混入的孤儿/脏值）跳过——调用方按缺行处理。
    """
    from app.modules.warehouse.hardware.models import HardwareMaterial
    from app.modules.warehouse.hardware.service import (
        _on_hand_subquery,
        _reserved_subquery,
    )

    ids: list[UUID] = []
    for mid in material_ids:
        try:
            ids.append(UUID(mid))
        except (ValueError, AttributeError, TypeError):
            continue
    if not ids:
        return {}
    on_hand = _on_hand_subquery()
    reserved = _reserved_subquery()
    rows = (
        await db.execute(
            select(
                HardwareMaterial.id,
                func.coalesce(on_hand.c.on_hand, ZERO),
                func.coalesce(reserved.c.reserved, ZERO),
            )
            .outerjoin(on_hand, on_hand.c.material_id == HardwareMaterial.id)
            .outerjoin(reserved, reserved.c.material_id == HardwareMaterial.id)
            .where(HardwareMaterial.id.in_(ids))
        )
    ).all()
    return {str(mid): (on or ZERO, res or ZERO) for mid, on, res in rows}


async def _write(
    record_id: str | None, fields: dict[str, Any], *, platform_id: str
) -> str:
    """按锚点 upsert 一行（record_id 空=新建），返回落位 record_id。"""
    from app.platform.integrations.feishu.bitable import (
        batch_create_records,
        update_record,
    )

    target = _mirror_target()
    if target is None:
        return ""
    base, table = target
    app_id, app_secret = _credentials()
    if record_id:
        await update_record(
            base, table, record_id, fields, app_id=app_id, app_secret=app_secret
        )
        return record_id
    created = await batch_create_records(
        base, table, [fields], app_id=app_id, app_secret=app_secret
    )
    if created:
        _cache_upsert(platform_id, created[0])
    return created[0] if created else ""


def _cache_upsert(platform_id: str, record_id: str) -> None:
    """新建行回填映射缓存（缓存未加载时跳过——下轮全量拉表自然对齐）。"""
    if _record_map is not None:
        _record_map[platform_id] = record_id


def _cache_pop(platform_id: str) -> None:
    """删除行同步移除映射缓存。"""
    if _record_map is not None:
        _record_map.pop(platform_id, None)


async def sync_material(db: AsyncSession, material_id: UUID | str) -> str:
    """单行实时镜像同步（增/改/删统一入口；返回落位 record_id，删除或未配置返回空串）。

    - 符合镜像准入（未删 ∧ 启用 ∧ stocked ∧ 有非空位号）→ upsert 到飞书多维表；
    - 不再符合准入（软删、停用、改 direct、清空位号）→ 若飞书已存在该行，立即删除；
    - 与 ``reconcile_mirror`` / ``refresh_stock_values`` 共用进程内锁串行化，
      且遇到 1254043（缓存 record_id 失效）自动重拉映射后重试一次。
    """
    lock = _get_reconcile_lock()
    async with lock:
        return await _sync_material_locked(db, material_id)


async def _sync_material_locked(db: AsyncSession, material_id: UUID | str) -> str:
    """单行同步实现（调用方必须持有 _get_reconcile_lock）。"""
    from app.modules.warehouse.hardware.models import HardwareMaterial
    from app.platform.integrations.feishu.bitable import BitableAPIError

    target = _mirror_target()
    if target is None:
        return ""
    app_id, app_secret = _credentials()
    if not app_id or not app_secret:
        return ""
    base, table = target

    mid = UUID(str(material_id))
    pid = str(mid)
    material = await db.get(HardwareMaterial, mid)
    mapping = await _load_record_map()

    if not _is_mirror_eligible(material):
        record_id = mapping.get(pid)
        if not record_id:
            return ""
        await _delete_record_throttled(
            base, table, record_id, app_id=app_id, app_secret=app_secret
        )
        _cache_pop(pid)
        logger.info("五金镜像行已实时删除: pid=%s record_id=%s", pid, record_id)
        return ""

    values = await _stock_values(db, [pid])
    on, res = values.get(pid, (ZERO, ZERO))
    fields = build_material_fields(material, on, res)
    record_id = mapping.get(pid)
    try:
        return await _write(record_id, fields, platform_id=pid)
    except BitableAPIError as exc:
        if not record_id or "1254043" not in str(exc):
            raise
        # 缓存 record_id 已失效（如刚被全量对账或手工删掉）→ 失效重拉再写一次
        invalidate_record_map()
        fresh_map = await _load_record_map()
        return await _write(fresh_map.get(pid), fields, platform_id=pid)


async def refresh_stock_values(db: AsyncSession, material_ids: list[str]) -> int:
    """批量刷三值（库存变动 dirty 队列路径）；镜像无该行则跳过（对账补建）。

    2026-12-01：record_map 命中不到时**强制重拉一次**再试。原因：全量对账
    删旧建新后 record_id 全变，若进程内有陈旧缓存，本函数会把所有 dirty 行
    都当「镜像无该行」静默跳过，Bitable 的可领量就永远停在旧值（实测表现：
    平台库存 350、飞书表单显示 0）。

    与 ``reconcile_mirror`` 共用进程内锁：对账正在删旧建新时，本函数等着
    （而不是拿着旧 record_id 去 update 撞 1254043 再降级新建）。
    """
    if not material_ids:
        return 0
    lock = _get_reconcile_lock()
    async with lock:  # 等对账做完再刷，避免映射错位
        return await _refresh_stock_values_locked(db, material_ids)


async def _refresh_stock_values_locked(db: AsyncSession, material_ids: list[str]) -> int:
    """刷三值实现（调用方必须持有 _get_reconcile_lock）。"""
    mapping = await _load_record_map()
    missing = [mid for mid in material_ids if mid not in mapping]
    if missing:
        # 缓存可能指向已被全量对账删掉的行 → 失效重拉一次
        invalidate_record_map()
        mapping = await _load_record_map()
    values = await _stock_values(db, material_ids)
    from app.platform.integrations.feishu.bitable import update_record

    target = _mirror_target()
    if target is None:
        return 0
    base, table = target
    app_id, app_secret = _credentials()
    touched = 0
    for mid in material_ids:
        record_id = mapping.get(mid)
        if not record_id or mid not in values:
            continue
        on, res = values[mid]
        await update_record(
            base,
            table,
            record_id,
            build_stock_fields(on, res),
            app_id=app_id,
            app_secret=app_secret,
        )
        touched += 1
    return touched


async def _platform_rows(db: AsyncSession) -> list[Any]:
    """平台在册共用类全集（镜像范围；测试可 monkeypatch 本函数圈定合成行）。

    **位号为空的行不进镜像表**（2026-12-01 拍板）：飞书审批表单的「位号」
    控件是必填的多维表格引用，候选项来自这张镜像表的「位号」列。没有位号的
    物资即使进了镜像表，用户在表单上也选不到位号、提交必然失败，反而把
    下拉撑长（触发「加载数据过多请精准输入后查询」）。因此镜像范围收窄为
    「有效 ∧ 未删 ∧ stocked ∧ 有位号」。

    实现注意：**不要用 func.trim()/upper() 包裹列**——那会让 PostgreSQL 放弃
    索引走全表扫描，本任务每分钟跑一次、还要逐行比对 Bitable，实测会超时
    （2026-12-01 12:01 出现 600s timeout）。改用「非 NULL + 非空串」两个
    可下推的条件，空白字符串在 Python 侧再过滤一遍。

    代价：无位号物资在飞书上无法申领。新增物资请先在平台补齐位号（或同步
    修订 Excel 清单）后再上线。
    """
    from app.modules.warehouse.hardware.models import HardwareMaterial

    rows = list(
        (
            await db.execute(
                select(HardwareMaterial).where(
                    HardwareMaterial.is_deleted.is_(False),
                    HardwareMaterial.active.is_(True),
                    HardwareMaterial.managed_class == "stocked",
                    HardwareMaterial.location_no.is_not(None),
                    HardwareMaterial.location_no != "",
                )
            )
        ).scalars().all()
    )
    # 纯空白（"   "）在 SQL 里不好判等，Python 侧廉价过滤
    return [m for m in rows if str(getattr(m, "location_no", "") or "").strip()]


async def reconcile_mirror(db: AsyncSession) -> dict[str, int]:
    """全量对账：补建缺失行 + 更正漂移行 + 删除孤儿行（幂等，30 分钟兜底）。

    孤儿行 = 镜像平台ID不在平台在册集合（软删/停用/direct 的行，表单不可选）。

    与 ``refresh_stock_values`` 共用进程内锁串行执行（见 ``_get_reconcile_lock``）：
    两者的「删旧建新」与「按缓存映射更新」并发会互相踩出重复行。
    """
    lock = _get_reconcile_lock()
    if lock.locked():
        logger.info("镜像全量对账跳过：即时刷新正在执行")
        return {"created": 0, "updated": 0, "deleted": 0, "platform": 0, "mirror": 0}
    async with lock:
        return await _reconcile_mirror_locked(db)


async def _reconcile_mirror_locked(db: AsyncSession) -> dict[str, int]:
    """全量对账实现（调用方必须持有 _get_reconcile_lock）。"""
    from app.platform.integrations.feishu.bitable import (
        BitableAPIError,
        batch_create_records,
        list_all_records,
        update_record,
    )

    target = _mirror_target()
    stats = {"created": 0, "updated": 0, "deleted": 0, "platform": 0, "mirror": 0}
    if target is None:
        return stats
    app_id, app_secret = _credentials()
    if not app_id or not app_secret:
        logger.warning("镜像同步自空转：仓储应用凭证未配置")
        return stats
    base, table = target

    rows = await _platform_rows(db)
    platform_ids = [str(m.id) for m in rows]
    stats["platform"] = len(rows)

    records = await list_all_records(
        base, table, app_id=app_id, app_secret=app_secret
    )
    stats["mirror"] = len(records)
    # mirror_rows 按平台ID 建索引（同 ID 多行时留首条做更新锚点）；
    # all_records 保留逐行展开——孤儿清理必须遍历它，否则同 ID 的重复行
    # 只删掉一条、其余残留（2026-11-30 实测：944 行重复数据只删掉 19 行）。
    mirror_rows: dict[str, tuple[str, dict[str, Any]]] = {}
    all_records: list[tuple[str, str]] = []  # (record_id, pid)
    for rec in records:
        fields = rec.get("fields") or {}
        pid = str(unwrap(fields.get(F_PLATFORM_ID)) or "").strip()
        if not pid:
            continue
        rid = str(rec.get("record_id") or "")
        all_records.append((rid, pid))
        mirror_rows.setdefault(pid, (rid, fields))

    values = await _stock_values(db, platform_ids)
    to_create: list[dict[str, Any]] = []
    for m in rows:
        pid = str(m.id)
        on, res = values.get(pid, (ZERO, ZERO))
        fields = build_material_fields(m, on, res)
        if pid not in mirror_rows:
            to_create.append(fields)
            continue
        record_id, current = mirror_rows[pid]
        if _fields_diff(current, fields):
            try:
                await update_record(
                    base, table, record_id, fields, app_id=app_id, app_secret=app_secret
                )
                stats["updated"] += 1
            except BitableAPIError as exc:
                if "1254043" not in str(exc):  # RecordIdNotFound
                    raise
                # 记录不存在：**先重拉一次定位，不要直接新建**（2026-12-01 修）。
                # 直接新建会在「同一平台ID 已被别的路径重建过」时留下重复行，
                # 这正是 Bitable 记录数反复膨胀（394→793）的主因。
                fresh = await list_all_records(
                    base, table, app_id=app_id, app_secret=app_secret
                )
                fresh_rid = ""
                for rec in fresh:
                    f2 = rec.get("fields") or {}
                    if str(unwrap(f2.get(F_PLATFORM_ID)) or "").strip() == pid:
                        fresh_rid = str(rec.get("record_id") or "")
                        break
                if fresh_rid:
                    await update_record(
                        base, table, fresh_rid, fields,
                        app_id=app_id, app_secret=app_secret,
                    )
                    stats["updated"] += 1
                    logger.info("镜像行重建后已按新 record_id 更新: pid=%s", pid)
                else:
                    to_create.append(fields)
                    logger.warning("镜像行确不存在，转新建: pid=%s", pid)
    if to_create:
        created_ids = await batch_create_records(
            base, table, to_create, app_id=app_id, app_secret=app_secret
        )
        stats["created"] = len(created_ids)

    # 孤儿清理：遍历逐行记录（不是 mirror_rows 字典）——同平台ID 的多余重复行
    # 也要删干净。走**批量删除**（2026-12-01）：逐条 DELETE 时孤儿一多就撞
    # 调度器 600s 超时，而且超时杀进程会让删除只做一半，留下位号被清空的半脏表
    # （实测 394 条被搞成 577 条 / 539 条无位号）。
    platform_set = set(platform_ids)
    seen_pid: set[str] = set()
    orphan_ids: list[str] = []
    for record_id, pid in all_records:
        keep = pid in platform_set and pid not in seen_pid
        if keep:
            seen_pid.add(pid)
            continue
        # 孤儿，或同 ID 的第 2+ 条重复行 —— 都删
        orphan_ids.append(record_id)

    if orphan_ids:
        deleted = 0
        for i in range(0, len(orphan_ids), 500):
            chunk = orphan_ids[i:i + 500]
            try:
                deleted += await _batch_delete_records(
                    base, table, chunk, app_id=app_id, app_secret=app_secret
                )
            except BitableAPIError as exc:
                # 批量失败降级为逐条（限流 1254607 时退避；单条 1254043 视为已删）
                logger.warning("镜像批量删除失败，降级逐条: %s", exc)
                for rid in chunk:
                    await _delete_record_throttled(
                        base, table, rid, app_id=app_id, app_secret=app_secret
                    )
                    deleted += 1
        stats["deleted"] = deleted

    invalidate_record_map()  # 下轮重拉（增删后缓存已失真）
    return stats


async def _delete_record_throttled(
    base: str, table: str, record_id: str, *,
    app_id: str | None = None, app_secret: str | None = None,
    retries: int = 3,
) -> None:
    """删除单条记录（带限流退避重试：飞书密集删会 1254607 Data not ready）。"""
    import asyncio

    from app.platform.integrations.feishu.bitable import BitableAPIError

    for attempt in range(retries):
        try:
            await _delete_record(
                base, table, record_id, app_id=app_id, app_secret=app_secret
            )
            return
        except BitableAPIError as exc:
            msg = str(exc)
            # 1254607 数据未就绪 / 限流：短暂等待后重试；1254043 记录已不存在：视为成功
            if "1254043" in msg:
                return
            if ("1254607" in msg or "too many" in msg.lower()) and attempt < retries - 1:
                await asyncio.sleep(1.5 * (attempt + 1))
                continue
            raise


def _fields_diff(current: dict[str, Any], expected: dict[str, Any]) -> bool:
    """镜像现行 fields vs 期望 fields（文本 unwrap 归一 + 数值 float 归一）。"""
    for key, want in expected.items():
        have = current.get(key)
        if isinstance(want, float):
            try:
                got = float(unwrap(have))
            except (TypeError, ValueError):
                got = None
            if got is None or abs(got - want) > 1e-9:
                return True
        else:
            if str(unwrap(have) or "").strip() != str(want).strip():
                return True
    # 编码列被外部清空的场景（期望无键、镜像有残值）不追删——空值语义留白
    return False


# ── service/stocktake 动账钩子（best-effort，绝不阻断主流程）──


def _schedule_after_commit(
    db: AsyncSession | None,
    coro_factory: Callable[[], Coroutine[Any, Any, None]],
    *,
    label: str,
) -> None:
    """在当前 DB 事务提交后再调度后台协程（避免独立会话读到未提交旧值）。

    - 事务回滚时取消调度（不向飞书推未生效改动）；
    - 无活跃事务或测试 mock 会话时直接立即调度；
    - 无运行事件循环时静默跳过并记告警（由定时对账兜底）。
    """
    import asyncio

    from sqlalchemy import event

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        logger.warning("[镜像] 无事件循环，跳过即时同步: %s", label)
        return

    def _fire() -> None:
        if loop.is_closed():
            return
        loop.create_task(coro_factory())

    sync_sess = getattr(db, "sync_session", None)
    if sync_sess is not None and sync_sess.in_transaction():
        cancelled = False

        def _on_rollback(_sess: Any, _prev_tx: Any) -> None:
            nonlocal cancelled
            cancelled = True

        def _on_commit(_sess: Any) -> None:
            if not cancelled:
                _fire()

        event.listen(sync_sess, "after_soft_rollback", _on_rollback, once=True)
        event.listen(sync_sess, "after_commit", _on_commit, once=True)
        return

    _fire()


def hook_material_upserted(db: AsyncSession, material_id: UUID | str) -> None:
    """物资增/改/删后即时同步（fire-and-forget：事务提交后独立会话执行，失败只记日志）。"""
    pid = str(material_id)

    async def _run() -> None:
        from app.core.database import async_session_factory

        try:
            async with async_session_factory() as session:
                await sync_material(session, pid)
        except Exception:  # noqa: BLE001 — 镜像失败不影响平台主数据操作
            logger.warning(
                "[镜像] 物资实时同步失败（对账兜底）: material_id=%s", pid,
                exc_info=True,
            )

    _schedule_after_commit(db, _run, label=f"material:{pid}")


hook_material_deleted = hook_material_upserted


def hook_reconcile_mirror(db: AsyncSession | None) -> None:
    """批量导入/回填编码提交后异步触发一次全量对账，避免苦等 30 分钟定时对账。"""

    async def _run() -> None:
        from app.core.database import async_session_factory

        try:
            async with async_session_factory() as session:
                stats = await reconcile_mirror(session)
                await session.commit()
            if stats.get("created") or stats.get("updated") or stats.get("deleted"):
                logger.info("[镜像] 批量导入后自动对账完成: %s", stats)
        except Exception:  # noqa: BLE001 — 不影响主导入流程
            logger.warning("[镜像] 批量导入后自动对账失败（定时任务兜底）", exc_info=True)

    _schedule_after_commit(db, _run, label="reconcile_after_import")
