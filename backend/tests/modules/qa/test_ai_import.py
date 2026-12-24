"""QA 标准文件 AI 导入测试：docx 直读、质量标准的确定性复判、预览 / 确认 / 结构化数据接口。

纯逻辑部分（docx 渲染、build_specification）用现搭的小 docx，不打模型也不碰库。
接口部分把模型提取打成桩（extract_structured），文件存储打到内存，整条用例在一个
最终回滚的会话里完成——模型输出本身的质量靠真实样本实测保证，这里验证的是
骨架与确定性规则。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from docx import Document as DocxDocument
from docx.oxml import parse_xml
from docx.shared import Inches
from docx.table import _Cell
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import AppException
from app.main import app as fastapi_app
from app.modules.qa import file_service
from app.modules.qa.models import Document, DocumentType, DocumentVersion
from app.modules.qa.permissions import PERMISSIONS
from app.modules.qa.repository import get_document_by_no
from app.modules.qa.schemas import AiImportConfirm
from app.modules.qa.service import ai_import, specification_extract
from app.modules.qa.service.coa import ai_parse as coa_ai_parse
from app.modules.qa.service.docx_text import iter_table_rows, render_docx_text
from app.platform.identity.deps import get_current_user
from app.platform.identity.models import User
from tests.conftest import _test_session_factory

BASE = "/api/v1/qa"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
FILE_NO = "SOP.02.3205.010"
TITLE = "盐酸万古霉素（冻干粉）内控质量标准-USP"
ALL_PERMS = {perm.code for perm in PERMISSIONS}

pytestmark = pytest.mark.anyio

_OMML = (
    '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    "<m:r><m:t>{text}</m:t></m:r></m:oMath>"
)


# ───────────────────────── 现搭一份质量标准 docx ─────────────────────────


def _set_cell(cell: _Cell, value: str) -> None:
    """单元格写多段文字（按 \\n 分段），对应原文里一格多行。"""
    parts = value.split("\n")
    cell.paragraphs[0].text = parts[0]
    for part in parts[1:]:
        cell.add_paragraph(part)


def _set_formula(cell: _Cell, text: str) -> None:
    """单元格里的文字以公式对象（OMML）嵌入，限度在原文里常是这种写法。"""
    cell.paragraphs[0].text = ""
    cell.paragraphs[0]._p.append(parse_xml(_OMML.format(text=text)))


def _build_document(
    *,
    file_no: str = FILE_NO,
    title: str = TITLE,
    effective: str = "2026年03月05日",
) -> DocxDocument:
    """照真实版式搭一份小质量标准：页眉文件头表、文件历史表、项目表。

    项目表是 5 列表头 + 6 格数据行（大类与项目拆两列时多一格），大类纵向合并，
    备注行整行合并——与公司质量标准模板的版式一致。
    """
    doc = DocxDocument()
    header = doc.sections[0].header
    header.paragraphs[
        0
    ].text = f"{title} In-house Specification of Vancomycin Hydrochloride-Lyophilized"
    info = header.add_table(rows=2, cols=4, width=Inches(6))
    _set_cell(info.cell(0, 0), "文件编号")
    _set_cell(info.cell(0, 1), file_no)
    _set_cell(info.cell(0, 2), "生效日期")
    _set_cell(info.cell(0, 3), effective)
    _set_cell(info.cell(1, 0), "颁发部门")
    _set_cell(info.cell(1, 1), "质量保证部")
    _set_cell(info.cell(1, 2), "页 号")
    _set_cell(info.cell(1, 3), "1/3")

    history = doc.add_table(rows=3, cols=3)
    for row, values in enumerate(
        [
            ["版本号", "日期", "变更说明"],
            ["009", "2024-05-01", "修订"],
            ["010", "2026-03-05", "新增吸光度项目"],
        ]
    ):
        for col, value in enumerate(values):
            _set_cell(history.cell(row, col), value)

    doc.add_paragraph("通用名：盐酸万古霉素")
    doc.add_paragraph("CAS号：1404-90-6")

    table = doc.add_table(rows=7, cols=6)
    _set_cell(table.cell(0, 0), "序号")
    _set_cell(table.cell(0, 1).merge(table.cell(0, 2)), "检验项目Test items")
    _set_cell(table.cell(0, 3), "合格标准Specifications")
    _set_cell(table.cell(0, 4), "检验方法 / Test method")
    _set_cell(table.cell(0, 5), "方法来源 / Analytical method source")
    data_rows = [
        [
            "1",
            "性状 / Characters",
            "外观 / Appearance",
            "白色粉末。 / White powder.",
            "SOP.03.5214",
            "内部 / In-house",
        ],
        [
            "1",
            "",
            "溶解度* / Solubility*",
            "易溶于水，不溶于乙醚和氯仿。 / Freely soluble in water",
            "SOP.03.5214",
            "USP-NF",
        ],
        [
            "2",
            "鉴别 / Identification",
            "氯化物鉴别 / Chlorides identification",
            "呈氯化物鉴别反应。",
            "SOP.03.5215",
            "Ph.Eur.(2.3.1)",
        ],
    ]
    for row, values in enumerate(data_rows, start=1):
        for col, value in enumerate(values):
            _set_cell(table.cell(row, col), value)
    # 「性状」大类纵向合并：续行与首行并成一格，读出来每一行都带大类
    table.cell(1, 1).merge(table.cell(2, 1))
    # 没有大类的行只有 5 格：检验项目两列横向合并；限度以公式对象嵌入
    _set_cell(table.cell(4, 1).merge(table.cell(4, 2)), "吸光度 / Absorbance (370nm)")
    for col, value in enumerate(["3", "", "", "", "SOP.03.5217", "Ph.Eur. (2.2.25)"]):
        if value:
            _set_cell(table.cell(4, col), value)
    _set_formula(table.cell(4, 3), "≤0.10")
    _set_cell(table.cell(5, 1).merge(table.cell(5, 2)), "pH")
    for col, value in enumerate(["4", "", "", "2.5～4.5", "SOP.03.5218", "USP<791>"]):
        if value and col not in (1, 2):
            _set_cell(table.cell(5, col), value)
    _set_cell(
        table.cell(6, 0).merge(table.cell(6, 5)),
        "备注：加“*”项目每年只需检测1个批次。",
    )
    return doc


def _build_docx(**kwargs: Any) -> bytes:
    return _to_bytes(_build_document(**kwargs))


def _to_bytes(doc: DocxDocument) -> bytes:
    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


_DOCX = _build_docx()
_TEXT = render_docx_text(_DOCX)


def _payload(**overrides: Any) -> dict[str, Any]:
    """与上面那份 docx 对应的模型输出（人工照着原文写的「标准答案」）。"""
    payload: dict[str, Any] = {
        "file_no": FILE_NO,
        "version": "010",
        "title": TITLE,
        "title_en": "In-house Specification of Vancomycin Hydrochloride-Lyophilized",
        "effective_date": "2026-03-05",
        "issuing_department": "质量保证部",
        "is_draft": False,
        "history_last_version": "010",
        "product": {
            "generic_name": "盐酸万古霉素",
            "cas_no": "1404-90-6",
            "product_codes": ["30204"],
            "product_symbols": ["HAF"],
        },
        "remark": "备注：加“*”项目每年只需检测1个批次。",
        "items": [
            {
                "seq": "1",
                "name_cn": "外观",
                "name_en": "Appearance",
                "method_code": "SOP.03.5214",
                "method_source": "内部 / In-house",
            },
            {
                "seq": "1",
                "name_cn": "溶解度*",
                "name_en": "Solubility*",
                "method_code": "SOP.03.5214",
                "method_source": "USP-NF",
            },
            {
                "seq": "2",
                "name_cn": "氯化物鉴别",
                "name_en": "Chlorides identification",
                "method_code": "SOP.03.5215",
                "method_source": "Ph.Eur.(2.3.1)",
            },
            {
                "seq": "3",
                "name_cn": "吸光度(370nm)",
                "name_en": "Absorbance (370nm)",
                "method_code": "sop.03.5217",
                "method_source": "Ph.Eur. (2.2.25)",
            },
            {
                "seq": "4",
                "name_cn": "pH",
                "name_en": None,
                "method_code": "SOP.03.5218",
                "method_source": "USP<791>",
            },
        ],
    }
    payload.update(overrides)
    return payload


# ───────────────────────── docx 直读 ─────────────────────────


def test_render_reads_header_table_body_tables_and_paragraphs() -> None:
    """页眉里的文件头表、正文的文件历史表和项目表、段落都能读出来，各带可解析的前缀。

    文件编号、生效日期只印在页眉——版面识别类 OCR 普遍把页眉当噪声丢掉，
    直读必须能拿到，否则「自动确认文件编号」无从谈起。
    """
    lines = _TEXT.splitlines()
    assert (
        "页眉表1 第1行: 文件编号 | SOP.02.3205.010 | 生效日期 | 2026年03月05日" in lines
    )
    assert "页眉表1 第2行: 颁发部门 | 质量保证部 | 页 号 | 1/3" in lines
    assert "表1 第3行: 010 | 2026-03-05 | 新增吸光度项目" in lines
    assert "通用名：盐酸万古霉素" in lines
    assert "CAS号：1404-90-6" in lines
    assert lines.index("通用名：盐酸万古霉素") > lines.index(
        "表1 第3行: 010 | 2026-03-05 | 新增吸光度项目"
    )


def test_render_repeats_merged_cells_and_keeps_row_shape() -> None:
    """纵向合并的单元格（共用的大类、多个项目共用的检验方法编号）在每一行重复出现；
    横向合并的表头 / 整行备注按格去重。

    一条表格行输出一条、每行自带合并格的内容，模型才不必自己推断合并单元格的归属。
    """
    rows = [row for row in iter_table_rows(_TEXT) if row[:2] == ("表", 2)]
    assert [len(row[3]) for row in rows] == [5, 6, 6, 6, 5, 5, 1]
    assert rows[1][3] == [
        "1",
        "性状 / Characters",
        "外观 / Appearance",
        "白色粉末。 / White powder.",
        "SOP.03.5214",
        "内部 / In-house",
    ]
    assert rows[2][3][1] == "性状 / Characters"
    assert rows[4][3] == [
        "3",
        "吸光度 / Absorbance (370nm)",
        "≤0.10",
        "SOP.03.5217",
        "Ph.Eur. (2.2.25)",
    ]
    assert rows[6][3] == ["备注：加“*”项目每年只需检测1个批次。"]


def test_render_reads_formula_text_and_dedupes_shared_headers() -> None:
    """公式对象里的文字（≤0.10 这类限度）当普通文字读出；多节共用同一页眉时只出一遍。"""
    assert (
        "表2 第5行: 3 | 吸光度 / Absorbance (370nm) | ≤0.10 | SOP.03.5217 | Ph.Eur. (2.2.25)"
        in _TEXT
    )
    assert _TEXT.count("页眉表1 第1行") == 1

    # 新节默认沿用上一节的页眉：同一份文件头不能因为多了一节就输出两遍
    shared = _build_document()
    shared.add_section()
    assert render_docx_text(_to_bytes(shared)).count("页眉表1 第1行") == 1

    # 某一节换了自己的页眉：各出各的
    own = _build_document()
    own.add_section()
    second = own.sections[1].header
    second.is_linked_to_previous = False
    second.paragraphs[0].text = "第二节页眉"
    multi = render_docx_text(_to_bytes(own))
    assert multi.count("页眉表1 第1行") == 1
    assert "第二节页眉" in multi


# ───────────────────────── 质量标准的确定性复判 ─────────────────────────


def test_build_anchors_file_number_and_splits_version() -> None:
    """文件编号以原文「文件编号」标签后的为准：模型给错时纠正并提示；台账编号与版本号拆开。"""
    structure, flags, row_flags, reject = specification_extract.build_specification(
        _payload(file_no="SOP.03.5214"), _TEXT
    )
    info = structure["file"]
    assert (info["document_no"], info["document_no_full"], info["version"]) == (
        "SOP.02.3205",
        "SOP.02.3205.010",
        "010",
    )
    assert info["effective_date"] == "2026-03-05"
    assert info["issuing_department"] == "质量保证部"
    assert structure["product"]["product_codes"] == ["30204"]
    assert any("SOP.02.3205.010" in flag and "SOP.03.5214" in flag for flag in flags)
    assert reject is None
    assert row_flags == {}


def test_build_strips_the_remark_label() -> None:
    """备注行行首的「备注：」是表格标签，界面显示时自己会加；模型把它抄进正文时去掉，
    免得页面上出现「备注：备注：…」。正文里出现的「备注」不动。"""
    structure, _, _, _ = specification_extract.build_specification(_payload(), _TEXT)
    assert structure["file"]["remark"] == "加“*”项目每年只需检测1个批次。"

    plain = specification_extract.build_specification(
        _payload(remark="加“*”项目每年只需检测1个批次。"), _TEXT
    )[0]
    assert plain["file"]["remark"] == "加“*”项目每年只需检测1个批次。"

    for label_only in ("备注", "备注：", "备注: "):
        only_label = specification_extract.build_specification(
            _payload(remark=label_only), _TEXT
        )[0]
        assert only_label["file"]["remark"] is None

    inner = specification_extract.build_specification(
        _payload(remark="（1）见备注（2）加“*”项目"), _TEXT
    )[0]
    assert inner["file"]["remark"] == "（1）见备注（2）加“*”项目"


def test_build_keeps_asterisks_and_drops_category_and_spec() -> None:
    """项目名尾部星号照抄保留；行里只有项目名和方法，方法编号转大写。

    大类、合格标准不进结构：模型照旧把它们带出来也不落库。
    """
    payload = _payload()
    payload["items"][0].update(
        group_cn="性状",
        group_en="Characters",
        spec_cn="白色粉末。",
        spec_en="White powder.",
    )
    structure, flags, _, _ = specification_extract.build_specification(payload, _TEXT)
    assert flags == []
    items = {item["name_cn"]: item for item in structure["items"]}
    assert list(items) == ["外观", "溶解度*", "氯化物鉴别", "吸光度(370nm)", "pH"]
    assert items["溶解度*"]["method_code"] == "SOP.03.5214"
    assert items["吸光度(370nm)"]["method_code"] == "SOP.03.5217"
    assert set(items["外观"]) == {
        "row_no",
        "seq",
        "name_cn",
        "name_en",
        "method_code",
        "method_source",
    }
    assert items["外观"]["name_en"] == "Appearance"
    assert items["氯化物鉴别"]["seq"] == "2"


def test_build_rejects_drafts_by_prefix_title_or_blank_effective_date() -> None:
    """草案不进台账：编号带 (CA)、标题含「草案」、生效日期未填写，任一命中即拒收并说明原因。"""
    ca_text = render_docx_text(_build_docx(file_no="(CA)SOP.02.3205.011"))
    structure, _, _, reject = specification_extract.build_specification(
        _payload(), ca_text
    )
    assert reject is not None and "(CA)" in reject
    assert structure["file"]["document_no"] == "SOP.02.3205"
    assert structure["file"]["version"] == "011"

    _, _, _, reject = specification_extract.build_specification(
        _payload(title="盐酸万古霉素内控质量标准-草案"), _TEXT
    )
    assert reject is not None and "草案" in reject

    blank_text = render_docx_text(_build_docx(effective="——"))
    _, _, _, reject = specification_extract.build_specification(_payload(), blank_text)
    assert reject is not None and "生效日期未填写" in reject


def test_draft_prefix_requires_parenthesized_ca_and_is_not_checked_on_title() -> None:
    """草案前缀只认真正带括号的 (CA)，合法 CA 编号与 Calcium 开头标题都不能被拒收。"""
    _, _, _, reject = specification_extract.build_specification(
        _payload(title="Calcium Carbonate 内控质量标准"), _TEXT
    )
    assert reject is None

    ca_text = render_docx_text(_build_docx(file_no="CA.02.3205.010"))
    structure, _, _, reject = specification_extract.build_specification(
        _payload(file_no="CA.02.3205.010"), ca_text
    )
    assert reject is None
    assert structure["file"]["document_no"] == "CA.02.3205"


def test_build_flags_review_points_without_blocking() -> None:
    """版本号与文件历史表不一致、漏行、项目名被改写只提示不拦截：核对界面据此标黄。"""
    new_text = render_docx_text(_build_docx(file_no="SOP.02.3205.011"))
    _, flags, _, reject = specification_extract.build_specification(
        _payload(), new_text
    )
    assert reject is None
    assert any("011" in flag and "010" in flag for flag in flags)

    missing = _payload()
    missing["items"] = missing["items"][:3]
    _, flags, _, _ = specification_extract.build_specification(missing, _TEXT)
    assert any("共 5 行，提取到 3 条" in flag for flag in flags)
    assert any("SOP.03.5217" in flag and "SOP.03.5218" in flag for flag in flags)

    renamed = _payload()
    renamed["items"][0]["name_cn"] = "根本不存在的项目"
    _, flags, _, _ = specification_extract.build_specification(renamed, _TEXT)
    assert any("根本不存在的项目" in flag for flag in flags)


def test_build_flags_rows_whose_name_left_its_column() -> None:
    """列对齐复判：模型把大类当项目名、项目名挤进合格标准时，只有受影响的行标出串列。"""
    shifted = _payload()
    # 第 3 行：大类「鉴别」被当成项目名（它是「氯化物鉴别」的一部分，光查包含拦不住）
    shifted["items"][2].update(name_cn="鉴别", name_en="Identification")
    structure, flags, row_flags, _ = specification_extract.build_specification(
        shifted, _TEXT
    )
    assert "串列" in row_flags[3]
    assert set(row_flags) == {3}
    assert structure["items"][2]["name_cn"] == "鉴别"  # 只提示，不改模型给的值
    assert not any("在原文里找不到" in flag for flag in flags)


def test_build_tolerates_reordered_and_empty_payloads() -> None:
    """空载荷、非字典条目不报错：产出空结构、文件编号为空，由人工在核对界面补。"""
    structure, flags, row_flags, reject = specification_extract.build_specification(
        {}, _TEXT
    )
    # 模型什么都没给：文件编号仍由原文「文件编号」标签兜住，项目为空交人工补
    assert structure["items"] == []
    assert structure["file"]["document_no"] == "SOP.02.3205"
    assert reject is None and row_flags == {}
    assert any("共 5 行，提取到 0 条" in flag for flag in flags)

    junk = _payload(items=[{"name_cn": "外观"}, "not-a-dict", {"method_code": None}])
    structure, _, row_flags, _ = specification_extract.build_specification(junk, _TEXT)
    assert [item["name_cn"] for item in structure["items"]] == ["外观"]
    # 行数对不上就不逐行核对（配对不可靠），只留行数对账的提示
    assert row_flags == {}


def test_build_flags_method_code_format_and_presence() -> None:
    """方法编号不像 SOP 编号写法、或在原文里找不到，对应行单独提示。"""
    payload = _payload()
    payload["items"][0]["method_code"] = "5214"
    payload["items"][1]["method_code"] = "SOP.03.9999"
    _, _, row_flags, _ = specification_extract.build_specification(payload, _TEXT)
    assert "不像" in row_flags[1]
    assert "找不到" in row_flags[2]


def test_build_fills_code_only_names_and_keeps_trailing_stars() -> None:
    """项目名只有英文或代号、中英文名尾部星号不一致时由复判兜住，不指望模型每次都稳定。

    真实样本（微粉版）里模型把 RS1、D10 这类行的中文位留空；星号是脚注标记，用户要求必须带到。
    """

    def build(
        items: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[str], dict[int, str]]:
        payload = _payload()
        payload["items"] = items
        structure, flags, row_flags, _ = specification_extract.build_specification(
            payload, _TEXT
        )
        return structure["items"], flags, row_flags

    base = _payload()["items"]

    # 原文这一格只有代号（第 5 行「pH」）、模型把中文位留空：补同一个名字，不提示
    rows, flags, row_flags = build(
        [
            *base[:4],
            {
                "seq": "4",
                "name_cn": None,
                "name_en": "pH",
                "method_code": "SOP.03.5218",
            },
        ]
    )
    assert (rows[4]["name_cn"], rows[4]["name_en"]) == ("pH", "pH")
    assert flags == [] and row_flags == {}

    # 原文这一格有中文（第 4 行「吸光度 / Absorbance (370nm)」）而模型没取到：
    # 不能拿英文名冒充中文名，标出来让人补
    blank_cn = {"seq": "3", "name_cn": None, "method_code": "SOP.03.5217"}
    rows, _, row_flags = build(
        [*base[:3], {**blank_cn, "name_en": "Absorbance (370nm)"}, base[4]]
    )
    assert rows[3]["name_cn"] is None and "没取到中文项目名" in row_flags[4]

    # 中文被放进了英文名 / 两个名字都没取到：行留着（有方法编号），但标出来让人补
    rows, _, row_flags = build([*base[:3], {**blank_cn, "name_en": "吸光度"}, base[4]])
    assert rows[3]["name_cn"] is None and "没取到中文项目名" in row_flags[4]
    rows, _, row_flags = build([*base[:3], {**blank_cn, "name_en": None}, base[4]])
    assert "没取到项目名" in row_flags[4]

    # 行数对不上、定位不到原文那一格：退回按英文名判断，英文名里没有汉字就补；
    # 行数对账照常提示
    rows, flags, row_flags = build(
        [*base[:3], {**blank_cn, "name_en": "Absorbance (370nm)"}]
    )
    assert rows[3]["name_cn"] == "Absorbance (370nm)"
    assert any("共 5 行，提取到 4 条" in flag for flag in flags)
    assert not any("没取到" in message for message in row_flags.values())

    # 只有英文名、没有方法编号的条目也是一行
    rows, _, _ = build([*base, {"name_cn": None, "name_en": "Extra"}])
    assert len(rows) == 6 and rows[5]["name_cn"] == "Extra"

    # 尾部星号一边漏了照另一边补（原文里确实有带星号的写法才补）
    payload = _payload()
    payload["items"][1] = {
        "name_cn": "溶解度*",
        "name_en": "Solubility",
        "method_code": "SOP.03.5214",
    }
    item = specification_extract.build_specification(payload, _TEXT)[0]["items"][1]
    assert (item["name_cn"], item["name_en"]) == ("溶解度*", "Solubility*")
    payload["items"][1] = {
        "name_cn": "溶解度",
        "name_en": "Solubility*",
        "method_code": "SOP.03.5214",
    }
    item = specification_extract.build_specification(payload, _TEXT)[0]["items"][1]
    assert (item["name_cn"], item["name_en"]) == ("溶解度*", "Solubility*")

    # 两边都有星号但数量不同：不替模型猜，标出来
    payload["items"][1] = {
        "name_cn": "溶解度**",
        "name_en": "Solubility*",
        "method_code": "SOP.03.5214",
    }
    _, _, row_flags, _ = specification_extract.build_specification(payload, _TEXT)
    assert "星号对不上" in row_flags[2]

    # 原文里没有带星号的写法就不补：交给「项目名在原文里找不到」那条提示
    rows, flags, _ = build(
        [
            *base[:4],
            {
                "seq": "4",
                "name_cn": "pH*",
                "name_en": "pH",
                "method_code": "SOP.03.5218",
            },
        ]
    )
    assert rows[4]["name_en"] == "pH"
    assert any("pH*" in flag and "找不到" in flag for flag in flags)


# ───────────────────────── 同名多行的项目名 ─────────────────────────


def _build_same_name_docx() -> bytes:
    """现搭一份项目名列有同名多行的质量标准（照 JP 版、Ph.Eur. 版的真实版式）。

    三行都叫「鉴别」，区别在合格标准（紫外、红外、氯化物）；两行都叫「在万古霉素B之前
    洗脱的其他任意杂质」，区别在合格标准开头的限定语；另有一行名字本来就带「-」。
    """
    doc = DocxDocument()
    info = doc.sections[0].header.add_table(rows=1, cols=2, width=Inches(6))
    _set_cell(info.cell(0, 0), "文件编号")
    _set_cell(info.cell(0, 1), FILE_NO)
    table = doc.add_table(rows=8, cols=5)
    for col, value in enumerate(
        [
            "序号",
            "检验项目 / Test items",
            "合格标准 / Specifications",
            "检验方法 / Test method",
            "方法来源 / Analytical method source",
        ]
    ):
        _set_cell(table.cell(0, col), value)
    rows = [
        [
            "1",
            "外观 / Appearance",
            "白色粉末。 / White powder.",
            "SOP.03.5214",
            "内部 / In-house",
        ],
        [
            "2",
            "鉴别 / Identification",
            "紫外-可见光谱谱图与对照品一致。 / The Ultraviolet-visible spectra obtained with sample should be similar to the reference.",
            "SOP.03.5268",
            "JP <2.24>",
        ],
        [
            "2",
            "鉴别 / Identification",
            "红外吸收图谱与对照品的图谱一致。 / The IR spectra obtained with sample should be similar to the reference.",
            "SOP.03.5228",
            "内部 / In-house",
        ],
        [
            "2",
            "鉴别 / Identification",
            "氯化物的鉴别反应。 / Chloride identification reaction.",
            "SOP.03.5269",
            "JP专论 / JP monograph",
        ],
        [
            "3",
            "在万古霉素B之前洗脱的其他任意杂质 / Any other impurity eluting before Vancomycin B",
            "任意单个杂质≤0.8% / For each impurity, maximum 0.8%",
            "SOP.03.5276",
            "Ph.Eur. / monograph",
        ],
        [
            "3",
            "在万古霉素B之前洗脱的其他任意杂质 / Any other impurity eluting before Vancomycin B",
            "＞0.30%的杂质不得超过5个 / Not more than 5 such impurities exceed 0.30%",
            "SOP.03.5276",
            "Ph.Eur. / monograph",
        ],
        [
            "4",
            "N-亚硝基-万古霉素*** / N-Nitroso-vancomycin***",
            "≤0.5ppm",
            "SOP.03.8321",
            "内部 / In-house",
        ],
    ]
    for row, values in enumerate(rows, start=1):
        for col, value in enumerate(values):
            _set_cell(table.cell(row, col), value)
    return _to_bytes(doc)


_SAME_NAME_DOCX = _build_same_name_docx()
_SAME_NAME_TEXT = render_docx_text(_SAME_NAME_DOCX)
_SAME_NAME_ITEMS: list[dict[str, Any]] = [
    {
        "seq": "1",
        "name_cn": "外观",
        "name_en": "Appearance",
        "method_code": "SOP.03.5214",
        "method_source": "内部 / In-house",
    },
    {
        "seq": "2",
        "name_cn": "鉴别-紫外",
        "name_en": "Identification-UV",
        "method_code": "SOP.03.5268",
        "method_source": "JP <2.24>",
    },
    {
        "seq": "2",
        "name_cn": "鉴别-红外",
        "name_en": "Identification-IR",
        "method_code": "SOP.03.5228",
        "method_source": "内部 / In-house",
    },
    {
        "seq": "2",
        "name_cn": "鉴别-氯化物",
        "name_en": "Identification-Chloride",
        "method_code": "SOP.03.5269",
        "method_source": "JP专论 / JP monograph",
    },
    {
        "seq": "3",
        "name_cn": "在万古霉素B之前洗脱的任意单个杂质",
        "name_en": "Any individual impurity eluting before Vancomycin B",
        "method_code": "SOP.03.5276",
        "method_source": "Ph.Eur. / monograph",
    },
    {
        "seq": "3",
        "name_cn": "在万古霉素B之前洗脱的＞0.30%的杂质",
        "name_en": "Impurities >0.30% eluting before Vancomycin B",
        "method_code": "SOP.03.5276",
        "method_source": "Ph.Eur. / monograph",
    },
    {
        "seq": "4",
        "name_cn": "N-亚硝基-万古霉素***",
        "name_en": "N-Nitroso-vancomycin***",
        "method_code": "SOP.03.8321",
        "method_source": "内部 / In-house",
    },
]


def _same_name_payload() -> dict[str, Any]:
    """与上面那份 docx 对应的模型输出：同名多行已按规则起名。"""
    payload = _payload()
    payload["items"] = [dict(item) for item in _SAME_NAME_ITEMS]
    return payload


def test_build_accepts_names_derived_from_same_name_rows() -> None:
    """同名多行按规则起的名字原文里没有这种写法：复判按所在那一行核对后放行，不提示、不改名。

    三行「鉴别」的区别在合格标准里 → 鉴别-紫外 / 鉴别-红外 / 鉴别-氯化物；两行同名的
    杂质行把合格标准开头的限定语合入 → 在万古霉素B之前洗脱的任意单个杂质 / …的＞0.30%的杂质。
    """
    structure, flags, row_flags, _ = specification_extract.build_specification(
        _same_name_payload(), _SAME_NAME_TEXT
    )
    assert flags == [] and row_flags == {}
    assert [item["name_cn"] for item in structure["items"]] == [
        item["name_cn"] for item in _SAME_NAME_ITEMS
    ]


def test_build_checks_derived_names_against_their_own_row() -> None:
    """派生的名字要经得起核对：区分词、限定语必须出自这一行的合格标准，单行项目不许「合入」。

    只提示、不改模型给的值——对不对最终由人在核对界面判断。
    """

    def build(
        items: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], list[str], dict[int, str]]:
        payload = _same_name_payload()
        payload["items"] = items
        structure, flags, row_flags, _ = specification_extract.build_specification(
            payload, _SAME_NAME_TEXT
        )
        return structure, flags, row_flags

    # 区分词是模型自己编的（这一行讲的是紫外，不是质谱）
    items = [dict(item) for item in _SAME_NAME_ITEMS]
    items[2]["name_cn"] = "鉴别-质谱"
    structure, flags, row_flags = build(items)
    assert structure["items"][2]["name_cn"] == "鉴别-质谱"
    assert "区分词" in row_flags[3] and "对不上" in row_flags[3]
    assert any("鉴别-质谱" in flag and "找不到" in flag for flag in flags)

    # 合入的限定语写错了（原文是「任意单个杂质≤0.8%」，不是「单个杂质」）
    items = [dict(item) for item in _SAME_NAME_ITEMS]
    items[4]["name_cn"] = "在万古霉素B之前洗脱的单个杂质"
    _, _, row_flags = build(items)
    assert set(row_flags) == {5} and "串列" in row_flags[5]

    # 合入限定语只可能是同名多行的行：只有一行的「外观」被改写成「外观白色」照旧算串列
    items = [dict(item) for item in _SAME_NAME_ITEMS]
    items[0]["name_cn"] = "外观白色"
    _, _, row_flags = build(items)
    assert set(row_flags) == {1} and "串列" in row_flags[1]

    # 本来就带「-」的名字不会被错拆；在它后面硬加一段对不上的才提示
    items = [dict(item) for item in _SAME_NAME_ITEMS]
    items[6]["name_cn"] = "N-亚硝基-万古霉素-xyz"
    _, _, row_flags = build(items)
    assert set(row_flags) == {7} and "对不上" in row_flags[7]


def test_build_flags_same_name_rows_left_undistinguished() -> None:
    """模型没按规则区分、几行输出同一个名字：逐行标出与第几行重复，名字原样保留交人工核对。"""
    payload = _same_name_payload()
    for index in (1, 2, 3):
        payload["items"][index].update(name_cn="鉴别", name_en="Identification")
    structure, flags, row_flags, _ = specification_extract.build_specification(
        payload, _SAME_NAME_TEXT
    )
    assert [item["name_cn"] for item in structure["items"]][1:4] == ["鉴别"] * 3
    # 第 3、4 行与第 2 行重复（行号按项目行计）；名字都是原文里的，不走「找不到」那条
    assert "同名多行" in row_flags[3] and "第 2 行" in row_flags[3]
    assert "同名多行" in row_flags[4] and "第 2 行" in row_flags[4]
    assert set(row_flags) == {3, 4} and flags == []


def test_all_extraction_prompts_name_same_name_rows_the_same_way() -> None:
    """标准文件导入、COA 模板导入、COA 报告单取数对同名多行用同一种写法。

    两边名字对不上，COA 页就查不到检验方法，报告单也配不上客户标准的项目；
    旧的「鉴别A」写法不再出现在任何一条提示词里。
    """
    prompts = {
        "质量标准导入": specification_extract.SPECIFICATION_PROMPT,
        "COA 模板导入": coa_ai_parse._PROMPT_STRUCTURE,
        "COA 报告单取数": coa_ai_parse._PROMPT_VALUES,
    }
    expected = (
        "鉴别-紫外",
        "鉴别-红外",
        "鉴别-氯化物",
        "Identification-Chloride",
        "在万古霉素B之前洗脱的任意单个杂质",
        "不要用字母序号区分",
    )
    for name, prompt in prompts.items():
        for text in expected:
            assert text in prompt, (name, text)
        assert "鉴别A" not in prompt, name
    # 两条 COA 提示词的同名多行规则取自同一个常量，不会各改各的
    for prompt in (coa_ai_parse._PROMPT_STRUCTURE, coa_ai_parse._PROMPT_VALUES):
        assert coa_ai_parse._SAME_NAME_RULE in prompt


def test_all_extraction_prompts_take_only_the_item_cell_when_the_category_is_split() -> None:
    """项目名列被拆成「大类 / 项目」两格时，三条提示词都只取项目格。

    COA 旧提示词没交代这一格怎么取，模型把大类拼进了项目名（微生物限度(需氧菌总数)、
    万古霉素组分-杂质A），质量标准那边只有「需氧菌总数」，两边按名对不上。
    """
    for prompt in (coa_ai_parse._PROMPT_STRUCTURE, coa_ai_parse._PROMPT_VALUES):
        assert coa_ai_parse._CATEGORY_RULE in prompt
    assert "只取后一格" in specification_extract.SPECIFICATION_PROMPT


def test_normalize_structure_renumbers_and_uppercases() -> None:
    """落库前规整：行号按顺序重排、方法编号转大写，空白的方法编号归 None。"""
    data = {
        "items": [
            {"row_no": 9, "name_cn": "pH", "method_code": "sop.03.5218"},
            {"row_no": 3, "name_cn": "水分", "method_code": " "},
            "not-a-dict",
        ]
    }
    result = specification_extract.normalize_specification_structure(data)
    first, second = result["items"][:2]
    assert (first["row_no"], first["method_code"]) == (1, "SOP.03.5218")
    assert (second["row_no"], second["method_code"]) == (2, None)
    # 不是条目的原样留着：这层数据已经过结构校验，这里不替它兜底
    assert result["items"][2] == "not-a-dict"
    assert specification_extract.normalize_specification_structure({}) == {}


# ───────────────────────── 项目格里打上去的序号字母 ─────────────────────────


def _build_lettered_ident_docx() -> bytes:
    """现搭一份「鉴别」下两行的质量标准（照 CEP 版的真实版式，大类与项目拆成两格）。

    UPLC 那格的「A.」在原件里是 Word 自动编号，读出来只剩文字；氯化物那格的「B.」
    是打上去的文字——模型看到的原文是「UPLC鉴别」对「B.氯化物鉴别」。
    """
    doc = DocxDocument()
    info = doc.sections[0].header.add_table(rows=1, cols=2, width=Inches(6))
    _set_cell(info.cell(0, 0), "文件编号")
    _set_cell(info.cell(0, 1), FILE_NO)
    table = doc.add_table(rows=3, cols=6)
    _set_cell(table.cell(0, 0), "序号")
    _set_cell(table.cell(0, 1).merge(table.cell(0, 2)), "检验项目Test items")
    for col, value in enumerate(
        [
            "合格标准Specifications",
            "检验方法 / Test method",
            "方法来源 / Analytical method source",
        ],
        start=3,
    ):
        _set_cell(table.cell(0, col), value)
    rows = [
        [
            "2",
            "鉴别 / Identification",
            "UPLC鉴别\nUPLC Identification",
            "供试液图谱主峰的保留时间和标准品溶液（a）图谱主峰的保留时间相似。 / The principal peak in the chromatogram obtained with the test solution is similar in retention time to the reference solution (a).",
            "SOP.03.5276",
            "Ph.Eur. monograph",
        ],
        [
            "2",
            "鉴别 / Identification",
            "B.氯化物鉴别\nChlorides\nIdentification",
            "呈氯化物鉴别反应 / It gives reaction of chlorides.",
            "SOP.03.5215",
            "Ph.Eur. (2.3.1)",
        ],
    ]
    for row, values in enumerate(rows, start=1):
        for col, value in enumerate(values):
            _set_cell(table.cell(row, col), value)
    return _to_bytes(doc)


_LETTERED_TEXT = render_docx_text(_build_lettered_ident_docx())


def _lettered_payload(chloride_name: str) -> dict[str, Any]:
    """与上面那份 docx 对应的模型输出；氯化物那一行的中文名由调用方给。"""
    return _payload(
        items=[
            {
                "seq": "2",
                "name_cn": "UPLC鉴别",
                "name_en": "UPLC Identification",
                "method_code": "SOP.03.5276",
                "method_source": "Ph.Eur. monograph",
            },
            {
                "seq": "2",
                "name_cn": chloride_name,
                "name_en": "Chlorides  Identification",
                "method_code": "SOP.03.5215",
                "method_source": "Ph.Eur. (2.3.1)",
            },
        ]
    )


def test_build_accepts_name_with_typed_sequence_letter_already_removed() -> None:
    """模型自己把项目格里的序号字母去掉了（「氯化物鉴别」）：算照抄，不能标成串列。"""
    structure, flags, row_flags, _ = specification_extract.build_specification(
        _lettered_payload("氯化物鉴别"), _LETTERED_TEXT
    )
    assert flags == [] and row_flags == {}
    assert structure["items"][1]["name_cn"] == "氯化物鉴别"


def test_build_drops_sequence_letter_typed_in_item_cell() -> None:
    """项目格里打上去的序号字母不是项目名：「B.氯化物鉴别」导入后叫「氯化物鉴别」，不提示。

    CEP / Ph.Eur. 版原件里「鉴别」下两行的字母写法不同：UPLC 那格的「A.」是 Word
    自动编号、读不出来，氯化物那格的「B.」是文字。模型照抄得到「B.氯化物鉴别」，
    而 COA 客户标准里这一项叫「氯化物鉴别」，带着字母按名对不上、查不到检验方法。
    """
    structure, flags, row_flags, _ = specification_extract.build_specification(
        _lettered_payload("B.氯化物鉴别"), _LETTERED_TEXT
    )
    assert flags == [] and row_flags == {}
    assert [
        (item["name_cn"], item["name_en"], item["method_code"])
        for item in structure["items"]
    ] == [
        ("UPLC鉴别", "UPLC Identification", "SOP.03.5276"),
        ("氯化物鉴别", "Chlorides  Identification", "SOP.03.5215"),
    ]


# ───────────────────────── 提取管线的重试 ─────────────────────────


@asynccontextmanager
async def _fake_client() -> AsyncGenerator[object, None]:
    yield object()


@pytest.fixture
def fake_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """AI 配置打桩：已启用、最多重试 2 次，不读环境变量。"""
    monkeypatch.setattr(
        ai_import,
        "get_settings",
        lambda: SimpleNamespace(
            QA_AI_ENABLED=True,
            QA_AI_API_KEY="stub",
            QA_AI_MAX_RETRIES=2,
            QA_AI_MODEL="stub",
        ),
    )


async def _run_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    payloads: Sequence[dict[str, Any]],
    data: bytes = _DOCX,
) -> tuple[ai_import.StructuredExtraction, int, list[str]]:
    """按顺序喂给模型若干份输出，跑真实管线，返回 (结果, 模型被调用次数, 各次收到的提示词)。"""
    calls = 0
    prompts: list[str] = []

    async def _fake_chat(*args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        payload = payloads[min(calls, len(payloads) - 1)]
        calls += 1
        prompts.append(args[2])
        return payload

    monkeypatch.setattr(ai_import.ai_parse, "ai_client", _fake_client)
    monkeypatch.setattr(ai_import.ai_parse, "_chat_extract", _fake_chat)
    result = await ai_import.extract_structured(
        data, ai_import.STRUCTURED_EXTRACTORS["SPECIFICATION"]
    )
    return result, calls, prompts


def _shifted_payload(*rows: int) -> dict[str, Any]:
    """把指定行的项目名换成别行的名字，制造串列。"""
    payload = _payload()
    for row in rows:
        payload["items"][row - 1]["name_cn"] = "外观" if row != 1 else "pH"
    return payload


async def test_extract_retries_when_columns_are_shifted(
    monkeypatch: pytest.MonkeyPatch, fake_settings: None
) -> None:
    """成片串列（两行及以上）先自动换一次重试；第二次对齐了就用第二次的结果。"""
    result, calls, _prompts = await _run_pipeline(
        monkeypatch, [_shifted_payload(3, 4), _payload()]
    )
    assert calls == 2
    assert result.row_flags == {}
    assert [item["name_cn"] for item in result.structure["items"]][:3] == [
        "外观",
        "溶解度*",
        "氯化物鉴别",
    ]
    assert result.meta["model"] == "stub"


async def test_extract_retry_prompt_points_at_the_name_column(
    monkeypatch: pytest.MonkeyPatch, fake_settings: None
) -> None:
    """重试不是原样再发一遍：第一次成片串列后，第二次的提示词末尾追加「项目名取错了格」的纠偏说明。

    真实样本里「大类 / 项目」分成两格的行，模型会把大类那格当成项目名；
    同样的提示词再发一次多半还是错（JP 版实测两次都错）。
    """
    extractor = ai_import.STRUCTURED_EXTRACTORS["SPECIFICATION"]
    _result, calls, prompts = await _run_pipeline(
        monkeypatch, [_shifted_payload(3, 4), _payload()]
    )
    assert calls == 2
    assert prompts[0] == extractor.prompt
    assert prompts[1] == extractor.prompt + extractor.retry_hint
    assert "取错了格" in prompts[1] and "取错了格" not in prompts[0]


async def test_extract_retries_when_same_name_rows_are_not_told_apart(
    monkeypatch: pytest.MonkeyPatch, fake_settings: None
) -> None:
    """模型把三行「鉴别」原样输出：和成片串列一样先换一次重试，重试的提示词带「每行起不同的名字」的提醒。"""
    undistinguished = _same_name_payload()
    for index in (1, 2, 3):
        undistinguished["items"][index].update(name_cn="鉴别", name_en="Identification")
    result, calls, prompts = await _run_pipeline(
        monkeypatch, [undistinguished, _same_name_payload()], data=_SAME_NAME_DOCX
    )
    assert calls == 2
    assert "每一行都要起不同的名字" in prompts[1]
    assert [item["name_cn"] for item in result.structure["items"]][1:4] == [
        "鉴别-紫外",
        "鉴别-红外",
        "鉴别-氯化物",
    ]
    assert result.row_flags == {}


async def test_extract_keeps_the_least_shifted_attempt(
    monkeypatch: pytest.MonkeyPatch, fake_settings: None
) -> None:
    """几次都成片串列时不报错：返回串列最少的那次并带行提示，交人工核对。"""
    result, calls, prompts = await _run_pipeline(
        monkeypatch,
        [
            _shifted_payload(3, 4, 5),
            _shifted_payload(3, 4),
            _shifted_payload(2, 3, 4, 5),
        ],
    )
    assert calls == 3
    assert set(result.row_flags) == {3, 4}
    # 第一次是原始提示词，之后每次都带纠偏说明
    hint = ai_import.STRUCTURED_EXTRACTORS["SPECIFICATION"].retry_hint
    assert [prompt.endswith(hint) for prompt in prompts] == [False, True, True]


async def test_extract_fails_with_502_when_every_attempt_errors(
    monkeypatch: pytest.MonkeyPatch, fake_settings: None
) -> None:
    """模型每次都出错（如输出被截断）且没有任何可用结果时返回 502，带上最后一次的原因。"""
    from app.core.exceptions import AppException

    calls = 0

    async def _broken(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        raise RuntimeError("模型提取的输出被截断（finish_reason != stop）")

    monkeypatch.setattr(ai_import.ai_parse, "ai_client", _fake_client)
    monkeypatch.setattr(ai_import.ai_parse, "_chat_extract", _broken)
    with pytest.raises(AppException) as exc_info:
        await ai_import.extract_structured(
            _DOCX, ai_import.STRUCTURED_EXTRACTORS["SPECIFICATION"]
        )
    assert exc_info.value.status_code == 502
    assert "截断" in str(exc_info.value.detail_msg)
    assert calls == 3


async def test_extract_requires_ai_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AI 未配置时在调模型之前就返回 503。"""
    from app.core.exceptions import AppException

    monkeypatch.setattr(
        ai_import,
        "get_settings",
        lambda: SimpleNamespace(QA_AI_ENABLED=False, QA_AI_API_KEY=""),
    )
    with pytest.raises(AppException) as exc_info:
        await ai_import.extract_structured(
            _DOCX, ai_import.STRUCTURED_EXTRACTORS["SPECIFICATION"]
        )
    assert exc_info.value.status_code == 503


