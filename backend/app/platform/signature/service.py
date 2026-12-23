"""在线签字平台域编排：发起、按业务查询（拉取式刷新）、撤销、签名图读取。

外部服务无回调、无业务归属，状态只能拉取：列表查询时对 pending 记录内联
拉一次远端，见到已签署就把签名图/设备结论一次性落本库（服务不保证留存，
证据必须自持）。没人打开列表时由定时任务 refresh_open_records 每小时兜一轮。
signed/expired/revoked 是终态，不再刷新。
"""

from __future__ import annotations

import asyncio
import base64
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.platform.integrations.signature import client
from app.platform.signature import repository
from app.platform.signature.models import SignatureRequest, SignatureStatus

logger = logging.getLogger(__name__)

# 列表刷新单条远端查询最多等这么久；宁可返回本地快照，也不让列表被签字服务拖住
_REFRESH_TIMEOUT_SECONDS = 5.0

# 发起失败时给界面看的话。未配置、鉴权失败、连接失败这些技术原因只进日志（排查的人看），
# 不出现在业务系统的提示里
SERVICE_UNAVAILABLE_MESSAGE = "签字服务暂时不可用，请稍后重试或联系管理员"

# 业务模块登记的签字业务名称（register_business）：「我发起的签字」列表按它标明是哪个业务发起的
_BUSINESS_LABELS: dict[str, str] = {}

# 撤不了时给界面看的话：本地状态与签字服务的拒绝是同一份口径
_REVOKE_BLOCKED = {
    SignatureStatus.SIGNED.value: "员工已签署，不能撤销",
    SignatureStatus.EXPIRED.value: "签署链接已过期，不能撤销",
    SignatureStatus.REVOKED.value: "这条签署已经撤销过了",
}
_REVOKE_NOT_FOUND_MESSAGE = "签字服务上已找不到这条签署记录，不能撤销"


def register_business(business_type: str, label: str) -> None:
    """业务模块登记自己的签字业务名称；没登记过的业务类型原样显示类型键。"""
    _BUSINESS_LABELS[business_type] = label


def business_label(business_type: str) -> str:
    return _BUSINESS_LABELS.get(business_type, business_type)


async def initiate(
    db: AsyncSession,
    *,
    business_type: str,
    business_id: str,
    title: str,
    signer_name: str,
    signer_id: str | None,
    content: Sequence[client.SignatureContent],
    initiated_by: uuid.UUID | None = None,
) -> SignatureRequest:
    """发起签署并落库。先调外部服务拿 token/链接再落库，本地写失败会在外部
    留下一条无人引用的记录（无业务归属，无从清理，可接受）。
    非幂等：重复调用产生多条签署，防重由调用方负责。
    INSERT 走 RETURNING，flush 后即可返回。
    """
    try:
        created = await client.create_signature_request(
            title=title,
            signer_name=signer_name,
            signer_id=signer_id,
            content=content,
        )
    except client.SignatureServiceError as e:
        logger.error("发起签署失败（业务 %s/%s）：%s", business_type, business_id, e)
        raise AppException(status_code=502, message=SERVICE_UNAVAILABLE_MESSAGE) from e

    record = SignatureRequest(
        business_type=business_type,
        business_id=business_id,
        title=title,
        signer_name=signer_name,
        signer_id=signer_id,
        token=created.token,
        sign_url=created.url,
        status=created.status,
        expires_at=created.expires_at,
        created_by=initiated_by,
    )
    return await repository.create(db, record)


async def _fetch_remote(record: SignatureRequest) -> client.SignatureStatus | None:
    """拉一条 pending 的远端状态；已知失败与超时降级为 None。"""
    try:
        return await asyncio.wait_for(
            client.get_signature_request(record.token),
            timeout=_REFRESH_TIMEOUT_SECONDS,
        )
    except client.SignatureRequestNotFoundError as e:
        logger.warning("签署状态刷新降级（服务端无此记录）：%s", e)
        # 服务端已清理且本地已过期：落 expired，之后列表不再重复请求
        if record.expires_at <= datetime.now(UTC):
            record.status = SignatureStatus.EXPIRED.value
    except client.SignatureServiceError as e:
        logger.warning("签署状态刷新降级（服务不可用）：%s", e)
    except TimeoutError:
        logger.warning("签署状态刷新降级（超时）")
    return None


async def _refresh_pending(
    db: AsyncSession, records: Sequence[SignatureRequest]
) -> None:
    """并发对 pending 记录拉一次远端状态；已签署则把证据一次性写入内存对象。

    单条最多等 _REFRESH_TIMEOUT_SECONDS，失败只降级为本地快照并打 warning，
    不拖垮整个列表；写库由调用方统一 flush。
    """
    remotes = await asyncio.gather(*(_fetch_remote(record) for record in records))
    for record, remote in zip(records, remotes, strict=True):
        if remote is None:
            continue
        record.status = remote.status
        record.opened_count = remote.opened_count
        record.last_opened_at = remote.last_opened_at
        if remote.status == SignatureStatus.SIGNED.value:
            record.signed_at = remote.signed_at
            record.device_check = remote.device_check
            record.device_info = remote.device
            if remote.signature is not None:
                record.signature_png = remote.signature.png
                record.signature_width = remote.signature.width
                record.signature_height = remote.signature.height
    await db.flush()


