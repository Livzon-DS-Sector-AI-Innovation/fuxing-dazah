"""试用期转正定时任务（app/modules/hr/probation_scheduled.py）— 业务规则测试。

转正申请与审批都在飞书里办，平台上只剩提醒。覆盖：
- 7 天到期提醒 HR（_remind_hr_due_soon：窗口内外、无接收人只记日志、重启补跑去重）
- 转正前 30 天名单推 HR + 部门负责人知悉（_remind_30d：每员工只提醒一次、一张都没发出去不记标记）
- 两段扫描总入口（run_probation_reminder：没有到期数据时一张卡都不发）

定时任务直接调函数；扫描范围锁定到本用例造的员工（共享库里的真实试用期人员不参与，
不给他们写提醒标记）；飞书卡片发送与姓名→open_id 解析全部 mock，绝不外呼。
"""

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import probation_scheduled
from app.modules.hr.models import Employee, ProbationRemindLog, SystemSetting
from tests.modules.hr.probation_fixtures import (
    DUE_SOON_LAST_RUN_KEY,
    department,
    due_soon_marker_cleared,  # noqa: F401 — 夹具随导入对本文件生效
    fixed_duration_cache,  # noqa: F401 — 夹具随导入对本文件生效
    probation_employee,
    set_due_soon_last_run,
)


def _employee_expiring(db: AsyncSession, days_left: int) -> Employee:
    """造一名「还有 days_left 天到期」的试用期员工（负数=已过期）；到期日显式写死，不受月份天数影响。"""
    return probation_employee(db, probation_end=date.today() + timedelta(days=days_left))


def _lock_employees(monkeypatch: pytest.MonkeyPatch, *employees: Employee) -> None:
    """两段扫描只看本用例造的员工：开发库里的真实试用期人员不参与（不给他们写提醒标记）。"""
    ids = [e.id for e in employees]

    def _query() -> Select[tuple[Employee]]:
        return select(Employee).where(Employee.id.in_(ids))

    monkeypatch.setattr(probation_scheduled, "_probation_employees_query", _query)


