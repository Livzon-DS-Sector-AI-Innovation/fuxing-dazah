"""证件扫描件识别：逐页读出证件类型和要素，身份证号做确定性校验。

一份扫描件（PDF 多页或一张图片）通常是：第 1 页身份证正反面，后面是毕业证书、学位证书；
也可能有职业资格证 / 特种作业操作证 / 健康证。识别结果供批量导入判断能不能自动归属
（见 certificate_batch_import.py）。

- 每页交视觉模型读两遍（两种分辨率），原件整体再交 OCR 读一遍；
- 能确定性校验的用代码校验：身份证号查校验位（GB 11643），号里的出生日期和证面印的比对；
- 没有校验位的长数字（证书编号）单次读不可靠——模型会吞掉连续的 0，同一模型两遍读数
  一致也可能是错的——所以要三个读数里至少两个一致、且位数符合常规才采信，否则留空待补；
- 姓名遇到生僻字会被读成别的字，只给人看、不参与判定（对人靠身份证号）。

身份证号只在服务端内存里用来对人，日志里不出现完整号码。
"""

import asyncio
import base64
import io
import json
import logging
import re
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import httpx

from app.core.exceptions import AppException
from app.modules.hr.config import HR_AI_API_KEY, HR_AI_BASE_URL, HR_AI_MODEL
from app.modules.hr.labor_contract.contract_recognize import (
    RecognitionError,
    id_card_checksum_ok,
    normalize_id_card,
    open_pdf,
    parse_date,
)

logger = logging.getLogger(__name__)

READ_TIMEOUT = 120.0
OCR_TIMEOUT = 120.0
_MAX_TOKENS = 2048
_ATTEMPTS = 2  # 网络抖动、限流、服务端错误重试一次
RETRY_DELAY = 1.5  # 重试前等一下（秒）
PAGE_DPIS = (150, 210)  # 每页读两遍用的两种分辨率
MAX_PAGES = 20
# 一份文件里同时发出的识别请求数上限（页数多时不把连接全占掉）
PAGE_CONCURRENCY = 8

# 证件类型（视觉模型按提示词给出的 doc_type）
DOC_ID_CARD = "id_card"
DOC_GRADUATION = "graduation_diploma"
DOC_DEGREE = "degree_diploma"
DOC_PROFESSIONAL = "professional_qualification"
DOC_SPECIAL_OPERATION = "special_operation"
DOC_HEALTH = "health"
DOC_OTHER = "other"
DOC_NONE = "none"
DOC_TYPES = frozenset({
    DOC_ID_CARD, DOC_GRADUATION, DOC_DEGREE, DOC_PROFESSIONAL,
    DOC_SPECIAL_OPERATION, DOC_HEALTH, DOC_OTHER, DOC_NONE,
})
# 证书编号的常规位数：毕业证书 18 位、学位证书 16 位；位数不对的多半是吞了数字，不采信
STANDARD_NUMBER_LENGTHS = {DOC_GRADUATION: 18, DOC_DEGREE: 16}

PAGE_PROMPT = """这是一页证件扫描件，文字可能横放（整页旋转了 90 度）。找出这一页上的每一张证件，逐张读出内容。

documents：这一页上的证件列表；空白页或什么都认不出就给空数组。每张证件一个对象：
- doc_type：id_card（居民身份证，正面或背面）/ graduation_diploma（毕业证书）/ degree_diploma（学位证书）/ professional_qualification（职业资格证、职称证、执业证）/ special_operation（特种作业操作证）/ health（健康证）/ other（其它证件）

doc_type 为 id_card 时：
- front：人像面（印有姓名、性别、民族、出生、住址、公民身份号码），这一页上没有人像面就给 null。其中：
  name（姓名）、gender（性别）、birth（出生日期 YYYY-MM-DD）、id_number（公民身份号码，18 位，逐位照抄，不要空格，末位可能是 X）
- back：国徽面（印有签发机关、有效期限），这一页上没有国徽面就给 null。其中：
  issuer（签发机关）、validity（有效期限，照抄，如 2016.07.22-2036.07.22 或 长期）

其它 doc_type：
- name：持证人 / 学生姓名
- certificate_name：证件名称或类别（如作业类别「低压电工作业」、职称名称、健康证名称），看不清给 null
- certificate_no：印在证件上的编号，逐位照抄
- issue_date：发证日期 / 落款日期（YYYY-MM-DD）
- expiry_date：有效期至 / 截止日期（YYYY-MM-DD）；is_permanent：写着「长期」「长期有效」为 true，否则 false
- graduation_diploma 和 degree_diploma 另读：gender（性别）、birth（出生日期 YYYY-MM-DD）、school（学校）、major（专业）、education_level（学历层次，如 五年一贯制专科（高职）、本科；学位证书给 null）、degree（学位，如 工学学士；毕业证书给 null）

只抄印出来的内容，看不清的不要推测，给 null。只输出一个 JSON 对象，不要输出其它文字。"""

