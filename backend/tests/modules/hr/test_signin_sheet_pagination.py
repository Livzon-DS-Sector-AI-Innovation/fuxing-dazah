"""培训签到表导出的分页：一页写满后自动续页，不留空白页。

业务背景（2026-12-08）：QA 部 41 人的签到表导出来，每两页表格之间夹着一页空白。
原因有两层——
1. 生成器按「每页 15 人」拆成多张表，表与表之间隔着「模板尾部空段落 + 分页符段落」；
   这张表一页本来就排到页底（页眉约 5cm + 表头 6 行 + 15 人），页底放不下的空段落被挤到
   新的一页，分页符再把下一张表推到再下一页，中间就剩一页空白。
2. 替换标记时顺手给文档新建了模板里没有的空页脚，正文又被往上顶了一截，页面更容易排满。

现在的口径：所有人写在同一张表里，不写分页符，写满一页由 Word/WPS 自动续页；
签到行以上的行是表头，每页顶部重复；培训师签字行跟着最后一名学员。
"""

from datetime import date
from io import BytesIO
from typing import Any, TypedDict

from docx import Document
from docx.document import Document as DocumentObject
from docx.enum.text import WD_LINE_SPACING
from docx.oxml.ns import qn
from docx.shared import Pt
from httpx import AsyncClient

from app.modules.hr.docx_markers import clear_unused_markers, replace_markers
from app.modules.hr.schemas import TrainingSignInSheetInput
from app.modules.hr.service.signin_document_generator import (
    generate_training_sign_in_sheet,
)
from app.modules.hr.template_utils import find_hr_template_bytes

# 仓库默认模板：表头 5 行（培训目的行 2026-12-17 曾加入、12-25 已撤——模板本身没有这个项目）
# + 1 行签到模板行 + 1 行培训师签字行
HEADER_ROW_COUNT = 5


class _SheetPayload(TypedDict):
    """签到表导出入口共用的固定培训信息（逐键对应 TrainingSignInSheetInput 字段）。"""

    training_date: date
    department: str
    topic: str
    training_method: str


_SHEET_PAYLOAD: _SheetPayload = {
    "training_date": date(2026, 1, 4),
    "department": "质量保证部（QA部）",
    "topic": "内部程序——部门与岗位职责",
    "training_method": "自学",
}


def _names(count: int) -> list[str]:
    return [f"测试员{idx:02d}" for idx in range(1, count + 1)]


def _sheet(names: list[str], template_bytes: bytes | None = None) -> DocumentObject:
    """按模板出一份签到表；培训对象用真实的长写法（会折行），还原导出时页面的排满程度。"""
    return Document(generate_training_sign_in_sheet(
        TrainingSignInSheetInput(
            **_SHEET_PAYLOAD,
            employee_names=names,
            employee_departments={name: "质量保证部（QA部）" for name in names},
        ),
        template_bytes=template_bytes,
    ))


def _row_names(doc: DocumentObject, start: int, end: int) -> list[str]:
    """表格第 start..end 行第一格的文字。"""
    return [row.cells[0].text for row in doc.tables[0].rows[start:end]]


def _has_repeat_header(row: Any) -> bool:
    tr_pr = row._tr.trPr
    return tr_pr is not None and tr_pr.find(qn("w:tblHeader")) is not None


def _page_breaks(doc: DocumentObject) -> int:
    return len([br for br in doc.element.body.iter(qn("w:br")) if br.get(qn("w:type")) == "page"])


def _part_names(doc: DocumentObject, prefix: str) -> list[str]:
    """包里所有页眉（header）或页脚（footer）部件的文件名。"""
    return sorted(
        str(part.partname) for part in doc.part.package.iter_parts()
        if str(part.partname).startswith(f"/word/{prefix}")
    )


def _sect_pr(doc: DocumentObject) -> Any:
    """正文末尾的分节属性元素。"""
    return doc.element.body.find(qn("w:sectPr"))


