"""员工档案同步 HTTP 层（/employee-sync/*）：配置读写、手动同步、脱敏名单。

bitable 飞书调用与 Redis 锁全部 monkeypatch（与 test_employee_sync.py 同策略）。
"""

from datetime import date
from unittest.mock import AsyncMock, patch

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr import models as hr_models
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.employee_sync import config as sync_config
from app.modules.hr.employee_sync.service import (
    EmployeeSyncService,
    SyncInProgressError,
)
from app.modules.hr.models import TrainingRosterProfile
from app.modules.hr.offboarding import receipt
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import as_role, scoped_override


async def _write_ready_config(db_session: AsyncSession) -> None:
    await sync_config.save_config_values(db_session, {
        sync_config.KEY_ENABLED: "true",
        sync_config.KEY_APP_TOKEN: "app_test_token",
        sync_config.KEY_SOURCE_TABLE_ID: "tbl_source",
    })
    await db_session.flush()


# ─── 配置读写 ───


async def test_get_config_defaults_to_disabled(client: AsyncClient) -> None:
    """conftest autouse 已把同步写为未启用：读取返回 enabled=false。"""
    res = await client.get("/api/v1/hr/employee-sync/config")
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["enabled"] is False
    assert data["is_ready"] is False


async def test_save_config_requires_binding_before_enable(client: AsyncClient) -> None:
    """启用但未绑定 token/table → 400。"""
    res = await client.put("/api/v1/hr/employee-sync/config", json={
        "enabled": True, "app_token": "", "source_table_id": "",
    })
    assert res.status_code == 400
    assert "app_token" in res.json()["message"]


