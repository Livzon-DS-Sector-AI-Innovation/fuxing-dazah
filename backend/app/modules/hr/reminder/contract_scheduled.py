"""劳动合同到期提醒：每周一、周五 09:10 扫描 N 天内到期的劳动合同（缺省 50 天），飞书卡片提醒 HR。

到期日有两个来源——不是所有员工都有电子 PDF 劳动合同，所以员工档案的「合同期」也要看：
- 电子合同档案（hr.labor_contracts）里每位在职人员最新的一份合同；
- 员工档案（hr.employees）的合同结束日期，电子合同档案里没有的人靠它。

按工号合并、每人只报一个到期日（pick_expiring）：最新一份电子合同是无固定期限的不再提示；
否则取两个来源里「今天以后最早」的到期日——宁可早提醒，不能等更晚的那个日期才报。已过期
的不在内（档案页列表里另有「已到期」提示），离职人员（档案状态为离职，或已有离职记录）
两边都不提醒。续签在「劳动合同」页发起（飞书卡片请部门负责人确认，见 labor_contract/renewal.py）：
这里只提醒、不改任何状态；续签后在「劳动合同」
录入新合同，旧合同不再是「最新的一份」，自然不再提醒。

配置走人事提醒框架 KV（hr.system_settings，设置页「转正与合同到期提醒」）：
- hr_reminder.contract_expiry.enabled    缺省 true
- hr_reminder.contract_expiry.open_ids   接收人（姓名或 open_id，逗号分隔）
- hr_reminder.contract_expiry.days_ahead 提前天数，缺省 50

未配置接收人只记日志、不推送（与转正提醒一致）。调度器按 FIXED_TIME 每天 09:10 触发，
只有周一、周五放行发送——其他日子即使因服务重启补跑触发也直接跳过，不改 last_run_on。
调度器的上次运行时间不跨重启，晚于 09:10 启动会立即补跑一轮：以
hr_reminder.contract_expiry.last_run_on（最近一次扫描的日期）守卫，
同一天至多扫描一轮——不然每重启一次 HR 就重复收到一张卡。
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.modules.hr.labor_contract import repository as contract_repo
from app.modules.hr.labor_contract.models import LaborContract
from app.modules.hr.models import Employee, SystemSetting
from app.modules.hr.reminder.config import (
    KEY_PREFIX,
    ReminderConfig,
    load_reminder_config,
    resolve_receivers,
)
from app.platform.scheduler import ScheduleConfig, ScheduleStrategy, TaskDefinition

logger = logging.getLogger(__name__)

REMIND_TIME_OF_DAY = "09:10"
REMINDER_TYPE = "contract_expiry"
# 发送提醒的星期（date.weekday()：0=周一，4=周五）；调度仍按每天 09:10 判断触发
REMIND_WEEKDAYS = (0, 4)
DEFAULT_DAYS_AHEAD = 50
MAX_DAYS_AHEAD = 365
# 卡片里最多列这么多名（到期日从近到远），其余的只报个数。
# 一年 200 多人到期时平均每个 50 天窗口约 30 名，上限要留出余量，常态不该被截断
CARD_MAX_LINES = 60
# 「今天这一轮已经跑过」的日期，挡住服务重启后的补跑
KEY_LAST_RUN_ON = f"{KEY_PREFIX}.{REMINDER_TYPE}.last_run_on"
# 卡片行里标在签订次数位置上的出处说明：到期日取自员工档案的「合同期」
ROSTER_LABEL = LaborContract.SOURCE_LABELS[LaborContract.SOURCE_EMPLOYEE_ARCHIVE]


@dataclass(slots=True)
class ContractDue:
    """一位在职人员要提醒的那一个到期日（每人一条）。"""

    employee_number: str
    name: str
    department: str
    end_date: date
    #: 出处：电子合同 = 签订次数标签（第一次签订 / 第二次续签…）；员工档案 = ROSTER_LABEL
    label: str


def effective_days_ahead(configured: int | None) -> int:
    """提前天数：没配、或配得没法用（0 / 负数 / 超过一年）时按缺省 50 天。"""
    if configured is not None and 0 < configured <= MAX_DAYS_AHEAD:
        return configured
    return DEFAULT_DAYS_AHEAD


def is_reminder_day(day: date) -> bool:
    """只在周一、周五发送提醒；其余日子调度器即使触发也跳过。"""
    return day.weekday() in REMIND_WEEKDAYS


def pick_expiring(
    contracts: Sequence[LaborContract], employees: Sequence[Employee], *,
    today: date, days_ahead: int,
) -> list[ContractDue]:
    """合并电子合同档案与员工档案「合同期」，筛出窗口内到期的人，到期日从近到远。

    contracts 是在职人员的电子合同（未按签订次数筛过），employees 是填了合同结束日期的员工档案；
    每人只报一个到期日：两个来源里今天以后最早的那个，日期相同按电子合同报。
    最新一份电子合同是无固定期限的、或各来源都已过期的，不报。
    """
    latest: dict[str, LaborContract] = {}
    for contract in contracts:
        current = latest.get(contract.employee_number)
        if current is None or contract.seq_no > current.seq_no:
            latest[contract.employee_number] = contract
    roster = {e.employee_number: e for e in employees if e.status != "离职"}

    deadline = today + timedelta(days=days_ahead)
    due: list[ContractDue] = []
    for number in sorted(latest.keys() | roster.keys()):
        latest_contract = latest.get(number)
        # 最新一份电子合同是无固定期限：之后不会再到期，员工档案里没更新的旧日期不作数
        if latest_contract is not None and latest_contract.end_date is None:
            continue
        # (到期日, 出处, 姓名, 部门)；电子合同排前面，日期相同时 min 取到它
        candidates: list[tuple[date, str, str, str | None]] = []
        if latest_contract is not None and latest_contract.end_date is not None:
            candidates.append((
                latest_contract.end_date, latest_contract.seq_label,
                latest_contract.name, latest_contract.department,
            ))
        employee = roster.get(number)
        if employee is not None and employee.contract_end_date is not None:
            candidates.append((employee.contract_end_date, ROSTER_LABEL, employee.name, employee.department))
        upcoming = [item for item in candidates if item[0] >= today]
        if not upcoming:
            continue
        end_date, label, name, department = min(upcoming, key=lambda item: item[0])
        if end_date <= deadline:
            due.append(ContractDue(
                employee_number=number, name=name, department=department or "—",
                end_date=end_date, label=label,
            ))
    due.sort(key=lambda item: (item.end_date, item.employee_number))
    return due


def _countdown(end_date: date, today: date) -> str:
    days = (end_date - today).days
    return "今天到期" if days == 0 else f"剩 {days} 天"


def contract_card(
    items: Sequence[ContractDue], *, days_ahead: int, today: date,
) -> dict[str, Any]:
    """到期提醒卡片：items 已按到期日从近到远，最多列 CARD_MAX_LINES 份，其余的只报个数。"""
    shown = list(items[:CARD_MAX_LINES])
    lines = [
        f"{d.name}（{d.department} · 工号 {d.employee_number} · {d.label} · "
        f"到期 {d.end_date}，{_countdown(d.end_date, today)}）"
        for d in shown
    ]
    content = (
        f"以下 **{len(items)}** 名在职人员的劳动合同 {days_ahead} 天内到期，请及时安排续签：\n\n"
        + "\n".join(lines)
    )
    rest = len(items) - len(shown)
    if rest:
        # 不写具体档位：提前天数可以设成 1–365 任意值，而档案页的「到期」筛选只有固定几档
        content += (
            f"\n\n其余 {rest} 名到期较晚、没有逐条列出：有电子合同的到「劳动合同」用「到期」筛选查看，"
            "其余按员工档案的合同结束日期筛选。"
        )
    if any(d.label == ROSTER_LABEL for d in shown):
        content += f"\n\n「{ROSTER_LABEL}」：电子合同档案里没有这份合同，到期日按员工档案的「合同期」算。"
    content += "\n\n续签完成后请在人事系统「劳动合同」录入新合同，录入后不再提醒。"
    return {
        "schema": "2.0",
        "header": {"title": {"tag": "plain_text", "content": "劳动合同到期提醒"}, "template": "orange"},
        "body": {"elements": [{"tag": "markdown", "content": content}]},
    }


async def _last_run_on(db: AsyncSession) -> date | None:
    """最近一次扫描的日期；没跑过、或值写坏了，都当没跑过。"""
    value = (await db.execute(
        select(SystemSetting.value).where(
            SystemSetting.key == KEY_LAST_RUN_ON,
            SystemSetting.is_deleted.is_(False),
        )
    )).scalar_one_or_none()
    try:
        return date.fromisoformat(value or "")
    except ValueError:
        return None


async def _mark_ran(db: AsyncSession, today: date) -> None:
    """记下「今天这一轮已经跑过」并提交（有这一行就改，软删的行复活）。"""
    row = (await db.execute(
        select(SystemSetting).where(SystemSetting.key == KEY_LAST_RUN_ON)
    )).scalar_one_or_none()
    if row is None:
        db.add(SystemSetting(
            key=KEY_LAST_RUN_ON, value=today.isoformat(),
            description="劳动合同到期提醒最近一次扫描的日期",
        ))
    else:
        row.value = today.isoformat()
        row.is_deleted = False
    await db.commit()


async def _send_to_all(open_ids: Sequence[str], card: dict[str, Any]) -> int:
    """逐个发送，返回送达人数；单个接收人失败不影响其余。"""
    from app.platform.integrations.feishu.notification import send_user_card

    sent = 0
    for open_id in open_ids:
        try:
            if await send_user_card(open_id, card=card):
                sent += 1
        except Exception as exc:  # noqa: BLE001 — 单个接收人失败不影响其余
            logger.warning("劳动合同到期提醒发送失败 open_id=%s: %s", open_id, exc)
    return sent


async def _remind(
    db: AsyncSession, config: ReminderConfig, *, days_ahead: int, today: date,
) -> None:
    """合并两个来源、筛出窗口内到期的人并发卡；没有到期合同、或没配接收人时不发。"""
    due = pick_expiring(
        await contract_repo.list_latest_in_service(db),
        await contract_repo.list_in_service_with_contract_end(db),
        today=today, days_ahead=days_ahead,
    )
    if not due:
        logger.info("劳动合同到期提醒：%d 天窗口内没有到期的合同", days_ahead)
        return
    receivers = await resolve_receivers(db, config.receivers)
    if not receivers:
        logger.info(
            "未配置提醒接收人（system_settings: hr_reminder.%s.open_ids），跳过推送（仅日志）",
            REMINDER_TYPE,
        )
        return
    sent = await _send_to_all(receivers, contract_card(due, days_ahead=days_ahead, today=today))
    logger.info(
        "劳动合同到期提醒已发送 %d 人（窗口 %d 天，到期 %d 人，其中按员工档案合同期 %d 人）",
        sent, days_ahead, len(due), sum(1 for d in due if d.label == ROSTER_LABEL),
    )


async def run_contract_reminder(*, today: date | None = None) -> None:
    """每周一、周五 09:10：窗口内有到期合同时给接收人发一张汇总卡片；同一天至多跑一轮。

    调度器每天 09:10 都会调用，这里只放行周一、周五（其他星期几的 09:10 触发直接返回）。
    today 仅供测试注入，生产由调度器无参调用。
    """
    today = today if today is not None else date.today()
    if not is_reminder_day(today):
        logger.info("劳动合同到期提醒只在周一、周五发送，%s 跳过", today)
        return
    async with async_session_factory() as db:
        config = await load_reminder_config(db, REMINDER_TYPE, default_days_ahead=DEFAULT_DAYS_AHEAD)
        if not config.enabled:
            logger.info("劳动合同到期提醒已停用（hr_reminder.%s.enabled=false）", REMINDER_TYPE)
            return
        if await _last_run_on(db) == today:
            logger.info("劳动合同到期提醒今天已经跑过，跳过（服务重启后的补跑不重发）")
            return
        await _remind(db, config, days_ahead=effective_days_ahead(config.days_ahead), today=today)
        await _mark_ran(db, today)


CONTRACT_REMINDER_TASK = TaskDefinition(
    name="hr.contract.reminder",
    schedule=ScheduleConfig(strategy=ScheduleStrategy.FIXED_TIME, time_of_day=REMIND_TIME_OF_DAY),
    coro=run_contract_reminder,
    timeout_seconds=60,
    module="hr",
)
