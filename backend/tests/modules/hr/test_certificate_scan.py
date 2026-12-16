"""证件扫描件识别：身份证号的确定性校验、证书编号多读一致才采信、各页证件汇总，
以及「每页读两遍 + 整份 OCR」的调用形态。AI 接口用 httpx.MockTransport 模拟，不触达真实 DeepSeek。
"""

import base64
import json
from datetime import date
from typing import Any

import httpx
import pytest

from app.core.exceptions import AppException
from app.modules.hr.labor_contract.contract_recognize import (
    RecognitionError,
    id_card_checksum_ok,
)
from app.modules.hr.service import certificate_scan as scan
from tests.modules.hr import certificate_fixtures as cf
from tests.modules.hr import labor_contract_fixtures as fx

ID = cf.id_card_with_birth(15)  # 号里出生日期 1990-01-15


@pytest.fixture(autouse=True)
def _no_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    """重试前的等待缩成 0：用例里触发重试时不用干等。"""
    monkeypatch.setattr(scan, "RETRY_DELAY", 0)


def _page(*reads: dict[str, Any], ocr: str = "") -> list[list[list[dict[str, Any]]]]:
    """一页的读数：每个参数是一遍读到的证件对象。"""
    return [[[read] for read in reads]]


def _with_id_checksum(prefix: str) -> str:
    """给 17 位数字补上身份证校验位——模拟一个碰巧能过身份证校验的毕业证编号。"""
    total = sum(
        int(char) * weight
        for char, weight in zip(prefix, (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2), strict=True)
    )
    return prefix + "10X98765432"[total % 11]


# ─── 身份证 ───


def test_id_card_number_needs_valid_checksum_and_consistent_readings() -> None:
    """身份证号：校验位正确、且几路读数指向同一个号码才采纳。
    有一遍读错一位（校验位对不上）不要紧，其余读数一致就行；都读错、或读出两个不同的有效号码则不采纳并说明原因。"""
    spaced = f"公民身份号码 {ID[:6]} {ID[6:14]} {ID[14:]}"  # 证件上是分组印的
    result = scan.assemble(_page(cf.id_card_doc(number=ID), cf.id_card_doc(number=ID)), [spaced])
    assert result.id_card is not None
    assert result.id_card.number == ID and result.id_card.number_problem is None
    assert result.id_card.birth == date(1990, 1, 15)  # 取号里的出生日期
    assert (result.id_card.issue_date, result.id_card.expiry_date) == (date(2020, 1, 1), date(2040, 1, 1))

    misread = ID[:10] + ("0" if ID[10] != "0" else "1") + ID[11:]
    result = scan.assemble(_page(cf.id_card_doc(number=misread), cf.id_card_doc(number=ID)), [""])
    assert result.id_card is not None and result.id_card.number == ID

    result = scan.assemble(_page(cf.id_card_doc(number=ID), cf.id_card_doc(number=cf.id_card_with_birth(20))), [""])
    assert result.id_card is not None and result.id_card.number is None
    assert "不一样" in (result.id_card.number_problem or "")

    result = scan.assemble(_page(cf.id_card_doc(number=misread), cf.id_card_doc(number=misread)), [""])
    assert result.id_card is not None and result.id_card.number is None
    assert "没有读准" in (result.id_card.number_problem or "")


def test_printed_birth_on_card_must_match_the_number() -> None:
    """证面印的出生日期和号码里的对不上：号码再标准也不采纳（两处都可能读错了），出生日期留证面的给人核对。"""
    document = cf.id_card_doc(number=ID, birth="1991-01-15")
    result = scan.assemble(_page(document, document), [""])
    assert result.id_card is not None and result.id_card.number is None
    assert "出生日期" in (result.id_card.number_problem or "")
    assert result.id_card.birth == date(1991, 1, 15)


def test_id_card_front_and_back_are_merged() -> None:
    """正反面被拆成两条、甚至不在同一页：合成一条身份证结论，姓名取人像面的、有效期取国徽面的；「长期」认得出来。"""
    result = scan.assemble(
        _page(cf.id_card_doc(validity=None), cf.id_card_doc(validity=None))
        + _page(cf.id_card_doc(back_only=True, validity="长期"), cf.id_card_doc(back_only=True, validity="长期")),
        ["", ""],
    )
    assert result.page_count == 2
    assert result.id_card is not None
    assert result.id_card.number == ID and result.id_card.name == "张三"
    assert result.id_card.is_permanent is True and result.id_card.expiry_date is None
    assert result.warnings == []


