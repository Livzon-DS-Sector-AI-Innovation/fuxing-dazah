"""QA 模块对外 MCP Tools：COA 校验报告（只读）。

给飞书机器人用：操作人发来盖章签字后的 COA 扫描 PDF 或照片，这里对照系统里配置的
客户标准校验，并把结论整理成可以直接转发给用户的文字。只读、不落库——校验结果
不保存，和网页端的「校验报告」一样是即用即走的工具。
"""

from __future__ import annotations

import base64
import binascii
import uuid
from collections.abc import Sequence
from typing import Any

from fastmcp.tools.base import ToolResult
from pydantic import BaseModel, Field

from app.core.exceptions import AppException
from app.modules.qa.service.coa import scan_verify
from app.platform.identity.mcp_tools import resolve_user
from app.platform.identity.models import User
from app.platform.mcp.deps import get_db
from app.platform.mcp.server import get_module_mcp
from app.platform.permission import deps as permission_deps

mcp = get_module_mcp("qa")

# 与网页端「验证」「校验报告」同一个权限
VERIFY_PERMISSION = "qa:coa:verify"
# 候选标准最多列这么多条：再多在聊天窗口里也没法挑
_CANDIDATE_LIMIT = 20

_SECTION_LABELS = {
    "batch": "批次信息",
    "result": "检测结果",
    "conclusion": "结论",
    "signature": "签字栏",
    "report": "报告识别",
}
# 逐条编号、不用「- 」列表：飞书卡片的 markdown 不认列表符号
_SEVERITY_LABELS = {"fail": "问题", "review": "需核对", "info": "提示"}
_VERDICT_LABELS = {"fail": "问题", "review": "需核对"}
_STATUS_NAMES = {
    "passed": "通过",
    "issues": "有问题",
    "review": "需核对",
    "unmatched": "未匹配标准",
    "failed": "没校验成",
}
# 总览里的排列顺序：越要紧越靠前
_STATUS_ORDER = ("issues", "review", "unmatched", "failed", "passed")


class ScanPart(BaseModel):
    """一份报告的一个部分：PDF（取它的全部页）或一张照片（JPG / PNG，占一页）。"""

    name: str = Field(description="文件名（带扩展名：.pdf / .jpg / .jpeg / .png）")
    content_base64: str = Field(
        description="文件内容的 base64（不含 data:image/xxx;base64, 前缀）"
    )


class ScanReport(BaseModel):
    """一份要校验的 COA：同一份报告的多张照片按顺序放进 pages。"""

    name: str = Field(
        description="报告名，回给用户时用来指认这一份（PDF 用文件名，照片用「照片 2-3」这类）"
    )
    pages: list[ScanPart] = Field(
        description="按顺序的各部分：PDF 取它的全部页，照片一张算一页"
    )


# ─────────────────────── 入参整理 ───────────────────────


async def _check_operator(operator_id: str) -> str | None:
    """操作人必须是系统用户且有校验权限；不通过时返回给用户看的说明。"""
    try:
        user: User = await resolve_user(get_db(), operator_id)
    except ValueError as exc:
        return str(exc)
    perms = await permission_deps.get_user_permissions(str(user.id), get_db())
    if VERIFY_PERMISSION not in perms:
        return f"你（{user.name}）没有「COA 验证与校验报告」权限，请联系 QA 管理员开通后再试。"
    return None


def _decode(report: ScanReport) -> scan_verify.ReportParts | AppException:
    """base64 → 字节。解不出来的只算这一份的错，不影响同批其它报告。"""
    parts: list[tuple[str, bytes]] = []
    for part in report.pages:
        try:
            parts.append((part.name, base64.b64decode(part.content_base64)))
        except (binascii.Error, ValueError):
            return AppException(
                status_code=400, message=f"{part.name} 的内容不是有效的 base64"
            )
    return parts


def _error(message: str, **extra: Any) -> ToolResult:
    return ToolResult(
        content=message,
        structured_content={"error": message, **extra},
        is_error=True,
    )


