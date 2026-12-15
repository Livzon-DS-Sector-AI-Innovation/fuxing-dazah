"""证件批量导入：逐份上传入暂存 → AI 识别并对人 → 一键确认 → 批量归档。

两步式（与劳动合同台账导入同形态）：
- stage_upload：传一个图片 / PDF，校验后入暂存区（certificates/_batch/）；这里只做文件校验，
  不识别。不合法的文件报原因（ZIP 包不支持，要先解压再选里面的扫描件）
- recognize_staged：一份暂存文件 → 逐页识别（见 certificate_scan.py）→ 判断能不能自动归属
  → 按证件类别拆成多行，每行记着自己该存扫描件的哪几页，返回给确认页
- commit_import：按确认行正式入库，版本化规则同单个上传。一份扫描件里身份证、学历证
  各归各的记录，每个记录只存自己那几页（见 row_pages），不重复存整个文件。
  同一份文件拆出的多行共用一个暂存件，全部处理完再清暂存

归属口径（2026-12-11 与用户确认）：
- 识别出校验位正确的身份证号，且在员工档案里精确命中 → 自动归属。姓名读得和档案不一样
  只提示不拦——生僻字会被读成别的字
- 但文件里的证件上还读到另一位员工的姓名（只认证件上的姓名，文件名只是这份文件的标签，
  可能给错）→ 转人工确认：一份扫描件里混了两个人的证件，整份归给身份证本人会把别人的
  证件归到错的人名下
- 文件里没有身份证、或身份证号没读准 / 档案里没有：按证件上的姓名、再按文件名里的姓名
  和工号找，唯一命中也自动归属，但标明是按什么对上的；重名待选；都对不上要人工选人
- 有身份证号却对不上档案、而姓名对上的人档案里登记着另一个身份证号，或证件上的出生
  日期和身份证号里的对不上（疑似一份文件混了两个人的证件）→ 转人工确认
"""

import asyncio
import logging
import re
import uuid as uuid_mod
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import storage as object_storage
from app.core.exceptions import AppException
from app.core.file_storage import (
    cleanup_object,
    delete_object,
    is_safe_key,
    local_root,
    read_object,
    store_object,
    validate_upload,
)
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.labor_contract.contract_recognize import RecognitionError
from app.modules.hr.models import Employee, EmployeeCertificate
from app.modules.hr.service import certificate_scan as scan
from app.modules.hr.service import employee_certificate as cert_service

logger = logging.getLogger(__name__)

STAGING_PREFIX = "certificates/_batch/"
STAGING_MAX_AGE_DAYS = 7  # 上传后这么久仍未提交的暂存文件清掉
MAX_BATCH_FILES = 200
MAX_OPTIONS = 50

STATUS_OK = "ok"  # 自动归属
STATUS_UNMATCHED = "unmatched"  # 没对上员工
STATUS_AMBIGUOUS = "ambiguous"  # 重名待选
STATUS_CONFLICT = "conflict"  # 对上了人，但有互相矛盾的地方，要人工确认
STATUS_UNRELIABLE = "unreliable"  # 没识别出证件内容
AUTO_STATUS = STATUS_OK  # 只有这一种默认勾选导入

MATCH_ID_CARD = "id_card"  # 按身份证号
MATCH_NAME = "name"  # 按证件上的姓名
MATCH_FILENAME = "filename"  # 按文件名里的姓名 / 工号

DOC_CATEGORY = {
    scan.DOC_GRADUATION: EmployeeCertificate.CATEGORY_GRADUATION,
    scan.DOC_DEGREE: EmployeeCertificate.CATEGORY_GRADUATION,
    scan.DOC_PROFESSIONAL: EmployeeCertificate.CATEGORY_PROFESSIONAL,
    scan.DOC_SPECIAL_OPERATION: EmployeeCertificate.CATEGORY_SPECIAL_OPERATION,
    scan.DOC_HEALTH: EmployeeCertificate.CATEGORY_HEALTH,
    scan.DOC_OTHER: EmployeeCertificate.CATEGORY_OTHER,
}
DOC_LABELS = {
    scan.DOC_GRADUATION: "毕业证书",
    scan.DOC_DEGREE: "学位证书",
    scan.DOC_PROFESSIONAL: "职业资格证",
    scan.DOC_SPECIAL_OPERATION: "特种作业操作证",
    scan.DOC_HEALTH: "健康证",
    scan.DOC_OTHER: "其他证件",
}
# 学历、学位证书不会过期
_LIFETIME_CATEGORIES = frozenset({EmployeeCertificate.CATEGORY_GRADUATION})
_REMARK_MAX = 512  # 同 EmployeeCertificate.remark 的列宽

