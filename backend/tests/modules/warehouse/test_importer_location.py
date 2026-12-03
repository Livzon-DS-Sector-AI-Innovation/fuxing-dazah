"""五金库物资清单导入器：位号列（合并单元格）解析。

清单格式（行2 表头，行3 起数据）：
  序号 | 类别 | 物资编码 | 物资名称 | 规格型号 | 单位 | 位号 | 发酵 | ...

关键点：位号是**合并单元格**——一个位号覆盖连续多行物资（如 A-1 覆盖 7 行），
openpyxl 只在左上角保留值。导入器必须展开，否则除首行外全部落空。

且不能用 read_only=True 打开工作簿：只读模式不暴露 merged_cells。
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest

from app.modules.warehouse.hardware.importer import (
    COL_CATEGORY,
    COL_CODE,
    COL_DEMAND_START,
    COL_LEAD_TIME,
    COL_LOCATION,
    COL_NAME,
    COL_SAFETY,
    COL_SPEC,
    COL_UNIT,
    DATA_START_ROW,
    parse_materials_workbook,
)


def _build_workbook(
    path: Path, rows: list[dict[str, object]]
) -> None:
    """生成最小清单（行2 表头，行3 起数据）。

    每行用**列名**指定，避免按位置传参出错；未给的列留空。
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.cell(1, 1, "测试清单")
    headers = {
        COL_CATEGORY + 1: "类别",
        COL_CODE + 1: "物资编码",
        COL_NAME + 1: "物资名称",
        COL_SPEC + 1: "规格型号",
        COL_UNIT + 1: "单位",
        COL_LOCATION + 1: "位号",
        COL_SAFETY + 1: "安全库存量",
        COL_LEAD_TIME + 1: "采购周期",
    }
    for col, name in headers.items():
        ws.cell(2, col, name)
    mapping = {
        "category": COL_CATEGORY,
        "code": COL_CODE,
        "name": COL_NAME,
        "spec": COL_SPEC,
        "unit": COL_UNIT,
        "location_no": COL_LOCATION,
    }
    for offset, row in enumerate(rows):
        for key, col0 in mapping.items():
            if key in row:
                ws.cell(DATA_START_ROW + offset, col0 + 1, row[key])
    wb.save(path)
    wb.close()


class TestLocationColumn:
    """位号列：普通值 + 合并单元格展开。"""

    def test_reads_own_cell_value(self, tmp_path: Path) -> None:
        p = tmp_path / "m.xlsx"
        _build_workbook(p, [{"category": "金属管道", "code": "C1", "name": "管A",
                              "spec": "DN25", "unit": "米", "location_no": "A-1"}])
        rows = parse_materials_workbook(p)
        assert rows[0]["location_no"] == "A-1"

    def test_expands_merged_cells(self, tmp_path: Path) -> None:
        """合并区 G3:G5 覆盖 3 行，3 行都应拿到同一个位号。"""
        p = tmp_path / "m.xlsx"
        _build_workbook(
            p,
            [
                {"category": "金属管道", "code": "C1", "name": "管A", "spec": "DN25", "unit": "米", "location_no": "A-1"},
                {"category": "金属管道", "code": "C2", "name": "管B", "spec": "DN32", "unit": "米"},
                {"category": "金属管道", "code": "C3", "name": "管C", "spec": "DN40", "unit": "米"},
            ],
        )
        # 先合并再保存（openpyxl 合并只会保留左上角值）
        wb = openpyxl.load_workbook(p)
        ws = wb.active
        col = COL_LOCATION + 1
        ws.merge_cells(
            start_row=DATA_START_ROW, start_column=col,
            end_row=DATA_START_ROW + 2, end_column=col,
        )
        wb.save(p)
        wb.close()

        rows = parse_materials_workbook(p)
        assert [r["location_no"] for r in rows] == ["A-1", "A-1", "A-1"]

    def test_handles_two_merge_groups(self, tmp_path: Path) -> None:
        """连续两个合并区（A-1 覆盖 2 行 + B-2 覆盖 2 行）不能串位。"""
        p = tmp_path / "m.xlsx"
        _build_workbook(
            p,
            [
                {"category": "金属管道", "code": "C1", "name": "管A", "spec": "DN25", "unit": "米", "location_no": "A-1"},
                {"category": "金属管道", "code": "C2", "name": "管B", "spec": "DN32", "unit": "米"},
                {"category": "金属管道", "code": "C3", "name": "管C", "spec": "DN40", "unit": "米", "location_no": "B-2"},
                {"category": "金属管道", "code": "C4", "name": "管D", "spec": "DN50", "unit": "米"},
            ],
        )
        wb = openpyxl.load_workbook(p)
        ws = wb.active
        col = COL_LOCATION + 1
        ws.merge_cells(
            start_row=DATA_START_ROW, start_column=col,
            end_row=DATA_START_ROW + 1, end_column=col,
        )
        ws.merge_cells(
            start_row=DATA_START_ROW + 2, start_column=col,
            end_row=DATA_START_ROW + 3, end_column=col,
        )
        wb.save(p)
        wb.close()

        rows = parse_materials_workbook(p)
        assert [r["location_no"] for r in rows] == ["A-1", "A-1", "B-2", "B-2"]

    def test_blank_location_allowed(self, tmp_path: Path) -> None:
        """无位号的行：location_no 为 None（不写空串）。"""
        p = tmp_path / "m.xlsx"
        _build_workbook(p, [{"category": "金属管道", "code": "C1", "name": "管A",
                              "spec": "DN25", "unit": "米"}])
        rows = parse_materials_workbook(p)
        assert rows[0]["location_no"] is None


class TestColumnPositions:
    """列位不能错位——位号插在「单位」与「部门需求」之间，后续列整体后移。"""

    def test_demand_columns_start_after_location(self) -> None:
        assert COL_DEMAND_START == COL_LOCATION + 1

    def test_column_order(self) -> None:
        assert (
            COL_CATEGORY,
            COL_CODE,
            COL_NAME,
            COL_SPEC,
            COL_UNIT,
            COL_LOCATION,
        ) == (1, 2, 3, 4, 5, 6)

    def test_fields_after_demand_block(self) -> None:
        # 5 个部门需求列 7..11，安全库存 13、采购周期 16
        assert COL_SAFETY == COL_DEMAND_START + 6
        assert COL_LEAD_TIME == COL_SAFETY + 3


class TestParseBasics:
    def test_skips_rows_without_name(self, tmp_path: Path) -> None:
        p = tmp_path / "m.xlsx"
        _build_workbook(
            p,
            [
                {"category": "金属管道", "code": "C1", "name": "管A", "spec": "DN25", "unit": "米", "location_no": "A-1"},
                {"category": "金属管道", "code": "C2", "name": None, "spec": "DN32", "unit": "米", "location_no": "A-1"},
            ],
        )
        rows = parse_materials_workbook(p)
        assert len(rows) == 1
        assert rows[0]["name"] == "管A"

    @pytest.mark.parametrize("blank", [None, "", "   "])
    def test_blank_name_variants(self, tmp_path: Path, blank: str | None) -> None:
        p = tmp_path / "m.xlsx"
        _build_workbook(p, [{"category": "金属管道", "code": "C1", "name": blank,
                              "spec": "DN25", "unit": "米", "location_no": "A-1"}])
        assert parse_materials_workbook(p) == []
