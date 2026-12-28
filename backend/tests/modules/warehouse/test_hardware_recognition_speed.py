"""五金送货单识别提速：两个视觉模型调用关闭思考模式。

背景（2026-12-28 真机）：飞书里发一张送货单照片，机器人回「正在识别」后要等
很久。原因是每张照片串行调两次视觉大模型（先判方向、再识别），且两次都开着
模型的思考模式——reasoning token 实测 3k~8k+。QA 模块用同一模型读图关掉思考
后实测 2~4 秒。本组验证五金识别的两个调用都带 thinking=disabled，且只影响
五金库：共享客户端、原辅料方向预判的请求体不变；网关不认该参数时自动回退，
识别不会因此失败。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from PIL import Image

import app.modules.warehouse.agent.llm_client as llm_client
from app.modules.warehouse.ai_audit import audited_client
from app.modules.warehouse.ai_config.scenario_store import scenario_store
from app.modules.warehouse.ai_config.store import store as ai_profile_store
from app.modules.warehouse.hardware import recognizer as hw_recognizer

PROFILE: dict[str, Any] = {
    "base_url": "https://gw.test/v1",
    "api_key": "test-key",
    "model": "deepseek-flash",
    "timeout": 30,
}

RECOGNIZED_JSON = json.dumps(
    {
        "supplier": "福清超卓机电贸易有限公司",
        "delivery_note_no": "P02612150119",
        "arrived_date": "2026-12-25",
        "remark": None,
        "rows": [
            {"code": None, "name": "UPVC 焊接板", "spec": "1000*2000*3", "quantity": 2, "unit": "张"},
            {"code": None, "name": "ABS 闷盖", "spec": "DN80", "quantity": 100, "unit": "个"},
        ],
    },
    ensure_ascii=False,
)


def _ok(content: str) -> httpx.Response:
    """网关成功响应：一条 assistant 文本消息。"""
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl-test",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 900, "completion_tokens": 120},
        },
    )


def _bad_request(message: str) -> httpx.Response:
    """网关参数错误（400）：不重试、直接抛给调用方的语义。"""
    return httpx.Response(
        400, json={"error": {"message": message, "type": "invalid_request_error"}}
    )


def _image(width: int = 120, height: int = 40) -> str:
    """造一张小图（base64）：方向预判的输入。"""
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (200, 30, 30)).save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def _image_size(b64: str) -> tuple[int, int]:
    img = Image.open(io.BytesIO(base64.b64decode(b64)))
    return img.size


class _Gateway:
    """网关替身：记录每个请求体与审计调用，按测试给的规则回放响应。"""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.audits: list[dict[str, Any]] = []
        self.responder: Callable[[dict[str, Any]], httpx.Response] = lambda _body: _ok(RECOGNIZED_JSON)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.bodies.append(body)
        return self.responder(body)

    def with_thinking(self) -> list[bool]:
        """每个请求体是否带了 thinking 参数。"""
        return ["thinking" in b for b in self.bodies]

    def audit_statuses(self) -> list[str]:
        return [str(a["status"]) for a in self.audits]

    def image_urls(self, index: int = 0) -> list[str]:
        """第 index 个请求里的全部图片 data URL。"""
        urls: list[str] = []
        for message in self.bodies[index]["messages"]:
            content = message.get("content")
            if isinstance(content, list):
                urls.extend(p["image_url"]["url"] for p in content if p.get("type") == "image_url")
        return urls


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> _Gateway:
    """离线环境：所有 httpx 客户端都接到网关替身（禁止触网）；场景/模型档位/审计
    写入/失败通知全部替身——本组只关心发给网关的请求体。重试退避的 sleep 也
    换掉，否则 5xx 用例要干等 6 秒。"""
    stub = _Gateway()
    real_async_client = httpx.AsyncClient

    def offline_async_client(**kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(stub)
        return real_async_client(**kwargs)

    async def fake_audit(self: Any, **fields: Any) -> None:
        stub.audits.append(fields)

    def fake_notify(self: Any, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(httpx, "AsyncClient", offline_async_client)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    monkeypatch.setattr(scenario_store, "is_enabled", lambda _scenario: True)
    monkeypatch.setattr(scenario_store, "get_effective_profile", lambda _scenario: "agent")
    monkeypatch.setattr(
        ai_profile_store, "get_profile_config",
        lambda profile: dict(PROFILE) if profile == "agent" else {},  # 默认无备用模型
    )
    monkeypatch.setattr(audited_client.WarehouseAuditedLLMClient, "_write_audit", fake_audit)
    monkeypatch.setattr(audited_client.WarehouseAuditedLLMClient, "_notify", fake_notify)
    # 「网关不认 thinking」是进程内记住的，用例之间必须复位
    hw_recognizer._NoThinkingLLMClient.thinking_supported = True
    return stub


class TestHardwareVisionCallsDisableThinking:
    async def test_recognition_request_disables_model_thinking(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证送货单识别发给模型的请求带 thinking=disabled（纯读图不让模型推理），
        识别结果照常结构化返回，审计仍记一行成功调用。"""
        recognized = await hw_recognizer.recognize_hardware_receipt(_image())

        (body,) = gateway.bodies
        assert body["model"] == "deepseek-flash" and body["max_tokens"] == 16384
        assert body["thinking"] == {"type": "disabled"}
        assert [(r.name, r.quantity) for r in recognized.rows] == [("UPVC 焊接板", 2.0), ("ABS 闷盖", 100.0)]
        assert gateway.audit_statuses() == ["success"]

    async def test_json_retry_request_also_disables_thinking(
        self, gateway: _Gateway
    ) -> None:
        """验证模型第一次输出不是 JSON 触发重试时，重试请求同样关思考——
        否则慢的那一次恰好留在重试路径上。"""
        answers = iter(["抱歉，图片不清晰，无法识别。", RECOGNIZED_JSON])
        gateway.responder = lambda _body: _ok(next(answers))

        recognized = await hw_recognizer.recognize_hardware_receipt(_image())

        assert len(recognized.rows) == 2
        assert [b["thinking"] for b in gateway.bodies] == [{"type": "disabled"}] * 2
        # 审计客户端会在最前面插一条防注入 system 消息，所以看末尾两条
        tail = gateway.bodies[1]["messages"][-2:]
        assert [m["role"] for m in tail] == ["assistant", "user"], "重试应带上首轮输出与纠正指令"
        assert "上次输出不合规" in tail[1]["content"]

    async def test_rotation_check_sends_small_image_without_thinking(
        self, gateway: _Gateway
    ) -> None:
        """验证方向预判走关思考客户端、只发长边 768px 内的缩略图；判定无需旋转时
        原图原样进入识别，不重新编码。"""
        gateway.responder = lambda _body: _ok('{"rotation": 0}')
        source = _image(width=2000, height=600)

        returned_b64, returned_type = await hw_recognizer.rotate_image_if_needed(source)

        (body,) = gateway.bodies
        assert body["thinking"] == {"type": "disabled"} and body["max_tokens"] == 2000
        (url,) = gateway.image_urls()
        assert url.startswith("data:image/jpeg;base64,")
        assert max(_image_size(url.split(",", 1)[1])) <= 768
        assert (returned_b64, returned_type) == (source, "image/jpeg")

    async def test_rotation_still_corrects_sideways_photo(
        self, gateway: _Gateway
    ) -> None:
        """验证关思考不影响预判结果：模型判 90° 时图片真的被旋正（横拍竖单据的
        场景），旋正后交给识别的是新的 JPEG。"""
        gateway.responder = lambda _body: _ok('{"rotation": 90}')

        rotated_b64, rotated_type = await hw_recognizer.rotate_image_if_needed(_image(120, 40))

        assert rotated_type == "image/jpeg"
        assert _image_size(rotated_b64) == (40, 120)

    async def test_failed_rotation_check_does_not_block_recognition(
        self, gateway: _Gateway
    ) -> None:
        """验证方向预判出错（网关 500）时按 0° 放行原图——预判是加速/纠偏项，
        不能成为入库链路的单点故障。"""
        gateway.responder = lambda _body: httpx.Response(500, text="busy")
        source = _image()

        returned_b64, returned_type = await hw_recognizer.rotate_image_if_needed(source)

        assert (returned_b64, returned_type) == (source, "image/jpeg")
        assert len(gateway.bodies) == 3, "预判自身按既有规则重试 3 次后才放弃"
        # 失败调用照常留审计（无备用模型时审计客户端会记两行 failed，共享件既有行为）
        assert gateway.audit_statuses() and set(gateway.audit_statuses()) == {"failed"}


