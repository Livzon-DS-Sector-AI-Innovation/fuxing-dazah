"""中转表的「员工只看得到本人那一行」：权限初始化与逐人授权。

- 权限初始化由安环科显式调用，幂等：保证进度总表有「员工」人员字段 → 开启高级权限 →
  把飞书自动建的默认角色「普通用户」收成所有数据表无权限（不收的话，没角色的协作者
  按它访问、能改全部数据）→ 没有名为「员工」的角色就建（只对进度总表可阅读，且只读
  「员工」字段包含访问者本人的记录）→ 自检应用自己还写得了记录 → 角色 id 写回设置并留痕。
- 逐人授权在每轮调度里做（推送开关打开、且做过权限初始化时）：把员工加成协作者（可阅读）、
  加进「员工」角色、把账号写进进度总表那一行的「员工」字段。成功后在档案上记下已授权的
  账号；失败重试，用尽标异常、不阻断流程。
- 员工账号变更：给新账号授权，并把旧账号移出角色。协作者身份不自动收回。

「可管理」协作者（安环科自己）不自动维护。请求形状 2026-12-07 在一次性 Base 上真机验过。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import now
from app.modules.safety import repository
from app.modules.safety.constants import (
    ACCESS_MAX_ATTEMPTS,
    PUSH_OFF_REASON,
    Issue,
    sign_issue_field,
)
from app.modules.safety.feishu.bitable_client import (
    BitableClient,
    FieldSpec,
    open_bitable,
)
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import SignRecord, TrainingArchive
from app.modules.safety.schemas import ArchiveDetailOut, SafetySettingsIn
from app.modules.safety.service import archive_query, settings_admin
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    Operator,
    record_change,
)
from app.modules.safety.service.config import (
    KEY_ACCESS_SETUP_ERROR,
    SafetySettings,
    load_settings,
)
from app.modules.safety.service.person_resolution import refresh_issue
from app.modules.safety.service.progress import MANAGED_OVERALL_STATUSES
from app.modules.safety.service.transit_sync import NOT_READY_MESSAGE, SessionFactory

logger = logging.getLogger(__name__)

#: 一轮最多给多少份档案授权
MAX_GRANTS_PER_ROUND = 200

EMPLOYEE_ROLE_NAME = "员工"
#: 开启高级权限时飞书自动建的默认角色：对所有数据表可编辑，没角色的协作者按它访问
DEFAULT_ROLE_NAME = "普通用户"
EMPLOYEE_FIELD = "员工"
#: 「签字人」角色：只对签字表可编辑（记录条件「应签人 包含 本人」、字段级权限、关增删）
SIGNER_ROLE_NAME = "签字人"

#: 签字表权限：可编辑（v2 取值 2）
TABLE_EDITABLE = 2
#: 签字表上可阅读／可编辑的字段（拍板①：只放行「签字」「批准上岗日期」可编辑）
SIGNER_READ_FIELDS = ("档案编号", "姓名", "级次", "签字点", "应签人", "修改人", "最后更新时间")
SIGNER_EDIT_FIELDS = ("签字", "批准上岗日期")

#: 数据表权限：0 无权限、1 可阅读
TABLE_NO_ACCESS = 0
TABLE_READ_ONLY = 1

SETUP_REASON = "权限初始化"
SIGNER_SETUP_REASON = "签字权限初始化"
GRANT_FAILED_REASON = "中转表查看权限授予失败"
GRANT_RECOVERED_REASON = "中转表查看权限授予成功"
NOT_INITIALIZED_REASON = "未做权限初始化"

#: 加协作者被拒：对方已是权限更高的协作者，或协作者数到上限、企业管控策略……（官方错误码说明）
COLLABORATOR_REJECTED_CODE = 1063003
#: 开了高级权限之后，调用身份对多维表格没有可管理权限
APP_PERMISSION_LOST_CODE = 1254302
APP_PERMISSION_HINT = (
    "开启高级权限后应用可能失去对中转表的写权限：请在多维表格的「...」→「更多」→"
    "「添加文档应用」里把应用加为可管理，然后重新初始化"
)

#: 自检用的探测记录：写进去再删掉
PROBE_RECORD_NO = "权限自检记录（可删除）"
PROBE_FIELDS = {"档案编号": PROBE_RECORD_NO}

# 一份档案的授权结果
GRANTED = "granted"
SKIPPED = "skipped"
FAILED = "failed"
EXHAUSTED = "exhausted"  # 这一次用尽了重试次数
BREAKER = "breaker"  # 传输类失败：本轮不再授权


@dataclass(slots=True)
class AccessSetupResult:
    """一次权限初始化的结果；几个「是否」只在这次调用真的做了那一步时为 True（重跑都是 False）。"""

    app_token: str
    role_id: str
    advanced_permissions_enabled: bool = False
    default_role_locked: bool = False
    role_created: bool = False
    employee_field_created: bool = False
    signer_role_id: str = ""
    signer_role_created: bool = False
    signer_role_updated: bool = False

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(slots=True)
class AccessStats:
    """一轮授权的统计。"""

    granted: int = 0
    failed: int = 0  # 失败一次（含下面用尽的）
    exhausted: int = 0  # 这一次用尽了重试次数、标了异常的份数
    breaker_tripped: bool = False
    skipped_reason: str = ""  # 整轮没跑的原因（没做权限初始化、推送开关没开、没配凭证）

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


# ── 权限初始化 ──


def employee_role_rules(progress_table: str) -> list[dict[str, Any]]:
    """角色「员工」对各数据表的权限：只有进度总表可阅读，且只读「员工」字段包含访问者本人的记录。"""
    return [
        {
            "table_id": progress_table,
            "table_perm": TABLE_READ_ONLY,
            "rec_rule": {
                "conditions": [
                    {
                        "field_name": EMPLOYEE_FIELD,
                        "operator": "contains",
                        "value": None,
                    }
                ],
                "conjunction": "and",
            },
        }
    ]


def signer_role_rules(sign_table: str) -> list[dict[str, Any]]:
    """角色「签字人」对签字表的权限（v2 权限点位）：

    可编辑；记录条件「应签人 包含 访问者本人」，未命中记录禁止查看（other_perm 0）；
    字段权限只放行「签字」「批准上岗日期」可编辑（3），其余可阅读（1）；
    关闭新增与删除记录。2026-12-08 在一次性 Base 上真机验证过这套形状。
    """
    field_perm: dict[str, int] = {name: 1 for name in SIGNER_READ_FIELDS}
    field_perm.update({name: 3 for name in SIGNER_EDIT_FIELDS})
    return [
        {
            "table_id": sign_table,
            "table_perm": TABLE_EDITABLE,
            "rec_rule": {
                "conditions": [
                    {
                        "field_name": "应签人",
                        "operator": "contains",
                        "value": None,
                    }
                ],
                "conjunction": "and",
            },
            "other_perm": 0,
            "field_perm": field_perm,
            "allow_add_record": False,
            "allow_delete_record": False,
        }
    ]


def _signer_rules_ok(role: dict[str, Any], sign_table: str) -> bool:
    """飞书存的角色规则与拍板①一致吗（不一致就重写）。"""
    table_role = next(
        (
            item
            for item in role.get("table_roles") or []
            if item.get("table_id") == sign_table
        ),
        None,
    )
    if table_role is None or table_role.get("table_perm") != TABLE_EDITABLE:
        return False
    rec_rule = table_role.get("rec_rule") or {}
    conditions = rec_rule.get("conditions") or []
    has_condition = any(
        item.get("field_name") == "应签人" and item.get("operator") == "contains"
        for item in conditions
    )
    if not has_condition or rec_rule.get("other_perm") not in (0, None):
        return False
    field_perm = table_role.get("field_perm") or {}
    if any(field_perm.get(name) != 1 for name in SIGNER_READ_FIELDS):
        return False
    if any(field_perm.get(name) != 3 for name in SIGNER_EDIT_FIELDS):
        return False
    return (
        table_role.get("allow_add_record") is False
        and table_role.get("allow_delete_record") is False
    )


def _fully_locked(role: dict[str, Any], table_ids: list[str]) -> bool:
    """「普通用户」是不是已经对所有数据表都无权限（之后新加的表不在其中，要再收一次）。"""
    perms = {
        str(item.get("table_id")): item.get("table_perm")
        for item in role.get("table_roles") or []
    }
    return all(perms.get(table_id) == TABLE_NO_ACCESS for table_id in table_ids)


async def _ensure_employee_field(
    client: BitableClient, app_token: str, progress_table: str
) -> bool:
    """进度总表缺「员工」人员字段（老 Base 没重新初始化中转表）就补上；返回这次有没有补。"""
    names = {
        str(field["field_name"])
        for field in await client.list_fields(app_token, progress_table)
    }
    if EMPLOYEE_FIELD in names:
        return False
    await client.create_field(app_token, progress_table, FieldSpec(EMPLOYEE_FIELD, 11))
    return True


async def _self_check(
    client: BitableClient, app_token: str, progress_table: str
) -> None:
    """自检：应用自己往进度总表写一条探测记录、再删掉。

    开启高级权限后应用可能失去写权限（飞书 1254302）；那样中转表同步、授权全都写不进去。
    """
    created = await client.batch_create_records(
        app_token, progress_table, [PROBE_FIELDS]
    )
    record_id = str(created[0].get("record_id") or "") if created else ""
    if not record_id:
        raise AppException(
            status.HTTP_502_BAD_GATEWAY,
            "权限自检失败：写入探测记录后飞书没有返回 record_id",
        )
    try:
        await client.delete_record(app_token, progress_table, record_id)
    except FeishuError as exc:
        raise FeishuError(
            "权限自检",
            exc.code,
            f"探测记录删不掉，请到进度总表手工删除「{PROBE_RECORD_NO}」（{exc.msg}）",
        ) from exc


async def _setup(
    db: AsyncSession,
    client: BitableClient,
    settings: SafetySettings,
    *,
    operator: Operator,
) -> AccessSetupResult:
    app_token = settings.bitable_app_token
    progress_table = settings.bitable_table_ids["progress"]
    result = AccessSetupResult(
        app_token=app_token,
        role_id=settings.employee_role_id,
        signer_role_id=settings.signer_role_id,
    )
    result.employee_field_created = await _ensure_employee_field(
        client, app_token, progress_table
    )

    if not (await client.get_app(app_token)).get("is_advanced"):
        await client.set_advanced_permissions(app_token, True)
        result.advanced_permissions_enabled = True

    # 紧接着开启高级权限做：默认角色对所有数据表可编辑，没角色的协作者按它访问，先收掉
    table_ids = [
        str(table["table_id"]) for table in await client.list_tables(app_token)
    ]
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

    employee_role = next(
        (role for role in roles if role.get("role_name") == EMPLOYEE_ROLE_NAME), None
    )
    if employee_role is None:
        result.role_id = await client.create_role(
            app_token,
            role_name=EMPLOYEE_ROLE_NAME,
            table_roles=employee_role_rules(progress_table),
        )
        result.role_created = True
    else:
        result.role_id = str(employee_role["role_id"])

    # 「签字人」角色走 v2 接口（field_perm／增删记录开关是高级权限 2.0 的点位；
    # 两个在用 Base 实测都是 advance_version=v2）
    sign_table = settings.bitable_table_ids.get("sign") or ""
    signer_roles = await client.list_roles_v2(app_token)
    signer_role = next(
        (role for role in signer_roles if role.get("role_name") == SIGNER_ROLE_NAME), None
    )
    if signer_role is None:
        result.signer_role_id = await client.create_role_v2(
            app_token,
            role_name=SIGNER_ROLE_NAME,
            table_roles=signer_role_rules(sign_table),
        )
        result.signer_role_created = True
    else:
        result.signer_role_id = str(signer_role["role_id"])
        if not _signer_rules_ok(signer_role, sign_table):
            await client.update_role_v2(
                app_token,
                result.signer_role_id,
                role_name=SIGNER_ROLE_NAME,
                table_roles=signer_role_rules(sign_table),
            )
            result.signer_role_updated = True

    # 角色 id 先落库再自检：自检不过时权限方案也已生效，授权会跟着失败并被标出来
    role_patch: dict[str, str] = {}
    if result.role_id != settings.employee_role_id:
        role_patch["bitable_employee_role_id"] = result.role_id
    if result.signer_role_id != settings.signer_role_id:
        role_patch["bitable_signer_role_id"] = result.signer_role_id
    if role_patch:
        await settings_admin.update_settings(
            db,
            SafetySettingsIn(**role_patch),
            operator=operator,
            reason=SETUP_REASON,
        )
    await _self_check(client, app_token, progress_table)
    return result


async def _save_setup_error(db: AsyncSession, current: str, message: str) -> None:
    """出错信息写在设置里（系统写入、不留痕）并提交：不提交的话会随请求回滚丢掉。"""
    if current != message:
        await repository.upsert_raw_settings(db, {KEY_ACCESS_SETUP_ERROR: message})
    await db.commit()


async def setup_access(
    db: AsyncSession, client: BitableClient, *, operator: Operator
) -> AccessSetupResult:
    """权限初始化（幂等）：对配置的中转表 Base 开启高级权限、收紧默认角色、建「员工」角色并自检。

    中途失败抛 502，出错信息留在设置里，修好后再调一次接着做（已做完的步骤不重复）；
    自检不过时角色 id 也已落库——权限方案已生效，授权会跟着失败并被标出来。
    成功时清掉出错信息，并把卡在「重试用尽」的档案放出来重试。
    """
    settings = await load_settings(db)
    if not settings.transit_ready:
        raise AppException(message=NOT_READY_MESSAGE)
    try:
        result = await _setup(db, client, settings, operator=operator)
    except FeishuError as exc:
        hint = (
            f"。{APP_PERMISSION_HINT}" if exc.code == APP_PERMISSION_LOST_CODE else ""
        )
        await _save_setup_error(db, settings.access_setup_error, f"{exc}{hint}")
        raise AppException(status.HTTP_502_BAD_GATEWAY, f"{exc}{hint}") from exc
    except AppException as exc:
        await _save_setup_error(db, settings.access_setup_error, exc.message)
        raise
    await _save_setup_error(db, settings.access_setup_error, "")
    await repository.reset_access_attempts(db)
    return result


async def retry_access(
    db: AsyncSession, archive_id: uuid.UUID
) -> ArchiveDetailOut | None:
    """人工重试：把授权的重试次数清零，下一轮调度再给本人授权；异常标记留到授权成功才清。"""
    archive = await repository.get_archive(db, archive_id)
    if archive is None:
        return None
    archive.access_attempts = 0
    archive.access_error = None
    return await archive_query.get_archive_detail(db, archive_id)


# ── 逐人授权 ──


async def _already_collaborator(
    client: BitableClient, app_token: str, account: str
) -> bool:
    """加协作者被拒之后核对名单：这个人确实已经是协作者才算过。

    名单里接口按 user_id 加的人登记的是 user_id，在飞书界面上手动加的人登记的是 open_id
    （2026-12-07 在在用 Base 上实测：安环科自己就是后者）。所以先按 user_id 对，
    对不上再拿通讯录查到的 open_id 对一次。
    """
    members = await client.list_collaborators(app_token)
    known = {str(member.get("member_id")) for member in members}
    if account in known:
        return True
    open_id = await client.open_id_of(account)
    return open_id is not None and open_id in known


async def _ensure_collaborator(
    client: BitableClient, app_token: str, account: str
) -> None:
    try:
        await client.add_view_collaborator(app_token, account)
    except FeishuError as exc:
        if exc.code != COLLABORATOR_REJECTED_CODE:
            raise
        # 对方已有的权限更高（比如安环科自己）时飞书也回这个码；不在名单里才是真被拒
        if not await _already_collaborator(client, app_token, account):
            raise


async def _drop_old_account(
    client: BitableClient, settings: SafetySettings, account: str
) -> None:
    """账号变更：把旧账号移出「员工」角色。尽力而为，失败只记日志（下一轮不会再补）。"""
    try:
        await client.remove_role_member(
            settings.bitable_app_token, settings.employee_role_id, account
        )
    except FeishuError as exc:
        logger.warning("safety 把旧账号移出「员工」角色失败：%s", exc)


async def _set_flag(
    db: AsyncSession, archive: TrainingArchive, *, present: bool, reason: str
) -> None:
    """给档案加上或去掉「查看权限授予失败」的异常标记；有变化才留痕（系统）。"""
    old = archive.issues or []
    issues = refresh_issue(
        old,
        [Issue.ACCESS_NOT_GRANTED],
        Issue.ACCESS_NOT_GRANTED if present else None,
        "feishu_user_id",
    )
    if issues == old:
        return
    archive.issues = issues or None
    await record_change(
        db,
        archive_id=archive.id,
        entity=ENTITY_ARCHIVE,
        entity_id=str(archive.id),
        field_name="issues",
        old_value=old,
        new_value=issues or None,
        operator=Operator.system(),
        reason=reason,
    )


async def _record_granted(
    session_factory: SessionFactory, archive_id: uuid.UUID, account: str
) -> None:
    async with session_factory() as db:
        archive = await repository.get_archive(db, archive_id)
        if archive is None:
            return
        if (archive.feishu_user_id or "") != account:
            return  # 授权期间账号又变了：这一次不算，下一轮按新账号重授
        archive.access_granted_to = account
        archive.access_attempts = 0
        archive.access_error = None
        await _set_flag(db, archive, present=False, reason=GRANT_RECOVERED_REASON)
        await db.commit()


async def _record_failure(
    session_factory: SessionFactory, archive_id: uuid.UUID, exc: FeishuError
) -> str:
    """记一次授权失败，返回这一份的结果：breaker（传输类失败，不算次数）、failed 或 exhausted。"""
    async with session_factory() as db:
        archive = await repository.get_archive(db, archive_id)
        if archive is None:
            return FAILED
        archive.access_error = str(exc)
        if exc.code is None:
            outcome = BREAKER  # 网络、服务端抖动：不算一次尝试，下一轮原样再试
        else:
            archive.access_attempts += 1
            outcome = FAILED
            if archive.access_attempts >= ACCESS_MAX_ATTEMPTS:
                outcome = EXHAUSTED
                await _set_flag(db, archive, present=True, reason=GRANT_FAILED_REASON)
        await db.commit()
        return outcome


async def _grant_one(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    archive_id: uuid.UUID,
) -> str:
    """给一份档案授权：协作者（可阅读）→ 「员工」角色成员 → 那一行的「员工」字段。"""
    async with session_factory() as db:
        archive = await repository.get_archive(db, archive_id)
        if archive is None:
            return SKIPPED
        account = archive.feishu_user_id or ""
        record_id = archive.transit_progress_record_id or ""
        previous = archive.access_granted_to or ""
    if not account or not record_id:
        return SKIPPED  # 列出来之后账号被清掉了

    app_token = settings.bitable_app_token
    try:
        await _ensure_collaborator(client, app_token, account)
        await client.add_role_member(app_token, settings.employee_role_id, account)
        await client.batch_update_records(
            app_token,
            settings.bitable_table_ids["progress"],
            [{"record_id": record_id, "fields": {EMPLOYEE_FIELD: [{"id": account}]}}],
            user_id_type="user_id",
        )
    except FeishuError as exc:
        return await _record_failure(session_factory, archive_id, exc)
    if previous and previous != account:
        await _drop_old_account(client, settings, previous)
    await _record_granted(session_factory, archive_id, account)
    return GRANTED


async def grant_pending_access(
    session_factory: SessionFactory,
    *,
    client: BitableClient | None = None,
    limit: int = MAX_GRANTS_PER_ROUND,
) -> AccessStats:
    """给还没授权的档案开通「只看本人那一行」：每份各开各的会话、各自记账。

    推送开关关着（不发卡，也就不改中转表的协作者）、或没做权限初始化时整轮跳过。
    """
    async with session_factory() as db:
        settings = await load_settings(db)
        if not settings.access_enabled:
            return AccessStats(skipped_reason=NOT_INITIALIZED_REASON)
        if not settings.push_enabled:
            return AccessStats(skipped_reason=PUSH_OFF_REASON)
        pending = await repository.list_archives_needing_access(
            db,
            departments=settings.gray_departments,
            statuses=MANAGED_OVERALL_STATUSES,
            max_attempts=ACCESS_MAX_ATTEMPTS,
            limit=limit,
        )
    if not pending:
        return AccessStats()
    bitable = client
    if bitable is None:
        try:
            bitable = open_bitable()
        except AppException as exc:  # 凭证缺失：不外呼，下一轮再看
            return AccessStats(skipped_reason=exc.message)

    stats = AccessStats()
    for archive in pending:
        outcome = await _grant_one(session_factory, bitable, settings, archive.id)
        if outcome == BREAKER:
            stats.breaker_tripped = True
            logger.warning("safety 中转表授权熔断，本轮停止")
            break
        if outcome == GRANTED:
            stats.granted += 1
        if outcome in (FAILED, EXHAUSTED):
            stats.failed += 1
        if outcome == EXHAUSTED:
            stats.exhausted += 1
            logger.error(
                "safety 中转表查看权限授予失败（已重试用尽）：%s", archive.archive_no
            )
    return stats


# ── 签字点授权（M4）──


async def _signer_issue_flag(
    db: AsyncSession, archive: TrainingArchive, record: SignRecord, *, present: bool
) -> None:
    """在档案上挂／摘「签字权限授予失败」的异常标记（field 标到具体签字点）。"""
    old = archive.issues or []
    issues = refresh_issue(
        old,
        [Issue.SIGN_ACCESS_NOT_GRANTED],
        Issue.SIGN_ACCESS_NOT_GRANTED if present else None,
        sign_issue_field(record.level_code, record.sign_role),
    )
    if issues == old:
        return
    archive.issues = issues or None
    await record_change(
        db,
        archive_id=archive.id,
        entity=ENTITY_ARCHIVE,
        entity_id=str(archive.id),
        field_name="issues",
        old_value=old,
        new_value=issues or None,
        operator=Operator.system(),
        reason="签字权限授予失败" if present else GRANT_RECOVERED_REASON,
    )


async def ensure_signer_grant(
    session_factory: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
    record_id: uuid.UUID,
) -> str:
    """给一个签字点的应签人授权：加协作者（可阅读）→ 加「签字人」角色成员。

    返回 GRANTED／SKIPPED／FAILED／EXHAUSTED／BREAKER，口径同「员工」角色授权；
    记账在签字记录上（attempts/error/granted_at），用尽在档案上标
    SIGN_ACCESS_NOT_GRANTED（field 指到签字点）。应签人账号还没解析时 SKIPPED，
    等补正回填补上账号后下一轮再授。
    """
    async with session_factory() as db:
        record = await repository.get_sign_record_by_id(db, record_id)
        if record is None or record.granted_at is not None:
            return SKIPPED
        if record.attempts >= ACCESS_MAX_ATTEMPTS:
            return EXHAUSTED  # 用尽后不再打飞书、不再计次（等人工重试）
        if not settings.signer_access_enabled:
            return SKIPPED
        archive = await repository.get_archive(db, record.archive_id)
        if archive is None:
            return SKIPPED
        account = record.signee_feishu_user_id or ""
        issue_field = sign_issue_field(record.level_code, record.sign_role)

    if not account:
        return SKIPPED
    try:
        await _ensure_collaborator(client, settings.bitable_app_token, account)
        await client.add_role_member(
            settings.bitable_app_token, settings.signer_role_id, account
        )
    except FeishuError as exc:
        return await _record_signer_failure(
            session_factory, record_id, issue_field, exc
        )
    return await _record_signer_granted(session_factory, record_id)


async def _record_signer_granted(
    session_factory: SessionFactory, record_id: uuid.UUID
) -> str:
    async with session_factory() as db:
        record = await repository.get_sign_record_by_id(db, record_id)
        if record is None:
            return SKIPPED
        record.granted_at = now()
        record.attempts = 0
        record.error = None
        archive = await repository.get_archive(db, record.archive_id)
        if archive is not None:
            await _signer_issue_flag(db, archive, record, present=False)
        await db.commit()
        return GRANTED


async def _record_signer_failure(
    session_factory: SessionFactory,
    record_id: uuid.UUID,
    issue_field: str,
    exc: FeishuError,
) -> str:
    """记一次签字授权失败：传输类熔断不计次；业务码计次，用尽标档案异常。"""
    async with session_factory() as db:
        record = await repository.get_sign_record_by_id(db, record_id)
        if record is None:
            return FAILED
        record.error = str(exc)
        if exc.code is None:
            await db.commit()
            return BREAKER
        record.attempts += 1
        outcome = FAILED
        if record.attempts >= ACCESS_MAX_ATTEMPTS:
            outcome = EXHAUSTED
            archive = await repository.get_archive(db, record.archive_id)
            if archive is not None:
                old = archive.issues or []
                issues = refresh_issue(
                    old,
                    [Issue.SIGN_ACCESS_NOT_GRANTED],
                    Issue.SIGN_ACCESS_NOT_GRANTED,
                    issue_field,
                )
                if issues != old:
                    archive.issues = issues or None
                    await record_change(
                        db,
                        archive_id=archive.id,
                        entity=ENTITY_ARCHIVE,
                        entity_id=str(archive.id),
                        field_name="issues",
                        old_value=old,
                        new_value=issues or None,
                        operator=Operator.system(),
                        reason=GRANT_FAILED_REASON,
                    )
        await db.commit()
        return outcome


async def drop_signer_membership(
    client: BitableClient, settings: SafetySettings, account: str
) -> None:
    """把一个人移出「签字人」角色（归档后移出员工）。尽力而为，失败只记日志。"""
    if not settings.signer_access_enabled or not account:
        return
    try:
        await client.remove_role_member(
            settings.bitable_app_token, settings.signer_role_id, account
        )
    except FeishuError as exc:
        logger.warning("safety 把账号移出「签字人」角色失败：%s", exc)
