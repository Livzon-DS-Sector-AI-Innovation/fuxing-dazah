"""培训角色能访问什么（线上 2026-12-09 两例：培训管理员进培训系统「看不到东西」、厂级培训大家都进不去）。

一、培训页面「选部门」的下拉（资料下载、名单、内训师页、台账新建、岗位培训内容）各有专门的接口，
路径都以 /departments 结尾——曾被组织架构的通用权限规则截走，只勾了培训类权限的角色一律 403，
前端吞掉错误后下拉就显示「暂无数据」。

二、厂级培训的 19 个接口原先只认单独的「厂级培训」权限，而这个权限码默认只有超管有，
其他人打开页面直接 403。现在与 SOP 培训同一套口径：查看 = 培训查看、生成材料 = 培训文档、
其余操作 = 培训管理；单独的厂级培训权限对全部接口照常有效。

三、厂级培训是全厂一场，各部门的培训管理员都要能用（2026-12-10 用户口径）：范围限本部门的培训管理员
能看全厂级计划页、在厂级计划里增加培训、发起执行并设置场次、下载一级和各部门的二级材料；
二级转训登记按部门归属，会波及全厂的两步（删除场次、通知转训）仍只开放给全量数据权限。
"""

import uuid
import zipfile
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from io import BytesIO
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.models import (
    AnnualTrainingPlan,
    DeptTrainingPersonnel,
    TrainingRosterProfile,
)
from app.platform.identity.models import User

# 线上培训管理员角色的典型勾选：只有培训查看和内训师查看，没有组织架构、职位
_TRAINING_ONLY = frozenset({"hr:training:read", "hr:trainer:read"})

_ROSTER_DEPARTMENTS = "/api/v1/hr/employee-sync/training-roster/departments"


@pytest.mark.asyncio
async def test_pure_training_role_loads_training_department_dropdowns(
    client: AsyncClient, test_user: User,
) -> None:
    """只勾培训类权限、范围限本部门的培训管理员：培训页面的部门下拉接口都返回 200，
    数据范围按培训资源算、下拉只给自己的部门；组织架构的部门接口照常 403（不因此被放开）。"""
    own_dept = f"培训管理部{uuid.uuid4().hex[:6]}"
    test_user.department = own_dept
    scope_resources: list[str | None] = []

    async def _training_only(user_id: str, db: object) -> set[str]:
        return set(_TRAINING_ONLY)

    # 打在类上会按实例方法绑定，第一个参数是仓储实例本身
    async def _department_scope(
        self: object, db: object, user_id: str, module: str, resource: str | None = None,
    ) -> str:
        scope_resources.append(resource)
        return "department"

    async def _current_user(request: object, db: object = None, settings: object = None) -> User:
        return test_user

    # 夹具默认把 get_hr_scope 换成全量范围；这里要用真实的，才看得出范围是按哪个资源算的
    # （真实的 get_hr_scope 自己解析登录人，一并替换成测试用户；夹具收尾会清掉覆盖，不用还原）
    app.dependency_overrides.pop(get_hr_scope, None)
    with (
        patch("app.platform.permission.deps.get_user_permissions", new=_training_only),
        patch(
            "app.platform.permission.repository.PermissionRepository.get_effective_data_scope",
            new=_department_scope,
        ),
        patch("app.platform.identity.deps.get_current_user", new=_current_user),
    ):
        for path in (
            # 资料下载 / 名单相关页面的「选部门」
            _ROSTER_DEPARTMENTS,
            # 内训师页的部门下拉
            "/api/v1/hr/sop-catalog/departments",
            # 培训台账新建的部门下拉
            "/api/v1/hr/training-ledgers/admin/departments",
            # 岗位培训内容的部门下拉
            "/api/v1/hr/position-trainings/departments",
        ):
            res = await client.get(path)
            assert res.status_code == 200, f"{path} → {res.status_code} {res.text[:200]}"

        roster_meta = (await client.get(_ROSTER_DEPARTMENTS)).json()["meta"]

        # 组织架构（部门管理）仍需 hr:org:read，纯培训角色进不去
        res = await client.get("/api/v1/hr/departments")
        assert res.status_code == 403, res.text

    # 范围必须按培训资源算：按组织架构资源算，会跟别的角色的范围合并出错误结果
    assert set(scope_resources) == {"training"}, scope_resources
    assert roster_meta["scoped_departments"] == [own_dept]


