"""五金库领料审批双通道（M3，设计 §五/§十一 M3）。

ApprovalChannel 抽象 + feishu / manual 两实现，工厂按配置选择：
- feishu 通道：前端申领（弹窗二次确认 + 选择审批人）提交即**代发起**
  「福兴电子领/退料单审批」（definition code 从 env/config 读，未配置=通道
  不可用自动落 manual）；系统代发走「五金库领料-平台」分支（分流键选项
  value + 六个顶层普通控件，API 可写；人工填单的多维表格明细分支 API 不
  支持）；审批人为发起人自选节点（主管及以上），必须随实例提交
  node_approver_user_id_list；uuid 幂等；审批结果轮询兜底复用
  list_instance_codes 增量拉取；审批 API 走仓储应用凭证（2026-11-10 拍板）。
  发起失败=上抛，单据回滚草稿（2026-11-19 拍板：不再静默降级 manual）。
- manual 通道：部门主管在领用中心点确认=审批结果代录（approve/reject
  API 直改状态机）。

状态机对通道无感：pending（预扣）→ approved（预扣保持）→ issued（实扣）
/ rejected（释放）；两通道产出相同的 requisition 状态迁移。

配置（backend/app/core/config.py env，未配置自动 manual）：
- HARDWARE_APPROVAL_CHANNEL: feishu | manual（默认 manual；切换步骤=改
  backend/.env.development 该键为 feishu + 确认 HARDWARE_APPROVAL_CODE
  已配「福兴电子领/退料单审批」code + 重启后端）
- HARDWARE_APPROVAL_CODE: 飞书审批定义 code（业务部门建好后填）
- HARDWARE_APPROVAL_NODE_ID: 「主管及以上审批」节点 id（定义改版后覆盖）
- HARDWARE_APPROVAL_USER_KEY: 已弃用（发起人统一按 identity.users.feishu_user_id）
"""

from __future__ import annotations

import logging
import uuid as _uuid
from abc import ABC, abstractmethod
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.warehouse.hardware.models import (
    HardwareMaterial,
    HardwareRequisition,
    HardwareReturn,
    HardwareScrap,
)

logger = logging.getLogger(__name__)


class ApprovalChannelError(Exception):
    """审批通道错误（提交/轮询失败）。"""


# ── 平台 approval 客户端缺口的本地补位（2026-12-28）──
# 领料/退料/报废三个 cancel_*_approval 与摄取层 _cancel_feishu_instance 都
# `from app.platform.integrations.feishu.approval import cancel_instance`，
# 但平台模块里从来没有这个函数（feature/warehouse-yhb 的 ef925628 定义过，
# 未合入 main / yhb_warehouse）。import 写在函数体内，启动不报错，调用时
# ImportError：待审批报废单的 Web 通过/驳回/撤回全部 500；飞书里撤回报废
# 申请走同一条路 → 事务回滚 → 单据永远卡 pending、库存预扣不释放。
# 按 mirror_sync 的先例不改平台公共模块，在仓储侧用其 http 底层件拼同链路。

APPROVAL_BASE = "https://open.feishu.cn/open-apis/approval/v4"


async def cancel_approval_instance(
    approval_code: str,
    instance_code: str,
    user_id: str,
    *,
    app_id: str | None = None,
    app_secret: str | None = None,
) -> bool:
    """撤回审批实例（以提交人身份，body.user_id=提交人 user_id）。

    仅「审批中」实例会直接结束；已通过的实例撤回会退回审批中（REVERTED），
    调用方须自行把关只在未决时撤。返回 True=撤回成功；False=失败（不抛，
    调用方 best-effort 留痕）。
    """
    from app.platform.integrations.feishu.http import (
        FeishuAPIError,
        feishu_request,
        get_tenant_token,
    )

    try:
        token = await get_tenant_token(app_id=app_id, app_secret=app_secret)
        await feishu_request(
            "POST",
            f"{APPROVAL_BASE}/instances/cancel",
            headers={"Authorization": f"Bearer {token}"},
            params={"user_id_type": "user_id"},
            json_body={
                "approval_code": approval_code,
                "instance_code": instance_code,
                "user_id": user_id,
            },
        )
    except FeishuAPIError as exc:
        logger.warning("飞书审批实例撤回失败: instance=%s err=%s", instance_code, exc)
        return False
    logger.info("飞书审批实例已撤回: instance=%s user=%s", instance_code, user_id)
    return True


# ── 审批配置读取（2026-11-26 由 env 迁系统配置；runtime_configs > env > 默认）──

#: runtime 键（runtime_registry 注册；env 兜底通道=原 Settings 字段）
APPROVAL_CHANNEL_KEY = "hardware_approval_channel"
APPROVAL_CODE_KEY = "hardware_approval_code"
APPROVAL_NODE_ID_KEY = "hardware_approval_node_id"
SCRAP_KIND_VALUE_KEY = "hardware_scrap_kind_value"
SCRAP_FORM_WIDGETS_KEY = "hardware_scrap_form_widgets"
RETURN_KIND_VALUE_KEY = "hardware_return_kind_value"
RETURN_FORM_WIDGETS_KEY = "hardware_return_form_widgets"


def _runtime_str(key: str) -> str:
    """runtime 键 → 去空白字符串（TTL 60s 缓存，页面改值即时→60s 内生效）。"""
    from app.modules.warehouse.ops_config.runtime_store import runtime_store

    return str(runtime_store.get_value(key) or "").strip()


def get_approval_code() -> str:
    """审批定义编码（单点收口：本模块工厂/cancel 家族 + approval_ingest 共用）。"""
    return _runtime_str(APPROVAL_CODE_KEY)


def get_approval_channel_conf() -> tuple[str, str]:
    """（channel, approval_code）——领料通道工厂与就绪判定共用。"""
    return _runtime_str(APPROVAL_CHANNEL_KEY).lower() or "manual", get_approval_code()


def get_approver_node_id() -> str:
    """「主管及以上审批」节点 id（覆盖值；空=代码默认 APPROVER_NODE_ID）。"""
    return _runtime_str(APPROVAL_NODE_ID_KEY)


class ApprovalChannel(ABC):
    """审批通道抽象：状态机对通道无感（提交 + 结果查询两能力）。"""

    name: str = "abstract"

    @abstractmethod
    async def submit(self, db: AsyncSession, req: HardwareRequisition, items: list[dict[str, Any]]) -> str:
        """创建审批载体，返回外部引用（instance_code 或通道标记）。"""

    @abstractmethod
    async def poll_result(self, db: AsyncSession, req: HardwareRequisition) -> str | None:
        """查询审批结果：approved / rejected / None（未决）。"""


# ── feishu 通道 ──

# 「福兴电子领/退料单审批」控件 ID（与 approval_ingest 同源；系统代发只发领料
# ——退料入口是员工飞书自发起，摄取层建退库草稿）。
# 2026-11-19 平台分支定性（真机三证：定义接口 + create 成功 + 实例读回）：
# - 系统代发走「五金库领料-平台」分支（普通 input/number 六个顶层控件），
#   不用 五金库领料 明细 fieldList——后者是关联多维表格控件，飞书创建实例
#   API 不支持（行会被静默丢弃/校验报幽灵控件，2026-11-19 已实测）。
# - 单选分流键值是**选项 value**，读回时才归一成文本。
KIND_WIDGET_ID = "widget17942773552310001"  # 单选：五金库领料/领退料/平台
KIND_VALUE_REQUISITION = "mwa2erxb-pjfkprp9r9e-0"  # 选项 value（写接口口径）
KIND_VALUE_RETURN = "mwbvpcpg-zevsx2cn1yc-1"
KIND_VALUE_PLATFORM = "mwncy1jd-m87rnkvo2p-1"  # 五金库领料-平台（系统代发分支）
DETAIL_WIDGET_ID = "widget17942790533710001"  # 五金库领料明细 fieldList（人工填单）

