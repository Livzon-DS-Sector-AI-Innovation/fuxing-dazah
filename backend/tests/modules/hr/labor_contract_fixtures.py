"""劳动合同测试共用的夹具：员工 / 合同行构造、扫描件字节、ZIP 打包、假的 AI 客户端。

测试跑在共享本地库的事务里（HR conftest 把 commit 换成 flush，结束统一回滚）；
扫描件落到本地对象存储的文件不随事务回滚，用例在 finally 里用 cleanup 物理清理。
"""

import io
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import pymupdf
import pymupdf.mupdf as mupdf_binding
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import file_storage
from app.core import storage as object_storage
from app.core.file_storage import cleanup_object
from app.modules.hr.labor_contract import archive_service, service
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.models import ContractArchiveVersion, LaborContract
from app.modules.hr.models import Employee

# 能过文件头校验的最小 PNG / PDF / JPEG
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
API = "/api/v1/hr"


def number() -> str:
    return str(100000 + uuid4().int % 899999)


def person_name() -> str:
    return f"档{uuid4().hex[:4]}"


def fake_id_card(seed: int | None = None) -> str:
    """造一个校验位正确的 18 位身份证号（前 6 位用测试专用段，不会撞上真人）。"""
    base = f"990101199001{seed if seed is not None else uuid4().int % 10**5:05d}"
    for check in "0123456789X":
        candidate = base + check
        total = sum(
            int(char) * weight
            for char, weight in zip(candidate[:17], (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2), strict=True)
        )
        if "10X98765432"[total % 11] == check:
            return candidate
    raise AssertionError("总能找到一个校验位")


async def employee(
    db: AsyncSession, *, department: str = "人力资源部", status: str = "在职",
    name: str | None = None, employee_number: str | None = None,
    hire_date: date | None = None, id_card: str | None = None,
) -> Employee:
    row = Employee(
        employee_number=employee_number or number(), name=name or person_name(),
        department=department, position="专员", status=status,
        hire_date=hire_date or date.today(), id_card=id_card,
    )
    db.add(row)
    await db.flush()
    return row


async def contract(
    db: AsyncSession, owner: Employee, *, seq_no: int = 1,
    start_date: date | None = None, end_date: date | None = None,
    days: int = 400, open_ended: bool = False,
) -> LaborContract:
    """造一份合同。不说起止日期时是「今天前 400 天起、3 年期」；open_ended 是无固定期限。"""
    start = start_date or (date.today() - timedelta(days=days))
    if open_ended:
        end = None
    else:
        end = end_date if end_date is not None else start + timedelta(days=365 * 3)
    term_type, term_years = service.term_from_dates(start, end)
    row = LaborContract(
        employee_number=owner.employee_number, name=owner.name,
        department=owner.department, position=owner.position,
        seq_no=seq_no, term_type=term_type, term_years=term_years,
        start_date=start, end_date=end,
    )
    db.add(row)
    await db.flush()
    return row


def prune_empty_archive_dirs() -> None:
    """本地回退存储删完文件会留下空目录，顺手移除（MinIO 没有目录概念）。"""
    if object_storage.is_enabled():
        return
    root = file_storage.local_root(archive_service.MODULE) / "contracts"
    dirs = sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True)
    for path in dirs:
        if not any(path.iterdir()):
            path.rmdir()


async def cleanup(
    db: AsyncSession, contract_ids: Sequence[UUID | None] = (), keys: Sequence[str] = (),
) -> None:
    """物理删除测试写进本地对象存储的文件（DB 行随事务回滚，文件不会）。"""
    ids = [i for i in contract_ids if i]
    stored = (await db.execute(
        select(ContractArchiveVersion.storage_key).where(
            ContractArchiveVersion.contract_id.in_(ids)
        )
    )).scalars().all() if ids else []
    for key in [*stored, *keys]:
        cleanup_object(archive_service.MODULE, key)
    prune_empty_archive_dirs()


async def rows_of(db: AsyncSession, employee_number: str) -> list[LaborContract]:
    return await repo.list_by_employee(db, employee_number)


def make_scan(pages: int = 5) -> bytes:
    """扫描件形态的 PDF：每页只有一张图、没有文字层（真实的合同扫描件就是这样）。"""
    # pymupdf 的公开 API 没有类型标注（同 contract_recognize.py 的调用点）
    doc = pymupdf.open()  # type: ignore[no-untyped-call]
    for _ in range(pages):
        page = doc.new_page()
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), 0)  # type: ignore[no-untyped-call]
        pixmap.clear_with(200)  # type: ignore[no-untyped-call]
        page.insert_image(page.rect, pixmap=pixmap)  # type: ignore[no-untyped-call]
    buffer = io.BytesIO()
    doc.save(buffer)  # type: ignore[no-untyped-call]
    doc.close()  # type: ignore[no-untyped-call]
    return buffer.getvalue()


def encrypted_scan() -> bytes:
    """设了打开密码的扫描件。"""
    doc = pymupdf.open(stream=make_scan(pages=1), filetype="pdf")  # type: ignore[no-untyped-call]
    buffer = io.BytesIO()
    # PDF_ENCRYPT_AES_256 只挂在运行时的模块命名空间里，静态看不到；常量取子模块里的同名值
    encryption = mupdf_binding.PDF_ENCRYPT_AES_256
    doc.save(buffer, encryption=encryption, owner_pw="owner-pw", user_pw="user-pw")  # type: ignore[no-untyped-call]
    doc.close()  # type: ignore[no-untyped-call]
    return buffer.getvalue()


@asynccontextmanager
async def fake_ai_client() -> AsyncIterator[Any]:
    """替代 DeepSeek 客户端：识别函数另行打桩，测试不触达真实接口。"""
    yield object()
