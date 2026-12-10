"""批量导入的识别与核对：AI 读合同 → 对上员工 → 推算签订次数，每一步的结论都带回核对页。

- stage_and_recognize / recognize_rows：把暂存的扫描件交给 AI 识别（见 contract_recognize.py），
  再逐个对员工档案。身份证号（校验位正确）精确命中优先；对不上再按文件名里的姓名，
  最后按扫描件上手写姓名的辨认结果（签名体每次辨认都可能不一样，只作参考）。
  对上已离职员工的不让导——离职人员的合同归离职合同台账。
- sequence_rows：同一位员工「系统里已有的合同 + 这一批的合同」排成时间线推算次数
  （规则见 seq_inference.py），并找出系统里已有的同一份合同（同工号、同起始日）。

AI 调用并发跑，数据库查询串行跑（AsyncSession 不能并发用）。
"""

import asyncio
import logging
from collections import defaultdict
from datetime import date
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.hr.labor_contract import archive_batch_import
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.contract_recognize import (
    SOURCE_REGION,
    Recognition,
    RecognitionError,
    ai_client,
    parse_years,
    recognize_file,
)
from app.modules.hr.labor_contract.seq_inference import (
    LEVEL_ERROR,
    LEVEL_HINT,
    Flag,
    SeqItem,
    assign_sequence,
)
from app.modules.hr.models import Employee

logger = logging.getLogger(__name__)

# 一次请求里同时送 AI 识别的文件数
RECOGNIZE_CONCURRENCY = 4


def _hint(code: str, text: str) -> Flag:
    return Flag(LEVEL_HINT, code, text)


def _error(code: str, text: str) -> Flag:
    return Flag(LEVEL_ERROR, code, text)


def _flags(flags: list[Flag]) -> list[dict[str, str]]:
    return [flag.as_dict() for flag in flags]


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


def _error_text(exc: Exception) -> str:
    if isinstance(exc, AppException):
        return str(exc.message)
    return str(exc) or exc.__class__.__name__


# ═══════════════════════════════════════════════════════════════
# 识别 + 对人
# ═══════════════════════════════════════════════════════════════


class RecognizeRow(BaseModel):
    key: str
    storage_key: str
    filename: str


class RecognizeRowsPayload(BaseModel):
    rows: list[RecognizeRow] = Field(max_length=archive_batch_import.MAX_BATCH_FILES)


def recognized_dict(recognition: Recognition) -> dict[str, Any]:
    """给核对页的识别结果。身份证号给完整值：录入人员要对着扫描件逐位确认。"""
    return {
        "name": recognition.name,
        "id_card": recognition.id_card,
        "id_card_valid": recognition.id_card_valid,
        "term_kind": recognition.term_kind,
        "start_date": _iso(recognition.start_date),
        "end_date": _iso(recognition.end_date),
        "years_text": recognition.years_text,
        "notes": recognition.notes,
        "sources": recognition.sources,
        "regions": recognition.regions,
    }