# 「是否紧急」单选（2026-11-20 改版：紧急领料打标+紧急原因，与 approval_ingest
# 同源；显示条件=领料∨平台分支，「紧急原因」仅 是否紧急=是 时显示/必填）
URGENT_WIDGET_ID = "widget17951544578680001"
URGENT_VALUE_YES = "mwokm4ng-jf0ljqu7rwb-0"
URGENT_VALUE_NO = "mwokm4ng-5bvpjhmhs1u-0"
URGENT_REASON_WIDGET_ID = "widget17951566636350001"

# 平台分支顶层控件（id, 名称, 类型, 取值键）——普通控件，API 可写
PLATFORM_WIDGETS: tuple[tuple[str, str, str, str], ...] = (
    ("widget17950811346260001", "类别", "input", "category"),
    ("widget17950811558710001", "名称", "input", "material_name"),
    ("widget17950811686580001", "规格", "input", "spec"),
    ("widget17950811760340001", "单位", "input", "unit"),
    ("widget17950811860230001", "可领量", "number", "available"),
    ("widget17950812036890001", "领料量", "number", "need_qty"),
    # 位号（默认存放位，2026-11-30 新增；物资目录镜像同名列）
    ("widget17960025436550001", "位号", "input", "location_no"),
)

# 三平台分支共用的基础四列（类别/名称/规格/单位，2026-11-30 统一口径后
# 报废出库与退料-平台与领料-平台共用同一批控件，显示条件已勾全部三分支）
SHARED_BASE_WIDGETS: tuple[tuple[str, str, str], ...] = (
    ("widget17950811346260001", "类别", "category"),
    ("widget17950811558710001", "名称", "material_name"),
    ("widget17950811686580001", "规格", "spec"),
    ("widget17950811760340001", "单位", "unit"),
)
LOCATION_NO_WIDGET_ID = "widget17960025436550001"

# 报废出库分支的量值 / 原因控件（2026-11-30 新增，input 类型——传数字字符串）
SCRAP_AVAILABLE_WIDGET_ID = "widget17960080698910001"  # 可报废量
SCRAP_QTY_WIDGET_ID = "widget17960080984100001"        # 报废量
SCRAP_REASON_WIDGET_ID = "widget17960081708740001"     # 报废原因

# 退料-平台分支的量值控件（2026-11-30 新增，input 类型）
RETURN_AVAILABLE_WIDGET_ID = "widget17960082268590001"  # 可退量
RETURN_QTY_WIDGET_ID = "widget17960082453220001"        # 退料量
# 退料说明（2026-11-30 新控件；旧 widget17956539706960001 已删）
RETURN_REASON_WIDGET_ID = "widget17960206111630001"

# 「主管及以上审批」节点（发起人自选）：创建实例时必须指定审批人，
# 否则节点无人可批。节点 id 可被 HARDWARE_APPROVAL_NODE_ID 覆盖（定义改版）。
APPROVER_NODE_ID = "043453bb3477199c9dd17bd7d0ccba3b"

# 报废出库固定审批人（2026-11-27 拍板）：陈娇（仓储部经理，工号 111000217）。
# 报废单不走发起人自选，审批人恒为她；飞书审批定义「主管及以上审批」节点用
# 仓储应用作用域 open_id 赋值，由 _to_open_id 按 feishu_user_id 动态换出。
SCRAP_FIXED_APPROVER_EMPLOYEE_NO = "111000217"
SCRAP_FIXED_APPROVER_NAME = "陈娇"


def build_platform_form(
    items: list[dict[str, Any]], *, urgent: bool = False, urgent_reason: str = ""
) -> list[dict[str, Any]]:
    """单据明细 → 平台分支表单（分流键 + 是否紧急 [+ 紧急原因] + 六个普通控件）。

    平台分支是单物资结构（顶层控件而非 fieldList）：一单多物资时需拆单，
    由调用方校验拦截。「是否紧急」为必填控件，不写有被实例创建必填校验
    拒收的风险——一律显式写（紧急=是 时连带写「紧急原因」，否则该控件
    隐藏不必写）。radio/input 值=文本，number 值=浮点（真机读回同构）。
    """
    if len(items) != 1:
        raise ApprovalChannelError(
            f"平台分支仅支持单物资申领（当前 {len(items)} 行），请拆单后提交"
        )
    if urgent and not urgent_reason.strip():
        raise ApprovalChannelError("紧急申领必须填写紧急原因")
    it = items[0]
    form: list[dict[str, Any]] = [
        {"id": KIND_WIDGET_ID, "type": "radioV2", "value": KIND_VALUE_PLATFORM},
        {
            "id": URGENT_WIDGET_ID,
            "type": "radioV2",
            "value": URGENT_VALUE_YES if urgent else URGENT_VALUE_NO,
        },
    ]
    if urgent:
        form.append(
            {"id": URGENT_REASON_WIDGET_ID, "type": "input", "value": urgent_reason.strip()}
        )
    for widget_id, _name, wtype, key in PLATFORM_WIDGETS:
        raw = it.get(key)
        value: Any = float(raw or 0) if wtype == "number" else str(raw or "")
        form.append({"id": widget_id, "type": wtype, "value": value})
    return form


async def _available_of_material(db: AsyncSession, material_id: UUID) -> Decimal:
    """物料实时可用量（on_hand − reserved；报废/退料表单的「可数量」列用）。"""
    from app.modules.warehouse.hardware.service import available_of_material

    return await available_of_material(db, material_id)


async def _widget_exists(approval_code: str, widget_id: str) -> bool:
    """审批定义里是否存在指定控件（可选字段防御：控件被删时跳过而非整单 60022）。

    定义详情查询失败时按「存在」处理（宁可报原错，也不静默丢字段）。
    """
    try:
        from app.platform.integrations.feishu.approval import get_approval_detail

        app_id, app_secret = FeishuApprovalChannel._credentials()
        detail = await get_approval_detail(
            approval_code, app_id=app_id, app_secret=app_secret
        )
        return any(
            str(w.get("id") or "") == widget_id for w in (detail.get("form") or [])
        )
    except Exception:  # noqa: BLE001 — 查不到就按存在处理，交由创建实例报真实错误
        logger.warning("审批定义控件探测失败，按存在处理: %s", widget_id, exc_info=True)
        return True


