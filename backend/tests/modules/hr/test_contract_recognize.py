"""合同扫描件识别：身份证与日期的确定性复判、PDF 可读性、视觉模型与 OCR 定位接口的异常形态、
「模板版式 → 锚点定位 → 整页」三级读取与结果取舍。

AI 接口用 httpx.MockTransport 模拟（不触达真实 DeepSeek）；PDF 用 PyMuPDF 现做。
"""

import base64
import json
from collections.abc import Callable, Coroutine
from datetime import date
from typing import Any

import httpx
import pytest

from app.core.exceptions import AppException
from app.modules.hr.labor_contract import contract_recognize as cr
from tests.modules.hr import labor_contract_fixtures as fx

VALID_ID = fx.fake_id_card(7)
# rich 模式的文字块标记（分隔符是全角竖线），坐标是相对页面的 0~1000
_RICH_PAGE = (
    "<｜ref｜>text<｜/ref｜><｜box｜>[[131,645,441,679]]<｜/box｜> 职工姓名（乙方）：张三\n"
    "<｜ref｜>text<｜/ref｜><｜box｜>[[131,714,284,740]]<｜/box｜> 身份证号码：\n"
    "<｜ref｜>title<｜/ref｜><｜box｜>[[92,146,281,162]]<｜/box｜> 第一条 劳动合同期限\n"
    "<｜ref｜>text<｜/ref｜><｜box｜>[[92,162,514,183]]<｜/box｜> 1.1 双方同意本合同期限为\n"
    "<｜ref｜>title<｜/ref｜><｜box｜>[[92,354,422,370]]<｜/box｜> 第二条 工作内容\n"
)


def _never(request: httpx.Request) -> httpx.Response:
    """识别的模型调用点全部打桩时用的 handler：真发请求就报错，说明打桩没生效。"""
    raise httpx.ConnectError("AI 调用点已全部替换，client 不应被触达")


def _ai(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    """把 AI 接口换成假的：handler 收到请求、返回预设响应。"""
    return httpx.AsyncClient(
        base_url="https://ai.test/v1", transport=httpx.MockTransport(handler),
    )


def _person(
    *, name: str = "张三", id_digits: str | None = VALID_ID, complete: bool = True,
    unsure_cells: list[int] | None = None,
) -> dict[str, Any]:
    """视觉模型读封面区域的正常返回；用例按场景改字段。"""
    return {
        "name": name, "id_digits": id_digits, "unsure_cells": unsure_cells or [],
        "visible_complete": complete,
    }


def _term(
    *, option: int | None = 1, start: str | None = "2026-07-01", end: str | None = "2029-07-01",
    open_start: str | None = None, complete: bool = True, years: str = "叁",
    unsure: str = "",
) -> dict[str, Any]:
    """视觉模型读合同期限区域的正常返回（默认是 3 年期固定期限）。"""
    return {
        "option": option, "years_text": years, "start": start, "end": end,
        "open_start": open_start, "unsure": unsure, "visible_complete": complete,
    }


def _chat(content: str) -> dict[str, Any]:
    return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}


# ─── 身份证 ───


def test_id_card_is_normalized_before_matching() -> None:
    """识别出的身份证号带空格、小写 x、把 0 写成 O、把 1 写成 I 的都能对上；位数不对的不拿去匹配。"""
    assert cr.normalize_id_card(f" {VALID_ID[:6]} {VALID_ID[6:14]}-{VALID_ID[14:]} ") == VALID_ID
    assert cr.normalize_id_card("11010119900307123x") == "11010119900307123X"
    assert cr.normalize_id_card("11O1O1199OO3O71234") == "110101199003071234"
    assert cr.normalize_id_card("I1OIOI199003071234") == "110101199003071234"
    assert cr.normalize_id_card("110101900307123") is None  # 15 位旧证
    assert cr.normalize_id_card("身份证号") is None
    assert cr.normalize_id_card(None) is None