async def test_extract_rejects_files_that_are_not_word_documents(
    monkeypatch: pytest.MonkeyPatch, fake_settings: None
) -> None:
    """改了扩展名的非 docx 文件按 422 报「不是有效的 .docx 文档」，不当成模型故障重试。"""
    from app.core.exceptions import AppException

    with pytest.raises(AppException) as exc_info:
        await ai_import.extract_structured(
            b"PK\x03\x04 not really a docx",
            ai_import.STRUCTURED_EXTRACTORS["SPECIFICATION"],
        )
    assert exc_info.value.status_code == 422


# ───────────────────────── 接口 ─────────────────────────


class _MemoryStorage:
    """替换 file_service 的落盘 / MinIO 调用，保持 StoredFile 契约。"""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def store_file(
        self, filename: str | None, content_type: str | None, data: bytes
    ) -> file_service.StoredFile:
        safe_name, extension, mime = file_service.validate_file(
            filename, content_type, data
        )
        key = f"documents/{uuid.uuid4().hex}.{extension}"
        self.objects[key] = data
        return file_service.StoredFile(
            key, safe_name, extension, mime, len(data), hashlib.sha256(data).hexdigest()
        )

    def read_file(self, key: str) -> tuple[bytes, str] | None:
        return (self.objects[key], "application/pdf") if key in self.objects else None

    def read_object(self, key: str) -> tuple[bytes, str] | None:
        return (
            (self.objects[key], "application/octet-stream")
            if key in self.objects
            else None
        )

    def delete_file(self, key: str) -> None:
        self.objects.pop(key, None)