@pytest.mark.asyncio
async def test_title_reviewer_loads_title_departments_without_org_permission(
    client: AsyncClient,
) -> None:
    """只有职称查看权限的评审人：职称模块的部门下拉（评审组配置用）照常加载，不用额外勾组织架构读权限。"""

    async def _title_only(user_id: str, db: object) -> set[str]:
        return {"hr:title:read"}

    with patch("app.platform.permission.deps.get_user_permissions", new=_title_only):
        res = await client.get("/api/v1/hr/title/departments")

    assert res.status_code == 200, res.text


# ─── 厂级培训：权限与 SOP 培训同一套口径 ───

_FACTORY = "/api/v1/hr/factory-training"


@contextmanager
def _as_role(perms: Collection[str]) -> Iterator[None]:
    """把当前用户临时换成只有这些权限码的角色。"""

    async def _perms(user_id: str, db: object) -> set[str]:
        return set(perms)

    with patch("app.platform.permission.deps.get_user_permissions", new=_perms):
        yield


@pytest.mark.asyncio
async def test_read_only_training_role_can_open_factory_training(client: AsyncClient) -> None:
    """只有培训查看权限的人能打开厂级培训（看场次列表、建议部门、一级名单预览），
    但做不了管理动作（建场次、生成材料、发转训通知）。"""
    missing = str(uuid.uuid4())
    with _as_role({"hr:training:read"}):
        for method, path, payload in (
            ("GET", f"{_FACTORY}/batches", None),
            ("GET", f"{_FACTORY}/suggest-level1-departments", None),
            # 通知页选「厂级」时的应出席名单：只计算、不落库
            ("POST", f"{_FACTORY}/level1-roster", {"initiator_department": f"预览部{missing[:6]}"}),
        ):
            res = await client.request(method, path, json=payload)
            assert res.status_code == 200, f"{method} {path} → {res.status_code} {res.text[:200]}"

        for method, path in (
            ("POST", f"{_FACTORY}/batches"),
            ("POST", f"{_FACTORY}/batches/{missing}/materials"),
            ("POST", f"{_FACTORY}/plans/{missing}/cascade-notify"),
        ):
            res = await client.request(method, path, json={})
            assert res.status_code == 403, f"{method} {path} → {res.status_code} {res.text[:200]}"


@pytest.mark.asyncio
async def test_manage_and_document_roles_each_do_their_part(client: AsyncClient) -> None:
    """有培训管理权限的能建场次，有培训文档权限的能生成材料，两者不能互相代劳。"""
    missing = str(uuid.uuid4())
    create_body = {
        "year": 2001, "subject": "权限核对用", "initiator_department": "核对部",
        # 不存在的计划明细：过了门禁和参数校验后由业务逻辑报 404，不会真建出场次
        "plan_item_id": str(uuid.uuid4()),
    }
    with _as_role({"hr:training:manage"}):
        res = await client.post(f"{_FACTORY}/batches", json=create_body)
        assert res.status_code == 404, res.text
        res = await client.post(f"{_FACTORY}/batches/{missing}/materials", json={})
        assert res.status_code == 403, res.text

    with _as_role({"hr:training:document"}):
        # 场次不存在：过了门禁后由业务逻辑报 404，不会真生成材料
        res = await client.post(f"{_FACTORY}/batches/{missing}/materials", json={})
        assert res.status_code == 404, res.text
        res = await client.post(f"{_FACTORY}/batches", json=create_body)
        assert res.status_code == 403, res.text


