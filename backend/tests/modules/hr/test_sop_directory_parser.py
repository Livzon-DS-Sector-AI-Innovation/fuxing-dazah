"""SOP 目录文档解析 + 旧版 .doc 直读。

解析层的规则都对着 QA 实际下发的文件目录写（288 份真实文件回归过），这里用构造出来的
「行 → 单元格 → 段落」和合成的 Word 流把每条规则钉住：

- 文件名 → 岗位 / 适用对象 / 后缀；
- 行 → 标题 / 表头 / 分节 / 文件条目，以及各种写法不规范的编号怎么收敛；
- 旧版 .doc 的 piece table 解码、域代码剔除、按 0x07 切行切格。
"""

import struct
from typing import Any

import olefile
import pytest

from app.modules.hr import legacy_word
from app.modules.hr.service import sop_directory_parser as parser

DEPARTMENT = "发酵工程一部"
OLE_MAGIC = (
    b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # OLE 复合文档的魔数（旧版 .doc 的文件头）
)


# ═══════════════════════════════════════════════════════════════
# 文件名 → 岗位 / 对象 / 后缀
# ═══════════════════════════════════════════════════════════════


def test_filename_three_segments_splits_position_and_subject() -> None:
    """三段式文件名：第一段是部门简称（带编号），第二段是岗位，其后拼成对象，没有后缀。"""
    key = parser.parse_catalog_filename(
        "文件目录(发酵一部47-发酵生产（二）-替考拉宁) -中英文.doc", DEPARTMENT
    )
    assert (key.position_name, key.subject, key.variant) == (
        "发酵生产（二）",
        "替考拉宁",
        "",
    )
    assert key.label == "替考拉宁"


def test_filename_keeps_suffix_as_variant() -> None:
    """括号后「中英文」之后的后缀（A线 / REC / 01 / 多西环素一水合物 -中英文）记为 variant，不混进对象。"""
    cases = {
        "文件目录(提炼一部13-设施设备-万古霉素使用与维护) -中英文-A线.doc": "A线",
        "文件目录(质量控制34-通用程序-环境监测) -中英文 - REC.doc": "REC",
        "文件目录(质量控制55-产品检验-妥布霉素) -中英文-01.doc": "01",
        "文件目录(精制一部73-精制生产（三）-多西环素一水合物 -中英文.doc": "",
    }
    for filename, variant in cases.items():
        assert (
            parser.parse_catalog_filename(filename, "提炼工程一部").variant == variant
        ), filename


def test_filename_suffix_distinguishes_same_subject() -> None:
    """同一岗位同一对象的多份目录靠后缀区分：label 不同，重新上传才不会互相顶掉。"""
    base = "文件目录(提炼一部22-提炼生产-万古霉素) -中英文{}.doc"
    a = parser.parse_catalog_filename(base.format("-A线"), "提炼工程一部")
    b = parser.parse_catalog_filename(base.format(""), "提炼工程一部")
    assert (
        (a.position_name, a.subject)
        == (b.position_name, b.subject)
        == ("提炼生产", "万古霉素")
    )
    assert (a.label, b.label) == ("万古霉素（A线）", "万古霉素")


def test_filename_two_segments_means_position_then_subject() -> None:
    """两段式文件名（第一段不是部门简称）：第一段就是岗位，第二段是对象。"""
    key = parser.parse_catalog_filename(
        "33文件目录(岗位职责二-发酵工程一部) -中英文.doc", DEPARTMENT
    )
    assert (key.position_name, key.subject) == ("岗位职责二", "发酵工程一部")


def test_filename_department_typo_is_still_skipped() -> None:
    """部门简称写错了（「提炼一六部」）也按三段式处理：不会把它当成岗位。"""
    key = parser.parse_catalog_filename(
        "文件目录(提炼一六部-清洁卫生-替考拉宁) -中英文 .doc", "提炼工程六部"
    )
    assert (key.position_name, key.subject) == ("清洁卫生", "替考拉宁")