def recognition_flags(recognition: Recognition) -> list[Flag]:
    """识别结果自身的结论：读不出来的、校验不过的、版式没对上的，标给录入人员。

    模型说的「哪里字迹拿不准」不进这里——几乎每份手写件都有几句，进了提示反而淹没
    真正要处理的；它作为说明文字显示在字段旁边。
    """
    flags: list[Flag] = []
    # 身份证号只用来对人：读不出来、校验位不对都不挡导入（对没对上人另有结论），只提示
    if recognition.id_card is None:
        flags.append(_hint("id_missing", "没有识别出身份证号，请对照扫描件核对是不是本人"))
    elif not recognition.id_card_valid:
        flags.append(_hint("id_card_invalid", "识别出的身份证号校验位不对，没有拿它对人，请对照扫描件核对"))

    start, end = recognition.start_date, recognition.end_date
    if recognition.term_kind is None:
        flags.append(_error("term_missing", "没有识别出合同期限，请对照扫描件填写"))
    else:
        if start is None:
            flags.append(_error("start_missing", "没有识别出合同起始日，请对照扫描件填写"))
        elif end is not None and end <= start:
            flags.append(_error("period_invalid", "识别出的到期日不晚于起始日，请核对"))
        elif recognition.term_kind != "open" and end is None:
            flags.append(_error(
                "end_missing", "没有识别出合同到期日，请对照扫描件填写；无固定期限的请改选期限",
            ))
        years = parse_years(recognition.years_text)
        if years is not None and start is not None and end is not None and end > start:
            actual = (end - start).days / 365.25
            if abs(actual - years) >= 1:
                flags.append(_hint(
                    "term_inconsistent",
                    f"合同上写的期限是「{recognition.years_text}」年，但起止日期相差约 {actual:.1f} 年，请核对",
                ))
    if recognition.term_kind == "task":
        flags.append(_hint("task_term", "这是以完成一定工作任务为期限的合同，系统里按起止日期登记，请确认"))
    if any(source != SOURCE_REGION for source in recognition.sources.values()):
        flags.append(_hint(
            "layout_shifted", "这份扫描件的版式有偏移或字迹较难辨认，识别的把握比一般的低，请逐项核对",
        ))
    return flags


async def match_employee(
    db: AsyncSession, *, recognition: Recognition, name_hint: str | None,
    employee_number_hint: str | None,
) -> tuple[Employee | None, list[Employee], list[Flag]]:
    """识别结果 → 员工档案。返回 (对上的员工, 待选择的候选人, 提示)。

    身份证号（校验位正确）在员工档案里精确命中即定人；对不上再按文件名里的姓名、
    然后按扫描件上手写姓名的辨认结果找在职员工，同名多人交给核对页选。
    """
    flags: list[Flag] = []
    employee: Employee | None = None
    candidates: list[Employee] = []
    matched_by: str | None = None

    if recognition.id_card_valid and recognition.id_card:
        hits = await repo.find_employees_by_id_card(db, recognition.id_card)
        if len(hits) == 1:
            employee, matched_by = hits[0], "id_card"
        elif hits:
            candidates = hits
            flags.append(_error("ambiguous", "员工档案里有多个人登记着这个身份证号，请选择是哪一位"))
        else:
            flags.append(_hint(
                "id_not_in_roster", "身份证号在员工档案里没有对上（档案里没登记，或登记的号码不同）",
            ))

    if employee is None and not candidates:
        for source, name in (("filename", name_hint), ("handwriting", recognition.name)):
            if not name or "?" in name:
                continue
            same_name = [
                e for e in await repo.find_employees_by_name(db, name) if e.status != "离职"
            ]
            if len(same_name) == 1:
                employee, matched_by = same_name[0], source
                break
            if same_name:
                candidates = same_name
                flags.append(_error(
                    "ambiguous", f"员工档案里有 {len(same_name)} 位叫「{name}」的在职员工，请选择是哪一位",
                ))
                break
        if employee is None and not candidates:
            flags.append(_error("unmatched", "没有对上员工，请对照扫描件手工选择"))

    if matched_by == "filename" and employee is not None:
        flags.append(_hint(
            "matched_by_filename", f"按文件名里的姓名「{name_hint}」对上的员工，请确认是本人",
        ))
    elif matched_by == "handwriting" and employee is not None:
        flags.append(_hint(
            "matched_by_handwriting",
            f"扫描件上的手写姓名辨认成「{recognition.name}」，按它对上的员工；手写姓名只能作参考，请确认是本人",
        ))
    elif (
        matched_by == "id_card" and employee is not None
        and name_hint and name_hint != employee.name
        and await repo.find_employees_by_name(db, name_hint)
    ):
        # 文件名里的姓名是档案里另一个人，才算冲突；「离职」「副本」这类被当成姓名的字样不算
        flags.append(_error(
            "name_conflict",
            f"身份证号对上的是「{employee.name}」，但文件名里写的是「{name_hint}」，请确认是哪一位",
        ))
    if (
        employee_number_hint and employee is not None
        and employee.employee_number != employee_number_hint
    ):
        flags.append(_error(
            "number_conflict",
            f"文件名里的工号是 {employee_number_hint}，对上的却是 {employee.name}"
            f"（{employee.employee_number}），请确认是哪一位",
        ))
    if employee is not None and await repo.is_departed(db, employee.employee_number):
        flags.append(_error(
            "departed", "这位员工已离职：离职人员的合同请在「离职合同台账」归档",
        ))
    return employee, candidates, flags


