"""劳动合同档案的录入 / 编辑 / 删除 / 列表：落库以合同实际日期为准，到期只是只读提示。

合同没有状态流转（续签在飞书审批里办），这一页只管档案信息与扫描件。
测试跑在共享本地库的事务里；上传的扫描件在 finally 里物理清理。
"""

from datetime import date, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.hr.labor_contract import archive_service, service
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.models import ContractArchiveVersion, LaborContract
from app.modules.hr.models import DepartureRecord
from tests.modules.hr import labor_contract_fixtures as fx

API = fx.API


# ─── 录入 ───


@pytest.mark.asyncio
async def test_term_label_follows_actual_dates(db_session: AsyncSession) -> None:
    """期限只是合同实际起止日期的归纳：整 3 年记标准期限、其余记实际年数、没有到期日是无固定期限。"""
    owner = await fx.employee(db_session)
    three_years = await service.create_contract(
        db_session, employee_number=owner.employee_number,
        start_date=date(2024, 1, 15), end_date=date(2027, 1, 14), sign_date=date(2024, 1, 10),
    )
    assert (three_years.term_type, three_years.term_label) == ("fixed_3y", "3 年")
    assert three_years.sign_date == date(2024, 1, 10)

    five_years = await service.create_contract(
        db_session, employee_number=owner.employee_number, seq_no=2,
        start_date=date(2027, 1, 15), end_date=date(2032, 1, 14),
    )
    assert (five_years.term_type, five_years.term_years, five_years.term_label) == ("fixed", 5, "5 年")

    open_ended = await service.create_contract(
        db_session, employee_number=owner.employee_number, seq_no=3,
        start_date=date(2032, 1, 15), end_date=None,
    )
    assert (open_ended.term_type, open_ended.end_date, open_ended.term_label) == ("open", None, "无固定期限")
    assert open_ended.seq_label == "第 3 次续签"


@pytest.mark.asyncio
async def test_create_rejects_departed_employee_and_bad_period(db_session: AsyncSession) -> None:
    """离职人员的合同归离职合同台账，不在这里录；到期日可以没有，有就必须晚于起始日。"""
    departed = await fx.employee(db_session)
    db_session.add(DepartureRecord(
        name=departed.name, employee_number=departed.employee_number, department=departed.department,
        position="专员", offboarding_type="个人原因", offboarding_date=date.today(),
    ))
    await db_session.flush()
    with pytest.raises(AppException, match="已离职"):
        await service.create_contract(
            db_session, employee_number=departed.employee_number,
            start_date=date.today(), end_date=None,
        )

    active = await fx.employee(db_session)
    with pytest.raises(AppException, match="到期日应晚于起始日"):
        await service.create_contract(
            db_session, employee_number=active.employee_number,
            start_date=date(2026, 1, 1), end_date=date(2026, 1, 1),
        )


# ─── 编辑 / 删除 ───


def test_compute_end_date_falls_leap_day_back_to_feb_28() -> None:
    """规则到期日自起始日起算整年：2/29 起算遇平年回落到 2/28（不抛异常），平年起算不受影响，无固定期限没有到期日。"""
    assert service.compute_end_date(date(2024, 2, 29), LaborContract.TERM_FIXED_3Y, 3) == date(2027, 2, 28)
    assert service.compute_end_date(date(2024, 2, 29), LaborContract.TERM_FIXED_6Y, 6) == date(2030, 2, 28)
    assert service.compute_end_date(date(2025, 3, 1), LaborContract.TERM_FIXED_3Y, 3) == date(2028, 3, 1)
    assert service.compute_end_date(date(2026, 1, 1), LaborContract.TERM_OPEN, None) is None