_FILENAME_SEPS = re.compile(r"[_\-–—\s.·()（）\[\]【】,，、;；]+")
_DIGIT_TOKEN = re.compile(r"\d{4,}")
# 文件名里的证件类别字样：找姓名前先摘掉
_CATEGORY_WORDS = (
    "居民身份证", "身份证", "身分证", "毕业证书", "毕业证", "学位证", "学历证", "文凭",
    "毕业", "学历", "学位", "职业资格证书", "职业资格", "资格证", "职称证", "执业证", "职称",
    "特种作业操作证", "特种作业", "操作证", "作业证", "特种", "健康证明", "健康证", "体检报告",
    "体检", "健康", "扫描件", "扫描", "副本", "复印件",
)


# ═══════════════════════════════════════════════════════════════
# 上传入暂存
# ═══════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class StagedFile:
    key: str  # 确认页用的文件标识
    storage_key: str
    filename: str
    size: int
    page_count: int
    content_type: str


def staged_dict(staged: StagedFile) -> dict[str, Any]:
    return {
        "key": staged.key,
        "storage_key": staged.storage_key,
        "filename": staged.filename,
        "size": staged.size,
        "page_count": staged.page_count,
        "content_type": staged.content_type,
    }


def _error_text(exc: Exception) -> str:
    return exc.message if isinstance(exc, AppException) else str(exc)


def _stage_one(filename: str, data: bytes) -> StagedFile:
    """校验一个图片 / PDF 并存进暂存区；不识别、不落库。"""
    safe_name, ext, mime = validate_upload(
        filename, data,
        allowed=cert_service._ALLOWED_EXTENSIONS,
        max_size=cert_service._MAX_SIZE,
        kind_label="图片/PDF 扫描件", default_name="certificate",
    )
    try:
        page_count = scan.scan_page_count(data, ext)
    except RecognitionError as exc:
        raise ValueError(str(exc)) from exc
    key = uuid_mod.uuid4().hex
    # 暂存路径带日期段：超期未提交的按日期段清理（见 cleanup_stale_staging）
    storage_key = f"{STAGING_PREFIX}{date.today():%Y%m%d}/{key}.{ext}"
    store_object(cert_service.MODULE, storage_key, data, mime)
    return StagedFile(
        key=key, storage_key=storage_key, filename=safe_name,
        size=len(data), page_count=page_count, content_type=mime,
    )


def stage_upload(filename: str | None, data: bytes) -> dict[str, Any]:
    """一次上传 → {"staged": [入暂存的文件], "invalid": [{"filename", "error"}]}。

    一次只收一个图片 / PDF；不合法的（类型不支持、打不开、超限）不入暂存，按文件名报原因。
    """
    cleanup_staging_once()
    name = filename or ""
    try:
        return {"staged": [_stage_one(name, data)], "invalid": []}
    except (AppException, ValueError) as exc:
        shown = PurePosixPath(name.replace("\\", "/")).name or "文件"
        return {"staged": [], "invalid": [{"filename": shown, "error": _error_text(exc)}]}


async def read_staged(storage_key: str) -> bytes:
    """读暂存文件；键不合法或文件已失效抛 ValueError。"""
    if not is_safe_key(storage_key) or not storage_key.startswith(STAGING_PREFIX):
        raise ValueError("附件暂存键不合法，请重新上传")
    staged = read_object(cert_service.MODULE, storage_key)
    if staged is None:
        raise ValueError("暂存的文件已失效，请重新上传")
    return staged[0]


def discard_staged(storage_keys: list[str]) -> int:
    """确认页里移除的、没导入的暂存文件删掉（键不合法的忽略）。返回删掉的个数。"""
    removed = 0
    for storage_key in storage_keys:
        if is_safe_key(storage_key) and storage_key.startswith(STAGING_PREFIX):
            delete_object(cert_service.MODULE, storage_key)
            removed += 1
    return removed


_cleaned_on: date | None = None


def cleanup_staging_once(*, today: date | None = None) -> int:
    """每天清一次超期暂存文件（一天内多次上传只清第一次）；失败只记日志，不挡上传。"""
    global _cleaned_on
    day = today or date.today()
    if _cleaned_on == day:
        return 0
    _cleaned_on = day
    try:
        return cleanup_stale_staging(today=day)
    except Exception:  # noqa: BLE001 — 清旧暂存失败不应挡住这次上传
        logger.warning("证件批量导入：清理超期暂存文件失败", exc_info=True)
        return 0


