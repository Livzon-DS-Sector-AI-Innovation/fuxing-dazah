"""「新员工三级安全培训档案」端到端回归（test_full_flow_e2e.py）专用的辅助。

只补现有夹具没有的件：
- 可拨的假时钟（整条链路的时间都由用例控制，不 sleep）；
- 一条链路共用的假飞书机架（发卡、中转表、签字取证走同一个内存假件，与
  test_dispatcher 的端到端用例同构）；
- HR 全套造数（部门、经理、安全员、公司级培训师、班长、新员工，全部带账号）；
- 按级次的必修线上课造数与「学完一门课」的服务层驱动（开会话＋心跳，
  点按验证当场通过，时间由调用方给）。

驱动方式与假件全部取自既有测试（test_archive_scan / test_advance_flow /
test_exam_fetch / test_sign_capture / test_learn_e2e），这里只做拼装。
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ, now
from app.modules.safety.constants import (
    CHALLENGE_TAP,
    EVENT_CHALLENGE_ISSUED,
    EVENT_CHALLENGE_PASSED,
    MEDIA_READY,
    person_sign_field,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.card_client import CardClient
from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.models import (
    CardDelivery,
    LearnAssignment,
    LearnCourse,
    LearnEvent,
    LearnLesson,
    LearnMedia,
    LearnSession,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.repository import (
    get_archive,
    list_card_deliveries,
    list_level_progress,
    upsert_raw_settings,
)
from app.modules.safety.service import learn_sessions
from app.modules.safety.service.card_sender import CardSender, SendStats
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.dispatcher import Dispatcher, DispatchStats
from app.modules.safety.wenjuanxing.client import WenjuanxingClient
from tests.modules.safety.conftest import (
    SessionFactory,
    add_dept_officer,
    add_hr_department,
    add_hr_employee,
    add_identity_user,
    unique_tag,
)
from tests.modules.safety.fake_feishu import FakeFeishu
from tests.modules.safety.fake_wenjuanxing import FakeWenjuanxing
from tests.modules.safety.test_card_actions_flow import click, process

#: 学一门课时的点按验证阈值（秒）：一门 90 秒的课在第 4 拍整好触线
CHALLENGE_THRESHOLD_SECONDS = 60.0
#: 心跳间隔（秒）；位置推进量 15 ≤ 单拍可记上限（15×1.1+3），不算跳看
HEARTBEAT_SECONDS = 15.0
#: 一段 90 秒的视频按分界线推进的位置序列（90 ≥ 时长-5 即学完）
VIDEO_POSITIONS = [15.0, 30.0, 45.0, 60.0, 75.0, 90.0]
#: 配角（经理、安全员、培训师、班长）的入职日期：远早于建档启用日，不落进扫描范围
LONG_TENURED = date(2018, 3, 1)


# ── 时钟 ──


class FakeClock:
    """可拨的时钟：调度器、发卡器、取证都问它要「现在」。"""

    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance_to(self, moment: datetime) -> None:
        assert moment >= self.now, "链路时钟只进不退"
        self.now = moment


def day_at(day: date, hour: int = 9, minute: int = 0) -> datetime:
    """某天的上午（应用时区）。"""
    return datetime.combine(day, time(hour, minute), tzinfo=APP_TZ)


def d(offset: int) -> date:
    """相对今天（真实时钟）的日期：确认卡上的日期照真实日历取。"""
    return now().date() + timedelta(days=offset)


# ── 假件机架 ──


def feishu_client(fake: FakeFeishu) -> FeishuClient:
    return FeishuClient(
        app_id="cli_test",
        app_secret="s",
        http=httpx.AsyncClient(transport=fake.transport()),
    )


class FlowRig:
    """一条链路共用的机架：内存假飞书＋发卡器＋按轮推进的调度器。

    发卡走 FakeFeishu 的消息路由，中转表/签字取证走它的多维表格路由
    （FakeFeishu 继承 FakeBitable，一个假件全包），与 test_dispatcher 的
    端到端用例同一构造。
    """

    def __init__(self, sessions: SessionFactory, clock: FakeClock) -> None:
        self.fake = FakeFeishu()
        self.sessions = sessions
        self.clock = clock
        self.cards = CardClient(feishu_client(self.fake))
        self.sender = CardSender(sessions, cards=self.cards, clock=clock)
        self.bitable = BitableClient(feishu_client(self.fake))

    async def round(self) -> DispatchStats:
        """推一轮调度：补正→到点开训→授权→取分→建签字行→发卡→取证→…→同步中转表。"""
        return await Dispatcher(
            self.sessions,
            sender=self.sender,
            transit=self.bitable,
            access=self.bitable,
            clock=self.clock,
        ).run()

    async def send_only(self) -> SendStats:
        """只发一轮卡（按钮点击后让新排的卡马上出去，不动别的步骤）。"""
        return await self.sender.run()


def make_wjx_client(fake: FakeWenjuanxing) -> WenjuanxingClient:
    """连着假问卷星的客户端（睡等替换为空操作）。"""

    async def no_sleep(_seconds: float) -> None:
        return None

    return WenjuanxingClient(
        "e2e-test-key",
        http=httpx.AsyncClient(transport=fake.transport()),
        sleeper=no_sleep,
    )


# ── HR 造数 ──


@dataclass(slots=True)
class Seed:
    """一个配置齐全的灰度车间：每个人都对得上飞书账号，建档应当零异常。"""

    tag: str
    department: str
    newcomer_no: str
    newcomer_name: str
    manager_name: str
    officer_name: str
    company_trainer_name: str
    team_leader_name: str
    accounts: dict[str, str]  # 角色 → feishu_user_id（employee/company_trainer/…）

    def account(self, role: str) -> str:
        return self.accounts[role]


async def seed_gray_workshop(db: AsyncSession, *, hire_date: date) -> Seed:
    """造一个「部门负责人＋分管安全员＋公司级培训师＋同工序班长」齐全的灰度车间。"""
    tag = unique_tag()
    dept = f"E2E-{tag}-车间"
    office = f"E2E-{tag}-安环科"
    newcomer_no = f"E2E-{tag}-NEW"
    manager_name = f"E2E经理{tag}"
    officer_name = f"E2E安全员{tag}"
    trainer_name = f"E2E公司培训师{tag}"
    leader_name = f"E2E班长{tag}"
    newcomer_name = f"E2E学员{tag}"
    accounts = {
        "employee": f"e2e{tag.lower()}emp",
        "company_trainer": f"e2e{tag.lower()}trn",
        "department_trainer": f"e2e{tag.lower()}off",
        "team_leader": f"e2e{tag.lower()}ldr",
        "manager": f"e2e{tag.lower()}mgr",
    }

    await add_hr_department(db, name=dept, manager=manager_name)
    await add_hr_employee(
        db, department=dept, position="车间主任", number=f"E2E-{tag}-MGR",
        name=manager_name, hire_date=LONG_TENURED,
    )
    await add_identity_user(
        db, name=manager_name, employee_no=f"E2E-{tag}-MGR",
        department=dept, feishu_user_id=accounts["manager"],
    )
    await add_dept_officer(db, dept, safety_officer=officer_name)
    await add_hr_employee(
        db, department=dept, position="安全员", number=f"E2E-{tag}-OFF",
        name=officer_name, hire_date=LONG_TENURED,
    )
    await add_identity_user(
        db, name=officer_name, employee_no=f"E2E-{tag}-OFF",
        department=dept, feishu_user_id=accounts["department_trainer"],
    )
    await add_hr_employee(
        db, department=office, position="安环科长", number=f"E2E-{tag}-TRN",
        name=trainer_name, hire_date=LONG_TENURED,
    )
    await add_identity_user(
        db, name=trainer_name, employee_no=f"E2E-{tag}-TRN",
        department=office, feishu_user_id=accounts["company_trainer"],
    )
    await add_hr_employee(
        db, department=dept, position="萃取班长", number=f"E2E-{tag}-LDR",
        name=leader_name, hire_date=LONG_TENURED,
    )
    await add_identity_user(
        db, name=leader_name, employee_no=f"E2E-{tag}-LDR",
        department=dept, feishu_user_id=accounts["team_leader"],
    )
    await add_hr_employee(
        db, department=dept, position="萃取操作工", number=newcomer_no,
        name=newcomer_name, hire_date=hire_date, manager=leader_name,
    )
    await add_identity_user(
        db, name=newcomer_name, employee_no=newcomer_no,
        department=dept, feishu_user_id=accounts["employee"],
    )
    from app.modules.hr.models import TrainingRosterProfile

    db.add(
        TrainingRosterProfile(
            employee_number=newcomer_no,
            name=newcomer_name,
            department=dept,
            position="萃取操作工",
            team="一班",
            status_category="合同制",
        )
    )
    await db.flush()
    await upsert_raw_settings(
        db,
        {
            "archive.enabled_date": "2026-12-01",
            "archive.gray_departments": f'["{dept}"]',
            "trainer.company_name": trainer_name,
            "push.enabled": "true",
        },
    )
    return Seed(
        tag=tag,
        department=dept,
        newcomer_no=newcomer_no,
        newcomer_name=newcomer_name,
        manager_name=manager_name,
        officer_name=officer_name,
        company_trainer_name=trainer_name,
        team_leader_name=leader_name,
        accounts=accounts,
    )


# ── 线上课造数与学习驱动 ──


async def make_required_course(
    db: AsyncSession, *, title: str, level_tag: str, duration: float = 90.0
) -> tuple[LearnCourse, LearnLesson]:
    """一门已发布、必修、单视频小节的线上课（媒体已就绪）。"""
    media_id = uuid.uuid4()
    media = LearnMedia(
        id=media_id,
        media_type="video",
        original_filename=f"{media_id.hex[:6]}.mp4",
        extension="mp4",
        content_type="video/mp4",
        size_bytes=1024,
        sha256="d" * 64,
        original_key=f"learn/{media_id}/original.mp4",
        processed_key=f"learn/{media_id}/video.mp4",
        processed_sha256="d" * 64,
        duration_seconds=duration,
        page_count=None,
        status=MEDIA_READY,
    )
    db.add(media)
    await db.flush()
    course = LearnCourse(
        title=title, level_tag=level_tag, is_required=True, status="published"
    )
    db.add(course)
    await db.flush()
    lesson = LearnLesson(
        course_id=course.id,
        title=f"{title}·第一节",
        lesson_type="video",
        media_id=media.id,
        position=1,
    )
    db.add(lesson)
    await db.flush()
    return course, lesson


async def finish_course(
    db: AsyncSession,
    *,
    employee_no: str,
    assignment: LearnAssignment,
    lesson: LearnLesson,
    start: datetime,
) -> list[learn_sessions.HeartbeatOutcome]:
    """把一门课学完：开会话＋每 15 秒一拍的心跳；弹出的点按验证当场通过。

    验证阈值在本函数里摆到 ``CHALLENGE_THRESHOLD_SECONDS``：90 秒的课在第 4 拍
    （累计记入 60 秒）整好弹一次验证，时间全由调用方给的 ``start`` 推进。
    """
    settings = await load_settings(db)
    view = await learn_sessions.start_session(
        db,
        employee_no=employee_no,
        assignment_id=assignment.id,
        lesson_id=lesson.id,
        settings=settings,
        moment=start,
    )
    token = str(view["session_token"])
    session_row = (
        await db.execute(select(LearnSession).where(LearnSession.session_token == token))
    ).scalar_one()
    session_row.challenge_threshold_seconds = CHALLENGE_THRESHOLD_SECONDS
    await db.flush()

    moment = start
    index = 0
    outcomes: list[learn_sessions.HeartbeatOutcome] = []
    while index < len(VIDEO_POSITIONS):
        moment = moment + timedelta(seconds=HEARTBEAT_SECONDS)
        outcome = await learn_sessions.heartbeat(
            db,
            employee_no=employee_no,
            token=token,
            position=VIDEO_POSITIONS[index],
            page=None,
            settings=settings,
            moment=moment,
        )
        outcomes.append(outcome)
        await db.flush()
        if outcome.challenge is not None:
            # 这一拍记完弹了验证：当场通过（等验证的拍不记入，位置原样重发）
            assert outcome.challenge["challenge_type"] == CHALLENGE_TAP
            passed = await learn_sessions.pass_challenge(
                db,
                employee_no=employee_no,
                challenge_id=uuid.UUID(str(outcome.challenge["challenge_id"])),
                settings=settings,
                moment=moment + timedelta(seconds=5),
            )
            assert passed.status_code == 200
            await db.flush()
            continue
        index += 1
    assert outcomes[-1].lesson_completed is True, "90 秒的课按 15 秒一拍应当学完"
    return outcomes


async def challenge_event_counts(
    db: AsyncSession, assignment_id: uuid.UUID
) -> dict[str, int]:
    """一个任务的验证事件计数（challenge_issued / challenge_passed）。"""
    rows = (
        (
            await db.execute(
                select(LearnEvent.event_type).where(
                    LearnEvent.assignment_id == assignment_id,
                    LearnEvent.event_type.in_(
                        [EVENT_CHALLENGE_ISSUED, EVENT_CHALLENGE_PASSED]
                    ),
                    LearnEvent.is_deleted.is_(False),
                )
            )
        )
        .scalars()
        .all()
    )
    counts = {EVENT_CHALLENGE_ISSUED: 0, EVENT_CHALLENGE_PASSED: 0}
    for event_type in rows:
        counts[str(event_type)] += 1
    return counts


# ── 查询与点击的便捷封装 ──


async def archive_of(sessions: SessionFactory, archive_id: uuid.UUID) -> TrainingArchive:
    async with sessions() as db:
        row = await get_archive(db, archive_id)
    assert row is not None
    return row


async def level_of(
    sessions: SessionFactory, archive_id: uuid.UUID, level_code: str
) -> TrainingLevelProgress:
    async with sessions() as db:
        rows = await list_level_progress(db, archive_id)
    return next(row for row in rows if row.level_code == level_code)


async def deliveries_of(
    sessions: SessionFactory, archive_id: uuid.UUID, card_type: str | None = None
) -> list[CardDelivery]:
    async with sessions() as db:
        rows = await list_card_deliveries(db, archive_id)
    if card_type is None:
        return list(rows)
    return [row for row in rows if row.card_type == card_type]


async def delivery_of(
    sessions: SessionFactory, archive_id: uuid.UUID, card_type: str, level_code: str
) -> CardDelivery:
    """某级某型卡的投递行（任务卡/考试邀请按档案＋级次去重，唯一）。"""
    rows = await deliveries_of(sessions, archive_id, card_type)
    return next(row for row in rows if row.level_code == level_code)


async def refresh_archive_rows(sessions: SessionFactory, archive_id: uuid.UUID) -> None:
    """把这份档案的行按库里的最新值刷进共享会话（populate_existing 强制覆写）。

    生产里每次卡片回调都开新会话、行数据从库里现读（数值列回来是 Decimal）；
    共享测试会话若沿用确认时写进内存的 int 值，卡上「实际学时」的渲染就会踩到
    与生产不同的类型。点击前刷一遍，行为才与生产一致。
    """
    async with sessions() as db:
        await db.execute(
            select(TrainingArchive)
            .where(TrainingArchive.id == archive_id)
            .execution_options(populate_existing=True)
        )
        await db.execute(
            select(TrainingLevelProgress)
            .where(TrainingLevelProgress.archive_id == archive_id)
            .execution_options(populate_existing=True)
        )


async def click_card(
    sessions: SessionFactory,
    delivery: CardDelivery,
    *,
    archive_id: uuid.UUID,
    user: str,
    action: str,
    form: dict[str, Any] | None = None,
) -> str:
    """以指定飞书用户身份点一张已送达的卡，返回处理结果（done/rejected）。"""
    message_id = delivery.message_id
    token = str(delivery.id)
    assert message_id is not None
    await refresh_archive_rows(sessions, archive_id)
    return await process(
        sessions,
        click(
            message_id,
            user=user,
            action=action,
            token=token,
            form=form,
        ),
    )


# ── 签字与考试的造数 ──


def sign_point(
    fake: FakeFeishu,
    settings: SafetySettings,
    record: Any,
    *,
    png: bytes,
    signer_id: str,
    updated_at_ms: int,
) -> None:
    """当事人在人员档案行上签一个点（写签字字段＋行级修改人/最后更新时间）。"""
    fake.sign_record(
        settings.bitable_app_token,
        settings.bitable_table_ids["person"],
        record.bitable_record_id or "",
        png=png,
        field_name=person_sign_field(record.level_code, record.sign_role),
        signer_id=signer_id,
        updated_at_ms=updated_at_ms,
    )


def exam_paper(vid: str, title: str) -> dict[str, Any]:
    """一张配进设置的试卷信息（与 test_exam_gate 同构）。"""
    return {
        "vid": vid,
        "url": f"https://www.wjx.cn/vm/{vid}.aspx",
        "title": title,
        "question_count": 3,
        "total_score": 100.0,
    }


async def enable_exams_for_all_levels(db: AsyncSession, vids: dict[str, str]) -> None:
    """三级考试全开＋各配一张卷（一期口径只开公司级；链路用例要走每一级的考试拍）。"""
    values: dict[str, str] = {}
    for level_code, vid in vids.items():
        values[f"exam.{level_code}_enabled"] = "true"
        values[f"exam.{level_code}_paper"] = json.dumps(
            exam_paper(vid, f"E2E-{level_code}-安全考试"), ensure_ascii=False
        )
    await upsert_raw_settings(db, values)