@pytest.mark.asyncio
async def test_factory_permission_alone_still_grants_everything(client: AsyncClient) -> None:
    """只勾了单独「厂级培训」权限的角色：查看和操作都照常可用
    （以前只读接口在路由内另要培训查看，只勾厂级培训反而看不了）。"""
    missing = str(uuid.uuid4())
    with _as_role({"hr:training:factory"}):
        for path in (f"{_FACTORY}/batches", f"{_FACTORY}/suggest-level1-departments"):
            res = await client.get(path)
            assert res.status_code == 200, f"{path} → {res.status_code} {res.text[:200]}"

        # 空请求体：过了门禁后卡在参数校验（422），说明建场次也放行了
        res = await client.post(f"{_FACTORY}/batches", json={})
        assert res.status_code == 422, res.text
        res = await client.post(f"{_FACTORY}/batches/{missing}/materials", json={})
        assert res.status_code == 404, res.text


@pytest.mark.asyncio
async def test_position_manage_role_manages_directory_but_not_catalog(
    client: AsyncClient,
) -> None:
    """只勾「管理岗位目录」权限的培训管理员（2026-12-22 口径）：岗位目录的新建/改名/删除/
    勾选板块放行；文件板块只能看、不能编辑（新增/改名/删除/增删文件都 403）——编辑岗位
    的权限不包含板块编辑；SOP 目录的上传导入、过时文件库归 SOP 文件管理员权限，同样 403；
    SOP 目录主数据本来就没有删除接口。"""
    missing = str(uuid.uuid4())
    with _as_role({"hr:training:position:manage", "hr:training:read"}):
        # 岗位目录：查看、新增、改名、删除、勾选板块都放行——新增用空白岗位名卡在
        # 业务校验（400，不真建数据），其余打不存在的 id 卡在业务 404，说明门禁已过
        res = await client.get("/api/v1/hr/sop-catalog/directory")
        assert res.status_code == 200, res.text
        res = await client.post(
            "/api/v1/hr/sop-catalog/directory", json={"department": "核对部", "name": "  "},
        )
        assert res.status_code == 400, res.text
        res = await client.put(
            f"/api/v1/hr/sop-catalog/directory/{missing}", json={"name": "x"},
        )
        assert res.status_code == 404, res.text
        res = await client.delete(f"/api/v1/hr/sop-catalog/directory/{missing}")
        assert res.status_code == 404, res.text
        res = await client.put(
            f"/api/v1/hr/sop-catalog/directory/{missing}/sections",
            json={"section_ids": []},
        )
        assert res.status_code == 404, res.text
        # 文件板块：只能看（2026-12-22 板块内容对培训管理员开放可见），写操作全部 403
        res = await client.get("/api/v1/hr/sop-catalog/sections")
        assert res.status_code == 200, res.text
        res = await client.post(
            "/api/v1/hr/sop-catalog/sections", json={"department": "核对部", "name": "  "},
        )
        assert res.status_code == 403, res.text
        res = await client.put(
            f"/api/v1/hr/sop-catalog/sections/{missing}", json={"name": "x"},
        )
        assert res.status_code == 403, res.text
        res = await client.delete(f"/api/v1/hr/sop-catalog/sections/{missing}")
        assert res.status_code == 403, res.text
        res = await client.post(
            f"/api/v1/hr/sop-catalog/sections/{missing}/items", json={"sop_document_ids": []},
        )
        assert res.status_code == 403, res.text
        # SOP 目录主数据只读；上传导入与过时文件库仍要培训管理权限
        res = await client.get("/api/v1/hr/sop-catalog/documents")
        assert res.status_code == 200, res.text
        res = await client.post("/api/v1/hr/sop-catalog/obsolete", json={"numbers": []})
        assert res.status_code == 403, res.text
        res = await client.post("/api/v1/hr/sop-catalog/import")
        assert res.status_code == 403, res.text

    # 只有培训查看、没有岗位目录权限时，岗位 / 板块写操作 403
    with _as_role({"hr:training:read"}):
        res = await client.post(
            "/api/v1/hr/sop-catalog/directory", json={"department": "核对部", "name": "x"},
        )
        assert res.status_code == 403, res.text
        res = await client.post(
            "/api/v1/hr/sop-catalog/sections", json={"department": "核对部", "name": "x"},
        )
        assert res.status_code == 403, res.text