@pytest.mark.parametrize(
    ("filename", "department", "expected"),
    [
        # 括号少了一半：REC-48 那份、没写右括号的那份
        (
            "REC-48质量控制-物料标准-有机固体) -中英文 .doc",
            "质量控制部（QC部）",
            ("物料标准", "有机固体"),
        ),
        ("文件目录(发酵一部31-35设施设备", DEPARTMENT, ("设施设备", "")),
        (
            "文件目录(精制一部71-精制生产（三）-盐酸达巴万星-1#冻干线 -中英文.doc",
            "精制工程一部",
            ("精制生产（三）", "盐酸达巴万星-1#冻干线"),
        ),
        (
            "文件目录(精制一部63-精制生产(三)-多黏菌素E甲磺酸钠（无菌）-中英文 .doc",
            "精制工程一部",
            ("精制生产（三）", "多黏菌素E甲磺酸钠（无菌）"),
        ),
        # 岗位自己的序号被连字符拆到了下一段
        (
            "文件目录(质量控制84-产品检验-(四）阿夫拉纳 -中英文.doc",
            "质量控制部（QC部）",
            ("产品检验（四）", "阿夫拉纳"),
        ),
        (
            "文件目录(质量控制63-产品检验-（二）-帕司烟肼) -中英文.doc",
            "质量控制部（QC部）",
            ("产品检验（二）", "帕司烟肼"),
        ),
        # 对象里的连字符保留；半角括号统一成全角，和兄弟文件落到同一个岗位上
        (
            "文件目录(精制一部57-精制生产(二)-妥布霉素) -中英文-喷干.doc",
            "精制工程一部",
            ("精制生产（二）", "妥布霉素"),
        ),
        # 两段且第一段是部门简称：这里只认出对象，岗位由标题行补（见 test_rows_title_fills_missing_position）
        (
            "34文件目录(质量保证-多黏菌素E甲磺酸钠) -中英文.doc",
            "质量保证部（QA部）",
            ("多黏菌素E甲磺酸钠", ""),
        ),
    ],
)
def test_filename_handles_real_world_typos(
    filename: str, department: str, expected: tuple[str, str]
) -> None:
    """QA 下发的文件名常少括号、少连字符、混用半角全角：岗位和对象仍要拆对。"""
    key = parser.parse_catalog_filename(filename, department)
    assert (key.position_name, key.subject) == expected, filename


def test_filename_without_position_raises() -> None:
    """文件名里认不出岗位时给出中文提示，不让空岗位名进库。"""
    with pytest.raises(ValueError, match="认不出岗位"):
        parser.parse_catalog_filename("文件目录() -中英文.doc", DEPARTMENT)


# ═══════════════════════════════════════════════════════════════
# 编号
# ═══════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("SOP.06.4701.003", ("SOP.06.4701", "003")),
        ("sop.06.4701", ("SOP.06.4701", None)),  # 没有版本段、小写
        ("（CA）SOP.02.8604.001", ("SOP.02.8604", "001")),  # 前面带括号标记
        ("REC03.4138.002", ("REC.03.4138", "002")),  # 类型后缺点
        ("REC.03.3501001", ("REC.03.3501", "001")),  # 版本段缺点
        ("S0P.03.8701.001", ("SOP.03.8701", "001")),  # 类型里的 0 是 O 的笔误
        ("SOP.7.1601.003", ("SOP.07.1601", "003")),  # 部门段补零
        ("SOP.03.5235.00", ("SOP.03.5235", "00")),
    ],
)
def test_normalize_number_absorbs_source_typos(
    raw: str, expected: tuple[str, str | None]
) -> None:
    """写法不规范的编号都收敛到同一个「类型.部门.流水」：过时库靠它比对，笔误不能漏匹配。"""
    assert parser.normalize_sop_number(raw) == expected


