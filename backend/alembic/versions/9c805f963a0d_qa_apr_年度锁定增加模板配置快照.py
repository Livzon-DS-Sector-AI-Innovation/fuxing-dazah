"""qa apr 年度锁定增加模板配置快照

锁定年度改为「定稿瞬间拍下模板配置」：之后模板改名/调限度/排序/停用/新增
都不再改写历年回顾，汇总、导出、Word 报告、趋势一律按锁定快照渲染。值本身
已由年度锁拦截写入，快照只需覆盖产品/段/列定义。

存量锁定行没有历史快照，迁移时按当前配置回填（这是可恢复的最好近似）。

Revision ID: 9c805f963a0d
Revises: 37272c2d25ae
Create Date: 2026-12-01 11:29:37.385317
"""

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9c805f963a0d"
down_revision: str | None = "37272c2d25ae"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_LOCKED_REVIEWS = sa.text(
    """
    SELECT r.id,
           p.id AS product_id, p.code, p.name, p.name_en, p.is_active,
           p.sort_order, p.remark
    FROM qa.apr_annual_reviews r
    JOIN qa.apr_products p ON p.id = r.product_id
    WHERE r.status = 'locked'
      AND r.is_deleted = false
      AND (r.snapshot IS NULL OR r.snapshot = 'null'::jsonb)
    """
)

_SECTIONS = sa.text(
    """
    SELECT id, product_id, name, data_kind, market, stage, multi_row,
           sort_order, remark
    FROM qa.apr_sections
    WHERE product_id = CAST(:product_id AS uuid)
      AND is_deleted = false
    ORDER BY sort_order, created_at
    """
)

_ITEMS = sa.text(
    """
    SELECT id, section_id, code, group_name, category, name_cn, name_en,
           value_type, unit, spec_text, spec_min, spec_max, oot_min, oot_max,
           nd_policy, quick_values::text AS quick_values, stat_precision,
           trend_enabled, required, is_active, sort_order, remark
    FROM qa.apr_items
    WHERE section_id = CAST(:section_id AS uuid)
      AND is_deleted = false
    ORDER BY sort_order, created_at
    """
)


def _product_payload(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["product_id"]),
        "code": row["code"],
        "name": row["name"],
        "name_en": row["name_en"],
        "is_active": row["is_active"],
        "sort_order": row["sort_order"],
        "remark": row["remark"],
    }


def _section_payload(row: Any, items: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "product_id": str(row["product_id"]),
        "name": row["name"],
        "data_kind": row["data_kind"],
        "market": row["market"],
        "stage": row["stage"],
        "multi_row": row["multi_row"],
        "sort_order": row["sort_order"],
        "remark": row["remark"],
        "items": items,
    }


def _item_payload(row: Any) -> dict[str, Any]:
    quick_values = row["quick_values"]
    return {
        "id": str(row["id"]),
        "section_id": str(row["section_id"]),
        "code": row["code"],
        "group_name": row["group_name"],
        "category": row["category"],
        "name_cn": row["name_cn"],
        "name_en": row["name_en"],
        "value_type": row["value_type"],
        "unit": row["unit"],
        "spec_text": row["spec_text"],
        "spec_min": row["spec_min"],
        "spec_max": row["spec_max"],
        "oot_min": row["oot_min"],
        "oot_max": row["oot_max"],
        "nd_policy": row["nd_policy"],
        "quick_values": json.loads(quick_values) if quick_values else [],
        "stat_precision": row["stat_precision"],
        "trend_enabled": row["trend_enabled"],
        "required": row["required"],
        "is_active": row["is_active"],
        "sort_order": row["sort_order"],
        "remark": row["remark"],
    }


def _backfill_snapshots(conn: sa.Connection) -> None:
    """给迁移前已锁定的年度补一份「当前配置」快照，保证历史视图不再漂移。"""
    reviews = conn.execute(_LOCKED_REVIEWS).mappings().all()
    for review in reviews:
        sections = conn.execute(
            _SECTIONS, {"product_id": review["product_id"]}
        ).mappings().all()
        section_payloads = []
        for section in sections:
            items = conn.execute(
                _ITEMS, {"section_id": section["id"]}
            ).mappings().all()
            section_payloads.append(
                _section_payload(section, [_item_payload(item) for item in items])
            )
        snapshot = {
            "product": _product_payload(review),
            "sections": section_payloads,
        }
        conn.execute(
            sa.text(
                "UPDATE qa.apr_annual_reviews "
                "SET snapshot = CAST(:snapshot AS jsonb) "
                "WHERE id = CAST(:review_id AS uuid)"
            ),
            {
                "snapshot": json.dumps(snapshot, ensure_ascii=False),
                "review_id": review["id"],
            },
        )


def upgrade() -> None:
    op.add_column(
        "apr_annual_reviews",
        sa.Column(
            "snapshot",
            postgresql.JSONB(),
            nullable=True,
            comment="锁定时的模板配置快照（产品/段/列定义），历年回顾与导出按此渲染",
        ),
        schema="qa",
    )
    _backfill_snapshots(op.get_bind())


def downgrade() -> None:
    op.drop_column("apr_annual_reviews", "snapshot", schema="qa")
