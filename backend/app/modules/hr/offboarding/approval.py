"""离职审批编排：飞书原生审批自动发起 + 定时轮询回写（照 renewal_approval 模式）。

流程（方案 §3.3）：
    发起离职审批 → create_instance（表单按定义控件名自动填充，uuid 幂等，
    自选审批人节点 = 部门负责人 open_id）→ 办结（APPROVED）自动进入清退交接
    → 清退实例同样发起 → 会签办结（APPROVED）→ 回读清退明细 → cert_issuing 待开具证明。

回写口径按环节区分：
- 离职审批 REJECTED → 取消（canceled）；CANCELED/DELETED（发起人撤销）→ 清实例回 draft 可重发
- 清退会签 REJECTED / CANCELED / DELETED → 清实例、留在 clearing——离职审批早已通过，
  会签被退回只该停下等处理，不能把整张离职单作废；之后由 HR 站内登记办结

降级：四个审批定义编码（按职级分轨）任一未配置/不可用时，对应环节降级
「站内登记办结」（HR 在办理抽屉手动推进），流程不堵死；未配置是设计内路径，
不按失败报警，只有「配置了但发起失败」才通知 HR。
定义加载复用 labor_contract.renewal_approval.load_definition（按编码缓存）。
审批 API 统一传 HR 审批应用凭证（hr.approval_credentials）：全局平台应用未配
审批权限（99991672 Access denied），有权限的是福兴职称审批应用。
"""

import json
import logging
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.approval_credentials import approval_credentials
from app.modules.hr.labor_contract.renewal_approval import load_definition
from app.modules.hr.models import HrDepartment as Department
from app.modules.hr.offboarding import clearance, notify
from app.modules.hr.offboarding import repository as repo
from app.modules.hr.offboarding import settings as offboarding_settings
from app.modules.hr.offboarding.models import OffboardingCase
from app.modules.hr.offboarding.service.common import (
    clearance_stage_note,
    notify_context,
    seed_clearance_items,
    should_hold_clearance,
)
from app.modules.hr.title_review.notify import _lookup_open_id
from app.platform.integrations.feishu.approval import (
    ApprovalAPIError,
    create_instance,
    form_widgets_to_fields,
    get_instance,
    list_instance_codes,
)

logger = logging.getLogger(__name__)

_RECOVERY_MARK_PREFIX = "ob:"
STAGE_RESIGNATION = "resignation"
STAGE_CLEARANCE = "clearance"

# 审批定义表单控件约定（人事按名称创建，缺失的控件自动跳过不填）。
# 定义可能是平铺控件，也可能是「员工栏/离职申请」fieldList 明细——两种都按名称匹配。
RESIGN_WIDGET_SPECS: dict[str, str] = {
    "姓名": "name",
    "离职人": "name",
    "工号": "employee_number",
    "部门": "department",
    "岗位": "position",
    "职级": "level",
    "层级": "level",
    "离职日期": "offboarding_date",
    "申请离职时间": "offboarding_date",
    "离职类型": "offboarding_type",
    "离职类别": "offboarding_type",
    "离职原因": "reason",
    "您离职的主要原因": "reason",
    "备注": "remark",
}
CLEARANCE_WIDGET_SPECS: dict[str, str] = {
    "姓名": "name",
    "工号": "employee_number",
    "部门": "department",
    "岗位": "position",
    "离职日期": "offboarding_date",
    # 定义里的两个必填项：清退在离职审批办结后才发起，「是否递交离职申请」恒为是；
    # 「离职原因」取离职类型归一化后的四选一（辞职/辞退/退休/其他，与定义选项对齐）
    "是否递交离职申请": "resignation_submitted",
    "离职原因": "clearance_reason",
    "备注": "remark",
}

# 离职类型 → 清退定义「离职原因」四选项（值域比定义宽，未列出的归「其他」）
_CLEARANCE_REASON_BY_TYPE: dict[str, str] = {
    "辞职": "辞职", "个人原因": "辞职",
    "辞退": "辞退", "部门劝退": "辞退", "劝退": "辞退", "裁员": "辞退",
    "退休": "退休",
}