async def _ensure_test_user(session: AsyncSession) -> User:
    stmt = select(User).where(User.is_deleted == False).limit(1)  # noqa: E712
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing:
        return existing
    user = User(name="qa-ai-import测试用户", employee_no="QA-AI-IMPORT-001")
    session.add(user)
    await session.flush()
    return user


@asynccontextmanager
async def _client(
    perms: set[str] | None = None,
) -> AsyncGenerator[tuple[AsyncClient, AsyncSession, _MemoryStorage], None]:
    """客户端 + 同一事务会话：用例内的 ORM 行对端点可见，结束统一回滚。perms=None 给全部权限。"""
    storage = _MemoryStorage()
    async with _test_session_factory() as session:
        user = await _ensure_test_user(session)

        async def _override_get_db() -> Any:
            yield session

        async def _override_user() -> Any:
            return user

        async def _perms(user_id: str, db: object) -> set[str]:
            return set(perms) if perms is not None else set(ALL_PERMS)

        fastapi_app.dependency_overrides[get_db] = _override_get_db
        fastapi_app.dependency_overrides[get_current_user] = _override_user
        try:
            with (
                patch(
                    "app.platform.permission.deps.get_user_permissions",
                    new=_perms,
                ),
                patch.object(file_service, "store_file", storage.store_file),
                patch.object(file_service, "read_file", storage.read_file),
                patch.object(file_service, "read_object", storage.read_object),
                patch.object(file_service, "delete_file", storage.delete_file),
                patch.object(file_service, "cleanup_stored_file", storage.delete_file),
            ):
                transport = ASGITransport(app=fastapi_app)
                async with AsyncClient(
                    transport=transport, base_url="http://test"
                ) as ac:
                    yield ac, session, storage
        finally:
            fastapi_app.dependency_overrides.clear()
            await session.rollback()


