"""COA 回填：按已确认的模板标注，把出具登记的数据写进 docx。

纯代码、不经过模型——同一份登记数据每次生成结果都相同。

生成前的守卫（配置问题直接报错，数据问题拦下来并列清单）：
- 模板文件摘要与标注记录不一致 → 报错，必须重新核对标注
- 标注确认后字段配置变了（标注引用的字段被移除、新增字段还没标注位置、
  类型/单位变了）→ 报错，重新核对并保存标注之后才能生成
- 必填字段没有登记值 → 拦截并列出缺项：不许带着模板旧值或空白出报告
  （流水号也算必填：出具页先点「生成流水号」写回记录，再出具，见 generate_report_serial）

结论（结论位 = 结论行里写结论句的那一格，标注里配好「符合 / 不符合」两句用语）：
- 按登记结果现判（judge_conclusion）：任一项确定超出限度或写了否定判定 → 不符合
- 判符合写「符合」用语；判不符合只能写「不符合」用语，人工也不能改成「符合」
- 判不符合的数值结果，写入时在前面加 @（NONCONFORMING_MARK），登记值不动
- 结论位没绑定的模板：判符合照常出（那一格保持原样），判不符合出不了

生成后的扫描：
- 原模板里的旧批号/旧流水号/旧日期还出现在输出里 → 有位置漏标了，拦截

出文件的同时留档（render_archive）：系统出过的每一份都有底稿。
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import file_storage
from app.core import time as app_time
from app.core.exceptions import AppException
from app.modules.qa.models import CoaReport, CoaStandard
from app.modules.qa.repository import coa as repo
from app.modules.qa.service.coa.common import (
    _actor_id,
    compose_batch_info,
    get_report_or_404,
    get_standard_or_404,
    resolve_standard_fields,
)
from app.modules.qa.service.coa.render_archive import _serial_no, archive_render
from app.modules.qa.service.coa.report_log import (
    COA_LOG_ACTION_UPDATED,
    record_report_log,
)
from app.modules.qa.service.coa.scan_rules import is_non_conforming
from app.modules.qa.service.coa.spec_limit import (
    CERTAINTY_DEFINITE,
    check_spec_limit,
    limit_hit_message,
    spec_limit_of,
)
from app.modules.qa.service.coa.template_address import (
    TemplateDoc,
    flat_text,
    squash,
)
from app.modules.qa.service.coa.template_bind import (
    BUILTIN_VERDICTS,
    CONCLUSION_KEY,
    FieldDef,
    binding_drift,
    build_fields,
    load_template_data,
    parse_template,
)
from app.platform.audit.service import record_audit_log
from app.platform.identity.models import User

COA_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

_NUMBER_TEXT_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")
# 「＜1」「≥0.25」这类值后面要跟单位；「未检出」「符合规定」后面不能跟
_NUMBER_LIKE_RE = re.compile(r"^[<＜>＞≤≥＝=]?\s*[+-]?\d")
_LATIN_RE = re.compile(r"[A-Za-z]")

# 判为不符合的数值结果，写入 COA 时在前面加这个标记，让人一眼看到是哪一项不符合
NONCONFORMING_MARK = "@"
CONFORM = "conform"
NONCONFORM = "nonconform"


# ─────────────────────── 结论判定 ───────────────────────


@dataclass(frozen=True)
class Judgment:
    """按登记结果判出来的结论：judged 是 conform / nonconform。"""

    judged: str
    # 每条不符合：item_id / item（项目名）/ kind（limit=超出限度，verdict=否定判定词）/
    # result（结果文字）/ detail（「高于上限 5.0%（标准 ≤5.0%）」，verdict 类为空）
    reasons: list[dict[str, Any]]
    marked: frozenset[str]  # 写入 COA 时数值前要加 @ 的项目 id


def judge_conclusion(
    items: Sequence[Any], values: Mapping[str, tuple[float | None, str | None]]
) -> Judgment:
    """按登记结果判定结论：任一项确定超出限度，或文字结果是否定判定 → 不符合。

    带比较符、只「可能超限」的结果按符合（出具口径：这类结果通常就是未检出）；
    单位对不上、没配限度的判不了，不参与。values：项目 id → (数值, 文字)。
    """
    reasons: list[dict[str, Any]] = []
    marked: set[str] = set()
    for item in items:
        item_id = str(item.id)
        num, text = values.get(item_id, (None, None))
        raw = (text or "").strip() or (str(num) if num is not None else "")
        if not raw:
            continue
        if is_non_conforming(raw):
            reasons.append(
                {"item_id": item_id, "item": item.name_cn, "kind": "verdict", "result": raw, "detail": ""}
            )
            continue
        limit = spec_limit_of(item)
        if limit is None:
            continue
        hit = check_spec_limit(limit, num, raw, item.unit)
        if hit is None or hit.certainty != CERTAINTY_DEFINITE:
            continue
        message = limit_hit_message(hit, spec_text=item.spec_text, unit=item.unit)
        reasons.append(
            {
                "item_id": item_id,
                "item": item.name_cn,
                "kind": "limit",
                "result": hit.display,
                "detail": message.removeprefix(f"结果 {hit.display}，"),
            }
        )
        marked.add(item_id)
    return Judgment(NONCONFORM if reasons else CONFORM, reasons, frozenset(marked))


# ─────────────────────── 格式化 ───────────────────────


def _format_number(raw: str, decimals: int) -> str:
    quantum = Decimal(1).scaleb(-decimals)
    return f"{Decimal(raw).quantize(quantum, rounding=ROUND_HALF_UP):.{decimals}f}"


def format_value(
    fmt: dict[str, Any], raw: str, verdicts: dict[str, str]
) -> tuple[str, bool]:
    """登记的值 → 写进模板的文字。返回 (文字, 是否缺英文对照)。

    数值规则遇到非数值（未检出、<0.1）按文字规则出并补单位后缀；文字规则在
    开了「补英文」且词典里有对照时补英文（符合规定→符合规定Conform）。
    比较符保持登记时的半角写法，不转全角。
    """
    text = raw.strip()
    suffix = str(fmt.get("suffix") or "")
    kind = fmt.get("kind")
    if kind == "date":
        try:
            return date.fromisoformat(text[:10]).strftime(str(fmt["pattern"])), False
        except (ValueError, KeyError, TypeError):
            return text, False
    if kind == "number" and _NUMBER_TEXT_RE.match(text):
        try:
            return _format_number(text, int(fmt.get("decimals", 2))) + suffix, False
        except (InvalidOperation, ValueError):
            pass
    missing_english = False
    if fmt.get("bilingual") and text and not _LATIN_RE.search(text):
        english = verdicts.get(text) or BUILTIN_VERDICTS.get(text)
        if english:
            text = f"{text}{fmt.get('joiner') or ''}{english}"
        else:
            missing_english = True
    tail = suffix if not text or _NUMBER_LIKE_RE.match(text) else ""
    return text + tail, missing_english


# ─────────────────────── 流水号 ───────────────────────

# 人工设置流水号的审计日志：resource_type 与动作词（不进 QA 操作日志页，在平台审计日志里查）
SERIAL_SETTINGS_RESOURCE = "qa.coa_serial"
SERIAL_SET_ACTION = "serial_set"
# 序号段：至少两位，超 99 自然进位（整号长度上限仍由 schema 的 32 位兜底）
_SERIAL_SEQ_RE = re.compile(r"[0-9]{2,}")


async def _current_seq(db: AsyncSession) -> tuple[str, int]:
    """北京时间今天（yymmdd）与全产品已用到的最大流水号序号。

    流水号全产品共用、按天重计，没有计数表。「已用到」包括今天出具过的（留档快照里的号，
    重开后旧号只留在这里）、记录上现存的今天开的号（已生成还没出具的、人工填的），
    以及出具页人工设置的当前流水号（只对设置的那天生效）。
    生成流水号和出具是两步：只数出具记录的话，还没出具的几份会拿到同一个号。
    """
    day = app_time.today()
    prefix = f"{day:%y%m%d}"
    since = datetime.combine(day, time.min, tzinfo=app_time.APP_TZ)
    renders, _total = await repo.list_render_records(db, since=since)
    settings = await repo.get_serial_settings(db)
    used = {_serial_no(record) for record in renders} | await repo.report_serials_with_prefix(
        db, prefix
    )
    if settings is not None and settings.base_day == prefix:
        used.add(settings.base_serial)
    sequences = [
        int(serial[len(prefix) :])
        for serial in used
        if serial and serial.startswith(prefix) and serial[len(prefix) :].isdigit()
    ]
    return prefix, max(sequences, default=0)


def _serial_status(prefix: str, seq: int) -> dict[str, str | None]:
    """出具页「当前流水号」的读模型：今天还没发过时 current 为 None。"""
    return {
        "day": prefix,
        "current": f"{prefix}{seq:02d}" if seq else None,
        "next": f"{prefix}{seq + 1:02d}",
    }


async def current_serial_status(db: AsyncSession) -> dict[str, str | None]:
    """当前流水号（全产品共用）：今天已用到的号，和下一份出具将拿到的号。"""
    prefix, seq = await _current_seq(db)
    return _serial_status(prefix, seq)


async def set_current_serial(
    db: AsyncSession, serial_no: str, user: User | None = None
) -> dict[str, str | None]:
    """人工设置今天的「当前流水号」：之后下一份出具拿它的下一个号。

    只能设今天的号，且不能低于今天已用到的号——往回调会让后面的出具与已发出的号重号。
    """
    await repo.lock_serial(db)
    prefix, seq = await _current_seq(db)
    body = serial_no[len(prefix) :]
    if not serial_no.startswith(prefix) or not _SERIAL_SEQ_RE.fullmatch(body):
        raise AppException(
            status_code=400,
            message=f"流水号要以今天的日期 {prefix} 开头，后接两位以上序号，如 {prefix}01",
        )
    if int(body) < 1:
        raise AppException(status_code=400, message="流水号的序号至少从 01 开始")
    if int(body) < seq:
        raise AppException(
            status_code=409, message=f"不能低于今天已用到的流水号 {prefix}{seq:02d}"
        )
    await repo.save_serial_settings(db, day=prefix, serial=serial_no, actor_id=_actor_id(user))
    await record_audit_log(
        db,
        action=SERIAL_SET_ACTION,
        user=user,
        resource_type=SERIAL_SETTINGS_RESOURCE,
        old_value={"serial_no": f"{prefix}{seq:02d}"} if seq else None,
        new_value={"serial_no": serial_no},
        extra={"day": prefix},
    )
    return _serial_status(prefix, int(body))


async def _next_serial(db: AsyncSession) -> str:
    """下一个系统流水号：今天已用到的最大序号 + 1（如 26122101）。调用方须已持 repo.lock_serial。"""
    prefix, seq = await _current_seq(db)
    return f"{prefix}{seq + 1:02d}"


async def generate_report_serial(
    db: AsyncSession, report_id: uuid.UUID, user: User | None = None, *, reissue: bool = False
) -> str:
    """给一份登记生成系统流水号并写回报告——出具前独立的一步，出具本身不发号。

    reissue=False：已经有号就原样返回（不动人工填的号）；reissue=True（重开）恒换新号。
    先取流水号锁再定号：全产品的生成串行化；等锁期间这份报告可能已被生成过，锁内重读。
    """
    report = await get_report_or_404(db, report_id)
    await repo.lock_serial(db)
    report = await get_report_or_404(db, report_id)
    if report.serial_no and not reissue:
        return report.serial_no
    previous = report.serial_no
    report.serial_no = await _next_serial(db)
    report.updated_by = _actor_id(user)
    await db.flush()
    # 换号留痕：记录「历史」里看得到谁在什么时候生成了 / 换掉了流水号
    product = await repo.get_product(db, report.product_id)
    standard = await get_standard_or_404(db, report.standard_id)
    await record_report_log(
        db,
        action=COA_LOG_ACTION_UPDATED,
        report=report,
        user=user,
        product_name=product.name if product else None,
        standard_code=standard.code,
        old_cells={"流水号": {"值": previous}} if previous else None,
        new_cells={"流水号": {"值": report.serial_no}},
        changed=1,
    )
    return report.serial_no


# ─────────────────────── 取数与守卫 ───────────────────────


@dataclass
class _Context:
    standard: CoaStandard
    report: CoaReport
    doc: TemplateDoc
    binding: dict[str, Any]
    fields: dict[str, FieldDef]
    values: dict[str, str]  # 字段键 → 登记的值（没填的不在里面）
    judgment: Judgment = field(default_factory=lambda: Judgment(CONFORM, [], frozenset()))
    # 结论怎么出：auto=按系统判定；positive / negative=人工指定
    choice: str = "auto"


async def _prepare(
    db: AsyncSession, report_id: uuid.UUID, conclusion: str | None = None
) -> _Context:
    report = await get_report_or_404(db, report_id)
    standard = await get_standard_or_404(db, report.standard_id)
    if not standard.template_key:
        raise AppException(
            status_code=400, message="该报告所属标准尚未上传 COA 模板，无法生成"
        )
    binding = standard.template_binding
    if not binding:
        raise AppException(
            status_code=409,
            message="该报告所属标准的模板还没有确认标注，请先在客户标准里完成「模板标注」",
        )
    data = await load_template_data(standard)
    if hashlib.sha256(data).hexdigest() != standard.template_sha256:
        raise AppException(status_code=409, message="模板文件已更换，请重新核对模板标注")
    doc = await asyncio.to_thread(parse_template, data)
    field_list = await build_fields(db, standard)
    fields = {f.key: f for f in field_list}
    drift = binding_drift(field_list, binding)
    if drift:
        # detail 用现成的条目文字（全局 http-client 会把对象形式的 detail 拼成 [object Object]）
        raise AppException(
            status_code=409,
            message="标注确认后字段配置有变化，请重新核对模板标注",
            detail=drift["lines"],
        )
    _verify_slots(doc, binding)
    effective, _custom = await resolve_standard_fields(db, standard.id)
    product = await repo.get_product(db, report.product_id)
    values: dict[str, str] = {
        f"batch:{key}": value
        for key, value in compose_batch_info(
            report, effective, product_name=product.name if product else None
        ).items()
    }
    value_rows = await repo.list_values_by_report(db, report.id)
    for row in value_rows:
        raw = (row.value_text or "").strip() or (
            str(row.value_num) if row.value_num is not None else ""
        )
        if raw:
            values[f"item:{row.item_id}"] = raw
    # 结论按登记结果现判（同数据同结论）：全部登记值都参与，不只是印在 COA 上的项目
    judgment = judge_conclusion(
        await repo.list_items(db, standard.id),
        {str(row.item_id): (row.value_num, row.value_text) for row in value_rows},
    )
    return _Context(standard, report, doc, binding, fields, values, judgment, conclusion or "auto")


def _verify_slots(doc: TemplateDoc, binding: dict[str, Any]) -> None:
    """标注记录的每个数据位都要能在模板里按原样定位，否则说明标注与文件不是一对。"""
    broken: list[str] = []
    for entry in binding.get("fields", []):
        for slot in entry.get("slots", []):
            resolved = doc.resolve(str(slot.get("sid", "")))
            if resolved is None:
                broken.append(str(slot.get("sid", "")))
                continue
            flat = flat_text(resolved.element)
            sample = str(slot.get("sample") or "")
            intact = (
                squash(flat) == squash(sample)
                if slot.get("mode") == "replace"
                else bool(sample) and flat.count(sample) == 1
            )
            if not intact:
                broken.append(resolved.sid)
    if broken:
        raise AppException(
            status_code=409,
            message="模板标注与模板文件对不上，请重新核对模板标注",
            detail=broken,
        )


def _filename(ctx: _Context) -> str:
    raw = f"{ctx.report.batch_no}_{ctx.standard.code}_COA.docx"
    return file_storage.safe_filename(raw, "COA.docx")


def _conclusion_entry(ctx: _Context) -> dict[str, Any] | None:
    return next(
        (entry for entry in ctx.binding.get("fields", []) if str(entry.get("field")) == CONCLUSION_KEY),
        None,
    )


def _block(reason: str, message: str) -> dict[str, Any]:
    return {"kind": "conclusion", "reason": reason, "message": message}


def _resolve_conclusion(ctx: _Context) -> tuple[str | None, list[dict[str, Any]]]:
    """这次写进结论位的用语（positive / negative；None=不写）和因此产生的拦截项。

    判不符合只能出「不符合」，人工选「符合」也不出；判符合默认出「符合」用语，人工
    仍可以选「不符合」。结论位没绑时，符合的照常出（那一格保持原样），不符合的出
    不了——不许带着模板里的「符合」出报告。
    """
    bound = _conclusion_entry(ctx) is not None
    positive = str(ctx.binding.get("conclusion_positive") or "")
    negative = str(ctx.binding.get("conclusion_negative") or "")
    nonconforming = ctx.judgment.judged == NONCONFORM
    if ctx.choice == "positive" and nonconforming:
        return None, [_block("nonconform_forced", "系统判定为不符合，不能按「符合」出具")]
    if ctx.choice == "negative" or nonconforming:
        if not bound:
            return None, [
                _block("no_slot", "系统判定为不符合，但这份模板还没有标注结论位置：请先在模板标注里给「结论」挑位置")
            ]
        if not negative:
            return None, [_block("no_wording", "还没有填写「不符合」的结论用语：请先在模板标注里填写")]
        return "negative", []
    if bound and not positive:
        return None, [_block("no_wording", "还没有填写「符合」的结论用语：请先在模板标注里填写")]
    return ("positive" if bound else None), []


def _conclusion_writes(
    ctx: _Context, entry: dict[str, Any], wording: str
) -> list[tuple[str, str, str, str]]:
    """结论用语的写入清单（sid, mode, 被替换的原文, 新文字）。

    整格替换：按行依次写进这一格的各段，多出的行接在最后一段里，剩下的段落清空；
    结论句夹在固定文字中间（inplace）的只换那一句。
    """
    writes: list[tuple[str, str, str, str]] = []
    lines = wording.split("\n")
    for slot in entry.get("slots", []):
        sid = str(slot["sid"])
        if slot.get("mode") == "inplace":
            writes.append((sid, "inplace", str(slot.get("sample") or ""), wording))
            continue
        paragraphs = ctx.doc.cell_paragraphs(sid)
        filled = [paragraph for paragraph in paragraphs if paragraph.text.strip()]
        if filled:  # 与 conclusion_cell_text 同一份段落清单：空段落不占行
            paragraphs = filled
        for index, paragraph in enumerate(paragraphs):
            last = index == len(paragraphs) - 1
            if last and len(lines) > index:
                text = "\n".join(lines[index:])
            else:
                text = lines[index] if index < len(lines) else ""
            writes.append((paragraph.sid, "replace", flat_text(paragraph.element), text))
    return writes


def _build(ctx: _Context) -> tuple[bytes | None, dict[str, Any]]:
    """按标注把值写进模板；有任何拦截项就不出文件。"""
    verdicts = {**BUILTIN_VERDICTS, **(ctx.binding.get("verdicts") or {})}
    warnings: list[dict[str, Any]] = []
    writes: list[tuple[str, str, str, str]] = []  # sid, mode, 被替换的原文, 新文字
    owner: dict[str, str] = {}
    valued: set[str] = set()
    positions = 0  # 写入登记值的数据位数（清空旧值的不算）
    written_fields: list[dict[str, Any]] = []  # 字段 → 登记值 → 各数据位写入的文字（留档用）
    # 结论的拦截排在缺项前面：它是「这份报告能不能这样出」的问题，不是补录能解决的
    conclusion, blocking = _resolve_conclusion(ctx)
    # 判不符合的数值结果：写入时在前面加标记（登记值不动），让人一眼看到是哪一项不符合
    marked = {f"item:{item_id}" for item_id in ctx.judgment.marked}
    for entry in ctx.binding.get("fields", []):
        key = str(entry.get("field"))
        if key == CONCLUSION_KEY:
            continue  # 结论位按整格写，见下面
        field = ctx.fields[key]
        raw = ctx.values.get(key, "")
        entry_slots: list[dict[str, str]] = []
        if not raw.strip():
            if entry.get("required", True):
                blocking.append(
                    {
                        "kind": "missing",
                        "field": key,
                        "label": field.label_cn,
                        "item": field.kind == "item",
                    }
                )
                continue
            # 非必填字段没值：把模板里的旧值清掉，绝不带着旧样例出报告
            for slot in entry.get("slots", []):
                writes.append(
                    (str(slot["sid"]), str(slot.get("mode") or "replace"), str(slot.get("sample") or ""), "")
                )
                owner[str(slot["sid"])] = key
                entry_slots.append({"sid": str(slot["sid"]), "mode": str(slot.get("mode") or "replace"), "text": ""})
        else:
            valued.add(key)
            positions += len(entry.get("slots", []))
            for slot in entry.get("slots", []):
                text, missing_english = format_value(dict(slot.get("fmt") or {}), raw, verdicts)
                if key in marked:
                    text = f"{NONCONFORMING_MARK}{text}"
                if missing_english:
                    warnings.append(
                        {"kind": "no_english", "field": key, "label": field.label_cn, "text": raw}
                    )
                sid = str(slot["sid"])
                mode = str(slot.get("mode") or "replace")
                writes.append((sid, mode, str(slot.get("sample") or ""), text))
                owner[sid] = key
                entry_slots.append({"sid": sid, "mode": mode, "text": text})
        written_fields.append(
            {
                "field": key,
                "label": field.label_cn,
                "item": field.kind == "item",
                "raw": raw,
                "slots": entry_slots,
            }
        )
    conclusion_entry = _conclusion_entry(ctx)
    if conclusion and conclusion_entry is not None:
        wording = str(ctx.binding.get(f"conclusion_{conclusion}") or "")
        conclusion_slots: list[dict[str, str]] = []
        for sid, mode, old, text in _conclusion_writes(ctx, conclusion_entry, wording):
            writes.append((sid, mode, old, text))
            owner[sid] = CONCLUSION_KEY
            conclusion_slots.append({"sid": sid, "mode": mode, "text": text})
        positions += len(conclusion_slots)
        valued.add(CONCLUSION_KEY)
        written_fields.append(
            {
                "field": CONCLUSION_KEY,
                "label": "结论",
                "item": False,
                "raw": wording,
                "slots": conclusion_slots,
            }
        )
    # 有登记值、但标注里没有位置的字段：确认标注时人已经认可它不写入模板，
    # 所以只提示不拦——出报告的人要知道这项内容不会出现在 COA 上
    unbound_items: list[str] = []
    unbound_batch: list[str] = []
    for key in ctx.values:
        if key in valued or key not in ctx.fields:
            continue
        (unbound_items if key.startswith("item:") else unbound_batch).append(
            ctx.fields[key].label_cn
        )
    if unbound_items:
        warnings.append(
            {"kind": "unbound_items", "count": len(unbound_items), "labels": unbound_items[:8]}
        )
    if unbound_batch:
        warnings.append(
            {"kind": "unbound_batch", "count": len(unbound_batch), "labels": unbound_batch[:8]}
        )
    check: dict[str, Any] = {
        "ok": not blocking,
        "filename": _filename(ctx),
        "template": ctx.standard.template_filename,
        # 这次会写进模板的内容，供出具页在下载前给用户看个概要
        "written": {
            "batch": sum(1 for key in valued if key.startswith("batch:")),
            "items": sum(1 for key in valued if key.startswith("item:")),
            "positions": positions,
        },
        "blocking": blocking,
        "warnings": warnings,
        # 记录上现有的流水号；为空说明还没生成，出具页先让人点「生成流水号」
        "serial_no": ctx.report.serial_no,
        # 结论：系统判定、依据、这次选了哪句用语（留档同时记判定与实际出具）
        "conclusion": {
            "judged": ctx.judgment.judged,
            "reasons": list(ctx.judgment.reasons),
            "slot_bound": conclusion_entry is not None,
            "positive": str(ctx.binding.get("conclusion_positive") or ""),
            "negative": str(ctx.binding.get("conclusion_negative") or ""),
            "selected": conclusion,
        },
        # 逐字段写了什么：生成留档存的就是它（验证时逐位比对）
        "writes": written_fields,
    }
    if blocking:
        return None, check

    for sid, mode, old, new in writes:
        ctx.doc.write(sid, mode, old, new)
    # 旧值泄漏：填过值的模板上，旧批号/旧流水号/旧日期还留在输出里 = 有位置没标到
    after = {sid: squash(text) for sid, text in ctx.doc.snapshot().items()}
    written = {sid: squash(new) for sid, _mode, _old, new in writes}
    for entry in ctx.binding.get("fields", []):
        key = str(entry.get("field"))
        # 结论句不是批号/日期，别处再出现一次也不算泄漏
        if not key.startswith("batch:") or key == CONCLUSION_KEY:
            continue
        for slot in entry.get("slots", []):
            sid = str(slot["sid"])
            old = squash(str(slot.get("sample") or ""))
            if not old or old == written.get(sid):
                continue
            found = [
                other
                for other, text in after.items()
                if owner.get(other) != key and old in text
            ]
            if found:
                blocking.append({"kind": "stale", "sample": str(slot.get("sample")), "found_in": found})
    if blocking:
        check["ok"] = False
        check["blocking"] = blocking
        return None, check
    return ctx.doc.bytes(), check


async def check_report_render(
    db: AsyncSession, report_id: uuid.UUID, conclusion: str | None = None
) -> dict[str, Any]:
    """预检：缺项、旧值泄漏、结论（拦截项）与警告（缺英文、没标注到模板的字段）。

    conclusion：positive / negative 人工指定结论；不传按系统判定。
    """
    ctx = await _prepare(db, report_id, conclusion)
    _data, check = await asyncio.to_thread(_build, ctx)
    return check


async def _build_checked(
    db: AsyncSession, report_id: uuid.UUID, conclusion: str | None = None
) -> tuple[_Context, bytes, dict[str, Any]]:
    """回填出 docx 字节；有任何拦截项就抛 422，detail 是预检清单。"""
    ctx = await _prepare(db, report_id, conclusion)
    data, check = await asyncio.to_thread(_build, ctx)
    if data is None:
        raise AppException(
            status_code=422, message=_blocked_message(check["blocking"]), detail=check
        )
    return ctx, data, check


def _blocked_message(blocking: list[dict[str, Any]]) -> str:
    """被拦时的一句话：只有结论一项拦截时用它自己的说明（去哪里、补什么说得更具体）。"""
    if len(blocking) == 1 and blocking[0].get("message"):
        return str(blocking[0]["message"])
    kinds = {str(item["kind"]) for item in blocking}
    if len(kinds) == 1:
        return _BLOCK_MESSAGES.get(next(iter(kinds)), _BLOCK_MESSAGES[""])
    return _BLOCK_MESSAGES[""]


async def build_report_docx(
    db: AsyncSession, report_id: uuid.UUID, conclusion: str | None = None
) -> tuple[bytes, str, dict[str, Any]]:
    """只生成 docx 字节，不留档——给「转成 PDF 打印」这类自己负责留档的调用方用。

    有拦截项时同样抛 422。
    """
    # 出报/打印要拿这份报告的行锁：和「更新版本」的迁入互斥，不能拿旧快照抢在作废后出文件
    await get_report_or_404(db, report_id, for_update=True)
    _ctx, data, check = await _build_checked(db, report_id, conclusion)
    return data, str(check["filename"]), check


async def render_report_docx(
    db: AsyncSession, report_id: uuid.UUID, user: User | None = None, conclusion: str | None = None
) -> tuple[bytes, str, dict[str, Any]]:
    """生成 docx 字节并留档；有拦截项时抛 422，detail 是预检清单。

    留档失败同样不出文件：送出去的每一份都必须在系统里有底稿。
    """
    # 同 build_report_docx：出文件与迁入互斥
    await get_report_or_404(db, report_id, for_update=True)
    ctx, data, check = await _build_checked(db, report_id, conclusion)
    filename = str(check["filename"])
    await archive_render(
        db,
        report=ctx.report,
        standard=ctx.standard,
        data=data,
        filename=filename,
        check=check,
        user=user,
    )
    return data, filename, check


_BLOCK_MESSAGES = {
    "missing": "有字段没有登记值，不能生成 COA（不许带着模板旧值或空白出报告）",
    "stale": "输出里仍能找到模板的旧批号/旧日期，有位置没标到，不能生成 COA",
    "conclusion": "结论不能按这种方式出具，请看拦截原因",
    "": "预检未通过，不能生成 COA",
}
