"""COA 校验报告（盖章签字后的扫描件对照客户标准）。

AI 调用全部打桩：这里测的是「识别结果给定之后规则怎么判」和「识别链路在
OCR / 看图失败时怎么兜底」，不测模型本身。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pymupdf
import pytest
from httpx import AsyncClient

from app.core.exceptions import AppException
from app.modules.qa.service.coa import ai_parse, scan_parse, scan_rules, scan_verify
from app.modules.qa.service.coa import spec_limit as sl
from app.modules.qa.service.coa.docx_parse import (
    CoaDocxParse,
    CoaParsedItem,
    item_code,
)
from app.modules.qa.service.coa.scan_parse import ScanParse, open_scan, parse_scan
from tests.modules.qa.test_coa_api import (
    MANAGE,
    READ,
    _client,
    _mk_product,
    _mk_standard,
    _uniq,
)

pytestmark = pytest.mark.anyio

VERIFY = {"qa:coa:verify"}
SCANS = "/api/v1/qa/coa/scans/verify"
CONCLUSION_HTML = (
    '<table border=1><tr><td colspan="2">结论 Conclusion</td>'
    "<td colspan=\"3\">本品符合企业内控标准。The product complies with In-house "
    "Specifications.</td></tr></table>"
)


@pytest.fixture(autouse=True)
def _no_real_ai(monkeypatch: pytest.MonkeyPatch) -> None:
    """本模块不调真实 AI：客户端换成空壳，各用例再按需打桩具体的识别函数。"""

    @asynccontextmanager
    async def _fake_client() -> AsyncIterator[object]:
        yield object()

    monkeypatch.setattr(scan_parse, "ai_client", _fake_client)
    monkeypatch.setattr(scan_parse, "require_ai", lambda: None)


def _item(
    name_cn: str,
    name_en: str | None = None,
    *,
    value_type: str = "number",
    unit: str | None = None,
    spec_text: str | None = None,
    spec_min: float | None = None,
    spec_max: float | None = None,
    **extra: Any,
) -> SimpleNamespace:
    """一个标准项目（不落库）。"""
    return SimpleNamespace(
        id=uuid.uuid4(),
        code=item_code(name_cn, name_en),
        name_cn=name_cn,
        name_en=name_en,
        value_type=value_type,
        unit=unit,
        spec_text=spec_text,
        spec_min=spec_min,
        spec_max=spec_max,
        **extra,
    )


def _parsed(name_cn: str, result: str | None = None, **kwargs: Any) -> CoaParsedItem:
    """COA 上识别到的一行结果。"""
    value_num = sl.parse_result(None, result)
    value_num = value_num.value if value_num is not None and value_num.op is None else None
    return CoaParsedItem(name_cn=name_cn, result=result, value_num=value_num, **kwargs)


def _sign_row(
    role: str,
    *,
    sig: tuple[str, str, str] = ("signed", "name", "张三"),
    date: tuple[str, str, str] = ("filled", "date", "2026.11.06"),
) -> dict[str, Any]:
    """签字栏的一行看图结果：(status, content_type, text)。"""
    return {
        "role": role,
        "signature": dict(zip(("status", "content_type", "text"), sig)),
        "date": dict(zip(("status", "content_type", "text"), date)),
    }


def _sign_payload(*rows: dict[str, Any], found: bool = True) -> dict[str, Any]:
    return {"found": found, "rows": list(rows), "notes": []}


SIGNED = _sign_payload(
    _sign_row("准备人 Prepared by:"),
    _sign_row("复核人 Checked by:"),
    _sign_row("批准人 Approved by:"),
)


def _blank_pdf(pages: int = 2) -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page(width=595, height=842)
    return doc.tobytes()


def _payload(code: str, *, items: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    """值版提取的模型载荷（与真实链路同形态，经 _build_parse 复判）。"""
    return {
        "serial_no": "26110618",
        "report_no": f"COA-{code}",
        "batch_info": {
            "product": "盐酸万古霉素 Vancomycin Hydrochloride",
            "batch_no": "HAP2610005EB",
            "mfg_date": "2026.10.23",
            "packaging": "5kg/Tin",
        },
        "batch_info_fields": [
            {"label_cn": "生产日期", "label_en": "Mfg. Date", "value": "2026.10.23"},
            {"label_cn": "包装规格", "label_en": "Packaging", "value": "5kg/Tin"},
        ],
        "items": items,
    } | extra


GOOD_ITEMS = [
    {"name_cn": "pH", "spec_text": "2.5～4.5", "result": "2.87", "value_num": 2.87},
    {"name_cn": "水分", "name_en": "Water", "unit": "%", "spec_text": "≤5.0%", "result": "1.9", "value_num": 1.9},
    {"name_cn": "炽灼残渣", "unit": "%", "spec_text": "≤1.0%", "result": "0.12", "value_num": 0.12},
]


def _scan(code: str, *, items: list[dict[str, Any]] | None = None, **extra: Any) -> ScanParse:
    """一份各方面都合格的识别结果；用例按需改 items / extra 覆盖字段。"""
    parse = ai_parse._build_parse(_payload(code, items=GOOD_ITEMS if items is None else items))
    found, rows = scan_rules.normalize_signature_rows(SIGNED)
    assert found
    kwargs: dict[str, Any] = {
        "parse": parse,
        "ocr_text": CONCLUSION_HTML,
        "page_count": 1,
        "signature_rows": rows,
        "signature_page": 1,
    }
    return ScanParse(**(kwargs | extra))


# ─────────────────────── 越界判定（口径同前端 coaSpecLimit.ts） ───────────────────────


class TestSpecLimit:
    def test_numeric_result_against_min_max(self):
        """数值结果：高于上限、低于下限都算越界；正好压在限值上算合格。"""
        limit = sl.SpecLimit(2.5, 4.5)
        hit = sl.check_spec_limit(limit, 4.6, None)
        assert (hit.side, hit.certainty, hit.bound) == ("above", "definite", 4.5)
        hit = sl.check_spec_limit(limit, 2.4, None)
        assert (hit.side, hit.certainty) == ("below", "definite")
        assert sl.check_spec_limit(limit, 4.5, None) is None
        assert sl.check_spec_limit(limit, 2.5, None) is None

    def test_comparator_result_judged_one_sided(self):
        """带比较符的结果只知一边：证明不了越界的记「可能超限」，证明得了的照常判。"""
        assert sl.check_spec_limit(sl.SpecLimit(None, 1.5), None, "＜2").certainty == "possible"
        below = sl.check_spec_limit(sl.SpecLimit(2.0, None), None, "<0.5")
        assert (below.side, below.certainty) == ("below", "definite")
        above = sl.check_spec_limit(sl.SpecLimit(None, 2.0), None, ">3")
        assert (above.side, above.certainty) == ("above", "definite")
        # >2.5 落在 2.5~5 的区间里，但证明不了不超过上限 5
        assert sl.check_spec_limit(sl.SpecLimit(2.5, 5.0), None, ">2.5").certainty == "possible"
        # <0.8 对上限 2.0：不可能越界
        assert sl.check_spec_limit(sl.SpecLimit(None, 2.0), None, "<0.8") is None

    def test_limit_falls_back_to_spec_text(self):
        """没填上下限字段时回退解析标准原文；解析不干净的给不出限度。"""
        assert sl.spec_limit_of(_item("杂质 A", spec_text="≤3.0%")) == sl.SpecLimit(None, 3.0)
        assert sl.spec_limit_of(_item("含量", spec_text="≥91.0%")) == sl.SpecLimit(91.0, None)
        assert sl.spec_limit_of(_item("pH", spec_text="2.5~4.5")) == sl.SpecLimit(2.5, 4.5)
        # 短横区间同样要解析；两端带单位时解析不出数字，按前端同口径不判
        assert sl.spec_limit_of(_item("pH值", spec_text="2.5-4.5")) == sl.SpecLimit(2.5, 4.5)
        assert sl.spec_limit_of(_item("组分B1+B2", spec_text="3.0%-11.0%")) is None
        # 全角比较符与负温度区间
        assert sl.spec_limit_of(_item("内毒素", spec_text="＜0.25EU/mg")) == sl.SpecLimit(None, 0.25)
        assert sl.spec_limit_of(_item("储存", spec_text="-25~-15")) == sl.SpecLimit(-25.0, -15.0)
        assert sl.spec_limit_of(_item("杂质数", spec_text="不得超过 5 个")) is None
        assert sl.spec_limit_of(_item("颜色", spec_text="≤Y2 or GY2")) is None
        # 字段优先于原文
        assert sl.spec_limit_of(_item("水分", spec_text="≤5.0%", spec_max=3.0)) == sl.SpecLimit(None, 3.0)

    def test_unit_mismatch_and_non_numeric_not_judged(self):
        """结果自带单位且与项目单位对不上不判；判定词、描述性文字一律不判。"""
        assert sl.check_spec_limit(sl.SpecLimit(None, 1.0), None, "<1cfu/g", "%") is None
        assert sl.check_spec_limit(sl.SpecLimit(None, 1000.0), None, "<1cfu/g", "cfu/g") is None
        for text in ("符合规定", "低于报告限", "白色粉末", "1:2", "约1.0"):
            assert sl.check_spec_limit(sl.SpecLimit(None, 5.0), None, text, "%") is None

    def test_hit_message_keeps_printed_wording(self):
        """越界说明沿用标准原文里的写法：3.0 不写成 3。"""
        hit = sl.check_spec_limit(sl.SpecLimit(None, 3.0), 3.5, None, "%")
        message = sl.limit_hit_message(hit, display="3.5%", spec_text="≤3.0%", unit="%")
        assert message == "结果 3.5%，高于上限 3.0%（标准 ≤3.0%）"


# ─────────────────────── 项目对齐 ───────────────────────


class TestAlignItems:
    def test_align_by_exact_name_and_stripped_ordinal(self):
        """三级认领：中英拼接键一致 → 只有中文名一致 → 去掉序号前缀后中文名一致。"""
        items = [
            _item("UPLC 鉴别", "UPLC Identification"),
            _item("氯化物鉴别", "Chlorides Identification"),
            _item("红外鉴别", "IR Identification"),
        ]
        parsed = [
            _parsed("UPLC 鉴别", "符合规定", name_en="UPLC Identification"),
            _parsed("氯化物鉴别", "符合规定", name_en="Chloride identification"),  # 英文措辞不同
            _parsed("红外鉴别", "符合规定"),
        ]
        alignment = scan_rules.align_items(parsed, items)
        assert [(p.name, s.name_cn, c) for p, s, c in alignment.pairs] == [
            ("UPLC 鉴别", "UPLC 鉴别", "exact"),
            ("氯化物鉴别", "氯化物鉴别", "name"),
            ("红外鉴别", "红外鉴别", "name"),
        ]
        assert not alignment.missing and not alignment.extra

        # COA 印「A.UPLC 鉴别」，标准里存的是「UPLC 鉴别」
        assert scan_rules.align_key("A.UPLC 鉴别") == scan_rules.align_key("UPLC 鉴别")
        assert scan_rules.align_key("B.氯化物鉴别") == "氯化物鉴别"
        assert scan_rules.align_key("（1）溶解性") == "溶解性"

    def test_align_by_english_name_when_chinese_name_differs(self):
        """COA 把代号并进了中文名（「杂质（RRT1.03）」对标准里的「杂质」）：按英文名认领；
        英文名在标准里不唯一（两个吸光度都叫 Absorbance）时不认。"""
        items = [
            _item("杂质", "Impurity at RRT1.03"),
            _item("吸光度(450nm)", "Absorbance"),
            _item("吸光度(370nm)", "Absorbance"),
        ]
        parsed = [
            _parsed("杂质（RRT1.03）", "0.25%", name_en="Impurity at RRT1.03"),
            _parsed("吸光度(450nm)", "0.007", name_en="Absorbance"),
        ]
        alignment = scan_rules.align_items(parsed, items)
        assert [(p.name, s.name_cn, c) for p, s, c in alignment.pairs] == [
            ("杂质（RRT1.03）", "杂质", "english"),
            ("吸光度(450nm)", "吸光度(450nm)", "exact"),
        ]
        assert [s.name_cn for s in alignment.missing] == ["吸光度(370nm)"]
        assert not alignment.extra

    def test_unmatched_are_sorted_into_missing_unaligned_extra(self):
        """对不上的分三类：真缺的记缺项，名称相近的配成一对，COA 多出的记标准外。"""
        items = [
            _item("N-亚硝基-万古霉素", "N-nitroso-vancomycin"),
            _item("杂质(杂质 E-RRT 约 0.37 杂质 B-RRT 约 0.70)"),
            _item("外观"),
        ]
        parsed = [
            _parsed("杂质 B+E (杂质 E-RRT 约 0.34 杂质 B-RRT 约 0.68)", "0.12%"),
            _parsed("溶液颜色", "符合规定"),
            _parsed("外观", "符合规定"),
        ]
        alignment = scan_rules.align_items(parsed, items)
        assert [s.name_cn for s, _ in alignment.unaligned] == ["杂质(杂质 E-RRT 约 0.37 杂质 B-RRT 约 0.70)"]
        assert [s.name_cn for s in alignment.missing] == ["N-亚硝基-万古霉素"]
        assert [p.name for p in alignment.extra] == ["溶液颜色"]
        assert len(alignment.pairs) == 1

    def test_same_chinese_name_on_two_items_is_not_guessed(self):
        """标准里两项同名（只有英文不同）时，COA 上一行不能随认领给其中一项。"""
        items = [_item("外观", "Appearance"), _item("外观", "Appearance of solution")]
        parsed = [_parsed("外观", "符合规定")]
        alignment = scan_rules.align_items(parsed, items)
        assert not alignment.pairs
        # 一项提示人工核对，另一项照常记缺项——都不能悄悄算作已对上
        assert len(alignment.unaligned) + len(alignment.missing) == 2

    def test_empty_english_name_is_not_a_match_key(self):
        """英文名为空的项不能靠空键被认领：COA 上没英文名的多出行只记「标准外」，
        没英文名的标准项照常记缺项（否则缺项被吞、还可能拿别的行的结果去判）。"""
        items = [_item("pH", "pH"), _item("水分", None)]
        parsed = [_parsed("溶液颜色", "符合规定")]
        alignment = scan_rules.align_items(parsed, items)
        assert not alignment.pairs
        assert [s.name_cn for s in alignment.missing] == ["pH", "水分"]
        assert [p.name for p in alignment.extra] == ["溶液颜色"]


# ─────────────────────── 结果 / 批次信息 / 结论 ───────────────────────


class TestJudgeResult:
    def test_blank_and_non_conforming_fail(self):
        """结果没填、写了不符合/不合格/英文否定：直接不合格。"""
        assert scan_rules.judge_result(_item("pH", spec_min=2.5, spec_max=4.5), None, None, None).status == "fail"
        assert scan_rules.judge_result(_item("pH", spec_min=2.5, spec_max=4.5), "  ", None, None).status == "fail"
        verdict = scan_rules.judge_result(_item("外观", value_type="text"), "不符合规定", None, None)
        assert verdict.status == "fail" and "不符合" in (verdict.message or "")
        # 「不合格」与英文否定句同样算问题，不能被肯定词 conform 放过
        assert scan_rules.judge_result(_item("外观", value_type="text"), "不合格", None, None).status == "fail"
        assert scan_rules.judge_result(_item("外观", value_type="text"), "Not conform", None, None).status == "fail"

    def test_out_of_limit_and_possible_out_of_limit(self):
        """越界是确定的问题；带比较符证明不了的只是提醒人工核对。"""
        water = _item("水分", "Water", unit="%", spec_text="≤5.0%", spec_max=5.0)
        verdict = scan_rules.judge_result(water, "5.2", 5.2, "%")
        assert verdict.status == "fail"
        assert verdict.message == "结果 5.2%，高于上限 5.0%（标准 ≤5.0%）"
        assert scan_rules.judge_result(water, "4.9", 4.9, "%").status == "pass"
        # ＞6 对上限 5.0：一定越界
        assert scan_rules.judge_result(water, "＞6", None, "%").status == "fail"
        # 限度收到 3.0 后，＜4 证明不了在限内
        water.spec_max = 3.0
        assert scan_rules.judge_result(water, "＜4", None, "%").status == "review"

    def test_judgement_words(self):
        """判定词与「未检出」：文字型项目合格；数值型项目写了判定词核不了数值。"""
        text_item = _item("细菌内毒素", value_type="text", unit="IU/mg", spec_text="<0.25IU/mg", spec_max=0.25)
        assert scan_rules.judge_result(text_item, "符合规定", None, None).status == "pass"
        number_item = _item("重金属", unit="ppm", spec_text="≤30ppm", spec_max=30.0)
        verdict = scan_rules.judge_result(number_item, "符合规定", None, None)
        assert verdict.status == "review" and "「符合规定」" in (verdict.message or "")
        impurity = _item("杂质 4", unit="%", spec_text="≤0.3%", spec_max=0.3)
        assert scan_rules.judge_result(impurity, "未检出", None, None).status == "pass"
        assert scan_rules.judge_result(impurity, "低于报告限", None, None).status == "pass"
        # 有下限的项目（含量 ≥1050）写「未检出」不能算合格
        assay = _item("含量", unit="IU/mg", spec_text="≥1050IU/mg", spec_min=1050.0)
        assert scan_rules.judge_result(assay, "未检出", None, None).status == "review"

    def test_unit_mismatch_and_unparseable_limit(self):
        """COA 上的单位与标准对不上要人工核对；标准没有数值限度的只看有没有填。"""
        water = _item("水分", unit="%", spec_text="≤5.0%", spec_max=5.0)
        verdict = scan_rules.judge_result(water, "1200", 1200.0, "ppm")
        assert verdict.status == "review" and "单位" in (verdict.message or "")
        count = _item("大于 0.30% 的杂质个数", spec_text="不得超过 5 个")
        assert scan_rules.judge_result(count, "1", 1.0, None).status == "pass"
        verdict = scan_rules.judge_result(count, "少量", None, None)
        assert verdict.status == "review"


class TestBatchAndConclusion:
    def test_batch_field_rules(self):
        """批号、流水号是必识别项；其余字段空了不行，日期型还得是日期。"""
        assert scan_rules.judge_batch_field("batch_no", "批号", "text", None).message == "批号未识别"
        assert scan_rules.judge_batch_field("serial_no", "流水号", "text", " ").message == "流水号未识别"
        assert scan_rules.judge_batch_field("packaging", "包装规格", "text", "").message == "包装规格未填写"
        verdict = scan_rules.judge_batch_field("mfg_date", "生产日期", "date", "2026年13月1日")
        assert verdict.status == "fail" and "不是有效日期" in (verdict.message or "")
        assert scan_rules.judge_batch_field("mfg_date", "生产日期", "date", "2026.10.23").status == "pass"

    def test_product_name_matches_standard_product(self):
        """品名要与标准所属产品对得上（互相包含即可），对不上或没识别到都提醒人工核对。"""
        assert scan_rules.judge_product_name("盐酸万古霉素", "盐酸万古霉素").status == "pass"
        assert scan_rules.judge_product_name("盐酸万古霉素", "盐酸万古霉素B").status == "pass"
        assert scan_rules.judge_product_name("盐酸达巴万星", "盐酸万古霉素").status == "review"
        assert scan_rules.judge_product_name(None, "盐酸万古霉素").status == "review"

    def test_conclusion_read_from_ocr_table(self):
        """结论从 OCR 的表格里找「结论」行：没找到、写不符合/不合格/英文否定都不算过。"""
        assert scan_rules.extract_conclusion(CONCLUSION_HTML).startswith("本品符合企业内控标准")
        assert scan_rules.extract_conclusion("<table><tr><td>pH</td><td>2.87</td></tr></table>") is None
        assert scan_rules.judge_conclusion(None).status == "fail"
        assert scan_rules.judge_conclusion("本品不符合企业内控标准").status == "fail"
        assert scan_rules.judge_conclusion("检验结论：不合格").status == "fail"
        assert scan_rules.judge_conclusion("The product does not conform to specification.").status == "fail"
        assert scan_rules.judge_conclusion("本品符合企业内控标准").status == "pass"


# ─────────────────────── 签字栏 ───────────────────────


def _judge_rows(*rows: dict[str, Any]) -> list[scan_rules.Verdict]:
    found, normalized = scan_rules.normalize_signature_rows(_sign_payload(*rows))
    assert found
    return [scan_rules.judge_signature_row(row) for row in normalized]


class TestSignatureRules:
    def test_fully_signed_rows_pass(self):
        """每一行都签了名、写了日期：通过；认不出字但有笔迹也算签了。"""
        verdicts = _judge_rows(
            _sign_row("准备人 Prepared by:"),
            _sign_row("复核人 Checked by:", sig=("signed", "name", "(有笔迹但无法辨认)")),
            _sign_row("批准人 Approved by:", date=("filled", "date", "2026.11.6")),
        )
        assert [v.status for v in verdicts] == ["pass", "pass", "pass"]

    def test_blank_signature_or_date_fails(self):
        """没签字、签了名没写日期，都是确定的问题。"""
        verdict = _judge_rows(_sign_row("准备人 Prepared by:", sig=("blank", "none", "")))[0]
        assert verdict.status == "fail" and verdict.message == "准备人未签字"
        verdict = _judge_rows(_sign_row("批准人 Approved by:", date=("blank", "none", "")))[0]
        assert verdict.status == "fail" and "没有写日期" in (verdict.message or "")

    def test_swapped_signature_and_date_detected(self):
        """签名处写了日期、日期处写了姓名：判为写反了。"""
        verdict = _judge_rows(
            _sign_row("复核人 Checked by:", sig=("signed", "date", "2026.11.06"), date=("filled", "name", "李霞"))
        )[0]
        assert verdict.status == "fail"
        assert "写反" in (verdict.message or "") and "2026.11.06" in (verdict.message or "")

    def test_date_written_in_signature_column_fails(self):
        """只有签名处写了日期（日期处仍是日期）：同样是问题。"""
        verdict = _judge_rows(_sign_row("准备人 Prepared by:", sig=("signed", "date", "2026.11.06")))[0]
        assert verdict.status == "fail" and "不是姓名" in (verdict.message or "")

    def test_unclear_and_malformed_flag_review(self):
        """看不清、日期缺年份、日期不像日期：不下结论，提醒人工核对。"""
        unclear = _judge_rows(_sign_row("准备人 Prepared by:", sig=("unclear", "other", "?")))[0]
        assert unclear.status == "review"
        partial = _judge_rows(_sign_row("准备人 Prepared by:", date=("filled", "date", "11.06")))[0]
        assert partial.status == "review" and "缺年份" in (partial.message or "")
        odd = _judge_rows(_sign_row("准备人 Prepared by:", date=("filled", "date", "去年底")))[0]
        assert odd.status == "review"
        other = _judge_rows(_sign_row("准备人 Prepared by:", sig=("signed", "other", "/")))[0]
        assert other.status == "review"

    def test_missing_payload_is_never_treated_as_signed(self):
        """看图没找到签字栏、或返回残缺：一律按「没识别到」处理，不能默认已签字。"""
        assert scan_rules.normalize_signature_rows(None) == (False, [])
        assert scan_rules.normalize_signature_rows({"found": False, "rows": [SIGNED["rows"][0]]})[0] is False
        found, rows = scan_rules.normalize_signature_rows({"found": True, "rows": [{"role": "批准人"}]})
        assert found and rows[0].signature.status == "blank" and rows[0].date.status == "blank"
        assert scan_rules.judge_signature_row(rows[0]).message == "批准人未签字"


# ─────────────────────── 识别管线 ───────────────────────


def _stub_vision(
    monkeypatch: pytest.MonkeyPatch,
    *,
    signature: list[dict[str, Any]] | None = None,
    transcribed: str = "<table><tr><td>pH</td><td>2.87</td></tr></table>",
    fail_signature: bool = False,
) -> list[str]:
    """打桩看图：按提示词分流到签字栏判读 / 整页转写。返回收到的提示词供断言。"""
    calls: list[str] = []
    queue = list(signature or [])

    async def _fake(_client: object, prompt: str, _jpegs: list[bytes]) -> dict[str, Any]:
        calls.append("转写" if "转写" in prompt else "签字栏")
        if "签字栏" not in prompt:
            return {"text": transcribed}
        if fail_signature:
            raise RuntimeError("看图服务繁忙")
        return queue.pop(0)

    monkeypatch.setattr(scan_parse, "chat_vision", _fake)
    return calls


def _stub_extract(monkeypatch: pytest.MonkeyPatch, code: str = "HAP-3207-009") -> None:
    async def _fake(_client: object, _text: str) -> CoaDocxParse:
        return ai_parse._build_parse(_payload(code, items=GOOD_ITEMS))

    monkeypatch.setattr(scan_parse, "extract_values", _fake)


class TestScanPipeline:
    async def test_truncated_ocr_page_is_transcribed_by_vision(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """OCR 某一页输出被截断：只把这一页交给多模态整页转写，并记进 fallback_pages。"""

        async def _ocr(_client: object, _name: str, _data: bytes) -> list[Any]:
            return [
                scan_parse.OcrPage(0, "第一页", "stop"),
                scan_parse.OcrPage(1, "第二页前半", "length"),
            ]

        monkeypatch.setattr(scan_parse, "ocr_pages", _ocr)
        calls = _stub_vision(monkeypatch, signature=[SIGNED])
        _stub_extract(monkeypatch)
        scan = await parse_scan(_blank_pdf(2), "coa.pdf")
        assert scan.fallback_pages == [2]
        assert "第一页" in scan.ocr_text and "<table>" in scan.ocr_text and "第二页前半" not in scan.ocr_text
        assert calls.count("转写") == 1 and calls.count("签字栏") == 1
        assert scan.signature_page == 2 and len(scan.signature_rows) == 3

    async def test_whole_ocr_failure_transcribes_every_page(self, monkeypatch: pytest.MonkeyPatch):
        """OCR 整次调用失败：每一页都转多模态转写，校验照常进行（结果里标出兜底页）。"""

        async def _ocr(_client: object, _name: str, _data: bytes) -> list[Any]:
            raise RuntimeError("OCR 识别失败 HTTP 503")

        monkeypatch.setattr(scan_parse, "ocr_pages", _ocr)
        calls = _stub_vision(monkeypatch, signature=[SIGNED])
        _stub_extract(monkeypatch)
        scan = await parse_scan(_blank_pdf(2), "coa.pdf")
        assert scan.fallback_pages == [1, 2] and calls.count("转写") == 2
        assert scan.parse.batch_info["batch_no"] == "HAP2610005EB"

    async def test_signature_searched_backwards_from_last_page(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """末页没有签字栏就往前翻：两页的扫描件在第 1 页找到。"""

        async def _ocr(_client: object, _name: str, _data: bytes) -> list[Any]:
            return [scan_parse.OcrPage(0, "第一页", "stop"), scan_parse.OcrPage(1, "第二页", "stop")]

        monkeypatch.setattr(scan_parse, "ocr_pages", _ocr)
        calls = _stub_vision(monkeypatch, signature=[_sign_payload(found=False), SIGNED])
        _stub_extract(monkeypatch)
        scan = await parse_scan(_blank_pdf(2), "coa.pdf")
        assert scan.signature_page == 1 and calls == ["签字栏", "签字栏"]
        assert scan.fallback_pages == []

    async def test_signature_vision_failure_degrades_to_manual_review(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """看图服务出错不算整份校验失败：签字栏留空，由规则提示人工核对。"""

        async def _ocr(_client: object, _name: str, _data: bytes) -> list[Any]:
            return [scan_parse.OcrPage(0, "第一页", "stop")]

        monkeypatch.setattr(scan_parse, "ocr_pages", _ocr)
        _stub_vision(monkeypatch, fail_signature=True)
        _stub_extract(monkeypatch)
        scan = await parse_scan(_blank_pdf(1), "coa.pdf")
        assert scan.signature_page is None and scan.signature_rows == []
        assert scan.parse.report_no == "COA-HAP-3207-009"

    async def test_transcription_failure_fails_the_file(self, monkeypatch: pytest.MonkeyPatch):
        """OCR 失败且多模态也转写不出文字：这份文件按识别失败处理，给出重试提示。"""

        async def _ocr(_client: object, _name: str, _data: bytes) -> list[Any]:
            return []

        monkeypatch.setattr(scan_parse, "ocr_pages", _ocr)
        _stub_vision(monkeypatch, signature=[SIGNED], transcribed="")
        _stub_extract(monkeypatch)
        with pytest.raises(AppException) as caught:
            await parse_scan(_blank_pdf(1), "coa.pdf")
        assert caught.value.status_code == 502

    def test_broken_or_encrypted_pdf_is_rejected(self):
        """打不开的、设了打开密码的 PDF 直接 400，不进识别。"""
        with pytest.raises(AppException) as caught:
            open_scan(b"not a pdf at all")
        assert caught.value.status_code == 400 and "PDF" in caught.value.message

        doc = pymupdf.open()
        doc.new_page()
        encrypted = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="o", user_pw="u")
        with pytest.raises(AppException) as caught:
            open_scan(encrypted)
        assert "密码" in caught.value.message


# ─────────────────────── 接口 ───────────────────────


async def _verify(
    ac: AsyncClient, files: list[tuple[str, bytes]], standard_id: Any = None
):
    return await ac.post(
        SCANS,
        files=[("files", (name, data, "application/pdf")) for name, data in files],
        data={"standard_id": str(standard_id)} if standard_id else {},
    )


class TestScanVerifyApi:
    async def test_verify_needs_its_own_permission(self, monkeypatch: pytest.MonkeyPatch):
        """校验报告要 qa:coa:verify：只读、出具权限都不够；有验证权限才能用。"""
        monkeypatch.setattr(scan_verify, "parse_scan", _scan_stub({"a.pdf": _scan("HAP-3207-009")}))
        async with _client(None) as (ac, _):
            assert (await _verify(ac, [("a.pdf", _blank_pdf(1))])).status_code == 401
        async with _client(READ | {"qa:coa:issue"}) as (ac, _):
            assert (await _verify(ac, [("a.pdf", _blank_pdf(1))])).status_code == 403
        async with _client(VERIFY) as (ac, _):
            assert (await _verify(ac, [("a.pdf", _blank_pdf(1))])).status_code == 200

    async def test_clean_scan_passes_every_section(self, monkeypatch: pytest.MonkeyPatch):
        """一份合格扫描件：标准按报告编号自动匹配，批次信息/结果/结论/签字全部通过，
        并且不落任何库。"""
        code = _uniq("HAP-3999-009-")
        monkeypatch.setattr(scan_verify, "parse_scan", _scan_stub({"ok.pdf": _scan(code)}))
        async with _client(MANAGE | VERIFY) as (ac, session):
            product = await _mk_product(ac)
            resp = await ac.put(
                f"/api/v1/qa/coa/products/{product['id']}/fields",
                json={
                    "fields": [
                        {"key": "mfg_date", "label_cn": "生产日期", "label_en": "Mfg. Date", "field_type": "date"},
                        {"key": "packaging", "label_cn": "包装规格", "label_en": "Packaging", "field_type": "text"},
                    ]
                },
            )
            assert resp.status_code == 200, resp.text
            standard = await _mk_standard(ac, product["id"], code=code)

            resp = await _verify(ac, [("ok.pdf", _blank_pdf(1))])
            assert resp.status_code == 200, resp.text
            (result,) = resp.json()["data"]
            assert result["status"] == "passed", result["findings"]
            assert result["error"] is None
            assert result["standard"]["id"] == standard["id"]
            assert result["report"] == {
                "report_no": f"COA-{code}",
                "serial_no": "26110618",
                "batch_no": "HAP2610005EB",
                "product": "盐酸万古霉素 Vancomycin Hydrochloride",
            }
            assert [(f["key"], f["status"]) for f in result["fields"]] == [
                ("product_name", "pass"),
                ("batch_no", "pass"),
                ("serial_no", "pass"),
                ("mfg_date", "pass"),
                ("packaging", "pass"),
            ]
            assert [i["status"] for i in result["items"]] == ["pass"] * 3
            assert result["items"][1]["recognized"] == "1.9%"
            assert result["conclusion"]["status"] == "pass"
            assert [r["role"] for r in result["signature"]["rows"]] == ["准备人", "复核人", "批准人"]
            assert result["counts"] == {"fail": 0, "review": 0, "info": 0}
            # 校验只读：没有多出任何登记或留档
            reports = await ac.get("/api/v1/qa/coa/reports", params={"product_id": product["id"]})
            assert reports.json()["data"] == []
            renders = await ac.get("/api/v1/qa/coa/renders", params={"product_id": product["id"]})
            assert renders.json()["data"] == []

    async def test_problems_are_reported_per_section(self, monkeypatch: pytest.MonkeyPatch):
        """缺项、越界、批次信息没填、结论不符合、没签字：各归各的板块，总览为「有问题」。"""
        code = _uniq("HAP-3999-009-")
        scan = _scan(
            code,
            items=[GOOD_ITEMS[0], dict(GOOD_ITEMS[1], result="5.2", value_num=5.2)],
            signature_page=None,
            signature_rows=[],
            ocr_text='<table><tr><td colspan="2">结论 Conclusion</td><td>不符合规定</td></tr></table>',
        )
        scan.parse.serial_no = None
        monkeypatch.setattr(scan_verify, "parse_scan", _scan_stub({"bad.pdf": scan}))
        async with _client(MANAGE | VERIFY) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"], code=code)
            (result,) = (await _verify(ac, [("bad.pdf", _blank_pdf(1))])).json()["data"]

        assert result["status"] == "issues" and result["standard"]["id"] == standard["id"]
        by_name = {item["name"]: item for item in result["items"]}
        assert by_name["炽灼残渣"]["status"] == "missing"
        assert by_name["水分"]["status"] == "fail" and "高于上限" in by_name["水分"]["message"]
        assert by_name["pH"]["status"] == "pass"
        sections = {(f["section"], f["message"]) for f in result["findings"] if f["severity"] == "fail"}
        assert ("result", "炽灼残渣：COA 上没有这一项") in sections
        assert ("result", "水分：结果 5.2%，高于上限 5.0%（标准 ≤5.0%）") in sections
        assert ("batch", "流水号未识别") in sections
        assert ("conclusion", "结论为不符合：「不符合规定」") in sections
        assert result["conclusion"]["status"] == "fail"
        # 没识别到签字栏是「需人工核对」而不是「没签字」
        review = [f for f in result["findings"] if f["severity"] == "review"]
        assert [f["section"] for f in review] == ["signature"]
        assert result["counts"] == {"fail": 4, "review": 1, "info": 0}

    async def test_unmatched_standard_offers_candidates_and_override(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """报告编号对不上任何标准：返回候选让人选；指定标准重跑后照常判定。"""
        known = _uniq("HAP-3999-009-")
        unknown = _uniq("HAP-0000-000-")
        monkeypatch.setattr(scan_verify, "parse_scan", _scan_stub({"a.pdf": _scan(unknown)}))
        async with _client(MANAGE | VERIFY) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"], code=known)
            (result,) = (await _verify(ac, [("a.pdf", _blank_pdf(1))])).json()["data"]

            assert result["status"] == "unmatched" and result["standard"] is None
            # 候选是全部启用中的标准：开发库里还有别的，只确认新建的那份在列
            candidates = {c["id"]: c for c in result["standard_candidates"]}
            assert standard["id"] in candidates
            assert candidates[standard["id"]]["product_name"] == product["name"]
            # 签字栏不依赖标准，没匹配时也照样给
            assert result["signature"]["found"] is True

            (result,) = (
                await _verify(ac, [("a.pdf", _blank_pdf(1))], standard_id=standard["id"])
            ).json()["data"]
            assert result["status"] == "passed" and result["standard"]["id"] == standard["id"]

    async def test_chosen_standard_conflicting_with_printed_number_is_flagged(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """指定标准与 COA 上报告编号对应的标准不一致：仍按指定标准判，但要记一条
        需核对——机器人把整批报告一起重发时，不能按错标准静默出结论。"""
        chosen_code = _uniq("HAP-3999-009-")
        printed_code = _uniq("HAP-3999-010-")
        monkeypatch.setattr(
            scan_verify, "parse_scan", _scan_stub({"a.pdf": _scan(printed_code)})
        )
        async with _client(MANAGE | VERIFY) as (ac, _):
            product = await _mk_product(ac)
            chosen = await _mk_standard(ac, product["id"], code=chosen_code)
            await _mk_standard(ac, product["id"], code=printed_code)
            (result,) = (
                await _verify(ac, [("a.pdf", _blank_pdf(1))], standard_id=chosen["id"])
            ).json()["data"]

        assert result["standard"]["id"] == chosen["id"]
        assert result["status"] == "review"
        assert any(
            "另一个客户标准" in finding["message"] for finding in result["findings"]
        )

    async def test_batch_keeps_order_and_isolates_failures(self, monkeypatch: pytest.MonkeyPatch):
        """一次传多份：结果与上传同序；不是 PDF 的、识别出错的各报各的，不拖累其它。"""
        code = _uniq("HAP-3999-009-")
        good = _scan(code)

        async def _parse(data: bytes, filename: str) -> ScanParse:
            if filename == "boom.pdf":
                raise RuntimeError("连接重置")
            return good

        monkeypatch.setattr(scan_verify, "parse_scan", _parse)
        async with _client(MANAGE | VERIFY) as (ac, _):
            product = await _mk_product(ac)
            await _mk_standard(ac, product["id"], code=code)
            resp = await _verify(
                ac,
                [
                    ("notes.docx", b"PK\x03\x04 not a pdf"),
                    ("ok.pdf", _blank_pdf(1)),
                    ("boom.pdf", _blank_pdf(1)),
                ],
            )
        assert resp.status_code == 200, resp.text
        results = resp.json()["data"]
        assert [r["filename"] for r in results] == ["notes.docx", "ok.pdf", "boom.pdf"]
        assert [r["status"] for r in results] == ["failed", "passed", "failed"]
        assert "只支持 PDF" in results[0]["error"]
        assert "识别时出错" in results[2]["error"]

    async def test_judgement_failure_only_fails_that_file(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """判定阶段出错只影响那一份：一份 failed、其它照常出结果，不能整批 500。"""
        code = _uniq("HAP-3999-009-")
        good = _scan(code)
        monkeypatch.setattr(
            scan_verify, "parse_scan", _scan_stub({"a.pdf": good, "b.pdf": good})
        )
        original_match = scan_verify._match_standard
        calls = {"count": 0}

        async def _flaky_match(db: Any, parse: Any) -> Any:
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("匹配炸了")
            return await original_match(db, parse)

        monkeypatch.setattr(scan_verify, "_match_standard", _flaky_match)
        async with _client(MANAGE | VERIFY) as (ac, _):
            product = await _mk_product(ac)
            await _mk_standard(ac, product["id"], code=code)
            resp = await _verify(ac, [("a.pdf", _blank_pdf(1)), ("b.pdf", _blank_pdf(1))])
        assert resp.status_code == 200, resp.text
        first, second = resp.json()["data"]
        assert first["status"] == "failed" and "校验时出错" in first["error"]
        assert second["status"] == "passed"

    async def test_standard_override_only_for_single_file(self, monkeypatch: pytest.MonkeyPatch):
        """指定客户标准时一次只能校验一份：多份直接 400，不悄悄只给第一份用。"""
        monkeypatch.setattr(scan_verify, "parse_scan", _scan_stub({}))
        async with _client(VERIFY) as (ac, _):
            resp = await _verify(
                ac, [("a.pdf", _blank_pdf(1)), ("b.pdf", _blank_pdf(1))], standard_id=uuid.uuid4()
            )
        assert resp.status_code == 400 and "一份" in resp.json()["message"]

    async def test_fallback_pages_are_flagged_for_manual_check(self, monkeypatch: pytest.MonkeyPatch):
        """走了多模态兜底的页：内容照常判定，另加一条「数字请逐项核对」的提醒。"""
        code = _uniq("HAP-3999-009-")
        scan = _scan(code, page_count=2, fallback_pages=[2])
        monkeypatch.setattr(scan_verify, "parse_scan", _scan_stub({"a.pdf": scan}))
        async with _client(MANAGE | VERIFY) as (ac, _):
            product = await _mk_product(ac)
            await _mk_standard(ac, product["id"], code=code)
            (result,) = (await _verify(ac, [("a.pdf", _blank_pdf(2))])).json()["data"]
        assert result["status"] == "review" and result["fallback_pages"] == [2]
        assert result["findings"] == [
            {
                "severity": "review",
                "section": "report",
                "message": "第 2 页 OCR 没有识别完整，已改由多模态整页转写，这一页的数字请逐项核对",
            }
        ]


def _scan_stub(scans: dict[str, ScanParse]):
    """parse_scan 打桩：按文件名返回给定识别结果；没给的就按「识别出错」处理。"""

    async def _fake(data: bytes, filename: str) -> ScanParse:
        if filename not in scans:
            raise RuntimeError(f"没有为 {filename} 准备识别结果")
        return scans[filename]

    return _fake
