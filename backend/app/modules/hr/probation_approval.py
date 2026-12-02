"""员工飞书原生发起转正申请 → 平台事件接入（2026-12 改造）。

员工在飞书「试用期员工转正申请审批流程」本人发起（表单带姓名/部门/职务/
安全考试情况 + 个人总结），平台订阅 approval_instance / approval_task 事件：

- 识别发起：按发起人 open_id 匹配员工档案 → 建 ProbationReview（source=feishu，
  实例码落库，状态=飞书审批中）→ 读实例表单回写个人总结与安全考试情况 →
  重点岗位且平台无合格记录时推 HR 跟进提醒（不硬拦，飞书流程照常走）。
- 部门经理节点：approval_task 事件识别「部门经理审批」节点开始 → 私发
  「是否延长试用期」并行补充卡片（不阻塞飞书审批，选择结果回传 HR 与系统）。
- 办结：APPROVED 且无延长建议 → 自动生效（复用平台生效执行器：
  员工性质→正式、状态→在职、到期日定格、培训名单跟随同步）；
  有延长建议 → 状态=建议延长待HR处理，通知 HR；
  REJECTED → 记录未通过；CANCELED/DELETED → 已取消。
- 15 分钟轮询兜底：飞书事件偶发丢失时按实例码查状态回写（与离职审批同模式）。
"""

import logging
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import probation_config, probation_service
from app.modules.hr.models import (
    Employee,
    ProbationReview,
    SystemSetting,
)
from app.modules.hr.probation_service import (
    STATUS_CANCELLED,
    STATUS_EFFECTIVE,
    STATUS_EXTEND_PENDING,
    STATUS_FEISHU_PENDING,
    STATUS_REJECTED,
    _effectuate_employee,
    has_passed_safety_exam,
)

logger = logging.getLogger(__name__)

# 卡片 action 与提醒接收人 KV（与试用期提醒任务同口径）
CARD_ACTION_EXTEND = "probation_extend_submit"
KEY_REMINDER_OPEN_IDS = "probation_reminder.open_ids"

# 审批定义里「部门经理」节点名（approval_task 事件按节点名匹配）
DEPT_MANAGER_NODE_MARK = "部门经理"


# ═══════════════════════════════════════════════════════════════
# 注册
# ═══════════════════════════════════════════════════════════════

def register_feishu_callbacks() -> None:
    from app.platform.integrations.feishu.event_handler import (
        register_approval_event_handler,
        register_card_action_handler,
    )

    register_approval_event_handler(handle_approval_event)
    register_card_action_handler(CARD_ACTION_EXTEND, handle_extend_submit)


# ═══════════════════════════════════════════════════════════════
# 事件入口
# ═══════════════════════════════════════════════════════════════

async def handle_approval_event(payload: dict[str, Any], event_type: str) -> None:
    """approval_instance / approval_task 事件广播入口：按 approval_code 过滤归属。"""
    configured = probation_config.approval_code()
    if not configured or payload.get("approval_code") != configured:
        return
    from app.core.database import async_session_factory

    try:
        async with async_session_factory() as db:
            if event_type == "approval_instance":
                await _handle_instance_event(db, payload)
            elif event_type == "approval_task":
                await _handle_task_event(db, payload)
            await db.commit()
    except Exception:
        logger.exception(
            "转正审批事件处理失败: type=%s instance=%s",
            event_type, payload.get("instance_code"),
        )


async def _find_employee_by_open_id(db: AsyncSession, open_id: str) -> Employee | None:
    """按飞书 open_id 找员工档案（档案同步写入；兜底 identity 用户 → 工号）。"""
    employee = (await db.execute(
        select(Employee).where(
            Employee.feishu_open_id == open_id,
            Employee.is_deleted.is_(False),
        )
    )).scalars().first()
    if employee is not None:
        return employee
    from app.platform.identity.models import User

    user = (await db.execute(
        select(User).where(User.feishu_open_id == open_id, User.is_deleted.is_(False))
    )).scalars().first()
    if user is not None and user.employee_no:
        return (await db.execute(
            select(Employee).where(
                Employee.employee_number == user.employee_no,
                Employee.is_deleted.is_(False),
            )
        )).scalars().first()
    return None


