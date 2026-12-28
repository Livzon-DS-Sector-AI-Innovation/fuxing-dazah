"""在线签字平台域编排：发起、按业务查询（拉取式刷新）、回调处理、撤销、签名图读取。

签字服务签完 / 撤销后向本系统回调（发起时留下的 callbackUrl）。回调不带凭证，请求体里
也没有 token 和签名图，所以只当「去查一次」的信号：收到后凭 token 查询接口，查到什么落
什么。用户打开列表 / 详情时同样向签字服务查询待签署的记录，和回调走同一个落库函数——
库里的状态永远是最近一次查询的结果，后到的查询覆盖先前的。signed / expired / revoked
是终态，不再刷新；过期没有回调，按 expires_at 读时派生。
"""

from __future__ import annotations

import asyncio
import base64
import logging
import secrets
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AppException, NotFoundException
from app.core.time import APP_TZ
from app.platform.integrations.signature import client
from app.platform.signature import repository
from app.platform.signature.models import SignatureRequest, SignatureStatus

logger = logging.getLogger(__name__)

# 回调路由（挂在 api.py 的 signature-requests 路由下）；发起时拼进 callbackUrl。
# 接口测试按这个路径请求，和路由漂移会直接失败
CALLBACK_PATH = "/api/v1/signature-requests/callback"

# 单次远端查询最多等这么久；宁可返回本地快照，也不让列表被签字服务拖住。
# 回调那边签字服务只等 10 秒，这里必须比它短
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

# 业务模块的回写钩子：平台处理完一条回调（状态已落本表）后调用，业务把变化抄到自己的表上。
# 平台不认识业务表；没登记钩子的业务靠读的时候现算
SignatureChangeHook = Callable[[AsyncSession, str], Awaitable[None]]
_BUSINESS_HOOKS: dict[str, SignatureChangeHook] = {}


class CallbackUnverifiedError(Exception):
    """回调带到了，但凭 token 的查询没成功（服务不可用、超时、服务端无此记录）。

    本地状态不动，路由回 503 让签字服务按它的间隔重试。
    """


@dataclass(frozen=True, slots=True)
class SignedNotice:
    """给发起人的一张「签字已签署」卡片。内容在提交前取好，提交后再发。"""

    open_id: str
    content: str


@dataclass(frozen=True, slots=True)
class CallbackResult:
    """一次回调处理到「签字行已落定」为止的结果；提交后交给 finish_callback 收尾。"""

    business_type: str
    business_id: str
    #: 这次认领到「待签署 → 已签署」时才有，否则为 None
    notice: SignedNotice | None


