"""厂级培训转训通知：按部门汇总待转训内容，飞书卡片发给各部门培训管理员。

口径（12-08 用户拍板：飞书推送、手动触发、按部门汇总）：
- 一个部门一条任务：列出这份年度计划下、该部门二级转训记录仍是「待转训」的培训内容
  （已发起执行的批次才有二级记录；全员参加一级的部门没有二级记录，自然不出现）；
- 可随时重新下发，内容随执行进度更新（登记完成的不再列出）；
- 收件人是部门培训人员表里该部门的培训管理员。一个人管几个部门时只发一条，
  按部门分段写；没配管理员的部门、飞书里找不到的人不发，结果里点名。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.hr.models import (
    AnnualTrainingPlanItem,
    FactoryTrainingBatch,
    FactoryTrainingDeptRecord,
)
from app.modules.hr.service.factory_training import (
    load_training_admins,
    trainer_names_of,
)
from app.modules.hr.service.training_department_order import sort_training_departments

logger = logging.getLogger(__name__)

CARD_TITLE = "厂级培训二级转训通知"


async def collect_cascade_tasks(session: AsyncSession, plan_id: str) -> list[dict[str, Any]]:
    """一份年度计划下各部门的待转训任务，按培训系统的部门顺序排。

    返回 [{department, admins: [培训管理员姓名], contents: [{batch_id, subject, level1_date,
    training_date, trainers}]}]。只收已发起执行（计划明细还在）且二级记录仍是
    「待转训」的内容；明细已删除的批次不能再从年度计划进入，不算。
    """
    item_ids = (
        await session.execute(
            select(AnnualTrainingPlanItem.id).where(
                AnnualTrainingPlanItem.plan_id == plan_id,
                AnnualTrainingPlanItem.is_deleted == False,  # noqa: E712
            )
        )
    ).scalars().all()
    if not item_ids:
        return []
    batches = (
        await session.execute(
            select(FactoryTrainingBatch)
            .where(
                FactoryTrainingBatch.is_deleted == False,  # noqa: E712
                FactoryTrainingBatch.plan_item_id.in_([str(i) for i in item_ids]),
            )
            .order_by(FactoryTrainingBatch.created_at)
        )
    ).scalars().all()
    if not batches:
        return []
    batch_by_id = {str(batch.id): batch for batch in batches}
    records = (
        await session.execute(
            select(FactoryTrainingDeptRecord)
            .where(
                FactoryTrainingDeptRecord.is_deleted == False,  # noqa: E712
                FactoryTrainingDeptRecord.batch_id.in_(batch_by_id),
                FactoryTrainingDeptRecord.status == "待转训",
            )
            .order_by(FactoryTrainingDeptRecord.created_at)
        )
    ).scalars().all()

    contents_by_dept: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        batch = batch_by_id.get(record.batch_id)
        if batch is None:
            continue
        contents_by_dept.setdefault(record.department, []).append({
            "batch_id": str(batch.id),
            "subject": batch.subject,
            "level1_date": batch.level1_date.isoformat() if batch.level1_date else None,
            "training_date": record.training_date.isoformat() if record.training_date else None,
            "trainers": trainer_names_of(record),
        })
    admins_by_dept = await load_training_admins(session)
    return [
        {
            "department": department,
            "admins": admins_by_dept.get(department, []),
            "contents": contents_by_dept[department],
        }
        for department in sort_training_departments(contents_by_dept)
    ]


def _format_content(content: dict[str, Any]) -> str:
    """一条待转训内容的写法：主题（一级培训日期，转训人；已定转训日期的带出来）。"""
    parts = []
    if content["level1_date"]:
        parts.append(f"一级培训 {content['level1_date']}")
    if content["trainers"]:
        parts.append(f"转训人：{'、'.join(content['trainers'])}")
    if content["training_date"]:
        parts.append(f"已定 {content['training_date']} 转训")
    detail = f"（{'，'.join(parts)}）" if parts else ""
    return f"{content['subject']}{detail}"


def build_cascade_card(
    tasks: list[dict[str, Any]], admin_name: str, link: str | None
) -> dict[str, Any]:
    """给一位培训管理员的飞书卡片：他负责的各部门待转训内容，按部门分段。"""
    sections = [
        f"**{task['department']}**\n"
        + "\n".join(f"{i}. {_format_content(c)}" for i, c in enumerate(task["contents"], 1))
        for task in tasks
    ]
    text = (
        f"**培训管理员**：{admin_name}\n"
        "以下厂级培训已开展一级培训，请安排所负责部门的二级转训：\n\n"
        + "\n\n".join(sections)
        + "\n\n请在系统的年度培训计划厂级板块登记转训日期与参训人员，生成转训材料并写入培训台账。"
    )
    elements: list[dict[str, Any]] = [
        {"tag": "div", "text": {"tag": "lark_md", "content": text}},
    ]
    if link:
        elements.append({
            "tag": "action",
            "actions": [{
                "tag": "button",
                "text": {"tag": "plain_text", "content": "去登记转训"},
                "type": "primary",
                "url": link,
            }],
        })
    return {
        "header": {"title": {"tag": "plain_text", "content": CARD_TITLE}, "template": "orange"},
        "elements": elements,
    }


def _plan_link(plan_id: str) -> str | None:
    """卡片按钮深链：直达这份年度计划的厂级板块（进入后按数据范围只看到授权部门）。"""
    from app.core.config import get_settings

    frontend_url = (get_settings().FRONTEND_URL or "").rstrip("/")
    return f"{frontend_url}/hr/training/annual-plan?id={plan_id}" if frontend_url else None


async def _tasks_by_admin(
    session: AsyncSession, plan_id: str
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """任务按培训管理员归并：返回 (全部任务, {培训管理员姓名: [他负责部门的任务]})。"""
    tasks = await collect_cascade_tasks(session, plan_id)
    by_admin: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        for name in task["admins"]:
            by_admin.setdefault(name, []).append(task)
    return tasks, by_admin


async def preview_cascade_notify(session: AsyncSession, plan_id: str) -> dict[str, Any]:
    """发送前的确认清单：各部门的待转训内容、培训管理员，以及每个人能不能在飞书找到。"""
    from app.modules.hr.feishu_review_service import _lookup_open_id

    tasks = await collect_cascade_tasks(session, plan_id)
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
        "departments": departments,
        "content_count": sum(len(task["contents"]) for task in tasks),
        "no_admin_departments": [t["department"] for t in tasks if not t["admins"]],
    }


async def send_cascade_notify(session: AsyncSession, plan_id: str) -> dict[str, Any]:
    """给每位培训管理员发一条飞书卡片，返回谁收到了、哪些部门和人没发出去。"""
    from app.modules.hr.feishu_review_service import _lookup_open_id, _send_card

    tasks, by_admin = await _tasks_by_admin(session, plan_id)
    if not tasks:
        raise AppException(
            status_code=422,
            message="这份年度计划下没有待转训的培训内容：先在明细行点「执行」发起培训",
        )
    link = _plan_link(plan_id)
    notified: set[str] = set()
    unreachable: set[str] = set()
    failed: set[str] = set()

    async def send_one(name: str) -> None:
        try:
            open_id = await _lookup_open_id(name)
            if not open_id:
                unreachable.add(name)
                return
            if await _send_card(open_id, build_cascade_card(by_admin[name], name, link)):
                notified.add(name)
            else:
                failed.add(name)
        except Exception:  # 一个人发送失败不影响其他人
            logger.exception("转训通知发送失败: plan_id=%s admin=%s", plan_id, name)
            failed.add(name)

    # 并发发送，避免人多时串行等待
    await asyncio.gather(*(send_one(name) for name in by_admin))
    return {
        "department_count": len(tasks),
        "content_count": sum(len(task["contents"]) for task in tasks),
        "notified": sorted(notified),
        "no_admin_departments": [t["department"] for t in tasks if not t["admins"]],
        "unreachable_admins": sorted(unreachable),
        "failed_admins": sorted(failed),
    }