def test_id_card_remembers_which_pages_it_is_on() -> None:
    """记下身份证在哪几页：正面在第 1 页、国徽面在第 2 页时是 [1, 2]——入库时这几页归身份证的记录。"""
    result = scan.assemble(
        _page(cf.id_card_doc(validity=None), cf.id_card_doc(validity=None))
        + _page(cf.id_card_doc(back_only=True), cf.id_card_doc(back_only=True)),
        ["", ""],
    )
    assert result.id_card is not None and result.id_card.pages == [1, 2]


def test_validity_period_is_read_from_common_writings() -> None:
    """身份证有效期限：起止日期、「长期」、读不出三种形态；截止日不晚于起始日的当作没读出截止日。"""
    assert scan.parse_validity("2016.07.22-2036.07.22") == (date(2016, 7, 22), date(2036, 7, 22), False)
    assert scan.parse_validity("2016年7月22日-2036年7月22日") == (date(2016, 7, 22), date(2036, 7, 22), False)
    assert scan.parse_validity("长期") == (None, None, True)
    assert scan.parse_validity(None) == (None, None, False)
    assert scan.parse_validity("2020.01.01-2019.01.01") == (date(2020, 1, 1), None, False)


def test_ocr_only_contributes_numbers_after_their_own_labels() -> None:
    """OCR 文字只认「公民身份号码」后面的号码：同一页上碰巧能过身份证校验位的毕业证编号不会被当成第二个身份证号。"""
    passing_certificate_no = _with_id_checksum("99010120250500000")
    assert id_card_checksum_ok(passing_certificate_no)  # 前提：这个编号确实能过身份证校验位
    text = f"公民身份号码 {ID}\n证书编号：{passing_certificate_no}"
    assert scan.ocr_id_cards(text) == {ID}
    assert scan.ocr_certificate_no(text) == passing_certificate_no
    result = scan.assemble(_page(cf.id_card_doc(number=ID), cf.id_card_doc(number=ID)), [text])
    assert result.id_card is not None and result.id_card.number == ID


# ─── 毕业证 / 学位证 / 其它证件 ───


def test_certificate_number_needs_two_matching_readings() -> None:
    """证书编号没有校验位，单次读不可靠：视觉两遍 + OCR 三个读数里至少两个一致才采信。
    模型吞掉连续的 0 之后两遍可能一致但位数不对（毕业证 18 位、学位证 16 位），同样不采信、标「待补」。"""
    def page(first: dict[str, Any], second: dict[str, Any], ocr: str = "") -> scan.ScannedDocument:
        return scan.assemble(_page(first, second), [ocr]).documents[0]

    document = page(cf.diploma_doc(), cf.diploma_doc(), f"证书编号：{cf.DIPLOMA_NO}")
    assert document.certificate_no == cf.DIPLOMA_NO and document.unconfirmed == []

    # 视觉两遍不一致，OCR 和其中一遍一致
    document = page(cf.diploma_doc(), cf.diploma_doc(number="990101202505000002"), f"证书编号：{cf.DIPLOMA_NO}")
    assert document.certificate_no == cf.DIPLOMA_NO

    # 只有 OCR 读对、视觉两遍都吞了数字：没有第二路佐证，不采信
    document = page(
        cf.diploma_doc(number="99010202505000001"), cf.diploma_doc(number="9901020500001"),
        f"证书编号：{cf.DIPLOMA_NO}",
    )
    assert document.certificate_no is None and "证书编号" in document.unconfirmed

    # 两遍一致但只有 15 位
    document = page(cf.diploma_doc(number="990120250500001"), cf.diploma_doc(number="990120250500001"))
    assert document.certificate_no is None

    document = page(cf.diploma_doc(scan.DOC_DEGREE), cf.diploma_doc(scan.DOC_DEGREE))
    assert document.certificate_no == cf.DEGREE_NO