@pytest.mark.asyncio
async def test_sop_file_manager_role_manages_catalog_files_only(
    client: AsyncClient,
) -> None:
    """测试目标：只有「管理SOP文件目录」权限的专职人员（2026-12-29 口径）——SOP 目录
    页面打得开（四块的读接口都不再要求培训查看），文件侧写得进去（板块新增过了门禁后
    卡在业务校验、上传导入过了门禁后卡在表单校验、过时登记过了门禁后卡在编号校验）；
    但岗位目录写 403（归培训管理员）、其他培训功能一概 403（这个权限不可操作其他内容）。"""
    missing = str(uuid.uuid4())
    with _as_role({"hr:training:sop_catalog:manage"}):
        # 页面四块的读接口都放行：板块 / 岗位 / SOP 主数据 / 过时库 / 部门下拉
        for path in (
            "/api/v1/hr/sop-catalog/sections",
            "/api/v1/hr/sop-catalog/directory",
            "/api/v1/hr/sop-catalog/directory/departments",
            "/api/v1/hr/sop-catalog/documents",
            "/api/v1/hr/sop-catalog/obsolete",
        ):
            res = await client.get(path)
            assert res.status_code == 200, f"{path} → {res.status_code} {res.text[:200]}"
        # 文件侧写过了门禁：空板块名卡在业务 400、上传/过时登记缺参数卡在表单 422
        res = await client.post(
            "/api/v1/hr/sop-catalog/sections", json={"department": "核对部", "name": "  "},
        )
        assert res.status_code == 400, res.text
        res = await client.post("/api/v1/hr/sop-catalog/import")
        assert res.status_code == 422, res.text
        res = await client.post("/api/v1/hr/sop-catalog/obsolete", json={"numbers": []})
        assert res.status_code == 422, res.text
        # 岗位目录是培训管理员的地盘：新建/挂板块都 403
        res = await client.post(
            "/api/v1/hr/sop-catalog/directory", json={"department": "核对部", "name": "x"},
        )
        assert res.status_code == 403, res.text
        res = await client.put(
            f"/api/v1/hr/sop-catalog/directory/{missing}/sections", json={"section_ids": []},
        )
        assert res.status_code == 403, res.text
        # 「不可操作其他任何内容」：培训台账读写、部门培训人员名单写一概 403
        res = await client.get("/api/v1/hr/training-ledgers")
        assert res.status_code == 403, res.text
        res = await client.post("/api/v1/hr/training-ledgers")
        assert res.status_code == 403, res.text
        res = await client.post("/api/v1/hr/dept-training-personnel")
        assert res.status_code == 403, res.text


