"""离职证明的签署：发起、飞书发送、签署情况与签名图。

补开证明 = 按离职台账记录填模板生成 PDF → 用这份 PDF 在外部签字服务上发起签署 →
HR 把签署链接复制走，或经飞书卡片发给员工本人。员工离职后飞书账号可能已注销，
卡片发不出去不算失败：链接已经在了，HR 可以通过别的渠道发。

本模块只经平台封装发起 / 查询（app.platform.signature.public_api）。签没签由签字服务回调
落库，平台处理完回调后调 _write_back 把结果回写到离职台账行（DepartureRecord.cert_*）；
台账列表、筛选、导出都读这几列——不然列表要逐行去问签字服务。用户打开补开证明抽屉
（以及抽屉里点「刷新」、生成、发送）时还会向签字服务刷新这一条作为兜底。另外每天 16:00
随员工档案的飞书同步把本库签字记录的变化抄到台账列上（refresh_open_records_best_effort，
由 employee_sync 的定时任务和「立即同步」调用）：只读本库、不外呼，主要补上到期——过期
没有回调。
"""

import base64
import contextlib
import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.core.file_storage import object_exists, read_object, store_object
from app.core.time import APP_TZ
from app.modules.hr.models import DepartureRecord, Employee
from app.modules.hr.offboarding import certificate
from app.modules.hr.offboarding import repository as repo
from app.modules.hr.offboarding import settings as offboarding_settings
from app.platform.signature import public_api as signature
from app.platform.signature.public_api import (
    BusinessSignature,
    MarkdownContent,
    PdfContent,
)

logger = logging.getLogger(__name__)

BUSINESS_TYPE = "hr.departure_certificate"
#: 飞书卡片标题，也是「我发起的签字」列表里标明业务的名字
TITLE = "离职证明签收"

STORAGE_MODULE = "hr"

STATUS_NONE = "none"
STATUS_ISSUED = "issued"  # 存量：开过证明，但没走线上签署
STATUS_PENDING = "pending"
STATUS_SIGNED = "signed"
STATUS_EXPIRED = "expired"
STATUS_REVOKED = "revoked"
STATUS_LABELS = {
    STATUS_NONE: "未开具",
    STATUS_ISSUED: "已开具",
    STATUS_PENDING: "待签署",
    STATUS_SIGNED: "已签收",
    STATUS_EXPIRED: "已过期",
    STATUS_REVOKED: "已撤销",
}

# DepartureRecord.cert_sign_channel：这次签收是线上签的（存量是空：当面手写 / 纸质登记）
CHANNEL_ONLINE = "online"

SEND_FAILED_MESSAGE = (
    "飞书卡片发送失败：员工账号可能已注销，或机器人当前不可用。"
    "请复制签署链接，通过其他渠道发给员工"
)
NO_OPEN_ID_MESSAGE = "没找到员工的飞书账号（离职后可能已注销）。请复制签署链接，通过其他渠道发给员工"
LINK_INVALID_MESSAGE = "这条签署链接已失效（员工已签收、链接已过期或被撤销），不能再用它发送"


# ─── 证明字段与签署文案（纯函数）───


async def prefill(db: AsyncSession, record: DepartureRecord, *, include_id_number: bool = True) -> dict[str, Any]:
    """核对表单的预填值：都从台账行带出；入职日期台账没有时从员工档案的入职日期兜底。

    证明正文带完整身份证号：没有敏感信息权限的人这里不给（include_id_number=False）。
    """
    employee = await repo.find_employee_by_number(db, record.employee_number)
    entry_date = record.livo_entry_date or record.factory_entry_date
    if entry_date is None and employee is not None:
        entry_date = employee.hire_date
    return {
        "name": record.name or "",
        "id_number": (record.id_card or "") if include_id_number else None,
        "entry_date": entry_date.isoformat() if entry_date else None,
        "department": record.department or "",
        "position": record.position or "",
        "leave_date": record.offboarding_date.isoformat() if record.offboarding_date else None,
        # 飞书离职表的「离职原因」列同步进的就是这一列（个人原因 / 其他 / 实习结束…）
        "leave_reason": record.offboarding_type or "",
        "issued_date": date.today().isoformat(),
    }


def signature_title(record: DepartureRecord, name: str) -> str:
    """签字服务上的标题：在「我发起的签字」等列表里能认出是谁的证明。"""
    return f"{TITLE} - {name}（{record.employee_number or '无工号'}）"


