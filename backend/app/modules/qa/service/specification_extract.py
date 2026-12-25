"""质量标准（文件类型 SPECIFICATION）的结构化提取：提示词 + 确定性复判。

输入是 docx_text 直读出的行式文本（不调 OCR）。模型只负责把文本整理成固定
JSON；文件编号与版本号的拆分、草案判定、方法编号格式、完整性对账都在这里
重算。模型结果是草稿：核对提示随预览返回，人工确认后才落库。
项目行只取检验项目（中/英）和检验方法（编号、来源）——大类与合格标准不提取。
项目名列多行同名的（三行都叫「鉴别」），项目名要区分开，写法与 COA 提取同一规则：
标准列开头是序号字母或没有限定语的写成「项目名-区分词」（鉴别-紫外），开头有限定语的
把限定语合入项目名。派生出来的名字原文里没有，复判按它所在那一行的单元格核对。
项目格里打上去的序号字母（B.氯化物鉴别）不属于项目名，复判时去掉，与 COA 客户标准的叫法一致。
结构里的字段全部可空——质量标准文件不一定有这些信息，缺了不报错。
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from app.modules.qa.service.coa.docx_parse import normalize, parse_date_text
from app.modules.qa.service.docx_text import iter_table_rows

SPECIFICATION_TYPE_CODE = "SPECIFICATION"
SPECIFICATION_KIND = "specification"
SPECIFICATION_SCHEMA_VERSION = 1
SPECIFICATION_PROMPT_VERSION = "specification-extract-v3"

SPECIFICATION_PROMPT = """你是制药 QA 系统的数据抽取器。文档是一份产品内控质量标准（In-house Specification）由 Word 直接读出的全文文本：段落逐行给出；表格的每一行以「表N 第M行:」开头，单元格用「 | 」分隔，同一单元格里的多段文字用「 / 」分隔；跨行合并的单元格（如纵向合并的大类、多个项目共用的检验方法编号）在每一行都会重复出现。版式可能各不相同，请抽取结构化数据，只输出一个 json 对象，不要输出任何其他文字。

json 结构（字段名固定，所有字段必须出现；文档里没有的信息填 null 或空数组，不要编造）：
{
  "file_no": "文件编号原文，如 SOP.02.3205.010；以「文件编号」标签后面的编号为准，不要取成检验方法编号或取样操作规程编号",
  "version": "文件版本号，如 010；通常就是文件编号的末段",
  "title": "文件标题的中文部分（不含英文、不含日期），如 盐酸万古霉素（冻干粉）内控质量标准-USP",
  "title_en": "文件标题的英文部分",
  "effective_date": "生效日期，格式 YYYY-MM-DD；未生效/草案为 null",
  "issuing_department": "颁发部门",
  "is_draft": "是否草案/未生效文件（true/false）",
  "history_last_version": "文件历史（版本变更记录）表中最后一行的版本号；没有这张表为 null",
  "product": {
    "generic_name": "通用名（中文）", "generic_name_en": "通用名英文", "cas_no": "CAS号",
    "product_codes": ["产品代码，可多个"], "product_symbols": ["产品代号，可多个"],
    "storage": "储存条件", "shelf_life": "有效期"
  },
  "remark": "检验项目表下方备注行的原文，不带行首的「备注：」三个字",
  "items": [
    {
      "seq": "序号（原样）",
      "name_cn": "检验项目中文名：逐字照抄项目单元格里的全部中文及其后括号内的标注，包括尾部的星号（如 溶解度*、EDTA**、杂质A (RRT≈ 0.82)），不要省略、不要简化；名字被拆成多段的按原顺序拼成一个（吸光度 / (370nm) → 吸光度(370nm)）；项目名列多行同名的按抽取规则 4 起名",
      "name_en": "项目英文名：同样逐字照抄项目单元格里的英文，不要省略、不要简化",
      "method_code": "检验方法编号，如 SOP.03.5214；原文没有则 null",
      "method_source": "方法来源原文"
    }
  ]
}

