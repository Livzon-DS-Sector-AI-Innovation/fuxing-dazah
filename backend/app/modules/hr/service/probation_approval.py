"""员工飞书原生发起转正申请 → 平台事件接入（2026-12 改造）。

员工在飞书「试用期员工转正申请审批流程」本人发起（表单带姓名/部门/职务/
安全考试情况 + 个人总结），平台订阅 approval_instance / approval_task 事件：

- 识别发起：按发起人 open_id 匹配员工档案 → 建 ProbationReview（source=feishu，
  实例码落库，状态=飞书审批中）→ 读实例表单回写个人总结与安全考试情况 →
  重点岗位且平台无合格记录时推 HR 跟进提醒（不硬拦，飞书流程照常走）。
- 部门经理节点：approval_task 事件识别「部门经理审批」节点开始 → 私发
  「评估意见」卡片（并行补充，不阻塞飞书审批）：结论（同意转正/建议延长）+
  评估意见 + 建议延长至。意见回传后归入员工档案，供转正管理面板与档案页查看。
- 办结：APPROVED 且无延长建议 → 自动生效（复用平台生效执行器：
  员工性质→正式、状态→在职、到期日定格、培训名单跟随同步）；
  有延长建议 → 状态=建议延长待HR处理，通知 HR（HR 在面板选「按建议延长」或「按通过生效」）；
  REJECTED → 记录未通过；CANCELED/DELETED → 已取消。
- 15 分钟轮询兜底：飞书事件偶发丢失时按实例码查状态回写（与离职审批同模式）。
"""

import logging
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import probation_config
from app.modules.hr.models import (
    Employee,
    ProbationReview,
    SystemSetting,
)
from app.modules.hr.service import probation as probation_service
from app.modules.hr.service.probation import (
    CONCLUSION_AGREE,
    CONCLUSION_EXTEND,
    STATUS_CANCELLED,
    STATUS_EFFECTIVE,
    STATUS_EXTEND_PENDING,
    STATUS_FEISHU_PENDING,
    STATUS_REJECTED,
    _effectuate_employee,
    has_passed_safety_exam,
    resolve_employee_open_id,
)

logger = logging.getLogger(__name__)

# 卡片 action 与提醒接收人 KV（与试用期提醒任务同口径）
# action 名沿用 probation_extend_submit：功能上线前已发出去的旧卡片按钮带的就是这个名字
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


async def _find_employee_for_instance(
    db: AsyncSession, event_open_id: str, instance_code: str,
) -> Employee | None:
    """发起人 → 员工档案：先按事件里的 open_id 找，找不到再读实例详情按发起人 open_id 找。

    事件走主应用长连接、实例接口走 HR 应用，两边的 open_id 不同域。员工档案的
    feishu_open_id 属于哪个域，取决于它是被哪个应用写进来的（「员工账号」列由员工
    同步的 HR 应用读入；通讯录兜底解析出来的则属主应用），所以两边各试一次。
    """
    employee = await _find_employee_by_open_id(db, event_open_id) if event_open_id else None
    if employee is not None or not instance_code:
        return employee
    try:
        from app.modules.hr.approval_credentials import approval_credentials
        from app.platform.integrations.feishu.approval import get_instance

        app_id, app_secret = approval_credentials()
        detail = await get_instance(instance_code, app_id=app_id, app_secret=app_secret) or {}
    except Exception as exc:  # noqa: BLE001 — 兜底匹配失败只影响这一条事件的识别
        logger.warning("转正审批发起人兜底匹配失败（读实例详情）: %s → %s", instance_code, exc)
        return None
    instance_open_id = detail.get("open_id") or ""
    if not instance_open_id or instance_open_id == event_open_id:
        return None
    return await _find_employee_by_open_id(db, instance_open_id)