def cleanup_stale_staging(*, today: date | None = None) -> int:
    """清理超期未提交的暂存文件（确认页关掉、识别后放弃的上传留下的孤儿对象）。返回清理数量。

    暂存路径 certificates/_batch/<YYYYMMDD>/<uuid>.<ext>，按日期段判断是否超过
    STAGING_MAX_AGE_DAYS；MinIO 与本地目录回退两种存储都适用。
    """
    cutoff = ((today or date.today()) - timedelta(days=STAGING_MAX_AGE_DAYS)).strftime("%Y%m%d")
    module_root: Path | None = None
    if object_storage.is_enabled():
        keys = object_storage.list_objects(
            cert_service.MODULE, STAGING_PREFIX, recursive=True,
        )
    else:
        module_root = local_root(cert_service.MODULE)
        staging_root = module_root / STAGING_PREFIX
        if not staging_root.is_dir():
            return 0
        keys = [
            str(path.relative_to(module_root))
            for path in staging_root.rglob("*") if path.is_file()
        ]
    removed = 0
    for key in keys:
        parts = key.removeprefix(STAGING_PREFIX).split("/", 1)
        if len(parts) == 2 and parts[0].isdigit() and parts[0] < cutoff:
            delete_object(cert_service.MODULE, key)
            removed += 1
    if module_root is not None and removed:
        # 本地回退：删完文件顺手移除空日期目录
        for path in sorted(
            (item for item in (module_root / STAGING_PREFIX).rglob("*") if item.is_dir()),
            key=lambda item: len(item.parts), reverse=True,
        ):
            if not any(path.iterdir()):
                path.rmdir()
    return removed


# ═══════════════════════════════════════════════════════════════
# 文件名线索（身份证号、证件上的姓名都对不上时的最后一条线索）
# ═══════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class FilenameHints:
    name: str | None  # 文件名里像姓名的 2~4 个汉字
    number: str | None  # 命中已知工号的数字段


def filename_hints(filename: str, known_numbers: set[str]) -> FilenameHints:
    """文件名 → 对人的线索：摘掉类别字样后剩下的 2~4 个汉字当姓名，数字段命中已知工号才算工号。"""
    stem = PurePosixPath(filename.replace("\\", "/")).name.rsplit(".", 1)[0]
    number = next((token for token in _DIGIT_TOKEN.findall(stem) if token in known_numbers), None)
    for word in _CATEGORY_WORDS:
        stem = stem.replace(word, " ")
    name = "".join(segment for segment in _FILENAME_SEPS.split(stem) if segment)
    name = re.sub(r"[^\u4e00-\u9fff]", "", name)
    return FilenameHints(name=name if 2 <= len(name) <= 4 else None, number=number)


# ═══════════════════════════════════════════════════════════════
# 员工档案索引
# ═══════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class RosterEntry:
    id: UUID
    name: str
    employee_number: str
    department: str | None
    id_card: str | None


@dataclass(frozen=True)
class RosterIndex:
    by_id_card: dict[str, list[RosterEntry]]
    by_name: dict[str, list[RosterEntry]]
    by_number: dict[str, RosterEntry]


def _brief(entry: RosterEntry) -> dict[str, Any]:
    return {
        "id": str(entry.id),
        "name": entry.name,
        "employee_number": entry.employee_number,
        "department": entry.department,
    }


async def load_roster(session: AsyncSession, ctx: HrAccessContext) -> RosterIndex:
    """当前数据范围内的员工档案，按身份证号 / 姓名 / 工号建索引。"""
    stmt = select(
        Employee.id, Employee.name, Employee.employee_number,
        Employee.department, Employee.id_card,
    ).where(Employee.is_deleted.is_(False))
    rows = (await session.execute(ctx.apply_list_scope(stmt, Employee))).all()
    by_id_card: dict[str, list[RosterEntry]] = {}
    by_name: dict[str, list[RosterEntry]] = {}
    by_number: dict[str, RosterEntry] = {}
    for row in rows:
        entry = RosterEntry(
            id=row.id, name=row.name, employee_number=row.employee_number,
            department=row.department, id_card=(row.id_card or "").strip().upper() or None,
        )
        if entry.id_card:
            by_id_card.setdefault(entry.id_card, []).append(entry)
        by_name.setdefault(entry.name, []).append(entry)
        by_number[entry.employee_number] = entry
    return RosterIndex(by_id_card=by_id_card, by_name=by_name, by_number=by_number)