async def _find_review(db: AsyncSession, instance_code: str) -> ProbationReview | None:
    return (await db.execute(
        select(ProbationReview).where(
            ProbationReview.feishu_instance_code == instance_code,
            ProbationReview.is_deleted.is_(False),
        )
    )).scalars().first()


async def _ensure_review(db: AsyncSession, payload: dict[str, Any]) -> ProbationReview | None:
    """识别发起：按实例码建/取飞书来源的评估记录（同一实例事件重复到达幂等）。"""
    instance_code = payload.get("instance_code") or ""
    if not instance_code:
        return None
    review = await _find_review(db, instance_code)
    if review is not None:
        return review
    open_id = payload.get("open_id") or ""
    employee = await _find_employee_by_open_id(db, open_id) if open_id else None
    if employee is None:
        logger.warning("转正审批发起人无法匹配员工档案: open_id=%s instance=%s", open_id, instance_code)
        return None
    # 同一员工已有进行中的飞书评估：直接关联（重复事件/重复发起的兜底）
    existing = (await db.execute(
        select(ProbationReview).where(
            ProbationReview.employee_id == employee.id,
            ProbationReview.source == "feishu",
            ProbationReview.status.in_((STATUS_FEISHU_PENDING, STATUS_EXTEND_PENDING)),
            ProbationReview.is_deleted.is_(False),
        )
    )).scalars().first()
    if existing is not None:
        existing.feishu_instance_code = instance_code
        logger.info("转正审批重复实例关联: %s(%s)", employee.name, instance_code)
        return existing
    review = ProbationReview(
        employee_id=employee.id,
        source="feishu",
        feishu_instance_code=instance_code,
        current_step=0,
        status=STATUS_FEISHU_PENDING,
        direct_manager_name=employee.direct_manager_name,
        direct_manager_open_id=None,
        hr_note="员工飞书原生发起转正申请",
    )
    db.add(review)
    await db.flush()
    logger.info("识别员工飞书转正申请: %s(%s) instance=%s", employee.name, employee.employee_number, instance_code)
    await _readback_form(db, review, employee)
    return review


async def _handle_instance_event(db: AsyncSession, payload: dict[str, Any]) -> None:
    """实例状态事件：PENDING 首次=识别发起；APPROVED/REJECTED/CANCELED=办结。"""
    status = payload.get("status")
    review = await _ensure_review(db, payload)
    if review is None:
        return
    if status == "APPROVED":
        if review.status in (STATUS_FEISHU_PENDING, STATUS_EXTEND_PENDING):
            await _effectuate(db, review)
    elif status == "REJECTED":
        if review.status == STATUS_FEISHU_PENDING:
            review.status = STATUS_REJECTED
            review.hr_note = "飞书审批被驳回"
            logger.info("转正审批被驳回: %s", review.feishu_instance_code)
    elif status in ("CANCELED", "DELETED"):
        if review.status == STATUS_FEISHU_PENDING:
            review.status = STATUS_CANCELLED
            logger.info("转正审批已撤销: %s", review.feishu_instance_code)


async def _effectuate(db: AsyncSession, review: ProbationReview) -> None:
    """办结生效：复用平台生效执行器；部门经理建议延长时转为待 HR 处理。"""
    employee = (await db.execute(
        select(Employee).where(
            Employee.id == review.employee_id, Employee.is_deleted.is_(False),
        )
    )).scalars().first()
    if employee is None:
        logger.error("转正生效失败：员工档案不存在 review=%s", review.id)
        return
    if review.extend_requested:
        review.status = STATUS_EXTEND_PENDING
        review.hr_note = "飞书审批已通过，但部门经理建议延长试用期，待 HR 处理"
        await _notify_hr(db, review, employee, extend=True)
        logger.info("转正审批通过但有延长建议，转人工: %s(%s)", employee.name, review.feishu_instance_code)
        return
    review.conclusion = "通过"
    extended_to = await _effectuate_employee(db, review, employee)
    review.status = STATUS_EFFECTIVE
    review.reviewed_by = "飞书审批自动生效"
    review.reviewed_at = datetime.now(UTC)
    logger.info(
        "转正自动生效: %s(%s) 状态→正式 到期日=%s",
        employee.name, employee.employee_number,
        employee.probation_end_date.isoformat() if employee.probation_end_date else "未定格",
    )
    if extended_to:
        review.proposed_probation_end = extended_to