async def _ensure_review(db: AsyncSession, payload: dict[str, Any]) -> ProbationReview | None:
    """识别发起：按实例码建/取飞书来源的评估记录（同一实例事件重复到达幂等）。"""
    instance_code = payload.get("instance_code") or ""
    if not instance_code:
        return None
    review = await _find_review(db, instance_code)
    if review is not None:
        return review
    open_id = payload.get("open_id") or ""
    employee = await _find_employee_for_instance(db, open_id, instance_code)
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
    """读实例表单回写员工总结与安全考试情况（失败不阻塞，下次事件再试）。

    「安全考试情况」是关联外部选项的单选控件，实例里拿到的可能是选项 ID 而不是
    文字，这里原样留档；HR 跟进提醒不引用它，只提示去飞书表单核对。
    """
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
    child_names = await _child_widget_names(probation_config.approval_code())
    form_values = _flatten_form(detail or {}, child_names)
    summary = (form_values.get("试用期员工个人总结") or "").strip()
    if summary:
        review.employee_summary = summary[:2000]
    safety = (form_values.get("安全考试情况") or "").strip()
    if safety:
        review.safety_exam_note = safety[:256]
    # 重点岗位跟进：平台无合格记录时提醒 HR 核对（是否合格以飞书审批关联的成绩为准）
    if employee.is_key_position and not await has_passed_safety_exam(db, employee.id):
        await _notify_hr(db, review, employee, safety=True)


# 审批定义里子控件 ID → 名称的进程内缓存（飞书表单改版后最迟 1 小时生效）
_CHILD_NAME_TTL_SECONDS = 3600
_child_name_cache: dict[str, dict[str, str]] = {}
_child_name_fetched_at: dict[str, float] = {}


async def _child_widget_names(approval_code: str) -> dict[str, str]:
    """审批定义里明细/引用多维表格的子控件 ID → 名称。

    实例表单的子控件值可能以控件 ID 作键，只有定义里才有 ID 与名称的对应关系。
    读不到定义时返回空表，解析结果仍以 ID 作键，不会报错。
    """
    import time

    if not approval_code:
        return {}
    now = time.monotonic()
    if approval_code in _child_name_cache and (
        now - _child_name_fetched_at.get(approval_code, 0.0) < _CHILD_NAME_TTL_SECONDS
    ):
        return _child_name_cache[approval_code]
    try:
        from app.modules.hr.approval_credentials import approval_credentials
        from app.platform.integrations.feishu.approval import get_approval_detail

        app_id, app_secret = approval_credentials()
        definition = await get_approval_detail(
            approval_code, app_id=app_id, app_secret=app_secret,
        )
    except Exception as exc:  # noqa: BLE001 — 拿不到定义只是子控件按 ID 取值
        logger.warning("读取转正审批定义失败（子控件按 ID 取值）: %s", exc)
        return {}
    names: dict[str, str] = {}
    for widget in definition.get("form") or []:
        if not isinstance(widget, dict):
            continue
        for child in widget.get("children") or []:
            if isinstance(child, dict) and child.get("id") and child.get("name"):
                names[child["id"]] = child["name"]
    _child_name_cache[approval_code] = names
    _child_name_fetched_at[approval_code] = now
    return names


def _to_text(value: Any) -> str:
    """子控件值 → 文本：标量原样，人员/选项等结构化值保留 JSON 文本。"""
    import json

    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _flatten_form(
    detail: dict[str, Any], child_names: dict[str, str] | None = None,
) -> dict[str, str]:
    """实例表单值扁平化：顶层控件 + 明细/引用多维表格子控件，统一按「控件名」取值。

    子控件取值有多种形状，都兼容（只取第一行）：
    - 官方文档的明细形状：value 是二维数组，每行是子控件对象列表
      [[{"id": "w1", "type": "radioV2", "value": "optX"}]]
    - 行内以子控件 ID 作键：[{"w1": "optX"}]——用 child_names 把 ID 换成名称
    - 行内以子控件名作键：[{"安全考试情况": "optX"}]
    - 整体是对象：{"安全考试情况": "optX"}
    """
    values: dict[str, str] = {}
    names = child_names or {}
    for widget in detail.get("form") or []:
        if not isinstance(widget, dict):
            continue
        children = [c for c in widget.get("children") or [] if isinstance(c, dict)]
        for w in [widget, *children]:
            name = w.get("name") or ""
            value = w.get("value")
            if isinstance(value, dict):
                # 控件名按 JSON 约定都是字符串，这里显式收窄供类型检查
                entries: list[tuple[str, Any]] = list(value.items())
                for key, raw in entries:
                    if key:
                        values[names.get(key, key)] = _to_text(raw)
                continue
            if isinstance(value, list) and value and isinstance(value[0], (dict, list)):
                row = value[0]
                if isinstance(row, dict):
                    cells: list[tuple[str, Any]] = list(row.items())
                else:
                    cells = [
                        ((c.get("name") or c.get("id")) or "", c.get("value"))
                        for c in row if isinstance(c, dict)
                    ]
                for key, raw in cells:
                    if key:
                        values[names.get(key, key)] = _to_text(raw)
                continue
            if name and value is not None:
                values[name] = _to_text(value)
    return values


