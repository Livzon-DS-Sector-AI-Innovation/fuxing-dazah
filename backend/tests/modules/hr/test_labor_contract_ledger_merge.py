"""劳动合同台账合并员工档案合同期。

历史存量里有些员工没有电子合同，只在员工档案里登记了合同期。台账把这类员工作为
「员工档案合同期」只读行列出来，按员工去重：有电子合同的员工不再出档案行。
"""

from datetime import date, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import DepartureRecord, Employee
from app.platform.identity.models import User
from tests.modules.hr import labor_contract_fixtures as fx

API = fx.API


async def _roster_employee(
    db: AsyncSession,
    *,
    department: str,
    contract_end_date: date | None,
    contract_start_date: date | None = None,
    status: str = "在职",
) -> Employee:
    """造一个只在员工档案里登记合同期的员工。"""
    owner = await fx.employee(db, department=department, status=status)
    owner.contract_start_date = contract_start_date
    owner.contract_end_date = contract_end_date
    await db.flush()
    return owner


def _unique_department() -> str:
    return f"合并测试部{uuid4().hex[:6]}"


@pytest.mark.asyncio
async def test_ledger_lists_roster_contract_when_no_electronic_contract(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    """只有员工档案合同期的在职员工出现在台账，作为只读的来源行并标注来源。"""
    department = _unique_department()
    end = date.today() + timedelta(days=20)
    owner = await _roster_employee(
        db_session, department=department, contract_end_date=end,
        contract_start_date=date(2023, 1, 1),
    )

    res = await client.get(f"{API}/labor-contracts", params={"keyword": owner.employee_number})
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["meta"]["total"] == 1
    rows = payload["data"]
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] is None
    assert row["source"] == "employee_archive"
    assert row["source_label"] == "员工档案合同期"
    assert row["seq_label"] == "员工档案合同期"
    assert row["seq_no"] is None
    assert row["origin"] == "employee_archive"
    assert row["origin_label"] == "员工档案"
    assert row["employee_number"] == owner.employee_number
    assert row["name"] == owner.name
    assert row["department"] == department
    assert row["start_date"] == "2023-01-01"
    assert row["end_date"] == end.isoformat()
    assert row["is_latest"] is True
    assert row["archive_status"] is None
    assert row["sign_date"] is None