抽取规则：
1. items 按检验项目表逐行输出，表格的每一行输出一条，不遗漏、不合并、不聚合；同一项目名下有多行不同标准或方法的（如「外观」下两行），逐行输出；
2. 项目表的表头行（序号/检验项目/合格标准/检验方法/方法来源）和末尾的「备注」行不是检验项目，备注放进 remark；
3. 只提取检验项目和检验方法：表里的大类列、合格标准列不要输出。有的表在「检验项目」下面再分两格——前一格是大类（如 有关物质、微生物限度），后一格才是项目名；这种行只取后一格，前一格丢掉。例：「7 | 有关物质 / Related substance | 任何单一杂质 / Any impurity | 供试品… | SOP.03.5272 | JP专论 / JP monograph」这一行输出 name_cn=任何单一杂质、name_en=Any impurity。项目名紧挨在合格标准的左边，按这个位置找；
4. 项目名列多行同名（跨行合并，几行共用同一个名称）而合格标准各不相同时，这几行的项目名必须互不相同，按合格标准开头的内容分两种写法。只出现一次的项目名不适用，照抄项目格，不要把合格标准开头的词换成项目名（例：项目名「残留溶剂」、合格标准「乙醇Ethanol / ≤5000ppm」，name_cn 仍是「残留溶剂」）：
   ① 合格标准开头有限定语的，把限定语合入项目名，name_en 同样合入对应的英文限定语。例：项目名「在万古霉素B之前洗脱的其他任意杂质」、合格标准「任意单个杂质≤0.8%」→ name_cn「在万古霉素B之前洗脱的任意单个杂质」；合格标准「＞0.30%的杂质不得超过5个」→ name_cn「在万古霉素B之前洗脱的＞0.30%的杂质」；
   ② 合格标准开头只是 A./B./C. 这类序号字母、或者没有限定语的，在项目名后面加「-」和一个简短的中文区分词（取该行合格标准里最有辨识度的词，2～6 个字），不要用字母序号区分；name_en 同样加「-」和对应的英文区分词。例：三行的项目名都是「鉴别」，合格标准分别是「紫外-可见光谱谱图与对照品一致。」「红外吸收图谱与对照品的图谱一致。」「氯化物的鉴别反应。」→ name_cn 依次为 鉴别-紫外、鉴别-红外、鉴别-氯化物，name_en 依次为 Identification-UV、Identification-IR、Identification-Chloride；
5. 项目单元格里中文与英文相连或分段的，拆成中英两个字段（外观Appearance → 外观 / Appearance）；项目名只有英文或代号、没有中文的（pH、RS1、D10），name_cn 和 name_en 都填它；括号标注跟在英文后面的（杂质A Impurity A (RRT≈ 0.82)），中英两个字段都带上标注；
6. 所有文本照抄原文，保留全角字符与原文标点，禁止规范化改写；按规则 4 ① ② 调整过的项目名除外。"""

# 成片串列、同名多行没区分后的重试在提示词后面追加这一段：同样的提示词原样再发一遍，
# 多半还是取错格。典型错法是表里「大类 / 项目」分成两格的行，把大类那格当成了项目名
SPECIFICATION_RETRY_HINT = """

