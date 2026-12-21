"""责任书催签／每周催办／年度自动发起／入职补签钩子／按需导出（R1-T08）。

只测外部行为：排出去的卡（去重键与版次）、任务与记录的生成、设置标记的写回、
接口响应与权限。飞书侧不进本文件的作用域（建行/发卡链路在 test_resp_flow）。
"""

from __future__ import annotations

import io
import uuid
import zipfile
from datetime import date, datetime
from types import SimpleNamespace

from httpx import AsyncClient
from openpyxl import load_workbook
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ
from app.modules.safety.constants import (
    CARD_RESP_NOTICE,
    CARD_RESP_SIGN,
    RESP_STATUS_FROZEN,
    RESP_STATUS_PENDING_SIGN,
    RESP_STATUS_ROW_PENDING,
    RESP_TASK_KIND_ANNUAL,
    RESP_TASK_KIND_ONBOARDING,
)
from app.modules.safety.models import RespSignature, RespTask
from app.modules.safety.repository import (
    find_card_delivery_by_dedupe_key,
    upsert_raw_settings,
)
from app.modules.safety.service import resp_onboarding, resp_reminders
from app.modules.safety.service.config import (
    KEY_CORRECTION_RECIPIENT_NO,
    KEY_RESP_AUTO_ANNUAL_ENABLED,
    KEY_RESP_AUTO_ENROLL_NEW,
    KEY_RESP_ENABLED,
    KEY_RESP_REMINDER_ENABLED,
    KEY_RESP_REMINDER_WEEKDAY,
    load_settings,
)
from app.modules.safety.service.outbox import resp_notice_key, resp_sign_card_key
from app.modules.safety.service.resp_export import RESP_EXPORT_MAX_ARCHIVES
from app.platform.identity.models import User
from tests.modules.safety.conftest import (
    add_hr_employee,
    add_identity_user,
    unique_tag,
)
from tests.modules.safety.test_resp_flow import make_template
from tests.modules.safety.test_resp_ledger import _seed

#: 2026-12-07 是周一；2026-12-08 是周二
MONDAY = datetime(2026, 12, 7, 9, 0, tzinfo=APP_TZ)
TUESDAY = datetime(2026, 12, 8, 9, 0, tzinfo=APP_TZ)


async def _make_granted_records(
    db: AsyncSession,
    template,
    operator: User,
    *,
    count: int = 2,
    year: int = 2027,
) -> tuple[RespTask, list[RespSignature]]:
    """一条任务＋count 条「已建行、已授权、首张卡已排」的待签记录（催签的目标人群）。"""
    tag = unique_tag()
    task = RespTask(
        title=f"{year} 年度责任书签订（{tag}）",
        year=year,
        template_id=template.id,
        template_version=template.version,
        template_sha256=template.sha256,
        scope_kind="all",
        kind=RESP_TASK_KIND_ANNUAL,
        status="in_progress",
        total_count=count,
        created_by=operator.id,
    )
    db.add(task)
    await db.flush()
    records = []
    for index in range(count):
        record = RespSignature(
            task_id=task.id,
            employee_no=f"RSP-{tag}-{index:02d}",
            employee_name=f"张催{index}",
            department="一车间",
            feishu_user_id=f"u_remind{index}_{tag.lower()}",
            resp_no=f"RZS-{year}-{tag[:4]}{index:02d}",
            bitable_record_id=f"rec{tag.lower()}{index}",
            status=RESP_STATUS_PENDING_SIGN,
            card_edition=1,
        )
        db.add(record)
        records.append(record)
    await db.flush()
    return task, records


# ── 手动催签 ──


