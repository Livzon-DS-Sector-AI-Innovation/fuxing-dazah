"""劳动合同到期提醒（人事提醒框架的 contract_expiry，每周一、周五 09:10）。

到期日有两个来源，按工号合并、每人只报一个：电子合同档案里最新的一份合同（没有更早到期的
合同时），以及员工档案的「合同期」——不是所有人都有电子 PDF 劳动合同。合并与筛窗口是不碰
数据库的纯函数（pick_expiring / contract_card）；定时任务本身跑在共享本地库的事务里
（HR conftest 把 commit 换成 flush，结束回滚），配置读取、取数、同日守卫都是真实代码，
只有飞书发送打桩——测试绝不发真实卡片。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Any

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.labor_contract import repository as contract_repo
from app.modules.hr.labor_contract.models import LaborContract
from app.modules.hr.models import DepartureRecord, Employee, SystemSetting
from app.modules.hr.reminder import contract_scheduled
from app.platform.scheduler import ScheduleStrategy
from tests.modules.hr import labor_contract_fixtures as fx

# 配置键是设置页与定时任务之间的约定，这里写字面量而不引用被测模块的常量
PREFIX = "hr_reminder.contract_expiry"
KEY_ENABLED = f"{PREFIX}.enabled"
KEY_OPEN_IDS = f"{PREFIX}.open_ids"
KEY_DAYS_AHEAD = f"{PREFIX}.days_ahead"
KEY_LAST_RUN_ON = f"{PREFIX}.last_run_on"

TODAY = date(2026, 12, 10)
# 任务类用例把「今天」固定成本周一：窗口日期都相对它计算，不依赖测试运行当天是星期几。
REMIND_DAY = date.today() - timedelta(days=date.today().weekday())


# ─── 测试辅助 ───


def _archived(
    name: str, employee_number: str, *, end_date: date | None, seq_no: int = 1,
    department: str = "原料药车间",
) -> LaborContract:
    """不落库的电子合同行：合并只读工号、签订次数、到期日和员工快照。"""
    start = end_date - timedelta(days=365) if end_date else TODAY - timedelta(days=365)
    return LaborContract(
        employee_number=employee_number, name=name, department=department,
        seq_no=seq_no, term_type=LaborContract.TERM_OPEN if end_date is None else LaborContract.TERM_FIXED,
        start_date=start, end_date=end_date,
    )


def _roster(
    name: str, employee_number: str, *, contract_end_date: date,
    department: str = "原料药车间", status: str = "在职",
) -> Employee:
    """不落库的员工档案行：合并只读工号、姓名、部门、状态和「合同期」到期日。"""
    return Employee(
        employee_number=employee_number, name=name, department=department,
        status=status, contract_end_date=contract_end_date,
    )


def _due(name: str, employee_number: str, *, end_date: date, label: str = "第一次签订") -> Any:
    return contract_scheduled.ContractDue(
        employee_number=employee_number, name=name, department="原料药车间",
        end_date=end_date, label=label,
    )


def _content(card: dict[str, Any]) -> str:
    """卡片正文（去掉加粗标记，断言里的份数不被 ** 拆开）。"""
    raw = card["body"]["elements"][0]["content"]
    return str(raw).replace("**", "")


async def _write_kv(db: AsyncSession, key: str, value: str) -> None:
    """在测试事务里写配置：有这一行就改，没有就加（共享库里可能留着真实配置行）。"""
    row = (await db.execute(
        select(SystemSetting).where(SystemSetting.key == key)
    )).scalar_one_or_none()
    if row is None:
        db.add(SystemSetting(key=key, value=value))
    else:
        row.value = value
        row.is_deleted = False
    await db.flush()


async def _read_kv(db: AsyncSession, key: str) -> str | None:
    value = (await db.execute(
        select(SystemSetting.value).where(SystemSetting.key == key)
    )).scalar_one_or_none()
    return str(value) if value is not None else None


async def _configure(
    db: AsyncSession, *, enabled: str = "true", receivers: str = "ou_hr_test", days_ahead: str = "50",
) -> None:
    """写提醒配置，并把「最近一次扫描日期」拨到过去：这一轮一定被当成今天还没跑过。"""
    for key, value in (
        (KEY_ENABLED, enabled), (KEY_OPEN_IDS, receivers),
        (KEY_DAYS_AHEAD, days_ahead), (KEY_LAST_RUN_ON, "2000-01-01"),
    ):
        await _write_kv(db, key, value)


def _use_test_session(monkeypatch: pytest.MonkeyPatch, db: AsyncSession) -> None:
    """定时任务本来自己开会话；这里让它拿到测试事务的这一条，写入随事务回滚。"""

    @asynccontextmanager
    async def _borrow() -> AsyncIterator[AsyncSession]:
        yield db

    monkeypatch.setattr(contract_scheduled, "async_session_factory", _borrow)


def _isolate(monkeypatch: pytest.MonkeyPatch, contract_numbers: set[str], roster_numbers: set[str]) -> None:
    """取数仍走真实查询，但只留本用例造的人：共享库里的真实合同 / 员工不让断言随库存数据漂移。"""
    real_contracts = contract_repo.list_latest_in_service
    real_roster = contract_repo.list_in_service_with_contract_end

    async def _contracts(session: Any) -> list[LaborContract]:
        return [c for c in await real_contracts(session) if c.employee_number in contract_numbers]

    async def _employees(session: Any) -> list[Employee]:
        return [e for e in await real_roster(session) if e.employee_number in roster_numbers]

    monkeypatch.setattr(contract_repo, "list_latest_in_service", _contracts)
    monkeypatch.setattr(contract_repo, "list_in_service_with_contract_end", _employees)


def _capture_cards(monkeypatch: pytest.MonkeyPatch, failing: set[str] = set()) -> list[tuple[str, dict[str, Any]]]:
    """拦下飞书发送，记下（接收人, 卡片）；failing 里的接收人发送时抛异常。"""
    sent: list[tuple[str, dict[str, Any]]] = []

    async def _fake_send(open_id: str, card: dict[str, Any], **_: Any) -> bool:
        if open_id in failing:
            raise RuntimeError("飞书限流")
        sent.append((open_id, card))
        return True

    monkeypatch.setattr(
        "app.platform.integrations.feishu.notification.send_user_card", _fake_send,
    )
    return sent


# ─── 合并两个来源、筛窗口（纯函数）───


def test_pick_reminds_from_employee_archive_when_no_electronic_contract() -> None:
    """没有电子 PDF 劳动合同的员工按员工档案的「合同期」提醒，行里标明到期日出自员工档案。"""
    due = contract_scheduled.pick_expiring(
        [], [_roster("王五", "1003", contract_end_date=TODAY + timedelta(days=20))],
        today=TODAY, days_ahead=50,
    )

    assert [(d.name, d.end_date, d.label) for d in due] == [
        ("王五", TODAY + timedelta(days=20), contract_scheduled.ROSTER_LABEL),
    ]


def test_pick_reports_electronic_contract_when_both_sources_present() -> None:
    """两个来源都有且日期相同时只报一条，按电子合同报（带签订次数），不重复提醒同一个人。"""
    end = TODAY + timedelta(days=20)
    due = contract_scheduled.pick_expiring(
        [_archived("张三", "1001", end_date=end, seq_no=2)],
        [_roster("张三", "1001", contract_end_date=end)],
        today=TODAY, days_ahead=50,
    )

    assert [(d.name, d.end_date, d.label) for d in due] == [("张三", end, "第二次续签")]


@pytest.mark.parametrize(
    ("contract_end", "roster_end", "expected_label"),
    [
        (TODAY + timedelta(days=20), TODAY + timedelta(days=365 * 3), "第一次签订"),
        (TODAY + timedelta(days=365 * 3), TODAY + timedelta(days=20), "roster"),
        (TODAY - timedelta(days=1), TODAY + timedelta(days=20), "roster"),
    ],
)
def test_pick_uses_the_earliest_upcoming_date_across_sources(contract_end: Any, roster_end: Any, expected_label: Any) -> None:
    """两个来源日期不一致时取今天以后最早的那个到期日：宁可早提醒，不能等更晚的那个日期才报。"""
    due = contract_scheduled.pick_expiring(
        [_archived("张三", "1001", end_date=contract_end)],
        [_roster("张三", "1001", contract_end_date=roster_end)],
        today=TODAY, days_ahead=50,
    )

    assert [d.end_date for d in due] == [TODAY + timedelta(days=20)]
    assert due[0].label == (contract_scheduled.ROSTER_LABEL if expected_label == "roster" else expected_label)


def test_pick_ignores_contracts_superseded_by_a_later_one() -> None:
    """已经签了下一份合同的，旧合同到期日再近也不是「当前合同到期」，不提醒。"""
    due = contract_scheduled.pick_expiring(
        [
            _archived("张三", "1001", end_date=TODAY + timedelta(days=20), seq_no=1),
            _archived("张三", "1001", end_date=TODAY + timedelta(days=365 * 6), seq_no=2),
        ],
        [],
        today=TODAY, days_ahead=50,
    )

    assert due == []


def test_pick_skips_open_ended_contract_even_if_employee_archive_has_a_date() -> None:
    """最新一份电子合同是无固定期限的不会再到期；员工档案里没更新的旧到期日不作数。"""
    due = contract_scheduled.pick_expiring(
        [_archived("张三", "1001", end_date=None, seq_no=3)],
        [_roster("张三", "1001", contract_end_date=TODAY + timedelta(days=20))],
        today=TODAY, days_ahead=50,
    )

    assert due == []


def test_pick_window_is_today_through_days_later() -> None:
    """窗口两头都含：今天到期和第 50 天到期的提醒，第 51 天的和昨天已到期的不提醒。"""
    employees = [
        _roster("甲", "2001", contract_end_date=TODAY),
        _roster("乙", "2002", contract_end_date=TODAY + timedelta(days=50)),
        _roster("丙", "2003", contract_end_date=TODAY + timedelta(days=51)),
        _roster("丁", "2004", contract_end_date=TODAY - timedelta(days=1)),
    ]

    due = contract_scheduled.pick_expiring([], employees, today=TODAY, days_ahead=50)

    assert [d.name for d in due] == ["甲", "乙"]


def test_pick_skips_employees_marked_as_departed() -> None:
    """档案状态已是离职的员工不再提醒续签，哪怕员工档案里的合同期马上到期。"""
    due = contract_scheduled.pick_expiring(
        [], [_roster("张三", "1001", contract_end_date=TODAY + timedelta(days=20), status="离职")],
        today=TODAY, days_ahead=50,
    )

    assert due == []


def test_pick_orders_nearest_expiry_first() -> None:
    """到期日从近到远排，最急的排在卡片最前面；同一天到期的按工号排，顺序稳定。"""
    due = contract_scheduled.pick_expiring(
        [_archived("王五", "1003", end_date=TODAY + timedelta(days=20))],
        [
            _roster("李四", "1002", contract_end_date=TODAY + timedelta(days=15)),
            _roster("赵六", "1001", contract_end_date=TODAY + timedelta(days=20)),
        ],
        today=TODAY, days_ahead=50,
    )

    assert [d.name for d in due] == ["李四", "赵六", "王五"]


@pytest.mark.parametrize(
    ("configured", "expected"), [(30, 30), (50, 50), (None, 50), (0, 50), (-5, 50), (366, 50)],
)
def test_window_falls_back_to_fifty_days_when_config_missing_or_unusable(configured: Any, expected: Any) -> None:
    """提前天数没配、或配成 0 / 负数 / 超过一年时按 50 天提醒；配了合理值就用配的。"""
    assert contract_scheduled.effective_days_ahead(configured) == expected


# ─── 提醒频率：每周一、周五 09:10 ───


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 12, 21), True),   # 周一
        (date(2026, 12, 22), False),  # 周二
        (date(2026, 12, 23), False),  # 周三
        (date(2026, 12, 24), False),  # 周四
        (date(2026, 12, 25), True),   # 周五
        (date(2026, 12, 26), False),  # 周六
        (date(2026, 12, 27), False),  # 周日
    ],
)
def test_reminder_days_are_monday_and_friday(day: date, expected: bool) -> None:
    """提醒只在周一、周五发送；周二至周四与周末都不发送。"""
    assert contract_scheduled.is_reminder_day(day) is expected


def test_reminder_task_keeps_daily_0910_trigger_with_weekday_gate() -> None:
    """调度仍每天 09:10 判断触发（周一/周五 09:10 后启动能补跑），是否发送由周几守卫决定。"""
    schedule = contract_scheduled.CONTRACT_REMINDER_TASK.schedule
    assert schedule.strategy is ScheduleStrategy.FIXED_TIME
    assert schedule.time_of_day == "09:10"
    assert contract_scheduled.REMIND_WEEKDAYS == (0, 4)


# ─── 卡片正文（纯函数）───


def test_card_line_carries_person_contract_and_countdown() -> None:
    """卡片每行带姓名、部门、工号、出处（签订次数 / 员工档案合同期）、到期日和剩余天数，HR 不用再翻系统核对。"""
    content = _content(contract_scheduled.contract_card(
        [
            _due("张三", "1001", end_date=TODAY + timedelta(days=50), label="第二次续签"),
            _due("王五", "1003", end_date=TODAY + timedelta(days=20), label=contract_scheduled.ROSTER_LABEL),
        ],
        days_ahead=50, today=TODAY,
    ))

    assert "张三（原料药车间 · 工号 1001 · 第二次续签 · 到期 2027-01-29，剩 50 天）" in content
    assert "王五（原料药车间 · 工号 1003 · 员工档案合同期 · 到期 2026-12-30，剩 20 天）" in content
    assert "2 名" in content and "50 天内到期" in content


def test_card_says_expires_today_instead_of_zero_days() -> None:
    """当天到期的合同写「今天到期」，不能写成「剩 0 天」让人以为还有余量。"""
    content = _content(contract_scheduled.contract_card(
        [_due("张三", "1001", end_date=TODAY)], days_ahead=50, today=TODAY,
    ))

    assert "到期 2026-12-10，今天到期" in content
    assert "剩 0 天" not in content


def test_card_caps_lines_and_reports_the_rest() -> None:
    """到期的人多时只列最急的 60 份（一年 200 多人到期时平均每个窗口约 30 人，上限要留出余量），
    其余报个数：卡片不至于长到没法看，份数也不瞒。"""
    items = [
        _due(f"员工{i:02d}", f"200{i:02d}", end_date=TODAY + timedelta(days=i + 1))
        for i in range(87)
    ]

    content = _content(contract_scheduled.contract_card(items, days_ahead=50, today=TODAY))

    assert "员工00" in content and "员工59" in content
    assert "员工60" not in content
    assert "87 名" in content and "其余 27" in content

    complete = _content(contract_scheduled.contract_card(items[:60], days_ahead=50, today=TODAY))
    assert "60 名" in complete and "其余" not in complete

    # 提前天数可以设成 1–365 任意值，而档案页的「到期」筛选只有固定几档：提示不能让 HR 去找一个页面上没有的档位
    odd_window = _content(contract_scheduled.contract_card(items, days_ahead=10, today=TODAY))
    assert "「10 天内到期」" not in odd_window


# ─── 定时任务（真实配置 / 取数 / 守卫，只打桩飞书发送）───


@pytest.mark.asyncio
async def test_task_reminds_only_latest_contract_of_in_service_employees(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """有电子合同的按档案里最新的一份提醒：已被新合同取代的旧合同、离职人员的合同都不提醒。"""
    today = REMIND_DAY
    soon = today + timedelta(days=20)
    current = await fx.employee(db_session)
    current_contract = await fx.contract(db_session, current, end_date=soon, days=800)

    # 第一份快到期，但已经签了第二份（无固定期限）：不再提醒
    renewed = await fx.employee(db_session)
    renewed_old = await fx.contract(db_session, renewed, end_date=soon, days=800)
    await fx.contract(
        db_session, renewed, seq_no=2, open_ended=True, start_date=today - timedelta(days=5),
    )

    # 离职人员的合同归离职台账，不再提示到期
    departed = await fx.employee(db_session, status="离职")
    departed_contract = await fx.contract(db_session, departed, end_date=soon, days=800)

    await _configure(db_session)
    _use_test_session(monkeypatch, db_session)
    _isolate(
        monkeypatch,
        {current_contract.employee_number, renewed_old.employee_number, departed_contract.employee_number},
        set(),
    )
    sent = _capture_cards(monkeypatch)

    await contract_scheduled.run_contract_reminder(today=REMIND_DAY)

    content = _content(sent[0][1])
    assert current.name in content
    assert renewed.name not in content
    assert departed.name not in content


@pytest.mark.asyncio
async def test_task_reminds_from_employee_archive_when_no_electronic_contract(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """没有电子 PDF 劳动合同的在职员工，按员工档案「合同期」的到期日提醒，并在行里标明出处。"""
    owner = await fx.employee(db_session)
    owner.contract_end_date = REMIND_DAY + timedelta(days=20)
    await db_session.flush()

    await _configure(db_session)
    _use_test_session(monkeypatch, db_session)
    _isolate(monkeypatch, set(), {owner.employee_number})
    sent = _capture_cards(monkeypatch)

    await contract_scheduled.run_contract_reminder(today=REMIND_DAY)

    content = _content(sent[0][1])
    assert f"{owner.name}（" in content
    assert contract_scheduled.ROSTER_LABEL in content


@pytest.mark.asyncio
async def test_task_skips_departed_employees_with_contract_period(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """离职人员不提醒续签：档案状态已是离职的、或已建离职记录（离职办理中）的，都不在内。"""
    soon = REMIND_DAY + timedelta(days=20)
    left = await fx.employee(db_session, status="离职")
    left.contract_end_date = soon
    leaving = await fx.employee(db_session)
    leaving.contract_end_date = soon
    db_session.add(DepartureRecord(
        name=leaving.name, employee_number=leaving.employee_number, department=leaving.department,
        position="专员", offboarding_type="个人原因", offboarding_date=REMIND_DAY,
    ))
    await db_session.flush()

    await _configure(db_session)
    _use_test_session(monkeypatch, db_session)
    _isolate(monkeypatch, set(), {left.employee_number, leaving.employee_number})
    sent = _capture_cards(monkeypatch)

    await contract_scheduled.run_contract_reminder(today=REMIND_DAY)

    assert sent == []


@pytest.mark.asyncio
async def test_task_follows_days_ahead_saved_in_settings(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """设置页把提前天数改成 10 后，第 11 天到期的不再提醒，第 10 天到期的仍提醒。"""
    today = REMIND_DAY
    inside = await fx.employee(db_session)
    inside_contract = await fx.contract(
        db_session, inside, end_date=today + timedelta(days=10), days=800,
    )
    outside = await fx.employee(db_session)
    outside_contract = await fx.contract(
        db_session, outside, end_date=today + timedelta(days=11), days=800,
    )

    await _configure(db_session, days_ahead="10")
    _use_test_session(monkeypatch, db_session)
    _isolate(monkeypatch, {inside_contract.employee_number, outside_contract.employee_number}, set())
    sent = _capture_cards(monkeypatch)

    await contract_scheduled.run_contract_reminder(today=REMIND_DAY)

    content = _content(sent[0][1])
    assert inside.name in content
    assert outside.name not in content


@pytest.mark.asyncio
async def test_task_sends_to_every_receiver_even_if_one_fails(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """卡片发给每一位接收人；其中一人发送失败不影响其余人收到。"""
    owner = await fx.employee(db_session)
    owner_contract = await fx.contract(db_session, owner, end_date=REMIND_DAY + timedelta(days=20), days=800)

    await _configure(db_session, receivers="ou_first,ou_second")
    _use_test_session(monkeypatch, db_session)
    _isolate(monkeypatch, {owner_contract.employee_number}, set())
    sent = _capture_cards(monkeypatch, failing={"ou_first"})

    await contract_scheduled.run_contract_reminder(today=REMIND_DAY)

    assert [open_id for open_id, _ in sent] == ["ou_second"]


@pytest.mark.asyncio
async def test_task_runs_once_a_day_even_if_service_restarts(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """调度器的上次运行时间不跨重启：当天已经提醒过之后再触发（重启补跑）不重发。"""
    owner = await fx.employee(db_session)
    owner_contract = await fx.contract(db_session, owner, end_date=REMIND_DAY + timedelta(days=20), days=800)

    await _configure(db_session)
    _use_test_session(monkeypatch, db_session)
    _isolate(monkeypatch, {owner_contract.employee_number}, set())
    sent = _capture_cards(monkeypatch)

    await contract_scheduled.run_contract_reminder(today=REMIND_DAY)
    assert len(sent) == 1
    assert await _read_kv(db_session, KEY_LAST_RUN_ON) == REMIND_DAY.isoformat()

    await contract_scheduled.run_contract_reminder(today=REMIND_DAY)
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_task_writes_the_run_record_on_its_first_run(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """上线后第一次运行时「最近一次扫描日期」这一行还不存在：要能新建出来，之后的同日守卫才拦得住重发。"""
    owner = await fx.employee(db_session)
    owner_contract = await fx.contract(db_session, owner, end_date=REMIND_DAY + timedelta(days=20), days=800)

    await _configure(db_session)
    # 共享库里可能留着真实运行写出的那一行：在测试事务里物理删掉，这一轮一定走「新建」
    await db_session.execute(delete(SystemSetting).where(SystemSetting.key == KEY_LAST_RUN_ON))
    await db_session.flush()
    _use_test_session(monkeypatch, db_session)
    _isolate(monkeypatch, {owner_contract.employee_number}, set())
    sent = _capture_cards(monkeypatch)

    await contract_scheduled.run_contract_reminder(today=REMIND_DAY)

    assert await _read_kv(db_session, KEY_LAST_RUN_ON) == REMIND_DAY.isoformat()
    await contract_scheduled.run_contract_reminder(today=REMIND_DAY)
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_task_sends_nothing_when_disabled(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """设置页停用后，窗口内有到期合同、也配了接收人，都不发送。"""
    owner = await fx.employee(db_session)
    owner_contract = await fx.contract(db_session, owner, end_date=REMIND_DAY + timedelta(days=20), days=800)

    await _configure(db_session, enabled="false")
    _use_test_session(monkeypatch, db_session)
    _isolate(monkeypatch, {owner_contract.employee_number}, set())
    sent = _capture_cards(monkeypatch)

    await contract_scheduled.run_contract_reminder(today=REMIND_DAY)

    assert sent == []


@pytest.mark.asyncio
async def test_task_sends_nothing_without_receivers(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """接收人留空时不推送；这一轮仍算今天跑过，之后配好接收人也不会因为服务重启突然补发。"""
    owner = await fx.employee(db_session)
    owner_contract = await fx.contract(db_session, owner, end_date=REMIND_DAY + timedelta(days=20), days=800)

    await _configure(db_session, receivers="")
    _use_test_session(monkeypatch, db_session)
    _isolate(monkeypatch, {owner_contract.employee_number}, set())
    sent = _capture_cards(monkeypatch)

    await contract_scheduled.run_contract_reminder(today=REMIND_DAY)

    assert sent == []
    assert await _read_kv(db_session, KEY_LAST_RUN_ON) == REMIND_DAY.isoformat()


@pytest.mark.asyncio
async def test_task_sends_no_card_when_nothing_expires(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """窗口内没有到期合同（两个来源都没有）时不发空卡片。"""
    await _configure(db_session)
    _use_test_session(monkeypatch, db_session)
    _isolate(monkeypatch, set(), set())
    sent = _capture_cards(monkeypatch)

    await contract_scheduled.run_contract_reminder(today=REMIND_DAY)

    assert sent == []


@pytest.mark.asyncio
async def test_task_skips_non_reminder_weekdays_until_friday(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """周二被调度器触发时不发卡片、也不写 last_run_on；到周五仍能正常发出本轮提醒。"""
    owner = await fx.employee(db_session)
    owner_contract = await fx.contract(
        db_session, owner, end_date=REMIND_DAY + timedelta(days=20), days=800,
    )

    await _configure(db_session)
    _use_test_session(monkeypatch, db_session)
    _isolate(monkeypatch, {owner_contract.employee_number}, set())
    sent = _capture_cards(monkeypatch)

    tuesday = REMIND_DAY + timedelta(days=1)
    await contract_scheduled.run_contract_reminder(today=tuesday)
    assert sent == []
    assert await _read_kv(db_session, KEY_LAST_RUN_ON) == "2000-01-01"

    friday = REMIND_DAY + timedelta(days=4)
    await contract_scheduled.run_contract_reminder(today=friday)
    assert len(sent) == 1
    assert await _read_kv(db_session, KEY_LAST_RUN_ON) == friday.isoformat()
