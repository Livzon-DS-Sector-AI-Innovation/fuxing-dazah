"""同工号并发与失败隔离：必须用真实提交的会话验证。

回滚事务模拟不了「两个事务同时插同一工号」，所以这几个用例自己开会话、真实提交，
teardown 再按本次的随机前缀物理删除（含把动过的模块设置还原），不留数据。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import Employee
from app.modules.hr.public_api import HrEmployeeBrief
from app.modules.safety.models import (
    CardDelivery,
    ExamSession,
    ModuleSetting,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.repository import upsert_raw_settings
from app.modules.safety.service.archive_builder import (
    ArchivePlan,
    create_archive,
    plan_archive,
)
from app.modules.safety.service.archive_scan import ArchiveScanner
from app.modules.safety.service.identity import IdentityResolver
from tests.conftest import _test_session_factory
from tests.modules.safety.conftest import unique_tag

# 这个夹具用真实提交（不走回滚）：动过的设置键先快照、结束还原。
# M4 教训：阶段 B 在开发库里开着公司级考试，夹具没快照考试键 → 并发用例看到
# 考试开着，闸门改走「待考试」。凡影响闸门/调度行为的键都要进这份清单。
_SETTING_KEYS = (
    "archive.enabled_date",
    "archive.gray_departments",
    "push.enabled",
    "exam.company_enabled",
    "exam.company_paper",
    "sign.typed_stroke_threshold",
    "sign.typed_uncertain_band",
    "sign.max_returns",
    "correction.recipient_employee_no",
    "correction.recipient_warning",
    "followup.daily_time",
    "followup.repeat_days",
    "followup.unreached_days",
    "followup.team_confirm_days",
    "followup.task_days",
    "followup.complete_days",
    "followup.exam_hours",
    "followup.no_exam_days",
    "followup.score_error_hours",
    "followup.sign_hours",
    "followup.work_cert_hours",
    "followup.last_run_date",
    "exam.last_score_fetch_error_at",
)
_LONG_TENURED = date(2018, 3, 1)

type SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


@dataclass(slots=True)
class CommittedEnv:
    tag: str
    dept: str

    @property
    def factory(self) -> SessionFactory:
        """每次开一个真实会话的工厂（与生产同形）。"""
        return _CommittedFactory()

    def number(self, suffix: str) -> str:
        return f"M1T-{self.tag}-{suffix}"

    async def add_employee(
        self, suffix: str, *, position: str = "萃取操作工"
    ) -> str:
        """真实提交一名在建档范围内的员工，返回工号。"""
        number = self.number(suffix)
        async with _test_session_factory() as db:
            db.add(
                Employee(
                    employee_number=number,
                    name=f"M1TEST-{number}",
                    department=self.dept,
                    position=position,
                    status="在职",
                    hire_date=date(2026, 12, 5),
                )
            )
            await db.commit()
        return number


class _CommittedSession:
    """一次 `async with factory()` 的会话上下文：自己的会话，进出自理。"""

    def __init__(self, factory: _CommittedFactory) -> None:
        self._factory = factory
        self._session: AsyncSession | None = None

    async def __aenter__(self) -> AsyncSession:
        self._session = _test_session_factory()
        session = await self._session.__aenter__()
        self._factory.entered(session)
        return session

    async def __aexit__(self, *exc_info: object) -> None:
        assert self._session is not None
        await self._session.__aexit__(*exc_info)


class _CommittedFactory:
    """与生产同形的会话工厂：每次调用开一个真实会话、真实提交。

    每次调用返回独立的上下文对象——两个并发的 `async with` 各有各的会话。
    （原来是单槽 self._session：并发下后进的把先进的槽位顶掉，先进的退出时
    会关掉别人的会话，行锁的串行化随之失效。）
    """

    def __init__(self) -> None:
        self.calls = 0

    def entered(self, session: AsyncSession) -> None:
        """第 N 个会话进入时的钩子（_FailNthCommitFactory 覆写）。"""

    def __call__(self) -> _CommittedSession:
        return _CommittedSession(self)


class _FailNthCommitFactory(_CommittedFactory):
    """第 N 次开会话时让这个会话的 commit 抛错，模拟某一个人写入失败。"""

    def __init__(self, fail_on_call: int) -> None:
        super().__init__()
        self.fail_on_call = fail_on_call

    def entered(self, session: AsyncSession) -> None:
        self.calls += 1
        if self.calls == self.fail_on_call:

            async def _boom() -> None:
                raise RuntimeError("模拟写入失败")

            session.commit = _boom  # type: ignore[method-assign]


@pytest.fixture
async def committed_env() -> AsyncIterator[CommittedEnv]:
    """真实提交的测试环境：只动本次前缀内的行；模块设置先快照、结束后还原。"""
    tag = unique_tag()
    env = CommittedEnv(tag=tag, dept=f"M1TEST-{tag}-一车间")

    async with _test_session_factory() as db:
        rows = (
            await db.execute(select(ModuleSetting).where(ModuleSetting.key.in_(_SETTING_KEYS)))
        ).scalars().all()
        before = {row.key: (row.value, bool(row.is_deleted)) for row in rows}
        await upsert_raw_settings(
            db,
            {
                "archive.enabled_date": "2026-12-01",
                "archive.gray_departments": f'["{env.dept}"]',
                # 并发用例需要 M2 原路（完成即放行）：考试开关清空，推送关掉
                "exam.company_enabled": "",
                "exam.company_paper": "",
                "push.enabled": "",
            },
        )
        await db.commit()

    try:
        yield env
    finally:
        async with _test_session_factory() as db:
            like = f"M1T-{tag}%"
            archive_ids = select(TrainingArchive.id).where(
                TrainingArchive.employee_number.like(like)
            )
            await db.execute(
                delete(CardDelivery).where(CardDelivery.archive_id.in_(archive_ids))
            )
            await db.execute(
                delete(ExamSession).where(ExamSession.archive_id.in_(archive_ids))
            )
            await db.execute(
                delete(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id.in_(archive_ids)
                )
            )
            await db.execute(
                delete(TrainingArchive).where(TrainingArchive.employee_number.like(like))
            )
            await db.execute(
                delete(Employee).where(Employee.employee_number.like(like))
            )
            for key in _SETTING_KEYS:
                if key in before:
                    await upsert_raw_settings(
                        db, {key: before[key][0]}
                    )
                    row = (
                        await db.execute(
                            select(ModuleSetting).where(ModuleSetting.key == key)
                        )
                    ).scalar_one()
                    row.is_deleted = before[key][1]
                else:
                    await db.execute(delete(ModuleSetting).where(ModuleSetting.key == key))
            await db.commit()


async def _count_archives(env: CommittedEnv, number: str) -> int:
    async with _test_session_factory() as db:
        return int(
            (
                await db.execute(
                    select(func.count()).select_from(TrainingArchive).where(
                        TrainingArchive.employee_number == number
                    )
                )
            ).scalar_one()
        )


async def _count_levels(env: CommittedEnv, number: str) -> int:
    async with _test_session_factory() as db:
        archive_ids = select(TrainingArchive.id).where(
            TrainingArchive.employee_number == number
        )
        return int(
            (
                await db.execute(
                    select(func.count()).select_from(TrainingLevelProgress).where(
                        TrainingLevelProgress.archive_id.in_(archive_ids)
                    )
                )
            ).scalar_one()
        )


# ── 并发：同工号只能建一次 ──


def _plan(number: str, dept: str) -> ArchivePlan:
    """给一名员工算出档案计划（不带任何培训师配置）。"""
    employee = HrEmployeeBrief(
        employee_number=number,
        name=f"M1TEST-{number}",
        department=dept,
        position="萃取操作工",
        status="在职",
        hire_date=date(2026, 12, 5),
        direct_manager_name=None,
    )
    return plan_archive(
        employee,
        profile=None,
        hr_department=None,
        safety_officer_name=None,
        company_trainer_name=None,
        default_officer_name=None,
        employees=[employee],
        resolver=IdentityResolver([]),
        content={},
    )


async def test_concurrent_scans_never_produce_two_archives(
    committed_env: CommittedEnv,
) -> None:
    """两个扫描器（相当于两个进程）同时给同一个人建档：最终恰好一份档案、三行进度。

    谁先谁后取决于连接时序，这里只断言不变量；撞索引那一支的确定性行为见下一个用例。
    """
    number = await committed_env.add_employee("NEW")

    first, second = await asyncio.gather(
        ArchiveScanner(committed_env.factory).run(),
        ArchiveScanner(committed_env.factory).run(),
    )

    assert first.enabled and second.enabled
    assert first.built + second.built == 1
    assert first.failed == 0 and second.failed == 0
    assert await _count_archives(committed_env, number) == 1
    assert await _count_levels(committed_env, number) == 3


async def test_second_insert_waits_for_the_first_transaction_then_fails(
    committed_env: CommittedEnv,
) -> None:
    """确定性复现撞索引：甲插入后未提交，乙的插入被数据库挡住；甲提交后乙失败。"""
    number = await committed_env.add_employee("NEW")
    dept = committed_env.dept

    async with committed_env.factory() as first_db:
        await create_archive(first_db, _plan(number, dept))  # 已插入，尚未提交

        async def second_attempt() -> str:
            try:
                async with committed_env.factory() as second_db:
                    try:
                        await create_archive(second_db, _plan(number, dept))
                        await second_db.commit()
                    except Exception:
                        await second_db.rollback()
                        raise
            except IntegrityError:
                return "integrity_error"
            return "built"

        second_task = asyncio.create_task(second_attempt())
        await asyncio.sleep(0.3)  # 给乙足够时间发出插入；它会被甲的未提交行挡住
        assert not second_task.done(), "乙不应在甲提交前完成"

        await first_db.commit()
        assert await second_task == "integrity_error"

    assert await _count_archives(committed_env, number) == 1
    assert await _count_levels(committed_env, number) == 3


# ── 撞档案编号：按重复计，不算失败 ──


async def test_archive_number_collision_is_counted_as_duplicate(
    committed_env: CommittedEnv,
) -> None:
    """另一个工号已经占用了同样的档案编号（同年入职、工号重录过的遗留数据）。"""
    number = await committed_env.add_employee("NEW")
    async with _test_session_factory() as db:
        db.add(
            TrainingArchive(
                archive_no=f"2026-{number}",
                employee_number=committed_env.number("OLD"),
                name="M1TEST-占号的人",
                department=committed_env.dept,
                position="萃取操作工",
                hire_date=_LONG_TENURED,
                overall_status="待启动",
                current_level="company",
            )
        )
        await db.commit()

    stats = await ArchiveScanner(committed_env.factory).run()

    assert (stats.scanned, stats.built, stats.duplicates, stats.failed) == (1, 0, 1, 0)
    assert await _count_archives(committed_env, number) == 0


# ── 失败隔离：一个人写失败不影响其他人 ──


async def test_one_failed_build_does_not_block_the_others(
    committed_env: CommittedEnv,
) -> None:
    first_number = await committed_env.add_employee("N1")
    second_number = await committed_env.add_employee("N2")
    # 第 1 次开会话读设置，第 2 次读建档范围，第 3 次是第一个人的写入会话
    factory = _FailNthCommitFactory(fail_on_call=3)

    stats = await ArchiveScanner(factory).run()

    assert (stats.scanned, stats.built, stats.failed) == (2, 1, 1)
    assert await _count_archives(committed_env, first_number) + await _count_archives(
        committed_env, second_number
    ) == 1
    # 失败的那个人没有被留下半截数据
    for number in (first_number, second_number):
        if await _count_archives(committed_env, number) == 0:
            assert await _count_levels(committed_env, number) == 0


async def test_scan_after_restart_picks_up_the_employee_that_failed(
    committed_env: CommittedEnv,
) -> None:
    """上一轮写入失败的人，下一轮照常补建。"""
    number = await committed_env.add_employee("NEW")
    failed_round = await ArchiveScanner(_FailNthCommitFactory(fail_on_call=3)).run()
    assert failed_round.failed == 1

    retry = await ArchiveScanner(committed_env.factory).run()

    assert (retry.scanned, retry.built, retry.failed) == (1, 1, 0)
    assert await _count_archives(committed_env, number) == 1



async def test_concurrent_clicks_on_the_same_card_leave_one_trace(
    committed_env: CommittedEnv,
) -> None:
    """同卡两个回调并发处理：行锁让后到的按「已处理」拒绝，级次只推进一次。

    M2 遗留问题的回归：没有行锁时两个事务都能读到「培训中」，各走各的会多一条留痕。
    """
    from app.modules.safety.feishu.ws_client import CardCallbackEvent
    from app.modules.safety.models import CardDelivery
    from app.modules.safety.service import card_actions
    from tests.modules.safety.test_card_actions_flow import click

    tag = committed_env.tag
    async with _test_session_factory() as db:
        archive = TrainingArchive(
            archive_no=f"2026-M1T-{tag}-LCK",
            employee_number=committed_env.number("LCK"),
            name=f"M1TEST-{tag}-并发工",
            department=committed_env.dept,
            position="萃取操作工",
            hire_date=date(2026, 12, 5),
            overall_status="引导中",
            current_level="company",
        )
        db.add(archive)
        await db.flush()
        db.add(
            TrainingLevelProgress(
                archive_id=archive.id,
                level_code="company",
                level_status="培训中",
                required_hours=8,
            )
        )
        db.add(
            TrainingLevelProgress(
                archive_id=archive.id,
                level_code="department",
                level_status="待启动",
                required_hours=16,
            )
        )
        db.add(
            TrainingLevelProgress(
                archive_id=archive.id,
                level_code="team",
                level_status="待启动",
                required_hours=48,
            )
        )
        delivery = CardDelivery(
            archive_id=archive.id,
            card_type="task",
            level_code="company",
            audience="company_trainer",
            dedupe_key=f"task:{archive.id}:company:lck",
            status="sent",
            message_id=f"mid-lock-{tag}",
            recipient_feishu_user_id="u_trainer",
        )
        db.add(delivery)
        await db.commit()
        archive_id, delivery_id, message_id = archive.id, delivery.id, delivery.message_id

    def make_event() -> CardCallbackEvent:
        return click(
            str(message_id),
            user="u_trainer",
            action="complete",
            token=str(delivery_id),
            form={"hours": "8"},
        )

    first, second = await asyncio.gather(
        card_actions.process_card_action(committed_env.factory, make_event()),
        card_actions.process_card_action(committed_env.factory, make_event()),
    )

    statuses = sorted([first.status, second.status])
    assert statuses == ["done", "rejected"]  # 一个推进、一个按已处理拒绝
    async with _test_session_factory() as db:
        rows = (
            await db.execute(
                select(TrainingLevelProgress).where(
                    TrainingLevelProgress.archive_id == archive_id,
                    TrainingLevelProgress.level_code == "company",
                )
            )
        ).scalars().all()
        assert rows[0].level_status == "待签字"  # M4 签字闸门：完成即待签字
        from app.modules.safety.models import ArchiveChangeLog

        traces = (
            await db.execute(
                select(func.count()).select_from(ArchiveChangeLog).where(
                    ArchiveChangeLog.archive_id == archive_id,
                    ArchiveChangeLog.entity == "level_progress",
                    ArchiveChangeLog.field_name == "level_status",
                )
            )
        ).scalar_one()
        assert traces == 1  # 只推进一次、只留一条


async def test_concurrent_confirms_archive_only_once(committed_env: CommittedEnv) -> None:
    """并发两次「确认归档」：加锁后重读档案再判断，只归档一次（验收问题 9）。

    修前的次序是先读档案、后加级次行锁——后到的回调拿着加锁前的旧状态，
    会把同一份档案归档两遍。
    """
    from sqlalchemy import func, select

    from app.modules.safety.constants import (
        SIGN_CAPTURED,
        SIGN_LEVEL_WORK_CERT,
        SIGN_ROLE_MANAGER,
        STATUS_ARCHIVED,
    )
    from app.modules.safety.feishu.ws_client import CardCallbackEvent
    from app.modules.safety.models import (
        ArchiveChangeLog,
        CardDelivery,
        SignRecord,
        TrainingArchive,
        TrainingLevelProgress,
    )
    from app.modules.safety.service import card_actions
    from tests.modules.safety.test_card_actions_flow import click

    tag = committed_env.tag
    async with _test_session_factory() as db:
        archive = TrainingArchive(
            archive_no=f"2026-M1T-{tag}-ARC",
            employee_number=committed_env.number("ARC"),
            name=f"M1TEST-{tag}-归档工",
            department=committed_env.dept,
            position="萃取操作工",
            hire_date=date(2026, 12, 5),
            overall_status="待签上岗证",
            current_level="team",
        )
        db.add(archive)
        await db.flush()
        for level_code, hours in (("company", 8), ("department", 16), ("team", 48)):
            db.add(
                TrainingLevelProgress(
                    archive_id=archive.id,
                    level_code=level_code,
                    level_status="已完成",
                    required_hours=hours,
                )
            )
        db.add(
            SignRecord(
                archive_id=archive.id,
                level_code=SIGN_LEVEL_WORK_CERT,
                sign_role=SIGN_ROLE_MANAGER,
                status=SIGN_CAPTURED,
            )
        )
        delivery = CardDelivery(
            archive_id=archive.id,
            card_type="final",
            audience="safety_office",
            dedupe_key=f"final:{archive.id}",
            status="sent",
            message_id=f"mid-arc-{tag}",
            recipient_feishu_user_id="u_safety",
        )
        db.add(delivery)
        await db.commit()
        archive_id, delivery_id, message_id = archive.id, delivery.id, delivery.message_id

    def make_event() -> CardCallbackEvent:
        return click(
            str(message_id), user="u_safety", action="confirm_archive", token=str(delivery_id)
        )

    first, second = await asyncio.gather(
        card_actions.process_card_action(committed_env.factory, make_event()),
        card_actions.process_card_action(committed_env.factory, make_event()),
    )

    statuses = sorted([first.status, second.status])
    assert statuses == ["done", "done"]  # 一个归档、一个按「已归档」幂等返回
    async with _test_session_factory() as db:
        stored = await db.get(TrainingArchive, archive_id)
        assert stored is not None and stored.overall_status == STATUS_ARCHIVED
        traces = (
            await db.execute(
                select(func.count()).select_from(ArchiveChangeLog).where(
                    ArchiveChangeLog.archive_id == archive_id,
                    ArchiveChangeLog.field_name == "overall_status",
                )
            )
        ).scalar_one()
        assert traces == 1  # 只归档一次、只留一条
