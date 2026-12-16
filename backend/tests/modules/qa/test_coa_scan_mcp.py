"""QA 的 MCP 工具「校验 COA 扫描件」（飞书机器人走这条）。

AI 调用全部打桩：这里测的是权限门、一份报告的多个部分怎么合成、结果怎么整理成
能直接发到聊天窗口的文字。工具函数直接调用（set_context 注入会话），权限解析与
校验链路本身走真实代码。
"""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import BytesIO
from typing import Any

import pymupdf
import pytest
from fastmcp.tools.base import ToolResult
from PIL import Image
from starlette.routing import Mount

from app.core.exceptions import AppException
from app.modules.qa.mcp_tools import scan_verify as mcp_tool
from app.modules.qa.mcp_tools.scan_verify import ScanPart, ScanReport
from app.modules.qa.service.coa import scan_parse, scan_rules, scan_verify
from app.modules.qa.service.coa.scan_parse import ScanParse
from app.platform.mcp.deps import reset_context, set_context
from tests.modules.qa.test_coa_api import (
    ISSUE,
    MANAGE,
    READ,
    _client,
    _ensure_test_user,
    _mk_product,
    _mk_standard,
    _uniq,
)
from tests.modules.qa.test_coa_scan_verify import (
    CONCLUSION_HTML,
    GOOD_ITEMS,
    SIGNED,
    _blank_pdf,
    _scan,
    _stub_extract,
    _stub_vision,
)

pytestmark = pytest.mark.anyio

VERIFY = {"qa:coa:verify"}
WITH_VERIFY = MANAGE | VERIFY


@pytest.fixture(autouse=True)
def _no_real_ai(monkeypatch: pytest.MonkeyPatch) -> None:
    """本模块不调真实 AI：客户端换成空壳，需要走识别链路的用例再打桩具体函数。"""

    @asynccontextmanager
    async def _fake_client() -> AsyncIterator[object]:
        yield object()

    monkeypatch.setattr(scan_parse, "ai_client", _fake_client)
    monkeypatch.setattr(scan_parse, "require_ai", lambda: None)


def _png(width: int = 40, height: int = 60) -> bytes:
    """一张白底 PNG：模拟机器人发来的照片。"""
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), 0)
    pixmap.clear_with(255)
    return bytes(pixmap.tobytes("png"))


def _report(name: str, *parts: tuple[str, bytes]) -> ScanReport:
    return ScanReport(
        name=name,
        pages=[
            ScanPart(name=part_name, content_base64=base64.b64encode(data).decode())
            for part_name, data in parts
        ],
    )


def _parse_stub(
    monkeypatch: pytest.MonkeyPatch, scans: dict[str, ScanParse]
) -> dict[str, bytes]:
    """识别打桩：按报告名返回给定结果，并记下每份交给识别的字节（用来验证合成）。"""
    seen: dict[str, bytes] = {}

    async def _fake(data: bytes, filename: str) -> ScanParse:
        seen[filename] = data
        return scans[filename]

    monkeypatch.setattr(scan_verify, "parse_scan", _fake)
    return seen


async def _call(
    reports: list[ScanReport],
    perms: set[str] | None,
    *,
    operator_id: str = "",
    standard_id: str = "",
    code: str = "",
) -> tuple[ToolResult, dict[str, Any]]:
    """以给定权限的操作人调用工具；给了 code 就先建一个这个编号的客户标准。"""
    async with _client(perms) as (ac, session):
        user = await _ensure_test_user(session)
        standard: dict[str, Any] = {}
        if code:
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"], code=code)
        tokens = set_context(session)
        try:
            result = await mcp_tool.verify_coa_scans(
                reports, operator_id or str(user.id), standard_id
            )
        finally:
            reset_context(*tokens)
        return result, standard


def _text(result: ToolResult) -> str:
    """工具回给客户端的文字（FastMCP 把字符串包成了内容块列表）。"""
    return "".join(getattr(block, "text", str(block)) for block in result.content)


def _briefs(result: ToolResult) -> list[dict[str, Any]]:
    assert not result.is_error, _text(result)
    return result.structured_content["reports"]