@pytest.mark.parametrize(
    "raw", ["2026年06月05日", "01", "SOP", "SOP.06.4701.003.1", "abc"]
)
def test_normalize_number_rejects_non_numbers(raw: str) -> None:
    """日期、序号、缺段或多段的串都不是文件编号。"""
    with pytest.raises(ValueError):
        parser.normalize_sop_number(raw)


# ═══════════════════════════════════════════════════════════════
# 行 → 条目
# ═══════════════════════════════════════════════════════════════

_FILENAME = "文件目录(发酵一部47-发酵生产（二）-替考拉宁) -中英文.doc"
_HEADER = [
    ["序号", "No."],
    ["文件名称", "Document Name"],
    ["文件编号", "Document No."],
    ["生效日期", "Effective Date"],
]


def _row(*cells: str) -> list[list[str]]:
    """一行：每个参数是一格，格里的「⏎」分段（中英文件名各占一段）。"""
    return [[paragraph for paragraph in cell.split("⏎") if paragraph] for cell in cells]


def _merged(*paragraphs: str) -> list[list[str]]:
    """整行合并成一格（标题行、「标准文件 / 记录」分节行）：每个参数是一段。"""
    return [list(paragraphs)]


def test_rows_split_title_sections_and_entries() -> None:
    """一份完整的目录：标题行不算条目，「标准文件」「记录」两个分节决定每行的文件类型，条目按文档顺序。"""
    rows = [
        _row("发酵生产：替考拉宁⏎Fermentation: Teicoplanin"),
        _row(*[c[0] for c in _HEADER]),
        _merged("标准文件", "Standard Document"),
        _row(
            "01",
            "替考拉宁发酵生产工艺规程⏎Master Production Instructions",
            "SOP.06.4701.003",
            "2026年06月05日",
        ),
        _row(
            "02",
            "一级种子罐接种操作规程⏎Procedure of Inoculation",
            "SOP.06.4703.001",
            "2023年12月15日",
        ),
        _merged("记    录"),
        _row("01", "替考拉宁一级种子罐批生产记录", "REC.06.4701.003", "2026年06月05日"),
    ]
    parsed = parser.parse_catalog_rows(rows, _FILENAME, DEPARTMENT)
    assert parsed.title == ("发酵生产", "替考拉宁")
    assert [(e.sop_number, e.file_type, e.seq) for e in parsed.entries] == [
        ("SOP.06.4701", "标准文件", 1),
        ("SOP.06.4703", "标准文件", 2),
        ("REC.06.4701", "记录", 1),
    ]
    assert parsed.warnings == []


def test_rows_entry_fields() -> None:
    """条目的字段：中文名、英文名、版本、生效日期、序号；日期写错时留空而不是整份失败。"""
    rows = [
        _merged("设施设备"),
        _row(*[c[0] for c in _HEADER]),
        _merged("标准文件"),
        _row(
            "03",
            "1.5KL补碱罐使用与维护操作规程⏎Procedure of Use and Maintenance",
            "SOP.06.3206.007",
            "2024年11月05日",
        ),
        _row(
            "04",
            "补碱系统使用与维护操作规程⏎Procedure of Use",
            "SOP.06.3208.004",
            "2026年02月30日",
        ),
    ]
    parsed = parser.parse_catalog_rows(
        rows, "文件目录(发酵一部31-35设施设备", DEPARTMENT
    )
    first, second = parsed.entries
    assert (
        first.sop_number,
        first.file_name,
        first.file_name_en,
        first.version,
        first.seq,
    ) == (
        "SOP.06.3206",
        "1.5KL补碱罐使用与维护操作规程",
        "Procedure of Use and Maintenance",
        "007",
        3,
    )
    assert str(first.effective_date) == "2024-11-05"
    assert (second.sop_number, second.effective_date) == ("SOP.06.3208", None)
    assert parsed.warnings == []
    # 没有对象时岗位下只有一组
    assert parsed.key.label == "未分对象"


