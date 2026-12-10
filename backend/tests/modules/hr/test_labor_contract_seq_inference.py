"""劳动合同签订次数：时间线推算规则 + 录入时的缺省次数。

公司规则：第 1 次 3 年、第 2 次 6 年（累计满 9 年）、第 3 次起无固定期限。
存量合同的电子档常常不全，次数按「系统里已有的合同 + 新合同排成时间线」推，
推不准的（缺档、断档、与已有合同冲突）带提示交给人确认，不悄悄改已有合同的次数。
"""

from datetime import date, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, DuplicateException
from app.modules.hr.labor_contract import seq_inference, service
from app.modules.hr.labor_contract.models import LaborContract
from tests.modules.hr import labor_contract_fixtures as fx

API = fx.API
HIRE = date(2015, 3, 1)


def _timeline(*spans: tuple[str, str | None]) -> list[seq_inference.SeqItem]:
    """按时间顺序造合同：每个元素是 (起始日, 到期日或 None=无固定期限)。"""
    return [
        seq_inference.SeqItem(
            key=f"c{index}", start_date=date.fromisoformat(start),
            end_date=date.fromisoformat(end) if end else None,
        )
        for index, (start, end) in enumerate(spans, start=1)
    ]


def _numbers(result: dict[str, seq_inference.SeqAssigned]) -> dict[str, int]:
    return {key: assigned.seq_no for key, assigned in result.items()}


def _codes(result: dict[str, seq_inference.SeqAssigned], key: str) -> list[str]:
    return [flag.code for flag in result[key].flags]


# ─── 入职日期 + 期限规则给出的下限 ───


def test_infer_seq_from_hire_boundaries() -> None:
    """距入职不足 3 年只可能是第 1 次，满 3 年至少第 2 次，满 9 年至少第 3 次；入职日期不可用按 1。"""
    assert seq_inference.infer_seq_from_hire(None, date(2026, 1, 1)) == 1
    assert seq_inference.infer_seq_from_hire(date(1900, 1, 1), date(2026, 1, 1)) == 1
    assert seq_inference.infer_seq_from_hire(date(2030, 1, 1), date(2026, 1, 1)) == 1  # 起始早于入职
    assert seq_inference.infer_seq_from_hire(HIRE, date(2018, 2, 28)) == 1
    assert seq_inference.infer_seq_from_hire(HIRE, date(2018, 3, 1)) == 2
    assert seq_inference.infer_seq_from_hire(HIRE, date(2024, 2, 29)) == 2
    assert seq_inference.infer_seq_from_hire(HIRE, date(2024, 3, 1)) == 3


def test_infer_seq_from_hire_leap_day_hire() -> None:
    """2/29 入职：满 3/9 年平移到 2/28 判界。"""
    hire = date(2020, 2, 29)
    assert seq_inference.infer_seq_from_hire(hire, date(2023, 2, 27)) == 1
    assert seq_inference.infer_seq_from_hire(hire, date(2023, 2, 28)) == 2
    assert seq_inference.infer_seq_from_hire(hire, date(2029, 2, 28)) == 3


# ─── 时间线推算 ───


def test_complete_history_is_numbered_in_order() -> None:
    """第一次签订和两次续签都在：按起始日排第几就是第几次，没有任何提示。"""
    result = seq_inference.assign_sequence(_timeline(
        ("2015-03-01", "2018-02-28"), ("2018-03-01", "2024-02-29"), ("2024-03-01", None),
    ), HIRE)
    assert _numbers(result) == {"c1": 1, "c2": 2, "c3": 3}
    assert all(not assigned.flags for assigned in result.values())


def test_missing_first_contract_is_lifted_by_hire_date() -> None:
    """入职时签的第一份只有纸质件：只导入后两份时不能从 1 数起，按入职年限顶到第 2、3 次并提示。"""
    result = seq_inference.assign_sequence(_timeline(
        ("2018-03-01", "2024-02-29"), ("2024-03-01", None),
    ), HIRE)
    assert _numbers(result) == {"c1": 2, "c2": 3}
    assert _codes(result, "c1") == ["not_from_hire"]
    assert _codes(result, "c2") == []


