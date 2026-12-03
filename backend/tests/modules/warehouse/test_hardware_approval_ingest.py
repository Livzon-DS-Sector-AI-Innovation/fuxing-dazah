"""仓储硬件库单测：审批分支解析 + 单号生成 + 计量单位校验 + 位号快照。

覆盖 2026-12-01 那轮修复里的关键纯逻辑。为保证可离线运行（CI 无飞书
凭证、无 Base 坐标），全部不触网、不连库：

- 分流键识别：按 option.key 精确匹配（飞书实例读回 value 是展示文本，
  真正的 key 在 option.key；只比文本永远匹配不上配置）。
- fmt_qty：整十数不能变成科学计数法（Decimal.normalize 会把 20 转 2E+1）。
- 明细解析：报废-填报分支的「报废量」列要能取到数量与单位。
- bitable_table_ready：配置缺失时返回 False 而非抛异常（定时任务前置判定）。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.modules.warehouse.hardware import approval_ingest as ai
from app.modules.warehouse.hardware.service import fmt_qty

# ═══════════════════════════════════════════════════════════════
# 分流键解析
# ═══════════════════════════════════════════════════════════════


class TestBranchOptionKey:
    """飞书实例读回时 value 是展示文本、key 在 option.key（真机实测）。"""

    def test_reads_key_from_option_dict(self) -> None:
        widget = {
            "name": "领/退料",
            "value": "五金库报废出库-填报",
            "option": {"key": "mx4dhsov-6a8ggsnjvn4-1", "text": "五金库报废出库-填报"},
        }
        assert ai._branch_option_key(widget) == "mx4dhsov-6a8ggsnjvn4-1"

    def test_falls_back_to_value_when_no_option(self) -> None:
        # 平台代发起回写时 value 本身就是 key
        widget = {"name": "领/退料", "value": "mwvqdhs9-0nli58dxkvpi-1"}
        assert ai._branch_option_key(widget) == "mwvqdhs9-0nli58dxkvpi-1"

    def test_empty_widget(self) -> None:
        assert ai._branch_option_key({}) == ""


class TestKindFromValue:
    """分流键 → 单据类型（key 优先，文本兜底）。"""

    @pytest.mark.parametrize(
        ("value", "key", "expected"),
        [
            # 平台代发起：value 就是 key
            ("mwa2erxb-pjfkprp9r9e-0", "", ai.KIND_REQUISITION),
            ("mwncy1jd-m87rnkvo2p-1", "", ai.KIND_REQUISITION),
            ("mwbvpcpg-zevsx2cn1yc-1", "", ai.KIND_RETURN),
            ("mwwtxxt0-j8eb62y93t-1", "", ai.KIND_RETURN),
            ("mwvqdhs9-0nli58dxkvpi-1", "", ai.KIND_SCRAP),
        ],
    )
    def test_known_option_keys(self, value: str, key: str, expected: str) -> None:
        assert ai._kind_from_value(value, key) == expected

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("五金库领料", ai.KIND_REQUISITION),
            ("五金库领料-平台", ai.KIND_REQUISITION),
            ("五金库退料", ai.KIND_RETURN),
            ("五金库退料-平台", ai.KIND_RETURN),
            ("五金库报废出库", ai.KIND_SCRAP),
            ("五金库报废出库-平台", ai.KIND_SCRAP),
        ],
    )
    def test_text_fallback(self, text: str, expected: str) -> None:
        """选项 value 未登记时按文本兜底（兼容历史实例）。"""
        assert ai._kind_from_value(text) == expected

    def test_unknown_returns_none(self) -> None:
        assert ai._kind_from_value("完全无关的文本") is None

    def test_option_key_wins_over_text(self) -> None:
        """key 认识时以 key 为准——文本里含「平台」不代表是领料平台分支。"""
        # 「五金库报废出库-平台」文本含「平台」，但 key 指向报废
        result = ai._kind_from_value(
            "五金库报废出库-平台", "mwvqdhs9-0nli58dxkvpi-1"
        )
        assert result == ai.KIND_SCRAP


class TestScrapFillBranch:
    """「五金库报废出库-填报」分支：value 精确匹配运行时配置。"""

    def test_configured_value_detected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ai, "_scrap_fill_kind_value", lambda: "TEST-FILL-KEY")
        assert ai._kind_from_value("TEST-FILL-KEY", "TEST-FILL-KEY") == ai.KIND_SCRAP

    def test_unconfigured_does_not_crash(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """配置为空时不报错，走文本兜底。"""
        monkeypatch.setattr(ai, "_scrap_fill_kind_value", lambda: "")
        assert ai._kind_from_value("五金库报废出库-填报") == ai.KIND_SCRAP


# ═══════════════════════════════════════════════════════════════
# 明细解析
# ═══════════════════════════════════════════════════════════════


class TestParseFieldList:
    """明细行解析：名称/规格/单位/数量，三种分支共用。"""

    def test_requisition_row(self) -> None:
        rows = [
            [
                {"name": "物资名称", "value": "ABS三通"},
                {"name": "规格型号", "value": "dn110*10.0mm"},
                {"name": "计量单位", "value": "个"},
                {"name": "领料量", "value": 50},
            ]
        ]
        parsed = ai._parse_field_list(rows)
        assert parsed == [
            {"name": "ABS三通", "spec": "dn110*10.0mm", "quantity": 50.0, "unit": "个"}
        ]

    def test_scrap_fill_row_uses_scrap_qty_column(self) -> None:
        """报废-填报分支的数量列叫「报废量」，不能只认领料量/退料量。"""
        rows = [
            [
                {"name": "物资名称", "value": "ABS三通"},
                {"name": "规格型号", "value": "dn110*10.0mm"},
                {"name": "计量单位", "value": "个"},
                {"name": "可领量", "value": 300},
                {"name": "报废量", "value": 30},
            ]
        ]
        parsed = ai._parse_field_list(rows)
        assert len(parsed) == 1
        assert parsed[0]["quantity"] == 30.0
        assert parsed[0]["unit"] == "个"

    def test_row_without_quantity_is_skipped(self) -> None:
        rows = [[{"name": "物资名称", "value": "ABS三通"}]]
        assert ai._parse_field_list(rows) == []

    def test_row_with_non_positive_quantity_is_skipped(self) -> None:
        rows = [
            [
                {"name": "物资名称", "value": "ABS三通"},
                {"name": "领料量", "value": 0},
            ]
        ]
        assert ai._parse_field_list(rows) == []

    def test_unit_omitted_when_absent(self) -> None:
        """没填单位时不写 unit 键（保持向后兼容：不强制校验）。"""
        rows = [
            [
                {"name": "物资名称", "value": "ABS三通"},
                {"name": "规格型号", "value": "dn110"},
                {"name": "领料量", "value": 5},
            ]
        ]
        parsed = ai._parse_field_list(rows)
        assert "unit" not in parsed[0]

    def test_json_string_input(self) -> None:
        """事件路径传的是 JSON 字符串，不是 list。"""
        import json

        payload = json.dumps(
            [
                [
                    {"name": "物资名称", "value": "ABS三通"},
                    {"name": "领料量", "value": 10},
                ]
            ]
        )
        parsed = ai._parse_field_list(payload)
        assert parsed[0]["quantity"] == 10.0

    def test_invalid_input_returns_empty(self) -> None:
        assert ai._parse_field_list(None) == []
        assert ai._parse_field_list("不是JSON{{") == []


# ═══════════════════════════════════════════════════════════════
# 数量格式化
# ═══════════════════════════════════════════════════════════════


class TestFmtQty:
    """数量的人类可读格式（错误提示/日志/导出）。"""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (Decimal("20"), "20"),
            (Decimal("2E+1"), "20"),  # normalize 的科学计数法形态
            (Decimal("100"), "100"),
            (Decimal("50.000"), "50"),
            (Decimal("20.5"), "20.5"),
            (Decimal("0"), "0"),
            (0, "0"),
            (50, "50"),
            (20.50, "20.5"),
        ],
    )
    def test_formatting(self, value: object, expected: str) -> None:
        assert fmt_qty(value) == expected

    def test_unparseable_falls_back_to_str(self) -> None:
        assert fmt_qty("不是数字") == "不是数字"


# ═══════════════════════════════════════════════════════════════
# Base 配置就绪判定（定时任务前置检查）
# ═══════════════════════════════════════════════════════════════


class TestBitableTableReady:
    """缺配置时返回 False 而非抛异常——定时任务靠它静默跳过。"""

    def test_returns_false_without_credentials(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.modules.warehouse import bitable_adapter as ba
        from app.modules.warehouse.bitable_schema import WarehouseBitableError

        class _Failing:
            def __init__(self, **_kw: object) -> None:
                raise WarehouseBitableError("缺少凭证", code="missing_credentials")

        monkeypatch.setattr(ba, "WarehouseBitableAdapter", _Failing)
        assert ba.bitable_table_ready("material_receipt") is False

    def test_returns_false_when_token_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """适配器能构造但表坐标缺失 → table_ready 内部捕获并返回 False。"""
        from app.modules.warehouse.bitable_adapter import WarehouseBitableAdapter
        from app.modules.warehouse.bitable_schema import WarehouseBitableError

        def _raise(self: object, _key: str) -> str:
            raise WarehouseBitableError("缺 Base token", code="missing_credentials")

        monkeypatch.setattr(WarehouseBitableAdapter, "_base_token", _raise)
        adapter = WarehouseBitableAdapter(app_id="x", app_secret="y")
        assert adapter.table_ready("material_receipt") is False

    def test_ready_true_when_token_resolves(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.modules.warehouse.bitable_adapter import WarehouseBitableAdapter

        monkeypatch.setattr(
            WarehouseBitableAdapter, "_base_token", lambda self, _k: "bascn123"
        )
        adapter = WarehouseBitableAdapter(app_id="x", app_secret="y")
        assert adapter.table_ready("material_receipt") is True

    def test_returns_true_when_ready(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from app.modules.warehouse import bitable_adapter as ba

        class _Ready:
            def __init__(self, **_kw: object) -> None:
                pass

            def table_ready(self, _key: str) -> bool:
                return True

        monkeypatch.setattr(ba, "WarehouseBitableAdapter", _Ready)
        assert ba.bitable_table_ready("material_receipt") is True
