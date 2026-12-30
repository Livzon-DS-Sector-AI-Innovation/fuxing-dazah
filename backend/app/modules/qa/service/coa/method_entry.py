"""COA 按检验方法录入结果：检验员给「批号 + 检验方法 SOP 号」和一批结果，系统找到该填的格。

业务口径：
- 检验员不知道结果会进哪份 COA，接单员才知道一个批号要出哪几份，两人只靠批号
  对上。所以这里不让人选模板：批号下所有登记记录里、项目挂着这个检验方法的格
  都是目标。
- 一个检验方法测出的是这批货的事实，对所有含该项目的 COA 都一样：填一次，各
  记录按各自的标准判结论。
- 跨模板同 code 的项目合并成一行（与矩阵并列同一约定），一行只填一次。
- 只写已经登记的记录：批号还没登记就不收（顺序是接单登记在前）。
- 检验方法可不给（移动端一次列出整批）：给了只认挂这个方法的格，不给就是全部项目的格；
  行里带出各模板挂的检验方法编号，前端按它分组。
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.qa.models import CoaReport, CoaReportValue, CoaStandardItem
from app.modules.qa.repository import coa as repo
from app.modules.qa.schemas.coa import (
    CoaMethodValueIn,
    CoaMethodValuesIn,
    CoaReportUpdate,
    CoaValueIn,
    clean_text,
)
from app.modules.qa.service.coa.common import product_dict, standard_dict, value_dict
from app.modules.qa.service.coa.issuance import untouched_values, update_report
from app.platform.identity.models import User


def _method_no(raw: str) -> str | None:
    """编号里最后一段数字（SOP.03.5246 → 5246）：输入 5246 与保存的 SOP.03.5246 按这个对。"""
    runs = re.findall(r"\d+", raw)
    return runs[-1] if runs else None


@dataclass
class _Located:
    """批号 + 检验方法的定位结果。读取与提交共用：提交时服务端重算，不信前端。"""

    rows: list[dict[str, Any]]
    # 合并行的 code → 这一格要写进的所有（记录, 项目）
    cells: dict[str, list[tuple[CoaReport, CoaStandardItem]]]
    # 记录 id → 现有值；标准 id → 现有项目 id（没碰的格原样带回时用）
    values: dict[uuid.UUID, list[CoaReportValue]]
    item_ids: dict[uuid.UUID, set[uuid.UUID]]
    # 这次会被写到的记录
    reports: list[CoaReport]


async def _locate(
    db: AsyncSession, batch_no: str, method: str | None, *, for_update: bool = False
) -> _Located:
    """该批次的登记记录里，项目挂着这个检验方法的格；method 为空就是全部项目的格。批号没有记录 → 404。"""
    reports = await repo.list_reports_by_batch(db, batch_no, for_update=for_update)
    if not reports:
        raise AppException(status_code=404, message="该批号还没有登记记录")
    if len({report.product_id for report in reports}) > 1:
        # 登记时选错了产品又没作废：一个批号的结果不能写进另一个品种的记录
        raise AppException(
            status_code=422, message="这个批号登记在多个产品下，请先核对登记记录"
        )
    method_no = _method_no(method) if method else None
    if method and method_no is None:
        raise AppException(
            status_code=422, message="检验方法编号里没有数字，请填写如 5246 或 SOP.03.5246"
        )
    report_of_standard = {report.standard_id: report for report in reports}
    rows: list[dict[str, Any]] = []
    row_of_code: dict[str, dict[str, Any]] = {}
    cells: dict[str, list[tuple[CoaReport, CoaStandardItem]]] = {}
    item_ids: dict[uuid.UUID, set[uuid.UUID]] = {
        sid: set() for sid in report_of_standard
    }
    for item in await repo.list_items_of_standards(db, list(report_of_standard)):
        item_ids[item.standard_id].add(item.id)
        if method_no is not None and not any(
            _method_no(code) == method_no for code in item.method_codes or []
        ):
            continue
        if item.code not in row_of_code:
            row_of_code[item.code] = {
                "code": item.code,
                "name_cn": item.name_cn,
                "name_en": item.name_en,
                "value_type": item.value_type,
                "unit": item.unit,
                # 各模板的标准要求不一定相同：并列给出，上下限取最严的一条
                "spec_texts": [],
                "spec_min": item.spec_min,
                "spec_max": item.spec_max,
                "current": None,
                # 这一行的项目在各模板里挂的检验方法（并集）：不给方法时前端按它分组
                "method_codes": [],
            }
            rows.append(row_of_code[item.code])
        row = row_of_code[item.code]
        for code in item.method_codes or []:
            if code not in row["method_codes"]:
                row["method_codes"].append(code)
        if item.spec_text and item.spec_text not in row["spec_texts"]:
            row["spec_texts"].append(item.spec_text)
        mins = [v for v in (row["spec_min"], item.spec_min) if v is not None]
        maxs = [v for v in (row["spec_max"], item.spec_max) if v is not None]
        row["spec_min"] = max(mins) if mins else None
        row["spec_max"] = min(maxs) if maxs else None
        cells.setdefault(item.code, []).append(
            (report_of_standard[item.standard_id], item)
        )

    values: dict[uuid.UUID, list[CoaReportValue]] = {}
    for value in await repo.list_values_of_reports(
        db, [report.id for report in reports]
    ):
        values.setdefault(value.report_id, []).append(value)
    for row in rows:
        # 已有值用来回填：同批各模板应是同一个数，取第一条非空
        for report, item in cells[row["code"]]:
            hit = next(
                (v for v in values.get(report.id, []) if v.item_id == item.id), None
            )
            if hit is not None and row["current"] is None:
                row["current"] = value_dict(hit)

    written = {report.id for targets in cells.values() for report, _ in targets}
    return _Located(
        rows=rows,
        cells=cells,
        values=values,
        item_ids=item_ids,
        reports=[report for report in reports if report.id in written],
    )


async def method_items(
    db: AsyncSession, batch_no: str, method: str | None
) -> dict[str, Any]:
    """批号（+ 可选的检验方法）→ 要填的项目（跨模板合并）与结果会写进哪些记录。读取不写库。"""
    batch_no, method = clean_text(batch_no), clean_text(method) if method else None
    located = await _locate(db, batch_no, method)
    standards = {
        row.id: row
        for row in await repo.list_standards_by_ids(
            db, [report.standard_id for report in located.reports]
        )
    }
    products = {
        row.id: row
        for row in await repo.list_products_by_ids(
            db, [report.product_id for report in located.reports]
        )
    }
    return {
        "batch_no": batch_no,
        "method": method,
        "reports": [
            {
                "id": str(report.id),
                # 产品 / 模板被删后登记还在（与出具检索同口径）：给 null，不让整页 500
                "product": (
                    product_dict(products[report.product_id])
                    if report.product_id in products
                    else None
                ),
                "standard": (
                    standard_dict(standards[report.standard_id])
                    if report.standard_id in standards
                    else None
                ),
            }
            for report in located.reports
        ],
        "rows": located.rows,
    }


async def submit_method_values(
    db: AsyncSession, payload: CoaMethodValuesIn, user: User | None
) -> dict[str, Any]:
    """把一批结果写进该批次所有含这些项目的登记记录；返回写到的记录数与格数。

    载荷里有定位不到的项目就整单拒收——一个格都不写。每条记录只改命中的格，
    没碰的已有值原样带回（update 的 values 是全量替换语义）。
    """
    batch_no, method = clean_text(payload.batch_no), clean_text(payload.method) if payload.method else None
    located = await _locate(db, batch_no, method, for_update=True)
    rows = {row["code"]: row for row in located.rows}
    incoming: dict[str, CoaMethodValueIn] = {}
    for value in payload.values:
        if value.code not in rows:
            raise AppException(
                status_code=422,
                message=(
                    f"项目 {value.code} 不在检验方法 {method} 的项目里，请刷新后重填"
                    if method
                    else f"项目 {value.code} 不在这个批次的登记里，请刷新后重填"
                ),
            )
        if value.code in incoming:
            raise AppException(status_code=422, message="结果里项目重复")
        if value.value_num is None and not (value.value_text or "").strip():
            raise AppException(
                status_code=422,
                message=f"{rows[value.code]['name_cn']} 的结果值不能为空",
            )
        incoming[value.code] = value

    writes: dict[uuid.UUID, dict[uuid.UUID, CoaValueIn]] = {}
    for code, targets in located.cells.items():
        if code not in incoming:
            continue
        for report, item in targets:
            writes.setdefault(report.id, {})[item.id] = CoaValueIn(
                item_id=str(item.id),
                value_num=incoming[code].value_num,
                value_text=incoming[code].value_text,
            )
    cells = 0
    for report_id, new_values in writes.items():
        report = next(r for r in located.reports if r.id == report_id)
        await update_report(
            db,
            report_id,
            CoaReportUpdate(
                values=untouched_values(
                    located.values.get(report_id, []),
                    valid_item_ids=located.item_ids[report.standard_id],
                    replaced=new_values.keys(),
                )
                + list(new_values.values())
            ),
            user,
        )
        cells += len(new_values)
    return {
        "batch_no": batch_no,
        "method": method,
        "reports": len(writes),
        "cells": cells,
    }
