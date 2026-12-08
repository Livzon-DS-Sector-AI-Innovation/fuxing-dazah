"""内存版问卷星：站在 HTTP 边界上的有状态假件，配 httpx.MockTransport。

行为照问卷星开放接口的形状（M0 实测口径）：POST /openapi/default.aspx?action=<编号>，
Bearer 鉴权，返回 ``{result, data | errormsg}``，没有数字错误码。答卷按 vid 分桶、
以 jid 为键；total_count 是实时数；page_size 超过 50 不报错但回落 10；min_index
严格大于。可注入 errormsg、形状异常（total_count=1 而 answers 为空）与传输类异常。
"""

from __future__ import annotations

import json
from typing import Any

import httpx


class FakeWenjuanxing:
    """问卷星开放接口的有状态假件。"""

    def __init__(self) -> None:
        #: 每次到达边界的请求：{"action", "body", "authorization"}
        self.requests: list[dict[str, Any]] = []
        #: vid → 问卷内容（title / total_score / questions）
        self.surveys: dict[str, dict[str, Any]] = {}
        #: vid → {jid: 答卷}
        self.answers: dict[str, dict[int, dict[str, Any]]] = {}
        #: 接下来几次返回 errormsg（按顺序消费）
        self.error_queue: list[str] = []
        #: 接下来几次返回「total_count=1 而 answers 为空」的形状异常
        self.malformed_queue: int = 0
        #: 接下来抛的传输类异常（ConnectError＝没发出去；ReadTimeout＝结果不明）
        self.transport_errors: list[type[httpx.TransportError]] = []
        self._jid_seq = 122_785_195_000

    # ── 造数 ──

    def add_survey(
        self, vid: str, *, title: str, total_score: float, question_count: int
    ) -> None:
        """建一张卷：题量决定 questions 列表长度。"""
        self.surveys[str(vid)] = {
            "vid": str(vid),
            "title": title,
            "total_score": total_score,
            "questions": [
                {"q_index": i + 1, "q_type": 1, "q_title": f"第{i + 1}题"}
                for i in range(question_count)
            ],
        }

    def add_answer(
        self,
        vid: str,
        *,
        jid: int | None = None,
        source: str = "自定义链接",
        source_detail: str = "",
        score: float = 100.0,
        total_score: float = 100.0,
        submit_time: str = "2026-12-08 10:00:00",
        answer_seconds: int = 60,
    ) -> int:
        """添一份有效答卷，返回 jid；index 按桶内已有答卷数递增。"""
        self._jid_seq += 1
        answer_jid = jid if jid is not None else self._jid_seq
        bucket = self.answers.setdefault(str(vid), {})
        bucket[answer_jid] = {
            "index": len(bucket) + 1,
            "jid": answer_jid,
            "submit_time": submit_time,
            "answer_seconds": answer_seconds,
            "source": source,
            "source_detail": source_detail,
            "score": score,
            "total_score": total_score,
            "answerer": "guest",
        }
        return answer_jid

    # ── HTTP 边界 ──

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        action = request.url.params["action"]
        body = json.loads(request.content) if request.content else {}
        self.requests.append(
            {
                "action": action,
                "body": body,
                "authorization": request.headers.get("authorization"),
            }
        )
        if self.transport_errors:
            raise self.transport_errors.pop(0)("问卷星边界模拟的传输类异常")
        if self.error_queue:
            return self._fail(self.error_queue.pop(0))
        if action == "1001002":
            return self._answer_list(body)
        if action == "1000001":
            return self._survey(body)
        return self._fail("无此接口或无权限")

    # ── 接口 ──

    def _answer_list(self, body: dict[str, Any]) -> httpx.Response:
        vid = body.get("vid")
        if not vid:
            return self._fail("参数有误")
        page_size = int(body.get("page_size") or 10)
        if page_size > 50:
            page_size = 10  # 实测：超限不报错，回落成 10
        bucket = self.answers.get(str(vid), {})
        jid = body.get("jid")
        if jid is not None:
            selected = [bucket[int(jid)]] if int(jid) in bucket else []
        else:
            min_index = int(body.get("min_index") or 0)
            selected = sorted(
                (a for a in bucket.values() if a["index"] > min_index),
                key=lambda a: a["index"],
            )[:page_size]
        data: dict[str, Any] = {
            "vid": str(vid),
            "page_index": 1,
            "page_size": page_size,
            # total_count 实测口径（阶段 A/B）：min_index 过滤后集合的大小，不是全卷数
            "total_count": len(selected) if jid is None else len(selected),
            "join_times": len(bucket),  # 滞后计数，假件里与总数相同即可
            "valid": True,
            "answers": {str(a["jid"]): a for a in selected},
        }
        if self.malformed_queue:
            self.malformed_queue -= 1
            data["total_count"] = 1
            data["answers"] = {}
        return self._ok(data)

    def _survey(self, body: dict[str, Any]) -> httpx.Response:
        survey = self.surveys.get(str(body.get("vid")))
        if survey is None:
            return self._fail("问卷不存在")
        return self._ok(dict(survey))

    # ── 信封 ──

    def _ok(self, data: dict[str, Any]) -> httpx.Response:
        return httpx.Response(200, json={"result": True, "data": data})

    def _fail(self, message: str) -> httpx.Response:
        return httpx.Response(200, json={"result": False, "errormsg": message})
