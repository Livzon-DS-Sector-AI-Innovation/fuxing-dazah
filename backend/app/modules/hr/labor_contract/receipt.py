"""劳动合同签收确认：员工线下签完纸质合同后，HR 发起在线签字，请员工确认已收到合同。

签字在外部签字服务上完成，本模块只经平台封装发起 / 查询（app.platform.signature.public_api）。
签字服务没有回调，状态在打开详情时拉取刷新（平台另有每小时一轮的定时刷新）；本模块不存
任何签收字段，一份合同的签收情况全部由签字记录现算：
- 发送条件（全部满足才能发）：已归档扫描件（签署页要把合同扫描件给员工看）、员工在职、
  找得到员工的飞书账号（签署链接只经飞书卡片送达）、没有还在等签的确认、还没有签收过
- 发送：读当前归档的扫描件 → 连同确认语发起签署 → 给员工发飞书卡片（纯文字 + 链接）。
  卡片发不出去就抛错，本次发起的签字记录随请求事务回滚，不留「待签署」却没人收到链接的记录
- 状态：未发送 / 待签署 / 已签收 / 已过期 / 已撤销。撤销是发起人在「我发起的签字」里办的，
  本模块没有撤销入口；过期或撤销后可以重发，历次记录都留着
"""

import base64
import logging
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.core.file_storage import read_object
from app.core.time import APP_TZ
from app.modules.hr.labor_contract import archive_service
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.models import LaborContract
from app.modules.hr.models import Employee
from app.platform.signature import public_api as signature
from app.platform.signature.public_api import (
    BusinessSignature,
    ImageContent,
    MarkdownContent,
    PdfContent,
)

logger = logging.getLogger(__name__)

BUSINESS_TYPE = "hr.labor_contract.receipt"
#: 飞书卡片标题
TITLE = "劳动合同签收确认"

STATUS_NONE = "none"
STATUS_PENDING = "pending"
STATUS_SIGNED = "signed"
STATUS_EXPIRED = "expired"
STATUS_REVOKED = "revoked"
STATUS_LABELS = {
    STATUS_NONE: "未发送",
    STATUS_PENDING: "待签署",
    STATUS_SIGNED: "已签收",
    STATUS_EXPIRED: "已过期",
    STATUS_REVOKED: "已撤销",
}

SEND_FAILED_MESSAGE = "飞书卡片发送失败，请稍后重试（机器人不可用，或员工收不到消息）"

_PDF = "application/pdf"
ImageMime = Literal["image/jpeg", "image/png", "image/webp"]
#: 归档扫描件里签字服务能展示的图片类型
IMAGE_MIMES: dict[str, ImageMime] = {
    "image/jpeg": "image/jpeg",
    "image/png": "image/png",
    "image/webp": "image/webp",
}

# 「我发起的签字」列表按这个名称标明是哪个业务发起的
signature.register_signature_business(BUSINESS_TYPE, "劳动合同签收")


# ─── 签署页内容与卡片（纯函数）───


def _period(contract: LaborContract) -> str:
    """这份合同的一句话说法：有到期日写起止，无固定期限只写从哪天起。"""
    start = contract.start_date.isoformat()
    if contract.end_date is None:
        return f"{contract.seq_label}，{start} 起（无固定期限）"
    return f"{contract.seq_label}，{start} 至 {contract.end_date.isoformat()}"


def signature_title(contract: LaborContract) -> str:
    """签字服务上的标题：在「我发起的签字」等列表里能认出是谁的哪份合同。"""
    return f"{TITLE} - {contract.name}（{contract.employee_number}）{_period(contract)}"


def statement(contract: LaborContract) -> str:
    """签署页上请员工确认的话。"""
    return (
        f"**{contract.name}**（{contract.department}，工号 {contract.employee_number}）：\n\n"
        f"本人已收到与公司签订的劳动合同文本一份（{_period(contract)}）。"
        "以下附件为该合同的扫描件。"
    )


