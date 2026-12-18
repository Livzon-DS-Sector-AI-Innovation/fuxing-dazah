"""五金库「系统侧」AI 场景单测：月度采购计划 AI 注释 + 日速递 AI 总结。

背景（2026-12-17 线上报错）：这两处的 LLM 调用都包在 ``warehouse_audit_scope``
里，而它是同步 ``@contextmanager``，调用点却写成 ``async with``——运行即抛
``TypeError: '_GeneratorContextManager' object does not support the
asynchronous context manager protocol``：

- 计划注释：annotate_plan_items 兜底后草案照常出，但 ai_note 永远为空；
- 速递总结：异常被吞成一条 warning，AI 总结一直缺席。

计划注释里还叠着第二个 bug（被上面那个挡住才没暴露）：提示词模板含 JSON
示例 ``{"notes": [...]}``，``.format(rows=...)`` 把花括号当成占位符 →
``KeyError: '"notes"'``。

此前没有测试触达这两条链路。这里用**真实的审计作用域**（不打桩）驱动完整
调用链，锁定以下契约：

- 注释成功时按物料名回填 ai_note（建议态），采购量红线不动；
- 提示词完整：JSON 输出格式示例原样保留，用量序列由系统聚合、按月排序；
- LLM 调用期间审计作用域生效（scenario/resource/channel），调用结束即复位；
- LLM 失败不阻塞主流程：计划 annotated=False 照常出草案、速递数字卡照发。

全部离线：假会话按查询实体返回预置行，假 LLM 客户端回放固定回复。
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.warehouse.ai_audit.context import AuditContext, current_audit_context
from app.modules.warehouse.hardware import plan_annotator, planning
from app.modules.warehouse.hardware.models import (
    HardwareMovement,
    HardwarePurchasePlan,
    HardwarePurchasePlanItem,
)
from app.modules.warehouse.hardware.superagent import executors

PLAN_ID = uuid.uuid4()
PROMPT_FORMAT_EXAMPLE = '{"notes": [{"name": "物资名称（原样）", "note": "建议注释"}]}'


class _FakeResult:
    """``execute()`` 返回值替身：只实现链式 ``scalars().all()`` / ``all()``。"""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> _FakeResult:
        return self

    def all(self) -> list[Any]:
        return self._rows


class _FakeSession:
    """离线假会话：按 SELECT 的主实体返回预置行，不连库。"""

    def __init__(self, rows_by_entity: dict[type, list[Any]] | None = None) -> None:
        self._rows_by_entity = rows_by_entity or {}
        self.flushed = False

    async def execute(self, stmt: Any) -> _FakeResult:
        entity = stmt.column_descriptions[0]["entity"]
        return _FakeResult(self._rows_by_entity.get(entity, []))

    async def flush(self) -> None:
        self.flushed = True


class _FakeLLMClient:
    """LLM 客户端替身：回放固定回复或抛指定异常，并记录调用时的审计上下文。"""

    def __init__(
        self, reply: str | None = None, *, error: Exception | None = None
    ) -> None:
        self._reply = reply
        self._error = error
        self.prompts: list[str] = []
        self.audit_ctx_at_call: list[AuditContext | None] = []

    async def chat_with_tools(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> SimpleNamespace:
        self.audit_ctx_at_call.append(current_audit_context())
        self.prompts.append(str(messages[-1]["content"]))
        if self._error is not None:
            raise self._error
        return SimpleNamespace(content=self._reply)


def _install_llm(
    monkeypatch: pytest.MonkeyPatch, client: _FakeLLMClient
) -> _FakeLLMClient:
    """把 get_llm_client 换成替身（被测函数都是调用时才去 llm_client 模块取名）。"""
    monkeypatch.setattr(
        "app.modules.warehouse.agent.llm_client.get_llm_client", lambda: client
    )
    return client


def _plan_item(
    name: str, *, monthly_usage: str = "10", purchase_qty: str = "20"
) -> HardwarePurchasePlanItem:
    """构造一条计划明细（脱管 ORM 对象，只用到列属性）。"""
    return HardwarePurchasePlanItem(
        purchase_plan_id=PLAN_ID,
        material_id=uuid.uuid4(),
        name=name,
        monthly_usage=Decimal(monthly_usage),
        purchase_qty=Decimal(purchase_qty),
    )


async def _annotate(db: _FakeSession) -> int:
    """以 2026-12 计划为入参跑一次注释，返回注释行数。"""
    return await plan_annotator.annotate_items(
        db,  # type: ignore[arg-type]
        HardwarePurchasePlan(plan_month="2026-12"),
    )


class TestPlanAnnotator:
    """月度采购计划 AI 注释：近 3 月用量 → 每行一句 ai_note（建议态）。"""

    async def test_writes_ai_note_only_for_rows_the_llm_addressed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """LLM 只对部分物料给出注释 → 仅这些行回填 ai_note，其余保持为空。"""
        wrench = _plan_item("活动扳手")
        tape = _plan_item("生料带")
        db = _FakeSession(
            {HardwarePurchasePlanItem: [wrench, tape], HardwareMovement: []}
        )
        _install_llm(
            monkeypatch,
            _FakeLLMClient(
                reply='{"notes": [{"name": "活动扳手", "note": "用量平稳，按建议量采购"}]}'
            ),
        )

        matched = await _annotate(db)

        assert matched == 1
        assert wrench.ai_note == "用量平稳，按建议量采购"
        assert tape.ai_note is None

    async def test_prompt_keeps_json_output_format_example(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """提示词里的 JSON 输出格式示例原样送达 LLM（花括号不能被 format 当占位符吃掉）。"""
        db = _FakeSession({HardwarePurchasePlanItem: [_plan_item("活动扳手")]})
        llm = _install_llm(monkeypatch, _FakeLLMClient(reply='{"notes": []}'))

        await _annotate(db)

        assert PROMPT_FORMAT_EXAMPLE in llm.prompts[0]

    async def test_prompt_carries_system_aggregated_usage_in_month_order(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """喂给 LLM 的近 3 月用量是系统按月聚合、按时间排好序的序列
        （数字不经 LLM 之手）。"""
        wrench = _plan_item("活动扳手", monthly_usage="10", purchase_qty="20")
        db = _FakeSession(
            {
                HardwarePurchasePlanItem: [wrench],
                HardwareMovement: [
                    # 流水聚合结果故意乱序：11 月在前、10 月在后
                    (wrench.material_id, "2026-11", Decimal("10")),
                    (wrench.material_id, "2026-10", Decimal("8")),
                ],
            }
        )
        llm = _install_llm(monkeypatch, _FakeLLMClient(reply='{"notes": []}'))

        await _annotate(db)

        assert "- 活动扳手：近3月用量=[8.0, 10.0]，本月建议采购=20.0" in llm.prompts[0]

    async def test_llm_call_runs_inside_audit_scope(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """LLM 调用期间审计作用域生效（scenario/resource/channel），调用结束即复位。"""
        db = _FakeSession({HardwarePurchasePlanItem: [_plan_item("活动扳手")]})
        llm = _install_llm(monkeypatch, _FakeLLMClient(reply='{"notes": []}'))

        await _annotate(db)

        ctx = llm.audit_ctx_at_call[0]
        assert ctx is not None
        assert (ctx.scenario, ctx.resource, ctx.channel) == (
            "hardware_plan_annotation",
            "plan_annotate",
            "system",
        )
        assert current_audit_context() is None

    async def test_ai_note_never_touches_purchase_qty(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """红线：AI 只写 ai_note 建议文本，采购量（P7 公式/人工值）原样不动。"""
        wrench = _plan_item("活动扳手", monthly_usage="10", purchase_qty="20")
        db = _FakeSession({HardwarePurchasePlanItem: [wrench]})
        _install_llm(
            monkeypatch,
            _FakeLLMClient(
                reply='{"notes": [{"name": "活动扳手", "note": "建议本月采购 50 个"}]}'
            ),
        )

        await _annotate(db)

        assert wrench.ai_note == "建议本月采购 50 个"
        assert wrench.purchase_qty == Decimal("20")

    async def test_parses_json_wrapped_in_code_fence(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """模型不听话、用代码块围栏包住 JSON 时仍能解析并回填注释。"""
        wrench = _plan_item("活动扳手")
        db = _FakeSession({HardwarePurchasePlanItem: [wrench]})
        _install_llm(
            monkeypatch,
            _FakeLLMClient(
                reply=(
                    '```json\n{"notes": [{"name": "活动扳手", "note": "用量持续上升"}]}'
                    "\n```"
                )
            ),
        )

        matched = await _annotate(db)

        assert matched == 1
        assert wrench.ai_note == "用量持续上升"

    async def test_skips_llm_when_no_row_needs_annotation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """无用量且无采购量的行没有注释意义：整张计划都是这种行时不调 LLM。"""
        dormant = _plan_item("呆滞件", monthly_usage="0", purchase_qty="0")
        db = _FakeSession({HardwarePurchasePlanItem: [dormant]})
        llm = _install_llm(monkeypatch, _FakeLLMClient(reply='{"notes": []}'))

        matched = await _annotate(db)

        assert matched == 0
        assert llm.prompts == []


class TestAnnotatePlanItems:
    """planning.annotate_plan_items：注释是草案的增强项，失败不能拖垮主流程。"""

    async def test_success_marks_plan_annotated(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """注释成功 → plan.annotated=True（页面据此展示已注释状态）。"""
        plan = HardwarePurchasePlan(plan_month="2026-12")
        db = _FakeSession({HardwarePurchasePlanItem: [_plan_item("活动扳手")]})
        _install_llm(
            monkeypatch,
            _FakeLLMClient(reply='{"notes": [{"name": "活动扳手", "note": "用量平稳"}]}'),
        )

        await planning.annotate_plan_items(db, plan)  # type: ignore[arg-type]

        assert plan.annotated is True
        assert db.flushed is True

    async def test_llm_failure_keeps_draft_and_clears_annotated_flag(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """LLM 报错 → 异常不上抛、annotated=False，草案照常生成（不阻塞）。"""
        plan = HardwarePurchasePlan(plan_month="2026-12")
        db = _FakeSession({HardwarePurchasePlanItem: [_plan_item("活动扳手")]})
        _install_llm(monkeypatch, _FakeLLMClient(error=RuntimeError("LLM 网关不可用")))

        await planning.annotate_plan_items(db, plan)  # type: ignore[arg-type]

        assert plan.annotated is False
        assert db.flushed is True


class TestDigestAiSummary:
    """日/周速递 AI 总结：数字全部来自 SQL，AI 只写一段总结文本。"""

    async def test_returns_summary_text_from_llm(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """LLM 正常返回 → 总结文本交给速递卡，且调用落在 digest_summary 审计作用域内。"""
        llm = _install_llm(
            monkeypatch, _FakeLLMClient(reply="今日出库明显走高，关注低库存物料。")
        )

        summary = await executors._digest_ai_summary(
            {"receipts_today": 3, "low_stock_count": 2}
        )

        assert summary == "今日出库明显走高，关注低库存物料。"
        ctx = llm.audit_ctx_at_call[0]
        assert ctx is not None
        assert (ctx.scenario, ctx.resource, ctx.channel) == (
            "hardware_digest_summary",
            "digest_summary",
            "system",
        )

    async def test_llm_failure_returns_none_so_numbers_card_still_goes_out(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """LLM 报错 → 返回 None，速递只发数字卡，不因 AI 总结失败而整单不发。"""
        _install_llm(monkeypatch, _FakeLLMClient(error=RuntimeError("LLM 网关不可用")))

        summary = await executors._digest_ai_summary({"receipts_today": 3})

        assert summary is None
