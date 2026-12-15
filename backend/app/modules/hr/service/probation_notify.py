"""试用期转正通知：给待转正员工推送「请发起转正申请」提醒卡片，及员工飞书账号解析。

转正申请与审批都在飞书里办，平台不再承载试用期审批流程，这里只保留通知这一条链路：
HR 在员工档案点「通知发起转正」→ 本模块发卡。员工 open_id 的解析同时供每日转正
提醒任务（probation_scheduled）使用。
"""

import logging
import time
from typing import Any

from app.modules.hr.models import Employee

logger = logging.getLogger(__name__)


# 主应用通讯录的进程内缓存（工号→open_id / 姓名→[open_id]），1 小时过期
_CONTACT_DIR_TTL_SECONDS = 3600
_contact_dir_cache: dict[str, Any] = {"at": 0.0, "by_no": {}, "by_name": {}}


async def _feishu_contact_directory() -> tuple[dict[str, str], dict[str, list[str]]]:
    """主应用通讯录（缓存 1 小时）。可见范围由飞书后台的通讯录权限决定，读失败按空处理。"""
    now = time.monotonic()
    cache = _contact_dir_cache
    if cache["by_no"] and now - cache["at"] < _CONTACT_DIR_TTL_SECONDS:
        return cache["by_no"], cache["by_name"]
    try:
        from app.platform.integrations.feishu.contact import get_all_users

        users = await get_all_users()
    except Exception:  # noqa: BLE001 — 通讯录兜底失败不能拖垮提醒/通知
        logger.warning("读取飞书通讯录失败，跳过通讯录兜底", exc_info=True)
        return {}, {}
    by_no: dict[str, str] = {}
    by_name: dict[str, list[str]] = {}
    for u in users:
        open_id = u.get("open_id") or ""
        if not open_id:
            continue
        number = (u.get("employee_no") or "").strip()
        if number:
            by_no[number] = open_id
        by_name.setdefault((u.get("name") or "").strip(), []).append(open_id)
    cache.update(at=now, by_no=by_no, by_name=by_name)
    return by_no, by_name


async def resolve_employee_open_id(employee: Employee) -> str | None:
    """员工本人 open_id，三级回落：档案登记值 → 平台登录用户（同名唯一）→ 主应用通讯录。

    一线员工入职即有飞书账号，但档案的 feishu_open_id 只从员工信息表「员工账号」列同步，
    那列没填就一直是空（2026-12 实测 1286 条全空），提醒和通知都发不到人。
    通讯录兜底按工号优先、姓名唯一次之；通讯录与发卡片同为主应用，open_id 同域。
    """
    if employee.feishu_open_id:
        return employee.feishu_open_id
    from app.modules.hr.feishu_review_service import _lookup_open_id

    found = await _lookup_open_id(employee.name)
    if found:
        return found
    by_no, by_name = await _feishu_contact_directory()
    if employee.employee_number and employee.employee_number in by_no:
        return by_no[employee.employee_number]
    hits = by_name.get((employee.name or "").strip()) or []
    return hits[0] if len(hits) == 1 else None


async def notify_start_regularization(employee: Employee) -> str | None:
    """推送转正发起通知卡片给员工本人：请其在飞书发起转正申请。返回失败原因（None=成功）。

    员工 open_id 按「档案登记 → 同名平台用户 → 主应用通讯录」解析：入职即有飞书账号，
    但档案的 feishu_open_id 依赖员工信息表「员工账号」列，那列没填时靠后两级兜底。
    """
    open_id = await resolve_employee_open_id(employee)
    if not open_id:
        return (
            f"未找到 {employee.name} 的飞书账号，无法推送通知"
            "（需员工信息表「员工账号」列已填，或平台主应用的通讯录可见范围包含该员工）"
        )
    from app.platform.integrations.feishu.notification import send_user_card

    card = {
        "schema": "2.0",
        "header": {"title": {"tag": "plain_text", "content": "试用期转正申请提醒"}, "template": "blue"},
        "body": {"elements": [
            {"tag": "markdown", "content": (
                f"**{employee.name}**，你的试用期即将到期，请及时发起转正申请：\n\n"
                "在**飞书工作台 → 审批 → 发起申请**，搜索「试用期员工转正申请」发起，"
                "填写个人总结后提交。"
            )},
        ]},
    }
    try:
        await send_user_card(open_id, card=card)
        logger.info("转正发起通知已推送: %s(%s)", employee.name, employee.employee_number)
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("转正发起通知推送失败: %s → %s", employee.employee_number, exc)
        return f"通知推送失败：{exc}"
