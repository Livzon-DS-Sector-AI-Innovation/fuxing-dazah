"""现场问答/实操记录表的模板版式：考题表与得分表分成两张表、表头随页重复、两表之间分页。

业务背景（2026-12-17 用户）：记录表题目多、人数多时会翻页，翻过去的页上只有培训信息栏、没有
「考题」「得分情况」列头，现场只能对着没有列头的表填。让表头随页重复靠的是 Word 的行属性
「重复标题行」，它只对表格最顶部连续的行生效——一张表里夹在中间的「得分情况」列头重复不了，
所以默认模板拆成「考题表 + 得分表」两张，各带自己的表头，中间分页。生成器相应改成考题行、
受训人行各在自己所在的表里定位；用户自维护的单表模板（含模板没留空白行的）照常可用。
"""

from datetime import date
from io import BytesIO

import pytest
from docx import Document
from docx.oxml.ns import qn
from docx.table import Table

from app.modules.hr.service.qa_record_generator import generate_qa_record
from app.modules.hr.template_utils import find_hr_template_bytes

_TRAINING_DATE = date(2026, 12, 17)
_QUESTIONS = [
    {"file_no": "SOP.1", "question": "发现偏差第一步做什么", "answer": "立即上报", "score": 10},
    {"file_no": "SOP.2", "question": "记录写错怎么改", "answer": "划线签名并注明日期", "score": 10},
]
_FILLED_QUESTIONS = [
    ["1", "SOP.1", "发现偏差第一步做什么", "立即上报", "10"],
    ["2", "SOP.2", "记录写错怎么改", "划线签名并注明日期", "10"],
]
_NAMES = ["学员甲", "学员乙", "学员丙"]
_SCORES = [
    {
        "name": name,
        "result_text": "全对，所有题目回答正确",
        "assessed_date": _TRAINING_DATE,
        "total_score": 20,
    }
    for name in _NAMES
]
_FILLED_SCORES = [[name, "全对，所有题目回答正确", "2026.12.17", "20"] for name in _NAMES]


def _row_cells(table: Table, idx: int) -> list[str]:
    """表格第 idx 行的单元格文字，压掉合并格子产生的连续重复。"""
    cells: list[str] = []
    for cell in table.rows[idx].cells:
        if not cells or cells[-1] != cell.text:
            cells.append(cell.text)
    return cells


def _table_rows(table: Table) -> list[list[str]]:
    return [_row_cells(table, idx) for idx in range(len(table.rows))]


def _repeating_header_flags(table: Table) -> list[bool]:
    """表格逐行是否设了「重复标题行」。"""
    flags = []
    for row in table.rows:
        tr_pr = row._tr.trPr
        flags.append(tr_pr is not None and tr_pr.find(qn("w:tblHeader")) is not None)
    return flags


def _page_break_before_paragraphs(doc: Document) -> list:
    """正文里设了「段前分页」的段落。"""
    return doc.element.body.xpath("./w:p[w:pPr/w:pageBreakBefore]")


def _template(*tables: list[list[str]]) -> bytes:
    """按给定的几张表（每张表逐行逐格的文字）拼一份最小模板，表与表之间空一段。"""
    doc = Document()
    for rows in tables:
        table = doc.add_table(rows=len(rows), cols=len(rows[0]))
        for row, texts in zip(table.rows, rows):
            for cell, text in zip(row.cells, texts):
                cell.text = text
        doc.add_paragraph()
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _two_table_template() -> bytes:
    """两表模板：考题表与得分表各带自己的培训信息栏。"""
    return _template(
        [
            ["培训内容", "{培训内容}", "", "", ""],
            ["{$index+1}", "{文件编号}", "{题目}", "{正确答案}", "{分值}"],
        ],
        [
            ["培训内容", "{培训内容}", "", ""],
            ["姓名", "得分情况", "考核日期", "总分"],
            ["{姓名}", "{答题结果}", "{考核日期}", "{总分}"],
        ],
    )


