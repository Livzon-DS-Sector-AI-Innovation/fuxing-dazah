"""扫描件校验的规则引擎（纯函数：不调模型、不读库）。

模型只负责读出纸面上有什么——OCR+提取得到批次信息与检测结果，多模态看图
得到签字栏；合不合规全部在这里按确定性规则判。标准范围取系统里配置的客户
标准，不看 COA 上印的限度。

严重度三档：
- fail    确定不符合要求（缺项、越界、未签字……）
- review  识别不到位或规则判不了，需要人工核对（可能超限、名称对不上、字迹看不清）
- info    仅告知（COA 上有而标准里没有的项目）
"""

from __future__ import annotations

import difflib
import html
import re
from dataclasses import dataclass, field
from typing import Any

from app.modules.qa.models.coa import CoaValueType
from app.modules.qa.service.coa.docx_parse import (
    CoaParsedItem,
    normalize,
    parse_date_text,
    split_bilingual,
)
from app.modules.qa.service.coa.spec_limit import (
    CERTAINTY_DEFINITE,
    check_spec_limit,
    limit_hit_message,
    parse_result,
    same_unit,
    spec_limit_of,
)

SEVERITY_FAIL = "fail"
SEVERITY_REVIEW = "review"
SEVERITY_INFO = "info"

SECTION_REPORT = "report"
SECTION_BATCH = "batch"
SECTION_RESULT = "result"
SECTION_CONCLUSION = "conclusion"
SECTION_SIGNATURE = "signature"

STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_REVIEW = "review"
STATUS_MISSING = "missing"
STATUS_UNALIGNED = "unaligned"
STATUS_EXTRA = "extra"

# 判定词里的否定说法；先于肯定词判断（「not conform」里也含「conform」）
_NON_CONFORMING_WORDS = (
    "不符合",
    "不合格",
    "不符",
    "not conform",
    "nonconform",
    "non-conform",
    "not comply",
    "noncompliant",
    "non-compliant",
    "fail",
)


def is_non_conforming(text: str | None) -> bool:
    """文字判定里是否写了否定说法（不合格 / 不符合 / not conform …）。"""
    lowered = normalize(text or "").lower()
    return any(word in lowered for word in _NON_CONFORMING_WORDS)


@dataclass
class Finding:
    """一条问题：严重度 + 所属板块 + 给人看的一句话。"""

    severity: str
    section: str
    message: str


@dataclass
class Verdict:
    """一格的判定：pass / fail / review，以及 fail、review 时说明原因。"""

    status: str
    message: str | None = None


# ─────────────────────── 检测项目对齐 ───────────────────────

# 开头的序号前缀：A. / B、 / 1. /（1）——COA 上印「A.UPLC 鉴别」，标准里可能存的是「UPLC 鉴别」
_ORDINAL_PREFIX_RE = re.compile(
    r"^(?:[a-zA-Z]{1,3}|[0-9]{1,2}|[一二三四五六七八九十]+)\s*[.、．:：)）]"
    r"|^[（(]\s*[0-9a-zA-Z一二三四五六七八九十]{1,3}\s*[)）]"
)
# 名称相近的门槛：只用来把「标准缺的项」和「COA 多出的项」配成一对提示人工核对，不参与判定
_SIMILAR_ENOUGH = 0.6
_CONTAINS_SCORE = 0.9

ALIGN_EXACT = "exact"  # 中英拼接键一致
ALIGN_NAME = "name"  # 只有中文名一致（标准项中文名唯一）
ALIGN_ENGLISH = "english"  # 中文名不同、英文名一致（COA 把代号并进了中文名，如「杂质（RRT1.03）」）
ALIGN_LOOSE = "loose"  # 去掉序号前缀后中文名一致


def align_key(name: str | None) -> str:
    """宽松匹配键：只取中文部分，NFKC+小写，去开头序号前缀，再只留字母数字与汉字。"""
    cn, _ = split_bilingual(name)
    text = _ORDINAL_PREFIX_RE.sub("", normalize(cn).strip(), count=1)
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", text.lower())