async def list_employee_options(
    session: AsyncSession, ctx: HrAccessContext, *,
    keyword: str | None = None, limit: int = MAX_OPTIONS,
) -> list[dict[str, Any]]:
    """批量导入补选员工：姓名/工号模糊搜索（数据范围收敛）。"""
    stmt = select(Employee.id, Employee.name, Employee.employee_number, Employee.department).where(
        Employee.is_deleted.is_(False),
    )
    stmt = ctx.apply_list_scope(stmt, Employee)
    kw = (keyword or "").strip()
    if kw:
        like = f"%{kw}%"
        stmt = stmt.where(or_(Employee.name.ilike(like), Employee.employee_number.ilike(like)))
    rows = (await session.execute(stmt.order_by(Employee.name).limit(limit))).all()
    return [_brief(RosterEntry(
        id=r.id, name=r.name, employee_number=r.employee_number,
        department=r.department, id_card=None,
    )) for r in rows]


# ═══════════════════════════════════════════════════════════════
# 归属
# ═══════════════════════════════════════════════════════════════


@dataclass
class Attribution:
    status: str
    match_kind: str | None = None  # id_card / name / filename
    employee: RosterEntry | None = None
    candidates: list[RosterEntry] = field(default_factory=list)
    error: str | None = None  # 没能自动归属的原因
    notes: list[str] = field(default_factory=list)  # 对上了，但值得看一眼的提示


def _mixed_person_problem(recognition: scan.ScanRecognition) -> str | None:
    """一份文件里的证件不是同一个人的：各页出生日期不一致，或和身份证号里的对不上。"""
    births = {document.birth for document in recognition.documents if document.birth}
    reference = recognition.id_card.birth if recognition.id_card else None
    if reference is not None and any(birth != reference for birth in births):
        return "证件上的出生日期和身份证号里的对不上，可能是一份文件里混了两个人的证件，请确认归属"
    if len(births) > 1:
        return "一份文件里的各张证件上出生日期不一致，可能混了两个人的证件，请确认归属"
    return None


