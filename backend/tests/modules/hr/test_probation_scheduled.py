"""试用期转正定时任务（app/modules/hr/probation_scheduled.py）— 业务规则测试。

覆盖：7 天到期提醒 HR（_remind_hr_due_soon：窗口内外、流程进行中不提醒、无接收人只记日志）、
重点岗位满 60 天安全考试提醒（_remind_safety_exam_60d：提醒员工本人+HR 名单、每员工只提醒一次、
已考合格/未满 60 天不提醒、发不出去不记标记次日重试）、审批结果轮询兜底
（run_probation_approval_sync：有回写不打扰、失败只跳过本轮）、三段扫描总入口
（run_probation_reminder：没有到期数据时一张卡都不发）。

_remind_30d（30 天名单推 HR + 负责人知悉）已有用例在 test_probation.py，不重复。
定时任务直接调函数；扫描范围锁定到本用例造的员工（共享库里的真实试用期人员不参与）；
飞书卡片发送与姓名→open_id 解析全部 mock，绝不外呼。
"""

from collections.abc import Iterator
from datetime import date, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import probation_config, probation_scheduled
from app.modules.hr.models import (
    Employee,
    ProbationRemindLog,
    ProbationReview,
    ProbationSafetyExam,
)
from tests.modules.hr.test_probation import _mk_probation_employee


@pytest.fixture(autouse=True)
def _rollback_only_session(monkeypatch: pytest.MonkeyPatch, db_session: AsyncSession) -> None:
    """提醒任务的 KV 落库（mark_ran）在自管会话里会 commit；测试借出的是回滚式会话。

    把 commit 换成 flush：KV 在事务内可见（同测二连跑能验证守卫），又不把测试数据提交进共享库。
    """
    from unittest.mock import AsyncMock

    async def _flush() -> None:
        await db_session.flush()

    monkeypatch.setattr(db_session, "commit", AsyncMock(side_effect=_flush))



@pytest.fixture(autouse=True)
def _fixed_duration_cache() -> Iterator[None]:
    """锁定时长缓存（一般3/重点6），隔离 system_settings 里的运行值。"""
    original = dict(probation_config._cache)
    probation_config._cache = {"standard": 3, "key_position": 6}
    yield
    probation_config._cache = original


def _lock_employees(monkeypatch: pytest.MonkeyPatch, *employees: Employee) -> None:
    """三段扫描只看本用例造的员工：开发库里的真实试用期人员不参与（不给他们写提醒标记）。"""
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


# ─── 1. 7 天到期提醒 HR ───