def test_rows_chinese_and_english_in_one_paragraph() -> None:
    """中英文挤在同一段里用一串空格隔开（QA 的产品标准目录）：只取中文做文件名，剩下的是英文名。"""
    rows = [
        _row(*[c[0] for c in _HEADER]),
        _merged("标准文件"),
        _row(
            "01",
            "万古霉素内控质量标准          In-house Specification of Vancomycin",
            "SOP.02.3201.006",
            "2023年09月22日",
        ),
    ]
    parsed = parser.parse_catalog_rows(
        rows,
        "文件目录(质量保证32-产品标准-万古霉素) -中英文-86.doc",
        "质量保证部（QA部）",
    )
    entry = parsed.entries[0]
    assert (entry.file_name, entry.file_name_en) == (
        "万古霉素内控质量标准",
        "In-house Specification of Vancomycin",
    )
    assert parsed.key.variant == "86"


def test_rows_skips_blank_and_index_only_rows_without_warning() -> None:
    """只预填了序号的空行、整行空白：跳过且不报警（源文件里常有）。"""
    rows = [
        _row(*[c[0] for c in _HEADER]),
        _merged("标准文件"),
        _row("01", "粒径分布测定操作规程", "SOP.03.8801.001", "2025年03月20日"),
        _merged("08"),
        _merged("09"),
        [],
    ]
    parsed = parser.parse_catalog_rows(rows, _FILENAME, DEPARTMENT)
    assert len(parsed.entries) == 1 and parsed.warnings == []


def test_rows_warns_about_unrecognized_and_duplicate_lines() -> None:
    """认不出编号的行、同一份目录里重复的编号：都报出来；重复的只留第一条。"""
    rows = [
        _row(*[c[0] for c in _HEADER]),
        _merged("标准文件"),
        _row("01", "异常毒性检测操作规程", "SOP.03.8807.001", "2025年11月04日"),
        _row("02", "文件名折到下一行了", "写错的编号", ""),
        _row("03", "又一份异常毒性检测操作规程", "SOP.03.8807.002", "2025年11月04日"),
        _merged("这不是分节也不是标题"),
    ]
    parsed = parser.parse_catalog_rows(rows, _FILENAME, DEPARTMENT)
    assert [e.sop_number for e in parsed.entries] == ["SOP.03.8807"]
    joined = "\n".join(parsed.warnings)
    assert (
        "没有识别出文件编号" in joined and "重复" in joined and "不是文件行" in joined
    )


def test_rows_reports_missing_name_and_corrected_number() -> None:
    """源文件里缺文件名的行跳过并提示；编号写法不规范时照常入库，但提示按什么入库。"""
    rows = [
        _row(*[c[0] for c in _HEADER]),
        _merged("标准文件"),
        _merged("01"),
        [["SOP.08.4601.001"], ["2026年05月18日"]],
        _row("02", "料液贮罐使用与维护操作规程", "S0P.08.4602.001", "2026年05月18日"),
    ]
    parsed = parser.parse_catalog_rows(rows, _FILENAME, DEPARTMENT)
    assert [e.sop_number for e in parsed.entries] == ["SOP.08.4602"]
    assert any("SOP.08.4601" in w and "缺少文件名称" in w for w in parsed.warnings)
    assert any(
        "「S0P.08.4602.001」写法不规范，已按「SOP.08.4602」入库" in w
        for w in parsed.warnings
    )


def test_rows_title_fills_missing_position() -> None:
    """文件名只写了「部门简称-对象」时，岗位从标题行里补（「产品标准：多黏菌素E甲磺酸钠」）。"""
    rows = [
        _merged(
            "产品标准：多黏菌素E甲磺酸钠", "Product Standard: Colistimethate Sodium"
        ),
        _row(*[c[0] for c in _HEADER]),
        _merged("标准文件"),
        _row(
            "01", "多黏菌素E甲磺酸钠内控质量标准", "SOP.02.3401.003", "2025年06月13日"
        ),
    ]
    parsed = parser.parse_catalog_rows(
        rows, "34文件目录(质量保证-多黏菌素E甲磺酸钠) -中英文.doc", "质量保证部（QA部）"
    )
    assert (parsed.key.position_name, parsed.key.subject) == (
        "产品标准",
        "多黏菌素E甲磺酸钠",
    )