class TestGatewayWithoutThinkingSupport:
    async def test_rejected_param_falls_back_once_and_is_remembered(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证网关不认 thinking 参数（400 点名该参数）：去掉参数重试并识别成功，
        且进程内记住——下一次识别只发一个请求，不再白试；回退要留一条告警，
        运维据此知道这台网关的思考开关没生效。"""
        warnings: list[str] = []
        monkeypatch.setattr(
            hw_recognizer.logger, "warning", lambda msg, *args: warnings.append(msg % args)
        )
        def reject_thinking(body: dict[str, Any]) -> httpx.Response:
            if "thinking" in body:
                return _bad_request("Unrecognized request argument supplied: thinking")
            return _ok(RECOGNIZED_JSON)

        gateway.responder = reject_thinking

        first = await hw_recognizer.recognize_hardware_receipt(_image())
        await hw_recognizer.recognize_hardware_receipt(_image())

        assert len(first.rows) == 2
        assert gateway.with_thinking() == [True, False, False]
        assert any("不接受 thinking 参数" in text for text in warnings)

    async def test_unrelated_bad_request_is_not_masked(
        self, gateway: _Gateway
    ) -> None:
        """验证与 thinking 无关的 400（如图片过大）照常报错、不被回退吞掉：回退
        只多试一次，错误原因原样抛出并落一行失败审计，且不会误记成「不支持」。"""
        gateway.responder = lambda _body: _bad_request("image too large")

        with pytest.raises(llm_client.WarehouseLLMError, match="4xx"):
            await hw_recognizer.recognize_hardware_receipt(_image())

        assert gateway.with_thinking() == [True, False]
        assert hw_recognizer._NoThinkingLLMClient.thinking_supported is True
        assert gateway.audit_statuses() == ["failed"]
        assert "image too large" in gateway.audits[0]["error"]

    async def test_server_error_keeps_backup_degradation(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证关思考客户端挂在审计客户端下：主模型 5xx 时仍按原规则切备用模型
        重试一次（审计记「主失败 + 备用成功」），熔断/降级能力一样不少。"""
        monkeypatch.setattr(
            ai_profile_store, "get_profile_config",
            lambda profile: {**PROFILE, "model": "backup-vision"} if profile == "agent_backup" else dict(PROFILE),
        )
        gateway.responder = lambda body: (
            _ok(RECOGNIZED_JSON) if body["model"] == "backup-vision" else httpx.Response(503, text="overloaded")
        )

        recognized = await hw_recognizer.recognize_hardware_receipt(_image())

        assert len(recognized.rows) == 2
        # 主模型按既有规则先重试 3 次，再切备用
        assert [b["model"] for b in gateway.bodies] == ["deepseek-flash"] * 3 + ["backup-vision"]
        assert all(b["thinking"] == {"type": "disabled"} for b in gateway.bodies)
        assert gateway.audit_statuses() == ["failed", "success"]


class TestOtherFlowsUntouched:
    async def test_shared_client_sends_no_thinking_param(
        self, gateway: _Gateway
    ) -> None:
        """验证共享 LLM 客户端（Agent 对话等）请求体里没有 thinking——关思考只加在
        五金识别的传输子类上。"""
        async with llm_client.WarehouseLLMClient(
            base_url=PROFILE["base_url"], api_key=PROFILE["api_key"], model=PROFILE["model"]
        ) as client:
            await client.chat_with_tools([{"role": "user", "content": "在吗"}])

        (body,) = gateway.bodies
        assert "thinking" not in body

    async def test_material_rotation_check_sends_no_thinking_param(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证原辅料管线共用的方向预判请求体里没有 thinking——本次只提速五金库。"""
        from app.modules.warehouse.agent.pipeline import recognizer as shared_recognizer

        raw = llm_client.WarehouseLLMClient(
            base_url=PROFILE["base_url"], api_key=PROFILE["api_key"], model=PROFILE["model"]
        )
        monkeypatch.setattr(shared_recognizer, "get_llm_client", lambda: raw)
        gateway.responder = lambda _body: _ok('{"rotation": 0}')

        rotation = await shared_recognizer.detect_rotation(_image())

        assert rotation == 0
        (body,) = gateway.bodies
        assert "thinking" not in body