def _english_key(name_en: str | None) -> str:
    """英文名比对键：只留字母数字。"""
    return re.sub(r"[^0-9a-z]", "", normalize(name_en or "").lower())


def _contains(left: str, right: str) -> bool:
    """一方包含另一方（都至少两个字符，防「p」包含在「ph」里这类误配）。"""
    return len(left) >= 2 and len(right) >= 2 and (left in right or right in left)


@dataclass
class Alignment:
    """COA 上的项目与标准项目的对应关系。

    pairs 按置信度由高到低依次认领；对不上的分三类——名称相近的配成一对提示
    人工核对（unaligned），其余标准缺的记缺项（missing）、COA 多出的记标准外
    （extra）。
    """

    pairs: list[tuple[CoaParsedItem, Any, str]] = field(default_factory=list)
    unaligned: list[tuple[Any, CoaParsedItem]] = field(default_factory=list)
    missing: list[Any] = field(default_factory=list)
    extra: list[CoaParsedItem] = field(default_factory=list)


def _name_key(name: str | None) -> str:
    """中文名精确键（与导入登记的中文名兜底索引同口径）。"""
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", normalize(name or "").lower())


def align_items(parsed: list[CoaParsedItem], items: list[Any]) -> Alignment:
    """把 COA 上识别到的项目逐个对到标准项目上（一个标准项目只认领一次）。

    依次按置信度从高到低认领：中英拼接键 → 中文名 → 英文名 → 去序号前缀的中文名。
    每一级都要求候选唯一，多义不猜。
    """
    by_code = {it.code: it for it in items}
    by_name: dict[str, list[Any]] = {}
    by_english: dict[str, list[Any]] = {}
    by_loose: dict[str, list[Any]] = {}
    # 空键不入索引：没有英文名的项目不能成为「任何没英文名的行」的候选
    for it in items:
        for index, key in (
            (by_name, _name_key(it.name_cn)),
            (by_english, _english_key(it.name_en)),
            (by_loose, align_key(it.name_cn)),
        ):
            if key:
                index.setdefault(key, []).append(it)

    result = Alignment()
    taken: set[int] = set()

    def unique(hits: list[Any]) -> Any | None:
        """候选唯一且没被认领才认领；多义不猜（留给人工核对）。"""
        return hits[0] if len(hits) == 1 and id(hits[0]) not in taken else None

    unmatched: list[CoaParsedItem] = []
    for it in parsed:
        std = by_code.get(it.code)
        confidence = ALIGN_EXACT
        if std is None or id(std) in taken:
            std = unique(by_name.get(_name_key(it.name_cn)) or [])
            confidence = ALIGN_NAME
        if std is None:
            std = unique(by_english.get(_english_key(it.name_en)) or [])
            confidence = ALIGN_ENGLISH
        if std is None:
            std = unique(by_loose.get(align_key(it.name)) or [])
            confidence = ALIGN_LOOSE
        if std is None:
            unmatched.append(it)
        else:
            taken.add(id(std))
            result.pairs.append((it, std, confidence))

    missing = [it for it in items if id(it) not in taken]
    for std in missing:
        mine = align_key(std.name_cn)
        my_english = _english_key(std.name_en)

        def alike(parsed_item: CoaParsedItem) -> float:
            theirs = align_key(parsed_item.name)
            score = difflib.SequenceMatcher(None, mine, theirs).ratio()
            if _contains(mine, theirs) or _contains(
                my_english, _english_key(parsed_item.name_en)
            ):
                score = max(score, _CONTAINS_SCORE)
            return score

        best = max(unmatched, key=alike, default=None)
        if best is not None and alike(best) >= _SIMILAR_ENOUGH:
            result.unaligned.append((std, best))
            unmatched.remove(best)
        else:
            result.missing.append(std)
    result.extra = unmatched
    return result