def test_rows_title_with_record_in_name_is_not_a_section() -> None:
    """标题里带「记录」字样（「批记录管理：xxx」）是标题不是分节，后面的文件仍是标准文件。"""
    rows = [
        _merged("批记录管理：生产部", "Batch Record Management"),
        _row(*[c[0] for c in _HEADER]),
        _merged("标准文件"),
        _row("01", "批记录管理规程", "SOP.01.4101.002", "2024年01月01日"),
    ]
    parsed = parser.parse_catalog_rows(
        rows, "文件目录(生产管理-批记录-生产部) -中英文.doc", "生产部"
    )
    assert parsed.entries[0].file_type == "标准文件"


@pytest.mark.parametrize(
    "variant", ["REC 记录", "TEM记录", "记录-TEM⏎Records", "Records"]
)
def test_rows_recognizes_record_section_variants(variant: str) -> None:
    """「记录」分节的几种写法（带 REC / TEM 前缀、只有英文）都认，之后的条目归为记录。"""
    rows = [
        _row(*[c[0] for c in _HEADER]),
        _row("01", "实验室数据完整性管理规程", "SOP.03.3101.001", "2025年01月01日"),
        _merged(*variant.split("⏎")),
        _row("01", "检验记录", "REC.03.3101.001", "2025年01月01日"),
    ]
    parsed = parser.parse_catalog_rows(rows, _FILENAME, DEPARTMENT)
    assert [e.file_type for e in parsed.entries] == ["标准文件", "记录"]


def test_rows_without_entries_raises() -> None:
    """整份文档一条文件都解析不出：报「不是 GMP 文件目录」，不让空目录进库。"""
    with pytest.raises(ValueError, match="未从文档中解析出文件条目"):
        parser.parse_catalog_rows(
            [_merged("随便一张表"), _row("a", "b")], _FILENAME, DEPARTMENT
        )


# ═══════════════════════════════════════════════════════════════
# 整份文档（.docx 路径）
# ═══════════════════════════════════════════════════════════════


def test_parse_docx_document() -> None:
    """python-docx 生成的同结构 docx：合并的标题行、软回车分段的中英文件名都能读出来。"""
    import io

    from docx import Document

    doc = Document()
    table = doc.add_table(rows=0, cols=4)
    row = table.add_row()
    row.cells[0].merge(
        row.cells[3]
    ).text = "发酵生产：替考拉宁\nFermentation: Teicoplanin"
    row = table.add_row()
    for i, text in enumerate(
        [
            "序号\nNo.",
            "文件名称\nDocument Name",
            "文件编号\nDocument No.",
            "生效日期\nEffective Date",
        ]
    ):
        row.cells[i].text = text
    row = table.add_row()
    row.cells[0].merge(row.cells[3]).text = "记录\nRecord"
    row = table.add_row()
    row.cells[0].text = "01"
    row.cells[1].text = "替考拉宁种子罐批生产记录"
    row.cells[2].text = "REC.06.4701.003"
    row.cells[3].text = "2026年06月05日"
    buffer = io.BytesIO()
    doc.save(buffer)

    parsed = parser.parse_catalog_document(buffer.getvalue(), _FILENAME, DEPARTMENT)
    assert parsed.key.position_name == "发酵生产（二）"
    assert [(e.sop_number, e.file_name, e.file_type) for e in parsed.entries] == [
        ("REC.06.4701", "替考拉宁种子罐批生产记录", "记录"),
    ]


