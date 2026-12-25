"""COA 出具检索：按批号 / 流水号跨产品、跨模板查登记记录。

业务口径：
- 一个批号（一份数据）可被多个模板登记出具：同批号在每个模板下各一条
  报告，所以按批号检索得到的是「该批次登记过的所有模板记录」。
- 流水号全产品共用（系统号=当天日期+全产品当日序号），按流水号检索通常只命中
  一条；改全产品之前按品种各数各的，老号在不同品种间仍可能重号。重开换过的旧号
  同样查得到——旧号留在留档快照里，也代表这份 COA。
- 匹配优先级：批号精确 → 流水号精确 → 批号/流水号包含（相似）。批号优先
  是因为检索的主场景是「这个批号出过哪些模板」；两者字面恰好相同时按批号
  解释，结果集覆盖流水号那一条。
- 只查未作废（未软删）的报告：作废补发走软删重登，系统原件另有留档入口。

返回结构对着前端展示：每条报告带上产品/模板上下文与结果填写进度（模板
项目数 vs 已登记值数），前端按「批号 → 模板记录」分组展示。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.qa.models import CoaReport
from app.modules.qa.repository import coa as repo
from app.modules.qa.schemas.coa import clean_text
from app.modules.qa.service.coa.common import (
    product_dict,
    report_dict,
    standard_dict,
)
from app.modules.qa.service.coa.render_archive import all_serials, serials_of_renders

MODE_BATCH = "batch"
MODE_SERIAL = "serial"
MODE_FUZZY = "fuzzy"
MODE_NONE = "none"

# 相似匹配一次最多回多少条：够人眼扫，不让一次手误把整张表拉进浏览器
SEARCH_MAX_LIMIT = 200
SEARCH_DEFAULT_LIMIT = 50


def _normalize_query(raw: str) -> str:
    """检索词归一：与登记写入同一条规则（NFKC、去不可见字符、去首尾空白）。

    批号从 PDF/Excel 复制过来常夹零宽字符，写入时被洗干净了，查的时候
    不洗就对不上。
    """
    return clean_text(raw or "")


async def _match_reports(
    db: AsyncSession, keyword: str, *, limit: int
) -> tuple[list[CoaReport], str, bool]:
    """按优先级找报告：批号精确 → 流水号精确 → 包含匹配。"""
    by_batch = await repo.list_reports_by_batch(db, keyword)
    if by_batch:
        return by_batch, MODE_BATCH, False
    by_serial = await repo.list_reports_by_serial(db, keyword)
    if by_serial:
        return by_serial, MODE_SERIAL, False
    # 多取一条：够了就是被截断，别把「还有更多」说成「就这些」
    fuzzy = await repo.list_reports_like(db, keyword, limit=limit + 1)
    return fuzzy[:limit], MODE_FUZZY if fuzzy else MODE_NONE, len(fuzzy) > limit


async def _build_items(db: AsyncSession, rows: list[CoaReport]) -> list[dict[str, Any]]:
    """报告 → 检索结果行：拼产品/模板上下文与结果进度。"""
    if not rows:
        return []
    report_ids = [row.id for row in rows]
    products = {
        row.id: row
        for row in await repo.list_products_by_ids(
            db, list({row.product_id for row in rows})
        )
    }
    standards = {
        row.id: row
        for row in await repo.list_standards_by_ids(
            db, list({row.standard_id for row in rows})
        )
    }
    # 结果进度：模板项数（分母）与已登记结果数（分子）。
    # 项目可以从模板移除（软删）而报告里的历史值保留，所以分子只数「当前
    # 模板还有的项目」上的值，不然会出现填了 30/29 这种大于满分的进度。
    active_item_ids: list[uuid.UUID] = []
    item_counts: dict[uuid.UUID, int] = {}
    for item in await repo.list_items_of_standards(db, list(standards)):
        active_item_ids.append(item.id)
        item_counts[item.standard_id] = item_counts.get(item.standard_id, 0) + 1
    value_counts = await repo.count_values_by_report(db, report_ids, active_item_ids)
    # 出过的全部流水号：按旧号查到这条记录时，面板上要把新旧号一起显示，才看得出为什么命中
    issued = serials_of_renders(
        (await repo.list_render_records(db, report_ids=report_ids))[0]
    )

    items: list[dict[str, Any]] = []
    for row in rows:
        product = products.get(row.product_id)
        standard = standards.get(row.standard_id)
        item_count = item_counts.get(row.standard_id, 0)
        items.append(
            report_dict(row)
            | {
                "product": product_dict(product) if product is not None else None,
                "standard": (
                    standard_dict(standard, item_count=item_count)
                    if standard is not None
                    else None
                ),
                "item_count": item_count,
                "value_count": value_counts.get(row.id, 0),
                "serial_nos": all_serials(row.serial_no, issued.get(row.id, [])),
            }
        )
    return items


async def search_reports(
    db: AsyncSession, keyword: str, *, limit: int = SEARCH_DEFAULT_LIMIT
) -> dict[str, Any]:
    """按批号 / 流水号检索出具记录（跨产品、跨模板）。

    ``mode`` 告诉前端这批结果是怎么命中的：batch=批号精确（该批次全部模板）、
    serial=流水号精确、fuzzy=包含匹配（精确没中时给相似批号）、none=没有记录。
    """
    query = _normalize_query(keyword)
    if not query:
        raise AppException(status_code=400, message="请输入批号或流水号")

    capped = max(1, min(limit, SEARCH_MAX_LIMIT))
    rows, mode, truncated = await _match_reports(db, query, limit=capped)
    return {
        "query": query,
        "mode": mode,
        "total": len(rows),
        "truncated": truncated,
        "items": await _build_items(db, rows),
    }