@pytest.mark.asyncio
async def test_update_rejects_bad_period_via_api(client: AsyncClient, db_session: AsyncSession) -> None:
    """编辑接口与录入同口径校验期限：到期日不晚于起始日被 400 拒下，合同原值一点不动。"""
    owner = await fx.employee(db_session)
    contract = await service.create_contract(
        db_session, employee_number=owner.employee_number,
        start_date=date(2024, 1, 15), end_date=date(2027, 1, 14),
    )
    res = await client.put(f"{API}/labor-contracts/{contract.id}", json={
        "seq_no": 1, "start_date": "2026-06-01", "end_date": "2026-06-01",
        "sign_date": None, "position": None, "remark": None,
    })
    assert res.status_code == 400, res.text
    assert "到期日应晚于起始日" in res.json()["message"]

    refreshed = await repo.get(db_session, contract.id)
    assert refreshed is not None
    assert (refreshed.start_date, refreshed.end_date) == (date(2024, 1, 15), date(2027, 1, 14))
    assert (refreshed.term_type, refreshed.term_years) == ("fixed_3y", 3)  # 被拒的提交没留下半截修改


@pytest.mark.asyncio
async def test_update_rewrites_contract_and_renames_archived_scan(client: AsyncClient, db_session: AsyncSession) -> None:
    """编辑以本次提交为准；改了次数或起止日期后，已归档扫描件的展示名跟着改；次数撞车被拒。"""
    owner = await fx.employee(db_session)
    contract = await service.create_contract(
        db_session, employee_number=owner.employee_number,
        start_date=date(2024, 1, 15), end_date=date(2027, 1, 14),
    )
    other = await service.create_contract(
        db_session, employee_number=owner.employee_number, seq_no=2,
        start_date=date(2027, 1, 15), end_date=None,
    )
    try:
        res = await client.post(
            f"{API}/labor-contracts/{contract.id}/archive",
            files={"file": ("扫描件.png", fx.PNG, "image/png")},
        )
        assert res.status_code == 200, res.text
        old_name = res.json()["data"]["versions"][0]["file_name"]
        assert "第1次_2024-01-15至2027-01-14" in old_name

        res = await client.put(f"{API}/labor-contracts/{contract.id}", json={
            "seq_no": 1, "start_date": "2023-06-01", "end_date": "2029-05-31",
            "sign_date": "2023-05-28", "position": "操作工", "remark": "按原件更正",
        })
        assert res.status_code == 200, res.text
        updated = res.json()["data"]
        assert (updated["start_date"], updated["end_date"]) == ("2023-06-01", "2029-05-31")
        assert (updated["term_type"], updated["term_years"], updated["term_label"]) == ("fixed_6y", 6, "6 年")
        assert updated["sign_date"] == "2023-05-28" and updated["remark"] == "按原件更正"

        # 扫描件展示名里的次数、起止日期随合同信息更新
        refreshed = await repo.get(db_session, contract.id)
        assert refreshed is not None
        version = (await repo.list_versions(db_session, contract.id))[0]
        assert version.file_name == archive_service.archive_display_name(refreshed, "png")
        assert "第1次_2023-06-01至2029-05-31" in version.file_name
        assert refreshed.archive_file_name == version.file_name

        # 次数改成已被另一份合同占用的 2：409，合同不变
        res = await client.put(f"{API}/labor-contracts/{contract.id}", json={
            "seq_no": 2, "start_date": "2023-06-01", "end_date": "2029-05-31",
            "sign_date": None, "position": None, "remark": None,
        })
        assert res.status_code == 409, res.text
        assert (await repo.get(db_session, contract.id)).seq_no == 1  # type: ignore[union-attr]
        assert other.seq_no == 2
    finally:
        await fx.cleanup(db_session, [contract.id, other.id])


@pytest.mark.asyncio
async def test_delete_soft_deletes_contract_and_its_scans(client: AsyncClient, db_session: AsyncSession) -> None:
    """录错的合同可以删：合同行与扫描件版本一起软删（存储文件保留可找回），腾出的次数可以重新录入。"""
    owner = await fx.employee(db_session)
    contract = await service.create_contract(
        db_session, employee_number=owner.employee_number,
        start_date=date(2024, 1, 15), end_date=date(2027, 1, 14),
    )
    try:
        res = await client.post(
            f"{API}/labor-contracts/{contract.id}/archive",
            files={"file": ("扫描件.png", fx.PNG, "image/png")},
        )
        assert res.status_code == 200, res.text
        storage_key = (await repo.list_versions(db_session, contract.id))[0].storage_key

        res = await client.delete(f"{API}/labor-contracts/{contract.id}")
        assert res.status_code == 200, res.text
        assert await repo.get(db_session, contract.id) is None
        assert await repo.list_versions(db_session, contract.id) == []
        res = await client.get(f"{API}/labor-contracts/{contract.id}")
        assert res.status_code == 404

        # 软删的行仍在库里，扫描件文件没被物理删除
        deleted = (await db_session.execute(
            select(LaborContract).where(LaborContract.id == contract.id)
        )).scalar_one()
        assert deleted.is_deleted is True
        assert (await db_session.execute(
            select(ContractArchiveVersion).where(ContractArchiveVersion.storage_key == storage_key)
        )).scalar_one().is_deleted is True

        # 同一次数删掉后可以重新录入
        again = await service.create_contract(
            db_session, employee_number=owner.employee_number,
            start_date=date(2024, 2, 1), end_date=None,
        )
        assert again.seq_no == 1
    finally:
        await fx.cleanup(db_session, [contract.id])