async def _readback_form(db: AsyncSession, review: ProbationReview, employee: Employee) -> None:
    """读实例表单回写员工总结与安全考试情况（失败不阻塞，下次事件再试）。"""
    instance_code = review.feishu_instance_code
    if not instance_code:
        return
    try:
        from app.modules.hr.approval_credentials import approval_credentials
        from app.platform.integrations.feishu.approval import get_instance

        app_id, app_secret = approval_credentials()
        detail = await get_instance(instance_code, app_id=app_id, app_secret=app_secret)
    except Exception as exc:  # noqa: BLE001
        logger.warning("转正审批表单回读失败（不阻塞）: %s → %s", instance_code, exc)
        return
    form_values = _flatten_form(detail or {})
    summary = (form_values.get("试用期员工个人总结") or "").strip()
    if summary:
        review.employee_summary = summary[:2000]
    safety = (form_values.get("安全考试情况") or "").strip()
    if safety:
        review.safety_exam_note = safety[:256]
    # 重点岗位跟进：平台无合格记录但表单里写了考试情况时，提醒 HR 核对录入
    if employee.is_key_position and not await has_passed_safety_exam(db, employee.id):
        await _notify_hr(db, review, employee, safety_gap=bool(safety))


def _flatten_form(detail: dict[str, Any]) -> dict[str, str]:
    """实例表单值扁平化：顶层控件 + fieldList/mutableGroup 子控件（按控件名）。"""
    values: dict[str, str] = {}
    for widget in detail.get("form") or []:
        if not isinstance(widget, dict):
            continue
        for w in [widget, *([c for c in widget.get("children") or [] if isinstance(c, dict)])]:
            name = w.get("name") or ""
            value = w.get("value")
            if isinstance(value, list) and value and isinstance(value[0], dict):
                # 明细多行：只取第一行，子控件名 → 值
                for k, v in value[0].items():
                    values[k] = str(v) if v is not None else ""
                continue
            if name and value is not None:
                values[name] = str(value)
    return values


# ═══════════════════════════════════════════════════════════════
# 部门经理节点 → 延长试用期并行卡片
# ═══════════════════════════════════════════════════════════════

async def _handle_task_event(db: AsyncSession, payload: dict[str, Any]) -> None:
    """approval_task 事件：同步当前节点名到评估记录；「部门经理审批」节点开始
    时私发延长建议卡片（并行补充，不阻塞飞书审批）。"""
    node_name = payload.get("node_name") or ""
    review = await _ensure_review(db, payload)
    if review is None:
        return
    if node_name and review.status == STATUS_FEISHU_PENDING:
        review.current_node = node_name[:64]
    if DEPT_MANAGER_NODE_MARK not in node_name:
        return
    if review.status != STATUS_FEISHU_PENDING or review.extend_card_sent:
        return
    approver_open_id = payload.get("open_id") or payload.get("user_id") or ""
    if not approver_open_id:
        return
    employee = (await db.execute(
        select(Employee).where(
            Employee.id == review.employee_id, Employee.is_deleted.is_(False),
        )
    )).scalars().first()
    if employee is None:
        return
    from app.platform.integrations.feishu.notification import send_user_card

    card = {
        "schema": "2.0",
        "header": {"title": {"tag": "plain_text", "content": "试用期延长建议（补充，不阻塞审批）"}, "template": "orange"},
        "body": {"elements": [
            {"tag": "markdown", "content": (
                f"**{employee.name}**（{employee.department} · {employee.position}）的转正申请正在飞书审批中。\n\n"
                "如认为需要**延长试用期**，请填写建议延长至的日期后提交；"
                "结果会同步给 HR 与系统（不影响你在飞书审批里的操作）。"
            )},
            {"tag": "form", "name": "probation_extend_form", "elements": [
                {
                    "tag": "input", "name": "extend_to", "label": {"tag": "plain_text", "content": "建议延长至（格式 2027-03-15）"},
                    "required": False, "max_length": 32,
                },
                {
                    "tag": "button", "action_type": "form_submit", "name": "submit",
                    "text": {"tag": "lark_md", "content": "**提交延长建议**"}, "type": "primary",
                    "value": {"action": CARD_ACTION_EXTEND, "review_id": str(review.id)},
                },
            ]},
        ]},
    }
    try:
        await send_user_card(approver_open_id, card=card)
        review.extend_card_sent = True
        logger.info("延长建议卡片已发送: %s(%s)", employee.name, review.feishu_instance_code)
    except Exception as exc:  # noqa: BLE001
        logger.warning("延长建议卡片发送失败: %s → %s", review.feishu_instance_code, exc)