def test_non_standard_terms_keep_order_when_history_is_complete() -> None:
    """历史上有非标准期限（第一份就签了 10 年）：合同齐全时按顺序数，不被「满 9 年」顶到第 3 次。"""
    result = seq_inference.assign_sequence(_timeline(
        ("2015-03-01", "2025-02-28"), ("2025-03-01", None),
    ), HIRE)
    assert _numbers(result) == {"c1": 1, "c2": 2}


def test_gap_in_the_middle_resumes_from_hire_date() -> None:
    """中间一份没有电子档：断档之后的合同按入职年限补位（推到第 3 次），并提示中间可能有合同没导入。"""
    result = seq_inference.assign_sequence(_timeline(
        ("2015-03-01", "2018-02-28"), ("2024-03-01", None),
    ), HIRE)
    assert _numbers(result) == {"c1": 1, "c2": 3}
    assert _codes(result, "c2") == ["gap"]


def test_existing_contracts_are_anchors() -> None:
    """系统里已有的合同次数不动：后补的早年合同排进时间线，得到 1、2，已有那份仍是 3。"""
    result = seq_inference.assign_sequence(
        _timeline(("2015-03-01", "2018-02-28"), ("2018-03-01", "2024-02-29"))
        + [seq_inference.SeqItem(
            key="existing", start_date=date(2024, 3, 1), end_date=None, existing_seq=3,
        )],
        HIRE,
    )
    assert _numbers(result) == {"c1": 1, "c2": 2, "existing": 3}
    assert _codes(result, "c1") == [] and _codes(result, "c2") == []


def test_conflict_with_existing_contract_is_flagged_not_renumbered() -> None:
    """已有合同的次数明显不对（把现合同登成了第 1 次）：新合同撞号时顺延并标红，
    已有那份的次数原样保留，等人核对。"""
    result = seq_inference.assign_sequence(
        [seq_inference.SeqItem(
            key="existing", start_date=date(2024, 3, 1), end_date=None, existing_seq=1,
        )] + _timeline(("2015-03-01", "2018-02-28")),
        HIRE,
    )
    assert _numbers(result) == {"c1": 2, "existing": 1}
    conflict = next(flag for flag in result["c1"].flags if flag.code == "seq_taken")
    assert conflict.level == seq_inference.LEVEL_ERROR


def test_manual_number_is_used_as_is_and_validated() -> None:
    """人工填了次数就不再推算，只做校验：撞上已有合同、比时间上更早的一份还小都要拦下来。"""
    taken = seq_inference.assign_sequence(
        [seq_inference.SeqItem(
            key="existing", start_date=date(2024, 3, 1), end_date=None, existing_seq=1,
        ), seq_inference.SeqItem(
            key="manual", start_date=date(2024, 3, 1), end_date=None, override_seq=1,
        )],
        HIRE,
    )
    assert _codes(taken, "manual") == ["seq_taken"]

    # 第一份没有电子档（推为第 2 次），后面那份却手填成第 1 次：比上一份还小，拦下
    out_of_order = seq_inference.assign_sequence([
        seq_inference.SeqItem(key="a", start_date=date(2018, 3, 1), end_date=date(2024, 2, 29)),
        seq_inference.SeqItem(key="b", start_date=date(2024, 3, 1), end_date=None, override_seq=1),
    ], HIRE)
    assert _numbers(out_of_order) == {"a": 2, "b": 1}
    assert _codes(out_of_order, "b") == ["seq_out_of_order"]

    invalid = seq_inference.assign_sequence(
        [seq_inference.SeqItem(key="x", start_date=HIRE, end_date=None, override_seq=0)], HIRE,
    )
    assert _codes(invalid, "x") == ["seq_invalid"]

    explicit = seq_inference.assign_sequence(
        [seq_inference.SeqItem(key="x", start_date=HIRE, end_date=None, override_seq=5)], HIRE,
    )
    assert _numbers(explicit) == {"x": 5}


