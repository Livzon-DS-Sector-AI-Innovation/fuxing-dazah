"""五金库四级主数据匹配器（设计 §9.1 L2；独立可复用奠基资产 §9.4-2）。

四级链：code 精确 → 名称+规格模糊 → 同义词 → 人工兜底（unmatched）。
每行输出 (匹配方式, 置信度 0-100, 物料)；低置信（默认 <75）标黄——
**只标记不代改**（MSDS 审核模式红线：AI 不改数据）。

纯函数设计：不依赖 DB session（调用方先 load 物料列表），任何库域的
主数据对齐可直接复用。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Any, Protocol

# 匹配方式枚举（与 models.MATCH_METHODS 对齐）
METHOD_ERP_CODE = "erp_code"
METHOD_NAME_SPEC = "name_spec"
METHOD_SYNONYM = "synonym"
METHOD_MANUAL = "manual"
METHOD_UNMATCHED = "unmatched"

# 低置信阈值（低于=标黄人工确认；M2 验收口径）
LOW_CONFIDENCE_THRESHOLD = Decimal("75")

# 分数表
SCORE_CODE_EXACT = Decimal("100")
SCORE_NAME_SPEC_EXACT = Decimal("98")
SCORE_NAME_SPEC_CONTAIN = Decimal("92")
SCORE_MERGED_CONTAIN = Decimal("85")
SCORE_SYNONYM = Decimal("80")
SCORE_SYNONYM_CAP = Decimal("88")  # 同义词命中封顶：经改写得名，不与原名命中同级
SCORE_SIMILARITY_BASE = Decimal("82")  # difflib 相似匹配门槛

# ── 归一化 ──

_FULLWIDTH = {ord(f): ord(t) for f, t in zip("０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺａｚ＊×", "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZaz**")}

# 规格常见变体：φ/Φ/ø/DN 大小写、×/x/*、mm、空格
_SPEC_NORMALIZE = [
    # Excel 导入把「—」转义成 _x001e_（2026-12-28 真库：UPVC 清单规格
    # 「GB/T 4219.1_x001e_2008」）；必须排在 x→* 之前，否则 x 先被吃掉
    (re.compile(r"_x00[0-9a-f]{2}_", re.I), "-"),
    (re.compile(r"[φΦøØ]", re.I), "DN"),
    (re.compile(r"[×xX*]", ), "*"),
    (re.compile(r"\s+"), ""),
    (re.compile(r"(?<=\d)mm$", re.I), ""),
    (re.compile(r"^#", ), ""),
    # 送货单规格列常带标注「DN32，执行 GB/T 4219」（2026-12-28 送货单
    # P02612150119 全单 31 行因此零匹配）：剥掉「执行」与分隔标点，让它
    # 与主数据「DN32 GB/T 4219.1-2008」落到同一串上再比
    (re.compile(r"执行"), ""),
    (re.compile(r"[，,；;、。：:（）()]"), ""),
]


def normalize_text(value: str | None) -> str:
    """文本归一化：全角→半角、去空白、大写。"""
    if not value:
        return ""
    text = str(value).translate(_FULLWIDTH).strip().upper()
    return re.sub(r"\s+", "", text)


def normalize_spec(value: str | None) -> str:
    """规格归一化：φ→DN、×→*、去 mm/空格（DN25/φ25/25mm 等价）。"""
    text = normalize_text(value)
    for pattern, repl in _SPEC_NORMALIZE:
        text = pattern.sub(repl, text)
    return text


def normalize_name(value: str | None) -> str:
    """品名归一化：仅去空白全角化（保留中文语义，不删材质词）。"""
    return normalize_text(value)


# ── 同义词表（一期内置 + 逐步沉淀；3x 平台同义词机制先例）──

# 车间口语/供应商别写 → 规范词（可叠加：值也可以再映射）
#
# 键是**正则**，匹配的是归一化后文本（大写、无空格）——所以字母键一律
# 大写（旧键 "pvC管" 大写化后永远命不中，形同虚设）；要排除前缀的用环视：
# (?<!U)PVC 只把「PVC球阀」归到「UPVC球阀」，不动「UPVC球阀」本身。
# 同一键内用 x? 写法让长词优先，防「直接头」被「直接」截成「直通头」。
_SYNONYMS: dict[str, str] = {
    r"球阀": "球阀",
    r"闸阀": "闸阀",
    r"止回阀|单向阀": "止回阀",
    r"截止阀": "截止阀",
    r"法兰": "法兰",
    r"弯头": "弯头",
    r"三通": "三通",
    r"四通": "四通",
    r"变径|大小头": "变径",
    # 主数据叫「UPVC直通」，送货单/车间叫「直接 / 直接头 / 束节」
    r"直接头?|直通|束节": "直通",
    r"活接头?|由令": "活接",
    r"轴承": "轴承",
    r"垫片": "垫片",
    r"生料带": "生料带",
    r"水管": "UPVC管",
    r"(?<!U)PVC": "UPVC",
    r"不锈纲": "不锈钢",
}
# 键内「|」写多个别写 → 展平成 (别写模式, 规范词)；长词优先，防「直接头」被「直接」截半
_SYN_PAIRS: list[tuple[str, str]] = sorted(
    ((alt, dst) for pat, dst in _SYNONYMS.items() for alt in pat.split("|")),
    key=lambda kv: len(kv[0]),
    reverse=True,
)
# 每个别写各自成一组，按 lastindex 反查规范词——环视零宽，不能拿匹配文本反查
_SYNONYM_RE = re.compile("|".join(f"({pat})" for pat, _ in _SYN_PAIRS))
_SYN_DSTS = [dst for _, dst in _SYN_PAIRS]


def _apply_synonyms(text: str) -> str:
    """单轮同义词归一（整串一次替换，不会把前一轮的结果再吃进去）。"""
    return _SYNONYM_RE.sub(lambda m: _SYN_DSTS[(m.lastindex or 1) - 1], text)


def expand_synonyms(text: str) -> list[str]:
    """文本的同义词展开（含原文，去重；链式至多两轮 A→B→C）。"""
    out = [text]
    cur = text
    for _ in range(2):
        nxt = _apply_synonyms(cur)
        if nxt == cur:
            break
        cur = nxt
        if cur not in out:
            out.append(cur)
    return out


# 品名中的材质/类别停用词（同义词兜底时剥离口语量词后比对）
_STOPWORDS = re.compile(r"(多少|几个|有没有|请?帮?我?查?一下?|还有)")


class MaterialLike(Protocol):
    """匹配器物料协议（HardwareMaterial 或任何带这些属性的对象）。"""

    id: Any
    code: str | None
    name: str
    spec: str | None
    managed_class: str


@dataclass(frozen=True)
class MatchResult:
    """单行匹配结果。material=None 即未匹配（人工兜底）。"""

    material: MaterialLike | None
    method: str
    score: Decimal

    @property
    def low_confidence(self) -> bool:
        return self.material is None or self.score < LOW_CONFIDENCE_THRESHOLD


def match_one(
    *,
    code: str | None = None,
    name: str | None = None,
    spec: str | None = None,
    materials: Iterable[MaterialLike],
) -> MatchResult:
    """四级匹配一行 OCR 提取（品名/规格/编码任一可缺）。

    L1 code 精确（100）→ L2 名称规格（归一化相等 98 / 包含 92 / 合并包含 85
    / 相似度 82-90）与 L3 同义词展开（80-88）各取最优后按证据强弱二选一
    → L4 unmatched。L2 命中不再短路 L3：「UPVC直接」靠字面相似 82 分踩线
    时，同义词「直通」能给出更可信的 88 分，取后者。
    """
    pool = list(materials)
    code_n = normalize_text(code)
    name_n = normalize_name(name)
    spec_n = normalize_spec(spec)

    # L1 编码精确
    if code_n:
        for m in pool:
            if m.code and normalize_text(m.code) == code_n:
                return MatchResult(m, METHOD_ERP_CODE, SCORE_CODE_EXACT)

    if name_n:
        # L2 原名 + L3 同义词展开，各自取最优
        direct = _best_score(name_n, spec_n, pool)
        syn_best: tuple[Decimal, MaterialLike] | None = None
        for candidate in expand_synonyms(name_n)[1:]:
            hit = _best_score(candidate, spec_n, pool)
            if hit is not None and hit[0] >= SCORE_SYNONYM and (
                syn_best is None or hit[0] > syn_best[0]
            ):
                syn_best = hit

        # 同义词命中若存在，其封顶分即原名命中要越过的门槛
        syn_floor = (
            min(syn_best[0], SCORE_SYNONYM_CAP) if syn_best is not None else None
        )
        if direct is not None and direct[0] >= SCORE_SIMILARITY_BASE and (
            syn_floor is None or direct[0] >= syn_floor
        ):
            return MatchResult(direct[1], METHOD_NAME_SPEC, direct[0])
        if syn_best is not None:
            return MatchResult(
                syn_best[1], METHOD_SYNONYM, min(syn_best[0], SCORE_SYNONYM_CAP)
            )

    return MatchResult(None, METHOD_UNMATCHED, Decimal("0"))


def _best_score(
    name_n: str, spec_n: str, pool: list[MaterialLike]
) -> tuple[Decimal, MaterialLike] | None:
    """一个查询名对整个物料池打分，返回最高分 (分, 物料)；无分为 None。"""
    best: tuple[Decimal, MaterialLike] | None = None
    for m in pool:
        m_name = normalize_name(m.name)
        if not _fuzzy_allowed(name_n, m_name):
            continue  # 品类词/材质族护栏：跨类不模糊吸附
        score = _score_name_spec(name_n, spec_n, m_name, normalize_spec(m.spec))
        if score is None:
            continue
        if best is None or score > best[0]:
            best = (score, m)
        elif score == best[0] and m.managed_class == "stocked":
            # 同分时 stocked 优先（清单内共用类是业务主集合）
            best = (score, m)
    return best


# 品类词护栏（2026-11-06 真库演练实测）：止回阀→截止阀 一字之差跨品类
# 误配 stocked（清单无止回阀、有 14 个截止阀，相似度 85 直接吸附）。
# 阀/管件族品类词两侧都识别到且不相交 → 不许 L2/L3 模糊吸附。
_PART_CATEGORY_WORDS = (
    "球阀", "闸阀", "止回阀", "截止阀", "法兰", "弯头", "三通", "四通",
    "变径", "直通", "活接", "轴承", "垫片", "UPVC管",
)

# 材质族护栏（2026-12-28 送货单 P02612150119）：规格口径放宽后「UPVC三通
# DN32」与「304不锈钢三通 φ32*3」骨架同为「三通」且口径对得上——塑料件
# 不能吸附到不锈钢件。两侧都识别到材质族且不相交 → 不许模糊吸附。
_MATERIAL_FAMILY = (
    (re.compile(r"U?PVC"), "PVC"),
    (re.compile(r"ABS"), "ABS"),
    (re.compile(r"PPR"), "PPR"),
    (re.compile(r"304|316L?|不锈钢|碳钢|合金"), "金属"),
)


def _category_set(text: str | None) -> set[str]:
    """文本命中的品类词集合（别名先归一——单向阀→止回阀、直接→直通）。

    入参须是归一化后的品名（大写、无空格），否则「UPVC 管」里的品类词
    「UPVC管」会被空格截开识别不到。
    """
    if not text:
        return set()
    canon = _apply_synonyms(text)
    return {w for w in _PART_CATEGORY_WORDS if w in canon}


def _material_family(text: str | None) -> set[str]:
    """文本命中的材质族集合（PVC 与 UPVC 同族；裸品名无材质 → 空集不拦）。"""
    if not text:
        return set()
    return {fam for pat, fam in _MATERIAL_FAMILY if pat.search(text)}


def _fuzzy_allowed(name_n: str, m_name_n: str) -> bool:
    """模糊匹配护栏：品类词、材质族任一维度两侧都识别到且不相交 → 不许吸附。"""
    q_cats, m_cats = _category_set(name_n), _category_set(m_name_n)
    if q_cats and m_cats and not (q_cats & m_cats):
        return False
    q_fam, m_fam = _material_family(name_n), _material_family(m_name_n)
    return not (q_fam and m_fam and not (q_fam & m_fam))


def _skeleton(name: str) -> str:
    """品名骨架：剥离常见材质/工艺间隔词（简称比对用）。"""
    for filler in ("不锈钢", "碳钢", "合金", "UPVC", "PVC", "ABS", "304", "316", "PPR"):
        name = name.replace(filler, "")
    return name


# 标准号：GB/T 4219.1-2008 / GB/T 4219 / GB/T12237（主数据一侧常带全称）
_GB_T_RE = re.compile(r"GB/T?\d+(?:\.\d+)?(?:-\d{4})?")


def _spec_core(spec_n: str) -> str:
    """规格「口径核」：剥掉标准号与标注词，只留尺寸口径本身。

    送货单「DN32，执行 GB/T 4219」与主数据「DN32 GB/T 4219.1-2008」标准号
    一简一全，整串互不包含；口径其实都是 DN32。
    """
    text = _GB_T_RE.sub("", spec_n)
    return re.sub(r"制造|国标厚度", "", text)


def _dn_set(spec_n: str) -> set[str]:
    """规格里的 DN 号集合（DN32 → {"32"}）。"""
    return set(re.findall(r"DN(\d+)", spec_n))


def _dn_ok(a: str, b: str) -> bool:
    """两侧都带 DN 号时必须一致——「DN10」是「DN100」的前缀但不是同一口径。

    单侧无 DN（如「25mm」归一成「25」）不拦，交给包含关系判定。
    """
    da, db = _dn_set(a), _dn_set(b)
    return not (da and db) or da == db


def _spec_aligned(a: str, b: str) -> bool:
    """两侧规格是否同一口径：相等 / 互相包含 / 口径核对得上。"""
    if a == b:
        return True
    if a and b and (a in b or b in a) and _dn_ok(a, b):
        return True
    ca, cb = _spec_core(a), _spec_core(b)
    return bool(ca and cb and (ca == cb or ca in cb or cb in ca) and _dn_ok(ca, cb))


def _score_name_spec(
    name_n: str, spec_n: str, m_name: str, m_spec: str
) -> Decimal | None:
    """名称+规格组合打分：None=名称都不沾边，或品名同但口径确实不同。"""
    if not name_n or not m_name:
        return None
    if name_n == m_name:
        if not spec_n or not m_spec:
            return SCORE_NAME_SPEC_EXACT - Decimal("6")  # 缺规格侧降权
        if spec_n == m_spec:
            return SCORE_NAME_SPEC_EXACT
        if _spec_aligned(spec_n, m_spec):
            return SCORE_NAME_SPEC_CONTAIN  # 同口径、写法不同（执行/标准号/PN）
        return None  # 品名同但 DN 不一样 → 不能替仓管员猜规格
    # 包含（长名含短名）按主数据为锚
    if m_name and (m_name in name_n or name_n in m_name):
        if spec_n and m_spec:
            if spec_n == m_spec:
                return SCORE_NAME_SPEC_CONTAIN + Decimal("2")
            if _spec_aligned(spec_n, m_spec):
                return SCORE_MERGED_CONTAIN
        elif not spec_n or not m_spec:
            return SCORE_MERGED_CONTAIN - Decimal("8")
    # 品名+规格合并串包含（OCR 单行「304球阀DN25」形态）
    merged = f"{name_n}{spec_n}"
    m_merged = f"{m_name}{m_spec}"
    if len(merged) >= 4 and len(m_merged) >= 4 and (m_merged in merged or merged in m_merged):
        return SCORE_MERGED_CONTAIN
    # 简称/别写骨架比对（「304球阀」vs「304不锈钢球阀」）：去常见材质间隔词
    # 后相等 → 视作包含命中（分数降权，OCR 简称常态）
    if _skeleton(name_n) == _skeleton(m_name):
        if spec_n and m_spec and _spec_aligned(spec_n, m_spec):
            return SCORE_MERGED_CONTAIN - Decimal("3")
        return SCORE_MERGED_CONTAIN - Decimal("8")
    # 相似度兜底（长名比对）
    ratio = SequenceMatcher(None, name_n, m_name).ratio()
    if ratio >= 0.82:
        base = SCORE_SIMILARITY_BASE + Decimal(str(int((ratio - 0.82) * 50)))
        if spec_n and m_spec:
            if spec_n == m_spec:
                return base + Decimal("8")
            if _spec_aligned(spec_n, m_spec):
                return base
        return base - Decimal("6")
    return None


def strip_query_words(text: str) -> str:
    """搜索/口语查询词清洗（「还有多少个25的阀门」→「25的阀门」）。"""
    return _STOPWORDS.sub("", text or "").strip()


def extract_spec_from_colloquial(text: str) -> str | None:
    """口语规格提取：「25的阀门」「540法兰」→ DN25 / DN540（搜索辅助）。"""
    cleaned = strip_query_words(text)
    m = re.search(r"(?:DN)?(\d{2,4})\s*(?:的|mm|MM)?", cleaned)
    if m:
        return f"DN{m.group(1)}"
    return None