def _clearance_reason(offboarding_type: str) -> str:
    return _CLEARANCE_REASON_BY_TYPE.get(offboarding_type or "", "其他")


@dataclass(slots=True)
class InitiateResult:
    """发起结果。unconfigured=True 表示定义编码未配置（设计内的降级路径，不算失败）。"""

    ok: bool
    reason: str = ""
    unconfigured: bool = False


async def resolve_approver_open_id(db: AsyncSession, case: OffboardingCase) -> str | None:
    """部门负责人 open_id：部门表负责人姓名 → identity 解析；兜底员工直属经理。"""
    manager_name = (await db.execute(
        select(Department.department_manager_name)
        .where(Department.name == case.department, Department.is_deleted.is_(False))
    )).scalar_one_or_none()
    if not manager_name:
        employee = await repo.get_employee(db, case.employee_id)
        manager_name = getattr(employee, "direct_manager_name", None) if employee else None
    if not manager_name:
        return None
    return await _lookup_open_id(manager_name)


def _build_values(case: OffboardingCase, *, stage: str) -> dict[str, str]:
    values = {
        "name": case.name,
        "employee_number": case.employee_number,
        "department": case.department,
        "position": case.position or "-",
        "level": case.level or "-",
        "offboarding_date": case.offboarding_date.isoformat(),
        "offboarding_type": case.offboarding_type,
        "reason": case.reason or "-",
    }
    if stage == STAGE_CLEARANCE:
        values["resignation_submitted"] = "是"
        values["clearance_reason"] = _clearance_reason(case.offboarding_type)
    # 备注尾部带恢复标记：uuid 冲突（创建成功但保存前崩溃的窗口）后按标记找回实例
    values["remark"] = f"系统自动发起（离职管理） {_RECOVERY_MARK_PREFIX}{case.id} {stage}"
    return values


def _radio_value(widget: dict[str, Any], text: str) -> str:
    """radio 类控件：按选项文案匹配到选项值提交（定义选项值是内部 key，直接传文案不可靠）。"""
    for option in widget.get("option") or []:
        if isinstance(option, dict) and option.get("text") == text:
            return option.get("value") or text
    return text


def build_form(detail: dict[str, Any], values: dict[str, str],
               specs: dict[str, str]) -> list[dict[str, Any]]:
    """定义控件 × 值 → 创建实例的 form 数组；定义里没有的控件跳过。

    支持两种结构：
    - 平铺控件：按控件名匹配，直接填值；
    - fieldList 明细（如清退定义的「员工栏」）：按子控件名匹配，组装成一行明细。
    radio 类控件按选项文案解析成选项值（定义选项是内部 key）。
    """
    form: list[dict[str, Any]] = []

    def _widget_value(widget: dict[str, Any], key: str) -> Any | None:
        if key not in values:
            return None
        raw = values[key]
        if widget.get("type") in ("radio", "radioV2"):
            return _radio_value(widget, raw)
        return raw

    for widget in detail.get("form", []):
        if not isinstance(widget, dict):
            continue
        name = widget.get("name") or ""
        if widget.get("type") == "fieldList":
            # 明细控件：子控件按名称映射，命中一行填一行（只填一名员工）
            row: dict[str, Any] = {}
            for child in widget.get("children") or []:
                if not isinstance(child, dict):
                    continue
                key = specs.get(child.get("name") or "")
                value = _widget_value(child, key) if key else None
                if value is None:
                    continue
                child_id = child.get("id")
                if child_id:
                    row[child_id] = value
            if row:
                form.append({"id": widget.get("id"), "type": "fieldList", "value": [row]})
            continue
        key = specs.get(name)
        value = _widget_value(widget, key) if key else None
        if value is None:
            continue
        form.append({
            "id": widget.get("id"),
            "type": widget.get("type") or "input",
            "value": value,
        })
    return form


