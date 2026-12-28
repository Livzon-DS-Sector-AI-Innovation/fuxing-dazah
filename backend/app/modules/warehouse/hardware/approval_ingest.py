"""五金库领/退料审批实例摄取（飞书发单入口，二期）。

事件驱动主通道（approval.instance.* WS 长连接，处理器注册在文件底部）
+ 低频轮询对账兜底（scheduled.reconcile_recent_instances）：
- 领料实例（领/退料=五金库领料）→ PENDING 即建领料单（预扣生效防审批窗口
  被抢），审批结果事件驱动状态机；缺料拒收 + 飞书私发卡片通知发起人。
- 退料实例（五金库退料）→ 建退库草稿（不动账），审批通过后仓管系统内
  accept 批次回加。
幂等键 = approval_instance_code（领料单/退库单各存一列），事件重推与对账
扫描重复摄取零副作用。

表单值按「快照文本」假设解析（引用多维表格控件实例存字段文本），物资匹配
走 名称+规格 = 平台唯一键；首条真机单前为观察模式——解析失败/未识别行以
INFO 落原始 JSON，按日志修正 _text/_parse_field_list 即可（2026-11-11 待实测项）。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.warehouse.hardware import service as hw_service
from app.modules.warehouse.hardware.approval_channel import get_approval_code
from app.modules.warehouse.hardware.models import (
    HardwareMaterial,
    HardwareRequisition,
    HardwareRequisitionItem,
    HardwareReturn,
    HardwareScrap,
)
from app.modules.warehouse.hardware.schemas import (
    RequisitionCreate,
    RequisitionItemIn,
)

logger = logging.getLogger(__name__)

# 审批定义「福兴电子领/退料单审批」控件 ID
KIND_WIDGET_ID = "widget17942773552310001"  # 单选：五金库领料/五金库退料/平台
DETAIL_WIDGET_ID = "widget17942790533710001"  # 明细 fieldList

# 「是否紧急」+「紧急原因」（2026-11-20 改版：紧急领料打标，与 approval_channel
# 同源；紧急原因仅 是否紧急=是 时显示/必填，退料分支无这两个控件）
URGENT_WIDGET_ID = "widget17951544578680001"
URGENT_VALUE_YES = "mwokm4ng-jf0ljqu7rwb-0"
URGENT_REASON_WIDGET_ID = "widget17951566636350001"

# 位号控件：飞书定义里 display_condition=null（5 个分支全显示 + required=true），
# 所以人工填单也被强制要填。**人工分支的位号不可信**——它是申请人手打的，
# 而位号本应是物资目录里的固定属性（ABS三通 = G-4）。平台代发起分支由
# build_branch_form 用 material.location_no 自动写，那才是唯一事实源。
# 因此这里只解析出来留痕/做软校验，绝不拿它去覆盖物料主数据。
LOCATION_NO_WIDGET_ID = "widget17960025436550001"

# 「五金库领料-平台」分支：普通控件六个顶层字段（系统代发起写入，2026-11-19）
PLATFORM_KIND_TEXT = "平台"
PLATFORM_NAME_WIDGET_ID = "widget17950811558710001"
PLATFORM_SPEC_WIDGET_ID = "widget17950811686580001"
PLATFORM_QTY_WIDGET_ID = "widget17950812036890001"

# 分支选项 value（分流键「领/退料」的 option value，读回为文本时用它精确判别）
# 2026-12-01：新增「五金库报废出库-填报」（员工自助）后，光靠文本里的「平台」
# 二字已无法区分三个报废入口，改为 value 优先、文本兜底。
KIND_VALUE_REQUISITION = "mwa2erxb-pjfkprp9r9e-0"   # 五金库领料（人工明细表）
KIND_VALUE_RETURN = "mwbvpcpg-zevsx2cn1yc-1"        # 五金库退料（人工明细表）
KIND_VALUE_PLATFORM = "mwncy1jd-m87rnkvo2p-1"       # 五金库领料-平台（系统代发）
KIND_VALUE_SCRAP = "mwvqdhs9-0nli58dxkvpi-1"        # 五金库报废出库（系统代发）
KIND_VALUE_RETURN_PLATFORM = "mwwtxxt0-j8eb62y93t-1"  # 五金库退料-平台（系统代发）
# 五金库报废出库-填报（员工自助，2026-12-01 新增）：**运行时配置**，
# 飞书后台建好后把选项 value 填进运行参数，未配置时该分支不启用。
SCRAP_FILL_KIND_VALUE_KEY = "hardware_scrap_fill_kind_value"

KIND_REQUISITION = "领料"
KIND_RETURN = "退料"
KIND_SCRAP = "报废"


class IngestError(Exception):
    """实例不可摄取（表单解析失败/物资不匹配等）——记日志跳过，不重试。"""


@dataclass
class ParsedForm:
    kind: str  # KIND_REQUISITION / KIND_RETURN / KIND_SCRAP
    rows: list[dict[str, Any]] = field(default_factory=list)  # [{name, spec, unit?, quantity}]
    linked_code: str = ""  # 退料：关联领料审批实例 code（货对板校验锚点）
    raw: str = ""  # 原始 form JSON（观察模式）
    platform: bool = False  # 五金库领料-平台分支（系统代发起：顶层普通控件）
    urgent: bool = False  # 是否紧急=是（紧急单：仓管可审批前发料）
    urgent_reason: str = ""  # 紧急原因（urgent=是 时必填）
    location_no: str = ""  # 人工填单的位号（仅留痕，不覆盖物料主数据）
    # 报废-填报分支（员工自助）：报废原因自由文本原文
    scrap_reason_note: str = ""


# ── 表单解析（防御式：文本/对象值两形态兼容）──


def _text(v: Any) -> str:
    """控件值 → 文本（兼容 str / {"text": ..} / [{"text": ..}] 形态）。"""
    if v is None:
        return ""
    if isinstance(v, dict):
        return str(v.get("text") or v.get("value") or "").strip()
    if isinstance(v, list):
        return "".join(
            _text(i) if isinstance(i, (dict, list)) else str(i) for i in v
        ).strip()
    return str(v).strip()


def _branch_option_key(w: dict[str, Any]) -> str:
    """分流键控件的**选项 key**（radioV2 的 option.key / 历史实例的完整 value）。

    飞书实例读回时 ``value`` 是展示文本、真正的选项 key 在 ``option.key``；
    而平台代发/API 回写时两者都可能是 key。这里统一抽出 key，抽不到就退回文本。
    """
    opt = w.get("option")
    if isinstance(opt, dict):
        key = opt.get("key")
        if key:
            return str(key).strip()
    if isinstance(opt, list) and opt:
        first = opt[0]
        if isinstance(first, dict) and first.get("value"):
            return str(first["value"]).strip()
    return _text(w.get("value"))


def _kind_from_value(v: Any, option_key: str = "") -> str | None:
    """分流键值 → 单据类型。

    优先按**选项 key** 精确匹配（2026-12-01：新增报废-填报分支后，文本判别
    已不可靠）；key 不认识时再按文本关键字兜底（兼容历史实例与未登记的选项）。
    """
    raw = _text(v)
    for key in (option_key, raw):
        if not key:
            continue
        by_value = {
            KIND_VALUE_REQUISITION: KIND_REQUISITION,
            KIND_VALUE_PLATFORM: KIND_REQUISITION,
            KIND_VALUE_RETURN: KIND_RETURN,
            KIND_VALUE_RETURN_PLATFORM: KIND_RETURN,
            KIND_VALUE_SCRAP: KIND_SCRAP,
        }
        if key in by_value:
            return by_value[key]
        fill = _scrap_fill_kind_value()
        if fill and key == fill:
            return KIND_SCRAP
    # 文本兜底（历史实例/选项 value 未登记时）
    if "领料" in raw:
        return KIND_REQUISITION
    if "退料" in raw:
        return KIND_RETURN
    if "报废" in raw:
        return KIND_SCRAP
    return None


def _is_urgent_value(v: Any) -> bool:
    """「是否紧急」控件值 → bool（读回文本「是」与选项 value 双形态兼容）。"""
    s = _text(v)
    return bool(s) and (s == "是" or s == URGENT_VALUE_YES)


def _row_value(row: Any, *names: str) -> Any:
    """明细行内按控件名取值（行=list[widget] 或 dict）。"""
    if isinstance(row, dict):
        for n in names:
            if n in row:
                return row[n]
        return None
    if isinstance(row, list):
        for w in row:
            if isinstance(w, dict) and str(w.get("name") or "") in names:
                return w.get("value")
    return None


def _scrap_fill_kind_value() -> str:
    """「五金库报废出库-填报」分支的选项 value（运行参数，未配置=分支未启用）。"""
    try:
        from app.modules.warehouse.ops_config.runtime_store import runtime_store

        return str(runtime_store.get_value(SCRAP_FILL_KIND_VALUE_KEY) or "").strip()
    except Exception:  # noqa: BLE001 — 配置读取失败按未启用处理
        logger.warning("[摄取] 读取报废-填报分支配置失败", exc_info=True)
        return ""


def _pick_scrap_fill_rows(detail_lists: list[tuple[str, str, Any]]) -> list[dict[str, Any]]:
    """报废-填报分支的明细表 → [{name, spec, unit, quantity}]。

    优先取名字含「报废」的明细表，避免误取领料/退料明细（同一实例只会显示
    一个明细表，但防御式仍按名字挑选）。
    """
    for _wid, name, value in detail_lists:
        if "报废" in name:
            rows = _parse_field_list(value)
            if rows:
                return rows
    return []


def _parse_field_list(v: Any) -> list[dict[str, Any]]:
    """明细值 → [{name, spec, unit, quantity, linked_code?}]；数量缺失的行跳过并记原始。

    数量列名历经三次改版：数量 → 领取量 → 领料量（领料）→ 退料量（退料，2026-11-19
    双表明细）。退料行内「关联审批」connect 列 → linked_code（行级挂原领料单）。

    ``unit`` 为人工填单选出来的计量单位。它与物资目录的 4 个 radioV2 是**互相
    独立**的多维表格引用下拉，飞书没有跨字段联动，用户完全可能选「ABS三通 + 米」。
    这里保留原值供 ``_match_materials`` 做一致性校验，不再静默丢弃。
    """
    rows_out: list[dict[str, Any]] = []
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            v = None
    if not isinstance(v, list):
        logger.warning("[摄取] 明细值形态未识别: %s", json.dumps(v, ensure_ascii=False, default=str)[:400])
        return rows_out
    for row in v:
        name = _text(_row_value(row, "物资名称", "名称", "name"))
        spec = _text(_row_value(row, "规格型号", "规格", "spec"))
        unit = _text(_row_value(row, "计量单位", "单位", "unit"))
        # 数量列名：领料「领料量」/ 退料「退料量」/ 报废-填报「报废量」
        qty_raw = _row_value(
            row, "数量", "领取量", "领料量", "退料量", "报废量", "quantity"
        )
        try:
            qty = float(_text(qty_raw))
        except (TypeError, ValueError):
            logger.warning("[摄取] 明细行数量不可解析: name=%s raw=%s", name, qty_raw)
            continue
        if not name or qty <= 0:
            logger.warning("[摄取] 明细行缺名称或数量非正: name=%s qty=%s", name, qty)
            continue
        row_out: dict[str, Any] = {"name": name, "spec": spec, "quantity": qty}
        if unit:
            row_out["unit"] = unit
        linked = _extract_link_code(_row_value(row, "关联审批", "关联领料审批"))
        if linked:
            row_out["linked_code"] = linked
        rows_out.append(row_out)
    return rows_out


def _extract_link_code(v: Any) -> str:
    """关联审批控件值 → 实例 code（兼容 str / dict / list 形态）。"""
    if v is None:
        return ""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, dict):
        return str(v.get("instance_code") or v.get("code") or "").strip()
    if isinstance(v, list):
        for item in v:
            code = _extract_link_code(item)
            if code:
                return code
    return ""


def _parse_platform_rows(widgets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """平台分支（五金库领料-平台）→ 单行 [{name, spec, quantity}]。

    系统代发起走六个顶层普通控件（类别/名称/规格/单位/可领量/领料量）；按
    控件名优先、id 兜底取值（防定义改名）。数量非正 = 行无效（由调用方报错）。
    """
    def pick(*names: str, widget_id: str = "") -> Any:
        for w in widgets:
            if widget_id and str(w.get("id") or "") == widget_id:
                return w.get("value")
            if str(w.get("name") or "") in names:
                return w.get("value")
        return None

    name = _text(pick("名称", widget_id=PLATFORM_NAME_WIDGET_ID))
    spec = _text(pick("规格", widget_id=PLATFORM_SPEC_WIDGET_ID))
    qty_raw = pick("领料量", widget_id=PLATFORM_QTY_WIDGET_ID)
    try:
        qty = float(_text(qty_raw))
    except (TypeError, ValueError):
        logger.warning("[摄取] 平台分支领料量不可解析: raw=%s", qty_raw)
        return []
    if not name or qty <= 0:
        logger.warning("[摄取] 平台分支缺名称或数量非正: name=%s qty=%s", name, qty)
        return []
    return [{"name": name, "spec": spec, "quantity": qty}]


def parse_form(form_str: str | list | None) -> ParsedForm:
    """实例 form JSON → 分流键 + 明细行 + 退料行级关联领料实例。

    兼容两种形态：事件/直注路径的 JSON 字符串；get_instance 已解析的 list。
    明细表 2026-11-19 拆双表：五金库领料明细 / 五金库退料明细（退料行内含
    「关联审批」connect 列挂原领料单）；按分流键选表，旧单字段形态兜底。
    「五金库领料-平台」分支（系统代发起）无明细表，走六个顶层普通控件。
    """
    if isinstance(form_str, list):
        widgets = form_str
    else:
        try:
            widgets = json.loads(form_str or "[]")
        except ValueError:
            widgets = []
    kind: str | None = None
    platform = False
    scrap_fill = False  # 五金库报废出库-填报（员工自助）
    urgent = False
    urgent_reason = ""
    location_no = ""  # 人工填单的位号（仅留痕/软校验，不写入物料主数据）
    scrap_reason_note = ""  # 报废-填报分支：报废原因自由文本
    detail_lists: list[tuple[str, str, Any]] = []  # (widget_id, name, value)
    linked_code = ""  # 表单级独立关联控件（旧设计兼容；现设计为行内 connect 列）
    fill_kind_value = _scrap_fill_kind_value()
    for w in widgets if isinstance(widgets, list) else []:
        wid = str(w.get("id") or "")
        wname = str(w.get("name") or "")
        wtype = str(w.get("type") or "")
        if wid == KIND_WIDGET_ID or "领/退料" in wname:
            # 分流键的**选项 key** 在 option.key 里；w["value"] 返回的是展示文本。
            # 两者都要（写接口用 key，历史实例/读回可能只有文本），
            # 精确判分支一律以 option.key 为准（2026-12-01 实测：value='五金库报废
            # 出库-填报'、option.key='mx4dhsov-...'，只比文本永远匹配不上配置）。
            branch_key = _branch_option_key(w)
            branch_text = _text(w.get("value")) or _text(w.get("option"))
            kind = _kind_from_value(branch_text, branch_key)
            # 「平台分支」= 系统代发起的**领料-平台**（顶层 6 控件结构）。
            # ⚠️ 不能只看文本里的「平台」二字：2026-12-01 报废分支改名为
            # 「五金库报废出库-平台」后也含「平台」，若按文本判会被误当成领料
            # 分支、走 _parse_platform_rows 解析并强制改写成 KIND_REQUISITION。
            platform = branch_key == KIND_VALUE_PLATFORM or (
                PLATFORM_KIND_TEXT in branch_text and kind == KIND_REQUISITION
            )
            # 报废-填报分支：按 option.key 精确匹配
            if fill_kind_value and branch_key == fill_kind_value:
                scrap_fill = True
        if wid == URGENT_WIDGET_ID or wname == "是否紧急":
            urgent = _is_urgent_value(w.get("value"))
        if wid == URGENT_REASON_WIDGET_ID or wname == "紧急原因":
            urgent_reason = _text(w.get("value"))
        if wid == LOCATION_NO_WIDGET_ID or wname == "位号":
            location_no = _text(w.get("value"))
        if wtype == "textarea" or wname in ("报废原因", "报废说明"):
            scrap_reason_note = _text(w.get("value"))
        if wtype == "fieldList" or wname == "明细" or "明细" in wname:
            detail_lists.append((wid, wname, w.get("value")))
        if (
            ("关联领料" in wname or "关联审批" in wname)
            or wtype in ("approve", "associated_approval")
        ) and wtype != "fieldList" and not linked_code:
            linked_code = _extract_link_code(w.get("value"))
    if kind is None:
        raise IngestError(f"领/退料分流键未识别: {_text(form_str)[:200]}")

    if scrap_fill:
        # 报废-填报：走它自己的明细表（五金库报废出库明细），不套领料/退料列名
        rows = _pick_scrap_fill_rows(detail_lists)
        return ParsedForm(
            kind=KIND_SCRAP, rows=rows, linked_code="",
            raw=_text(form_str), platform=True,
            urgent=urgent, urgent_reason=urgent_reason, location_no=location_no,
            scrap_reason_note=scrap_reason_note,
        )

    if platform:
        rows = _parse_platform_rows(list(widgets))
        return ParsedForm(
            kind=KIND_REQUISITION, rows=rows, linked_code="",
            raw=_text(form_str), platform=True,
            urgent=urgent, urgent_reason=urgent_reason, location_no=location_no,
        )

    def _pick(prefer: str) -> list[dict[str, Any]]:
        for _wid, name, value in detail_lists:
            if prefer in name:
                rows_ = _parse_field_list(value)
                if rows_:
                    return rows_
        for wid, name, value in detail_lists:  # 兜底：任一非空明细表
            if wid == DETAIL_WIDGET_ID or "明细" in name or name == "明细":
                rows_ = _parse_field_list(value)
                if rows_:
                    return rows_
        return []

    rows = _pick("退料明细" if kind == KIND_RETURN else "领料明细")
    return ParsedForm(
        kind=kind, rows=rows, linked_code=linked_code, raw=_text(form_str),
        urgent=urgent, urgent_reason=urgent_reason, location_no=location_no,
    )


# ── 发起人身份 / 物资匹配 ──


async def _starter(db: AsyncSession, instance: dict[str, Any]) -> dict[str, str]:
    """发起人 → {name, dept, open_id, identity_id, user_id}。

    解析链路：**user_id 查 identity → open_id 查 identity → 双缺失才兜底**。
    实例详情里 user_id 为空的情况真实存在（`get_instance` 曾漏返回该字段，
    导致单据全部落成「未知发起人 / 未匹配部门」），所以 open_id 必须能独立
    反查，否则申请人信息整体丢失。

    open_id 优先取实例详情自带的（仓储应用凭证拉取 → 天然本应用作用域）；
    identity.feishu_open_id 是混合作用域（库存/安全 app 的 ou_），跨应用发送
    会报 99992361 cross app，仅作兜底。identity_id 供补办强键匹配
    （↔ 紧急单 applicant_user_id）。user_id 供实例评论 API（要 user_id 而非 open_id）。
    """
    user_id = str(
        instance.get("start_user_id")
        or (instance.get("starter") or {}).get("user_id")
        or instance.get("user_id")
        or ""
    )
    inst_open_id = str(instance.get("open_id") or "")

    row = None
    if user_id:
        row = (
            await db.execute(
                text(
                    "select id, name, coalesce(department, ''), feishu_open_id, "
                    "coalesce(feishu_user_id, '') "
                    "from identity.users where feishu_user_id=:u and is_deleted=false limit 1"
                ),
                {"u": user_id},
            )
        ).first()
    if row is None and inst_open_id:
        # user_id 缺失/未同步时用 open_id 反查，否则申请人信息整体丢失
        row = (
            await db.execute(
                text(
                    "select id, name, coalesce(department, ''), feishu_open_id, "
                    "coalesce(feishu_user_id, '') "
                    "from identity.users where feishu_open_id=:o and is_deleted=false limit 1"
                ),
                {"o": inst_open_id},
            )
        ).first()
    if row:
        return {
            "name": row[1],
            "dept": row[2] or "未匹配部门",
            "open_id": inst_open_id or row[3] or user_id,
            "identity_id": str(row[0]),
            "user_id": user_id or str(row[4] or ""),
        }
    logger.warning(
        "[摄取] 发起人未能匹配 identity: user_id=%r open_id=%r（单据将落成未知发起人）",
        user_id, inst_open_id,
    )
    return {
        "name": user_id or "未知发起人",
        "dept": "未匹配部门",
        "open_id": inst_open_id or user_id,
        "identity_id": "",
        "user_id": user_id,
    }


async def _approver_name(db: AsyncSession, instance: dict[str, Any]) -> str:
    """从实例 task_list 还原**真实审批人**姓名（不再笼统写「飞书审批」）。

    取「主管及以上审批」节点上第一个已通过/待办的 user_id，再反查 identity。
    取不到时依次回落 open_id 反查 → user_id 原值 → 通用标识。
    """
    tasks = instance.get("task_list") or []
    candidates: list[dict[str, Any]] = []
    for t in tasks if isinstance(tasks, list) else []:
        if not isinstance(t, dict):
            continue
        if "主管" in str(t.get("node_name") or "") or "审批" in str(t.get("node_name") or ""):
            candidates.append(t)
    if not candidates:
        candidates = [t for t in tasks if isinstance(t, dict)]
    if not candidates:
        return "飞书审批"

    # 优先已通过的，其次待办的
    candidates.sort(key=lambda t: 0 if str(t.get("status")) in ("APPROVED", "PASS") else 1)
    uid = str(candidates[0].get("user_id") or "")
    if uid:
        row = (
            await db.execute(
                text(
                    "select name from identity.users "
                    "where feishu_user_id=:u and is_deleted=false limit 1"
                ),
                {"u": uid},
            )
        ).first()
        if row and row[0]:
            return str(row[0])
        return uid
    return "飞书审批"


async def _match_materials(
    db: AsyncSession, rows: list[dict[str, Any]]
) -> list[tuple[HardwareMaterial, float]]:
    """名称+规格（平台唯一键）精确匹配；未命中即 IngestError。

    计量单位做**一致性校验**（不是匹配键）：人工填单选出来的单位与物资目录
    的计量单位必须一致，否则拒收。飞书那 4 个多维表格引用控件彼此独立、没有
    跨字段联动，用户能选「ABS三通 + 米」；不拦的话这种脏数据会被静默接受，
    因为建单用的是平台侧的 unit。
    """
    out: list[tuple[HardwareMaterial, float]] = []
    for r in rows:
        stmt = select(HardwareMaterial).where(
            HardwareMaterial.is_deleted.is_(False),
            HardwareMaterial.active.is_(True),
            HardwareMaterial.name == r["name"],
        )
        spec = r.get("spec") or None
        if spec:
            stmt = stmt.where(HardwareMaterial.spec == spec)
        material = (await db.execute(stmt.limit(1))).scalars().first()
        if material is None:
            raise IngestError(
                f"物资不匹配: {r['name']} | {r.get('spec')}(以快照文本精确匹配失败，"
                f"可能编码/名称回写形态不同——对照镜像表核对)"
            )
        filled_unit = str(r.get("unit") or "").strip()
        registry_unit = str(material.unit or "").strip()
        if filled_unit and registry_unit and filled_unit != registry_unit:
            raise IngestError(
                f"计量单位不一致: {material.name} | {material.spec} "
                f"填的是「{filled_unit}」，物资目录是「{registry_unit}」。"
                f"请核对后重新发起（飞书表单的物资名称/规格/单位是 4 个独立下拉，"
                f"不会联动，容易选串）"
            )
        out.append((material, r["quantity"]))
    return out


async def _validate_return_rows(
    db: AsyncSession,
    rows: list[dict[str, Any]],
    matched: list[tuple[HardwareMaterial, float]],
) -> str:
    """退料货对板校验（行级关联版，2026-11-19 双表明细）：返回问题文案，空串=通过。

    - 每行须挂关联领料审批（行内 connect 列）；
    - 关联领料单必须存在且已发料（issued）；
    - 退料物资必须在对应领料明细内（防货不对板）；
    - 逐料 退量 ≤ 领量 − 已退量（draft+accepted 行级归集，防领10退20/拆单）。
    rows 与 matched 一一对应（_match_materials 保序）。
    """
    problems: list[str] = []
    groups: dict[str, list[int]] = {}
    for i, r in enumerate(rows):
        code = str(r.get("linked_code") or "")
        if not code:
            problems.append(f"第{i + 1}行 {r.get('name')} 未选择关联领料审批")
            continue
        groups.setdefault(code, []).append(i)

    for linked_code, idxs in groups.items():
        req = await _find_requisition(db, linked_code)
        if req is None:
            problems.append(f"关联领料审批 {linked_code} 未在系统建单（或非本定义实例）")
            continue
        if req.status != "issued":
            logger.warning(
                "[退料校验] 关联领料单状态不符: code=%s req_no=%s status=%s "
                "approval_status=%s issued_qty=%s",
                linked_code, req.req_no, req.status,
                getattr(req, "approval_status", None),
                getattr(req, "issued_at", None),
            )
            problems.append(
                f"关联领料单 {req.req_no} 状态为 {req.status}（须已发料才可退料）"
            )
            continue

        issued: dict[str, float] = {}
        items = (
            await db.execute(
                select(HardwareRequisitionItem).where(
                    HardwareRequisitionItem.requisition_id == req.id,
                    HardwareRequisitionItem.is_deleted.is_(False),
                )
            )
        ).scalars().all()
        for it in items:
            key = str(it.material_id)
            qty = it.issued_qty if it.issued_qty is not None else it.need_qty
            issued[key] = issued.get(key, 0) + float(qty or 0)

        # 已退量：行级 linked_code 归集（JSONB contains 圈定+行级兜底单据级列）
        # 与 return_flow._RESERVING_STATUSES 同口径：draft/pending/approved/accepted 全计入
        returned: dict[str, float] = {}
        prior = (
            await db.execute(
                select(HardwareReturn).where(
                    HardwareReturn.status.in_(["draft", "pending", "approved", "accepted"]),
                    HardwareReturn.is_deleted.is_(False),
                    or_(
                        HardwareReturn.requisition_id == req.id,
                        HardwareReturn.requisition_instance_code == linked_code,
                        text("hardware_returns.items @> :jq"),
                    ),
                ),
                {"jq": json.dumps([{"linked_code": linked_code}])},
            )
        ).scalars().all()
        for ret in prior:
            doc_link = ret.requisition_instance_code
            for row in ret.items or []:
                row_link = str(row.get("linked_code") or "")
                if row_link != linked_code and not (
                    not row_link and (ret.requisition_id == req.id or doc_link == linked_code)
                ):
                    continue
                key = str(row.get("material_id") or "")
                returned[key] = returned.get(key, 0) + float(row.get("quantity") or 0)

        cumulative: dict[str, float] = {}
        for i in idxs:
            m, q = matched[i]
            key = str(m.id)
            cap = issued.get(key)
            if cap is None:
                problems.append(
                    f"{m.name} {m.spec or ''} 不在关联领料单 {req.req_no} 明细中"
                )
                continue
            already = returned.get(key, 0) + cumulative.get(key, 0)
            remain = cap - already
            if q > remain + 1e-9:
                problems.append(
                    f"{m.name} {m.spec or ''} 退 {q:g} 超 关联可退 {remain:g}"
                    f"（领 {cap:g}，已退/在退 {already:g}，单 {req.req_no}）"
                )
            cumulative[key] = cumulative.get(key, 0) + q
    return "；".join(problems)


# ── 摄取主流程 ──


async def _find_requisition(db: AsyncSession, code: str) -> HardwareRequisition | None:
    return (
        await db.execute(
            select(HardwareRequisition).where(
                HardwareRequisition.approval_instance_code == code,
                HardwareRequisition.is_deleted.is_(False),
            )
        )
    ).scalars().first()


async def _find_return(db: AsyncSession, code: str) -> HardwareReturn | None:
    return (
        await db.execute(
            select(HardwareReturn).where(
                HardwareReturn.approval_instance_code == code,
                HardwareReturn.is_deleted.is_(False),
            )
        )
    ).scalars().first()


async def _find_scrap(db: AsyncSession, code: str) -> HardwareScrap | None:
    return (
        await db.execute(
            select(HardwareScrap).where(
                HardwareScrap.approval_instance_code == code,
                HardwareScrap.is_deleted.is_(False),
            )
        )
    ).scalars().first()


def _credentials() -> tuple[str | None, str | None]:
    s = get_settings()
    return s.WAREHOUSE_FEISHU_APP_ID or None, s.WAREHOUSE_FEISHU_APP_SECRET or None


async def _fetch_instance(instance_code: str) -> dict[str, Any]:
    from app.platform.integrations.feishu.approval import ApprovalAPIError, get_instance

    app_id, app_secret = _credentials()
    try:
        inst = await get_instance(instance_code, app_id=app_id, app_secret=app_secret)
    except ApprovalAPIError as exc:
        raise IngestError(f"实例详情拉取失败: {exc}") from exc
    return dict(inst or {})


async def ingest_instance(
    db: AsyncSession,
    instance_code: str,
    *,
    instance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """幂等摄取：领料→建单预扣；退料→退库草稿。返回 {action, kind, doc_no, ...}。

    已摄取过（领料单/退库单/报废单已挂本 instance_code）→ action=exists。
    """
    if (
        await _find_requisition(db, instance_code)
        or await _find_return(db, instance_code)
        or await _find_scrap(db, instance_code)
    ):
        return {"action": "exists", "instance_code": instance_code}

    inst = instance if instance is not None else await _fetch_instance(instance_code)
    approval_code = get_approval_code()
    if approval_code and str(inst.get("approval_code") or "") != approval_code:
        # 静默跳过曾吞掉全部真机实例（get_instance 未透传 approval_code），必须留痕
        logger.info(
            "[摄取] 跳过非目标定义实例: %s approval_code=%s",
            instance_code, inst.get("approval_code"),
        )
        return {"action": "skip", "reason": "非五金库领/退料定义"}

    # 已终止（撤回/驳回/删除）的实例不建单（2026-12-01 真机踩坑）：
    # started 事件丢失时，该实例第一次被看见往往已经是 CANCELED —— 对账任务
    # 会拿它去建单、再走货对板校验，校验失败就撤回并给发起人发「已退回」
    # 通知，用户看到的却是「我明明没超量」。此类实例既无单据可对齐，也不该
    # 凭空造一张，直接跳过。
    inst_status = str(inst.get("status") or "")
    if inst_status in ("CANCELED", "REJECTED", "DELETED"):
        logger.info(
            "[摄取] 跳过已终止实例（无单据可建）: %s status=%s",
            instance_code, inst_status,
        )
        return {
            "action": "skip",
            "reason": f"实例已{inst_status}，不建单",
            "instance_code": instance_code,
        }

    parsed = parse_form(inst.get("form"))
    if parsed.kind == KIND_SCRAP:
        # 报废两个入口：
        # - 「五金库报废出库」（系统代发起）：回流按 instance_code 匹配，上面 exists
        #   分支已覆盖；用户自建该分支不摄取（v1 口径：平台报废必须走留证流程）。
        # - 「五金库报废出库-填报」（员工自助，2026-12-01 新增）：platform=True 且
        #   有明细行 → 正常建报废单。
        if parsed.platform and parsed.rows:
            return await _ingest_human_scrap(db, instance_code, parsed, inst)
        logger.info("[摄取] 跳过报废分支自建实例（不支持飞书自建报废）: %s", instance_code)
        return {"action": "skip", "reason": "报废分支不摄取", "instance_code": instance_code}

    # ⚠️ 平台代发起（领料-平台）的实例**不在这里建单**（2026-12-01 竞态修复）：
    # 平台点「申领」时已在自己的事务里建好单据并 submit 预扣，随后才 create 飞书
    # 实例。飞书的 started 事件是异步推送的，可能在「实例已创建、实例号尚未
    # commit 回单据」的窗口内到达——此刻上面 exists 判定查不到关联单据，就会
    # **重复建第二张单**：它要重新校验可领量，而第一张已占住额度，于是误报
    # 「可用量不足」并撤回实例（实测 16:24 的 B69A3F3B 就是这么被撤回的）。
    # 平台分支的建单责任在平台 API 一侧，摄取层只做状态回流（sync_status）。
    if parsed.platform:
        # 补偿勘查：若平台侧最终没建成单（API 回滚），这里留痕便于人工补。
        orphan = await _find_unbound_platform_requisition(
            db, parsed, starter_open_id=str(inst.get("open_id") or "")
        )
        logger.info(
            "[摄取] 跳过平台代发起实例（建单由平台 API 负责）: %s 疑似对应单据=%s",
            instance_code, orphan or "未找到（若平台侧报错需人工补单）",
        )
        return {
            "action": "skip",
            "reason": "平台代发起分支不摄取建单",
            "instance_code": instance_code,
            "orphan_hint": orphan,
        }

    if not parsed.rows:
        raise IngestError(f"明细行为空: instance={instance_code} raw={parsed.raw[:300]}")
    starter = await _starter(db, inst)
    status = str(inst.get("status") or "PENDING")
    # 人工填单位号：只做留痕。位号本应是物资目录的固定属性，申请人手打的
    # 值不可信，绝不能拿它覆盖 material.location_no（平台分支才用物料主数据写）。
    if parsed.location_no:
        logger.info(
            "[摄取] 人工填单位号: instance=%s 位号=%s（仅留痕，不写入物料主数据）",
            instance_code, parsed.location_no,
        )

    if parsed.kind == KIND_REQUISITION:
        # 人工填单（五金库领料明细 fieldList）天然支持一单申报多种/多行物资；
        # 平台侧领料单（hardware_requisitions + hardware_requisition_items）、
        # 预扣校验、FIFO 发料实扣、退料额度与镜像同步均按明细行处理。
        matched = await _match_materials(db, parsed.rows)
        req = await hw_service.create_requisition(
            db,
            RequisitionCreate(
                dept_name=starter["dept"],
                applicant=starter["name"],
                applicant_open_id=starter["open_id"] or None,
                purpose="飞书领/退料审批发起",
                remark=f"飞书审批实例 {instance_code}",
                req_type="urgent" if parsed.urgent else "normal",
                urgent_reason=parsed.urgent_reason or None,
                items=[
                    RequisitionItemIn(
                        material_id=str(m.id), need_qty=str(q)  # type: ignore[arg-type]
                    )
                    for m, q in matched
                ],
            ),
        )
        if starter["identity_id"]:
            req.applicant_user_id = UUID(starter["identity_id"])
        req.approval_channel = "feishu"
        req.approval_instance_code = instance_code
        req.approval_status = "pending"
        await db.flush()
        try:
            await hw_service.submit_requisition(db, req.id)  # 预扣 + 超卖校验
        except hw_service.HardwareError as exc:
            # 缺料拒收：单据留痕（rejected）+ 私发通知发起人
            req.status = "rejected"
            req.approval_status = "rejected"
            req.remark = f"{req.remark or ''}；缺料拒收：{exc}"
            await db.flush()
            await _notify_rejected(starter["open_id"], matched, exc)
            logger.warning("[摄取] 领料缺料拒收: instance=%s err=%s", instance_code, exc)
            # 未受理退回（2026-11-18 拍板）：仍在审批中的实例直接撤回，审批人
            # 不再处理注定缺料的单；已 APPROVED 的不撤（撤回会使实例退回审批中）
            if status == "PENDING":
                await _cancel_feishu_instance(instance_code, inst)
            return {"action": "rejected_shortage", "kind": "领料", "doc_no": req.req_no}
        # 紧急单：建单预扣即私发仓管加急卡（可审批前发料，先发后批）
        if parsed.urgent:
            from app.modules.warehouse.hardware.urgent_flow import send_urgent_notice

            await send_urgent_notice(db, req)
        # 迟到状态补偿（对账兜底路径：事件丢失后按当前状态对齐）
        await _apply_status(db, req, status, approver=await _approver_name(db, inst))
        logger.info(
            "[摄取] 领料单已建: %s instance=%s rows=%d urgent=%s",
            req.req_no, instance_code, len(matched), parsed.urgent,
        )
        return {"action": "ingested", "kind": "领料", "doc_no": req.req_no, "status": req.status}

    # 退料：先货对板校验（2026-11-19 拍板）——过验建草稿（不动账，审批通过后
    # 仓管系统内 accept 批次回加）；未过验拒收留痕+通知+退回审批（同缺料口径）
    matched = await _match_materials(db, parsed.rows)
    from app.modules.warehouse.hardware import return_flow
    from app.modules.warehouse.hardware.stocktake import create_return

    async def _apply_row_links(ret_: HardwareReturn, *, resolve_lots: bool = False) -> None:
        """行级关联落 items JSON；单一关联时冗余记单据级列（查询友好），并按需预填原发料批次。"""
        distinct = {str(r.get("linked_code") or "") for r in parsed.rows} - {""}
        single_code = next(iter(distinct)) if len(distinct) == 1 else None
        ret_.requisition_instance_code = single_code
        req_cache: dict[str, HardwareRequisition | None] = {}
        if single_code:
            single_req = await _find_requisition(db, single_code)
            req_cache[single_code] = single_req
            if single_req is not None:
                ret_.requisition_id = single_req.id
        if not any("linked_code" in r for r in parsed.rows):
            return
        items = [dict(row) for row in (ret_.items or [])]
        for i, r in enumerate(parsed.rows):
            if "linked_code" in r and i < len(items):
                code = str(r["linked_code"])
                items[i]["linked_code"] = code
                if resolve_lots and not items[i].get("preferred_lot_id"):
                    if code not in req_cache:
                        req_cache[code] = await _find_requisition(db, code)
                    linked_req = req_cache[code]
                    if linked_req is not None and items[i].get("material_id"):
                        lot_id = await return_flow._default_return_lot_id(
                            db, linked_req, UUID(str(items[i]["material_id"]))
                        )
                        if lot_id is not None:
                            items[i]["preferred_lot_id"] = str(lot_id)
        ret_.items = items

    problem = await _validate_return_rows(db, parsed.rows, matched)
    if problem:
        logger.warning(
            "[摄取] 退料校验拒收: instance=%s linked=%s problem=%s",
            instance_code,
            {r.get("linked_code") for r in parsed.rows},
            problem,
        )
        ret = await create_return(
            db,
            dept_name=starter["dept"],
            returned_by=starter["name"],
            returned_by_open_id=starter["open_id"] or None,
            items=[{"material_id": str(m.id), "quantity": str(q)} for m, q in matched],
            remark=f"飞书退料审批 {instance_code}（校验未过）",
        )
        ret.approval_instance_code = instance_code
        await _apply_row_links(ret)
        ret.status = "rejected"
        ret.rejected_reason = f"货对板校验未过：{problem}"
        await db.flush()
        # 通知必须等事务提交后发（2026-12-01）：此前在 flush 后就发卡片，
        # 一旦后续提交失败/回滚，用户会收到「已退回」但库里根本没有单据
        # （实测 WJK-TK-261201-005/006/007 都是这种幽灵通知）。
        instance_user_id = _instance_user_id(inst)
        if status == "PENDING":
            await _cancel_feishu_instance(instance_code, inst)
        return {
            "action": "rejected_mismatch",
            "kind": "退料",
            "doc_no": ret.return_no,
            "_after_commit": _notify_return_rejected,
            "_after_commit_args": (starter["open_id"], ret.return_no, problem),
            "_instance_user_id": instance_user_id,
        }

    ret = await create_return(
        db,
        dept_name=starter["dept"],
        returned_by=starter["name"],
        returned_by_open_id=starter["open_id"] or None,
        items=[
            {"material_id": str(m.id), "quantity": str(q)} for m, q in matched
        ],
        remark=f"飞书退料审批 {instance_code}（审批通过后请确认回加）",
    )
    ret.approval_instance_code = instance_code
    # 飞书发起退料：同步置 status="pending" + approval_channel="feishu"，
    # 与 _apply_return_status 的状态机对齐（审批通过即自动 approve + accept 回加库存）。
    ret.approval_channel = "feishu"
    ret.approval_status = "pending"
    ret.status = "pending"
    await _apply_row_links(ret, resolve_lots=True)
    await db.flush()
    # 迟到状态补偿（对账兜底路径：事件丢失后按当前状态对齐，APPROVED 自动验收回加）
    await _apply_return_status(db, ret, status, instance=inst)
    logger.info("[摄取] 退库单已建: %s instance=%s status=%s", ret.return_no, instance_code, ret.status)
    return {"action": "ingested", "kind": "退料", "doc_no": ret.return_no, "status": ret.status}


async def _find_unbound_platform_requisition(
    db: AsyncSession, parsed: ParsedForm, *, starter_open_id: str = ""
) -> str:
    """勘查平台侧是否已建出对应领料单（仅用于留痕，不建单）。

    找「同申请人、同物资明细、尚在 pending/approved、未绑定实例号」的领料单。
    找到说明平台 API 那条路走通了，只是实例号还没 commit；找不到说明平台侧
    也失败了（或单据已绑定别的实例），需要人工介入。
    """
    if not parsed.rows:
        return ""
    try:
        row = (
            await db.execute(
                text(
                    "select r.req_no from warehouse.hardware_requisitions r "
                    "join warehouse.hardware_requisition_items i "
                    "on i.requisition_id = r.id "
                    "join warehouse.hardware_materials m on m.id = i.material_id "
                    "where r.is_deleted = false and i.is_deleted = false "
                    "and r.status in ('draft','pending','approved') "
                    "and r.approval_instance_code is null "
                    "and m.name = :name and (m.spec is not distinct from :spec) "
                    "order by r.created_at desc limit 1"
                ),
                {"name": parsed.rows[0].get("name"), "spec": parsed.rows[0].get("spec")},
            )
        ).first()
        return str(row[0]) if row else ""
    except Exception:  # noqa: BLE001 — 勘查失败不影响跳过决策
        logger.debug("[摄取] 平台分支勘查失败", exc_info=True)
        return ""


async def _ingest_human_scrap(
    db: AsyncSession,
    instance_code: str,
    parsed: ParsedForm,
    inst: dict[str, Any],
) -> dict[str, Any]:
    """「五金库报废出库-填报」分支（员工自助）→ 建报废单。

    与平台代发报废的区别：
    - 明细表可多行（fieldList），平台代发只能单物资；
    - 报废原因由用户自由填写 → 落 ``reason_note``；``scrap_reason`` 固定
      取 ``damaged``（C1 口径：不破坏既有枚举语义，统计时按固定值归档）；
    - 审批人**固定陈娇**（与平台报废一致），忽略用户在飞书上选的人；
    - 提交后走 ``submit_scrap``：预扣 + 可报废量校验（与领料共用额度）。

    校验不过时：建 rejected 留痕单 + 撤回飞书实例 + 通知发起人（同领料口径）。
    """
    from app.modules.warehouse.hardware import scrap as scrap_service
    from app.modules.warehouse.hardware.approval_channel import (
        SCRAP_FIXED_APPROVER_EMPLOYEE_NO,
        SCRAP_FIXED_APPROVER_NAME,
    )

    starter = await _starter(db, inst)
    status = str(inst.get("status") or "PENDING")
    matched = await _match_materials(db, parsed.rows)

    # 报废原因：自由文本进 reason_note；scrap_reason 固定 damaged
    reason_note = (parsed.scrap_reason_note or "").strip()[:500] or None

    # 审批人固定陈娇：按**工号**查 identity 换 feishu_user_id（与 api.py 同口径；
    # identity.feishu_user_id 存的是 chenjiao 而非工号，直接用工号查不到人）。
    approver_uid: str | None = None
    approver_name = SCRAP_FIXED_APPROVER_NAME
    row = (
        await db.execute(
            text(
                "select feishu_user_id, name from identity.users "
                "where employee_no = :no and is_deleted = false limit 1"
            ),
            {"no": SCRAP_FIXED_APPROVER_EMPLOYEE_NO},
        )
    ).first()
    if row and row[0]:
        approver_uid = str(row[0])
        approver_name = str(row[1] or SCRAP_FIXED_APPROVER_NAME)

    scrap = await scrap_service.create_scrap(
        db,
        dept_name=starter["dept"],
        requested_by=starter["name"],
        requested_by_open_id=starter["open_id"] or None,
        scrap_reason="damaged",
        reason_note=reason_note,
        items=[{"material_id": str(m.id), "quantity": str(q)} for m, q in matched],
        remark=f"飞书报废审批（员工填报）{instance_code}",
        approver_user_id=approver_uid,
        approver_name=approver_name,
    )
    scrap.approval_instance_code = instance_code
    scrap.approval_channel = "feishu"
    scrap.approval_status = "pending"
    await db.flush()

    # 可报废量校验（不调 submit_scrap，避免它再次代发飞书实例）。
    # ⚠️ 此时单据仍是 draft —— available_of_material 的预扣子查询只统计
    # pending/approved，draft 不计入，所以这里算出来的是「不含本单」的真实
    # 可报废量。校验通过后才置 pending（见下），顺序不能反：
    # 先置 pending 会把自己也算成占用（实测算出 -998899 这种负数）。
    need_by_material: dict[UUID, Any] = {}
    for m, q in matched:
        need_by_material[m.id] = need_by_material.get(m.id, 0) + q
    problem = ""
    for material_id, need in need_by_material.items():
        available = await hw_service.available_of_material(db, material_id)
        if available < need:
            material = await db.get(HardwareMaterial, material_id)
            problem = (
                f"可报废量不足：{material.name if material else material_id} "
                f"当前可报废 {hw_service.fmt_qty(available)}，"
                f"你申请报废 {hw_service.fmt_qty(need)}"
            )
            break

    if problem:
        scrap.status = "rejected"
        scrap.approval_status = "rejected"
        scrap.remark = f"{scrap.remark or ''}；报废拒收：{problem}"
        await db.flush()
        logger.warning("[摄取] 报废拒收: instance=%s err=%s", instance_code, problem)
        if status == "PENDING":
            await _cancel_feishu_instance(instance_code, inst)
        return {
            "action": "rejected_scrap",
            "kind": "报废",
            "doc_no": scrap.scrap_no,
            "_after_commit": _notify_scrap_rejected,
            "_after_commit_args": (starter["open_id"], scrap.scrap_no, problem),
        }

    # 校验通过：正式进入待审批（预扣生效）。飞书实例已由员工发起，平台不代发。
    scrap.status = "pending"
    await db.flush()
    # 镜像三值刷新钩子：报废预扣生效，reserved 上行、available 下行
    from app.modules.warehouse.hardware.mirror_sync import mark_stock_dirty

    mark_stock_dirty(*(m.id for m, _ in matched))

    logger.info(
        "[摄取] 报废单已建（员工填报）: %s instance=%s rows=%d",
        scrap.scrap_no, instance_code, len(matched),
    )
    await _apply_scrap_status(db, scrap, status, instance=inst)
    return {
        "action": "ingested",
        "kind": "报废",
        "doc_no": scrap.scrap_no,
        "status": scrap.status,
    }


async def _notify_scrap_rejected(open_id: str, scrap_no: str, problem: str) -> None:
    """报废拒收通知（私发卡片，best-effort 不抛）。"""
    if not open_id:
        return
    try:
        from app.modules.warehouse.feishu.notification import send_card_to_user

        card = {
            "config": {"wide_screen": True},
            "header": {
                "title": {"tag": "plain_text", "content": "五金库报废申请未受理"},
                "template": "red",
            },
            "elements": [
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": (
                            f"你的飞书报废审批已退回（{scrap_no} 留痕）。\n\n"
                            f"原因：{problem}\n\n"
                            "可报废量 = 库存 − 已被领料/报废占用的量。"
                            "请调整数量后重新发起。"
                        ),
                    },
                }
            ],
        }
        await send_card_to_user(open_id, card)
    except Exception:  # noqa: BLE001 — 通知失败不影响主流程
        logger.warning("[摄取] 报废拒收通知发送失败: %s", scrap_no, exc_info=True)


async def _apply_status(
    db: AsyncSession,
    req: HardwareRequisition,
    status: str,
    *,
    approver: str = "飞书审批",
    source: str = "事件/对账同步",
) -> None:
    """按飞书实例状态对齐领料单状态机（幂等）。

    事件回流与轮询兜底**共用本函数**（2026-12-28）：此前轮询自己写了一套
    「approved → 只 approve」，与这里的 approve+issue 不一致——事件一丢，仓管
    已在飞书办理发料，单据却停在 approved、预扣挂着、库存不减。同一触发只能
    有一种结果，``source`` 只影响备注留痕。

    语义（2026-11-19 拍板）：审批定义含仓管员办理节点，实例 APPROVED=终态
    =审批关闭=仓管已在飞书确认发料 → 自动 approve+issue 实扣（镜像三值
    20/10/10 → 10/0/10）；PENDING 全程预扣，REJECTED/CANCELED 释放。

    紧急单先发后批（2026-11-20 改版，审批单据即闭环手续）：
    - 仓管已审批前发料（issued）收到 APPROVED → 只落审批结果闭环，
      绝不二次发料；
    - pending 收 APPROVED → 走正常 approve+issue（与普通单同轨）；
    - 已发料收到 REJECTED/CANCELED → 不回退不释放（物料已实际发出），
      approval_status 留痕 + 通知申请人按退料流程处理。
    """
    if status == "APPROVED":
        if req.status == "pending":
            await hw_service.approve_requisition(
                db, req.id, approver=approver, note=f"飞书审批通过（{source}）"
            )
            req.approval_status = "approved"
        if req.status == "approved":
            await hw_service.issue_requisition(
                db, req.id,
                issued_by=f"{approver}·仓管办理",
                received_by=req.applicant or "领用人",
            )
        elif req.status == "issued" and req.req_type == "urgent":
            # 先发后批闭环：仓管已发料，审批通过只补手续（approve 的 issued
            # urgent 分支），库存已实扣绝不二次发料
            await hw_service.approve_requisition(
                db, req.id, approver=approver, note="紧急领料审批通过（先发后批闭环）"
            )
            await _notify_urgent_closed(req)
    elif status in ("REJECTED", "CANCELED"):
        if req.status == "issued" and req.req_type == "urgent":
            # 物料已发出：不回退不释放，审批结论留痕并提示按退料流程处理
            req.approval_status = "rejected" if status == "REJECTED" else "cancelled"
            req.remark = (
                f"{req.remark or ''}；紧急领料（先发后批）审批"
                f"{'驳回' if status == 'REJECTED' else '撤回'}，请仓管与申请人核对退料"
            )
            await _notify_urgent_closed(req, approved=False, status=status)
        elif req.status == "pending":
            if status == "REJECTED":
                await hw_service.reject_requisition(
                    db, req.id, approver=approver, reason=f"飞书审批驳回（{source}）"
                )
                req.approval_status = "rejected"
            else:
                await hw_service.cancel_requisition(db, req.id)
                req.approval_status = "cancelled"
    await db.flush()


async def _apply_return_status(
    db: AsyncSession,
    ret: HardwareReturn,
    status: str,
    *,
    instance: dict[str, Any] | None = None,
) -> None:
    """飞书实例状态对齐退库单（幂等，2026-11-19 对称语义；2026-11-26 双链路）。

    - 平台发起链路（approval_channel 有值，pending=待审批）：实例 APPROVED=
      终态=审批关闭=**仓管已在飞书「办理」节点完成收料**（2026-11-27 真机
      证实：主管同意后任务流转到办理节点，办理完成实例才 APPROVED）→
      自动 approve + accept 回加库存（办理成功才算终态，库存才涨，仓管
      无需回平台点验收）。REJECTED → rejected；CANCELED → cancelled。
      离开 pending 后实例后续结论只留痕。平台「通过」按钮仍只进待验收
      （approved），由仓管在平台点「验收回加」兜底。
    - 飞书自建链路（channel 空，draft=待签收验收）：APPROVED=终态=审批关闭=
      仓管已在飞书办理收料 → 负责人签 + 自动验收回加（对称领料自动发料，
      行为不变）；REJECTED/CANCELED → 草稿作废留痕。
    """
    if getattr(ret, "approval_channel", None):  # 平台发起链路
        approver = (
            (ret.approver_name or "")
            or (await _approver_name(db, instance or {}))
            or "飞书审批"
        )
        note = f"飞书审批单后续{status}（单据已在平台处理，不重复生效）"
        if status == "APPROVED":
            if ret.status == "pending":
                from app.modules.warehouse.hardware import return_flow
                from app.modules.warehouse.hardware.stocktake import accept_return

                await return_flow.approve_return(db, ret.id, approved_by=approver)
                await accept_return(db, ret.id, accepted_by=f"{approver}·仓管办理")
            elif ret.status not in ("approved", "accepted") and note not in (ret.remark or ""):
                # 结论一致（已验收/平台已通过）的重复送达静默幂等；只有矛盾才留痕
                ret.remark = f"{ret.remark or ''}；{note}".strip("；")
        elif status == "REJECTED":
            if ret.status == "pending":
                from app.modules.warehouse.hardware import return_flow

                await return_flow.reject_return(
                    db, ret.id, rejected_by=approver,
                    reason="飞书审批驳回（事件/对账同步）",
                )
            elif ret.status != "rejected" and note not in (ret.remark or ""):
                ret.remark = f"{ret.remark or ''}；{note}".strip("；")
        elif status == "CANCELED":
            if ret.status == "pending":
                from app.modules.warehouse.hardware import return_flow

                # 实例已由发起人撤回：只改本地，不再调撤回接口（否则必失败并留假备注）
                await return_flow.cancel_return(db, ret.id, withdraw_instance=False)
        await db.flush()
        return

    # 飞书自建链路（原语义不变）
    if status == "APPROVED" and ret.status == "draft":
        from app.modules.warehouse.hardware.stocktake import accept_return

        approver = (await _approver_name(db, instance or {})) or "飞书审批"
        if not ret.leader_signed:
            ret.leader_signed = True
            ret.leader_signed_by = approver
            ret.leader_signed_at = datetime.now(UTC)
            await db.flush()
        await accept_return(db, ret.id, accepted_by=f"{approver}·仓管办理")
    elif status in ("REJECTED", "CANCELED") and ret.status == "draft":
        ret.status = "rejected"
        ret.rejected_reason = (
            f"飞书审批{'驳回' if status == 'REJECTED' else '撤销'}（事件/对账同步）"
        )
        await db.flush()


def _note_late_scrap_result(scrap: HardwareScrap, result: str) -> None:
    """报废单已在平台处理（通过/驳回/撤回）后飞书实例才出结论：只留痕不生效。

    平台先通过时已尽力撤回实例；定义未开撤销时审批人之后在飞书再点，结论
    不会重复改变单据状态。同一结论只记一次（事件/轮询/对账会重复送达）。
    """
    note = f"飞书审批单后续{result}（单据已在平台处理，不重复生效）"
    if note in (scrap.remark or ""):
        return
    scrap.remark = f"{scrap.remark or ''}；{note}".strip("；")
    logger.info("[回流] 报废单已离开待审批，飞书结论 %s 只留痕: %s", result, scrap.scrap_no)


async def _apply_scrap_status(
    db: AsyncSession,
    scrap: HardwareScrap,
    status: str,
    *,
    instance: dict[str, Any] | None = None,
) -> None:
    """飞书实例状态对齐报废单状态机（幂等，2026-11-25 与申领对齐真机口径）。

    实例 APPROVED=终态=审批关闭=仓管已在飞书「办理」节点完成出库（真机验证
    2026-11-25：办理节点即仓管出库动作）→ 自动 approve+execute（预扣转实扣，
    同事务，扣减失败整体回滚保持待审批由轮询重试）；REJECTED→rejected
    （释放预扣）；CANCELED→cancelled（释放预扣，实例已撤回不再调撤回接口）。

    单据离开 pending 后（平台先通过/驳回/撤回）不再受实例后续事件影响；
    飞书结论**只在与之矛盾时**留痕（平台驳回了、飞书却通过）。结论一致的
    重复送达（事件+轮询+对账对同一实例会送多次 APPROVED）静默幂等——
    2026-12-28 前不分青红皂白都加「单据已在平台处理」备注，正常飞书通过的
    单被对账打上一条自相矛盾的留痕。
    """
    from app.modules.warehouse.hardware import scrap as scrap_service

    approver = (
        (scrap.approver_name or "")
        or (await _approver_name(db, instance or {}))
        or "飞书审批"
    )
    if status == "APPROVED":
        if scrap.status == "pending":
            await scrap_service.approve_scrap(db, scrap.id, approved_by=approver)
            await scrap_service.execute_scrap(
                db, scrap.id, executed_by=f"{approver}·仓管办理"
            )
        elif scrap.status not in ("approved", "issued"):
            _note_late_scrap_result(scrap, "通过")
    elif status == "REJECTED":
        if scrap.status == "pending":
            await scrap_service.reject_scrap(
                db, scrap.id,
                rejected_by=approver,
                reason="飞书审批驳回（事件/对账同步）",
            )
        elif scrap.status != "rejected":
            _note_late_scrap_result(scrap, "驳回")
    elif status == "CANCELED":
        if scrap.status == "pending":
            await scrap_service.cancel_scrap(db, scrap.id, withdraw_instance=False)
    await db.flush()


async def sync_status(
    db: AsyncSession,
    instance_code: str,
    *,
    status: str | None = None,
    instance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """审批结果事件 → 领料单/退库单/报废单状态机同步。

    ``instance`` 可复用调用方已拉取的实例详情（含 task_list），用于还原
    真实审批人；不传则按需拉取。
    """
    if instance is None and (status is None):
        instance = await _fetch_instance(instance_code)
    if instance is None:
        instance = await _fetch_instance(instance_code)
    if status is None:
        status = str(instance.get("status") or "")
    req = await _find_requisition(db, instance_code)
    if req is not None:
        approver = await _approver_name(db, instance)
        await _apply_status(db, req, status, approver=approver)
        return {"action": "synced", "doc_no": req.req_no, "status": req.status}
    ret = await _find_return(db, instance_code)
    if ret is not None:
        await _apply_return_status(db, ret, status, instance=instance)
        return {"action": "synced", "doc_no": ret.return_no, "status": ret.status}
    scrap = await _find_scrap(db, instance_code)
    if scrap is not None:
        await _apply_scrap_status(db, scrap, status, instance=instance)
        return {"action": "synced", "doc_no": scrap.scrap_no, "status": scrap.status}
    return {"action": "ignore", "reason": "无关联单据"}


# ── 通知 ──


async def _cancel_feishu_instance(instance_code: str, inst: dict[str, Any]) -> None:
    """缺料拒收后退回飞书审批（以提交人身份撤回实例，best-effort 不抛）。

    撤回成功后飞书会推 CANCELED 事件（v1/v2 双格式都由既有处理器幂等吸收）。
    """
    user_id = str(
        inst.get("user_id")
        or inst.get("start_user_id")
        or (inst.get("starter") or {}).get("user_id")
        or ""
    )
    approval_code = get_approval_code()
    if not user_id or not approval_code:
        logger.info("[摄取] 缺料退回跳过（缺 user_id/approval_code）: %s", instance_code)
        return
    try:
        from app.modules.warehouse.hardware.approval_channel import (
            cancel_approval_instance,
        )

        app_id, app_secret = _credentials()
        ok = await cancel_approval_instance(
            approval_code, instance_code, user_id, app_id=app_id, app_secret=app_secret
        )
        if ok:
            logger.info("[摄取] 缺料单已退回飞书审批: %s", instance_code)
    except Exception:  # noqa: BLE001 — 退回失败不影响拒收留痕主流程
        logger.warning("[摄取] 缺料退回飞书审批失败: %s", instance_code, exc_info=True)


async def _notify_rejected(open_id: str, matched: list[Any], exc: Exception) -> None:
    """缺料拒收通知（私发卡片，best-effort 不抛）。"""
    if not open_id:
        return
    try:
        from app.modules.warehouse.feishu.notification import send_card_to_user

        lines = "\n".join(f"· {m.name} {m.spec or ''}" for m, _ in matched)
        card = {
            "config": {"wide_screen": True},
            "header": {
                "title": {"tag": "plain_text", "content": "五金库领料申请未受理"},
                "template": "red",
            },
            "elements": [
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": f"你的飞书领料审批未在系统建单（缺料拒收）：\n{lines}\n\n原因：{exc}\n请调整数量或更换物资后重新发起。",
                    },
                }
            ],
        }
        await send_card_to_user(open_id, card)
    except Exception:  # noqa: BLE001 — 通知失败不影响摄取主流程
        logger.warning("[摄取] 缺料通知发送失败: %s", exc_info=True)


async def _notify_return_rejected(open_id: str, return_no: str, problem: str) -> None:
    """退料校验拒收通知（私发卡片，best-effort 不抛）。"""
    if not open_id:
        return
    try:
        from app.modules.warehouse.feishu.notification import send_card_to_user

        card = {
            "config": {"wide_screen": True},
            "header": {
                "title": {"tag": "plain_text", "content": "五金库退料申请未受理"},
                "template": "red",
            },
            "elements": [
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": (
                            f"你的飞书退料审批已退回（{return_no} 留痕）。\n\n"
                            f"原因：{problem}\n\n"
                            "退料须关联原领料审批，且物资与数量不得超出原单可退量，"
                            "请核对后重新发起。"
                        ),
                    },
                }
            ],
        }
        await send_card_to_user(open_id, card)
    except Exception:  # noqa: BLE001 — 通知失败不影响摄取主流程
        logger.warning("[摄取] 退料拒收通知发送失败: %s", exc_info=True)


async def _notify_urgent_closed(
    req: HardwareRequisition, *, approved: bool = True, status: str = "APPROVED"
) -> None:
    """紧急领料（先发后批）审批结论通知（私发申请人，best-effort 不抛）。

    approved=通过→手续闭环确认；驳回/撤回→留痕提示按退料流程处理。
    """
    open_id = req.applicant_open_id or ""
    if not open_id:
        return
    if approved:
        title, template, content = (
            "紧急领料手续已闭环",
            "green",
            f"你的紧急领用单 **{req.req_no}** 审批已通过（先发后批闭环），手续完成。",
        )
    else:
        verb = "被驳回" if status == "REJECTED" else "被撤回"
        title, template, content = (
            "紧急领料审批未通过",
            "orange",
            (
                f"你的紧急领用单 **{req.req_no}** 的审批{verb}。物料已先行发出，"
                "请与仓管员核对后按退料流程办理退回或补交说明。"
            ),
        )
    try:
        from app.modules.warehouse.feishu.notification import send_card_to_user

        card = {
            "config": {"wide_screen": True},
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": template,
            },
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": content}},
            ],
        }
        await send_card_to_user(open_id, card)
    except Exception:  # noqa: BLE001 — 通知失败不影响主流程
        logger.warning("[紧急领料] 结论通知发送失败: %s", req.req_no, exc_info=True)


# ── 事件接入（approval.instance.* WS 长连接 → _dispatch 分发）──


def _extract_instance_code(event: dict[str, Any]) -> str:
    for v in (
        (event.get("instance") or {}).get("instance_code"),
        event.get("instance_code"),
        (event.get("data") or {}).get("instance_code"),
    ):
        if v:
            return str(v)
    return ""


def _instance_user_id(inst: dict[str, Any]) -> str:
    """实例发起人的 user_id（撤回实例/发通知时用）。"""
    return str(
        inst.get("user_id")
        or inst.get("start_user_id")
        or (inst.get("starter") or {}).get("user_id")
        or ""
    )


async def _run_with_session(coro_fn) -> None:  # noqa: ANN001
    from app.core.database import async_session_factory

    async with async_session_factory() as session:
        try:
            result = await coro_fn(session)
            await session.commit()
            # 提交成功后才发通知（2026-12-01）：通知若在 flush 后发、事务却
            # 回滚，用户会收到「已退回」而库里没有单据（幽灵通知）。
            await _run_after_commit(result)
        except IngestError:
            await session.rollback()
            logger.warning("[摄取] 实例不可摄取，跳过", exc_info=True)
        except Exception:  # noqa: BLE001 — 事件处理异常不崩长连接
            await session.rollback()
            logger.exception("[摄取] 事件处理异常")


async def _run_after_commit(result: Any) -> None:
    """执行 ingest 结果里挂的提交后动作（目前只有退料拒收通知）。"""
    if not isinstance(result, dict):
        return
    fn = result.get("_after_commit")
    if fn is None:
        return
    args = result.get("_after_commit_args") or ()
    try:
        await fn(*args)
    except Exception:  # noqa: BLE001 — 通知失败不影响主流程
        logger.warning("[摄取] 提交后通知失败", exc_info=True)


def register_event_handlers() -> None:
    """注册审批实例事件处理器（main lifespan 导入本模块即生效）。"""
    from app.modules.warehouse.feishu.event_client import on_event

    @on_event("approval.instance.started")
    async def _on_started(event: dict[str, Any]) -> None:
        code = _extract_instance_code(event)
        logger.info("[摄取] 审批实例创建事件: %s", code)
        if not code:
            return
        await _run_with_session(lambda s: ingest_instance(s, code))

    @on_event("approval.instance.approved")
    async def _on_approved(event: dict[str, Any]) -> None:
        code = _extract_instance_code(event)
        if not code:
            return
        logger.info("[摄取] 审批通过事件: %s", code)
        await _run_with_session(lambda s: sync_status(s, code, status="APPROVED"))

    @on_event("approval.instance.rejected")
    async def _on_rejected(event: dict[str, Any]) -> None:
        code = _extract_instance_code(event)
        if not code:
            return
        logger.info("[摄取] 审批驳回事件: %s", code)
        await _run_with_session(lambda s: sync_status(s, code, status="REJECTED"))

    @on_event("approval.instance.canceled")
    async def _on_canceled(event: dict[str, Any]) -> None:
        code = _extract_instance_code(event)
        if not code:
            return
        logger.info("[摄取] 审批撤销事件: %s", code)
        await _run_with_session(lambda s: sync_status(s, code, status="CANCELED"))

    @on_event("approval_instance")
    async def _on_approval_instance_v1(event: dict[str, Any]) -> None:
        """v1 旧格式审批实例事件（订阅审批事件 API 实际推送的就是这个格式：
        {"type": "event_callback", "event": {"type": "approval_instance",
         "instance_code": .., "status": PENDING/APPROVED/REJECTED/CANCELED, ..}}）。
        状态映射到 v2 语义处理器；摄取幂等（instance_code 唯一），双格式并存安全。
        """
        code = _extract_instance_code(event)
        status = str(event.get("status") or "").upper()
        if not code:
            logger.warning(
                "[摄取] v1 审批事件缺 instance_code: %s",
                json.dumps(event, ensure_ascii=False)[:200],
            )
            return
        logger.info("[摄取] v1 审批实例事件: %s status=%s", code, status)
        if status == "PENDING":
            await _on_started({"instance": {"instance_code": code}})
        elif status == "APPROVED":
            await _on_approved({"instance": {"instance_code": code}})
        elif status == "REJECTED":
            await _on_rejected({"instance": {"instance_code": code}})
        elif status == "CANCELED":
            await _on_canceled({"instance": {"instance_code": code}})
        else:
            logger.info("[摄取] v1 审批事件状态 %s 忽略: instance=%s", status, code)


# ── 对账兜底（scheduled 定时任务调用；事件丢失补漏）──


async def reconcile_recent_instances(
    db: AsyncSession, *, hours: int = 2, now: datetime | None = None
) -> dict[str, int]:
    """扫描近 N 小时实例：未摄取的补摄取 + pending 单状态对齐（幂等）。"""
    from app.platform.integrations.feishu.approval import list_instance_codes

    approval_code = get_approval_code()
    if not approval_code:
        return {"enabled": 0, "codes": 0, "ingested": 0, "synced": 0, "skipped": 0}
    now = now or datetime.now(UTC)
    start_ms = int((now - timedelta(hours=hours)).timestamp() * 1000)
    end_ms = int(now.timestamp() * 1000)
    app_id, app_secret = _credentials()
    codes = await list_instance_codes(
        approval_code, start_ms, end_ms, app_id=app_id, app_secret=app_secret
    )
    stats = {"enabled": 1, "codes": len(codes), "ingested": 0, "synced": 0, "skipped": 0}
    for code in codes:
        try:
            if (
                await _find_requisition(db, code)
                or await _find_return(db, code)
                or await _find_scrap(db, code)
            ):
                result = await sync_status(db, code)
                if result.get("action") == "synced":
                    stats["synced"] += 1
            else:
                result = await ingest_instance(db, code)
                if result.get("action") == "skip":
                    stats["skipped"] += 1
                else:
                    stats["ingested"] += 1
        except IngestError as exc:
            # 常见于「实例还在飞书、平台单据已人工清理」：不需要完整栈，
            # 每 5 分钟刷一次 traceback 只会淹没真正的问题。
            logger.info("[对账] 实例不可摄取（跳过）: %s — %s", code, str(exc)[:160])
    return stats


# 模块导入即注册事件处理器（main lifespan import 本模块后长连接自动分发审批事件）
register_event_handlers()