@pytest.mark.parametrize("content", [b"not a word document", b"PK\x03\x04broken"])
def test_parse_rejects_non_word_bytes(content: bytes) -> None:
    """不是 Word 文档的字节：给出中文提示。"""
    with pytest.raises(ValueError, match="仅支持 GMP 文件目录的 Word 文档"):
        parser.parse_catalog_document(content, _FILENAME, DEPARTMENT)


# ═══════════════════════════════════════════════════════════════
# 旧版 .doc 直读
# ═══════════════════════════════════════════════════════════════


def _synthetic_streams(text: str, *, flags: int = 0) -> dict[str, bytes]:
    """造一份最小的 WordDocument / Table 流：一段未压缩的 UTF-16 piece，正文就是 text。

    头部按 [MS-DOC] 填：wIdent、标志位、csw=14、cslw=22、ccpText、fcClx / lcbClx；
    Table 流是 Pcdt + 两个字符位置 + 一个 8 字节的 piece 描述，末尾多一个填充字节（WPS 就这么写）。
    """
    word = bytearray(0x200)  # FIB 占满 512 字节，正文从它后面开始
    struct.pack_into("<HH", word, 0, 0xA5EC, 0x00C1)
    struct.pack_into("<H", word, 0x000A, flags)  # FibBase 的标志位在第 10 字节
    struct.pack_into("<H", word, 32, 14)
    cslw_pos, lw_pos = 32 + 2 + 14 * 2, 32 + 2 + 14 * 2 + 2
    struct.pack_into("<H", word, cslw_pos, 22)
    struct.pack_into("<i", word, lw_pos + 12, len(text))
    clx_pos = lw_pos + 22 * 4 + 2
    struct.pack_into("<II", word, clx_pos + 33 * 8, 0, 22)
    text_offset = len(word)
    word += text.encode("utf-16-le")

    piece = struct.pack("<HIH", 0, text_offset, 0)
    table = (
        b"\x02"
        + struct.pack("<I", 16)
        + struct.pack("<II", 0, len(text))
        + piece
        + b"\x00"
    )
    return {"WordDocument": bytes(word), "0Table": table}


class FakeStream:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def read(self) -> bytes:
        return self.data


class FakeOle:
    """替身 OLE 容器：只认 read_legacy_word_rows 用到的三个方法，流内容由测试给。"""

    def __init__(self, streams: dict[str, bytes]) -> None:
        self.streams = streams
        self.closed = False

    def exists(self, path: Any) -> bool:
        return path[-1] in self.streams

    def openstream(self, path: Any) -> FakeStream:
        return FakeStream(self.streams[path[-1]])

    def close(self) -> None:
        self.closed = True


def _fake_olefile(
    monkeypatch: pytest.MonkeyPatch, streams: dict[str, bytes]
) -> FakeOle:
    fake = FakeOle(streams)
    monkeypatch.setattr(olefile, "OleFileIO", lambda _content: fake)
    return fake


def test_legacy_word_decodes_pieces_and_drops_field_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """正文按 piece table 解码成 UTF-16；夹在 0x13~0x14 之间的域代码（ROMAN 序号域）被剔掉，域结果保留。"""
    text = "精制工程一部\u2160\r\x13 = 2 \\* ROMAN \\* MERGEFORMAT \x14\x15规程\x13 SEQ x \x143\x15"
    streams = _synthetic_streams(text)
    decoded = legacy_word._read_text(streams["WordDocument"], streams["0Table"])
    assert decoded == "精制工程一部\u2160\r规程3"


