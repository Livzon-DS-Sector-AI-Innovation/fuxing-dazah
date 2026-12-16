"""劳动合同扫描件识别：读出封面上的乙方姓名、身份证号和「第一条 劳动合同期限」。

公司存量的劳动合同都是同一本《劳动合同书》模板的扫描件：姓名、身份证号、合同期限
是手写在印刷体表格里的。实测整页 OCR 会把横线上的手写内容当成空白下划线丢掉
（4 份样例身份证只读对 1 份），所以这里不整页读，而是「裁小了再读」：

1. 按模板版式裁出两块小图——封面的「职工姓名 / 身份证号码」两栏、第二页上半部分的
   「第一条 劳动合同期限」——交给视觉模型专门读手写（图小，手写字在模型眼里才够大）；
2. 读出来的结果能确定性校验的就在代码里校验：身份证号查校验位，期限查起止先后；
3. 扫描件整体偏移使裁剪不完整、或校验不过时，用 OCR 的版面坐标找到印刷体锚点
   （「职工姓名」「身份证号码」「第一条 劳动合同期限」）按实际位置重新裁；仍然不行
   退到整页读，并在结果里标明这块不是按模板版式读出来的（把握小一些）。

手写姓名每次读出来的都可能不一样（签名体），所以姓名只给人看、不参与判定，
对上人靠身份证号和文件名。身份证号只用来和员工档案比对，日志里不出现完整号码。
"""

import asyncio
import base64
import json
import logging
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import httpx
import pymupdf

from app.core.exceptions import AppException
from app.modules.hr.config import HR_AI_API_KEY, HR_AI_BASE_URL, HR_AI_MODEL

logger = logging.getLogger(__name__)

READ_TIMEOUT = 120.0
LOCATE_TIMEOUT = 120.0
_MAX_TOKENS = 2048
MAX_PAGES = 60

Rect = tuple[float, float, float, float]  # x0, y0, x1, y1，相对页面宽高的 0~1 比例

# 公司《劳动合同书》模板的版式：封面下方是「职工姓名 / 身份证号码」两栏，第二页
# 上半部分是「第一条 劳动合同期限」。扫描件会有少许偏移，留了余量。
PERSON_PAGE = 0
TERM_PAGE = 1
PERSON_REGION: Rect = (0.06, 0.56, 0.96, 0.79)
TERM_REGION: Rect = (0.03, 0.10, 0.99, 0.35)
FULL_PAGE: Rect = (0.0, 0.0, 1.0, 1.0)
CROP_DPI = 200  # 送去读手写的小图：手写字要够大
LOCATE_DPI = 150  # 送去定位锚点的整页图：印刷体够认就行
PREVIEW_DPI = 110  # 核对页预览整页

SOURCE_REGION = "region"  # 按模板版式裁剪读出来的
SOURCE_LOCATED = "located"  # 版式有偏移，按 OCR 锚点重新定位后读出来的
SOURCE_PAGE = "page"  # 定位不到，退到整页读的

PERSON_PROMPT = """这是一页《劳动合同书》扫描件的局部，「职工姓名（乙方）：」和「身份证号码：」两栏的内容是手写的，其余是印刷体。
请仔细辨认手写内容：
1. name：职工姓名栏手写的姓名，按简体汉字输出；某个字实在认不出就用「?」占位。
2. id_digits：身份证号码栏是一排方格，每格一个手写数字或字母。按从左到右逐格读出，只输出数字和字母，不要空格（身份证号是 18 位，末位可能是 X）；没有填写的格子跳过。
3. unsure_cells：哪些格子的字迹你拿不准（格子序号从 1 开始），没有就给空数组。
4. visible_complete：这张图是否完整包含了「职工姓名（乙方）：」一整栏和「身份证号码：」的全部方格（没有被图片边缘裁掉）；完整为 true，被裁掉为 false。
只输出一个 JSON 对象，不要输出其它文字。"""

