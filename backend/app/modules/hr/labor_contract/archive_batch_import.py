"""存量劳动合同批量导入：逐份上传扫描件 → AI 识别并对上员工 → 核对 → 推算签订次数 → 落库挂接。

合同表只是电子档案，存量电子档（第一次签订的、续签的）一次性导入。识别与对人见
import_review.py，这里管文件与落库：
- stage_scan：校验一份 PDF 扫描件并存进暂存区（contracts/_batch/<日期>/<文件>/）；
- discard_staged：核对页里移除的文件从暂存区删掉；
- page_image：核对页预览用的整页图；
- commit：按核对页确认的行建合同并挂扫描件（版本规则同单个上传）；系统里已有同一份
  合同（同工号、同起始日）的只挂扫描件。

一份合同一个 PDF（多页合并成一个）。文件名里写了姓名或工号的拿来当对人的线索
（12李慕白劳动合同.pdf、111003118_张三.pdf、张三-111003118.pdf 等，分隔符随意）。
"""

import asyncio
import logging
import re
import uuid as uuid_mod
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.file_storage import (
    cleanup_object,
    delete_object,
    is_safe_key,
    read_object,
    store_object,
    validate_upload,
)
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.labor_contract import archive_service, contract_recognize, service
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.models import ContractArchiveVersion, LaborContract

logger = logging.getLogger(__name__)

STAGING_PREFIX = "contracts/_batch/"
STAGING_MAX_AGE_DAYS = 7  # 上传后这么久仍未提交的暂存文件清掉
MAX_BATCH_FILES = 200
# 当天是否已清过暂存区：清理要列举整个暂存前缀（MinIO 上是一次网络列举），
# 不能每传一份文件就做一次；进程内按天做一次就够（超期判定本来按天）。
_cleaned_on: date | None = None
MAX_PAGES = contract_recognize.MAX_PAGES
# 批量导入只收 PDF（一份合同的多页合成一个文件）；图片、Word 都不收
_PDF_ONLY = {".pdf": "application/pdf"}

_DIGIT_TOKEN = re.compile(r"\d{4,}")
# 文件名里姓名以外的部分：合同字样、次数字样（阿拉伯或汉字数字）、数字、非汉字字符
_NON_NAME = re.compile(
    r"劳动合同书|劳动合同|续签|续订|续期|合同|扫描件|扫描"
    r"|第\s*[0-9一二三四五六七八九十壹贰叁肆伍陆柒捌玖]{1,3}\s*次|\d+|[^\u4e00-\u9fff]+"
)


# ═══════════════════════════════════════════════════════════════
# 文件名线索
# ═══════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class FilenameHints:
    name: str | None  # 文件名里像是姓名的 2~4 个汉字
    employee_number: str | None  # 命中已知工号的数字段


def filename_hints(filename: str, known_numbers: set[str]) -> FilenameHints:
    """文件名 → 对人的线索。工号取命中已知工号的数字段（日期段自然排除）；
    姓名取去掉合同字样、次数字样、数字后剩下的 2~4 个汉字。"""
    stem = PurePosixPath(filename.replace("\\", "/")).name.rsplit(".", 1)[0]
    number = next((tok for tok in _DIGIT_TOKEN.findall(stem) if tok in known_numbers), None)
    name = _NON_NAME.sub("", stem)
    return FilenameHints(
        name=name if 2 <= len(name) <= 4 else None,
        employee_number=number,
    )


# ═══════════════════════════════════════════════════════════════
# 上传入暂存
# ═══════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class StagedScan:
    key: str  # 核对页用的行标识
    storage_key: str
    filename: str
    size: int
    page_count: int


def staged_dict(staged: StagedScan) -> dict[str, Any]:
    return asdict(staged)


def stage_scan(filename: str | None, data: bytes) -> StagedScan:
    """校验一份 PDF 扫描件并存进暂存区；不识别、不落库。

    只收能打开、没设密码、页数合理的 PDF：读不了的在这里就挡回去，不让它进了核对页
    才发现预览不出来。
    """
    cleanup_staging_once()

    safe_name, _, mime = validate_upload(
        filename, data, allowed=_PDF_ONLY, max_size=archive_service.MAX_SIZE,
        kind_label="PDF 扫描件", default_name="contract",
    )
    try:
        doc = contract_recognize.open_pdf(data)
    except contract_recognize.RecognitionError as exc:
        raise AppException(status_code=422, message=str(exc)) from exc
    try:
        page_count = doc.page_count
    finally:
        doc.close()
    if page_count > MAX_PAGES:
        raise AppException(status_code=422, message=f"PDF 不能超过 {MAX_PAGES} 页")

    # 暂存路径带日期段：按日期段清理超期未提交的暂存文件
    key = f"{date.today():%Y%m%d}/{uuid_mod.uuid4().hex}"
    storage_key = f"{STAGING_PREFIX}{key}.pdf"
    store_object(archive_service.MODULE, storage_key, data, mime)
    return StagedScan(
        key=key, storage_key=storage_key, filename=safe_name,
        size=len(data), page_count=page_count,
    )