# ═══════════════════════════════════════════════════════════════
# 部门经理节点 → 评估意见卡片（并行补充，不阻塞飞书审批）
# ═══════════════════════════════════════════════════════════════

# 回调里结论的合法取值：下拉选项值 + 输入框版本的可读文案
_CONCLUSION_ALIASES = {
    CONCLUSION_AGREE: CONCLUSION_AGREE, "同意转正": CONCLUSION_AGREE,
    CONCLUSION_EXTEND: CONCLUSION_EXTEND, "建议延长": CONCLUSION_EXTEND, "建议延长试用期": CONCLUSION_EXTEND,
}


def _opinion_card(review: ProbationReview, employee: Employee, *, with_select: bool) -> dict[str, Any]:
    """部门经理评估意见卡：结论（同意转正/建议延长）+ 评估意见 + 建议延长至。

    with_select=True 用下拉单选选结论（卡片 2.0 表单控件 select_static，本仓库此前
    没用过）；发送失败时调用方换 with_select=False 重试——结论改成按提示文字填写的
    输入框，和既有三级评估卡是同一套已验证的控件。
    """
    labels = probation_service.MANAGER_CONCLUSION_LABELS
    conclusion_element: dict[str, Any] = (
        {
            "tag": "select_static", "name": "conclusion", "required": True, "width": "fill",
            "placeholder": {"tag": "plain_text", "content": "评估结论（必选）"},
            "options": [
                {"text": {"tag": "plain_text", "content": labels[CONCLUSION_AGREE]}, "value": CONCLUSION_AGREE},
                {"text": {"tag": "plain_text", "content": labels[CONCLUSION_EXTEND]}, "value": CONCLUSION_EXTEND},
            ],
        } if with_select else {
            "tag": "input", "name": "conclusion", "required": True, "max_length": 16,
            "label": {"tag": "plain_text", "content": "评估结论 *"},
            "placeholder": {"tag": "plain_text", "content": "填：同意转正 / 建议延长"},
        }
    )
    return {
        "schema": "2.0",
        "header": {"title": {"tag": "plain_text", "content": "试用期转正评估意见（补充，不阻塞审批）"}, "template": "orange"},
        "body": {"elements": [
            {"tag": "markdown", "content": (
                f"**{employee.name}**（{employee.department} · {employee.position}）的转正申请正在飞书审批中。\n\n"
                "请填写对该员工的评估意见：会同步给 HR 并归入员工档案"
                "（不影响你在飞书审批里的操作）。"
            )},
            {"tag": "form", "name": "probation_opinion_form", "elements": [
                conclusion_element,
                {
                    "tag": "input", "name": "opinion", "label": {"tag": "plain_text", "content": "评估意见 *"},
                    "required": True, "max_length": 300,
                    "placeholder": {"tag": "plain_text", "content": "工作表现/出勤/协作等"},
                },
                {
                    "tag": "input", "name": "extend_to",
                    "label": {"tag": "plain_text", "content": "建议延长至（结论=建议延长时必填）"},
                    "required": False, "max_length": 32,
                    "placeholder": {"tag": "plain_text", "content": "格式 2027-03-15"},
                },
                {
                    "tag": "button", "action_type": "form_submit", "name": "submit",
                    "text": {"tag": "lark_md", "content": "**提交评估意见**"}, "type": "primary",
                    "value": {"action": CARD_ACTION_EXTEND, "review_id": str(review.id)},
                },
            ]},
        ]},
    }


