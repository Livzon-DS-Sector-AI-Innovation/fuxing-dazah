"""PQR 趋势与年终汇总：数值序列 + OOS/OOT 判定、汇总矩阵；统计量一律
查询时计算不入库。"""

from __future__ import annotations

import statistics
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.modules.qa.models import AprItemCategory, AprNdPolicy, AprValueType
from app.modules.qa.repository import apr as repo
from app.modules.qa.service.apr.common import (
    _get_product_or_404,
    _get_section_or_404,
    _item_dict,
    _product_dict,
    _section_dict,
)
from app.modules.qa.service.apr.snapshot import (
    find_snapshot_series,
    load_config,
    snapshot_of,
)

# 趋势/汇总统计最少样本数：低于该值不给 ±3σ（单点无意义）。
MIN_STATS_SAMPLES = 2


def get_cpk_level(cpk: float) -> str:
    """CPK 分级（对齐年度回顾工具 qa_year_review：特优/优/良/一般/差）。"""
    if cpk >= 3:
        return "特优"
    if cpk >= 1.33:
        return "优"
    if cpk >= 1.0:
        return "良"
    if cpk >= 0.6:
        return "一般"
    return "差"


def compute_column_stats(
    values: list[float],
    *,
    spec_min: float | None = None,
    spec_max: float | None = None,
) -> dict[str, Any]:
    """单列完整统计（趋势/汇总/报告共用源；qa_year_review 同口径）。

    基础量 count/mean/max/min 恒有；样本 ≥2 补 σ 与 ±3σ/±4σ；CPK 家族
    需 σ>0 且至少一个标准限：单上限只算 CPKu、单下限只算 CPKl（CPK=该值），
    双限另有 T/U/ca/cp 与警告限（U±0.5·T/2）/行动限（U±0.8·T/2）。
    全同值（σ=0）CPK 无意义不输出。
    """
    if not values:
        return {"count": 0}
    mean = statistics.fmean(values)
    stats: dict[str, Any] = {
        "count": len(values),
        "mean": mean,
        "max": max(values),
        "min": min(values),
    }
    if len(values) < MIN_STATS_SAMPLES:
        return stats
    stdev = statistics.stdev(values)
    stats.update(
        {
            "stdev": stdev,
            "plus3s": mean + 3 * stdev,
            "minus3s": mean - 3 * stdev,
            "plus4s": mean + 4 * stdev,
            "minus4s": mean - 4 * stdev,
        }
    )
    if stdev <= 0 or (spec_min is None and spec_max is None):
        return stats
    if spec_max is not None:
        stats["cpku"] = abs(spec_max - mean) / (3 * stdev)
    if spec_min is not None:
        stats["cpkl"] = abs(mean - spec_min) / (3 * stdev)
    if "cpku" in stats and "cpkl" in stats:
        cpk = min(stats["cpku"], stats["cpkl"])
    else:
        cpk = stats["cpku"] if "cpku" in stats else stats["cpkl"]
    stats["cpk"] = cpk
    stats["cpk_level"] = get_cpk_level(cpk)
    if spec_min is not None and spec_max is not None:
        tolerance = spec_max - spec_min
        center = (spec_max + spec_min) / 2
        stats.update(
            {
                "tolerance": tolerance,
                "spec_center": center,
                "ca": (mean - center) / (tolerance / 2),
                "cp": tolerance / (6 * stdev),
                "warn_max": center + 0.5 * tolerance / 2,
                "warn_min": center - 0.5 * tolerance / 2,
                "action_max": center + 0.8 * tolerance / 2,
                "action_min": center - 0.8 * tolerance / 2,
            }
        )
    return stats


def classify_point(
    value: float,
    *,
    spec_min: float | None,
    spec_max: float | None,
    oot_min: float | None,
    oot_max: float | None,
) -> str:
    """OOS=超标准限；OOT=超预警线但在标准内；其余 normal。"""
    if (spec_min is not None and value < spec_min) or (
        spec_max is not None and value > spec_max
    ):
        return "oos"
    if (oot_min is not None and value < oot_min) or (
        oot_max is not None and value > oot_max
    ):
        return "oot"
    return "normal"


# 警戒/行动限的配置值与统计值同名，方便成对回退。
_CPP_LIMIT_PAIRS = (("warn_min", "warn_max"), ("action_min", "action_max"))


