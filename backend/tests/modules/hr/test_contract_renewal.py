"""劳动合同续签流程与合同状态 — 业务规则测试。

覆盖：合同状态的四种取值与筛选（电子合同行、员工档案合同期行）、发起续签的拦截条件、
HR 手动标记终止、撤销、部门负责人的卡片回调（同意 / 不续签 / 他人点击 / 重复点击 /
员工已离职）、表态后的通知、录入新合同自动收尾、并发写入不覆盖彼此。飞书发送、账号解析
全部打桩，绝不外呼、不给真人发卡。
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.labor_contract import renewal, service
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.models import ContractRenewal
from app.modules.hr.models import DepartureRecord, Employee, HrDepartment, SystemSetting
from app.modules.hr.service import probation_notify
from app.platform.identity.models import User
from tests.conftest import _test_session_factory
from tests.modules.hr import labor_contract_fixtures as fx

API = fx.API

# HR 接收人复用劳动合同到期提醒的接收人键
KEY_HR_OPEN_IDS = "hr_reminder.contract_expiry.open_ids"
LEADER_NAME = "李经理"
LEADER_OPEN_ID = "ou_leader"
EMPLOYEE_OPEN_ID = "ou_employee"
HR_OPEN_IDS = ("ou_hr_a", "ou_hr_b")
LEADER_ACCOUNTS = {LEADER_NAME: LEADER_OPEN_ID}


# ─── 造数据 ───


def _dept() -> str:
    """每个用例自己的部门名：共享库里的真实数据和别的用例都不该混进断言。"""
    return f"续签测试部{uuid4().hex[:6]}"


async def _department(db: AsyncSession, *, name: str, manager: str | None) -> None:
    """部门管理里的一条部门；manager 是手工选的负责人姓名。"""
    db.add(HrDepartment(
        name=name, code=f"RN{uuid4().hex[:8].upper()}", department_manager_name=manager,
    ))
    await db.flush()


async def _roster_employee(
    db: AsyncSession, *, department: str, end_date: date | None,
    open_id: str | None = EMPLOYEE_OPEN_ID,
) -> Employee:
    """只在员工档案里登记了合同期的员工（台账上是「员工档案合同期」行）。"""
    owner = await fx.employee(db, department=department)
    owner.contract_start_date = end_date - timedelta(days=365 * 3) if end_date else None
    owner.contract_end_date = end_date
    owner.feishu_open_id = open_id
    await db.flush()
    return owner


async def _set_hr_receivers(db: AsyncSession, value: str = ",".join(HR_OPEN_IDS)) -> None:
    """在测试事务里写 HR 接收人：有这一行就改（共享库里可能留着真实配置行），没有就加。"""
    row = (await db.execute(
        select(SystemSetting).where(SystemSetting.key == KEY_HR_OPEN_IDS)
    )).scalar_one_or_none()
    if row is None:
        db.add(SystemSetting(key=KEY_HR_OPEN_IDS, value=value))
    else:
        row.value = value
        row.is_deleted = False
    await db.flush()


async def _record(
    db: AsyncSession, employee: Employee, *, status: str, end_date: date,
) -> ContractRenewal:
    """直接造一条续签记录：流程细节由别的用例覆盖，这里只看它对合同状态的影响。"""
    row = ContractRenewal(
        employee_number=employee.employee_number, name=employee.name,
        department=employee.department, position=employee.position,
        current_end_date=end_date, status=status,
    )
    db.add(row)
    await db.flush()
    return row


async def _ready_employee(
    db: AsyncSession, *, end_date: date, manager: str | None = LEADER_NAME,
    open_id: str | None = EMPLOYEE_OPEN_ID,
) -> tuple[str, Employee]:
    """一个可以发起续签的员工：所在部门有负责人、HR 接收人已配置。返回 (部门名, 员工)。"""
    department = _dept()
    await _department(db, name=department, manager=manager)
    await _set_hr_receivers(db)
    employee = await _roster_employee(db, department=department, end_date=end_date, open_id=open_id)
    return department, employee


async def _get(db: AsyncSession, record_id: UUID | str) -> ContractRenewal:
    """按 id 取续签记录；取不到直接让用例失败。"""
    row = await repo.get_renewal(db, UUID(str(record_id)))
    assert row is not None, "续签记录应该存在"
    return row


async def _records_of(db: AsyncSession, employee_number: str) -> dict[str, str]:
    """某员工全部续签记录 {id: 状态}。"""
    rows = (await db.execute(
        select(ContractRenewal.id, ContractRenewal.status).where(
            ContractRenewal.employee_number == employee_number,
        )
    )).all()
    return {str(row.id): row.status for row in rows}


async def _rows(client: AsyncClient, department: str, **params: Any) -> tuple[list[dict[str, Any]], int]:
    """台账里某个部门的行（带附加筛选参数），以及合并后的总数。"""
    res = await client.get(
        f"{API}/labor-contracts", params={"department": department, "page_size": 100, **params},
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    return payload["data"], payload["meta"]["total"]


def _numbers(rows: list[dict[str, Any]]) -> set[str]:
    return {r["employee_number"] for r in rows}


def _one(rows: list[dict[str, Any]], employee: Employee) -> dict[str, Any]:
    """某员工在台账里的那一行（历史合同行不算，只取 id 为空或签订次数最高的那份）。"""
    hits = [r for r in rows if r["employee_number"] == employee.employee_number]
    assert hits, "这位员工应该在台账里"
    return hits[0] if len(hits) == 1 else max(hits, key=lambda r: r["seq_no"] or 0)


# ─── 飞书打桩 ───


class _Cards:
    """记下打桩期间发出的（接收人, 卡片）；可指定哪些接收人发不出去、哪些返回失败。"""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.failing: set[str] = set()
        self.results: dict[str, bool] = {}

    def to(self, open_id: str) -> list[dict[str, Any]]:
        return [card for target, card in self.sent if target == open_id]

    def targets(self) -> set[str]:
        return {target for target, _ in self.sent}


def _stub_feishu(
    monkeypatch: pytest.MonkeyPatch, *, open_ids: dict[str, str] | None = None,
) -> _Cards:
    """飞书全部打桩：按姓名解析账号查 open_ids 表，通讯录为空，发卡只记录不外发。"""
    cards = _Cards()

    async def _lookup(name: str) -> str | None:
        return (open_ids or {}).get(name)

    async def _send(open_id: str, card: dict[str, Any], **_: Any) -> bool:
        if open_id in cards.failing:
            raise RuntimeError("飞书限流")
        cards.sent.append((open_id, card))
        return cards.results.get(open_id, True)

    monkeypatch.setattr("app.modules.hr.feishu_review_service._lookup_open_id", _lookup)
    monkeypatch.setattr(
        "app.platform.integrations.feishu.contact.get_all_users", AsyncMock(return_value=[]),
    )
    monkeypatch.setattr("app.platform.integrations.feishu.notification.send_user_card", _send)
    probation_notify._contact_dir_cache.update(at=0.0, by_no={}, by_name={})
    return cards


def _text(card: dict[str, Any]) -> str:
    """卡片里的全部文字（去掉加粗标记，断言里的句子不被 ** 拆开）。"""
    parts = [card["header"]["title"]["content"]]
    for element in card["body"]["elements"]:
        if element["tag"] == "markdown":
            parts.append(element["content"].replace("**", ""))
        elif element["tag"] == "button":
            parts.append(element["text"]["content"])
    return "\n".join(parts)


def _buttons(card: dict[str, Any]) -> list[dict[str, Any]]:
    return [e for e in card["body"]["elements"] if e["tag"] == "button"]


async def _initiate(client: AsyncClient, employee_number: str) -> dict[str, Any]:
    """发起续签并返回记录（接口形态）。"""
    res = await client.post(
        f"{API}/labor-contracts/renewals", json={"employee_number": employee_number},
    )
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()["data"]
    return data


def _use_test_session(monkeypatch: pytest.MonkeyPatch, db: AsyncSession) -> None:
    """卡片回调本来自己开会话；这里让它拿到测试事务的这一条，写入随事务回滚。"""

    @asynccontextmanager
    async def _borrow() -> AsyncIterator[AsyncSession]:
        yield db

    monkeypatch.setattr(renewal, "async_session_factory", _borrow)


def _decision(record_id: UUID | str, decision: str, *, open_id: str = LEADER_OPEN_ID) -> dict[str, Any]:
    """平台分发给 handler 的 payload 形态：按钮 value + 平台附加的点击人。"""
    return {
        "action": renewal.CARD_ACTION, "renewal_id": str(record_id),
        "decision": decision, "_open_id": open_id,
    }


def _as_department_scope(monkeypatch: pytest.MonkeyPatch, test_user: User, department: str) -> None:
    """把测试用户改成部门数据范围（非 HR）。"""
    test_user.department = department
    monkeypatch.setattr(
        "app.platform.permission.repository.PermissionRepository.get_effective_data_scope",
        AsyncMock(return_value="department"),
    )


def _add_departure(db: AsyncSession, employee: Employee) -> None:
    db.add(DepartureRecord(
        name=employee.name, employee_number=employee.employee_number, department=employee.department,
        position="专员", offboarding_type="个人原因", offboarding_date=date.today(),
    ))


# ─── 合同状态 ───


@pytest.mark.asyncio
async def test_contract_status_covers_four_states(client: AsyncClient, db_session: AsyncSession) -> None:
    """合同状态按「续签记录 > 到期日」现算：续签中 / 终止 / 未续签 / 正常都能在列表里读出来，
    电子合同行和员工档案合同期行一个口径；历史合同行不带状态，详情与列表一致。"""
    department = _dept()
    today = date.today()
    normal = await _roster_employee(db_session, department=department, end_date=today + timedelta(days=200))
    unrenewed = await _roster_employee(db_session, department=department, end_date=today - timedelta(days=1))
    renewing = await _roster_employee(db_session, department=department, end_date=today + timedelta(days=30))
    await _record(db_session, renewing, status=ContractRenewal.STATUS_PENDING, end_date=today + timedelta(days=30))
    declined = await _roster_employee(db_session, department=department, end_date=today + timedelta(days=30))
    await _record(db_session, declined, status=ContractRenewal.STATUS_DECLINED, end_date=today + timedelta(days=30))
    terminated_owner = await fx.employee(db_session, department=department)
    await fx.contract(db_session, terminated_owner, end_date=today + timedelta(days=30))
    await _record(db_session, terminated_owner, status=ContractRenewal.STATUS_TERMINATED, end_date=today + timedelta(days=30))
    open_ended_owner = await fx.employee(db_session, department=department)
    open_ended = await fx.contract(db_session, open_ended_owner, open_ended=True)
    history_owner = await fx.employee(db_session, department=department)
    older = await fx.contract(
        db_session, history_owner, seq_no=1,
        start_date=today - timedelta(days=400), end_date=today - timedelta(days=35),
    )
    await fx.contract(
        db_session, history_owner, seq_no=2,
        start_date=today - timedelta(days=30), end_date=today + timedelta(days=330),
    )

    rows, total = await _rows(client, department)

    assert total == 8
    assert _one(rows, normal)["contract_status"] == "normal"
    assert _one(rows, normal)["contract_status_label"] == "正常"
    assert _one(rows, normal)["renewal"] is None
    assert _one(rows, unrenewed)["contract_status"] == "unrenewed"
    assert _one(rows, unrenewed)["contract_status_label"] == "未续签"
    assert _one(rows, renewing)["contract_status"] == "renewing"
    assert _one(rows, renewing)["renewal"]["status"] == "pending"
    assert _one(rows, declined)["contract_status"] == "terminated"
    assert _one(rows, declined)["renewal"]["status"] == "declined"
    assert _one(rows, terminated_owner)["contract_status"] == "terminated"
    assert _one(rows, open_ended_owner)["contract_status"] == "normal"
    assert _one(rows, history_owner)["contract_status"] == "normal"

    older_row = next(
        r for r in rows
        if r["employee_number"] == history_owner.employee_number and r["seq_no"] == 1
    )
    assert older_row["is_latest"] is False
    assert older_row["contract_status"] is None
    assert older_row["contract_status_label"] is None

    res = await client.get(f"{API}/labor-contracts/{open_ended.id}")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["contract_status"] == "normal"
    res = await client.get(f"{API}/labor-contracts/{older.id}")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["contract_status"] is None


@pytest.mark.asyncio
async def test_contract_status_filter_combines_with_other_filters(
    client: AsyncClient, db_session: AsyncSession, test_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """状态筛选只出每位员工最新的一份，总数按合并后的行算，可以和部门、到期筛选叠加；
    状态带着续签的决定，部门范围的人不能按它筛、列表里也看不到。"""
    today = date.today()
    dept_a, dept_b = _dept(), _dept()
    normal = await _roster_employee(db_session, department=dept_a, end_date=today + timedelta(days=200))
    soon = await _roster_employee(db_session, department=dept_a, end_date=today + timedelta(days=20))
    renewing = await _roster_employee(db_session, department=dept_a, end_date=today + timedelta(days=40))
    await _record(db_session, renewing, status=ContractRenewal.STATUS_AGREED, end_date=today + timedelta(days=40))
    unrenewed = await _roster_employee(db_session, department=dept_a, end_date=today - timedelta(days=1))
    history_owner = await fx.employee(db_session, department=dept_a)
    await fx.contract(
        db_session, history_owner, seq_no=1,
        start_date=today - timedelta(days=400), end_date=today - timedelta(days=35),
    )
    await fx.contract(
        db_session, history_owner, seq_no=2,
        start_date=today - timedelta(days=30), end_date=today + timedelta(days=40),
    )
    await _record(db_session, history_owner, status=ContractRenewal.STATUS_PENDING, end_date=today + timedelta(days=40))
    renewing_b = await _roster_employee(db_session, department=dept_b, end_date=today + timedelta(days=40))
    await _record(db_session, renewing_b, status=ContractRenewal.STATUS_PENDING, end_date=today + timedelta(days=40))

    rows, total = await _rows(client, dept_a, status="renewing")
    # 有两份合同的员工只出最新的一份（工号是随机的，不比顺序）
    assert sorted((r["employee_number"], r["seq_no"]) for r in rows) == sorted([
        (history_owner.employee_number, 2), (renewing.employee_number, None),
    ])
    assert total == 2

    rows, _ = await _rows(client, dept_b, status="renewing")
    assert _numbers(rows) == {renewing_b.employee_number}

    rows, total = await _rows(client, dept_a, status="normal", expiring_days=30)
    assert _numbers(rows) == {soon.employee_number}
    assert total == 1

    rows, total = await _rows(client, dept_a, status="normal")
    assert _numbers(rows) == {normal.employee_number, soon.employee_number}
    assert total == 2

    rows, _ = await _rows(client, dept_a, status="unrenewed")
    assert _numbers(rows) == {unrenewed.employee_number}

    res = await client.get(f"{API}/labor-contracts", params={"status": "unknown"})
    assert res.status_code == 422, res.text

    # 部门数据范围：看不到状态，也不能按状态筛
    _as_department_scope(monkeypatch, test_user, dept_a)
    res = await client.get(f"{API}/labor-contracts", params={"status": "renewing"})
    assert res.status_code == 403, res.text
    res = await client.get(f"{API}/labor-contracts", params={"department": dept_a})
    assert res.status_code == 200, res.text
    assert res.json()["data"]
    for row in res.json()["data"]:
        assert row["contract_status"] is None
        assert row["renewal"] is None
        assert row["can_renew"] is False


@pytest.mark.asyncio
async def test_read_only_hr_gets_no_renewal_actions(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """全量数据范围但只有「查看劳动合同」权限的人：读得到合同状态，拿不到续签操作。"""
    department = _dept()
    employee = await fx.employee(db_session, department=department)
    contract = await fx.contract(
        db_session, employee, end_date=date.today() + timedelta(days=20),
    )

    from tests.modules.hr.conftest import _ALL_HR_PERMS

    async def _read_only(_user_id: str, _db: object) -> set[str]:
        return _ALL_HR_PERMS - {"hr:contract:manage"}

    monkeypatch.setattr("app.platform.permission.deps.get_user_permissions", _read_only)

    rows, _ = await _rows(client, department)
    row = _one(rows, employee)
    assert row["contract_status"] == "normal"
    assert row["can_renew"] is False
    res = await client.get(f"{API}/labor-contracts/{contract.id}")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["can_renew"] is False


# ─── 发起续签 ───


@pytest.mark.asyncio
async def test_initiate_notifies_leader_and_marks_renewing(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HR 发起续签：确认卡片私发给部门负责人，带「同意续签 / 不续签」两个按钮；记录为待确认，
    台账上这位员工变成「续签中」；按员工档案合同期也能发起。"""
    end = date.today() + timedelta(days=30)
    department, employee = await _ready_employee(db_session, end_date=end)
    cards = _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)

    res = await client.post(
        f"{API}/labor-contracts/renewals", json={"employee_number": employee.employee_number},
    )

    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["message"] == f"已通知部门负责人 {LEADER_NAME} 确认"
    record = payload["data"]
    assert record["status"] == "pending"
    assert record["status_label"] == "待负责人确认"
    assert record["leader_name"] == LEADER_NAME
    assert record["employee_reachable"] is True
    assert record["current_end_date"] == end.isoformat()

    # 只发了负责人这一张；按钮回传的数据能定位到这条记录
    assert cards.targets() == {LEADER_OPEN_ID}
    card = cards.to(LEADER_OPEN_ID)[0]
    assert card["schema"] == "2.0"
    assert card["header"]["title"]["content"] == "劳动合同续签确认"
    text = _text(card)
    assert employee.name in text
    assert department in text
    assert str(end) in text
    assert "剩 30 天" in text
    agree, decline = _buttons(card)
    assert agree["text"]["content"] == "同意续签"
    assert decline["text"]["content"] == "不续签"
    for button, decision in ((agree, "agree"), (decline, "decline")):
        assert button["behaviors"] == [{"type": "callback", "value": {
            "action": renewal.CARD_ACTION, "renewal_id": record["id"], "decision": decision,
        }}]

    rows, _ = await _rows(client, department)
    row = _one(rows, employee)
    assert row["contract_status"] == "renewing"
    assert row["renewal"]["status"] == "pending"
    assert row["can_renew"] is True


