"""COA 扫描件校验：对照系统里配置的客户标准，校验盖章签字后的纸质 COA 扫描件。

一份文件三步：识别（scan_parse：OCR + 提取、多模态看签字栏）→ 匹配客户标准 →
规则判定（scan_rules）。只读不落库：校验结果不保存、不改任何登记数据，与「验证」
一样是即用即走的工具；要留痕走出具登记与操作日志。

标准匹配：COA 上印的报告编号（No.:COA-HAP-3207-009）去掉 COA 前缀就是模板编号；
存量标准可能按旧的纯数字码建（3207），再试一次；都对不上就把启用中的标准全部
作为候选交给人选。指定 standard_id 时不做匹配。

结论是「AI 识别 + 确定性规则」给出的提案：每条问题都带识别出的原文，由人对照
扫描页确认。
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.qa import file_service
from app.modules.qa.models import CoaStandard
from app.modules.qa.repository import coa as repo
from app.modules.qa.service.coa.common import (
    get_standard_or_404,
    report_column_key_of,
    resolve_standard_fields,
    standard_dict,
)
from app.modules.qa.service.coa.docx_parse import CoaDocxParse
from app.modules.qa.service.coa.issuance import (
    _dynamic_batch_fields,
    _legacy_standard_code,
    _report_draft,
)
from app.modules.qa.service.coa.scan_parse import (
    ScanParse,
    is_image,
    merge_scan_parts,
    parse_scan,
)
from app.modules.qa.service.coa.scan_rules import (
    SECTION_BATCH,
    SECTION_CONCLUSION,
    SECTION_REPORT,
    SECTION_RESULT,
    SECTION_SIGNATURE,
    SEVERITY_INFO,
    SEVERITY_REVIEW,
    STATUS_EXTRA,
    STATUS_FAIL,
    STATUS_MISSING,
    STATUS_PASS,
    STATUS_UNALIGNED,
    Finding,
    Verdict,
    align_items,
    counts,
    extract_conclusion,
    judge_batch_field,
    judge_conclusion,
    judge_product_name,
    judge_result,
    judge_signature_row,
    overall_status,
    result_display,
    severity_of,
)

logger = logging.getLogger(__name__)

# 同时识别的份数：每份要调 OCR、提取、看图各一次
SCAN_VERIFY_CONCURRENCY = 3
# 一次请求的上限：再多的批量由前端分批提交，单次请求不至于拖到代理超时
SCAN_MAX_FILES = 20

# 机器人一次调用的上限：报告份数、一份报告最多几个部分（照片按张、PDF 按份）、单张照片的大小
REPORT_MAX_COUNT = 6
REPORT_MAX_PARTS = 10
REPORT_IMAGE_MAX_BYTES = 10 * 1024 * 1024

# 一份报告 = 若干 (文件名, 内容)：PDF 部分贡献它的全部页，图片部分一张算一页
ReportParts = Sequence[tuple[str, bytes]]

STATUS_REVIEW = "review"  # 没有确定问题，但有要人工核对的
STATUS_UNMATCHED = "unmatched"  # 没对上客户标准，等人工选
STATUS_FAILED = "failed"  # 没校验成（文件读不了、识别失败等）


async def verify_scans(
    db: AsyncSession,
    files: Sequence[tuple[str, bytes]],
    *,
    standard_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    """网页端批量校验（每份一个 PDF），结果与上传同序。"""
    if not files:
        return []
    if len(files) > SCAN_MAX_FILES:
        raise AppException(
            status_code=400, message=f"一次最多校验 {SCAN_MAX_FILES} 份文件，请分批上传"
        )
    chosen = await _chosen_standard(db, standard_id)
    prepared = [(name, _rejects(name, data) or data) for name, data in files]
    return await _verify(db, prepared, chosen=chosen)


async def verify_reports(
    db: AsyncSession,
    reports: Sequence[tuple[str, ReportParts | AppException]],
    *,
    standard_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    """机器人端批量校验：一份报告可以是「一个 PDF」或「几张照片」，也可以混着来。

    每项是 (报告名, 各部分)；调用方已经解不开的那一份直接带着原因传进来。
    各部分按顺序合成一个 PDF（照片各占一页 A4），再走同一条校验链路；结果里的
    filename 是报告名。指定的客户标准对这一批所有报告生效——机器人只在用户为
    没对上标准的那几份选好标准后才会带它来。
    """
    if not reports:
        return []
    if len(reports) > REPORT_MAX_COUNT:
        raise AppException(
            status_code=400, message=f"一次最多校验 {REPORT_MAX_COUNT} 份报告，请分批发送"
        )
    chosen = await _chosen_standard(db, standard_id)
    prepared: list[tuple[str, bytes | AppException]] = []
    for name, parts in reports:
        if isinstance(parts, AppException):
            prepared.append((name, parts))
            continue
        # 合成是 PyMuPDF 的同步活，放进线程；哪一部分不合格就带着原因往下走
        prepared.append((name, await asyncio.to_thread(prepare_report, parts)))
    return await _verify(db, prepared, chosen=chosen)


async def _chosen_standard(
    db: AsyncSession, standard_id: uuid.UUID | None
) -> CoaStandard | None:
    return await get_standard_or_404(db, standard_id) if standard_id is not None else None


async def _verify(
    db: AsyncSession,
    prepared: Sequence[tuple[str, bytes | AppException]],
    *,
    chosen: CoaStandard | None,
) -> list[dict[str, Any]]:
    """识别 + 判定，结果与 prepared 同序；每份独立成败，一份出错不拖累其它。

    识别阶段不碰数据库，限并发并行跑；匹配标准与判定要查库，放在识别之后逐份
    串行做——同一个数据库会话不能并发使用。
    """
    semaphore = asyncio.Semaphore(SCAN_VERIFY_CONCURRENCY)

    async def recognize(
        filename: str, outcome: bytes | AppException
    ) -> tuple[float, ScanParse | AppException]:
        """识别一份文件，连同它开始处理的时刻一起返回（耗时要从识别算起）。"""
        if isinstance(outcome, AppException):
            return time.monotonic(), outcome
        async with semaphore:
            started = time.monotonic()
            try:
                return started, await parse_scan(outcome, _scan_name(filename))
            except AppException as exc:
                return started, exc
            except Exception as exc:  # noqa: BLE001 — 单份出错不拖累其它文件
                logger.exception("COA 扫描件识别出错: %s", filename)
                return started, AppException(
                    status_code=502, message=f"识别时出错，请稍后重试（{exc}）"
                )

    recognized = await asyncio.gather(
        *(recognize(filename, outcome) for filename, outcome in prepared)
    )
    results: list[dict[str, Any]] = []
    for (filename, _data), (started, outcome) in zip(prepared, recognized, strict=True):
        try:
            results.append(await _judge(db, filename, started, outcome, chosen))
        except AppException as exc:
            results.append(_failed_result(filename, started, exc.message))
        except Exception as exc:  # noqa: BLE001 — 单份判定出错不拖累其它文件
            logger.exception("COA 扫描件判定出错: %s", filename)
            results.append(
                _failed_result(filename, started, f"校验时出错，请稍后重试（{exc}）")
            )
    return results


def _scan_name(filename: str) -> str:
    """交给 OCR 的文件名必须以 .pdf 结尾：机器人传来的报告名常常没有扩展名
    （「照片 1-2」），而合成后一定是 PDF。结果里展示的报告名不受影响。"""
    return filename if filename.lower().endswith(".pdf") else f"{filename}.pdf"


def _rejects(filename: str, data: bytes) -> AppException | None:
    """网页端只收 PDF（扫描件）：扩展名、大小与内容走 QA 文件校验。"""
    if Path(filename).suffix.lower() != ".pdf":
        return AppException(
            status_code=400,
            message="校验报告只支持 PDF 文件（盖章签字后的 COA 扫描件）",
        )
    return _rejects_pdf(filename, data)


def prepare_report(parts: ReportParts) -> bytes | AppException:
    """一份报告的各部分 → 合成后的 PDF；哪一部分不合格就带着原因返回。"""
    if not parts:
        return AppException(status_code=400, message="这份报告没有任何内容")
    if len(parts) > REPORT_MAX_PARTS:
        return AppException(
            status_code=400,
            message=f"一份报告最多 {REPORT_MAX_PARTS} 个文件（照片按张算），请拆开再发",
        )
    for name, data in parts:
        rejected = _rejects_image(name, data) if is_image(name) else _rejects(name, data)
        if rejected is not None:
            return rejected
    try:
        merged = merge_scan_parts(parts)
    except AppException as exc:
        return exc
    # 与网页端单份 PDF 同一条上限：逐个部分合格，合成后仍可能超
    if len(merged) > file_service.MAX_FILE_SIZE:
        limit_mb = file_service.MAX_FILE_SIZE // (1024 * 1024)
        return AppException(
            status_code=400,
            message=(
                f"合成后的文件 {len(merged) / (1024 * 1024):.1f}MB，"
                f"超过 {limit_mb}MB 上限，请压缩照片或拆开再发"
            ),
        )
    return merged


def _rejects_pdf(filename: str, data: bytes) -> AppException | None:
    try:
        file_service.validate_file(filename, None, data)
    except file_service.FileValidationError as exc:
        return AppException(status_code=400, message=str(exc))
    return None


def _rejects_image(filename: str, data: bytes) -> AppException | None:
    """照片只认 JPG / PNG：大小上限 + 魔数，能不能解码留给合成那一步。"""
    label = Path(filename).name or "图片"
    if len(data) > REPORT_IMAGE_MAX_BYTES:
        limit = REPORT_IMAGE_MAX_BYTES // (1024 * 1024)
        return AppException(
            status_code=400, message=f"图片 {label} 超过 {limit}MB，请压缩后重发"
        )
    is_jpeg = data[:3] == b"\xff\xd8\xff"
    is_png = data[:8] == b"\x89PNG\r\n\x1a\n"
    if not (is_jpeg or is_png):
        return AppException(
            status_code=400, message=f"图片 {label} 不是 JPG/PNG，或文件已损坏"
        )
    return None


def _empty_result(filename: str) -> dict[str, Any]:
    """一份文件的空结果：失败或判定异常时回给前端的同形结构。"""
    return {
        "filename": filename,
        "status": STATUS_FAILED,
        "error": None,
        "page_count": 0,
        "fallback_pages": [],
        "report": None,
        "standard": None,
        "standard_candidates": [],
        "fields": [],
        "items": [],
        "conclusion": None,
        "signature": None,
        "findings": [],
        "counts": {"fail": 0, "review": 0, "info": 0},
        "elapsed_ms": 0,
    }


def _failed_result(filename: str, started: float, message: str) -> dict[str, Any]:
    """判定阶段出错的一份文件：按「没校验成」返回，不影响同批其它文件。"""
    result = _empty_result(filename)
    result["error"] = message
    result["elapsed_ms"] = _elapsed_ms(started)
    return result


async def _judge(
    db: AsyncSession,
    filename: str,
    started: float,
    outcome: ScanParse | AppException,
    chosen: CoaStandard | None,
) -> dict[str, Any]:
    """一份文件的识别结果 → 校验结果（先匹配标准，再逐项判定）。

    ``started`` 是这份文件开始识别的时刻：用户等的是识别加判定，耗时不能只算判定。
    """
    result = _empty_result(filename)
    if isinstance(outcome, AppException):
        result["error"] = outcome.message
        result["elapsed_ms"] = _elapsed_ms(started)
        return result
    scan = outcome
    result["page_count"] = scan.page_count
    result["fallback_pages"] = scan.fallback_pages
    result["report"] = _report_brief(scan.parse)

    # 签字栏与 OCR 兜底提示不依赖客户标准：没对上标准时也照样给出来
    result["signature"], findings = _signature_block(scan)
    if scan.fallback_pages:
        pages = "、".join(str(page) for page in scan.fallback_pages)
        findings.append(
            Finding(
                SEVERITY_REVIEW,
                SECTION_REPORT,
                f"第 {pages} 页 OCR 没有识别完整，已改由多模态整页转写，"
                "这一页的数字请逐项核对",
            )
        )

    standard = chosen
    conflict: CoaStandard | None = None
    if standard is None:
        standard, candidates = await _match_standard(db, scan.parse)
        if standard is None:
            result["standard_candidates"] = candidates
            result["findings"] = [asdict(f) for f in findings]
            result["counts"] = counts(findings)
            result["status"] = STATUS_UNMATCHED
            result["elapsed_ms"] = _elapsed_ms(started)
            return result
    else:
        # 指定标准时仍看一眼纸面编号：对得上另一个标准说明这一批混进了已匹配的报告，
        # 按指定标准判会得出错的结论，至少标出来让人核对
        matched, _candidates = await _match_standard(db, scan.parse)
        if matched is not None and matched.id != standard.id:
            conflict = matched
    product = await repo.get_product(db, standard.product_id)
    items = await repo.list_items(db, standard.id)
    fields, _custom = await resolve_standard_fields(db, standard.id)

    result["standard"] = standard_dict(standard) | {
        "product_code": product.code if product else None,
        "product_name": product.name if product else None,
    }
    result["fields"], field_findings = _check_batch(scan.parse, fields, product)
    result["items"], item_findings = _check_items(scan.parse, items)
    result["conclusion"], conclusion_findings = _check_conclusion(scan.ocr_text)
    if conflict is not None:
        findings.append(
            Finding(
                SEVERITY_REVIEW,
                SECTION_REPORT,
                f"COA 上的报告编号对应另一个客户标准（{conflict.code}），"
                f"本次按指定的 {standard.code} 判定，请核对是否选错标准",
            )
        )
    findings = [*field_findings, *item_findings, *conclusion_findings, *findings]

    result["findings"] = [asdict(f) for f in findings]
    result["counts"] = counts(findings)
    result["status"] = overall_status(findings)
    result["elapsed_ms"] = _elapsed_ms(started)
    return result


def _elapsed_ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def _report_brief(parse: CoaDocxParse) -> dict[str, Any]:
    return {
        "report_no": parse.report_no,
        "serial_no": parse.serial_no,
        "batch_no": parse.batch_info.get("batch_no"),
        "product": parse.batch_info.get("product"),
    }


# ─────────────────────── 匹配客户标准 ───────────────────────


async def _match_standard(
    db: AsyncSession, parse: CoaDocxParse
) -> tuple[CoaStandard | None, list[dict[str, Any]]]:
    """按 COA 上印的报告编号找客户标准：整段模板编号 → 存量标准的纯数字码。

    同一编号挂在多个产品下时不猜，把这几份作为候选交给人选；都找不到时候选
    列出全部启用中的标准。
    """
    tried: list[str] = []
    if parse.suggested_standard_code:
        tried.append(parse.suggested_standard_code)
    legacy = _legacy_standard_code(parse.report_no)
    if legacy and legacy not in tried:
        tried.append(legacy)
    for code in tried:
        hits = await repo.list_standards_by_code(db, code)
        if len(hits) == 1:
            return hits[0], []
        if len(hits) > 1:
            return None, await _with_product(db, hits)
    return None, await _with_product(db, await repo.list_standards(db, active_only=True))


async def _with_product(
    db: AsyncSession, standards: Sequence[CoaStandard]
) -> list[dict[str, Any]]:
    """候选清单：标准 + 所属产品的短码和名称，供人挑选。"""
    products = {
        product.id: product
        for product in await repo.list_products_by_ids(
            db, [standard.product_id for standard in standards]
        )
    }
    return [
        standard_dict(standard)
        | {
            "product_code": products[standard.product_id].code
            if standard.product_id in products
            else None,
            "product_name": products[standard.product_id].name
            if standard.product_id in products
            else None,
        }
        for standard in standards
    ]


# ─────────────────────── 逐项判定 ───────────────────────


def _batch_values(parse: CoaDocxParse, fields: list[dict[str, Any]]) -> dict[str, str]:
    """生效批次字段集每个键在 COA 上识别到的值。

    内置 3 键走报告头；自定义键先取结构化识别的字段值，再回落固定列的识别值
    （与 docx 导入登记取值同口径）。
    """
    draft = _report_draft(parse)
    values = {
        "product_name": parse.product_cn or "",
        "batch_no": draft["batch_no"] or "",
        "serial_no": draft["serial_no"] or "",
    }
    dynamic = {entry["key"]: entry["value"] for entry in _dynamic_batch_fields(parse.batch_fields, fields)}
    for field in fields:
        if field.get("builtin"):
            continue
        value = dynamic.get(field["key"])
        if not value:
            column = report_column_key_of(field["key"])
            if column is not None:
                value = draft.get(column)
        values[field["key"]] = (value or "").strip()
    return values


def _check_batch(
    parse: CoaDocxParse, fields: list[dict[str, Any]], product: Any
) -> tuple[list[dict[str, Any]], list[Finding]]:
    """批次信息完整性：生效字段集逐格判，品名再与标准所属产品对一次。"""
    values = _batch_values(parse, fields)
    checks: list[dict[str, Any]] = []
    findings: list[Finding] = []
    for field in fields:
        key, label = field["key"], field["label_cn"]
        verdict = judge_batch_field(key, label, field["field_type"], values.get(key))
        if key == "product_name" and verdict.status == STATUS_PASS:
            verdict = judge_product_name(values["product_name"], product.name if product else None)
        checks.append(
            {
                "key": key,
                "label": label,
                "value": values.get(key, ""),
                "status": verdict.status,
                "message": verdict.message,
            }
        )
        if verdict.status != STATUS_PASS:
            findings.append(
                Finding(severity_of(verdict.status), SECTION_BATCH, verdict.message or label)
            )
    return checks, findings


def _check_items(
    parse: CoaDocxParse, items: list[Any]
) -> tuple[list[dict[str, Any]], list[Finding]]:
    """检测结果：先对齐到标准项目，再逐项判；对不上的分三类各给说法。"""
    alignment = align_items(parse.items, items)
    checks: list[dict[str, Any]] = []
    findings: list[Finding] = []

    def add(check: dict[str, Any], verdict: Verdict | None) -> None:
        checks.append(check)
        if verdict is None or verdict.status == STATUS_PASS:
            return
        message = verdict.message or "需要人工核对"
        if check.get("name"):
            message = f"{check['name']}：{message}"
        findings.append(Finding(severity_of(verdict.status), SECTION_RESULT, message))

    for parsed, standard_item, confidence in alignment.pairs:
        verdict = judge_result(
            standard_item, parsed.result, parsed.value_num, parsed.unit
        )
        add(
            {
                "item_id": str(standard_item.id),
                "name": standard_item.name_cn,
                "spec_text": standard_item.spec_text,
                "unit": standard_item.unit,
                "recognized": result_display(parsed.result or "", parsed.unit),
                "status": verdict.status,
                "message": verdict.message,
                "confidence": confidence,
            },
            verdict,
        )
    for standard_item, parsed in alignment.unaligned:
        message = (
            f"COA 上的「{parsed.name}」可能是这一项，名称对不上，"
            "未能自动对应，请人工核对"
        )
        add(
            {
                "item_id": str(standard_item.id),
                "name": standard_item.name_cn,
                "spec_text": standard_item.spec_text,
                "unit": standard_item.unit,
                "recognized": result_display(parsed.result or "", parsed.unit),
                "status": STATUS_UNALIGNED,
                "message": message,
                "confidence": None,
            },
            Verdict(STATUS_REVIEW, message),
        )
    for standard_item in alignment.missing:
        message = "COA 上没有这一项"
        add(
            {
                "item_id": str(standard_item.id),
                "name": standard_item.name_cn,
                "spec_text": standard_item.spec_text,
                "unit": standard_item.unit,
                "recognized": None,
                "status": STATUS_MISSING,
                "message": message,
                "confidence": None,
            },
            Verdict(STATUS_FAIL, message),
        )
    for parsed in alignment.extra:
        message = "标准里没有这一项（仅告知，不参与判定）"
        add(
            {
                "item_id": None,
                "name": parsed.name,
                "spec_text": parsed.spec_text,
                "unit": parsed.unit,
                "recognized": result_display(parsed.result or "", parsed.unit),
                "status": STATUS_EXTRA,
                "message": message,
                "confidence": None,
            },
            None,
        )
        findings.append(
            Finding(SEVERITY_INFO, SECTION_RESULT, f"标准外项目「{parsed.name}」：{message}")
        )
    return checks, findings


def _check_conclusion(ocr_text: str) -> tuple[dict[str, Any], list[Finding]]:
    text = extract_conclusion(ocr_text)
    if text is None:
        verdict = Verdict(STATUS_REVIEW, "没能从识别结果里找到结论行，请人工核对结论")
    else:
        verdict = judge_conclusion(text)
    block = {"text": text, "status": verdict.status, "message": verdict.message}
    if verdict.status == STATUS_PASS:
        return block, []
    return block, [
        Finding(severity_of(verdict.status), SECTION_CONCLUSION, verdict.message or "结论")
    ]


def _signature_block(scan: ScanParse) -> tuple[dict[str, Any], list[Finding]]:
    """签字栏逐行判定；没找到或看图失败时提示人工核对，不当成合格。"""
    if scan.signature_page is None:
        message = "没能识别出签字栏，请人工核对签名和日期"
        return (
            {"page": None, "found": False, "rows": []},
            [Finding(SEVERITY_REVIEW, SECTION_SIGNATURE, message)],
        )
    rows: list[dict[str, Any]] = []
    findings: list[Finding] = []
    for row in scan.signature_rows:
        verdict = judge_signature_row(row)
        rows.append(
            {
                "role": row.role,
                "signature": asdict(row.signature),
                "date": asdict(row.date),
                "status": verdict.status,
                "message": verdict.message,
            }
        )
        if verdict.status != STATUS_PASS:
            findings.append(
                Finding(
                    severity_of(verdict.status),
                    SECTION_SIGNATURE,
                    verdict.message or row.role,
                )
            )
    return {"page": scan.signature_page, "found": True, "rows": rows}, findings