def build_content(
    contract: LaborContract, scan: bytes, content_type: str, file_name: str,
) -> list[MarkdownContent | ImageContent | PdfContent]:
    """签署页内容：确认语 + 当前归档的扫描件（PDF 或 JPG / PNG / WebP）。"""
    data = base64.b64encode(scan).decode("ascii")
    attachment: ImageContent | PdfContent
    if content_type == _PDF:
        attachment = PdfContent(type="pdf", data=data, filename=file_name)
    elif content_type in IMAGE_MIMES:
        attachment = ImageContent(type="image", mimeType=IMAGE_MIMES[content_type], data=data, filename=file_name)
    else:
        raise AppException(message=(
            f"合同扫描件是 {content_type.rsplit('/', 1)[-1].upper()} 格式，签字服务无法展示，"
            "请换成 PDF 或 JPG / PNG / WebP 后再发送"
        ))
    return [MarkdownContent(type="markdown", markdown=statement(contract)), attachment]


def employee_card(contract: LaborContract, *, sign_url: str, expires_at: datetime) -> dict[str, Any]:
    """给员工本人的卡片：纯文字 + 签署链接（发给员工的卡片一律不带按钮）。"""
    expires = expires_at.astimezone(APP_TZ)
    return {
        "schema": "2.0",
        "header": {
            "title": {"tag": "plain_text", "content": TITLE},
            "template": "blue",
        },
        "body": {"elements": [{"tag": "markdown", "content": (
            f"**{contract.name}**，您好：\n\n"
            f"您与公司签订的劳动合同（{_period(contract)}）已登记。"
            "请点开下面的链接，查看合同扫描件并手写签名，确认您已收到合同文本一份。\n"
            f"[打开签署页]({sign_url})\n\n"
            f"链接 {expires:%m} 月 {expires:%d} 日 {expires:%H:%M} 前有效，请尽快处理。"
        )}]},
    }


# ─── 签收情况 ───


def _record_dict(record: BusinessSignature) -> dict[str, Any]:
    return {
        "token": record.token,
        "status": record.status,
        "status_label": STATUS_LABELS.get(record.status, record.status),
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "expires_at": record.expires_at.isoformat(),
        "signed_at": record.signed_at.isoformat() if record.signed_at else None,
        "opened_count": record.opened_count,
        "last_opened_at": record.last_opened_at.isoformat() if record.last_opened_at else None,
        "device_check": record.device_check,
        "has_signature": record.has_signature,
    }


def _derive(records: list[BusinessSignature]) -> tuple[str, BusinessSignature | None]:
    """签收状态取自这份合同的签字记录：签过就是已签收；否则有还在等签的就是待签署；
    再否则是最近一条的结局（已过期 / 已撤销）。返回 (状态, 当前要看的那条)。"""
    for record in records:
        if record.status == STATUS_SIGNED:
            return STATUS_SIGNED, record
    for record in records:
        if record.status == STATUS_PENDING:
            return STATUS_PENDING, record
    return (records[0].status, records[0]) if records else (STATUS_NONE, None)


async def _check_sendable(
    db: AsyncSession, contract: LaborContract, *, status: str, current: BusinessSignature | None,
) -> tuple[str | None, str | None]:
    """(现在不能发的原因, 员工的飞书账号)；原因非空时不再解析账号。

    发送条件只有这一份，state 与 send 共用。按「最该先知道的」排。
    """
    if status == STATUS_SIGNED:
        return "这份合同已签收，不需要再发送", None
    if status == STATUS_PENDING and current is not None:
        expires = current.expires_at.astimezone(APP_TZ)
        return f"已发送，等员工签署（链接 {expires:%m} 月 {expires:%d} 日过期）", None
    if await repo.get_current_version(db, contract.id) is None:
        return "请先上传合同扫描件：签署页要把合同扫描件给员工看", None
    if await repo.is_departed(db, contract.employee_number):
        return "员工已离职，不能再发送", None
    open_id = await _resolve_open_id(db, contract)
    if not open_id:
        return "没找到员工的飞书账号，发不出签署链接", None
    return None, open_id