def build_branch_form(    kind_value: str,
    item: dict[str, Any],
    *,
    qty_widget_id: str,
    available_widget_id: str,
    extra: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """报废出库 / 退料-平台分支表单：与领料-平台同一套明细列（单物资）。

    2026-11-30 统一口径：三分支共用 类别/名称/规格/单位/位号 五列控件；
    分歧只在量值列（可领量/领料量 vs 可报废量/报废量 vs 可退量/退料量）
    ���各自分支特有控件（报废原因）。量值控件为 input 类型，传数字字符串。

    `item` 键：category / material_name / spec / unit / location_no /
    qty（本分支数量）。`extra` 为分支特有控件（如报废原因）。
    """
    form: list[dict[str, Any]] = [
        {"id": KIND_WIDGET_ID, "type": "radioV2", "value": kind_value},
    ]
    for widget_id, _name, key in SHARED_BASE_WIDGETS:
        form.append({"id": widget_id, "type": "input", "value": str(item.get(key) or "")})
    # 量值控件为 input 文本：用 fmt_qty 去掉多余小数（100.0 → 100）
    from app.modules.warehouse.hardware.service import fmt_qty as _fmt_qty

    form.append(
        {"id": available_widget_id, "type": "input", "value": _fmt_qty(item.get("available") or 0)}
    )
    form.append({"id": qty_widget_id, "type": "input", "value": _fmt_qty(item.get("qty") or 0)})
    form.append(
        {"id": LOCATION_NO_WIDGET_ID, "type": "input", "value": str(item.get("location_no") or "")}
    )
    if extra:
        form.extend(extra)
    return form


async def _resolve_starter_user_id(db: AsyncSession, req: HardwareRequisition) -> str:
    """领用人 → 飞书 user_id（创建审批实例的发起人锚点）。

    identity.users.id（applicant_user_id）→ feishu_user_id 优先；缺 user id 时
    按 applicant_open_id 反查同表，仍缺才原值兜底（可能是 ou_ 值，创建会报错，
    由调用方转成可读失败信息）。
    """
    from sqlalchemy import text

    if req.applicant_user_id is not None:
        row = (
            await db.execute(                text(
                    "select feishu_user_id from identity.users "
                    "where id = :uid and is_deleted = false limit 1"
                ),
                {"uid": req.applicant_user_id},
            )
        ).first()
        if row and row[0]:
            return str(row[0])
    if req.applicant_open_id:
        row = (
            await db.execute(
                text(
                    "select feishu_user_id from identity.users "
                    "where feishu_open_id = :oid and is_deleted = false limit 1"
                ),
                {"oid": req.applicant_open_id},
            )
        ).first()
        if row and row[0]:
            return str(row[0])
        return str(req.applicant_open_id)
    return ""


# ── 平台审批 API 适配（main 版 create_instance 用 open_id 体系）──


async def _resolve_starter_open_id(db: AsyncSession, req: HardwareRequisition) -> str:
    """领用人 → **仓储应用作用域** open_id（create_instance 的 initiator_open_id）。

    同 _to_open_id：identity.feishu_open_id 是它应用作用域，审批实例归仓储应用，
    必须用仓储凭证换出仓储作用域 open_id；换不到才回退 identity 值。
    """
    from sqlalchemy import text

    feishu_user_id = ""
    if req.applicant_user_id is not None:
        row = (
            await db.execute(
                text(
                    "select feishu_user_id from identity.users "
                    "where id = :uid and is_deleted = false limit 1"
                ),
                {"uid": req.applicant_user_id},
            )
        ).first()
        if row and row[0]:
            feishu_user_id = str(row[0])
    if not feishu_user_id and req.applicant_open_id:
        row = (
            await db.execute(
                text(
                    "select feishu_user_id from identity.users "
                    "where feishu_open_id = :oid and is_deleted = false limit 1"
                ),
                {"oid": str(req.applicant_open_id)},
            )
        ).first()
        if row and row[0]:
            feishu_user_id = str(row[0])

    candidate = feishu_user_id or str(req.applicant_open_id or "")
    resolved = await _resolve_warehouse_scope_open_id(candidate)
    if resolved:
        return resolved
    # 兜底：identity 里的 open_id（或原值）
    if req.applicant_open_id and str(req.applicant_open_id).startswith("ou_"):
        return str(req.applicant_open_id)
    return ""


async def _to_open_id(db: AsyncSession, user_id_or_open_id: str) -> str:
    """审批人标识 → **仓储应用作用域**的 open_id（审批实例归属仓储应用）。

    飞书 open_id 按应用隔离：identity.users.feishu_open_id 是「库存/平台应用」
    作用域，直接拿去创建仓储应用的审批实例会报 99991672。此函数先按
    feishu_user_id / id 反查 identity 拿到 user_id，再用仓储应用凭证调
    contact API 换出仓储作用域的 open_id；换不到才回退 identity 的 open_id。
    """
    from sqlalchemy import text

    value = str(user_id_or_open_id or "").strip()
    if not value:
        return ""

    # 1) 先解析出 feishu user_id（contact API 用 user_id 查最稳）
    feishu_user_id = ""
    if not value.startswith("ou_"):
        row = (
            await db.execute(
                text(
                    "select feishu_user_id from identity.users "
                    "where (feishu_user_id = :v or id::text = :v) and is_deleted = false limit 1"
                ),
                {"v": value},
            )
        ).first()
        if row and row[0]:
            feishu_user_id = str(row[0])
    else:
        # 传进来的可能是他应用作用域 open_id，反查对应 feishu_user_id
        row = (
            await db.execute(
                text(
                    "select feishu_user_id from identity.users "
                    "where feishu_open_id = :v and is_deleted = false limit 1"
                ),
                {"v": value},
            )
        ).first()
        if row and row[0]:
            feishu_user_id = str(row[0])

    # 2) 用仓储应用凭证换仓储作用域 open_id（user_id 查不到则按他应用 open_id 兜底换）
    resolved = await _resolve_warehouse_scope_open_id(feishu_user_id or value)
    if resolved:
        return resolved

    # 3) 兜底：identity 里存的 open_id（绝大多数场景前两步已命中，此处只防 API 抖动）
    if value.startswith("ou_"):
        return value
    if feishu_user_id:
        row = (
            await db.execute(
                text(
                    "select feishu_open_id from identity.users "
                    "where feishu_user_id = :v and is_deleted = false limit 1"
                ),
                {"v": feishu_user_id},
            )
        ).first()
        if row and row[0]:
            return str(row[0])
    return ""


async def _resolve_warehouse_scope_open_id(user_id: str) -> str:
    """用仓储应用凭证调 contact API，把 user_id 换成仓储应用作用域的 open_id。

    失败（无凭证/无通讯录权限/人员不存在）返回空串，由调用方走兜底。
    """
    try:
        from app.modules.warehouse.feishu.client import (
            get_warehouse_feishu_app_id,
            get_warehouse_tenant_token,
        )
        from app.platform.integrations.feishu.http import feishu_request

        if not user_id:
            return ""
        app_id = get_warehouse_feishu_app_id()
        if not app_id:
            return ""
        token = await get_warehouse_tenant_token()
        data = await feishu_request(
            "GET",
            f"https://open.feishu.cn/open-apis/contact/v3/users/{user_id}",
            headers={"Authorization": f"Bearer {token}"},
            params={"user_id_type": "user_id"},
        )
        user = (data.get("data") or {}).get("user") or {}
        return str(user.get("open_id") or "")
    except Exception:  # noqa: BLE001 — 换不到就走兜底，不阻断主流程
        logger.warning("仓储作用域 open_id 解析失败: user_id=%s", user_id, exc_info=True)
        return ""


def _form_json(form: list[dict[str, Any]]) -> str:
    """表单控件列表 → 压缩 JSON 字符串（main 版 create_instance 的 form 参数）。"""
    import json as _json

    return _json.dumps(form, ensure_ascii=False, separators=(",", ":"))


class FeishuApprovalChannel(ApprovalChannel):
    """飞书审批：definition code 配置化，未配置=通道不可用。"""

    name = "feishu"

    def __init__(self, approval_code: str) -> None:
        self.approval_code = approval_code

    @staticmethod
    def _credentials() -> tuple[str | None, str | None]:
        """仓储应用凭证（2026-11-10 拍板：审批 API 走仓储应用，推翻 10-28
        safety 口径——safety app 无 approval:definition 读权限 99991672）。"""
        settings = get_settings()
        return (
            getattr(settings, "WAREHOUSE_FEISHU_APP_ID", None) or None,
            getattr(settings, "WAREHOUSE_FEISHU_APP_SECRET", None) or None,
        )

    async def submit(
        self, db: AsyncSession, req: HardwareRequisition, items: list[dict[str, Any]]
    ) -> str:
        from app.platform.integrations.feishu.approval import (
            ApprovalAPIError,
            create_instance,
        )

        app_id, app_secret = self._credentials()
        if not app_id or not app_secret:
            raise ApprovalChannelError(
                "仓储应用审批凭证未配置（WAREHOUSE_FEISHU_APP_ID/SECRET）"
            )

        starter_open_id = await _resolve_starter_open_id(db, req)
        if not starter_open_id:
            raise ApprovalChannelError(
                "发起人飞书 open_id 未解析（identity.users.feishu_open_id 缺失），无法代发起审批"
            )

        # 平台分支：分流键 + 是否紧急/紧急原因 + 六个普通控件（API 可写；人工
        # 填单仍走明细表分支）；紧急原因 schema 必填校验在前，这里双保险
        form = build_platform_form(
            items,
            urgent=req.req_type == "urgent",
            urgent_reason=req.urgent_reason or "",
        )
        # 发起人自选审批节点：必须带申领时选定的审批人（主管及以上），否则节点无人可批
        approver_uid = str(req.approver_user_id or "").strip()
        if not approver_uid:
            raise ApprovalChannelError("未选择审批人（主管及以上），请重新提交并选择审批人")
        approver_open_id = await _to_open_id(db, approver_uid)
        if not approver_open_id:
            raise ApprovalChannelError(
                f"审批人飞书 open_id 未解析（user_id={approver_uid}），请确认人员已同步"
            )
        node_id = get_approver_node_id() or APPROVER_NODE_ID
        # uuid 幂等：req.id 派生（重试不重单）
        idempotency = str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"hardware-requisition:{req.id}"))
        try:
            instance_code = await create_instance(
                self.approval_code,
                initiator_open_id=starter_open_id,
                form=_form_json(form),
                app_id=app_id,
                app_secret=app_secret,
                uuid=idempotency,
                node_approver_open_id_list=[{"key": node_id, "value": [approver_open_id]}],
            )
        except ApprovalAPIError as exc:
            raise ApprovalChannelError(f"飞书审批实例创建失败: {exc}") from exc
        req.approval_channel = "feishu"
        req.approval_instance_code = instance_code
        req.approval_status = "pending"
        await db.flush()
        return instance_code

    async def poll_result(self, db: AsyncSession, req: HardwareRequisition) -> str | None:
        from app.platform.integrations.feishu.approval import (
            ApprovalAPIError,
            get_instance,
        )

        if not req.approval_instance_code:
            return None
        app_id, app_secret = self._credentials()
        try:
            instance = await get_instance(
                req.approval_instance_code, app_id=app_id, app_secret=app_secret
            )
        except ApprovalAPIError as exc:
            logger.warning("五金领料审批轮询失败 req=%s: %s", req.req_no, exc)
            return None
        status = str(instance.get("status") or "")
        # 飞书审批实例状态：APPROVED / REJECTED / CANCELED / PENDING
        if status == "APPROVED":
            return "approved"
        if status == "REJECTED":
            return "rejected"
        if status == "CANCELED":
            return "canceled"
        return None