def discard_staged(storage_keys: Iterable[str]) -> int:
    """核对页里移除的文件从暂存区删掉（键不合法的忽略）。返回删掉的个数。"""
    removed = 0
    for storage_key in storage_keys:
        if is_safe_key(storage_key) and storage_key.startswith(STAGING_PREFIX):
            delete_object(archive_service.MODULE, storage_key)
            removed += 1
    return removed


async def page_image(storage_key: str, page_no: int, *, dpi: int) -> bytes:
    """暂存扫描件某一页的整页图（核对页预览）。"""
    data = await read_staged(storage_key)
    return await asyncio.to_thread(contract_recognize.page_image, data, page_no, dpi=dpi)


async def crop_image(
    storage_key: str, page_no: int, rect: contract_recognize.Rect,
) -> bytes:
    """暂存扫描件某一页上一块区域的放大图：识别时读的是哪一块，核对页就放大哪一块给人比对。"""
    data = await read_staged(storage_key)
    doc = contract_recognize.open_pdf(data)
    try:
        if not 1 <= page_no <= doc.page_count:
            raise ValueError("页码超出范围")
        return await asyncio.to_thread(
            contract_recognize.render_region, doc[page_no - 1], rect,
            dpi=contract_recognize.CROP_DPI,
        )
    finally:
        doc.close()


async def read_staged(storage_key: str) -> bytes:
    """读暂存文件；键不合法或文件已失效时抛 ValueError。"""
    if not is_safe_key(storage_key) or not storage_key.startswith(STAGING_PREFIX):
        raise ValueError("附件暂存键不合法，请重新上传")
    staged = read_object(archive_service.MODULE, storage_key)
    if staged is None:
        raise ValueError("暂存的文件已失效，请重新上传")
    return staged[0]


# ═══════════════════════════════════════════════════════════════
# 核对页补选
# ═══════════════════════════════════════════════════════════════

async def search_options(db: AsyncSession, keyword: str | None) -> list[dict[str, Any]]:
    """按姓名 / 工号搜在职员工，供核对页给没对上的文件手工选人。"""
    return [
        employee_brief(employee) for employee in await repo.search_employees(db, keyword or "")
    ]


def employee_brief(employee: Any) -> dict[str, Any]:
    return {
        "employee_number": employee.employee_number,
        "name": employee.name,
        "department": employee.department,
        "position": employee.position,
        "hire_date": employee.hire_date.isoformat() if employee.hire_date else None,
    }


# ═══════════════════════════════════════════════════════════════
# 暂存区清理
# ═══════════════════════════════════════════════════════════════

def cleanup_staging_once(*, today: date | None = None) -> int:
    """每天清一次超期暂存文件（一天内多次上传只清第一次）；失败只记日志，不挡导入。"""
    global _cleaned_on
    day = today or date.today()
    if _cleaned_on == day:
        return 0
    _cleaned_on = day
    try:
        return cleanup_stale_staging(today=day)
    except Exception:  # noqa: BLE001 — 清旧暂存失败不应挡住这次导入
        logger.warning("合同批量导入：清理超期暂存文件失败", exc_info=True)
        return 0


def cleanup_stale_staging(*, today: date | None = None) -> int:
    """清理超期未提交的暂存文件（核对页关掉、被放弃的行留下的孤儿对象）。返回清理数量。

    暂存路径 contracts/_batch/<YYYYMMDD>/<批次>/…，按日期段判断是否超过
    STAGING_MAX_AGE_DAYS；MinIO 与本地目录回退两种存储都适用。
    """
    from app.core import storage as object_storage
    from app.core.file_storage import delete_object, local_root

    today = today or date.today()
    cutoff = (today - timedelta(days=STAGING_MAX_AGE_DAYS)).strftime("%Y%m%d")
    if object_storage.is_enabled():
        keys = object_storage.list_objects(
            archive_service.MODULE, STAGING_PREFIX, recursive=True,
        )
    else:
        root = local_root(archive_service.MODULE) / STAGING_PREFIX
        keys = [str(p.relative_to(local_root(archive_service.MODULE))) for p in root.rglob("*") if p.is_file()]
    removed = 0
    for key in keys:
        parts = key.removeprefix(STAGING_PREFIX).split("/", 1)
        if len(parts) == 2 and parts[0].isdigit() and parts[0] < cutoff:
            delete_object(archive_service.MODULE, key)
            removed += 1
    if removed and not object_storage.is_enabled():
        # 本地回退：删完文件顺手移除空目录
        root = local_root(archive_service.MODULE) / STAGING_PREFIX
        for path in sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
            if not any(path.iterdir()):
                path.rmdir()
    return removed