async def _resolve_open_id(db: AsyncSession, contract: LaborContract) -> str | None:
    """这份合同员工的飞书账号：发送条件与发送共用，只解析这一处。"""
    employee = await repo.get_employee(db, contract.employee_number)
    return await _employee_open_id(employee) if employee is not None else None


async def _snapshot(
    db: AsyncSession, contract: LaborContract,
) -> tuple[dict[str, Any], str | None]:
    """签收情况 + 本次可用的员工飞书账号；send 复用账号，不重复解析。"""
    records = await signature.list_business_signatures(
        db, business_type=BUSINESS_TYPE, business_id=str(contract.id),
    )
    status, current = _derive(records)
    blocked, open_id = await _check_sendable(
        db, contract, status=status, current=current,
    )
    return {
        "status": status,
        "status_label": STATUS_LABELS[status],
        "can_send": blocked is None,
        "blocked_reason": blocked,
        "current": _record_dict(current) if current else None,
        "history": [_record_dict(record) for record in records],
    }, open_id


async def state(db: AsyncSession, contract: LaborContract) -> dict[str, Any]:
    """这份合同的签收情况：状态、能不能发（发不出的原因）、历次发送记录。

    待签署的记录在这里顺手向签字服务刷新。发送前后共用，发送条件只有这一份。
    """
    data, _ = await _snapshot(db, contract)
    return data


# ─── 发送 ───


async def _employee_open_id(employee: Employee) -> str | None:
    from app.modules.hr.service.probation_notify import resolve_employee_open_id

    return await resolve_employee_open_id(employee)


async def _deliver(open_id: str, card: dict[str, Any]) -> None:
    """给员工发飞书卡片；发不出去转成业务错误，整次发送随之作废。"""
    from app.platform.integrations.feishu.notification import send_user_card

    try:
        sent = await send_user_card(open_id, card=card)
    except Exception as exc:  # noqa: BLE001 — 发卡失败要转成流程里的结果
        logger.exception("签收确认卡片发送失败 open_id=%s", open_id)
        raise AppException(message=SEND_FAILED_MESSAGE) from exc
    if not sent:
        raise AppException(message=SEND_FAILED_MESSAGE)


async def send(
    db: AsyncSession, *, contract: LaborContract, user_id: UUID | None,
) -> dict[str, Any]:
    """HR 发送签收确认：锁合同行 → 过发送条件 → 发起签署 → 给员工发卡片。返回发送后的签收情况。

    合同行锁让同一份合同的并发发送串行，后到的请求会看到先到的记录并被拦下；
    卡片发不出去就抛错，本次发起的签字记录随本次发送的保存点回滚。
    """
    locked = await repo.get(db, contract.id, for_update=True)
    if locked is None:
        raise NotFoundException("劳动合同", str(contract.id))
    contract = locked
    before, open_id = await _snapshot(db, contract)
    if not before["can_send"] or not open_id:
        raise AppException(message=str(before["blocked_reason"]))
    version = await repo.get_current_version(db, contract.id)
    stored = read_object(archive_service.MODULE, version.storage_key) if version else None
    if version is None or stored is None:
        raise AppException(message="合同扫描件文件缺失，请联系管理员", status_code=404)

    async with db.begin_nested():
        initiated = await signature.initiate_signature(
            db,
            business_type=BUSINESS_TYPE,
            business_id=str(contract.id),
            title=signature_title(contract),
            signer_name=contract.name,
            signer_id=contract.employee_number,
            content=build_content(contract, stored[0], version.content_type, version.file_name),
            initiated_by=user_id,
        )
        await _deliver(
            open_id, employee_card(contract, sign_url=initiated.sign_url, expires_at=initiated.expires_at),
        )
    logger.info(
        "发送劳动合同签收确认: %s(%s) 合同 %s 链接 %s 过期",
        contract.name, contract.employee_number, contract.id, initiated.expires_at,
    )
    return await state(db, contract)