async def test_remind_requeues_unsigned_with_next_edition(
    db_client: AsyncClient, db_session: AsyncSession, operator: User
) -> None:
    template = await make_template(db_session, operator)
    task, records = await _make_granted_records(db_session, template, operator)

    res = await db_client.post(f"/api/v1/safety/resp/tasks/{task.id}/remind")
    assert res.status_code == 200
    assert res.json()["data"]["queued"] == 2

    for record in records:
        await db_session.refresh(record)
        assert record.card_edition == 2  # 版次升到 2
        delivery = await find_card_delivery_by_dedupe_key(
            db_session, resp_sign_card_key(record.id, 2)
        )
        assert delivery is not None
        assert delivery.card_type == CARD_RESP_SIGN
        assert delivery.recipient_feishu_user_id == record.feishu_user_id

    # 再催一次：管理员有意的催办要真的再发一轮（版次再升一档，各发各的）
    res = await db_client.post(f"/api/v1/safety/resp/tasks/{task.id}/remind")
    assert res.status_code == 200
    assert res.json()["data"]["queued"] == 2
    for record in records:
        await db_session.refresh(record)
        assert record.card_edition == 3
        assert (
            await find_card_delivery_by_dedupe_key(db_session, resp_sign_card_key(record.id, 2))
        ) is not None
        assert (
            await find_card_delivery_by_dedupe_key(db_session, resp_sign_card_key(record.id, 3))
        ) is not None


async def test_remind_same_edition_enqueues_only_once(
    db_session: AsyncSession, shared_session_factory, operator: User
) -> None:
    """去重键防的是「同一版次重复入队」（并发催办撞车）：撞到的拿不到 created、不升版。"""
    from app.modules.safety.service.resp_flow import queue_sign_card

    template = await make_template(db_session, operator)
    _task, records = await _make_granted_records(db_session, template, operator, count=1)
    record = records[0]
    stale = RespSignature(id=record.id, card_edition=1)  # 并发方的旧快照（版次还是 1）

    first = await queue_sign_card(db_session, record)
    second = await queue_sign_card(db_session, stale)
    await db_session.flush()

    assert first is True
    assert second is False  # 同一版次已有卡在表里：不重复入队、不升版
    await db_session.refresh(record)
    assert record.card_edition == 2


async def test_remind_skips_unbuilt_and_signed_records(
    db_client: AsyncClient, db_session: AsyncSession, operator: User
) -> None:
    template = await make_template(db_session, operator)
    task, _records = await _make_granted_records(db_session, template, operator, count=1)
    # 还没建行的（第一张卡归建行轮排）与已固化的都不进催签
    tag = unique_tag()
    for status, edition in ((RESP_STATUS_ROW_PENDING, 0), (RESP_STATUS_FROZEN, 1)):
        db_session.add(
            RespSignature(
                task_id=task.id,
                employee_no=f"RSP-{tag}-{status}",
                employee_name=f"张{status}",
                department="一车间",
                feishu_user_id=f"u_x_{tag.lower()}",
                resp_no=f"RZS-2027-{tag[:4]}X{edition}",
                bitable_record_id=f"rec{tag.lower()}x",
                status=status,
                card_edition=edition,
            )
        )
    await db_session.flush()

    res = await db_client.post(f"/api/v1/safety/resp/tasks/{task.id}/remind")
    assert res.status_code == 200
    assert res.json()["data"]["queued"] == 1  # 只有那条待签的


async def test_remind_requires_manage_permission(
    db_client: AsyncClient, db_session: AsyncSession, operator: User, no_safety_permissions
) -> None:
    template = await make_template(db_session, operator)
    task, _records = await _make_granted_records(db_session, template, operator, count=1)
    res = await db_client.post(f"/api/v1/safety/resp/tasks/{task.id}/remind")
    assert res.status_code == 403


async def test_remind_unknown_task_404(db_client: AsyncClient) -> None:
    res = await db_client.post(f"/api/v1/safety/resp/tasks/{uuid.uuid4()}/remind")
    assert res.status_code == 404


# ── 每周自动催办 ──


async def test_weekly_reminder_queues_on_configured_weekday(
    db_session: AsyncSession, shared_session_factory, operator: User
) -> None:
    await upsert_raw_settings(db_session, {KEY_RESP_ENABLED: "true"})
    template = await make_template(db_session, operator)
    _task, records = await _make_granted_records(db_session, template, operator)

    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: MONDAY
    )

    assert stats.reminded == 2
    assert stats.annual_created == 0
    for record in records:
        await db_session.refresh(record)
        assert record.card_edition == 2
    settings = await load_settings(db_session)
    assert settings.resp_reminder_last_run_date == "2026-12-07"

    # 当天再跑：不再催（已跑标记）
    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: MONDAY
    )
    assert stats.reminded == 0

    # 换到周二：星期不匹配，也不催
    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: TUESDAY
    )
    assert stats.reminded == 0


