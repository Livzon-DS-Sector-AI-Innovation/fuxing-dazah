"""仓库网关处理文本消息失败：用户拿兜底卡片，日志和审计里留下失败原因。

线上的堆栈只写在容器日志里，日志采集只上报 msg：失败原因必须出现在 msg 里，
否则只能看到一句「仓库网关文本处理失败」，查不出是对话模型的密钥被拒还是别的
问题（2026-12-18 线上机器人对所有消息都回兜底卡片，就是这样查不到原因）。

测试不碰飞书和数据库：发卡片、会话定位、审计、模型都换成替身。
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.warehouse.agent import gateway
from app.modules.warehouse.agent import repository as agent_repository
from app.modules.warehouse.agent.llm_client import WarehouseLLMError

LOGGER_NAME = "app.modules.warehouse.agent.gateway"


class _Collect(logging.Handler):
    """直接挂在网关 logger 上收集日志（业务 logger 不向 root 传播，caplog 抓不到）。"""

    def __init__(self, sink: list[logging.LogRecord]) -> None:
        super().__init__(level=logging.ERROR)
        self._sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        self._sink.append(record)


class TestFailureLeavesItsReason:
    """模型这一环出问题时：卡片不泄露内部细节，原因进日志（msg）和审计。"""

    @pytest.fixture
    def wired(
        self, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
    ) -> dict[str, Any]:
        """网关这一轮要用的替身：会话定位、发卡片、审计、模型；并收集网关的 ERROR 日志。"""
        state: dict[str, Any] = {"sent": [], "audits": [], "errors": [], "error": None}

        async def _locate(db: Any, *, chat_id: str, user_open_id: str) -> Any:
            return SimpleNamespace(
                id=uuid.uuid4(), chat_id=chat_id, user_open_id=user_open_id, history={}
            )

        @asynccontextmanager
        async def _db() -> AsyncIterator[None]:
            yield None

        async def _send(
            *, chat_id: str, chat_type: str, open_id: str, card: dict[str, Any]
        ) -> None:
            state["sent"].append(card)

        async def _audit(**kwargs: Any) -> None:
            state["audits"].append(kwargs)

        class _BrokenRunner:
            """模型调用直接失败的 Runner 替身。"""

            async def run(
                self, session: Any, text: str, scene_hint: str | None = None
            ) -> Any:
                raise state["error"]

        logger = logging.getLogger(LOGGER_NAME)
        collector = _Collect(state["errors"])
        logger.addHandler(collector)
        request.addfinalizer(lambda: logger.removeHandler(collector))
        monkeypatch.setattr(agent_repository, "get_or_create_session", _locate)
        monkeypatch.setattr(gateway, "_db_session", _db)
        monkeypatch.setattr(gateway, "_send_card_to", _send)
        monkeypatch.setattr(gateway, "_record_gateway_audit", _audit)
        monkeypatch.setattr(gateway, "get_runner", _BrokenRunner)
        return state

    async def _handle(self, text: str) -> None:
        await gateway._handle_text_message(
            chat_id="oc_chat", chat_type="p2p", open_id="ou_asker",
            text=text, started=time.monotonic(),
        )

    async def test_rejected_model_key_is_visible_in_the_log(
        self, wired: dict[str, Any]
    ) -> None:
        """对话模型的密钥被网关拒绝：用户仍收兜底卡片，日志里能看到 401 和网关的原话。"""
        wired["error"] = WarehouseLLMError(
            "LLM 网关拒绝了请求（4xx，不重试）",
            status_code=401,
            response_snippet=(
                '{"error":{"message":"Authentication Fails, Your api key is invalid"}}'
            ),
        )
        await self._handle("把上月的易制毒平衡表发我")

        (failure,) = wired["errors"]
        logged = failure.getMessage()
        assert "把上月的易制毒平衡表发我" in logged
        assert "error=WarehouseLLMError" in logged
        assert "status=401" in logged
        assert "Authentication Fails" in logged
        # 用户看到的还是兜底卡片，不夹带密钥被拒的原始响应
        assert len(wired["sent"]) == 1
        assert "Authentication Fails" not in str(wired["sent"][0])
        assert "处理失败" in str(wired["sent"][0])
        # 审计同样记下是哪类异常
        assert wired["audits"][0]["result_status"] == "error"
        assert wired["audits"][0]["error_code"] == "WarehouseLLMError"

    async def test_missing_model_setting_names_the_setting(
        self, wired: dict[str, Any]
    ) -> None:
        """对话模型没配密钥：日志直接点名缺的是哪个配置项，管理员照着填就行。"""
        wired["error"] = WarehouseLLMError("缺少配置项: WAREHOUSE_AGENT_API_KEY")
        await self._handle("你好")

        (failure,) = wired["errors"]
        assert (
            "error=WarehouseLLMError: 缺少配置项: WAREHOUSE_AGENT_API_KEY"
            in failure.getMessage()
        )
        assert len(wired["sent"]) == 1
