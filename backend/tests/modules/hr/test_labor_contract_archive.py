"""合同扫描件归档：上传与版本 / 调阅权限三级 / 在职与离职两本台账隔离 / 部门范围 / 暂存清理。

测试跑在共享本地库的事务里（HR conftest 把 commit 换成 flush，结束统一回滚）；
扫描件落到本地对象存储的文件不随事务回滚，每个上传用例在 finally 里物理清理。
"""

import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import file_storage
from app.core import storage as object_storage
from app.core.exceptions import ForbiddenException
from app.core.file_storage import read_object, store_object
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.labor_contract import archive_batch_import, archive_service
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.models import ContractAccessLog, LaborContract
from app.modules.hr.labor_contract.routes import _ensure_in_scope, _list_scope
from app.modules.hr.models import DepartureRecord
from app.platform.identity.models import User
from tests.modules.hr import labor_contract_fixtures as fx

API = fx.API


def _ctx(user: User, scope: str, *, department: str | None = None) -> HrAccessContext:
    """构造指定数据范围的访问上下文（HR conftest 默认全是 all，三级权限要分别验证）。"""
    return HrAccessContext(
        user=user, data_scope=scope, department=department,
        employee_number=user.employee_no,
        scoped_departments=frozenset({department}) if department else frozenset(),
    )


# ─── 命名规则 ───


def test_archive_display_name_follows_requirement() -> None:
    """扫描件命名：工号+姓名+签订次数+起止日期；无固定期限写「无固定期限」。"""
    fixed = LaborContract(
        employee_number="111003118", name="刘双玲", department="行政后勤部", seq_no=2,
        term_type=LaborContract.TERM_FIXED_6Y, term_years=6,
        start_date=date(2023, 1, 1), end_date=date(2029, 1, 1),
    )
    assert archive_service.archive_display_name(fixed, "pdf") == (
        "111003118_刘双玲_第2次_2023-01-01至2029-01-01.pdf"
    )
    open_ended = LaborContract(
        employee_number="111003118", name="刘双玲", department="行政后勤部", seq_no=3,
        term_type=LaborContract.TERM_OPEN, start_date=date(2029, 1, 2),
    )
    assert archive_service.archive_display_name(open_ended, "png") == (
        "111003118_刘双玲_第3次_2029-01-02至无固定期限.png"
    )


# ─── 上传 / 版本 / 原件调阅 / 留痕 ───