# ── manual 通道 ──


class ManualApprovalChannel(ApprovalChannel):
    """manual 通道：部门主管在系统领用中心点确认=审批结果代录。

    submit 只登记通道标记（无外部载体）；结果由 approve/reject API
    直改状态机（approval_status 同步落），poll_result 恒 None。
    """

    name = "manual"

    async def submit(
        self, db: AsyncSession, req: HardwareRequisition, items: list[dict[str, Any]]
    ) -> str:
        req.approval_channel = "manual"
        req.approval_status = "pending"
        await db.flush()
        return f"manual:{req.req_no}"

    async def poll_result(self, db: AsyncSession, req: HardwareRequisition) -> str | None:
        return None  # manual 结果由人操作直接写状态机，无需轮询


# ── 工厂 ──


def get_approval_channel() -> ApprovalChannel:
    """按配置选择通道：通道 != feishu 或定义编码未配置 → manual（业务部门
    建好定义+配好编码后自动切 feishu；配置走系统配置运行参数，60s 内热生效）。"""
    channel, code = get_approval_channel_conf()
    if channel == "feishu" and code:
        return FeishuApprovalChannel(code)
    return ManualApprovalChannel()


def feishu_channel_configured() -> bool:
    """feishu 通道是否已就绪（通道=feishu 且定义编码已配置）。"""
    channel, code = get_approval_channel_conf()
    return channel == "feishu" and bool(code)


# ── 报废审批（2026-11-25：复用「福兴电子领/退料单审批」报废分支；
#    与领料共用 definition code/仓储凭证/「主管及以上审批」节点，不改领料语义）──

# 报废分支配置就绪判定键（kind_value + 五控件 id 全齐 = 分支可用）
# 2026-11-30 统一口径后，报废/退料表单改用代码内硬编码的共享控件常量
# （SHARED_BASE_WIDGETS / SCRAP_* / RETURN_*），不再依赖 env 里的控件 id 映射。
# 只保留 kind_value（分流键选项 value）；原因控件亦为硬编码。
_SCRAP_FORM_KEYS = ("kind_value",)


def _scrap_form_config() -> dict[str, str]:
    """报废分支配置（env → 控件 id 映射）。

    - HARDWARE_SCRAP_KIND_VALUE：分流键「报废」选项 value（写接口口径）
    - HARDWARE_SCRAP_FORM_WIDGETS：五控件 id JSON
      {"dept":..,"starter":..,"reason":..,"items":..,"doc_no":..}
      （发起部门/发起人/报废条件及说明/报废明细/报废单号回溯键）
    业务部门在飞书后台给定义加好报废分支并填 env 后自动启用。
    """
    import json as _json

    raw = _runtime_str(SCRAP_FORM_WIDGETS_KEY)
    try:
        cfg: dict[str, Any] = dict(_json.loads(raw)) if raw else {}
    except ValueError:
        logger.warning("HARDWARE_SCRAP_FORM_WIDGETS 非法 JSON，按未配置处理")
        cfg = {}
    cfg["kind_value"] = _runtime_str(SCRAP_KIND_VALUE_KEY)
    return {k: str(v).strip() for k, v in cfg.items()}


def scrap_branch_configured() -> bool:
    """报废 feishu 分支是否就绪（领料通道已配置 + 分流键/控件 id 全齐）。"""
    if not feishu_channel_configured():
        return False
    cfg = _scrap_form_config()
    return all(cfg.get(k) for k in _SCRAP_FORM_KEYS)


async def _resolve_scrap_starter_user_id(db: AsyncSession, scrap: HardwareScrap) -> str:
    """报废发起人 → 飞书 user_id（实例发起人锚点，口径同领料
    _resolve_starter_user_id）：requested_by_user_id → identity.users
    .feishu_user_id 优先，缺则按 requested_by_open_id 反查，仍缺原值兜底。"""
    from sqlalchemy import text

    if scrap.requested_by_user_id is not None:
        row = (
            await db.execute(
                text(
                    "select feishu_user_id from identity.users "
                    "where id = :uid and is_deleted = false limit 1"
                ),
                {"uid": scrap.requested_by_user_id},
            )
        ).first()
        if row and row[0]:
            return str(row[0])
    if scrap.requested_by_open_id:
        row = (
            await db.execute(
                text(
                    "select feishu_user_id from identity.users "
                    "where feishu_open_id = :oid and is_deleted = false limit 1"
                ),
                {"oid": scrap.requested_by_open_id},
            )
        ).first()
        if row and row[0]:
            return str(row[0])
        return str(scrap.requested_by_open_id)
    return ""


async def _resolve_scrap_starter_open_id(db: AsyncSession, scrap: HardwareScrap) -> str:
    """报废发起人 → **仓储应用作用域** open_id（口径同 _resolve_starter_open_id）。"""
    from sqlalchemy import text

    feishu_user_id = ""
    if scrap.requested_by_user_id is not None:
        row = (
            await db.execute(
                text(
                    "select feishu_user_id from identity.users "
                    "where id = :uid and is_deleted = false limit 1"
                ),
                {"uid": scrap.requested_by_user_id},
            )
        ).first()
        if row and row[0]:
            feishu_user_id = str(row[0])
    oid = str(getattr(scrap, "requested_by_open_id", "") or "").strip()
    if not feishu_user_id and oid:
        row = (
            await db.execute(
                text(
                    "select feishu_user_id from identity.users "
                    "where feishu_open_id = :oid and is_deleted = false limit 1"
                ),
                {"oid": oid},
            )
        ).first()
        if row and row[0]:
            feishu_user_id = str(row[0])

    candidate = feishu_user_id or oid
    resolved = await _resolve_warehouse_scope_open_id(candidate)
    if resolved:
        return resolved
    return oid if oid.startswith("ou_") else ""


