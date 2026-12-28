"""COA 出具登记：报告 CRUD、docx 导入匹配预览、产品维度矩阵透视。

守卫口径：
- 无报告编号（业务键=产品+模板+批号）：(产品, 标准, 批号) 唯一——同批同
  标准只登记一份，补发=软删重登；docx 里印的编号仅作导入解析匹配锚点。
- 值的 item 必须归属报告标准；导入不改标准配置：未命中项目不落库，
  扩项目走「客户标准配置」维护。
- batch_data 键必须命中标准生效字段集自定义键；固定列别名键镜像写报告
  固定列，其余进 JSONB；读取按字段集合成 batch_info 视图。
- 矩阵：列=产品各标准项目（两级列头），行=报告，格=值映射。
"""

from __future__ import annotations

import re
import uuid
from collections import Counter
from collections.abc import Collection
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.modules.qa.models import (
    CoaReport,
    CoaReportValue,
    CoaSourceType,
    CoaStandardItem,
)
from app.modules.qa.repository import coa as repo
from app.modules.qa.schemas.coa import CoaReportCreate, CoaReportUpdate, CoaValueIn
from app.modules.qa.service.coa import template_bind
from app.modules.qa.service.coa.ai_parse import (
    COA_AI_PROMPT_VERSION_VALUES,
    parse_docx_ai,
)
from app.modules.qa.service.coa.common import (
    _actor_id,
    _normalize_field_token,
    builtin_key_of,
    compose_batch_info,
    get_product_or_404,
    get_report_or_404,
    get_standard_or_404,
    item_dict,
    product_dict,
    report_column_key_of,
    report_dict,
    resolve_standard_fields,
    standard_dict,
    value_dict,
)
from app.modules.qa.service.coa.docx_parse import item_code, parse_date_text
from app.modules.qa.service.coa.render_archive import all_serials, serials_of_renders
from app.modules.qa.service.coa.report_log import (
    COA_LOG_ACTION_CREATED,
    COA_LOG_ACTION_UPDATED,
    COA_LOG_ACTION_VOIDED,
    Cell,
    diff_cells,
    item_log_labels,
    record_report_log,
    report_cells,
)


def _parse_to_raw(parse: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "source": "ai",
        "prompt_version": COA_AI_PROMPT_VERSION_VALUES,
        "batch_info": parse.batch_info,
        "serial_no": parse.serial_no,
        "report_no": parse.report_no,
        "items": [
            {
                "name": it.name,
                "name_en": it.name_en,
                "unit": it.unit,
                "spec_text": it.spec_text,
                "spec_text_en": it.spec_en,
                "result": it.result,
                "result_en": it.result_en,
            }
            for it in parse.items
        ],
    }
    if parse.batch_fields:
        raw["batch_info_fields"] = [
            {"label_cn": f.label_cn, "label_en": f.label_en, "value": f.value}
            for f in parse.batch_fields
        ]
    return raw


def _legacy_standard_code(report_no: str | None) -> str | None:
    """旧建议口径的模板码：编号倒数第二个纯数字段（COA-HAF-3205-006 → 3205）。

    改造前导入的标准按此码落库；自动匹配先按新口径（整段），查不到再用它
    兜底，避免存量标准全部退化成手动选择。
    """
    if not report_no:
        return None
    digits = [s for s in re.split(r"[-_/]", report_no) if s.isdigit()]
    if len(digits) >= 2:
        return digits[-2]
    return digits[-1] if digits else None