def attribute(
    *, recognition: scan.ScanRecognition, roster: RosterIndex, hints: FilenameHints,
) -> Attribution:
    """识别结论 + 员工档案 → 这份文件归谁（纯函数）。

    身份证号精确命中优先；没有可用的身份证号（或档案里没有）再按姓名：证件上的姓名、
    文件名里的姓名，最后文件名里的工号。矛盾的情况不自动归属，但把对上的人带上供人工确认。
    """
    # 姓名线索逐个试：唯一命中记下来；重名给候选。两个线索命中不同的人说明文件里混了两个人的证件
    name_hits: list[tuple[RosterEntry, str, bool]] = []  # (档案条目, 说明, 是否读自证件本身)
    candidates: list[RosterEntry] = []
    ambiguous_reason: str | None = None
    clues: list[tuple[str | None, str, bool]] = [
        (name, "证件上的姓名", True) for name in recognition.names[:5]
    ]
    # 文件名只是这份文件的标签，可能给错；判断「文件里混了别人的证件」只认从证件上读到的姓名
    clues.append((hints.name, "文件名里的姓名", False))
    for clue, source, from_document in clues:
        if not clue:
            continue
        name_clue = str(clue)
        hits = roster.by_name.get(name_clue, [])
        if len(hits) == 1 and hits[0].id not in {hit.id for hit, _, _ in name_hits}:
            name_hits.append((hits[0], f"{source}「{name_clue}」", from_document))
        elif len(hits) > 1 and not candidates:
            candidates = hits
            ambiguous_reason = f"员工档案里有 {len(hits)} 位叫「{name_clue}」的员工，请选择是哪一位"

    id_card = recognition.id_card
    problem = _mixed_person_problem(recognition)
    if id_card is not None and id_card.number is not None:
        id_hits = roster.by_id_card.get(id_card.number, [])
        if len(id_hits) == 1:
            employee = id_hits[0]
            notes: list[str] = []
            if id_card.name and id_card.name != employee.name:
                notes.append(
                    f"身份证上的姓名读作「{id_card.name}」，和档案里的不同"
                    "（生僻字可能读错），已按身份证号归属",
                )
            # 证件上还读到了另一位员工的姓名：这份文件里混了别人的证件，不能整份归给身份证本人
            other_names = [
                clue for hit, clue, from_document in name_hits
                if from_document and hit.id != employee.id
            ]
            if problem is None and other_names:
                return Attribution(
                    STATUS_CONFLICT, MATCH_ID_CARD, employee, [],
                    f"文件里还有另一位员工的证件（{other_names[0]}），"
                    "可能混了两个人的证件，请确认归属",
                    notes,
                )
            if problem is not None:
                return Attribution(STATUS_CONFLICT, MATCH_ID_CARD, employee, [], problem, notes)
            return Attribution(STATUS_OK, MATCH_ID_CARD, employee, [], None, notes)
        if len(id_hits) > 1:
            return Attribution(
                STATUS_AMBIGUOUS, None, None, id_hits,
                "员工档案里有多个人登记着这个身份证号，请选择是哪一位",
            )
        # 身份证号在档案里没有：退到姓名，但姓名对上的人档案里登记着另一个号码就不能自动归属
        if name_hits:
            employee, clue, _from_document = name_hits[0]
            if employee.id_card:
                return Attribution(
                    STATUS_CONFLICT, None, employee, [],
                    f"身份证号{cert_service.mask_certificate_no(id_card.number)}在员工档案里没有，"
                    f"{clue}对上了这位员工，但档案里登记的身份证号和证件上的不一样，请确认是哪一位",
                )
            if len(name_hits) > 1 or problem is not None:
                return Attribution(
                    STATUS_CONFLICT, None, employee, [],
                    problem or "一份文件里的证件对上了两位员工，可能混了两个人的证件，请确认归属",
                )
            return Attribution(
                STATUS_OK, _kind_of(clue), employee, [], None,
                [f"身份证号在员工档案里没有登记，按{clue}对上"],
            )
        return _by_filename_number(roster, hints) or Attribution(
            STATUS_UNMATCHED, None, None, [],
            "身份证号在员工档案里没有对上：可能是新入职、花名册还没同步，请核对后手工选择员工",
        )

    # 没有可用的身份证号：只认姓名 / 文件名
    if len(name_hits) > 1 or problem is not None:
        return Attribution(
            STATUS_CONFLICT, None, name_hits[0][0] if name_hits else None, [],
            problem or "一份文件里的证件对上了两位员工，可能混了两个人的证件，请确认归属",
        )
    if name_hits:
        employee, clue, _from_document = name_hits[0]
        reason = (
            "文件里的身份证号没有读准，没有拿它对人" if id_card is not None
            else "证件上没有身份证号"
        )
        return Attribution(
            STATUS_OK, _kind_of(clue), employee, [], None, [f"{reason}，按{clue}对上"],
        )
    if candidates:
        return Attribution(STATUS_AMBIGUOUS, None, None, candidates, ambiguous_reason)
    by_number = _by_filename_number(roster, hints)
    if by_number is not None:
        return by_number
    if not recognition.names and not hints.name:
        return Attribution(
            STATUS_UNMATCHED, None, None, [], "没识别出持证人姓名，也没有对上员工，请手工选择员工",
        )
    return Attribution(STATUS_UNMATCHED, None, None, [], "姓名在员工档案里没有对上，请手工选择员工")


def _kind_of(clue: str) -> str:
    return MATCH_NAME if clue.startswith("证件上的姓名") else MATCH_FILENAME


def _by_filename_number(roster: RosterIndex, hints: FilenameHints) -> Attribution | None:
    entry = roster.by_number.get(hints.number) if hints.number else None
    if entry is None:
        return None
    return Attribution(
        STATUS_OK, MATCH_FILENAME, entry, [], None, [f"按文件名里的工号「{hints.number}」对上"],
    )


# ═══════════════════════════════════════════════════════════════
# 识别 → 确认页的行
# ═══════════════════════════════════════════════════════════════


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value else None


def _pending_label(document: scan.ScannedDocument, label: str, several: bool) -> str:
    """「待补」里的字段名：同一类别里有几张证件时说明是哪一张的（毕业证编号 / 学位证编号）。"""
    if not several:
        return label
    if label == "证书编号":
        return DOC_LABELS[document.doc_type].removesuffix("书") + "编号"  # 毕业证书 → 毕业证编号
    return f"{DOC_LABELS[document.doc_type]}的{label}"


