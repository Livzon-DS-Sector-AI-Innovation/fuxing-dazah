"""花名册导出的表尾签名栏（颁发人/编制人/审核人）恒定跟着表格，不可单独跨页。

业务背景（2026-12-24 用户要求）：花名册模板表尾带两行签名栏，数据行填满一页时 Word
会把签名栏单独挤到下一页——签名栏孤零零一页没法签字对照。修法与签到表「签字行跟
最后一名学员」（signin_document_generator）同模式：把最后一名员工行与签名行（除
最后一行）设「与下段同页」，页底放不下时它们整块翻页，签名栏永远贴着表格。
"""

from datetime import date
from io import BytesIO
from typing import Any

from docx import Document
from docx.oxml.ns import qn
from docx.shared import Pt

from app.modules.hr.service.roster_generator import generate_roster_sync
from app.modules.hr.service.training_template_store import default_template_bytes


def _row_keep_next_flags(row: Any) -> set[bool | None]:
    """这一行各段落「与下段同页」的取值集合。模板对多数段落显式写了 keepNext=false
    （WPS 出稿习惯），未绑定的行取值是 False/None，只有生成器绑定过的行才是 True。

    合并单元格会让同一格在 row.cells 里重复出现，取值集合天然去重，不影响断言。
    """
    return {p.paragraph_format.keep_with_next for cell in row.cells for p in cell.paragraphs}


def _is_bound(row: Any) -> bool:
    """这一行是否被生成器整行绑定（整行所有段落都是 True；部分 True 会两头都判失败）。"""
    return _row_keep_next_flags(row) == {True}


def _generate(rows_count: int, template_bytes: bytes | None = None) -> Any:
    """用默认模板生成 rows_count 人的花名册，返回第一张表的所有行。"""
    employees = [
        (f"签名栏绑定人{i}", "签名栏测试部", "男", "本科", date(2020, 1, 1), "在岗")
        for i in range(1, rows_count + 1)
    ]
    doc = generate_roster_sync(employees, "签名栏测试部", template_bytes=template_bytes)  # type: ignore[arg-type]
    return Document(doc).tables[0].rows


def test_signature_block_bound_to_last_employee_row() -> None:
    """测试目标：签名栏与表格恒定同页——最后一名员工行和签名行（除最后一行外）都设
    「与下段同页」，签名栏不会再被单独挤到一页；表头与前面的数据行不设（不把整张表
    粘成一块，避免花名册一页放不下时被整体推页留下大空白）。"""
    for count in (1, 3):
        rows = _generate(count)
        # 生成的表：row 0 表头、row 1..count 数据行、row count+1「颁发人」行、最后一行空白签字行
        assert "颁发人" in "".join(c.text for c in rows[-2].cells), f"人数 {count}"
        assert not _is_bound(rows[0]), f"表头不该绑定（人数 {count}）"
        for row in rows[1:count]:
            assert not _is_bound(row), f"前面的数据行不该绑定（人数 {count}）"
        assert _is_bound(rows[count]), f"最后一名员工行要跟签名栏绑在一起（人数 {count}）"
        assert _is_bound(rows[-2]), f"「颁发人」行要跟它下面的签字行绑在一起（人数 {count}）"
        assert not _is_bound(rows[-1]), f"签名栏最后一行不再绑，免得拖走表后空段落（人数 {count}）"


def test_template_without_signature_rows_binds_nothing() -> None:
    """测试目标：自定义模板数据行后面没有签名行时（有人上传过更简单的模板）不绑任何行——
    否则最后一名员工行会被表格后面的空段落拖到新的一页，孤零零一行反而更难看。"""
    doc = Document(BytesIO(default_template_bytes("roster")))
    table = doc.tables[0]
    # 默认模板表尾两行是签名栏：删掉，模拟一张没有签名行的自定义模板
    assert "颁发人" in "".join(c.text for c in table.rows[-2].cells)
    for _ in range(2):
        table._tbl.remove(table.rows[-1]._tr)
    trimmed = BytesIO()
    doc.save(trimmed)

    rows = _generate(2, template_bytes=trimmed.getvalue())
    for row in rows:
        assert not _is_bound(row)


def test_empty_paragraphs_after_table_are_collapsed() -> None:
    """测试目标：表格后面的空段落被压到 1 磅高且不按文档网格对齐——数据行+签名栏恰好
    排满一页时它们不再被顶到新的一页，导出多出一页只有页眉的空白页；自定义模板在表格
    后面留了有内容的段落（如落款说明）时原样保留，不压。"""
    buf = generate_roster_sync(
        [("压扁段人1", "压扁段测试部", "女", "本科", date(2020, 1, 1), "在岗"),
         ("压扁段人2", "压扁段测试部", "男", "本科", date(2020, 1, 1), "在岗")],
        "压扁段测试部",
    )
    doc = Document(buf)
    children = list(doc.element.body)
    after_table = children[children.index(doc.tables[0]._tbl) + 1:]
    paragraphs = [el for el in after_table if el.tag == qn("w:p")]
    # 默认模板表格后面是两个空段落，全部要压扁
    assert len(paragraphs) == 2
    for el in paragraphs:
        assert "".join(t.text or "" for t in el.iter(qn("w:t"))).strip() == ""
        p_pr = el.find(qn("w:pPr"))
        snap = p_pr.find(qn("w:snapToGrid"))
        assert snap is not None and snap.get(qn("w:val")) == "0"
        spacing = p_pr.find(qn("w:spacing"))
        assert spacing is not None
        assert spacing.get(qn("w:line")) == str(Pt(1).twips)  # 行距 1 磅
        # WPS 按行计的段前后距变体一并清零（模板第二段带着 afterLines=50）
        for attr in ("w:beforeLines", "w:afterLines"):
            assert spacing.get(qn(attr)) in (None, "0"), f"{attr} 要清零"

    # 自定义模板：表格后第一个段落有字、第二个空——只压空的那个
    custom = Document(BytesIO(default_template_bytes("roster")))
    # paragraphs 只列正文顶层段落：表后两个空段落就是最后两个，倒数第二个是表格后第一个
    custom.paragraphs[-2].text = "本表由培训系统导出"
    custom_buf = BytesIO()
    custom.save(custom_buf)
    doc2 = Document(generate_roster_sync(
        [("压扁段人3", "压扁段测试部", "女", "本科", date(2020, 1, 1), "在岗")],
        "压扁段测试部", template_bytes=custom_buf.getvalue(),
    ))
    children2 = list(doc2.element.body)
    after_table2 = children2[children2.index(doc2.tables[0]._tbl) + 1:]
    paras2 = [el for el in after_table2 if el.tag == qn("w:p")]
    assert len(paras2) == 2
    first_text = "".join(t.text or "" for t in paras2[0].iter(qn("w:t")))
    assert "本表由培训系统导出" in first_text, "有字的段落不压、文字要留着"
    first_snap = paras2[0].find(qn("w:pPr")).find(qn("w:snapToGrid"))
    assert first_snap is None or first_snap.get(qn("w:val")) != "0", "有字段落不该被压扁"
    second_snap = paras2[1].find(qn("w:pPr")).find(qn("w:snapToGrid"))
    assert second_snap is not None and second_snap.get(qn("w:val")) == "0", "空段落要压扁"