async def handle_extend_submit(payload: dict[str, Any], user_id: str) -> dict[str, Any] | None:
    """延长卡片回调：记录建议并通知 HR（不阻塞飞书审批）。"""
    review_id = payload.get("review_id") or ""
    form_value = payload.get("form_value") or {}
    extend_to_raw = str(form_value.get("extend_to") or "").strip()
    from app.core.database import async_session_factory

    async with async_session_factory() as db:
        review = (await db.execute(
            select(ProbationReview).where(
                ProbationReview.id == UUID(review_id), ProbationReview.is_deleted.is_(False),
            )
        )).scalars().first() if review_id else None
        if review is None:
            return {"toast": {"type": "error", "content": "评估记录不存在或已结束"}}
        extend_to: date | None = None
        if extend_to_raw:
            try:
                extend_to = date.fromisoformat(extend_to_raw)
            except ValueError:
                return {"toast": {"type": "error", "content": "日期格式应为 YYYY-MM-DD，如 2027-03-15"}}
        review.extend_requested = True
        review.extend_to = extend_to
        review.extend_at = datetime.now(UTC)
        # 建议人取部门配置的部门经理姓名（approval_task 事件不落审批人姓名）
        employee = (await db.execute(
            select(Employee).where(Employee.id == review.employee_id)
        )).scalars().first()
        if employee is not None:
            dept_manager_name, _leader = await probation_service._resolve_department_approvers(db, employee)
            review.extend_by = dept_manager_name or employee.direct_manager_name
        await db.commit()
        if employee:
            await _notify_hr(db, review, employee, extend=True)
        return {"toast": {"type": "success", "content": "延长建议已提交给 HR（不阻塞飞书审批）"}}


# ═══════════════════════════════════════════════════════════════
# HR 通知
# ═══════════════════════════════════════════════════════════════

async def _notify_hr(
    db: AsyncSession, review: ProbationReview, employee: Employee, *,
    extend: bool = False, safety_gap: bool = False,
) -> None:
    """推卡片给试用期提醒接收人（hr.system_settings: probation_reminder.open_ids）。"""
    receivers = await _reminder_receivers(db)
    if not receivers:
        return
    if extend:
        body = (
            f"**{employee.name}** 的转正申请飞书审批已通过，部门经理建议延长试用期"
            f"{('至 ' + review.extend_to.isoformat()) if review.extend_to else ''}，请 HR 处理。"
        )
    else:
        body = (
            f"**{employee.name}**（重点岗位）的转正申请已识别。平台尚无其安全考试合格记录，"
            f"飞书表单安全考试情况：{review.safety_exam_note or '未填写'}。请跟进核对并录入考试结果。"
        )
    from app.platform.integrations.feishu.notification import send_user_card

    card = {
        "schema": "2.0",
        "header": {"title": {"tag": "plain_text", "content": "转正跟进提醒"}, "template": "orange"},
        "body": {"elements": [{"tag": "markdown", "content": body}]},
    }
    for open_id in receivers:
        try:
            await send_user_card(open_id, card=card)
        except Exception:  # noqa: BLE001
            logger.warning("转正跟进提醒发送失败: open_id=%s", open_id, exc_info=True)


