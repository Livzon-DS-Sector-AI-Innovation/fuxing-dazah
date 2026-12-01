"""PQR 年度锁定快照：定稿瞬间把模板配置（产品/段/列定义）存进锁定行。

历年回顾的核心语义是「看到的是定稿那一刻的样子」：锁定后模板可以继续调整
（改名、限度、排序、停用、新增段），但锁定年度必须按快照渲染，不能被之后的
配置变更改写。值本身由 ``_ensure_year_open`` 冻结，所以快照只需覆盖配置。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.qa.models import AprAnnualReview
from app.modules.qa.repository import apr as repo
from app.modules.qa.service.apr.common import (
    _get_product_or_404,
    _get_section_or_404,
    _item_dict,
    _product_dict,
    _section_dict,
)


async def build_config_snapshot(
    db: AsyncSession, product_id: uuid.UUID
) -> dict[str, Any]:
    """把产品当前模板配置（段 + 全部未删列定义，含停用标记与顺序）拍平。"""
    product = await _get_product_or_404(db, product_id)
    sections: list[dict[str, Any]] = []
    for section in await repo.list_sections(db, product_id):
        sections.append(
            _section_dict(section, items=await _live_items(db, section.id))
        )
    return {"product": _product_dict(product), "sections": sections}


def snapshot_of(review: AprAnnualReview | None) -> dict[str, Any] | None:
    """取可用快照：只有已锁定且快照结构完整的年度才按快照渲染。

    存量年度若没有快照（迁移前的历史锁定行），退回实时配置，至少不报错。
    """
    if review is None or review.status != "locked":
        return None
    snapshot = review.snapshot
    if not isinstance(snapshot, dict):
        return None
    if not snapshot.get("sections") or not isinstance(snapshot.get("product"), dict):
        return None
    return snapshot


async def _live_items(
    db: AsyncSession, section_id: uuid.UUID
) -> list[dict[str, Any]]:
    """段内全部未删列定义（含停用列，是否展示由调用方过滤）。"""
    return [
        _item_dict(item)
        for item in await repo.list_items(db, section_id, active_only=False)
    ]


def _snapshot_items(
    section: dict[str, Any], *, include_inactive: bool
) -> list[dict[str, Any]]:
    items = section.get("items") or []
    if include_inactive:
        return [dict(item) for item in items]
    return [dict(item) for item in items if item.get("is_active", True)]


async def load_config(
    db: AsyncSession,
    product_id: uuid.UUID,
    review: AprAnnualReview | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """汇总/导出用配置：锁定年度读快照，未锁定年度读实时模板。

    返回全部列定义（含停用列）；是否展示由 summary 按 ``include_inactive``
    过滤，停用列计数也要同一份配置，避免「锁定年度用快照、开关用实时」错位。
    """
    snapshot = snapshot_of(review)
    if snapshot is not None:
        return (
            dict(snapshot["product"]),
            [
                {**section, "items": _snapshot_items(section, include_inactive=True)}
                for section in snapshot["sections"]
            ],
        )
    product = await _get_product_or_404(db, product_id)
    sections = [
        _section_dict(section, items=await _live_items(db, section.id))
        for section in await repo.list_sections(db, product_id)
    ]
    return _product_dict(product), sections


async def load_section_config(
    db: AsyncSession,
    section_id: uuid.UUID,
    review: AprAnnualReview | None,
    *,
    include_inactive: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """段级配置（Word 报告用）：返回 (产品, 段含列定义)。

    锁定年度只认快照里的段；锁定后新建的段没有该年度的历史配置。
    """
    snapshot = snapshot_of(review)
    if snapshot is not None:
        for section in snapshot["sections"]:
            if section.get("id") == str(section_id):
                return (
                    dict(snapshot["product"]),
                    {
                        **section,
                        "items": _snapshot_items(
                            section, include_inactive=include_inactive
                        ),
                    },
                )
        raise AppException(
            status_code=422,
            message=(
                "该模板段不在锁定快照中（锁定后新增的模板段没有历史配置），"
                "无法生成该年度报告。"
            ),
        )
    section = await _get_section_or_404(db, section_id)
    product = await _get_product_or_404(db, section.product_id)
    items = await _live_items(db, section_id)
    if not include_inactive:
        items = [item for item in items if item["is_active"]]
    return _product_dict(product), _section_dict(section, items=items)


def find_snapshot_series(
    snapshot: dict[str, Any], item_id: uuid.UUID
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]] | None:
    """按列 id 在快照里定位整组（多值字段返回全部成员，按显示顺序）。

    老快照没有 series_group_id/series_label，按单值返回该列本身；同组成员
    在锁定瞬间是相邻的，这里按 sort_order 排序兜底历史数据/手工调整。
    """
    for section in snapshot["sections"]:
        items = section.get("items") or []
        anchor = next(
            (dict(item) for item in items if item.get("id") == str(item_id)),
            None,
        )
        if anchor is None:
            continue
        section_cfg = {
            key: value for key, value in section.items() if key != "items"
        }
        group_id = anchor.get("series_group_id")
        if not group_id:
            return dict(snapshot["product"]), section_cfg, [anchor]
        members = [
            dict(item)
            for item in items
            if item.get("series_group_id") == group_id
        ]
        members.sort(key=lambda item: (item.get("sort_order") or 0, item["id"]))
        return dict(snapshot["product"]), section_cfg, members or [anchor]
    return None