def resolve_trend_limits(
    item: dict[str, Any], stats: dict[str, Any]
) -> dict[str, float | None]:
    """趋势图该画哪些参考线（页面趋势与 Word 报告图共用的单一口径）。

    - 关键工艺参数的数值列：标准限 + 警戒限 + 行动限，不画 OOT 线
      （OOT 仍只用于逐点预警判定）。警戒、行动按「成对」回退：一对上下限
      都留空 → 用统计值（中心 ±50%/80% 半允差，仅双侧标准限可推算）；
      否则只用配置值，空着的一侧不画。成对而不是逐侧，是因为逐侧会把
      配置值和统计值混成一条反过来的区间（如警戒下限 27.5 画在警戒上限
      27.0 上面）。
    - 其余类别：标准限 + OOT 限，配置了就画，与既有口径一致。

    返回 8 个键齐全的字典（不画的键为 None），调用方不必再按类别分支。
    """
    limits: dict[str, float | None] = {
        "spec_min": None,
        "spec_max": None,
        "oot_min": None,
        "oot_max": None,
        "warn_min": None,
        "warn_max": None,
        "action_min": None,
        "action_max": None,
    }
    for key in ("spec_min", "spec_max"):
        limits[key] = item.get(key)
    if item.get("category") != AprItemCategory.CPP.value:
        for key in ("oot_min", "oot_max"):
            limits[key] = item.get(key)
        return limits
    for low_key, high_key in _CPP_LIMIT_PAIRS:
        low, high = item.get(low_key), item.get(high_key)
        if low is None and high is None:
            low, high = stats.get(low_key), stats.get(high_key)
        limits[low_key] = None if low is None else float(low)
        limits[high_key] = None if high is None else float(high)
    return limits


def build_trend_points(
    series: list[Any],
    *,
    nd_policy: str,
    spec_min: float | None,
    spec_max: float | None,
    oot_min: float | None,
    oot_max: float | None,
) -> tuple[list[dict[str, Any]], list[float], int]:
    """把 load_numeric_series 行集转成（趋势点, 值样本, ND 批数）。

    页面趋势接口与 Word 报告图共用本函数（单一数据管线，两边数据恒一致）：
    文字结果行（未检出等）exclude 口径不进点不进样本、zero 口径按 0 计入；
    OOS/OOT 判定 ND 一律不参与（按 0 判会在设预警下限的列误报）。
    """
    points: list[dict[str, Any]] = []
    values: list[float] = []
    nd_count = 0
    for batch_id, batch_no, seq, batch_year, row_seq, value, text in series:
        is_nd = value is None
        if is_nd:
            nd_count += 1
            if nd_policy == AprNdPolicy.EXCLUDE.value:
                continue
            value = 0.0
            status = "normal"
        else:
            status = classify_point(
                value,
                spec_min=spec_min,
                spec_max=spec_max,
                oot_min=oot_min,
                oot_max=oot_max,
            )
        values.append(value)
        points.append(
            {
                "batch_id": str(batch_id),
                "batch_no": batch_no,
                "seq": seq,
                "year": batch_year,
                "row_seq": row_seq,
                "value": value,
                "nd": is_nd,
                "text": text,
                "status": status,
            }
        )
    return points, values, nd_count


def _field_key(item: dict[str, Any]) -> str:
    """同一多值字段的成员共用一个键：group id，单值列退回 item id。"""
    return str(item.get("series_group_id") or item["id"])