class TestSigninSheetFlowsAcrossPages:
    def test_everyone_is_in_one_table_without_page_breaks(self) -> None:
        """超过一页的人数（41 人）导出后只有一张表、没有分页符：41 人按顺序各一行，培训师签字行在最后。

        以前按每页 15 人拆成三张表、表间插分页符：页底放不下的空段落被挤到新的一页，
        分页符又把下一张表再推一页，中间留下一页空白。
        """
        names = _names(41)
        doc = _sheet(names)

        assert len(doc.tables) == 1
        assert _page_breaks(doc) == 0
        rows = doc.tables[0].rows
        assert len(rows) == HEADER_ROW_COUNT + 41 + 1
        assert _row_names(doc, HEADER_ROW_COUNT, HEADER_ROW_COUNT + 41) == names
        assert "培训师" in rows[-1].cells[0].text
        # 正文只剩「表格 + 表后段落 + 分节属性」，表后不再夹着分页符段落
        assert [child.tag for child in doc.element.body] == [qn("w:tbl"), qn("w:p"), qn("w:sectPr")]

    def test_few_people_fit_on_one_page_unchanged(self) -> None:
        """人数不满一页（3 人）：表头 5 行 + 3 行签到 + 签字行，培训信息照常填入——改分页不影响小名单。"""
        doc = _sheet(["甲", "乙", "丙"])
        rows = doc.tables[0].rows

        assert len(rows) == HEADER_ROW_COUNT + 3 + 1
        assert _row_names(doc, HEADER_ROW_COUNT, HEADER_ROW_COUNT + 3) == ["甲", "乙", "丙"]
        assert "内部程序——部门与岗位职责" in rows[0].cells[1].text
        assert "自学" in rows[1].cells[3].text
        assert _page_breaks(doc) == 0

    def test_no_people_leaves_header_and_trainer_row_only(self) -> None:
        """没选人就导出：不留空白签到行，表头和培训师签字行还在，同样不出分页符。"""
        doc = _sheet([])
        rows = doc.tables[0].rows

        assert len(rows) == HEADER_ROW_COUNT + 1
        assert "培训师" in rows[-1].cells[0].text
        assert _page_breaks(doc) == 0

    def test_header_rows_repeat_on_every_page(self) -> None:
        """签到行以上的培训信息行是「标题行重复」：自动续页后每页顶部都看得到是哪场培训。"""
        doc = _sheet(_names(41))
        rows = doc.tables[0].rows

        assert all(_has_repeat_header(row) for row in rows[:HEADER_ROW_COUNT])
        assert not any(_has_repeat_header(row) for row in rows[HEADER_ROW_COUNT:])

    def test_header_rows_repeat_even_if_template_forgets_to_mark_them(self) -> None:
        """用户自己维护的模板没勾「标题行重复」：导出时补上，续页不能只剩姓名和签名栏。"""
        template = Document(BytesIO(find_hr_template_bytes("training_signin_sheet")))
        for row in template.tables[0].rows:
            tr_pr = row._tr.trPr
            if tr_pr is not None:
                for marked in tr_pr.findall(qn("w:tblHeader")):
                    tr_pr.remove(marked)
        buf = BytesIO()
        template.save(buf)

        doc = _sheet(_names(20), template_bytes=buf.getvalue())
        rows = doc.tables[0].rows

        assert all(_has_repeat_header(row) for row in rows[:HEADER_ROW_COUNT])
        assert not any(_has_repeat_header(row) for row in rows[HEADER_ROW_COUNT:])

    def test_trainer_row_is_kept_with_last_employee(self) -> None:
        """最后一名学员那一行设了「与下段同页」：页底只剩一行位置时，签字行跟着这名学员一起翻页，不单独占一页。"""
        doc = _sheet(_names(41))
        before_last, last_employee, trainer = doc.tables[0].rows[-3:]

        assert all(p.paragraph_format.keep_with_next for cell in last_employee.cells for p in cell.paragraphs)
        assert not any(p.paragraph_format.keep_with_next for cell in before_last.cells for p in cell.paragraphs)
        assert "培训师" in trainer.cells[0].text

    def test_empty_paragraph_after_table_takes_no_room(self) -> None:
        """表后面的空段落压到 1 磅：表格排到页底时不会被这行看不见的空行顶出一页空白。"""
        doc = _sheet(_names(41))
        tail = doc.paragraphs[-1]
        p_pr = tail._p.pPr
        assert p_pr is not None
        snap = p_pr.find(qn("w:snapToGrid"))

        assert tail.text == ""
        assert tail.paragraph_format.line_spacing == Pt(1)
        assert tail.paragraph_format.line_spacing_rule == WD_LINE_SPACING.EXACTLY
        assert snap is not None and snap.get(qn("w:val")) == "0"

    def test_template_without_footer_stays_without_footer(self) -> None:
        """默认模板只有页眉、没有页脚：导出不能凭空多出页脚（空页脚会把正文往上顶）。

        页眉的「第/共」页码栏保留但留空（员工手写）：{页码} {总页数} 清成空白，
        不生成 Word 页码域，也不把标记字面量留在导出文件里。
        """
        doc = _sheet(_names(41))
        sect_pr = _sect_pr(doc)

        assert _part_names(doc, "header") == ["/word/header1.xml"]
        assert _part_names(doc, "footer") == []
        assert [ref.get(qn("w:type")) for ref in sect_pr.findall(qn("w:headerReference"))] == ["default"]
        assert sect_pr.findall(qn("w:footerReference")) == []
        header = doc.sections[0].header
        header_xml = header._element.xml
        assert 'w:instr=" PAGE "' not in header_xml and 'w:instr=" NUMPAGES "' not in header_xml
        header_text = "\n".join(p.text for p in header.paragraphs)
        assert "第   页/page" in header_text and "共   页/in total" in header_text
        assert "{页码}" not in header_text and "{总页数}" not in header_text