def statement_text(template: str, record: DepartureRecord, *, name: str, leave_date: date) -> str:
    """签署页上请员工确认的话：系统配置里的文案，占位符换成这个人的信息。"""
    return offboarding_settings.statement_text(
        template, name=name, employee_number=record.employee_number,
        leave_date=certificate.fmt_date(leave_date),
    )


def pdf_name(name: str) -> str:
    return f"解除劳动关系证明_{name}.pdf"


def _pdf_key(record_id: UUID, token: str) -> str:
    return f"departure_certificate/{record_id}/{token}.pdf"


def employee_card(record: DepartureRecord, *, sign_url: str, expires_at: datetime) -> dict[str, Any]:
    """给员工本人的卡片：纯文字 + 签署链接（发给员工的卡片一律不带按钮）。"""
    expires = expires_at.astimezone(APP_TZ)
    return {
        "schema": "2.0",
        "header": {
            "title": {"tag": "plain_text", "content": TITLE},
            "template": "orange",
        },
        "body": {"elements": [{"tag": "markdown", "content": (
            f"**{record.name}**，您好：\n\n"
            "您的《解除劳动关系证明》已开具。请点开下面的链接，查看证明并手写签名，"
            "确认您已收到。\n"
            f"[打开签署页]({sign_url})\n\n"
            f"链接 {expires:%m} 月 {expires:%d} 日 {expires:%H:%M} 前有效，请尽快处理。"
        )}]},
    }


# ─── 签署情况 ───


def record_status(record: DepartureRecord) -> str:
    """台账行上的证明状态：只看回写的几列（列表、筛选、导出共用这一份口径）。"""
    if record.cert_sign_status in (STATUS_SIGNED, STATUS_PENDING, STATUS_EXPIRED, STATUS_REVOKED):
        return record.cert_sign_status
    return STATUS_ISSUED if record.cert_issued_at else STATUS_NONE


def apply_results(record: DepartureRecord, records: Sequence[BusinessSignature]) -> str:
    """把签字记录反映的情况回写到台账行，返回状态。

    签过就是已签收；否则有还在等签的是待签署；再否则看最近一条的结局（已过期 / 已撤销）。
    签字服务这边一条记录都没有时，台账上的「待签署 / 已过期 / 已撤销」是没有链接可用的
    陈旧状态（早期线上签字留下的），改回只看开没开过。没有记录、也没等签的行（存量已签收）原样不动。
    """
    signed = next((item for item in records if item.status == STATUS_SIGNED), None)
    if signed is not None:
        record.cert_sign_status = STATUS_SIGNED
        record.cert_signed_at = signed.signed_at
        record.cert_sign_name = signed.signer_name
        return STATUS_SIGNED
    if any(item.status == STATUS_PENDING for item in records):
        record.cert_sign_status = STATUS_PENDING
        return STATUS_PENDING
    if records:
        latest_status = records[0].status
        if latest_status not in (STATUS_EXPIRED, STATUS_REVOKED):
            latest_status = STATUS_EXPIRED
        record.cert_sign_status = latest_status
        return latest_status
    if record.cert_sign_status in (STATUS_PENDING, STATUS_EXPIRED, STATUS_REVOKED):
        record.cert_sign_status = None
    return record_status(record)


def _current(records: Sequence[BusinessSignature]) -> BusinessSignature | None:
    """现在要看的那一条：签过的优先，其次还在等签的，再否则是最近一次（已过期 / 已撤销）。"""
    for status in (STATUS_SIGNED, STATUS_PENDING):
        for item in records:
            if item.status == status:
                return item
    return records[0] if records else None


def _blocked(status: str, current: BusinessSignature | None) -> str | None:
    """现在不能再发起签署的原因；None = 可以发起。"""
    if status == STATUS_SIGNED:
        return "员工已签收，不需要再发起"
    if status == STATUS_PENDING and current is not None:
        expires = current.expires_at.astimezone(APP_TZ)
        return f"已创建签署链接，等员工签署（链接 {expires:%m} 月 {expires:%d} 日过期）"
    return None


def _has_pdf(record_id: UUID, token: str) -> bool:
    return object_exists(STORAGE_MODULE, _pdf_key(record_id, token))


def _record_dict(
    record_id: UUID, item: BusinessSignature, *, include_link: bool = True,
) -> dict[str, Any]:
    return {
        "token": item.token,
        "status": item.status,
        "status_label": STATUS_LABELS.get(item.status, item.status),
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "expires_at": item.expires_at.isoformat(),
        "signed_at": item.signed_at.isoformat() if item.signed_at else None,
        "opened_count": item.opened_count,
        "last_opened_at": item.last_opened_at.isoformat() if item.last_opened_at else None,
        "device_check": item.device_check,
        "has_signature": item.has_signature,
        "has_pdf": _has_pdf(record_id, item.token),
        # 链接只在还能签的时候给（签完、过期了的链接没有用处）；链接打开就是带完整
        # 身份证号的证明，所以和证明本身同一道门：没有敏感信息权限的人拿不到链接
        "sign_url": item.sign_url if item.status == STATUS_PENDING and include_link else "",
    }