# ═══════════════════════════════════════════════════════════════
# 提交
# ═══════════════════════════════════════════════════════════════

class ArchiveImportCommitRow(BaseModel):
    key: str
    storage_key: str
    filename: str
    employee_number: str
    start_date: date
    end_date: date | None = None
    sign_date: date | None = None
    seq_no: int = Field(..., ge=1)
    # 系统里已有同一份合同（同工号、同起始日）时传它的 ID：只挂扫描件，不再建合同
    existing_contract_id: str | None = None


class ArchiveImportCommitPayload(BaseModel):
    rows: list[ArchiveImportCommitRow]


async def commit_import(
    db: AsyncSession, ctx: HrAccessContext, rows: list[ArchiveImportCommitRow],
) -> dict[str, Any]:
    """按核对页确认的行落库：建合同并挂扫描件，或只给已有合同挂扫描件。

    逐行 SAVEPOINT：一行失败只回滚这一行（建了合同却挂不上扫描件的半截行不会留下），
    不影响其它行。
    """
    from app.platform.audit.service import record_audit_log

    if not rows:
        raise ValueError("没有可导入的行")

    results: list[dict[str, Any]] = []
    imported = 0
    seen_contracts: dict[str, str] = {}
    for r in rows:
        result: dict[str, Any] = {
            "key": r.key, "filename": r.filename, "employee_name": None, "seq_label": None,
            "version_no": None, "ok": False, "error": None,
        }
        version_no: int | None = None
        try:
            async with db.begin_nested():
                if r.existing_contract_id is not None:
                    contract = await repo.get(db, UUID(r.existing_contract_id))
                    if contract is None or contract.employee_number != r.employee_number:
                        raise ValueError("系统里找不到这份已有合同，请刷新后重新核对")
                else:
                    contract = await service.create_contract(
                        db, employee_number=r.employee_number, start_date=r.start_date,
                        end_date=r.end_date, sign_date=r.sign_date, seq_no=r.seq_no,
                        user_id=ctx.user.id, origin=LaborContract.ORIGIN_IMPORT,
                    )
                result["employee_name"] = contract.name
                result["seq_label"] = contract.seq_label
                if str(contract.id) in seen_contracts:
                    raise ValueError(
                        f"与「{seen_contracts[str(contract.id)]}」是同一份合同，每份合同只能挂一个文件"
                    )
                seen_contracts[str(contract.id)] = r.filename

                data = await read_staged(r.storage_key)
                # 已有扫描件的合同：导入即替换当前件，按换传规则写明原因（旧件保留为历史归档）
                reason = (
                    f"批量导入替换：{r.filename}"
                    if contract.archive_status == LaborContract.ARCHIVE_ARCHIVED else None
                )
                version = await archive_service.create_archive_version(
                    db, contract=contract, file_bytes=data, filename=r.filename,
                    user=ctx.user, source=ContractArchiveVersion.SOURCE_BATCH, reason=reason,
                )
                await record_audit_log(
                    db, action="hr.contract.archive_upload", user=ctx.user,
                    resource_type=archive_service.RESOURCE_TYPE, resource_id=contract.id,
                    new_value={"version_no": version.version_no, "filename": version.file_name,
                               "batch_import": True},
                )
                version_no = version.version_no
        except (AppException, ValueError) as e:
            results.append(result | {
                "error": e.message if isinstance(e, AppException) else str(e),
            })
            continue
        except Exception:  # noqa: BLE001 — 单行出意外（存储抖动、约束冲突）只让这一行失败
            logger.exception("合同批量导入单行失败: %s", r.filename)
            results.append(result | {"error": "导入这一行时出错，请重试；仍失败请逐份录入合同"})
            continue

        cleanup_object(archive_service.MODULE, r.storage_key)  # 暂存搬正式后清掉
        results.append(result | {"ok": True, "version_no": version_no})
        imported += 1

    return {
        "results": results,
        "summary": {"imported": imported, "failed": len(rows) - imported},
    }