async def initiate_resignation(
    db: AsyncSession, case: OffboardingCase, *, operator_open_id: str | None = None,
) -> InitiateResult:
    return await _initiate(
        db, case, stage=STAGE_RESIGNATION, operator_open_id=operator_open_id,
    )


async def initiate_clearance(
    db: AsyncSession, case: OffboardingCase, *, operator_open_id: str | None = None,
) -> InitiateResult:
    return await _initiate(
        db, case, stage=STAGE_CLEARANCE, operator_open_id=operator_open_id,
    )


async def initiate_deferred_clearance(db: AsyncSession, *, today: date) -> int:
    """轮询：已到建议发起日（离职日前 2 天）仍挂起的清退交接 → 自动发起飞书审批。

    返回发起成功的单数。本函数不 commit（由调用方统一提交）；发起失败的单保持挂起，
    下一轮再试，HR 也可以在办理页手动发起。未接飞书的单不会被挂起，不会走到这里。
    """
    launched = 0
    for case in await repo.list_deferred_clearance(db, today=today):
        try:
            result = await _initiate(db, case, stage=STAGE_CLEARANCE, operator_open_id=None)
        except Exception as exc:  # 单条失败不拖累其余，保持挂起下一轮重试
            logger.warning("挂起的清退交接自动发起失败: case=%s → %s", case.id, exc)
            continue
        if result.ok:
            case.clearance_pending = False
            launched += 1
            logger.info("清退交接到期自动发起: %s(%s)", case.name, case.case_no)
    return launched


async def _initiate(
    db: AsyncSession, case: OffboardingCase, *, stage: str, operator_open_id: str | None,
) -> InitiateResult:
    """为办结单发起某阶段的原生审批。成功时已写实例码。"""
    kv = await offboarding_settings.load_offboarding_settings(db)
    track = case.approval_track or offboarding_settings.resolve_track(kv, case.level)
    approval_code = offboarding_settings.approval_code_for(kv, track=track, stage=stage)
    if not approval_code:
        return InitiateResult(False, "未配置审批定义编码（系统配置 → 离职管理）", unconfigured=True)

    detail = await load_definition(approval_code)
    if not detail:
        return InitiateResult(False, "审批定义不可用（未创建/已停用）")

    approver_open_id = await resolve_approver_open_id(db, case)
    if not approver_open_id:
        return InitiateResult(False, "部门负责人无法解析（部门表/员工档案均无负责人）")

    specs = RESIGN_WIDGET_SPECS if stage == STAGE_RESIGNATION else CLEARANCE_WIDGET_SPECS
    form = build_form(detail, _build_values(case, stage=stage), specs)
    if not form:
        return InitiateResult(False, "审批定义表单无可映射控件（请按控件名约定创建定义）")

    node_id = next((
        n.get("node_id") for n in detail.get("node_list", [])
        if isinstance(n, dict) and n.get("need_approver")
    ), None)
    if not node_id:
        return InitiateResult(False, "审批定义流程未设置「发起人自选审批人」节点")

    # 发起人依次取：员工本人 → 点「发起」的 HR → 部门负责人。前两者都没有时才会
    # 落到「发起人 = 审批人」，飞书对同人会自动通过，所以只作最后兜底
    employee = await repo.get_employee(db, case.employee_id)
    initiator = (
        (getattr(employee, "feishu_open_id", None) if employee else None)
        or operator_open_id
        or approver_open_id
    )
    case.approval_attempt = (case.approval_attempt or 0) + 1
    await db.flush()

    app_id, app_secret = approval_credentials()
    try:
        instance_code = await create_instance(
            approval_code,
            initiator_open_id=initiator,
            form=json.dumps(form, ensure_ascii=False, separators=(",", ":")),
            node_approver_open_id_list=[{"key": node_id, "value": [approver_open_id]}],
            uuid=f"ob-{stage}-{case.id}-{case.approval_attempt}",
            app_id=app_id,
            app_secret=app_secret,
        )
    except ApprovalAPIError as exc:
        recovered = await _recover_instance_code(approval_code, case, stage)
        if recovered:
            logger.info("审批实例幂等冲突后找回: case=%s stage=%s → %s", case.id, stage, recovered)
            _store_instance_code(case, stage, recovered)
            return InitiateResult(True)
        return InitiateResult(False, f"创建审批实例失败: {exc}")

    _store_instance_code(case, stage, instance_code)
    await db.flush()
    return InitiateResult(True)