@pytest.mark.asyncio
async def test_ledger_dedupes_roster_row_when_electronic_contract_exists(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    """有电子合同的员工只出电子合同行；合同软删后视为没有电子合同，档案行重新出现。"""
    department = _unique_department()
    owner = await _roster_employee(
        db_session, department=department, contract_end_date=date.today() + timedelta(days=30),
    )
    contract = await fx.contract(db_session, owner, end_date=date.today() + timedelta(days=400))

    res = await client.get(f"{API}/labor-contracts", params={"keyword": owner.employee_number})
    assert res.status_code == 200, res.text
    rows = res.json()["data"]
    assert [(r["source"], r["id"]) for r in rows] == [("contract", str(contract.id))]

    contract.is_deleted = True
    await db_session.flush()

    res = await client.get(f"{API}/labor-contracts", params={"keyword": owner.employee_number})
    assert res.status_code == 200, res.text
    rows = res.json()["data"]
    assert [(r["source"], r["id"]) for r in rows] == [("employee_archive", None)]


@pytest.mark.asyncio
async def test_ledger_skips_departed_and_employees_without_contract_period(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    """离职人员（档案状态或有离职记录）与合同起止都没填的员工不出档案行。"""
    department = _unique_department()
    active = await _roster_employee(
        db_session, department=department, contract_end_date=date.today() + timedelta(days=30),
    )
    await _roster_employee(
        db_session, department=department, contract_end_date=date.today() + timedelta(days=30),
        status="离职",
    )
    departed = await _roster_employee(
        db_session, department=department, contract_end_date=date.today() + timedelta(days=30),
    )
    db_session.add(DepartureRecord(
        name=departed.name, employee_number=departed.employee_number, department=department,
        position="专员", offboarding_type="个人原因", offboarding_date=date.today(),
    ))
    await _roster_employee(db_session, department=department, contract_end_date=None)
    await db_session.flush()

    res = await client.get(f"{API}/labor-contracts", params={"department": department})
    assert res.status_code == 200, res.text
    rows = res.json()["data"]
    assert [r["employee_number"] for r in rows] == [active.employee_number]
    assert rows[0]["source"] == "employee_archive"


@pytest.mark.asyncio
async def test_ledger_lists_open_ended_roster_row_as_normal(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    """员工档案里无固定期限（有起始日、没填结束日期）的员工出档案行：期限标「无固定期限」、
    状态「正常」；没有到期日，不进到期筛选，也不算「未续签」。"""
    department = _unique_department()
    open_ended = await _roster_employee(
        db_session, department=department, contract_end_date=None,
        contract_start_date=date(2008, 1, 1),
    )

    res = await client.get(f"{API}/labor-contracts", params={"keyword": open_ended.employee_number})
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["meta"]["total"] == 1
    row = payload["data"][0]
    assert row["source"] == "employee_archive"
    assert row["start_date"] == "2008-01-01"
    assert row["end_date"] is None
    assert row["term_type"] == "open"
    assert row["term_label"] == "无固定期限"
    assert row["term_years"] is None
    assert row["contract_status"] == "normal"
    assert row["contract_status_label"] == "正常"

    res = await client.get(
        f"{API}/labor-contracts",
        params={"keyword": open_ended.employee_number, "expiring_days": 365},
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"] == []

    res = await client.get(
        f"{API}/labor-contracts", params={"keyword": open_ended.employee_number, "status": "normal"},
    )
    assert res.status_code == 200, res.text
    assert [r["employee_number"] for r in res.json()["data"]] == [open_ended.employee_number]

    res = await client.get(
        f"{API}/labor-contracts", params={"keyword": open_ended.employee_number, "status": "unrenewed"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"] == []


@pytest.mark.asyncio
async def test_ledger_expiring_window_and_keyword_filter_cover_roster_rows(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    """到期筛选、关键字与总数都要把档案行算进去。"""
    department = _unique_department()
    soon = await _roster_employee(
        db_session, department=department, contract_end_date=date.today() + timedelta(days=10),
    )
    far = await _roster_employee(
        db_session, department=department, contract_end_date=date.today() + timedelta(days=200),
    )

    res = await client.get(
        f"{API}/labor-contracts", params={"department": department, "expiring_days": 30},
    )
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["meta"]["total"] == 1
    assert [r["employee_number"] for r in payload["data"]] == [soon.employee_number]

    res = await client.get(f"{API}/labor-contracts", params={"department": department})
    assert res.status_code == 200, res.text
    assert res.json()["meta"]["total"] == 2

    res = await client.get(f"{API}/labor-contracts", params={"keyword": soon.name})
    assert res.status_code == 200, res.text
    assert soon.employee_number in {r["employee_number"] for r in res.json()["data"]}
    assert far.employee_number not in {r["employee_number"] for r in res.json()["data"]}


@pytest.mark.asyncio
async def test_ledger_orders_roster_rows_alongside_contract_rows(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    """档案行参与同一个排序：默认按工号归拢，到期视图按到期日从近到远。"""
    department = _unique_department()
    contract_owner = await fx.employee(db_session, department=department)
    contract = await fx.contract(
        db_session, contract_owner, end_date=date.today() + timedelta(days=5),
    )
    roster = await _roster_employee(
        db_session, department=department, contract_end_date=date.today() + timedelta(days=20),
    )

    res = await client.get(f"{API}/labor-contracts", params={"department": department})
    assert res.status_code == 200, res.text
    numbers = [r["employee_number"] for r in res.json()["data"]]
    assert numbers == sorted(numbers)

    res = await client.get(
        f"{API}/labor-contracts", params={"department": department, "expiring_days": 30},
    )
    assert res.status_code == 200, res.text
    rows = res.json()["data"]
    assert [(r["source"], r["employee_number"]) for r in rows] == [
        ("contract", contract_owner.employee_number),
        ("employee_archive", roster.employee_number),
    ]
    assert rows[0]["id"] == str(contract.id)


@pytest.mark.asyncio
async def test_ledger_scope_limits_roster_rows(
    client: AsyncClient, db_session: AsyncSession, test_user: User,
) -> None:
    """部门数据范围同时约束两个来源；越权部门查询直接 403。"""
    dept_a = _unique_department()
    dept_b = _unique_department()
    owner_a = await _roster_employee(
        db_session, department=dept_a, contract_end_date=date.today() + timedelta(days=15),
    )
    await _roster_employee(
        db_session, department=dept_b, contract_end_date=date.today() + timedelta(days=15),
    )
    test_user.department = dept_a
    with patch(
        "app.platform.permission.repository.PermissionRepository.get_effective_data_scope",
        new=AsyncMock(return_value="department"),
    ):
        res = await client.get(f"{API}/labor-contracts")
        assert res.status_code == 200, res.text
        rows = res.json()["data"]
        assert [(r["employee_number"], r["source"]) for r in rows] == [
            (owner_a.employee_number, "employee_archive"),
        ]

        res = await client.get(f"{API}/labor-contracts", params={"department": dept_b})
        assert res.status_code == 403, res.text


@pytest.mark.asyncio
async def test_employee_contracts_tab_falls_back_to_roster_row(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    """员工档案「劳动合同」页签同样在无电子合同时给出只读档案行，且不能调阅扫描件。"""
    owner = await _roster_employee(
        db_session, department=_unique_department(),
        contract_end_date=date.today() + timedelta(days=40),
    )

    res = await client.get(f"{API}/labor-contracts/by-employee/{owner.employee_number}")
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert [(c["source"], c["id"]) for c in data["contracts"]] == [
        ("employee_archive", None),
    ]
    assert data["can_access_file"] is False

    contract = await fx.contract(db_session, owner, end_date=date.today() + timedelta(days=400))
    res = await client.get(f"{API}/labor-contracts/by-employee/{owner.employee_number}")
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert [(c["source"], c["id"]) for c in data["contracts"]] == [
        ("contract", str(contract.id)),
    ]


@pytest.mark.asyncio
async def test_employee_contracts_tab_lists_open_ended_roster_row(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    """员工档案「劳动合同」页签与台账同口径：无固定期限（没填结束日期）的员工给出只读档案行，
    合同起止都没填的不给。"""
    open_ended = await _roster_employee(
        db_session, department=_unique_department(), contract_end_date=None,
        contract_start_date=date(2008, 1, 1),
    )
    blank = await _roster_employee(
        db_session, department=_unique_department(), contract_end_date=None,
    )

    res = await client.get(f"{API}/labor-contracts/by-employee/{open_ended.employee_number}")
    assert res.status_code == 200, res.text
    rows = res.json()["data"]["contracts"]
    assert [(c["source"], c["term_label"], c["end_date"]) for c in rows] == [
        ("employee_archive", "无固定期限", None),
    ]

    res = await client.get(f"{API}/labor-contracts/by-employee/{blank.employee_number}")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["contracts"] == []


@pytest.mark.asyncio
async def test_employee_contracts_tab_scope_limits_roster_row(
    client: AsyncClient, db_session: AsyncSession, test_user: User,
) -> None:
    """劳动合同页签的档案兜底行受数据范围约束：本部门可见，部门外员工 403。"""
    dept_a = _unique_department()
    dept_b = _unique_department()
    inside = await _roster_employee(
        db_session, department=dept_a, contract_end_date=date.today() + timedelta(days=20),
    )
    outside = await _roster_employee(
        db_session, department=dept_b, contract_end_date=date.today() + timedelta(days=20),
    )
    test_user.department = dept_a
    with patch(
        "app.platform.permission.repository.PermissionRepository.get_effective_data_scope",
        new=AsyncMock(return_value="department"),
    ):
        res = await client.get(f"{API}/labor-contracts/by-employee/{inside.employee_number}")
        assert res.status_code == 200, res.text
        assert [c["source"] for c in res.json()["data"]["contracts"]] == ["employee_archive"]

        res = await client.get(f"{API}/labor-contracts/by-employee/{outside.employee_number}")
        assert res.status_code == 403, res.text
