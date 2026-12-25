"""因故缺席人员名单生成器（2026-12-24 用户需求）— 基于 {标记} 模板。

生成培训材料打包时随附：名单上当前非在岗（病假/产假/事假等员工状态）的人逐行
填进模板表格（{序号}/{姓名}/{部门}/{缺席原因}），缺席原因写员工状态原文；
完成情况、确认人/日期与落款留空手写。名单里没有缺席人员时调用方不出这份材料。

模板走用户自维护的导出模板（自定义优先），注册键 absence_list；
缺席行克隆与签到表同款做法（docx_markers 的整段合并替换）。
"""

import copy
from io import BytesIO
from typing import Any

from docx import Document
from docx.table import Table

from app.modules.hr.docx_markers import (
    clear_unused_markers,
    find_row_index_by_marker,
    replace_markers,
    replace_markers_in_row,
)
from app.modules.hr.template_utils import find_hr_template_bytes

NAME_MARKER = "{姓名}"
DEPT_MARKER = "{部门}"
REASON_MARKER = "{缺席原因}"
SEQ_MARKER = "{序号}"


def generate_absence_list(
    subject: str,
    rows: list[dict[str, Any]],
    template_bytes: bytes | None = None,
) -> BytesIO:
    """按缺席人员列表填模板：rows = [{name, department, reason}]（调用方已排序、去重）。

    模板行的定位/克隆与签到表同款：先深拷贝出其余数据行，再逐行填标记。
    模板里没有 {姓名} 模板行时（上传校验拦不住的历史自定义模板）原样返回空表，
    与签到表生成器的容错口径一致。
    """
    raw = template_bytes or find_hr_template_bytes("absence_list")
    doc = Document(BytesIO(raw))
    replace_markers(doc, {"{培训内容}": subject or ""})

    if not doc.tables:
        clear_unused_markers(doc)
        buf = BytesIO()
        doc.save(buf)
        buf.seek(0)
        return buf

    table: Table = doc.tables[0]
    tpl_idx = find_row_index_by_marker(table, NAME_MARKER)
    if tpl_idx is None:
        clear_unused_markers(doc)
        buf = BytesIO()
        doc.save(buf)
        buf.seek(0)
        return buf

    tpl_row = table.rows[tpl_idx]
    # 先从干净模板行克隆出其余数据行，再逐行填充（第一人直接填模板行）
    for _ in range(len(rows) - 1):
        tpl_row._tr.addnext(copy.deepcopy(tpl_row._tr))
    for offset, person in enumerate(rows):
        name = str(person.get("name") or "").strip()
        department = str(person.get("department") or "").strip()
        reason = str(person.get("reason") or "").strip()
        replace_markers_in_row(table.rows[tpl_idx + offset], {
            SEQ_MARKER: str(offset + 1),
            NAME_MARKER: name,
            DEPT_MARKER: department,
            REASON_MARKER: reason,
        })

    clear_unused_markers(doc)
    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
