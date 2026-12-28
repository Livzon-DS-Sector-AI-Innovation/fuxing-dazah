"""QA COA 数据访问层：只负责 SQL，校验/守卫由 service 编排。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import cast, delete, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.modules.qa.models import (
    CoaCopyLink,
    CoaProduct,
    CoaProductField,
    CoaRenderRecord,
    CoaReport,
    CoaReportValue,
    CoaSerialSettings,
    CoaStandard,
    CoaStandardField,
    CoaStandardItem,
)

# ───────────────────────── 产品 ─────────────────────────


async def list_products(
    db: AsyncSession, *, active_only: bool = False
) -> list[CoaProduct]:
    conditions: list[ColumnElement[bool]] = [CoaProduct.is_deleted.is_(False)]
    if active_only:
        conditions.append(CoaProduct.is_active.is_(True))
    result = await db.execute(
        select(CoaProduct)
        .where(*conditions)
        .order_by(CoaProduct.sort_order, CoaProduct.code)
    )
    return list(result.scalars())


async def get_product(db: AsyncSession, product_id: uuid.UUID) -> CoaProduct | None:
    result = await db.execute(
        select(CoaProduct)
        .where(CoaProduct.id == product_id, CoaProduct.is_deleted.is_(False))
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


# ───────────────────────── 流水号 ─────────────────────────

# 流水号不落计数表，没有常驻的行可以锁：用一把具名的事务级咨询锁
_SERIAL_LOCK_NAME = "qa:coa:serial"


async def lock_serial(db: AsyncSession) -> None:
    """锁到事务结束：流水号按「今天已用到的最大序号 + 1」现算，全产品的发号与人工设置不能并发各算各的。"""
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(_SERIAL_LOCK_NAME))))


async def report_serials_with_prefix(db: AsyncSession, prefix: str) -> set[str]:
    """现存登记上以 prefix 开头的流水号（全产品，不含已作废）。只取号，不把登记行读进内存。"""
    result = await db.execute(
        select(CoaReport.serial_no).where(
            CoaReport.serial_no.like(f"{prefix}%"), CoaReport.is_deleted.is_(False)
        )
    )
    return {serial for (serial,) in result if serial}


async def get_serial_settings(db: AsyncSession) -> CoaSerialSettings | None:
    """流水号的人工设置：按理只有一行，保险起见取最早的那行。"""
    result = await db.execute(
        select(CoaSerialSettings)
        .where(CoaSerialSettings.is_deleted.is_(False))
        .order_by(CoaSerialSettings.created_at, CoaSerialSettings.id)
        .limit(1)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def save_serial_settings(
    db: AsyncSession, *, day: str, serial: str, actor_id: uuid.UUID | None
) -> None:
    """记下某一天的「当前流水号」：有行就改，没有才建（调用方已持锁，不会并发各建一行）。"""
    settings = await get_serial_settings(db)
    if settings is None:
        db.add(
            CoaSerialSettings(
                base_day=day, base_serial=serial, created_by=actor_id, updated_by=actor_id
            )
        )
    else:
        settings.base_day = day
        settings.base_serial = serial
        settings.updated_by = actor_id
    await db.flush()


async def list_products_by_ids(
    db: AsyncSession, product_ids: list[uuid.UUID]
) -> list[CoaProduct]:
    """按 id 批量取产品（出具检索结果拼装用）。"""
    if not product_ids:
        return []
    result = await db.execute(
        select(CoaProduct).where(
            CoaProduct.id.in_(product_ids), CoaProduct.is_deleted.is_(False)
        )
    )
    return list(result.scalars())


async def find_product_by_code(
    db: AsyncSession, code: str, *, exclude_id: uuid.UUID | None = None
) -> CoaProduct | None:
    conditions: list[ColumnElement[bool]] = [
        CoaProduct.code == code,
        CoaProduct.is_deleted.is_(False),
    ]
    if exclude_id is not None:
        conditions.append(CoaProduct.id != exclude_id)
    result = await db.execute(select(CoaProduct).where(*conditions))
    return result.scalar_one_or_none()


async def find_product_by_name(
    db: AsyncSession, name: str, *, exclude_id: uuid.UUID | None = None
) -> CoaProduct | None:
    conditions: list[ColumnElement[bool]] = [
        CoaProduct.name == name,
        CoaProduct.is_deleted.is_(False),
    ]
    if exclude_id is not None:
        conditions.append(CoaProduct.id != exclude_id)
    result = await db.execute(select(CoaProduct).where(*conditions))
    return result.scalar_one_or_none()


async def count_standards_by_product(db: AsyncSession) -> dict[uuid.UUID, int]:
    result = await db.execute(
        select(CoaStandard.product_id, func.count())
        .where(CoaStandard.is_deleted.is_(False))
        .group_by(CoaStandard.product_id)
    )
    return {product_id: int(count) for product_id, count in result}


# ───────────────────────── 产品批次信息字段配置 ─────────────────────────


async def list_product_fields(
    db: AsyncSession, product_id: uuid.UUID
) -> list[CoaProductField]:
    result = await db.execute(
        select(CoaProductField)
        .where(
            CoaProductField.product_id == product_id,
            CoaProductField.is_deleted.is_(False),
        )
        .order_by(CoaProductField.sort_order, CoaProductField.created_at)
    )
    return list(result.scalars())


async def list_product_fields_of(
    db: AsyncSession, product_ids: list[uuid.UUID]
) -> list[CoaProductField]:
    """多个产品的默认字段（一次取一批，列表上的模板状态用）。"""
    if not product_ids:
        return []
    result = await db.execute(
        select(CoaProductField)
        .where(
            CoaProductField.product_id.in_(product_ids),
            CoaProductField.is_deleted.is_(False),
        )
        .order_by(CoaProductField.sort_order, CoaProductField.created_at)
    )
    return list(result.scalars())


async def replace_product_fields(
    db: AsyncSession,
    product_id: uuid.UUID,
    rows: list[dict[str, Any]],
) -> None:
    """字段配置全量替换：硬删后批量插入（配置非审计对象，报告值同款）。"""
    await db.execute(
        delete(CoaProductField).where(CoaProductField.product_id == product_id)
    )
    if rows:
        for row in rows:
            db.add(CoaProductField(product_id=product_id, **row))
        await db.flush()


# ───────────────────────── 客户标准 ─────────────────────────


async def list_standards(
    db: AsyncSession,
    *,
    product_id: uuid.UUID | None = None,
    active_only: bool = False,
) -> list[CoaStandard]:
    conditions: list[ColumnElement[bool]] = [CoaStandard.is_deleted.is_(False)]
    if product_id is not None:
        conditions.append(CoaStandard.product_id == product_id)
    if active_only:
        conditions.append(CoaStandard.is_active.is_(True))
    result = await db.execute(
        select(CoaStandard)
        .where(*conditions)
        .order_by(CoaStandard.product_id, CoaStandard.code)
    )
    return list(result.scalars())


async def get_standard(db: AsyncSession, standard_id: uuid.UUID) -> CoaStandard | None:
    result = await db.execute(
        select(CoaStandard)
        .where(CoaStandard.id == standard_id, CoaStandard.is_deleted.is_(False))
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def list_standards_by_ids(
    db: AsyncSession, standard_ids: list[uuid.UUID]
) -> list[CoaStandard]:
    """按 id 批量取客户标准（出具检索结果拼装用）。"""
    if not standard_ids:
        return []
    result = await db.execute(
        select(CoaStandard).where(
            CoaStandard.id.in_(standard_ids), CoaStandard.is_deleted.is_(False)
        )
    )
    return list(result.scalars())


async def find_standard_by_code(
    db: AsyncSession,
    product_id: uuid.UUID,
    code: str,
    *,
    exclude_id: uuid.UUID | None = None,
) -> CoaStandard | None:
    conditions: list[ColumnElement[bool]] = [
        CoaStandard.product_id == product_id,
        CoaStandard.code == code,
        CoaStandard.is_deleted.is_(False),
    ]
    if exclude_id is not None:
        conditions.append(CoaStandard.id != exclude_id)
    result = await db.execute(select(CoaStandard).where(*conditions))
    return result.scalar_one_or_none()


async def list_standards_by_code(db: AsyncSession, code: str) -> list[CoaStandard]:
    """按模板编号跨产品查标准（启用的在前）。

    模板编号只在产品内唯一；COA 上印的报告编号不含产品信息，扫描件校验只能
    拿编号全局找。通常只命中一份，命中多份时由调用方交给人选。
    """
    result = await db.execute(
        select(CoaStandard)
        .where(CoaStandard.code == code, CoaStandard.is_deleted.is_(False))
        .order_by(CoaStandard.is_active.desc(), CoaStandard.created_at)
    )
    return list(result.scalars())


async def find_standard_superseded_by(
    db: AsyncSession, successor_id: uuid.UUID
) -> CoaStandard | None:
    """被这个标准接替的旧版本（「更新版本」迁入未出报登记时找来源标准）。"""
    result = await db.execute(
        select(CoaStandard).where(
            CoaStandard.superseded_by_id == successor_id,
            CoaStandard.is_deleted.is_(False),
        )
    )
    return result.scalars().first()


async def count_items_by_standard(db: AsyncSession) -> dict[uuid.UUID, int]:
    result = await db.execute(
        select(CoaStandardItem.standard_id, func.count())
        .where(CoaStandardItem.is_deleted.is_(False))
        .group_by(CoaStandardItem.standard_id)
    )
    return {standard_id: int(count) for standard_id, count in result}


async def count_reports_by_standard(db: AsyncSession) -> dict[uuid.UUID, int]:
    result = await db.execute(
        select(CoaReport.standard_id, func.count())
        .where(CoaReport.is_deleted.is_(False))
        .group_by(CoaReport.standard_id)
    )
    return {standard_id: int(count) for standard_id, count in result}


# ───────────────────────── 标准级字段覆盖（稀疏） ─────────────────────────


async def list_standard_fields(
    db: AsyncSession, standard_id: uuid.UUID
) -> list[CoaStandardField]:
    result = await db.execute(
        select(CoaStandardField)
        .where(
            CoaStandardField.standard_id == standard_id,
            CoaStandardField.is_deleted.is_(False),
        )
        .order_by(CoaStandardField.sort_order, CoaStandardField.created_at)
    )
    return list(result.scalars())


async def list_standard_fields_of(
    db: AsyncSession, standard_ids: list[uuid.UUID]
) -> list[CoaStandardField]:
    """多份标准的覆盖字段（一次取一批，列表上的模板状态用）。"""
    if not standard_ids:
        return []
    result = await db.execute(
        select(CoaStandardField)
        .where(
            CoaStandardField.standard_id.in_(standard_ids),
            CoaStandardField.is_deleted.is_(False),
        )
        .order_by(CoaStandardField.sort_order, CoaStandardField.created_at)
    )
    return list(result.scalars())


async def replace_standard_fields(
    db: AsyncSession,
    standard_id: uuid.UUID,
    rows: list[dict[str, Any]],
) -> None:
    """标准字段覆盖全量替换：硬删后批量插入（配置非审计对象）。"""
    await db.execute(
        delete(CoaStandardField).where(CoaStandardField.standard_id == standard_id)
    )
    if rows:
        for row in rows:
            db.add(CoaStandardField(standard_id=standard_id, **row))
        await db.flush()


async def delete_standard_fields(db: AsyncSession, standard_id: uuid.UUID) -> None:
    """恢复产品默认=删覆盖；删除标准时也走这里清孤儿。"""
    await db.execute(
        delete(CoaStandardField).where(CoaStandardField.standard_id == standard_id)
    )


# ───────────────────────── 标准项目 ─────────────────────────


async def list_items(
    db: AsyncSession, standard_id: uuid.UUID
) -> list[CoaStandardItem]:
    result = await db.execute(
        select(CoaStandardItem)
        .where(
            CoaStandardItem.standard_id == standard_id,
            CoaStandardItem.is_deleted.is_(False),
        )
        .order_by(CoaStandardItem.sort_order, CoaStandardItem.created_at)
    )
    return list(result.scalars())


async def list_items_of_standards(
    db: AsyncSession, standard_ids: list[uuid.UUID]
) -> list[CoaStandardItem]:
    if not standard_ids:
        return []
    result = await db.execute(
        select(CoaStandardItem)
        .where(
            CoaStandardItem.standard_id.in_(standard_ids),
            CoaStandardItem.is_deleted.is_(False),
        )
        .order_by(CoaStandardItem.standard_id, CoaStandardItem.sort_order)
    )
    return list(result.scalars())


async def get_item(db: AsyncSession, item_id: uuid.UUID) -> CoaStandardItem | None:
    result = await db.execute(
        select(CoaStandardItem).where(
            CoaStandardItem.id == item_id, CoaStandardItem.is_deleted.is_(False)
        )
    )
    return result.scalar_one_or_none()


# ───────────────────────── 出具报告 ─────────────────────────


async def list_reports(db: AsyncSession, product_id: uuid.UUID) -> list[CoaReport]:
    result = await db.execute(
        select(CoaReport)
        .where(CoaReport.product_id == product_id, CoaReport.is_deleted.is_(False))
        .order_by(CoaReport.created_at.desc())
    )
    return list(result.scalars())


async def get_report(
    db: AsyncSession, report_id: uuid.UUID, *, for_update: bool = False
) -> CoaReport | None:
    stmt = (
        select(CoaReport)
        .where(CoaReport.id == report_id, CoaReport.is_deleted.is_(False))
        .execution_options(populate_existing=True)
    )
    if for_update:
        stmt = stmt.with_for_update()
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def find_report_by_batch(
    db: AsyncSession,
    product_id: uuid.UUID,
    standard_id: uuid.UUID,
    batch_no: str,
    *,
    exclude_id: uuid.UUID | None = None,
) -> CoaReport | None:
    conditions: list[ColumnElement[bool]] = [
        CoaReport.product_id == product_id,
        CoaReport.standard_id == standard_id,
        CoaReport.batch_no == batch_no,
        CoaReport.is_deleted.is_(False),
    ]
    if exclude_id is not None:
        conditions.append(CoaReport.id != exclude_id)
    result = await db.execute(select(CoaReport).where(*conditions))
    return result.scalar_one_or_none()


async def count_reports_by_product(db: AsyncSession, product_id: uuid.UUID) -> int:
    result = await db.execute(
        select(func.count())
        .select_from(CoaReport)
        .where(CoaReport.product_id == product_id, CoaReport.is_deleted.is_(False))
    )
    return int(result.scalar_one())


async def list_reports_by_batch(
    db: AsyncSession, batch_no: str, *, for_update: bool = False
) -> list[CoaReport]:
    """批号精确命中（大小写不敏感）：同批号在多个模板下各一份报告。"""
    stmt = (
        select(CoaReport)
        .where(
            func.lower(CoaReport.batch_no) == batch_no.lower(),
            CoaReport.is_deleted.is_(False),
        )
        .order_by(CoaReport.created_at.desc())
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(stmt)
    return list(result.scalars())


async def list_reports_by_serial(db: AsyncSession, serial_no: str) -> list[CoaReport]:
    """流水号精确命中（大小写不敏感）。

    记录上现存的号，加上出过的旧号——重开换号后旧号只留在留档快照里，但它同样代表这份 COA。
    旧号按留档的 serial_no（新留档）或 fields 里 batch:serial_no 的 raw（旧留档）小写比较。
    shortcut: 旧号扫 JSONB 留档，留档上万条时再建表达式索引。
    """
    fields = (
        func.jsonb_array_elements(CoaRenderRecord.values_snapshot["fields"])
        .table_valued("value")
        .alias("serial_field")
    )
    field_value = cast(fields.c.value, JSONB)
    printed_before = select(CoaRenderRecord.report_id).where(
        or_(
            func.lower(CoaRenderRecord.values_snapshot["serial_no"].astext)
            == serial_no.lower(),
            select(1)
            .select_from(fields)
            .where(
                field_value["field"].astext == "batch:serial_no",
                func.lower(field_value["raw"].astext) == serial_no.lower(),
            )
            .exists(),
        )
    )
    result = await db.execute(
        select(CoaReport)
        .where(
            CoaReport.is_deleted.is_(False),
            or_(
                func.lower(CoaReport.serial_no) == serial_no.lower(),
                CoaReport.id.in_(printed_before),
            ),
        )
        .order_by(CoaReport.created_at.desc())
    )
    return list(result.scalars())


async def list_reports_like(
    db: AsyncSession, keyword: str, *, limit: int
) -> list[CoaReport]:
    """批号或流水号包含关键词（相似匹配，最近登记在前）。

    关键词里的 ``%`` / ``_`` 按字面匹配（autoescape），不让它变成通配符；
    调用方多取一条判断是否被截断。
    """
    result = await db.execute(
        select(CoaReport)
        .where(
            or_(
                CoaReport.batch_no.icontains(keyword, autoescape=True),
                CoaReport.serial_no.icontains(keyword, autoescape=True),
            ),
            CoaReport.is_deleted.is_(False),
        )
        .order_by(CoaReport.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars())


# ───────────────────────── 结果值 ─────────────────────────


async def list_values_by_report(
    db: AsyncSession, report_id: uuid.UUID
) -> list[CoaReportValue]:
    result = await db.execute(
        select(CoaReportValue).where(CoaReportValue.report_id == report_id)
    )
    return list(result.scalars())


async def list_values_of_reports(
    db: AsyncSession, report_ids: list[uuid.UUID]
) -> list[CoaReportValue]:
    """矩阵透视：一批报告的全量值（值行无软删语义，硬删+重插）。"""
    if not report_ids:
        return []
    result = await db.execute(
        select(CoaReportValue).where(CoaReportValue.report_id.in_(report_ids))
    )
    return list(result.scalars())


async def count_values_by_report(
    db: AsyncSession, report_ids: list[uuid.UUID], item_ids: list[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """报告 id → 当前项目上已登记的结果数；项目被移除后遗留的值不计入。

    出具检索只用来算填写进度，计数交给数据库，不把值行整行拉回应用层。
    """
    if not report_ids or not item_ids:
        return {}
    result = await db.execute(
        select(CoaReportValue.report_id, func.count())
        .where(
            CoaReportValue.report_id.in_(report_ids),
            CoaReportValue.item_id.in_(item_ids),
        )
        .group_by(CoaReportValue.report_id)
    )
    return {report_id: int(count) for report_id, count in result}


async def replace_report_values(
    db: AsyncSession,
    report_id: uuid.UUID,
    rows: list[dict[str, Any]],
) -> None:
    """值全量替换：硬删后批量插入（APR 同款）；变更留痕由 service 写操作日志。"""
    await db.execute(
        delete(CoaReportValue).where(CoaReportValue.report_id == report_id)
    )
    if rows:
        for row in rows:
            db.add(CoaReportValue(report_id=report_id, **row))
        await db.flush()


async def delete_report_values(db: AsyncSession, report_id: uuid.UUID) -> None:
    await db.execute(
        delete(CoaReportValue).where(CoaReportValue.report_id == report_id)
    )


# ───────────────────────── 复制来源关系 ─────────────────────────


async def replace_copy_links(
    db: AsyncSession, target_report_id: uuid.UUID, rows: list[dict[str, Any]]
) -> None:
    """写入一批目标格的来源关系：同目标格的旧行先删（一格只留最新一条来源）。"""
    if not rows:
        return
    keys = [(row["kind"], row["target_key"]) for row in rows]
    await db.execute(
        delete(CoaCopyLink).where(
            CoaCopyLink.target_report_id == target_report_id,
            tuple_(CoaCopyLink.kind, CoaCopyLink.target_key).in_(keys),
        )
    )
    for row in rows:
        db.add(CoaCopyLink(target_report_id=target_report_id, **row))
    await db.flush()


# ───────────────────────── 生成留档 ─────────────────────────
# 留档只增不改不删，一律不做软删过滤；报告作废后留档照样要查得到。


async def add_render_record(db: AsyncSession, record: CoaRenderRecord) -> CoaRenderRecord:
    db.add(record)
    await db.flush()
    return record


async def get_render_record(
    db: AsyncSession, record_id: uuid.UUID
) -> CoaRenderRecord | None:
    result = await db.execute(
        select(CoaRenderRecord).where(CoaRenderRecord.id == record_id)
    )
    return result.scalar_one_or_none()


async def list_render_records(
    db: AsyncSession,
    *,
    product_id: uuid.UUID | None = None,
    report_id: uuid.UUID | None = None,
    report_ids: list[uuid.UUID] | None = None,
    batch_no: str | None = None,
    since: datetime | None = None,
    ids: list[uuid.UUID] | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> tuple[list[CoaRenderRecord], int]:
    """生成留档列表（新的在前）；batch_no 是模糊包含，since 是生成时间下限。"""
    conditions: list[ColumnElement[bool]] = []
    if product_id is not None:
        conditions.append(CoaRenderRecord.product_id == product_id)
    if report_id is not None:
        conditions.append(CoaRenderRecord.report_id == report_id)
    if report_ids is not None:
        if not report_ids:
            return [], 0
        conditions.append(CoaRenderRecord.report_id.in_(report_ids))
    if since is not None:
        conditions.append(CoaRenderRecord.created_at >= since)
    keyword = (batch_no or "").strip()
    if keyword:
        conditions.append(
            CoaRenderRecord.batch_no.icontains(keyword, autoescape=True)
        )
    if ids is not None:
        if not ids:
            return [], 0
        conditions.append(CoaRenderRecord.id.in_(ids))
    base = select(CoaRenderRecord).where(*conditions)
    total = int(
        (
            await db.execute(select(func.count()).select_from(base.subquery()))
        ).scalar_one()
    )
    query = base.order_by(CoaRenderRecord.created_at.desc(), CoaRenderRecord.id).offset(
        offset
    )
    if limit is not None:
        query = query.limit(limit)
    return list((await db.execute(query)).scalars()), total


async def list_render_ids_in_text(db: AsyncSession, text: str) -> list[uuid.UUID]:
    """批号出现在这段文字里的留档 id；匹配交给数据库，不把全部留档批号拉到应用层。

    text 已按 ``render_archive._norm`` 规整（空白已去掉）；批号登记时去首尾，
    内部不含空白。留档只增不删，这个查询随表增长——全表扫在库里，只回传命中的 id。
    """
    if not text:
        return []
    needle = func.replace(CoaRenderRecord.batch_no, " ", "")
    result = await db.execute(
        select(CoaRenderRecord.id).where(needle != "", func.strpos(text, needle) > 0)
    )
    return list(result.scalars())


async def list_render_records_by_sha256(
    db: AsyncSession, digest: str
) -> list[CoaRenderRecord]:
    result = await db.execute(
        select(CoaRenderRecord)
        .where(CoaRenderRecord.file_sha256 == digest)
        .order_by(CoaRenderRecord.created_at.desc())
    )
    return list(result.scalars())


async def list_report_states(
    db: AsyncSession, report_ids: list[uuid.UUID]
) -> dict[uuid.UUID, bool]:
    """报告 id → 是否已作废（不过滤软删行）。"""
    if not report_ids:
        return {}
    result = await db.execute(
        select(CoaReport.id, CoaReport.is_deleted).where(
            CoaReport.id.in_(report_ids)
        )
    )
    return {row[0]: bool(row[1]) for row in result.all()}