# ─────────────────────── 结果 → 给人看的文字 ───────────────────────


def _cell_text(cell: dict[str, Any]) -> str:
    """签字栏一格的文字：空白、看不清要有说法，不能留成空。"""
    text = cell.get("text") or ""
    if cell.get("status") == "blank" or cell.get("content_type") == "none":
        return text or "（空白）"
    if cell.get("status") == "unclear":
        return text or "（看不清）"
    return text or "（有笔迹但无法辨认）"


def _title(result: dict[str, Any]) -> str:
    """一份报告的总结论，与网页端结论块同一个说法。"""
    status = result["status"]
    fail = result["counts"]["fail"]
    review = result["counts"]["review"]
    if status == "review":
        return f"没有确定的问题，有 {review} 处需要人工核对"
    if status == "issues":
        more = f"，另有 {review} 处需要人工核对" if review else ""
        return f"发现 {fail} 处问题{more}"
    return {
        "passed": "校验通过，没有发现问题",
        "unmatched": "没有对上客户标准",
        "failed": "这份报告没有校验成",
    }[status]


def _numbered(title: str, items: Sequence[str]) -> list[str]:
    return [title, *(f"{index}. {item}" for index, item in enumerate(items, 1))]


def _report_lines(result: dict[str, Any]) -> list[str]:
    """一份报告的结论 → 聊天窗口里的一段。"""
    lines = [f"结论：{_title(result)}"]
    if result["status"] == "failed":
        lines.append(f"原因：{result['error']}")
        return lines

    report = result["report"] or {}
    head = [
        f"{label}：{report[key]}"
        for label, key in (
            ("批号", "batch_no"),
            ("流水号", "serial_no"),
            ("报告编号", "report_no"),
        )
        if report.get(key)
    ]
    if head:
        lines.append(" ｜ ".join(head))

    if result["status"] == "unmatched":
        number = report.get("report_no")
        lines.append(
            f"COA 上的报告编号是 {number}，系统里没有这个编号的客户标准。"
            if number
            else "没能从这一份上识别出报告编号，无法自动匹配客户标准。"
        )
        candidates = result["standard_candidates"]
        if not candidates:
            lines.append("系统里没有可选的客户标准。")
            return lines
        shown = candidates[:_CANDIDATE_LIMIT]
        lines += _numbered(
            "候选的客户标准（回复序号或编号即可）：",
            [
                " ｜ ".join(
                    part
                    for part in (
                        " ".join(
                            bit
                            for bit in (
                                standard.get("product_name"),
                                standard["code"],
                                standard["name"],
                            )
                            if bit
                        ),
                        f"id={standard['id']}",
                    )
                )
                for standard in shown
            ],
        )
        if len(candidates) > len(shown):
            lines.append(f"（另有 {len(candidates) - len(shown)} 个没有列出，可回复准确的编号）")
        return lines

    standard = result["standard"] or {}
    lines.append(f"客户标准：{standard.get('code', '')} {standard.get('name', '')}".strip())

    findings = result["findings"]
    to_handle = [f for f in findings if f["severity"] != "info"]
    if to_handle:
        lines += _numbered(
            "需要处理 / 核对：",
            [
                f"[{_SEVERITY_LABELS[f['severity']]}] "
                f"{_SECTION_LABELS.get(f['section'], '')}：{f['message']}"
                for f in to_handle
            ],
        )
    else:
        lines.append("批次信息、检测结果、结论和签字栏都核过，没有发现问题。")

    signature = result["signature"]
    if signature and signature.get("found"):
        rows = []
        for row in signature["rows"]:
            signed = f"签名 {_cell_text(row['signature'])} ｜ 日期 {_cell_text(row['date'])}"
            if row.get("status") == "pass":
                rows.append(f"{row['role']}：{signed} ｜ 已签")
            else:
                verdict = _VERDICT_LABELS.get(row.get("status"), "需核对")
                rows.append(f"{row['role']}：{signed} ｜ {verdict}：{row.get('message') or ''}")
        lines += _numbered(f"签字栏（第 {signature.get('page')} 页）：", rows)

    tips = [f["message"] for f in findings if f["severity"] == "info"]
    if tips:
        lines += _numbered("提示：", tips)
    return lines