@pytest.mark.asyncio
async def test_training_admin_loses_catalog_file_writes_but_keeps_positions(
    client: AsyncClient,
) -> None:
    """测试目标：培训管理员（2026-12-29 起）——文件板块 / 上传导入 / 过时文件库的写操作
    整体收回（有本部门授权也一样 403，不再走数据范围那一道），岗位目录的增删改照旧归他
    （过了门禁后卡在业务校验，不是 403）；培训台账等其它培训管理功能不受影响。"""
    missing = str(uuid.uuid4())
    with _as_role({"hr:training:manage", "hr:training:read"}):
        # 文件侧读照常：板块列表还能看（岗位勾板块要用）
        res = await client.get("/api/v1/hr/sop-catalog/sections")
        assert res.status_code == 200, res.text
        # 文件侧写全部 403：板块增删改 / 板块文件增删 / 上传导入 / 过时登记与移出
        res = await client.post(
            "/api/v1/hr/sop-catalog/sections", json={"department": "核对部", "name": "x"},
        )
        assert res.status_code == 403, res.text
        res = await client.put(
            f"/api/v1/hr/sop-catalog/sections/{missing}", json={"name": "x"},
        )
        assert res.status_code == 403, res.text
        res = await client.delete(f"/api/v1/hr/sop-catalog/sections/{missing}")
        assert res.status_code == 403, res.text
        res = await client.post(
            f"/api/v1/hr/sop-catalog/sections/{missing}/items", json={"sop_document_ids": []},
        )
        assert res.status_code == 403, res.text
        res = await client.post("/api/v1/hr/sop-catalog/import")
        assert res.status_code == 403, res.text
        res = await client.post(
            "/api/v1/hr/sop-catalog/obsolete", json={"numbers": ["X-SOP-001"]},
        )
        assert res.status_code == 403, res.text
        res = await client.post(
            "/api/v1/hr/sop-catalog/obsolete/remove", json={"ids": []},
        )
        assert res.status_code == 403, res.text
        # 岗位目录仍归培训管理员：门禁已过（空名卡业务 400、不存在的 id 卡业务 404）
        res = await client.post(
            "/api/v1/hr/sop-catalog/directory", json={"department": "核对部", "name": "  "},
        )
        assert res.status_code == 400, res.text
        res = await client.put(
            f"/api/v1/hr/sop-catalog/directory/{missing}", json={"name": "x"},
        )
        assert res.status_code == 404, res.text
        # 培训管理权限在其它培训功能上照常有效：台账新增过了门禁（空体卡 422）
        res = await client.post("/api/v1/hr/training-ledgers")
        assert res.status_code == 422, res.text


# ─── 厂级计划页：本部门范围的培训管理员看得全、改不了 ───


@pytest.mark.asyncio
async def test_scoped_training_admin_reads_factory_plan_but_cannot_edit(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """范围限本部门的培训管理员打开厂级培训计划页：计划详情、明细、导出都看得到
    （厂级培训是全厂性质）；但改不了厂级计划本身（明细的增删改见下面的用例），也看不了别的部门的计划。

    以前详情和明细的范围校验没把「厂级」算进可见范围——列表里点得进，页面却 403 空白。
    """
    own, other = f"甲部门{uuid.uuid4().hex[:6]}", f"乙部门{uuid.uuid4().hex[:6]}"
    factory_plan = AnnualTrainingPlan(year=2026, department="厂级", status="已确认")
    other_plan = AnnualTrainingPlan(year=2026, department=other, status="已确认")
    db_session.add_all([factory_plan, other_plan])
    await db_session.flush()

    async def _department_scope() -> HrAccessContext:
        return HrAccessContext(
            user=test_user, data_scope="department", department=own,
            employee_number=test_user.employee_no, scoped_departments=frozenset({own}),
        )

    app.dependency_overrides[get_hr_scope] = _department_scope
    try:
        base = f"/api/v1/hr/annual-training-plans/{factory_plan.id}"
        for path in (base, f"{base}/items", f"{base}/export"):
            res = await client.get(path)
            assert res.status_code == 200, f"{path} → {res.status_code} {res.text[:200]}"

        # 厂级计划改不了（授权部门里没有「厂级」）
        res = await client.put(base, json={})
        assert res.status_code == 403, res.text

        # 别的部门的计划照旧看不到
        res = await client.get(f"/api/v1/hr/annual-training-plans/{other_plan.id}")
        assert res.status_code == 403, res.text
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


# ─── 厂级培训：培训管理员能增加厂级培训、能下载二级材料 ───


# 培训管理员角色实际会勾的权限码（不含单独的「厂级培训」权限）
_TRAINING_ADMIN = frozenset({
    "hr:training:read", "hr:training:plan", "hr:training:manage", "hr:training:document",
})

_LEVEL2_ZIP = ["培训通知.docx", "培训签到表.docx", "培训效果评估表.docx"]


@contextmanager
def _as_scoped_admin(
    test_user: User, own_dept: str, data_scope: str = "department",
) -> Iterator[None]:
    """把当前用户临时换成数据范围受限的账号（默认范围限本部门 own_dept，可传 self_only）。

    厂级培训接口在路由内解析范围，年度计划接口用 get_hr_scope 依赖——两条链路都走真实的解析，
    所以把夹具里「全量范围」的 get_hr_scope 覆盖临时撤掉，结束后恢复。
    """

    async def _scope(
        self: object, db: object, user_id: str, module: str, resource: str | None = None,
    ) -> str:
        return data_scope

    async def _current_user(request: object, db: object = None, settings: object = None) -> User:
        return test_user

    test_user.department = own_dept
    fixture_scope = app.dependency_overrides.get(get_hr_scope)
    app.dependency_overrides.pop(get_hr_scope, None)
    try:
        with (
            patch(
                "app.platform.permission.repository.PermissionRepository.get_effective_data_scope",
                new=_scope,
            ),
            patch("app.platform.identity.deps.get_current_user", new=_current_user),
        ):
            yield
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)
        if fixture_scope is not None:
            app.dependency_overrides[get_hr_scope] = fixture_scope