def _state(
    status: str, record_id: UUID, records: Sequence[BusinessSignature], *,
    include_link: bool = True,
) -> dict[str, Any]:
    """签署情况；status 是回写后的台账状态（apply_results 的返回值）。"""
    current = _current(records)
    blocked = _blocked(status, current)
    return {
        "status": status,
        "status_label": STATUS_LABELS[status],
        "can_initiate": blocked is None,
        "blocked_reason": blocked,
        "current": _record_dict(record_id, current, include_link=include_link) if current else None,
        "history": [_record_dict(record_id, item, include_link=include_link) for item in records],
    }


async def _refreshed(db: AsyncSession, record: DepartureRecord) -> tuple[list[BusinessSignature], str]:
    """拉这个人的全部签字发起并把情况回写到台账行；返回 (签字记录, 回写后的状态)。

    签字记录里的情况先落到台账行再判定：不然员工已经签了，状态还按行上的旧值算。
    """
    records = await signature.list_business_signatures(
        db, business_type=BUSINESS_TYPE, business_id=str(record.id),
    )
    return records, apply_results(record, records)


async def sign_state(
    db: AsyncSession, record: DepartureRecord, *, include_link: bool = True,
) -> dict[str, Any]:
    """这条台账行的签署情况：状态、能不能再发起、当前那条与历次记录。

    include_link=False（没有敏感信息权限）时签署链接留空，其余照给。
    """
    records, status = await _refreshed(db, record)
    state = _state(status, record.id, records, include_link=include_link)
    await db.flush()
    return state


async def _write_back(db: AsyncSession, business_id: str) -> None:
    """平台处理完这条台账行的签字回调后调用：把签字记录反映的情况回写到台账行。

    回调在平台层处理，平台不认识离职台账；台账行已经不在就什么都不做。
    """
    record = await repo.get_departure_record(db, UUID(business_id))
    if record is None:
        return
    await _refreshed(db, record)


# 「我发起的签字」列表按这个名称标明是哪个业务发起的
signature.register_signature_business(BUSINESS_TYPE, TITLE, on_changed=_write_back)


async def refresh_open_records(db: AsyncSession) -> int:
    """把全部「待签署」的行按本库的签字记录回写一遍，返回状态变了的行数，最后提交。

    随员工档案飞书同步（每天 16:00 的任务、手动「立即同步」）跑。签没签平时由签字服务
    回调落库（_write_back），这里不向签字服务查询，只把本库的变化抄到台账列上——主要是
    到期：过期没有回调，不抄的话台账一直显示待签署。提交会把同一会话里还没提交的东西
    一并提交，所以调用方要排在自己的提交之后。
    """
    records = (await db.execute(
        select(DepartureRecord).where(
            DepartureRecord.cert_sign_status == STATUS_PENDING,
            DepartureRecord.is_deleted.is_(False),
        ).order_by(DepartureRecord.created_at)
    )).scalars().all()
    changed = 0
    for record in records:
        before = record_status(record)
        items = await signature.list_business_signatures(
            db, business_type=BUSINESS_TYPE, business_id=str(record.id), refresh=False,
        )
        changed += apply_results(record, items) != before
    await db.commit()
    return changed


async def refresh_open_records_best_effort(db: AsyncSession) -> int:
    """随员工档案飞书同步（每天 16:00 的任务、手动「立即同步」）跑的一轮回写。

    出错不该拖累飞书同步：只回滚、记日志，返回 0。
    """
    try:
        return await refresh_open_records(db)
    except Exception:  # noqa: BLE001 — 这是兜底：任何错误都不能冒泡到飞书同步
        logger.exception("离职证明签署状态刷新失败（不影响员工档案同步）")
        with contextlib.suppress(Exception):
            await db.rollback()
        return 0


# ─── 发起 ───