async def test_weekly_reminder_switch_off_means_no_cards_and_no_marker(
    db_session: AsyncSession, shared_session_factory, operator: User
) -> None:
    await upsert_raw_settings(
        db_session, {KEY_RESP_ENABLED: "true", KEY_RESP_REMINDER_ENABLED: "false"}
    )
    template = await make_template(db_session, operator)
    _task, records = await _make_granted_records(db_session, template, operator)

    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: MONDAY
    )

    assert stats.reminded == 0
    for record in records:
        await db_session.refresh(record)
        assert record.card_edition == 1  # 版次没动
    settings = await load_settings(db_session)
    assert settings.resp_reminder_last_run_date == ""  # 标记没写


async def test_weekly_reminder_weekday_setting_is_honoured(
    db_session: AsyncSession, shared_session_factory, operator: User
) -> None:
    await upsert_raw_settings(
        db_session, {KEY_RESP_ENABLED: "true", KEY_RESP_REMINDER_WEEKDAY: "2"}
    )  # 改成周二催办
    template = await make_template(db_session, operator)
    _task, _records = await _make_granted_records(db_session, template, operator)

    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: MONDAY
    )
    assert stats.reminded == 0  # 周一不催

    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: TUESDAY
    )
    assert stats.reminded == 2  # 周二催


async def test_weekly_reminder_resp_switch_off_skips_everything(
    db_session: AsyncSession, shared_session_factory, operator: User
) -> None:
    template = await make_template(db_session, operator)
    _task, _records = await _make_granted_records(db_session, template, operator)

    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: MONDAY
    )

    assert stats.skipped_reason == "责任书签发开关未打开"
    assert stats.reminded == 0
    assert stats.annual_created == 0
    settings = await load_settings(db_session)
    assert settings.resp_reminder_last_run_date == ""


# ── 年度自动发起 ──


async def _enable_auto_annual(db: AsyncSession, *, annual_date: str, weekday: str = "1") -> None:
    await upsert_raw_settings(
        db,
        {
            KEY_RESP_ENABLED: "true",
            KEY_RESP_AUTO_ANNUAL_ENABLED: "true",
            "resp.auto_annual_date": annual_date,
            KEY_RESP_REMINDER_WEEKDAY: weekday,
            KEY_RESP_REMINDER_ENABLED: "false",  # 只看年度发起，不混每周催办
        },
    )


async def _annual_task_ids(db: AsyncSession) -> set[uuid.UUID]:
    return set(
        (
            await db.execute(
                select(RespTask.id).where(RespTask.kind == RESP_TASK_KIND_ANNUAL)
            )
        )
        .scalars()
        .all()
    )


async def _make_employees(
    db: AsyncSession, *, with_account: int, without_account: int
) -> tuple[list[str], list[str]]:
    """造一组在职员工，返回（有飞书账号的工号, 没账号的工号）。"""
    dept = f"R1TEST-年度车间{unique_tag()}"
    resolved: list[str] = []
    unresolved: list[str] = []
    for index in range(with_account):
        name = f"R1ATEST-年度{unique_tag()}-{index}"
        number = await add_hr_employee(db, department=dept, name=name)
        await add_identity_user(db, name=name, employee_no=number, department=dept)
        resolved.append(number)
    for index in range(without_account):
        unresolved.append(
            await add_hr_employee(
                db, department=dept, name=f"R1ATEST-无账号{unique_tag()}-{index}"
            )
        )
    return resolved, unresolved


async def test_annual_initiate_disabled_means_zero_action(
    db_session: AsyncSession, shared_session_factory, operator: User
) -> None:
    await upsert_raw_settings(
        db_session,
        {KEY_RESP_ENABLED: "true", KEY_RESP_REMINDER_ENABLED: "false"},  # 自动发起默认关
    )
    await make_template(db_session, operator)
    before = await _annual_task_ids(db_session)

    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: MONDAY
    )

    assert stats.annual_created == 0
    assert await _annual_task_ids(db_session) == before  # 没建新任务
    settings = await load_settings(db_session)
    assert settings.resp_reminder_last_run_date == ""  # 标记没写