TERM_PROMPT = """这是一页《劳动合同书》扫描件的局部，是「第一条 劳动合同期限」条款。印刷体里的空白横线上是手写填写的内容，没填的横线上可能画了斜线。
请仔细辨认手写内容：
1. option：「双方同意本合同期限为___（选择以下一种）」横线上手写的是 ①、②、③ 中的哪一个，输出 1 / 2 / 3；认不出给 null。
2. years_text：「有固定期限：___年」横线上手写的年数，照抄原字（常见是大写汉字，如「叁」「陆」，也可能写成「叁年」）；没填给空字符串。
3. start / end：「有固定期限」这一行里「从__年__月__日始至__年__月__日止」的手写日期，格式 YYYY-MM-DD；哪一位看不清、没填就给 null。
4. open_start：「无固定期限：从__年__月__日始」这一行手写的起始日期，格式 YYYY-MM-DD；没填给 null。
5. unsure：哪些字迹你拿不准，用一句话说明；没有就给空字符串。
6. visible_complete：这张图是否完整包含了 1.1 的 ①②③ 三行文字（没有被图片边缘裁掉）；完整为 true，被裁掉为 false。
提示：手写的年份都是 19xx 或 20xx 年；数字可能写得很潦草，请结合上下文（比如年数）判断，但没填的日期不要推测。
只输出一个 JSON 对象，不要输出其它文字。"""

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECKS = "10X98765432"
_ID_RE = re.compile(r"^\d{17}[\dX]$")
# 手写体里常见的高低混淆：字母 O、I 当数字 0、1
_ID_LOOKALIKES = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1"})
_DATE_RE = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")
_MIN_YEAR, _MAX_YEAR = 1980, 2100
_CN_DIGITS = {"壹": 1, "一": 1, "贰": 2, "二": 2, "两": 2, "叁": 3, "三": 3, "肆": 4, "四": 4,
              "伍": 5, "五": 5, "陆": 6, "六": 6, "柒": 7, "七": 7, "捌": 8, "八": 8, "玖": 9, "九": 9}


class RecognitionError(Exception):
    """识别没做成（文件读不了、AI 接口失败、输出不是合法 JSON）；消息直接给录入人员看。"""


@dataclass(slots=True)
class Recognition:
    """一份扫描件上读出来的合同信息（未落库）。"""
    name: str | None = None  # 手写姓名的辨认结果，只给人看，不拿来判定
    id_card: str | None = None  # 完整号码，只在服务端内存里用来对人
    id_card_valid: bool = False
    term_kind: str | None = None  # fixed / open / task
    start_date: date | None = None
    end_date: date | None = None
    years_text: str | None = None  # 「有固定期限：___年」横线上写的年数原文
    notes: list[str] = field(default_factory=list)  # 模型说拿不准的地方
    # person / term 各自在哪一步读出来的（SOURCE_*），不是 region 的把握小一些
    sources: dict[str, str] = field(default_factory=dict)
    # person / term 实际读的那块页面（页码从 1 起 + 相对区域），核对页放大同一块给人比对
    regions: dict[str, dict[str, Any]] = field(default_factory=dict)


def require_ai() -> None:
    """AI 没配置直接 503：核对页仍可手工填写，但自动识别做不了。"""
    if not HR_AI_API_KEY:
        raise AppException(
            status_code=503,
            message="AI 服务未配置（HR_AI_API_KEY），无法自动识别合同内容，请在核对页手工填写",
        )


@asynccontextmanager
async def ai_client() -> AsyncIterator[httpx.AsyncClient]:
    """带鉴权的 DeepSeek 客户端，用完即关。"""
    require_ai()
    async with httpx.AsyncClient(
        base_url=HR_AI_BASE_URL.rstrip("/"),
        headers={"Authorization": f"Bearer {HR_AI_API_KEY}"},
        trust_env=False,
    ) as client:
        yield client


# ─── 确定性工具 ───