def test_legacy_word_rows_split_rows_cells_and_paragraphs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """0x07 是单元格结尾、连着两个 0x07 是行尾：合并的标题行只有一格，数据行四格，格内软回车分段。"""
    text = (
        "发酵生产：替考拉宁\rFermentation: Teicoplanin\x07\x07"
        "序号\rNo.\x07文件名称\x07文件编号\x07生效日期\x07\x07"
        "标准文件\rStandard Document\x07\x07"
        "01\x07替考拉宁发酵生产工艺规程\x0bProcedure\x07SOP.06.4701.003\x072026年06月05日\x07\x07"
        "\r"
        "记录\rRecord\x07\x07"
        "01\x07替考拉宁批生产记录\x07REC.06.4701.003\x072026年06月05日\x07\x07"
    )
    fake = _fake_olefile(monkeypatch, _synthetic_streams(text))
    rows = legacy_word.read_legacy_word_rows(
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(8)
    )
    assert rows == [
        [["发酵生产：替考拉宁", "Fermentation: Teicoplanin"]],
        [["序号", "No."], ["文件名称"], ["文件编号"], ["生效日期"]],
        [["标准文件", "Standard Document"]],
        [
            ["01"],
            ["替考拉宁发酵生产工艺规程", "Procedure"],
            ["SOP.06.4701.003"],
            ["2026年06月05日"],
        ],
        [["记录", "Record"]],
        [["01"], ["替考拉宁批生产记录"], ["REC.06.4701.003"], ["2026年06月05日"]],
    ]
    assert fake.closed, "读完要关掉 OLE 容器"
    # 直读的结果直接喂给解析器：和 .docx 路径得到同一份清单
    parsed = parser.parse_catalog_rows(rows, _FILENAME, DEPARTMENT)
    assert [e.sop_number for e in parsed.entries] == ["SOP.06.4701", "REC.06.4701"]


def test_legacy_word_reads_compressed_latin_piece() -> None:
    """压缩存储的 8 位 piece（纯英文段落）按 cp1252 解码，偏移按字折半。"""
    latin = "Procedure of Media Preparation".encode("cp1252")
    word = bytearray(0x200)
    struct.pack_into("<HH", word, 0, 0xA5EC, 0x00C1)
    struct.pack_into("<H", word, 32, 14)
    cslw_pos, lw_pos = 32 + 2 + 14 * 2, 32 + 2 + 14 * 2 + 2
    struct.pack_into("<H", word, cslw_pos, 22)
    struct.pack_into("<i", word, lw_pos + 12, len(latin))
    clx_pos = lw_pos + 22 * 4 + 2
    while len(word) % 2:
        word.append(0)
    text_offset = len(word)
    word += latin
    # 压缩 piece 的 fc：bit30 置位，低 30 位是「字节偏移 × 2」
    piece = struct.pack("<HIH", 0, text_offset * 2 | 0x40000000, 0)
    table = b"\x02" + struct.pack("<I", 16) + struct.pack("<II", 0, len(latin)) + piece
    struct.pack_into("<II", word, clx_pos + 33 * 8, 0, len(table))
    assert (
        legacy_word._read_text(bytes(word), table) == "Procedure of Media Preparation"
    )


def test_legacy_word_rejects_encrypted_and_broken_documents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """加密文档、找不到 piece table 的文档都报中文错误，不抛底层异常。"""
    _fake_olefile(monkeypatch, _synthetic_streams("x", flags=0x0100))
    with pytest.raises(ValueError, match="已加密"):
        legacy_word.read_legacy_word_rows(OLE_MAGIC + bytes(8))
    streams = _synthetic_streams("abc")
    _fake_olefile(monkeypatch, {**streams, "0Table": b"\x01\x00\x00"})
    with pytest.raises(ValueError, match="结构异常"):
        legacy_word.read_legacy_word_rows(OLE_MAGIC + bytes(8))


def test_is_legacy_word_sniffs_magic() -> None:
    """只认 OLE 魔数开头且带 WordDocument 流的字节；.docx、文本都不算。"""
    assert (
        legacy_word.is_legacy_word(OLE_MAGIC + bytes(600)) is False
    )  # 有魔数但不是 OLE 容器
    assert legacy_word.is_legacy_word(b"PK\x03\x04 docx") is False
    assert legacy_word.is_legacy_word(b"plain text") is False