async def test_save_config_validates_connectivity_and_columns(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """保存配置：连通性校验 + 列匹配报告；容忍粘贴完整链接。"""
    with (
        patch(
            "app.modules.hr.employee_sync.bitable_client.list_tables",
            new=AsyncMock(return_value=[
                {"table_id": "tbl18mDH9QcCdw8a", "name": "员工档案"},
            ]),
        ),
        patch(
            "app.modules.hr.employee_sync.bitable_client.list_fields",
            new=AsyncMock(return_value=[
                {"field_id": "f1", "field_name": "工号"},
                {"field_id": "f2", "field_name": "姓名"},
                {"field_id": "f3", "field_name": "自定义列"},
            ]),
        ),
    ):
        res = await client.put("/api/v1/hr/employee-sync/config", json={
            "enabled": True,
            # 粘贴完整链接：路由层先清洗再校验
            "app_token": "https://x.feishu.cn/base/TOK123?table=tbl18mDH9QcCdw8a",
            "source_table_id": "tbl18mDH9QcCdw8a",
        })
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["enabled"] is True
    assert data["app_token"] == "TOK123"
    assert data["source_table_name"] == "员工档案"
    report = data["column_report"]
    assert report["has_employee_number"] is True
    assert "工号" in report["mapped"]
    assert "自定义列" in report["ignored"]

    # 配置在同一事务内已生效
    cfg_now = await client.get("/api/v1/hr/employee-sync/config")
    assert cfg_now.json()["data"]["is_ready"] is True


async def test_save_config_unknown_table_rejected(client: AsyncClient) -> None:
    """绑定的 table_id 不在 Base 中 → 400 且列出可用数据表。"""
    with patch(
        "app.modules.hr.employee_sync.bitable_client.list_tables",
        new=AsyncMock(return_value=[{"table_id": "tblA", "name": "员工档案"}]),
    ):
        res = await client.put("/api/v1/hr/employee-sync/config", json={
            "enabled": False, "app_token": "TOK", "source_table_id": "tblB",
        })
    assert res.status_code == 400
    assert "tblB" in res.json()["message"]
    assert "员工档案" in res.json()["message"]


# ─── 手动同步 ───


async def test_sync_not_ready_returns_400(client: AsyncClient) -> None:
    """未启用/未绑定完整时手动同步 → 400。"""
    res = await client.post("/api/v1/hr/employee-sync/sync")
    assert res.status_code == 400
    assert "绑定" in res.json()["message"]


async def test_sync_returns_stats(db_session: AsyncSession, client: AsyncClient) -> None:
    """配置就绪时手动同步返回对账统计。"""
    await _write_ready_config(db_session)
    with patch.object(
        EmployeeSyncService, "reconcile",
        new=AsyncMock(return_value={"created": 2, "updated": 1, "deleted": 0, "total": 3, "errors": []}),
    ):
        res = await client.post("/api/v1/hr/employee-sync/sync")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["created"] == 2
    assert res.json()["data"]["total"] == 3


async def test_sync_refreshes_departure_certificates(db_session: AsyncSession, client: AsyncClient) -> None:
    """手动同步：对账提交后顺带刷新离职证明的签署情况（签字服务没有回调，「同步」也是刷新时机）。"""
    await _write_ready_config(db_session)
    refresh = AsyncMock(return_value=0)
    with (
        patch.object(
            EmployeeSyncService, "reconcile",
            new=AsyncMock(return_value={"created": 0, "updated": 0, "deleted": 0, "total": 3, "errors": []}),
        ),
        patch.object(receipt, "refresh_open_records", new=refresh),
    ):
        res = await client.post("/api/v1/hr/employee-sync/sync")
    assert res.status_code == 200, res.text
    refresh.assert_awaited_once()


async def test_sync_still_succeeds_when_signature_refresh_fails(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """签字服务出错不拖累手动同步：刷新失败只记日志，对账结果已提交，接口照常返回统计。"""
    await _write_ready_config(db_session)
    with (
        patch.object(
            EmployeeSyncService, "reconcile",
            new=AsyncMock(return_value={"created": 2, "updated": 1, "deleted": 0, "total": 3, "errors": []}),
        ),
        patch.object(receipt, "refresh_open_records", new=AsyncMock(side_effect=RuntimeError("签字服务不可用"))),
    ):
        res = await client.post("/api/v1/hr/employee-sync/sync")
    assert res.status_code == 200, res.text
    assert res.json()["data"]["created"] == 2 and res.json()["message"] == "同步完成"


async def test_sync_conflict_returns_409(db_session: AsyncSession, client: AsyncClient) -> None:
    """并发同步（锁被占）→ 409。"""
    await _write_ready_config(db_session)
    with patch.object(
        EmployeeSyncService, "reconcile",
        new=AsyncMock(side_effect=SyncInProgressError("同步正在执行中，请稍后再试")),
    ):
        res = await client.post("/api/v1/hr/employee-sync/sync")
    assert res.status_code == 409


# ─── 培训脱敏名单 ───


async def _add_roster(db_session: AsyncSession, department: str) -> TrainingRosterProfile:
    profile = TrainingRosterProfile(
        employee_number=_rand("ROS"), name="名单员工", department=department,
        position="操作工", duty="组员",
    )
    db_session.add(profile)
    await db_session.flush()
    return profile


async def test_training_roster_filters_and_meta(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """部门筛选/数据范围过滤 + meta.scoped_departments 标识受限范围。"""
    dept_a, dept_b = _rand("名单A部"), _rand("名单B部")
    pa = await _add_roster(db_session, dept_a)
    await _add_roster(db_session, dept_b)

    # 不限权：部门前缀筛选
    res = await client.get(
        "/api/v1/hr/employee-sync/training-roster", params={"department": dept_a},
    )
    assert res.status_code == 200, res.text
    numbers = {r["employee_number"] for r in res.json()["data"]}
    assert numbers == {pa.employee_number}
    assert res.json()["meta"]["scoped_departments"] is None

    # 受限：只看授权部门，meta 带授权部门列表
    app.dependency_overrides[get_hr_scope] = scoped_override(test_user, frozenset({dept_a}))
    try:
        scoped = await client.get("/api/v1/hr/employee-sync/training-roster")
        assert scoped.status_code == 200, scoped.text
        assert {r["employee_number"] for r in scoped.json()["data"]} == {pa.employee_number}
        assert scoped.json()["meta"]["scoped_departments"] == [dept_a]
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_training_roster_keyword_search(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """关键字按姓名/工号模糊匹配。"""
    dept = _rand("搜索部")
    profile = await _add_roster(db_session, dept)
    res = await client.get(
        "/api/v1/hr/employee-sync/training-roster",
        params={"keyword": profile.employee_number},
    )
    assert res.status_code == 200
    assert {r["employee_number"] for r in res.json()["data"]} == {profile.employee_number}


async def test_update_roster_entry_lifecycle(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """编辑白名单字段成功；未知工号 404；受限范围外 403。"""
    dept = _rand("编辑部")
    profile = await _add_roster(db_session, dept)

    ok = await client.put(
        f"/api/v1/hr/employee-sync/training-roster/{profile.employee_number}",
        json={"duty": "班长", "team": "一班"},
    )
    assert ok.status_code == 200, ok.text
    await db_session.flush()
    await db_session.refresh(profile)
    assert profile.duty == "班长"

    unknown = await client.put(
        f"/api/v1/hr/employee-sync/training-roster/{_rand('NOPE')}",
        json={"duty": "班长"},
    )
    assert unknown.status_code == 404

    app.dependency_overrides[get_hr_scope] = scoped_override(test_user, frozenset({"别的部门"}))
    try:
        forbidden = await client.put(
            f"/api/v1/hr/employee-sync/training-roster/{profile.employee_number}",
            json={"duty": "主管"},
        )
        assert forbidden.status_code == 403
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_update_roster_entry_school_and_major(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """学校/专业是名单可编辑字段（2026-12-18 用户口径）：编辑写入照常生效；
    专业可以清空（高中学历没有专业）——显式清空存空串（明确清空，显示/导出不回落档案），
    清空不报错（2026-12-21 评审口径）。"""
    dept = _rand("教育编部")
    profile = await _add_roster(db_session, dept)

    ok = await client.put(
        f"/api/v1/hr/employee-sync/training-roster/{profile.employee_number}",
        json={"school": "丽珠大学", "major": "药学"},
    )
    assert ok.status_code == 200, ok.text
    await db_session.refresh(profile)
    assert profile.school == "丽珠大学"
    assert profile.major == "药学"

    cleared = await client.put(
        f"/api/v1/hr/employee-sync/training-roster/{profile.employee_number}",
        json={"school": "丽珠大学", "major": None},
    )
    assert cleared.status_code == 200, cleared.text
    await db_session.refresh(profile)
    assert profile.school == "丽珠大学"
    assert profile.major == "", "专业可留空：显式清空存空串（不回落档案）"


async def test_update_roster_entry_tolerates_preexisting_empty_required_fields(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：名单里非空列（姓名/体现部门/职位）本来就是空的人（进名单时档案缺职位，
    同步兜底写的是空串，如未分类人员），编辑弹窗整行回传时这些字段是 null——
    只改体现部门必须能保存，不能被「职位不能为空」拦下。"""
    old_dept, new_dept = _rand("未归类"), _rand("归属部")
    profile = TrainingRosterProfile(
        employee_number=_rand("ROE"), name="档案缺职位", department=old_dept, position="",
    )
    db_session.add(profile)
    await db_session.flush()

    res = await client.put(
        f"/api/v1/hr/employee-sync/training-roster/{profile.employee_number}",
        json={"department": new_dept, "position": None},
    )
    assert res.status_code == 200, res.text
    await db_session.flush()
    await db_session.refresh(profile)
    assert profile.department == new_dept
    # 库里本来就是空的职位原样保留（不写 null，NOT NULL 列也不能被写成 null）
    assert profile.position == ""


async def test_update_roster_entry_rejects_clearing_required_fields(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：有意把有值的非空列清空仍然要拦成 400 并带上字段名，且整笔更新不落库
    （不能体现部门改了、职位被清空各存一半）。姓名不在其列——已改恒跟随（2026-12-10），
    编辑接口对它一律忽略，清空也是静默无操作。"""
    dept = _rand("清空部")
    profile = await _add_roster(db_session, dept)
    assert profile.position == "操作工"

    for field, label in (("position", "职位"), ("department", "体现部门")):
        payload = {"team": "一班", field: None}
        res = await client.put(
            f"/api/v1/hr/employee-sync/training-roster/{profile.employee_number}",
            json=payload,
        )
        assert res.status_code == 400, res.text
        assert label in res.json()["message"]

    # 姓名：恒跟随，清空/改名都被忽略（200），值保持不变
    cleared = await client.put(
        f"/api/v1/hr/employee-sync/training-roster/{profile.employee_number}",
        json={"name": None},
    )
    assert cleared.status_code == 200, cleared.text

    await db_session.flush()
    await db_session.refresh(profile)
    assert profile.position == "操作工"
    assert profile.department == dept
    assert profile.team != "一班"
    assert profile.name == "名单员工"


# ─── 名单编辑：部门 / 职位选项不按数据范围过滤（2026-12-09） ───

_EDIT_OPTIONS = "/api/v1/hr/employee-sync/training-roster/edit-options"


async def test_roster_edit_options_need_only_training_manage(client: AsyncClient) -> None:
    """测试目标：名单编辑的部门 / 职位选项只认培训管理权限。培训管理员角色通常没有组织架构、
    职位读权限，以前编辑弹窗的两个下拉调的是那两个接口，纯培训角色 403、下拉是空的；
    只读的培训角色不编辑名单，拿不到这份选项。"""
    with as_role({"hr:training:manage"}):
        res = await client.get(_EDIT_OPTIONS)
    assert res.status_code == 200, res.text
    assert {"departments", "positions"} <= set(res.json()["data"])

    with as_role({"hr:training:read"}):
        res = await client.get(_EDIT_OPTIONS)
    assert res.status_code == 403, res.text


async def test_roster_edit_options_not_filtered_by_data_scope(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：范围限本部门的培训管理员，编辑弹窗的部门下拉是部门表的全部部门、职位带得出
    SOP 目录「岗位目录」里任何部门的岗位（体现部门可以改成别的部门），不按数据范围过滤；
    部门按人事定的培训顺序排。职位只读岗位目录：人事职位表里独有的职位不出现在这份选项里
    （2026-12-17 起培训的岗位与人事各管各的）。对照：组织架构自己的部门 / 职位接口在这个
    身份下照旧只有授权部门，没有因此放开。"""
    own, other = _rand("授权部"), _rand("范围外")
    executive, admin = f"高管{_rand()}", f"行政后勤{_rand()}"
    db_session.add_all([
        hr_models.HrDepartment(name=name, code=_rand("DP"))
        for name in (admin, executive, own, other)
    ])
    db_session.add_all([
        hr_models.SopPosition(department=own, name="本部门岗"),
        hr_models.SopPosition(department=other, name="范围外岗"),
        # 只有人事职位表才有的职位：培训名单的职位下拉不再读它
        hr_models.HrPosition(department=own, name="人事独有岗"),
    ])
    await db_session.flush()
    test_user.department = own

    async def _department_scope(
        self: object, db: object, user_id: str, module: str, resource: str | None = None,
    ) -> str:
        return "department"

    app.dependency_overrides[get_hr_scope] = scoped_override(test_user, frozenset({own}))
    try:
        with (
            as_role({"hr:training:manage", "hr:org:read", "hr:position:read"}),
            patch(
                "app.platform.permission.repository.PermissionRepository"
                ".get_effective_data_scope",
                new=_department_scope,
            ),
        ):
            res = await client.get(_EDIT_OPTIONS)
            assert res.status_code == 200, res.text
            departments: list[str] = res.json()["data"]["departments"]
            assert {own, other, executive, admin} <= set(departments)
            assert departments.index(executive) < departments.index(admin)
            positions = {(p["department"], p["name"]) for p in res.json()["data"]["positions"]}
            assert {(own, "本部门岗"), (other, "范围外岗")} <= positions
            assert (own, "人事独有岗") not in positions

            org_departments = await client.get("/api/v1/hr/departments")
            assert org_departments.status_code == 200, org_departments.text
            assert {d["name"] for d in org_departments.json()["data"]} == {own}
            org_positions = await client.get("/api/v1/hr/positions")
            assert org_positions.status_code == 200, org_positions.text
            org_position_rows = org_positions.json()["data"]
            assert {(p["department"], p["name"]) for p in org_position_rows} == {(own, "人事独有岗")}
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_scoped_admin_moves_person_to_other_department(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：范围限本部门的培训管理员可以把本部门的人改成别的部门的体现部门和职位
    （以前下拉里选不到别的部门，直接调接口存也被数据范围拦成 403）。数据范围只管「能改谁」：
    改完这个人不在该管理员的名单里，再改就是 403。"""
    own, other = _rand("本部"), _rand("他部")
    profile = await _add_roster(db_session, own)
    url = f"/api/v1/hr/employee-sync/training-roster/{profile.employee_number}"

    app.dependency_overrides[get_hr_scope] = scoped_override(test_user, frozenset({own}))
    try:
        moved = await client.put(url, json={"department": other, "position": "范围外岗"})
        assert moved.status_code == 200, moved.text
        listed = await client.get(
            "/api/v1/hr/employee-sync/training-roster",
            params={"keyword": profile.employee_number},
        )
        assert listed.json()["data"] == []
        again = await client.put(url, json={"team": "一班"})
        assert again.status_code == 403, again.text
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)

    await db_session.flush()
    await db_session.refresh(profile)
    assert profile.department == other
    assert profile.position == "范围外岗"


async def test_roster_edit_ignores_name_and_actual_department(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：姓名、实际部门恒跟随员工档案（2026-12-10 用户口径），接口传了被忽略
    （对所有人，不再走受限 403），同笔其它字段照常保存；「能改谁」的范围校验照旧
    （范围外的人整笔 403）。"""
    own = _rand("本部")
    profile = await _add_roster(db_session, own)
    url = f"/api/v1/hr/employee-sync/training-roster/{profile.employee_number}"

    # 用完换回夹具默认的全量范围（不能直接 pop：真 get_hr_scope 要自己解析登录人）
    full_scope = app.dependency_overrides[get_hr_scope]
    app.dependency_overrides[get_hr_scope] = scoped_override(test_user, frozenset({own}))
    try:
        # 姓名、实际部门传了被忽略：200，同笔其它字段照常保存
        moved = await client.put(url, json={
            "name": "改过的名字", "actual_department": _rand("他部"), "team": "一班",
        })
        assert moved.status_code == 200, moved.text
    finally:
        app.dependency_overrides[get_hr_scope] = full_scope

    await db_session.flush()
    await db_session.refresh(profile)
    assert profile.name == "名单员工"                       # 恒跟随：手改被忽略
    assert profile.actual_department is None                # 恒跟随：手改被忽略
    assert profile.team == "一班"

    # 全量范围（夹具默认）的人同样改不了姓名、实际部门
    renamed = await client.put(url, json={"name": "人事更正", "actual_department": "新部门"})
    assert renamed.status_code == 200, renamed.text
    await db_session.flush()
    await db_session.refresh(profile)
    assert profile.name == "名单员工"
    assert profile.actual_department is None


# ─── 名单「员工状态」（在岗/产假/病假/事假） ───


async def test_update_roster_entry_work_status(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：名单编辑能改员工状态并在列表里原样带出；允许取值以外或清空 → 400
    带中文提示，且被拒那一笔里顺带提交的其它字段不落库。"""
    dept = _rand("状态部")
    profile = await _add_roster(db_session, dept)
    url = f"/api/v1/hr/employee-sync/training-roster/{profile.employee_number}"

    for work_status in ("产假", "病假", "事假", "在岗"):
        ok = await client.put(url, json={"work_status": work_status})
        assert ok.status_code == 200, ok.text
        listed = await client.get(
            "/api/v1/hr/employee-sync/training-roster",
            params={"keyword": profile.employee_number},
        )
        assert listed.json()["data"][0]["work_status"] == work_status

    bad = await client.put(url, json={"work_status": "年假", "team": "一班"})
    assert bad.status_code == 400, bad.text
    assert "员工状态" in bad.json()["message"]
    cleared = await client.put(url, json={"work_status": None})
    assert cleared.status_code == 400, cleared.text
    assert "不能为空" in cleared.json()["message"]

    await db_session.flush()
    await db_session.refresh(profile)
    assert profile.work_status == "在岗"
    assert profile.team != "一班"


async def test_training_roster_export_has_work_status_column(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """测试目标：「下载名单」的 Excel 有「员工状态」列、紧跟在「用工性质」后面
    （「人员状态」不出列），导出的值与名单上保存的一致。"""
    from io import BytesIO

    from openpyxl import load_workbook

    dept = _rand("导出部")
    profile = await _add_roster(db_session, dept)
    ok = await client.put(
        f"/api/v1/hr/employee-sync/training-roster/{profile.employee_number}",
        json={"work_status": "产假"},
    )
    assert ok.status_code == 200, ok.text

    res = await client.get(
        "/api/v1/hr/employee-sync/training-roster/export",
        params={"keyword": profile.employee_number},
    )
    assert res.status_code == 200, res.text
    sheet = load_workbook(BytesIO(res.content)).active
    assert sheet is not None
    rows = list(sheet.iter_rows(values_only=True))
    header = list(rows[0])
    column = header.index("员工状态")
    assert header[column - 1] == "用工性质"
    mine = [row for row in rows[1:] if row[header.index("工号")] == profile.employee_number]
    assert len(mine) == 1
    assert mine[0][column] == "产假"


async def test_training_roster_hides_personnel_status(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """测试目标：「人员状态」（在职/离职/试用期…）不在培训人员名单上体现——「下载名单」的
    Excel 没有这一列；但名单数据里照常保留（接口仍返回 status），花名册/个人培训登记表
    取人仍靠它排除离职——不显示不等于把数据弄丢。"""
    from io import BytesIO

    from openpyxl import load_workbook

    from app.modules.hr.service.training_person import load_export_people

    dept = _rand("隐状态部")
    left = await _add_roster(db_session, dept)
    left.status = "离职"
    await db_session.flush()

    res = await client.get(
        "/api/v1/hr/employee-sync/training-roster/export",
        params={"keyword": left.employee_number},
    )
    assert res.status_code == 200, res.text
    sheet = load_workbook(BytesIO(res.content)).active
    assert sheet is not None
    header = list(list(sheet.iter_rows(values_only=True))[0])
    assert "人员状态" not in header
    # 这个人本身照常导出（只是不带人员状态这一格）
    mine = [
        row for row in sheet.iter_rows(values_only=True)
        if row[header.index("工号")] == left.employee_number
    ]
    assert len(mine) == 1

    listed = await client.get(
        "/api/v1/hr/employee-sync/training-roster",
        params={"keyword": left.employee_number},
    )
    assert listed.status_code == 200, listed.text
    assert listed.json()["data"][0]["status"] == "离职"

    scope = HrAccessContext(
        user=test_user, data_scope="all", department=None, employee_number=None,
    )
    people, _dept = await load_export_people(db_session, scope, dept)
    assert left.employee_number not in {person.employee_number for person in people}


# ─── 名单跟随档案规则 ───


_FOLLOW_URL = "/api/v1/hr/employee-sync/training-roster/follow-config"


async def test_roster_follow_config_preview_save_and_validate(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """apply=false 只预览不保存；apply=true 保存并立即生效（名单 meta/行带跟随信息）；非法入参 400。

    断言一律相对「保存前」比较：KV 与开发库共享，不假设初始未配置。
    测试行的部门是随机名，部门规则扫不到真实名单。
    """
    dept = _rand("跟随部")
    profile = await _add_roster(db_session, dept)
    # 部门例外按员工档案的部门匹配、人数也按档案部门统计：给测试行配一个同部门的档案
    db_session.add(hr_models.Employee(
        name="名单员工", employee_number=profile.employee_number, department=dept,
        position="操作工", status="在职", hire_date=date(2024, 1, 1),
    ))
    # 只有名单行、档案里没有这个部门的旧部门名：不应出现在可选清单里
    stale = _rand("名单旧部")
    await _add_roster(db_session, stale)
    await db_session.flush()
    number = profile.employee_number
    original = await sync_config.load_roster_follow_config(db_session)
    try:
        before = (await client.get(_FOLLOW_URL)).json()["data"]
        assert [o["attr"] for o in before["followable"]] \
            == list(sync_config.ROSTER_FOLLOWABLE_FIELDS)
        # 恒跟随：人员状态（统计依赖）+ 姓名/实际部门（2026-12-10 起镜像档案）
        assert [o["attr"] for o in before["locked"]] == ["status", "name", "actual_department"]
        # 可选部门清单：员工档案里出现过的部门、带名单人数、不含兜底占位「未分类」，
        # 也不含只在名单上残留的旧部门名
        dept_names = {d["name"] for d in before["departments"]}
        assert all(d["count"] > 0 for d in before["departments"])
        assert "未分类" not in dept_names
        assert dept in dept_names
        assert stale not in dept_names

        # 预览：返回影响统计，规则不落库（例外映射必填，全量传入现有值）
        preview = await client.put(_FOLLOW_URL, json={
            "fields": sorted(set(before["fields"]) | {"level"}),
            "member_modes": before["member_modes"],
            "department_modes": before["department_modes"],
            "apply": False,
        })
        assert preview.status_code == 200, preview.text
        stats = preview.json()["data"]["preview"]
        assert stats["dry_run"] is True
        # 相对断言：共享库已持久化的全局字段（及名单与档案的既有漂移）会一并
        # 出现在预览统计里，不能假设只有 level；只保证不出现入参之外的字段
        assert set(stats["field_changes"]) <= set(before["fields"]) | {"level"}
        after_preview = (await client.get(_FOLLOW_URL)).json()["data"]
        assert after_preview["fields"] == before["fields"]

        # 保存并应用：全局字段原样保留；测试行所在部门设「全部跟随档案」，
        # 该行本人再设「全部手动」——人员例外覆盖部门例外，应用时不改动这一行
        fields = before["fields"]
        member_modes = {**before["member_modes"], number: "manual"}
        department_modes = {**before["department_modes"], dept: "follow"}
        saved = await client.put(_FOLLOW_URL, json={
            "fields": fields,
            "member_modes": member_modes,
            "department_modes": department_modes,
            "apply": True,
        })
        assert saved.status_code == 200, saved.text
        assert saved.json()["data"]["preview"]["dry_run"] is False
        data = (await client.get(_FOLLOW_URL)).json()["data"]
        assert data["fields"] == fields
        assert data["member_modes"] == member_modes
        assert data["exceptions"] == [
            *before["exceptions"],
            {"employee_number": number, "mode": "manual",
             "name": "名单员工", "department": dept},
        ]
        assert data["department_modes"] == department_modes
        assert data["department_exceptions"] == [
            *before["department_exceptions"],
            {"department": dept, "mode": "follow", "count": 1},
        ]
        assert dept not in {d["name"] for d in data["departments"]}  # 已配置的不再可选

        # 名单接口：meta 带全局跟随字段与可跟随范围，行带生效的例外模式及来源
        res = await client.get(
            "/api/v1/hr/employee-sync/training-roster",
            params={"keyword": number},
        )
        assert res.status_code == 200, res.text
        assert res.json()["meta"]["follow_fields"] == fields
        assert res.json()["meta"]["followable_fields"] == list(
            sync_config.ROSTER_FOLLOWABLE_FIELDS,
        )
        assert res.json()["data"][0]["follow_mode"] == "manual"
        assert res.json()["data"][0]["follow_source"] == "member"

        # 人员状态不开放配置；未知字段 / 未知部门模式 400
        bad = await client.put(_FOLLOW_URL, json={
            "fields": ["status"], "member_modes": {}, "department_modes": {}, "apply": False,
        })
        assert bad.status_code == 400
        assert "不可配置" in bad.json()["message"]
        bad_mode = await client.put(_FOLLOW_URL, json={
            "fields": [], "member_modes": {},
            "department_modes": {"研发部": "whatever"}, "apply": False,
        })
        assert bad_mode.status_code == 400
        assert "未知的部门跟随模式" in bad_mode.json()["message"]
        # 例外映射必填：缺省会静默清空整份例外清单，接口层直接 422
        missing_maps = await client.put(_FOLLOW_URL, json={"fields": ["department"], "apply": False})
        assert missing_maps.status_code == 422
    finally:
        await sync_config.save_roster_follow_config(db_session, original)


async def test_roster_follow_config_requires_full_scope(
    db_session: AsyncSession, test_user: User,
) -> None:
    """跟随规则全局生效（含全公司部门人数与例外人员姓名）：范围受限的管理员读写 403。"""
    import pytest

    from app.core.exceptions import ForbiddenException
    from app.modules.hr.employee_sync.routes import (
        RosterFollowConfigInput,
        get_roster_follow_config,
        save_roster_follow_config_route,
    )

    ctx = HrAccessContext(
        user=test_user, data_scope="department", department="研发部",
        employee_number=test_user.employee_no, scoped_departments=frozenset({"研发部"}),
    )
    with pytest.raises(ForbiddenException):
        await get_roster_follow_config(db_session, ctx)
    with pytest.raises(ForbiddenException):
        await save_roster_follow_config_route(
            RosterFollowConfigInput(fields=[], member_modes={}, department_modes={}, apply=False),
            db_session, ctx,
        )