def _data(resp: Any, *, expect: int = 200) -> Any:
    assert resp.status_code == expect, (
        f"{resp.request.method} {resp.request.url.path} -> {resp.status_code} {resp.text[:300]}"
    )
    return resp.json()["data"]


def _uniq(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:8].upper()}"


class _StubExtraction:
    """模型提取的桩：返回一份固定的质量标准草稿，用例可改拒收原因或提示。"""

    def __init__(self) -> None:
        self.calls = 0
        structure = specification_extract.build_specification(_payload(), _TEXT)[0]
        self.result = ai_import.StructuredExtraction(
            structure=structure,
            flags=[],
            row_flags={},
            reject=None,
            meta={"source": "ai_import", "prompt_version": "stub", "model": "stub"},
        )

    async def __call__(
        self, data: bytes, extractor: ai_import.StructuredExtractor
    ) -> ai_import.StructuredExtraction:
        self.calls += 1
        assert data, "提取必须携带文件字节"
        assert extractor.kind == "specification"
        return self.result


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> _StubExtraction:
    stub = _StubExtraction()
    monkeypatch.setattr(ai_import, "extract_structured", stub)
    return stub


async def _spec_type_id(ac: AsyncClient) -> str:
    types = _data(await ac.get(f"{BASE}/documents/ai-import/types"))
    return str(
        next(t for t in types if t["code"] == "SPECIFICATION")["document_type_id"]
    )


