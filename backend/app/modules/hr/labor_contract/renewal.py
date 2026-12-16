"""劳动合同续签流程：HR 发起 → 飞书卡片请部门负责人确认 → 同意后通知 HR 与员工 → 录入新合同自动收尾。

签字在线下办，平台不承载审批：这里只有一条通知链和一条流程记录（ContractRenewal）。
- 发起：解析部门负责人（部门管理里手工选的）和员工本人的飞书账号，给负责人发确认卡片
- 回调：负责人在卡片上点「同意续签 / 不续签」。飞书要求卡片回调 3 秒内响应，所以回调里
  只校验、落库并返回，HR 卡和员工卡交给后台任务发
- 收尾：HR 录入的新合同把到期日延后了，这条记录自动变成「已续签」

HR 接收人复用劳动合同到期提醒的接收人（hr_reminder.contract_expiry.open_ids）。
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.core.exceptions import AppException, NotFoundException
from app.core.time import APP_TZ, now
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.models import ContractRenewal, LaborContract
from app.modules.hr.models import Employee, HrDepartment
from app.modules.hr.reminder.config import load_reminder_config, resolve_receivers

logger = logging.getLogger(__name__)

# 卡片按钮回调的 action 名（平台按它查表分发）；按钮 value 另带 renewal_id 和 decision
CARD_ACTION = "hr.contract.renewal.decide"
DECISION_AGREE = "agree"
DECISION_DECLINE = "decline"

# 回调返回之后还在发卡的后台任务；留强引用，防止任务跑完前被回收
_PENDING_NOTIFY: set[asyncio.Task[None]] = set()


# ─── 发起前的事实 ───


@dataclass(frozen=True, slots=True)
class CurrentTerm:
    """被续签的那份合同：电子合同（有 id）或员工档案合同期（只有到期日）。"""

    contract_id: UUID | None
    end_date: date | None
    #: 电子合同的「第一次签订 / 第 N 次续签」；按员工档案合同期发起时为空
    seq_label: str | None


async def current_term(db: AsyncSession, employee: Employee) -> CurrentTerm:
    """被续签的是哪份合同：有电子合同取签订次数最高的那份，否则看员工档案的合同结束日期
    （与到期提醒同口径）。"""
    contracts = await repo.list_by_employee(db, employee.employee_number)
    if contracts:
        latest = max(contracts, key=lambda c: c.seq_no)
        return CurrentTerm(latest.id, latest.end_date, latest.seq_label)
    return CurrentTerm(None, employee.contract_end_date, None)


def _require_end_date(term: CurrentTerm, *, renewing: bool) -> date:
    """没有到期日就没法续签也没法终止；按来源给出能照着做的原因。"""
    if term.end_date is not None:
        return term.end_date
    if term.contract_id is None:
        raise AppException(message="员工档案没有登记合同结束日期，请先录入合同")
    if renewing:
        raise AppException(message="该员工最新一份合同是无固定期限，不需要续签")
    raise AppException(message="该员工是无固定期限合同，没有到期日可终止；员工离职请走离职办理")


async def _in_service_employee(db: AsyncSession, employee_number: str) -> Employee:
    employee = await repo.get_employee(db, employee_number)
    if employee is None:
        raise NotFoundException("员工档案", f"工号 {employee_number}")
    if await repo.is_departed(db, employee_number):
        raise AppException(message="该员工已离职，不能再办理合同续签")
    return employee


async def resolve_leader(db: AsyncSession, department: str) -> tuple[str, str]:
    """部门负责人（部门管理里手工选的）及其飞书 open_id。

    账号解析与转正提醒同一口径（feishu_review_service._lookup_open_id）：登录账号里同名唯一，
    否则员工档案的飞书 ID 兜底；解析不到就不发——宁可不发也不发错人。
    """
    rows = (await db.execute(
        select(HrDepartment.department_manager_name).where(
            HrDepartment.name == department,
            HrDepartment.is_deleted.is_(False),
            HrDepartment.department_manager_name.is_not(None),
        )
    )).scalars().all()
    names = sorted({name.strip() for name in rows if name and name.strip()})
    if not names:
        raise AppException(message=f"部门「{department}」还没设置负责人，请先在「部门管理」里选择")
    if len(names) > 1:
        raise AppException(message=f"有多个同名部门「{department}」且负责人不一致，无法确定发给谁")
    leader_name = names[0]

    from app.modules.hr.feishu_review_service import _lookup_open_id

    leader_open_id = await _lookup_open_id(leader_name)
    if not leader_open_id:
        raise AppException(
            message=f"部门负责人「{leader_name}」没有可用的飞书账号（没登录过系统，或同名多账号），"
                    "发不出确认卡片",
        )
    return leader_name, leader_open_id


async def hr_receivers(db: AsyncSession) -> list[str]:
    """HR 接收人的 open_id：复用劳动合同到期提醒的接收人（设置页「转正与合同到期提醒」）。"""
    # 提醒类型键跟到期提醒任务共用一个定义，免得两边各写一份对不上
    from app.modules.hr.reminder.contract_scheduled import REMINDER_TYPE

    config = await load_reminder_config(db, REMINDER_TYPE)
    return await resolve_receivers(db, config.receivers)


async def _employee_open_id(employee: Employee) -> str | None:
    from app.modules.hr.service.probation_notify import resolve_employee_open_id

    return await resolve_employee_open_id(employee)


# ─── 卡片（纯函数，只拼内容不发）───


def _label(text: str) -> dict[str, str]:
    return {"tag": "plain_text", "content": text}


def _card(title: str, template: str, content: str) -> dict[str, Any]:
    return {
        "schema": "2.0",
        "header": {"title": _label(title), "template": template},
        "body": {"elements": [{"tag": "markdown", "content": content}]},
    }


def _expiry_text(end_date: date, today: date) -> str:
    """到期日的说法：还没到报剩余天数，今天到期和已过期的各有各的说法。"""
    days = (end_date - today).days
    if days < 0:
        return f"已于 {end_date} 到期"
    if days == 0:
        return f"今天（{end_date}）到期"
    return f"将于 {end_date} 到期（剩 {days} 天）"


def _person(renewal: ContractRenewal) -> str:
    """员工的一句话身份：姓名加括号里的部门、岗位、工号。"""
    parts = [renewal.department, renewal.position or "", f"工号 {renewal.employee_number}"]
    return f"**{renewal.name}**（{' · '.join(p for p in parts if p)}）"


def leader_card(renewal: ContractRenewal, *, seq_label: str | None, today: date) -> dict[str, Any]:
    """给部门负责人的确认卡片：谁的合同何时到期，附「同意续签 / 不续签」两个按钮。

    卡片 JSON 2.0 的交互组件直接放在 body.elements 里，回传数据写在按钮的 behaviors 上。
    """
    contract = f"{seq_label}的合同" if seq_label else "劳动合同"
    return {
        "schema": "2.0",
        "header": {"title": _label("劳动合同续签确认"), "template": "orange"},
        "body": {"elements": [
            {"tag": "markdown", "content": (
                f"{_person(renewal)}的{contract}{_expiry_text(renewal.current_end_date, today)}。\n"
                "人事发起续签，请确认是否续签："
            )},
            {
                "tag": "button",
                "text": _label("同意续签"),
                "type": "primary_filled",
                "behaviors": [{"type": "callback", "value": {
                    "action": CARD_ACTION, "renewal_id": str(renewal.id), "decision": DECISION_AGREE,
                }}],
            },
            {
                "tag": "button",
                "text": _label("不续签"),
                "type": "default",
                "behaviors": [{"type": "callback", "value": {
                    "action": CARD_ACTION, "renewal_id": str(renewal.id), "decision": DECISION_DECLINE,
                }}],
            },
        ]},
    }


def decided_card(renewal: ContractRenewal, *, note: str | None = None) -> dict[str, Any]:
    """负责人点过按钮（或记录已失效）后原地替换的卡片：写明结果，不再有按钮。

    note 是补充说明，例如员工已离职时这条续签为什么作废。
    """
    if renewal.status == ContractRenewal.STATUS_AGREED:
        template, result = "green", (
            f"你已**同意**为 **{renewal.name}** 续签。人事会通知员工本人到人事部签订续签合同。"
        )
    elif renewal.status == ContractRenewal.STATUS_DECLINED:
        template, result = "grey", (
            f"你已选择**不续签**（**{renewal.name}**）。已告知人事，员工本人没有收到通知。"
        )
    else:
        label = ContractRenewal.STATUS_LABELS.get(renewal.status, renewal.status)
        template, result = "grey", f"**{renewal.name}** 的这条续签已结束（{label}），无需再处理。"
    if renewal.leader_decided_at is not None:
        # timestamptz 读回来是 UTC 瞬时值，给人看的时间统一换成应用时区
        decided_at = renewal.leader_decided_at.astimezone(APP_TZ)
        result += f"\n\n处理时间：{decided_at:%Y-%m-%d %H:%M}"
    if note:
        result += f"\n\n{note}"
    return _card("劳动合同续签确认", template, result)


def employee_card(renewal: ContractRenewal, *, today: date) -> dict[str, Any]:
    """给员工本人的签约通知：负责人已同意续签，请到人事部签纸质合同。

    系统只有公司电脑能访问，卡片不让人来系统里办任何事。
    """
    return _card("劳动合同续签通知", "blue", (
        f"**{renewal.name}**，您好：\n\n"
        f"您与公司的劳动合同{_expiry_text(renewal.current_end_date, today)}，"
        "部门负责人已同意续签。请尽快到人事部签订续签合同（纸质）。"
    ))


def hr_card(renewal: ContractRenewal, *, today: date) -> dict[str, Any]:
    """给 HR 接收人的卡片：负责人同意了就准备续签合同，不续签就另行安排。

    员工通知发没发出去、还是压根没找到账号，按记录上的实际结果写。
    """
    expiry = _expiry_text(renewal.current_end_date, today)
    if renewal.status == ContractRenewal.STATUS_AGREED:
        if renewal.employee_open_id is None:
            employee_line = "**没找到员工本人的飞书账号，请线下通知本人。**"
        elif renewal.employee_notified:
            employee_line = "已通知员工本人到人事部签订续签合同。"
        else:
            employee_line = "**员工本人的通知没发出去，请线下通知本人。**"
        return _card("劳动合同续签：负责人已同意", "green", (
            f"{renewal.department}负责人 **{renewal.leader_name}** 已同意 {_person(renewal)}续签，"
            f"原合同{expiry}。\n"
            f"{employee_line}\n"
            "签完请在人事系统「劳动合同」录入新合同。"
        ))
    return _card("劳动合同续签：负责人选择不续签", "orange", (
        f"{renewal.department}负责人 **{renewal.leader_name}** 选择不续签："
        f"{_person(renewal)}的原合同{expiry}。\n"
        "员工本人没有收到通知，后续请另行安排。"
    ))


async def _send_card(open_id: str, card: dict[str, Any]) -> bool:
    """发一张卡片；发不出去记日志并返回 False，不让整条流程因发卡失败而中断。"""
    from app.platform.integrations.feishu.notification import send_user_card

    try:
        return bool(await send_user_card(open_id, card=card))
    except Exception:  # noqa: BLE001 — 发卡失败要转成流程里的结果
        logger.exception("续签卡片发送失败 open_id=%s", open_id)
        return False


# ─── 发起 / 终止 / 撤销 ───


def _mark(renewal: ContractRenewal, status: str, user_id: UUID | None) -> None:
    renewal.status = status
    renewal.updated_by = user_id


async def initiate(
    db: AsyncSession, *, employee_number: str, user_id: UUID | None,
) -> ContractRenewal:
    """HR 发起续签：先把待确认记录写进当前事务，再给部门负责人发确认卡片。

    已有「终止」记录（负责人不续签 / 手动终止）时，发起即视为撤回终止决定：旧记录撤销、
    新建一条。进行中的续签不能重复发起。员工本人没找到飞书账号也照样发起，负责人同意后
    由 HR 卡片提示线下通知。卡片发不出去时整个事务回滚，不留记录。
    """
    employee = await _in_service_employee(db, employee_number)
    term = await current_term(db, employee)
    end_date = _require_end_date(term, renewing=True)
    existing = await repo.open_renewal_for_employee(db, employee_number, for_update=True)
    if existing is not None and existing.status in ContractRenewal.RENEWING_STATUSES:
        raise AppException(message="该员工已有进行中的续签，等负责人确认；要重新发起请先撤销")
    if not await hr_receivers(db):
        raise AppException(
            message="还没配置 HR 接收人：请到「系统设置 → 转正与合同到期提醒」"
                    "填写劳动合同到期提醒的接收人",
        )
    leader_name, leader_open_id = await resolve_leader(db, employee.department)
    renewal = ContractRenewal(
        # id 预生成：卡片按钮里要带它，不能等 flush 才有
        id=uuid4(),
        employee_number=employee.employee_number,
        name=employee.name,
        department=employee.department,
        position=employee.position,
        contract_id=term.contract_id,
        current_end_date=end_date,
        status=ContractRenewal.STATUS_PENDING,
        leader_name=leader_name,
        leader_open_id=leader_open_id,
        employee_open_id=await _employee_open_id(employee),
        created_by=user_id,
    )
    try:
        async with db.begin_nested():
            if existing is not None:
                # 先把旧的终止记录撤销，腾出「一人一条未结束记录」的位置，再插新的
                _mark(existing, ContractRenewal.STATUS_CANCELLED, user_id)
                await db.flush()
            db.add(renewal)
            await db.flush()
            if not await _send_card(
                leader_open_id, leader_card(renewal, seq_label=term.seq_label, today=now().date()),
            ):
                raise AppException(
                    message="确认卡片发送失败，请稍后重试（机器人不可用，或负责人收不到消息）",
                )
    except IntegrityError as exc:
        raise AppException(message="该员工已有进行中的续签，请刷新后重试") from exc
    logger.info("发起劳动合同续签: %s(%s) 负责人=%s 到期 %s",
                renewal.name, renewal.employee_number, leader_name, end_date)
    return renewal


async def terminate(
    db: AsyncSession, *, employee_number: str, user_id: UUID | None,
) -> ContractRenewal:
    """HR 手动标记终止：线下已定好到期不续签。进行中的续签一并撤销；不发任何卡片。"""
    employee = await _in_service_employee(db, employee_number)
    term = await current_term(db, employee)
    end_date = _require_end_date(term, renewing=False)
    existing = await repo.open_renewal_for_employee(db, employee_number, for_update=True)
    if existing is not None and existing.status == ContractRenewal.STATUS_TERMINATED:
        raise AppException(message="该员工已标记终止，无需重复标记")
    renewal = ContractRenewal(
        id=uuid4(),
        employee_number=employee.employee_number,
        name=employee.name,
        department=employee.department,
        position=employee.position,
        contract_id=term.contract_id,
        current_end_date=end_date,
        status=ContractRenewal.STATUS_TERMINATED,
        decision_source=ContractRenewal.DECISION_MANUAL,
        created_by=user_id,
    )
    try:
        async with db.begin_nested():
            if existing is not None:
                _mark(existing, ContractRenewal.STATUS_CANCELLED, user_id)
                await db.flush()
            db.add(renewal)
            await db.flush()
    except IntegrityError as exc:
        raise AppException(message="该员工的续签状态刚发生变化，请刷新后重试") from exc
    logger.info("标记劳动合同终止: %s(%s) 到期 %s", renewal.name, renewal.employee_number, end_date)
    return renewal


async def cancel(
    db: AsyncSession, renewal: ContractRenewal, *, user_id: UUID | None,
) -> ContractRenewal:
    """HR 撤销：未结束的记录都能撤销，撤销后合同状态回到按到期日现算。"""
    if renewal.status not in ContractRenewal.OPEN_STATUSES:
        raise AppException(message="这条续签记录已经结束，不能撤销")
    _mark(renewal, ContractRenewal.STATUS_CANCELLED, user_id)
    await db.flush()
    logger.info("撤销劳动合同续签记录: %s(%s)", renewal.name, renewal.employee_number)
    # UPDATE 不回填 updated_at：按主键重查后再交给接口序列化
    fresh = await repo.get_renewal(db, renewal.id)
    return fresh if fresh is not None else renewal


async def complete_if_extended(db: AsyncSession, contract: LaborContract) -> None:
    """录入 / 修改后的合同把到期日延后了：这位员工未结束的续签记录就此收尾。

    按「到期日更晚」而不是「签订次数更大」判断——批量导入历史扫描件时，老合同的到期日
    比记录里的早，不该把还在走的续签标成已续签。负责人不续签、手动终止之后又签了的也一样收尾。
    """
    renewal = await repo.open_renewal_for_employee(db, contract.employee_number, for_update=True)
    if renewal is None:
        return
    if contract.end_date is not None and contract.end_date <= renewal.current_end_date:
        return
    renewal.status = ContractRenewal.STATUS_COMPLETED
    renewal.renewed_contract_id = contract.id
    await db.flush()
    logger.info("劳动合同续签收尾: %s(%s) 新合同到期 %s",
                renewal.name, renewal.employee_number, contract.end_date)


# ─── 负责人确认回调（平台卡片分发）───


def _toast(kind: str, content: str) -> dict[str, Any]:
    return {"toast": {"type": kind, "content": content}}


def _raw(card: dict[str, Any]) -> dict[str, Any]:
    """回调里原地更新卡片用的包裹：type=raw 表示 data 是卡片 JSON 本身。"""
    return {"type": "raw", "data": card}


def _parse_id(value: object) -> UUID | None:
    try:
        return UUID(str(value or ""))
    except ValueError:
        return None


async def handle_decision(payload: dict[str, Any], user_id: str) -> dict[str, Any] | None:
    """卡片按钮回调：部门负责人点「同意续签 / 不续签」。

    平台 event_handler 在 payload 附加 _open_id（点击人）。飞书要求 3 秒内响应，这里只做
    校验和落库，并返回 toast + 原地更新的卡片；HR 卡、员工卡交给后台任务发。
    """
    renewal_id = _parse_id(payload.get("renewal_id"))
    decision = payload.get("decision")
    open_id = payload.get("_open_id") or ""
    if renewal_id is None or decision not in (DECISION_AGREE, DECISION_DECLINE):
        return _toast("error", "卡片数据缺失，请联系人事重新发起")

    async with async_session_factory() as session:
        renewal = await repo.get_renewal(session, renewal_id, for_update=True)
        if renewal is None:
            return _toast("error", "找不到这条续签记录，可能已被撤销，请联系人事")
        if renewal.status != ContractRenewal.STATUS_PENDING:
            return {"toast": {"type": "info", "content": "这条续签已经处理过"},
                    "card": _raw(decided_card(renewal))}
        # 必须是收到卡片的负责人本人点；别人点了卡片不变、只提示
        if open_id != renewal.leader_open_id:
            return _toast("error", "请由收到这张卡片的部门负责人本人确认")
        if await repo.is_departed(session, renewal.employee_number):
            _mark(renewal, ContractRenewal.STATUS_CANCELLED, None)
            await session.commit()
            return {
                "toast": {"type": "error", "content": "该员工已离职，这条续签已作废"},
                "card": _raw(decided_card(renewal, note="该员工已离职，这条续签已作废，无需处理。")),
            }
        renewal.status = (
            ContractRenewal.STATUS_AGREED if decision == DECISION_AGREE
            else ContractRenewal.STATUS_DECLINED
        )
        renewal.leader_decision = decision
        renewal.leader_decided_at = now()
        renewal.decision_source = ContractRenewal.DECISION_LEADER
        await session.commit()
        result = {"toast": {"type": "success", "content": "已记录你的意见"},
                  "card": _raw(decided_card(renewal))}

    _schedule_notify(renewal_id)
    return result


def _schedule_notify(renewal_id: UUID) -> None:
    task = asyncio.create_task(notify_after_decision(renewal_id))
    _PENDING_NOTIFY.add(task)
    task.add_done_callback(_PENDING_NOTIFY.discard)


async def notify_after_decision(renewal_id: UUID) -> None:
    """负责人表态后发卡：同意时先给员工本人发签约通知，再把结果（含员工通知发没发出去）
    告诉 HR 接收人；不续签只告诉 HR。记录已不在等表态后的两种状态上就不发。"""
    async with async_session_factory() as session:
        renewal = await repo.get_renewal(session, renewal_id)
        if renewal is None or renewal.status not in (
            ContractRenewal.STATUS_AGREED, ContractRenewal.STATUS_DECLINED,
        ):
            return
        today = now().date()
        if renewal.status == ContractRenewal.STATUS_AGREED and renewal.employee_open_id:
            sent = await _send_card(renewal.employee_open_id, employee_card(renewal, today=today))
            if sent != renewal.employee_notified:
                renewal.employee_notified = sent
                await session.commit()
        hr_sent = 0
        for open_id in await hr_receivers(session):
            hr_sent += await _send_card(open_id, hr_card(renewal, today=today))
        logger.info(
            "劳动合同续签表态后通知: %s(%s) status=%s 员工已通知=%s HR 送达 %d 人",
            renewal.name, renewal.employee_number, renewal.status,
            renewal.employee_notified, hr_sent,
        )


def register_feishu_callbacks() -> None:
    """hr/lifecycle.py 启动接线：把负责人的确认按钮接到平台卡片分发注册表。"""
    from app.platform.integrations.feishu.event_handler import (
        register_card_action_handler,
    )

    register_card_action_handler(CARD_ACTION, handle_decision)


# ─── 接口形态 ───


def renewal_dict(renewal: ContractRenewal) -> dict[str, Any]:
    """台账行上附带的续签记录（未结束的那条）。"""
    decided_at = renewal.leader_decided_at
    return {
        "id": str(renewal.id),
        "status": renewal.status,
        "status_label": ContractRenewal.STATUS_LABELS.get(renewal.status, renewal.status),
        "leader_name": renewal.leader_name,
        "leader_decision": renewal.leader_decision,
        "leader_decided_at": decided_at.isoformat() if decided_at else None,
        "employee_reachable": bool(renewal.employee_open_id),
        "employee_notified": renewal.employee_notified,
        "current_end_date": renewal.current_end_date.isoformat(),
        "created_at": renewal.created_at.isoformat() if renewal.created_at else None,
    }