async def _refreshed(
    db: AsyncSession, load: Callable[[], Awaitable[list[SignatureRequest]]],
) -> list[SignatureRequest]:
    """取一批记录，其中 pending 的向远端刷新一次（见到已签署即落证据）。
    UPDATE 后必须 re-select，避免 onupdate 的 updated_at 触发懒加载（async 铁律）。"""
    records = await load()
    pending = [r for r in records if r.status == SignatureStatus.PENDING.value]
    if not pending:
        return records
    await _refresh_pending(db, pending)
    return await load()


async def list_for_business(
    db: AsyncSession, *, business_type: str, business_id: str
) -> list[SignatureRequest]:
    """业务下全部签字记录（含 pending 内联刷新）。"""

    async def load() -> list[SignatureRequest]:
        return await repository.list_for_business(
            db, business_type=business_type, business_id=business_id
        )

    return await _refreshed(db, load)


async def list_initiated_by(
    db: AsyncSession, *, user_id: uuid.UUID, offset: int = 0, limit: int = 20,
) -> tuple[list[SignatureRequest], int]:
    """某位用户发起的全部签字（跨业务，最新在前）与总数；pending 同样内联刷新。"""

    async def load() -> list[SignatureRequest]:
        return await repository.list_initiated_by(
            db, user_id=user_id, offset=offset, limit=limit
        )

    records = await _refreshed(db, load)
    return records, await repository.count_initiated_by(db, user_id=user_id)


async def refresh_open_records(db: AsyncSession) -> int:
    """把库里全部待签署的记录（跨业务）向签字服务刷新一轮，返回状态变了的条数。

    每小时定时任务用：没人打开列表时，员工签了也要在一小时内把签名证据落库
    （签字服务不保证留存）。已过有效期但还没确认到终态的行也在内——过期前
    签了的签名图只能靠这一拉取回。
    shortcut: 全部并发拉取，待签署的记录同时不过几十条；上百条时改分批。
    """
    records = await repository.list_pending(db)
    before = [record.status for record in records]
    await _refresh_pending(db, records)
    return sum(record.status != old for record, old in zip(records, before, strict=True))


def effective_status(record: SignatureRequest, *, now: datetime | None = None) -> str:
    """对外口径的签署状态：pending 且已过有效期按 expired 呈现（远端不可达
    时的本地兜底；不写库，服务端状态仍是权威）。"""
    if record.status == SignatureStatus.PENDING.value and record.expires_at <= (
        now or datetime.now(UTC)
    ):
        return SignatureStatus.EXPIRED.value
    return record.status


async def get_signature_png(
    db: AsyncSession, *, business_type: str, business_id: str, token: str
) -> bytes:
    """读取签名图证据（仅本业务范围；signed 的证据在刷新时已落库）。"""
    record = await repository.get_by_token(
        db,
        business_type=business_type,
        business_id=business_id,
        token=token,
    )
    if record is None:
        raise NotFoundException("签署记录", token)
    if record.signature_png is None:
        raise NotFoundException("签名图", token)
    return base64.b64decode(record.signature_png)


async def get_initiated_signature_png(
    db: AsyncSession, *, user_id: uuid.UUID, token: str,
) -> bytes:
    """读取自己发起的某条签字的签名图；别人发起的按不存在处理。"""
    record = await repository.get_initiated_by_token(db, user_id=user_id, token=token)
    if record is None or record.signature_png is None:
        raise NotFoundException("签名图", token)
    return base64.b64decode(record.signature_png)


async def revoke_initiated(
    db: AsyncSession, *, user_id: uuid.UUID, token: str
) -> None:
    """撤销自己发起的一条待签署记录：签字服务上的链接立即失效，本地置 revoked。

    远端说这条已经不可撤销（员工刚签完 / 刚过期 / 记录已清理）时本地不动、
    抛业务提示，状态等下一次刷新跟上（已签署的话签名图一并落库）。
    """
    record = await repository.get_initiated_by_token(db, user_id=user_id, token=token)
    if record is None:
        raise NotFoundException("签署记录", token)
    status = effective_status(record)
    if status != SignatureStatus.PENDING.value:
        raise AppException(message=_REVOKE_BLOCKED[status])
    try:
        await client.revoke_signature_request(record.token)
    except client.SignatureRequestClosedError as e:
        logger.warning("撤销签署未生效（token=%s）：%s", token, e)
        raise AppException(
            message=_REVOKE_BLOCKED[e.status] if e.status else _REVOKE_NOT_FOUND_MESSAGE
        ) from e
    except client.SignatureServiceError as e:
        logger.error("撤销签署失败（token=%s）：%s", token, e)
        raise AppException(status_code=502, message=SERVICE_UNAVAILABLE_MESSAGE) from e
    record.status = SignatureStatus.REVOKED.value
    await db.flush()