def _store_instance_code(case: OffboardingCase, stage: str, code: str | None) -> None:
    if stage == STAGE_RESIGNATION:
        case.resignation_instance_code = code
    else:
        case.clearance_instance_code = code


async def _recover_instance_code(
    approval_code: str, case: OffboardingCase, stage: str,
) -> str | None:
    """uuid 冲突（创建成功但保存前崩溃的窗口）→ 按 7 天内实例找回落库 mark。"""
    try:
        now_ms = int(time.time() * 1000)
        app_id, app_secret = approval_credentials()
        codes = await list_instance_codes(
            approval_code, now_ms - 7 * 24 * 3600 * 1000, now_ms,
            app_id=app_id, app_secret=app_secret,
        )
    except ApprovalAPIError:
        return None
    mark = f"{_RECOVERY_MARK_PREFIX}{case.id} {stage}"
    for code in codes[-50:]:
        try:
            instance = await get_instance(code, app_id=app_id, app_secret=app_secret)
        except ApprovalAPIError:
            continue
        fields = form_widgets_to_fields(instance.get("form", []))
        if str(fields.get("备注") or "").find(mark) >= 0:
            return code
    return None


# ─── 结果回写（轮询，幂等）───

_STATUS_HANDLED = ("APPROVED", "REJECTED", "CANCELED", "DELETED")


def _now() -> datetime:
    return datetime.now(UTC)


def _append_remark(case: OffboardingCase, text: str) -> None:
    """备注追加（不覆盖建单时的备注），超长截断到列宽。"""
    case.remark = "；".join(filter(None, [case.remark, text]))[-512:]


async def sync_pending_results(db: AsyncSession) -> dict[str, int]:
    """轮询回写离职审批/清退会签实例结果，办结自动推进状态机。返回 {handled: 计数}。

    每张单包在 SAVEPOINT 里：单条异常只回滚该条（不留改了一半的状态，会话也不会
    进入失败态拖垮后面的单），记日志下一轮重试。本函数不 commit。
    """
    counts: dict[str, int] = {}
    for case in await repo.list_pending_approval_sync(db):
        try:
            async with db.begin_nested():
                if case.status == OffboardingCase.STATUS_APPROVING and case.resignation_instance_code:
                    handled = await _sync_resignation(db, case)
                elif case.status == OffboardingCase.STATUS_CLEARING and case.clearance_instance_code:
                    handled = await _sync_clearance(db, case)
                else:
                    continue
        except Exception as exc:  # 单条失败不影响其余
            logger.warning("离职审批回写失败: case=%s → %s", case.id, exc)
            continue
        if handled:
            counts[handled] = counts.get(handled, 0) + 1
    return counts


async def _fetch_instance(instance_code: str | None) -> dict[str, Any] | None:
    """拉取实例；拉取失败或尚未办结（PENDING）返回 None，下一轮再看。"""
    if not instance_code:
        return None
    app_id, app_secret = approval_credentials()
    try:
        instance = await get_instance(instance_code, app_id=app_id, app_secret=app_secret)
    except ApprovalAPIError as exc:
        logger.warning("拉取离职审批实例失败: %s → %s", instance_code, exc)
        return None
    return instance if instance.get("status") in _STATUS_HANDLED else None