def _document_fields(documents: list[scan.ScannedDocument], category: str) -> dict[str, Any]:
    """同一类别下的一张或几张证件 → 这一行登记的要素。

    毕业证和学位证同属「学历证」类别：证书编号记毕业证的，学位、学位证编号写进备注。
    """
    names: list[str] = []
    for document in documents:
        label = (
            document.certificate_name or DOC_LABELS[document.doc_type]
            if document.doc_type in (scan.DOC_PROFESSIONAL, scan.DOC_SPECIAL_OPERATION, scan.DOC_HEALTH)
            else DOC_LABELS[document.doc_type]
        )
        if label not in names:
            names.append(label)
    remarks: list[str] = []
    for document in documents:
        if document.doc_type == scan.DOC_DEGREE:
            details = [
                f"学位：{document.degree}" if document.degree else None,
                f"学位证编号：{document.certificate_no}" if document.certificate_no else None,
            ]
        else:
            details = [
                f"学校：{document.school}" if document.school else None,
                f"专业：{document.major}" if document.major else None,
                f"学历层次：{document.education_level}" if document.education_level else None,
            ]
        remarks.extend(detail for detail in details if detail)
    numbered = next((d for d in documents if d.certificate_no), None)
    # 同一类别里有几张证件时，待补的字段要说明是哪一张的
    several = len(documents) > 1
    return {
        "certificate_name": "、".join(names),
        "certificate_no": numbered.certificate_no if numbered else None,
        "issue_date": _iso(next((d.issue_date for d in documents if d.issue_date), None)),
        "expiry_date": None if category in _LIFETIME_CATEGORIES
        else _iso(next((d.expiry_date for d in documents if d.expiry_date), None)),
        "is_permanent": category in _LIFETIME_CATEGORIES or any(d.is_permanent for d in documents),
        "remark": "；".join(dict.fromkeys(remarks))[:_REMARK_MAX] or None,
        "pending": sorted({
            _pending_label(d, label, several) for d in documents for label in d.unconfirmed
        }),
    }


def row_pages(recognition: scan.ScanRecognition) -> dict[str, list[int]]:
    """每个类别的记录该存扫描件的哪几页（页码从 1 起）。

    证件在哪一页，那一页就归它所在类别的记录。没被任何证件认领的页（空白页、多页证件的
    后半张、没认出来的页）归给前一张证件的类别，最前面的归第一张——一页都不丢。
    同一页上既有身份证又有别的证件时，这一页两个类别都存。
    """
    claims: dict[int, list[str]] = {}
    for page_no in (recognition.id_card.pages if recognition.id_card else []):
        claims.setdefault(page_no, []).append(EmployeeCertificate.CATEGORY_ID_CARD)
    for document in recognition.documents:
        categories = claims.setdefault(document.page_no, [])
        if DOC_CATEGORY[document.doc_type] not in categories:
            categories.append(DOC_CATEGORY[document.doc_type])
    if not claims:
        return {}

    result: dict[str, set[int]] = defaultdict(set)
    first = min(claims)
    current = claims[first][0]
    for page_no in range(1, recognition.page_count + 1):
        if page_no in claims:
            current = claims[page_no][0]
        result[current].add(page_no)
        for category in claims.get(page_no, []):
            result[category].add(page_no)
    return {category: sorted(pages) for category, pages in result.items()}


def build_rows(
    staged: StagedFile, recognition: scan.ScanRecognition, attribution: Attribution,
) -> list[dict[str, Any]]:
    """一份文件的识别与归属结论 → 确认页的行（每个证件类别一行，各记自己该存的页码）。"""
    all_pages = list(range(1, recognition.page_count + 1))
    pages_of = row_pages(recognition)
    base = {
        "key": staged.key,
        "filename": staged.filename,
        "page_count": staged.page_count,
        "status": attribution.status,
        "error": attribution.error,
        "notes": list(attribution.notes),
        "match_kind": attribution.match_kind,
        "name_hint": recognition.names[0] if recognition.names else None,
        "employee": _brief(attribution.employee) if attribution.employee else None,
        "candidates": [_brief(c) for c in attribution.candidates[:MAX_OPTIONS]],
        "storage_key": staged.storage_key,
        "content_type": staged.content_type,
        "size": staged.size,
        "replaces": None,
    }

    rows: list[dict[str, Any]] = []
    id_card = recognition.id_card
    if id_card is not None:
        pending = ["身份证号"] if id_card.number is None else []
        if not pending and not id_card.is_permanent and (
            id_card.issue_date is None or id_card.expiry_date is None
        ):
            pending.append("有效期限")
        rows.append(base | {
            "row_id": f"{staged.key}-id_card",
            "notes": [*attribution.notes, *recognition.warnings],
            "category": EmployeeCertificate.CATEGORY_ID_CARD,
            "category_matched": True,
            "certificate_name": "居民身份证",
            "certificate_no": id_card.number,
            "issue_date": _iso(id_card.issue_date),
            "expiry_date": _iso(id_card.expiry_date),
            "is_permanent": id_card.is_permanent,
            "remark": None,
            "pending": pending,
            "pages": pages_of.get(EmployeeCertificate.CATEGORY_ID_CARD, all_pages),
        })

    by_category: dict[str, list[scan.ScannedDocument]] = {}
    for document in recognition.documents:
        by_category.setdefault(DOC_CATEGORY[document.doc_type], []).append(document)
    for category, documents in by_category.items():
        rows.append(base | {
            "row_id": f"{staged.key}-{category}",
            "category": category,
            # 认不出的证件归「其他」，等人改类别
            "category_matched": any(d.doc_type != scan.DOC_OTHER for d in documents),
            "pages": pages_of.get(category, all_pages),
        } | _document_fields(documents, category))

    if not rows:
        rows.append(base | {
            "row_id": f"{staged.key}-other",
            "category": EmployeeCertificate.CATEGORY_OTHER,
            "category_matched": False,
            "certificate_name": None, "certificate_no": None,
            "issue_date": None, "expiry_date": None, "is_permanent": False,
            "remark": None, "pending": [],
            "pages": all_pages,
            "status": STATUS_UNRELIABLE,
            "error": "没有识别出证件内容，请打开文件确认后手工选择员工和类别",
        })
    return rows