async def _recognize_files(rows: list[RecognizeRow]) -> dict[str, Recognition | str]:
    """一批暂存文件 → {行标识: 识别结果 或 一句失败原因}。单份失败只让这一行转手工填写。"""
    outcomes: dict[str, Recognition | str] = {}

    async def recognize_one(client: Any, row: RecognizeRow) -> None:
        try:
            data = await archive_batch_import.read_staged(row.storage_key)
            outcomes[row.key] = await recognize_file(client, filename=row.filename, data=data)
        except (RecognitionError, ValueError, AppException) as exc:
            outcomes[row.key] = _error_text(exc)
        except Exception:  # noqa: BLE001 — 单份出意外不让整批识别失败
            logger.exception("合同识别异常: %s", row.filename)
            outcomes[row.key] = "识别时出错，请手工填写或稍后重试"

    semaphore = asyncio.Semaphore(RECOGNIZE_CONCURRENCY)

    async def run(client: Any, row: RecognizeRow) -> None:
        async with semaphore:
            await recognize_one(client, row)

    try:
        async with ai_client() as client:
            await asyncio.gather(*(run(client, row) for row in rows))
    except AppException as exc:
        # AI 没配置：每一行都标成识别失败，核对页照常手工填写
        return {row.key: str(exc.message) for row in rows}
    return outcomes


async def _review_row(
    db: AsyncSession, row: RecognizeRow, outcome: Recognition | str, known_numbers: set[str],
) -> dict[str, Any]:
    """一份文件的核对页结论：识别字段 + 对上的员工 + 提示。"""
    if not isinstance(outcome, Recognition):
        return {
            "key": row.key, "status": "failed", "error": outcome,
            "recognized": None, "employee": None, "candidates": [], "flags": [],
        }
    hints = archive_batch_import.filename_hints(row.filename, known_numbers)
    employee, candidates, flags = await match_employee(
        db, recognition=outcome, name_hint=hints.name,
        employee_number_hint=hints.employee_number,
    )
    return {
        "key": row.key, "status": "recognized", "error": None,
        "recognized": recognized_dict(outcome),
        "employee": (
            archive_batch_import.employee_brief(employee) if employee is not None else None
        ),
        "candidates": [
            archive_batch_import.employee_brief(candidate) for candidate in candidates
        ],
        "flags": _flags([*recognition_flags(outcome), *flags]),
    }


async def stage_and_recognize(db: AsyncSession, *, filename: str | None, data: bytes) -> dict[str, Any]:
    """上传一份扫描件：校验入暂存，当场识别并对人（识别做不成时文件仍留着供手工填写）。"""
    staged = archive_batch_import.stage_scan(filename, data)
    row = RecognizeRow(key=staged.key, storage_key=staged.storage_key, filename=staged.filename)
    known_numbers = await repo.all_employee_numbers(db)
    outcomes = await _recognize_files([row])
    review = await _review_row(db, row, outcomes.get(row.key, "识别没有返回结果，请重试"), known_numbers)
    return archive_batch_import.staged_dict(staged) | review


async def recognize_rows(db: AsyncSession, rows: list[RecognizeRow]) -> list[dict[str, Any]]:
    """把一批暂存文件重新识别并对人（上传时识别失败的，修好后可以重试）。"""
    known_numbers = await repo.all_employee_numbers(db)
    outcomes = await _recognize_files(rows)
    return [
        await _review_row(db, row, outcomes.get(row.key, "识别没有返回结果，请重试"), known_numbers)
        for row in rows
    ]


