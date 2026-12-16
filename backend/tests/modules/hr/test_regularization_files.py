"""转正资料（员工档案页签）：上传 / 列表 / 原件 / 删除 与数据范围 — 业务规则测试。

转正申请与审批都在飞书里办，平台只归档相关文件：存量员工默认为空，HR 可上传、删除，
能访问该员工的人可查看、下载。测试跑在共享本地库的事务里（HR conftest 把 commit 换成
flush，结束统一回滚）；落到对象存储的文件不随事务回滚，每个用例在 finally 里物理清理。
"""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import file_storage
from app.core import storage as object_storage
from app.core.file_storage import cleanup_object, read_object
from app.modules.hr.models import Employee, RegularizationFile
from app.modules.hr.service import regularization as svc
from app.platform.audit.models import AuditLog
from app.platform.identity.models import User
from tests.modules.hr import labor_contract_fixtures as fx

API = fx.API


def _base(employee: Employee) -> str:
    return f"{API}/employees/{employee.id}/regularization-files"


def _prune_empty_dirs() -> None:
    """本地回退存储删完文件会留下空目录，顺手移除（MinIO 没有目录概念）。"""
    if object_storage.is_enabled():
        return
    root: Path = file_storage.local_root(svc.MODULE) / "regularization"
    dirs = sorted((p for p in root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True)
    for path in dirs:
        if not any(path.iterdir()):
            path.rmdir()


async def _cleanup(db: AsyncSession, *employee_ids: UUID) -> None:
    """物理删除测试写进对象存储的文件（DB 行随事务回滚，文件不会）。"""
    keys = (await db.execute(
        select(RegularizationFile.storage_key).where(RegularizationFile.employee_id.in_(employee_ids))
    )).scalars().all()
    for key in keys:
        cleanup_object(svc.MODULE, key)
    _prune_empty_dirs()


def _scoped(scope: str) -> Any:
    """把登录人的数据范围改成指定档位（HR conftest 默认全是 all，受限范围要分别验证）。"""
    return patch(
        "app.platform.permission.repository.PermissionRepository.get_effective_data_scope",
        new_callable=AsyncMock, return_value=scope,
    )


# ─── 上传 / 列表 / 原件 / 删除 ───


async def test_upload_list_content_and_delete(client: AsyncClient, db_session: AsyncSession) -> None:
    """存量员工默认为空 → HR 上传后列表可见、原件可预览下载 → 删除后列表消失（软删、文件保留）；
    再删一次按不存在处理；每一步都留审计。"""
    owner = await fx.employee(db_session)
    base = _base(owner)
    try:
        res = await client.get(base)
        assert res.status_code == 200, res.text
        assert res.json()["data"] == {"files": [], "can_manage": True}

        res = await client.post(
            base,
            files={"file": ("转正申请表.png", fx.PNG, "image/png")},
            data={"remark": "试用期 3 个月"},
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["can_manage"] is True
        [png] = data["files"]
        assert png["file_name"] == "转正申请表.png"
        assert png["size"] == len(fx.PNG) and png["content_type"] == "image/png"
        assert png["remark"] == "试用期 3 个月"
        assert png["uploaded_by_name"] == "HR测试员"
        assert png["uploaded_at"] is not None

        # 存储 key 只用英文安全字符，中文文件名只在展示名里
        stored = await svc.get_file(db_session, owner.id, UUID(png["id"]))
        assert re.fullmatch(r"regularization/[0-9a-f-]{36}/[0-9a-f]{32}\.png", stored.storage_key)
        stored_object = read_object(svc.MODULE, stored.storage_key)
        assert stored_object is not None and stored_object[0] == fx.PNG

        # 同一事务里 now() 相同（生产里两次上传各是一个事务，时间必然不同）：
        # 把先传的那份时间拨早，下面的新旧顺序才可判定
        stored.created_at = datetime.now(UTC) - timedelta(minutes=1)
        await db_session.flush()

        # 再传一份 PDF：列表新→旧
        res = await client.post(base, files={"file": ("审批单.pdf", fx.PDF, "application/pdf")})
        assert res.status_code == 200, res.text
        files = res.json()["data"]["files"]
        assert [f["file_name"] for f in files] == ["审批单.pdf", "转正申请表.png"]
        pdf = files[0]
        res = await client.get(base)
        assert res.json()["data"]["files"] == files

        # 原件：预览内联、下载附件，内容原样返回，文件名按上传时的名字
        res = await client.get(f"{base}/{pdf['id']}/content")
        assert res.status_code == 200 and res.content == fx.PDF
        assert res.headers["content-type"].startswith("application/pdf")
        assert res.headers["content-disposition"].startswith("inline")
        res = await client.get(f"{base}/{pdf['id']}/content?download=true")
        assert res.status_code == 200 and res.content == fx.PDF
        assert res.headers["content-disposition"].startswith("attachment")
        assert "审批单.pdf" in unquote(res.headers["content-disposition"])

        # 删除：软删，列表里消失，存储文件保留
        res = await client.delete(f"{base}/{png['id']}")
        assert res.status_code == 200, res.text
        assert [f["id"] for f in res.json()["data"]["files"]] == [pdf["id"]]
        row = await db_session.get(RegularizationFile, UUID(png["id"]))
        assert row is not None and row.is_deleted is True
        kept = read_object(svc.MODULE, row.storage_key)
        assert kept is not None and kept[0] == fx.PNG

        res = await client.delete(f"{base}/{png['id']}")
        assert res.status_code == 404

        actions = (await db_session.execute(
            select(AuditLog.action).where(
                AuditLog.resource_id == owner.id,
                AuditLog.action.like("hr.regularization.%"),
            )
        )).scalars().all()
        assert sorted(actions) == [
            "hr.regularization.file_delete",
            "hr.regularization.file_download",
            "hr.regularization.file_upload",
            "hr.regularization.file_upload",
            "hr.regularization.file_view",
        ]
    finally:
        await _cleanup(db_session, owner.id)


async def test_upload_rejects_invalid_files(client: AsyncClient, db_session: AsyncSession) -> None:
    """扩展名不支持 / 内容与扩展名不符 / 空文件 / 超过 20MB → 422，且不留任何记录。"""
    owner = await fx.employee(db_session)
    base = _base(owner)
    cases = [
        ("说明.txt", b"plain text", "text/plain"),
        ("图.bmp", b"BM" + b"\x00" * 64, "image/bmp"),  # BMP 不在允许名单
        ("假的.pdf", fx.PNG, "application/pdf"),  # PNG 内容冒充 PDF
        ("空.png", b"", "image/png"),
        ("太大.png", fx.PNG + b"\x00" * svc.MAX_SIZE, "image/png"),
    ]
    try:
        for filename, content, mime in cases:
            res = await client.post(base, files={"file": (filename, content, mime)})
            assert res.status_code == 422, (filename, res.text)
        assert await svc.list_files(db_session, owner.id) == []
    finally:
        await _cleanup(db_session, owner.id)


async def test_missing_storage_file_returns_404(client: AsyncClient, db_session: AsyncSession) -> None:
    """对象存储里的文件丢了（数据库行还在）：原件接口返回 404 并说明原因，不是 500。"""
    owner = await fx.employee(db_session)
    try:
        row = await svc.create_file(
            db_session, employee=owner, file_bytes=fx.PNG, filename="申请表.png",
        )
        cleanup_object(svc.MODULE, row.storage_key)

        res = await client.get(f"{_base(owner)}/{row.id}/content")
        assert res.status_code == 404, res.text
        assert "缺失" in res.json()["message"]
    finally:
        await _cleanup(db_session, owner.id)


async def test_file_only_reachable_under_its_own_employee(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    """资料挂在员工 A 名下：换用员工 B 的路径取原件、删除都按不存在处理，B 的列表里也没有它。"""
    owner = await fx.employee(db_session)
    other = await fx.employee(db_session)
    try:
        res = await client.post(_base(owner), files={"file": ("申请表.png", fx.PNG, "image/png")})
        assert res.status_code == 200, res.text
        [file] = res.json()["data"]["files"]

        res = await client.get(f"{_base(other)}/{file['id']}/content")
        assert res.status_code == 404
        res = await client.delete(f"{_base(other)}/{file['id']}")
        assert res.status_code == 404
        assert (await client.get(_base(other))).json()["data"]["files"] == []
        # 越权删除没有生效：A 的资料原样还在
        assert [f["id"] for f in (await client.get(_base(owner))).json()["data"]["files"]] == [file["id"]]
    finally:
        await _cleanup(db_session, owner.id, other.id)


# ─── 数据范围 ───


async def test_restricted_scope_can_view_but_not_manage(
    client: AsyncClient, db_session: AsyncSession, test_user: User,
) -> None:
    """上传 / 删除仅限 HR（全量范围）。部门范围：本部门员工的资料可看可下载，别的部门 403；
    员工本人范围：只能看自己的。被拒的上传、删除不留痕也不生效。"""
    test_user.department = "甲部门"
    colleague = await fx.employee(db_session, department="甲部门")
    outsider = await fx.employee(db_session, department="乙部门")
    own = await fx.employee(db_session, department="丙部门", employee_number=test_user.employee_no)
    try:
        for target in (colleague, outsider, own):
            await svc.create_file(
                db_session, employee=target, file_bytes=fx.PNG, filename="申请表.png",
            )
        colleague_file = (await svc.list_files(db_session, colleague.id))[0]

        upload = {"file": ("新资料.png", fx.PNG, "image/png")}
        with _scoped("department"):
            res = await client.get(_base(colleague))
            assert res.status_code == 200, res.text
            assert res.json()["data"]["can_manage"] is False
            res = await client.get(f"{_base(colleague)}/{colleague_file.id}/content")
            assert res.status_code == 200 and res.content == fx.PNG

            res = await client.post(_base(colleague), files=upload)
            assert res.status_code == 403
            res = await client.delete(f"{_base(colleague)}/{colleague_file.id}")
            assert res.status_code == 403
            res = await client.get(_base(outsider))
            assert res.status_code == 403

        with _scoped("self_only"):
            res = await client.get(_base(own))
            assert res.status_code == 200, res.text
            assert res.json()["data"]["can_manage"] is False
            res = await client.get(_base(colleague))
            assert res.status_code == 403
            res = await client.post(_base(own), files=upload)
            assert res.status_code == 403

        for target in (colleague, outsider, own):
            assert len(await svc.list_files(db_session, target.id)) == 1
    finally:
        await _cleanup(db_session, colleague.id, outsider.id, own.id)


async def test_read_file_serves_only_safe_types_inline(monkeypatch: pytest.MonkeyPatch) -> None:
    """只有 PDF / 图片按内联给（接口与登录 cookie 同源，其它类型内联有存储型 XSS 风险）；
    行上的类型不在安全名单里时，即使不要求下载也走附件模式。文件读取打桩，不碰存储。"""
    monkeypatch.setattr(svc, "read_object", lambda module, key: (b"%PDF-1.4", "application/pdf"))

    async def headers_of(content_type: str, *, download: bool = False) -> dict[str, str]:
        return (await svc.read_file(
            RegularizationFile(content_type=content_type, file_name="审批单.pdf"), download=download,
        ))[1]

    assert (await headers_of("application/pdf"))["Content-Disposition"].startswith("inline")
    assert (await headers_of("image/png"))["Content-Disposition"].startswith("inline")
    assert (await headers_of("application/pdf", download=True))["Content-Disposition"].startswith("attachment")
    unsafe = await headers_of("text/html")
    assert unsafe["Content-Type"] == "application/octet-stream"
    assert unsafe["Content-Disposition"].startswith("attachment")