async def _handle_task_event(db: AsyncSession, payload: dict[str, Any]) -> None:
    """approval_task 事件：同步当前节点名到评估记录；「部门经理审批」节点开始
    时私发评估意见卡片（并行补充，不阻塞飞书审批，每条评估只发一次）。"""
    node_name = payload.get("node_name") or ""
    review = await _ensure_review(db, payload)
    if review is None:
        return
    if node_name and review.status == STATUS_FEISHU_PENDING:
        review.current_node = node_name[:64]
    if DEPT_MANAGER_NODE_MARK not in node_name:
        return
    if (
        review.status != STATUS_FEISHU_PENDING
        or review.extend_card_sent or review.manager_opinion
    ):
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

    sent = False
    try:
        await send_user_card(approver_open_id, card=_opinion_card(review, employee, with_select=True))
        sent = True
    except Exception as exc:  # noqa: BLE001 — 控件不被客户端接受时退回输入框版本
        logger.warning(
            "评估意见卡片（下拉版）发送失败，改用输入框版本重试: %s → %s",
            review.feishu_instance_code, exc,
        )
    if not sent:
        try:
            await send_user_card(approver_open_id, card=_opinion_card(review, employee, with_select=False))
            sent = True
        except Exception as exc:  # noqa: BLE001
            logger.warning("评估意见卡片发送失败: %s → %s", review.feishu_instance_code, exc)
    if not sent:
        return
    review.extend_card_sent = True
    logger.info("评估意见卡片已发送: %s(%s)", employee.name, review.feishu_instance_code)


async def _submitter_name(db: AsyncSession, open_id: str, employee: Employee) -> str:
    """评估意见提交人姓名：平台登录用户 → 部门配置的部门经理 → 档案的直属上级。"""
    if open_id:
        from app.platform.identity.models import User

        user = (await db.execute(
            select(User.name).where(User.feishu_open_id == open_id, User.is_deleted.is_(False))
        )).scalars().first()
        if user:
            return user
    dept_manager_name, _leader = await probation_service._resolve_department_approvers(db, employee)
    return dept_manager_name or employee.direct_manager_name or "部门经理"


async def handle_extend_submit(payload: dict[str, Any], user_id: str) -> dict[str, Any] | None:
    """评估意见卡片回调：归档部门经理的评估意见，建议延长的同步 HR（不阻塞飞书审批）。"""
    # 平台分发卡片回调统一挂 _form_value / _open_id（见 event_handler），与其他回调一致
    form_value = payload.get("_form_value") or payload.get("form_value") or {}
    open_id = payload.get("_open_id") or ""
    review_id = payload.get("review_id") or ""
    from app.core.database import async_session_factory

    def toast(kind: str, content: str) -> dict[str, Any]:
        return {"toast": {"type": kind, "content": content}}

    try:
        review_uuid = UUID(review_id)
    except (ValueError, AttributeError):
        return toast("error", "卡片数据缺失，请联系人事")
    async with async_session_factory() as db:
        review = (await db.execute(
            select(ProbationReview).where(
                ProbationReview.id == review_uuid, ProbationReview.is_deleted.is_(False),
            )
        )).scalars().first()
        if review is None:
            return toast("error", "评估记录不存在或已结束")
        employee = (await db.execute(
            select(Employee).where(Employee.id == review.employee_id, Employee.is_deleted.is_(False))
        )).scalars().first()
        if employee is None:
            return toast("error", "员工档案不存在，请联系人事")

        # 身份校验 fail-closed：评估意见卡会发给部门经理（飞书审批部门经理节点的
        # 操作人），但卡片可被转发——任何拿到卡片的人都能以部门经理名义提交结论。
        # 提交人必须解析为该员工的部门经理/分管领导本人，解析不到/对不上都拒绝。
        if not open_id:
            return toast("error", "卡片数据缺失，无法确认提交人身份")
        from app.modules.hr.service import probation as probation_service

        dept_manager_name, leader_name = await probation_service._resolve_department_approvers(db, employee)
        expected_names = {
            n for n in (dept_manager_name, leader_name, review.dept_manager_name)
            if n
        }
        submitter_ok = False
        for name in expected_names:
            expected_open_id = await probation_service._resolve_open_id_by_name(name)
            if expected_open_id and open_id == expected_open_id:
                submitter_ok = True
                break
        if not submitter_ok:
            logger.warning(
                "评估意见卡提交人身份校验失败: review=%s 提交人=%s 预期=%s",
                review.id, open_id, "、".join(sorted(expected_names)) or "（未配置）",
            )
            return toast("error", "请使用收到本环节卡片的部门经理飞书账号提交（他人代交请联系人事）")

        conclusion_raw = str(form_value.get("conclusion") or "").strip()
        conclusion = _CONCLUSION_ALIASES.get(conclusion_raw)
        # 升级前发出的旧「延长建议」卡只有日期栏，没有结论和意见：填了日期即视为建议延长
        legacy_card = "opinion" not in form_value and not conclusion_raw
        if conclusion is None:
            if legacy_card and str(form_value.get("extend_to") or "").strip():
                conclusion = CONCLUSION_EXTEND
            else:
                return toast("error", "请选择评估结论：同意转正 / 建议延长试用期")
        opinion = str(form_value.get("opinion") or "").strip()
        if not opinion:
            if not legacy_card:
                return toast("error", "请填写评估意见")
            opinion = "建议延长试用期（旧版延长建议卡提交，未填评估意见）"
        if review.manager_opinion:
            return toast(
                "error",
                f"{employee.name} 的评估意见已由 {review.extend_by or '部门经理'} 提交，无需重复提交",
            )

        extend_to: date | None = None
        if conclusion == CONCLUSION_EXTEND:
            raw = str(form_value.get("extend_to") or "").strip()[:10]
            try:
                extend_to = date.fromisoformat(raw)
            except ValueError:
                return toast("error", "建议延长时请填写日期（格式 2027-03-15）")
            current_end = employee.computed_probation_end
            if current_end and extend_to <= current_end:
                return toast("error", f"建议延长至的日期需晚于当前转正到期日 {current_end}")

        # 审批未办结：结论影响后续处理（建议延长 → 办结后转 HR）；已办结：只归档意见
        in_flight = review.status in (STATUS_FEISHU_PENDING, STATUS_EXTEND_PENDING)
        if in_flight:
            review.extend_requested = conclusion == CONCLUSION_EXTEND
            review.extend_to = extend_to
        review.manager_conclusion = conclusion
        review.manager_opinion = opinion[:2000]
        review.manager_open_id = open_id or None
        review.extend_at = datetime.now(UTC)
        review.extend_by = await _submitter_name(db, open_id, employee)
        await db.commit()

        if in_flight and conclusion == CONCLUSION_EXTEND:
            await _notify_hr(db, review, employee, extend=True)
        if not in_flight:
            return toast("info", "审批已办结，评估意见已归档（不再影响处理结果）")
        return toast("success", "评估意见已提交并归档" + ("，延长建议已同步人事" if extend_to else ""))


