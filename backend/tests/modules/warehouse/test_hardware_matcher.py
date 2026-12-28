"""五金库四级匹配器单测（纯函数，不触网、不依赖数据库）。

业务背景（2026-12-28 送货单 P02612150119 全单 31 行零匹配）：供应商送货单的
规格列写法是「DN32，执行 GB/T 4219」，主数据（五金库清单 Excel 导入）写的是
「DN32 GB/T 4219.1_x001e_2008」——标准号一简一全，还有 Excel 把「—」转义成
_x001e_ 的脏字符，整串互不包含；匹配器在「品名完全相等但规格串不包含」时直接
判为不沾边返回 None，正确物料被丢弃，整单零匹配。

覆盖的业务场景：
1. 规格写法差异不再是障碍：执行/标点/标准号简全/PN 标注/Excel 转义，只要
   品名同且 DN 同，就该匹配到正确那一档 DN 的物料（不是同品名的其它 DN）。
2. 供应商别写经同义词归一：PVC=UPVC、直接/直接头/束节=直通、水管=UPVC管。
3. 同义词证据优先于纯字面相似：「UPVC直接」靠 83% 字面相似踩线 82 分不可靠，
   同义词命中给 88 分并标 synonym，取后者。
4. 放宽规格口径的同时护栏要更紧：塑料件不能吸附到不锈钢件；同品名不同 DN
   不能猜；DN10 不是 DN100 的前缀；跨品类（止回阀→截止阀）照旧拦。
5. 主数据里确实没有的东西（闷盖/胶水/板材）就该 unmatched，留给人工兜底。
6. 编码精确匹配（L1）不受影响。
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from app.modules.warehouse.hardware import matcher as hw


@dataclass
class _M:
    """与 matcher.MaterialLike 协议对齐的最小物料（主数据行形状）。"""

    id: str
    name: str
    spec: str | None = None
    code: str | None = None
    managed_class: str = "stocked"


# 主数据规格写法：五金库清单 Excel 导入原样（_x001e_ 是 Excel 对「—」的转义）
_UPVC = "DN{dn} GB/T 4219.1_x001e_2008"
_ABS = "DN{dn} GB/T 20207.1-2006"


def _upvc_pool() -> list[_M]:
    """UPVC 管件族（品名精确、DN 分档）——送货单主力品类。"""
    return [
        _M("u-t32", "UPVC三通", _UPVC.format(dn=32)),
        _M("u-t50", "UPVC三通", _UPVC.format(dn=50)),
        _M("u-e32", "UPVC弯头", _UPVC.format(dn=32)),
        _M("u-e50", "UPVC弯头", _UPVC.format(dn=50)),
        _M("u-f50", "UPVC法兰", _UPVC.format(dn=50)),
        _M("u-p32", "UPVC管道", _UPVC.format(dn=32)),
        _M("u-p50", "UPVC管道", _UPVC.format(dn=50)),
        _M("u-s50", "UPVC直通", _UPVC.format(dn=50)),
        _M("u-v50", "UPVC球阀", _UPVC.format(dn=50)),
    ]


def _abs_pool() -> list[_M]:
    """ABS 管件族（主数据规格带标准号全称 -2006）。"""
    return [
        _M("a-f20", "ABS法兰", _ABS.format(dn=20)),
        _M("a-f25", "ABS法兰", _ABS.format(dn=25)),
        _M("a-e65", "ABS弯头", _ABS.format(dn=65)),
    ]


def _metal_pool() -> list[_M]:
    """金属件（主数据规格是型号+DN 或 φ外径*壁厚）。"""
    return [
        _M("m-t32", "304不锈钢三通", "φ32*3"),
        _M("m-v25", "304不锈钢球阀", "Q41F-16P DN25", code="51137589"),
        _M("m-v100", "304不锈钢球阀", "Q41F-16P DN100"),
        _M("m-cv25", "304不锈钢截止阀", "DN25"),
    ]


# ── 1. 规格写法差异 ──


def test_supplier_spec_with_zhixing_and_short_standard_matches_same_dn() -> None:
    """送货单「UPVC三通 | DN32，执行 GB/T 4219」须命中主数据 UPVC三通 DN32。

    整单零匹配的根因行：品名完全相等，规格串因「执行」+标准号简写互不包含，
    旧版直接判 None。还要确认命中的是 DN32 而非同品名的 DN50。
    """
    r = hw.match_one(name="UPVC 三通", spec="DN32，执行 GB/T 4219", materials=_upvc_pool())
    assert r.material is not None and r.material.id == "u-t32"
    assert r.method == hw.METHOD_NAME_SPEC
    assert r.score == hw.SCORE_NAME_SPEC_CONTAIN
    assert not r.low_confidence


def test_pn_and_guobiao_houdu_annotation_do_not_break_match() -> None:
    """送货单「DN50 PN16 国标厚度，执行 GB/T 4219」是对主数据「DN50 GB/T…」的加注。

    PN/国标厚度是供应商补充说明，主数据没记；口径核 DN50 对上即可。
    """
    r = hw.match_one(
        name="UPVC 三通", spec="DN50 PN16 国标厚度，执行 GB/T 4219", materials=_upvc_pool()
    )
    assert r.material is not None and r.material.id == "u-t50"


def test_abs_fitting_short_standard_matches_full_standard_master() -> None:
    """ABS 件「DN20，执行 GB/T 20207」须命中「ABS法兰 DN20 GB/T 20207.1-2006」。

    标准号 20207 与 20207.1-2006 是简写/全称关系，不能当成两个规格。
    """
    r = hw.match_one(name="ABS 法兰", spec="DN20，执行 GB/T 20207", materials=_abs_pool())
    assert r.material is not None and r.material.id == "a-f20"
    assert r.method == hw.METHOD_NAME_SPEC


def test_same_name_but_absent_dn_stays_unmatched() -> None:
    """「UPVC三通 DN200」清单里没有 → 必须 unmatched，不能吸附到任一其它 DN。

    品名同但口径确实不同时，匹配器要留给人工兜底，不替仓管员猜规格。
    """
    r = hw.match_one(name="UPVC三通", spec="DN200，执行 GB/T 4219", materials=_upvc_pool())
    assert r.material is None
    assert r.method == hw.METHOD_UNMATCHED


def test_query_without_dn_does_not_guess_a_dn() -> None:
    """「UPVC三通 | 国标」没给 DN → unmatched；十档 DN 不能随便挑一档。"""
    r = hw.match_one(name="UPVC三通", spec="国标", materials=_upvc_pool())
    assert r.material is None


# ── 2. 供应商别写 / 同义词 ──


def test_pvc_alias_matches_upvc_master_and_ignores_standard_number() -> None:
    """送货单「PVC 球阀 | PVC 球阀 DN50，执行 GB/T 37842」须命中 UPVC球阀 DN50。

    两个干扰：① 供应商把 UPVC 写成 PVC；② 规格列把品名也抄进去了，且球阀
    标准号是 GB/T 37842 而主数据（复制粘贴错）写的是 4219——标准号不能当匹配键。
    """
    r = hw.match_one(
        name="PVC 球阀", spec="PVC 球阀 DN50，执行 GB/T 37842", materials=_upvc_pool()
    )
    assert r.material is not None and r.material.id == "u-v50"
    assert r.method == hw.METHOD_SYNONYM
    assert r.score <= hw.SCORE_SYNONYM_CAP


@pytest.mark.parametrize("alias", ["UPVC 直接", "UPVC 直接头", "UPVC 束节"])
def test_zhijie_aliases_match_zhitong_master(alias: str) -> None:
    """车间/供应商叫「直接 / 直接头 / 束节」，主数据叫「UPVC直通」——都该归一命中。"""
    r = hw.match_one(name=alias, spec="DN50，执行 GB/T 4219", materials=_upvc_pool())
    assert r.material is not None and r.material.id == "u-s50"
    assert r.method == hw.METHOD_SYNONYM


def test_shuiguan_colloquial_maps_to_upvc_pipe() -> None:
    """口语「水管」= 主数据「UPVC管道」（原有的同义词能力不能退化）。"""
    r = hw.match_one(name="水管", spec="DN50", materials=_upvc_pool())
    assert r.material is not None and r.material.id == "u-p50"


def test_short_name_contained_in_master_name_matches() -> None:
    """送货单「UPVC 管」vs 主数据「UPVC管道」：短名被长名包含，口径对上即命中。"""
    r = hw.match_one(name="UPVC 管", spec="DN50，执行 GB/T 4219", materials=_upvc_pool())
    assert r.material is not None and r.material.id == "u-p50"
    assert r.method == hw.METHOD_NAME_SPEC


# ── 3. 同义词证据优先于字面相似 ──


def test_synonym_evidence_beats_coincidental_string_similarity() -> None:
    """「UPVC直接」对「UPVC直通」：字面相似 83% 恰好踩线 82 分，不可靠。

    同义词展开后品名精确相等，应给 88 分并标 synonym——这样即使主数据以后
    多了「UPVC直角」这类同族词，也不会靠字面相似并列抢走。
    """
    r = hw.match_one(name="UPVC 直接", spec="DN50，执行 GB/T 4219", materials=_upvc_pool())
    assert r.material is not None and r.material.id == "u-s50"
    assert r.method == hw.METHOD_SYNONYM
    assert r.score == hw.SCORE_SYNONYM_CAP


def test_exact_name_hit_outranks_synonym_rewrite() -> None:
    """原名就精确命中时不该被同义词改写抢走：主数据若同时有「PVC管」与「UPVC管道」，
    查「PVC管」应命中原名的那个（98/92 分），而非改写后的 85 分。"""
    pool = [*_upvc_pool(), _M("p-p50", "PVC管", _UPVC.format(dn=50))]
    r = hw.match_one(name="PVC管", spec="DN50", materials=pool)
    assert r.material is not None and r.material.id == "p-p50"
    assert r.method == hw.METHOD_NAME_SPEC


# ── 4. 护栏：放宽口径的同时不能放松 ──


def test_plastic_query_never_adsorbs_to_metal_master() -> None:
    """清单里没有 UPVC三通 时，「UPVC三通 DN32」不能吸附到「304不锈钢三通 φ32*3」。

    口径核放宽后两者骨架同为「三通」且 DN32 对得上（φ32 归一成 DN32），
    材质族护栏须拦住塑料→不锈钢的跨材质误配。
    """
    r = hw.match_one(name="UPVC三通", spec="DN32，执行 GB/T 4219", materials=_metal_pool())
    assert r.material is None


def test_metal_query_never_adsorbs_to_plastic_master() -> None:
    """反向同理：「304不锈钢三通 DN32」不能吸附到「UPVC三通 DN32」。"""
    r = hw.match_one(name="304不锈钢三通", spec="DN32", materials=_upvc_pool())
    assert r.material is None


def test_same_material_family_skeleton_alias_still_matches() -> None:
    """材质族护栏不能误伤自己人：「304球阀 DN25」（简称）须命中「304不锈钢球阀
    Q41F-16P DN25」——304 与 304不锈钢同族，骨架同为「球阀」。"""
    r = hw.match_one(name="304球阀", spec="DN25", materials=_metal_pool())
    assert r.material is not None and r.material.id == "m-v25"


def test_dn10_is_not_treated_as_substring_of_dn100() -> None:
    """「304不锈钢球阀 DN10」清单里只有 DN100 那档 → unmatched。

    「DN10」是「Q41F-16P DN100」的前缀子串，但 DN 号不同，不能当包含命中。
    """
    r = hw.match_one(name="304不锈钢球阀", spec="DN10", materials=_metal_pool())
    assert r.material is None


def test_category_guard_still_blocks_cross_category() -> None:
    """2026-11-06 真库演练回归：清单无止回阀时「止回阀 DN25」不能吸附到截止阀。"""
    r = hw.match_one(name="止回阀", spec="DN25", materials=_metal_pool())
    assert r.material is None


def test_category_word_recognized_despite_space_in_query_name() -> None:
    """送货单品名「UPVC 管」中间带空格：品类词「UPVC管」须照样识别出来。

    没有管道只有球阀时，「UPVC 管 DN50」与「UPVC球阀 DN50」字面相似 91%，
    靠品类护栏（管≠阀）拦住，不能吸附到球阀。
    """
    pool = [m for m in _upvc_pool() if m.id == "u-v50"]
    r = hw.match_one(name="UPVC 管", spec="DN50，执行 GB/T 4219", materials=pool)
    assert r.material is None


# ── 5. 主数据里没有的东西 ──


@pytest.mark.parametrize(
    ("name", "spec"),
    [
        ("ABS 闷盖", "DN80，执行 GB/T 20207"),
        ("ABS 胶水", "450ml/瓶 带刷"),
        ("UPVC 胶水 717 灰色", "500ml"),
        ("UPVC 板", "焊接款 1300*2000*3mm"),
        ("UPVC 焊接板", "1000*2000*3，GB/T 22789"),
    ],
)
def test_items_absent_from_master_stay_unmatched(name: str, spec: str) -> None:
    """闷盖/胶水/板材不在五金库清单里 → 必须 unmatched 交人工，不能乱配。"""
    r = hw.match_one(name=name, spec=spec, materials=[*_upvc_pool(), *_abs_pool()])
    assert r.material is None
    assert r.method == hw.METHOD_UNMATCHED


# ── 6. 编码精确（L1）不受影响 ──


def test_erp_code_exact_wins_over_name_spec() -> None:
    """单上有采购 ERP 编码时以编码为准，哪怕品名规格写得风马牛不相及。"""
    r = hw.match_one(
        code=" 51137589 ", name="随便写的", spec="xx", materials=_metal_pool()
    )
    assert r.material is not None and r.material.id == "m-v25"
    assert r.method == hw.METHOD_ERP_CODE
    assert r.score == hw.SCORE_CODE_EXACT


# ── 规格归一化本身（ERP 对账 / 重复单指纹两个调用方共用） ──


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("DN32，执行 GB/T 4219", "DN32GB/T4219"),
        ("DN32 GB/T 4219.1_x001e_2008", "DN32GB/T4219.1-2008"),
        ("DN50 PN16 国标厚度，执行 GB/T 4219", "DN50PN16国标厚度GB/T4219"),
        ("φ45×3.5mm", "DN45*3.5"),
    ],
)
def test_normalize_spec_hygiene(raw: str, expected: str) -> None:
    """规格归一化：剥「执行」与分隔标点、修 Excel 转义 _x001e_；原有 φ/×/mm 规则不变。"""
    assert hw.normalize_spec(raw) == expected


def test_normalize_spec_makes_erp_and_ocr_rows_comparable() -> None:
    """ERP 对账按归一规格做相等比较：ERP 导入的「—」被转义、OCR 读成「执行 GB/T」，
    两侧归一后应相等，对账不能因写法不同判成两行。"""
    erp_spec = hw.normalize_spec("DN32 GB/T 4219.1_x001e_2008")
    ocr_spec = hw.normalize_spec("DN32 GB/T 4219.1-2008")
    assert erp_spec == ocr_spec