def _dynamic_batch_fields(
    parsed_fields: list[Any], fields: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """值版提取的批次字段标签 → 生效字段集键（内置 3 键跳过）。

    标签/英文标签/键归一后与生效自定义字段比对；命中且值非空才返回。
    固定列别名键也返回——create_report 的 _split_batch_data 会镜像写列。
    """
    by_token: dict[str, dict[str, Any]] = {}
    for f in fields:
        if f.get("builtin"):
            continue
        for token in (
            _normalize_field_token(f["key"]),
            _normalize_field_token(f["label_cn"]),
            _normalize_field_token(f["label_en"]) if f["label_en"] else "",
        ):
            if token:
                by_token.setdefault(token, f)
    matched: list[dict[str, str]] = []
    seen: set[str] = set()
    for pf in parsed_fields:
        value = (pf.value or "").strip()
        if not value:
            continue
        for candidate in (pf.key, pf.label_cn, pf.label_en):
            token = _normalize_field_token(candidate) if candidate else ""
            field = by_token.get(token) if token else None
            if field is None:
                continue
            if field["key"] not in seen:
                seen.add(field["key"])
                matched.append(
                    {"key": field["key"], "label_cn": field["label_cn"], "value": value}
                )
            break
    return matched


def _report_draft(parse: Any) -> dict[str, Any]:
    """解析结果 → 报告头草稿（日期已解析为 ISO）。"""
    return {
        "serial_no": parse.serial_no,
        "batch_no": parse.batch_info.get("batch_no"),
        "mfg_date": parse.mfg_date.isoformat() if parse.mfg_date else None,
        "exp_date": parse.exp_date.isoformat() if parse.exp_date else None,
        "packaging": parse.batch_info.get("packaging"),
        "batch_size": parse.batch_info.get("batch_size"),
        "storage": parse.batch_info.get("storage"),
    }


# ─────────────────────── 导入匹配预览 ───────────────────────


async def import_report_preview(
    db: AsyncSession,
    data: bytes,
    *,
    standard_id: uuid.UUID | None = None,
    filename: str = "coa.docx",
) -> dict[str, Any]:
    """docx → 标准匹配 + 项目对齐 + 值预填（不落库）。

    docx 里印的报告编号只用于推导产品短码/模板码做自动匹配（识别不到就
    返回候选清单让用户手选），不作为报告字段落库。
    """
    parse = await parse_docx_ai(data, filename)

    # 产品与标准解析：显式指定 → 直接用；否则按 产品短码+模板码 自动匹配
    product = None
    if parse.suggested_product_code:
        product = await repo.find_product_by_code(db, parse.suggested_product_code)
    standard = None
    if standard_id is not None:
        standard = await get_standard_or_404(db, standard_id)
        if not standard.is_active:
            raise AppException(
                status_code=409, message="该客户标准已停用，不能再登记新的出具记录"
            )
        product = await repo.get_product(db, standard.product_id)
    elif product is not None and parse.suggested_standard_code:
        # 停用的旧版本不能再接新登记：自动匹配跳过它，只认启用中的标准
        tried = [parse.suggested_standard_code]
        # 存量标准按旧口径建码（3205），新建议是整段（HAF-3205-006）→ 再试一次
        legacy_code = _legacy_standard_code(parse.report_no)
        if legacy_code and legacy_code != parse.suggested_standard_code:
            tried.append(legacy_code)
        for code in tried:
            candidate = await repo.find_standard_by_code(db, product.id, code)
            if candidate is not None and candidate.is_active:
                standard = candidate
                break

    candidates: list[dict[str, Any]] = []
    if standard is None:
        scope = product.id if product is not None else None
        candidates = [
            standard_dict(r)
            for r in await repo.list_standards(
                db, product_id=scope, active_only=True
            )
        ]

    result: dict[str, Any] = {
        "product": product_dict(product) if product else None,
        "product_draft": {
            "code": parse.suggested_product_code,
            "name": parse.product_cn,
            "name_en": parse.product_en,
        },
        "standard": standard_dict(standard) if standard else None,
        "standard_candidates": candidates,
        "report_draft": _report_draft(parse),
        "matched_items": [],
        "unmatched_items": [],  # docx 有、标准无 → 只展示不录入（扩项目走标准配置）
        "missing_items": [],  # 标准有、docx 无（提示留空/补录）
        # 模板动态批次字段值（key=生效字段集键，label 供预览展示）→ 确认时传 batch_data
        "batch_dynamic": [],
        "raw_extract": _parse_to_raw(parse),
    }

    if standard is not None and parse.batch_fields:
        fields, _custom = await resolve_standard_fields(db, standard.id)
        result["batch_dynamic"] = _dynamic_batch_fields(parse.batch_fields, fields)

    if standard is not None:
        items = await repo.list_items(db, standard.id)
        by_code = {i.code: i for i in items}
        # 中文名-only 兜底索引：同中文名多项目（不同英文名）不消歧，保持未命中
        by_cn: dict[str, list[Any]] = {}
        for i in items:
            by_cn.setdefault(item_code(i.name_cn), []).append(i)
        matched_ids: set[uuid.UUID] = set()
        for it in parse.items:
            hit = by_code.get(it.code)
            if hit is None:
                # 英文名转写错误/有无/措辞差异会让中英拼接键失配（flash 抄长
                # 技术词会掉字符，实测 Monodechlorovancomycin→…vanomycin）；
                # 中文名-only 键兜底：唯一候选即认领，多义不猜走人工
                cn_hits = by_cn.get(item_code(it.name_cn)) or []
                if len(cn_hits) == 1:
                    hit = cn_hits[0]
            if hit is None:
                result["unmatched_items"].append(
                    {
                        "name_cn": it.name,
                        "name_en": it.name_en,
                        "unit": it.unit,
                        "value_type": it.value_type,
                        "spec_text": it.spec_text,
                        "spec_min": it.spec_min,
                        "spec_max": it.spec_max,
                        "value_num": it.value_num,
                        "value_text": it.result,
                    }
                )
            else:
                matched_ids.add(hit.id)
                result["matched_items"].append(
                    {
                        "item_id": str(hit.id),
                        "name": hit.name_cn,
                        "spec_text": hit.spec_text,
                        "value_num": it.value_num,
                        "value_text": it.result,
                    }
                )
        # 缺失=标准有而 docx 没提（按命中项目 id 计，兜底命中的不算缺失）
        result["missing_items"] = [
            item_dict(i) for i in items if i.id not in matched_ids
        ]
    return result


# ─────────────────────── 报告 CRUD ───────────────────────


async def _validate_report_unique(
    db: AsyncSession,
    *,
    product_id: uuid.UUID,
    standard_id: uuid.UUID,
    batch_no: str,
    exclude_id: uuid.UUID | None = None,
) -> None:
    if await repo.find_report_by_batch(
        db, product_id, standard_id, batch_no, exclude_id=exclude_id
    ):
        raise AppException(
            status_code=409,
            message=f"批号 {batch_no} 在该标准下已登记（补发请先作废原记录）",
        )


async def _validate_values(
    db: AsyncSession,
    standard_id: uuid.UUID,
    values: list[CoaValueIn],
) -> list[dict[str, Any]]:
    """values 只允许引用既有项目；导入未命中项目不落库（不改标准配置）。"""
    if not values:
        return []
    items = await repo.list_items(db, standard_id)
    valid_ids = {i.id for i in items}
    rows: list[dict[str, Any]] = []
    seen: set[uuid.UUID] = set()
    for v in values:
        item_uuid = uuid.UUID(v.item_id)
        if item_uuid not in valid_ids:
            raise NotFoundException("结果值项目", v.item_id)
        if item_uuid in seen:
            raise AppException(status_code=400, message="结果值项目重复")
        seen.add(item_uuid)
        if v.value_num is None and not (v.value_text or "").strip():
            raise AppException(status_code=400, message="结果值不能为空（数值或文字）")
        rows.append(
            {
                "item_id": item_uuid,
                "value_num": v.value_num,
                "value_text": v.value_text,
                "remark": v.remark,
            }
        )
    return rows


# ─────────────────────── 批次字段解析 ───────────────────────


def _require_date(key: str, value: str) -> Any:
    """date 型批次字段值：确定性解析，解析不动 → 400。"""
    parsed = parse_date_text(value)
    if parsed is None:
        raise AppException(
            status_code=400, message=f"批次字段 {key} 的值「{value}」不是有效日期"
        )
    return parsed


def _split_batch_data(
    fields: list[dict[str, Any]],
    batch_data: dict[str, str],
) -> tuple[dict[str, Any], dict[str, str]]:
    """批次字段值 → (固定列镜像更新, batch_data JSONB 值)。

    键必须命中生效字段集自定义键；内置键 400（走报告头字段）；date 型
    字段值经确定性日期解析（固定日期列存 date，非列 date 字段存 ISO 文本）。
    """
    field_by_key = {f["key"]: f for f in fields if not f.get("builtin")}
    col_updates: dict[str, Any] = {}
    jsonb: dict[str, str] = {}
    for key, value in batch_data.items():
        builtin_key = builtin_key_of(key)
        if builtin_key is not None:
            raise AppException(
                status_code=400,
                message=f"批次字段 {key} 是内置字段（{builtin_key}），请走报告头字段",
            )
        field = field_by_key.get(key)
        if field is None:
            raise AppException(
                status_code=400, message=f"批次字段 {key} 不在模板字段集中"
            )
        column = report_column_key_of(key)
        if column == "mfg_date":
            col_updates["mfg_date"] = _require_date(key, value)
        elif column == "exp_date":
            col_updates["exp_date"] = _require_date(key, value)
        elif field["field_type"] == "date":
            jsonb[key] = _require_date(key, value).isoformat()
        elif column is not None:
            col_updates[column] = value
        else:
            jsonb[key] = value
    return col_updates, jsonb


def _zero_missing_column_targets(
    col_updates: dict[str, Any],
    fields: list[dict[str, Any]],
    provided_keys: set[str],
) -> None:
    """全量替换语义：生效集中未被载荷覆盖的固定列别名目标置 None（清零）。"""
    for f in fields:
        if f.get("builtin") or f["key"] in provided_keys:
            continue
        column = report_column_key_of(f["key"])
        if column is not None and column not in col_updates:
            col_updates[column] = None


async def _snapshot_cells(
    db: AsyncSession,
    report: CoaReport,
    *,
    product_name: str | None,
    values: list[dict[str, Any]] | None = None,
) -> dict[str, Cell]:
    """报告当前内容的逐格快照；values 缺省取库里现值。

    改动前要先取一次——值是硬删重插，改完就查不到旧值了。
    """
    fields, _custom = await resolve_standard_fields(db, report.standard_id)
    item_labels = item_log_labels(await repo.list_items(db, report.standard_id))
    return report_cells(
        report,
        batch_info=compose_batch_info(report, fields, product_name=product_name),
        fields=fields,
        values=values
        if values is not None
        else await repo.list_values_by_report(db, report.id),
        item_labels=item_labels,
    )


async def _log_names(db: AsyncSession, report: CoaReport) -> tuple[str | None, str | None]:
    """操作日志定位用的产品名与模板编号。"""
    product = await repo.get_product(db, report.product_id)
    standard = await repo.get_standard(db, report.standard_id)
    return (
        product.name if product else None,
        standard.code if standard else None,
    )


async def get_report_detail(db: AsyncSession, report_id: uuid.UUID) -> dict[str, Any]:
    row = await get_report_or_404(db, report_id)
    values = await repo.list_values_by_report(db, row.id)
    fields, _custom = await resolve_standard_fields(db, row.standard_id)
    product = await repo.get_product(db, row.product_id)
    return report_dict(
        row,
        values=[value_dict(v) for v in values],
        batch_info=compose_batch_info(
            row, fields, product_name=product.name if product else None
        ),
    )


async def list_reports(db: AsyncSession, product_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = await repo.list_reports(db, product_id)
    return [report_dict(r) for r in rows]


async def create_report(
    db: AsyncSession, payload: CoaReportCreate, user: Any
) -> dict[str, Any]:
    product = await get_product_or_404(db, uuid.UUID(payload.product_id))
    standard = await get_standard_or_404(db, uuid.UUID(payload.standard_id))
    if standard.product_id != product.id:
        raise AppException(status_code=400, message="标准不属于该产品")
    # 停用的标准只许改已有的登记（编辑、出具、重开都走 update），不许再进新记录
    if not standard.is_active:
        raise AppException(
            status_code=409, message="该客户标准已停用，不能再登记新的出具记录"
        )
    # 流水号只有手工登记可以不填：导入的是已完成的 COA，纸面上必然印着流水号
    if payload.raw_extract and not (payload.serial_no or "").strip():
        raise AppException(
            status_code=400, message="导入登记必须填写流水号（已完成的 COA 上必然有流水号）"
        )
    await _validate_report_unique(
        db,
        product_id=product.id,
        standard_id=standard.id,
        batch_no=payload.batch_no.strip(),
    )
    # 批次字段先解析（键/日期校验失败即 400，不进事务）
    col_updates: dict[str, Any] = {}
    jsonb: dict[str, str] = {}
    if payload.batch_data:
        fields, _custom = await resolve_standard_fields(db, standard.id)
        col_updates, jsonb = _split_batch_data(fields, payload.batch_data)
    try:
        async with db.begin_nested():
            rows = await _validate_values(db, standard.id, payload.values)
            report = CoaReport(
                product_id=product.id,
                standard_id=standard.id,
                serial_no=payload.serial_no,
                batch_no=payload.batch_no.strip(),
                mfg_date=payload.mfg_date,
                exp_date=payload.exp_date,
                packaging=payload.packaging,
                batch_size=payload.batch_size,
                storage=payload.storage,
                source=CoaSourceType.IMPORT.value
                if payload.raw_extract
                else CoaSourceType.MANUAL.value,
                raw_extract=payload.raw_extract,
                batch_data=jsonb or None,
                remark=payload.remark,
                created_by=_actor_id(user),
                updated_by=_actor_id(user),
            )
            for key, value in col_updates.items():
                setattr(report, key, value)
            db.add(report)
            await db.flush()
            await repo.replace_report_values(db, report.id, rows)
    except IntegrityError as exc:
        raise AppException(status_code=409, message="批号冲突，请刷新后重试") from exc
    # 登记那一刻录了什么：全部初值进操作日志（之后改值才有得比）
    await record_report_log(
        db,
        action=COA_LOG_ACTION_CREATED,
        report=report,
        user=user,
        product_name=product.name,
        standard_code=standard.code,
        new_cells=await _snapshot_cells(db, report, product_name=product.name, values=rows),
        source=report.source,
    )
    return await get_report_detail(db, report.id)


def untouched_values(
    old_values: list[CoaReportValue],
    *,
    valid_item_ids: Collection[uuid.UUID],
    replaced: Collection[uuid.UUID],
) -> list[CoaValueIn]:
    """update 的 values 是全量替换语义：只改一部分格时，没碰的格要在这里原样带回。

    模板里已移除的项目带不回去（校验只认现有项目），与手工编辑同口径。
    """
    return [
        CoaValueIn(
            item_id=str(value.item_id),
            value_num=value.value_num,
            value_text=value.value_text,
            remark=value.remark,
        )
        for value in old_values
        if value.item_id in valid_item_ids and value.item_id not in replaced
    ]


async def update_report(
    db: AsyncSession,
    report_id: uuid.UUID,
    payload: CoaReportUpdate,
    user: Any,
) -> dict[str, Any]:
    report = await get_report_or_404(db, report_id, for_update=True)
    product_name, standard_code = await _log_names(db, report)
    old_cells = await _snapshot_cells(db, report, product_name=product_name)
    updates = payload.model_dump(exclude_unset=True)
    # model_dump 会把 values 子模型降级为 dict，而校验按 CoaValueIn 属性访问 → 取原模型
    new_values = payload.values
    updates.pop("values", None)
    new_batch_data = updates.pop("batch_data", None)
    head_fields = {
        "serial_no",
        "batch_no",
        "mfg_date",
        "exp_date",
        "packaging",
        "batch_size",
        "storage",
        "remark",
    }
    touched = {k: v for k, v in updates.items() if k in head_fields}
    for key, value in touched.items():
        if key == "batch_no":
            value = (value or "").strip()
        setattr(report, key, value)
    if "batch_no" in touched:
        await _validate_report_unique(
            db,
            product_id=report.product_id,
            standard_id=report.standard_id,
            batch_no=report.batch_no,
            exclude_id=report.id,
        )
    if new_batch_data is not None:
        fields, _custom = await resolve_standard_fields(db, report.standard_id)
        col_updates, jsonb = _split_batch_data(fields, new_batch_data)
        _zero_missing_column_targets(col_updates, fields, set(new_batch_data))
        for key, value in col_updates.items():
            setattr(report, key, value)
        report.batch_data = jsonb or None
    report.updated_by = _actor_id(user)
    rows: list[dict[str, Any]] = []
    try:
        async with db.begin_nested():
            await db.flush()
            if new_values is not None:
                rows = await _validate_values(db, report.standard_id, new_values)
                await repo.replace_report_values(db, report.id, rows)
    except IntegrityError as exc:
        raise AppException(status_code=409, message="批号冲突，请刷新后重试") from exc
    # 逐格 diff 进操作日志；内容没变（只点了保存）不记
    new_cells = await _snapshot_cells(
        db, report, product_name=product_name, values=rows if new_values is not None else None
    )
    old_diff, new_diff = diff_cells(old_cells, new_cells)
    if old_diff or new_diff:
        await record_report_log(
            db,
            action=COA_LOG_ACTION_UPDATED,
            report=report,
            user=user,
            product_name=product_name,
            standard_code=standard_code,
            old_cells=old_diff,
            new_cells=new_diff,
            changed=len(new_diff),
        )
    return await get_report_detail(db, report_id)


async def delete_report(db: AsyncSession, report_id: uuid.UUID, user: Any) -> None:
    """作废 = 报告软删 + 值硬删；生成留档不动（系统出过的文件要一直查得到）。"""
    report = await get_report_or_404(db, report_id, for_update=True)
    value_count = len(await repo.list_values_by_report(db, report.id))
    product_name, standard_code = await _log_names(db, report)
    async with db.begin_nested():
        await repo.delete_report_values(db, report.id)
        report.is_deleted = True
        report.updated_by = _actor_id(user)
        await db.flush()
    await record_report_log(
        db,
        action=COA_LOG_ACTION_VOIDED,
        report=report,
        user=user,
        product_name=product_name,
        standard_code=standard_code,
        old_cells={"值数量": value_count},
    )


# ─────────────────────── 矩阵透视 ───────────────────────


async def matrix(
    db: AsyncSession,
    product_id: uuid.UUID,
    *,
    standard_ids: list[uuid.UUID] | None = None,
) -> dict[str, Any]:
    """产品维度矩阵：列=各标准 active 项目按名称归并（跨标准同 code 同列），
    行=报告，格=值。"""
    product = await get_product_or_404(db, product_id)
    # 点名查某几个标准时停用的也要给：旧版本停用后，它名下已登记的记录还得看得到、改得了
    standards = [
        s
        for s in await repo.list_standards(
            db, product_id=product_id, active_only=standard_ids is None
        )
        if standard_ids is None or s.id in standard_ids
    ]
    std_ids = [s.id for s in standards]
    items = await repo.list_items_of_standards(db, std_ids)
    items_by_std: dict[uuid.UUID, list[CoaStandardItem]] = {}
    for it in items:
        items_by_std.setdefault(it.standard_id, []).append(it)

    # 合并列：跨标准同名（同 code）项目共用一列，首次出现定列位；
    # item_ids 供前端按报告值回填（一份报告只属一个标准，至多命中一个 id）
    columns: list[dict[str, Any]] = []
    col_by_code: dict[str, dict[str, Any]] = {}
    for s in standards:
        for it in items_by_std.get(s.id, []):
            col = col_by_code.get(it.code)
            if col is None:
                col = {
                    "code": it.code,
                    "name_cn": it.name_cn,
                    "item_ids": [str(it.id)],
                    "spec_texts": [it.spec_text] if it.spec_text else [],
                    "method_codes": list(it.method_codes or []),
                }
                col_by_code[it.code] = col
                columns.append(col)
            else:
                col["item_ids"].append(str(it.id))
                if it.spec_text and it.spec_text not in col["spec_texts"]:
                    col["spec_texts"].append(it.spec_text)
                for code in it.method_codes or []:
                    if code not in col["method_codes"]:
                        col["method_codes"].append(code)

    reports = await repo.list_reports(db, product_id)
    if standard_ids is not None:
        reports = [r for r in reports if r.standard_id in set(std_ids)]
    # 出具次数（出具页据此给「重开」入口）：留档只增不删，一条留档就是一次出具
    # shortcut: 拉整个品种的留档来数，留档上千条时改成 GROUP BY 计数
    render_rows, _total = await repo.list_render_records(db, product_id=product_id)
    issued_count = Counter(row.report_id for row in render_rows)
    # 出过的流水号：重开换号后旧号只在留档里，但它们同样代表这份 COA，行上要一起给
    issued_serials = serials_of_renders(render_rows)
    values = await repo.list_values_of_reports(db, [r.id for r in reports])
    value_map: dict[uuid.UUID, dict[str, dict[str, Any]]] = {}
    for v in values:
        value_map.setdefault(v.report_id, {})[str(v.item_id)] = {
            "num": v.value_num,
            "text": v.value_text,
        }

    # 各标准生效批次字段集（出具页动态渲染列/弹窗表单用）与行级合成视图
    fields_by_std: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for s in standards:
        fields_by_std[s.id], _custom = await resolve_standard_fields(db, s.id)

    std_by_id = {s.id: s for s in standards}
    # 标注确认后字段配置变了的标准：模板状态显示「需重新核对」，出具页据此禁用生成
    drifts = await template_bind.drift_by_standard(db, standards)
    rows = [
        report_dict(
            r,
            value_map=value_map.get(r.id, {}),
            batch_info=compose_batch_info(
                r, fields_by_std.get(r.standard_id, []), product_name=product.name
            ),
        )
        | {
            "standard_code": std_by_id[r.standard_id].code
            if r.standard_id in std_by_id
            else None,
            "issued_count": issued_count[r.id],
            "serial_nos": all_serials(r.serial_no, issued_serials.get(r.id, [])),
        }
        for r in reports
    ]
    return {
        "product": product_dict(product),
        "columns": columns,
        "standards": [
            standard_dict(
                s,
                item_count=len(items_by_std.get(s.id, [])),
                items=[item_dict(i) for i in items_by_std.get(s.id, [])],
                template_drift=drifts.get(s.id),
            )
            | {"batch_fields": fields_by_std.get(s.id, [])}
            for s in standards
        ],
        "rows": rows,
    }