# ─────────────────────── 检测结果判定 ───────────────────────

# 结果是这些说法时不再要数值：低于报告限 / 未检出，对只有上限的项目等于合格
_NOT_DETECTED_WORDS = ("低于报告限", "未检出", "not detected", "below reporting limit", "absent")
_CONFORM_WORDS = ("符合规定", "符合", "conform", "complies")


_VALUE_LIKE_RE = re.compile(r"^[<>≤≥≦]?\s*-?\d+(?:\.\d+)?$")


def result_display(result: str, unit: str | None) -> str:
    """结果的显示文字：数值形态的结果补回项目单位，还原成扫描件上印的样子
    （0.22%、＜1cfu/g）；判定词等文字结果原样返回。"""
    text = (result or "").strip()
    if unit and _VALUE_LIKE_RE.fullmatch(normalize(text)):
        return f"{text}{unit}" if unit == "%" else f"{text} {unit}"
    return text


def judge_result(
    item: Any, result: str | None, value_num: float | None, result_unit: str | None
) -> Verdict:
    """一项检测结果 → 判定。item 是标准项目（带限度与单位），其余是 COA 上识别到的。"""
    text = (result or "").strip()
    if not text:
        return Verdict(STATUS_FAIL, "结果未填写")
    if is_non_conforming(text):
        return Verdict(STATUS_FAIL, "不符合规定")
    if not same_unit(result_unit, item.unit):
        return Verdict(
            STATUS_REVIEW,
            f"单位与标准不一致（COA 上是 {result_unit}，标准是 {item.unit}），无法判定",
        )
    # 显示用的单位：标准项目没配单位时（单位只写在标准原文里）借用 COA 上识别到的
    display_unit = item.unit or result_unit
    limit = spec_limit_of(item)
    if limit is not None:
        hit = check_spec_limit(limit, value_num, result, item.unit)
        if hit is not None:
            message = limit_hit_message(
                hit,
                display=result_display(text, display_unit),
                spec_text=item.spec_text,
                unit=display_unit,
            )
            if hit.certainty == CERTAINTY_DEFINITE:
                return Verdict(STATUS_FAIL, message)
            return Verdict(STATUS_REVIEW, message)
    if parse_result(value_num, result) is not None:
        return Verdict(STATUS_PASS)
    # 有限度、结果却不是数值形态：看是不是行业惯用的说法
    lowered = normalize(text).lower()
    has_lower_bound = limit is not None and limit.min is not None
    if not has_lower_bound and any(word in lowered for word in _NOT_DETECTED_WORDS):
        return Verdict(STATUS_PASS)
    if any(word in lowered for word in _CONFORM_WORDS):
        if item.value_type == CoaValueType.NUMBER.value and limit is not None:
            return Verdict(
                STATUS_REVIEW,
                f"标准要求填数值，COA 上写的是「{text}」，无法核对是否在限度内",
            )
        return Verdict(STATUS_PASS)
    return Verdict(STATUS_REVIEW, "结果不是数值，无法判定")


# ─────────────────────── 批次信息完整性 ───────────────────────


def judge_batch_field(
    key: str, label: str, field_type: str, value: str | None
) -> Verdict:
    """批次信息的一格：空了、日期不是日期都不行；批号和流水号是必识别项。"""
    text = (value or "").strip()
    if not text:
        if key == "batch_no":
            return Verdict(STATUS_FAIL, "批号未识别")
        if key == "serial_no":
            return Verdict(STATUS_FAIL, "流水号未识别")
        return Verdict(STATUS_FAIL, f"{label}未填写")
    if field_type == "date" and parse_date_text(text) is None:
        return Verdict(STATUS_FAIL, f"{label}不是有效日期（识别为「{text}」）")
    return Verdict(STATUS_PASS)