def _confirm_body(
    type_id: str,
    document_no: str,
    structure: dict[str, Any],
    *,
    version_label: str = "010",
    set_current: bool = True,
    title: str = TITLE,
) -> dict[str, str]:
    payload = {
        "document_type_id": type_id,
        "document_no": document_no,
        "title": title,
        "version_label": version_label,
        "set_current": set_current,
        "structure": structure,
    }
    return {"payload": json.dumps(payload, ensure_ascii=False)}


def _files() -> dict[str, Any]:
    return {"file": ("3205.docx", _DOCX, DOCX_MIME)}


async def _confirm(
    ac: AsyncClient,
    type_id: str,
    document_no: str,
    stub: _StubExtraction,
    *,
    version_label: str = "010",
    set_current: bool = True,
    title: str = TITLE,
    expect: int = 201,
) -> Any:
    return _data(
        await ac.post(
            f"{BASE}/documents/ai-import/confirm",
            data=_confirm_body(
                type_id,
                document_no,
                stub.result.structure,
                version_label=version_label,
                set_current=set_current,
                title=title,
            ),
            files=_files(),
        ),
        expect=expect,
    )


async def _preview(ac: AsyncClient, type_id: str) -> Any:
    return _data(
        await ac.post(
            f"{BASE}/documents/ai-import/preview",
            data={"document_type_id": type_id},
            files=_files(),
        )
    )