def test_id_card_checksum_catches_misread_digits() -> None:
    """校验位按 GB 11643 复判：正确号码通过，OCR 错读一位数字就对不上，末位 X 的也认。"""
    assert cr.id_card_checksum_ok(VALID_ID) is True
    wrong_digit = VALID_ID[:6] + ("0" if VALID_ID[6] != "0" else "1") + VALID_ID[7:]
    assert cr.id_card_checksum_ok(wrong_digit) is False
    x_ending = next(
        number for seed in range(1000)
        if (number := fx.fake_id_card(seed)).endswith("X")
    )
    assert cr.id_card_checksum_ok(x_ending) is True


# ─── 日期与年数 ───


def test_dates_are_read_from_common_writings() -> None:
    """模型给的日期几种常见写法都认；不存在的日期、年份离谱的、乱码都当作没识别出来，不猜。"""
    assert cr.parse_date("2026-07-01") == date(2026, 7, 1)
    assert cr.parse_date("2026年7月1日") == date(2026, 7, 1)
    assert cr.parse_date("2026/7/1") == date(2026, 7, 1)
    assert cr.parse_date("自 2026.07.01 起") == date(2026, 7, 1)
    assert cr.parse_date("2026-02-30") is None
    assert cr.parse_date("1026-02-30") is None
    assert cr.parse_date("无固定期限") is None
    assert cr.parse_date(True) is None and cr.parse_date(None) is None


def test_years_are_read_from_handwriting() -> None:
    """横线上的年数：阿拉伯数字、大写汉字、带「拾」位的都换算成整数；看不出的不给数（不猜）。"""
    assert cr.parse_years("叁") == 3
    assert cr.parse_years("3") == 3
    assert cr.parse_years("叁年") == 3
    assert cr.parse_years("陆") == 6
    assert cr.parse_years("十二") == 12
    assert cr.parse_years("贰拾") == 20
    assert cr.parse_years("拾") == 10
    for unreadable in ("", None, "约", "叁叁叁"):
        assert cr.parse_years(unreadable) is None


# ─── 读 PDF ───


def test_pdf_must_be_readable_and_unlocked() -> None:
    """损坏的 PDF、设了打开密码的 PDF：给出一句录入人员看得懂的提示，不抛底层异常。"""
    with pytest.raises(cr.RecognitionError, match="无法读取"):
        cr.open_pdf(b"\x00\x01 not a pdf at all")
    with pytest.raises(cr.RecognitionError, match="打开密码"):
        cr.open_pdf(fx.encrypted_scan())


def test_page_image_and_region_crop_are_jpeg() -> None:
    """预览按页出整页图；识别用的小图按比例裁出指定区域，都是 JPEG。"""
    scan = fx.make_scan(pages=2)
    page = cr.page_image(scan, 2)
    assert page.startswith(b"\xff\xd8")  # JPEG 文件头
    with pytest.raises(ValueError, match="页码"):
        cr.page_image(scan, 3)

    doc = cr.open_pdf(scan)
    try:
        full = cr.render_region(doc[0], cr.FULL_PAGE, dpi=100)
        strip = cr.render_region(doc[0], (0.0, 0.5, 1.0, 0.6), dpi=100)
    finally:
        doc.close()
    assert len(strip) < len(full) // 3


# ─── 视觉模型接口 ───


@pytest.mark.asyncio
async def test_read_image_sends_the_crop_without_thinking() -> None:
    """小图按 base64 送视觉模型、关掉思考模式、要 JSON；模型把 JSON 包在代码围栏里时照常解析。"""
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        content = "```json\n" + json.dumps(_person(), ensure_ascii=False) + "\n```"
        return httpx.Response(200, json=_chat(content))

    payload = await cr.read_image(_ai(handler), b"\xff\xd8fake", cr.PERSON_PROMPT)
    body = seen[0]
    image = body["messages"][0]["content"][0]["image_url"]["url"]
    assert image.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(image.split(",", 1)[1]) == b"\xff\xd8fake"
    assert body["thinking"] == {"type": "disabled"}
    assert body["messages"][0]["content"][1]["text"] == cr.PERSON_PROMPT
    assert payload["id_digits"] == VALID_ID