class _ScrapFeishuApprovalChannel(FeishuApprovalChannel):
    """报废 feishu 审批通道：共用领料 definition + 「主管及以上审批」节点。

    表单走报废分支（分流键选项 value + 五个顶层普通控件）；指定审批人必传
    node_approver_user_id_list；uuid 幂等；发起人按 identity 解析（不再拿
    open_id 充当 user_id）。"""

    name = "feishu"

    async def submit_scrap(
        self, db: AsyncSession, scrap: HardwareScrap, items: list[dict[str, Any]]
    ) -> str:
        from app.platform.integrations.feishu.approval import (
            ApprovalAPIError,
            create_instance,
        )

        cfg = _scrap_form_config()
        missing = [k for k in _SCRAP_FORM_KEYS if not cfg.get(k)]
        if missing:
            raise ApprovalChannelError(
                f"报废分支未配置（缺 {','.join(missing)}）：请在飞书后台为"
                "「福兴电子领/退料单审批」添加报废分支，并将选项 value/控件 id 填入"
                " env（HARDWARE_SCRAP_KIND_VALUE / HARDWARE_SCRAP_FORM_WIDGETS）后重试"
            )

        app_id, app_secret = self._credentials()
        if not app_id or not app_secret:
            raise ApprovalChannelError(
                "仓储应用审批凭证未配置（WAREHOUSE_FEISHU_APP_ID/SECRET）"
            )

        starter_open_id = await _resolve_scrap_starter_open_id(db, scrap)
        if not starter_open_id:
            raise ApprovalChannelError(
                "发起人飞书 open_id 未解析（identity.users.feishu_open_id 缺失），无法代发起审批"
            )

        # 审批人为发起人自选（主管及以上）：必须随实例指定，否则节点无人可批
        approver_uid = str(scrap.approver_user_id or "").strip()
        if not approver_uid:
            raise ApprovalChannelError("未选择审批人（主管及以上），请重新提交并选择审批人")
        approver_open_id = await _to_open_id(db, approver_uid)
        if not approver_open_id:
            raise ApprovalChannelError(
                f"审批人飞书 open_id 未解析（user_id={approver_uid}），请确认人员已同步"
            )
        node_id = get_approver_node_id() or APPROVER_NODE_ID

        from app.modules.warehouse.hardware.scrap import SCRAP_REASON_LABELS

        # 2026-11-30 统一口径：报废出库表单改为与领料-平台同构的单物资明细
        # （类别/名称/规格/单位/可报废量/报废量/位号 + 报废原因），不再是
        # 部门/发起人/单号/多行汇总的旧结构。
        if len(items) != 1:
            raise ApprovalChannelError(
                f"报废审批仅支持单物资（当前 {len(items)} 行），请拆单后提交"
            )
        it = items[0]
        # 可报废量 = 实时可用（报废单为 draft，未计入预扣，取 available 即可）
        live_available = await _available_of_material(db, UUID(str(it["material_id"])))
        item_payload = {
            "category": it.get("category"),
            "material_name": it.get("material_name"),
            "spec": it.get("spec"),
            "unit": it.get("unit"),
            "location_no": it.get("location_no"),
            "available": float(live_available),
            "qty": it.get("quantity"),
        }
        form = build_branch_form(
            cfg["kind_value"],
            item_payload,
            qty_widget_id=SCRAP_QTY_WIDGET_ID,
            available_widget_id=SCRAP_AVAILABLE_WIDGET_ID,
            extra=[
                {
                    "id": SCRAP_REASON_WIDGET_ID,
                    "type": "textarea",
                    "value": (
                        f"{SCRAP_REASON_LABELS.get(scrap.scrap_reason, scrap.scrap_reason)}"
                        f"：{scrap.reason_note or '-'}"
                    ),
                },
            ],
        )
        # uuid 幂等：scrap.id 派生（重试不重单）
        idempotency = str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"hardware-scrap:{scrap.id}"))
        try:
            instance_code = await create_instance(
                self.approval_code,
                initiator_open_id=starter_open_id,
                form=_form_json(form),
                app_id=app_id,
                app_secret=app_secret,
                uuid=idempotency,
                node_approver_open_id_list=[{"key": node_id, "value": [approver_open_id]}],
            )
        except ApprovalAPIError as exc:
            raise ApprovalChannelError(f"飞书报废审批实例创建失败: {exc}") from exc
        scrap.approval_channel = "feishu"
        scrap.approval_instance_code = instance_code
        scrap.approval_status = "pending"
        await db.flush()
        return instance_code

    async def poll_scrap_result(
        self, db: AsyncSession, scrap: HardwareScrap
    ) -> str | None:
        from app.platform.integrations.feishu.approval import (
            ApprovalAPIError,
            get_instance,
        )

        if not scrap.approval_instance_code:
            return None
        app_id, app_secret = self._credentials()
        try:
            instance = await get_instance(
                scrap.approval_instance_code, app_id=app_id, app_secret=app_secret
            )
        except ApprovalAPIError as exc:
            logger.warning("五金报废审批轮询失败 scrap=%s: %s", scrap.scrap_no, exc)
            return None
        status = str(instance.get("status") or "")
        if status == "APPROVED":
            return "approved"
        if status == "REJECTED":
            return "rejected"
        if status == "CANCELED":
            return "canceled"
        return None


def get_scrap_approval_channel() -> _ScrapFeishuApprovalChannel | None:
    """报废审批通道工厂：领料 feishu 通道已配置且报废分支配置齐全 → feishu
    通道（提交即把审批单发给所选审批人，审批人也可改在平台点通过）；否则
    None（未配置分支：approval_channel=manual，审批人在平台点通过）。"""
    if not scrap_branch_configured():
        return None
    return _ScrapFeishuApprovalChannel(get_approval_code())


# ── 退料审批（2026-11-26：从已发料领料单发起退料，复用「五金库退料-平台」
#    普通控件分支——明细表 fieldList API 不可写，同领料平台分支口径）──

_RETURN_FORM_KEYS = ("kind_value",)


def _return_form_config() -> dict[str, str]:
    """退料-平台分支配置（env → 控件 id 映射）。

    HARDWARE_RETURN_KIND_VALUE：分流键「五金库退料-平台」选项 value
    HARDWARE_RETURN_FORM_WIDGETS：六控件 id JSON
    {"dept":..,"starter":..,"source_req_no":..,"items":..,"return_no":..,"reason":..}
    （退料部门/退料人/原领料单号/退料明细/退库单号/退料说明）
    """
    import json as _json

    raw = _runtime_str(RETURN_FORM_WIDGETS_KEY)
    try:
        cfg: dict[str, Any] = dict(_json.loads(raw)) if raw else {}
    except ValueError:
        logger.warning("HARDWARE_RETURN_FORM_WIDGETS 非法 JSON，按未配置处理")
        cfg = {}
    cfg["kind_value"] = _runtime_str(RETURN_KIND_VALUE_KEY)
    return {k: str(v).strip() for k, v in cfg.items()}


def return_branch_configured() -> bool:
    """退料-平台分支是否就绪（领料通道已配置 + 分流键/控件 id 全齐）。"""
    if not feishu_channel_configured():
        return False
    cfg = _return_form_config()
    return all(cfg.get(k) for k in _RETURN_FORM_KEYS)


