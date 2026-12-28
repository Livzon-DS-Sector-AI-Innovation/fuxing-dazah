"""SOP 培训转训通知（2026-12-24）：登记创建人按登记重新下发转训提醒。

对照厂级 cascade-notify（service/factory_training_notify.py）同构实现：
- 一条登记一份任务：列出该登记下还没写台账的部门/场次（写完台账的不再出现），
  按培训系统的部门顺序排；
- 可随时重新下发，内容随转训进度更新；
- 收件人是部门培训人员表里该部门的培训管理员。一个人管几个部门时只发一条，
  按部门分段写；没配管理员的部门、飞书里找不到的人不发，结果里点名。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.hr.models import (
    DeptTrainingPersonnel,
    SopTrainingEntry,
    SopTrainingRecord,
)
from app.modules.hr.service.training_department_order import sort_training_departments

logger = logging.getLogger(__name__)

CARD_TITLE = "SOP培训转训通知"


async def _get_record(session: AsyncSession, record_id: UUID) -> SopTrainingRecord:
    """取登记记录；不存在或已删除时 404。"""
    record = (
        await session.execute(
            select(SopTrainingRecord).where(
                SopTrainingRecord.id == record_id,
                SopTrainingRecord.is_deleted == False,  # noqa: E712
            )
        )
    ).scalar_one_or_none()
    if record is None:
        raise AppException(status_code=404, message="登记记录不存在")
    if record.status != "已提交":
        raise AppException(status_code=422, message="这条登记还没转培训：先点「转培训」生成二级表，再通知转训")
    return record


async def _admins_by_department(session: AsyncSession, departments: list[str]) -> dict[str, list[str]]:
    """涉及部门 → 培训管理员姓名（部门培训人员配置表 training_admin 逗号拆分，去重排序）。

    review 12：拆分复用 split_role_names——历史配置里「张三、李四」「张三，李四」这类
    顿号/中文逗号写法一并拆开，只按英文逗号拆会当成一个人、飞书里查不到。"""
    from app.modules.hr.service.factory_training import split_role_names

    rows = (await session.execute(
        select(DeptTrainingPersonnel).where(
            DeptTrainingPersonnel.is_deleted == False,  # noqa: E712
            DeptTrainingPersonnel.display_department.in_(departments),
        )
    )).scalars().all()
    by_dept: dict[str, set[str]] = {}
    for row in rows:
        if row.display_department:
            for name in split_role_names(row.training_admin):
                by_dept.setdefault(row.display_department, set()).add(name)
    return {dept: sorted(names) for dept, names in by_dept.items()}


async def collect_transfer_tasks(
    session: AsyncSession, record: SopTrainingRecord, hr_scope: Any = None,
) -> list[dict[str, Any]]:
    """这条登记下各部门的待转训任务：还没写台账的场次条目，按部门分组。

    返回 [{department, admins: [培训管理员姓名], sessions: [{session_name, training_date,
    status}]}]。台账已写完的条目不再出现（重新下发时内容随进度更新）。

    review 17：条目先过登记认领过滤（records_claim_visible）——受限创建人预览/卡片里
    不再看到其他管理员认领的场次名、日期、状态（列表和材料里这些本来就隐藏）。"""
    entries = (await session.execute(
        select(SopTrainingEntry)
        .where(
            SopTrainingEntry.is_deleted == False,  # noqa: E712
            SopTrainingEntry.record_id == str(record.id),
            SopTrainingEntry.ledgers_written_at.is_(None),
        )
        .order_by(SopTrainingEntry.created_at)
    )).scalars().all()
    if hr_scope is not None:
        from app.modules.hr.session_claims import records_claim_visible

        entries = await records_claim_visible(session, hr_scope, entries)
    sessions_by_dept: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        sessions_by_dept.setdefault(entry.department, []).append({
            "session_name": entry.session_name,
            "training_date": entry.training_date.isoformat() if entry.training_date else None,
            "status": entry.status,
        })
    admins_by_dept = await _admins_by_department(session, list(sessions_by_dept))
    return [
        {
            "department": department,
            "admins": admins_by_dept.get(department, []),
            "sessions": sessions_by_dept[department],
        }
        for department in sort_training_departments(sessions_by_dept)
    ]


def _format_session(session_info: dict[str, Any]) -> str:
    """一场待转训的写法：场次名（转训日期 X，材料已生成/待生成）。"""
    parts = []
    if session_info["training_date"]:
        parts.append(f"转训日期 {session_info['training_date']}")
    parts.append("材料已生成" if session_info["status"] == "已生成" else "材料待生成")
    return f"{session_info['session_name'] or '本部门场次'}（{'，'.join(parts)}）"


def build_transfer_card(
    record: SopTrainingRecord, tasks: list[dict[str, Any]], admin_name: str, link: str | None,
) -> dict[str, Any]:
    """给一位培训管理员的飞书卡片：他负责的各部门待转训场次，按部门分段。"""
    sections = [
        f"**{task['department']}**\n"
        + "\n".join(f"{i}. {_format_session(s)}" for i, s in enumerate(task["sessions"], 1))
        for task in tasks
    ]
    file_label = record.file_name or record.file_no or "SOP培训"
    text = (
        f"**培训管理员**：{admin_name}\n"
        f"**培训文件**：{file_label}\n"
        f"**发起部门**：{record.initiator_department or '-'}\n"
        "以下场次还未完成转训，请安排所负责部门的转训：\n\n"
        + "\n\n".join(sections)
        + "\n\n请在系统的「SOP培训二级表」安排转训场次与参训人员，生成转训材料并写入培训台账。"
    )
    elements: list[dict[str, Any]] = [
        {"tag": "div", "text": {"tag": "lark_md", "content": text}},
    ]
    if link:
        elements.append({
            "tag": "action",
            "actions": [{
                "tag": "button",
                "text": {"tag": "plain_text", "content": "去处理转训"},
                "type": "primary",
                "url": link,
            }],
        })
    return {
        "header": {"title": {"tag": "plain_text", "content": CARD_TITLE}, "template": "orange"},
        "elements": elements,
    }


def _record_link(record_id: UUID) -> str | None:
    """卡片按钮深链：直达这条登记的二级表（进入后按数据范围只看到授权部门）。"""
    from app.core.config import get_settings

    frontend_url = (get_settings().FRONTEND_URL or "").rstrip("/")
    return f"{frontend_url}/hr/training/sop-secondary?record={record_id}" if frontend_url else None


async def preview_transfer_notify(
    session: AsyncSession, record_id: UUID, hr_scope: Any = None,
) -> dict[str, Any]:
    """发送前的确认清单：各部门的待转训场次、培训管理员，以及每个人能不能在飞书找到。"""
    from app.modules.hr.feishu_review_service import _lookup_open_id

    record = await _get_record(session, record_id)
    tasks = await collect_transfer_tasks(session, record, hr_scope)
    if not tasks:
        raise AppException(status_code=422, message="这条登记下各部门的台账都已写完，没有待转训的内容")
    reachable: dict[str, bool] = {}
    for task in tasks:
        for name in task["admins"]:
            if name not in reachable:
                reachable[name] = bool(await _lookup_open_id(name))
    departments = [
        {
            **task,
            "admins": [{"name": name, "reachable": reachable[name]} for name in task["admins"]],
        }
        for task in tasks
    ]
    return {
        "file_name": record.file_name,
        "file_no": record.file_no,
        "initiator_department": record.initiator_department,
        "departments": departments,
        "session_count": sum(len(task["sessions"]) for task in tasks),
        "no_admin_departments": [t["department"] for t in tasks if not t["admins"]],
    }


async def send_transfer_notify(
    session: AsyncSession, record_id: UUID, hr_scope: Any = None,
) -> dict[str, Any]:
    """给每位培训管理员发一条飞书卡片，返回谁收到了、哪些部门和人没发出去。"""
    from app.modules.hr.feishu_review_service import _lookup_open_id, _send_card

    record = await _get_record(session, record_id)
    tasks = await collect_transfer_tasks(session, record, hr_scope)
    if not tasks:
        raise AppException(status_code=422, message="这条登记下各部门的台账都已写完，没有待转训的内容")
    by_admin: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        for name in task["admins"]:
            by_admin.setdefault(name, []).append(task)
    link = _record_link(record.id)
    notified: set[str] = set()
    unreachable: set[str] = set()
    failed: set[str] = set()

    async def send_one(name: str) -> None:
        try:
            open_id = await _lookup_open_id(name)
            if not open_id:
                unreachable.add(name)
                return
            if await _send_card(open_id, build_transfer_card(record, by_admin[name], name, link)):
                notified.add(name)
            else:
                failed.add(name)
        except Exception:  # 一个人发送失败不影响其他人
            logger.exception("SOP转训通知发送失败: record_id=%s admin=%s", record_id, name)
            failed.add(name)

    # 并发发送，避免人多时串行等待
    await asyncio.gather(*(send_one(name) for name in by_admin))
    return {
        "department_count": len(tasks),
        "session_count": sum(len(task["sessions"]) for task in tasks),
        "notified": sorted(notified),
        "no_admin_departments": [t["department"] for t in tasks if not t["admins"]],
        "unreachable_admins": sorted(unreachable),
        "failed_admins": sorted(failed),
    }
