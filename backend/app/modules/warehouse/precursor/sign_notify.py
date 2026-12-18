"""易制毒月度平衡表签字提醒（平台生成当月平衡表后，由仓储机器人私信各签名人）。

平台只读多维表，签字动作在飞书多维表里完成。页面上生成的是「当月」的平衡表时，
按各处签名旁「人员」列选的人生成提醒名单（:func:`plan_sign_reminders`，纯函数），
再逐个发卡片请 TA 去表里在线签字（:func:`send_sign_reminders`）。

- 谁被提醒：有出库的行的使用人、领料人，本期有入库的批次的仓管员；同一个人在
  多处要签的合并成一张卡片；
- 哪些不提醒：签字列里已经有签名图片的、人员列没选人的；
- 发不到的：人员列是手填文本或取不到 open_id 的，记进 ``unreachable`` 回给页面提示；
- 发送走 ``notification.send_card_to_user``，受仓储通知总闸控制（演练模式只落日志）。

卡片上每一处待签都是直达链接（表链接带 ``record`` 参数）：点一下就打开平衡表里要签的
那一行，不用在整张表里找自己要签的行。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from app.modules.warehouse.precursor.balance import (
    BalanceGroup,
    PrecursorReport,
    Signoff,
)

logger = logging.getLogger(__name__)

AUDIT_ACTION = "warehouse.precursor.sign_remind"
# 多维表链接的租户域名（同 agent/cards.py 的记录直达链接）
BASE_URL = "https://j0eukrlohu.feishu.cn/base"
# 各处签名在卡片上的叫法（与平衡表上的列名一致），按这个顺序列
ROLE_LABELS: tuple[tuple[str, str], ...] = (
    ("keeper", "仓管员签名"),
    ("user", "使用人签名"),
    ("picker", "领料人签名"),
)
# 一张卡片里最多列这么多处，超出的只报个数（卡片内容有长度上限）
CARD_ITEM_LIMIT = 20
# 能拼进链接的记录 id（飞书的 record_id 形如 rec 开头的字母数字串）；对不上的只列文字
_RECORD_ID = re.compile(r"^[A-Za-z0-9_-]+$")


@dataclass(frozen=True)
class SignItem:
    """一处待签字：哪一处签名（keeper / user / picker）+ 平衡表上的哪一行。

    ``record_id`` 是那一行在飞书平衡表里的记录 id，卡片上这一处据此渲染成直达链接；
    拿不到时（读表没返回、或报表数据是前端交回来的）为空串，这一处只列文字。
    """

    role: str
    label: str
    record_id: str = ""


@dataclass(frozen=True)
class SignRecipient:
    """一个要被提醒的人：TA 名下所有待签字的地方。"""

    open_id: str
    name: str
    items: tuple[SignItem, ...]


@dataclass(frozen=True)
class SignReminderPlan:
    """一次生成的提醒名单。

    ``unsigned`` 是待签字的总处数；``unreachable`` 是有待签事项但发不到的人（人员列
    没选成人员），页面上要提示出来，否则这些地方会被漏签。
    """

    month: str
    recipients: tuple[SignRecipient, ...]
    unreachable: tuple[str, ...]
    unsigned: int


@dataclass(frozen=True)
class SendSummary:
    """提醒发完的结果（写审计用）。``dry_run`` = 总闸处于演练模式，没有真发。"""

    month: str
    sent: tuple[str, ...]
    failed: tuple[str, ...]
    unreachable: tuple[str, ...]
    unsigned: int
    dry_run: bool


def _batch_label(group: BalanceGroup) -> str:
    """一个批次在平衡表上怎么认：品名 + 批号（没有批号用备案证号）。"""
    name = group.display_name or group.name
    detail = f"批号 {group.batch}" if group.batch else group.cert_display
    return f"{name}（{detail}）" if detail else name


def plan_sign_reminders(
    report: PrecursorReport, today: date | None = None
) -> SignReminderPlan | None:
    """生成「当月」平衡表时的提醒名单；不是当月、或者没有要提醒的人时返回 None。

    ``today`` 是生成这一天（测试可指定）：只认 ``report`` 里落在这一天的自然月的批次组。
    """
    month = f"{today or date.today():%Y-%m}"
    # (open_id, 姓名) → 待签处；保持先后，发卡片时按这个顺序
    places: dict[tuple[str, str], list[SignItem]] = {}

    def add(signoff: Signoff, role: str, label: str) -> None:
        if signoff.has_signature:
            return
        for open_id, name, record_id in zip(
            signoff.open_ids, signoff.names, signoff.record_ids, strict=True
        ):
            item = SignItem(role=role, label=label, record_id=record_id)
            items = places.setdefault((open_id, name), [])
            if item not in items:
                items.append(item)

    for group in report.balance_groups:
        if group.month != month:
            continue
        batch = _batch_label(group)
        if group.has_inbound:
            add(group.keeper_sign, "keeper", batch)
        for line in group.lines:
            # 没出库的行没人要签
            if line.qty is None:
                continue
            label = f"{batch}·{line.dept}" if line.dept else batch
            add(line.user_sign, "user", label)
            add(line.picker_sign, "picker", label)

    if not places:
        return None
    return SignReminderPlan(
        month=month,
        recipients=tuple(
            SignRecipient(open_id=open_id, name=name, items=tuple(items))
            for (open_id, name), items in places.items()
            if open_id
        ),
        unreachable=tuple(name for (open_id, name) in places if not open_id),
        unsigned=sum(len(items) for items in places.values()),
    )


def record_url(table_url: str, record_id: str) -> str:
    """平衡表里某一行的直达链接（表链接带 ``record`` 参数）；没表链接或记录 id 拼不进
    链接时为空串。"""
    if not table_url or not _RECORD_ID.fullmatch(record_id):
        return ""
    return f"{table_url}&record={record_id}"


def _place_line(label: str, record_id: str, table_url: str) -> str:
    """卡片上的一处待签：能定位时是指向那一行的链接，否则只是文字。"""
    url = record_url(table_url, record_id)
    if not url:
        return f"• {label}"
    # 方括号是 markdown 链接语法的边界：标签里出现的换成全角，免把链接拆坏
    text = label.replace("[", "［").replace("]", "］")
    return f"• [{text}]({url})"


def build_sign_reminder_card(
    recipient: SignRecipient, month: str, table_url: str
) -> dict[str, Any]:
    """提醒卡片：这个人在 ``month`` 的平衡表上要签哪些地方，每一处直达要签的那一行；
    定位不到的只列文字，末尾另有整张表的链接兜底。"""
    from app.modules.warehouse.agent.cards import build_card

    shown = recipient.items[:CARD_ITEM_LIMIT]
    sections: list[str] = []
    for role, title in ROLE_LABELS:
        lines = [
            _place_line(item.label, item.record_id, table_url)
            for item in shown
            if item.role == role
        ]
        if lines:
            sections.append(f"**{title}**\n" + "\n".join(lines))
    hidden = len(recipient.items) - len(shown)
    if hidden > 0:
        sections.append(f"……另有 {hidden} 处，请到表里查看")
    intro = f"{recipient.name} 你好，{month} 易制毒月度平衡表已生成，"
    if any(record_url(table_url, item.record_id) for item in shown):
        intro += "点下面每一处可直接打开要签的那一行，"
    intro += "请在飞书多维表里完成在线签字："
    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": intro},
        {"tag": "hr"},
        {"tag": "markdown", "content": "\n\n".join(sections)},
    ]
    if table_url:
        elements += [
            {"tag": "hr"},
            {"tag": "markdown", "content": f"[📋 打开月度平衡表去签字]({table_url})"},
        ]
    return build_card(
        title=f"📝 {month} 易制毒月度平衡表待签字",
        template="orange",
        elements=elements,
    )


def balance_table_url() -> str:
    """月度平衡表的多维表链接（运行参数里的平衡表坐标）；没配置时为空串。"""
    from app.modules.warehouse.precursor.feishu_reader import resolve_config

    balance = resolve_config().balance
    return f"{BASE_URL}/{balance.app_token}?table={balance.table_id}" if balance else ""


def _production_session() -> AbstractAsyncContextManager[Any]:
    from app.core.database import async_session_factory

    return async_session_factory()


# 数据库会话入口（测试 monkeypatch）
_open_session: Callable[[], AbstractAsyncContextManager[Any]] = _production_session


async def _audit(user_id: UUID | None, summary: SendSummary) -> None:
    """留一条审计：谁触发的、提醒了谁、哪些没发到。写失败只记日志，不影响提醒本身。"""
    from app.platform.audit.service import record_audit_log

    try:
        async with _open_session() as session:
            await record_audit_log(
                session,
                action=AUDIT_ACTION,
                user_id=user_id,
                resource_type="warehouse_precursor_balance",
                extra={
                    "month": summary.month,
                    "sent": list(summary.sent),
                    "failed": list(summary.failed),
                    "unreachable": list(summary.unreachable),
                    "unsigned": summary.unsigned,
                    "dry_run": summary.dry_run,
                },
            )
            await session.commit()
    except Exception:  # noqa: BLE001 — 审计是附带动作
        logger.exception("易制毒签字提醒审计写入失败：%s", summary.month)


async def deliver_sign_reminders(
    plan: SignReminderPlan, *, table_url: str, user_id: UUID | None = None
) -> SendSummary:
    """逐个发提醒卡片：一个人发失败不影响其他人，发完写审计。"""
    from app.modules.warehouse.feishu import notification
    from app.modules.warehouse.feishu.notify_gate import is_dry_run

    sent: list[str] = []
    failed: list[str] = []
    for recipient in plan.recipients:
        card = build_sign_reminder_card(recipient, plan.month, table_url)
        try:
            ok = await notification.send_card_to_user(recipient.open_id, card) is not None
        except Exception:  # noqa: BLE001 — 一个人发失败不影响其他人
            logger.exception(
                "易制毒签字提醒发送失败：%s %s", plan.month, recipient.name
            )
            ok = False
        (sent if ok else failed).append(recipient.name)
    summary = SendSummary(
        month=plan.month,
        sent=tuple(sent),
        failed=tuple(failed),
        unreachable=plan.unreachable,
        unsigned=plan.unsigned,
        dry_run=is_dry_run(None),
    )
    await _audit(user_id, summary)
    return summary


async def send_sign_reminders(
    plan: SignReminderPlan, *, user_id: UUID | None = None
) -> SendSummary:
    """后台任务入口：算好表链接再发；异常兜住（后台任务里抛出去没人接）。"""
    try:
        return await deliver_sign_reminders(
            plan, table_url=balance_table_url(), user_id=user_id
        )
    except Exception:  # noqa: BLE001 — 后台任务兜底
        logger.exception("易制毒签字提醒未能发送：%s", plan.month)
        from app.modules.warehouse.feishu.notify_gate import is_dry_run

        return SendSummary(
            month=plan.month,
            sent=(),
            failed=tuple(recipient.name for recipient in plan.recipients),
            unreachable=plan.unreachable,
            unsigned=plan.unsigned,
            dry_run=is_dry_run(None),
        )