def _single_table_template(*, spacer_row: bool) -> bytes:
    """单表模板（旧版式）：考题行、受训人行在同一张表里；spacer_row = 考题行后面留不留自带的空白行。"""
    rows = [
        ["培训内容", "{培训内容}", "", "", ""],
        ["{$index+1}", "{文件编号}", "{题目}", "{正确答案}", "{分值}"],
    ]
    if spacer_row:
        rows.append([""] * 5)
    rows.extend([
        ["姓名", "得分情况", "考核日期", "总分", ""],
        ["{姓名}", "{答题结果}", "{考核日期}", "{总分}", ""],
    ])
    return _template(rows)


class TestDefaultTemplateLayout:
    def test_default_template_splits_questions_and_scores_into_two_tables(self) -> None:
        """默认模板是「考题表 + 得分表」两张表，每张表顶部的培训信息栏和列头都是重复标题行。

        翻页后每页顶部要带列头，靠的是 Word 的「重复标题行」，而它只对表格最顶部连续的行生效：
        「得分情况」列头必须和考题列头分在两张表里各设各的。
        """
        doc = Document(BytesIO(find_hr_template_bytes("qa_record")))
        assert len(doc.tables) == 2
        question_table, score_table = doc.tables
        assert any("{题目}" in c.text for r in question_table.rows for c in r.cells)
        assert not any("{姓名}" in c.text for r in question_table.rows for c in r.cells)
        assert any("{姓名}" in c.text for r in score_table.rows for c in r.cells)
        assert "考题" in "".join(c.text for c in question_table.rows[4].cells)
        assert "得分情况" in "".join(c.text for c in score_table.rows[4].cells)
        # 顶部 5 行（信息栏 4 行 + 列头）重复；数据模板行、签字行不重复
        assert _repeating_header_flags(question_table) == [True] * 5 + [False]
        assert _repeating_header_flags(score_table) == [True] * 5 + [False] * 2

    def test_default_template_starts_scores_on_a_new_page(self) -> None:
        """默认模板在两张表之间分页：得分表固定另起一页，页眉的页码行带「/Pages」。

        分页用「段前分页」而不是分页符或分节符：考题表刚好排满一页时，后两种写法会把分页那段
        挤到下一页再断一次，多出一张空白页。
        """
        doc = Document(BytesIO(find_hr_template_bytes("qa_record")))
        break_paragraphs = _page_break_before_paragraphs(doc)
        assert len(break_paragraphs) == 1
        body = list(doc.element.body)
        assert [el.tag for el in body[:3]] == [qn("w:tbl"), qn("w:p"), qn("w:tbl")]
        assert body[1] is break_paragraphs[0]
        assert not doc.element.body.xpath(".//w:br[@w:type='page']")
        assert not doc.element.body.xpath("./w:p/w:pPr/w:sectPr")
        header_text = "\n".join(p.text for p in doc.sections[0].header.paragraphs)
        assert "共  页，第  页/Pages" in header_text