def test_term_rule_mismatch_is_only_a_hint() -> None:
    """期限和公司规则对不上只提示、不拦：第 1 次 6 年、第 2 次无固定期限、第 3 次有到期日都标出来。"""
    result = seq_inference.assign_sequence(_timeline(
        ("2015-03-01", "2021-02-28"), ("2021-03-01", None), ("2030-03-01", "2033-02-28"),
    ), HIRE)
    assert _numbers(result) == {"c1": 1, "c2": 2, "c3": 3}
    assert [code for code in _codes(result, "c1") if code == "term_rule"] == ["term_rule"]
    assert [code for code in _codes(result, "c2") if code == "term_rule"] == ["term_rule"]
    assert [code for code in _codes(result, "c3") if code == "term_rule"] == ["term_rule"]


def test_same_start_and_overlap_are_flagged() -> None:
    """同一份合同传了两个文件（起始日相同）、两份合同时间重叠：次数仍顺延，但提示出来。"""
    same_start = seq_inference.assign_sequence(_timeline(
        ("2015-03-01", "2018-02-28"), ("2015-03-01", "2018-02-28"),
    ), HIRE)
    assert _numbers(same_start) == {"c1": 1, "c2": 2}
    assert "same_start" in _codes(same_start, "c2")

    overlap = seq_inference.assign_sequence(_timeline(
        ("2015-03-01", "2021-02-28"), ("2018-03-01", "2024-02-29"),
    ), HIRE)
    assert "overlap" in _codes(overlap, "c2")


def test_unknown_hire_date_numbers_from_one() -> None:
    """入职日期缺失或是占位值：没法按年限补位，只能从 1 顺着数，不提示「入职时的合同没录入」；
    但 6 年期和第 1 次 3 年的规则对不上，仍提示核对。"""
    result = seq_inference.assign_sequence(_timeline(
        ("2018-03-01", "2024-02-29"), ("2024-03-01", None),
    ), date(1900, 1, 1))
    assert _numbers(result) == {"c1": 1, "c2": 2}
    assert _codes(result, "c1") == ["term_rule"]


def test_default_seq_no_backfills_older_contract() -> None:
    """补录早年的合同：缺省次数按它在时间线上的位置算，不会被「已有份数 + 1」顶到最后。"""
    existing = LaborContract(
        employee_number="10086", name="张三", department="甲部门", seq_no=3,
        term_type=LaborContract.TERM_OPEN, start_date=date(2024, 3, 1),
    )
    assert seq_inference.default_seq_no(
        [existing], start_date=date(2015, 3, 1), end_date=date(2018, 2, 28), hire_date=HIRE,
    ) == 1
    # 没有任何历史合同的老员工录现合同：按入职年限推到第 3 次
    assert seq_inference.default_seq_no(
        [], start_date=date(2024, 3, 1), end_date=None, hire_date=HIRE,
    ) == 3


# ─── 录入 ───


