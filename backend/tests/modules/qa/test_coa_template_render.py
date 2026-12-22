"""COA 回填：格式规则、缺项拦截、旧值泄漏扫描、标注与模板一致性守卫。

用仿真模板直接驱动 ``_build``（不出网的纯函数路径），模型不参与。
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.exceptions import AppException
from app.modules.qa.models import CoaReport, CoaStandard
from app.modules.qa.service.coa import template_bind as bind
from app.modules.qa.service.coa import template_render as render
from app.modules.qa.service.coa.template_address import TemplateDoc, flat_text
from tests.modules.qa._coa_template_builder import build_template

SERIAL = bind.FieldDef("batch:serial_no", "batch", "流水号", "Serial No.")
BATCH_NO = bind.FieldDef("batch:batch_no", "batch", "批  号", "Batch No.")
MFG_DATE = bind.FieldDef("batch:mfg_date", "batch", "生产日期", "Mfg. Date", "date")
APPEARANCE = bind.FieldDef("item:appearance", "item", "外观", "Appearance", value_type="text")
WATER = bind.FieldDef("item:water", "item", "水分", "Water", unit="%", spec_text="≤5.0%")
IMPURITY_C = bind.FieldDef("item:impurity_c", "item", "杂质C-RRT约1.86", "Impurity C (RRT 1.86)", unit="%", spec_text="≤1.0%")
UNBOUND = bind.FieldDef("item:impurity_a", "item", "杂质A-RRT约0.76", "Impurity A (RRT 0.76)", unit="%", spec_text="≤3.0%")
CONCLUSION = bind.FieldDef("batch:conclusion", "batch", "结论", "Conclusion", "text")
FIELDS = {f.key: f for f in (SERIAL, BATCH_NO, MFG_DATE, APPEARANCE, WATER, IMPURITY_C, UNBOUND, CONCLUSION)}

VERDICT = {"kind": "text", "bilingual": True, "joiner": "", "suffix": ""}
PERCENT = {"kind": "number", "decimals": 2, "suffix": "%"}
DOT_DATE = {"kind": "date", "pattern": "%Y.%m.%d"}

POSITIVE = "本品符合企业内控标准。"
NEGATIVE = "本品不符合企业内控标准。"
CONCLUSION_SID = "T1.R5.G2.p0"  # 结论句格（跨两列）的第一段


def _data(filled: bool = True, leak: bool = False, conclusion: Sequence[str] | None = None) -> bytes:
    return build_template(filled=filled, leak=leak, conclusion=conclusion)


def _binding(data: bytes, **required: bool) -> dict[str, Any]:
    """与仿真模板对得上的标注：样例取模板里当前的文字。"""
    doc = TemplateDoc(data)

    def text(sid: str) -> str:
        return flat_text(doc.by_id[sid].element)

    specs = {
        "batch:serial_no": ("P1", "inplace", "XXXXXXXX" if text("P1").endswith("XXXXXXXX") else "26081215", {"kind": "text"}),
        "batch:batch_no": ("T0.R0.G1.p0", "replace", text("T0.R0.G1.p0"), {"kind": "text"}),
        "batch:mfg_date": ("T0.R0.G3.p0", "replace", text("T0.R0.G3.p0"), DOT_DATE),
        "item:appearance": ("T1.R1.G3.p0", "replace", text("T1.R1.G3.p0"), VERDICT),
        "item:water": ("T1.R2.G3.p0", "replace", text("T1.R2.G3.p0"), PERCENT),
        "item:impurity_c": ("T1.R4.G3.p0", "replace", text("T1.R4.G3.p0"), PERCENT),
    }
    return {
        "version": 1,
        "template_sha256": hashlib.sha256(data).hexdigest(),
        "verdicts": {},
        "fields": [
            {
                "field": key,
                "required": required.get(key.split(":", 1)[1], True),
                "slots": [{"sid": sid, "mode": mode, "sample": sample, "fmt": fmt}],
            }
            for key, (sid, mode, sample, fmt) in specs.items()
        ],
        "static_slots": [],
    }


def _conclusion_bound(
    data: bytes, *, positive: str = POSITIVE, negative: str = NEGATIVE
) -> dict[str, Any]:
    """结论位已绑定的标注：结论句格第一段绑到结论位，两句用语存好。"""
    binding = _binding(data)
    binding["fields"].append(
        {
            "field": "batch:conclusion",
            "required": False,
            "slots": [{"sid": CONCLUSION_SID, "mode": "replace", "sample": flat_text(TemplateDoc(data).by_id[CONCLUSION_SID].element), "fmt": {"kind": "text"}}],
        }
    )
    binding["conclusion_positive"] = positive
    binding["conclusion_negative"] = negative
    return binding


def _values(**overrides: str) -> dict[str, str]:
    values: dict[str, str] = {
        "batch:serial_no": "26112402",
        "batch:batch_no": "HAF2607002A",
        "batch:mfg_date": "2026-07-30",
        "item:appearance": "符合规定",
        "item:water": "1.5",
        "item:impurity_c": "0.06",
    }
    values.update(overrides)
    return {k: v for k, v in values.items() if v != ""}


def _context(
    data: bytes,
    values: dict[str, str],
    binding: dict[str, Any] | None = None,
    *,
    judgment: render.Judgment | None = None,
    choice: str = "auto",
) -> render._Context:
    return render._Context(
        CoaStandard(code="3205-006"),
        CoaReport(batch_no="HAF2607002A"),
        TemplateDoc(data),
        binding or _binding(data),
        FIELDS,
        values,
        judgment or render.Judgment(render.CONFORM, [], frozenset()),
        choice,
    )


_WATER_OUT = {
    "item_id": "water",
    "item": "水分",
    "kind": "limit",
    "result": "5.63%",
    "detail": "高于上限 5.0%（标准 ≤5.0%）",
}
NONCONFORMING = render.Judgment(render.NONCONFORM, [dict(_WATER_OUT)], frozenset({"water"}))


class TestFormatValue:
    def test_number_rounds_half_up_to_template_decimals(self) -> None:
        assert render.format_value({"kind": "number", "decimals": 2, "suffix": "%"}, "0.125", {}) == ("0.13%", False)
        assert render.format_value({"kind": "number", "decimals": 2, "suffix": "%"}, "4.5", {})[0] == "4.50%"
        assert render.format_value({"kind": "number", "decimals": 0, "suffix": "IU/mg"}, "1099.5", {})[0] == "1100IU/mg"
        assert render.format_value({"kind": "number", "decimals": 3}, "0.5", {})[0] == "0.500"

    def test_non_numeric_value_under_number_rule_keeps_comparator_and_unit(self) -> None:
        """数值型项目登记成了文字（＜1、未检出）：按文字出并补单位；比较符不转全角。"""
        fmt = {"kind": "number", "decimals": 2, "suffix": "cfu/g"}
        assert render.format_value(fmt, "<1", {}) == ("<1cfu/g", False)
        assert render.format_value(fmt, "未检出", {}) == ("未检出", False)  # 判定词后面不带单位
        assert render.format_value({**fmt, "bilingual": True}, "未检出", {})[0] == "未检出Not detected"

    def test_verdict_gets_english_when_dictionary_has_it(self) -> None:
        assert render.format_value(VERDICT, "符合规定", {})[0] == "符合规定Conform"
        assert render.format_value(VERDICT, "符合规定", {"符合规定": "Conforms"})[0] == "符合规定Conforms"
        newline = {**VERDICT, "joiner": "\n"}
        assert render.format_value(newline, "未检出", {})[0] == "未检出\nNot detected"
        # 已经是英文的值原样输出；词典里没有的只出中文并回报缺英文
        assert render.format_value(VERDICT, "Conform", {}) == ("Conform", False)
        assert render.format_value(VERDICT, "无色", {}) == ("无色", True)

    def test_date_follows_template_pattern(self) -> None:
        assert render.format_value(DOT_DATE, "2026-07-29", {})[0] == "2026.07.29"
        assert render.format_value({"kind": "date", "pattern": "%Y年%m月%d日"}, "2026-07-29", {})[0] == "2026年07月29日"

    def test_unit_suffix_keeps_its_original_characters(self) -> None:
        text, _missing = render.format_value({"kind": "number", "decimals": 0, "suffix": "µg/mg"}, "900", {})
        assert text == "900µg/mg" and "\u00b5" in text  # µ 不能被归一成希腊字母 μ


class TestBuild:
    def test_writes_values_and_leaves_everything_else_untouched(self) -> None:
        ctx = _context(_data(), _values())
        blob, check = render._build(ctx)
        assert blob is not None and check["ok"] and check["blocking"] == []
        assert check["template"] is None  # 这里的标准对象没有模板文件名
        assert check["written"] == {"batch": 3, "items": 3, "positions": 6}
        out = TemplateDoc(blob).by_id
        assert out["P1"].text == "CERTIFICATE OF ANALYSIS   26112402"  # 固定文字还在
        assert flat_text(out["T0.R0.G1.p0"].element) == "HAF2607002A"
        assert flat_text(out["T0.R0.G3.p0"].element) == "2026.07.30"
        assert flat_text(out["T1.R2.G3.p0"].element) == "1.50%"
        assert flat_text(out["T1.R1.G3.p0"].element) == "符合规定Conform"
        before = TemplateDoc(_data()).by_id
        for sid in ("T1.R1.G2.p0", "T1.R2.G2.p0", "P2", "H.P0", "F.P0", "T0.R0.G0.p0"):
            assert out[sid].text == before[sid].text

    def test_missing_required_value_blocks_and_lists_it(self) -> None:
        ctx = _context(_data(), _values(**{"item:water": ""}))
        blob, check = render._build(ctx)
        assert blob is None
        assert check["ok"] is False
        assert check["blocking"] == [{"kind": "missing", "field": "item:water", "label": "水分", "item": True}]

    def test_optional_value_left_empty_blanks_the_old_sample(self) -> None:
        """非必填字段没值：清空该位置，绝不带着模板旧值出报告。"""
        ctx = _context(_data(), _values(**{"item:impurity_c": ""}), _binding(_data(), impurity_c=False))
        blob, check = render._build(ctx)
        assert blob is not None and check["ok"]
        assert check["written"] == {"batch": 3, "items": 2, "positions": 5}  # 被清空的位置不算写入
        assert flat_text(TemplateDoc(blob).by_id["T1.R4.G3.p0"].element) == ""

    def test_old_batch_value_left_anywhere_blocks(self) -> None:
        ctx = _context(_data(leak=True), _values())
        blob, check = render._build(ctx)
        assert blob is None
        assert check["blocking"] == [
            {"kind": "stale", "sample": "HAF2607001A", "found_in": ["P4"]}
        ]

    def test_value_equal_to_the_new_one_is_not_a_leak(self) -> None:
        """模板里出现的批号与新批号相同（没换批）不算泄漏。"""
        ctx = _context(_data(leak=True), _values(**{"batch:batch_no": "HAF2607001A"}))
        blob, check = render._build(ctx)
        assert blob is not None and check["ok"]

    def test_blank_template_renders_into_empty_slots(self) -> None:
        data = _data(filled=False)
        ctx = _context(data, _values())
        blob, check = render._build(ctx)
        assert blob is not None and check["ok"]
        out = TemplateDoc(blob).by_id
        assert out["P1"].text == "CERTIFICATE OF ANALYSIS   26112402"
        assert flat_text(out["T1.R2.G3.p0"].element) == "1.50%"
        assert flat_text(out["T0.R0.G3.p0"].element) == "2026.07.30"

    def test_unbound_items_and_missing_english_are_warnings_not_blocks(self) -> None:
        ctx = _context(_data(), _values(**{"item:appearance": "无色", "item:impurity_a": "0.23"}))
        blob, check = render._build(ctx)
        assert blob is not None and check["ok"]
        kinds = sorted(w["kind"] for w in check["warnings"])
        assert kinds == ["no_english", "unbound_items"]
        no_english = next(w for w in check["warnings"] if w["kind"] == "no_english")
        assert no_english["text"] == "无色" and no_english["label"] == "外观"
        unbound = next(w for w in check["warnings"] if w["kind"] == "unbound_items")
        assert unbound["labels"] == ["杂质A-RRT约0.76"]
        assert blob is not None
        assert flat_text(TemplateDoc(blob).by_id["T1.R1.G3.p0"].element) == "无色"

    def test_unbound_batch_field_with_value_warns_but_does_not_block(self) -> None:
        """「包装规格」确认标注时没标注位置（人认可了）：有登记值只提示，不再悄悄不出现在 COA 上。"""
        fields = dict(FIELDS)
        fields["batch:packaging"] = bind.FieldDef("batch:packaging", "batch", "包装规格", "Packaging")
        ctx = render._Context(
            CoaStandard(code="3205-006"),
            CoaReport(batch_no="HAF2607002A"),
            TemplateDoc(_data()),
            _binding(_data()),
            fields,
            _values(**{"batch:packaging": "6kg/Tin"}),
        )
        blob, check = render._build(ctx)
        assert blob is not None and check["ok"]
        assert check["warnings"] == [
            {"kind": "unbound_batch", "count": 1, "labels": ["包装规格"]}
        ]
        # 没标注位置就不写：模板里的原文原样留着
        assert flat_text(TemplateDoc(blob).by_id["T0.R1.G1.p0"].element) == "5kg/Tin"

    def test_binding_verdict_dictionary_wins_over_builtin(self) -> None:
        ctx = _context(_data(), _values())
        ctx.binding["verdicts"] = {"符合规定": "Complies"}
        blob, _check = render._build(ctx)
        assert blob is not None
        assert flat_text(TemplateDoc(blob).by_id["T1.R1.G3.p0"].element) == "符合规定Complies"

    def test_filename_is_batch_and_standard_code(self) -> None:
        assert render._filename(_context(_data(), _values())) == "HAF2607002A_3205-006_COA.docx"


def _cell_lines(blob: bytes) -> list[str]:
    """输出里结论格的各段文字（按原文顺序）。"""
    doc = TemplateDoc(blob)
    return [p.text for p in doc.cell_paragraphs(CONCLUSION_SID)]


class TestBuildConclusion:
    """结论位：按判定写入两句用语之一；判不符合的数值结果前面加 @；三种情况拦着不许出。"""

    def test_conforming_report_fills_a_bound_conclusion_cell_with_the_positive_wording(self) -> None:
        """结论格留空的模板、结论位已绑定：判符合就写入「符合」用语，结论不再留空。"""
        data = _data(conclusion=[])
        ctx = _context(data, _values(), _conclusion_bound(data))
        blob, check = render._build(ctx)
        assert blob is not None and check["ok"], check
        assert _cell_lines(blob) == [POSITIVE]
        assert check["conclusion"] == {
            "judged": "conform",
            "reasons": [],
            "slot_bound": True,
            "positive": POSITIVE,
            "negative": NEGATIVE,
            "selected": "positive",
        }
        assert check["written"] == {"batch": 4, "items": 3, "positions": 7}

    def test_two_paragraph_cell_follows_the_wording_line_by_line(self) -> None:
        """中英分两段的结论格：用语按行依次写进各段，切换成「不符合」时英文半句也跟着换，
        不会留下模板里原来的肯定句。"""
        lines = ["本品符合企业内控标准。", "The product complies with In-house Specifications."]
        data = _data(conclusion=lines)
        binding = _conclusion_bound(
            data, positive="\n".join(lines), negative="本品不符合企业内控标准。\nThe product does not comply with In-house Specifications."
        )
        blob, check = render._build(_context(data, _values(), binding))
        assert blob is not None and _cell_lines(blob) == lines
        negative, check = render._build(_context(data, _values(), binding, choice="negative"))
        assert negative is not None and check["conclusion"]["selected"] == "negative"
        assert _cell_lines(negative) == [
            "本品不符合企业内控标准。",
            "The product does not comply with In-house Specifications.",
        ]

    def test_more_lines_than_paragraphs_are_joined_into_the_last_one(self) -> None:
        """只有一段的空格子写两行用语：两行接在最后一段里（Word 换行符），不凭空加段落。"""
        data = _data(conclusion=[])
        two_lines = "本品符合企业内控标准。\nThe product complies with In-house Specifications."
        ctx = _context(data, _values(), _conclusion_bound(data, positive=two_lines, negative="本品不符合企业内控标准。"))
        blob, _check = render._build(ctx)
        assert blob is not None
        assert _cell_lines(blob) == [two_lines]

    def test_leading_blank_paragraph_keeps_its_place(self) -> None:
        """结论格开头有空段落：默认用语已经跳过它，写回也要跳过——不能把文字上移到空段落里。"""
        lines = ["", "本品符合企业内控标准。", "The product complies."]
        data = _data(conclusion=lines)
        binding = _conclusion_bound(
            data, positive="\n".join(lines[1:]), negative="本品不符合企业内控标准。"
        )
        blob, check = render._build(_context(data, _values(), binding))
        assert blob is not None and check["ok"], check
        assert _cell_lines(blob) == lines

    def test_unbound_conclusion_slot_is_left_untouched(self) -> None:
        """模板还没绑结论位：这一格保持原样，不算缺项也不清空，照样能出。"""
        data = _data(conclusion=[POSITIVE])
        blob, check = render._build(_context(data, _values()))
        assert blob is not None and check["ok"]
        assert _cell_lines(blob) == [POSITIVE]
        assert check["conclusion"] == {
            "judged": "conform",
            "reasons": [],
            "slot_bound": False,
            "positive": "",
            "negative": "",
            "selected": None,
        }

    def test_inline_conclusion_paragraph_only_swaps_the_sentence(self) -> None:
        """结论句夹在固定文字中间（「结论：本品符合……」同一段）：只换那一句，固定文字和其他段落不动。"""
        data = _data()
        binding = _binding(data)
        binding["conclusion_negative"] = NEGATIVE
        binding["fields"].append(
            {
                "field": "batch:conclusion",
                "required": False,
                "slots": [{"sid": "P2", "mode": "inplace", "sample": "COA-HAF-3205-006", "fmt": {"kind": "text"}}],
            }
        )
        ctx = _context(data, _values(), binding, judgment=NONCONFORMING)
        blob, check = render._build(ctx)
        assert blob is not None and check["conclusion"]["selected"] == "negative"
        assert TemplateDoc(blob).by_id["P2"].text == f"No.:{NEGATIVE}"

    def test_nonconforming_report_writes_the_negative_wording_and_marks_the_values(self) -> None:
        """判不符合：写入「不符合」用语；确定超标的数值前面加 @，登记值本身不变，其他结果不带 @。"""
        data = _data(conclusion=[POSITIVE])
        ctx = _context(data, _values(), _conclusion_bound(data), judgment=NONCONFORMING)
        blob, check = render._build(ctx)
        assert blob is not None and check["ok"], check
        out = TemplateDoc(blob).by_id
        assert flat_text(out["T1.R2.G3.p0"].element) == "@1.50%"  # 水分：标记的那一项
        assert flat_text(out["T1.R4.G3.p0"].element) == "0.06%"  # 杂质C：没标记
        assert flat_text(out["T1.R1.G3.p0"].element) == "符合规定Conform"
        assert _cell_lines(blob) == [NEGATIVE]
        assert check["conclusion"]["selected"] == "negative"
        assert check["conclusion"]["reasons"] == [_WATER_OUT]
        water = next(f for f in check["writes"] if f["field"] == "item:water")
        assert (water["raw"], water["slots"][0]["text"]) == ("1.5", "@1.50%")

    def test_nonconforming_report_cannot_be_issued_as_conforming(self) -> None:
        """系统判不符合的记录，人工选「符合」也不出：口径是不许改回。"""
        data = _data(conclusion=[POSITIVE])
        ctx = _context(data, _values(), _conclusion_bound(data), judgment=NONCONFORMING, choice="positive")
        blob, check = render._build(ctx)
        assert blob is None
        assert check["blocking"] == [
            {
                "kind": "conclusion",
                "reason": "nonconform_forced",
                "message": "系统判定为不符合，不能按「符合」出具",
            }
        ]
        assert check["conclusion"]["selected"] is None

    def test_nonconforming_report_needs_a_bound_conclusion_slot(self) -> None:
        """判不符合、模板还没绑结论位：出不了，提示先去标注，不许带着模板原句（「符合」）出报告。"""
        data = _data(conclusion=[POSITIVE])
        ctx = _context(data, _values(), judgment=NONCONFORMING)
        blob, check = render._build(ctx)
        assert blob is None
        assert [(b["kind"], b["reason"]) for b in check["blocking"]] == [("conclusion", "no_slot")]
        assert "结论" in check["blocking"][0]["message"] and "标注" in check["blocking"][0]["message"]

    def test_nonconforming_report_needs_the_negative_wording(self) -> None:
        """判不符合、结论位绑了但「不符合」用语是空的：出不了，提示先去填用语。"""
        data = _data(conclusion=[POSITIVE])
        binding = _conclusion_bound(data, negative="")
        blob, check = render._build(_context(data, _values(), binding, judgment=NONCONFORMING))
        assert blob is None
        assert [(b["kind"], b["reason"]) for b in check["blocking"]] == [("conclusion", "no_wording")]
        assert "用语" in check["blocking"][0]["message"]

    def test_conforming_report_may_be_issued_as_nonconforming_by_choice(self) -> None:
        """系统判符合的记录，人工仍可以选「不符合」（规则看不到的原因）。"""
        data = _data(conclusion=[POSITIVE])
        ctx = _context(data, _values(), _conclusion_bound(data), choice="negative")
        blob, check = render._build(ctx)
        assert blob is not None and check["ok"]
        assert _cell_lines(blob) == [NEGATIVE]

    def test_conclusion_sentence_repeated_elsewhere_is_not_an_old_value_leak(self) -> None:
        """旧值泄漏扫描只管旧批号/旧日期：模板原句在别的段落里还出现一次（换成「不符合」后
        那一处仍留着原句），不算泄漏、不拦出具。"""
        data = _data(conclusion=[POSITIVE])
        doc = TemplateDoc(data)
        doc.write("P3", "replace", flat_text(doc.by_id["P3"].element), f"备注：{POSITIVE}")
        ctx = render._Context(
            CoaStandard(code="3205-006"),
            CoaReport(batch_no="HAF2607002A"),
            doc,
            _conclusion_bound(data),
            FIELDS,
            _values(),
            NONCONFORMING,
            "auto",
        )
        blob, check = render._build(ctx)
        assert blob is not None and check["ok"], check["blocking"]
        assert TemplateDoc(blob).by_id["P3"].text == f"备注：{POSITIVE}"


class TestGuards:
    def test_binding_that_no_longer_matches_template_is_rejected(self) -> None:
        doc = TemplateDoc(_data())
        binding = _binding(_data())
        render._verify_slots(doc, binding)  # 原样：通过
        binding["fields"][1]["slots"][0]["sample"] = "HAF2699999A"
        with pytest.raises(AppException) as exc:
            render._verify_slots(doc, binding)
        assert exc.value.status_code == 409 and exc.value.detail_msg == ["T0.R0.G1.p0"]

    def test_unknown_slot_in_binding_is_rejected(self) -> None:
        doc = TemplateDoc(_data())
        binding = _binding(_data())
        binding["fields"][4]["slots"][0]["sid"] = "T9.R9.G9.p0"
        with pytest.raises(AppException) as exc:
            render._verify_slots(doc, binding)
        assert "对不上" in exc.value.message and exc.value.detail_msg == ["T9.R9.G9.p0"]


def _item(key: str, name: str, **limits: Any) -> SimpleNamespace:
    """标准项目：带限度与单位（judge_conclusion 只看这几个属性）。"""
    return SimpleNamespace(
        id=key,
        name_cn=name,
        unit=limits.get("unit"),
        spec_text=limits.get("spec_text"),
        spec_min=limits.get("spec_min"),
        spec_max=limits.get("spec_max"),
    )


WATER = _item("water", "水分", unit="%", spec_text="≤5.0%", spec_max=5.0)
APPEARANCE_ITEM = _item("appearance", "外观")


class TestJudgeConclusion:
    """结论判定：任一项确定超标或写了否定判定 → 不符合；可能超限、判不了的不参与。"""

    def test_result_beyond_the_limit_is_nonconforming_and_marked(self) -> None:
        verdict = render.judge_conclusion([WATER, APPEARANCE_ITEM], {"water": (5.63, None), "appearance": (None, "符合规定")})
        assert verdict.judged == "nonconform"
        assert verdict.reasons == [
            {
                "item_id": "water",
                "item": "水分",
                "kind": "limit",
                "result": "5.63%",
                "detail": "高于上限 5.0%（标准 ≤5.0%）",
            }
        ]
        assert verdict.marked == frozenset({"water"})

    def test_results_within_limits_conform(self) -> None:
        verdict = render.judge_conclusion(
            [WATER, APPEARANCE_ITEM], {"water": (1.5, None), "appearance": (None, "符合规定")}
        )
        assert (verdict.judged, verdict.reasons, verdict.marked) == ("conform", [], frozenset())

    def test_comparator_results_count_as_conforming(self) -> None:
        """带比较符的结果按符合：出具口径是这类结果通常就是未检出，不算超限，也不加标记——
        哪怕比较符后面的数越过了上限（规则里只记「可能超限」）。"""
        below = render.judge_conclusion([WATER], {"water": (None, "<0.5")})
        possible = render.judge_conclusion([WATER], {"water": (None, "<5.5")})
        for verdict in (below, possible):
            assert (verdict.judged, verdict.reasons, verdict.marked) == ("conform", [], frozenset())

    def test_comparator_result_provably_out_of_range_is_nonconforming(self) -> None:
        """「＜0.5」对下限 ≥2.0：确定低于下限，照常判不符合并标记。"""
        assay = _item("assay", "含量", unit="%", spec_text="≥2.0%", spec_min=2.0)
        verdict = render.judge_conclusion([assay], {"assay": (None, "＜0.5")})
        assert verdict.judged == "nonconform"
        assert [(r["kind"], r["result"], r["detail"]) for r in verdict.reasons] == [
            ("limit", "＜0.5", "低于下限 2.0%（标准 ≥2.0%）")
        ]
        assert verdict.marked == frozenset({"assay"})

    def test_negative_verdict_word_is_nonconforming_but_not_marked(self) -> None:
        """文字结果写了否定判定（不符合规定 / 不合格）：结论不符合；它本身已经说明问题，不加 @。"""
        verdict = render.judge_conclusion([APPEARANCE_ITEM], {"appearance": (None, "不符合规定")})
        assert verdict.judged == "nonconform"
        assert verdict.reasons == [
            {"item_id": "appearance", "item": "外观", "kind": "verdict", "result": "不符合规定", "detail": ""}
        ]
        assert verdict.marked == frozenset()

    def test_what_cannot_be_judged_counts_as_conforming(self) -> None:
        """单位与项目对不上的结果、没配限度又解析不出原文的项目：判不了就不参与，不下不符合的结论。"""
        cfu = render.judge_conclusion([WATER], {"water": (None, "<1cfu/g")})
        no_limit = render.judge_conclusion([APPEARANCE_ITEM], {"appearance": (99.0, "99")})
        unregistered = render.judge_conclusion([WATER], {})
        for verdict in (cfu, no_limit, unregistered):
            assert (verdict.judged, verdict.reasons, verdict.marked) == ("conform", [], frozenset())