async def _resolve_return_starter_open_id(
    db: AsyncSession, ret: Any, req: Any = None
) -> str:
    """退料发起人 → **仓储应用作用域** open_id（口径同 _resolve_starter_open_id）。

    依次按 ret.returned_by_open_id / req.applicant_user_id / ret.created_by 反查
    identity.users 拿到 feishu_user_id，再用仓储应用凭证换仓储作用域 open_id，
    避免把其他应用作用域的 open_id 直接传给审批 create_instance 触发 cross-app。
    """
    from sqlalchemy import text

    feishu_user_id = ""
    raw_oid = str(getattr(ret, "returned_by_open_id", "") or "").strip()
    if raw_oid:
        if raw_oid.startswith("ou_"):
            row = (
                await db.execute(
                    text(
                        "select feishu_user_id from identity.users "
                        "where feishu_open_id = :oid and is_deleted = false limit 1"
                    ),
                    {"oid": raw_oid},
                )
            ).first()
            if row and row[0]:
                feishu_user_id = str(row[0])
        else:
            feishu_user_id = raw_oid

    if not feishu_user_id:
        for uid in (
            getattr(req, "applicant_user_id", None) if req is not None else None,
            getattr(ret, "created_by", None),
        ):
            if uid is None:
                continue
            row = (
                await db.execute(
                    text(
                        "select feishu_user_id from identity.users "
                        "where id = :uid and is_deleted = false limit 1"
                    ),
                    {"uid": uid},
                )
            ).first()
            if row and row[0]:
                feishu_user_id = str(row[0])
                break

    if feishu_user_id:
        resolved = await _resolve_warehouse_scope_open_id(feishu_user_id)
        if resolved:
            return resolved
    # 兜底：若 raw_oid 本身已是仓储应用作用域的 ou_（如飞书自建领料单带回）
    if raw_oid.startswith("ou_"):
        return raw_oid
    return ""


class _ReturnFeishuApprovalChannel(FeishuApprovalChannel):
    """退料 feishu 审批通道：共用领料 definition + 「主管及以上审批」节点。

    表单走「五金库退料-平台」分支（分流键选项 value + 六个顶层普通控件，
    2026-11-26 真机验证可写）；指定审批人必传 node_approver_user_id_list；
    uuid 幂等；发起人按 identity 解析（退料人）。"""

    name = "feishu"

    async def submit_return(
        self, db: AsyncSession, ret: Any, req: Any
    ) -> str:
        from app.platform.integrations.feishu.approval import (
            ApprovalAPIError,
            create_instance,
        )

        cfg = _return_form_config()
        missing = [k for k in _RETURN_FORM_KEYS if not cfg.get(k)]
        if missing:
            raise ApprovalChannelError(
                f"退料-平台分支未配置（缺 {','.join(missing)}）：请在飞书后台为"
                "「福兴电子领/退料单审批」添加该分支，并将选项 value/控件 id 填入"
                " env（HARDWARE_RETURN_KIND_VALUE / HARDWARE_RETURN_FORM_WIDGETS）后重试"
            )

        app_id, app_secret = self._credentials()
        if not app_id or not app_secret:
            raise ApprovalChannelError(
                "仓储应用审批凭证未配置（WAREHOUSE_FEISHU_APP_ID/SECRET）"
            )

        # 退料人 → 仓储应用作用域 open_id（飞书 open_id 按应用隔离）
        starter_open_id = await _resolve_return_starter_open_id(db, ret, req=req)
        if not starter_open_id:
            raise ApprovalChannelError(
                "退料人飞书 open_id 未解析（请确认申请人或当前登录人已同步飞书账号），无法代发起审批"
            )

        approver_uid = str(ret.approver_user_id or "").strip()
        if not approver_uid:
            raise ApprovalChannelError("未选择审批人（主管及以上），请重新提交并选择审批人")
        approver_open_id = await _to_open_id(db, approver_uid)
        if not approver_open_id:
            raise ApprovalChannelError(
                f"审批人飞书 open_id 未解析（user_id={approver_uid}），请确认人员已同步"
            )
        node_id = get_approver_node_id() or APPROVER_NODE_ID

        # 2026-11-30 统一口径：退料-平台表单改为与领料-平台同构的单物资明细
        # （类别/名称/规格/单位/可退量/退料量/位号），不再用部门/退料人/
        # 原领料单号/多行汇总的旧结构。
        rows = list(ret.items or [])
        if len(rows) != 1:
            raise ApprovalChannelError(
                f"退料审批仅支持单物资（当前 {len(rows)} 行），请拆单后提交"
            )
        row0 = rows[0]
        mid = row0.get("material_id")
        material = await db.get(HardwareMaterial, UUID(str(mid))) if mid else None
        # 可退量：优先按原领料单可退额度（实发 − 已退/在退，排除本单自身占用），
        # 与退料弹窗展示口径一致；无关联领料单时才回退物料库存可用量。
        returnable_qty: float
        if req is not None and mid:
            from app.modules.warehouse.hardware import return_flow

            quota = await return_flow.collect_requisition_quota(db, req)
            base = quota.get(str(mid))
            if base is not None:
                own_qty = (
                    float(row0.get("quantity") or 0)
                    if ret.status in return_flow._RESERVING_STATUSES
                    else 0.0
                )
                returnable_qty = max(base["issued"] - (base["returned"] - own_qty), 0.0)
            else:
                returnable_qty = float(await _available_of_material(db, UUID(str(mid))))
        else:
            returnable_qty = (
                float(await _available_of_material(db, UUID(str(mid)))) if mid else 0.0
            )
        item_payload = {
            "category": material.category if material else "",
            "material_name": row0.get("name") or (material.name if material else ""),
            "spec": row0.get("spec") or (material.spec if material else ""),
            "unit": row0.get("unit") or (material.unit if material else ""),
            "location_no": getattr(material, "location_no", None) or "",
            "available": returnable_qty,
            "qty": row0.get("quantity"),
        }
        form = build_branch_form(
            cfg["kind_value"],
            item_payload,
            qty_widget_id=RETURN_QTY_WIDGET_ID,
            available_widget_id=RETURN_AVAILABLE_WIDGET_ID,
            # 退料说明控件在飞书后台可能被删（60022 控件不存在会整单失败）；
            # 仅当该控件确实存在于审批定义时才附带，否则跳过——说明仍存平台库。
            extra=(
                [
                    {
                        "id": RETURN_REASON_WIDGET_ID,
                        "type": "textarea",
                        "value": (ret.remark or "").strip() or "-",
                    }
                ]
                if await _widget_exists(self.approval_code, RETURN_REASON_WIDGET_ID)
                else None
            ),
        )
        idempotency = str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"hardware-return:{ret.id}"))
        try:
            instance_code = await create_instance(
                self.approval_code,
                initiator_open_id=starter_open_id,
                form=_form_json(form),
                app_id=app_id,
                app_secret=app_secret,
                uuid=idempotency,
                node_approver_open_id_list=[{"key": node_id, "value": [approver_open_id]}],
            )
        except ApprovalAPIError as exc:
            raise ApprovalChannelError(f"飞书退料审批实例创建失败: {exc}") from exc
        ret.approval_channel = "feishu"
        ret.approval_instance_code = instance_code
        ret.approval_status = "pending"
        await db.flush()
        return instance_code

    async def poll_return_result(
        self, db: AsyncSession, ret: Any
    ) -> str | None:
        from app.platform.integrations.feishu.approval import (
            ApprovalAPIError,
            get_instance,
        )

        if not ret.approval_instance_code:
            return None
        app_id, app_secret = self._credentials()
        try:
            instance = await get_instance(
                ret.approval_instance_code, app_id=app_id, app_secret=app_secret
            )
        except ApprovalAPIError as exc:
            logger.warning("五金退料审批轮询失败 return=%s: %s", ret.return_no, exc)
            return None
        status = str(instance.get("status") or "")
        if status == "APPROVED":
            return "approved"
        if status == "REJECTED":
            return "rejected"
        if status == "CANCELED":
            return "canceled"
        return None


def get_return_approval_channel() -> _ReturnFeishuApprovalChannel | None:
    """退料审批通道工厂：领料 feishu 通道已配置且退料-平台分支配置齐全 → feishu
    通道（提交即把审批单发给所选审批人）；否则 None（未配置分支：
    approval_channel=manual，审批人在平台点通过）。"""
    if not return_branch_configured():
        return None
    return _ReturnFeishuApprovalChannel(get_approval_code())