def _capture_cards(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """拦下飞书卡片发送，记下（接收人, 卡片）。"""
    sent: list[tuple[str, dict[str, Any]]] = []

    async def _capture(open_id: str, card: dict[str, Any], **_kwargs: Any) -> bool:
        sent.append((open_id, card))
        return True

    monkeypatch.setattr(probation_scheduled, "_send_user_card", _capture)
    return sent


@pytest.fixture
def manager_reachable() -> Iterator[None]:
    """部门负责人能解析到飞书账号（姓名→open_id 走平台用户表，这里打桩）。"""
    with patch(
        "app.modules.hr.feishu_review_service._lookup_open_id", new=AsyncMock(return_value="ou_dept"),
    ):
        yield


# ─── 1. 7 天到期提醒 HR ───


async def test_remind_hr_due_soon_only_within_window(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """7 天窗口内到期或已过期的才提醒 HR，还早的不提醒；过期天数如实展示。

    平台已没有审批流程数据，提醒不再区分「是否已发起」——卡片里指的推送入口必须是
    现存的员工档案页（「转正管理」页签已下线）。
    """
    due = _employee_expiring(db_session, days_left=3)
    overdue = _employee_expiring(db_session, days_left=-10)
    early = _employee_expiring(db_session, days_left=20)
    await db_session.flush()
    _lock_employees(monkeypatch, due, overdue, early)
    sent = _capture_cards(monkeypatch)

    await probation_scheduled._remind_hr_due_soon(db_session, ["ou_hr_x"])

    assert [open_id for open_id, _ in sent] == ["ou_hr_x"]
    content = sent[0][1]["body"]["elements"][0]["content"]
    assert due.name in content and overdue.name in content
    assert early.name not in content
    assert "已过期" in content
    assert "员工档案" in content and "转正管理" not in content


async def test_remind_hr_due_soon_without_receivers_only_logs(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没配置接收人：有该提醒的人也只记日志不推送（档案页倒计时始终可见，不依赖推送）。"""
    due = _employee_expiring(db_session, days_left=3)
    await db_session.flush()
    _lock_employees(monkeypatch, due)
    sent = _capture_cards(monkeypatch)

    await probation_scheduled._remind_hr_due_soon(db_session, [])
    assert sent == []


async def test_remind_hr_due_soon_skips_when_already_ran_today(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """调度器 last_run 不跨重启：当天已跑过之后再触发（重启补跑）不重发。

    业务目标：FIXED_TIME 任务在服务重启后会立即补跑，此前 7 天到期提醒没有
    当日去重，每次白天发版 HR 与负责人都会再收一轮重复卡片。
    """
    due = _employee_expiring(db_session, days_left=3)
    await db_session.flush()
    await set_due_soon_last_run(db_session, date.today())
    _lock_employees(monkeypatch, due)
    sent = _capture_cards(monkeypatch)

    await probation_scheduled._remind_hr_due_soon(db_session, ["ou_hr_x"])
    assert sent == []  # 已跑过：一张都不发


async def test_remind_hr_due_soon_marks_ran_today(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """正常跑完一轮后落「今天已跑」KV，第二轮不再发。"""
    due = _employee_expiring(db_session, days_left=3)
    await db_session.flush()
    _lock_employees(monkeypatch, due)
    sent = _capture_cards(monkeypatch)

    await probation_scheduled._remind_hr_due_soon(db_session, ["ou_hr_x"])
    assert len(sent) == 1

    value = (await db_session.execute(
        select(SystemSetting.value).where(
            SystemSetting.key == DUE_SOON_LAST_RUN_KEY,
            SystemSetting.is_deleted.is_(False),
        )
    )).scalar_one_or_none()
    assert value == date.today().isoformat()

    await probation_scheduled._remind_hr_due_soon(db_session, ["ou_hr_x"])
    assert len(sent) == 1  # 第二轮被守卫拦下


# ─── 2. 转正前 30 天：名单推 HR + 部门负责人知悉 ───


async def test_remind_30d_pushes_hr_list_and_leader_notice(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, manager_reachable: None,
) -> None:
    """转正前 30 天：名单推给 HR、部门负责人收到知悉卡；卡片不带任何按钮；每员工只提醒一次。"""
    department(db_session)
    employee = _employee_expiring(db_session, days_left=20)
    await db_session.flush()
    _lock_employees(monkeypatch, employee)
    sent = _capture_cards(monkeypatch)

    await probation_scheduled._remind_30d(db_session, ["ou_hr"])
    targets = [open_id for open_id, _ in sent]
    assert "ou_hr" in targets and "ou_dept" in targets
    for _, card in sent:
        assert all(element.get("tag") != "action" for element in card["body"]["elements"])
    hr_card = next(card for open_id, card in sent if open_id == "ou_hr")
    assert employee.name in hr_card["body"]["elements"][0]["content"]
    logs = (await db_session.execute(
        select(ProbationRemindLog).where(ProbationRemindLog.employee_id == employee.id)
    )).scalars().all()
    assert [log.remind_type for log in logs] == [ProbationRemindLog.TYPE_PROBATION_30D]

    # 再跑一轮：已提醒过，不重发
    sent.clear()
    await probation_scheduled._remind_30d(db_session, ["ou_hr"])
    assert sent == []


async def test_remind_30d_keeps_unreminded_when_nothing_sent(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """一张卡都没发出去（没配接收人、负责人也查不到账号）：不记「已提醒」标记，次日重试。"""
    department(db_session)
    employee = _employee_expiring(db_session, days_left=20)
    await db_session.flush()
    _lock_employees(monkeypatch, employee)
    sent = _capture_cards(monkeypatch)

    with patch(
        "app.modules.hr.feishu_review_service._lookup_open_id", new=AsyncMock(return_value=None),
    ):
        await probation_scheduled._remind_30d(db_session, [])

    assert sent == []
    logs = (await db_session.execute(
        select(ProbationRemindLog).where(ProbationRemindLog.employee_id == employee.id)
    )).scalars().all()
    assert logs == []


# ─── 3. 两段扫描总入口 ───


async def test_run_probation_reminder_sends_nothing_without_due_data(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没有到期数据（既不在 7 天窗口、也不在 30 天窗口）：整轮一张卡都不发。"""
    employee = _employee_expiring(db_session, days_left=60)
    await db_session.flush()
    _lock_employees(monkeypatch, employee)
    sent = _capture_cards(monkeypatch)

    await probation_scheduled.run_probation_reminder(db_session)  # 注入测试会话，避免跨事件循环连接
    assert sent == []
