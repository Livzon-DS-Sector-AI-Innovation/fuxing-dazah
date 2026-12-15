"""飞书审批定义读取（按编码缓存 10 分钟）：离职审批加载定义时用。

劳动合同续签不走飞书审批（平台发卡片请部门负责人确认，见 renewal.py），这里只剩
离职审批（offboarding/approval.py）需要「按编码读定义并缓存」。
"""

import logging
import time
from typing import Any

from app.modules.hr.approval_credentials import approval_credentials
from app.platform.integrations.feishu.approval import (
    ApprovalAPIError,
    get_approval_detail,
)

logger = logging.getLogger(__name__)

# 定义详情进程内缓存（控件 id 不常变，避免每次发起都打定义接口）
_definition_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_DEFINITION_TTL_SECONDS = 600


async def load_definition(approval_code: str) -> dict[str, Any] | None:
    """取审批定义（10 分钟缓存）。不可用返回 None。"""
    now = time.monotonic()
    cached = _definition_cache.get(approval_code)
    if cached and now - cached[0] < _DEFINITION_TTL_SECONDS:
        return cached[1]
    try:
        app_id, app_secret = approval_credentials()
        detail = await get_approval_detail(approval_code, app_id=app_id, app_secret=app_secret)
    except ApprovalAPIError as exc:
        logger.warning("获取审批定义失败: %s → %s", approval_code, exc)
        return None
    if detail.get("status") != "ACTIVE":
        logger.warning("审批定义未启用: %s status=%s", approval_code, detail.get("status"))
        return None
    _definition_cache[approval_code] = (now, detail)
    return detail
