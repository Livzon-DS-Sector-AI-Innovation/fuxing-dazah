"""试用期转正定时任务（每天 09:00，单任务两段扫描）。

转正申请与审批都在飞书里办，平台不承载审批流程；提醒只负责把「快到期」的名单推给人，
由 HR 点「通知发起转正」。平台已没有流程数据，名单只按试用期状态与到期日算。

1. 7 天到期提醒 HR（原有规则保留兜底）：接收人存 hr.system_settings 键
   probation_reminder.open_ids（逗号分隔 open_id，系统设置界面可直接改），
   未配置仅记日志——员工列表倒计时始终可见，不依赖推送。
   同一天重复运行（含服务重启后的调度器补跑）由 KV last_run_on 保证至多一轮。
2. 转正前 30 天：名单推 HR（由 HR 通知员工在飞书发起转正申请），同时提醒
   部门负责人关注其试用期表现（不胜任须提前一个月书面通知本人）；
   每员工仅提醒一次（hr.probation_remind_logs 防重复轰炸）。
"""

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.modules.hr.models import (
    Employee,
    HrDepartment,
    ProbationRemindLog,
    SystemSetting,
)
from app.platform.scheduler import ScheduleConfig, ScheduleStrategy, TaskDefinition

logger = logging.getLogger(__name__)

REMIND_TIME_OF_DAY = "09:00"
REMIND_DAYS_AHEAD = 7
DAYS_AHEAD_FOR_LEADER = 30

KEY_REMINDER_OPEN_IDS = "probation_reminder.open_ids"
# 「7 天到期提醒今天这一轮已经跑过」的日期：挡住服务重启后的补跑重发
# （调度器 last_run 是进程内存，重启后 FIXED_TIME 到点任务立即补跑）
_DUE_SOON_TYPE = "probation_due_soon"

_PROBATION_CATEGORIES = ("试用期", "实习转试用", "实习生")

# 推送入口在员工档案：名册行内与完整档案页都有「通知发起转正」
_PUSH_ENTRY_HINT = "人事系统「员工档案」里可点「通知发起转正」一键推送"


async def _load_reminder_open_ids(db: AsyncSession) -> list[str]:
    """读取提醒接收人 KV（缺省=空，仅日志不推送）。"""
    row = (await db.execute(
        select(SystemSetting).where(
            SystemSetting.key == KEY_REMINDER_OPEN_IDS,
            SystemSetting.is_deleted.is_(False),
        )
    )).scalar_one_or_none()
    raw = (row.value if row else None) or ""
    return [x.strip() for x in raw.split(",") if x.strip()]


def _probation_employees_query() -> Select[tuple[Employee]]:
    return select(Employee).where(
        Employee.is_deleted.is_(False),
        Employee.status == "试用期",
        Employee.status_category.in_(_PROBATION_CATEGORIES),
    )


async def _reminded_employee_ids(db: AsyncSession, remind_type: str) -> set[UUID]:
    return set((await db.execute(
        select(ProbationRemindLog.employee_id).where(
            ProbationRemindLog.remind_type == remind_type,
            ProbationRemindLog.is_deleted.is_(False),
        )
    )).scalars().all())


def _record_remind(db: AsyncSession, employee_id: UUID, remind_type: str) -> None:
    db.add(ProbationRemindLog(
        employee_id=employee_id, remind_type=remind_type,
        reminded_at=datetime.now(UTC),
    ))


async def _send_user_card(open_id: str, card: dict[str, Any]) -> bool:
    from app.platform.integrations.feishu.notification import send_user_card

    try:
        await send_user_card(open_id, card=card)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("飞书卡片发送失败 open_id=%s: %s", open_id, e)
        return False


# ───────────────────────── 1. 7 天到期提醒 HR ─────────────────────────


async def _remind_hr_due_soon(db: AsyncSession, receivers: list[str]) -> None:
    from app.modules.hr.reminder.config import last_run_on, mark_ran

    today = date.today()
    if await last_run_on(db, _DUE_SOON_TYPE) == today:
        logger.info("试用期 7 天到期提醒今天已经跑过，跳过（服务重启后的补跑不重发）")
        return
    employees = (await db.execute(_probation_employees_query())).scalars().all()

    deadline = today + timedelta(days=REMIND_DAYS_AHEAD)
    due = [
        e for e in employees
        if e.computed_probation_end is not None
        and e.computed_probation_end <= deadline
    ]
    if not due:
        return

    lines = [
        f"- {e.name}（{e.department} · 到期 {e.computed_probation_end}，"
        f"{'已过期 ' + str(abs(e.computed_probation_days_left or 0)) + ' 天' if (e.computed_probation_days_left or 0) < 0 else '剩 ' + str(e.computed_probation_days_left) + ' 天'}）"
        for e in due
    ]
    logger.info("试用期到期提醒：%d 名员工 %d 天内到期", len(due), REMIND_DAYS_AHEAD)

    if not receivers:
        logger.info("未配置提醒接收人（system_settings: %s），跳过推送（仅日志）", KEY_REMINDER_OPEN_IDS)
        return

    card = {
        "schema": "2.0",
        "header": {"title": {"tag": "plain_text", "content": "试用期转正提醒"}, "template": "orange"},
        "body": {"elements": [
            {"tag": "markdown", "content": (
                f"以下 **{len(due)}** 名员工试用期 {REMIND_DAYS_AHEAD} 天内到期（或已过期），"
                f"请尽快通知员工本人在飞书发起转正申请（{_PUSH_ENTRY_HINT}）：\n\n"
                + "\n".join(lines)
            )},
        ]},
    }
    for open_id in receivers:
        await _send_user_card(open_id, card)
    # 发送后落「今天已跑」标记（未配接收人仅日志的分支也算跑过：重复跑同样只是日志）
    await mark_ran(db, _DUE_SOON_TYPE, today)