def normalize_id_card(value: Any) -> str | None:
    """身份证号去掉空格和分隔符、X 转大写、O/I 按手写混淆换成 0/1；不是 18 位返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    raw = re.sub(r"[\s\-]", "", str(value)).translate(_ID_LOOKALIKES).upper()
    return raw if _ID_RE.match(raw) else None


def id_card_checksum_ok(id_card: str) -> bool:
    """GB 11643 的 mod 11-2 校验位：识别错了一位数字时这里会对不上。"""
    total = sum(int(char) * weight for char, weight in zip(id_card[:17], _ID_WEIGHTS, strict=True))
    return _ID_CHECKS[total % 11] == id_card[17]


def parse_date(value: Any) -> date | None:
    """模型给的日期 → date；认 YYYY-MM-DD 与 YYYY年M月D日，年份离谱或不是日期返回 None。"""
    if value is None or isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    match = _DATE_RE.search(str(value))
    if not match:
        return None
    year, month, day = (int(part) for part in match.groups())
    if not _MIN_YEAR <= year <= _MAX_YEAR:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_years(value: Any) -> int | None:
    """横线上写的年数 → 整数：阿拉伯数字或汉字数字（叁、三、拾贰、12 都认），看不出给 None。"""
    if value is None or isinstance(value, bool):
        return None
    text = re.sub(r"[\s年]", "", str(value))  # 「叁年」「3 年」都写成「叁」「3」
    if not text:
        return None
    digits = re.search(r"\d{1,2}", text)
    if digits:
        return int(digits.group())
    if not all(char in _CN_DIGITS or char in "拾十" for char in text):
        return None
    if "拾" in text or "十" in text:
        tens_text, ones_text = re.split(r"[拾十]", text, maxsplit=1)
        tens = _CN_DIGITS[tens_text] if tens_text else 1  # 「拾」自己就是十
        return tens * 10 + (_CN_DIGITS.get(ones_text, 0) if ones_text else 0)
    return _CN_DIGITS.get(text) if len(text) == 1 else None


def _clean_text(value: Any, limit: int = 255) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text[:limit] or None


def _option(value: Any) -> int | None:
    """选项：模型给 1 / 2 / 3 或 "1"；其它一律当作没认出来。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int) and 1 <= value <= 3:
        return value
    if isinstance(value, str) and value.strip() in {"1", "2", "3"}:
        return int(value.strip())
    return None


# ─── 读 PDF 页面 ───


def open_pdf(data: bytes) -> Any:
    """打开 PDF：读不了、设有打开密码、没有页面都抛 RecognitionError（调用方负责 close）。"""
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")  # type: ignore[no-untyped-call]
    except Exception as exc:  # noqa: BLE001 — 各类损坏都归成同一句给人看的提示
        raise RecognitionError("PDF 无法读取（可能已加密或不是有效的 PDF）") from exc
    if doc.needs_pass:
        doc.close()  # type: ignore[no-untyped-call]
        raise RecognitionError("PDF 设有打开密码，请解除密码后再上传")
    if doc.page_count == 0:
        doc.close()  # type: ignore[no-untyped-call]
        raise RecognitionError("PDF 里没有页面")
    return doc


def render_region(page: Any, rect: Rect, *, dpi: int) -> bytes:
    """页面的指定比例区域渲染成 JPEG（扫描件以黑白为主，JPEG 体积小、传得快）。"""
    # PyMuPDF 的 Python 侧没有类型标注（同 QA 扫描件的 PyMuPDF 调用点）
    box = page.rect
    clip = pymupdf.Rect(  # type: ignore[no-untyped-call]
        box.x0 + rect[0] * box.width, box.y0 + rect[1] * box.height,
        box.x0 + rect[2] * box.width, box.y0 + rect[3] * box.height,
    )
    pixmap = page.get_pixmap(dpi=dpi, clip=clip)
    return pixmap.tobytes("jpeg", jpg_quality=88)  # type: ignore[no-any-return]