_DATE_RE = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")
_CERT_NO_RE = re.compile(r"证书编号\s*[:：]?\s*([0-9A-Za-z ]{8,})")
# 只认「公民身份号码」后面的那一串：毕业证编号也是 18 位，偶尔能碰巧过身份证校验位
_OCR_ID_RE = re.compile(r"公民身份号码\s*[:：]?\s*([0-9OIlX ]{15,})")

_VALIDITY = tuple[date | None, date | None, bool]  # (起始日, 截止日, 长期)


# ═══════════════════════════════════════════════════════════════
# 识别结论
# ═══════════════════════════════════════════════════════════════


@dataclass(slots=True)
class ScannedDocument:
    """扫描件里的一张非身份证证件（毕业证 / 学位证 / 资格证……）。"""

    doc_type: str
    page_no: int
    name: str | None = None  # 持证人姓名，只给人看
    birth: date | None = None  # 两遍读数一致才有，用来和身份证号里的出生日期比对
    school: str | None = None
    major: str | None = None
    education_level: str | None = None
    degree: str | None = None
    certificate_name: str | None = None
    certificate_no: str | None = None  # 多个读数一致才有
    issue_date: date | None = None
    expiry_date: date | None = None
    is_permanent: bool = False
    unconfirmed: list[str] = field(default_factory=list)  # 读到过但没读准的字段名


@dataclass(slots=True)
class IdCardReading:
    """扫描件里的居民身份证（正反面可能不在同一页，这里合在一起）。"""

    name: str | None = None
    birth: date | None = None  # 身份证号里的出生日期；号码没读准时取证面印的
    number: str | None = None  # 校验通过、各读数一致的身份证号
    number_problem: str | None = None  # 号码没采纳的原因
    issue_date: date | None = None  # 有效期限起始日
    expiry_date: date | None = None
    is_permanent: bool = False
    pages: list[int] = field(default_factory=list)  # 身份证所在的页码（从 1 起；正反面可能不在同一页）


@dataclass(slots=True)
class ScanRecognition:
    """一份扫描件识别完的结论（未对人、未落库）。"""

    page_count: int
    names: list[str]  # 各页各遍读到的姓名，按出现次数多的在前；只作对人的线索
    id_card: IdCardReading | None = None  # 文件里没有身份证时为 None
    documents: list[ScannedDocument] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ═══════════════════════════════════════════════════════════════
# 确定性工具
# ═══════════════════════════════════════════════════════════════


def compact_number(value: Any) -> str | None:
    """模型或 OCR 给的编号去掉空白、字母转大写（证件上的编号常带空格分组，有的带字母）；空的算没有。"""
    if not isinstance(value, str) and not isinstance(value, int):
        return None
    compact = re.sub(r"\s", "", str(value)).upper()
    return compact or None


def id_card_birth(id_card: str) -> date | None:
    """身份证号第 7~14 位是出生日期。"""
    try:
        return date(int(id_card[6:10]), int(id_card[10:12]), int(id_card[12:14]))
    except (ValueError, IndexError):
        return None


def accepted_id_card(readings: list[Any]) -> tuple[str | None, str | None]:
    """几次读出的身份证号 → (采纳的号码, 没采纳的原因)。

    只认 18 位且校验位正确的；几个读数必须指向同一个号码。读错一位数字时校验位会对不上，
    所以通过校验的号码基本就是读对了。
    """
    valid = sorted({
        number for number in (normalize_id_card(r) for r in readings)
        if number is not None and id_card_checksum_ok(number)
    })
    if len(valid) == 1:
        return valid[0], None
    if not valid:
        return None, "身份证号没有读准（没读出来，或校验位不对）"
    return None, "几次读出的身份证号不一样"