class TestOperatorGate:
    async def test_operator_without_verify_permission_is_rejected(self, monkeypatch):
        """没有校验权限的操作人：直接说明没权限，一次识别都不发起。"""
        seen = _parse_stub(monkeypatch, {"a.pdf": _scan("HAP-3207-009")})
        result, _ = await _call([_report("a.pdf", ("a.pdf", _blank_pdf(1)))], READ | ISSUE)
        assert result.is_error
        assert "没有「COA 验证与校验报告」权限" in _text(result)
        assert seen == {}

    async def test_unknown_operator_is_rejected(self, monkeypatch):
        """操作人在系统里找不到：原样告诉机器人，不进入校验。"""
        _parse_stub(monkeypatch, {"a.pdf": _scan("HAP-3207-009")})
        result, _ = await _call(
            [_report("a.pdf", ("a.pdf", _blank_pdf(1)))],
            VERIFY,
            operator_id="查无此人-xyz",
        )
        assert result.is_error and "未找到用户" in _text(result)


class TestRenderText:
    async def test_batch_is_rendered_as_chat_ready_text(self, monkeypatch):
        """一批里一份通过、一份缺项：总览一行、每份一段，问题逐条编号，
        文字里没有飞书卡片不认的列表符号。"""
        code = _uniq("HAP-3999-009-")
        _parse_stub(monkeypatch, {"ok.pdf": _scan(code), "bad.pdf": _scan(code, items=GOOD_ITEMS[:2])})
        result, standard = await _call(
            [
                _report("ok.pdf", ("ok.pdf", _blank_pdf(1))),
                _report("bad.pdf", ("bad.pdf", _blank_pdf(1))),
            ],
            WITH_VERIFY,
            code=code,
        )
        text = _text(result)
        assert "**COA 校验结果：共 2 份，有问题 1 份，通过 1 份**" in text
        assert "**1. ok.pdf**" in text and "**2. bad.pdf**" in text
        assert "结论：校验通过，没有发现问题" in text
        assert "结论：发现 1 处问题" in text
        assert "批号：HAP2610005EB ｜ 流水号：26110618 ｜ 报告编号：COA-" + code in text
        assert f"客户标准：{standard['code']} {standard['name']}" in text
        assert "1. [问题] 检测结果：炽灼残渣：COA 上没有这一项" in text
        assert "签字栏（第 1 页）：" in text
        assert "3. 批准人：签名 张三 ｜ 日期 2026.11.06 ｜ 已签" in text
        assert "校验结果不保存" in text
        assert "\n- " not in text and "\n* " not in text
        # 结构化结果不带网页端那份逐项明细，但够机器人回答追问
        briefs = _briefs(result)
        assert [b["status"] for b in briefs] == ["passed", "issues"]
        assert "items" not in briefs[0] and len(briefs[1]["findings"]) == 1
        assert briefs[0]["standard"]["id"] == standard["id"]

    async def test_signature_problems_name_the_row(self, monkeypatch):
        """签字栏有问题：点出是哪一行、签名格和日期格各识别到了什么。"""
        code = _uniq("HAP-3999-009-")
        payload = {
            "found": True,
            "rows": [
                {
                    "role": "批准人",
                    "signature": {"status": "blank", "content_type": "none", "text": ""},
                    "date": {"status": "filled", "content_type": "date", "text": "2026.11.06"},
                },
                {
                    "role": "复核人",
                    "signature": {"status": "signed", "content_type": "date", "text": "2026.11.06"},
                    "date": {"status": "filled", "content_type": "name", "text": "李雪"},
                },
            ],
            "notes": [],
        }
        found, rows = scan_rules.normalize_signature_rows(payload)
        assert found
        _parse_stub(monkeypatch, {"ok.pdf": _scan(code, signature_rows=rows, signature_page=2)})
        result, _ = await _call(
            [_report("ok.pdf", ("ok.pdf", _blank_pdf(2)))], WITH_VERIFY, code=code
        )
        assert "签字栏（第 2 页）：" in _text(result)
        assert "1. 批准人：签名 （空白） ｜ 日期 2026.11.06 ｜ 问题：批准人未签字" in _text(result)
        assert "2. 复核人：签名 2026.11.06 ｜ 日期 李雪 ｜ 问题：复核人的签名和日期写反了" in _text(result)