@pytest.mark.asyncio
async def test_read_image_failures_become_person_readable_errors() -> None:
    """接口限流、输出被截断、返回的不是 JSON：都报错（宁可让这份转手工，也不存半截字段）。"""
    cases = [
        (httpx.Response(429, text="slow down"), "HTTP 429"),
        (httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]}),
         "截断"),
        (httpx.Response(200, json=_chat("好的")), "不是合法 JSON"),
        (httpx.Response(200, json=_chat("[1, 2]")), "不是 JSON 对象"),
    ]
    for response, expected in cases:
        with pytest.raises(cr.RecognitionError, match=expected):
            await cr.read_image(_ai(lambda request: response), b"x", cr.PERSON_PROMPT)

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    with pytest.raises(cr.RecognitionError, match="识别请求失败"):
        await cr.read_image(_ai(offline), b"x", cr.PERSON_PROMPT)


# ─── 版面定位 ───


@pytest.mark.asyncio
async def test_locate_anchors_reads_boxes_from_rich_ocr() -> None:
    """从 rich 模式的文字块坐标里认出印刷体锚点在页面上的位置（0~1 比例）；定位失败返回空。"""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"pages": [{"text": _RICH_PAGE, "finish_reason": "stop"}]})

    anchors = await cr.locate_anchors(_ai(handler), b"\xff\xd8page")
    assert seen[0].url.path.endswith("/tools/ocr")
    assert b'name="purpose"' in seen[0].content
    assert anchors["name"] == (0.131, 0.645, 0.441, 0.679)
    assert anchors["id_card"] == (0.131, 0.714, 0.284, 0.74)
    assert anchors["term_title"] == (0.092, 0.146, 0.281, 0.162)
    assert anchors["next_title"] == (0.092, 0.354, 0.422, 0.37)

    assert await cr.locate_anchors(_ai(lambda request: httpx.Response(500, text="boom")), b"x") == {}
    assert await cr.locate_anchors(
        _ai(lambda request: httpx.Response(200, json={"pages": [{"text": "没有锚点的一页"}]})), b"x",
    ) == {}


def test_boxes_follow_the_printed_anchors() -> None:
    """手写区域跟着锚点走：封面框住姓名到身份证两栏（锚点没框住方格时右边留足），
    期限条款框在「第一条」到「第二条」之间；找不到第二条按常见高度兜底。"""
    anchors = {
        "name": (0.131, 0.645, 0.441, 0.679), "id_card": (0.131, 0.714, 0.284, 0.74),
        "term_title": (0.092, 0.226, 0.281, 0.242), "next_title": (0.092, 0.427, 0.422, 0.443),
    }
    person = cr.person_box(anchors)
    term = cr.term_box(anchors)
    assert person is not None and term is not None
    assert person == pytest.approx((0.051, 0.595, 0.911, 0.79))
    assert term == pytest.approx((0.02, 0.211, 0.99, 0.415))
    term_fallback = cr.term_box({"term_title": anchors["term_title"]})
    assert term_fallback is not None and term_fallback[3] == pytest.approx(0.426)
    assert cr.person_box({"id_card": anchors["id_card"]}) is not None
    assert cr.person_box({}) is None and cr.term_box({}) is None


# ─── 一份文件的识别：三级读取 ───


def _fake_reader(
    person_reads: list[dict[str, Any]], term_reads: list[dict[str, Any]],
) -> tuple[
    Callable[[httpx.AsyncClient, bytes, str], Coroutine[Any, Any, dict[str, Any]]],
    list[str],
]:
    """按调用顺序给出封面 / 期限区域的模型返回，并记下每一步的调用。"""
    calls: list[str] = []
    state = {"person": 0, "term": 0}

    async def read_image(client: httpx.AsyncClient, image: bytes, prompt: str) -> dict[str, Any]:
        part = "person" if prompt is cr.PERSON_PROMPT else "term"
        reads = person_reads if part == "person" else term_reads
        calls.append(part)
        index = min(state[part], len(reads) - 1)
        state[part] += 1
        return reads[index]

    return read_image, calls