async def _sync_resignation(db: AsyncSession, case: OffboardingCase) -> str | None:
    instance = await _fetch_instance(case.resignation_instance_code)
    if not instance:
        return None
    status = instance["status"]
    if status == "APPROVED":
        case.resignation_finished_at = _now()
        case.status = OffboardingCase.STATUS_CLEARING
        await db.flush()
        await seed_clearance_items(db, case)
        if await should_hold_clearance(db, case):
            # 还没到离职日前 2 天：清退交接实例先不发起，到期由 initiate_deferred_clearance 自动发起
            case.clearance_pending = True
            result = None
        else:
            # 离职审批办结后自动发起清退交接（下一环节仍优先飞书）
            result = await _initiate(db, case, stage=STAGE_CLEARANCE, operator_open_id=None)
        if result is not None and result.ok:
            note = "离职审批已通过，清退交接飞书审批已自动发起"
        elif result is not None and not result.unconfigured:
            note = f"离职审批已通过；清退交接飞书审批发起失败（{result.reason}），请在平台登记清退情况"
        else:
            note = clearance_stage_note(case, result) or "离职审批已通过"
        logger.info("离职审批通过: %s(%s) → 进入清退会签", case.name, case.case_no)
        await notify.notify_stage_advanced(db, case, await notify_context(db), note=note)
        return "resignation_approved"

    if status == "REJECTED":
        case.status = OffboardingCase.STATUS_CANCELED
        _append_remark(case, "离职审批未通过（飞书审批不同意），办理已取消")
        logger.info("离职审批不同意: %s(%s) → 取消", case.name, case.case_no)
        await notify.notify_stage_advanced(
            db, case, await notify_context(db), note="离职审批未通过（飞书审批不同意），办理已取消",
        )
        return "resignation_rejected"

    # CANCELED / DELETED：审批被撤销，清实例回 draft 可重新发起
    case.resignation_instance_code = None
    case.status = OffboardingCase.STATUS_DRAFT
    _append_remark(case, "离职审批在飞书被撤销，已退回待发起")
    logger.info("离职审批实例被撤销: %s(%s) → 回待发起", case.name, case.case_no)
    await notify.notify_stage_advanced(
        db, case, await notify_context(db), note="离职审批在飞书被撤销，已退回「待发起审批」",
    )
    return "resignation_canceled"


async def _sync_clearance(db: AsyncSession, case: OffboardingCase) -> str | None:
    instance = await _fetch_instance(case.clearance_instance_code)
    if not instance:
        return None
    status = instance["status"]
    if status == "APPROVED":
        case.clearance_finished_at = _now()
        case.status = OffboardingCase.STATUS_CERT_ISSUING
        await db.flush()
        imported = 0
        try:
            imported = await clearance.import_from_instance(
                db, case, form_widgets_to_fields(instance.get("form", [])),
            )
        except Exception as exc:  # 表单回读脆弱（依赖人事建控件），失败不堵流程
            logger.warning("清退明细回读失败: case=%s → %s", case.id, exc)
        note = f"清退会签已办结，回读清退明细 {imported} 条，请核对开具证明" if imported else (
            "清退会签已办结，请核对开具证明"
        )
        logger.info("清退会签办结: %s(%s) → 待开具证明", case.name, case.case_no)
        await notify.notify_stage_advanced(db, case, await notify_context(db), note=note)
        return "clearance_approved"

    # REJECTED / CANCELED / DELETED：清掉实例、留在清退阶段，由 HR 处理后站内登记办结
    reason = {
        "REJECTED": "清退交接飞书审批被退回，请各部门处理后在平台登记清退情况",
        "CANCELED": "清退交接飞书审批被撤销，请在平台登记清退办结",
        "DELETED": "清退交接飞书审批被删除，请在平台登记清退办结",
    }[status]
    case.clearance_instance_code = None
    _append_remark(case, reason)
    logger.info("清退会签实例 %s: %s(%s) → 留在清退阶段", status, case.name, case.case_no)
    await notify.notify_stage_advanced(db, case, await notify_context(db), note=reason)
    return f"clearance_{status.lower()}"
