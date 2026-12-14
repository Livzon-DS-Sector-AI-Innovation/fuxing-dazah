"""离职管理定时任务（app/modules/hr/offboarding/scheduled.py）— 业务规则测试。

覆盖：审批结果轮询（run_approval_sync：状态机推进、单条失败隔离、整轮失败跳过本轮、
到期挂起的清退交接自动发起）、发起时限提醒（run_lead_reminder：到期/提前期窗口、
已有进行中办理不提醒、接收人与部门负责人各收一张卡、停用/无接收人不发）、
清退到期催办（run_clearance_due_reminder：离职日前 2 天窗口、非催办阶段不发、
停用不发）、接收人解析（_department_manager_open_ids：负责人姓名→open_id，解析不到跳过）。

纯函数 pick_* 与卡片构造已在 test_offboarding_case.py 覆盖，这里不重复。
定时任务直接调函数；session factory 换成借出测试事务（写入随回滚消失）；
飞书审批实例接口、飞书卡片发送、姓名→open_id 解析全部 mock，绝不外呼。
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import Employee, HrDepartment, SystemSetting
from app.modules.hr.offboarding import approval
from app.modules.hr.offboarding import repository as ob_repository
from app.modules.hr.offboarding import scheduled as ob_scheduled
from app.modules.hr.offboarding.models import OffboardingCase
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import make_employee

FEISHU_DEFINITION = {
    "approval_name": "清退交接", "status": "ACTIVE",
    "form": [{"id": "w1", "type": "input", "name": "姓名"}],
    "node_list": [{"node_id": "node_1", "need_approver": True}],
}


@pytest.fixture(autouse=True)
def _rollback_only_session(monkeypatch: pytest.MonkeyPatch, db_session: AsyncSession) -> None:
    """提醒任务 mark_ran 在自管会话里会 commit；测试借出的是回滚式会话。

    把 commit 换成 flush：KV 在事务内可见（同测二连跑能验证守卫），又不把测试数据提交进共享库。
    """
    from unittest.mock import AsyncMock

    async def _flush() -> None:
        await db_session.flush()

    monkeypatch.setattr(db_session, "commit", AsyncMock(side_effect=_flush))



@pytest.fixture(autouse=True)
def sent_cards(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """拦截全部外呼：卡片发送记下（接收人, 卡片）；姓名解析打桩；审批实例接口默认禁止。"""
    sent: list[tuple[str, dict[str, Any]]] = []

    async def _capture(open_id: str, card: dict[str, Any] | None = None, **_kwargs: object) -> bool:
        if card is not None:
            sent.append((open_id, card))
        return True

    async def _fake_lookup(name: str) -> str | None:
        return {"负责人甲": "ou_manager_a", "负责人乙": "ou_manager_b"}.get(name)

    async def _forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("测试中禁止访问真实飞书审批接口，请按用例打桩")

    monkeypatch.setattr("app.platform.integrations.feishu.notification.send_user_card", _capture)
    monkeypatch.setattr(ob_scheduled, "_lookup_open_id", _fake_lookup)
    monkeypatch.setattr("app.modules.hr.title_review.notify._lookup_open_id", _fake_lookup)
    monkeypatch.setattr(approval, "get_instance", _forbidden)
    monkeypatch.setattr(approval, "create_instance", _forbidden)
    return sent


def _borrow_test_session(monkeypatch: pytest.MonkeyPatch, db: AsyncSession) -> None:
    """定时任务本来自己开会话；借出测试事务，写入随事务回滚，绝不落共享库。"""

    @asynccontextmanager
    async def _borrow() -> AsyncIterator[AsyncSession]:
        yield db

    monkeypatch.setattr(ob_scheduled, "async_session_factory", _borrow)


async def _write_kv(db: AsyncSession, key: str, value: str) -> None:
    """在测试事务里写提醒配置（回滚后不影响共享库的真实配置）。"""
    row = (await db.execute(
        select(SystemSetting).where(SystemSetting.key == key)
    )).scalar_one_or_none()
    if row is None:
        db.add(SystemSetting(key=key, value=value))
    else:
        row.value, row.is_deleted = value, False
    await db.flush()


async def _configure(db: AsyncSession, reminder: str, *, enabled: str = "true", receivers: str = "ou_hr") -> None:
    await _write_kv(db, f"hr_reminder.{reminder}.enabled", enabled)
    await _write_kv(db, f"hr_reminder.{reminder}.open_ids", receivers)


async def _make_case(db: AsyncSession, employee: Employee, *, status: str, offboarding_date: date) -> OffboardingCase:
    """直接造一张办结单（不经 service 状态机，专注定时任务的扫描口径）。"""
    case = OffboardingCase(
        case_no=f"LB-TEST-{uuid4().hex[:8].upper()}", employee_id=employee.id,
        employee_number=employee.employee_number, name=employee.name,
        department=employee.department, offboarding_date=offboarding_date, status=status,
    )
    db.add(case)
    await db.flush()
    return case


async def _due_employee(db: AsyncSession, *, days_ahead: int) -> Employee:
    """已定离职日的在职员工（make_employee 经真实 service 建档，再补离职日期）。"""
    employee = await make_employee(db, department=_rand("时限部"))
    employee.departure_date = date.today() + timedelta(days=days_ahead)
    await db.flush()
    return employee


def _only_own_employees(monkeypatch: pytest.MonkeyPatch, employee_numbers: set[str]) -> None:
    """扫描仍走真实查询，只留本用例造的人：共享库里的真实离职日程不让断言随库存漂移。"""
    real = ob_repository.list_employees_with_departure_date

    async def _filtered(db: AsyncSession) -> list[Employee]:
        return [e for e in await real(db) if e.employee_number in employee_numbers]

    monkeypatch.setattr(ob_repository, "list_employees_with_departure_date", _filtered)


def _only_own_cases(monkeypatch: pytest.MonkeyPatch, case_ids: set[Any]) -> None:
    """催办扫描仍走真实查询，只留本用例造的办结单。"""
    real = ob_repository.list_cases_in_statuses

    async def _filtered(db: AsyncSession, statuses: tuple[str, ...]) -> list[OffboardingCase]:
        return [c for c in await real(db, statuses) if c.id in case_ids]

    monkeypatch.setattr(ob_repository, "list_cases_in_statuses", _filtered)


def _only_own_deferred(monkeypatch: pytest.MonkeyPatch, case_ids: set[Any]) -> None:
    """挂起清退的自动发起只针对本用例的单：共享库里真实的挂起单不让测试碰（即使随事务回滚）。"""
    real = ob_repository.list_deferred_clearance

    async def _filtered(db: AsyncSession, *, today: date) -> list[OffboardingCase]:
        return [c for c in await real(db, today=today) if c.id in case_ids]

    monkeypatch.setattr(ob_repository, "list_deferred_clearance", _filtered)


# ═══════════════════
# 审批结果轮询
# ═══════════════════


def _instance_reader(monkeypatch: pytest.MonkeyPatch, outcomes: dict[str, object]) -> None:
    """按实例码给出飞书实例结果；没准备的码一律 PENDING（共享库里的真实单不动）。"""
    async def _by_code(instance_code: str, **_kwargs: object) -> dict[str, Any]:
        outcome = outcomes.get(instance_code, "PENDING")
        if isinstance(outcome, Exception):
            raise outcome
        return {"status": outcome, "form": []}

    monkeypatch.setattr(approval, "get_instance", _by_code)


async def test_approval_sync_advances_cases_and_launches_due_clearance(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """轮询推进状态机：离职审批通过的推到清退阶段；到建议发起日的挂起清退交接自动发起。"""
    from tests.modules.hr.test_offboarding_case import _set_settings

    leaving = await make_employee(db_session, department=_rand("轮询部"))
    due_employee = await make_employee(db_session, department=_rand("轮询部"))
    approving_case = await _make_case(
        db_session, leaving, status=OffboardingCase.STATUS_APPROVING,
        offboarding_date=date.today() + timedelta(days=30),
    )
    approving_case.resignation_instance_code = "INST-R-1"
    deferred_case = await _make_case(
        db_session, due_employee, status=OffboardingCase.STATUS_CLEARING,
        offboarding_date=date.today(),  # 已到建议发起日（离职日前 2 天）
    )
    deferred_case.clearance_pending = True
    await _set_settings(db_session, **{"hr_offboarding.clearance_approval_code_staff": "CODE-C"})
    created: list[str] = []

    async def _fake_create(approval_code: str, *, uuid: str, **_kwargs: object) -> str:
        created.append(uuid)
        return f"INST-C-{len(created)}"

    monkeypatch.setattr(approval, "load_definition", AsyncMock(return_value=FEISHU_DEFINITION))
    monkeypatch.setattr(approval, "resolve_approver_open_id", AsyncMock(return_value="ou_approver"))
    monkeypatch.setattr(approval, "create_instance", _fake_create)
    _instance_reader(monkeypatch, {"INST-R-1": "APPROVED"})
    _only_own_deferred(monkeypatch, {deferred_case.id})
    _borrow_test_session(monkeypatch, db_session)

    await ob_scheduled.run_approval_sync()

    refreshed = (await db_session.execute(
        select(OffboardingCase).where(OffboardingCase.id.in_([approving_case.id, deferred_case.id]))
    )).scalars().all()
    by_id = {case.id: case for case in refreshed}
    assert by_id[approving_case.id].status == OffboardingCase.STATUS_CLEARING
    assert by_id[approving_case.id].resignation_finished_at is not None
    assert by_id[deferred_case.id].clearance_pending is False
    assert by_id[deferred_case.id].clearance_instance_code  # 挂起的清退交接已发起
    assert created == [f"ob-clearance-{deferred_case.id}-1"]


async def test_approval_sync_isolates_single_failure(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """单条回写失败只影响该单：抛异常的原样留在审批中（下轮重试），其余单照常推进。"""
    first = await make_employee(db_session, department=_rand("隔离部"))
    second = await make_employee(db_session, department=_rand("隔离部"))
    case_a = await _make_case(
        db_session, first, status=OffboardingCase.STATUS_APPROVING,
        offboarding_date=date.today() + timedelta(days=20),
    )
    case_a.resignation_instance_code = "INST-FAIL"
    case_b = await _make_case(
        db_session, second, status=OffboardingCase.STATUS_APPROVING,
        offboarding_date=date.today() + timedelta(days=20),
    )
    case_b.resignation_instance_code = "INST-OK"
    _instance_reader(monkeypatch, {"INST-FAIL": RuntimeError("feishu down"), "INST-OK": "APPROVED"})
    _borrow_test_session(monkeypatch, db_session)

    await ob_scheduled.run_approval_sync()  # 不抛异常

    case_a_row = await db_session.get(OffboardingCase, case_a.id)
    case_b_row = await db_session.get(OffboardingCase, case_b.id)
    assert case_a_row is not None and case_b_row is not None
    assert case_a_row.status == OffboardingCase.STATUS_APPROVING
    assert case_b_row.status == OffboardingCase.STATUS_CLEARING


async def test_approval_sync_survives_pipeline_failure(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """整轮失败（轮询本身抛异常）：本轮跳过、不炸调度器、不再接着发起清退交接；下一轮照常重试。"""
    boom = AsyncMock(side_effect=RuntimeError("db unavailable"))
    launch = AsyncMock(return_value=0)
    monkeypatch.setattr(approval, "sync_pending_results", boom)
    monkeypatch.setattr(approval, "initiate_deferred_clearance", launch)
    _borrow_test_session(monkeypatch, db_session)

    await ob_scheduled.run_approval_sync()  # 异常被吞掉，本轮跳过

    boom.assert_awaited_once()
    launch.assert_not_awaited()  # 轮询失败后同一轮里不再继续发起清退交接

    # 下一轮恢复：轮询与到期清退发起都照常执行
    recovered = AsyncMock(return_value={})
    monkeypatch.setattr(approval, "sync_pending_results", recovered)
    await ob_scheduled.run_approval_sync()

    recovered.assert_awaited_once()
    launch.assert_awaited_once()


# ═══════════════════
# 发起时限提醒
# ═══════════════════


async def test_lead_reminder_sends_to_hr_and_department_manager(db_session: AsyncSession, sent_cards: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch) -> None:
    """临近/超过应发起时限的员工：HR 配置的接收人收到名单卡，员工所在部门的负责人追加收到同卡。"""
    employee = await _due_employee(db_session, days_ahead=10)  # 转正员工应提前 30 天发起：已超期
    db_session.add(HrDepartment(
        name=employee.department, code=_rand("DEPT"), department_manager_name="负责人甲",
    ))
    await db_session.flush()
    await _configure(db_session, "offboarding_lead", receivers="ou_hr_a")
    _only_own_employees(monkeypatch, {employee.employee_number})
    _borrow_test_session(monkeypatch, db_session)

    await ob_scheduled.run_lead_reminder()

    assert {open_id for open_id, _ in sent_cards} == {"ou_hr_a", "ou_manager_a"}
    card = sent_cards[0][1]
    assert employee.name in card["body"]["elements"][0]["content"]
    assert "已超期" in card["body"]["elements"][0]["content"]  # 超期天数如实展示


async def test_lead_reminder_window_and_active_case_rules(db_session: AsyncSession, sent_cards: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch) -> None:
    """不在提醒窗口（离应发起日还早）或已有进行中办理单的员工：不发提醒。"""
    early = await _due_employee(db_session, days_ahead=60)  # 60 > 30+7：还早
    in_progress = await _due_employee(db_session, days_ahead=5)
    await _make_case(
        db_session, in_progress, status=OffboardingCase.STATUS_APPROVING,
        offboarding_date=date.today() + timedelta(days=5),
    )  # 已有进行中办理：真实 active_case_employee_numbers 查询把它排除
    await _configure(db_session, "offboarding_lead")
    _only_own_employees(monkeypatch, {early.employee_number, in_progress.employee_number})
    _borrow_test_session(monkeypatch, db_session)

    await ob_scheduled.run_lead_reminder()
    assert sent_cards == []


async def test_lead_reminder_disabled_sends_nothing(db_session: AsyncSession, sent_cards: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch) -> None:
    """提醒停用（hr_reminder.offboarding_lead.enabled=false）：有人该提醒也不推送。"""
    employee = await _due_employee(db_session, days_ahead=10)
    await _configure(db_session, "offboarding_lead", enabled="false")
    _only_own_employees(monkeypatch, {employee.employee_number})
    _borrow_test_session(monkeypatch, db_session)

    await ob_scheduled.run_lead_reminder()
    assert sent_cards == []


async def test_lead_reminder_without_receivers_sends_nothing(db_session: AsyncSession, sent_cards: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch) -> None:
    """没配置接收人：按设计只记日志不推送（部门负责人也不会被单独打扰）。"""
    employee = await _due_employee(db_session, days_ahead=10)
    db_session.add(HrDepartment(
        name=employee.department, code=_rand("DEPT"), department_manager_name="负责人甲",
    ))
    await db_session.flush()
    await _configure(db_session, "offboarding_lead", receivers="")
    _only_own_employees(monkeypatch, {employee.employee_number})
    _borrow_test_session(monkeypatch, db_session)

    await ob_scheduled.run_lead_reminder()
    assert sent_cards == []


# ═══════════════════
# 清退到期催办
# ═══════════════════


async def test_clearance_reminder_urges_cases_within_two_days(db_session: AsyncSession, sent_cards: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch) -> None:
    """离职日前 2 天内仍停在审批/清退阶段的办结单被催办；窗口外（还剩 10 天）与
    已过清退阶段（证明送达中）的不催。"""
    urgent = await make_employee(db_session, department=_rand("催办部"))
    later = await make_employee(db_session, department=_rand("催办部"))
    past_stage = await make_employee(db_session, department=_rand("催办部"))
    case_urgent = await _make_case(
        db_session, urgent, status=OffboardingCase.STATUS_CLEARING, offboarding_date=date.today(),
    )
    case_later = await _make_case(
        db_session, later, status=OffboardingCase.STATUS_CLEARING,
        offboarding_date=date.today() + timedelta(days=10),
    )
    case_past = await _make_case(
        db_session, past_stage, status=OffboardingCase.STATUS_DELIVERING, offboarding_date=date.today(),
    )
    await _configure(db_session, "offboarding_clearance_due", receivers="ou_hr_c")
    _only_own_cases(monkeypatch, {case_urgent.id, case_later.id, case_past.id})
    _borrow_test_session(monkeypatch, db_session)

    await ob_scheduled.run_clearance_due_reminder()

    assert {open_id for open_id, _ in sent_cards} == {"ou_hr_c"}
    content = sent_cards[0][1]["body"]["elements"][0]["content"]
    assert urgent.name in content and "今天就是离职日" in content


async def test_clearance_reminder_disabled_sends_nothing(db_session: AsyncSession, sent_cards: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch) -> None:
    """催办停用：窗口内有单也不推送。"""
    employee = await make_employee(db_session, department=_rand("催办部"))
    case = await _make_case(
        db_session, employee, status=OffboardingCase.STATUS_APPROVING, offboarding_date=date.today(),
    )
    await _configure(db_session, "offboarding_clearance_due", enabled="false")
    _only_own_cases(monkeypatch, {case.id})
    _borrow_test_session(monkeypatch, db_session)

    await ob_scheduled.run_clearance_due_reminder()
    assert sent_cards == []


# ═══════════════════
# 接收人解析
# ═══════════════════


async def test_department_manager_open_ids_resolves_and_skips_unresolved(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """部门负责人兜底：配置了负责人的部门按姓名解析成 open_id（同名只发一张）；
    姓名解析不到的负责人跳过；没填负责人的部门不参与；空部门集合直接返回空。"""
    dept_a, dept_b, dept_c = _rand("解析部A"), _rand("解析部B"), _rand("解析部C")
    db_session.add_all([
        HrDepartment(name=dept_a, code=_rand("DEPT"), department_manager_name="负责人甲"),
        HrDepartment(name=dept_b, code=_rand("DEPT"), department_manager_name="负责人乙"),
        HrDepartment(name=dept_c, code=_rand("DEPT"), department_manager_name="负责人丙"),  # 查无此人
        HrDepartment(name=_rand("解析部D"), code=_rand("DEPT")),  # 没填负责人
    ])
    await db_session.flush()

    open_ids = await ob_scheduled._department_manager_open_ids(db_session, {dept_a, dept_b, dept_c})
    assert open_ids == {"ou_manager_a", "ou_manager_b"}

    assert await ob_scheduled._department_manager_open_ids(db_session, set()) == set()


async def test_reminders_run_once_a_day_across_restart(
    db_session: AsyncSession, sent_cards: list[tuple[str, dict[str, Any]]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """时限提醒与清退催办同一天第二轮（服务重启后的调度器补跑）不重发。

    业务目标：FIXED_TIME 的 last_run 是进程内存，白天发版重启后任务会立即补跑；
    此前没有当日 KV 守卫，HR 与部门负责人每次发版都再收一轮重复卡片。
    """
    employee = await _due_employee(db_session, days_ahead=10)  # 超期：第一轮就会发卡
    db_session.add(HrDepartment(
        name=employee.department, code=_rand("DEPT"), department_manager_name="负责人乙",
    ))
    case = await _make_case(
        db_session, employee, status=OffboardingCase.STATUS_APPROVING,
        offboarding_date=date.today() + timedelta(days=1),  # 距离职日 ≤2 天：清退催办命中
    )
    await _configure(db_session, "offboarding_lead")
    await _configure(db_session, "offboarding_clearance_due")
    _only_own_employees(monkeypatch, {employee.employee_number})
    _borrow_test_session(monkeypatch, db_session)

    await ob_scheduled.run_lead_reminder()
    await ob_scheduled.run_clearance_due_reminder()
    first_round = len(sent_cards)
    assert first_round >= 2  # 时限提醒 + 催办各至少一张

    await ob_scheduled.run_lead_reminder()  # 重启补跑场景：同日第二轮
    await ob_scheduled.run_clearance_due_reminder()
    assert len(sent_cards) == first_round  # 一张都不重发

    from sqlalchemy import select as _select

    values = dict((await db_session.execute(
        _select(SystemSetting.key, SystemSetting.value).where(
            SystemSetting.key.in_([
                "hr_reminder.offboarding_lead.last_run_on",
                "hr_reminder.offboarding_clearance_due.last_run_on",
            ])
        )
    )).all())
    assert set(values.values()) == {date.today().isoformat()}
    assert case.case_no  # sanity：用例数据就位
