"""内训师名录 Word 文档生成器 — 基于 {标记} 模板（模板可由用户自维护）。

模板标记清单见 training_template_registry（键 trainer_directory）：
- 模板行（以 {#内训师} 定位、{/内训师} 收尾，二者同在一行）：
  {$index+1} {姓名} {可培训部门} {资格范围} {认证日期} {确认日期}，可选 {备注} {所属部门}
系统按内训师人数克隆模板行；表头行（每页重复）与「制定人/日期、审核人/日期」签署行
原样保留，签署留给人手写。日期写点分格式（2025.04.02），与其余培训导出同口径。
"""

import copy
from io import BytesIO
from typing import Any

from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml.table import CT_Row
from docx.table import Table
from fastapi import HTTPException

from app.modules.hr.docx_dates import format_doc_date
from app.modules.hr.docx_markers import (
    clear_unused_markers,
    find_row_index_by_marker,
    replace_markers_in_row,
)
from app.modules.hr.template_utils import find_hr_template_bytes

LOOP_BEGIN = "{#内训师}"
LOOP_END = "{/内训师}"


def _find_template_row(doc: DocumentObject) -> tuple[Table, int] | None:
    """含循环开始标记的行；名录表不一定是文档里的第一个表格，逐表找。"""
    for table in doc.tables:
        tpl_idx = find_row_index_by_marker(table, LOOP_BEGIN)
        if tpl_idx is not None:
            return table, tpl_idx
    return None


def _row_mapping(seq: int, trainer: dict[str, Any]) -> dict[str, str]:
    # or '' 归一 None：替换函数的值必须是 str
    return {
        LOOP_BEGIN: "",
        LOOP_END: "",
        "{$index+1}": str(seq),
        "{姓名}": trainer.get("name") or "",
        "{可培训部门}": trainer.get("trainable_departments") or "",
        "{资格范围}": trainer.get("qualification_scope") or "",
        "{认证日期}": format_doc_date(trainer.get("certification_date")),
        "{确认日期}": format_doc_date(trainer.get("confirmation_date")),
        "{备注}": trainer.get("remarks") or "",
        "{所属部门}": trainer.get("department") or "",
    }


def generate_trainer_directory_sync(
    trainers: list[dict[str, Any]],
    template_bytes: bytes | None = None,
) -> BytesIO:
    """同步生成内训师名录。trainers 按导出顺序排列，每项含 name / trainable_departments /
    qualification_scope / certification_date / confirmation_date（date 或 ISO 文本），
    可选 remarks / department。

    没有内训师时模板行清空留成一行空白行（调用方按口径提前拦下，这里只是兜底）。
    """
    raw = template_bytes or find_hr_template_bytes("trainer_directory")
    doc = Document(BytesIO(raw))

    located = _find_template_row(doc)
    if located is None and trainers:
        # 模板行写在表格外（段落里）或没有：静默返回只有表头和签署行的空名录会当正式
        # 文件打印出去（review 20，与岗位目录清单生成器同一口径）
        raise HTTPException(
            400, "模板里找不到内训师明细模板行：请把 {#内训师} 那组标记放在表格的同一行里"
        )
    if located is not None:
        table, tpl_idx = located
        if trainers:
            tpl_tr: CT_Row = table.rows[tpl_idx]._tr
            # 先克隆出其余数据行（保持干净模板行），再逐行填充
            after_tr = tpl_tr
            for _ in trainers[1:]:
                after_tr.addnext(copy.deepcopy(tpl_tr))
                after_tr = after_tr.getnext()
            for offset, trainer in enumerate(trainers):
                replace_markers_in_row(table.rows[tpl_idx + offset], _row_mapping(offset + 1, trainer))
        else:
            # 一个人都没有（接口会提前拦下，这里是兜底）：模板行整行清空留一行空白。
            # 显式清而不靠 clear_unused_markers——残留标记清理的正则收紧后（review 27）
            # {$index+1} 这类以符号开头的标记不再被当标记删掉
            replace_markers_in_row(
                table.rows[tpl_idx],
                {marker: "" for marker in _row_mapping(0, {}).keys()},
            )

    clear_unused_markers(doc)

    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