上一次输出有若干行的项目名取错了格，请逐行按表头位置重新对齐：项目名必须是与表头「检验项目」对齐的那一格（紧挨在合格标准左边）的内容；有的行在它前面还有一格大类（如 有关物质、微生物限度），那一格不要输出，更不要当成项目名。
项目名列多行同名的（如三行都叫「鉴别」），每一行都要起不同的名字，不要输出几行同名的项目：合格标准开头是 A./B./C. 这类序号字母或没有限定语的，写成「项目名-区分词」（鉴别-紫外、鉴别-红外、鉴别-氯化物）。"""

# 文件编号四段（SOP.02.3205.010），可带草案前缀 (CA)；检验方法编号只有三段
_FILE_NO = r"(?:\(?\s*CA\s*\)?\s?)?[A-Z]{2,6}\.\d{2}\.\d{3,5}\.\d{2,3}"
_FILE_NO_ANCHOR_RE = re.compile(rf"文件编号\s*[:：]?\s*\|?\s*({_FILE_NO})", re.I)
_METHOD_TOKEN_RE = re.compile(r"\b[A-Z]{2,6}\.\d{2}\.\d{3,5}\b")
_METHOD_CODE_RE = re.compile(r"^[A-Z]{2,6}\.\d{2}\.\d{3,5}$")
_ITEM_HEADER_RE = re.compile(r"检验方法|Test method")
_HISTORY_HEADER_RE = re.compile(r"版本号|版次|[Vv]ersion")
_VERSION_CELL_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3})?$")
_DRAFT_PREFIX_RE = re.compile(r"^\(\s*CA\s*\)\s*")
# 页眉「生效日期 | ——」：批准后才会填日期，横线即未生效
_DRAFT_DATE_RE = re.compile(r"生效日期\s*[:：]?\s*\|?\s*(?:——|—+|-{2,})")
# 备注行行首的「备注：」是表格里的标签，界面显示时自己会加；模型有时把它抄进正文
_REMARK_LABEL_RE = re.compile(r"^备注\s*[:：]?\s*")
# 项目名尾部的星号是脚注标记（*、**、***），中英文名里都带
_TRAILING_STARS_RE = re.compile(r"\*+$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LIST_SPLIT_RE = re.compile(r"[、,，;；/\s]+")
# 项目格 / 项目名开头的序号字母（B.氯化物鉴别、B、氯化物鉴别）：打上去的文字，不属于项目名
_SEQUENCE_LETTER_RE = re.compile(r"^([A-Z])[.、．]\s*", re.I)

# build_specification 的返回：(结构化数据, 核对提示, {行号: 提示}, 拒收原因)
SpecificationBuildResult = tuple[dict[str, Any], list[str], dict[int, str], str | None]


def _text(value: Any) -> str | None:
    """非空字符串规整；其余（None/数字/空串）→ None。"""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _text_list(value: Any) -> list[str]:
    """字符串数组；模型给了单个字符串（顿号/逗号分隔）时拆开。"""
    values = (
        _LIST_SPLIT_RE.split(value) if isinstance(value, str) else list(value or [])
    )
    return [v.strip() for v in values if isinstance(v, str) and v.strip()]


def _rows_after(
    rows: list[tuple[str, int, int, list[str]]], index: int
) -> list[list[str]]:
    """同一张表里第 index 行之后的各行单元格（表格行在文本里连续出现）。"""
    prefix, number = rows[index][0], rows[index][1]
    following: list[list[str]] = []
    for prefix_, number_, _, cells in rows[index + 1 :]:
        if (prefix_, number_) != (prefix, number):
            break
        following.append(cells)
    return following


def _find_table(
    rows: list[tuple[str, int, int, list[str]]], header: re.Pattern[str]
) -> list[list[str]] | None:
    """表头里某格命中 header 的第一张表，返回其表头之后的各行；找不到返回 None。"""
    found = _find_header(rows, header)
    return found[1] if found else None


def _find_header(
    rows: list[tuple[str, int, int, list[str]]], header: re.Pattern[str]
) -> tuple[list[str], list[list[str]]] | None:
    """表头里某格命中 header 的第一张表：返回 (表头单元格, 其后的各行)。"""
    for index, (_, _, _, cells) in enumerate(rows):
        if any(header.search(cell) for cell in cells):
            return cells, _rows_after(rows, index)
    return None


# 项目表表头里各列的关键词：定位「检验项目 / 合格标准 / 检验方法」列，供列对齐复判
_HEADER_NAME_RE = re.compile(r"项目|[Ii]tems?|名称|[Nn]ame")
_HEADER_NOT_NAME_RE = re.compile(r"方法|[Mm]ethod|来源|[Ss]ource|标准|[Ss]pec")
_HEADER_SPEC_RE = re.compile(r"标准|[Ss]pec")
_HEADER_METHOD_RE = re.compile(r"方法|[Mm]ethod")
_HEADER_SOURCE_RE = re.compile(r"来源|[Ss]ource")


def _header_index(
    cells: list[str], match: re.Pattern[str], exclude: re.Pattern[str] | None = None
) -> int | None:
    """表头里第一格命中 match 且不含 exclude 的列下标。"""
    for index, cell in enumerate(cells):
        if match.search(cell) and not (exclude and exclude.search(cell)):
            return index
    return None


def _compact(value: str) -> str:
    """比对用：NFKC 归一、去空白与「/」分段符、转小写。"""
    return re.sub(r"[\s/]", "", normalize(value)).lower()


# 项目名里的括号标注自成一段：(RRT≈ 0.82)、(370nm)
_ANNOTATION_RE = re.compile(r"[^()（）]+|[（(][^()（）]*[）)]")


def _name_tokens(value: str) -> list[str]:
    """项目名 → 比对用的碎片（已 compact）：按空白拆开，括号标注各自成段。

    单元格「杂质B / Impurity B (B1+B2)B1 / (RRT≈ 0.69)」会被整理成
    「杂质B B1 (RRT≈ 0.69)」，整串去比永远对不上；逐碎片都在原文里才算对上。
    """
    tokens: list[str] = []
    for segment in _ANNOTATION_RE.findall(value):
        if segment[0] in "(（":
            tokens.append(_compact(segment))
        else:
            tokens.extend(_compact(part) for part in segment.split())
    return [token for token in tokens if token]


def _column_cells(
    header: list[str],
    data_rows: list[list[str]],
    items: list[dict[str, Any]],
    column: re.Pattern[str],
    exclude: re.Pattern[str] | None = None,
) -> list[str | None]:
    """能逐行配对时，每条项目在原文里对应的那一列单元格；配不上的行给 None。

    数据行比表头多一格（大类、项目拆成两列）时各列顺移一格。只在表头认得出列、
    且行数与提取条数一致时才配对。
    """
    at = _header_index(header, column, exclude)
    if at is None or len(data_rows) != len(items):
        return [None] * len(items)
    matched: list[str | None] = []
    for cells in data_rows:
        offset = len(cells) - len(header)
        in_range = offset in (0, 1) and at + offset < len(cells)
        matched.append(cells[at + offset] if in_range else None)
    return matched


def _name_cells(
    header: list[str], data_rows: list[list[str]], items: list[dict[str, Any]]
) -> list[str | None]:
    """每条项目在原文里对应的「检验项目」单元格（配对条件见 _column_cells）。"""
    return _column_cells(header, data_rows, items, _HEADER_NAME_RE, _HEADER_NOT_NAME_RE)


# 列对齐复判的逐行提示；ai_import 按其中的「对不上」数串列的行数
_SHIFTED_MESSAGE = "项目名与原文该行「检验项目」列对不上，可能串列，请核对"


def _sequence_letter(value: str) -> str:
    """项目格 / 项目名开头的序号字母（B.氯化物鉴别 → B）；没有返回空串。"""
    match = _SEQUENCE_LETTER_RE.match(value)
    return match.group(1).upper() if match else ""


def _copied_name(cn_tokens: list[str], en_tokens: list[str], cell: str) -> bool:
    """项目名是不是照抄这一格：中英文每个碎片都在格里。

    单元格「杂质A Impurity A (RRT≈0.82)」的标注排在英文之后，整串去比会误判，
    逐碎片比。中文主名还必须是这一格的开头：大类「鉴别」是项目名「氯化物鉴别」
    的一部分，只查「包不包含」拦不住把大类当项目名的串列。只有英文或代号的项目
    （pH、RS1）没有「中文主名」，只查包含。
    """
    if any(token not in cell for token in (*cn_tokens, *en_tokens)):
        return False
    return not (
        cn_tokens and _CJK_RE.search(cn_tokens[0]) and not cell.startswith(cn_tokens[0])
    )


def _split_suffix(name_cn: str, name_en: str, cell: str) -> str | None:
    """「鉴别-紫外」对着原文格「鉴别identification」拆出区分词；拆不出来返回 None。

    「-」前面的原名必须是这一格的开头，原名后面紧跟的得是英文名的开头——
    「N-亚硝基-万古霉素」这种本来就带「-」的名字整串都在格里，走不到这里。
    """
    parts = name_cn.split("-")
    if len(parts) < 2 or not cell:
        return None
    en_head = _compact(name_en.split("-")[0]) if name_en else ""
    for cut in range(1, len(parts)):
        base = _compact("-".join(parts[:cut]))
        rest = cell[len(base) :] if base and cell.startswith(base) else None
        if rest is None or (rest and en_head and not rest.startswith(en_head)):
            continue
        return "-".join(parts[cut:])
    return None


def _merged_qualifier(name_cn: str, cell: str) -> str | None:
    """「在万古霉素B之前洗脱的任意单个杂质」= 原文格的前半段 + 合入的限定语；返回限定语。

    原文格是「…洗脱的其他任意杂质」：名字与这一格逐字相同的前缀之后剩下的那一段
    就是限定语。对不上（名字不是从这一格开头、剩下的太短）返回 None。
    """
    name = _compact(name_cn)
    keep = 0
    while keep < min(len(name), len(cell)) and name[keep] == cell[keep]:
        keep += 1
    qualifier = name[keep:]
    # 前缀和限定语各至少两个字：只蹭上一个字的不算合入
    return qualifier if keep >= 2 and len(qualifier) >= 2 else None


def _row_name_problem(
    item: dict[str, Any],
    name_cell: str,
    spec_cell: str | None,
    row_text: str,
    *,
    duplicate: bool,
) -> str | None:
    """项目名与它所在那一行的原文对不对得上；对不上返回提示，对得上返回 None。

    照抄的名字，和按规则派生的名字（「项目名-区分词」「合入限定语」）都算对得上。
    派生的名字原文里没有这种写法，只能对着这一行核：区分词要出现在这一行的合格标准里，
    合入的限定语必须是合格标准的开头——定位不到合格标准列时退回按整行找；
    合入限定语只可能是项目名列多行同名的行。
    """
    name_cn = str(item.get("name_cn") or "")
    # 项目格开头的序号字母不属于项目名：比之前去掉，模型自己没抄它也算照抄
    cell = _SEQUENCE_LETTER_RE.sub("", _compact(name_cell), count=1)
    cn_tokens = _name_tokens(name_cn)
    # 英文名的区分词不核（两种文字各取各的词），只核「-」前面的原名
    en_tokens = [
        token if token in cell else _compact(token.split("-")[0])
        for token in _name_tokens(str(item.get("name_en") or ""))
    ]
    en_tokens = [token for token in en_tokens if token]
    if _copied_name(cn_tokens, en_tokens, cell):
        return None
    spec = _compact(spec_cell) if spec_cell is not None else None
    suffix = _split_suffix(name_cn, str(item.get("name_en") or ""), cell)
    if suffix:
        # 区分词必须出自这一行：模型自己编的词对用户没有辨识度
        wanted = _compact(suffix)
        if wanted in (spec if spec is not None else row_text):
            return None
        return f"项目名「{name_cn}」的区分词与原文这一行对不上，请核对"
    # 合入限定语的行只核中文：英文名是译名，模型会把限定语意译成自己的词
    # （任意单个杂质 → Any individual impurity），原文里逐词找不到很正常
    qualifier = _merged_qualifier(name_cn, cell) if duplicate else None
    if qualifier and (
        spec.startswith(qualifier) if spec is not None else qualifier in row_text
    ):
        return None
    return _SHIFTED_MESSAGE


def _column_shift_rows(
    header: list[str], data_rows: list[list[str]], items: list[dict[str, Any]]
) -> tuple[dict[int, str], set[int]]:
    """列对齐复判：按表头的「检验项目」「检验方法」列逐行核对提取结果。

    返回 ({行号: 提示}, 项目名核对通过的行号)。核对通过的行不必再做「整串在原文里
    找得到」的检查——派生的名字按定义找不到。
    """
    method_at = _header_index(header, _HEADER_METHOD_RE, _HEADER_SOURCE_RE)
    name_cells = _name_cells(header, data_rows, items)
    spec_cells = _column_cells(header, data_rows, items, _HEADER_SPEC_RE)
    # 项目名列多行同名 = 原文格相同的那几行（纵向合并的续行是空格，不算）
    cell_counts = Counter(
        _compact(cell) for cell in name_cells if cell and _compact(cell)
    )
    shifted: dict[int, str] = {}
    name_ok: set[int] = set()
    # 配得上时每条都有对应的那一格；配不上（行数不一致）时每条都是 None，直接跳过
    for row_no, item in enumerate(items, start=1):
        name_cell_text = name_cells[row_no - 1]
        if name_cell_text is None:
            continue
        cells = data_rows[row_no - 1]
        problem = _row_name_problem(
            item,
            name_cell_text,
            spec_cells[row_no - 1],
            _compact(" ".join(cells)),
            duplicate=cell_counts[_compact(name_cell_text)] > 1,
        )
        if problem is None:
            name_ok.add(row_no)
        else:
            shifted[row_no] = problem
        method = _compact(str(item.get("method_code") or ""))
        offset = len(cells) - len(header)
        if (
            method
            and method_at is not None
            and method_at + offset < len(cells)
            and method not in _compact(cells[method_at + offset])
        ):
            shifted[row_no] = (
                f"方法编号 {method.upper()} 与原文该行「检验方法」列对不上，请核对"
            )
    return shifted, name_ok


def _data_rows(following: list[list[str]]) -> list[list[str]]:
    """表头之后的数据行：去掉只有一格的备注行。"""
    return [
        cells for cells in following if sum(1 for cell in cells if cell.strip()) >= 2
    ]


def _history_last_version(rows: list[tuple[str, int, int, list[str]]]) -> str | None:
    """文件历史表最后一行的版本号；没有这张表返回 None。"""
    versions = [
        version
        for cells in _find_table(rows, _HISTORY_HEADER_RE) or []
        for version in [
            next((c.strip() for c in cells if _VERSION_CELL_RE.match(c.strip())), None)
        ]
        if version
    ]
    return versions[-1] if versions else None


def normalize_specification_structure(data: dict[str, Any]) -> dict[str, Any]:
    """落库前的规整（就地修改）：行号按顺序重排、方法编号转大写。"""
    items = data.get("items")
    if not isinstance(items, list):
        return data
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        item["row_no"] = index
        method = item.get("method_code")
        item["method_code"] = str(method).strip().upper() or None if method else None
    return data


def _same_version(left: str, right: str) -> bool:
    """版本号比较忽略前导零（010 与 10 是同一版）。"""
    if left.isdigit() and right.isdigit():
        return int(left) == int(right)
    return left == right


def _split_file_no(file_no_full: str) -> tuple[str, str | None, bool]:
    """完整编号 → (台账编号, 版本号, 是否草案前缀)。版本号只认四段编号的末段。"""
    upper = re.sub(r"\s+", "", file_no_full.upper())
    is_draft = bool(_DRAFT_PREFIX_RE.match(upper))
    base = _DRAFT_PREFIX_RE.sub("", upper).strip(".")
    segments = base.split(".")
    if len(segments) >= 4 and segments[-1].isdigit():
        return ".".join(segments[:-1]), segments[-1], is_draft
    return base, None, is_draft


def draft_reason(*file_nos: str | None, title: str | None = None) -> str | None:
    """草案特征：文件编号带 (CA) 前缀，或标题含「草案」。不是草案返回 None。

    台账口径「草案不进台账」在预览（build_specification）和确认（confirm_import）
    两处都靠它。
    """
    for value in file_nos:
        text = (value or "").strip().upper()
        if text and _DRAFT_PREFIX_RE.match(text):
            return "文件编号带 (CA) 前缀"
    if title and "草案" in title:
        return "标题含「草案」"
    return None


def _sync_trailing_stars(
    name_cn: str | None, name_en: str | None, compact: str
) -> tuple[str | None, str | None, bool]:
    """中英文名的尾部星号对齐：一边漏了照另一边补，补之前先确认带星号的写法在原文里确实有。

    返回 (中文名, 英文名, 两边星号数量对不上)——对不上只提示，不替模型猜。
    """
    cn_stars = _TRAILING_STARS_RE.search(name_cn or "")
    en_stars = _TRAILING_STARS_RE.search(name_en or "")
    if (
        name_en
        and not en_stars
        and cn_stars
        and _compact(name_en + cn_stars.group(0)) in compact
    ):
        name_en += cn_stars.group(0)
        en_stars = _TRAILING_STARS_RE.search(name_en)
    if (
        name_cn
        and not cn_stars
        and en_stars
        and _compact(name_cn + en_stars.group(0)) in compact
    ):
        name_cn += en_stars.group(0)
        cn_stars = _TRAILING_STARS_RE.search(name_cn)
    mismatch = bool(
        name_cn
        and name_en
        and cn_stars
        and en_stars
        and cn_stars.group(0) != en_stars.group(0)
    )
    return name_cn, name_en, mismatch


def build_specification(payload: dict[str, Any], text: str) -> SpecificationBuildResult:
    """模型载荷 + 原文 → (结构化数据, 核对提示, 逐行提示, 拒收原因)。

    核对提示只提示不拦截；拒收原因非空时调用方应拒绝导入（草案不进台账）。
    """
    flags: list[str] = []
    rows = list(iter_table_rows(text))
    compact = _compact(text)

    # ── 文件编号：原文「文件编号」标签后的编号优先，模型结果只作补充与对照 ──
    anchor = _FILE_NO_ANCHOR_RE.search(text)
    model_no = _text(payload.get("file_no"))
    if anchor:
        file_no_full = anchor.group(1)
        if model_no and re.sub(r"\s+", "", model_no.upper()) != re.sub(
            r"\s+", "", file_no_full.upper()
        ):
            flags.append(
                f"文件编号按原文「文件编号」处取为 {file_no_full}，模型给出的是 {model_no}，请核对"
            )
    else:
        file_no_full = model_no or ""
        if file_no_full:
            flags.append(
                f"原文里没有定位到「文件编号」标签，文件编号 {file_no_full} 取自模型，请核对"
            )
    document_no, version, prefix_draft = _split_file_no(file_no_full)
    version = version or _text(payload.get("version"))

    title = _text(payload.get("title"))
    draft_reasons = []
    if prefix_draft:
        draft_reasons.append("文件编号带 (CA) 前缀")
    if reason := draft_reason(title=title):
        draft_reasons.append(reason)
    if payload.get("is_draft") is True:
        draft_reasons.append("文件标注为未生效")
    if _DRAFT_DATE_RE.search(text):
        draft_reasons.append("生效日期未填写（——）")
    reject = (
        f"识别为草案或未生效文件（{'、'.join(draft_reasons)}），草案不进台账"
        if draft_reasons
        else None
    )

    history_last = _history_last_version(rows) or _text(
        payload.get("history_last_version")
    )
    if version and history_last and not _same_version(version, history_last):
        flags.append(
            f"版本号 {version} 与文件历史表最后一行 {history_last} 不一致，请核对"
        )

    effective = parse_date_text(_text(payload.get("effective_date")))
    product_raw = payload.get("product")
    raw_product: dict[str, Any] = product_raw if isinstance(product_raw, dict) else {}
    remark = _text(payload.get("remark"))
    remark = _REMARK_LABEL_RE.sub("", remark).strip() or None if remark else None

    # ── 逐行：只取项目名与方法编号，方法编号转大写；大类、合格标准不落结构 ──
    items: list[dict[str, Any]] = []
    row_flags: dict[int, str] = {}
    for raw in payload.get("items") or []:
        if not isinstance(raw, dict):
            continue
        name_en = _text(raw.get("name_en"))
        name_cn = _text(raw.get("name_cn"))
        method = _text(raw.get("method_code")) or ""
        # 两个名字和方法编号都没有的条目不是一行项目
        if not name_cn and not name_en and not method:
            continue
        row_no = len(items) + 1
        seq_raw = raw.get("seq")
        if method:
            if not _METHOD_CODE_RE.match(method.upper()):
                row_flags[row_no] = (
                    f"方法编号「{method}」不像 SOP.03.5214 的写法，请核对"
                )
            elif not re.search(re.escape(method), text, re.I):
                row_flags[row_no] = f"方法编号「{method}」在原文里找不到，请核对"
        items.append(
            {
                "row_no": row_no,
                "seq": _text(str(seq_raw)) if seq_raw is not None else None,
                "name_cn": name_cn,
                "name_en": name_en,
                "method_code": method.upper() or None,
                "method_source": _text(raw.get("method_source")),
            }
        )

    # ── 完整性：项目表行数对账 + 表里的方法编号是否都提出来了 ──
    # 备注行只有一格，不算数据行
    item_header = _find_header(rows, _ITEM_HEADER_RE)
    table_rows = _data_rows(item_header[1]) if item_header else []

    # ── 中文项目名缺位 ──
    # 只有英文或代号的项目（pH、RS1、D10）原文那一格里就没有中文，模型却常把中文位
    # 留空——补同一个名字。原文那格里有中文而模型没取到的，不能拿英文名冒充，标出来让人补
    name_cells = (
        _name_cells(item_header[0], table_rows, items)
        if item_header
        else [None] * len(items)
    )
    for item, cell in zip(items, name_cells, strict=True):
        if item["name_cn"]:
            continue
        name_en = item["name_en"] or ""
        # 定位不到原文那一格（行数对不上）时，只能按英文名里有没有汉字来判断
        cell_has_cjk = cell is not None and bool(_CJK_RE.search(cell))
        if name_en and not _CJK_RE.search(name_en) and not cell_has_cjk:
            item["name_cn"] = name_en
        else:
            row_flags.setdefault(
                item["row_no"],
                "没取到中文项目名，请对照原文补上"
                if name_en
                else "没取到项目名，请对照原文补上",
            )

    for item in items:
        name_cn, name_en, stars_mismatch = _sync_trailing_stars(
            item["name_cn"], item["name_en"], compact
        )
        item["name_cn"], item["name_en"] = name_cn, name_en
        if stars_mismatch:
            row_flags.setdefault(
                item["row_no"],
                f"中英文名尾部的星号对不上（{name_cn} / {name_en}），请核对",
            )

    # 项目格里打上去的序号字母不是项目名：「B.氯化物鉴别」→「氯化物鉴别」。CEP 版「鉴别」下
    # 两行，UPLC 那格的「A.」是 Word 自动编号、读不出来，氯化物那格的「B.」是文字；模型照抄
    # 成「B.氯化物鉴别」，而 COA 客户标准里这一项叫「氯化物鉴别」，带着字母按名对不上
    for item, cell in zip(items, name_cells, strict=True):
        letter = _sequence_letter(cell or "")
        if letter and letter == _sequence_letter(item["name_cn"] or ""):
            item["name_cn"] = _SEQUENCE_LETTER_RE.sub("", item["name_cn"], count=1)

    # 逐行核对项目名、方法编号是否落在表头对应的列上（模型偶发串列）。
    # 项目名核对通过的行，不必再查「整串在原文里找得到」
    name_ok: set[int] = set()
    if table_rows and item_header:
        shift_flags, name_ok = _column_shift_rows(item_header[0], table_rows, items)
        for row_no, message in shift_flags.items():
            row_flags.setdefault(row_no, message)

    # 项目名列多行同名的，模型没按规则区分：几行同一个名字，导入后分不清哪行是哪个方法
    first_seen: dict[str, int] = {}
    for item in items:
        key = _compact(item["name_cn"] or "")
        if not key:
            continue
        if key in first_seen:
            row_flags.setdefault(
                item["row_no"],
                f"项目名与第 {first_seen[key]} 行重复——同名多行要区分开"
                f"（如 鉴别-紫外、鉴别-红外），请核对",
            )
        else:
            first_seen[key] = item["row_no"]

    for item in items:
        if item["row_no"] in name_ok:
            continue
        # 项目名逐碎片在原文里找：模型把同一行的两格拼成一个名字、或把单元格里的
        # 多段重新排序时，整串会被隔开；逐碎片查才能既容忍整理又拦住编造。
        # 带「-」区分词的（鉴别-紫外）原文里没有这种写法，拆开查两段
        missing = [
            token
            for token in _name_tokens(item["name_cn"] or "")
            if token not in compact
            and not all(part in compact for part in token.split("-") if part)
        ]
        if missing:
            flags.append(f"项目「{item['name_cn']}」在原文里找不到，请核对是否被改写")

    if table_rows:
        if len(table_rows) != len(items):
            flags.append(
                f"原文项目表共 {len(table_rows)} 行，提取到 {len(items)} 条，请核对是否漏行或多出"
            )
        extracted = {
            str(item["method_code"]).upper() for item in items if item["method_code"]
        }
        missing = sorted(
            {
                token.upper()
                for cells in table_rows
                for token in _METHOD_TOKEN_RE.findall(" ".join(cells))
                if token.upper() not in extracted
            }
        )
        if missing:
            flags.append(
                f"原文项目表里的方法编号 {'、'.join(missing)} 没有出现在提取结果里，可能漏行"
            )

    structure = {
        "kind": SPECIFICATION_KIND,
        "schema_version": SPECIFICATION_SCHEMA_VERSION,
        "file": {
            "document_no": document_no or None,
            "document_no_full": re.sub(r"\s+", "", file_no_full.upper()) or None,
            "version": version,
            "title": title,
            "title_en": _text(payload.get("title_en")),
            "effective_date": effective.isoformat() if effective else None,
            "issuing_department": _text(payload.get("issuing_department")),
            "remark": remark,
        },
        "product": {
            "generic_name": _text(raw_product.get("generic_name")),
            "generic_name_en": _text(raw_product.get("generic_name_en")),
            "cas_no": _text(raw_product.get("cas_no")),
            "product_codes": _text_list(raw_product.get("product_codes")),
            "product_symbols": _text_list(raw_product.get("product_symbols")),
            "storage": _text(raw_product.get("storage")),
            "shelf_life": _text(raw_product.get("shelf_life")),
        },
        "items": items,
    }
    return structure, flags, row_flags, reject


__all__ = [
    "SPECIFICATION_KIND",
    "SPECIFICATION_PROMPT",
    "SPECIFICATION_PROMPT_VERSION",
    "SPECIFICATION_RETRY_HINT",
    "SPECIFICATION_SCHEMA_VERSION",
    "SPECIFICATION_TYPE_CODE",
    "SpecificationBuildResult",
    "build_specification",
    "draft_reason",
    "normalize_specification_structure",
]