def judge_product_name(scanned: str | None, expected: str | None) -> Verdict:
    """COA 上的品名要与标准所属产品对得上（互相包含即可，容许中英混排的差异）。"""
    if not scanned or not expected:
        return Verdict(STATUS_REVIEW, "品名未能识别，请人工核对")
    left, right = normalize(scanned), normalize(expected)
    if left in right or right in left:
        return Verdict(STATUS_PASS)
    return Verdict(
        STATUS_REVIEW,
        f"品名与客户标准所属产品不一致（COA 上是「{scanned}」，标准属于「{expected}」）",
    )


# ─────────────────────── 结论 ───────────────────────

_TABLE_RE = re.compile(r"<table.*?</table>", re.S)
_ROW_RE = re.compile(r"<tr.*?</tr>", re.S)
_CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_CONCLUSION_RE = re.compile(r"^\s*(结论|conclusion)", re.I)


def extract_conclusion(ocr_text: str | None) -> str | None:
    """从 OCR 文本里找结论行：首格印着「结论 Conclusion」的那一行，取其后各格文字。

    只认表格结构（扫描件的表格 OCR 成 HTML），认不出返回 None，由调用方提示人工核对。
    """
    if not ocr_text:
        return None
    found = None
    for row in _ROW_RE.findall("".join(_TABLE_RE.findall(ocr_text))):
        cells = _CELL_RE.findall(row)
        if cells and _CONCLUSION_RE.match(html.unescape(re.sub(r"<[^>]+>", "", cells[0]))):
            found = " ".join(
                html.unescape(re.sub(r"<[^>]+>", "", cell)).strip() for cell in cells[1:]
            ).strip()
    return found or None


def judge_conclusion(text: str | None) -> Verdict:
    """结论：要填，且不能是不符合/不合格。"""
    if not (text or "").strip():
        return Verdict(STATUS_FAIL, "结论未填写")
    if is_non_conforming(text):
        return Verdict(STATUS_FAIL, f"结论为不符合：「{text}」")
    return Verdict(STATUS_PASS)


# ─────────────────────── 签字栏 ───────────────────────

SIGN_FILLED = "filled"
SIGN_BLANK = "blank"
SIGN_UNCLEAR = "unclear"


@dataclass(frozen=True)
class SignCell:
    """签字栏里的一格：签名格或日期格（多模态看图的结果）。"""

    status: str  # filled / blank / unclear
    content_type: str  # name / date / other / none
    text: str


@dataclass(frozen=True)
class SignRow:
    role: str
    signature: SignCell
    date: SignCell


def role_label(raw: str | None, index: int) -> str:
    """角色名只留中文（「准备人 Prepared by:」→「准备人」）；没有就叫第几行。"""
    cn, _ = split_bilingual(raw or "")
    label = re.sub(r"[\s:：]+$", "", normalize(cn).strip())
    return label or f"第 {index + 1} 行"


def _sign_cell(raw: Any) -> SignCell:
    raw = raw if isinstance(raw, dict) else {}
    text = str(raw.get("text") or "").strip()
    status = str(raw.get("status") or "").strip().lower()
    content_type = str(raw.get("content_type") or "").strip().lower()
    if content_type not in ("name", "date", "other", "none"):
        content_type = "other" if text else "none"
    if status not in (SIGN_BLANK, SIGN_UNCLEAR):
        status = SIGN_BLANK if content_type == "none" and not text else SIGN_FILLED
    return SignCell(status=status, content_type=content_type, text=text)


def normalize_signature_rows(payload: dict[str, Any] | None) -> tuple[bool, list[SignRow]]:
    """多模态返回的签字栏 JSON → (是否找到签字栏, 逐行)。字段缺失或跑偏时按最保守的
    「看不清」处理，不猜成已签字。"""
    if not isinstance(payload, dict) or not payload.get("found"):
        return False, []
    rows: list[SignRow] = []
    for index, raw in enumerate(payload.get("rows") or []):
        if not isinstance(raw, dict):
            continue
        signature = _sign_cell(raw.get("signature"))
        date = _sign_cell(raw.get("date"))
        rows.append(
            SignRow(
                role=role_label(str(raw.get("role") or ""), index),
                signature=signature,
                date=date,
            )
        )
    return bool(rows), rows


