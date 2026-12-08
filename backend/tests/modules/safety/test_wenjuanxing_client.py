"""问卷星客户端：站在 HTTP 边界的假件上测请求形状、解析与失败处理。

只测外部行为：统一入口与 Bearer 鉴权、答卷查询参数口径（vid 必填、page_size
上限 50、min_index 严格大于、nocache 可传）、按 jid 查、问卷内容读取、
errormsg 抛业务异常且不重试、传输类异常重试耗尽抛不可用、缺 ApiKey 不外呼。
「total_count 与 answers 对不上」这类内容可疑但形状合法的返回原样透传——
一致性校验是取分步骤（04 卡）的事，不是客户端的事。
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.modules.safety.wenjuanxing.client import (
    MAX_PAGE_SIZE,
    WJX_ENDPOINT,
    WenjuanxingClient,
    WenjuanxingError,
    WenjuanxingUnavailableError,
)
from tests.modules.safety.fake_wenjuanxing import FakeWenjuanxing

VID = "402606389"


async def _no_sleep(_seconds: float) -> None:
    return None


def make_client(
    fake: FakeWenjuanxing, *, api_key: str = "test-key"
) -> WenjuanxingClient:
    return WenjuanxingClient(
        api_key,
        http=httpx.AsyncClient(transport=fake.transport()),
        sleeper=_no_sleep,
    )


def last_request(fake: FakeWenjuanxing) -> dict[str, Any]:
    assert fake.requests, "请求没有到达问卷星边界"
    return fake.requests[-1]


async def test_list_answers_sends_openapi_request_and_parses() -> None:
    fake = FakeWenjuanxing()
    jid = fake.add_answer(VID, source_detail="TOK-A", score=85.0)
    fake.add_answer(VID, source_detail="", source="直接访问", score=60.0)

    client = make_client(fake)
    page = await client.list_answers(VID, min_index=0, nocache=True)

    request = last_request(fake)
    assert request["action"] == "1001002"
    assert request["authorization"] == "Bearer test-key"
    assert request["body"] == {
        "vid": VID,
        "page_size": MAX_PAGE_SIZE,
        "min_index": 0,
        "nocache": 1,
    }
    assert page.total_count == 2
    assert [answer.index for answer in page.answers] == [1, 2]
    first = page.answers[0]
    assert first.jid == jid
    assert first.source_detail == "TOK-A"
    assert first.source == "自定义链接"
    assert first.score == 85.0
    assert first.total_score == 100.0
    assert first.submit_time == "2026-12-08 10:00:00"
    assert first.answer_seconds == 60
    assert first.answerer == "guest"
    assert WJX_ENDPOINT.endswith("openapi/default.aspx")


async def test_min_index_is_strictly_greater() -> None:
    """增量语义：min_index=1 只回 index>1 的答卷（M0 实测口径，经边界全程验证）。"""
    fake = FakeWenjuanxing()
    fake.add_answer(VID, source_detail="TOK-A")
    fake.add_answer(VID, source_detail="TOK-B")
    fake.add_answer(VID, source_detail="TOK-C")

    page = await make_client(fake).list_answers(VID, min_index=1)

    assert [a.source_detail for a in page.answers] == ["TOK-B", "TOK-C"]
    # total_count 实测是过滤后集合的大小（阶段 B 真机口径），不是全卷数
    assert page.total_count == 2


async def test_list_answers_without_min_index_returns_all() -> None:
    fake = FakeWenjuanxing()
    fake.add_answer(VID, source_detail="TOK-A")
    fake.add_answer(VID, source_detail="TOK-B")
    fake.add_answer(VID, source_detail="TOK-C")

    page = await make_client(fake).list_answers(VID)

    assert page.total_count == 3
    assert [a.source_detail for a in page.answers] == ["TOK-A", "TOK-B", "TOK-C"]
    assert last_request(fake)["body"] == {"vid": VID, "page_size": MAX_PAGE_SIZE}


async def test_page_size_is_clamped_to_limit() -> None:
    fake = FakeWenjuanxing()
    fake.add_answer(VID)

    await make_client(fake).list_answers(VID, page_size=200)

    assert MAX_PAGE_SIZE == 50  # 问卷星上限：超过不报错但被回落，客户端自己先夹住
    assert last_request(fake)["body"]["page_size"] == 50


async def test_get_answer_by_jid_and_missing_returns_none() -> None:
    fake = FakeWenjuanxing()
    jid = fake.add_answer(VID, source_detail="TOK-B", score=40.0)
    fake.add_answer(VID, source_detail="TOK-A")

    client = make_client(fake)
    answer = await client.get_answer(VID, jid)
    assert answer is not None
    assert answer.source_detail == "TOK-B"
    assert answer.score == 40.0

    assert last_request(fake)["body"] == {"vid": VID, "jid": jid, "nocache": 1}
    assert await client.get_answer(VID, jid=1) is None


async def test_get_survey_reads_content() -> None:
    fake = FakeWenjuanxing()
    fake.add_survey(VID, title="M3_测试卷_可删", total_score=100.0, question_count=3)

    survey = await make_client(fake).get_survey(VID)

    assert last_request(fake)["action"] == "1000001"
    assert survey.title == "M3_测试卷_可删"
    assert survey.total_score == 100.0
    assert survey.question_count == 3


async def test_errormsg_raises_business_error_without_retry() -> None:
    fake = FakeWenjuanxing()
    fake.error_queue = ["参数有误"]

    client = make_client(fake)
    with pytest.raises(WenjuanxingError, match="参数有误"):
        await client.list_answers(VID)

    assert len(fake.requests) == 1  # 业务错误不重试


async def test_transport_errors_retry_then_raise_unavailable() -> None:
    fake = FakeWenjuanxing()
    fake.add_answer(VID)
    fake.transport_errors = [httpx.ConnectError, httpx.ReadTimeout, httpx.ConnectError]

    with pytest.raises(WenjuanxingUnavailableError):
        await make_client(fake).list_answers(VID)

    assert len(fake.requests) == 3  # 三次尝试都到了边界


async def test_transport_error_recovers_on_second_attempt() -> None:
    fake = FakeWenjuanxing()
    fake.add_answer(VID, source_detail="TOK-A")
    fake.transport_errors = [httpx.ConnectError]

    page = await make_client(fake).list_answers(VID, nocache=True)

    assert page.total_count == 1
    assert len(fake.requests) == 2


async def test_malformed_but_well_shaped_reply_passes_through() -> None:
    fake = FakeWenjuanxing()
    fake.add_answer(VID)
    fake.malformed_queue = 1

    page = await make_client(fake).list_answers(VID, nocache=True)

    assert page.total_count == 1
    assert page.answers == []  # 形状合法、内容可疑：原样透传给上层校验


async def test_missing_api_key_never_reaches_the_boundary() -> None:
    fake = FakeWenjuanxing()
    fake.add_answer(VID)

    client = make_client(fake, api_key="   ")
    assert client.available is False

    with pytest.raises(WenjuanxingUnavailableError):
        await client.list_answers(VID)
    with pytest.raises(WenjuanxingUnavailableError):
        await client.get_answer(VID, jid=1)
    with pytest.raises(WenjuanxingUnavailableError):
        await client.get_survey(VID)
    assert fake.requests == []