class TestReportsOfSeveralParts:
    async def test_photos_of_one_report_become_pages_in_order(self, monkeypatch):
        """同一份报告的两张照片（一竖一横）：按顺序合成两页的 PDF 再识别，
        竖图落竖版 A4、横图落横版 A4；交给 OCR 的文件名补上 .pdf 扩展名。"""
        code = _uniq("HAP-3999-009-")
        ocr_seen: list[bytes] = []
        ocr_names: list[str] = []

        async def _ocr(_client: object, name: str, data: bytes) -> list[Any]:
            ocr_names.append(name)
            ocr_seen.append(data)
            return [
                scan_parse.OcrPage(0, "第一页", "stop"),
                scan_parse.OcrPage(1, CONCLUSION_HTML, "stop"),
            ]

        monkeypatch.setattr(scan_parse, "ocr_pages", _ocr)
        _stub_vision(monkeypatch, signature=[SIGNED])
        _stub_extract(monkeypatch, code)
        result, _ = await _call(
            [_report("照片 1-2", ("img_1.png", _png(40, 60)), ("img_2.png", _png(60, 40)))],
            WITH_VERIFY,
            code=code,
        )
        (brief,) = _briefs(result)
        assert brief["status"] == "passed" and brief["name"] == "照片 1-2"
        assert "**1. 照片 1-2**" in _text(result)
        # 报告名没有扩展名，交给 OCR 的要补成 .pdf
        assert ocr_names == ["照片 1-2.pdf"]
        # OCR 拿到的是合成的两页 PDF：第 1 页竖版、第 2 页横版
        with scan_parse.open_scan(ocr_seen[0]) as doc:
            assert doc.page_count == 2
            first, second = doc[0].rect, doc[1].rect
        assert first.height > first.width and second.width > second.height

    async def test_pdf_and_photo_are_merged_in_order(self, monkeypatch):
        """一份报告既有 PDF 又有照片：PDF 的页原样在前、照片各占一页接在后面，
        不能把 PDF 部分漏掉或调换顺序。"""
        code = _uniq("HAP-3999-009-")
        ocr_seen: list[bytes] = []

        async def _ocr(_client: object, _name: str, data: bytes) -> list[Any]:
            ocr_seen.append(data)
            return [
                scan_parse.OcrPage(0, "第一页", "stop"),
                scan_parse.OcrPage(1, "第二页", "stop"),
                scan_parse.OcrPage(2, CONCLUSION_HTML, "stop"),
            ]

        monkeypatch.setattr(scan_parse, "ocr_pages", _ocr)
        _stub_vision(monkeypatch, signature=[SIGNED])
        _stub_extract(monkeypatch, code)
        result, _ = await _call(
            [_report("混合 1-3", ("a.pdf", _blank_pdf(2)), ("b.png", _png(60, 40)))],
            WITH_VERIFY,
            code=code,
        )
        (brief,) = _briefs(result)
        assert brief["status"] == "passed" and brief["name"] == "混合 1-3"
        # 两页 PDF 在前（竖版），横版照片接在第 3 页
        with scan_parse.open_scan(ocr_seen[0]) as doc:
            rects = [(round(page.rect.width), round(page.rect.height)) for page in doc]
        assert rects == [(595, 842), (595, 842), (842, 595)]

    async def test_huge_pixel_photo_is_refused_before_decode(self):
        """像素数超上限的照片：只读文件头就拒，不整张解码（压缩炸弹会把内存打满）。"""
        buf = BytesIO()
        Image.new("1", (8000, 8000)).save(buf, format="PNG")
        result = scan_verify.prepare_report([("照片.png", buf.getvalue())])
        assert isinstance(result, AppException)
        assert "分辨率过高" in result.message

    def test_merged_document_over_the_limit_is_refused(self, monkeypatch):
        """逐个部分都合格、合成后却超过单份上限：这一份报错，不送去识别。"""
        monkeypatch.setattr(scan_verify.file_service, "MAX_FILE_SIZE", 1000)
        result = scan_verify.prepare_report([("a.png", _png(400, 600)), ("b.png", _png(400, 600))])
        assert isinstance(result, AppException)
        assert "合成后的文件" in result.message

    async def test_single_pdf_is_passed_through_untouched(self, monkeypatch):
        """只有一个 PDF 的报告原样进识别：网页端已验证过的字节不能被重新合成。"""
        code = _uniq("HAP-3999-009-")
        original = _blank_pdf(3)
        seen = _parse_stub(monkeypatch, {"a.pdf": _scan(code)})
        await _call([_report("a.pdf", ("a.pdf", original))], WITH_VERIFY, code=code)
        assert seen["a.pdf"] == original

    async def test_broken_photo_fails_only_its_report(self, monkeypatch):
        """一张照片读不出来：只有这一份报「没有校验成」，同批其它报告照常出结论。"""
        code = _uniq("HAP-3999-009-")
        _parse_stub(monkeypatch, {"ok.pdf": _scan(code)})
        broken = b"\x89PNG\r\n\x1a\n" + b"not really a png"
        result, _ = await _call(
            [
                _report("ok.pdf", ("ok.pdf", _blank_pdf(1))),
                _report("照片 1", ("img_1.png", broken)),
            ],
            WITH_VERIFY,
            code=code,
        )
        first, second = _briefs(result)
        assert first["status"] == "passed"
        assert second["status"] == "failed" and "img_1.png 无法读取" in second["error"]
        assert "**COA 校验结果：共 2 份，没校验成 1 份，通过 1 份**" in _text(result)

    async def test_unusable_parts_are_refused_before_recognition(self, monkeypatch):
        """不是 PDF 也不是 JPG/PNG 的部分、解不出的 base64：各自说明原因，不进识别。"""
        seen = _parse_stub(monkeypatch, {})
        result, _ = await _call([_report("x", ("x.docx", b"PK\x03\x04fake"))], VERIFY)
        assert "只支持 PDF" in _briefs(result)[0]["error"]

        result, _ = await _call(
            [ScanReport(name="y", pages=[ScanPart(name="y.pdf", content_base64="abcde")])],
            VERIFY,
        )
        assert "不是有效的 base64" in _briefs(result)[0]["error"]
        assert seen == {}


