"""COA 复制到其它模板 / 更新版本迁入：都是把一条登记的若干格登记到同产品另一
模板的同批号记录。

复制口径：
- 目标模板下没有这个批号 → 新建：流水号选填；没被复制覆盖、配了默认值的检测
  项目自动填默认值（与手工登记同口径）。
- 已有 → 只覆盖载荷里的格，其余结果（含备注）、批次字段、流水号原样保留。
- 写入的值由调用方给（原样复制的，或就地改过的），这里只认格的归属；每格的
  来源记进 coa_copy_links（同一目标格只留最新一条）。
- 操作日志就是普通的新建 / 编辑记录，没有专门的复制动作。

迁入（更新版本）口径：旧版本里没出过报的登记逐条走复制这条路，再把旧记录
作废；出过报的留在旧版本。字段对应由调用方给，对不上的格不迁。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.qa.models import CoaCopyKind, CoaReport
from app.modules.qa.repository import coa as repo
from app.modules.qa.schemas.coa import (
    CoaCopyCellIn,
    CoaCopyReportIn,
    CoaMigrateReportsIn,
    CoaReportCreate,
    CoaReportUpdate,
    CoaValueIn,
)
from app.modules.qa.service.coa.common import (
    _actor_id,
    compose_batch_info,
    get_report_or_404,
    get_standard_or_404,
    resolve_standard_fields,
)
from app.modules.qa.service.coa.issuance import (
    create_report,
    delete_report,
    untouched_values,
    update_report,
)
from app.platform.identity.models import User


def _cell_uuid(raw: str, label: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise AppException(
            status_code=400, message=f"{label} {raw} 不是有效的项目"
        ) from exc


async def copy_report(
    db: AsyncSession,
    source_report_id: uuid.UUID,
    payload: CoaCopyReportIn,
    user: User | None,
) -> dict[str, Any]:
    source = await get_report_or_404(db, source_report_id)
    target_standard = await get_standard_or_404(db, uuid.UUID(payload.standard_id))
    if target_standard.product_id != source.product_id:
        raise AppException(status_code=400, message="只能复制到同一产品下的其它模板")
    if target_standard.id == source.standard_id:
        raise AppException(status_code=400, message="来源和目标是同一个模板")

    source_fields, _ = await resolve_standard_fields(db, source.standard_id)
    target_fields, _ = await resolve_standard_fields(db, target_standard.id)
    # 品名/批号/流水号是内置字段，不能当格复制（批号沿用来源、流水号各记各的）
    builtin_keys = {f["key"] for f in source_fields if f.get("builtin")}
    source_keys = {f["key"] for f in source_fields if not f.get("builtin")}
    target_keys = {f["key"] for f in target_fields if not f.get("builtin")}
    source_item_ids = {i.id for i in await repo.list_items(db, source.standard_id)}
    target_items = await repo.list_items(db, target_standard.id)
    target_item_ids = {i.id for i in target_items}

    values: dict[uuid.UUID, CoaValueIn] = {}
    batch_data: dict[str, str] = {}
    links: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for cell in payload.cells:
        slot = (cell.kind, cell.target)
        if slot in seen:
            raise AppException(status_code=400, message="复制的内容里目标格重复")
        seen.add(slot)
        if cell.kind == CoaCopyKind.ITEM.value:
            source_id = _cell_uuid(cell.source, "来源项目")
            target_id = _cell_uuid(cell.target, "目标项目")
            if source_id not in source_item_ids:
                raise AppException(status_code=400, message="来源项目不在来源模板中")
            if target_id not in target_item_ids:
                raise AppException(status_code=400, message="目标项目不在目标模板中")
            if cell.value_num is None and not (cell.value_text or "").strip():
                raise AppException(status_code=400, message="结果值不能为空（数值或文字）")
            values[target_id] = CoaValueIn(
                item_id=str(target_id),
                value_num=cell.value_num,
                value_text=cell.value_text,
                remark=cell.remark,
            )
            links.append(
                {"kind": cell.kind, "source_key": str(source_id), "target_key": str(target_id)}
            )
        else:
            for role, key, keys in (
                ("来源", cell.source, source_keys),
                ("目标", cell.target, target_keys),
            ):
                if key in builtin_keys:
                    raise AppException(
                        status_code=400,
                        message=f"{role}批次字段 {key} 是内置字段，不能当格复制",
                    )
                if key not in keys:
                    raise AppException(
                        status_code=400, message=f"{role}批次字段 {key} 不在模板字段集中"
                    )
            value = (cell.value or "").strip()
            if not value:
                raise AppException(
                    status_code=400, message=f"批次字段 {cell.target} 的值不能为空"
                )
            batch_data[cell.target] = value
            links.append(
                {"kind": cell.kind, "source_key": cell.source, "target_key": cell.target}
            )

    existing = await repo.find_report_by_batch(
        db, source.product_id, target_standard.id, source.batch_no
    )
    if existing is None:
        for item in target_items:
            if item.default_value and item.id not in values:
                values[item.id] = CoaValueIn(item_id=str(item.id), value_text=item.default_value)
        report = await create_report(
            db,
            CoaReportCreate(
                product_id=str(source.product_id),
                standard_id=str(target_standard.id),
                batch_no=source.batch_no,
                serial_no=payload.serial_no,
                batch_data=batch_data or None,
                values=list(values.values()),
            ),
            user,
        )
        created = True
    else:
        # 行锁在读取旧值前拿：与按方法录入等并发写串行化，别拿过期快照回填整份结果
        existing = await get_report_or_404(db, existing.id, for_update=True)
        # 没碰的格原样带回（update 的 values/batch_data 是全量替换语义）
        old_fields, _ = await resolve_standard_fields(db, existing.standard_id)
        old_batch = compose_batch_info(existing, old_fields)
        merged_batch = {k: v for k, v in old_batch.items() if k in target_keys} | batch_data
        old_values = await repo.list_values_by_report(db, existing.id)
        report = await update_report(
            db,
            existing.id,
            CoaReportUpdate(
                batch_data=merged_batch or None,
                values=untouched_values(
                    old_values, valid_item_ids=target_item_ids, replaced=set(values)
                )
                + list(values.values()),
            ),
            user,
        )
        created = False

    actor = _actor_id(user)
    await repo.replace_copy_links(
        db,
        uuid.UUID(report["id"]),
        [
            {**link, "source_report_id": source.id, "created_by": actor, "updated_by": actor}
            for link in links
        ],
    )
    return report | {"created": created}


async def migrate_predecessor_reports(
    db: AsyncSession,
    standard_id: uuid.UUID,
    payload: CoaMigrateReportsIn,
    user: User | None,
) -> dict[str, Any]:
    """「更新版本」：把被接替的旧版本里没出过报的登记移到新版本。

    未出报 = 一份生成留档都没有；出过报的留在旧版本（旧版已停用，仍可出具、重开）。
    字段怎么对应由调用方给（目标 → 来源）：没对应上的格不迁。每条记录走复制到
    其它模板的同一条路（新版本下已有这个批号就并进去），再把旧记录作废——数据上
    表现为 新版本一条登记 + 旧版本一条作废。整个请求一个事务，中途失败全部回滚。
    """
    new = await get_standard_or_404(db, standard_id)
    old = await repo.find_standard_superseded_by(db, new.id)
    if old is None:
        raise AppException(
            status_code=404, message="这个标准不是「更新版本」产生的，没有可迁入的旧版本"
        )
    reports = [
        r
        for r in await repo.list_reports(db, old.product_id)
        if r.standard_id == old.id
    ]
    # 先锁住旧版这些登记，再数留档/读值：并发的出具、编辑也拿同一行锁，
    # 不会在「未出报」判定之后才写留档或被旧快照覆盖
    locked: list[CoaReport] = []
    for report in sorted(reports, key=lambda r: str(r.id)):
        row = await repo.get_report(db, report.id, for_update=True)
        if row is not None:
            locked.append(row)
    reports = locked
    render_rows, _total = await repo.list_render_records(
        db, report_ids=[r.id for r in reports]
    )
    issued = {row.report_id for row in render_rows}
    old_fields, _custom = await resolve_standard_fields(db, old.id)
    # 映射给的是「目标 → 来源」，这里按来源格查落点，倒过来用
    if len(set(payload.item_sources.values())) != len(payload.item_sources):
        raise AppException(status_code=400, message="同一个旧项目不能配给多个新项目")
    if len(set(payload.batch_sources.values())) != len(payload.batch_sources):
        raise AppException(status_code=400, message="同一个旧批次字段不能配给多个新字段")
    item_targets = {
        _cell_uuid(source, "来源项目"): _cell_uuid(target, "目标项目")
        for target, source in payload.item_sources.items()
    }
    batch_targets = {
        source: target for target, source in payload.batch_sources.items()
    }

    moved: list[str] = []
    kept: list[str] = []
    for report in reports:
        if report.id in issued:
            kept.append(report.batch_no)
            continue
        cells: list[CoaCopyCellIn] = []
        for value in await repo.list_values_by_report(db, report.id):
            target = item_targets.get(value.item_id)
            if target is None:
                continue
            if value.value_num is None and not (value.value_text or "").strip():
                continue
            cells.append(
                CoaCopyCellIn(
                    kind=CoaCopyKind.ITEM.value,
                    source=str(value.item_id),
                    target=str(target),
                    value_num=value.value_num,
                    value_text=value.value_text,
                    remark=value.remark,
                )
            )
        for key, text in compose_batch_info(report, old_fields).items():
            target_key = batch_targets.get(key)
            if target_key and text:
                cells.append(
                    CoaCopyCellIn(
                        kind=CoaCopyKind.BATCH.value, source=key, target=target_key, value=text
                    )
                )
        existing = await repo.find_report_by_batch(
            db, report.product_id, new.id, report.batch_no
        )
        if cells:
            # 流水号跟着这份 COA 走（复制到其它模板是各记各的，迁入不是）
            await copy_report(
                db,
                report.id,
                CoaCopyReportIn(
                    standard_id=str(new.id), serial_no=report.serial_no, cells=cells
                ),
                user,
            )
        elif existing is None:
            # 只登记了批号、一格结果都还没录的：新版本下照建一条空记录
            await create_report(
                db,
                CoaReportCreate(
                    product_id=str(new.product_id),
                    standard_id=str(new.id),
                    batch_no=report.batch_no,
                    serial_no=report.serial_no,
                ),
                user,
            )
        await delete_report(db, report.id, user)
        moved.append(report.batch_no)
    return {"moved": moved, "kept": kept}