async def test_annual_initiate_creates_task_and_notifies_recipient(
    db_session: AsyncSession, shared_session_factory, operator: User
) -> None:
    template = await make_template(db_session, operator)
    resolved, _unresolved = await _make_employees(
        db_session, with_account=2, without_account=1
    )
    recipient_number = await add_hr_employee(
        db_session, department=f"R1TEST-安环科{unique_tag()}", name=f"R1ATEST-收件人{unique_tag()}"
    )
    recipient_id = await add_identity_user(
        db_session, name=f"R1ATEST-收件人{unique_tag()}", employee_no=recipient_number
    )
    await _enable_auto_annual(db_session, annual_date="12-01")  # 已过点
    await upsert_raw_settings(db_session, {KEY_CORRECTION_RECIPIENT_NO: recipient_number})

    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: MONDAY
    )

    assert stats.annual_created == 1
    assert stats.annual_notified == 1
    task = await db_session.scalar(
        select(RespTask)
        .where(RespTask.kind == RESP_TASK_KIND_ANNUAL, RespTask.year == 2026)
        .order_by(RespTask.created_at.desc())
        .limit(1)
    )
    assert task is not None
    assert "自动发起" in task.title
    assert task.template_id == template.id
    created = (
        await db_session.execute(
            select(RespSignature.employee_no).where(RespSignature.task_id == task.id)
        )
    ).scalars().all()
    assert set(resolved) <= set(created)  # 全员范围：有账号的都进了
    assert task.total_count == len(created)
    # 通知卡：收件人在入队时就定好（待补正卡收件人）
    delivery = await find_card_delivery_by_dedupe_key(
        db_session, resp_notice_key("annual:2026")
    )
    assert delivery is not None
    assert delivery.card_type == CARD_RESP_NOTICE
    assert delivery.recipient_feishu_user_id == recipient_id
    # 标记写当天：再跑不重复发起
    settings = await load_settings(db_session)
    assert settings.resp_reminder_last_run_date == "2026-12-07"
    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: MONDAY
    )
    assert stats.annual_created == 0


async def test_annual_initiate_without_resolvable_recipient_still_initiates(
    db_session: AsyncSession,
    shared_session_factory,
    operator: User,
    app_logs,
) -> None:
    await make_template(db_session, operator)
    await _make_employees(db_session, with_account=1, without_account=0)
    await _enable_auto_annual(db_session, annual_date="12-01")
    # 不配收件人、也没有公司级培训师：解析不到 → 只留日志，发起不炸

    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: MONDAY
    )

    assert stats.annual_created == 1
    assert stats.annual_notified == 0
    assert any("收件人" in record.getMessage() for record in app_logs.records)


async def test_annual_initiate_skips_when_in_progress_task_exists(
    db_session: AsyncSession, shared_session_factory, operator: User
) -> None:
    template = await make_template(db_session, operator)
    await _make_granted_records(
        db_session, template, operator, count=1, year=2026
    )  # 今年已有进行中的年度任务
    await _enable_auto_annual(db_session, annual_date="12-01")

    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: MONDAY
    )

    assert stats.annual_created == 0  # 不重复发起
    settings = await load_settings(db_session)
    assert settings.resp_reminder_last_run_date == "2026-12-07"  # 但标记照写（当年视为已处理）


async def test_annual_initiate_not_before_date_and_not_without_template(
    db_session: AsyncSession, shared_session_factory, operator: User
) -> None:
    template = await make_template(db_session, operator)
    await _enable_auto_annual(db_session, annual_date="12-31")  # 还没到点

    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: MONDAY
    )
    assert stats.annual_created == 0
    settings = await load_settings(db_session)
    assert settings.resp_reminder_last_run_date == ""

    # 到了点但没有启用中的模板：不发起，也不写标记（配好模板下一轮接着发起）
    template.status = "retired"
    await upsert_raw_settings(db_session, {"resp.auto_annual_date": "12-01"})
    await db_session.flush()
    stats = await resp_reminders.run_scheduled_reminders(
        shared_session_factory, clock=lambda: MONDAY
    )
    assert stats.annual_created == 0
    settings = await load_settings(db_session)
    assert settings.resp_reminder_last_run_date == ""


