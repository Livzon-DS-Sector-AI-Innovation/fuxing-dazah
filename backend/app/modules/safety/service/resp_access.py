"""责任书 Base 的「工人只签得到自己那一行」：权限初始化与逐条授权。

- 权限初始化由安环科显式调用，幂等：开启高级权限 → 把默认角色「普通用户」收成
  所有数据表无权限（不收的话，没角色的协作者按它访问、能看到全部数据）→ 没有名为
  「责任书签字人」的角色就建（v2 接口：记录规则＝「应签人」人员字段包含访问者本人，
  字段级只有「签字」可编辑、「责任书文件」等其余字段可阅读，关闭增删记录）→
  自检应用自己还写得了记录 → 角色 id 写回设置并留痕。
- 逐条授权按签署记录做：把应签人加成协作者（可阅读）、加进「责任书签字人」角色。
  已在角色里的不再重复授权（角色重建后名单清空，下一轮自然重授）；失败重试，
  记账在签署记录上（attempts/error），用尽不再打飞书、等人工处理。

与三级档案的「员工／签字人」角色互不干扰：这里是独立 Base、独立角色。请求形状
照 M2／M4 在在用 Base 上真机验证过的口径（v2 field_perm／增删开关／other_perm）。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.safety.constants import (
    ACCESS_MAX_ATTEMPTS,
    RESP_FIELD_ATTACHMENT,
    RESP_FIELD_DEPARTMENT,
    RESP_FIELD_MODIFIED_BY,
    RESP_FIELD_NAME,
    RESP_FIELD_RESP_NO,
    RESP_FIELD_SIGNATURE,
    RESP_FIELD_SIGNED_PDF,
    RESP_FIELD_SIGNER,
    RESP_FIELD_TEMPLATE_VERSION,
    RESP_FIELD_UPDATED_AT,
    RESP_FIELD_YEAR,
    RESP_SIGNER_ROLE_NAME,
    RESP_STATUS_PENDING_SIGN,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import RespSignature
from app.modules.safety.service import settings_admin
from app.modules.safety.service.change_log import Operator
from app.modules.safety.service.config import (
    KEY_RESP_SIGNER_ROLE_ID,
    SafetySettings,
    load_settings,
)
from app.modules.safety.service.transit_sync import SessionFactory

logger = logging.getLogger(__name__)

#: 没做责任书 bootstrap 时权限初始化的提示
RESP_NOT_READY_MESSAGE = "责任书 Base 未初始化：请先执行责任书 bootstrap 建好签字表"

#: 开启高级权限时飞书自动建的默认角色：对所有数据表可编辑，没角色的协作者按它访问
DEFAULT_ROLE_NAME = "普通用户"

#: 数据表权限：0 无权限、1 可阅读、2 可编辑（v2 取值，M2 实测）
TABLE_NO_ACCESS = 0
TABLE_EDITABLE = 2

#: 字段级权限（v2 field_perm）：1 可阅读、3 可编辑
FIELD_READABLE = 1
FIELD_EDITABLE = 3

#: 「责任书签字人」角色里显式可阅读的字段（除「签字」外的全部列；v2 下未列出的
#: 字段默认无权限，附件字段漏列工人就看不到责任书正文——全部显式列出）
RESP_SIGNER_READ_FIELDS: tuple[str, ...] = (
    RESP_FIELD_RESP_NO,
    RESP_FIELD_SIGNER,
    RESP_FIELD_NAME,
    RESP_FIELD_DEPARTMENT,
    RESP_FIELD_YEAR,
    RESP_FIELD_TEMPLATE_VERSION,
    RESP_FIELD_ATTACHMENT,
    RESP_FIELD_SIGNED_PDF,
    RESP_FIELD_UPDATED_AT,
    RESP_FIELD_MODIFIED_BY,
)

#: 自检用的探测记录：写进去再删掉
PROBE_RECORD_NO = "权限自检记录（可删除）"

SETUP_REASON = "责任书权限初始化"

#: 开了高级权限之后，调用身份对多维表格没有可管理权限
APP_PERMISSION_LOST_CODE = 1254302
APP_PERMISSION_HINT = (
    "开启高级权限后应用可能失去对责任书签字表的写权限：请在多维表格的「...」→「更多」→"
    "「添加文档应用」里把应用加为可管理，然后重新初始化"
)

# 一条签署记录的授权结果（口径同 base_access.ensure_signer_grant）
GRANTED = "granted"
SKIPPED = "skipped"
FAILED = "failed"
EXHAUSTED = "exhausted"  # 这一条用尽了重试次数
BREAKER = "breaker"  # 传输类失败：本轮不再授权


@dataclass(slots=True)
class RespAccessSetupResult:
    """一次责任书权限初始化的结果；几个「是否」只在这次真的做了那一步时为 True（重跑都是 False）。"""

    app_token: str
    role_id: str
    advanced_permissions_enabled: bool = False
    default_role_locked: bool = False
    role_created: bool = False
    role_updated: bool = False

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


# ── 权限初始化 ──


def signer_role_rules(resp_table: str) -> list[dict[str, Any]]:
    """角色「责任书签字人」对责任书签字表的权限（v2 权限点位）：

    只读「应签人」字段包含访问者本人的记录（未命中的行不可见）；表级可编辑、
    字段级收紧——只有「签字」可编辑（3），其余列显式可阅读（1）；关闭新增与
    删除记录；other_perm=0。形状照 M2／M4 真机验证过的 v2 口径。
    """
    field_perm: dict[str, int] = {name: FIELD_READABLE for name in RESP_SIGNER_READ_FIELDS}
    field_perm[RESP_FIELD_SIGNATURE] = FIELD_EDITABLE
    return [
        {
            "table_id": resp_table,
            "table_perm": TABLE_EDITABLE,
            "rec_rule": {
                "conditions": [
                    {
                        "field_name": RESP_FIELD_SIGNER,
                        "operator": "contains",
                        "value": None,
                    }
                ],
                "conjunction": "and",
            },
            "field_perm": field_perm,
            "allow_add_record": False,
            "allow_delete_record": False,
            "other_perm": 0,
        }
    ]


def _rules_ok(role: dict[str, Any], resp_table: str) -> bool:
    """飞书存的角色规则与责任书口径一致吗（不一致就重写）。"""
    table_role = next(
        (
            item
            for item in role.get("table_roles") or []
            if isinstance(item, dict) and item.get("table_id") == resp_table
        ),
        None,
    )
    if not isinstance(table_role, dict) or table_role.get("table_perm") != TABLE_EDITABLE:
        return False
    field_perm = table_role.get("field_perm") or {}
    if any(field_perm.get(name) != FIELD_READABLE for name in RESP_SIGNER_READ_FIELDS):
        return False
    if field_perm.get(RESP_FIELD_SIGNATURE) != FIELD_EDITABLE:
        return False
    rule = table_role.get("rec_rule") or {}
    conditions = rule.get("conditions") or []
    if rule.get("conjunction") != "and" or len(conditions) != 1:
        return False
    condition = conditions[0]
    if (
        not isinstance(condition, dict)
        or condition.get("field_name") != RESP_FIELD_SIGNER
        or condition.get("operator") != "contains"
        or condition.get("value") is not None
    ):
        return False
    return (
        table_role.get("allow_add_record") is False
        and table_role.get("allow_delete_record") is False
        and table_role.get("other_perm") == 0
    )


def _fully_locked(role: dict[str, Any], table_ids: list[str]) -> bool:
    """「普通用户」是不是已经对所有数据表都无权限（之后新加的表不在其中，要再收一次）。"""
    perms = {
        str(item.get("table_id")): item.get("table_perm")
        for item in role.get("table_roles") or []
        if isinstance(item, dict)
    }
    return all(perms.get(table_id) == TABLE_NO_ACCESS for table_id in table_ids)


async def _self_check(client: BitableClient, app_token: str, resp_table: str) -> None:
    """自检：应用自己往签字表写一条探测记录、再删掉。

    开启高级权限后应用可能失去写权限（飞书 1254302）；那样建行、取证全都写不进去。
    """
    created = await client.batch_create_records(
        app_token, resp_table, [{RESP_FIELD_RESP_NO: PROBE_RECORD_NO}]
    )
    record_id = str(created[0].get("record_id") or "") if created else ""
    if not record_id:
        raise AppException(
            status.HTTP_502_BAD_GATEWAY,
            "权限自检失败：写入探测记录后飞书没有返回 record_id",
        )
    try:
        await client.delete_record(app_token, resp_table, record_id)
    except FeishuError as exc:
        raise FeishuError(
            "权限自检",
            exc.code,
            f"探测记录删不掉，请到责任书签字表手工删除「{PROBE_RECORD_NO}」（{exc.msg}）",
        ) from exc


async def _setup(
    db: AsyncSession,
    client: BitableClient,
    settings: SafetySettings,
    *,
    operator: Operator,
) -> RespAccessSetupResult:
    app_token = settings.resp_base_app_token
    resp_table = settings.resp_table_id
    result = RespAccessSetupResult(app_token=app_token, role_id=settings.resp_signer_role_id)

    if not (await client.get_app(app_token)).get("is_advanced"):
        await client.set_advanced_permissions(app_token, True)
        result.advanced_permissions_enabled = True

    # 紧接着开启高级权限做：默认角色对所有数据表可编辑，没角色的协作者按它访问，先收掉
    table_ids = [str(table["table_id"]) for table in await client.list_tables(app_token)]
    roles = await client.list_roles(app_token)
    default_role = next(
        (role for role in roles if role.get("role_name") == DEFAULT_ROLE_NAME), None
    )
    if default_role is not None and not _fully_locked(default_role, table_ids):
        await client.update_role(
            app_token,
            str(default_role["role_id"]),
            role_name=DEFAULT_ROLE_NAME,
            table_roles=[
                {"table_id": table_id, "table_perm": TABLE_NO_ACCESS}
                for table_id in table_ids
            ],
        )
        result.default_role_locked = True

    # 「责任书签字人」角色走 v2 接口（field_perm／增删记录开关／other_perm 是高级
    # 权限 2.0 的点位；两个在用 Base 实测都是 advance_version=v2）
    roles_v2 = await client.list_roles_v2(app_token)
    signer_role = next(
        (role for role in roles_v2 if role.get("role_name") == RESP_SIGNER_ROLE_NAME), None
    )
    if signer_role is None:
        result.role_id = await client.create_role_v2(
            app_token,
            role_name=RESP_SIGNER_ROLE_NAME,
            table_roles=signer_role_rules(resp_table),
        )
        result.role_created = True
    else:
        result.role_id = str(signer_role["role_id"])
        if not _rules_ok(signer_role, resp_table):
            await client.update_role_v2(
                app_token,
                result.role_id,
                role_name=RESP_SIGNER_ROLE_NAME,
                table_roles=signer_role_rules(resp_table),
            )
            result.role_updated = True

    # 角色 id 先落库再自检：自检不过时权限方案也已生效，授权会跟着失败并被标出来
    await settings_admin.update_system_settings(
        db, {KEY_RESP_SIGNER_ROLE_ID: result.role_id}, operator=operator, reason=SETUP_REASON
    )
    await _self_check(client, app_token, resp_table)
    return result


async def setup_resp_access(
    db: AsyncSession, client: BitableClient, *, operator: Operator
) -> RespAccessSetupResult:
    """责任书权限初始化（幂等）：对独立 Base 开启高级权限、收紧默认角色、建「责任书签字人」角色并自检。

    没做 bootstrap 时 400 不外呼；中途失败抛 502（开启高级权限后应用失权时附修复提示），
    已做完的步骤不重复——重跑接着做。
    """
    settings = await load_settings(db)
    if not settings.resp_base_app_token or not settings.resp_table_id:
        raise AppException(message=RESP_NOT_READY_MESSAGE)
    try:
        return await _setup(db, client, settings, operator=operator)
    except FeishuError as exc:
        hint = f"。{APP_PERMISSION_HINT}" if exc.code == APP_PERMISSION_LOST_CODE else ""
        raise AppException(status.HTTP_502_BAD_GATEWAY, f"{exc}{hint}") from exc


# ── 逐条授权 ──


async def _already_role_member(
    client: BitableClient, app_token: str, role_id: str, account: str
) -> bool:
    """应签人是不是已经在「责任书签字人」角色里（在＝授权过，不必再动飞书）。

    角色被删重建后名单清空，这里自然查不到，下一轮会重新授权。
    """
    members = await client.list_role_members(app_token, role_id)
    return account in members


async def _ensure_collaborator(client: BitableClient, app_token: str, account: str) -> None:
    """把应签人加成 Base 协作者（可阅读）；对方已有更高权限（如安环科自己）时跳过。"""
    try:
        await client.add_view_collaborator(app_token, account)
    except FeishuError as exc:
        # 官方错误码说明：协作者已有的权限高于这次请求的权限
        if exc.code != 1063003:
            raise
        members = await client.list_collaborators(app_token)
        if account not in {str(member.get("member_id")) for member in members}:
            raise


async def _record_granted(session_factory: SessionFactory, signature_id: uuid.UUID) -> str:
    """授权成功：清掉重试计数与出错信息（之前失败过的痕迹）。"""
    async with session_factory() as db:
        signature = await db.get(RespSignature, signature_id)
        if signature is None or signature.is_deleted:
            return SKIPPED
        signature.attempts = 0
        signature.error = None
        await db.commit()
        return GRANTED


async def _record_failure(
    session_factory: SessionFactory, signature_id: uuid.UUID, exc: FeishuError
) -> str:
    """记一次授权失败，返回这一条的结果：breaker（传输类失败，不算次数）、failed 或 exhausted。"""
    async with session_factory() as db:
        signature = await db.get(RespSignature, signature_id)
        if signature is None or signature.is_deleted:
            return FAILED
        signature.error = str(exc)
        if exc.code is None:
            await db.commit()
            return BREAKER  # 网络、服务端抖动：不算一次尝试，下一轮原样再试
        signature.attempts += 1
        outcome = FAILED
        if signature.attempts >= ACCESS_MAX_ATTEMPTS:
            outcome = EXHAUSTED
            logger.error(
                "safety 责任书签字授权失败（已重试用尽）：%s", signature.resp_no
            )
        await db.commit()
        return outcome


async def ensure_resp_signer_grant(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    signature_id: uuid.UUID,
) -> str:
    """给一条签署记录的应签人授权：加协作者（可阅读）→ 加「责任书签字人」角色成员。

    返回 GRANTED／SKIPPED／FAILED／EXHAUSTED／BREAKER，口径同 base_access.ensure_signer_grant；
    记账在签署记录上（attempts/error），成功清掉出错信息。应签人已在角色里（=授权过）、
    记录不在「待签」、或没做责任书权限初始化时 SKIPPED；用尽后不再打飞书、不再计次。
    """
    async with session_factory() as db:
        signature = await db.get(RespSignature, signature_id)
        if signature is None or signature.is_deleted:
            return SKIPPED
        if signature.attempts >= ACCESS_MAX_ATTEMPTS:
            return EXHAUSTED
        if not settings.resp_signer_role_id or not settings.resp_base_app_token:
            return SKIPPED  # 没做权限初始化（或没 bootstrap）
        if signature.status != RESP_STATUS_PENDING_SIGN:
            return SKIPPED  # 行还没建好或已取证／作废：不需要授权
        account = signature.feishu_user_id

    if not account:
        return SKIPPED  # 列出来之后账号被清掉了
    app_token = settings.resp_base_app_token
    role_id = settings.resp_signer_role_id
    try:
        if await _already_role_member(client, app_token, role_id, account):
            return SKIPPED
        await _ensure_collaborator(client, app_token, account)
        await client.add_role_member(app_token, role_id, account)
    except FeishuError as exc:
        return await _record_failure(session_factory, signature_id, exc)
    return await _record_granted(session_factory, signature_id)