# ═══════════════════════════════════════════════════════════════
# HR 通知
# ═══════════════════════════════════════════════════════════════

async def _notify_hr(
    db: AsyncSession, review: ProbationReview, employee: Employee, *,
    extend: bool = False, safety: bool = False,
) -> None:
    """推卡片给试用期提醒接收人（hr.system_settings: probation_reminder.open_ids）。

    extend：部门经理建议延长试用期（审批办结后待 HR 选「按建议延长」或「按通过生效」）；
    safety：重点岗位员工已发起转正，平台尚无安全考试合格记录，提示 HR 核对。
    """
    receivers = await _reminder_receivers(db)
    if not receivers or not (extend or safety):
        return
    if extend:
        body = (
            f"**{employee.name}** 的转正申请：部门经理 **{review.extend_by or '—'}** 建议延长试用期"
            f"{('至 ' + review.extend_to.isoformat()) if review.extend_to else ''}。\n\n"
            f"评估意见：{review.manager_opinion or '—'}\n\n"
            + (
                "飞书审批尚未办结，办结后转「建议延长待人事处理」。"
                if review.status == STATUS_FEISHU_PENDING
                else "请在人事系统「转正管理」选择「按建议延长」或「按通过生效」。"
            )
        )
    else:
        body = (
            f"**{employee.name}**（重点岗位）已发起转正申请。平台尚无其安全考试合格记录，"
            "是否合格以飞书审批表单里的「安全考试情况」为准，请核对，必要时提醒安全办在系统录入。"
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
    """推送转正发起通知卡片给员工本人：请其在飞书发起转正申请。返回失败原因（None=成功）。

    员工 open_id 按「档案登记 → 同名平台用户 → 主应用通讯录」解析：入职即有飞书账号，
    但档案的 feishu_open_id 依赖员工信息表「员工账号」列，那列没填时靠后两级兜底。
    """
    open_id = await resolve_employee_open_id(db, employee)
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