class TestMarkerReplacementDoesNotInventHeaders:
    def test_document_without_header_or_footer_gains_none(self) -> None:
        """替换/清理标记只读模板已有的页眉页脚：没有页眉页脚的文档处理完不能多出这些部件。"""
        doc = Document()
        doc.add_paragraph("培训内容：{培训内容}")
        replace_markers(doc, {"{培训内容}": "岗位职责"})
        clear_unused_markers(doc)
        sect_pr = _sect_pr(doc)

        assert doc.paragraphs[0].text == "培训内容：岗位职责"
        assert _part_names(doc, "header") == []
        assert _part_names(doc, "footer") == []
        assert sect_pr.findall(qn("w:headerReference")) == []
        assert sect_pr.findall(qn("w:footerReference")) == []

    def test_markers_in_an_existing_header_are_still_replaced(self) -> None:
        """模板已有的页眉里的标记照常替换——不再凭空新建部件，但不能漏掉已有的页眉。"""
        doc = Document()
        doc.sections[0].header.paragraphs[0].add_run("第{页码}页")
        doc.add_paragraph("{培训内容}")
        replace_markers(doc, {"{页码}": "3", "{培训内容}": "岗位职责"})

        assert doc.sections[0].header.paragraphs[0].text == "第3页"
        assert doc.paragraphs[0].text == "岗位职责"
        assert _part_names(doc, "header") == ["/word/header1.xml"]
        assert _part_names(doc, "footer") == []


class TestSignInSheetEndpoint:
    async def test_export_returns_one_flowing_table(self, client: AsyncClient) -> None:
        """通知页「导出签到表」接口：41 人导出的文件是一张会自动续页的表（表头重复、没有分页符）。"""
        names = _names(41)
        res = await client.post("/api/v1/hr/training-sign-in-sheet", json={
            "training_date": "2026-01-04", "department": "质量保证部（QA部）",
            "topic": "内部程序——部门与岗位职责", "training_method": "自学",
            "employee_names": names,
            "employee_departments": {name: "质量保证部（QA部）" for name in names},
        })

        assert res.status_code == 200, res.text
        doc = Document(BytesIO(res.content))
        rows = doc.tables[0].rows
        assert len(doc.tables) == 1
        assert _page_breaks(doc) == 0
        # 库里可能存着用户上传的自定义模板（表头行数与仓库默认不一致）：表头行数
        # 按文档里第一个签到行（姓名行）动态取，仓库默认模板和自定义模板都能对上
        header_count = next(
            i for i, row in enumerate(rows) if row.cells[0].text.startswith("姓名")
        ) + 1
        assert len(rows) == header_count + 41 + 1
        assert all(_has_repeat_header(row) for row in rows[:header_count])
        assert _part_names(doc, "footer") == []