def _profile(name: str, department: str) -> TrainingRosterProfile:
    return TrainingRosterProfile(
        employee_number=f"T{uuid.uuid4().hex[:8]}", name=name, department=department,
        position="操作工", status="在职",
    )


async def _seed_level2_departments(
    db_session: AsyncSession, *departments: str,
) -> dict[str, TrainingRosterProfile]:
    """给每个部门配一名一级培训师和一个名单人员：配了培训师的部门走二级转训，发起执行后会生成二级记录。"""
    members: dict[str, TrainingRosterProfile] = {}
    for dept in departments:
        trainer = _profile(f"训师{uuid.uuid4().hex[:4]}", dept)
        member = _profile(f"学员{uuid.uuid4().hex[:4]}", dept)
        db_session.add_all([
            trainer, member,
            DeptTrainingPersonnel(display_department=dept, department=dept, level1_trainer=trainer.name),
        ])
        members[dept] = member
    await db_session.flush()
    return members


async def _create_factory_batch(client: AsyncClient, initiator: str) -> str:
    """以当前身份发起执行（全厂除发起部门外走二级转训），返回场次 id。"""
    res = await client.post(f"{_FACTORY}/batches", json={
        "year": 2026, "subject": f"厂级培训{uuid.uuid4().hex[:6]}", "initiator_department": initiator,
        "level1_date": "2026-12-20", "level1_all_departments": [],
    })
    assert res.status_code == 201, res.text
    return str(res.json()["data"]["id"])


async def _register(client: AsyncClient, batch_id: str, record_id: str, member: TrainingRosterProfile) -> None:
    """登记二级转训：填转训日期并勾选一个参训人。"""
    res = await client.put(
        f"{_FACTORY}/batches/{batch_id}/records/{record_id}",
        json={
            # 二级转训日期不得早于一级培训日期（2026-12-14 起后端 422 同口径）
            "training_date": "2026-12-25",
            "trainees": [{"employee_number": member.employee_number, "name": member.name}],
        },
    )
    assert res.status_code == 200, res.text