class TestStandardChoice:
    async def test_unmatched_report_lists_candidates_with_ids(self, monkeypatch):
        """报告编号对不上任何标准：列出候选标准和各自的 id，供用户挑了以后带标准重跑。"""
        known = _uniq("HAP-3999-009-")
        _parse_stub(monkeypatch, {"odd.pdf": _scan("HAP-0000-000-UNKNOWN")})
        result, standard = await _call(
            [_report("odd.pdf", ("odd.pdf", _blank_pdf(1)))], WITH_VERIFY, code=known
        )
        (brief,) = _briefs(result)
        assert brief["status"] == "unmatched" and brief["standard"] is None
        assert any(c["id"] == standard["id"] for c in brief["standard_candidates"])
        assert "结论：没有对上客户标准" in _text(result)
        assert "COA 上的报告编号是 COA-HAP-0000-000-UNKNOWN" in _text(result)
        assert "候选的客户标准（回复序号或编号即可）：" in _text(result)
        assert f"id={standard['id']}" in _text(result)

    async def test_chosen_standard_applies_to_every_report(self, monkeypatch):
        """用户选定的标准对这一批全部报告生效，不再按报告编号自动匹配。"""
        code = _uniq("HAP-3999-009-")
        _parse_stub(
            monkeypatch,
            {
                "a.pdf": _scan("HAP-0000-000-UNKNOWN-A"),
                "b.pdf": _scan("HAP-0000-000-UNKNOWN-B"),
            },
        )
        async with _client(WITH_VERIFY) as (ac, session):
            user = await _ensure_test_user(session)
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"], code=code)
            tokens = set_context(session)
            try:
                result = await mcp_tool.verify_coa_scans(
                    [
                        _report("a.pdf", ("a.pdf", _blank_pdf(1))),
                        _report("b.pdf", ("b.pdf", _blank_pdf(1))),
                    ],
                    str(user.id),
                    standard["id"],
                )
            finally:
                reset_context(*tokens)
        briefs = _briefs(result)
        assert [b["status"] for b in briefs] == ["passed", "passed"]
        assert {b["standard"]["id"] for b in briefs} == {standard["id"]}

    async def test_bad_standard_id_is_reported(self):
        """标准 id 写错：提示从候选里照抄，不进入校验。"""
        result, _ = await _call(
            [_report("a.pdf", ("a.pdf", _blank_pdf(1)))], VERIFY, standard_id="not-a-uuid"
        )
        assert result.is_error and "不是有效的客户标准 id" in _text(result)


class TestLimits:
    async def test_too_many_reports_in_one_call_is_refused(self):
        """一次超过 6 份报告：让机器人分批发，不开始识别。"""
        reports = [
            _report(f"{index}.pdf", (f"{index}.pdf", _blank_pdf(1))) for index in range(7)
        ]
        result, _ = await _call(reports, VERIFY)
        assert result.is_error and "一次最多校验 6 份报告" in _text(result)

    async def test_report_with_too_many_pages_fails_alone(self):
        """一份报告超过 10 页：只有这一份提示拆开再发。"""
        parts = [(f"p{index}.png", _png()) for index in range(11)]
        result, _ = await _call([_report("照片 1-11", *parts)], VERIFY)
        (brief,) = _briefs(result)
        assert brief["status"] == "failed" and "最多 10 个文件" in brief["error"]


def test_main_mounts_qa_mcp_endpoint():
    """/mcp/qa 是机器人访问这套工具的入口，漏挂载整条链路就不通。"""
    from app.main import app

    mounted = {route.path for route in app.routes if isinstance(route, Mount)}
    assert "/mcp/qa" in mounted
