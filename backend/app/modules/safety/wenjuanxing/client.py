"""问卷星开放接口客户端（M3 考试取分）。

统一入口 ``POST https://www.wjx.cn/openapi/default.aspx?action=<编号>``，请求头
``Authorization: Bearer <ApiKey>``，JSON 请求体；返回 ``{result, data | errormsg}``，
没有数字错误码（M0 实测口径）。读接口约 10 秒缓存，取分要即时结果时带 nocache=1。

- ``errormsg`` / ``result=false`` / 响应形状不对 → :class:`WenjuanxingError`，不重试；
- 连接类失败（含超时）重试后仍失败 → :class:`WenjuanxingUnavailableError`——三个接口都是
  读操作，重发安全；
- 「形状合法但内容可疑」的返回（如 total_count=1 而 answers 为空）原样透传，
  一致性校验由取分步骤做；
- 未配置 ApiKey 时不外呼，直接抛 :class:`WenjuanxingUnavailableError`（照飞书凭证缺失
  先例，调用方按「未配置」跳过）；
- ApiKey 只在内存里用：不进日志、异常信息和返回值。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx

WJX_ENDPOINT = "https://www.wjx.cn/openapi/default.aspx"
#: 答卷查询（增量、按 jid 单查共用）
ACTION_ANSWER_LIST = "1001002"
#: 问卷内容（标题、题目、满分；没有及格分字段）
ACTION_SURVEY_CONTENT = "1000001"
#: page_size 上限：超过不报错但被问卷星回落成 10，客户端自己先夹住
MAX_PAGE_SIZE = 50
#: 连接类异常（含 DNS 抖动、超时）的总尝试次数与退避
CONNECT_ATTEMPTS = 3
CONNECT_BACKOFF_SECONDS: tuple[float, ...] = (0.5, 1.5)

Sleep = Callable[[float], Awaitable[None]]


class WenjuanxingError(Exception):
    """问卷星业务失败（errormsg / result=false / 响应形状不对）；不含凭证。"""

    def __init__(self, action: str, message: str) -> None:
        self.action = action
        self.message = message
        super().__init__(f"问卷星接口调用失败（action={action}）：{message}")


class WenjuanxingUnavailableError(Exception):
    """问卷星不可用：未配置 ApiKey，或连接类失败重试耗尽。"""


def _as_int(raw: Any) -> int | None:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _as_float(raw: Any) -> float | None:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True, slots=True)
class WjxAnswer:
    """一份答卷的取分所需字段；answerer 没有姓名题时是字面量 guest。"""

    jid: int
    index: int
    submit_time: str
    answer_seconds: int | None
    source: str
    source_detail: str
    score: float | None
    total_score: float | None
    answerer: str | None

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> WjxAnswer:
        return cls(
            jid=int(raw["jid"]),
            index=_as_int(raw.get("index")) or 0,
            submit_time=str(raw.get("submit_time") or ""),
            answer_seconds=_as_int(raw.get("answer_seconds")),
            source=str(raw.get("source") or ""),
            source_detail=str(raw.get("source_detail") or ""),
            score=_as_float(raw.get("score")),
            total_score=_as_float(raw.get("total_score")),
            answerer=raw.get("answerer"),
        )


@dataclass(frozen=True, slots=True)
class AnswerPage:
    """一页答卷查询结果；answers 按 index 升序。"""

    total_count: int
    answers: list[WjxAnswer]


@dataclass(frozen=True, slots=True)
class SurveyInfo:
    """问卷内容里取分相关的部分：标题、满分、题量。"""

    vid: str
    title: str
    total_score: float | None
    question_count: int


class WenjuanxingClient:
    """问卷星开放接口客户端；httpx 客户端可注入（测试站在 HTTP 边界上）。"""

    def __init__(
        self,
        api_key: str,
        *,
        http: httpx.AsyncClient | None = None,
        sleeper: Sleep = asyncio.sleep,
    ) -> None:
        self._api_key = api_key.strip()
        self._http = http or httpx.AsyncClient(timeout=httpx.Timeout(10.0))
        self._sleeper = sleeper

    @property
    def available(self) -> bool:
        """ApiKey 已配置才算可用；不可用时调用方应跳过外呼。"""
        return bool(self._api_key)

    @property
    def closed(self) -> bool:
        return self._http.is_closed

    async def aclose(self) -> None:
        await self._http.aclose()

    async def list_answers(
        self,
        vid: str,
        *,
        min_index: int | None = None,
        page_size: int = MAX_PAGE_SIZE,
        nocache: bool = False,
    ) -> AnswerPage:
        """答卷查询（增量拉取主通道）；min_index 语义严格大于。"""
        body: dict[str, Any] = {
            "vid": str(vid),
            "page_size": min(max(int(page_size), 1), MAX_PAGE_SIZE),
        }
        if min_index is not None:
            body["min_index"] = int(min_index)
        if nocache:
            body["nocache"] = 1
        data = await self._call(ACTION_ANSWER_LIST, body)
        raw_answers = data.get("answers") or {}
        answers = sorted(
            (WjxAnswer.from_api(raw) for raw in raw_answers.values()),
            key=lambda answer: answer.index,
        )
        return AnswerPage(
            total_count=_as_int(data.get("total_count")) or 0, answers=answers
        )

    async def get_answer(self, vid: str, jid: int) -> WjxAnswer | None:
        """按答卷 id 查单份；查不到返回 None。"""
        data = await self._call(
            ACTION_ANSWER_LIST, {"vid": str(vid), "jid": int(jid), "nocache": 1}
        )
        raw_answers = data.get("answers") or {}
        if not raw_answers:
            return None
        return WjxAnswer.from_api(next(iter(raw_answers.values())))

    async def get_survey(self, vid: str) -> SurveyInfo:
        """读问卷内容：标题、题量、满分（及格分任何读接口都读不回来）。"""
        data = await self._call(ACTION_SURVEY_CONTENT, {"vid": str(vid)})
        questions = data.get("questions") or []
        return SurveyInfo(
            vid=str(data.get("vid") or vid),
            title=str(data.get("title") or ""),
            total_score=_as_float(data.get("total_score")),
            question_count=len(questions),
        )

    # ── 内部 ──

    async def _call(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        if not self._api_key:
            raise WenjuanxingUnavailableError("问卷星 ApiKey 未配置，跳过外呼")
        last: Exception | None = None
        for attempt in range(CONNECT_ATTEMPTS):
            if attempt:
                await self._sleeper(CONNECT_BACKOFF_SECONDS[attempt - 1])
            try:
                response = await self._http.post(
                    WJX_ENDPOINT,
                    params={"action": action},
                    json=body,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                )
            except httpx.TransportError as exc:  # 连接类失败：重试
                last = exc
                continue
            return self._parse(action, response)
        raise WenjuanxingUnavailableError(
            f"问卷星接口连不上（重试 {CONNECT_ATTEMPTS} 次）：{type(last).__name__}"
        )

    def _parse(self, action: str, response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as exc:
            raise WenjuanxingError(action, "响应不是 JSON") from exc
        if not isinstance(payload, dict):
            raise WenjuanxingError(action, "响应形状不对")
        if payload.get("result") is True:
            data = payload.get("data")
            if not isinstance(data, dict):
                raise WenjuanxingError(action, "响应缺少 data")
            return data
        raise WenjuanxingError(action, str(payload.get("errormsg") or "接口返回失败"))
