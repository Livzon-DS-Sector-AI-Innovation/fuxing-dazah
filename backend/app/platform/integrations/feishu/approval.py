"""飞书审批（Approval）OpenAPI 适配器（平台集成能力）。

- 按审批定义编码分页拉取实例 Code 列表（单次时间范围 ≤10 小时，自动分段）
- 拉取实例详情（状态 + 表单控件值）
凭证可传入独立应用（如职称评审审批应用），缺省回落全局 FEISHU_* 应用。
"""

import json
import logging
from typing import Any

from app.platform.integrations.feishu.http import (
    FeishuAPIError,
    feishu_request,
    get_tenant_token,
)

logger = logging.getLogger(__name__)

APPROVAL_BASE = "https://open.feishu.cn/open-apis/approval/v4"
MAX_RANGE_HOURS = 10  # 单次查询时间范围上限（官方限制）


class ApprovalAPIError(FeishuAPIError):
    """飞书审批 API 调用失败。"""


async def list_instance_codes(
    approval_code: str,
    start_ms: int,
    end_ms: int,
    *,
    app_id: str | None = None,
    app_secret: str | None = None,
) -> list[str]:
    """按审批定义编码拉取实例 Code（自动分页 + 按 10 小时分段）。"""
    try:
        token = await get_tenant_token(app_id=app_id, app_secret=app_secret)
    except FeishuAPIError as exc:
        raise ApprovalAPIError(str(exc)) from exc
    instance_codes: list[str] = []
    segment = MAX_RANGE_HOURS * 3600 * 1000
    seg_start = start_ms
    while seg_start < end_ms:
        seg_end = min(seg_start + segment, end_ms)
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {
                "approval_code": approval_code,
                "start_time": str(seg_start),
                "end_time": str(seg_end),
                "page_size": 100,
            }
            if page_token:
                params["page_token"] = page_token
            try:
                data = await feishu_request(
                    "GET",
                    f"{APPROVAL_BASE}/instances",
                    headers={"Authorization": f"Bearer {token}"},
                    params=params,
                )
            except FeishuAPIError as exc:
                raise ApprovalAPIError(str(exc)) from exc
            result = data.get("data") or {}
            instance_codes.extend(result.get("instance_code_list") or [])
            if not result.get("has_more"):
                break
            page_token = result.get("page_token")
            if not page_token:
                break
        seg_start = seg_end
    return instance_codes


async def get_instance(
    instance_code: str,
    *,
    app_id: str | None = None,
    app_secret: str | None = None,
) -> dict[str, Any]:
    """获取审批实例详情。

    返回 {status, start_time, end_time, approval_code, user_id, open_id,
    serial_number, task_list, form: [...]}。
    form 字段为 JSON 字符串（控件列表），在此解析为 list。
    approval_code 供调用方判断实例是否属于目标审批定义（缺失会让
    「非目标定义」判定恒为真、真机实例被全部跳过）。
    user_id / open_id 是**发起人**标识，调用方据此解析申请人姓名与部门；
    缺了会让单据落成「未知发起人 / 未匹配部门」。
    task_list 含各审批节点的 {node_name, user_id, status}，调用方据此还原
    「谁批的」，而不是笼统写「飞书审批」。
    """
    try:
        token = await get_tenant_token(app_id=app_id, app_secret=app_secret)
        data = await feishu_request(
            "GET",
            f"{APPROVAL_BASE}/instances/{instance_code}",
            headers={"Authorization": f"Bearer {token}"},
        )
    except FeishuAPIError as exc:
        raise ApprovalAPIError(str(exc)) from exc
    result = data.get("data") or {}
    form_raw = result.get("form") or "[]"
    if isinstance(form_raw, str):
        try:
            form = json.loads(form_raw)
        except (TypeError, ValueError):
            form = []
    else:
        form = form_raw
    return {
        "status": result.get("status"),
        "start_time": result.get("start_time"),
        "end_time": result.get("end_time"),
        "approval_code": result.get("approval_code"),
        # 发起人标识：_starter 优先用 user_id 反查 identity，再用 open_id 兜底
        "user_id": result.get("user_id"),
        "open_id": result.get("open_id"),
        "serial_number": result.get("serial_number"),
        # 审批节点明细：还原真实审批人（node_name / user_id / status）
        "task_list": result.get("task_list") or [],
        "form": form,
    }


