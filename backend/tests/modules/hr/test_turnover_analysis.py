"""人员流动分析（/turnover-analysis）：指标计算、API 数据聚合、AI 降级。

AI 客户端全程 monkeypatch（不依赖真实 DeepSeek 调用）。
"""

from collections.abc import AsyncGenerator
from datetime import date, timedelta
from unittest.mock import patch

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.ai_service import AiChatService
from app.modules.hr.models import DepartureRecord, OnboardingRecord
from app.modules.hr.service.turnover_analysis import TurnoverAnalysisService
from tests.modules.hr.conftest import _rand

# ─── 指标计算（纯函数） ───


def test_metrics_normal_case() -> None:
    """流失率口径：期初人数 = 当前在职 + 离职 - 入职，流失率 = 离职 / 期初。"""
    metrics = TurnoverAnalysisService._calculate_metrics({
        "onboarding_count": 10, "departure_count": 4, "current_headcount": 26,
    })
    # 净增 6；期初 = 26 - 6 = 20；流失率 = 4/20*100 = 20%
    assert metrics.net_change == 6
    assert metrics.initial_headcount == 20
    assert metrics.turnover_rate == 20.0


def test_metrics_zero_initial_headcount() -> None:
    """期初人数 ≤ 0 时归零且流失率为 0（防除零）。期初 = 在职 + 离职 - 入职。"""
    metrics = TurnoverAnalysisService._calculate_metrics({
        "onboarding_count": 10, "departure_count": 5, "current_headcount": 0,
    })
    assert metrics.net_change == 5
    assert metrics.initial_headcount == 0
    assert metrics.turnover_rate == 0.0


# ─── API 聚合（AI mock） ───


async def _fake_stream_ok(
    self: AiChatService,
    messages: list[dict[str, str]],
    system_prompt: str | None = None,
) -> AsyncGenerator[dict[str, str], None]:
    yield {"type": "content", "text": "一、核心问题诊断：人员"}
    yield {"type": "content", "text": "流失风险中。"}


async def test_endpoint_aggregates_records_and_ai_summary(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """近 6 个月窗口内的入职/离职记录进入统计；AI 摘要取自流式拼接。"""
    dept = _rand("流动部")
    db_session.add(OnboardingRecord(
        employee_number=_rand("INB"), name="新员工", department=dept,
        position="操作工", hire_date=date.today(), is_employed="是",
    ))
    db_session.add(DepartureRecord(
        name="离职员工", department=dept, position="操作工",
        offboarding_date=date.today(), offboarding_type="辞职",
    ))
    await db_session.flush()

    with patch.object(AiChatService, "stream_chat", _fake_stream_ok):
        res = await client.get("/api/v1/hr/turnover-analysis")
    assert res.status_code == 200, res.text
    data = res.json()["data"]

    raw = data["raw_data"]
    # 共享库可能还有其他近期数据，用本部门精确断言
    assert raw["onboarding_by_department"].get(dept, 0) >= 1
    assert raw["departure_by_department"].get(dept, 0) >= 1
    assert raw["onboarding_count"] >= 1
    assert raw["departure_count"] >= 1
    assert raw["current_headcount"] >= 1

    assert data["ai_summary"] == "一、核心问题诊断：人员流失风险中。"

    metrics = data["metrics"]
    assert metrics["net_change"] == raw["onboarding_count"] - raw["departure_count"]
    assert isinstance(metrics["turnover_rate"], float)


async def test_ai_failure_falls_back_to_data_summary(client: AsyncClient) -> None:
    """AI 调用失败时降级为数据事实摘要，不抛 500。"""
    async def _broken_stream(
        self: AiChatService,
        messages: list[dict[str, str]],
        system_prompt: str | None = None,
    ) -> AsyncGenerator[dict[str, str], None]:
        raise RuntimeError("AI 服务不可用")
        yield  # noqa: B027 — 保持为 async generator

    with patch.object(AiChatService, "stream_chat", _broken_stream):
        res = await client.get("/api/v1/hr/turnover-analysis")
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert "统计周期" in data["ai_summary"]
    assert data["ai_suggestions"] == []


async def test_departure_reason_list_values_counted_per_item(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """回归：离职原因是 JSON 多选（list），逐项计数而不是把 list 当键（TypeError → 500）。"""
    dept = _rand("原因部")
    db_session.add(DepartureRecord(
        name="多原因离职", department=dept, position="操作工",
        offboarding_date=date.today(), offboarding_type="辞职",
        offboarding_reason=["家庭原因", "薪资原因"],
        offboarding_reason_2=["个人发展"],
    ))
    await db_session.flush()

    with patch.object(AiChatService, "stream_chat", _fake_stream_ok):
        res = await client.get("/api/v1/hr/turnover-analysis")
    assert res.status_code == 200, res.text
    reasons = res.json()["data"]["raw_data"]["departure_by_reason"]
    assert reasons.get("家庭原因", 0) >= 1
    assert reasons.get("薪资原因", 0) >= 1
    assert reasons.get("个人发展", 0) >= 1


async def test_six_month_window_boundary_inclusive(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """6 个月窗口是闭区间：恰好 180 天前的入职/离职计入统计，181 天前的不计入。

    用不同部门分别种边界内/边界外记录，按部门精确断言，不受共享库近期数据影响。
    """
    dept_in, dept_out = _rand("窗口内部门"), _rand("窗口外部门")
    today = date.today()
    boundary = today - timedelta(days=180)
    db_session.add_all([
        # 恰好落在窗口起点（180 天前）→ 计入
        OnboardingRecord(
            employee_number=_rand("INB"), name="边界入职", department=dept_in,
            position="操作工", hire_date=boundary, is_employed="是",
        ),
        DepartureRecord(
            name="边界离职", department=dept_in, position="操作工",
            offboarding_date=boundary, offboarding_type="辞职",
        ),
        # 比 180 天再多一天 → 窗口外不计入
        OnboardingRecord(
            employee_number=_rand("INB"), name="窗口外入职", department=dept_out,
            position="操作工", hire_date=boundary - timedelta(days=1), is_employed="是",
        ),
        DepartureRecord(
            name="窗口外离职", department=dept_out, position="操作工",
            offboarding_date=boundary - timedelta(days=1), offboarding_type="辞职",
        ),
    ])
    await db_session.flush()

    with patch.object(AiChatService, "stream_chat", _fake_stream_ok):
        res = await client.get("/api/v1/hr/turnover-analysis")
    assert res.status_code == 200, res.text
    raw = res.json()["data"]["raw_data"]

    assert raw["period_start"] == boundary.isoformat()
    assert raw["period_end"] == today.isoformat()
    assert raw["onboarding_by_department"].get(dept_in, 0) >= 1
    assert raw["onboarding_by_department"].get(dept_out, 0) == 0
    assert raw["departure_by_department"].get(dept_in, 0) >= 1
    assert raw["departure_by_department"].get(dept_out, 0) == 0
