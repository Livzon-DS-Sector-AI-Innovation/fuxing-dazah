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


# ─── 正文叙述段重建（按小节标题定位，整段替换为台账真实数据生成的文本） ───
# 模板里找不到对应小节标题时静默跳过：旧模板/自定义模板只换数字标记，行为不变。

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

NARRATIVE_HEADINGS = ("一、概述", "二、培训详情及分析", "三、培训总结", "四、改进提升")
SECTION_KEYS = {
    "一、概述": "overview",
    "二、培训详情及分析": "detail",
    "三、培训总结": "summary",
    "四、改进提升": "improvement",
}


def _paragraph_text(el: Any) -> str:
    return "".join(t.text or "" for t in el.iter(f"{_W}t")).strip()


def _narrative_paragraph(ref_el: Any, text: str) -> Any:
    """克隆参考段落保留段落/字符样式，正文替换为单行文本。"""
    new_p = copy.deepcopy(ref_el)
    runs = new_p.findall(f"{_W}r")
    first_rpr = runs[0].find(f"{_W}rPr") if runs else None
    for r in runs:
        new_p.remove(r)
    run = new_p.makeelement(f"{_W}r", {})
    if first_rpr is not None:
        run.append(copy.deepcopy(first_rpr))
    t = new_p.makeelement(f"{_W}t", {})
    t.text = text
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    run.append(t)
    new_p.append(run)
    return new_p


def _rebuild_narrative(doc: DocumentObject, sections: dict[str, list[str]]) -> None:
    """按标题定位叙述段并用生成文本重建。

    「四、改进提升」删到含「提升计划」的段落为止——次年计划的模板原文保留给人手改。
    """
    if not sections:
        return
    body = doc.element.body
    heading_els: dict[str, Any] = {}
    for el in list(body):
        if not el.tag.endswith("}p"):
            continue
        text = _paragraph_text(el)
        for heading in NARRATIVE_HEADINGS:
            if text.startswith(heading) and heading not in heading_els:
                heading_els[heading] = el
    for heading in NARRATIVE_HEADINGS:
        lines = sections.get(SECTION_KEYS[heading])
        el = heading_els.get(heading)
        if el is None or not lines:
            continue
        to_remove: list[Any] = []
        cur = el.getnext()
        while cur is not None:
            tag = cur.tag
            if tag.endswith("}tbl") or tag.endswith("}sectPr"):
                break
            if tag.endswith("}p"):
                text = _paragraph_text(cur)
                if any(text.startswith(h) for h in NARRATIVE_HEADINGS):
                    break
                if heading == "四、改进提升" and "提升计划" in text:
                    break
                to_remove.append(cur)
            cur = cur.getnext()
        ref = to_remove[0] if to_remove else el
        anchor = el
        for line in lines:
            new_p = _narrative_paragraph(ref, line)
            anchor.addnext(new_p)
            anchor = new_p
        for old in to_remove:
            old.getparent().remove(old)


def generate_annual_summary_main_sync(
    data: dict[str, Any],
    template_bytes: bytes | None = None,
) -> BytesIO:
    """同步生成年度培训总结正文。data 键见 _mapping_main，值均为最终展示文本。"""
    raw = template_bytes or find_hr_template_bytes("annual_training_summary")
    doc = Document(BytesIO(raw))
    replace_markers(doc, _mapping_main(data))
    # 叙述段整段重建（service 层按台账真实数据生成传入）；空 dict = 旧调用方口径不变
    _rebuild_narrative(doc, data.get("narrative") or {})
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