async def _mark_replacements(session: AsyncSession, rows: list[dict[str, Any]]) -> None:
    """已有当前版本的「员工×类别」标出换证提示。"""
    matched = [row for row in rows if row["employee"]]
    pairs = {(UUID(row["employee"]["id"]), row["category"]) for row in matched}
    if not pairs:
        return
    currents = (await session.execute(
        select(EmployeeCertificate).where(
            EmployeeCertificate.employee_id.in_({pair[0] for pair in pairs}),
            EmployeeCertificate.category.in_({pair[1] for pair in pairs}),
            EmployeeCertificate.is_current.is_(True),
            EmployeeCertificate.is_deleted.is_(False),
        )
    )).scalars().all()
    existing = {(cert.employee_id, cert.category): cert for cert in currents}
    for row in matched:
        cert = existing.get((UUID(row["employee"]["id"]), row["category"]))
        if cert is not None:
            row["replaces"] = {
                "version_no": cert.version_no,
                "expiry_date": _iso(cert.expiry_date),
                "is_permanent": cert.is_permanent,
            }


async def recognize_staged(
    session: AsyncSession, ctx: HrAccessContext, *, key: str, storage_key: str, filename: str,
) -> dict[str, Any]:
    """一份暂存文件 → 识别 + 对人 → 确认页的行。

    识别没做成（AI 超时、没配置）返回 status=failed 和一句原因，文件仍在暂存区，可以重试。
    """
    try:
        data = await read_staged(storage_key)
        ext = storage_key.rsplit(".", 1)[-1].lower()
        staged = StagedFile(
            key=key, storage_key=storage_key, filename=filename, size=len(data),
            page_count=scan.scan_page_count(data, ext),
            content_type=cert_service._ALLOWED_EXTENSIONS.get(f".{ext}", "application/octet-stream"),
        )
        async with scan.ai_client() as client:
            recognition = await scan.recognize_scan(client, data=data, ext=ext, filename=filename)
    except (RecognitionError, ValueError, AppException) as exc:
        return {"key": key, "status": "failed", "rows": [], "error": _error_text(exc)}
    except Exception:  # noqa: BLE001 — 单份出意外只让这一份转人工，不影响同批其它文件
        logger.exception("证件批量导入：识别出错: %s", filename)
        return {"key": key, "status": "failed", "rows": [], "error": "识别时出错，请重试"}

    roster = await load_roster(session, ctx)
    hints = filename_hints(filename, set(roster.by_number))
    attribution = attribute(recognition=recognition, roster=roster, hints=hints)
    rows = build_rows(staged, recognition, attribution)
    await _mark_replacements(session, rows)
    return staged_dict(staged) | {"status": "recognized", "error": None, "rows": rows}


# ═══════════════════════════════════════════════════════════════
# 提交
# ═══════════════════════════════════════════════════════════════


class BatchImportCommitRow(BaseModel):
    storage_key: str
    filename: str
    employee_id: UUID
    category: str
    certificate_name: str | None = Field(None, max_length=128)
    certificate_no: str | None = Field(None, max_length=64)
    issue_date: date | None = None
    expiry_date: date | None = None
    is_permanent: bool = False
    remark: str | None = Field(None, max_length=512)
    # 这一行该存扫描件的哪几页（识别时给出的，确认页原样带回）；不带就存整个文件
    pages: list[int] = Field(default_factory=list, max_length=scan.MAX_PAGES)