def test_dates_need_two_matching_readings_and_text_comes_from_first_read() -> None:
    """发证日期、有效期两遍读数一致才采信，不一致留空标「待补」；学校这类文字字段取第一遍的。"""
    first = cf.diploma_doc(school="甲学院", issue_date="2025-06-02")
    second = cf.diploma_doc(school="乙学院", issue_date="2025-06-03")
    document = scan.assemble(_page(first, second), [""]).documents[0]
    assert document.school == "甲学院"
    assert document.issue_date is None and document.unconfirmed == ["发证日期"]

    health = cf.other_doc()
    document = scan.assemble(_page(health, health), [""]).documents[0]
    assert document.doc_type == scan.DOC_HEALTH and document.certificate_name == "健康证明"
    assert (document.issue_date, document.expiry_date) == (date(2025, 3, 1), date(2026, 3, 1))
    assert document.certificate_no == "JK20250001"


def test_study_details_are_kept_and_names_are_only_clues() -> None:
    """毕业证页的学校、专业、学历层次和学位证页的学位都保留（导入时写进备注）；
    姓名只当线索收集：各页各遍读到的都在，出现多的排前面，身份证上的优先。"""
    result = scan.assemble(
        _page(cf.id_card_doc(name="张三"), cf.id_card_doc(name="张三"))
        + _page(cf.diploma_doc(name="张三丰"), cf.diploma_doc(name="张三"))
        + _page(cf.diploma_doc(scan.DOC_DEGREE), cf.diploma_doc(scan.DOC_DEGREE)),
        ["", "", ""],
    )
    assert [d.doc_type for d in result.documents] == [scan.DOC_GRADUATION, scan.DOC_DEGREE]
    assert result.documents[0].school == "测试学院"
    assert result.documents[0].major == "测试专业" and result.documents[0].education_level == "本科"
    assert result.documents[1].degree == "理学学士"
    assert result.names == ["张三", "张三丰"]
    assert result.id_card is not None and result.id_card.birth == date(1990, 1, 15)


# ─── 文件与调用形态 ───


def test_pdf_page_count_is_checked_before_staging() -> None:
    """页数超上限、打不开的 PDF 在入暂存前就报错（一句录入人员看得懂的话）；图片算 1 页。"""
    assert scan.scan_page_count(fx.make_scan(pages=2), "pdf") == 2
    with pytest.raises(RecognitionError, match="页"):
        scan.scan_page_count(fx.make_scan(pages=scan.MAX_PAGES + 1), "pdf")
    with pytest.raises(RecognitionError, match="无法读取"):
        scan.scan_page_count(b"not a pdf at all", "pdf")
    assert scan.scan_page_count(fx.PNG, "png") == 1


def test_pages_only_keeps_the_requested_pages() -> None:
    """按页拆 PDF：只留指定页，拆出来的页和原来的一模一样；要全部页或页码越界时原样返回不重新保存。"""
    pdf = cf.two_page_pdf()
    second = scan.pages_only(pdf, [2])
    assert scan.scan_page_count(second, "pdf") == 1
    assert cf.render_page(second, 1) == cf.render_page(pdf, 2)
    assert cf.render_page(second, 1) != cf.render_page(pdf, 1)
    both = scan.pages_only(pdf, [2, 1, 1])
    assert scan.scan_page_count(both, "pdf") == 2
    assert cf.render_page(both, 1) == cf.render_page(pdf, 1) and cf.render_page(both, 2) == cf.render_page(pdf, 2)
    assert scan.pages_only(pdf, [1, 2]) == pdf
    assert scan.pages_only(pdf, []) == pdf
    assert scan.pages_only(pdf, [0, 9]) == pdf


