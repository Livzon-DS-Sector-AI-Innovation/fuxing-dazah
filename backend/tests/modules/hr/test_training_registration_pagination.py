"""个人培训登记表导出的分页：每人一张表、一人一页，表与表之间不留空白页。

业务背景（2026-12-09）：按部门下载「个人培训登记表」，56 人的文件打印出来 111 页——
每份登记表后面跟着一页只有页眉的空白页。原因：登记表的表格排到页底，离下边距只剩十几磅；
表与表之间的分页符段落是默认字号的空行，对齐文档网格要占一整格（约 15.6 磅），页底放不下，
被挤到新的一页，分页符再把下一张表推到再下一页，中间就剩一页空白。

正文以表格收尾时 Word / WPS 打开会自己补一个默认字号的空段落，同样放不下会让文档末尾多一页
空白——只下载一个人（一页）的文件也会中招。

现在的口径：表间的分页符段落和表格后面的收尾空段落都压到 1 磅、不对齐文档网格。
"""

from io import BytesIO

from docx import Document
from docx.document import Document as DocumentObject
from docx.enum.text import WD_LINE_SPACING
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.paragraph import Paragraph

from app.modules.hr.service.training_registration_generator import (
    generate_training_registration_sync,
)

ONE_POINT_PARAGRAPHS = "表与表之间的分页符、表格后面的收尾空段落"


def _records(count: int) -> list[dict[str, str]]:
    return [{"姓名": f"登记人{idx:02d}", "体现部门": "甲部门"} for idx in range(1, count + 1)]


def _registration(count: int) -> DocumentObject:
    return Document(BytesIO(generate_training_registration_sync(_records(count)).getvalue()))


def _body_tags(doc: DocumentObject) -> list[str]:
    """正文顶层元素的标签序列（tbl / p / sectPr）。"""
    return [el.tag.rsplit("}", 1)[-1] for el in doc.element.body]


def _body_paragraphs(doc: DocumentObject) -> list[Paragraph]:
    return [Paragraph(el, doc) for el in doc.element.body if el.tag == qn("w:p")]


def _has_page_break(paragraph: Paragraph) -> bool:
    return any(br.get(qn("w:type")) == "page" for br in paragraph._p.iter(qn("w:br")))


def _assert_takes_no_room(paragraph: Paragraph) -> None:
    """段落实占高度 1 磅：段前段后 0、固定行距 1 磅、不对齐文档网格。"""
    assert paragraph.text == ""
    fmt = paragraph.paragraph_format
    assert fmt.space_before == Pt(0) and fmt.space_after == Pt(0)
    assert fmt.line_spacing == Pt(1) and fmt.line_spacing_rule == WD_LINE_SPACING.EXACTLY
    snap = paragraph._p.pPr.find(qn("w:snapToGrid")) if paragraph._p.pPr is not None else None
    assert snap is not None and snap.get(qn("w:val")) == "0"


class TestRegistrationPagination:
    def test_each_person_gets_own_table_and_page(self) -> None:
        """多人文件：每人一张表，表与表之间隔着且只隔着一个分页符段落，谁也不会跟别人挤在同一页。"""
        doc = _registration(3)

        assert _body_tags(doc) == ["tbl", "p", "tbl", "p", "tbl", "p", "sectPr"]
        breaks = [_has_page_break(p) for p in _body_paragraphs(doc)]
        assert breaks == [True, True, False]  # 最后一个是收尾空段落，不带分页符
        assert [table.cell(0, 1).text for table in doc.tables] == [
            "登记人01", "登记人02", "登记人03",
        ]

    def test_page_break_between_tables_takes_no_room(self) -> None:
        """表间的分页符段落压到 1 磅：登记表排到页底只剩十几磅也放得下，不会被挤到下一页留出空白页。"""
        doc = _registration(3)

        for paragraph in _body_paragraphs(doc)[:2]:
            assert _has_page_break(paragraph)
            _assert_takes_no_room(paragraph)

    def test_trailing_empty_paragraph_takes_no_room(self) -> None:
        """表格后面的收尾空段落压到 1 磅：正文以表格收尾时 Word / WPS 补的空段落不会把文档顶出一页空白。"""
        for count in (1, 3):
            doc = _registration(count)

            assert _body_tags(doc)[-3:] == ["tbl", "p", "sectPr"]
            _assert_takes_no_room(_body_paragraphs(doc)[-1])

    def test_single_person_file_has_no_page_break(self) -> None:
        """只下载一个人：正文只有一张表和一个收尾空段落，没有任何分页符，打印就是一页。"""
        doc = _registration(1)

        assert _body_tags(doc) == ["tbl", "p", "sectPr"]
        assert len(doc.tables) == 1
        assert not any(_has_page_break(p) for p in _body_paragraphs(doc))