def _anchor_finder(
    anchors: dict[str, Any] | None,
) -> Callable[[httpx.AsyncClient, bytes], Coroutine[Any, Any, dict[str, Any]]]:
    async def locate(client: httpx.AsyncClient, image: bytes) -> dict[str, Any]:
        return anchors or {}

    return locate


@pytest.mark.asyncio
async def test_template_scan_is_read_from_the_fixed_regions(monkeypatch: pytest.MonkeyPatch) -> None:
    """版式正常的扫描件：封面、期限各读一次小图就通过校验，不做版面定位；区域原样带回核对页放大显示。"""
    read_image, calls = _fake_reader([_person()], [_term()])
    monkeypatch.setattr(cr, "read_image", read_image)
    monkeypatch.setattr(cr, "locate_anchors", _anchor_finder({"name": (0.1, 0.1, 0.2, 0.2)}))

    async with _ai(_never) as stub:
        rec = await cr.recognize_file(stub, filename="张三劳动合同.pdf", data=fx.make_scan(pages=2))
    # 封面与期限两块是并行读的：两块的先后不固定，按各读几次比
    assert sorted(calls) == ["person", "term"]
    assert rec.sources == {"person": "region", "term": "region"}
    assert rec.regions == {
        "person": {"page": 1, "rect": list(cr.PERSON_REGION)},
        "term": {"page": 2, "rect": list(cr.TERM_REGION)},
    }
    assert (rec.name, rec.id_card, rec.id_card_valid) == ("张三", VALID_ID, True)
    assert (rec.term_kind, rec.start_date, rec.end_date, rec.years_text) == (
        "fixed", date(2026, 7, 1), date(2029, 7, 1), "叁",
    )


@pytest.mark.asyncio
async def test_shifted_scan_is_relocated_and_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """扫描件整体偏移、按版式裁出来的小图不完整：按锚点重新裁再读，读的区域跟着锚点走。"""
    read_image, calls = _fake_reader(
        [_person(complete=False), _person()], [_term(complete=False), _term()],
    )
    anchors = {
        "name": (0.19, 0.72, 0.5, 0.754), "id_card": (0.19, 0.789, 0.343, 0.815),
        "term_title": (0.152, 0.311, 0.441, 0.327), "next_title": (0.152, 0.512, 0.482, 0.528),
    }
    monkeypatch.setattr(cr, "read_image", read_image)
    monkeypatch.setattr(cr, "locate_anchors", _anchor_finder(anchors))

    async with _ai(_never) as stub:
        rec = await cr.recognize_file(stub, filename="a.pdf", data=fx.make_scan(pages=2))
    assert sorted(calls) == ["person", "person", "term", "term"]
    assert rec.sources == {"person": "located", "term": "located"}
    person_rect = cr.person_box(anchors)
    term_rect = cr.term_box(anchors)
    assert person_rect is not None and term_rect is not None
    assert rec.regions["person"]["rect"] == list(person_rect)
    assert rec.regions["term"]["rect"] == list(term_rect)
    assert rec.id_card_valid is True


@pytest.mark.asyncio
async def test_page_read_is_the_last_resort(monkeypatch: pytest.MonkeyPatch) -> None:
    """锚点也找不到（别的版式）：退到整页读；读出来同样要用，并标明不是按版式读的。"""
    read_image, calls = _fake_reader(
        [_person(complete=False), _person()], [_term(complete=False), _term()],
    )
    monkeypatch.setattr(cr, "read_image", read_image)
    monkeypatch.setattr(cr, "locate_anchors", _anchor_finder(None))

    async with _ai(_never) as stub:
        rec = await cr.recognize_file(stub, filename="a.pdf", data=fx.make_scan(pages=2))
    assert sorted(calls) == ["person", "person", "term", "term"]
    assert rec.sources == {"person": "page", "term": "page"}
    assert rec.regions["person"] == {"page": 1, "rect": [0.0, 0.0, 1.0, 1.0]}
    assert rec.id_card == VALID_ID


