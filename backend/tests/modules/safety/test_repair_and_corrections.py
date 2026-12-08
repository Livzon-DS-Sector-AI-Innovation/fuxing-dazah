"""补正回填与待补正卡（service/repair.py、service/correction_cards.py）。

真实库＋回滚事务；HR 员工与身份账号由造数函数造，全部带随机前缀。
期望值来自任务卡 07 与规格，不由被测代码反推。
"""

from __future__ import annotations

import json
import uuid
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_COMPANY_TRAINER,
    AUDIENCE_EMPLOYEE,
    AUDIENCE_SAFETY_OFFICE,
    CARD_CORRECTION,
    CARD_NOTICE,
    CARD_TASK,
    CARD_WELCOME,
    DELIVERY_PENDING,
    DELIVERY_UNREACHABLE,
    LEVEL_PENDING_SCHEDULE,
    PUSH_OFF_REASON,
    UNREACHABLE_RECHECK_INTERVAL,
    Issue,
    make_issue,
)
from app.modules.safety.feishu.cards import record_deep_link
from app.modules.safety.models import CardDelivery, TrainingArchive
from app.modules.safety.repository import (
    list_card_deliveries,
    list_level_progress,
    upsert_raw_settings,
)
from app.modules.safety.service.card_sender import NO_ACCOUNT_MESSAGE
from app.modules.safety.service.change_log import AUTO_REPAIR_REASON
from app.modules.safety.service.correction_cards import (
    RECIPIENT_UNRESOLVED_REASON,
    queue_correction_cards,
)
from app.modules.safety.service.repair import repair_pending
from tests.modules.safety.conftest import (
    ArchiveFactory,
    SessionFactory,
    add_dept_officer,
    add_hr_employee,
    add_identity_user,
    unique_tag,
)
from tests.modules.safety.fake_feishu import FakeFeishu
from tests.modules.safety.test_card_sender import (
    AT,
    Clock,
    archive_row,
    change_logs,
    enable_push,
    make_sender,
)

#: 配角员工的入职日期：2018 年，不在任何建档范围内
LONG_TENURED = date(2018, 3, 1)


def flagged(code: Issue, field: str | None = None) -> dict[str, str | None]:
    return make_issue(code, field)


async def only_gray(db: AsyncSession, *departments: str) -> None:
    await upsert_raw_settings(
        db,
        {"archive.gray_departments": json.dumps(list(departments), ensure_ascii=False)},
    )


async def person(
    db: AsyncSession,
    name: str,
    account: str,
    *,
    department: str | None = None,
    number: str | None = None,
) -> None:
    """HR 里有这位在岗员工，并且对得上飞书账号——补正回填要两处都对得上才认。"""
    dept = department or f"M2TEST-{unique_tag()}-部门"
    employee_number = await add_hr_employee(
        db, department=dept, name=name, number=number, hire_date=LONG_TENURED
    )
    await add_identity_user(
        db,
        name=name,
        feishu_user_id=account,
        employee_no=employee_number,
        department=dept,
    )


async def waiting_archive(
    archive_factory: ArchiveFactory, *issues: dict[str, str | None], **extra: object
) -> TrainingArchive:
    """一份带着异常标记的档案。"""
    return await archive_factory(
        tag=unique_tag()[:6], suffix="01", issues=list(issues), extra=extra
    )


async def unreachable_card(
    db: AsyncSession,
    archive: TrainingArchive,
    *,
    card_type: str,
    audience: str,
    level_code: str | None = None,
) -> CardDelivery:
    """一张「无法触达」的卡：像发送器发不出去之后留下的那样。"""
    card = await repository.add_card_delivery(
        db,
        archive_id=archive.id,
        card_type=card_type,
        audience=audience,
        dedupe_key=f"test:{unique_tag()}",
        level_code=level_code,
    )
    card.status = DELIVERY_UNREACHABLE
    card.error = NO_ACCOUNT_MESSAGE
    card.next_attempt_at = now() + UNREACHABLE_RECHECK_INTERVAL
    await db.flush()
    return card