async def test_remind_hr_due_soon_windows_and_active_flow(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """7 天窗口内到期（或已过期）才提醒 HR；还早的不提醒；已有进行中转正流程的不重复提醒。"""
    due = _mk_probation_employee(db_session)  # 入职 83 天：3 月期剩约 7 天
    overdue = _mk_probation_employee(db_session, hire_date=date.today() - timedelta(days=120))
    early = _mk_probation_employee(db_session, hire_date=date.today() - timedelta(days=20))
    await db_session.flush()
    db_session.add(ProbationReview(  # overdue 已有进行中评估：不再提醒
        employee_id=overdue.id, current_step=1,
        direct_manager_name="王直属", direct_manager_open_id="ou_dm",
    ))
    await db_session.flush()
    _lock_employees(monkeypatch, due, overdue, early)
    sent = _capture_cards(monkeypatch)

    await probation_scheduled._remind_hr_due_soon(db_session, ["ou_hr_x"])

    assert [open_id for open_id, _ in sent] == ["ou_hr_x"]
    content = sent[0][1]["body"]["elements"][0]["content"]
    assert due.name in content
    assert early.name not in content and overdue.name not in content
    assert "已过期" in content  # 过期天数如实展示


async def test_remind_hr_due_soon_without_receivers_only_logs(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """没配置接收人：有该提醒的人也只记日志不推送（前端面板始终可见，不依赖推送）。"""
    due = _mk_probation_employee(db_session)
    await db_session.flush()
    _lock_employees(monkeypatch, due)
    sent = _capture_cards(monkeypatch)

    await probation_scheduled._remind_hr_due_soon(db_session, [])
    assert sent == []


# ─── 2. 重点岗位满 60 天安全考试提醒 ───


async def test_safety_exam_reminder_once_to_employee_and_hr(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """重点岗位入职满 60 天未考试：提醒员工本人 + HR 对接名单，且提醒过一次后不再重发。"""
    employee = _mk_probation_employee(db_session, hire_date=date.today() - timedelta(days=61),
                                      is_key_position=True)
    newcomer = _mk_probation_employee(db_session, hire_date=date.today() - timedelta(days=30),
                                      is_key_position=True)  # 未满 60 天
    await db_session.flush()
    _lock_employees(monkeypatch, employee, newcomer)
    sent = _capture_cards(monkeypatch)
    monkeypatch_resolve = AsyncMock(return_value="ou_employee")
    with patch.object(probation_scheduled, "_resolve_employee_open_id", monkeypatch_resolve):
        await probation_scheduled._remind_safety_exam_60d(db_session, ["ou_hr_y"])

    targets = [open_id for open_id, _ in sent]
    assert "ou_employee" in targets and "ou_hr_y" in targets  # 员工本人 + HR 各一张
    employee_cards = [card for open_id, card in sent if open_id == "ou_employee"]
    assert "安全考试" in employee_cards[0]["header"]["title"]["content"]
    log = (await db_session.execute(
        select(ProbationRemindLog).where(
            ProbationRemindLog.employee_id == employee.id,
            ProbationRemindLog.remind_type == ProbationRemindLog.TYPE_SAFETY_EXAM_60D,
        )
    )).scalars().one()  # 发送成功才记防重标记
    assert log.is_deleted is False

    # 再跑一轮：已提醒过（且新人未满 60 天），不再发任何卡
    sent.clear()
    with patch.object(probation_scheduled, "_resolve_employee_open_id", monkeypatch_resolve):
        await probation_scheduled._remind_safety_exam_60d(db_session, ["ou_hr_y"])
    assert sent == []


async def test_safety_exam_reminder_skips_passed_and_unreachable(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """安全考试已合格的不再提醒；解析不到员工飞书账号的发不出去也不记标记（次日重试）。"""
    passed = _mk_probation_employee(db_session, hire_date=date.today() - timedelta(days=70),
                                    is_key_position=True)
    unreachable = _mk_probation_employee(db_session, hire_date=date.today() - timedelta(days=70),
                                         is_key_position=True)
    await db_session.flush()
    db_session.add(ProbationSafetyExam(employee_id=passed.id, exam_date=date.today(), passed=True))
    await db_session.flush()
    _lock_employees(monkeypatch, passed, unreachable)
    sent = _capture_cards(monkeypatch)

    with patch.object(probation_scheduled, "_resolve_employee_open_id", AsyncMock(return_value=None)):
        await probation_scheduled._remind_safety_exam_60d(db_session, ["ou_hr_z"])

    # 合格的不出现在任何名单里；没账号的员工本人发不出，但 HR 对接名单仍要列出（HR 可线下安排）
    assert [open_id for open_id, _ in sent] == ["ou_hr_z"]
    content = sent[0][1]["body"]["elements"][0]["content"]
    assert unreachable.name in content and passed.name not in content
    logs = (await db_session.execute(
        select(ProbationRemindLog).where(ProbationRemindLog.employee_id == unreachable.id)
    )).scalars().all()
    assert logs == []  # 没发到员工本人就不记防重标记，下一轮还会再试


# ─── 3. 审批结果轮询兜底 ───


async def test_approval_sync_polling_is_silent_when_nothing_to_write() -> None:
    """轮询兜底：飞书回写没有可处理的数据时安静结束——只轮询一次、不抛异常、不打回写日志。"""
    sync = AsyncMock(return_value={"effective": 0, "rejected": 0, "cancelled": 0})
    with (
        patch("app.modules.hr.service.probation_approval.sync_pending_reviews", new=sync),
        patch.object(probation_scheduled.logger, "info") as info,
    ):
        await probation_scheduled.run_probation_approval_sync()

    sync.assert_awaited_once()
    assert not any("转正审批轮询回写" in str(call) for call in info.call_args_list)  # 没有回写就不打扰


async def test_approval_sync_polling_survives_failure() -> None:
    """轮询兜底失败（如飞书不可用）：本轮跳过并只记一条错误日志、不炸调度器；下一次轮询照常执行。"""
    broken = AsyncMock(side_effect=RuntimeError("feishu down"))
    with (
        patch("app.modules.hr.service.probation_approval.sync_pending_reviews", new=broken),
        patch.object(probation_scheduled.logger, "exception") as logged,
    ):
        await probation_scheduled.run_probation_approval_sync()  # 异常被吞掉

    broken.assert_awaited_once()
    logged.assert_called_once()
    assert "转正审批轮询失败" in str(logged.call_args)

    # 下一次轮询恢复：异常不会让兜底任务停在失败状态
    recovered = AsyncMock(return_value={"effective": 0, "rejected": 0, "cancelled": 0})
    with patch("app.modules.hr.service.probation_approval.sync_pending_reviews", new=recovered):
        await probation_scheduled.run_probation_approval_sync()

    recovered.assert_awaited_once()


# ─── 4. 三段扫描总入口 ───


async def test_run_probation_reminder_sends_nothing_without_due_data(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """没有到期数据（无 7 天内到期、无满 60 天待考试、无 30 天内转正）：整轮一张卡都不发。"""
    employee = _mk_probation_employee(db_session, hire_date=date.today() - timedelta(days=10))
    await db_session.flush()
    _lock_employees(monkeypatch, employee)
    sent = _capture_cards(monkeypatch)

    await probation_scheduled.run_probation_reminder(db_session)  # 注入测试会话，避免跨事件循环连接
    assert sent == []


# ─── 1b. 7 天到期提醒的重启补跑去重 ───


@pytest.mark.asyncio
async def test_remind_hr_due_soon_skips_when_already_ran_today(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """调度器 last_run 不跨重启：当天已跑过之后再触发（重启补跑）不重发。

    业务目标：FIXED_TIME 任务在服务重启后会立即补跑，此前 7 天到期提醒没有
    当日去重，每次白天发版 HR 与负责人都会再收一轮重复卡片。
    """
    from app.modules.hr.models import SystemSetting

    due = _mk_probation_employee(db_session)  # 入职 83 天：3 月期剩约 7 天
    await db_session.flush()
    _lock_employees(monkeypatch, due)
    sent = _capture_cards(monkeypatch)

    db_session.add(SystemSetting(
        key="hr_reminder.probation_due_soon.last_run_on",
        value=date.today().isoformat(),
    ))
    await db_session.flush()

    await probation_scheduled._remind_hr_due_soon(db_session, ["ou_hr_x"])
    assert sent == []  # 已跑过：一张都不发


@pytest.mark.asyncio
async def test_remind_hr_due_soon_marks_ran_today(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """正常跑完一轮后落「今天已跑」KV，第二轮不再发。"""
    from sqlalchemy import select as _select

    from app.modules.hr.models import SystemSetting

    due = _mk_probation_employee(db_session)
    await db_session.flush()
    _lock_employees(monkeypatch, due)
    sent = _capture_cards(monkeypatch)

    await probation_scheduled._remind_hr_due_soon(db_session, ["ou_hr_x"])
    assert len(sent) == 1

    value = (await db_session.execute(
        _select(SystemSetting.value).where(
            SystemSetting.key == "hr_reminder.probation_due_soon.last_run_on"
        )
    )).scalar_one_or_none()
    assert value == date.today().isoformat()

    await probation_scheduled._remind_hr_due_soon(db_session, ["ou_hr_x"])
    assert len(sent) == 1  # 第二轮被守卫拦下