@pytest.mark.asyncio
async def test_initiate_saves_record_before_sending_leader_card(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发起续签先把记录写进当前事务，再发负责人卡片：发卡时卡片对应的记录已存在。"""
    end = date.today() + timedelta(days=30)
    _, employee = await _ready_employee(db_session, end_date=end)
    _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    seen: list[bool] = []

    async def _checking_send(open_id: str, card: dict[str, Any], **_: Any) -> bool:
        record = await repo.open_renewal_for_employee(db_session, employee.employee_number)
        seen.append(record is not None)
        return True

    monkeypatch.setattr(
        "app.platform.integrations.feishu.notification.send_user_card", _checking_send,
    )

    res = await client.post(
        f"{API}/labor-contracts/renewals", json={"employee_number": employee.employee_number},
    )

    assert res.status_code == 200, res.text
    assert seen == [True]


@pytest.mark.asyncio
async def test_initiate_conflict_returns_readable_error_without_card(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发起时恰好有人先写入了一条未结束的续签（预检查没看到）：唯一约束拦下，报可读错误、不发卡。"""
    end = date.today() + timedelta(days=30)
    _, employee = await _ready_employee(db_session, end_date=end)
    existing = await _record(
        db_session, employee, status=ContractRenewal.STATUS_PENDING, end_date=end,
    )
    cards = _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    # 模拟并发：预检查那一刻还看不到对方刚写入的记录
    monkeypatch.setattr(repo, "open_renewal_for_employee", AsyncMock(return_value=None))

    res = await client.post(
        f"{API}/labor-contracts/renewals", json={"employee_number": employee.employee_number},
    )

    assert res.status_code == 400, res.text
    assert "进行中的续签" in res.json()["message"]
    assert cards.sent == []
    assert (await _get(db_session, existing.id)).status == "pending"


@pytest.mark.asyncio
async def test_initiate_is_blocked_when_leader_or_hr_receivers_unavailable(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """部门没选负责人、负责人的飞书账号解析不到、HR 接收人没配置：三种情况都发不出卡，
    接口拦下并说明去哪里配，不留记录。"""
    end = date.today() + timedelta(days=30)
    no_manager_dept, no_manager = await _ready_employee(db_session, end_date=end, manager=None)
    unresolvable_dept, unresolvable = await _ready_employee(db_session, end_date=end)
    cards = _stub_feishu(monkeypatch, open_ids={})  # 负责人姓名解析不到账号

    res = await client.post(f"{API}/labor-contracts/renewals", json={"employee_number": no_manager.employee_number})
    assert res.status_code == 400, res.text
    assert "还没设置负责人" in res.json()["message"]
    assert "部门管理" in res.json()["message"]

    res = await client.post(f"{API}/labor-contracts/renewals", json={"employee_number": unresolvable.employee_number})
    assert res.status_code == 400, res.text
    assert "没有可用的飞书账号" in res.json()["message"]

    await _set_hr_receivers(db_session, value="")
    _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    res = await client.post(f"{API}/labor-contracts/renewals", json={"employee_number": unresolvable.employee_number})
    assert res.status_code == 400, res.text
    assert "还没配置 HR 接收人" in res.json()["message"]

    assert cards.sent == []
    assert await _records_of(db_session, no_manager.employee_number) == {}
    assert await _records_of(db_session, unresolvable.employee_number) == {}
    rows, _ = await _rows(client, no_manager_dept)
    assert _one(rows, no_manager)["contract_status"] == "normal"
    rows, _ = await _rows(client, unresolvable_dept)
    assert _one(rows, unresolvable)["contract_status"] == "normal"


@pytest.mark.asyncio
async def test_initiate_is_blocked_for_open_ended_departed_or_duplicate(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """最新一份是无固定期限、员工已离职、已有进行中的续签：都不能再发起。"""
    end = date.today() + timedelta(days=30)
    department, pending_employee = await _ready_employee(db_session, end_date=end)
    cards = _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    open_ended_owner = await fx.employee(db_session, department=department)
    await fx.contract(db_session, open_ended_owner, open_ended=True)
    departed = await _roster_employee(db_session, department=department, end_date=end)
    _add_departure(db_session, departed)

    res = await client.post(f"{API}/labor-contracts/renewals", json={"employee_number": open_ended_owner.employee_number})
    assert res.status_code == 400, res.text
    assert "无固定期限" in res.json()["message"]

    await _initiate(client, pending_employee.employee_number)
    res = await client.post(f"{API}/labor-contracts/renewals", json={"employee_number": pending_employee.employee_number})
    assert res.status_code == 400, res.text
    assert "已有进行中的续签" in res.json()["message"]
    assert len(cards.sent) == 1

    res = await client.post(f"{API}/labor-contracts/renewals", json={"employee_number": departed.employee_number})
    assert res.status_code == 400, res.text
    assert "已离职" in res.json()["message"]

    res = await client.post(f"{API}/labor-contracts/renewals", json={"employee_number": "no-such-number"})
    assert res.status_code == 404, res.text
    assert len(cards.sent) == 1


@pytest.mark.asyncio
async def test_initiate_after_termination_withdraws_the_terminated_record(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """已经标记终止的员工再发起续签：旧的终止记录撤销，一人仍只有一条未结束的记录，
    状态回到「续签中」。"""
    end = date.today() + timedelta(days=30)
    department, employee = await _ready_employee(db_session, end_date=end)
    _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    await _initiate(client, employee.employee_number)
    res = await client.post(f"{API}/labor-contracts/terminations", json={"employee_number": employee.employee_number})
    assert res.status_code == 200, res.text
    rows, _ = await _rows(client, department)
    assert _one(rows, employee)["contract_status"] == "terminated"

    renewed = await _initiate(client, employee.employee_number)

    records = await _records_of(db_session, employee.employee_number)
    assert sorted(records.values()) == ["cancelled", "cancelled", "pending"]
    assert records[renewed["id"]] == "pending"
    open_record = await repo.open_renewal_for_employee(db_session, employee.employee_number)
    assert open_record is not None and str(open_record.id) == renewed["id"]
    rows, _ = await _rows(client, department)
    assert _one(rows, employee)["contract_status"] == "renewing"


@pytest.mark.asyncio
async def test_initiate_leaves_no_record_when_leader_card_fails(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """确认卡片没发出去就不落记录：否则台账显示「续签中」而负责人根本没收到卡。"""
    end = date.today() + timedelta(days=30)
    department, employee = await _ready_employee(db_session, end_date=end)
    cards = _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    cards.results[LEADER_OPEN_ID] = False

    res = await client.post(f"{API}/labor-contracts/renewals", json={"employee_number": employee.employee_number})

    assert res.status_code == 400, res.text
    assert "发送失败" in res.json()["message"]
    assert await _records_of(db_session, employee.employee_number) == {}
    rows, _ = await _rows(client, department)
    assert _one(rows, employee)["contract_status"] == "normal"


@pytest.mark.asyncio
async def test_renewal_writes_are_limited_to_hr(
    client: AsyncClient, db_session: AsyncSession, test_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """发起、标记终止、撤销都只对 HR（全量数据范围）开放：部门范围的人拿到 403，数据不变。"""
    end = date.today() + timedelta(days=30)
    department, employee = await _ready_employee(db_session, end_date=end)
    cards = _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    record = await _initiate(client, employee.employee_number)

    _as_department_scope(monkeypatch, test_user, department)
    for path, body in (
        ("renewals", {"employee_number": employee.employee_number}),
        ("terminations", {"employee_number": employee.employee_number}),
        (f"renewals/{record['id']}/cancel", None),
    ):
        res = await client.post(f"{API}/labor-contracts/{path}", json=body)
        assert res.status_code == 403, (path, res.text)
    assert len(cards.sent) == 1
    assert (await _get(db_session, record["id"])).status == "pending"


@pytest.mark.asyncio
async def test_initiate_without_employee_feishu_account_warns_hr(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """员工本人没找到飞书账号也照样发起：提示 HR 负责人同意后要线下通知本人。"""
    end = date.today() + timedelta(days=30)
    _, employee = await _ready_employee(db_session, end_date=end, open_id=None)
    _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)

    res = await client.post(f"{API}/labor-contracts/renewals", json={"employee_number": employee.employee_number})

    assert res.status_code == 200, res.text
    payload = res.json()
    assert "没找到员工的飞书账号" in payload["message"]
    assert payload["data"]["employee_reachable"] is False
    assert (await _get(db_session, payload["data"]["id"])).employee_open_id is None


# ─── 标记终止 / 撤销 ───


@pytest.mark.asyncio
async def test_terminate_marks_terminated_and_withdraws_in_flight_renewal(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HR 手动标记终止：合同状态变「终止」，进行中的续签一并撤销，整个过程不发卡；
    无固定期限的合同没有到期日可终止。"""
    end = date.today() + timedelta(days=30)
    department, employee = await _ready_employee(db_session, end_date=end)
    cards = _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    pending = await _initiate(client, employee.employee_number)
    sent_before = len(cards.sent)

    res = await client.post(f"{API}/labor-contracts/terminations", json={"employee_number": employee.employee_number})

    assert res.status_code == 200, res.text
    assert res.json()["data"]["status"] == "terminated"
    assert len(cards.sent) == sent_before
    rows, _ = await _rows(client, department)
    row = _one(rows, employee)
    assert row["contract_status"] == "terminated"
    assert row["contract_status_label"] == "终止"
    assert row["renewal"]["status"] == "terminated"
    assert (await _get(db_session, pending["id"])).status == "cancelled"

    res = await client.post(f"{API}/labor-contracts/terminations", json={"employee_number": employee.employee_number})
    assert res.status_code == 400, res.text
    assert "已标记终止" in res.json()["message"]

    open_ended_owner = await fx.employee(db_session, department=department)
    await fx.contract(db_session, open_ended_owner, open_ended=True)
    res = await client.post(f"{API}/labor-contracts/terminations", json={"employee_number": open_ended_owner.employee_number})
    assert res.status_code == 400, res.text
    assert "无固定期限" in res.json()["message"]


@pytest.mark.asyncio
async def test_cancel_returns_status_to_dates(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """撤销未结束的记录后，合同状态回到按到期日现算；已结束的记录不能再撤销，不存在的返回 404。"""
    end = date.today() - timedelta(days=1)
    department, employee = await _ready_employee(db_session, end_date=end)
    _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    record = await _initiate(client, employee.employee_number)
    rows, _ = await _rows(client, department)
    assert _one(rows, employee)["contract_status"] == "renewing"

    res = await client.post(f"{API}/labor-contracts/renewals/{record['id']}/cancel")

    assert res.status_code == 200, res.text
    assert res.json()["data"]["status"] == "cancelled"
    rows, _ = await _rows(client, department)
    assert _one(rows, employee)["contract_status"] == "unrenewed"
    assert _one(rows, employee)["renewal"] is None

    res = await client.post(f"{API}/labor-contracts/renewals/{record['id']}/cancel")
    assert res.status_code == 400, res.text
    assert "已经结束" in res.json()["message"]

    res = await client.post(f"{API}/labor-contracts/renewals/{uuid4()}/cancel")
    assert res.status_code == 404, res.text


# ─── 负责人卡片回调 ───


@pytest.mark.asyncio
async def test_leader_agreement_records_decision_then_notifies_employee_and_hr(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """负责人本人点「同意续签」：回调只落库并返回 toast + 结果卡片，把发卡交给后台任务；
    任务先通知员工本人、再通知 HR 接收人（卡片上写明员工已通知），记录变为已同意。"""
    end = date.today() + timedelta(days=30)
    department, employee = await _ready_employee(db_session, end_date=end)
    cards = _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    record = await _initiate(client, employee.employee_number)
    record_id = UUID(record["id"])
    cards.sent.clear()
    scheduled: list[UUID] = []
    monkeypatch.setattr(renewal, "_schedule_notify", scheduled.append)
    _use_test_session(monkeypatch, db_session)

    result = await renewal.handle_decision(_decision(record_id, "agree"), "u")

    assert scheduled == [record_id]
    assert result is not None
    assert result["toast"]["type"] == "success"
    card = result["card"]
    assert card["type"] == "raw"
    assert card["data"]["header"]["template"] == "green"
    assert "同意" in _text(card["data"])
    assert _buttons(card["data"]) == []
    # 回调里不发 HR 卡、员工卡
    assert cards.sent == []
    row = await _get(db_session, record_id)
    assert row.status == "agreed"
    assert row.leader_decision == "agree"
    assert row.leader_decided_at is not None
    assert row.decision_source == "leader"

    await renewal.notify_after_decision(record_id)

    employee_cards = cards.to(EMPLOYEE_OPEN_ID)
    assert len(employee_cards) == 1
    assert employee_cards[0]["header"]["title"]["content"] == "劳动合同续签通知"
    assert "到人事部签订续签合同" in _text(employee_cards[0])
    for open_id in HR_OPEN_IDS:
        assert "已通知员工本人" in _text(cards.to(open_id)[0])
    assert cards.targets() == {EMPLOYEE_OPEN_ID, *HR_OPEN_IDS}
    assert (await _get(db_session, record_id)).employee_notified is True
    rows, _ = await _rows(client, department)
    assert _one(rows, employee)["contract_status"] == "renewing"


@pytest.mark.asyncio
async def test_leader_decline_notifies_hr_only(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """负责人点「不续签」：员工本人不发卡，只告诉 HR 接收人；合同状态变「终止」。"""
    end = date.today() + timedelta(days=30)
    department, employee = await _ready_employee(db_session, end_date=end)
    cards = _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    record = await _initiate(client, employee.employee_number)
    _use_test_session(monkeypatch, db_session)
    monkeypatch.setattr(renewal, "_schedule_notify", lambda _id: None)

    result = await renewal.handle_decision(_decision(UUID(record["id"]), "decline"), "u")

    assert result is not None
    assert "不续签" in _text(result["card"]["data"])
    rows, _ = await _rows(client, department)
    assert _one(rows, employee)["contract_status"] == "terminated"

    cards.sent.clear()
    await renewal.notify_after_decision(UUID(record["id"]))

    assert cards.targets() == set(HR_OPEN_IDS)
    assert "负责人选择不续签" in cards.to(HR_OPEN_IDS[0])[0]["header"]["title"]["content"]
    row = await _get(db_session, record["id"])
    assert row.status == "declined"
    assert row.employee_notified is False


@pytest.mark.asyncio
async def test_decision_ignores_other_clickers_and_repeats(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """不是收到卡片的负责人本人点，卡片不变、只提示；同一条重复点只提示「已处理」；
    记录已撤销、找不到、数据残缺时都给出明确提示且不改状态。"""
    end = date.today() + timedelta(days=30)
    _, employee = await _ready_employee(db_session, end_date=end)
    _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    record = await _initiate(client, employee.employee_number)
    record_id = UUID(record["id"])
    _use_test_session(monkeypatch, db_session)
    monkeypatch.setattr(renewal, "_schedule_notify", lambda _id: None)

    result = await renewal.handle_decision(_decision(record_id, "agree", open_id="ou_stranger"), "u")

    assert result is not None
    assert result["toast"]["type"] == "error"
    assert "本人确认" in result["toast"]["content"]
    assert "card" not in result
    assert (await _get(db_session, record_id)).status == "pending"

    await renewal.handle_decision(_decision(record_id, "agree"), "u")
    result = await renewal.handle_decision(_decision(record_id, "agree"), "u")

    assert result is not None
    assert result["toast"]["type"] == "info"
    assert "已经处理过" in result["toast"]["content"]
    assert "同意" in _text(result["card"]["data"])

    # 另一条被 HR 撤销的记录：负责人再来点，卡片说明已撤销
    other_end = date.today() + timedelta(days=25)
    _, other = await _ready_employee(db_session, end_date=other_end)
    other_record = await _initiate(client, other.employee_number)
    res = await client.post(f"{API}/labor-contracts/renewals/{other_record['id']}/cancel")
    assert res.status_code == 200, res.text
    result = await renewal.handle_decision(_decision(UUID(other_record["id"]), "agree"), "u")
    assert result is not None
    assert "已撤销" in _text(result["card"]["data"])

    result = await renewal.handle_decision(_decision(uuid4(), "agree"), "u")
    assert result is not None
    assert result["toast"]["type"] == "error"
    assert "找不到" in result["toast"]["content"]

    result = await renewal.handle_decision({"action": renewal.CARD_ACTION, "_open_id": LEADER_OPEN_ID}, "u")
    assert result is not None
    assert "卡片数据缺失" in result["toast"]["content"]


@pytest.mark.asyncio
async def test_decision_rejects_missing_clicker_identity(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """卡片回调没有带点击人飞书 ID 时，不能当成负责人本人来确认。"""
    end = date.today() + timedelta(days=30)
    _, employee = await _ready_employee(db_session, end_date=end)
    _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    record = await _initiate(client, employee.employee_number)
    record_id = UUID(record["id"])
    _use_test_session(monkeypatch, db_session)
    monkeypatch.setattr(renewal, "_schedule_notify", lambda _id: None)

    result = await renewal.handle_decision(_decision(record_id, "agree", open_id=""), "u")

    assert result is not None
    assert result["toast"]["type"] == "error"
    assert "本人确认" in result["toast"]["content"]
    assert (await _get(db_session, record_id)).status == "pending"


@pytest.mark.asyncio
async def test_decision_does_not_overwrite_concurrent_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """负责人点同意时若 HR 已把记录撤销，回调要看到撤销后的状态，不能再写回已同意。"""
    record = ContractRenewal(
        id=uuid4(),
        employee_number=f"RN{uuid4().hex[:8].upper()}",
        name="并发测试",
        department="测试部",
        current_end_date=date.today() + timedelta(days=30),
        status=ContractRenewal.STATUS_PENDING,
        leader_name=LEADER_NAME,
        leader_open_id=LEADER_OPEN_ID,
    )
    async with _test_session_factory() as seed:
        seed.add(record)
        await seed.commit()

    monkeypatch.setattr(renewal, "async_session_factory", _test_session_factory)
    monkeypatch.setattr(renewal, "_schedule_notify", lambda _id: None)
    reached = asyncio.Event()
    original_get = repo.get_renewal

    async def _mark_reached(db: AsyncSession, renewal_id: UUID, **kwargs: Any) -> ContractRenewal | None:
        reached.set()
        return await original_get(db, renewal_id, **kwargs)

    monkeypatch.setattr(repo, "get_renewal", _mark_reached)
    try:
        async with _test_session_factory() as holder:
            locked = (await holder.execute(
                select(ContractRenewal)
                .where(ContractRenewal.id == record.id)
                .with_for_update()
            )).scalar_one()
            task = asyncio.create_task(
                renewal.handle_decision(_decision(record.id, "agree"), "u"),
            )
            await asyncio.wait_for(reached.wait(), timeout=5)
            # 等回调发出取记录的查询（修复后它会等在这把行锁上）
            await asyncio.sleep(0.2)
            locked.status = ContractRenewal.STATUS_CANCELLED
            await holder.commit()
            result = await asyncio.wait_for(task, timeout=5)

        assert result is not None
        assert result["toast"]["type"] == "info"
        assert "已经处理过" in result["toast"]["content"]
        async with _test_session_factory() as check:
            fresh = await check.get(ContractRenewal, record.id)
            assert fresh is not None and fresh.status == "cancelled"
    finally:
        async with _test_session_factory() as cleanup:
            await cleanup.execute(delete(ContractRenewal).where(ContractRenewal.id == record.id))
            await cleanup.commit()


@pytest.mark.asyncio
async def test_decision_is_voided_when_employee_has_left(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """负责人点按钮时员工已离职：续签作废（记录撤销），提示并原地更新卡片说明原因。"""
    end = date.today() + timedelta(days=30)
    _, employee = await _ready_employee(db_session, end_date=end)
    _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    record = await _initiate(client, employee.employee_number)
    _use_test_session(monkeypatch, db_session)
    monkeypatch.setattr(renewal, "_schedule_notify", lambda _id: None)
    _add_departure(db_session, employee)
    await db_session.flush()

    result = await renewal.handle_decision(_decision(UUID(record["id"]), "agree"), "u")

    assert result is not None
    assert result["toast"]["type"] == "error"
    assert "已离职" in result["toast"]["content"]
    assert "已离职" in _text(result["card"]["data"])
    row = await _get(db_session, record["id"])
    assert row.status == "cancelled"
    assert row.leader_decided_at is None


@pytest.mark.asyncio
async def test_notify_tells_hr_when_employee_cannot_be_reached(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """员工没找到飞书账号、或通知没发出去：HR 卡片上如实写明要线下通知本人；
    记录已不在等表态后的状态上（如被撤销）就不再发卡。"""
    end = date.today() + timedelta(days=30)
    _, no_account = await _ready_employee(db_session, end_date=end, open_id=None)
    _, unreachable = await _ready_employee(db_session, end_date=end)
    _, withdrawn = await _ready_employee(db_session, end_date=end)
    cards = _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    no_account_record = await _initiate(client, no_account.employee_number)
    unreachable_record = await _initiate(client, unreachable.employee_number)
    withdrawn_record = await _initiate(client, withdrawn.employee_number)
    _use_test_session(monkeypatch, db_session)
    monkeypatch.setattr(renewal, "_schedule_notify", lambda _id: None)

    await renewal.handle_decision(_decision(UUID(no_account_record["id"]), "agree"), "u")
    cards.sent.clear()
    await renewal.notify_after_decision(UUID(no_account_record["id"]))
    assert cards.targets() == set(HR_OPEN_IDS)
    assert "没找到员工本人的飞书账号" in _text(cards.to(HR_OPEN_IDS[0])[0])

    await renewal.handle_decision(_decision(UUID(unreachable_record["id"]), "agree"), "u")
    cards.sent.clear()
    cards.failing.add(EMPLOYEE_OPEN_ID)
    await renewal.notify_after_decision(UUID(unreachable_record["id"]))
    assert cards.targets() == set(HR_OPEN_IDS)
    assert "没发出去" in _text(cards.to(HR_OPEN_IDS[0])[0])
    assert (await _get(db_session, unreachable_record["id"])).employee_notified is False

    # 同意之后被 HR 撤销：不再发卡
    await renewal.handle_decision(_decision(UUID(withdrawn_record["id"]), "agree"), "u")
    res = await client.post(f"{API}/labor-contracts/renewals/{withdrawn_record['id']}/cancel")
    assert res.status_code == 200, res.text
    cards.sent.clear()
    await renewal.notify_after_decision(UUID(withdrawn_record["id"]))
    assert cards.sent == []


def test_register_feishu_callbacks_wires_decision_handler() -> None:
    """启动接线把负责人的确认按钮接到卡片回调处理器。"""
    from app.platform.integrations.feishu.event_handler import _CARD_ACTION_HANDLERS

    _CARD_ACTION_HANDLERS.pop(renewal.CARD_ACTION, None)  # 允许重复执行（如测试重跑）
    renewal.register_feishu_callbacks()

    assert _CARD_ACTION_HANDLERS.get(renewal.CARD_ACTION) is renewal.handle_decision


# ─── 录入新合同自动收尾 ───


@pytest.mark.asyncio
async def test_recording_new_contract_completes_open_renewal(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """续签后录入到期日更晚的新合同（或无固定期限）：未结束的续签记录收尾为已续签并指向新合同，
    合同状态回到「正常」；手动终止之后又签了的也一样收尾。"""
    end = date.today() + timedelta(days=30)
    department, employee = await _ready_employee(db_session, end_date=end)
    _, other = await _ready_employee(db_session, end_date=end)
    _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    record = await _initiate(client, employee.employee_number)

    new_contract = await service.create_contract(
        db_session, employee_number=employee.employee_number,
        start_date=end + timedelta(days=1), end_date=end + timedelta(days=365 * 3),
    )

    row = await _get(db_session, record["id"])
    assert row.status == "completed"
    assert row.renewed_contract_id == new_contract.id
    assert await repo.open_renewal_for_employee(db_session, employee.employee_number) is None
    rows, _ = await _rows(client, department)
    assert _one(rows, employee)["contract_status"] == "normal"
    assert _one(rows, employee)["renewal"] is None

    await _initiate(client, other.employee_number)
    res = await client.post(f"{API}/labor-contracts/terminations", json={"employee_number": other.employee_number})
    assert res.status_code == 200, res.text
    terminated_id = UUID(res.json()["data"]["id"])
    open_ended = await service.create_contract(
        db_session, employee_number=other.employee_number,
        start_date=end + timedelta(days=1), end_date=None,
    )
    row = await _get(db_session, terminated_id)
    assert row.status == "completed"
    assert row.renewed_contract_id == open_ended.id


@pytest.mark.asyncio
async def test_importing_older_contract_keeps_renewal_open(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """批量导入历史扫描件（到期日比记录里的早）不算续签完成：续签记录保持进行中。"""
    end = date.today() + timedelta(days=30)
    _, employee = await _ready_employee(db_session, end_date=end)
    _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    record = await _initiate(client, employee.employee_number)

    await service.create_contract(
        db_session, employee_number=employee.employee_number,
        start_date=end - timedelta(days=365 * 3 + 30), end_date=end - timedelta(days=30),
    )

    row = await _get(db_session, record["id"])
    assert row.status == "pending"
    assert row.renewed_contract_id is None


@pytest.mark.asyncio
async def test_extending_end_date_by_edit_completes_renewal(
    client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """有人直接把最新合同的到期日改晚、没另录一份：续签同样算办完。"""
    end = date.today() + timedelta(days=30)
    _, employee = await _ready_employee(db_session, end_date=end)
    _stub_feishu(monkeypatch, open_ids=LEADER_ACCOUNTS)
    contract = await fx.contract(db_session, employee, end_date=end)
    record = await _initiate(client, employee.employee_number)

    await service.update_contract(
        db_session, contract, seq_no=contract.seq_no, start_date=contract.start_date,
        end_date=end + timedelta(days=365 * 3), sign_date=None, position=None, remark=None,
    )

    row = await _get(db_session, record["id"])
    assert row.status == "completed"
    assert row.renewed_contract_id == contract.id


# ─── 卡片文案 ───


def test_cards_state_expiry_countdown_and_next_step() -> None:
    """三张卡片和结果卡片：到期日与剩余天数（今天到期、已过期各有说法），员工被指引到人事部签
    纸质合同且不让人去系统里办事（系统只有公司电脑能访问），HR 卡片如实写明员工通知的结果。"""
    today = date(2026, 12, 15)

    def record(end: date, status: str = ContractRenewal.STATUS_PENDING, **overrides: Any) -> ContractRenewal:
        fields: dict[str, Any] = {
            "id": uuid4(), "employee_number": "100001", "name": "张三", "department": "原料药车间",
            "position": "操作工", "current_end_date": end, "status": status,
            "leader_name": LEADER_NAME, "leader_open_id": LEADER_OPEN_ID,
            "employee_open_id": EMPLOYEE_OPEN_ID,
        }
        fields.update(overrides)
        return ContractRenewal(**fields)

    future = record(today + timedelta(days=20))
    assert "张三（原料药车间 · 操作工 · 工号 100001）的第二次续签的合同将于 2027-01-04 到期（剩 20 天）" in _text(
        renewal.leader_card(future, seq_label="第二次续签", today=today),
    )
    assert "的劳动合同今天（2026-12-15）到期" in _text(
        renewal.leader_card(record(today), seq_label=None, today=today),
    )

    employee_text = _text(renewal.employee_card(future, today=today))
    assert "张三，您好" in employee_text
    assert "将于 2027-01-04 到期（剩 20 天），部门负责人已同意续签" in employee_text
    assert "到人事部签订续签合同" in employee_text
    assert "系统" not in employee_text
    assert "已于 2026-12-12 到期" in _text(renewal.employee_card(record(today - timedelta(days=3)), today=today))

    agreed = record(future.current_end_date, ContractRenewal.STATUS_AGREED, employee_notified=True)
    hr_text = _text(renewal.hr_card(agreed, today=today))
    assert "原料药车间负责人 李经理 已同意" in hr_text
    assert "已通知员工本人" in hr_text
    assert "录入新合同" in hr_text
    assert "没找到员工本人的飞书账号" in _text(renewal.hr_card(
        record(future.current_end_date, ContractRenewal.STATUS_AGREED, employee_open_id=None), today=today,
    ))
    assert "没发出去" in _text(renewal.hr_card(
        record(future.current_end_date, ContractRenewal.STATUS_AGREED, employee_notified=False), today=today,
    ))
    decline_text = _text(renewal.hr_card(
        record(future.current_end_date, ContractRenewal.STATUS_DECLINED), today=today,
    ))
    assert "选择不续签" in decline_text
    assert "员工本人没有收到通知" in decline_text

    decided = renewal.decided_card(record(
        future.current_end_date, ContractRenewal.STATUS_AGREED,
        leader_decided_at=datetime(2026, 12, 15, 10, 30, tzinfo=UTC),
    ))
    assert decided["header"]["template"] == "green"
    assert _buttons(decided) == []
    # 库里读回来是 UTC 瞬时值，给人看的时间换成应用时区
    assert "处理时间：2026-12-15 18:30" in _text(decided)
    assert "无需再处理" in _text(renewal.decided_card(
        record(future.current_end_date, ContractRenewal.STATUS_CANCELLED),
    ))