@pytest.mark.asyncio
async def test_create_defaults_seq_from_timeline(db_session: AsyncSession) -> None:
    """录入时次数缺省推进时间线：老员工补早年合同得第 1 次、录现合同得第 3 次；期限按实际日期归纳。"""
    veteran = await fx.employee(db_session, hire_date=HIRE)
    current = await service.create_contract(
        db_session, employee_number=veteran.employee_number,
        start_date=date(2024, 3, 1), end_date=None,
    )
    assert (current.seq_no, current.term_type, current.end_date) == (3, LaborContract.TERM_OPEN, None)
    assert current.seq_label == "第 3 次续签"

    first = await service.create_contract(
        db_session, employee_number=veteran.employee_number,
        start_date=HIRE, end_date=date(2018, 2, 28),
    )
    assert (first.seq_no, first.term_type) == (1, LaborContract.TERM_FIXED_3Y)

    # 入职不足 3 年的新员工：第 1 次，3 年期
    newbie = await fx.employee(db_session, hire_date=date.today() - timedelta(days=365))
    contract = await service.create_contract(
        db_session, employee_number=newbie.employee_number,
        start_date=date.today(), end_date=date.today() + timedelta(days=365 * 3),
    )
    assert (contract.seq_no, contract.term_type) == (1, LaborContract.TERM_FIXED_3Y)
    # 签订日没填就是空，不拿起始日顶替
    assert contract.sign_date is None


@pytest.mark.asyncio
async def test_create_explicit_seq_overrides_inference(db_session: AsyncSession) -> None:
    """非标准履历（如转签重签）可人工指定次数，指定值优先于推算。"""
    veteran = await fx.employee(db_session, hire_date=HIRE)
    contract = await service.create_contract(
        db_session, employee_number=veteran.employee_number,
        start_date=date.today(), end_date=None, seq_no=1,
    )
    assert contract.seq_no == 1


@pytest.mark.asyncio
async def test_create_rejects_invalid_and_duplicate_seq(db_session: AsyncSession) -> None:
    """次数必须是正整数；同一员工同一次数只能有一份合同。"""
    veteran = await fx.employee(db_session, hire_date=HIRE)
    with pytest.raises(AppException, match="从 1 开始"):
        await service.create_contract(
            db_session, employee_number=veteran.employee_number,
            start_date=date.today(), end_date=None, seq_no=0,
        )
    first = await service.create_contract(
        db_session, employee_number=veteran.employee_number,
        start_date=date.today(), end_date=None, seq_no=1,
    )
    assert first.seq_no == 1
    with pytest.raises(DuplicateException):
        await service.create_contract(
            db_session, employee_number=veteran.employee_number,
            start_date=date.today() + timedelta(days=10), end_date=None, seq_no=1,
        )


@pytest.mark.asyncio
async def test_entry_preview_and_create_api(client: AsyncClient, db_session: AsyncSession) -> None:
    """录入预推给出缺省次数与规则期限的到期日；接口录入与预推一致，指定次数可覆盖。"""
    veteran = await fx.employee(db_session, hire_date=date.today() - timedelta(days=365 * 9 + 40))
    res = await client.get(
        f"{API}/labor-contracts/entry-preview",
        params={"employee_number": veteran.employee_number, "start_date": date.today().isoformat()},
    )
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["seq_no"] == 3
    assert data["seq_label"] == "第 3 次续签 · 无固定期限"
    assert data["end_date"] is None
    assert data["years_employed"] is not None and data["years_employed"] >= 9

    res = await client.post(f"{API}/labor-contracts", json={
        "employee_number": veteran.employee_number,
        "start_date": date.today().isoformat(),
    })
    assert res.status_code == 200, res.text
    created = res.json()["data"]
    assert created["seq_no"] == 3
    assert created["term_type"] == LaborContract.TERM_OPEN
    assert created["is_latest"] is True

    other = await fx.employee(db_session, hire_date=date.today())
    res = await client.post(f"{API}/labor-contracts", json={
        "employee_number": other.employee_number,
        "start_date": date.today().isoformat(),
        "end_date": (date.today() + timedelta(days=365 * 3)).isoformat(),
        "seq_no": 2,
    })
    assert res.status_code == 200
    assert res.json()["data"]["seq_no"] == 2
    assert res.json()["data"]["term_type"] == LaborContract.TERM_FIXED_3Y  # 期限按实际日期，不按次数

    res = await client.post(f"{API}/labor-contracts", json={
        "employee_number": other.employee_number, "start_date": date.today().isoformat(), "seq_no": 0,
    })
    assert res.status_code == 422