@pytest.mark.asyncio
async def test_upload_versions_file_and_access_log(client: AsyncClient, db_session: AsyncSession) -> None:
    """上传两次升版本（旧版保留）→ 预览/下载留痕 → 删当前版由历史版顶替 → 删空回到未归档。"""
    owner = await fx.employee(db_session)
    contract = await fx.contract(db_session, owner)
    base = f"{API}/labor-contracts/{contract.id}"
    try:
        res = await client.post(
            f"{base}/archive", files={"file": ("扫描件.png", fx.PNG, "image/png")},
            data={"remark": "首版"},
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["contract"]["archive_status"] == "archived"
        assert data["contract"]["archive_status_label"] == "已归档"
        assert data["contract"]["archive_uploaded_at"] is not None
        version_1 = data["versions"][0]
        assert version_1["version_no"] == 1 and version_1["is_current"] is True
        assert version_1["remark"] == "首版" and version_1["size"] == len(fx.PNG)
        assert version_1["file_name"] == archive_service.archive_display_name(contract, "png")
        # 存储 key 只用英文安全字符，中文与日期只在展示名里
        stored = await repo.list_versions(db_session, contract.id)
        assert re.fullmatch(r"contracts/[0-9a-f-]{36}/[0-9a-f]{32}\.png", stored[0].storage_key)

        # 已有当前版本再上传 = 换传：必须写明原因，原因存到新版本行上
        res = await client.post(
            f"{base}/archive", files={"file": ("第二版.pdf", fx.PDF, "application/pdf")},
        )
        assert res.status_code == 422 and "原因" in res.json()["message"]
        res = await client.post(
            f"{base}/archive", files={"file": ("第二版.pdf", fx.PDF, "application/pdf")},
            data={"reason": "重扫：补签字页"},
        )
        assert res.status_code == 200, res.text
        versions = res.json()["data"]["versions"]
        assert [v["version_no"] for v in versions] == [2, 1]  # 旧版保留可查
        assert [v["is_current"] for v in versions] == [True, False]
        assert (versions[0]["reason"], versions[1]["reason"]) == ("重扫：补签字页", None)

        # 原件预览 / 下载：内容原样返回，文件名按需求规则
        old_file = f"{base}/archive/{versions[1]['id']}/file"
        res = await client.get(old_file)
        assert res.status_code == 200 and res.content == fx.PNG
        assert "filename*=UTF-8''" in res.headers["content-disposition"]
        res = await client.get(f"{old_file}?download=true")
        assert res.status_code == 200 and res.content == fx.PNG

        # 每次调阅都留痕（view / download 各一条，带版本号）
        res = await client.get(f"{base}/access-logs")
        assert res.status_code == 200, res.text
        logs = res.json()
        assert logs["meta"]["total"] == 2
        assert [x["action"] for x in logs["data"]] == ["download", "view"]
        assert {x["version_no"] for x in logs["data"]} == {1}
        assert all(x["viewer_name"] for x in logs["data"])

        # 删当前版 v2：最新历史版本 v1 顶替
        res = await client.delete(f"{base}/archive/{versions[0]['id']}")
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert [v["version_no"] for v in data["versions"]] == [1]
        assert data["versions"][0]["is_current"] is True
        assert data["contract"]["archive_file_name"] == version_1["file_name"]

        # 删到空：合同回到未归档
        res = await client.delete(f"{base}/archive/{versions[1]['id']}")
        assert res.status_code == 200, res.text
        contract_data = res.json()["data"]["contract"]
        assert contract_data["archive_status"] == "unarchived"
        assert contract_data["archive_file_name"] is None
        assert res.json()["data"]["versions"] == []
    finally:
        await fx.cleanup(db_session, [contract.id])


@pytest.mark.asyncio
async def test_upload_rejects_invalid_files(client: AsyncClient, db_session: AsyncSession) -> None:
    """扩展名不支持 / 内容与扩展名不符 / 空文件 → 422，且不产生任何版本。"""
    owner = await fx.employee(db_session)
    contract = await fx.contract(db_session, owner)
    url = f"{API}/labor-contracts/{contract.id}/archive"
    cases = [
        ("说明.txt", b"plain text", "text/plain"),
        ("假的.pdf", fx.PNG, "application/pdf"),  # PNG 内容冒充 PDF
        ("空.png", b"", "image/png"),
    ]
    for filename, content, mime in cases:
        res = await client.post(url, files={"file": (filename, content, mime)})
        assert res.status_code == 422, (filename, res.text)
    assert (await repo.list_versions(db_session, contract.id)) == []


# ─── 调阅权限三级 ───


@pytest.mark.asyncio
async def test_file_access_three_tiers(db_session: AsyncSession, test_user: User) -> None:
    """HR 全部原件；员工本人仅本人合同；部门范围（即使同部门）拿不到原件。"""
    own = await fx.contract(db_session, await fx.employee(db_session, employee_number=test_user.employee_no))
    other = await fx.contract(db_session, await fx.employee(db_session))
    try:
        own_version = await archive_service.create_archive_version(
            db_session, contract=own, file_bytes=fx.PNG, filename="own.png", user=test_user,
        )
        other_version = await archive_service.create_archive_version(
            db_session, contract=other, file_bytes=fx.PNG, filename="other.png", user=test_user,
        )

        assert archive_service.can_access_file(_ctx(test_user, "all"), other) is True
        assert archive_service.can_access_file(_ctx(test_user, "self_only"), own) is True
        assert archive_service.can_access_file(_ctx(test_user, "self_only"), other) is False
        assert archive_service.can_access_file(
            _ctx(test_user, "department", department=other.department), other,
        ) is False

        # 部门范围 / 本人范围看他人合同：直接 403，且不留「已调阅」痕迹
        dept_ctx = _ctx(test_user, "department", department=other.department)
        with pytest.raises(ForbiddenException):
            await archive_service.get_archive_file(db_session, dept_ctx, other, other_version)
        with pytest.raises(ForbiddenException):
            await archive_service.get_archive_file(
                db_session, _ctx(test_user, "self_only"), other, other_version,
            )
        # 只查这两份合同的留痕：开发库里别人正常调阅过的记录不算（整表为空只在空库成立）
        logs_of_both = select(ContractAccessLog).where(
            ContractAccessLog.contract_id.in_([own.id, other.id]),
        )
        assert (await db_session.execute(logs_of_both)).scalars().all() == []

        # 员工本人看自己合同：放行并留痕
        data, headers = await archive_service.get_archive_file(
            db_session, _ctx(test_user, "self_only"), own, own_version,
        )
        assert data == fx.PNG and "filename*=UTF-8''" in headers["Content-Disposition"]
        logs = (await db_session.execute(logs_of_both)).scalars().all()
        assert len(logs) == 1
        assert logs[0].action == "view" and logs[0].viewer_name
    finally:
        await fx.cleanup(db_session, [own.id, other.id])


@pytest.mark.asyncio
async def test_ledger_isolates_departed_and_supports_self_only(db_session: AsyncSession, test_user: User) -> None:
    """两本台账不交叉：在职台账不出现离职人员合同；self_only 只见本人；部门范围看不到离职人员合同。"""
    in_service = await fx.contract(db_session, await fx.employee(db_session, department="甲部门"))
    departed = await fx.contract(db_session, await fx.employee(db_session, department="甲部门"))
    db_session.add(DepartureRecord(
        name="离职者", employee_number=departed.employee_number, department="甲部门",
        position="专员", offboarding_type="个人原因", offboarding_date=date.today(),
    ))
    await db_session.flush()
    own = await fx.contract(
        db_session, await fx.employee(db_session, department="乙部门", employee_number=test_user.employee_no),
    )

    async def visible(population: str, employee_number: str) -> bool:
        # 按工号过滤再判断：共享库里有一千多份合同，不能假设测试数据落在第一页
        _, rows = await repo.list_page(
            db_session, population=population, keyword=employee_number,
        )
        return any(c.employee_number == employee_number for c in rows)

    assert await visible("in_service", in_service.employee_number)
    assert await visible("in_service", own.employee_number)
    assert not await visible("in_service", departed.employee_number)
    assert await visible("departed", departed.employee_number)
    assert not await visible("departed", in_service.employee_number)

    # self_only：列表按工号收敛到本人
    number, departments = _list_scope(_ctx(test_user, "self_only"), None)
    assert (number, departments) == (test_user.employee_no, None)
    _, rows = await repo.list_page(
        db_session, employee_number=number, departments=departments, limit=100,
    )
    assert rows and all(c.employee_number == test_user.employee_no for c in rows)

    # 单条校验：本人合同放行、他人合同 403
    await _ensure_in_scope(db_session, _ctx(test_user, "self_only"), own)
    with pytest.raises(ForbiddenException):
        await _ensure_in_scope(db_session, _ctx(test_user, "self_only"), in_service)

    # 部门范围：本部门在职合同可访问；同部门的离职人员合同 403（归离职台账，仅 HR）
    dept_ctx = _ctx(test_user, "department", department="甲部门")
    await _ensure_in_scope(db_session, dept_ctx, in_service)
    with pytest.raises(ForbiddenException, match="离职人员合同"):
        await _ensure_in_scope(db_session, dept_ctx, departed)
    with pytest.raises(ForbiddenException):
        await _ensure_in_scope(
            db_session, _ctx(test_user, "department", department="丙部门"), in_service,
        )


@pytest.mark.asyncio
async def test_department_scope_over_http(client: AsyncClient, db_session: AsyncSession, test_user: User) -> None:
    """部门范围的 HTTP 口径：档案只见本部门在职合同；归档写操作与批量导入（上传、预览）403。"""
    test_user.department = "甲部门"
    owner = await fx.employee(db_session, department="甲部门")
    contract = await fx.contract(db_session, owner)
    other = await fx.contract(db_session, await fx.employee(db_session, department="乙部门"))
    try:
        with patch(
            "app.platform.permission.repository.PermissionRepository"
            ".get_effective_data_scope",
            new_callable=AsyncMock, return_value="department",
        ):
            res = await client.get(f"{API}/labor-contracts", params={"page_size": 100})
            assert res.status_code == 200, res.text
            assert {c["employee_number"] for c in res.json()["data"]} == {owner.employee_number}

            res = await client.get(f"{API}/labor-contracts/{contract.id}/archive/versions")
            assert res.status_code == 200
            res = await client.post(
                f"{API}/labor-contracts/{contract.id}/archive",
                files={"file": ("x.png", fx.PNG, "image/png")},
            )
            assert res.status_code == 403
            res = await client.get(f"{API}/labor-contracts/batch-import/options")
            assert res.status_code == 403
            res = await client.post(
                f"{API}/labor-contracts/batch-import/files",
                files={"file": ("a.pdf", fx.make_scan(pages=1), "application/pdf")},
            )
            assert res.status_code == 403
            res = await client.get(
                f"{API}/labor-contracts/batch-import/page",
                params={"storage_key": f"{archive_batch_import.STAGING_PREFIX}x/y.pdf"},
            )
            assert res.status_code == 403
            res = await client.get(f"{API}/departure-contracts")
            assert res.status_code == 403
        assert (await repo.list_versions(db_session, contract.id)) == []
    finally:
        await fx.cleanup(db_session, [contract.id, other.id])


# ─── 暂存清理 ───


def test_cleanup_stale_staging_keeps_recent_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """按暂存路径的日期段清理超期文件，未超期的保留；在临时目录里跑，不碰真实 uploads。"""
    # 开发环境默认连着 MinIO：这里强制走本地目录回退，整段在临时目录里跑
    monkeypatch.setattr(object_storage, "is_enabled", lambda: False)
    monkeypatch.setattr(
        file_storage, "get_settings", lambda: SimpleNamespace(UPLOAD_DIR=str(tmp_path)),
    )
    prefix = archive_batch_import.STAGING_PREFIX
    old_key = f"{prefix}20260101/{uuid4().hex}/{uuid4().hex}.pdf"
    recent_key = f"{prefix}20261120/{uuid4().hex}/{uuid4().hex}.pdf"
    store_object(archive_service.MODULE, old_key, fx.PDF, "application/pdf")
    store_object(archive_service.MODULE, recent_key, fx.PDF, "application/pdf")

    assert archive_batch_import.cleanup_stale_staging(today=date(2026, 11, 25)) == 1
    assert read_object(archive_service.MODULE, old_key) is None
    kept = read_object(archive_service.MODULE, recent_key)
    assert kept is not None
    assert kept[0] == fx.PDF
    assert not (tmp_path / "hr" / prefix / "20260101").exists()  # 空目录一并移除
    assert archive_batch_import.cleanup_stale_staging(today=date(2026, 11, 25)) == 0  # 幂等


def test_cleanup_staging_once_runs_at_most_once_per_day(monkeypatch: pytest.MonkeyPatch) -> None:
    """每日一次守卫：一天内多次触发只真正清理第一次，换一天才重新清；清理失败不抛异常（不挡导入）。"""
    monkeypatch.setattr(archive_batch_import, "_cleaned_on", None)  # 隔离进程内已跑过的日期
    calls: list[date] = []

    def _fake_cleanup(*, today: date) -> int:
        calls.append(today)
        return 3

    monkeypatch.setattr(archive_batch_import, "cleanup_stale_staging", _fake_cleanup)

    assert archive_batch_import.cleanup_staging_once(today=date(2026, 12, 1)) == 3
    assert archive_batch_import.cleanup_staging_once(today=date(2026, 12, 1)) == 0  # 同日第二次：守卫拦下
    assert archive_batch_import.cleanup_staging_once(today=date(2026, 12, 1)) == 0
    assert calls == [date(2026, 12, 1)]  # 只真正清了一次
    assert archive_batch_import.cleanup_staging_once(today=date(2026, 12, 2)) == 3  # 新的一天重新清

    def _boom(*, today: date) -> int:
        raise RuntimeError("storage down")

    monkeypatch.setattr(archive_batch_import, "cleanup_stale_staging", _boom)
    monkeypatch.setattr(archive_batch_import, "_cleaned_on", None)
    assert archive_batch_import.cleanup_staging_once(today=date(2026, 12, 3)) == 0  # 失败只记日志不抛
    assert archive_batch_import.cleanup_staging_once(today=date(2026, 12, 3)) == 0  # 失败也占掉当天名额