async def _resolve_return_starter_user_id(db: AsyncSession, ret: Any) -> str:
    """退料发起人 → 飞书 user_id（撤回实例的发起人锚点）：returned_by_open_id
    按 identity 反查 feishu_user_id；查不到时兜底查 created_by / 原领料单申请人。"""
    from sqlalchemy import text

    oid = str(getattr(ret, "returned_by_open_id", "") or "").strip()
    if oid:
        if not oid.startswith("ou_"):
            return oid
        row = (
            await db.execute(
                text(
                    "select feishu_user_id from identity.users "
                    "where feishu_open_id = :oid and is_deleted = false limit 1"
                ),
                {"oid": oid},
            )
        ).first()
        if row and row[0]:
            return str(row[0])

    uid_candidates: list[Any] = [getattr(ret, "created_by", None)]
    req_id = getattr(ret, "requisition_id", None)
    if req_id is not None:
        req = await db.get(HardwareRequisition, req_id)
        if req is not None and req.applicant_user_id is not None:
            uid_candidates.insert(0, req.applicant_user_id)
    for uid in uid_candidates:
        if uid is None:
            continue
        row = (
            await db.execute(
                text(
                    "select feishu_user_id from identity.users "
                    "where id = :uid and is_deleted = false limit 1"
                ),
                {"uid": uid},
            )
        ).first()
        if row and row[0]:
            return str(row[0])
    return oid


async def cancel_return_approval(db: AsyncSession, ret: Any) -> bool:
    """平台通过/驳回/撤回退料单时撤回飞书待审实例（best-effort）。

    只对 feishu 通道且审批未决（approval_status 空/pending）的单生效；撤回
    失败不阻断本地操作，只留备注。调用方在之后按业务结论覆写 approval_status。
    """
    if getattr(ret, "approval_channel", None) != "feishu":
        return False
    if str(getattr(ret, "approval_status", "") or "") not in ("", "pending"):
        return False
    code = str(getattr(ret, "approval_instance_code", "") or "")
    approval_code = get_approval_code()
    app_id, app_secret = FeishuApprovalChannel._credentials()
    if not (code and approval_code and app_id and app_secret):
        return False
    user_id = await _resolve_return_starter_user_id(db, ret)
    if not user_id:
        return False
    ok = await cancel_approval_instance(
        approval_code, code, user_id, app_id=app_id, app_secret=app_secret
    )
    ret.approval_status = "cancelled"
    if not ok:
        ret.remark = (
            f"{ret.remark or ''}；飞书实例撤回失败（可能已审批或定义未开撤销）"
        ).strip("；")
    await db.flush()
    return ok


# ── 提交编排（API 层 submit 后调用；feishu 失败上抛，由 API 回滚草稿）──


async def submit_approval(db: AsyncSession, req: HardwareRequisition) -> str | None:
    """领料单提交审批：按配置走通道；feishu 失败上抛（不降级、不阻断重试）。"""
    items = await _load_items(db, req)
    channel = get_approval_channel()
    try:
        ref = await channel.submit(db, req, items)
    except ApprovalChannelError:
        # 2026-11-19 拍板：feishu 通道失败**不再静默降级 manual**——审批没真正
        # 发起时不要让单据停在「等审批」假象里；异常上抛由 API 层回滚草稿。
        logger.exception("五金领料审批提交失败: req=%s channel=%s", req.req_no, channel.name)
        raise
    logger.info("五金领料审批已提交: req=%s channel=%s ref=%s", req.req_no, channel.name, ref)
    return ref


async def _load_items(db: AsyncSession, req: HardwareRequisition) -> list[dict[str, Any]]:
    """单据明细 → 审批表单行（含提交时可领快照）。

    可领量 = 当前 available + 本行 need_qty（提交已预扣，加回本行即预扣前面向
    申请人的可领量，与申领当时所见一致）。
    """
    from sqlalchemy import select

    from app.modules.warehouse.hardware.models import HardwareRequisitionItem
    from app.modules.warehouse.hardware.service import available_of_material

    rows = (
        await db.execute(
            select(HardwareRequisitionItem).where(
                HardwareRequisitionItem.requisition_id == req.id,
                HardwareRequisitionItem.is_deleted.is_(False),
            )
        )
    ).scalars().all()
    items = []
    for row in rows:
        material = await db.get(HardwareMaterial, row.material_id)
        available = await available_of_material(db, row.material_id) + row.need_qty
        items.append(
            {
                "material_name": material.name if material else "-",
                "spec": material.spec if material else None,
                "unit": material.unit if material else None,
                "category": material.category if material else None,
                "code": material.code if material else None,
                "location_no": (getattr(material, "location_no", None) or "") if material else "",
                "need_qty": float(row.need_qty),
                "available": float(available),
            }
        )
    return items


# ── 系统内取消 → 撤回飞书实例（best-effort）──


async def cancel_approval(db: AsyncSession, req: HardwareRequisition) -> bool:
    """系统内取消领料单时撤回飞书待审实例（best-effort）。

    只对 feishu 通道且审批未决（approval_status 空/pending）的单生效；撤回
    失败（定义未开「允许撤销」/已审批）不阻断本地取消，只留备注。成功后
    approval_status 落 cancelled，轮询/事件不再把它当待审单。
    """
    import traceback

    # 诊断留痕：飞书实例出现"发起人自动撤回"且平台无显式取消操作时，
    # 靠这条栈定位是谁触发的（DEBUG 级；format_stack 有开销，需按级别门控）。
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug(
            "[撤回诊断] cancel_approval 被调用: req=%s status=%s approval_status=%s\n%s",
            getattr(req, "req_no", "?"),
            getattr(req, "status", "?"),
            getattr(req, "approval_status", "?"),
            "".join(traceback.format_stack(limit=10)),
        )

    if getattr(req, "approval_channel", None) != "feishu":
        return False
    if str(getattr(req, "approval_status", "") or "") not in ("", "pending"):
        return False
    code = str(getattr(req, "approval_instance_code", "") or "")
    approval_code = get_approval_code()
    app_id, app_secret = FeishuApprovalChannel._credentials()
    if not (code and approval_code and app_id and app_secret):
        return False
    user_id = await _resolve_starter_user_id(db, req)
    if not user_id:
        return False
    ok = await cancel_approval_instance(
        approval_code, code, user_id, app_id=app_id, app_secret=app_secret
    )
    req.approval_status = "cancelled"
    if not ok:
        req.approval_note = (
            (req.approval_note or "") + "；飞书实例撤回失败（可能已审批或定义未开撤销）"
        ).strip("；")
    await db.flush()
    return ok


# ── feishu 结果轮询兜底（scheduled.py 定时任务调用）──


async def poll_pending_approvals(db: AsyncSession, *, now: datetime | None = None) -> dict[str, int]:
    """增量拉取 feishu 通道待审批领料单的审批结果并同步状态机。

    只处理 approval_channel=feishu 的单（manual 通道结果由人直写，不在此列）。
    状态迁移**委托事件回流同一个 ``approval_ingest._apply_status``**（2026-12-28）：
    此前这里自己写了一套「approved → 只 approve」，而事件路径是 approve+issue
    实扣（2026-11-19 拍板：实例 APPROVED=仓管已在飞书办理发料）。事件一丢走
    轮询，货发出去了单据却停在 approved、预扣挂着、库存不减。同一触发只能有
    一种结果；轮询与事件只差备注留痕（source）。

    轮询范围除 pending 外，还包括**紧急单先发后批**已发料但审批未闭环的
    （issued + urgent + approval_status=pending）——此前只查 pending，这类单
    的审批闭环只能靠事件，事件一丢就永远挂「待审批」。

    逐单 SAVEPOINT 隔离：一张单出库失败只回滚它自己、下轮重试，不拖累同轮
    其它单据。
    """
    from sqlalchemy import or_, select

    from app.modules.warehouse.hardware import (
        approval_ingest as ai,  # 延迟导入：ingest 模块级 import 本模块
    )

    channel = get_approval_channel()
    if not isinstance(channel, FeishuApprovalChannel):
        return {"checked": 0, "approved": 0, "rejected": 0, "cancelled": 0}  # 未配置 feishu 通道
    pending = (
        await db.execute(
            select(HardwareRequisition).where(
                HardwareRequisition.approval_channel == "feishu",
                HardwareRequisition.is_deleted.is_(False),
                or_(
                    HardwareRequisition.status == "pending",
                    (
                        (HardwareRequisition.status == "issued")
                        & (HardwareRequisition.req_type == "urgent")
                        & (HardwareRequisition.approval_status == "pending")
                    ),
                ),
            )
        )
    ).scalars().all()
    stats = {"checked": len(pending), "approved": 0, "rejected": 0, "cancelled": 0}
    for req in pending:
        result = await channel.poll_result(db, req)
        if result is None:
            continue
        try:
            async with db.begin_nested():  # savepoint：失败只回滚本单
                inst_status, stat_key = _POLL_RESULT[result]
                await ai._apply_status(
                    db, req, inst_status,
                    approver="飞书审批", source="轮询同步",
                )
                stats[stat_key] += 1
        except Exception:  # noqa: BLE001 — 单据原状态保留，下轮重试；不拖累同轮其它单
            logger.exception(
                "五金领料审批轮诔回写失败，下轮重试: req=%s result=%s", req.req_no, result,
            )
    return stats