# ═══════════════════════════════════════════════════════════════
# 推算签订次数
# ═══════════════════════════════════════════════════════════════


class SequenceRow(BaseModel):
    key: str
    employee_number: str
    start_date: date
    end_date: date | None = None
    seq_no: int | None = Field(None, ge=1)  # 人工明确填写的次数；空 = 推算


class SequenceRowsPayload(BaseModel):
    rows: list[SequenceRow] = Field(max_length=archive_batch_import.MAX_BATCH_FILES)


async def sequence_rows(db: AsyncSession, rows: list[SequenceRow]) -> list[dict[str, Any]]:
    """给一批已对上员工的合同推算次数，标出断档、冲突和系统里已有的同一份合同。"""
    numbers = list(dict.fromkeys(r.employee_number for r in rows))
    employees = await repo.map_employees_by_numbers(db, numbers)
    existing = await repo.map_contracts_for_numbers(db, numbers)
    departed = await repo.map_departed(db, numbers)

    groups: dict[str, list[SequenceRow]] = defaultdict(list)
    for row in rows:
        groups[row.employee_number].append(row)

    assigned: dict[str, dict[str, Any]] = {}
    for number, group in groups.items():
        employee = employees.get(number)
        if employee is None:
            for row in group:
                assigned[row.key] = {
                    "key": row.key, "seq_no": None, "existing_contract": None,
                    "flags": _flags([_error(
                        "employee_missing", "员工档案里找不到这个工号，请重新选择员工",
                    )]),
                }
            continue
        if number in departed:
            for row in group:
                assigned[row.key] = {
                    "key": row.key, "seq_no": None, "existing_contract": None,
                    "flags": _flags([_error(
                        "departed", "这位员工已离职：离职人员的合同请在「离职合同台账」归档",
                    )]),
                }
            continue

        prior = existing.get(number, [])
        timeline = [
            SeqItem(
                key=f"existing-{index}", start_date=c.start_date, end_date=c.end_date,
                existing_seq=c.seq_no,
            )
            for index, c in enumerate(prior)
        ] + [
            SeqItem(
                key=row.key, start_date=row.start_date, end_date=row.end_date,
                override_seq=row.seq_no,
            )
            for row in group
        ]
        result = assign_sequence(timeline, employee.hire_date)
        for row in group:
            flags: list[Flag] = []
            seq_no: int | None = None
            same_start = next((c for c in prior if c.start_date == row.start_date), None)
            if row.end_date is not None and row.end_date <= row.start_date:
                flags.append(_error("period_invalid", "到期日不晚于起始日，请核对"))
            else:
                flags.extend(result[row.key].flags)
                seq_no = result[row.key].seq_no
            if same_start is not None and seq_no is not None and same_start.seq_no != seq_no:
                flags.append(_hint(
                    "existing_seq_differs",
                    f"系统里已有这份合同（登记为第 {same_start.seq_no} 次），导入时只挂扫描件",
                ))
            assigned[row.key] = {
                "key": row.key, "seq_no": seq_no,
                "existing_contract": {
                    "id": str(same_start.id), "seq_no": same_start.seq_no,
                    "archive_status": same_start.archive_status,
                } if same_start is not None else None,
                "flags": _flags(flags),
            }

    # 同一批里员工、起始日都相同的多行是同一份合同：只让先出现的那行可导入
    first_seen: set[tuple[str, date]] = set()
    for row in rows:
        marker = (row.employee_number, row.start_date)
        entry = assigned[row.key]
        if marker in first_seen:
            entry["seq_no"] = None
            entry["existing_contract"] = None
            entry["flags"] = _flags([_error(
                "duplicate_in_batch",
                "与另一行是同一份合同（员工、起始日都相同）：一份合同只能挂一个文件，"
                "多页请合并成一个 PDF 后再上传",
            )])
        else:
            first_seen.add(marker)
    return [assigned[row.key] for row in rows]
