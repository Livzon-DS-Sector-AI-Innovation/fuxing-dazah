"""自动建档扫描（service/archive_scan.py）。

经 service 接缝测试：真实库＋回滚事务，HR/identity 数据由 fixture 造，全部带随机
前缀，互不干扰。期望值来自任务书与培训内容清单，不由被测代码反推。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import date

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import (
    TrainingArchive,
    TrainingContentItem,
    TrainingLevelProgress,
)
from app.modules.safety.repository import upsert_raw_settings
from app.modules.safety.service import archive_scan
from app.modules.safety.service.archive_scan import (
    ArchiveScanner,
    ScanAlreadyRunningError,
)
from tests.modules.safety.conftest import (
    SessionFactory,
    add_dept_officer,
    add_hr_department,
    add_hr_employee,
    add_identity_user,
    add_roster_profile,
    enable_auto_archive,
    unique_tag,
)
from tests.modules.safety.test_schema_and_seeds import (
    COMPANY_ITEMS,
    DEPARTMENT_ITEMS,
    SEED_VERSION,
    TEAM_ITEMS,
)

SEED_ITEMS = {"company": COMPANY_ITEMS, "department": DEPARTMENT_ITEMS, "team": TEAM_ITEMS}
ENABLED_DATE = date(2026, 12, 1)
# 配角员工（经理、安全员、班长等）的入职日期：早于启用日，不落进建档范围
LONG_TENURED = date(2018, 3, 1)


async def _archive_by_number(
    db_session: AsyncSession, employee_number: str
) -> TrainingArchive | None:
    stmt = select(TrainingArchive).where(
        TrainingArchive.employee_number == employee_number
    )
    return (await db_session.execute(stmt)).scalar_one_or_none()


async def _levels_by_code(
    db_session: AsyncSession, archive_id: uuid.UUID
) -> dict[str, TrainingLevelProgress]:
    stmt = select(TrainingLevelProgress).where(
        TrainingLevelProgress.archive_id == archive_id
    )
    rows = (await db_session.execute(stmt)).scalars().all()
    return {row.level_code: row for row in rows}


def _issue_codes(archive: TrainingArchive) -> set[str]:
    return {str(issue["code"]) for issue in archive.issues or []}


def _expected_snapshot(items: tuple[str, ...]) -> list[dict[str, object]]:
    return [{"item_no": no, "text": text} for no, text in enumerate(items, start=1)]


async def _seed_full_setup(db_session: AsyncSession) -> tuple[str, str, str]:
    """一个配置齐全的部门：有部门负责人、有安全员、有公司级培训师、有同工序班长。

    返回 (部门名, 新员工工号, 标记)。所有人的飞书账号都能对上，建档后应当没有任何异常标记。
    """
    tag = unique_tag()
    dept = f"M1TEST-{tag}-一车间"
    manager_number = f"M1T-{tag}-MGR"
    officer_number = f"M1T-{tag}-OFF"
    trainer_number = f"M1T-{tag}-TRN"
    leader_number = f"M1T-{tag}-LDR"
    newcomer_number = f"M1T-{tag}-NEW"

    await add_hr_department(db_session, name=dept, manager="M1TEST-车间经理")
    await add_hr_employee(
        db_session, department=dept, position="车间主任", number=manager_number,
        name="M1TEST-车间经理", hire_date=LONG_TENURED,
    )
    await add_identity_user(
        db_session, name="M1TEST-车间经理", employee_no=manager_number,
        department=dept, feishu_user_id=f"m1u-{tag}-mgr",
    )
    await add_dept_officer(db_session, dept, safety_officer="M1TEST-安全员")
    await add_hr_employee(
        db_session, department=dept, position="安全员", number=officer_number,
        name="M1TEST-安全员", hire_date=LONG_TENURED,
    )
    await add_identity_user(
        db_session, name="M1TEST-安全员", department=dept,
        feishu_user_id=f"m1u-{tag}-off",
    )
    await add_hr_employee(
        db_session, department="M1TEST-安环科", position="安环科长", number=trainer_number,
        name="许垚鹏", hire_date=LONG_TENURED,
    )
    await add_identity_user(
        db_session, name="许垚鹏", employee_no=trainer_number,
        feishu_user_id=f"m1u-{tag}-trn",
    )
    await add_hr_employee(
        db_session, department=dept, position="萃取班长", number=leader_number,
        name="M1TEST-萃取班长", hire_date=LONG_TENURED,
    )
    await add_hr_employee(
        db_session, department=f" {dept}　", number=newcomer_number,
        hire_date=date(2026, 12, 10), manager="M1TEST-萃取班长",
    )
    await add_roster_profile(
        db_session, newcomer_number, team="一班", status_category="劳务派遣"
    )
    await add_identity_user(
        db_session, name=f"M1TEST-{newcomer_number}", employee_no=newcomer_number,
        department=dept, feishu_user_id=f"m1u-{tag}-new",
    )
    await upsert_raw_settings(db_session, {"trainer.company_name": "许垚鹏"})
    await enable_auto_archive(db_session, gray_departments=[dept])
    return dept, newcomer_number, tag


# ── 未启用：不建档 ──


async def test_scan_is_skipped_when_enabled_date_is_not_configured(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    await upsert_raw_settings(
        db_session,
        {"archive.enabled_date": "", "archive.gray_departments": '["一车间"]'},
    )
    number = await add_hr_employee(db_session, department="一车间")

    stats = await ArchiveScanner(shared_session_factory).run()

    assert stats.enabled is False
    assert stats.skipped_reason == "未配置启用日期"
    assert stats.built == 0
    assert await _archive_by_number(db_session, number) is None


async def test_scan_is_skipped_when_gray_departments_is_empty(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    await upsert_raw_settings(
        db_session,
        {"archive.enabled_date": "2026-12-01", "archive.gray_departments": ""},
    )
    number = await add_hr_employee(db_session, department="一车间")

    stats = await ArchiveScanner(shared_session_factory).run()

    assert stats.enabled is False
    assert stats.skipped_reason == "未配置灰度部门名单"
    assert await _archive_by_number(db_session, number) is None


# ── 建档：关键信息、三级进度、内容快照 ──


async def test_scan_builds_archive_from_hr_with_three_level_snapshots(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    dept, number, _tag = await _seed_full_setup(db_session)

    stats = await ArchiveScanner(shared_session_factory).run()

    assert stats.enabled is True and stats.skipped_reason == ""
    assert stats.scanned == 1
    assert stats.built == 1 and stats.failed == 0 and stats.duplicates == 0

    archive = await _archive_by_number(db_session, number)
    assert archive is not None
    assert archive.archive_no == f"2026-{number}"  # 入职年份-工号
    assert archive.name == f"M1TEST-{number}"
    assert archive.department == dept  # HR 里的部门名带空白，已归一
    assert archive.team == "一班"
    assert archive.employment_type == "劳务派遣"
    assert archive.position == "萃取操作工"
    assert archive.hire_date == date(2026, 12, 10)

    levels = await _levels_by_code(db_session, archive.id)
    assert set(levels) == {"company", "department", "team"}
    for code, hours, count in (("company", 8, 1), ("department", 16, 2), ("team", 48, 6)):
        level = levels[code]
        assert level.level_status == "待确认时间"  # M6：建档即预选、等培训师确认
        assert level.required_hours == hours
        from datetime import timedelta as _td

        start = date(2026, 12, 10)
        offset = {"company": 0, "department": 1, "team": 3}[code]
        assert level.scheduled_dates == [
            (start + _td(days=offset + index)).isoformat() for index in range(count)
        ]
        assert level.training_content_version == SEED_VERSION
        assert level.training_content_snapshot == _expected_snapshot(SEED_ITEMS[code])
        # M3 起级次进度不再存考试列：考试记录全部收进 exam_sessions（10A 拍板）


async def test_clean_setup_resolves_everyone_and_leaves_no_issue(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    _dept, number, tag = await _seed_full_setup(db_session)

    await ArchiveScanner(shared_session_factory).run()

    archive = await _archive_by_number(db_session, number)
    assert archive is not None
    assert archive.feishu_user_id == f"m1u-{tag}-new"
    assert archive.overall_status == "待启动"
    assert archive.current_level == "company"

    assert archive.company_trainer_name == "许垚鹏"
    assert archive.company_trainer_feishu_user_id == f"m1u-{tag}-trn"
    assert archive.department_trainer_name == "M1TEST-安全员"
    assert archive.department_trainer_feishu_user_id == f"m1u-{tag}-off"
    assert archive.department_manager_name == "M1TEST-车间经理"
    assert archive.department_manager_feishu_user_id == f"m1u-{tag}-mgr"
    assert archive.team_trainer_name is None  # 班组级负责人要等分管安全员确认（M2）

    assert archive.issues in (None, [])

    team_level = (await _levels_by_code(db_session, archive.id))["team"]
    assert team_level.trainer_candidates == [
        {
            "employee_number": f"M1T-{tag}-LDR",
            "name": "M1TEST-萃取班长",
            "position": "萃取班长",
            "source_rule": "同工序班长",
        }
    ]
    company_level = (await _levels_by_code(db_session, archive.id))["company"]
    assert company_level.trainer_candidates is None  # 候选只存班组级


# ── 建档范围 ──


async def test_scope_is_active_status_hired_on_or_after_enabled_date_in_gray_list(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    tag = unique_tag()
    dept = f"M1TEST-{tag}-一车间"
    on_boundary = await add_hr_employee(
        db_session, department=dept, hire_date=ENABLED_DATE
    )
    probation = await add_hr_employee(
        db_session, department=dept, status="试用期", hire_date=date(2026, 12, 5)
    )
    left = await add_hr_employee(
        db_session, department=dept, status="离职", hire_date=date(2026, 12, 5)
    )
    pending = await add_hr_employee(
        db_session, department=dept, status="待审批", hire_date=date(2026, 12, 5)
    )
    too_early = await add_hr_employee(
        db_session, department=dept, hire_date=date(2026, 11, 30)
    )
    other_dept = await add_hr_employee(
        db_session, department=f"M1TEST-{tag}-二车间", hire_date=date(2026, 12, 5)
    )
    await enable_auto_archive(db_session, gray_departments=[dept], enabled_date=ENABLED_DATE)

    stats = await ArchiveScanner(shared_session_factory).run()

    assert stats.scanned == 2
    assert stats.built == 2
    assert await _archive_by_number(db_session, on_boundary) is not None
    assert await _archive_by_number(db_session, probation) is not None
    for number in (left, pending, too_early, other_dept):
        assert await _archive_by_number(db_session, number) is None, number


# ── 幂等与上限 ──


async def test_second_scan_does_not_build_again(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    dept, number, _tag = await _seed_full_setup(db_session)
    scanner = ArchiveScanner(shared_session_factory)

    first = await scanner.run()
    second = await scanner.run()

    assert (first.scanned, first.built) == (1, 1)
    assert (second.scanned, second.built) == (1, 0)  # 范围内仍有 1 人，但已有档案
    count = (
        await db_session.execute(
            select(func.count()).select_from(TrainingArchive).where(
                TrainingArchive.employee_number == number
            )
        )
    ).scalar_one()
    assert count == 1
    archive = await _archive_by_number(db_session, number)
    assert archive is not None
    assert len(await _levels_by_code(db_session, archive.id)) == 3


async def test_scan_builds_at_most_max_per_round(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(archive_scan, "MAX_BUILDS_PER_ROUND", 2)
    tag = unique_tag()
    dept = f"M1TEST-{tag}-一车间"
    numbers = [
        await add_hr_employee(
            db_session, department=dept, hire_date=date(2026, 12, day)
        )
        for day in (3, 2, 1)
    ]
    await enable_auto_archive(db_session, gray_departments=[dept])
    scanner = ArchiveScanner(shared_session_factory)

    first = await scanner.run()
    second = await scanner.run()
    third = await scanner.run()

    built_numbers = [await _archive_by_number(db_session, n) for n in numbers]
    assert all(archive is not None for archive in built_numbers)
    # scanned 是范围内人数（3 人），不随已建档而减少
    assert (first.scanned, first.built) == (3, 2)
    assert (second.scanned, second.built) == (3, 1)
    assert (third.scanned, third.built) == (3, 0)


# ── 异常标记：建档不因缺配置、解析不到而失败 ──


async def test_unresolved_employee_identity_is_flagged_but_archive_is_built(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    tag = unique_tag()
    dept = f"M1TEST-{tag}-一车间"
    number = await add_hr_employee(db_session, department=dept)
    await enable_auto_archive(db_session, gray_departments=[dept])

    stats = await ArchiveScanner(shared_session_factory).run()

    archive = await _archive_by_number(db_session, number)
    assert stats.built == 1
    assert archive is not None
    assert archive.feishu_user_id is None
    assert "EMPLOYEE_FEISHU_UNRESOLVED" in _issue_codes(archive)


async def test_missing_officer_trainer_and_manager_are_flagged(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    tag = unique_tag()
    dept = f"M1TEST-{tag}-一车间"  # 没有安全员配置，也没有 HR 部门行
    number = await add_hr_employee(db_session, department=dept)
    await enable_auto_archive(db_session, gray_departments=[dept])

    await ArchiveScanner(shared_session_factory).run()

    archive = await _archive_by_number(db_session, number)
    assert archive is not None
    assert archive.department_trainer_name is None
    assert archive.department_manager_name is None
    assert archive.company_trainer_name is None
    assert _issue_codes(archive) == {
        "EMPLOYEE_FEISHU_UNRESOLVED",
        "DEPT_OFFICER_MISSING",
        "DEPT_MANAGER_MISSING",
        "COMPANY_TRAINER_UNSET",
        "TEAM_CANDIDATES_NOT_FOUND",
    }
    team_level = (await _levels_by_code(db_session, archive.id))["team"]
    assert team_level.trainer_candidates == []


async def test_a_department_without_an_officer_is_covered_by_the_default_one(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """部门没配安全员：由默认分管安全员代行并标「代行」，流程不停。"""
    tag = unique_tag()
    dept = f"M1TEST-{tag}-一车间"
    office = f"M1TEST-{tag}-安环科"
    number = await add_hr_employee(db_session, department=dept)
    default_number = await add_hr_employee(
        db_session, department=office, name=f"M1TEST-默认安全员-{tag}", hire_date=LONG_TENURED
    )
    default_account = await add_identity_user(
        db_session,
        name=f"M1TEST-默认安全员-{tag}",
        feishu_user_id=f"m2d{tag.lower()}",
        employee_no=default_number,
        department=office,
    )
    await enable_auto_archive(db_session, gray_departments=[dept])
    await upsert_raw_settings(
        db_session, {"dept_officer.default_name": f"M1TEST-默认安全员-{tag}"}
    )

    await ArchiveScanner(shared_session_factory).run()

    archive = await _archive_by_number(db_session, number)
    assert archive is not None
    assert archive.department_trainer_name == f"M1TEST-默认安全员-{tag}"
    assert archive.department_trainer_feishu_user_id == default_account
    assert _issue_codes(archive) == {
        "EMPLOYEE_FEISHU_UNRESOLVED",
        "DEPT_OFFICER_DELEGATED",
        "DEPT_MANAGER_MISSING",
        "COMPANY_TRAINER_UNSET",
        "TEAM_CANDIDATES_NOT_FOUND",
    }


async def test_fallback_to_direct_manager_is_flagged_with_source(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    tag = unique_tag()
    dept = f"M1TEST-{tag}-一车间"
    manager_number = f"M1T-{tag}-MGR"
    await add_hr_employee(
        db_session, department=dept, position="车间主任", number=manager_number,
        name="M1TEST-车间主任", hire_date=LONG_TENURED,
    )
    number = await add_hr_employee(
        db_session, department=dept, position="包装工", manager="M1TEST-车间主任"
    )
    await enable_auto_archive(db_session, gray_departments=[dept])

    await ArchiveScanner(shared_session_factory).run()

    archive = await _archive_by_number(db_session, number)
    assert archive is not None
    assert "TEAM_CANDIDATES_NOT_FOUND" not in _issue_codes(archive)
    assert "TEAM_CANDIDATE_FALLBACK_MANAGER" in _issue_codes(archive)
    team_level = (await _levels_by_code(db_session, archive.id))["team"]
    assert team_level.trainer_candidates == [
        {
            "employee_number": manager_number,
            "name": "M1TEST-车间主任",
            "position": "车间主任",
            "source_rule": "直属上级",
        }
    ]


async def test_probation_leader_is_stored_as_candidate(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    tag = unique_tag()
    dept = f"M1TEST-{tag}-一车间"
    leader_number = f"M1T-{tag}-LDR"
    await add_hr_employee(
        db_session, department=dept, position="萃取班长", status="试用期",
        number=leader_number, hire_date=LONG_TENURED,
    )
    number = await add_hr_employee(db_session, department=dept)
    await enable_auto_archive(db_session, gray_departments=[dept])

    await ArchiveScanner(shared_session_factory).run()

    archive = await _archive_by_number(db_session, number)
    assert archive is not None
    team_level = (await _levels_by_code(db_session, archive.id))["team"]
    assert [c["employee_number"] for c in team_level.trainer_candidates or []] == [
        leader_number
    ]
    assert "TEAM_CANDIDATES_NOT_FOUND" not in _issue_codes(archive)


# ── 进行中不重叠 ──


class _GatedSessionFactory:
    """第一次开会话时卡住，直到测试放行；用来把一轮扫描停在「进行中」。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()
        self.calls = 0

    def __call__(self) -> _GatedSessionFactory:
        return self

    async def __aenter__(self) -> AsyncSession:
        self.calls += 1
        self.entered.set()
        await self.gate.wait()
        return self._session

    async def __aexit__(self, *exc_info: object) -> None:
        return None