async def test_types_lists_only_types_with_extractor() -> None:
    """AI 导入类型清单只列分派表里登记过且启用的文件类型——现在只有质量标准。"""
    async with _client() as (ac, _session, _storage):
        types = _data(await ac.get(f"{BASE}/documents/ai-import/types"))
    assert [t["code"] for t in types] == ["SPECIFICATION"]
    assert types[0]["kind"] == "specification"
    assert types[0]["name"]


async def test_preview_returns_draft_without_writing_ledger(
    stub: _StubExtraction,
) -> None:
    """预览只提取不落库：返回草稿与核对提示，台账、版本表都没有新增行。"""
    async with _client() as (ac, session, storage):
        before_documents = await session.scalar(
            select(func.count()).select_from(Document)
        )
        before_versions = await session.scalar(
            select(func.count()).select_from(DocumentVersion)
        )
        type_id = await _spec_type_id(ac)
        document_no = _uniq("AI-SPEC-")
        stub.result.structure["file"]["document_no"] = document_no
        data = await _preview(ac, type_id)
        assert data["draft"]["file"]["document_no"] == document_no
        assert data["draft"]["items"][1]["name_cn"] == "溶解度*"
        assert data["draft"]["meta"]["prompt_version"] == "stub"
        assert data["review_flags"] == [] and data["row_flags"] == {}
        assert data["document_type"]["code"] == "SPECIFICATION"
        assert data["existing"] is None
        assert await session.scalar(select(func.count()).select_from(Document)) == (
            before_documents
        )
        assert await session.scalar(
            select(func.count()).select_from(DocumentVersion)
        ) == (before_versions)
        assert storage.objects == {}


