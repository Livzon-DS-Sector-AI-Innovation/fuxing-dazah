"""年度培训总结 Word 生成器 — 基于 {标记} 模板（正文 + 附件，模板可由用户自维护）。

模板标记清单见 training_template_registry（键 annual_training_summary /
annual_training_summary_attachment）。统计口径（用户 2026-12-25 拍板）：
- 部门总结只算部门自行组织的培训（二级转训 + SOP + 部门自行登记）；
  厂级一级、培训通知、岗前培训不进部门总结（二级转训由一级衍生，厂级另有公司层面总结）。
- SOP 培训只计入正文数字（{sop场数}），不进附件明细表。
- 附件表1 只列二级转训与部门自行登记的场次；表2 按两年同名培训配对成行。

分工：所有展示文本（统计数字、日期区间、成绩折算句）由 service 层成型后传入，
本生成器只做模板定位、行克隆、标记替换与残留清理——与内训师名录生成器同一模式。
空数据不报错：明细行清空保留表头（年度总结允许年中生成、暂无数据的切片），
与名录导出「空名单 400」的口径不同，契约差异在此说明。
"""

import copy
from io import BytesIO
from typing import Any

from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml.table import CT_Row
from docx.table import Table
from fastapi import HTTPException

from app.modules.hr.docx_markers import (
    clear_unused_markers,
    find_row_index_by_marker,
    replace_markers,
    replace_markers_in_row,
)
from app.modules.hr.template_utils import find_hr_template_bytes

LOOP_TRAINING = "{#培训}"
LOOP_TRAINING_END = "{/培训}"
LOOP_COMPARE = "{#对比}"
LOOP_COMPARE_END = "{/对比}"


def _mapping_main(data: dict[str, Any]) -> dict[str, str]:
    """正文标记 → 值；data 的键即注册表标记名去花括号，值均为最终展示文本。"""
    values = {
        "年份": data.get("year", ""),
        "上一年份": data.get("prev_year", ""),
        "次年": data.get("next_year", ""),
        "范围名称": data.get("scope_name", ""),
        "总场数": data.get("total_sessions", ""),
        "二级转训场数": data.get("l2_sessions", ""),
        "sop场数": data.get("sop_sessions", ""),
        "部门场数": data.get("dept_sessions", ""),
        "参训人次": data.get("attendee_rows", ""),
        "平均时长": data.get("avg_hours", "——"),
        "完成率": data.get("completion_rate", "——"),
        "合格率": data.get("qualified_rate", "——"),
    }
    return {f"{{{name}}}": str(value) for name, value in values.items()}


def _find_table_with_marker(
    doc: DocumentObject, marker: str
) -> tuple[Table, int] | None:
    """含指定循环标记的（表, 行下标）；逐表找，模板表不一定是第一张。"""
    for table in doc.tables:
        tpl_idx = find_row_index_by_marker(table, marker)
        if tpl_idx is not None:
            return table, tpl_idx
    return None


def _fill_loop_rows(
    doc: DocumentObject,
    loop_begin: str,
    loop_end: str,
    rows: list[dict[str, Any]],
    cell_markers: list[str],
) -> None:
    """按数据条数克隆循环模板行并填充；空数据时移除模板行仅保留表头。"""
    located = _find_table_with_marker(doc, loop_begin)
    if located is None:
        raise HTTPException(
            400, f"模板里找不到明细模板行：请把 {loop_begin} 那组标记放在表格的同一行里"
        )
    table, tpl_idx = located
    tpl_tr: CT_Row = table.rows[tpl_idx]._tr
    if not rows:
        table._tbl.remove(tpl_tr)
        return
    after_tr = tpl_tr
    for _ in rows[1:]:
        after_tr.addnext(copy.deepcopy(tpl_tr))
        after_tr = after_tr.getnext()
    for offset, row in enumerate(rows):
        mapping = {loop_begin: "", loop_end: ""}
        for marker in cell_markers:
            mapping[marker] = str(row.get(marker.strip("{}"), "") or "")
        replace_markers_in_row(table.rows[tpl_idx + offset], mapping)


def generate_annual_summary_main_sync(
    data: dict[str, Any],
    template_bytes: bytes | None = None,
) -> BytesIO:
    """同步生成年度培训总结正文。data 键见 _mapping_main，值均为最终展示文本。"""
    raw = template_bytes or find_hr_template_bytes("annual_training_summary")
    doc = Document(BytesIO(raw))
    replace_markers(doc, _mapping_main(data))
    clear_unused_markers(doc)

    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf


def generate_annual_summary_attachment_sync(
    data: dict[str, Any],
    template_bytes: bytes | None = None,
) -> BytesIO:
    """同步生成年度培训总结附件（表1 执行情况一览 + 表2 与上年对比一览）。

    data：year / prev_year（小节标题年份标记）；
    sessions：表1 行，键与表1 单元格标记同名（培训名称/计划完成/完成时间/培训对象/
    培训方式/考核方式/培训效果/缺席复训）；
    comparisons：表2 行，键与表2 单元格标记同名（对比培训名称/年度/培训内容/
    对比培训对象/是否调整/调整原因）。值均为最终展示文本。
    """
    raw = template_bytes or find_hr_template_bytes("annual_training_summary_attachment")
    doc = Document(BytesIO(raw))
    replace_markers(
        doc,
        {
            "{年份}": str(data.get("year", "")),
            "{上一年份}": str(data.get("prev_year", "")),
        },
    )
    _fill_loop_rows(
        doc,
        LOOP_TRAINING,
        LOOP_TRAINING_END,
        data.get("sessions") or [],
        [
            "{培训名称}",
            "{计划完成}",
            "{完成时间}",
            "{培训对象}",
            "{培训方式}",
            "{考核方式}",
            "{培训效果}",
            "{缺席复训}",
        ],
    )
    _fill_loop_rows(
        doc,
        LOOP_COMPARE,
        LOOP_COMPARE_END,
        data.get("comparisons") or [],
        [
            "{对比培训名称}",
            "{年度}",
            "{培训内容}",
            "{对比培训对象}",
            "{是否调整}",
            "{调整原因}",
        ],
    )
    clear_unused_markers(doc)

    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