def agreed_certificate_no(readings: list[str | None], doc_type: str) -> str | None:
    """证书编号：几个读数里至少两个一致才采信；毕业证 / 学位证还要求位数符合常规。"""
    votes = Counter(number for number in readings if number)
    if not votes:
        return None
    number, count = votes.most_common(1)[0]
    if count < 2:
        return None
    expected = STANDARD_NUMBER_LENGTHS.get(doc_type)
    if expected is not None and len(number) != expected:
        return None
    return number


def parse_validity(value: Any) -> _VALIDITY:
    """「2016.07.22-2036.07.22」→ (起始日, 截止日, False)；「长期」→ (None, None, True)。

    截止日不晚于起始日的当作没读出截止日。
    """
    if not isinstance(value, str):
        return None, None, False
    if "长期" in value:
        return None, None, True
    dates: list[date] = []
    for year, month, day in _DATE_RE.findall(value):
        parsed = parse_date(f"{year}-{month}-{day}")
        if parsed is not None:
            dates.append(parsed)
    start = dates[0] if dates else None
    end = dates[1] if len(dates) > 1 and start is not None and dates[1] > start else None
    return start, end, False


def ocr_certificate_no(text: str) -> str | None:
    """OCR 文字里「证书编号：」后面的编号。"""
    match = _CERT_NO_RE.search(text)
    return compact_number(match.group(1)) if match else None


def ocr_id_cards(text: str) -> set[str]:
    """OCR 文字里「公民身份号码」后面的号码，只留 18 位且校验位正确的。"""
    found: set[str] = set()
    for run in _OCR_ID_RE.findall(text):
        number = normalize_id_card(run)
        if number is not None and id_card_checksum_ok(number):
            found.add(number)
    return found


def _text(value: Any, limit: int = 128) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped[:limit] or None


def _same(*values: Any) -> Any:
    """几个读数一致时返回该值，不一致或都没有返回 None。"""
    present = [v for v in values if v is not None]
    return present[0] if present and all(v == present[0] for v in present) else None


# ═══════════════════════════════════════════════════════════════
# 读 PDF / 图片
# ═══════════════════════════════════════════════════════════════

_IMAGE_MIMES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


def scan_page_count(data: bytes, ext: str) -> int:
    """扫描件页数。读不了、没有页面、页数过多的 PDF 抛 RecognitionError（入暂存时就挡回去）。"""
    if ext != "pdf":
        return 1
    doc = open_pdf(data)
    try:
        if doc.page_count > MAX_PAGES:
            raise RecognitionError(f"PDF 超过 {MAX_PAGES} 页，请拆分后再导入")
        return int(doc.page_count)
    finally:
        doc.close()


def render_pages(data: bytes, ext: str) -> list[list[tuple[bytes, str]]]:
    """每页渲染成两种分辨率的图（读两遍用）：外层是页，内层是 (图片字节, MIME)。

    扫描件每页是一张高分辨率 JPEG，原样送太大；渲染成 150 / 210 DPI 的 JPEG 几十到两百 KB。
    单张图片没有重渲染的余地，原图送两遍（两遍读数一致的口径对图片同样适用）。
    """
    if ext != "pdf":
        mime = _IMAGE_MIMES.get(ext)
        if mime is None:
            raise RecognitionError("仅支持图片与 PDF")
        return [[(data, mime)] * len(PAGE_DPIS)]
    scan_page_count(data, ext)
    doc = open_pdf(data)
    try:
        return [[(_render(page, dpi), "image/jpeg") for dpi in PAGE_DPIS] for page in doc]
    finally:
        doc.close()