async def initiate(
    db: AsyncSession, *, record_id: UUID, fields: certificate.CertificateFields,
    user_id: UUID | None,
) -> dict[str, Any]:
    """HR 发起签署：锁台账行 → 过发起条件 → 转 PDF → 发起签署、存档、回写台账。

    PDF 先转：转不出来时什么都没发生。签字服务不可用会抛错，本次什么也不留。
    """
    record = await repo.lock_departure_record(db, record_id)
    if record is None:
        raise NotFoundException("离职记录", str(record_id))
    records, status = await _refreshed(db, record)
    if not _state(status, record.id, records)["can_initiate"]:
        raise AppException(message=str(_blocked(status, _current(records))))

    pdf = await certificate.render_pdf(fields)
    statement = statement_text(
        await offboarding_settings.load_sign_statement(db), record,
        name=fields.name, leave_date=fields.leave_date,
    )
    async with db.begin_nested():
        initiated = await signature.initiate_signature(
            db,
            business_type=BUSINESS_TYPE,
            business_id=str(record.id),
            title=signature_title(record, fields.name),
            signer_name=fields.name,
            signer_id=record.employee_number,
            content=[
                MarkdownContent(type="markdown", markdown=statement),
                PdfContent(
                    type="pdf", data=base64.b64encode(pdf).decode("ascii"),
                    filename=pdf_name(fields.name),
                ),
            ],
            initiated_by=user_id,
        )
        store_object(STORAGE_MODULE, _pdf_key(record.id, initiated.token), pdf, "application/pdf")
        record.cert_issued_at = datetime.now(UTC)
        record.cert_sign_status = STATUS_PENDING
        record.cert_signed_at = None
        record.cert_sign_name = None
        record.cert_sign_channel = CHANNEL_ONLINE
        await db.flush()
    logger.info(
        "发起离职证明签署: %s(%s) 台账行 %s 链接 %s 过期",
        fields.name, record.employee_number, record.id, initiated.expires_at,
    )
    return await sign_state(db, record)


async def _resolve_open_id(db: AsyncSession, record: DepartureRecord) -> str | None:
    """员工的飞书账号：档案被同步软删的也找（人离职后档案还在，账号可能已注销）。"""
    employee: Employee | None = await repo.find_employee_by_number(db, record.employee_number)
    if employee is None:
        return None
    from app.modules.hr.service.probation_notify import resolve_employee_open_id

    return await resolve_employee_open_id(employee)


async def send(
    db: AsyncSession, *, record: DepartureRecord, token: str, user_id: UUID | None,
    include_link: bool = True,
) -> dict[str, Any]:
    """把某一次发起的签署链接经飞书卡片发给员工本人。返回发送后的签署情况。

    卡片发不出去只报错、不改任何状态：链接还在，HR 可以复制走用别的渠道发。
    """
    records, _status = await _refreshed(db, record)
    target = next((item for item in records if item.token == token), None)
    if target is None:
        raise NotFoundException("签署记录", token)
    if target.status != STATUS_PENDING:
        raise AppException(message=LINK_INVALID_MESSAGE)
    open_id = await _resolve_open_id(db, record)
    if not open_id:
        raise AppException(message=NO_OPEN_ID_MESSAGE)

    from app.platform.integrations.feishu.notification import send_user_card

    try:
        sent = await send_user_card(
            open_id, card=employee_card(
                record, sign_url=target.sign_url, expires_at=target.expires_at,
            ),
        )
    except Exception as exc:  # noqa: BLE001 — 发卡失败要转成流程里的结果
        logger.exception("离职证明签署卡片发送失败 open_id=%s", open_id)
        raise AppException(message=SEND_FAILED_MESSAGE) from exc
    if not sent:
        raise AppException(message=SEND_FAILED_MESSAGE)
    logger.info("离职证明签署卡片已发送: %s(%s)", record.name, record.employee_number)
    return await sign_state(db, record, include_link=include_link)


# ─── 证明文件与签名图 ───


def read_pdf(record: DepartureRecord, token: str) -> bytes | None:
    """这次发起时给员工看的那份证明 PDF；文件丢了返回 None。"""
    stored = read_object(STORAGE_MODULE, _pdf_key(record.id, token))
    return stored[0] if stored else None


async def signature_png(db: AsyncSession, record: DepartureRecord, token: str) -> bytes:
    """签名图（透明背景 PNG）；没签或不是这条台账行的签署记录抛 404。"""
    return await signature.get_signature_png(
        db, business_type=BUSINESS_TYPE, business_id=str(record.id), token=token,
    )


async def ensure_signature(
    db: AsyncSession, record: DepartureRecord, token: str,
) -> BusinessSignature:
    """取这个人的某一条签署记录；不是的按不存在处理（签名图、证明文件下载前校验归属）。"""
    records, _status = await _refreshed(db, record)
    target = next((item for item in records if item.token == token), None)
    if target is None:
        raise NotFoundException("签署记录", token)
    return target