async def _reminder_receivers(db: AsyncSession) -> list[str]:
    row = (await db.execute(
        select(SystemSetting.value).where(
            SystemSetting.key == KEY_REMINDER_OPEN_IDS,
            SystemSetting.is_deleted.is_(False),
        )
    )).scalar_one_or_none()
    return [x.strip() for x in (row or "").split(",") if x.strip()]


# ═══════════════════════════════════════════════════════════════
# 15 分钟轮询兜底
# ═══════════════════════════════════════════════════════════════

async def sync_pending_reviews() -> dict[str, int]:
    """轮询兜底：飞书事件偶发丢失时按实例码查状态回写（与离职审批同模式）。"""
    from app.core.database import async_session_factory
    from app.modules.hr.approval_credentials import approval_credentials
    from app.platform.integrations.feishu.approval import get_instance

    stats = {"effective": 0, "rejected": 0, "cancelled": 0}
    configured = probation_config.approval_code()
    if not configured:
        return stats
    async with async_session_factory() as db:
        reviews = (await db.execute(
            select(ProbationReview).where(
                ProbationReview.source == "feishu",
                ProbationReview.status.in_((STATUS_FEISHU_PENDING, STATUS_EXTEND_PENDING)),
                ProbationReview.feishu_instance_code.is_not(None),
                ProbationReview.is_deleted.is_(False),
            )
        )).scalars().all()
        if not reviews:
            return stats
        app_id, app_secret = approval_credentials()
        for review in reviews:
            try:
                detail = await get_instance(review.feishu_instance_code or "", app_id=app_id, app_secret=app_secret)
                status = (detail or {}).get("status")
                if status == "APPROVED":
                    if review.status == STATUS_FEISHU_PENDING:
                        await _effectuate(db, review)
                        stats["effective"] += 1
                elif status == "REJECTED":
                    if review.status == STATUS_FEISHU_PENDING:
                        review.status = STATUS_REJECTED
                        stats["rejected"] += 1
                elif status in ("CANCELED", "DELETED"):
                    if review.status == STATUS_FEISHU_PENDING:
                        review.status = STATUS_CANCELLED
                        stats["cancelled"] += 1
            except Exception:  # noqa: BLE001
                logger.warning("转正审批轮询单条失败（下轮重试）: %s", review.feishu_instance_code)
                continue
        await db.commit()
    return stats


# ═══════════════════════════════════════════════════════════════
# HR 推送「请发起转正申请」通知给待转正员工
# ═══════════════════════════════════════════════════════════════

def feishu_instance_url(instance_code: str | None) -> str | None:
    """飞书审批实例跳转链接（系统内嵌审批入口：点击打开飞书审批单操作）。"""
    if not instance_code:
        return None
    return f"https://applink.feishu.cn/client/approval/open?instanceId={instance_code}"


async def notify_start_regularization(db: AsyncSession, employee: Employee) -> str | None:
    """推送转正发起通知卡片给员工本人：请其在飞书发起转正申请。返回失败原因（None=成功）。"""
    open_id = employee.feishu_open_id
    if not open_id:
        return "该员工档案未登记飞书账号，无法推送通知"
    from app.platform.integrations.feishu.notification import send_user_card

    card = {
        "schema": "2.0",
        "header": {"title": {"tag": "plain_text", "content": "试用期转正申请提醒"}, "template": "blue"},
        "body": {"elements": [
            {"tag": "markdown", "content": (
                f"**{employee.name}**，你的试用期即将到期，请及时发起转正申请：\n\n"
                "在**飞书工作台 → 审批 → 发起申请**，搜索「试用期员工转正申请」发起，"
                "填写个人总结后提交。审批进度可在公司人事系统查看。"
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
