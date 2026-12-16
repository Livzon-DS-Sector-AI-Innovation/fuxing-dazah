"""QA 模块暴露给 AI Agent 的 MCP Tools。

工具函数通过 @mcp.tool() 装饰器注册到 QA 模块的 FastMCP 实例（/mcp/qa）。
只暴露只读能力：写入类操作走网页端的登记与审批，不经过 Agent。
"""

from app.modules.qa.mcp_tools.scan_verify import (  # noqa: F401
    ScanPart,
    ScanReport,
    verify_coa_scans,
)
