"""SOP 目录文档解析：QA 下发的「GMP 文件目录」Word（.doc / .docx）→ 一个岗位的文件清单。

一份文件目录对应「一个岗位的一个适用对象」，例如：

    文件目录(发酵一部47-发酵生产（二）-替考拉宁) -中英文.doc
    ┌───────────────────────────────────────────────┐
    │ 发酵生产：替考拉宁  Fermentation: Teicoplanin     │ ← 标题行
    │ 序号 │ 文件名称 │ 文件编号 │ 生效日期             │ ← 表头
    │ 标准文件  Standard Document                     │ ← 分节：标准文件 / 记录
    │ 01 │ 替考拉宁发酵生产工艺规程 ⏎ 英文名 │ SOP.06.4701.003 │ 2026年06月05日 │
    │ 记录  Record                                    │
    │ 01 │ 替考拉宁一级种子罐批生产记录 │ REC.06.4701.003 │ 2026年06月05日 │
    └───────────────────────────────────────────────┘

口径：
- 岗位、适用对象取自**文件名**括号里的「部门简称+编号-岗位-对象」。标题行冒号后的内容时而是
  对象、时而是部门，不能当岗位用。
- 同一岗位同一对象可能有多份（-A线 / -B线、-中英文 - REC、-01 / -02），括号后「中英文」之后的
  后缀记为 variant：导入按「岗位 + 对象 + 后缀」区分，重新上传才不会互相顶掉。
- 编号去掉末尾版本段（SOP.06.4701.003 → SOP.06.4701，版本 003 单独记），过时库按去版本号的
  编号匹配；文件名称只取中文。
- 记录（REC / TEM 等）与标准文件同样入库，用 file_type 区分。

旧版 .doc 走 legacy_word 直读，.docx 走 python-docx；两种格式先统一成「行 → 单元格 → 段落」再解析。
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_DATE_CN_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_DATE_NUM_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_INDEX_RE = re.compile(r"^\d{1,4}$")
# 文件编号：类型（2~4 个字母）. 部门(1~2 位). 流水(4 位)[. 版本(2~3 位)]。放宽了四处——
# 类型后可以缺点（REC03.4138.002）、版本段可以缺点（REC.03.3501001）、可以整段没有版本号、
# 编号前可以带一个括号标记（（CA）SOP.02.8604.001）。类型段非贪婪：「REC03.4138」才会切成
# REC + 03，而不是 REC0 + 3；类型里至少要有一个字母，日期、序号不会误判
_NUMBER_RE = re.compile(
    r"^(?:[（(][^)）\s]{1,8}[)）])?"
    r"(?=[A-Za-z0-9]*[A-Za-z])(?P<type>[A-Za-z0-9]+?)\.?(?P<dept>\d{1,2})\.(?P<serial>\d{4})"
    r"(?:\.(?P<version>\d{2,3})|(?P<glued>\d{3}))?$"
)
_HEADER_KEYS = (
    "序号",
    "文件名称",
    "文件编号",
    "生效日期",
    "documentname",
    "documentno",
    "effectivedate",
)
FILE_TYPE_STANDARD = "标准文件"
FILE_TYPE_RECORD = "记录"


@dataclass(frozen=True)
class CatalogKey:
    """一份文件目录的身份：哪个岗位、哪个适用对象、哪个后缀变体。"""

    position_name: str
    subject: str
    variant: str = ""

    def __post_init__(self) -> None:
        # review 12：sop_sections.name / sop_section_items.subject 列宽都是 128，
        # 超长的岗位名/对象名在解析层截断（文件名里写多长都不再让整次导入 500）
        object.__setattr__(self, "position_name", self.position_name[:128])
        object.__setattr__(self, "subject", self.subject[:128])

    @property
    def label(self) -> str:
        """这组文件在岗位下的名字：对象（后缀）；文件名里没有对象时只有岗位名。"""
        if not self.subject:
            return "未分对象"
        return f"{self.subject}（{self.variant}）" if self.variant else self.subject


@dataclass(frozen=True)
class CatalogEntry:
    """文件目录里的一行文件。"""

    sop_number: str
    file_name: str
    file_name_en: str | None = None
    file_type: str = FILE_TYPE_STANDARD
    version: str | None = None
    raw_number: str = ""
    effective_date: date | None = None
    seq: int | None = None


@dataclass
class ParsedCatalog:
    key: CatalogKey
    entries: list[CatalogEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # 标题行拆出的（大类, 对象），如（「发酵生产」, 「替考拉宁」）；没有标题行或没写对象时为空
    title: tuple[str, str] | None = None


# ═══════════════════════════════════════════════════════════════
# 入口
# ═══════════════════════════════════════════════════════════════


def parse_catalog_document(
    content: bytes, filename: str, department: str = ""
) -> ParsedCatalog:
    """GMP 文件目录（.doc / .docx）→ 岗位文件清单。解析不了抛 ValueError（中文提示）。"""
    rows = read_document_rows(content)
    if not rows:
        raise ValueError("文档里没有找到表格，请确认为 GMP 文件目录")
    return parse_catalog_rows(rows, filename, department)


def parse_catalog_rows(
    rows: list[list[list[str]]],
    filename: str,
    department: str = "",
) -> ParsedCatalog:
    """「行 → 单元格 → 段落」→ 岗位文件清单。纯函数，两种文件格式共用。"""
    parsed = ParsedCatalog(key=parse_catalog_filename(filename, department))
    file_type = FILE_TYPE_STANDARD
    titled = False
    seen: set[str] = set()
    for row_no, cells in enumerate(rows, start=1):
        content = [cell for cell in cells if cell]
        if not content or _is_index_only(content):
            # 空行、只预填了序号的空行
            continue
        number_cell = next(
            (
                i
                for i, cell in enumerate(cells)
                if cell and _match_number("".join(cell))
            ),
            None,
        )
        if number_cell is not None:
            entry = _parse_entry(cells, number_cell, file_type, row_no, parsed.warnings)
            if entry is None:
                continue
            if entry.sop_number in seen:
                parsed.warnings.append(
                    f"表格第 {row_no} 行：编号 {entry.sop_number} 在这份目录里重复，只保留第一条"
                )
                continue
            seen.add(entry.sop_number)
            parsed.entries.append(entry)
            continue

        text = " ".join(paragraph for cell in content for paragraph in cell)
        if len(content) > 1:
            # 多格却没有编号：表头跳过，其余（长文件名折行、编号写法认不出等）报出来
            if not _is_header(text):
                parsed.warnings.append(
                    f"表格第 {row_no} 行：没有识别出文件编号，已跳过（{text[:30]}）"
                )
            continue
        # 整行合并成的一格。文档开头带冒号的是标题（「发酵生产：替考拉宁」），要先于分节判断：
        # 标题里也可能带「记录」字样
        if (
            not parsed.entries
            and not titled
            and ("：" in content[0][0] or ":" in content[0][0])
        ):
            titled = True
            parsed.title = _split_title(content[0][0])
        elif (section := _file_type_of(text)) is not None:
            file_type = section
        elif not parsed.entries and not titled:
            titled = True  # 没有冒号的标题（「设施设备」）
        else:
            parsed.warnings.append(
                f"表格第 {row_no} 行：不是文件行，也不是「标准文件 / 记录」分节，已跳过（{text[:30]}）"
            )
    if not parsed.entries:
        raise ValueError("未从文档中解析出文件条目，请确认为 GMP 文件目录格式")
    if (
        parsed.title
        and not parsed.key.subject
        and parsed.title[1] == parsed.key.position_name
    ):
        # 文件名只写了「部门简称-对象」（「质量保证-多黏菌素E甲磺酸钠」）：岗位在标题行里（「产品标准：…」）
        parsed.key = CatalogKey(parsed.title[0], parsed.title[1], parsed.key.variant)
    return parsed


def _is_index_only(content: list[list[str]]) -> bool:
    """这一行只有序号（01 / 02…），别的格子都是空的。"""
    return all(len(cell) == 1 and _INDEX_RE.match(cell[0]) for cell in content)


# ═══════════════════════════════════════════════════════════════
# 文件名 → 岗位 / 对象 / 后缀
# ═══════════════════════════════════════════════════════════════


def parse_catalog_filename(filename: str, department: str = "") -> CatalogKey:
    """文件名 → 岗位、适用对象、后缀。

    括号里按「-」切段：
    - 三段及以上：第一段是部门简称（带不带编号都行，「提炼一六部」这类笔误也一并略过），
      第二段是岗位，其余拼成对象；
    - 只有两段：第一段是所选部门的简称时略过它（「质量保证-多黏菌素E甲磺酸钠」，岗位要从标题行补），
      否则第一段就是岗位（「岗位职责二-发酵工程一部」「管理制度-人事制度」）。
    """
    stem = re.sub(r"\.(docx?|xlsx?)$", "", filename.strip(), flags=re.IGNORECASE)
    tail = re.search(r"-\s*中英文(.*)$", stem)
    head, suffix = (stem[: tail.start()], tail.group(1)) if tail else (stem, "")
    segments = [seg.strip() for seg in _extract_inner(head).split("-") if seg.strip()]
    if segments and (
        len(segments) >= 3 or _looks_like_department(segments[0], department)
    ):
        segments = segments[1:]
    if not segments:
        raise ValueError(
            f"文件名「{filename}」里认不出岗位，请按「文件目录(部门简称-岗位-对象) -中英文.doc」命名"
        )
    position_name, *rest = segments
    subject = "-".join(rest)
    # 「产品检验-(四）阿夫拉纳」「产品检验-（二）-帕司烟肼」：岗位自己的序号被连字符拆到了下一段，拼回岗位名
    stray = re.match(r"^[(（][^)）]{1,6}[)）]", subject)
    if stray and not re.search(r"[)）]$", position_name):
        position_name += stray.group(0)
        subject = subject[stray.end() :]
    # 对象名首尾的「-」是文件名里的连字符残留
    subject = subject.strip("-").strip()
    return CatalogKey(
        position_name=normalize_directory_name(
            re.sub(r"^\d{1,3}(?=[\u4e00-\u9fff])", "", position_name)
        ),
        subject=normalize_directory_name(subject),
        variant=re.sub(r"^[-\s]+", "", suffix.strip())[:64],
    )


def _extract_inner(head: str) -> str:
    """取括号里的那段。按括号层数找配对：文件名常少半边括号，没闭合就取到末尾。"""
    opening = re.search(r"[(（]", head)
    if opening is None:
        return re.sub(r"^(?:文件目录|REC-\d+)", "", head).strip(" ()（）")
    depth = 0
    for i in range(opening.start(), len(head)):
        if head[i] in "(（":
            depth += 1
        elif head[i] in ")）":
            depth -= 1
            if depth == 0:
                return head[opening.start() + 1 : i]
    return head[opening.start() + 1 :]


def _looks_like_department(segment: str, department: str) -> bool:
    """文件名第一段是不是上传所选部门的简称（「发酵一部47」↔ 发酵工程一部，「质量保证」↔ 质量保证部（QA部））。"""
    stripped = re.sub(r"\d+$", "", segment)
    if not department or len(stripped) < 2:
        return False
    core = re.sub(r"[(（].*?[)）]", "", department).replace("工程", "")
    return core.startswith(stripped)


def normalize_directory_name(text: str) -> str:
    """岗位 / 对象名统一成全角括号：文件名里「精制生产(二)」「精制生产（二)」是同一个岗位。"""
    return text.strip().replace("(", "（").replace(")", "）")


# ═══════════════════════════════════════════════════════════════
# 编号
# ═══════════════════════════════════════════════════════════════


def normalize_sop_number(raw: str) -> tuple[str, str | None]:
    """文档里的编号 → (去版本号的编号, 版本)。认不出抛 ValueError。

    过时库、SOP 目录、导入三处都按这里的结果比对；笔误纠正（S0P → SOP、部门段补零）只在这里做。
    """
    match = _NUMBER_RE.match(re.sub(r"\s+", "", raw))
    if not match:
        raise ValueError(f"「{raw}」不是有效的文件编号")
    # 类型段里夹在字母之间的数字 0 是字母 O 的笔误（S0P → SOP）
    type_ = re.sub(r"0(?=[A-Za-z])", "O", match.group("type")).upper()
    number = f"{type_}.{match.group('dept').zfill(2)}.{match.group('serial')}"
    if len(number) > 64:
        # review 12：sop_number 列宽 64，超长抛 ValueError——导入流程记成单文件失败，不拖垮整批
        raise ValueError(f"文件编号「{number}」过长（超过 64 字符），无法导入")
    return number, match.group("version") or match.group("glued")


def _match_number(cell_text: str) -> bool:
    """这一格是不是文件编号。"""
    return _NUMBER_RE.match(re.sub(r"\s+", "", cell_text)) is not None


# ═══════════════════════════════════════════════════════════════
# 行 → 条目
# ═══════════════════════════════════════════════════════════════


def _parse_entry(
    cells: list[list[str]],
    number_cell: int,
    file_type: str,
    row_no: int,
    warnings: list[str],
) -> CatalogEntry | None:
    raw_number = "".join(cells[number_cell])
    try:
        number, version = normalize_sop_number(raw_number)
    except ValueError as e:
        warnings.append(f"表格第 {row_no} 行：{e}，已跳过")
        return None
    canonical = f"{number}.{version}" if version else number
    if re.sub(r"\s+", "", raw_number).upper() != canonical:
        warnings.append(
            f"表格第 {row_no} 行：编号「{raw_number}」写法不规范，已按「{number}」入库"
        )
    rest = [cell for i, cell in enumerate(cells) if i != number_cell]
    name, name_en = _split_name(rest)
    if not name:
        warnings.append(f"表格第 {row_no} 行：编号 {number} 缺少文件名称，已跳过")
        return None
    return CatalogEntry(
        sop_number=number,
        file_name=name,
        file_name_en=name_en,
        file_type=file_type,
        version=version,
        raw_number=raw_number[:64],
        effective_date=_parse_date(rest),
        seq=_parse_seq(cells, number_cell),
    )


def _is_noise(paragraph: str) -> bool:
    """序号、生效日期这些格子不参与取文件名称。"""
    return bool(
        _INDEX_RE.match(paragraph)
        or _DATE_CN_RE.search(paragraph)
        or _DATE_NUM_RE.match(paragraph)
    )


def _split_name(cells: list[list[str]]) -> tuple[str, str | None]:
    """编号以外的格子 → (中文名, 英文名)。中英文可能各占一段，也可能挤在同一段里用空格隔开。"""
    paragraphs = [p for cell in cells for p in cell if not _is_noise(p)]
    for i, paragraph in enumerate(paragraphs):
        if not _CJK_RE.search(paragraph):
            continue
        zh, en = _split_zh_en(paragraph)
        # 中文段后面紧跟的纯英文段是它的英文名
        english = en or next(
            (p for p in paragraphs[i + 1 :] if not _CJK_RE.search(p)), None
        )
        return zh[:256], english[:512] if english else None
    # 没有中文：第一段文本就是名称
    if not paragraphs:
        return "", None
    return paragraphs[0][:256], paragraphs[1][:512] if len(paragraphs) > 1 else None


def _split_zh_en(text: str) -> tuple[str, str | None]:
    """「中文        英文」→ 两段。先按连续两个以上的空白切；切不开再看「空格后是英文、且后面再没有中文」。"""
    parts = re.split(r"[ \t\u3000]{2,}", text, maxsplit=1)
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    single = re.search(r"\s+(?=[A-Za-z(])", text)
    if single and not _CJK_RE.search(text[single.end() :]):
        return text[: single.start()].strip(), text[single.end() :].strip()
    return text.strip(), None


def _parse_date(cells: list[list[str]]) -> date | None:
    for paragraph in (p for cell in cells for p in cell):
        match = _DATE_CN_RE.search(paragraph)
        if match:
            return _safe_date(*(int(g) for g in match.groups()))
        numeric = _DATE_NUM_RE.match(paragraph.strip())
        if numeric:
            return _safe_date(*(int(g) for g in numeric.groups()))
    return None


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        # 日期写错了（如 2026年02月30日）：宁可留空也不让整份文件导不进来
        return None


def _parse_seq(cells: list[list[str]], number_cell: int) -> int | None:
    for i, cell in enumerate(cells):
        if i != number_cell and len(cell) == 1 and _INDEX_RE.match(cell[0]):
            return int(cell[0])
    return None


# ═══════════════════════════════════════════════════════════════
# 表头 / 分节
# ═══════════════════════════════════════════════════════════════


def _is_header(text: str) -> bool:
    compact = re.sub(r"\s+", "", text).lower()
    return any(key in compact for key in _HEADER_KEYS)


def _split_title(paragraph: str) -> tuple[str, str] | None:
    """标题行首段「大类：对象」→ (大类, 对象)；不是这个写法返回 None。"""
    chinese = _split_zh_en(paragraph)[0]
    if "：" not in chinese and ":" not in chinese:
        return None
    left, right = (part.strip() for part in re.split(r"[：:]", chinese, maxsplit=1))
    return (left, right) if left and right else None


def _file_type_of(text: str) -> str | None:
    """「记录 / Record」「REC 记录」→ 记录，「标准文件 / Standard Document」→ 标准文件；别的不是分节标题。

    英文只认开头：标题行里夹着 record 字样的不能被当成「记录」分节。
    """
    compact = re.sub(r"\s+", "", text)
    if "记录" in compact[:8] or re.match(r"records?", compact, flags=re.IGNORECASE):
        return FILE_TYPE_RECORD
    if "标准文件" in compact[:8] or re.match(
        r"standarddocuments?", compact, flags=re.IGNORECASE
    ):
        return FILE_TYPE_STANDARD
    return None


# ═══════════════════════════════════════════════════════════════
# 文档 → 行
# ═══════════════════════════════════════════════════════════════


# review 12：docx 解压后主文档 XML 的上限——20MB 的压缩包解压可以远超，解析前先看 zip 元数据
MAX_DOCX_XML_BYTES = 200 * 1024 * 1024


def read_document_rows(content: bytes) -> list[list[list[str]]]:
    """Word 文档正文里的表格 → 行 → 单元格 → 段落（.doc 直读，.docx 走 python-docx）。"""
    if content.startswith(b"\xd0\xcf\x11\xe0"):
        from app.modules.hr.legacy_word import read_legacy_word_rows

        return read_legacy_word_rows(content)
    if not _is_docx(content):
        raise ValueError("仅支持 GMP 文件目录的 Word 文档（.doc / .docx）")
    # review 12：.docx 是 zip——解析前先看 word/document.xml 的解压后大小，
    # 超限直接报「文件异常」，防止 20MB 压缩包炸出几百 MB 的 XML 拖垮进程内存
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        info = zf.getinfo("word/document.xml")
        if info.file_size > MAX_DOCX_XML_BYTES:
            raise ValueError("文件异常：文档内容过大，请检查文件是否损坏")
    from docx import Document
    from docx.oxml.ns import qn

    rows: list[list[list[str]]] = []
    # 纵向合并的格子只在起始行有文字，续行里是空的：按所在列把文字带下去
    carried: dict[int, list[str]] = {}
    for tr in Document(io.BytesIO(content)).element.body.iter(qn("w:tr")):
        cells: list[list[str]] = []
        column = 0
        for tc in tr.iter(qn("w:tc")):
            span, merges_down, continues = _cell_props(tc)
            if continues:
                paragraphs = carried.get(column, [])
            else:
                paragraphs = []
                for p in tc.iter(qn("w:p")):
                    # 软回车（w:br / w:cr）记成换行：中英文件名常靠它分段
                    paragraphs.extend(
                        part.strip()
                        for part in _paragraph_text(p).split("\n")
                        if part.strip()
                    )
                if merges_down:
                    carried[column] = paragraphs
                else:
                    carried.pop(column, None)
            cells.append(paragraphs)
            column += span
        rows.append(cells)
    return rows


def _cell_props(tc: object) -> tuple[int, bool, bool]:
    """单元格的横向跨列数、是不是纵向合并的起始格、是不是纵向合并的续格。"""
    from docx.oxml.ns import qn

    props = tc.find(qn("w:tcPr"))  # type: ignore[attr-defined]
    span = props.find(qn("w:gridSpan")) if props is not None else None
    merge = props.find(qn("w:vMerge")) if props is not None else None
    merge_value = merge.get(qn("w:val")) if merge is not None else None
    continues = merge is not None and merge_value in (None, "continue")
    return (
        (int(span.get(qn("w:val"))) if span is not None else 1),
        merge_value == "restart",
        continues,
    )


def _paragraph_text(p: object) -> str:
    from docx.oxml.ns import qn

    out: list[str] = []
    for node in p.iter():  # type: ignore[attr-defined]
        if node.tag == qn("w:t"):
            out.append(node.text or "")
        elif node.tag in (qn("w:br"), qn("w:cr")):
            out.append("\n")
        elif node.tag == qn("w:tab"):
            out.append("\t")
    return "".join(out)


def _is_docx(content: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            return "word/document.xml" in zf.namelist()
    except Exception:
        return False