def pages_only(data: bytes, pages: list[int]) -> bytes:
    """PDF 只保留指定的页（页码从 1 起），其余页连同页上的图片一起丢掉。

    一份扫描件里身份证、学历证各归各的记录，每个记录只存自己那几页。
    要的就是全部页（或给的页码都不在范围内）时原样返回，不重新保存。
    """
    doc = open_pdf(data)
    try:
        wanted = sorted({page for page in pages if 1 <= page <= doc.page_count})
        if not wanted or len(wanted) == doc.page_count:
            return data
        doc.select([page - 1 for page in wanted])
        buffer = io.BytesIO()
        doc.save(buffer, garbage=3, deflate=True)
        return buffer.getvalue()
    finally:
        doc.close()


def _render(page: Any, dpi: int) -> bytes:
    pixmap = page.get_pixmap(dpi=dpi)
    data: bytes = pixmap.tobytes("jpeg", jpg_quality=88)
    return data


# ═══════════════════════════════════════════════════════════════
# 模型接口
# ═══════════════════════════════════════════════════════════════


@asynccontextmanager
async def ai_client() -> AsyncIterator[httpx.AsyncClient]:
    """带鉴权的 DeepSeek 客户端，用完即关。AI 没配置直接 503：核对页照常手工选人填要素。"""
    if not HR_AI_API_KEY:
        raise AppException(
            status_code=503,
            message="AI 服务未配置（HR_AI_API_KEY），无法自动识别证件，请手工选择员工并填写要素",
        )
    async with httpx.AsyncClient(
        base_url=HR_AI_BASE_URL.rstrip("/"),
        headers={"Authorization": f"Bearer {HR_AI_API_KEY}"},
        trust_env=False,
    ) as client:
        yield client


def _documents(content: str) -> list[dict[str, Any]]:
    """模型输出 → 这一页的证件对象列表。

    约定是 {"documents": [...]}；模型偶尔直接给顶层数组（温度 0 时同一张图重试还是数组，
    只能两种都认）。偶发被 ```json 围栏包一层，剥掉再解析。
    """
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RecognitionError(f"AI 返回的内容不是合法 JSON：{exc}") from exc
    documents = payload.get("documents") if isinstance(payload, dict) else payload
    if not isinstance(documents, list):
        raise RecognitionError("AI 返回的内容里没有证件列表")
    return [document for document in documents if isinstance(document, dict)]


async def _pause_before_retry(attempt: int) -> None:
    if attempt < _ATTEMPTS - 1:
        await asyncio.sleep(RETRY_DELAY)


def _retryable_status(status_code: int) -> bool:
    """限流和服务端错误是一时的，值得再试一次；4xx 多半是请求本身的问题，试也没用。"""
    return status_code == 429 or status_code >= 500


async def read_page(client: httpx.AsyncClient, image: bytes, mime: str) -> list[dict[str, Any]]:
    """一页扫描图 → 这一页上的证件列表（提示词里约定的对象）。

    关掉思考模式（几个印刷体字段不需要长推理）；网络错误、限流、输出被截断重试一次，
    仍不行就抛 RecognitionError——宁可让这一份转人工，也不拿半截结果去对人。
    """
    last_error: Exception | None = None
    for attempt in range(_ATTEMPTS):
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
                                    "url": f"data:{mime};base64,"
                                    f"{base64.b64encode(image).decode()}",
                                },
                            },
                            {"type": "text", "text": PAGE_PROMPT},
                        ],
                    }],
                    "thinking": {"type": "disabled"},
                    "temperature": 0,
                    "max_tokens": _MAX_TOKENS,
                },
                timeout=READ_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            last_error = RecognitionError(f"识别请求失败：{exc.__class__.__name__}")
            await _pause_before_retry(attempt)
            continue
        if resp.status_code >= 400:
            if _retryable_status(resp.status_code):
                last_error = RecognitionError(
                    f"识别失败（HTTP {resp.status_code}）：{resp.text[:200]}",
                )
                await _pause_before_retry(attempt)
                continue
            raise RecognitionError(f"识别失败（HTTP {resp.status_code}）：{resp.text[:200]}")
        choice = (resp.json().get("choices") or [{}])[0]
        if choice.get("finish_reason") != "stop":
            last_error = RecognitionError("识别结果的输出被截断（finish_reason != stop）")
            await _pause_before_retry(attempt)
            continue
        try:
            return _documents(str((choice.get("message") or {}).get("content") or ""))
        except RecognitionError as exc:
            last_error = exc
            await _pause_before_retry(attempt)
            continue
    raise last_error or RecognitionError("识别没有成功")


