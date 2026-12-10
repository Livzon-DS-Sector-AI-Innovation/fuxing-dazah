"""HR 写接口/读接口的数据范围守卫（2026-11-30 审查遗留 6/7/8 + 通知记录路由）。

范围受限的管理员只能操作授权部门的数据：岗位需求写接口、SOP 目录列表/删除、
名单必填列空值拦截。用直接调用路由函数 + 构造受限 HrAccessContext 的方式测试
（require_hr_access 自行构造 ctx，不经过 get_hr_scope 的依赖覆盖）。
"""

import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ForbiddenException
from app.modules.hr.api.job_requirements import (
    create_job_req,
    delete_job_req,
    update_job_req,
)
from app.modules.hr.api.training_resources import (
    delete_sop_catalog_item,
    list_sop_catalog,
    list_sop_catalog_categories,
    list_sop_catalog_departments,
)
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.employee_sync.routes import (
    TrainingRosterUpdateInput,
    update_training_roster,
)
from app.modules.hr.models import (
    EmailLog,
    JobRequirement,
    SopCatalog,
    TrainingRosterProfile,
)
from app.modules.hr.schemas import JobRequirementCreate, JobRequirementUpdate
from app.modules.hr.service import JobRequirementService
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand


def _scoped_ctx(dept: str) -> HrAccessContext:
    # 直接构造未入库的 User 实例充当登录人（不进会话，无持久化副作用）
    user = User(id=uuid4(), name="范围测试员", employee_no="SCOPE-TEST")
    return HrAccessContext(
        user=user, data_scope="department", department=dept,
        employee_number=user.employee_no, scoped_departments=frozenset({dept}),
    )


async def _seed_requirement(db: AsyncSession, department: str) -> JobRequirement:
    req = JobRequirement(
        position_name="测试岗", department=department, headcount=1, status="已关闭",
    )
    db.add(req)
    await db.flush()
    return req


# ─── 岗位需求写接口：部门范围 ───


@pytest.mark.asyncio
async def test_job_req_create_rejects_out_of_scope(db_session: AsyncSession) -> None:
    """岗位需求创建守卫：不能借创建动作把需求落到未授权部门；授权部门正常建。"""
    mine, other = _rand("范围部"), _rand("他部")
    ctx = _scoped_ctx(mine)
    payload = JobRequirementCreate(position_name="测试岗", department=other, headcount=1)
    with pytest.raises(ForbiddenException):
        await create_job_req(payload, JobRequirementService(db_session), ctx)
    # 授权部门正常创建
    ok = JobRequirementCreate(position_name="测试岗", department=mine, headcount=1)
    created = await create_job_req(ok, JobRequirementService(db_session), ctx)
    assert created is not None


@pytest.mark.asyncio
async def test_job_req_update_and_delete_reject_out_of_scope(db_session: AsyncSession) -> None:
    """岗位需求编辑/删除守卫：改他部门、把需求挪去他部门、删他部门一律 403；本部门走正常业务校验。"""
    mine, other = _rand("范围部"), _rand("他部")
    ctx = _scoped_ctx(mine)
    req = await _seed_requirement(db_session, other)
    service = JobRequirementService(db_session)

    # 改其他部门的需求 → 403
    payload = JobRequirementUpdate(headcount=2)
    with pytest.raises(ForbiddenException):
        await update_job_req(req.id, payload, service, ctx)
    # 把需求改到未授权部门 → 403
    own = await _seed_requirement(db_session, mine)
    move = JobRequirementUpdate(department=other)
    with pytest.raises(ForbiddenException):
        await update_job_req(own.id, move, service, ctx)
    # 删其他部门的需求 → 403
    with pytest.raises(ForbiddenException):
        await delete_job_req(req.id, service, ctx)
    # 本部门删除走正常业务校验（招聘中 → 400），证明守卫通过后进入业务逻辑
    own.status = "招聘中"
    await db_session.flush()
    with pytest.raises(HTTPException) as exc:
        await delete_job_req(own.id, service, ctx)
    assert exc.value.status_code == 400


# ─── SOP 目录：列表过滤 + 删除守卫 ───