def render_results(results: Sequence[dict[str, Any]]) -> str:
    """一批校验结果 → 可以整段转发到飞书的文字。"""
    tally: dict[str, int] = {}
    for result in results:
        tally[result["status"]] = tally.get(result["status"], 0) + 1
    # 总览按「越要紧越靠前」排：有问题的排头，通过的垫底
    summary = "，".join(
        [f"共 {len(results)} 份"]
        + [
            f"{_STATUS_NAMES[status]} {tally[status]} 份"
            for status in _STATUS_ORDER
            if tally.get(status)
        ]
    )
    blocks = [f"**COA 校验结果：{summary}**"]
    for index, result in enumerate(results, 1):
        blocks.append("\n".join([f"**{index}. {result['filename']}**", *_report_lines(result)]))
    blocks.append("校验结果不保存；识别可能有偏差，结论以纸质原件为准。")
    return "\n\n".join(blocks)


def _brief(result: dict[str, Any]) -> dict[str, Any]:
    """结构化结果：不带逐项明细（那是给网页看的），够机器人回答追问和带标准重跑。"""
    report = result["report"] or {}
    standard = result["standard"]
    return {
        "name": result["filename"],
        "status": result["status"],
        "conclusion": _title(result),
        "error": result["error"],
        "batch_no": report.get("batch_no"),
        "serial_no": report.get("serial_no"),
        "report_no": report.get("report_no"),
        "standard": {key: standard[key] for key in ("id", "code", "name")} if standard else None,
        "standard_candidates": [
            {key: candidate.get(key) for key in ("id", "code", "name", "product_name")}
            for candidate in result["standard_candidates"]
        ],
        "fallback_pages": result["fallback_pages"],
        "findings": result["findings"],
        "signature": result["signature"],
    }


# ─────────────────────── MCP Tool ───────────────────────


@mcp.tool()
async def verify_coa_scans(
    reports: list[ScanReport],
    operator_id: str,
    standard_id: str = "",
) -> ToolResult:
    """校验盖章签字后的 COA（检验报告单）扫描件或照片：对照系统里配置的客户标准，核检测结果是否合格、必填内容是否都填了、末表签字栏的签名和日期是否签对位置。只读，不保存任何数据。

    一次最多 6 份报告，每份约 20~40 秒。返回的文字已经排好版（逐条编号），可以整段
    转发给用户。没对上客户标准的报告会列出候选和各自的 id：用户选定后，带上
    standard_id 把这几份再调用一次。

    Args:
        reports: 要校验的报告，按用户发送的顺序；同一份报告的多张照片放进同一项的 pages
        operator_id: 操作人的 user_id（消息开头的 [系统] 前缀里有）
        standard_id: 用户选定的客户标准 id；带了就不再按报告编号自动匹配，对这一批全部报告生效
    """
    denied = await _check_operator(operator_id)
    if denied is not None:
        return _error(denied, reason="forbidden")
    if not reports:
        return _error("没有要校验的报告：请先把 COA 扫描件 PDF 或照片发给机器人。")
    chosen: uuid.UUID | None = None
    if standard_id:
        try:
            chosen = uuid.UUID(standard_id)
        except ValueError:
            return _error("standard_id 不是有效的客户标准 id，请从上一次结果的候选里照抄。")
    try:
        results = await scan_verify.verify_reports(
            get_db(),
            [(report.name, _decode(report)) for report in reports],
            standard_id=chosen,
        )
    except AppException as exc:
        return _error(exc.message)
    return ToolResult(
        content=render_results(results),
        structured_content={"reports": [_brief(result) for result in results]},
    )