# ─────────────── 2. 转正前 30 天：名单推 HR + 部门负责人知悉 ───────────────


def _days_left_text(days: int | None) -> str:
    """剩余天数展示：负数=已过期。"""
    if days is None:
        return ""
    return f"已过期 {abs(days)} 天" if days < 0 else f"剩 {days} 天"


async def _remind_30d(db: AsyncSession, hr_receivers: list[str]) -> None:
    """转正前 30 天：名单推给 HR（由 HR 通知员工在飞书发起），部门负责人同时知悉。

    转正申请由员工本人在飞书发起，负责人卡上不带发起按钮，只提醒关注试用期表现。
    每员工仅提醒一次：HR 名单或负责人卡片任一发成功即记标记，两边都没发出去
    （接收人没配、负责人查不到账号）则次日重试。
    """
    employees = (await db.execute(_probation_employees_query())).scalars().all()
    reminded = await _reminded_employee_ids(db, ProbationRemindLog.TYPE_PROBATION_30D)

    deadline = date.today() + timedelta(days=DAYS_AHEAD_FOR_LEADER)
    due = [
        e for e in employees
        if e.id not in reminded
        and e.computed_probation_end is not None
        and e.computed_probation_end <= deadline
    ]
    if not due:
        return

    notified: set[UUID] = set()

    # 1) HR 名单：提醒员工发起转正申请的抓手
    if hr_receivers:
        lines = [
            f"- {e.name}（{e.department} · {e.position}，转正到期 {e.computed_probation_end}，"
            f"{_days_left_text(e.computed_probation_days_left)}）"
            for e in due
        ]
        card = {
            "schema": "2.0",
            "header": {"title": {"tag": "plain_text", "content": "试用期转正前提醒（30 天名单）"}, "template": "orange"},
            "body": {"elements": [{"tag": "markdown", "content": (
                f"以下 **{len(due)}** 名员工试用期 {DAYS_AHEAD_FOR_LEADER} 天内到期，"
                "请及时通知员工本人在飞书发起转正申请（工作台 → 审批 → 搜索「试用期员工转正申请」）；"
                f"{_PUSH_ENTRY_HINT}：\n\n" + "\n".join(lines)
            )}]},
        }
        sent_any = False
        for open_id in hr_receivers:
            sent_any = await _send_user_card(open_id, card) or sent_any
        if sent_any:
            notified.update(e.id for e in due)

    # 2) 部门负责人知悉：关注试用期表现（不胜任须提前一个月书面通知本人）
    dept_rows = (await db.execute(
        select(HrDepartment.name, HrDepartment.department_manager_name).where(
            HrDepartment.is_deleted.is_(False),
            HrDepartment.department_manager_name.is_not(None),
        )
    )).all()
    manager_by_dept = {name: manager for name, manager in dept_rows}

    from app.modules.hr.feishu_review_service import _lookup_open_id

    by_manager: dict[str, list[Employee]] = {}
    for e in due:
        manager = manager_by_dept.get(e.department)
        if not manager:
            logger.warning("30 天提醒跳过 %s（部门 %s 未配置负责人）", e.name, e.department)
            continue
        by_manager.setdefault(manager, []).append(e)

    for manager, members in by_manager.items():
        manager_open_id = await _lookup_open_id(manager)
        if not manager_open_id:
            logger.warning("30 天提醒跳过负责人 %s（无 open_id）", manager)
            continue
        lines = [
            f"- **{e.name}**（{e.position} · 转正到期 {e.computed_probation_end}，"
            f"{_days_left_text(e.computed_probation_days_left)}）"
            for e in members
        ]
        card = {
            "schema": "2.0",
            "header": {"title": {"tag": "plain_text", "content": "试用期转正前提醒"}, "template": "orange"},
            "body": {"elements": [{"tag": "markdown", "content": (
                f"以下 **{len(members)}** 名员工试用期 {DAYS_AHEAD_FOR_LEADER} 天内到期，"
                f"请关注其试用期表现；经考核不胜任的，须提前一个月书面通知本人"
                f"（转正申请由员工本人在飞书发起，届时请在审批中给出意见）：\n\n" + "\n".join(lines)
            )}]},
        }
        if await _send_user_card(manager_open_id, card):
            notified.update(e.id for e in members)
        else:
            logger.warning("30 天提醒发送失败 manager=%s", manager)

    for emp_id in notified:
        _record_remind(db, emp_id, ProbationRemindLog.TYPE_PROBATION_30D)
    # 仅在有记录时提交
    if db.new:
        await db.commit()


async def run_probation_reminder(db: AsyncSession | None = None) -> None:
    """执行两段扫描；调度器不传 session（自建），测试注入测试会话避免跨事件循环连接。"""
    if db is not None:
        await _run_probation_reminder(db)
        return
    async with async_session_factory() as session:
        await _run_probation_reminder(session)


async def _run_probation_reminder(db: AsyncSession) -> None:
    from app.modules.hr.probation_config import reload_probation_config

    await reload_probation_config(db)
    receivers = await _load_reminder_open_ids(db)
    await _remind_hr_due_soon(db, receivers)
    await _remind_30d(db, receivers)


PROBATION_REMINDER_TASK = TaskDefinition(
    name="hr.probation.reminder",
    schedule=ScheduleConfig(strategy=ScheduleStrategy.FIXED_TIME, time_of_day=REMIND_TIME_OF_DAY),
    coro=run_probation_reminder,
    timeout_seconds=120,
    module="hr",
)