@pytest.mark.asyncio
async def test_each_page_is_read_twice_and_the_whole_file_is_ocred_once() -> None:
    """调用形态：PDF 每页送两种分辨率的图各读一遍（送的就是渲染出来的图），原件整体送 OCR 一次；
    请求里关掉思考模式；按页汇总出识别结论。"""
    pdf = cf.two_page_pdf()
    page_images = [{image for image, _mime in variants} for variants in scan.render_pages(pdf, "pdf")]
    seen: list[tuple[Any, ...]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tools/ocr"):
            seen.append(("ocr", request.headers["content-type"]))
            return cf.ocr_response("", f"证书编号：{cf.DIPLOMA_NO}")
        body = json.loads(request.content)
        parts = body["messages"][0]["content"]
        raw = base64.b64decode(parts[0]["image_url"]["url"].split(",", 1)[1])
        page_no = next(i for i, images in enumerate(page_images, 1) if raw in images)
        seen.append(("vision", body["thinking"], page_no, len(parts)))
        return cf.chat_response([cf.id_card_doc()] if page_no == 1 else [cf.diploma_doc()])

    result = await scan.recognize_scan(
        cf.fake_ai_client(handler), data=pdf, ext="pdf", filename="扫描件.pdf",
    )

    visions = [entry for entry in seen if entry[0] == "vision"]
    assert sorted(entry[2] for entry in visions) == [1, 1, 2, 2]  # 每页两遍
    assert all(entry[1] == {"type": "disabled"} and entry[3] == 2 for entry in visions)
    ocr = [entry for entry in seen if entry[0] == "ocr"]
    assert len(ocr) == 1 and ocr[0][1].startswith("multipart/form-data")

    assert result.id_card is not None and result.id_card.number == ID
    assert [d.certificate_no for d in result.documents] == [cf.DIPLOMA_NO]


@pytest.mark.asyncio
async def test_a_page_that_cannot_be_read_fails_the_whole_file() -> None:
    """某一页读失败（重试一次仍失败）：整份识别失败并说明原因，不拿剩下的页去对人；每遍只重试一次。"""
    calls = {"vision": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tools/ocr"):
            return cf.ocr_response("")
        calls["vision"] += 1
        return httpx.Response(500, text="boom")

    with pytest.raises(RecognitionError, match="HTTP 500"):
        await scan.recognize_scan(cf.fake_ai_client(handler), data=fx.PNG, ext="png", filename="a.png")
    assert calls["vision"] == 4  # 一页读两遍，每遍失败后重试一次


@pytest.mark.asyncio
async def test_ocr_failure_does_not_block_recognition() -> None:
    """OCR 接口出错只是少了一路交叉核对，识别照常做完（证书编号靠视觉两遍一致）。"""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/tools/ocr"):
            return httpx.Response(500, text="down")
        return cf.chat_response([cf.diploma_doc()])

    result = await scan.recognize_scan(cf.fake_ai_client(handler), data=fx.PNG, ext="png", filename="a.png")
    assert result.id_card is None
    assert [d.certificate_no for d in result.documents] == [cf.DIPLOMA_NO]


@pytest.mark.asyncio
async def test_truncated_or_non_json_output_is_retried_then_rejected() -> None:
    """模型输出被截断、或不是合法 JSON：重试一次，仍不行就报错，不拿半截结果往下走；
    偶发被 ```json 围栏包一层、或不按约定直接给数组的输出照常解析；结构不对的报错。"""
    fenced = httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
        "content": "```json\n" + json.dumps({"documents": [cf.diploma_doc()]}) + "\n```",
    }}]})
    documents = await scan.read_page(cf.fake_ai_client(lambda request: fenced), fx.PNG, "image/png")
    assert [d["doc_type"] for d in documents] == [scan.DOC_GRADUATION]

    # 模型偶尔不听约定、直接给顶层数组：同样当证件列表收下（温度 0 时重试还是数组，不能靠重试）
    bare_array = httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps([cf.id_card_doc()]),
    }}]})
    documents = await scan.read_page(cf.fake_ai_client(lambda request: bare_array), fx.PNG, "image/png")
    assert [d["doc_type"] for d in documents] == [scan.DOC_ID_CARD]

    not_a_list = httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"pages": []}),
    }}]})
    with pytest.raises(RecognitionError, match="证件列表"):
        await scan.read_page(cf.fake_ai_client(lambda request: not_a_list), fx.PNG, "image/png")

    truncated = httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {
        "content": '{"documents": [',
    }}]})
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return truncated

    with pytest.raises(RecognitionError, match="截断"):
        await scan.read_page(cf.fake_ai_client(handler), fx.PNG, "image/png")
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_missing_ai_key_is_a_503_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    """视觉模型网关没配置：报 503 并提示手工填写，确认页照常可以手工选人、填要素。"""
    monkeypatch.setattr(scan, "HR_AI_API_KEY", "")
    with pytest.raises(AppException) as raised:
        async with scan.ai_client():
            pass
    assert raised.value.status_code == 503 and "手工" in raised.value.message