def register_business(
    business_type: str, label: str, *, on_changed: SignatureChangeHook | None = None,
) -> None:
    """业务模块登记自己的签字业务名称；没登记过的业务类型原样显示类型键。

    on_changed：签完 / 撤销的回调落库后调用，参数是 (db, business_id)。
    """
    _BUSINESS_LABELS[business_type] = label
    if on_changed is not None:
        _BUSINESS_HOOKS[business_type] = on_changed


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
    callback_base = get_settings().SIGNATURE_CALLBACK_BASE_URL.strip().rstrip("/")
    if not callback_base:
        # 没有回调地址的记录等不到状态变化，而定时的兜底查询已经没了：宁可发不出去
        logger.error("发起签署失败：未配置 SIGNATURE_CALLBACK_BASE_URL（签字服务回调地址）")
        raise AppException(status_code=502, message=SERVICE_UNAVAILABLE_MESSAGE)
    # 回调地址里不放 token：token 能打开签署页内容（合同扫描件、带身份证号的证明），会进访问日志
    callback_key = secrets.token_urlsafe(32)
    try:
        created = await client.create_signature_request(
            title=title,
            signer_name=signer_name,
            signer_id=signer_id,
            content=content,
            callback_url=f"{callback_base}{CALLBACK_PATH}/{callback_key}",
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
        callback_key=callback_key,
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


async def _signed_notice(db: AsyncSession, record: SignatureRequest) -> SignedNotice | None:
    """发起人的飞书账号和卡片内容；没有发起人或没有飞书账号时记日志返回 None。

    日志里用业务键认记录，不打 token：token 能打开签字服务上的签署页内容。
    """
    if record.created_by is None:
        logger.info("签署完成但没有发起人可通知（%s/%s）", record.business_type, record.business_id)
        return None
    open_id = await repository.get_initiator_open_id(db, record.created_by)
    if not open_id:
        logger.warning("签署完成但发起人没有飞书账号，通知不了（%s/%s）", record.business_type, record.business_id)
        return None
    signed_at = (record.signed_at or datetime.now(UTC)).astimezone(APP_TZ)
    return SignedNotice(
        open_id=open_id,
        content=(
            f"你发起的签字「{record.title}」已由 **{record.signer_name}** 签署。\n"
            f"签署时间：{signed_at:%Y-%m-%d %H:%M}"
        ),
    )


async def _send_notice(notice: SignedNotice) -> None:
    """发卡片。发不出去只记日志：状态照常落库，签字服务那边也不该因此重试。"""
    from app.platform.integrations.feishu.notification import send_user_card

    try:
        sent = await send_user_card(notice.open_id, "签字已签署", notice.content)
    except Exception:  # noqa: BLE001 — 通知是附带动作，任何异常都不能带倒主流程
        logger.exception("签署通知发送出错（open_id=%s）", notice.open_id)
        return
    if not sent:
        logger.warning("签署通知发送失败（open_id=%s）", notice.open_id)


async def apply_remote(
    db: AsyncSession, record: SignatureRequest, remote: client.SignatureStatus,
) -> bool:
    """把一次远端查询结果落到内存对象，返回这次是否认领到「待签署 → 已签署」；写库由调用方统一 flush。

    签名图 / 设备结论随已签署一次性落库（签字服务不保证留存，证据必须自持）。
    认领是一条带条件的 UPDATE：回调与手动查看同时看到已签署时只有一方认领到，通知只发一次。
    认领到的行锁持有到调用方的事务结束。回调那条路上通知在提交之后才发（见 finish_callback）；
    手动查看那条路上通知在提交之前发，飞书慢时同一行的并发请求要多等一会儿。
    """
    just_signed = False
    if (
        remote.status == SignatureStatus.SIGNED.value
        and record.status != SignatureStatus.SIGNED.value
    ):
        just_signed = await repository.claim_signed(db, record.id) == 1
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
    return just_signed


async def _refresh_pending(
    db: AsyncSession, records: Sequence[SignatureRequest]
) -> None:
    """并发对 pending 记录拉一次远端状态，结果经 apply_remote 落到内存对象，刚签署的通知发起人。

    单条最多等 _REFRESH_TIMEOUT_SECONDS，失败只降级为本地快照并打 warning，
    不拖垮整个列表。
    """
    remotes = await asyncio.gather(*(_fetch_remote(record) for record in records))
    notices: list[SignedNotice] = []
    for record, remote in zip(records, remotes, strict=True):
        if remote is not None and await apply_remote(db, record, remote):
            notice = await _signed_notice(db, record)
            if notice is not None:
                notices.append(notice)
    await db.flush()
    for notice in notices:
        await _send_notice(notice)


async def _refreshed(
    db: AsyncSession,
    load: Callable[[], Awaitable[list[SignatureRequest]]],
    *,
    refresh: bool = True,
) -> list[SignatureRequest]:
    """取一批记录，其中 pending 的向远端刷新一次（见到已签署即落证据）。
    refresh=False 只读本库。UPDATE 后必须 re-select，避免 onupdate 的 updated_at 触发懒加载（async 铁律）。"""
    records = await load()
    pending = [r for r in records if r.status == SignatureStatus.PENDING.value]
    if not refresh or not pending:
        return records
    await _refresh_pending(db, pending)
    return await load()


async def list_for_business(
    db: AsyncSession, *, business_type: str, business_id: str, refresh: bool = True,
) -> list[SignatureRequest]:
    """业务下全部签字记录（refresh=True 时含 pending 内联刷新）。"""

    async def load() -> list[SignatureRequest]:
        return await repository.list_for_business(
            db, business_type=business_type, business_id=business_id
        )

    return await _refreshed(db, load, refresh=refresh)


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


async def handle_callback(db: AsyncSession, *, key: str) -> CallbackResult:
    """处理签字服务一次回调的前半段：按 key 找到记录，凭 token 查询并落库。

    找不到 key 抛 NotFoundException（伪造的、或上线回调之前发起的记录）；凭 token 查询
    没成功抛 CallbackUnverifiedError。两种情况本地都不动。同一份回调重复送达就是再查
    一次、落同样的结果。通知发起人和业务回写不在这里：调用方先提交，再调 finish_callback。
    """
    record = await repository.get_by_callback_key(db, key=key)
    if record is None:
        raise NotFoundException("签署记录")
    try:
        remote = await asyncio.wait_for(
            client.get_signature_request(record.token), timeout=_REFRESH_TIMEOUT_SECONDS,
        )
    except client.SignatureServiceError as e:
        logger.warning("回调核实失败，等签字服务重试（%s/%s）：%s", record.business_type, record.business_id, e)
        raise CallbackUnverifiedError from e
    except TimeoutError as e:
        logger.warning("回调核实超时，等签字服务重试（%s/%s）", record.business_type, record.business_id)
        raise CallbackUnverifiedError from e
    before = record.status
    just_signed = await apply_remote(db, record, remote)
    notice = await _signed_notice(db, record) if just_signed else None
    await db.flush()
    logger.info(
        "签字服务回调已处理：%s/%s 状态 %s → %s",
        record.business_type, record.business_id, before, record.status,
    )
    return CallbackResult(
        business_type=record.business_type, business_id=record.business_id, notice=notice,
    )


async def finish_callback(db: AsyncSession, result: CallbackResult) -> None:
    """回调的后半段，签字行提交之后调用：通知发起人、让业务回写。

    放在提交之后：认领签字行时拿到的行锁已经放开，飞书再慢也不挡住同一行的别的请求；
    业务回写也不会和「先锁业务行、再刷新签字」的流程形成相反的加锁顺序。回写出错时异常
    抛出去（路由回 500，签字服务重试）：已落定的状态和已发出的通知不受影响，重试时认领
    不到、不会再发第二张。
    """
    if result.notice is not None:
        await _send_notice(result.notice)
    hook = _BUSINESS_HOOKS.get(result.business_type)
    if hook is not None:
        await hook(db, result.business_id)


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
    """读取签名图证据（仅本业务范围；signed 的证据在回调 / 刷新时已落库）。"""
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
    抛业务提示，状态由回调（或下次查看时的刷新）跟上，已签署的话签名图一并落库。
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