_DATE_FULL_RE = re.compile(r"(\d{4})\s*[.\-/年]\s*(\d{1,2})\s*[.\-/月]\s*(\d{1,2})")
_DATE_COMPACT_RE = re.compile(r"^\d{4}\s*[.\-/]?\s*\d{2}\s*[.\-/]?\s*\d{2}$")


def _looks_like_date(text: str) -> str:
    """手写日期的形态：full（年月日齐）/ partial（缺年份）/ none（不像日期）。"""
    if _DATE_FULL_RE.search(text):
        return "full"
    if _DATE_COMPACT_RE.match(normalize(text)) or re.fullmatch(
        r"\d{1,2}\s*[.\-/月]\s*\d{1,2}\s*日?", normalize(text)
    ):
        return "partial"
    return "none"


def judge_signature_row(row: SignRow) -> Verdict:
    """签字栏的一行：签名格里要有人名、日期格里要是日期，且两格不能写反。"""
    sig, date, role = row.signature, row.date, row.role
    if sig.status == SIGN_UNCLEAR or date.status == SIGN_UNCLEAR:
        return Verdict(STATUS_REVIEW, f"{role}的签名或日期看不清，请人工核对")
    if sig.content_type == "date" and date.content_type == "name":
        return Verdict(
            STATUS_FAIL,
            f"{role}的签名和日期写反了：签名处是日期「{sig.text}」，日期处是姓名「{date.text}」",
        )
    if sig.status == SIGN_BLANK or sig.content_type == "none":
        return Verdict(STATUS_FAIL, f"{role}未签字")
    if sig.content_type == "date":
        return Verdict(STATUS_FAIL, f"{role}的签名处写的是日期「{sig.text}」，不是姓名")
    if sig.content_type == "other":
        return Verdict(STATUS_REVIEW, f"{role}的签名处内容不像姓名「{sig.text}」，请人工核对")
    if date.status == SIGN_BLANK or date.content_type == "none":
        return Verdict(STATUS_FAIL, f"{role}签了名但没有写日期")
    if date.content_type != "date":
        return Verdict(STATUS_FAIL, f"{role}的日期处写的不是日期「{date.text}」")
    shape = _looks_like_date(date.text)
    if shape == "none":
        return Verdict(
            STATUS_REVIEW, f"{role}的日期识别为「{date.text}」，不是有效日期，请人工核对"
        )
    if shape == "partial":
        return Verdict(STATUS_REVIEW, f"{role}的日期「{date.text}」缺年份，请人工核对")
    return Verdict(STATUS_PASS)


# ─────────────────────── 汇总 ───────────────────────


def severity_of(status: str) -> str:
    return {
        STATUS_FAIL: SEVERITY_FAIL,
        STATUS_MISSING: SEVERITY_FAIL,
        STATUS_REVIEW: SEVERITY_REVIEW,
        STATUS_UNALIGNED: SEVERITY_REVIEW,
        STATUS_EXTRA: SEVERITY_INFO,
    }.get(status, SEVERITY_INFO)


def overall_status(findings: list[Finding]) -> str:
    """总览：有问题 → issues；只剩要人工核对的 → review；干干净净 → passed。"""
    severities = {f.severity for f in findings}
    if SEVERITY_FAIL in severities:
        return "issues"
    if SEVERITY_REVIEW in severities:
        return "review"
    return "passed"


def counts(findings: list[Finding]) -> dict[str, int]:
    return {
        "fail": sum(f.severity == SEVERITY_FAIL for f in findings),
        "review": sum(f.severity == SEVERITY_REVIEW for f in findings),
        "info": sum(f.severity == SEVERITY_INFO for f in findings),
    }