@pytest.mark.asyncio
async def test_scoped_training_admin_adds_items_to_factory_plan(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """范围限本部门的培训管理员能在厂级计划里增加培训（明细的新增、修改、删除），
    但改不了、删不了厂级计划本身（计划的年度、状态是 HR 维护的）。

    业务场景：培训管理员在厂级培训页点「新增培训」填一条、在表格里改内容、删掉填错的——
    以前这些写接口只认授权部门里有「厂级」的账号，部门范围的培训管理员一点就 403。
    """
    plan = AnnualTrainingPlan(year=2026, department="厂级", status="已确认")
    db_session.add(plan)
    await db_session.flush()
    base = f"/api/v1/hr/annual-training-plans/{plan.id}"

    with _as_role(_TRAINING_ADMIN), _as_scoped_admin(test_user, f"安环部{uuid.uuid4().hex[:6]}"):
        res = await client.post(f"{base}/items", json={"content_and_textbook": "厂级消防培训"})
        assert res.status_code == 201, res.text

        # 页面「保存」是整表提交：明细被整体替换
        res = await client.put(
            f"{base}/items/batch",
            json={"items": [{"month": "2026-12", "content_and_textbook": "厂级消防培训（已调整）"}]},
        )
        assert res.status_code == 200, res.text
        saved = res.json()["data"]
        assert [i["content_and_textbook"] for i in saved] == ["厂级消防培训（已调整）"]

        res = await client.delete(f"{base}/items/{saved[0]['id']}")
        assert res.status_code == 200, res.text
        assert (await client.get(f"{base}/items")).json()["data"] == []

        # 计划本身仍不开放
        res = await client.put(base, json={})
        assert res.status_code == 403, res.text
        res = await client.delete(base)
        assert res.status_code == 403, res.text


@pytest.mark.asyncio
async def test_scoped_training_admin_runs_factory_training_except_factory_wide_steps(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """范围限本部门的培训管理员能对厂级培训发起执行、设置场次、调整一级名单；
    删除场次和通知各部门转训这两步会波及全厂，仍只开放给全量数据权限。

    业务场景：培训管理员在厂级培训页建场次、改备注、刷新名单、补人、移出、选题——
    这些只动这一场培训。写接口返回的二级记录与详情同一口径：只带他看得到的部门
    （记录里有参训名单，不能因为做了一次批次操作就带出别的部门的）。
    """
    own, other = f"提炼部{uuid.uuid4().hex[:6]}", f"制剂部{uuid.uuid4().hex[:6]}"
    await _seed_level2_departments(db_session, own, other)
    plan = AnnualTrainingPlan(year=2026, department="厂级", status="已确认")
    db_session.add(plan)
    await db_session.flush()

    with _as_role(_TRAINING_ADMIN), _as_scoped_admin(test_user, own):
        batch_id = await _create_factory_batch(client, f"安环部{uuid.uuid4().hex[:6]}")
        batch = f"{_FACTORY}/batches/{batch_id}"

        res = await client.put(batch, json={"remark": "培训管理员发起"})
        assert res.status_code == 200, res.text
        assert [r["department"] for r in res.json()["data"]["records"]] == [own]

        for action, method, path, payload in (
            ("刷新一级名单", "POST", f"{batch}/roster/refresh", None),
            ("手动补充", "PUT", f"{batch}/roster/extras", {"extras": []}),
            ("移出一级名单", "PUT", f"{batch}/roster/exclusions", {"exclusions": []}),
            ("保存考核题目", "PUT", f"{batch}/questions", {"questions": []}),
        ):
            res = await client.request(method, path, json=payload)
            assert res.status_code == 200, f"{action} → {res.status_code} {res.text[:200]}"

        # 会波及全厂的两步不开放
        res = await client.delete(batch)
        assert res.status_code == 403, res.text
        for method in ("GET", "POST"):
            path = (
                f"{_FACTORY}/plans/{plan.id}/cascade-notify-preview" if method == "GET"
                else f"{_FACTORY}/plans/{plan.id}/cascade-notify"
            )
            res = await client.request(method, path)
            assert res.status_code == 403, f"{method} 转训通知 → {res.status_code} {res.text[:200]}"


@pytest.mark.asyncio
async def test_scoped_training_admin_downloads_level2_materials_of_every_department(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """范围限本部门的培训管理员能下载一级材料，也能下载任何一个部门的二级材料（含别的部门登记的）；
    二级转训登记本身仍按部门归属：自己部门的能登记，别的部门的改不了、写不了台账。

    业务场景：厂级培训是全厂一场，培训管理员要拿各部门的二级材料去归档——
    出材料不算改动，看得到这场培训就能下；以前下载也卡数据范围，别的部门登记的直接 403。
    """
    own, other = f"提炼部{uuid.uuid4().hex[:6]}", f"制剂部{uuid.uuid4().hex[:6]}"
    members = await _seed_level2_departments(db_session, own, other)

    # HR（全量范围）发起执行，别的部门已经登记了二级转训
    batch_id = await _create_factory_batch(client, f"安环部{uuid.uuid4().hex[:6]}")
    detail = (await client.get(f"{_FACTORY}/batches/{batch_id}")).json()["data"]
    record = {r["department"]: r["id"] for r in detail["records"]}
    await _register(client, batch_id, record[other], members[other])

    with _as_role(_TRAINING_ADMIN), _as_scoped_admin(test_user, own):
        res = await client.post(f"{_FACTORY}/batches/{batch_id}/level1-materials")
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            assert "培训通知.docx" in zf.namelist()

        own_materials = f"{_FACTORY}/batches/{batch_id}/records/{record[own]}/materials"
        other_materials = f"{_FACTORY}/batches/{batch_id}/records/{record[other]}/materials"

        # 自己部门还没登记：卡在业务校验（422），不是范围（403）
        res = await client.post(own_materials)
        assert res.status_code == 422, res.text
        assert own in res.json()["message"]

        # 别的部门登记的二级材料照样能下
        res = await client.post(other_materials)
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            assert sorted(zf.namelist()) == sorted(_LEVEL2_ZIP)

        # 二级转训登记按部门归属
        await _register(client, batch_id, record[own], members[own])
        res = await client.put(
            f"{_FACTORY}/batches/{batch_id}/records/{record[other]}", json={"status": "已完成"},
        )
        assert res.status_code == 403, res.text
        res = await client.post(f"{_FACTORY}/batches/{batch_id}/records/{record[other]}/write-ledger")
        assert res.status_code == 403, res.text

        # 两个部门都登记后整批打包：别的部门那一套也在包里
        res = await client.post(f"{_FACTORY}/batches/{batch_id}/materials")
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            assert sorted(zf.namelist()) == sorted(
                f"{dept}/{name}" for dept in (own, other) for name in _LEVEL2_ZIP
            )


@pytest.mark.asyncio
async def test_self_only_scope_cannot_run_factory_training_but_can_download(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """数据范围「仅本人」的账号没有可归属的部门：发起执行这类批次级操作做不了，
    但下载材料不算改动，照样能下。"""
    own, other = f"提炼部{uuid.uuid4().hex[:6]}", f"制剂部{uuid.uuid4().hex[:6]}"
    members = await _seed_level2_departments(db_session, own, other)
    batch_id = await _create_factory_batch(client, f"安环部{uuid.uuid4().hex[:6]}")
    record = {
        r["department"]: r["id"]
        for r in (await client.get(f"{_FACTORY}/batches/{batch_id}")).json()["data"]["records"]
    }
    await _register(client, batch_id, record[other], members[other])

    with _as_role(_TRAINING_ADMIN), _as_scoped_admin(test_user, own, data_scope="self_only"):
        res = await client.post(f"{_FACTORY}/batches", json={
            "year": 2026, "subject": "仅本人范围发起", "initiator_department": own,
        })
        assert res.status_code == 403, res.text

        res = await client.post(f"{_FACTORY}/batches/{batch_id}/records/{record[other]}/materials")
        assert res.status_code == 200, res.text