async def ocr_pages(
    client: httpx.AsyncClient, data: bytes, *, filename: str, mime: str,
) -> list[str]:
    """原件整体交 OCR，返回每一页的文字。只用来交叉核对编号；失败返回空列表，不挡导入。"""
    for attempt in range(_ATTEMPTS):
        try:
            resp = await client.post(
                "/tools/ocr",
                data={"purpose": "text_recognition"},
                files={"file": (filename, data, mime)},
                timeout=OCR_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            logger.warning("证件 OCR 请求失败: %s", exc.__class__.__name__)
            await _pause_before_retry(attempt)
            continue
        if resp.status_code >= 400:
            logger.warning("证件 OCR 失败（HTTP %s）", resp.status_code)
            if _retryable_status(resp.status_code):
                await _pause_before_retry(attempt)
                continue
            return []
        body = resp.json()
        # HTTP 200 也可能带 error 对象
        if not isinstance(body, dict) or body.get("error") or not isinstance(body.get("pages"), list):
            logger.warning("证件 OCR 返回异常: %s", str(body)[:200])
            return []
        return [
            str(page.get("text") or "") if isinstance(page, dict) else ""
            for page in body["pages"]
        ]
    return []


# ═══════════════════════════════════════════════════════════════
# 汇总
# ═══════════════════════════════════════════════════════════════


def _merge_document(
    pair: list[dict[str, Any]], page_no: int, ocr_no: str | None,
) -> ScannedDocument:
    """同一张证件的两遍读数 + OCR 读到的编号 → 一条结论。

    文字类字段取第一遍的；编号要多个读数一致；日期两遍一致才采信。没读准的记进 unconfirmed。
    """
    first, second = (pair + [pair[0]])[:2]
    raw_type = first.get("doc_type")
    doc_type: str = raw_type if isinstance(raw_type, str) and raw_type in DOC_TYPES else DOC_OTHER
    issue_dates = [parse_date(read.get("issue_date")) for read in pair]
    expiry_dates = [parse_date(read.get("expiry_date")) for read in pair]
    issue_date = _same(*issue_dates)
    expiry_date = _same(*expiry_dates)
    certificate_no = agreed_certificate_no(
        [
            compact_number(first.get("certificate_no")),
            compact_number(second.get("certificate_no")),
            ocr_no,
        ],
        doc_type,
    )
    unconfirmed: list[str] = []
    if any(read.get("certificate_no") for read in pair) and certificate_no is None:
        unconfirmed.append("证书编号")
    if any(issue_dates) and issue_date is None:
        unconfirmed.append("发证日期")
    if any(expiry_dates) and expiry_date is None:
        unconfirmed.append("有效期")
    return ScannedDocument(
        doc_type=doc_type,
        page_no=page_no,
        name=_text(first.get("name"), 30) or _text(second.get("name"), 30),
        birth=_same(*(parse_date(read.get("birth")) for read in pair)),
        school=_text(first.get("school")) or _text(second.get("school")),
        major=_text(first.get("major"), 64) or _text(second.get("major"), 64),
        education_level=_text(first.get("education_level"), 64)
        or _text(second.get("education_level"), 64),
        degree=_text(first.get("degree"), 64) or _text(second.get("degree"), 64),
        certificate_name=_text(first.get("certificate_name")) or _text(second.get("certificate_name")),
        certificate_no=certificate_no,
        issue_date=issue_date,
        expiry_date=expiry_date,
        is_permanent=bool(first.get("is_permanent")) and bool(second.get("is_permanent")),
        unconfirmed=unconfirmed,
    )


def assemble(
    page_reads: list[list[list[dict[str, Any]]]], ocr_texts: list[str],
) -> ScanRecognition:
    """各页各遍的原始读数 + OCR 每页文字 → 一份扫描件的识别结论（纯函数）。

    page_reads[页][遍] 是那一遍读到的证件对象列表。身份证的正反面可能被拆成两条、也可能
    不在同一页，这里合成一条 IdCardReading。
    """
    names: list[str] = []
    id_names: list[str] = []
    number_readings: list[str] = []
    printed_births: list[date] = []
    validity: _VALIDITY | None = None
    id_seen = False
    id_pages: set[int] = set()
    documents: list[ScannedDocument] = []
    warnings: list[str] = []

    for page_no, reads in enumerate(page_reads, start=1):
        ocr_text = ocr_texts[page_no - 1] if page_no <= len(ocr_texts) else ""
        id_docs = [[d for d in read if d.get("doc_type") == DOC_ID_CARD] for read in reads]
        if any(id_docs):
            id_seen = True
            id_pages.add(page_no)
        fronts = [d["front"] for read in id_docs for d in read if isinstance(d.get("front"), dict)]
        backs = [d["back"] for read in id_docs for d in read if isinstance(d.get("back"), dict)]
        for front in fronts:
            if name := _text(front.get("name"), 30):
                id_names.append(name)
            if birth := parse_date(front.get("birth")):
                printed_births.append(birth)
            if number := normalize_id_card(front.get("id_number")):
                number_readings.append(number)
        if fronts:
            number_readings.extend(ocr_id_cards(ocr_text))
        for back in backs:
            parsed = parse_validity(back.get("validity"))
            if validity is None or parsed[2] or (validity[0] is None and parsed[0] is not None):
                validity = parsed

        others = [[d for d in read if d.get("doc_type") != DOC_ID_CARD] for read in reads]
        for index in range(max((len(read) for read in others), default=0)):
            pair = [read[index] for read in others if index < len(read)]
            document = _merge_document(pair, page_no, ocr_certificate_no(ocr_text))
            if document.doc_type != DOC_NONE:
                documents.append(document)
                names.extend(name for name in [document.name] if name)

    id_card: IdCardReading | None = None
    if id_seen:
        number, problem = accepted_id_card(number_readings)
        printed_birth = _same(*printed_births)
        if number is not None and printed_birth is not None and printed_birth != id_card_birth(number):
            number, problem = None, "身份证上印的出生日期和号码里的对不上"
        id_card = IdCardReading(
            name=id_names[0] if id_names else None,
            birth=id_card_birth(number) if number else printed_birth,
            number=number,
            number_problem=problem,
            issue_date=validity[0] if validity else None,
            expiry_date=validity[1] if validity else None,
            is_permanent=bool(validity and validity[2]),
            pages=sorted(id_pages),
        )
        if validity is None or (validity[0] is None and not validity[2]):
            warnings.append("身份证背面没有读出有效期限")

    # 姓名按出现次数多的在前；只作对人的线索。身份证上的姓名优先于其它证件上的
    ordered_names = [name for name, _ in Counter([*id_names, *names]).most_common()]
    return ScanRecognition(
        page_count=len(page_reads),
        names=ordered_names,
        id_card=id_card,
        documents=documents,
        warnings=warnings,
    )


async def recognize_scan(
    client: httpx.AsyncClient, *, data: bytes, ext: str, filename: str,
) -> ScanRecognition:
    """一份扫描件 → 识别结论：每页两遍视觉读 + 整份 OCR 并行跑，任何一页读失败整体失败。"""
    pages = await asyncio.to_thread(render_pages, data, ext)
    mime = "application/pdf" if ext == "pdf" else _IMAGE_MIMES[ext]
    semaphore = asyncio.Semaphore(PAGE_CONCURRENCY)

    async def read_pair(variants: list[tuple[bytes, str]]) -> list[list[dict[str, Any]]]:
        async with semaphore:
            return await asyncio.gather(*(read_page(client, image, image_mime) for image, image_mime in variants))

    # return_exceptions：一页失败也让其余请求跑完再抛，不留没人收的后台任务
    outcomes = await asyncio.gather(
        *(read_pair(variants) for variants in pages),
        ocr_pages(client, data, filename=filename, mime=mime),
        return_exceptions=True,
    )
    page_reads, ocr = outcomes[:-1], outcomes[-1]
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            raise outcome
    ocr_texts = ocr if isinstance(ocr, list) else []
    return assemble(
        [reads if isinstance(reads, list) else [] for reads in page_reads],
        ocr_texts,
    )