class TestGeneratorFollowsTheTemplateTables:
    def test_two_table_template_fills_scores_in_the_second_table(self) -> None:
        """两表模板：考题进第一张表、受训人进第二张表，两张表的培训信息栏都填上。

        以前生成器只在第一张表里找受训人行——用户把模板拆成「考题页 + 得分页」上传后，
        考题照出，得分表却一行学员都没有。
        """
        doc = Document(generate_qa_record(
            training_content="合规培训", training_date=_TRAINING_DATE, training_method="问答",
            training_department="甲部门", questions=_QUESTIONS, scores=_SCORES,
            template_bytes=_two_table_template(),
        ))
        assert len(doc.tables) == 2
        question_rows, score_rows = (_table_rows(t) for t in doc.tables)
        assert question_rows == [["培训内容", "合规培训", ""], *_FILLED_QUESTIONS]
        assert score_rows == [
            ["培训内容", "合规培训", ""],
            ["姓名", "得分情况", "考核日期", "总分"],
            *_FILLED_SCORES,
        ]

    def test_default_template_export_keeps_repeating_headers_and_page_break(self) -> None:
        """用默认模板出的记录表：表头行的「重复标题行」和两表之间的分页原样保留，导出不会把它们弄丢。"""
        doc = Document(generate_qa_record(questions=_QUESTIONS, trainee_names=_NAMES))
        question_table, score_table = doc.tables
        assert _repeating_header_flags(question_table) == [True] * 5 + [False] * 2
        assert _repeating_header_flags(score_table) == [True] * 5 + [False] * (len(score_table.rows) - 5)
        assert len(_page_break_before_paragraphs(doc)) == 1
        assert [_row_cells(score_table, i)[0] for i in range(5, len(score_table.rows) - 1)] == _NAMES

    @pytest.mark.parametrize("spacer_row", [True, False], ids=["考题行后留了空白行", "考题行后没留空白行"])
    def test_single_table_template_still_fills_both_sections(self, spacer_row: bool) -> None:
        """单表模板（考题行、受训人行在同一张表里）照常出表——已经上传过单表自定义版的人不受影响。

        模板在考题行后面留不留那张自带的空白行都行：留了的照旧删掉；没留的不能把紧跟其后的
        得分列头当成空白行删掉，受训人行也要在考题行增删之后重新定位。
        """
        doc = Document(generate_qa_record(
            training_content="合规培训", questions=_QUESTIONS, trainee_names=_NAMES,
            template_bytes=_single_table_template(spacer_row=spacer_row),
        ))
        assert len(doc.tables) == 1
        assert _table_rows(doc.tables[0]) == [
            ["培训内容", "合规培训", ""],
            *_FILLED_QUESTIONS,
            ["姓名", "得分情况", "考核日期", "总分", ""],
            *[[name, ""] for name in _NAMES],
        ]

    def test_single_table_without_spacer_keeps_trainees_when_no_questions(self) -> None:
        """没题目 + 单表模板没留空白行：补出来的 5 个空白手写行后面，得分列头和受训人行都要还在。"""
        doc = Document(generate_qa_record(
            trainee_names=_NAMES, template_bytes=_single_table_template(spacer_row=False),
        ))
        assert _table_rows(doc.tables[0]) == [
            ["培训内容", "—", ""],
            *([""] for _ in range(5)),
            ["姓名", "得分情况", "考核日期", "总分", ""],
            *[[name, ""] for name in _NAMES],
        ]

    def test_last_trainee_row_stays_with_signature_row(self) -> None:
        """最后一名受训人那一行设了「与下段同页」：人数刚好排到页底时，它和培训师签字行一起翻页，
        签字行不会单独落到下一页（其余受训人行不设，照常逐行续页）。"""
        doc = Document(generate_qa_record(questions=_QUESTIONS, trainee_names=_NAMES))
        trainee_and_signature_rows = doc.tables[1].rows[5:]

        def keeps_with_next(row) -> bool:
            return all(p.paragraph_format.keep_with_next for c in row.cells for p in c.paragraphs)

        assert [keeps_with_next(row) for row in trainee_and_signature_rows] == [False, False, True, False]

    def test_no_questions_keeps_handwriting_rows_and_still_lists_trainees(self) -> None:
        """用默认模板出没题目的记录表：考题表留 5 个空白手写行（整行留空），得分表的受训人照出
        一人一行，两张表都不留标记。"""
        doc = Document(generate_qa_record(training_content="合规培训", trainee_names=_NAMES))
        question_table, score_table = doc.tables
        assert len(question_table.rows) == 10  # 表头 5 行 + 5 个空白手写行
        assert all(c.text == "" for row in question_table.rows[5:] for c in row.cells)
        assert [_row_cells(score_table, i)[0] for i in range(5, len(score_table.rows) - 1)] == _NAMES
        assert not any("{" in c.text for t in doc.tables for row in t.rows for c in row.cells)