async def test_second_scan_is_rejected_while_one_is_running(
    db_session: AsyncSession,
) -> None:
    await upsert_raw_settings(db_session, {"archive.enabled_date": ""})
    factory: _GatedSessionFactory = _GatedSessionFactory(db_session)
    scanner = ArchiveScanner(factory)

    first_run = asyncio.create_task(scanner.run())
    await factory.entered.wait()
    with pytest.raises(ScanAlreadyRunningError):
        await scanner.run()

    factory.gate.set()
    first_stats = await first_run
    assert first_stats.enabled is False
    assert (await scanner.run()).enabled is False  # 锁已释放，可以再跑


# ── 内容版本与软删除 ──


async def test_scan_snapshots_the_latest_content_version_per_level(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    dept, number, _tag = await _seed_full_setup(db_session)
    # 公司级：补一版更新的（2 条）和一版更旧的（1 条）；部门级、班组级不动
    for version, texts in (
        ("2027-01-10", ("新版第一条", "新版第二条")),
        ("2026-01-01", ("旧版唯一一条",)),
    ):
        for item_no, text in enumerate(texts, start=1):
            db_session.add(
                TrainingContentItem(level_code="company", version=version, item_no=item_no, text=text)
            )
    await db_session.flush()

    stats = await ArchiveScanner(shared_session_factory).run()

    assert stats.built == 1
    archive = await _archive_by_number(db_session, number)
    assert archive is not None
    levels = await _levels_by_code(db_session, archive.id)
    assert levels["company"].training_content_version == "2027-01-10"
    assert levels["company"].training_content_snapshot == _expected_snapshot(
        ("新版第一条", "新版第二条")
    )
    # 没出新版的级次仍是种子版本
    assert levels["department"].training_content_version == SEED_VERSION
    assert levels["department"].training_content_snapshot == _expected_snapshot(DEPARTMENT_ITEMS)


async def test_soft_deleted_archive_does_not_block_rebuild(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    dept, number, _tag = await _seed_full_setup(db_session)
    scanner = ArchiveScanner(shared_session_factory)
    await scanner.run()
    old = await _archive_by_number(db_session, number)
    assert old is not None
    old.is_deleted = True  # 软删除：行还在，部分唯一索引放行同工号再建一份
    await db_session.flush()

    stats = await scanner.run()

    assert (stats.scanned, stats.built) == (1, 1)
    rows = (
        await db_session.execute(
            select(TrainingArchive).where(TrainingArchive.employee_number == number)
        )
    ).scalars().all()
    assert sorted(row.is_deleted for row in rows) == [False, True]
    for row in rows:  # 两份档案各自都带三行级次进度
        assert set(await _levels_by_code(db_session, row.id)) == {"company", "department", "team"}


async def test_departed_same_name_person_does_not_block_trainer_account(
    db_session: AsyncSession, shared_session_factory: SessionFactory
) -> None:
    """部门安全员本人在别的部门（安环科的人兼管多个车间），且有个离职的同名者：
    按姓名解析账号只看在岗员工，才对得上安全员本人。"""
    tag = unique_tag()
    dept = f"M1TEST-{tag}-一车间"
    office = f"M1TEST-{tag}-安环科"
    old_shop = f"M1TEST-{tag}-旧车间"
    officer_number = f"M1T-{tag}-OFF"
    departed_number = f"M1T-{tag}-OLD"
    number = await add_hr_employee(db_session, department=dept, hire_date=date(2026, 12, 2))
    await add_hr_employee(
        db_session, department=office, position="安全员", number=officer_number,
        name="M1TEST-安全员", hire_date=LONG_TENURED,
    )
    officer_id = await add_identity_user(
        db_session, name="M1TEST-安全员", employee_no=officer_number, department=office,
        feishu_user_id=f"m1u-{tag}-off",
    )
    await add_hr_employee(
        db_session, department=old_shop, position="操作工", number=departed_number,
        name="M1TEST-安全员", status="离职", hire_date=LONG_TENURED,
    )
    await add_identity_user(
        db_session, name="M1TEST-安全员", employee_no=departed_number, department=old_shop,
        feishu_user_id=f"m1u-{tag}-old",
    )
    await add_dept_officer(db_session, dept, safety_officer="M1TEST-安全员")
    await enable_auto_archive(db_session, gray_departments=[dept])

    stats = await ArchiveScanner(shared_session_factory).run()

    assert stats.built == 1
    archive = await _archive_by_number(db_session, number)
    assert archive is not None
    assert archive.department_trainer_name == "M1TEST-安全员"
    assert archive.department_trainer_feishu_user_id == officer_id
    assert "DEPT_OFFICER_FEISHU_UNRESOLVED" not in _issue_codes(archive)