async def test_preview_rejects_drafts_and_non_docx_files(stub: _StubExtraction) -> None:
    """预览拒收草案（422 并说明原因）；非 .docx 文件在调模型之前就拒掉。"""
    async with _client() as (ac, _session, _storage):
        type_id = await _spec_type_id(ac)
        stub.result = replace(
            stub.result, reject="识别为草案或未生效文件（标题含「草案」），草案不进台账"
        )
        draft_resp = await ac.post(
            f"{BASE}/documents/ai-import/preview",
            data={"document_type_id": type_id},
            files={"file": ("draft.docx", _DOCX, DOCX_MIME)},
        )
        assert draft_resp.status_code == 422
        assert "草案" in draft_resp.json()["message"]

        stub.calls = 0
        doc_resp = await ac.post(
            f"{BASE}/documents/ai-import/preview",
            data={"document_type_id": type_id},
            files={"file": ("old.doc", b"D0CF11E0 garbage", "application/msword")},
        )
        assert doc_resp.status_code == 422
        assert ".docx" in doc_resp.json()["message"]
        assert stub.calls == 0

        pdf_resp = await ac.post(
            f"{BASE}/documents/ai-import/preview",
            data={"document_type_id": type_id},
            files={"file": ("scan.pdf", b"%PDF-1.4", "application/pdf")},
        )
        assert pdf_resp.status_code == 422
        assert stub.calls == 0

        unknown = await ac.post(
            f"{BASE}/documents/ai-import/preview",
            data={"document_type_id": str(uuid.uuid4())},
            files=_files(),
        )
        assert unknown.status_code == 422