@pytest.mark.asyncio
async def test_unreadable_handwriting_keeps_the_most_trustworthy_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    """三次都读不出能通过校验的结果：留下图完整的那一次（不是被裁掉的那次），号码照给、标记校验位不对。"""
    read_image, _calls = _fake_reader(
        [_person(complete=False), _person(id_digits="110101199003071234"), _person(complete=False)],
        [_term()],
    )
    monkeypatch.setattr(cr, "read_image", read_image)
    monkeypatch.setattr(cr, "locate_anchors", _anchor_finder({"id_card": (0.2, 0.7, 0.3, 0.74)}))

    async with _ai(_never) as stub:
        rec = await cr.recognize_file(stub, filename="a.pdf", data=fx.make_scan(pages=2))
    assert rec.id_card == "110101199003071234" and rec.id_card_valid is False
    assert rec.sources == {"person": "located", "term": "region"}


@pytest.mark.asyncio
async def test_term_kinds_and_model_caveats(monkeypatch: pytest.MonkeyPatch) -> None:
    """无固定期限取「无固定期限」一行的起始日、没有到期日；任务期限照读起止；模型说拿不准的地方带回来给人看。"""
    read_image, _calls = _fake_reader(
        [_person(name="张?三", unsure_cells=[3, 14])],
        [_term(option=2, start=None, end=None, open_start="2024年3月1日", years="",
               unsure="无固定期限横线旁有笔迹")],
    )
    monkeypatch.setattr(cr, "read_image", read_image)
    monkeypatch.setattr(cr, "locate_anchors", _anchor_finder(None))
    async with _ai(_never) as stub:
        rec = await cr.recognize_file(stub, filename="a.pdf", data=fx.make_scan(pages=2))
    assert (rec.term_kind, rec.start_date, rec.end_date) == ("open", date(2024, 3, 1), None)
    assert rec.name == "张?三"
    assert rec.notes == ["无固定期限横线旁有笔迹", "身份证号第 3、14 格字迹拿不准"]

    read_image, _calls = _fake_reader([_person()], [_term(option=3, years="")])
    monkeypatch.setattr(cr, "read_image", read_image)
    async with _ai(_never) as stub:
        rec = await cr.recognize_file(stub, filename="a.pdf", data=fx.make_scan(pages=2))
    assert (rec.term_kind, rec.start_date, rec.end_date) == ("task", date(2026, 7, 1), date(2029, 7, 1))

    read_image, _calls = _fake_reader([_person()], [_term(option=None, start=None, end=None, years="")])
    monkeypatch.setattr(cr, "read_image", read_image)
    async with _ai(_never) as stub:
        rec = await cr.recognize_file(stub, filename="a.pdf", data=fx.make_scan(pages=2))
    assert (rec.term_kind, rec.start_date, rec.end_date) == (None, None, None)


# ─── AI 配置 ───


@pytest.mark.asyncio
async def test_ai_client_requires_key_and_carries_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """没配 AI 密钥时明确报 503 并提示转手工填写；配了密钥，请求带上鉴权头。"""
    monkeypatch.setattr(cr, "HR_AI_API_KEY", "")
    with pytest.raises(AppException) as exc:
        async with cr.ai_client():
            pass
    assert exc.value.status_code == 503 and "手工填写" in exc.value.message

    monkeypatch.setattr(cr, "HR_AI_API_KEY", "unit-test-key")
    async with cr.ai_client() as client:
        assert client.headers["Authorization"] == "Bearer unit-test-key"
