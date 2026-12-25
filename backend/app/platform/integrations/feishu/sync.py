"""Background tasks: Feishu contact sync (departments + members).

每天 00:00 先同步 FEISHU_SYNC_ROOT_DEPT_ID 的组织架构，再同步
FEISHU_SYNC_MEMBER_DEPT_ID 下的成员；手动接口（/identity/sync/*）共用同一套函数。

成员以飞书为准：新建、更新、恢复重新出现的账号，并软删「上次同步时所属部门在本次
同步的部门树里、这次却没拉到」的账号（视为离职）。拉取阶段任何一页失败都整轮放弃
——拿残缺名单判离职会误删在职账号。
"""

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import async_session_factory
from app.platform.identity.models import Department, User
from app.platform.integrations.feishu.http import (
    FeishuAPIError,
    feishu_request,
    get_tenant_token,
)

logger = logging.getLogger(__name__)
settings = get_settings()

stop_member_sync_flag = asyncio.Event()

_CONTACT_BASE = "https://open.feishu.cn/open-apis/contact/v3"
# 拉到的人数低于在册同步账号的这个比例时视为拉取残缺，本轮不处理离职
_MIN_COVERAGE = 0.8
_PREVIEW = 50  # 停用账号清单最多列这么多条（日志 / dry-run 返回）


# ── 拉取（只调飞书读接口）────────────────────────────────────────────


async def _get(path: str, **params: str) -> dict[str, Any]:
    """通讯录 GET，返回响应的 data 段。

    传输层重试和业务码校验由 feishu_request 负责；业务码瞬时错误（限流等）在这里
    再重试两次，仍失败就抛 FeishuAPIError，让整轮同步放弃。
    """
    headers = {"Authorization": f"Bearer {await get_tenant_token()}"}
    for attempt in range(3):
        try:
            data = await feishu_request(
                "GET", f"{_CONTACT_BASE}{path}", params=params, headers=headers,
            )
        except FeishuAPIError:
            if attempt == 2:
                raise
            await asyncio.sleep(1 + 2 * attempt)
        else:
            body: dict[str, Any] = data.get("data") or {}
            return body
    raise AssertionError("unreachable")


async def _paged(path: str, **params: str) -> list[dict[str, Any]]:
    """翻页拉完一个列表接口的 items。"""
    items: list[dict[str, Any]] = []
    page_token = ""
    while True:
        data = await _get(path, page_token=page_token, **params)
        batch: list[dict[str, Any]] = data.get("items") or []
        items.extend(batch)
        if not data.get("has_more"):
            return items
        page_token = str(data.get("page_token") or "")


def _department(raw: dict[str, Any], parent_id: str) -> dict[str, Any]:
    """飞书部门对象 → 落库用的统一形态。"""
    department_id = str(raw.get("open_department_id") or "")
    try:
        order = int(raw.get("order") or 0)
    except (TypeError, ValueError):
        order = 0
    return {
        "department_id": department_id,
        "name": raw.get("name") or department_id,
        "parent_department_id": parent_id,
        "leader_user_id": raw.get("leader_user_id") or "",
        "member_count": raw.get("member_count") or 0,
        "order": order,
    }


async def _bfs_departments_under(root_id: str) -> list[dict[str, Any]]:
    """根部门及其全部子部门（逐层并发拉取）。"""
    root = await _get(
        f"/departments/{root_id}", department_id_type="open_department_id",
    )
    depts = [_department(root.get("department") or {}, parent_id="")]
    seen = {depts[0]["department_id"]}
    sem = asyncio.Semaphore(15)
    expanded = 0  # depts[:expanded] 已经拉过子部门
    while expanded < len(depts):
        layer = depts[expanded:]
        expanded = len(depts)

        async def _children(parent: dict[str, Any]) -> list[dict[str, Any]]:
            async with sem:
                items = await _paged(
                    "/departments",
                    department_id_type="open_department_id",
                    parent_department_id=parent["department_id"],
                    fetch_child="false",
                    page_size="50",
                )
            return [
                _department(item, parent["department_id"])
                for item in items if item.get("open_department_id")
            ]

        for batch in await asyncio.gather(*(_children(parent) for parent in layer)):
            for dept in batch:
                if dept["department_id"] not in seen:
                    seen.add(dept["department_id"])
                    depts.append(dept)
    logger.info("BFS complete: %d departments under %s", len(depts), root_id)
    return depts


