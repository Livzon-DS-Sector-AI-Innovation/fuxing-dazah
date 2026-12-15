"""转正资料：上传 / 列表 / 原件读取 / 软删。

对象存储与上传校验照搬合同扫描件归档（app/core/file_storage）：
- 类型与上限同合同扫描件、证件：常见图片 + PDF，单个 20MB；展示 / 下载名用上传时的
  原始文件名，存储 key 只用英文安全字符
- 查看 / 下载要求能访问该员工；上传 / 删除仅限 HR（全量数据范围），把关在路由层
- 删除为软删，存储对象保留

SQLAlchemy async 铁律：INSERT flush 返回即可；UPDATE/DELETE 后不直接读 updated_at。
"""

import uuid as uuid_mod
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, ForbiddenException, NotFoundException
from app.core.file_storage import (
    cleanup_object,
    content_disposition,
    inline_media_type,
    read_object,
    store_object,
    validate_upload,
)
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import Employee, RegularizationFile

MODULE = "hr"
RESOURCE_TYPE = "hr_regularization_file"

# 常见图片 + PDF；不列 .bmp——公共校验 magic_matches 不认 BMP，列了也传不上来
ALLOWED_EXTENSIONS: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
}
MAX_SIZE = 20 * 1024 * 1024


def file_dict(row: RegularizationFile) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "employee_id": str(row.employee_id),
        "file_name": row.file_name,
        "content_type": row.content_type,
        "size": row.size,
        "remark": row.remark,
        "uploaded_by_name": row.uploaded_by_name,
        "uploaded_at": row.created_at.isoformat() if row.created_at else None,
    }


def ensure_can_manage(ctx: HrAccessContext) -> None:
    """转正资料的上传 / 删除仅限 HR：全量数据范围。"""
    if not ctx.is_unrestricted:
        raise ForbiddenException("数据范围限制：转正资料的上传与删除仅限 HR（全量数据范围）")


async def list_files(db: AsyncSession, employee_id: UUID) -> list[RegularizationFile]:
    """某位员工的转正资料（新→旧）。"""
    return list((await db.execute(
        select(RegularizationFile).where(
            RegularizationFile.employee_id == employee_id,
            RegularizationFile.is_deleted.is_(False),
        ).order_by(RegularizationFile.created_at.desc())
    )).scalars().all())


async def get_file(db: AsyncSession, employee_id: UUID, file_id: UUID) -> RegularizationFile:
    """取一份转正资料；不存在、已删除或挂在别的员工下都按 404。"""
    row = (await db.execute(
        select(RegularizationFile).where(
            RegularizationFile.id == file_id,
            RegularizationFile.employee_id == employee_id,
            RegularizationFile.is_deleted.is_(False),
        )
    )).scalar_one_or_none()
    if row is None:
        raise NotFoundException("转正资料", str(file_id))
    return row


async def create_file(
    db: AsyncSession, *, employee: Employee, file_bytes: bytes,
    filename: str | None, remark: str | None = None, user: Any = None,
) -> RegularizationFile:
    """校验文件并落库。不 commit 不写审计（由路由层负责）。

    文件校验失败抛 AppException(422)，此时还没写对象；落库失败时清掉已写入的对象。
    """
    safe_name, ext, mime = validate_upload(
        filename, file_bytes,
        allowed=ALLOWED_EXTENSIONS, max_size=MAX_SIZE,
        kind_label="图片/PDF 文件", default_name="regularization",
    )
    # 存储 key 只用英文安全字符（原始文件名放展示名）
    key = f"regularization/{employee.id}/{uuid_mod.uuid4().hex}.{ext}"
    store_object(MODULE, key, file_bytes, mime)
    try:
        row = RegularizationFile(
            employee_id=employee.id,
            storage_key=key,
            file_name=safe_name,
            content_type=mime,
            size=len(file_bytes),
            remark=(remark or "").strip() or None,
            uploaded_by_name=((user.name or "")[:64] or None) if user is not None else None,
            created_by=user.id if user is not None else None,
        )
        db.add(row)
        await db.flush()
    except Exception:
        cleanup_object(MODULE, key)
        raise
    return row


async def delete_file(
    db: AsyncSession, ctx: HrAccessContext, row: RegularizationFile,
) -> None:
    """软删一份转正资料；存储对象保留，不物理清文件。"""
    ensure_can_manage(ctx)
    row.is_deleted = True
    row.updated_by = ctx.user.id
    await db.flush()


async def read_file(
    row: RegularizationFile, *, download: bool = False,
) -> tuple[bytes, dict[str, str]]:
    """读取原件，返回 (bytes, 响应头)。

    只有可安全内联的类型（PDF / 图片）才按 inline 给；其余与下载一样走附件模式。
    """
    obj = read_object(MODULE, row.storage_key)
    if obj is None:
        raise AppException(message="转正资料文件缺失，请联系管理员", status_code=404)
    data, _content_type = obj
    mime = inline_media_type(row.content_type) or "application/octet-stream"
    disposition = "attachment" if download or mime == "application/octet-stream" else "inline"
    return data, {
        "Content-Disposition": content_disposition(disposition, row.file_name),
        "Content-Type": mime,
    }