#: 轮询结果 → (飞书实例状态, 统计键)。飞书拼 canceled、统计键沿用 cancelled，
#: 不能拿 result 直接当 stats 的键（单测实测 KeyError 被 except 吞掉、撤回计数恒 0）
_POLL_RESULT = {
    "approved": ("APPROVED", "approved"),
    "rejected": ("REJECTED", "rejected"),
    "canceled": ("CANCELED", "cancelled"),
}


# ── 报废审批：feishu 结果轮询兜底 + 平台通过/驳回/撤回 → 撤回实例（best-effort）──


async def poll_pending_scraps(db: AsyncSession) -> dict[str, int]:
    """拉取 feishu 通道待审批报废单的审批结果并同步状态机。

    approved → approve_scrap + execute_scrap（与事件回流同口径：实例 APPROVED
    =仓管已在飞书办理节点完成出库，预扣转实扣）；rejected → reject_scrap；
    canceled → cancel_scrap（实例已被发起人撤回，释放预扣——2026-12-28 前轮询
    不认 CANCELED，撤回事件一丢单据就永远 pending、额度被白占）。manual 通道
    单不在此列（审批人在平台点通过）。

    逐单 SAVEPOINT 隔离：一张单扣减失败（指定批次失效等）只回滚它自己、保持
    待审批等下轮重试；此前异常直接冲出循环，同轮已处理的其它报废单跟着回滚、
    退料轮询不再执行，一张坏单就能把整条审批轮询冻结。
    """
    from sqlalchemy import select

    from app.modules.warehouse.hardware import scrap as scrap_service

    channel = get_scrap_approval_channel()
    if channel is None:
        return {"checked": 0, "approved": 0, "rejected": 0, "cancelled": 0}
    pending = (
        await db.execute(
            select(HardwareScrap).where(
                HardwareScrap.approval_channel == "feishu",
                HardwareScrap.status == "pending",
                HardwareScrap.is_deleted.is_(False),
            )
        )
    ).scalars().all()
    stats = {"checked": len(pending), "approved": 0, "rejected": 0, "cancelled": 0}
    for scrap in pending:
        result = await channel.poll_scrap_result(db, scrap)
        if result is None:
            continue
        try:
            async with db.begin_nested():  # savepoint：失败只回滚本单
                if result == "approved":
                    await scrap_service.approve_scrap(
                        db, scrap.id,
                        approved_by=scrap.approver_name or "飞书审批",
                    )
                    await scrap_service.execute_scrap(
                        db, scrap.id, executed_by="飞书审批·仓管办理"
                    )
                    stats["approved"] += 1
                elif result == "rejected":
                    await scrap_service.reject_scrap(
                        db, scrap.id,
                        rejected_by=scrap.approver_name or "飞书审批",
                        reason="飞书审批驳回（轮询同步）",
                    )
                    stats["rejected"] += 1
                elif result == "canceled":
                    await scrap_service.cancel_scrap(
                        db, scrap.id, withdraw_instance=False
                    )
                    stats["cancelled"] += 1
        except Exception:  # noqa: BLE001 — 单据留在 pending，下轮重试；不拖累同轮其它单
            logger.exception(
                "五金报废审批轮诔回写失败，保持待审批下轮重试: scrap=%s result=%s",
                scrap.scrap_no, result,
            )
    return stats


async def poll_pending_returns(db: AsyncSession) -> dict[str, int]:
    """拉取 feishu 通道待审批退料单的审批结果并同步状态机。

    状态迁移委托事件回流同一个 ``approval_ingest._apply_return_status``
    （2026-12-28）：APPROVED=仓管已在飞书「办理」节点完成收料 → approve +
    accept 回加库存（2026-11-27 真机证实主管同意后任务流转到办理节点，办理
    完成实例才 APPROVED）；REJECTED → rejected；CANCELED → cancelled（实例已
    撤回，只改本地不调撤回接口）。manual 通道单不在此列（审批人在平台点通过）；
    飞书自建退料（channel 空）不在此列。逐单 SAVEPOINT 隔离，同领料轮询。
    """
    from sqlalchemy import select

    from app.modules.warehouse.hardware import (
        approval_ingest as ai,  # 延迟导入：ingest 模块级 import 本模块
    )

    channel = get_return_approval_channel()
    if channel is None:
        return {"checked": 0, "approved": 0, "rejected": 0, "cancelled": 0}
    pending = (
        await db.execute(
            select(HardwareReturn).where(
                HardwareReturn.approval_channel == "feishu",
                HardwareReturn.status == "pending",
                HardwareReturn.is_deleted.is_(False),
            )
        )
    ).scalars().all()
    stats = {"checked": len(pending), "approved": 0, "rejected": 0, "cancelled": 0}
    for ret in pending:
        result = await channel.poll_return_result(db, ret)
        if result is None:
            continue
        try:
            async with db.begin_nested():  # savepoint：失败只回滚本单
                inst_status, stat_key = _POLL_RESULT[result]
                await ai._apply_return_status(db, ret, inst_status)
                stats[stat_key] += 1
        except Exception:  # noqa: BLE001 — 单据留在 pending，下轮重试；不拖累同轮其它单
            logger.exception(
                "五金退料审批轮诔回写失败，保持待审批下轮重试: return=%s result=%s",
                ret.return_no, result,
            )
    return stats


async def cancel_scrap_approval(db: AsyncSession, scrap: HardwareScrap) -> bool:
    """平台通过/驳回/撤回报废单时撤回飞书待审实例（best-effort）。

    只对 feishu 通道且审批未决（approval_status 空/pending）的单生效；撤回
    失败（定义未开「允许撤销」/已审批）不阻断本地操作，只留备注。调用方在
    之后按业务结论覆写 approval_status（通过/驳回），撤回路径保留 cancelled。
    """
    if getattr(scrap, "approval_channel", None) != "feishu":
        return False
    if str(getattr(scrap, "approval_status", "") or "") not in ("", "pending"):
        return False
    code = str(getattr(scrap, "approval_instance_code", "") or "")
    approval_code = get_approval_code()
    app_id, app_secret = FeishuApprovalChannel._credentials()
    if not (code and approval_code and app_id and app_secret):
        return False
    user_id = await _resolve_scrap_starter_user_id(db, scrap)
    if not user_id:
        return False
    ok = await cancel_approval_instance(
        approval_code, code, user_id, app_id=app_id, app_secret=app_secret
    )
    scrap.approval_status = "cancelled"
    if not ok:
        scrap.remark = (
            f"{scrap.remark or ''}；飞书实例撤回失败（可能已审批或定义未开撤销）"
        ).strip("；")
    await db.flush()
    return ok