async def _fetch_tree_users(depts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """各部门的直属成员，按 user_id 去重；每人带主部门现名 dept_name。"""
    name_of = {d["department_id"]: d["name"] for d in depts}
    sem = asyncio.Semaphore(10)

    async def _one(dept: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
        async with sem:
            items = await _paged(
                "/users/find_by_department",
                department_id=dept["department_id"],
                department_id_type="open_department_id",
                user_id_type="user_id",
                page_size="50",
            )
        return items, str(dept["name"])

    users: dict[str, dict[str, Any]] = {}
    for items, found_in in await asyncio.gather(*(_one(d) for d in depts)):
        for u in items:
            user_id = str(u.get("user_id") or "")
            if not user_id or user_id in users:
                continue
            ids = [str(i) for i in u.get("department_ids") or []]
            avatar = u.get("avatar") or {}
            users[user_id] = {
                "user_id": user_id,
                "open_id": str(u.get("open_id") or ""),
                "name": str(u.get("name") or ""),
                "employee_no": str(u.get("employee_no") or "").strip(),
                "email": str(u.get("email") or ""),
                "mobile": str(u.get("mobile") or ""),
                "position": str(u.get("job_title") or ""),
                "department_ids": ids,
                # 主部门 = department_ids[0]（本接口不返回职位信息，没有更准的信号）；
                # 它不在本次同步的树里时，退回「在哪个部门下面拉到的」
                "dept_name": (name_of.get(ids[0], "") if ids else "") or found_in,
                "avatar_url": str(
                    avatar.get("avatar_240") or avatar.get("avatar_640")
                    or avatar.get("avatar_72") or ""
                ),
                # 飞书保留了离职人员时这里仍会列出来：已离职的不算「还在」
                "resigned": bool((u.get("status") or {}).get("is_resigned")),
            }
    logger.info("Fetched %d unique users from %d depts", len(users), len(depts))
    return list(users.values())


# ── 落库（不提交，测试可直接用回滚会话调）─────────────────────────────


def _stored_department_ids(user: User) -> list[str]:
    """账号上记录的所属部门 ID（JSON 数组文本；解析不了按空处理）。"""
    try:
        ids = json.loads(user.feishu_department_ids or "[]")
    except (TypeError, ValueError):
        return []
    return [i for i in ids if isinstance(i, str)] if isinstance(ids, list) else []


async def apply_members(
    db: AsyncSession,
    users: list[dict[str, Any]],
    *,
    tree_ids: set[str],
    dry_run: bool = False,
) -> dict[str, Any]:
    """把拉到的成员落库：新增 / 更新 / 恢复，再软删同步范围内已消失的账号。

    判离职的范围 = 账号上次记录的所属部门（feishu_department_ids）至少一个在本次
    同步的部门树里。范围外的账号（只登录建过号、或属于别的根部门）无从判断，一律
    不动；管理员账号（ADMIN_EMPLOYEE_NOS）也不自动停用。
    dry_run=True 只统计不写。
    """
    rows = list((await db.execute(select(User))).scalars().all())
    by_user_id = {r.feishu_user_id: r for r in rows if r.feishu_user_id}
    by_open_id = {r.feishu_open_id: r for r in rows if r.feishu_open_id}
    by_employee_no = {r.employee_no: r for r in rows if r.employee_no}
    taken: set[str] = set()  # 本轮已有飞书用户用掉的工号
    admins = set(settings.ADMIN_EMPLOYEE_NOS)
    stats = {"created": 0, "updated": 0, "revived": 0}
    errors: list[str] = []
    seen: set[UUID] = set()  # 本轮在飞书里确认还在的账号

    for u in users:
        if u["resigned"]:
            continue
        number = u["employee_no"] or None
        row = by_user_id.get(u["user_id"]) or (
            by_open_id.get(u["open_id"]) if u["open_id"] else None
        )
        other = by_employee_no.get(number) if number else None
        if row is None and other is not None and other.is_deleted:
            # 回聘换了飞书账号、工号没变：认领自己被停用的旧记录
            row, other = other, None
        if row is not None:
            # 飞书里还在；即使下面因工号撞车被跳过，也不能算成离职
            seen.add(row.id)
        # 工号唯一约束含软删行。飞书两人同工号、或工号改成了别人的：只跳过这一人，
        # 不拖垮整轮（以前整轮一个事务，一行撞约束全部回滚）
        if number and (
            number in taken or (other is not None and other is not row)
        ):
            errors.append(
                f"飞书用户 {u['name']}（{u['user_id']}）的工号 {number} "
                "与在册账号重复，已跳过"
            )
            continue
        if number:
            taken.add(number)

        department_ids_json = json.dumps(u["department_ids"], ensure_ascii=False)
        if row is None:
            stats["created"] += 1
            if dry_run:
                continue
            db.add(User(
                name=u["name"],
                feishu_user_id=u["user_id"],
                feishu_open_id=u["open_id"],
                employee_no=number,
                email=u["email"] or None,
                mobile=u["mobile"] or None,
                department=u["dept_name"],
                position=u["position"] or None,
                avatar_url=u["avatar_url"] or None,
                feishu_department_ids=department_ids_json,
            ))
            continue

        changes: dict[str, Any] = {
            key: value
            for key, value in {
                "name": u["name"] or row.name,
                "employee_no": number or row.employee_no,
                "email": u["email"] or row.email,
                "mobile": u["mobile"] or row.mobile,
                "position": u["position"] or row.position,
                "avatar_url": u["avatar_url"] or row.avatar_url,
                # 调岗后跟随主部门现名（2026-12-23 前只在为空时写一次，调岗不刷新）
                "department": u["dept_name"] or row.department,
                "feishu_department_ids": department_ids_json,
                "feishu_open_id": u["open_id"] or row.feishu_open_id,
                "feishu_user_id": u["user_id"],
            }.items()
            if getattr(row, key) != value
        }
        stats["updated"] += bool(changes)
        if row.is_deleted:
            changes["is_deleted"] = False  # 飞书里又有了（回聘 / 上次误删）
            stats["revived"] += 1
        if changes and not dry_run:
            for key, value in changes.items():
                setattr(row, key, value)

    # 同步范围内、这次没拉到的账号 → 视为离职
    in_scope = [
        r for r in rows
        if not r.is_deleted and r.employee_no not in admins
        and any(i in tree_ids for i in _stored_department_ids(r))
    ]
    missing = [r for r in in_scope if r.id not in seen]
    matched = len(in_scope) - len(missing)
    if in_scope and matched < _MIN_COVERAGE * len(in_scope):
        errors.append(
            f"只拉到同步范围内 {matched}/{len(in_scope)} 个在册账号，"
            "疑似拉取残缺，本轮不处理离职"
        )
        missing = []
    if not dry_run:
        for r in missing:
            r.is_deleted = True
        await db.flush()
    logger.info(
        "成员落库: 新建 %d, 更新 %d, 恢复 %d, 停用 %d, 错误 %d%s",
        stats["created"], stats["updated"], stats["revived"], len(missing),
        len(errors), "（dry-run）" if dry_run else "",
    )
    return {
        **stats,
        "deactivated": len(missing),
        "errors": errors,
        "to_deactivate": [
            f"{r.employee_no or '—'} {r.name}" for r in missing[:_PREVIEW]
        ],
        "dry_run": dry_run,
    }


async def apply_departments(
    db: AsyncSession, depts: list[dict[str, Any]], *, dry_run: bool = False,
) -> dict[str, Any]:
    """把拉到的部门树落库：新增 / 更新 / 恢复，并标撤飞书里已没有的部门。

    标撤只针对本次同步的树：沿库里的上级链往上走，能走到本次拉到的部门才算树内。
    飞书侧已撤的标 status_is_deleted（各模块「有效部门」的统一口径），重新出现时恢复。
    """
    rows = list((await db.execute(select(Department))).scalars().all())
    by_id = {d.feishu_department_id: d for d in rows}
    remote_ids = {d["department_id"] for d in depts}
    created = updated = revived = 0
    for d in depts:
        row = by_id.get(d["department_id"])
        if row is None:
            created += 1
            if not dry_run:
                db.add(Department(
                    feishu_department_id=d["department_id"],
                    name=d["name"],
                    parent_feishu_department_id=d["parent_department_id"] or None,
                    leader_user_id=d["leader_user_id"] or None,
                    member_count=d["member_count"],
                    order=d["order"],
                ))
            continue
        changes: dict[str, Any] = {
            key: value
            for key, value in {
                "name": d["name"],
                "parent_feishu_department_id": d["parent_department_id"] or None,
                "leader_user_id": d["leader_user_id"] or None,
                "member_count": d["member_count"],
                "order": d["order"],
            }.items()
            if getattr(row, key) != value
        }
        updated += bool(changes)
        was_removed = bool(row.status_is_deleted)
        revived += was_removed
        if (changes or was_removed) and not dry_run:
            for key, value in changes.items():
                setattr(row, key, value)
            row.status_is_deleted = False

    def _in_tree(row: Department) -> bool:
        """沿库内上级链往上走，能走到本次拉到的部门才算在这棵树里。"""
        walked: set[str] = set()
        while (
            row.feishu_department_id not in remote_ids
            and row.feishu_department_id not in walked
            and row.parent_feishu_department_id
        ):
            walked.add(row.feishu_department_id)
            parent = by_id.get(row.parent_feishu_department_id)
            if parent is None:
                return False
            row = parent
        return row.feishu_department_id in remote_ids

    vanished = [
        row for row in rows
        if row.feishu_department_id not in remote_ids
        and not row.status_is_deleted and _in_tree(row)
    ]
    if not dry_run:
        for row in vanished:
            row.status_is_deleted = True
        await db.flush()
    return {
        "dept_count": len(depts),
        "created": created,
        "updated": updated,
        "revived": revived,
        "removed": len(vanished),
        "removed_departments": [row.name for row in vanished[:_PREVIEW]],
        "dry_run": dry_run,
    }


# ── Public sync entry points ────────────────────────────────────────


async def sync_departments(root_dept_id: str, *, dry_run: bool = False) -> dict[str, Any]:
    """同步指定根部门下的全部组织架构。dry_run=True 只统计不落库。"""
    started = time.monotonic()
    depts = await _bfs_departments_under(root_dept_id)
    async with async_session_factory() as db:
        stats = await apply_departments(db, depts, dry_run=dry_run)
        if not dry_run:
            await db.commit()
    logger.info("组织架构同步完成: %s", stats)
    return {**stats, "elapsed": round(time.monotonic() - started, 1)}


async def sync_members(target_dept_id: str, *, dry_run: bool = False) -> dict[str, Any]:
    """同步指定部门及其子部门的全部成员。dry_run=True 只统计不落库。"""
    started = time.monotonic()
    depts = await _bfs_departments_under(target_dept_id)
    users = await _fetch_tree_users(depts)
    async with async_session_factory() as db:
        stats = await apply_members(
            db, users, tree_ids={d["department_id"] for d in depts}, dry_run=dry_run,
        )
        if not dry_run:
            await db.commit()
    if stats["deactivated"]:
        logger.info("停用账号: %s", "、".join(stats["to_deactivate"]))
    for error in stats["errors"]:
        logger.error("成员同步: %s", error)
    logger.info(
        "成员同步完成: 拉取 %d 人 / %d 个部门, 新建 %d, 更新 %d, 恢复 %d, 停用 %d",
        len(users), len(depts), stats["created"], stats["updated"],
        stats["revived"], stats["deactivated"],
    )
    return {
        **stats,
        "user_count": len(users),
        "dept_count": len(depts),
        "elapsed": round(time.monotonic() - started, 1),
    }


# ── Scheduled loop ──────────────────────────────────────────────────


async def member_sync_loop() -> None:
    """每天 00:00 同步 FEISHU_SYNC_ROOT_DEPT_ID 的组织架构与 FEISHU_SYNC_MEMBER_DEPT_ID 的成员。"""
    jobs: tuple[tuple[str, Callable[[str], Awaitable[dict[str, Any]]], str], ...] = (
        ("组织架构", sync_departments, settings.FEISHU_SYNC_ROOT_DEPT_ID),
        ("成员", sync_members, settings.FEISHU_SYNC_MEMBER_DEPT_ID),
    )
    while not stop_member_sync_flag.is_set():
        now = datetime.now()
        next_midnight = (now + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0,
        )
        wait_seconds = (next_midnight - now).total_seconds()
        logger.info("Next sync in %.0f min", wait_seconds / 60)
        try:
            await asyncio.wait_for(
                stop_member_sync_flag.wait(), timeout=wait_seconds,
            )
            break
        except TimeoutError:
            pass

        # 先部门后成员；各自失败互不影响（失败只记日志，下一轮重试）
        for label, sync, target in jobs:
            if target and not stop_member_sync_flag.is_set():
                try:
                    await sync(target)
                except Exception:  # noqa: BLE001
                    logger.exception("%s 同步失败", label)