def page_image(data: bytes, page_no: int, *, dpi: int = PREVIEW_DPI) -> bytes:
    """扫描件某一页的整页图（核对页预览用）；页码从 1 起，超出范围抛 ValueError。"""
    doc = open_pdf(data)
    try:
        if not 1 <= page_no <= doc.page_count:
            raise ValueError("页码超出范围")
        return render_region(doc[page_no - 1], FULL_PAGE, dpi=dpi)
    finally:
        doc.close()


# ─── 视觉模型读手写 ───


def _json_object(content: str) -> dict[str, Any]:
    """模型输出里的 JSON 对象；偶发被 ```json 围栏包一层，剥掉再解析。"""
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RecognitionError(f"AI 返回的内容不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise RecognitionError("AI 返回的内容不是 JSON 对象")
    return payload


async def read_image(client: httpx.AsyncClient, image: bytes, prompt: str) -> dict[str, Any]:
    """把一小块扫描图交给视觉模型按字段说明读手写，返回 JSON。

    关掉思考模式：读几个手写字段不需要长推理，2 秒左右出结果且同样准；
    开着的话推理会吃满输出上限，返回半截 JSON。
    """
    try:
        resp = await client.post(
            "/chat/completions",
            json={
                "model": HR_AI_MODEL,
                "messages": [{
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": "data:image/jpeg;base64," + base64.b64encode(image).decode(),
                            },
                        },
                        {"type": "text", "text": prompt},
                    ],
                }],
                "thinking": {"type": "disabled"},
                "temperature": 0,
                "max_tokens": _MAX_TOKENS,
            },
            timeout=READ_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise RecognitionError(f"识别请求失败：{exc.__class__.__name__}") from exc
    if resp.status_code >= 400:
        raise RecognitionError(f"识别失败（HTTP {resp.status_code}）：{resp.text[:200]}")
    choice = (resp.json().get("choices") or [{}])[0]
    if choice.get("finish_reason") != "stop":
        raise RecognitionError("识别结果的输出被截断（finish_reason != stop）")
    return _json_object(str((choice.get("message") or {}).get("content") or ""))


# ─── 版面定位（裁剪不完整时用）───

# rich 模式把每个文字块标成 <｜ref｜>类型<｜/ref｜><｜box｜>[[x1,y1,x2,y2]]<｜/box｜> 文字，
# 坐标是相对页面宽高的 0~1000。分隔符是全角竖线。
_BAR = "\uff5c"
_BLOCK_RE = re.compile(
    rf"<{_BAR}ref{_BAR}>.*?<{_BAR}/ref{_BAR}><{_BAR}box{_BAR}>\[\[([\d.,\s]+)\]\]"
    rf"<{_BAR}/box{_BAR}>\s*(.*)"
)
_ANCHOR_PATTERNS = {
    "name": re.compile(r"职工姓名|乙方姓名|姓\s*名\s*[（(]\s*乙方"),
    "id_card": re.compile(r"身份证号"),
    "term_title": re.compile(r"劳动合同期限|第\s*[一1]\s*条"),
    "term_clause": re.compile(r"双方同意本合同期限|合同期限为"),
    "next_title": re.compile(r"第\s*[二2]\s*条"),
}