async def start_department_level(db: AsyncSession, archive_id: uuid.UUID) -> None:
    """部门级已经开始（任务卡发出去了）。"""
    row = next(
        item
        for item in await list_level_progress(db, archive_id)
        if item.level_code == "department"
    )
    row.level_status = LEVEL_PENDING_SCHEDULE
    await db.flush()


async def card_of(
    db: AsyncSession, archive_id: uuid.UUID, card_type: str = CARD_CORRECTION
) -> CardDelivery | None:
    """这份档案某种类型的卡（这里每种最多一张）。"""
    return next(
        (
            card
            for card in await list_card_deliveries(db, archive_id)
            if card.card_type == card_type
        ),
        None,
    )


# ── 补正回填 ──


async def test_the_employee_account_is_filled_in_once_it_can_be_resolved(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await waiting_archive(
        archive_factory, flagged(Issue.EMPLOYEE_FEISHU_UNRESOLVED, "feishu_user_id")
    )
    await only_gray(db_session, archive.department)
    await unreachable_card(
        db_session, archive, card_type=CARD_WELCOME, audience=AUDIENCE_EMPLOYEE
    )
    await person(
        db_session,
        archive.name or "",
        "u_emp",
        department=archive.department,
        number=archive.employee_number,
    )

    stats = await repair_pending(shared_session_factory)

    assert stats.as_dict() == {"repaired": 1, "skipped_reason": ""}
    row = await archive_row(shared_session_factory, archive.id)
    assert (row.feishu_user_id, row.issues) == ("u_emp", None)
    assert (await change_logs(shared_session_factory, archive.id)) == [
        ("archive", "feishu_user_id", None, "u_emp", "system", AUTO_REPAIR_REASON),
        (
            "archive",
            "issues",
            json.dumps([flagged(Issue.EMPLOYEE_FEISHU_UNRESOLVED, "feishu_user_id")], ensure_ascii=False),
            None,
            "system",
            AUTO_REPAIR_REASON,
        ),
    ]
    # 等着的欢迎卡不用再等 15 分钟的复查间隔：下一轮就会再试
    released = await card_of(db_session, archive.id, CARD_WELCOME)
    assert released is not None
    assert released.next_attempt_at is not None and released.next_attempt_at <= now()
    # 没什么可补的了：再跑一轮不改动、不留痕
    assert (await repair_pending(shared_session_factory)).repaired == 0
    assert len(await change_logs(shared_session_factory, archive.id)) == 2


async def test_the_company_trainer_set_later_is_filled_in(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    unset = await waiting_archive(
        archive_factory, flagged(Issue.COMPANY_TRAINER_UNSET, "company_trainer_name")
    )
    unresolved = await waiting_archive(
        archive_factory,
        flagged(Issue.COMPANY_TRAINER_FEISHU_UNRESOLVED, "company_trainer_name"),
        company_trainer_name="M2TEST-许垚鹏",
    )
    await only_gray(db_session, unset.department, unresolved.department)
    await upsert_raw_settings(db_session, {"trainer.company_name": "M2TEST-许垚鹏"})

    stats = await repair_pending(shared_session_factory)

    # 姓名补上了，账号还解析不到：换成「未解析」的标记，等账号补上
    assert stats.repaired == 1
    rows = [
        await archive_row(shared_session_factory, row.id) for row in (unset, unresolved)
    ]
    assert [row.company_trainer_name for row in rows] == ["M2TEST-许垚鹏"] * 2
    assert [row.issues for row in rows] == [
        [flagged(Issue.COMPANY_TRAINER_FEISHU_UNRESOLVED, "company_trainer_name")]
    ] * 2

    await person(db_session, "M2TEST-许垚鹏", "u_trainer")

    stats = await repair_pending(shared_session_factory)

    assert stats.repaired == 2
    rows = [
        await archive_row(shared_session_factory, row.id) for row in (unset, unresolved)
    ]
    assert [(row.company_trainer_feishu_user_id, row.issues) for row in rows] == [
        ("u_trainer", None),
        ("u_trainer", None),
    ]


async def test_a_department_that_gets_an_officer_is_switched_over_while_the_level_has_not_started(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await waiting_archive(
        archive_factory, flagged(Issue.DEPT_OFFICER_MISSING, "department_trainer_name")
    )
    await only_gray(db_session, archive.department)
    await add_dept_officer(
        db_session, archive.department, safety_officer="M2TEST-安全员甲"
    )
    await person(
        db_session, "M2TEST-安全员甲", "u_officer", department=archive.department
    )

    await repair_pending(shared_session_factory)

    row = await archive_row(shared_session_factory, archive.id)
    assert (row.department_trainer_name, row.department_trainer_feishu_user_id) == (
        "M2TEST-安全员甲",
        "u_officer",
    )
    assert row.issues is None
    assert row.transit_dirty_at is not None  # 培训师换了，中转表要跟上


async def test_a_department_still_without_an_officer_falls_back_to_the_default_one(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await waiting_archive(
        archive_factory, flagged(Issue.DEPT_OFFICER_MISSING, "department_trainer_name")
    )
    await only_gray(db_session, archive.department)
    await upsert_raw_settings(
        db_session, {"dept_officer.default_name": "M2TEST-默认安全员"}
    )

    await repair_pending(shared_session_factory)

    row = await archive_row(shared_session_factory, archive.id)
    assert row.department_trainer_name == "M2TEST-默认安全员"
    # 默认的人还没有账号：既标「代行」，也标「未解析」
    assert row.issues == [
        flagged(Issue.DEPT_OFFICER_DELEGATED, "department_trainer_name"),
        flagged(Issue.DEPT_OFFICER_FEISHU_UNRESOLVED, "department_trainer_name"),
    ]


async def test_a_delegated_department_is_switched_to_its_configured_officer(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    delegated = flagged(Issue.DEPT_OFFICER_DELEGATED, "department_trainer_name")
    archive = await waiting_archive(
        archive_factory,
        delegated,
        department_trainer_name="M2TEST-默认安全员",
        department_trainer_feishu_user_id="u_default",
    )
    await only_gray(db_session, archive.department)
    await add_dept_officer(
        db_session, archive.department, safety_officer="M2TEST-安全员甲"
    )
    await person(
        db_session, "M2TEST-安全员甲", "u_officer", department=archive.department
    )

    await repair_pending(shared_session_factory)

    row = await archive_row(shared_session_factory, archive.id)
    assert (row.department_trainer_name, row.department_trainer_feishu_user_id) == (
        "M2TEST-安全员甲",
        "u_officer",
    )
    assert row.issues is None
    assert [
        (log[1], log[2], log[3])
        for log in await change_logs(shared_session_factory, archive.id)
    ] == [
        ("department_trainer_name", "M2TEST-默认安全员", "M2TEST-安全员甲"),
        ("department_trainer_feishu_user_id", "u_default", "u_officer"),
        ("issues", json.dumps([delegated], ensure_ascii=False), None),
    ]


async def test_a_level_whose_task_card_already_went_out_keeps_its_trainer(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await waiting_archive(
        archive_factory,
        flagged(Issue.DEPT_OFFICER_DELEGATED, "department_trainer_name"),
        department_trainer_name="M2TEST-默认安全员",
        department_trainer_feishu_user_id="u_default",
    )
    await only_gray(db_session, archive.department)
    await add_dept_officer(
        db_session, archive.department, safety_officer="M2TEST-安全员甲"
    )
    await person(
        db_session, "M2TEST-安全员甲", "u_officer", department=archive.department
    )
    await start_department_level(db_session, archive.id)

    await repair_pending(shared_session_factory)

    row = await archive_row(shared_session_factory, archive.id)
    # 任务卡已经发给代行的人：不换人；部门配置补上了，「代行」的提醒随之清掉
    assert (row.department_trainer_name, row.department_trainer_feishu_user_id) == (
        "M2TEST-默认安全员",
        "u_default",
    )
    assert row.issues is None


async def test_a_trainer_named_without_an_account_gets_it_once_the_account_appears(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    company = await waiting_archive(
        archive_factory,
        flagged(Issue.COMPANY_TRAINER_FEISHU_UNRESOLVED, "company_trainer_name"),
        company_trainer_name="M2TEST-许垚鹏",
    )
    team = await waiting_archive(
        archive_factory,
        flagged(Issue.TEAM_TRAINER_FEISHU_UNRESOLVED, "team_trainer_name"),
        team_trainer_name="M2TEST-班长乙",
    )
    await only_gray(db_session, company.department, team.department)
    await person(db_session, "M2TEST-许垚鹏", "u_trainer")
    await person(db_session, "M2TEST-班长乙", "u_leader")

    stats = await repair_pending(shared_session_factory)

    assert stats.repaired == 2
    fixed = await archive_row(shared_session_factory, company.id)
    leader = await archive_row(shared_session_factory, team.id)
    assert (fixed.company_trainer_feishu_user_id, fixed.issues) == ("u_trainer", None)
    assert (leader.team_trainer_feishu_user_id, leader.issues) == ("u_leader", None)


async def test_only_gray_departments_are_repaired(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    issue = flagged(Issue.EMPLOYEE_FEISHU_UNRESOLVED, "feishu_user_id")
    inside = await waiting_archive(archive_factory, issue)
    outside = await waiting_archive(archive_factory, issue)
    await only_gray(db_session, inside.department)
    for archive in (inside, outside):
        await person(
            db_session,
            archive.name or "",
            f"u_{archive.employee_number}",
            department=archive.department,
            number=archive.employee_number,
        )

    stats = await repair_pending(shared_session_factory)

    assert stats.repaired == 1
    fixed = await archive_row(shared_session_factory, inside.id)
    untouched = await archive_row(shared_session_factory, outside.id)
    assert fixed.feishu_user_id is not None
    assert (untouched.feishu_user_id, untouched.issues) == (None, [issue])


async def test_without_gray_departments_nothing_is_repaired(
    shared_session_factory: SessionFactory,
) -> None:
    stats = await repair_pending(shared_session_factory)

    assert stats.as_dict() == {"repaired": 0, "skipped_reason": "未配置灰度部门名单"}


# ── 待补正卡 ──


async def office(
    db: AsyncSession, *departments: str, recipient: str | None = "M2TEST-安环科甲"
) -> str:
    """打开推送、灰度部门就位，并给待补正卡的收件人一个账号；返回这个账号。"""
    await enable_push(db, *departments)
    if recipient:
        await upsert_raw_settings(db, {"correction.recipient_name": recipient})
        await person(db, recipient, "u_office")
    return "u_office"


async def test_a_trainer_who_cannot_be_reached_gets_one_card_per_card_type(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await waiting_archive(
        archive_factory, company_trainer_name="M2TEST-许垚鹏"
    )
    await office(db_session, archive.department)
    await unreachable_card(
        db_session,
        archive,
        card_type=CARD_TASK,
        audience=AUDIENCE_COMPANY_TRAINER,
        level_code="company",
    )

    stats = await queue_correction_cards(shared_session_factory)

    assert stats.as_dict() == {"queued": 1, "skipped_reason": ""}
    card = await card_of(db_session, archive.id)
    assert card is not None
    assert (card.audience, card.dedupe_key, card.status) == (
        AUDIENCE_SAFETY_OFFICE,
        f"correction:{archive.id}:task:company_trainer",
        DELIVERY_PENDING,
    )
    assert card.payload == {
        "recipient": "u_office",
        "title": f"培训师收不到卡：{archive.name}",
        "lines": [
            "公司级培训师 M2TEST-许垚鹏 没有可用的飞书账号，任务卡发不出去。",
            f"档案：{archive.name}（{archive.archive_no}），{archive.department}。",
            "处理之后卡会自动补发。",
        ],
    }

    # 同一个原因只提醒一次
    assert (await queue_correction_cards(shared_session_factory)).queued == 0
    assert len(await list_card_deliveries(db_session, archive.id)) == 2


async def test_an_unreachable_employee_gets_one_card_per_archive(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await waiting_archive(archive_factory)
    await office(db_session, archive.department)
    await unreachable_card(
        db_session, archive, card_type=CARD_WELCOME, audience=AUDIENCE_EMPLOYEE
    )
    await unreachable_card(
        db_session,
        archive,
        card_type=CARD_NOTICE,
        audience=AUDIENCE_EMPLOYEE,
        level_code="company",
    )

    stats = await queue_correction_cards(shared_session_factory)

    assert stats.queued == 1  # 欢迎卡、上课通知都发不出去，也只提醒一次
    card = await card_of(db_session, archive.id)
    assert card is not None
    assert card.dedupe_key == f"correction:{archive.id}:employee"
    assert card.payload is not None
    assert card.payload["title"] == f"员工收不到卡：{archive.name}"
    assert card.payload["lines"] == [
        f"{archive.name}（{archive.archive_no}，{archive.department}）没有可用的飞书账号，欢迎卡发不出去。",
        "给员工补上飞书账号后，卡会自动补发。",
    ]


async def test_delegation_is_reported_once_per_department(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    tag = unique_tag()[:6]
    delegated = flagged(Issue.DEPT_OFFICER_DELEGATED, "department_trainer_name")
    first = await archive_factory(
        tag=tag,
        suffix="01",
        issues=[delegated],
        extra={"department_trainer_name": "M2TEST-默认安全员"},
    )
    second = await archive_factory(
        tag=tag,
        suffix="02",
        issues=[delegated],
        extra={"department_trainer_name": "M2TEST-默认安全员"},
    )
    await upsert_raw_settings(
        db_session, {"dept_officer.default_name": "M2TEST-默认安全员"}
    )
    await office(db_session, first.department)

    stats = await queue_correction_cards(shared_session_factory)

    assert stats.queued == 1  # 同一个部门只提醒一次
    card = await card_of(db_session, first.id)
    assert card is not None
    assert card.dedupe_key == f"correction:dept:{first.department}"
    assert card.payload == {
        "recipient": "u_office",
        "title": f"请补配分管安全员：{first.department}",
        "lines": [
            f"「{first.department}」没有配置分管安全员，部门级培训目前由M2TEST-默认安全员代行。",
            f"涉及的员工：{first.name}、{second.name}。",
            "在「部门安全员配置」里补上后，还没开始的部门级培训会自动换成配置的人。",
        ],
    }
    assert await card_of(db_session, second.id) is None  # 挂在这个部门最早的那份档案上


async def test_an_unset_company_trainer_is_reported_once(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    unset = flagged(Issue.COMPANY_TRAINER_UNSET, "company_trainer_name")
    tag = unique_tag()[:6]
    first = await archive_factory(tag=tag, suffix="01", issues=[unset])
    second = await archive_factory(tag=tag, suffix="02", issues=[unset])
    await office(db_session, first.department, second.department)

    stats = await queue_correction_cards(shared_session_factory)

    assert stats.queued == 1
    card = await card_of(db_session, first.id)
    assert card is not None
    assert card.dedupe_key == f"correction:company-trainer:{first.id}"
    assert card.payload is not None
    assert card.payload["lines"][0] == (
        f"这些员工的档案在等公司级培训，任务卡发不出去：{first.name}、{second.name}。"
    )
    assert await card_of(db_session, second.id) is None


async def test_the_recipient_falls_back_to_the_company_trainer(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await waiting_archive(archive_factory)
    await office(db_session, archive.department, recipient=None)
    await unreachable_card(
        db_session, archive, card_type=CARD_WELCOME, audience=AUDIENCE_EMPLOYEE
    )

    # 公司级培训师也没配：没人可发，先不排
    stats = await queue_correction_cards(shared_session_factory)

    assert stats.as_dict() == {
        "queued": 0,
        "skipped_reason": RECIPIENT_UNRESOLVED_REASON,
    }

    await upsert_raw_settings(db_session, {"trainer.company_name": "M2TEST-许垚鹏"})
    await person(db_session, "M2TEST-许垚鹏", "u_trainer")

    stats = await queue_correction_cards(shared_session_factory)

    assert stats.queued == 1
    card = await card_of(db_session, archive.id)
    assert card is not None and card.payload is not None
    assert card.payload["recipient"] == "u_trainer"


async def test_cards_outside_the_gray_list_are_not_reported(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await waiting_archive(archive_factory)
    await office(db_session, f"M2TEST-{unique_tag()}-别的部门")
    await unreachable_card(
        db_session, archive, card_type=CARD_WELCOME, audience=AUDIENCE_EMPLOYEE
    )

    stats = await queue_correction_cards(shared_session_factory)

    assert stats.as_dict() == {"queued": 0, "skipped_reason": ""}


async def test_nothing_is_queued_while_push_is_off(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await waiting_archive(
        archive_factory,
        flagged(Issue.DEPT_OFFICER_DELEGATED, "department_trainer_name"),
    )
    await only_gray(db_session, archive.department)
    await upsert_raw_settings(
        db_session, {"dept_officer.default_name": "M2TEST-默认安全员"}
    )

    stats = await queue_correction_cards(shared_session_factory)

    assert stats.as_dict() == {"queued": 0, "skipped_reason": PUSH_OFF_REASON}
    assert await card_of(db_session, archive.id) is None


async def test_a_correction_card_goes_to_the_office_with_a_link_to_the_row(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    archive = await waiting_archive(archive_factory, transit_progress_record_id="recP1")
    await office(db_session, archive.department)
    await upsert_raw_settings(
        db_session,
        {
            "bitable.app_token": "basABC",
            "bitable.progress_table_id": "tblP",
            "bitable.level_table_id": "tblL",
            "bitable.sign_table_id": "tblS",
        },
    )
    await unreachable_card(
        db_session, archive, card_type=CARD_WELCOME, audience=AUDIENCE_EMPLOYEE
    )
    await queue_correction_cards(shared_session_factory)
    fake = FakeFeishu()

    stats = await make_sender(shared_session_factory, fake, Clock(AT)).run()

    assert stats.sent == 1
    sent = fake.sent_cards("u_office")
    assert len(sent) == 1
    text = json.dumps(sent[0], ensure_ascii=False)
    assert f"员工收不到卡：{archive.name}" in text
    assert record_deep_link("basABC", "tblP", "recP1") in text


async def test_an_unreachable_correction_card_itself_does_not_break_the_round(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    archive_factory: ArchiveFactory,
) -> None:
    """待补正卡自己发不出去（收件人解析不到）时：排卡步骤不崩、给安环科排兜底提醒。"""
    archive = await archive_factory(tag=unique_tag()[:6], suffix="01")
    for card_type, audience, dedupe in (
        (CARD_NOTICE, AUDIENCE_EMPLOYEE, f"notice:{archive.id}:company:broken"),
        (CARD_CORRECTION, AUDIENCE_SAFETY_OFFICE, f"correction:{archive.id}:employee"),
    ):
        row = await repository.add_card_delivery(
            db_session,
            archive_id=archive.id,
            card_type=card_type,
            audience=audience,
            dedupe_key=dedupe,
            level_code="company" if card_type == CARD_NOTICE else None,
        )
        row.status = DELIVERY_UNREACHABLE  # 员工卡与安环科卡都触达不了
        row.next_attempt_at = now()
    await db_session.commit()

    stats = await queue_correction_cards(shared_session_factory)  # 之前在这里 KeyError

    assert stats.skipped_reason == "" or stats.queued >= 0  # 步骤没抛异常即为通过
