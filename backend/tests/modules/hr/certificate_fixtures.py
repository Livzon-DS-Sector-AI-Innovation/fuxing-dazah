"""证件识别 / 批量导入测试共用的夹具：假的 AI 客户端、模型返回的证件对象、识别结论的构造。

AI 接口用 httpx.MockTransport 模拟（不触达真实 DeepSeek）。模型返回的身份证号用
labor_contract_fixtures.fake_id_card 造（前 6 位是测试专用段，不会撞上真人）。
"""

import io
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import date
from typing import Any
from uuid import UUID, uuid4

import httpx
import pymupdf

from app.modules.hr.labor_contract.contract_recognize import open_pdf
from app.modules.hr.service import certificate_batch_import as batch
from app.modules.hr.service import certificate_scan as scan
from tests.modules.hr import labor_contract_fixtures as fx

# 一个 18 位毕业证编号（学校码用测试专用段）和一个 16 位学位证编号
DIPLOMA_NO = "990101202505000001"
DEGREE_NO = "9901042025000001"


def id_card_with_birth(day: int = 15) -> str:
    """校验位正确、号里出生日期是 1990-01-<day> 的身份证号。"""
    for tail in range(1000):
        number = fx.fake_id_card(day * 1000 + tail)
        if scan.id_card_birth(number) == date(1990, 1, day):
            return number
    raise AssertionError("总能造出一个号里生日有效的号码")


def id_card_doc(
    *, name: str = "张三", number: str | None = None, birth: str | None = None,
    validity: str | None = "2020.01.01-2040.01.01", back_only: bool = False,
) -> dict[str, Any]:
    """模型读身份证页返回的对象。默认正反面在同一条里；back_only 只给国徽面（拆成两条时的第二条），
    validity=None 只给人像面。"""
    number = number if number is not None else id_card_with_birth()
    if birth is None:
        parsed = scan.id_card_birth(number)
        birth = parsed.isoformat() if parsed else None
    front = None if back_only else {"name": name, "gender": "男", "birth": birth, "id_number": number}
    back = {"issuer": "测试市公安局", "validity": validity} if validity is not None else None
    return {"doc_type": scan.DOC_ID_CARD, "front": front, "back": back}


def diploma_doc(
    doc_type: str = scan.DOC_GRADUATION, *, name: str = "张三", birth: str | None = "1990-01-15",
    number: str | None = None, issue_date: str | None = "2025-06-02", **extra: Any,
) -> dict[str, Any]:
    """模型读毕业证 / 学位证页返回的对象；默认各项都读得出来，编号按证件类型给常规位数（没读出编号传 number=""）。"""
    if number is None:
        number = DEGREE_NO if doc_type == scan.DOC_DEGREE else DIPLOMA_NO
    return {
        "doc_type": doc_type,
        "name": name,
        "birth": birth,
        "school": "测试学院",
        "major": "测试专业",
        "education_level": "本科" if doc_type == scan.DOC_GRADUATION else None,
        "degree": "理学学士" if doc_type == scan.DOC_DEGREE else None,
        "certificate_no": number,
        "issue_date": issue_date,
        "expiry_date": None,
        "is_permanent": False,
    } | extra


def other_doc(doc_type: str = scan.DOC_HEALTH, **extra: Any) -> dict[str, Any]:
    """模型读健康证 / 资格证等其它证件返回的对象。"""
    return {
        "doc_type": doc_type,
        "name": "张三",
        "certificate_name": "健康证明",
        "certificate_no": "JK20250001",
        "issue_date": "2025-03-01",
        "expiry_date": "2026-03-01",
        "is_permanent": False,
    } | extra


def two_page_pdf() -> bytes:
    """两页渲染出来不一样的扫描件 PDF（第二页多一块黑色）：测试里据此分辨模型读到的是哪一页。"""
    doc = pymupdf.open()  # type: ignore[no-untyped-call]
    for index in range(2):
        page = doc.new_page()
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), 0)  # type: ignore[no-untyped-call]
        pixmap.clear_with(200)  # type: ignore[no-untyped-call]
        page.insert_image(page.rect, pixmap=pixmap)  # type: ignore[no-untyped-call]
        if index == 1:
            page.draw_rect(pymupdf.Rect(60, 600, 300, 700), color=(0, 0, 0), fill=(0, 0, 0))  # type: ignore[no-untyped-call]
    buffer = io.BytesIO()
    doc.save(buffer)  # type: ignore[no-untyped-call]
    doc.close()  # type: ignore[no-untyped-call]
    return buffer.getvalue()


def render_page(data: bytes, page_no: int, dpi: int = 72) -> bytes:
    """把 PDF 的某一页（页码从 1 起）渲染成 JPEG：用来比对拆出来的页和原来的是不是同一页。"""
    doc = open_pdf(data)
    try:
        return scan._render(doc[page_no - 1], dpi)
    finally:
        doc.close()


def chat_response(documents: list[dict[str, Any]]) -> httpx.Response:
    """视觉模型接口的正常返回：证件列表的 JSON。"""
    return httpx.Response(200, json={
        "choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps({"documents": documents}, ensure_ascii=False),
        }}],
    })


def ocr_response(*pages: str) -> httpx.Response:
    """OCR 接口的正常返回：每页的文字。"""
    return httpx.Response(200, json={"pages": [{"text": text} for text in pages]})


def fake_ai_client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    """假的 DeepSeek 客户端：handler 收到请求、返回预设响应。"""
    return httpx.AsyncClient(
        base_url="https://ai.test/v1", transport=httpx.MockTransport(handler),
    )


@asynccontextmanager
async def scripted_ai(
    vision: Callable[[], httpx.Response], ocr: Callable[[], httpx.Response],
) -> AsyncIterator[httpx.AsyncClient]:
    """替代 certificate_scan.ai_client：视觉和 OCR 两个接口各按给定函数出响应（函数可读可变的脚本）。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return ocr() if request.url.path == "/tools/ocr" else vision()

    async with fake_ai_client(handler) as client:
        yield client


def roster_entry(
    name: str, *, id_card: str | None = None, employee_number: str | None = None,
    employee_id: UUID | None = None,
) -> batch.RosterEntry:
    return batch.RosterEntry(
        id=employee_id or uuid4(),
        name=name,
        employee_number=employee_number or fx.number(),
        department="人力资源部",
        id_card=(id_card or "").strip().upper() or None,
    )


def roster(*entries: batch.RosterEntry) -> batch.RosterIndex:
    """按员工档案条目建索引（同 load_roster 的结构）。"""
    index = batch.RosterIndex(by_id_card={}, by_name={}, by_number={})
    for entry in entries:
        if entry.id_card:
            index.by_id_card.setdefault(entry.id_card, []).append(entry)
        index.by_name.setdefault(entry.name, []).append(entry)
        index.by_number[entry.employee_number] = entry
    return index