# ── 入职自动补签钩子 ──


def _plan_for(number: str, name: str, dept: str):
    """建档计划：单人、无培训师线索（钩子测试只关心建档收尾）。"""
    from app.modules.hr.public_api import HrEmployeeBrief
    from app.modules.safety.service.archive_builder import plan_archive
    from app.modules.safety.service.identity import IdentityResolver

    employee = HrEmployeeBrief(
        employee_number=number,
        name=name,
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


async def test_onboarding_hook_creates_task_and_record_via_archive_build(
    db_session: AsyncSession, operator: User
) -> None:
    from app.modules.safety.service.archive_builder import create_archive

    dept = f"R1TEST-入职车间{unique_tag()}"
    name = f"R1ATEST-新人{unique_tag()}"
    number = await add_hr_employee(db_session, department=dept, name=name)
    await add_identity_user(db_session, name=name, employee_no=number, department=dept)
    template = await make_template(db_session, operator)

    archive = await create_archive(db_session, _plan_for(number, name, dept))

    task = await db_session.scalar(
        select(RespTask).where(RespTask.kind == RESP_TASK_KIND_ONBOARDING, RespTask.year == 2026)
    )
    assert task is not None
    assert task.title == "2026 入职责任书补签"
    assert task.template_sha256 == template.sha256
    record = await db_session.scalar(
        select(RespSignature).where(RespSignature.task_id == task.id)
    )
    assert record is not None
    assert record.employee_no == number
    assert record.status == RESP_STATUS_ROW_PENDING  # 建行轮接手
    assert record.attachment_sha256 == template.sha256
    assert task.total_count == 1
    assert archive.id is not None


async def test_onboarding_hook_numbering_continues_year_sequence(
    db_session: AsyncSession, operator: User
) -> None:
    dept = f"R1TEST-入职车间{unique_tag()}"
    name = f"R1ATEST-新人二{unique_tag()}"
    number = await add_hr_employee(db_session, department=dept, name=name)
    await add_identity_user(db_session, name=name, employee_no=number, department=dept)
    template = await make_template(db_session, operator)
    # 该年度已有编号用到某个序号：补签记录要续这个序列
    tag = unique_tag().lower()
    seed_seq = 900000 + (int(tag[:2], 16) % 99) * 100  # 每次运行不同的已用序号
    seed_task = RespTask(
        title=f"占位任务{tag}",
        year=2026,
        template_id=template.id,
        template_version=template.version,
        template_sha256=template.sha256,
        scope_kind="all",
        created_by=None,
    )
    db_session.add(seed_task)
    await db_session.flush()
    db_session.add(
        RespSignature(
            task_id=seed_task.id,
            employee_no=f"RSP-{tag}",
            employee_name="占位",
            department="一车间",
            feishu_user_id=f"u_seed_{tag}",
            resp_no=f"RZS-2026-{seed_seq:06d}",
        )
    )
    await db_session.flush()

    enrolled = await resp_onboarding.enroll_after_archive(
        db_session,
        SimpleNamespace(
            employee_number=number, name=name, department=dept, hire_date=date(2026, 12, 5)
        ),
    )
    assert enrolled is True
    record = await db_session.scalar(
        select(RespSignature).where(RespSignature.employee_no == number)
    )
    assert record is not None
    assert record.resp_no.startswith("RZS-2026-")
    max_used = await db_session.scalar(
        select(func.max(RespSignature.resp_no)).where(
            RespSignature.resp_no.like("RZS-2026-%")
        )
    )
    assert max_used is not None and record.resp_no == max_used  # 全年最大号就是这条（续号）


async def test_onboarding_hook_switch_off_means_zero_action(
    db_session: AsyncSession, operator: User
) -> None:
    await upsert_raw_settings(db_session, {KEY_RESP_AUTO_ENROLL_NEW: "false"})
    dept = f"R1TEST-入职车间{unique_tag()}"
    name = f"R1ATEST-新人三{unique_tag()}"
    number = await add_hr_employee(db_session, department=dept, name=name)
    await add_identity_user(db_session, name=name, employee_no=number, department=dept)
    await make_template(db_session, operator)

    enrolled = await resp_onboarding.enroll_after_archive(
        db_session,
        SimpleNamespace(
            employee_number=number, name=name, department=dept, hire_date=date(2026, 12, 5)
        ),
    )

    assert enrolled is False
    task = await db_session.scalar(
        select(RespTask).where(
                RespTask.kind == RESP_TASK_KIND_ONBOARDING,
                RespTask.is_deleted.is_(False),
            )
    )
    assert task is None


async def test_onboarding_hook_without_feishu_account_enrolls_nothing(
    db_session: AsyncSession,
    operator: User,
    app_logs,
) -> None:
    dept = f"R1TEST-入职车间{unique_tag()}"
    name = f"R1ATEST-无账号新人{unique_tag()}"
    number = await add_hr_employee(db_session, department=dept, name=name)
    await make_template(db_session, operator)

    enrolled = await resp_onboarding.enroll_after_archive(
        db_session,
        SimpleNamespace(
            employee_number=number, name=name, department=dept, hire_date=date(2026, 12, 5)
        ),
    )

    assert enrolled is False
    record = await db_session.scalar(
        select(RespSignature).where(RespSignature.employee_no == number)
    )
    assert record is None  # 解析不到账号：不加记录，只留日志


# ── 按需导出 ZIP ──


async def test_export_zip_contains_pdfs_and_ledger(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    task_id, records = await _seed(db_session, count=5)
    frozen = next(r for r in records if r.status == RESP_STATUS_FROZEN)
    unbuilt = next(r for r in records if r.status == RESP_STATUS_ROW_PENDING)

    res = await db_client.post(f"/api/v1/safety/resp/tasks/{task_id}/export")
    assert res.status_code == 200
    assert res.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(res.content)) as bundle:
        names = bundle.namelist()
        assert f"{frozen.resp_no}.pdf" in names  # 只装已固化归档件
        assert bundle.read(f"{frozen.resp_no}.pdf").startswith(b"%PDF")
        ledger = bundle.read("台账.xlsx")
    book = load_workbook(io.BytesIO(ledger))
    sheet = book.active
    assert sheet is not None
    rows = list(sheet.iter_rows(values_only=True))
    assert list(rows[0]) == [
        "姓名",
        "工号",
        "部门",
        "编号",
        "状态",
        "签署时间",
        "模板版本",
        "归档哈希",
    ]
    assert len(rows) == 6  # 表头＋全部 5 条记录（含未签，状态列如实）
    by_no = {row[3]: row for row in rows[1:]}
    assert by_no[frozen.resp_no][4] == RESP_STATUS_FROZEN
    assert by_no[frozen.resp_no][7]  # 归档哈希列有值
    assert not by_no[unbuilt.resp_no][5]  # 没签的签署时间留空（openpyxl 空串读回 None）


async def test_export_rejects_over_cap(
    db_client: AsyncClient, db_session: AsyncSession, operator: User
) -> None:
    template = await make_template(db_session, operator)
    task, _records = await _make_granted_records(db_session, template, operator, count=1)
    tag = unique_tag().lower()
    for index in range(RESP_EXPORT_MAX_ARCHIVES + 1):
        db_session.add(
            RespSignature(
                task_id=task.id,
                employee_no=f"RSP-{tag}-{index:03d}",
                employee_name=f"张多{index}",
                department="一车间",
                feishu_user_id=f"u_cap{index}_{tag}",
                resp_no=f"RZS-2027-{tag[:4]}{index:03d}",
                bitable_record_id=f"rec{tag}{index}",
                status=RESP_STATUS_FROZEN,
                frozen_pdf_key=f"resp_archives/{tag}/{index}.pdf",
                card_edition=1,
            )
        )
    await db_session.flush()

    res = await db_client.post(f"/api/v1/safety/resp/tasks/{task.id}/export")
    assert res.status_code == 400
    assert "上限" in res.json()["message"]


async def test_export_requires_manage_permission(
    db_client: AsyncClient, no_safety_permissions
) -> None:
    res = await db_client.post(f"/api/v1/safety/resp/tasks/{uuid.uuid4()}/export")
    assert res.status_code == 403