async def locate_anchors(client: httpx.AsyncClient, page_jpeg: bytes) -> dict[str, Rect]:
    """用 OCR 的版面坐标找出印刷体锚点在页面上的位置（找不到的锚点不在返回里）。

    只用印刷体定位，不取它读出的手写内容（rich 模式会把相邻两行的手写内容串行）。
    定位失败返回空字典，调用方退到整页读。
    """
    try:
        resp = await client.post(
            "/tools/ocr",
            data={"purpose": "rich_layout_recognition"},
            files={"file": ("page.jpg", page_jpeg)},
            timeout=LOCATE_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        logger.warning("合同扫描件版面定位失败: %s", exc.__class__.__name__)
        return {}
    if resp.status_code >= 400:
        logger.warning("合同扫描件版面定位失败（HTTP %s）", resp.status_code)
        return {}
    body = resp.json()
    pages = (body.get("pages") or []) if isinstance(body, dict) else []
    text = "\n".join(str(page.get("text") or "") for page in pages)
    anchors: dict[str, Rect] = {}
    for box_text, content in _BLOCK_RE.findall(text):
        numbers = [float(part) for part in box_text.split(",")]
        if len(numbers) != 4:
            continue
        x0, y0, x1, y1 = (value / 1000 for value in numbers)
        for name, pattern in _ANCHOR_PATTERNS.items():
            if name not in anchors and pattern.search(content):
                anchors[name] = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    return anchors


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def person_box(anchors: dict[str, Rect]) -> Rect | None:
    """按「职工姓名」「身份证号码」两个锚点框出封面上的手写区域（找到任一锚点即可）。"""
    found = [anchors[name] for name in ("name", "id_card") if name in anchors]
    if not found:
        return None
    left = min(rect[0] for rect in found)
    # OCR 没读出手写内容时锚点框只包住「身份证号码：」几个字，右边要留足整排方格的宽度
    right = max(max(rect[2] for rect in found) + 0.14, left + 0.78)
    return (
        _clamp(left - 0.08), _clamp(min(rect[1] for rect in found) - 0.05),
        _clamp(right), _clamp(max(rect[3] for rect in found) + 0.05),
    )


def term_box(anchors: dict[str, Rect]) -> Rect | None:
    """按「第一条 劳动合同期限」到「第二条」之间框出合同期限条款。"""
    if "term_title" in anchors:
        top = anchors["term_title"][1] - 0.015
    elif "term_clause" in anchors:
        top = anchors["term_clause"][1] - 0.04
    else:
        return None
    bottom = (
        anchors["next_title"][1] - 0.012 if "next_title" in anchors
        else top + 0.215  # 没找到第二条：条款到 1.3 行大约占页面高度的 21%
    )
    return 0.02, _clamp(top), 0.99, _clamp(bottom)


# ─── 一块区域的读取：版式裁剪 → 锚点定位 → 整页 ───


@dataclass(slots=True)
class _Reading:
    payload: dict[str, Any]
    source: str
    rect: Rect
    score: int  # 2 校验通过 / 1 图完整但没通过校验 / 0 图被裁掉


def _person_accepted(payload: dict[str, Any]) -> bool:
    id_card = normalize_id_card(payload.get("id_digits"))
    return bool(payload.get("visible_complete")) and id_card is not None and id_card_checksum_ok(id_card)


def _term_accepted(payload: dict[str, Any]) -> bool:
    if not payload.get("visible_complete"):
        return False
    option = _option(payload.get("option"))
    start = parse_date(payload.get("start"))
    end = parse_date(payload.get("end"))
    if option == 1:
        return start is not None and end is not None and end > start
    if option == 2:
        return parse_date(payload.get("open_start")) is not None
    return option == 3 and start is not None


def _better_readings(
    preference: dict[str, int],
) -> Callable[[_Reading, _Reading], _Reading]:
    """同分时谁更可信：按锚点定位的 > 按模板版式的 > 整页的。"""

    def rank(reading: _Reading) -> tuple[int, int]:
        return reading.score, preference[reading.source]

    def better(current: _Reading, candidate: _Reading) -> _Reading:
        return candidate if rank(candidate) > rank(current) else current

    return better


def _score(payload: dict[str, Any], accepted: Callable[[dict[str, Any]], bool]) -> int:
    if accepted(payload):
        return 2
    return 1 if payload.get("visible_complete") is True else 0


async def _render(page: Any, rect: Rect, *, dpi: int) -> bytes:
    """页面区域渲染成 JPEG。渲染是同步的 CPU 活（200 DPI 一页几十毫秒），放线程里做，
    读手写时要渲好几张，不能让它们串起来占着事件循环。"""
    return await asyncio.to_thread(render_region, page, rect, dpi=dpi)


async def _read_part(
    client: httpx.AsyncClient, page: Any, *, region: Rect, prompt: str,
    accepted: Callable[[dict[str, Any]], bool], box_of: Callable[[dict[str, Rect]], Rect | None],
) -> _Reading:
    """读一块区域：先按模板版式裁剪读；没通过校验就按锚点重新裁，再不行整页读。

    每一步读出来都打分，最后留下最可信的一次（校验通过 > 图完整 > 图被裁掉；
    同分时「按锚点定位」的可信度高于「模板版式」，整页最低）。
    """
    better = _better_readings({SOURCE_LOCATED: 2, SOURCE_REGION: 1, SOURCE_PAGE: 0})
    payload = await read_image(client, await _render(page, region, dpi=CROP_DPI), prompt)
    reading = _Reading(payload, SOURCE_REGION, region, _score(payload, accepted))
    if reading.score == 2:
        return reading

    full_page = await _render(page, FULL_PAGE, dpi=LOCATE_DPI)
    anchors = await locate_anchors(client, full_page)
    located = box_of(anchors)
    if located is not None and located != region:
        payload = await read_image(
            client, await _render(page, located, dpi=CROP_DPI), prompt,
        )
        reading = better(reading, _Reading(payload, SOURCE_LOCATED, located, _score(payload, accepted)))
        if reading.score == 2:
            return reading

    # 兜底整页读用的就是刚才定位时渲的那张图（同区域同 DPI），不必再渲一张
    payload = await read_image(client, full_page, prompt)
    return better(reading, _Reading(payload, SOURCE_PAGE, FULL_PAGE, _score(payload, accepted)))


async def recognize_file(
    client: httpx.AsyncClient, *, filename: str, data: bytes,
) -> Recognition:
    """一份劳动合同扫描件 → 封面姓名 / 身份证号 + 合同期限（两块并行读）。"""
    doc = open_pdf(data)
    # 只有一页的扫描件（缺封面）：合同期限就在这一页上找
    term_page_no = min(TERM_PAGE, doc.page_count - 1)
    try:
        person_page = doc[PERSON_PAGE]
        term_page = doc[term_page_no]
        person, term = await asyncio.gather(
            _read_part(
                client, person_page, region=PERSON_REGION, prompt=PERSON_PROMPT,
                accepted=_person_accepted, box_of=person_box,
            ),
            _read_part(
                client, term_page, region=TERM_REGION, prompt=TERM_PROMPT,
                accepted=_term_accepted, box_of=term_box,
            ),
        )
    finally:
        doc.close()

    id_card = normalize_id_card(person.payload.get("id_digits"))
    option = _option(term.payload.get("option"))
    start = parse_date(term.payload.get("start"))
    end: date | None
    term_kind: str | None
    if option == 2:
        term_kind, start, end = "open", parse_date(term.payload.get("open_start")), None
    elif option == 3:
        term_kind, end = "task", parse_date(term.payload.get("end"))
    else:
        term_kind = "fixed" if option == 1 else None
        end = parse_date(term.payload.get("end"))
    notes: list[str] = []
    if unsure := _clean_text(term.payload.get("unsure"), limit=200):
        notes.append(unsure)
    unsure_cells = person.payload.get("unsure_cells")
    if isinstance(unsure_cells, list) and unsure_cells:
        cells = "、".join(str(cell) for cell in unsure_cells[:18])
        notes.append(f"身份证号第 {cells} 格字迹拿不准")
    return Recognition(
        name=_clean_text(person.payload.get("name"), limit=20),
        id_card=id_card,
        id_card_valid=id_card is not None and id_card_checksum_ok(id_card),
        term_kind=term_kind,
        start_date=start,
        end_date=end if term_kind != "open" else None,
        years_text=_clean_text(term.payload.get("years_text"), limit=20),
        notes=notes,
        sources={"person": person.source, "term": term.source},
        regions={
            "person": {"page": PERSON_PAGE + 1, "rect": list(person.rect)},
            "term": {"page": term_page_no + 1, "rect": list(term.rect)},
        },
    )