def _group_items(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """按字段归并平铺的列定义（保持段内顺序，组内保持显示顺序）。"""
    groups: list[list[dict[str, Any]]] = []
    index: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        key = _field_key(item)
        group = index.get(key)
        if group is None:
            group = []
            index[key] = group
            groups.append(group)
        group.append(item)
    return groups


def align_series(
    item_series: list[tuple[dict[str, Any], list[dict[str, Any]]]]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """把各取值的点集对齐到同一 x 轴（批次·行），缺的点留 None。

    页面趋势图与 Word 报告共用：x 轴按第一条序列的批次顺序取并集，后续
    序列只补前一条没有的批次；同一批号跨年出现时用 batch_id 区分。
    """
    categories: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    for _member, points in item_series:
        for point in points:
            key = (point["batch_id"], point["row_seq"])
            if key in seen:
                continue
            seen.add(key)
            categories.append(
                {
                    "batch_id": point["batch_id"],
                    "batch_no": point["batch_no"],
                    "seq": point["seq"],
                    "year": point["year"],
                    "row_seq": point["row_seq"],
                }
            )
    series: list[dict[str, Any]] = []
    for member, points in item_series:
        point_map = {
            (point["batch_id"], point["row_seq"]): point for point in points
        }
        series.append(
            {
                "item_id": member["id"],
                "label": member.get("series_label") or member["name_cn"],
                "points": [
                    point_map.get((category["batch_id"], category["row_seq"]))
                    for category in categories
                ],
            }
        )
    return categories, series


async def build_series_payload(
    db: AsyncSession,
    members: list[dict[str, Any]],
    *,
    year: int | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """加载一个字段（单值或 N 个取值）的趋势序列与合并统计。

    所有成员共用锚点的标准限/OOT/未检出口径；统计在合并样本上算一次。
    页面趋势接口与 Word 报告共用本函数，保证两边曲线和数字一致。
    """
    anchor = members[0]
    item_series: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    values: list[float] = []
    nd_count = 0
    batch_keys: set[tuple[str, int]] = set()
    for member in members:
        series = await repo.load_numeric_series(
            db, uuid.UUID(member["id"]), year=year
        )
        points, member_values, member_nd = build_trend_points(
            series,
            nd_policy=anchor["nd_policy"],
            spec_min=anchor["spec_min"],
            spec_max=anchor["spec_max"],
            oot_min=anchor["oot_min"],
            oot_max=anchor["oot_max"],
        )
        item_series.append((member, points))
        values.extend(member_values)
        nd_count += member_nd
        batch_keys.update((point["batch_id"], point["row_seq"]) for point in points)
    stats = compute_column_stats(
        values, spec_min=anchor["spec_min"], spec_max=anchor["spec_max"]
    )
    if nd_count:
        stats["nd_count"] = nd_count
    stats["batch_count"] = len(batch_keys)
    categories, series_payload = align_series(item_series)
    return categories, series_payload, stats


async def _live_group_members(
    db: AsyncSession, item: Any
) -> list[Any]:
    """实时配置下取当前列所在组（按显示顺序）；单值返回自身。"""
    if item.series_group_id is None:
        return [item]
    members = await repo.list_series_members(
        db, item.section_id, item.series_group_id
    )
    return members or [item]


async def trend(
    db: AsyncSession, item_id: uuid.UUID, *, year: int | None = None
) -> dict[str, Any]:
    """字段趋势：一张图 N 条曲线，共用一套参考线，统计合并计算。

    参考线口径见 resolve_trend_limits，随响应 ``limits`` 返回给页面画线。

    指定锁定年度时按定稿快照取整组成员，否则按实时配置；跨年（year=None）
    与单值列一样走实时配置。
    """
    item = await repo.get_item(db, item_id, include_deleted=year is not None)
    if item is None:
        raise NotFoundException("列定义", str(item_id))
    section = await _get_section_or_404(db, item.section_id)
    product = await _get_product_or_404(db, section.product_id)
    review = (
        await repo.get_annual_review(db, product.id, year)
        if year is not None
        else None
    )
    snapshot = snapshot_of(review)
    if snapshot is not None:
        found = find_snapshot_series(snapshot, item_id)
        if found is None:
            raise AppException(
                status_code=422,
                message=f"该列不在 {year} 年度锁定快照中，无法查看趋势。",
            )
        product_cfg, section_cfg, members = found
    elif item.is_deleted:
        raise NotFoundException("列定义", str(item_id))
    else:
        product_cfg = _product_dict(product)
        section_cfg = _section_dict(section)
        members = [_item_dict(member) for member in await _live_group_members(db, item)]
    anchor = members[0]
    if not anchor["trend_enabled"]:
        raise AppException(status_code=422, message="该字段未启用趋势分析。")
    if anchor["value_type"] != AprValueType.NUMBER.value:
        raise AppException(status_code=422, message="文字型字段不支持趋势分析。")
    categories, series_payload, stats = await build_series_payload(
        db, members, year=year
    )
    return {
        "item": anchor,
        "section": section_cfg,
        "product": product_cfg,
        "year": year,
        "categories": categories,
        "series": series_payload,
        "stats": stats,
        "limits": resolve_trend_limits(anchor, stats),
    }


async def summary(
    db: AsyncSession,
    product_id: uuid.UUID,
    *,
    year: int,
    data_kind: str | None = None,
    market: str | None = None,
    include_inactive: bool = False,
) -> dict[str, Any]:
    """年终汇总矩阵：每段 = 动态列定义 + 批次行 + 单元格值 + 字段统计。

    配置来源由锁定状态决定：已定稿年度按锁定快照渲染，未锁定年度读实时
    模板。多值字段在 items 里仍是平铺的 N 行（前端按 series_group_id 分组），
    但 column_stats 按字段合并算一次，同一份统计写到每个成员 id 下；单元格
    OOS/OOT 判定统一用锚点（组内第一行）的配置，避免组内配置漂移时点与
    统计口径不一致。
    """
    review = await repo.get_annual_review(db, product_id, year)
    product, sections = await load_config(db, product_id, review)
    # 停用字段数按字段计（多值组只算 1），前端「含停用列」开关用。
    inactive_item_count = len(
        {
            _field_key(item)
            for section in sections
            for item in section["items"]
            if not item["is_active"]
        }
    )
    section_payloads: list[dict[str, Any]] = []
    for section in sections:
        if data_kind and section["data_kind"] != data_kind:
            continue
        if market and (section.get("market") or "") != market:
            continue
        section_id = uuid.UUID(section["id"])
        batches = await repo.list_batches_of_section(db, section_id, year=year)
        if not batches:
            continue
        items: list[dict[str, Any]] = section["items"]
        if not include_inactive:
            items = [item for item in items if item["is_active"]]
        groups = _group_items(items)
        anchors = {_field_key(group[0]): group[0] for group in groups}
        item_ids = [uuid.UUID(item["id"]) for item in items]
        raw_values = (
            await repo.load_section_values(
                db, section_id, year=year, item_ids=item_ids
            )
            if item_ids
            else []
        )
        # (batch_id, row_seq) -> {item_id: (num, text)}；行标签取首个非空。
        cells: dict[tuple[uuid.UUID, int], dict[uuid.UUID, Any]] = {}
        label_lookup: dict[tuple[uuid.UUID, int], str | None] = {}
        for batch_id, item_id, row_seq, value_num, value_text, row_label in raw_values:
            cells.setdefault((batch_id, row_seq), {})[item_id] = (
                value_num,
                value_text,
            )
            if row_label and (batch_id, row_seq) not in label_lookup:
                label_lookup[(batch_id, row_seq)] = row_label
        # 行结构：普通段一批一行；multi_row 段按已录行号展开。
        rows: list[dict[str, Any]] = []
        row_meta: dict[uuid.UUID, list[int]] = {}
        for b in batches:
            row_seqs = sorted(
                {row_seq for (bid, row_seq) in cells if bid == b.id} or {1}
            )
            row_meta[b.id] = row_seqs
        for b in batches:
            for row_seq in row_meta[b.id]:
                row_cells: dict[str, dict[str, Any]] = {}
                for item in items:
                    item_id = uuid.UUID(item["id"])
                    num, text = cells.get((b.id, row_seq), {}).get(
                        item_id, (None, None)
                    )
                    status = None
                    if num is not None:
                        anchor = anchors[_field_key(item)]
                        status = classify_point(
                            num,
                            spec_min=anchor["spec_min"],
                            spec_max=anchor["spec_max"],
                            oot_min=anchor["oot_min"],
                            oot_max=anchor["oot_max"],
                        )
                    row_cells[item["id"]] = {
                        "num": num,
                        "text": text,
                        "status": status,
                    }
                rows.append(
                    {
                        "batch_id": str(b.id),
                        "seq": b.seq,
                        "batch_no": b.batch_no,
                        "row_seq": row_seq,
                        "row_label": label_lookup.get((b.id, row_seq)),
                        "cells": row_cells,
                    }
                )
        # 字段统计：组内所有成员的值合并算一次；未检出按锚点口径处理。
        column_stats: dict[str, Any] = {}
        for group in groups:
            anchor = group[0]
            if anchor["value_type"] != AprValueType.NUMBER.value:
                continue
            nums: list[float] = []
            nd_count = 0
            batch_keys: set[tuple[uuid.UUID, int]] = set()
            for member in group:
                member_id = uuid.UUID(member["id"])
                for batch_key, per in cells.items():
                    num, text = per.get(member_id, (None, None))
                    if num is not None:
                        nums.append(num)
                        batch_keys.add(batch_key)
                    elif text is not None:
                        nd_count += 1
                        batch_keys.add(batch_key)
                        if anchor["nd_policy"] == AprNdPolicy.ZERO.value:
                            nums.append(0.0)
            if not nums and not nd_count:
                continue
            stats = compute_column_stats(
                nums,
                spec_min=anchor["spec_min"],
                spec_max=anchor["spec_max"],
            )
            if nd_count:
                stats["nd_count"] = nd_count
            stats["batch_count"] = len(batch_keys)
            for member in group:
                column_stats[member["id"]] = stats
        section_payloads.append(
            {
                **section,
                "items": items,
                "rows": rows,
                "column_stats": column_stats,
            }
        )
    return {
        "product": product,
        "year": year,
        "locked": review is not None and review.status == "locked",
        "inactive_item_count": inactive_item_count,
        "batch_years": await repo.distinct_batch_years(db, product_id),
        "sections": section_payloads,
    }