async def test_preview_fails_cleanly_when_ai_is_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AI 未配置（没有这个桩用例就调不到模型）时预览返回 503，而不是 500。"""
    monkeypatch.setattr(
        ai_import,
        "get_settings",
        lambda: SimpleNamespace(QA_AI_ENABLED=False, QA_AI_API_KEY=""),
    )
    async with _client() as (ac, _session, _storage):
        type_id = await _spec_type_id(ac)
        resp = await ac.post(
            f"{BASE}/documents/ai-import/preview",
            data={"document_type_id": type_id},
            files=_files(),
        )
    assert resp.status_code == 503
    assert "AI" in resp.json()["message"]


def test_shift_count_counts_only_alignment_flags() -> None:
    """列对齐复判的「对不上」和同名多行没区分开的行计入重试判断；方法编号格式类的提示不计入。"""
    assert (
        ai_import._shift_count({1: "项目名…对不上，可能串列", 2: "方法编号「x」不像…"})
        == 1
    )
    assert (
        ai_import._shift_count(
            {3: "项目名与第 2 行重复——同名多行要区分开，请核对", 4: "…对不上，请核对"}
        )
        == 2
    )
    assert ai_import._shift_count({}) == 0


async def test_confirm_creates_ledger_version_file_and_structure(
    stub: _StubExtraction,
) -> None:
    """确认一步完成建台账、登记版本、存文件、写结构化数据；勾了「设为当前」则为现行版本。"""
    async with _client() as (ac, session, storage):
        type_id = await _spec_type_id(ac)
        document_no = _uniq("AI-SPEC-")
        document = await _confirm(ac, type_id, document_no, stub)
        assert document["document_no"] == document_no
        [version] = document["versions"]
        assert (version["version_label"], version["status"]) == ("010", "current")
        assert version["structured_kind"] == "specification"
        assert version["file"]["original_filename"] == "3205.docx"
        assert version["approved_declared"] is True
        assert len(storage.objects) == 1

        structured = _data(
            await ac.get(f"{BASE}/document-versions/{version['id']}/structured")
        )
        assert (structured["kind"], structured["editable"]) == ("specification", True)
        assert [item["name_cn"] for item in structured["data"]["items"]][:2] == [
            "外观",
            "溶解度*",
        ]
        # 结构里的编号、标题跟台账走：人工核对时改过台账编号也不会留下两套
        assert structured["data"]["file"]["document_no"] == document_no
        assert structured["data"]["meta"]["source"] == "ai_import"
        assert structured["data"]["meta"]["confirmed_by"]


async def test_confirm_appends_version_to_existing_ledger(
    stub: _StubExtraction,
) -> None:
    """同编号台账已存在时不新建：追加新版本并设为当前，旧版本转为历史；预览能预告这一点。"""
    async with _client() as (ac, session, _storage):
        type_id = await _spec_type_id(ac)
        document_no = _uniq("AI-SPEC-")
        first = await _confirm(ac, type_id, document_no, stub)
        first_version = first["versions"][0]
        row = await session.get(Document, uuid.UUID(first["id"]))
        assert row is not None
        row.responsible_department_id = "dept-1"
        row.responsible_department_name_snapshot = "质量部"
        await session.flush()

        stub.result.structure["file"]["document_no"] = document_no
        existing = (await _preview(ac, type_id))["existing"]
        assert existing["id"] == first["id"]
        assert existing["responsible_department_id"] == "dept-1"
        assert existing["responsible_department_name_snapshot"] == "质量部"
        assert existing["version_labels"] == ["010"]
        assert existing["current_version_label"] == "010"

        second = await _confirm(ac, type_id, document_no, stub, version_label="011")
        assert second["id"] == first["id"]
        by_label = {v["version_label"]: v for v in second["versions"]}
        assert set(by_label) == {"010", "011"}
        assert (by_label["011"]["status"], by_label["010"]["status"]) == (
            "current",
            "history",
        )
        assert by_label["011"]["id"] != first_version["id"]


async def test_confirm_rejects_duplicate_version_label(stub: _StubExtraction) -> None:
    """同一台账下版本号唯一：重复登记返回 409，台账里不会出现第二个同号版本。"""
    async with _client() as (ac, session, _storage):
        type_id = await _spec_type_id(ac)
        document_no = _uniq("AI-SPEC-")
        first = await _confirm(ac, type_id, document_no, stub, set_current=False)
        resp = await ac.post(
            f"{BASE}/documents/ai-import/confirm",
            data=_confirm_body(
                type_id, document_no, stub.result.structure, set_current=False
            ),
            files=_files(),
        )
        assert resp.status_code == 409
        stored = await session.scalar(
            select(func.count())
            .select_from(DocumentVersion)
            .where(DocumentVersion.document_id == first["id"])
        )
        assert stored == 1


async def test_confirm_rejects_draft_title_even_if_extractor_missed_it(
    stub: _StubExtraction,
) -> None:
    """草案守卫在确认接口上再做一次：提取桩放行了，标题带「草案」照样 422。"""
    async with _client() as (ac, session, _storage):
        type_id = await _spec_type_id(ac)
        document_no = _uniq("AI-SPEC-")
        resp = await ac.post(
            f"{BASE}/documents/ai-import/confirm",
            data=_confirm_body(
                type_id,
                document_no,
                stub.result.structure,
                title="盐酸万古霉素内控质量标准-草案",
            ),
            files=_files(),
        )
        assert resp.status_code == 422
        assert "草案" in resp.json()["message"]
        assert not await session.scalar(
            select(func.count())
            .select_from(Document)
            .where(Document.document_no == document_no)
        )


async def test_confirm_rejects_ledger_of_another_document_type(
    stub: _StubExtraction,
) -> None:
    """同编号台账已是别的文件类型时不能按质量标准导入（409），避免一份台账挂两种结构。"""
    async with _client() as (ac, _session, _storage):
        other_type = _data(
            await ac.post(
                f"{BASE}/document-types",
                json={"code": _uniq("AI-OTHER-"), "name": "其他类型"},
            )
        )
        other_document_no = _uniq("AI-OTHER-DOC-")
        _data(
            await ac.post(
                f"{BASE}/documents",
                json={
                    "document_no": other_document_no,
                    "title": "别的类型的文件",
                    "document_type_id": other_type["id"],
                },
            )
        )
        type_id = await _spec_type_id(ac)
        resp = await ac.post(
            f"{BASE}/documents/ai-import/confirm",
            data=_confirm_body(type_id, other_document_no, stub.result.structure),
            files=_files(),
        )
    assert resp.status_code == 409


async def test_confirm_rechecks_existing_document_type_after_lock(
    stub: _StubExtraction,
) -> None:
    """确认时在文档行锁内重新核对类型：事务内存量 Document 不能被拿来绕过并发改类型。"""
    document_no = _uniq("AI-SPEC-")
    document_id = uuid.uuid4()
    other_type_id = uuid.uuid4()
    try:
        async with _test_session_factory() as setup:
            spec_type = (
                await setup.execute(
                    select(DocumentType).where(
                        DocumentType.code == "SPECIFICATION",
                        DocumentType.is_deleted == False,  # noqa: E712
                    )
                )
            ).scalar_one()
            setup.add(
                Document(
                    id=document_id,
                    document_no=document_no,
                    title=TITLE,
                    document_type_id=spec_type.id,
                    status="active",
                )
            )
            setup.add(
                DocumentType(
                    id=other_type_id,
                    code=_uniq("AI-OTHER-"),
                    name="其他类型",
                )
            )
            await setup.commit()
            spec_type_id = spec_type.id

        storage = _MemoryStorage()
        async with _test_session_factory() as stale:
            loaded = await get_document_by_no(stale, document_no)
            assert loaded is not None and loaded.document_type_id == spec_type_id
            async with _test_session_factory() as other:
                row = await other.get(Document, document_id)
                assert row is not None
                row.document_type_id = other_type_id
                await other.commit()

            payload = AiImportConfirm(
                document_type_id=spec_type_id,
                document_no=document_no,
                title=TITLE,
                version_label="011",
                structure=stub.result.structure,
            )
            with (
                patch.object(file_service, "store_file", storage.store_file),
                patch.object(file_service, "cleanup_stored_file", storage.delete_file),
            ):
                with pytest.raises(AppException) as excinfo:
                    await ai_import.confirm_import(
                        stale,
                        data=_DOCX,
                        filename="3205.docx",
                        content_type=DOCX_MIME,
                        payload=payload,
                        user=None,
                    )
            assert excinfo.value.status_code == 409
            await stale.rollback()
    finally:
        async with _test_session_factory() as cleanup:
            await cleanup.execute(
                delete(DocumentVersion).where(
                    DocumentVersion.document_id == document_id
                )
            )
            await cleanup.execute(delete(Document).where(Document.id == document_id))
            await cleanup.execute(
                delete(DocumentType).where(DocumentType.id == other_type_id)
            )
            await cleanup.commit()


async def test_confirm_wrong_content_type_is_422_not_500(
    stub: _StubExtraction,
) -> None:
    """文件名/内容都是 docx 但 Content-Type 不符时，确认接口返回 422 而不是未处理异常。"""
    async with _client() as (ac, _session, _storage):
        type_id = await _spec_type_id(ac)
        resp = await ac.post(
            f"{BASE}/documents/ai-import/confirm",
            data=_confirm_body(type_id, _uniq("AI-SPEC-"), stub.result.structure),
            files={"file": ("3205.docx", _DOCX, "text/plain")},
        )

    assert resp.status_code == 422


async def test_structured_update_only_on_editable_versions(
    stub: _StubExtraction,
) -> None:
    """登记 / 现行版本可改结构化数据；转为历史后冻结（409），与「关联」同一道闸门。"""
    async with _client() as (ac, _session, _storage):
        type_id = await _spec_type_id(ac)
        document_no = _uniq("AI-SPEC-")
        first = await _confirm(ac, type_id, document_no, stub, set_current=True)
        first_version = first["versions"][0]
        assert first_version["status"] == "current"

        current = _data(
            await ac.get(f"{BASE}/document-versions/{first_version['id']}/structured")
        )["data"]
        current["items"][0]["method_code"] = "sop.03.9999"
        updated = _data(
            await ac.put(
                f"{BASE}/document-versions/{first_version['id']}/structured",
                json={"structure": current},
            )
        )
        assert updated["data"]["items"][0]["method_code"] == "SOP.03.9999"
        assert updated["data"]["meta"]["edited_by"]
        assert updated["data"]["file"]["document_no"] == document_no

        wrong_kind = await ac.put(
            f"{BASE}/document-versions/{first_version['id']}/structured",
            json={"structure": {**current, "kind": "something-else"}},
        )
        assert wrong_kind.status_code == 422

        await _confirm(ac, type_id, document_no, stub, version_label="011")
        frozen = await ac.put(
            f"{BASE}/document-versions/{first_version['id']}/structured",
            json={"structure": current},
        )
    assert frozen.status_code == 409


async def test_structured_update_does_not_write_a_version_frozen_by_another_transaction() -> None:
    """读到 current 后状态被别的事务转 history：更新前要锁住并按新状态重读，不能改冻结版本。"""
    document_id = uuid.uuid4()
    version_id = uuid.uuid4()
    structure = {
        "kind": "specification",
        "schema_version": 1,
        "file": {},
        "product": {},
        "items": [],
    }
    try:
        async with _test_session_factory() as setup:
            setup.add(
                Document(
                    id=document_id,
                    document_no=_uniq("AI-LOCK-"),
                    title="并发锁测试",
                    document_type_id=uuid.uuid4(),
                    status="active",
                )
            )
            setup.add(
                DocumentVersion(
                    id=version_id,
                    document_id=document_id,
                    version_label="010",
                    version_sequence=1,
                    approved_declared=True,
                    status="current",
                    structured_data=structure,
                )
            )
            await setup.flush()
            await setup.commit()

        async with _test_session_factory() as stale:
            loaded = await stale.get(DocumentVersion, version_id)
            assert loaded is not None and loaded.status == "current"
            async with _test_session_factory() as other:
                other_version = await other.get(DocumentVersion, version_id)
                assert other_version is not None
                other_version.status = "history"
                await other.commit()

            with pytest.raises(AppException) as excinfo:
                await ai_import.update_structured(stale, version_id, structure, None)
            assert excinfo.value.status_code == 409
            await stale.rollback()
    finally:
        async with _test_session_factory() as cleanup:
            await cleanup.execute(
                delete(DocumentVersion).where(DocumentVersion.id == version_id)
            )
            await cleanup.execute(delete(Document).where(Document.id == document_id))
            await cleanup.commit()


async def test_permissions_are_enforced_per_endpoint(stub: _StubExtraction) -> None:
    """AI 导入要「建台账 + 登记版本」两个权限；「设为当前」另查权限；读结构化数据走知识库读权限。"""
    import_only = {"qa:document:create", "qa:version:create"}
    async with _client(perms=import_only) as (ac, _session, _storage):
        type_id = await _spec_type_id(ac)
        await _preview(ac, type_id)

        document_no = _uniq("AI-SPEC-")
        forbidden = await ac.post(
            f"{BASE}/documents/ai-import/confirm",
            data=_confirm_body(
                type_id, document_no, stub.result.structure, set_current=True
            ),
            files=_files(),
        )
        assert forbidden.status_code == 403
        assert "设为当前" in forbidden.json()["message"]

        document = await _confirm(ac, type_id, document_no, stub, set_current=False)
        version_id = document["versions"][0]["id"]
        _data(await ac.get(f"{BASE}/document-versions/{version_id}/structured"))

    async with _client(perms={"qa:document:create"}) as (ac, _session, _storage):
        resp = await ac.post(
            f"{BASE}/documents/ai-import/confirm",
            data=_confirm_body(
                str(uuid.uuid4()), _uniq("AI-SPEC-"), stub.result.structure
            ),
            files=_files(),
        )
        assert resp.status_code == 403


async def test_upload_payload_with_bad_json_is_422(stub: _StubExtraction) -> None:
    """确认接口的 payload 不是合法 JSON 时返回 422（导入数据格式不正确），不是 500。"""
    async with _client() as (ac, _session, _storage):
        resp = await ac.post(
            f"{BASE}/documents/ai-import/confirm",
            data={"payload": "{not json"},
            files=_files(),
        )
    assert resp.status_code == 422
    assert "导入数据格式不正确" in resp.json()["message"]


async def test_confirm_registers_a_number_freed_by_soft_delete(
    stub: _StubExtraction,
) -> None:
    """软删过的台账编号可以重新登记：预览判定「不存在」，确认不会再撞「文件编号已存在」。"""
    async with _client() as (ac, session, _storage):
        type_id = await _spec_type_id(ac)
        document_no = _uniq("AI-SPEC-")
        first = await _confirm(ac, type_id, document_no, stub)
        stub.result.structure["file"]["document_no"] = document_no
        # 台账没有删除接口，软删只来自脚本 / 迁移：这里直接改标记模拟
        row = await session.get(Document, uuid.UUID(first["id"]))
        assert row is not None
        row.is_deleted = True
        await session.flush()

        preview = await _preview(ac, type_id)
        assert preview["existing"] is None

        second = await _confirm(ac, type_id, document_no, stub)

    assert second["id"] != first["id"]
    assert len(second["versions"]) == 1
