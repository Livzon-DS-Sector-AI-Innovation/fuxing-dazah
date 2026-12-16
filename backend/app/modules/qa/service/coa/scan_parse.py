"""扫描件 PDF → 校验所需的识别结果（打印内容走 OCR，签字栏走多模态看图）。

- 打印内容：OCR（text_recognition）逐页识别 → deepseek-flash 值版提取 → 确定性
  复判，与 docx 导入同一条链路（扫描 PDF 的表格会 OCR 成带合并单元格的 HTML）。
- 签字栏：把末页渲染成图交给 deepseek-flash 看图。手写签名靠 OCR 文本不可靠——
  实测整列丢失、有签名读成空格、潦草签名读成「—」；看图判「有没有笔迹、像姓名
  还是像日期」才稳。末页找不到签字栏再往前翻（最多 _SIGNATURE_PAGE_LOOKBACK 页）。
- 兜底：OCR 整页失败（出错 / 输出截断 / 空页）时，把这一页渲染成图交给多模态整页
  转写。转写的数字精度不如 OCR，结果里带上 fallback_pages 让人逐项核对。

这里只负责「读出纸面上有什么」，不下结论；规则在 scan_rules。识别只读不落库。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

import httpx
import pymupdf
from PIL import Image

from app.core.exceptions import AppException
from app.modules.qa.service.coa.ai_parse import (
    OCR_FINISH_LENGTH,
    OcrPage,
    ai_client,
    chat_vision,
    extract_values,
    ocr_pages,
    require_ai,
)
from app.modules.qa.service.coa.docx_parse import CoaDocxParse
from app.modules.qa.service.coa.scan_rules import SignRow, normalize_signature_rows

logger = logging.getLogger(__name__)

# 150 dpi 的 A4 约 1240×1753：服务端进模型前还会缩放，再高没有收益、只会拖慢上传
_SCAN_DPI = 150
_JPEG_QUALITY = 88
_SIGNATURE_PAGE_LOOKBACK = 3

_SIGNATURE_PROMPT = """这是一份制药企业《检验报告单》（COA）扫描件的图片。页面最后一个表格是签字栏：每行一个签署角色（最左格是印刷的角色名），同一行里有一格是「签名格」（应手写签署人姓名），有一格是「日期格」（印有「日期」字样，后面手写签署日期）。
请逐行仔细看图，只输出一个 json 对象：
{
  "found": true 或 false,
  "rows": [
    {
      "role": "最左格印刷的角色原文",
      "signature": {"status": "signed / blank / unclear", "content_type": "name / date / other / none", "text": "签名格里手写的内容，尽量照抄；有笔迹但认不出就写 (有笔迹但无法辨认)；空白就给空字符串"},
      "date": {"status": "filled / blank / unclear", "content_type": "date / name / other / none", "text": "日期格里手写的内容，照抄；空白就给空字符串"}
    }
  ],
  "notes": ["其他异常的简要说明，没有就给空数组"]
}
判定要点：签名格 status=blank 只用于这一格确实没有任何手写笔迹（压线、写出格、被印章盖住但看得出有笔迹的，都算 signed）；content_type 按这一格里手写内容「像什么」判断：像姓名（汉字或字母连写）为 name，像日期（年月日数字）为 date。"""

_TRANSCRIBE_PROMPT = """这一页是一份制药企业《检验报告单》（COA）的扫描图片。请把页面上的全部文字原样转写出来：
- 表格用 HTML 的 table/tr/td 输出，跨行或跨列合并的单元格用 rowspan / colspan 标出，不要漏行；
- 数字、符号（≤ ≥ ＜ ＞ ～ ℃）、单位必须逐字准确，不要省略、不要改写；
- 手写内容（签名、日期）照抄，认不出就写 (有笔迹但无法辨认)；
- 不要解释、不要总结。
只输出一个 json 对象：{"text": "转写结果"}"""


@dataclass
class ScanParse:
    """一份扫描件的识别结果。"""

    parse: CoaDocxParse
    ocr_text: str  # 逐页拼接的识别文本（结论行从这里找）
    page_count: int
    fallback_pages: list[int] = field(default_factory=list)  # 交给多模态转写的页（1 起）
    signature_rows: list[SignRow] = field(default_factory=list)
    signature_page: int | None = None  # 签字栏在第几页（1 起）；None=没找到或看图失败


def open_scan(data: bytes) -> pymupdf.Document:
    """打开上传的 PDF：打不开、带打开密码、没有页面都直接 400。"""
    try:
        # PyMuPDF 的 Python 侧没有类型标注（同 toolbox 的 PyMuPDF 调用点）
        doc = pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call]
    except Exception as exc:  # noqa: BLE001 — 各类损坏都归成同一句给人看的提示
        raise AppException(
            status_code=400, message="PDF 无法读取（可能已加密或不是有效的 PDF）"
        ) from exc
    if doc.needs_pass:
        doc.close()  # type: ignore[no-untyped-call]
        raise AppException(status_code=400, message="PDF 设有打开密码，请解除密码后再上传")
    if doc.page_count == 0:
        doc.close()  # type: ignore[no-untyped-call]
        raise AppException(status_code=400, message="PDF 里没有页面")
    return doc


def page_count(data: bytes) -> int:
    with open_scan(data) as doc:
        return int(doc.page_count)


def render_page(data: bytes, index: int, *, dpi: int = _SCAN_DPI) -> bytes:
    """把 PDF 的一页渲染成 JPEG（同步、阻塞，调用方放到线程里跑）。"""
    with open_scan(data) as doc:
        if not 0 <= index < doc.page_count:
            raise IndexError(f"页号越界: {index}")
        pixmap = doc[index].get_pixmap(dpi=dpi)
        return bytes(pixmap.tobytes("jpeg", jpg_quality=_JPEG_QUALITY))


# 一张照片算一页。手机拍的 COA 走这条：机器人把照片按发送顺序交上来
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png")
# A4 纸面尺寸（磅）。照片按比例居中贴上去，和扫描 PDF 的页面一个样
_A4_LONG = 841.89
_A4_SHORT = 595.28
# 照片像素上限：5000 万像素解码一次约 200MB，再大服务端扛不住
MAX_IMAGE_PIXELS = 50_000_000


def is_image(filename: str) -> bool:
    return Path(filename).suffix.lower() in IMAGE_SUFFIXES


def _image_size(data: bytes, filename: str) -> tuple[int, int]:
    """只读文件头拿宽高，不整张解码——压缩比很高的超大图会先吃掉几百 MB 内存。"""
    try:
        with Image.open(BytesIO(data)) as image:
            return int(image.width), int(image.height)
    except Exception as exc:  # noqa: BLE001 — 各种损坏归成同一句给人看的提示
        raise AppException(
            status_code=400, message=f"图片 {Path(filename).name} 无法读取（可能已损坏）"
        ) from exc


def merge_scan_parts(parts: Sequence[tuple[str, bytes]]) -> bytes:
    """一份报告的若干部分合成一个 PDF：PDF 部分的全部页原样并入，图片各占一页 A4。

    只有一个 PDF 部分时原样返回（网页端上传的就是这种，行为不变）。
    图片读不出来或像素过高直接 400，不让它带着半份文档进识别。
    """
    if len(parts) == 1 and not is_image(parts[0][0]):
        return parts[0][1]
    out = pymupdf.open()  # type: ignore[no-untyped-call]
    try:
        for name, data in parts:
            if not is_image(name):
                with open_scan(data) as source:
                    out.insert_pdf(source)  # type: ignore[no-untyped-call]
                continue
            width, height = _image_size(data, name)
            if width * height > MAX_IMAGE_PIXELS:
                raise AppException(
                    status_code=400,
                    message=(
                        f"图片 {Path(name).name} 分辨率过高（{width}×{height}），"
                        f"请缩小到 {MAX_IMAGE_PIXELS // 10_000} 万像素以内再发"
                    ),
                )
            try:
                # 再解码一次确认图片没坏：宽高已从文件头读过，超大图不会走到这里
                pymupdf.Pixmap(data)  # type: ignore[no-untyped-call]
            except Exception as exc:  # noqa: BLE001 — 各种损坏归成同一句给人看的提示
                raise AppException(
                    status_code=400, message=f"图片 {Path(name).name} 无法读取（可能已损坏）"
                ) from exc
            page_width, page_height = (
                (_A4_SHORT, _A4_LONG) if width <= height else (_A4_LONG, _A4_SHORT)
            )
            page = out.new_page(width=page_width, height=page_height)
            page.insert_image(page.rect, stream=data, keep_proportion=True)  # type: ignore[no-untyped-call]
        return bytes(out.tobytes(garbage=4, deflate=True))  # type: ignore[no-untyped-call]
    finally:
        out.close()  # type: ignore[no-untyped-call]


async def parse_scan(data: bytes, filename: str) -> ScanParse:
    """扫描件 PDF → 识别结果：OCR（失败的页转多模态兜底）与看签字栏并行，再做提取。"""
    require_ai()
    pages = await asyncio.to_thread(page_count, data)
    async with ai_client() as client:
        # 两者互不依赖并行跑；return_exceptions 让一方失败时另一方照常收尾，
        # 否则客户端先关、留下的任务会在已关闭的连接上出错
        ocr, signature = await asyncio.gather(
            _ocr_with_fallback(client, data, filename, pages),
            _read_signature(client, data, pages),
            return_exceptions=True,
        )
    if isinstance(ocr, BaseException):
        raise _recognition_error(ocr)
    if isinstance(signature, BaseException):
        # _read_signature 自己兜住了看图错误，走到这里只可能是程序问题
        if not isinstance(signature, Exception):
            raise signature
        logger.warning("扫描件签字栏识别异常: %s", signature)
        signature = [], None
    texts, fallback_pages = ocr
    rows, signature_page = signature
    document_text = "\n\n".join(texts)
    async with ai_client() as client:
        try:
            parse = await extract_values(client, document_text)
        except AppException as exc:
            raise AppException(
                status_code=502, message=f"扫描件内容提取失败，请稍后重试（{exc.message}）"
            ) from exc
    return ScanParse(
        parse=parse,
        ocr_text=document_text,
        page_count=pages,
        fallback_pages=fallback_pages,
        signature_rows=rows,
        signature_page=signature_page,
    )


def _recognition_error(exc: BaseException) -> AppException:
    """OCR/转写阶段的异常 → 给人看的 502；原本就是业务异常的原样抛。"""
    if isinstance(exc, AppException):
        return exc
    if not isinstance(exc, Exception):
        raise exc
    logger.warning("扫描件识别失败: %s", exc)
    return AppException(
        status_code=502, message=f"扫描件识别失败，请稍后重试（{exc}）"
    )


async def _ocr_with_fallback(
    client: httpx.AsyncClient, data: bytes, filename: str, pages: int
) -> tuple[list[str], list[int]]:
    """逐页 OCR；整次调用失败或某一页不完整（截断 / 空页）的页转多模态转写。

    返回 (逐页文本, 走了兜底的页号（1 起）)。
    """
    ocr_by_index: dict[int, OcrPage] = {}
    try:
        ocr_by_index = {page.index: page for page in await ocr_pages(client, filename, data)}
    except Exception as exc:  # noqa: BLE001 — 整体失败不等于文件没救，全部页走兜底
        logger.warning("扫描件 OCR 失败，改由多模态逐页转写: %s", exc)
    texts: list[str] = []
    fallback_pages: list[int] = []
    for index in range(pages):
        page = ocr_by_index.get(index)
        if page is not None and page.finish_reason != OCR_FINISH_LENGTH and page.text.strip():
            texts.append(page.text)
            continue
        texts.append(await _transcribe_page(client, data, index))
        fallback_pages.append(index + 1)
    return texts, fallback_pages


async def _transcribe_page(client: httpx.AsyncClient, data: bytes, index: int) -> str:
    """OCR 失败的一页：渲染成图，交给多模态整页转写。"""
    jpeg = await asyncio.to_thread(render_page, data, index)
    payload = await chat_vision(client, _TRANSCRIBE_PROMPT, [jpeg])
    text = str(payload.get("text") or "").strip()
    if not text:
        raise RuntimeError(f"第 {index + 1} 页转写没有返回文字")
    return text


async def _read_signature(
    client: httpx.AsyncClient, data: bytes, pages: int
) -> tuple[list[SignRow], int | None]:
    """从末页往前找签字栏并逐行读出来，返回 (逐行结果, 所在页号（1 起）)。

    看图出错不算整份校验失败：返回空列表，由规则提示「未能识别签字栏，请人工核对」。
    """
    for index in range(pages - 1, max(-1, pages - 1 - _SIGNATURE_PAGE_LOOKBACK), -1):
        try:
            jpeg = await asyncio.to_thread(render_page, data, index)
            payload = await chat_vision(client, _SIGNATURE_PROMPT, [jpeg])
        except Exception as exc:  # noqa: BLE001 — 看图失败降级为人工核对
            logger.warning("扫描件签字栏识别失败: %s", exc)
            return [], None
        _found, rows = normalize_signature_rows(payload)
        if rows:
            return rows, index + 1
    return [], None
