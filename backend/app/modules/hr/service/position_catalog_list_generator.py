"""岗位目录清单（员工培训目录清单，TEM.01.1106.003）Word 生成器 — 基于 {标记} 模板（模板可由用户自维护）。

模板标记清单见 training_template_registry（键 position_catalog_list）：
- 表头：{所属部门} {岗位名称} {培训类别}
- 明细模板行（以 {SOP编号} 定位，找不到回退 {文件名称}）：{文件名称} {SOP编号}，可选 {$index+1}
系统按清单明细克隆模板行；模板行以上的行（部门 / 岗位、培训类别、表头）每页重复；
「编制人 / 日期、审核人 / 日期」签署行原样保留在最后，签署留给人手写。
"""

import copy
from io import BytesIO
from typing import Any

from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml.ns import qn
from docx.oxml.table import CT_Row
from docx.table import Table
from docx.text.paragraph import Paragraph
from fastapi import HTTPException

from app.modules.hr.docx_markers import (
    clear_unused_markers,
    find_row_index_by_marker,
    replace_markers,
    replace_markers_in_paragraph,
)
from app.modules.hr.service.signin_document_generator import _mark_header_rows_repeating
from app.modules.hr.template_utils import find_hr_template_bytes

NUMBER_MARKER = "{SOP编号}"
FILE_MARKER = "{文件名称}"


def _find_template_row(doc: DocumentObject) -> tuple[Table, int] | None:
    """含明细标记的行；清单表不一定是文档里的第一个表格，逐表找。"""
    for marker in (NUMBER_MARKER, FILE_MARKER):
        for table in doc.tables:
            tpl_idx = find_row_index_by_marker(table, marker)
            if tpl_idx is not None:
                return table, tpl_idx
    return None


def _row_mapping(seq: int, item: dict[str, Any]) -> dict[str, str]:
    # or '' 归一 None：替换函数的值必须是 str
    return {
        NUMBER_MARKER: item.get("sop_number") or "",
        FILE_MARKER: item.get("file_name") or "",
        "{$index+1}": str(seq),
    }


def _fill_row(tr: CT_Row, table: Table, mapping: dict[str, str]) -> None:
    """逐格替换行里的标记。直接遍历 tr 下的格子元素：合并格在 XML 里本就是一个格子，不用再去重。"""
    for tc in tr.findall(qn("w:tc")):
        for p_el in tc.findall(qn("w:p")):
            replace_markers_in_paragraph(Paragraph(p_el, table), mapping)


def _keep_row_with_next(tr: CT_Row, table: Table) -> None:
    """整行设「与下段同页」：Word / WPS 里页底放不下时它和下一行一起翻页。"""
    for tc in tr.findall(qn("w:tc")):
        for p_el in tc.findall(qn("w:p")):
            Paragraph(p_el, table).paragraph_format.keep_with_next = True


def _keep_header_with_first_item(table: Table, tpl_idx: int) -> None:
    """表头几行跟第一条明细绑在一起：页底放不下第一条明细时表头跟着翻页，不孤零零留在上一页底。"""
    for row in table.rows[:tpl_idx]:
        _keep_row_with_next(row._tr, table)


def generate_position_catalog_list_sync(
    data: dict[str, Any],
    template_bytes: bytes | None = None,
) -> BytesIO:
    """同步生成岗位目录清单。data 含 department / position_name / training_category 和
    items（按清单顺序，每项含 sop_number / file_name）。

    没有明细时模板行留成一行空白行（调用方按口径提前拦下，这里只是兜底）。
    模板行定位不到一律 400（review 2nd-7）：不再只拦有明细的——空清单走这条兜底时会静默
    出一份只有表头的清单，且 {$index+1} 这类数字开头的标记新正则不清、会留成字面量。
    """
    raw = template_bytes or find_hr_template_bytes("position_catalog_list")
    doc = Document(BytesIO(raw))

    replace_markers(doc, {
        "{所属部门}": data.get("department") or "",
        "{岗位名称}": data.get("position_name") or "",
        "{培训类别}": data.get("training_category") or "",
    })

    items = list(data.get("items") or [])
    located = _find_template_row(doc)
    if located is None:
        # 模板行写在表格外（段落里）或没有：上传校验只查标记出现在全文，这里数据填不进去
        # ——静默返回只有表头的空清单会当正式文件打印出去（review 20）
        raise HTTPException(
            400, "模板里找不到明细模板行：请把 {SOP编号} / {文件名称} 标记放在表格的同一行里"
        )
    if not items:
        # API 层对空明细提前拦下、这里不可达；契约保持一致（review 2nd-7）：不留空行兜底——
        # 模板行不填的话 {$index+1} 这类符号开头的标记新正则不清、会留成字面量
        raise HTTPException(400, "清单没有明细，未生成")
    table, tpl_idx = located
    # 签署行在模板行之后：克隆出来的明细行都插在模板行后面，签署行始终排在最后
    _mark_header_rows_repeating(table, tpl_idx)
    _keep_header_with_first_item(table, tpl_idx)
    tpl_tr: CT_Row = table.rows[tpl_idx]._tr
    row_trs: list[CT_Row] = [tpl_tr]
    after_tr = tpl_tr
    for _ in items[1:]:
        new_tr = copy.deepcopy(tpl_tr)
        after_tr.addnext(new_tr)
        after_tr = new_tr
        row_trs.append(new_tr)
    for seq, (tr, item) in enumerate(zip(row_trs, items, strict=True), start=1):
        _fill_row(tr, table, _row_mapping(seq, item))
    # 最后一条明细和签署行绑在一起：签署行不孤零零落在新一页
    _keep_row_with_next(row_trs[-1], table)

    clear_unused_markers(doc)

    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