# ─── 列表与详情 ───


@pytest.mark.asyncio
async def test_list_marks_latest_contract_and_filters_expiring(client: AsyncClient, db_session: AsyncSession) -> None:
    """档案按人归拢、最新一份在前；「到期」只看每人最新的一份合同——旧合同到期日再近也不算到期。"""
    owner = await fx.employee(db_session)
    soon = date.today() + timedelta(days=10)
    old = await fx.contract(db_session, owner, seq_no=1, end_date=soon, days=800)
    latest = await fx.contract(
        db_session, owner, seq_no=2,
        start_date=date.today() - timedelta(days=40), end_date=soon + timedelta(days=10),
    )
    # 只有一份合同且即将到期：它既是最新的一份，也该出现在到期筛选里
    single = await fx.contract(db_session, await fx.employee(db_session), end_date=soon, days=800)
    # 最新一份是无固定期限：旧合同到期日再近也不出现在到期筛选里
    renewed_owner = await fx.employee(db_session)
    await fx.contract(db_session, renewed_owner, seq_no=1, end_date=soon, days=800)
    await fx.contract(
        db_session, renewed_owner, seq_no=2, open_ended=True,
        start_date=date.today() - timedelta(days=5),
    )

    res = await client.get(f"{API}/labor-contracts", params={"keyword": owner.employee_number})
    assert res.status_code == 200, res.text
    rows = res.json()["data"]
    assert [r["id"] for r in rows] == [str(latest.id), str(old.id)]
    assert [r["is_latest"] for r in rows] == [True, False]
    assert "status" not in rows[0]  # 合同不再有流转状态

    res = await client.get(f"{API}/labor-contracts", params={"expiring_days": 30})
    assert res.status_code == 200, res.text
    ids = {r["id"] for r in res.json()["data"]}
    assert str(latest.id) in ids
    assert str(single.id) in ids
    assert str(old.id) not in ids  # 不是最新的一份
    assert all(r["is_latest"] and r["end_date"] for r in res.json()["data"])

    res = await client.get(f"{API}/labor-contracts", params={"keyword": renewed_owner.employee_number})
    renewed_rows = res.json()["data"]
    assert [r["is_latest"] for r in renewed_rows] == [True, False]


@pytest.mark.asyncio
async def test_detail_returns_history_and_capabilities(client: AsyncClient, db_session: AsyncSession) -> None:
    """合同详情带同一员工的历次合同、是否最新一份、归档能力；没有流转状态和通知记录。"""
    owner = await fx.employee(db_session)
    first = await fx.contract(db_session, owner, seq_no=1)
    second = await fx.contract(db_session, owner, seq_no=2, open_ended=True)
    try:
        res = await client.get(f"{API}/labor-contracts/{first.id}")
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["id"] == str(first.id) and data["is_latest"] is False
        assert [(c["id"], c["is_latest"]) for c in data["history"]] == [
            (str(first.id), False), (str(second.id), True),
        ]
        assert data["can_archive"] is True and data["can_access_file"] is True
        assert "notices" not in data and "progress" not in data and "status" not in data

        res = await client.get(f"{API}/labor-contracts/by-employee/{owner.employee_number}")
        assert res.status_code == 200, res.text
        assert [c["is_latest"] for c in res.json()["data"]["contracts"]] == [False, True]
    finally:
        await fx.cleanup(db_session, [first.id, second.id])