@pytest.mark.asyncio
async def test_sop_catalog_list_scoped_and_delete_guard(db_session: AsyncSession) -> None:
    """SOP 目录：列表只含授权部门条目、显式越权部门 403、删除他部门条目 403。"""
    mine, other = _rand("目录部"), _rand("他部")
    db_session.add_all([
        SopCatalog(file_name="本部门文件", category="C", department=mine),
        SopCatalog(file_name="他部门文件", category="C", department=other),
    ])
    await db_session.flush()
    ctx = _scoped_ctx(mine)

    # 列表只返回授权部门条目（直接调用路由函数时 Query 默认值是 Query 对象，显式传全参数）
    res = await list_sop_catalog(
        department=None, category=None, keyword=None, page=1, page_size=200,
        session=db_session, hr_scope=ctx,
    )
    names = {row["file_name"] for row in json.loads(bytes(res.body))["data"]}
    assert "本部门文件" in names and "他部门文件" not in names

    # 显式指定未授权部门 → 403
    with pytest.raises(ForbiddenException):
        await list_sop_catalog(department=other, session=db_session, hr_scope=ctx)

    # 删除他部门条目 → 403
    from sqlalchemy import select

    other_item = (await db_session.execute(
        select(SopCatalog).where(
            SopCatalog.department == other, SopCatalog.file_name == "他部门文件",
        )
    )).scalars().first()
    assert other_item is not None  # 前面已入库并 flush，必然查得到
    with pytest.raises(ForbiddenException):
        await delete_sop_catalog_item(other_item.id, db_session, ctx)
    # 本部门删除正常
    mine_item = (await db_session.execute(
        select(SopCatalog).where(
            SopCatalog.department == mine, SopCatalog.file_name == "本部门文件",
        )
    )).scalars().first()
    assert mine_item is not None
    res = await delete_sop_catalog_item(mine_item.id, db_session, ctx)
    assert res is not None


@pytest.mark.asyncio
async def test_sop_catalog_aux_lists_scoped(db_session: AsyncSession) -> None:
    """SOP 目录的部门/分类下拉列表同样按授权部门收敛，显式越权部门 403。"""
    mine, other = _rand("目录部"), _rand("他部")
    db_session.add_all([
        SopCatalog(file_name="A", category="C", department=mine),
        SopCatalog(file_name="B", category="D", department=other),
    ])
    await db_session.flush()
    ctx = _scoped_ctx(mine)

    depts = json.loads(bytes((await list_sop_catalog_departments(db_session, ctx)).body))["data"]
    assert mine in depts and other not in depts
    cats = json.loads(
        bytes((await list_sop_catalog_categories(department=None, session=db_session, hr_scope=ctx)).body),
    )["data"]
    assert "C" in cats and "D" not in cats
    with pytest.raises(ForbiddenException):
        await list_sop_catalog_categories(department=other, session=db_session, hr_scope=ctx)


# ─── 名单必填列：空值 400 ───


@pytest.mark.asyncio
async def test_roster_update_rejects_empty_required_fields(db_session: AsyncSession) -> None:
    """测试目标：把名单上有值的非空列（体现部门/职位）清空必须拦成 400 并带上字段名。
    姓名 2026-12-10 起恒跟随档案、编辑接口对它一律忽略（不再 400/403，忽略行为
    见名单编辑用例 test_roster_edit_ignores_name_and_actual_department）。"""
    number = f"E{_rand('必填')}"
    db_session.add(TrainingRosterProfile(
        employee_number=number, name="名单名", department="名单部",
        position="名单岗", status="在职",
    ))
    await db_session.flush()
    scoped = _scoped_ctx("名单部")

    for field, label in (("department", "体现部门"), ("position", "职位")):
        payload = TrainingRosterUpdateInput(**{field: None})
        with pytest.raises(HTTPException) as exc:
            await update_training_roster(
                number, payload, db_session, scoped, scoped,
            )
        assert exc.value.status_code == 400
        assert label in str(exc.value.detail)


# ─── 通知记录路由 ───


@pytest.mark.asyncio
async def test_notification_logs_route(db_session: AsyncSession, client: AsyncClient) -> None:
    """通知记录页：成功/失败行都可见，失败行带出错误原因；分页参数生效并回显 meta。"""
    marker = _rand("通知候选人")
    db_session.add_all([
        EmailLog(
            email_type="offer", employee_name=marker, recipient="a@example.com",
            subject="录用通知", status="sent",
        ),
        EmailLog(
            email_type="offer", employee_name=f"{marker}失败", recipient="b@example.com",
            subject="录用通知", status="failed", error_message="SMTP 未配置",
        ),
    ])
    await db_session.flush()

    res = await client.get("/api/v1/hr/notification-logs", params={"page_size": 100})
    assert res.status_code == 200, res.text
    body = res.json()
    rows = body["data"]
    assert any(r["email_type"] == "offer" and r["employee_name"] == marker for r in rows)
    failed = next(r for r in rows if r["employee_name"] == f"{marker}失败")
    assert failed["status"] == "failed"
    assert failed["error_message"] == "SMTP 未配置"

    # 分页 meta：回显请求参数，total 覆盖刚插的两行
    meta = body["meta"]
    assert meta["page"] == 1 and meta["page_size"] == 100
    assert meta["total"] >= 2

    # page_size 生效：每页只返回一条（共享库日志多于一页）
    paged = await client.get("/api/v1/hr/notification-logs", params={"page": 1, "page_size": 1})
    assert len(paged.json()["data"]) == 1
    assert paged.json()["meta"]["page_size"] == 1
