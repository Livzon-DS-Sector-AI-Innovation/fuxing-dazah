"""PQR 年度锁定快照迁移：回填 payload 必须与在线快照同构。

迁移为了自包含抄了一份产品/段/列字段清单。这里用 SimpleNamespace 造行，
断言回填输出与在线构建 helper 逐键一致，避免键名漂移导致存量锁定年度
列名为空或读取时 500。
"""

from __future__ import annotations

import importlib.util
import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app.modules.qa.service.apr.common import (
    _item_dict,
    _product_dict,
    _section_dict,
)


def _migration_module() -> Any:
    """按文件路径加载快照迁移（文件名带 rev 前缀与中文，不能常规 import）。"""
    versions = Path(__file__).resolve().parents[3] / "alembic" / "versions"
    path = next(versions.glob("9c805f963a0d_*.py"))
    spec = importlib.util.spec_from_file_location("apr_snapshot_migration", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backfill_payload_matches_online_shape() -> None:
    """迁移回填的产品/段/列 payload 与在线快照构建逐键一致。"""
    module = _migration_module()

    item = SimpleNamespace(
        id=uuid.uuid4(),
        section_id=uuid.uuid4(),
        code="ph",
        group_name="分组",
        category="test",
        name_cn="酸碱度",
        name_en=None,
        value_type="number",
        unit=None,
        spec_text="4.0-4.6",
        spec_min=4.0,
        spec_max=4.6,
        oot_min=4.2,
        oot_max=4.5,
        nd_policy="zero",
        quick_values=["未检出", "<1"],
        stat_precision=2,
        trend_enabled=True,
        required=False,
        is_active=True,
        sort_order=10,
        remark=None,
    )
    expected_item = _item_dict(item)
    item_row = {**vars(item), "quick_values": json.dumps(item.quick_values)}
    assert module._item_payload(item_row) == expected_item

    section = SimpleNamespace(
        id=uuid.uuid4(),
        product_id=uuid.uuid4(),
        name="段",
        data_kind="production",
        market=None,
        stage=None,
        multi_row=False,
        sort_order=10,
        remark=None,
    )
    assert module._section_payload(vars(section), [expected_item]) == _section_dict(
        section, items=[expected_item]
    )

    product = SimpleNamespace(
        id=uuid.uuid4(),
        code="KA",
        name="卡那霉素",
        name_en=None,
        is_active=True,
        sort_order=0,
        remark=None,
    )
    product_row = {"product_id": product.id, **vars(product)}
    assert module._product_payload(product_row) == _product_dict(product)