class BatchImportCommitPayload(BaseModel):
    rows: list[BatchImportCommitRow]


class StagedKeysPayload(BaseModel):
    storage_keys: list[str] = Field(max_length=MAX_BATCH_FILES)


class RecognizePayload(BaseModel):
    key: str = Field(max_length=64)
    storage_key: str = Field(max_length=256)
    filename: str = Field(max_length=255)


async def _file_for_row(data: bytes, row: BatchImportCommitRow) -> bytes:
    """这一行该存的文件：PDF 只留这个类别所在的页。图片拆不了、没带页码、拆页出错时存整份。"""
    if not row.pages or not data.startswith(b"%PDF-"):
        return data
    try:
        return await asyncio.to_thread(scan.pages_only, data, [page for page in row.pages if page >= 1])
    except Exception:  # noqa: BLE001 — 拆页失败不让这一行导入失败，退回存整份
        logger.warning("证件批量导入：按页拆分失败，改存整份: %s", row.filename, exc_info=True)
        return data


async def commit_import(
    session: AsyncSession, ctx: HrAccessContext,
    rows: list[BatchImportCommitRow],
) -> dict[str, Any]:
    """按确认行归档。逐行 SAVEPOINT：一行失败只回滚这一行，不影响其它行。

    同批同「员工×类别」只收一个文件；一份文件拆出的多行共用暂存件，这一份的行全部导入
    成功后才清暂存，失败的行重试时还要用。
    """
    if not rows:
        raise ValueError("没有可导入的行")

    employees = {e.id: e for e in (await session.execute(
        select(Employee).where(
            Employee.id.in_({r.employee_id for r in rows}),
            Employee.is_deleted.is_(False),
        )
    )).scalars()}

    results: list[dict[str, Any]] = []
    imported = 0
    seen_pairs: dict[tuple[UUID, str], str] = {}
    used_keys: set[str] = set()
    failed_keys: set[str] = set()

    for r in rows:
        result: dict[str, Any] = {
            "filename": r.filename, "employee_name": None,
            "category_label": (EmployeeCertificate.CATEGORY_LABELS.get(r.category, r.category)),
            "version_no": None, "ok": False, "error": None,
        }
        used_keys.add(r.storage_key)
        employee = employees.get(r.employee_id)
        try:
            if employee is None:
                raise ValueError("员工不存在（或不在数据范围内）")
            ctx.ensure_can_access_employee(employee)
            await ctx.ensure_person_visible(session, employee.employee_number)
            result["employee_name"] = employee.name

            pair = (r.employee_id, r.category)
            if pair in seen_pairs:
                raise ValueError(f"与「{seen_pairs[pair]}」同员工同类别，一次导入每类别仅一个文件")
            seen_pairs[pair] = r.filename

            data = await read_staged(r.storage_key)
            file_bytes = await _file_for_row(data, r)
            async with session.begin_nested():
                cert = await cert_service.create_certificate_version(
                    session, employee=employee, category=r.category,
                    file_bytes=file_bytes, filename=r.filename,
                    certificate_name=r.certificate_name, certificate_no=r.certificate_no,
                    issue_date=r.issue_date, expiry_date=r.expiry_date,
                    is_permanent=r.is_permanent, remark=r.remark,
                )
                await cert_service._audit(
                    session, ctx, "certificate_upload", cert, employee,
                    new_value={"version_no": cert.version_no, "filename": cert.filename,
                               "batch_import": True},
                )
        except (AppException, ValueError) as exc:
            failed_keys.add(r.storage_key)
            results.append(result | {"error": _error_text(exc)})
            continue
        except Exception:  # noqa: BLE001 — 意外（唯一约束冲突、读暂存文件失败）只让这一行失败，不拖垮整批
            failed_keys.add(r.storage_key)
            logger.exception("证件批量导入：这一行导入出错: %s", r.filename)
            results.append(result | {"error": "导入这一行时出错，请重试或到员工证件档案里单独上传"})
            continue

        results.append(result | {"ok": True, "version_no": cert.version_no})
        imported += 1

    await session.commit()
    for storage_key in used_keys - failed_keys:
        cleanup_object(cert_service.MODULE, storage_key)  # 暂存搬正式后清掉
    return {
        "results": results,
        "summary": {"imported": imported, "failed": len(rows) - imported},
    }