def form_widgets_to_fields(form: list[dict[str, Any]]) -> dict[str, Any]:
    """审批表单控件列表 → {控件名: 值}（附件控件做元数据容错）。"""
    fields: dict[str, Any] = {}
    for widget in form:
        if not isinstance(widget, dict):
            continue
        name = widget.get("name") or widget.get("custom_id") or ""
        value = widget.get("value")
        if not name:
            continue
        if widget.get("type") in ("attachment", "attachmentV2"):
            fields[name] = _normalize_attachment_value(value)
        else:
            fields[name] = value
    return fields


def _normalize_attachment_value(value: Any) -> list[dict[str, Any]] | None:
    """审批附件值 → 元数据列表（容错提取 file_token/name/size/url）。"""
    if not isinstance(value, list):
        return None
    result: list[dict[str, Any]] = []
    for item in value:
        if isinstance(item, dict):
            entry: dict[str, Any] = {}
            for key in ("file_token", "name", "size", "title", "url", "file_size"):
                if item.get(key) is not None:
                    entry[key] = item.get(key)
            if entry:
                result.append(entry)
    return result or None


async def get_approval_detail(
    approval_code: str,
    *,
    app_id: str | None = None,
    app_secret: str | None = None,
) -> dict[str, Any]:
    """获取审批定义详情，返回 {approval_name, status, form(list), node_list(list)}。

    form 为 JSON 字符串（控件列表，含 id/custom_id/name/type），在此解析为 list；
    node_list 元素含 node_id / need_approver（是否发起人自选审批人）等。
    """
    try:
        token = await get_tenant_token(app_id=app_id, app_secret=app_secret)
        data = await feishu_request(
            "GET",
            f"{APPROVAL_BASE}/approvals/{approval_code}",
            headers={"Authorization": f"Bearer {token}"},
            params={"locale": "zh-CN"},
        )
    except FeishuAPIError as exc:
        raise ApprovalAPIError(str(exc)) from exc
    result = data.get("data") or {}
    form_raw = result.get("form") or "[]"
    if isinstance(form_raw, str):
        try:
            form = json.loads(form_raw)
        except (TypeError, ValueError):
            form = []
    else:
        form = form_raw
    return {
        "approval_name": result.get("approval_name"),
        "status": result.get("status"),
        "form": form if isinstance(form, list) else [],
        "node_list": result.get("node_list") or [],
    }


async def create_instance(
    approval_code: str,
    *,
    initiator_open_id: str,
    form: str,
    node_approver_open_id_list: list[dict[str, Any]] | None = None,
    uuid: str | None = None,
    app_id: str | None = None,
    app_secret: str | None = None,
) -> str:
    """创建审批实例，返回 instance_code。

    - form：表单控件值 JSON 数组的压缩转义字符串，控件 id 须与定义一致
    - node_approver_open_id_list：自选审批人节点赋值，
      形如 [{"key": "<node_id>", "value": ["ou_xxx"]}]
    - uuid：幂等键，企业内唯一；冲突返回 60012
    需要应用开通 approval:approval 或 approval:instance scope。
    """
    body: dict[str, Any] = {
        "approval_code": approval_code,
        "open_id": initiator_open_id,
        "form": form,
    }
    if node_approver_open_id_list:
        body["node_approver_open_id_list"] = node_approver_open_id_list
    if uuid:
        body["uuid"] = uuid
    try:
        token = await get_tenant_token(app_id=app_id, app_secret=app_secret)
        data = await feishu_request(
            "POST",
            f"{APPROVAL_BASE}/instances",
            headers={"Authorization": f"Bearer {token}"},
            json_body=body,
        )
    except FeishuAPIError as exc:
        raise ApprovalAPIError(str(exc)) from exc
    instance_code = (data.get("data") or {}).get("instance_code")
    if not instance_code:
        raise ApprovalAPIError("创建审批实例成功但未返回 instance_code")
    return str(instance_code)


__all__ = [
    "ApprovalAPIError",
    "create_instance",
    "get_approval_detail",
    "get_instance",
    "form_widgets_to_fields",
    "list_instance_codes",
]
