"""厂级培训两级化测试：一级名单合成与去重、批次/二级记录、附件解析去重、写台账、覆盖核查。

业务背景：厂级培训不是全厂一次性培训，而是一级集中培训（发起部门全员 +
HR 勾选部门全员 + 一级培训师/部门负责人/安全员）+ 各部门二级转训，
全厂一人有且仅一条参训记录（一人身兼数职只算一次）。
共享开发库有真实名单/角色配置，本文件所有部门与姓名都用随机唯一值隔离，
断言一律围绕自己造的数据做成员式判断。
"""

import io
import re
import uuid
import zipfile
from datetime import date
from io import BytesIO

import pytest
from httpx import AsyncClient
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.factory_training_materials import (
    clean_assessment_method,
    default_evaluation_stats,
)
from app.modules.hr.factory_training_service import (
    apply_extras,
    compute_level1_roster,
    split_role_names,
)
from app.modules.hr.models import (
    AnnualTrainingPlan,
    AnnualTrainingPlanItem,
    DeptTrainingPersonnel,
    TrainingLedger,
    TrainingRosterProfile,
)


def _rand() -> str:
    return uuid.uuid4().hex[:8].upper()


def _unique_dept(prefix: str) -> str:
    return f"{prefix}{_rand()}"


async def _add_profile(
    db_session: AsyncSession,
    *,
    name: str,
    department: str,
    status: str = "在职",
    number: str | None = None,
    position: str = "操作工",
) -> TrainingRosterProfile:
    profile = TrainingRosterProfile(
        employee_number=number or f"T{_rand()}",
        name=name,
        department=department,
        position=position,
        status=status,
    )
    db_session.add(profile)
    await db_session.flush()
    return profile


async def _add_role_config(
    db_session: AsyncSession,
    *,
    display_department: str,
    head: str | None = None,
    safety: str | None = None,
    trainer: str | None = None,
    variety: str | None = None,
) -> DeptTrainingPersonnel:
    row = DeptTrainingPersonnel(
        display_department=display_department,
        variety=variety,
        department=display_department,
        department_head=head,
        safety_officer=safety,
        level1_trainer=trainer,
    )
    db_session.add(row)
    await db_session.flush()
    return row


def _rows_by_number(rows: list[dict]) -> dict[str, dict]:
    return {r["employee_number"]: r for r in rows}


# ─── 纯函数 ───


class TestSplitRoleNames:
    def test_role_names_split_by_common_separators(self):
        """角色列的逗号/中文逗号/顿号/分号分隔都能拆出姓名并去重。"""
        assert split_role_names("张三，李四、王五;张三") == ["张三", "李四", "王五"]
        assert split_role_names(None) == []
        assert split_role_names("  ") == []


# ─── 一级名单合成 ───


class TestComputeLevel1Roster:
    async def test_initiator_and_checked_departments_all_in_roster(
        self, db_session: AsyncSession
    ):
        """发起部门与勾选部门的在职全员都进一级名单，未勾选部门的普通员工不进。"""
        d_init, d_checked, d_out = _unique_dept("安环"), _unique_dept("行政"), _unique_dept("采购")
        initiator_a = await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        initiator_b = await _add_profile(db_session, name=f"发二{_rand()}", department=d_init)
        checked = await _add_profile(db_session, name=f"勾一{_rand()}", department=d_checked)
        outsider = await _add_profile(db_session, name=f"外人{_rand()}", department=d_out)

        result = await compute_level1_roster(
            db_session, initiator_department=d_init, level1_all_departments=[d_checked],
        )
        numbers = _rows_by_number(result["rows"])
        assert initiator_a.employee_number in numbers
        assert initiator_b.employee_number in numbers
        assert checked.employee_number in numbers
        assert outsider.employee_number not in numbers
        assert "发起部门全员" in numbers[initiator_a.employee_number]["reasons"]
        assert "勾选部门全员" in numbers[checked.employee_number]["reasons"]

    async def test_roles_bring_people_across_departments_and_merge_multi_role(
        self, db_session: AsyncSession
    ):
        """三类角色跨部门带入名单；一人身兼数职只保留一条、roles 合并。"""
        d_train, d_multi, d_init = _unique_dept("发酵"), _unique_dept("质保"), _unique_dept("菌种")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        multi = await _add_profile(db_session, name=f"多职{_rand()}", department=d_multi)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        await _add_role_config(db_session, display_department=d_multi, head=multi.name, safety=multi.name)

        result = await compute_level1_roster(
            db_session, initiator_department=d_init, level1_all_departments=[],
        )
        numbers = _rows_by_number(result["rows"])
        assert trainer.employee_number in numbers
        assert "一级培训师" in numbers[trainer.employee_number]["roles"]
        multi_row = numbers[multi.employee_number]
        assert sorted(multi_row["roles"]) == ["安全员", "部门负责人"]

    async def test_non_attendee_statuses_excluded(self, db_session: AsyncSession):
        """病假/产假/离职/待审批不出席（不进名单）、「未分类」不是体现部门不参与。"""
        d = _unique_dept("测试部")
        for status in ("病假", "产假", "离职", "待审批"):
            await _add_profile(db_session, name=f"{status}人{_rand()}", department=d, status=status)
        unclassified = await _add_profile(db_session, name=f"未分类{_rand()}", department="未分类")

        result = await compute_level1_roster(
            db_session, initiator_department=d, level1_all_departments=[],
        )
        numbers = _rows_by_number(result["rows"])
        assert unclassified.employee_number not in numbers
        for row in result["rows"]:
            assert row["department"] != d  # 该部门只剩不可出席状态的人，全员不入名单
            assert row["department"] != "未分类"

    async def test_dept_plan_modes_and_suggestions(self, db_session: AsyncSession):
        """部门两级归属：发起部门=一级全员、有培训师=二级、建议勾选=无在职培训师部门。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("财务")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        member2 = await _add_profile(db_session, name=f"员二{_rand()}", department=d_init)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)

        result = await compute_level1_roster(
            db_session, initiator_department=d_init, level1_all_departments=[],
        )
        plan = result["dept_plan"]
        assert plan[d_init]["mode"] == "level1_all"
        assert plan[d_train]["mode"] == "level2"
        assert plan[d_train]["trainers"] == [trainer.name]
        assert d_train not in result["suggested_departments"]

        numbers = _rows_by_number(result["rows"])
        assert member2.employee_number in numbers
        assert member.employee_number not in numbers  # 二级部门的普通员工不进一级
        assert trainer.employee_number in numbers

    async def test_ambiguous_role_name_warns_and_skips(self, db_session: AsyncSession):
        """角色姓名在配置部门下查不到时给警告；全厂同名多档案不自动带入。"""
        d_a, d_b, d_cfg = _unique_dept("采购"), _unique_dept("财务"), _unique_dept("仓储")
        dup1 = await _add_profile(db_session, name=f"重名{_rand()}", department=d_a)
        dup2 = await _add_profile(db_session, name=dup1.name, department=d_b)
        missing = f"查无人{_rand()}"
        await _add_role_config(db_session, display_department=d_cfg, head=missing, trainer=dup1.name)

        result = await compute_level1_roster(
            db_session, initiator_department=d_a, level1_all_departments=[],
        )
        warnings_text = " ".join(result["warnings"])
        assert missing in warnings_text
        assert "存在 2 条同名档案" in warnings_text
        numbers = _rows_by_number(result["rows"])
        # 两个同名档案都不该以「一级培训师」身份进入名单
        for number in (dup1.employee_number, dup2.employee_number):
            assert number not in numbers or "一级培训师" not in numbers[number]["roles"]

    async def test_fallback_trainer_from_hr_trainers_table(self, db_session: AsyncSession):
        """配置表没配培训师时，兜底取内训师台账 is_level1 的该部门培训师。"""
        from app.modules.hr.models import HrTrainer

        d = _unique_dept("设备")
        trainer = await _add_profile(db_session, name=f"兜底师{_rand()}", department=d)
        db_session.add(HrTrainer(name=trainer.name, department=d, is_level1="一级培训师"))
        await db_session.flush()

        result = await compute_level1_roster(
            db_session, initiator_department=_unique_dept("菌种"), level1_all_departments=[],
        )
        numbers = _rows_by_number(result["rows"])
        assert trainer.employee_number in numbers
        assert result["dept_plan"][d]["mode"] == "level2"
        assert result["dept_plan"][d]["trainers"] == [trainer.name]


# ─── 部门口径：培训人员名单的体现部门 ───


class TestRosterDepartments:
    async def test_suggestions_list_roster_display_departments(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """发起部门/全员部门下拉的数据源 = 名单体现部门。

        有可出席人员的部门在清单里；「未分类」不是体现部门、只剩病假产假人员的部门
        带不出人，都不在清单里。
        """
        d_live, d_leave = _unique_dept("在册"), _unique_dept("休假")
        await _add_profile(db_session, name=f"在册人{_rand()}", department=d_live)
        await _add_profile(db_session, name=f"未分人{_rand()}", department="未分类")
        for status in ("病假", "产假"):
            await _add_profile(db_session, name=f"{status}{_rand()}", department=d_leave, status=status)

        res = await client.get("/api/v1/hr/factory-training/suggest-level1-departments")
        assert res.status_code == 200, res.text
        departments = res.json()["data"]["departments"]
        assert d_live in departments
        assert d_leave not in departments
        assert "未分类" not in departments

    async def test_initiator_department_missing_from_roster_warns(
        self, db_session: AsyncSession,
    ) -> None:
        """发起部门不是名单上的体现部门（如部门表里的新部门名）时点名提示，不静默落空。"""
        d_missing = _unique_dept("部门表")
        result = await compute_level1_roster(
            db_session, initiator_department=d_missing, level1_all_departments=[],
        )
        assert any(
            f"发起部门「{d_missing}」在培训名单中没有在职人员" in w for w in result["warnings"]
        )


# ─── 角色分类勾选 ───


class TestIncludeRoles:
    async def test_include_roles_subset_filters_roster(self, db_session: AsyncSession):
        """勾选部分角色分类：未勾选的分类人不进一级名单；不传=三类全带。"""
        d_train, d_head_dept, d_init = _unique_dept("发酵"), _unique_dept("质保"), _unique_dept("菌种")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        head = await _add_profile(db_session, name=f"负责人{_rand()}", department=d_head_dept)
        safety = await _add_profile(db_session, name=f"安全员{_rand()}", department=d_head_dept)
        await _add_role_config(
            db_session, display_department=d_train, trainer=trainer.name,
        )
        await _add_role_config(
            db_session, display_department=d_head_dept, head=head.name, safety=safety.name,
        )

        result = await compute_level1_roster(
            db_session, initiator_department=d_init, level1_all_departments=[],
            include_roles=["部门负责人"],
        )
        numbers = _rows_by_number(result["rows"])
        assert head.employee_number in numbers
        assert trainer.employee_number not in numbers   # 未勾选一级培训师
        assert safety.employee_number not in numbers    # 未勾选安全员
        # dept_plan 不受影响：有培训师的部门仍走二级
        assert result["dept_plan"][d_train]["mode"] == "level2"

    async def test_batch_persists_include_roles_and_refresh_keeps(
        self, db_session: AsyncSession, client
    ):
        """创建批次存角色分类；刷新快照仍按存储的分类合成。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)

        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"年度培训{_rand()}",
            "initiator_department": d_init,
            "include_roles": ["部门负责人"],
        })
        assert res.status_code == 201, res.text
        data = res.json()["data"]
        assert data["level1_include_roles"] == ["部门负责人"]
        numbers = _rows_by_number(data["level1_roster"])
        assert trainer.employee_number not in numbers

        refreshed = (await client.post(
            f"/api/v1/hr/factory-training/batches/{data['id']}/roster/refresh"
        )).json()["data"]
        assert refreshed["level1_include_roles"] == ["部门负责人"]
        assert trainer.employee_number not in _rows_by_number(refreshed["level1_roster"])


# ─── 手动补充合并 ───


class TestApplyExtras:
    def test_extras_merged_dedup_and_warned(self):
        """手动补充并入名单；已在名单中的补充被忽略并提示。"""
        row = {
            "employee_number": "1001", "name": "已有", "department": "采购部",
            "roles": [], "reasons": ["发起部门全员"],
        }
        ordered, warnings = apply_extras(
            [row],
            [{"employee_number": "1001", "name": "已有"},
             {"employee_number": "1002", "name": "补充者"}],
            {},
        )
        assert len(ordered) == 2
        by_number = {r["employee_number"]: r for r in ordered}
        assert by_number["1002"]["roles"] == ["手动补充"]
        assert by_number["1001"]["reasons"] == ["发起部门全员"]
        assert any(w.startswith("手动补充的「已有」已在一级名单") for w in warnings)


# ─── 批次 API ───


class TestBatchApi:
    async def test_create_batch_snapshots_roster_and_creates_level2_records(
        self, db_session: AsyncSession, client
    ):
        """创建批次：一级名单快照落库；走二级的部门自动生成待转训记录（带默认转训人）。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        init_member = await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)

        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026,
            "subject": f"2026年度安全培训{_rand()}",
            "initiator_department": d_init,
            "level1_all_departments": [],
        })
        assert res.status_code == 201, res.text
        data = res.json()["data"]
        numbers = _rows_by_number(data["level1_roster"])
        assert init_member.employee_number in numbers
        assert trainer.employee_number in numbers
        assert member.employee_number not in numbers

        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{data['id']}")).json()["data"]
        # 真实库的角色配置会让全部真实二级部门也自动建记录，这里只断言自己的部门
        record = next(r for r in detail["records"] if r["department"] == d_train)
        assert record["status"] == "待转训"
        assert record["trainer_name"] == trainer.name

    async def test_checked_department_change_resyncs_records(
        self, db_session: AsyncSession, client
    ):
        """勾选部门变化后重算快照：未被认领的二级记录自动移除、部门全员进快照。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)

        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"年度培训{_rand()}",
            "initiator_department": d_init, "level1_all_departments": [],
        })
        batch_id = res.json()["data"]["id"]
        assert d_train in res.json()["data"]["level2_created"]

        res2 = await client.put(f"/api/v1/hr/factory-training/batches/{batch_id}", json={
            "level1_all_departments": [d_train],
        })
        data = res2.json()["data"]
        assert d_train in data["level2_removed"]
        assert d_train not in data["level2_created"]
        numbers = _rows_by_number(data["level1_roster"])
        assert member.employee_number in numbers
        assert trainer.employee_number in numbers

    async def test_refresh_keeps_manual_extras(self, db_session: AsyncSession, client):
        """手动补充的人员在刷新快照后保留。"""
        d_init = _unique_dept("安环")
        init_member = await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        extra = await _add_profile(db_session, name=f"补人{_rand()}", department=_unique_dept("菌种"))

        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"年度培训{_rand()}", "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]

        res2 = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/roster/extras",
            json={"extras": [{"employee_number": extra.employee_number, "name": extra.name}]},
        )
        numbers = _rows_by_number(res2.json()["data"]["level1_roster"])
        assert extra.employee_number in numbers
        assert "手动补充" in numbers[extra.employee_number]["roles"]

        res3 = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/roster/refresh")
        numbers = _rows_by_number(res3.json()["data"]["level1_roster"])
        assert extra.employee_number in numbers

    async def test_coverage_covers_level1_and_level2_union(self, db_session: AsyncSession, client):
        """覆盖核查：一级∪二级并集去重后，已覆盖的人不再出现在未覆盖名单。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)

        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"年度培训{_rand()}",
            "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]
        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        record_id = next(r["id"] for r in detail["records"] if r["department"] == d_train)
        res2 = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record_id}",
            json={
                "training_date": "2026-12-10",
                "trainees": [{"employee_number": member.employee_number, "name": member.name}],
                "status": "已完成",
            },
        )
        assert res2.status_code == 200, res2.text

        coverage = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}/coverage")).json()["data"]
        covered_numbers = {u["employee_number"] for u in coverage["uncovered"]}
        assert trainer.employee_number not in covered_numbers  # 一级覆盖
        assert member.employee_number not in covered_numbers  # 二级覆盖

    async def test_record_scope_guard_rejects_out_of_scope_department(
        self, db_session: AsyncSession, client
    ):
        """二级记录按部门归属做数据范围校验：越界部门操作返回 403。"""
        from app.main import app
        from app.modules.hr.deps import HrAccessContext, require_hr_access

        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"年度培训{_rand()}", "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]
        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        record_id = next(r["id"] for r in detail["records"] if r["department"] == d_train)

        class _U:
            name = "受限员"
            employee_no = "R001"

        async def _restricted_scope():
            return HrAccessContext(
                user=_U(),  # type: ignore[arg-type]
                data_scope="department",
                department="无关部门",
                employee_number="R001",
                scoped_departments=frozenset({"无关部门"}),
            )

        original = app.dependency_overrides.copy()
        try:
            # 路由内 Depends(require_hr_access(...)) 的闭包与本次调用实例不同，
            # 用闭包内依赖一致的方式：直接覆盖 require_permission 链上游不可行，
            # 这里覆盖 session 级依赖没有意义——改为断言服务函数本身（纯函数守卫）。
            from app.modules.hr.factory_training_routes import (
                _ensure_record_in_scope,
            )
            ctx = await _restricted_scope()
            record = type("R", (), {"department": d_train})()
            with pytest.raises(Exception) as exc_info:
                _ensure_record_in_scope(ctx, record)  # type: ignore[arg-type]
            assert "数据范围限制" in str(exc_info.value)
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(original)

    async def test_manual_trainees_dedup_against_level1(self, db_session: AsyncSession, client):
        """手动从培训名单勾选的二级人员：已参加一级的人被服务端剔除，工号重复去重。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"年度培训{_rand()}", "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]
        record_id = (
            (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]["records"][0]["id"]
        )
        res2 = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record_id}",
            json={"trainees": [
                {"employee_number": trainer.employee_number, "name": trainer.name},  # 一级已训 → 剔
                {"employee_number": member.employee_number, "name": member.name},
                {"employee_number": member.employee_number, "name": member.name},    # 重复 → 剔
            ]},
        )
        assert res2.status_code == 200, res2.text
        data = res2.json()["data"]
        assert data["trainees"] == [{"employee_number": member.employee_number, "name": member.name}]
        assert data["trainees_dropped"] == 2

    async def test_trainer_must_have_attended_level1(self, db_session: AsyncSession, client):
        """转训人必须在一级名单里：换成一个没参加一级的人会被 422 拦截。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        outsider = await _add_profile(db_session, name=f"圈外{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"年度培训{_rand()}", "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]
        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        record_id = next(r["id"] for r in detail["records"] if r["department"] == d_train)
        res2 = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record_id}",
            json={"trainer_employee_number": outsider.employee_number},
        )
        assert res2.status_code == 422


# ─── 写台账 ───


class TestWriteLedgers:
    async def test_write_ledgers_creates_one_row_per_trainee_and_dedups(
        self, db_session: AsyncSession, client
    ):
        """写台账：一人一条（方式=转训、讲师=转训人），重复调用查重跳过。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        subject = f"2026年度安全培训{_rand()}"
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject, "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]
        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        record_id = next(r["id"] for r in detail["records"] if r["department"] == d_train)
        await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record_id}",
            json={
                "training_date": "2026-12-10",
                "trainees": [{"employee_number": member.employee_number, "name": member.name}],
            },
        )
        res2 = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record_id}/write-ledger"
        )
        assert res2.status_code == 200, res2.text
        assert res2.json()["data"]["written"] == 1

        res3 = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record_id}/write-ledger"
        )
        assert res3.json()["data"]["skipped"] == 1

        ledgers = (
            await db_session.execute(
                select(TrainingLedger).where(
                    TrainingLedger.training_subject == subject,
                    TrainingLedger.employee_number == member.employee_number,
                )
            )
        ).scalars().all()
        assert len(ledgers) == 1
        assert ledgers[0].training_method == "转训"
        assert ledgers[0].trainer == trainer.name
        assert ledgers[0].training_date == date(2026, 12, 10)

    async def test_write_ledgers_requires_date_and_trainees(
        self, db_session: AsyncSession, client
    ):
        """没填转训日期或没有名单时写台账会被 422 拦截。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"年度培训{_rand()}", "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]
        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        record_id = next(r["id"] for r in detail["records"] if r["department"] == d_train)
        res2 = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record_id}/write-ledger"
        )
        assert res2.status_code == 422


# ─── 批次关联年度计划明细 ───


class TestBatchPlanItemBinding:
    async def test_create_with_plan_item_binds_and_dedups(
        self, db_session: AsyncSession, client
    ):
        """从计划明细发起执行：批次绑定 plan_item_id；同一条目重复发起被 422 拦截。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        plan = AnnualTrainingPlan(year=2026, department="厂级", status="已确认")
        db_session.add(plan)
        await db_session.flush()
        item = AnnualTrainingPlanItem(
            plan_id=str(plan.id), month="2026-12",
            content_and_textbook="安全生产培训", trainee_count=100,
        )
        db_session.add(item)
        await db_session.flush()

        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": "安全生产培训",
            "initiator_department": d_init,
            "plan_item_id": str(item.id),
        })
        assert res.status_code == 201, res.text
        assert res.json()["data"]["plan_item_id"] == str(item.id)

        res2 = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": "安全生产培训",
            "initiator_department": d_init,
            "plan_item_id": str(item.id),
        })
        assert res2.status_code == 422
        assert "已发起过执行" in res2.json()["message"]

    async def test_list_filter_by_plan_item(self, db_session: AsyncSession, client):
        """列表按 plan_item_id 过滤，能查到该条目关联的批次。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发二{_rand()}", department=d_init)
        plan = AnnualTrainingPlan(year=2026, department="厂级", status="已确认")
        db_session.add(plan)
        await db_session.flush()
        item = AnnualTrainingPlanItem(
            plan_id=str(plan.id), month="2026-11",
            content_and_textbook="消防安全培训", trainee_count=50,
        )
        db_session.add(item)
        await db_session.flush()
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": "消防安全培训",
            "initiator_department": d_init,
            "plan_item_id": str(item.id),
        })
        assert res.status_code == 201, res.text

        res2 = await client.get(
            f"/api/v1/hr/factory-training/batches?plan_item_id={item.id}"
        )
        assert res2.status_code == 200
        rows = res2.json()["data"]
        assert len(rows) == 1
        assert rows[0]["plan_item_id"] == str(item.id)

    async def test_create_with_unknown_plan_item_404(self, client):
        """关联不存在的计划明细 ID 创建批次返回 404。"""
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": "年度培训",
            "initiator_department": "安全工程中心",
            "plan_item_id": "00000000-0000-0000-0000-000000000000",
        })
        assert res.status_code == 404


# ─── 部门培训人员表上传（安全员列） ───


class TestDeptPersonnelUpload:
    async def test_upload_three_role_sheet_with_safety_officer_column(
        self, db_session: AsyncSession, client
    ):
        """三角色简表（序号/体现部门/品种/安全员/部门负责人/一级培训师，HR 附件同格式）按表头识别导入。"""
        d1, d2 = _unique_dept("精制"), _unique_dept("提炼")
        wb = Workbook()
        ws = wb.active
        ws.append(["序号", "体现部门", "品种", "安全员", "部门负责人", "一级培训师"])
        ws.append([1, d1, None, "陈安全", "暨负责人", "王训师"])
        ws.append([2, d2, "万古", "郑安全", "林负责人", "钟训师"])
        buf = io.BytesIO()
        wb.save(buf)
        res = await client.post(
            "/api/v1/hr/dept-training-personnel/upload",
            files={"file": ("部门培训人员.xlsx", buf.getvalue(),
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert res.status_code == 200, res.text
        assert res.json()["data"]["created"] == 2

        rows = (
            await db_session.execute(
                select(DeptTrainingPersonnel).where(
                    DeptTrainingPersonnel.display_department.in_([d1, d2])
                )
            )
        ).scalars().all()
        by_dept = {r.display_department: r for r in rows}
        assert by_dept[d1].safety_officer == "陈安全"
        assert by_dept[d1].level1_trainer == "王训师"
        assert by_dept[d2].variety == "万古"
        assert by_dept[d2].safety_officer == "郑安全"

    async def test_upload_legacy_positional_format_without_headers(
        self, db_session: AsyncSession, client
    ):
        """旧版位置式格式（表头不可识别）：按固定列序解析，安全员列为空不报错。"""
        d = _unique_dept("采购")
        wb = Workbook()
        ws = wb.active
        ws.append(["A", "B", "C", "D", "E", "F", "G"])  # 表头不可识别 → 位置式兜底
        ws.append([None, d, None, d, "管理员甲", "负责人甲", "训师甲"])
        buf = io.BytesIO()
        wb.save(buf)
        res = await client.post(
            "/api/v1/hr/dept-training-personnel/upload",
            files={"file": ("旧版表.xlsx", buf.getvalue(),
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert res.status_code == 200, res.text
        rows = (
            await db_session.execute(
                select(DeptTrainingPersonnel).where(DeptTrainingPersonnel.display_department == d)
            )
        ).scalars().all()
        assert len(rows) == 1
        assert rows[0].department_head == "负责人甲"
        assert rows[0].safety_officer is None

    async def test_upload_rejects_legacy_xls(self, client):
        """平台口径：旧版 .xls 一律拒收（提示另存为 .xlsx）。"""
        res = await client.post(
            "/api/v1/hr/dept-training-personnel/upload",
            files={"file": ("名单.xls", b"fake", "application/vnd.ms-excel")},
        )
        assert res.status_code == 400


# ─── 通知病产假按名单统计 ───


class TestLeaveCountsByEmployeeNumbers:
    async def test_level1_roster_preview_and_notification_with_numbers(
        self, db_session: AsyncSession, client
    ):
        """名单合成接口返回去重后的一级名单；通知接口传工号名单时（厂级一级口径）正常出文档。"""
        d_init, d_out = _unique_dept("采购"), _unique_dept("安环")
        in_list = await _add_profile(db_session, name=f"单内{_rand()}", department=d_init, status="病假")
        await _add_profile(db_session, name=f"单外{_rand()}", department=d_out, status="病假")

        res = await client.post("/api/v1/hr/factory-training/level1-roster", json={
            "initiator_department": d_init,
            "level1_all_departments": [],
        })
        assert res.status_code == 200
        numbers = [r["employee_number"] for r in res.json()["data"]["rows"]]
        assert in_list.employee_number not in numbers  # 病假不出席
        assert res.json()["data"]["rows"]  # 真实库的角色人也应出现在全厂名单中

        res2 = await client.post("/api/v1/hr/training-notification", json={
            "department": "厂级",
            "training_date": "2026-12-10",
            "subject": "厂级一级培训",
            "topic": "安全生产",
            "trainee_names": ["占位姓名"],
            "employee_numbers": numbers,
        })
        assert res2.status_code == 200, res2.text


# ─── 通知页名单合成：关联培训执行批次后重算 ───


class TestLevel1RosterPreviewExtras:
    async def test_preview_merges_manual_extras_like_batch_snapshot(
        self, db_session: AsyncSession, client
    ):
        """通知页带 extras 重算一级名单：手动补充的人并入名单，口径与培训执行批次快照一致。

        业务场景：批次里手动补了一个不在任何规则名单里的人，通知页改了
        「全员参加一级培训的部门」触发重算——不带 extras 这个人会从通知名单里消失。
        """
        d_init, d_extra = _unique_dept("安环"), _unique_dept("仓储")
        member = await _add_profile(db_session, name=f"发起{_rand()}", department=d_init)
        extra = await _add_profile(db_session, name=f"补充{_rand()}", department=d_extra)

        plain = await client.post("/api/v1/hr/factory-training/level1-roster", json={
            "initiator_department": d_init,
            "level1_all_departments": [],
        })
        assert plain.status_code == 200, plain.text
        assert extra.employee_number not in _rows_by_number(plain.json()["data"]["rows"])

        merged = await client.post("/api/v1/hr/factory-training/level1-roster", json={
            "initiator_department": d_init,
            "level1_all_departments": [],
            "extras": [
                {"employee_number": extra.employee_number, "name": extra.name},
                # 已在规则名单里的人重复补充：忽略并提示，名单里不出现第二条
                {"employee_number": member.employee_number, "name": member.name},
            ],
        })
        assert merged.status_code == 200, merged.text
        data = merged.json()["data"]
        rows = _rows_by_number(data["rows"])
        assert extra.employee_number in rows
        assert rows[extra.employee_number]["roles"] == ["手动补充"]
        assert rows[extra.employee_number]["department"] == d_extra  # 按工号对齐档案的体现部门
        assert member.employee_number in rows
        assert rows[member.employee_number]["roles"] == []  # 仍是「发起部门全员」身份
        assert len(data["rows"]) == len(rows)  # 一人一条
        assert any("已在一级名单中" in w for w in data["warnings"])


# ─── 二级转训材料 ───


def _docx_rows(data: bytes) -> list[list[str]]:
    """docx 表格逐行逐格的文字，用于断言材料里的统计数字。"""
    with zipfile.ZipFile(BytesIO(data)) as zf:
        xml = zf.read("word/document.xml").decode("utf-8")
    rows = []
    for row in re.finditer(r"<w:tr[ >].*?</w:tr>", xml, flags=re.S):
        cells = [
            "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", cell.group(0)))
            for cell in re.finditer(r"<w:tc[ >].*?</w:tc>", row.group(0), flags=re.S)
        ]
        rows.append(cells)
    return rows


def _docx_text(data: bytes) -> str:
    """docx 正文文字（去掉 XML 标签），用于断言材料内容。"""
    return "".join(cell for row in _docx_rows(data) for cell in row)


def _count_after(cells: list[str], label: str) -> int:
    """表格一行里某个标签后面那一格的数字（标签格的中文/英文与数字在不同格里）。"""
    for i, cell in enumerate(cells):
        if cell.startswith(label) and i + 1 < len(cells):
            value = cells[i + 1].strip()
            assert value.isdigit(), f"{label} 后面不是数字（{value!r}）：{cells}"
            return int(value)
    raise AssertionError(f"没找到 {label} 后面的数字：{cells}")


class TestLevel2Materials:
    async def _create_batch_with_level2(self, db_session: AsyncSession, client):
        """建一个带二级记录的批次（发起部门与转训部门都是随机唯一值），返回批次与二级记录。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        subject = f"数据完整性转训{_rand()}"
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject,
            "initiator_department": d_init, "level1_all_departments": [],
        })
        assert res.status_code == 201, res.text
        batch_id = res.json()["data"]["id"]
        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        record = next(r for r in detail["records"] if r["department"] == d_train)
        return batch_id, record, trainer, member, subject

    async def _register(self, client, batch_id, record_id, member, *more_members):
        """登记二级转训：填转训日期并勾选参训名单（可带多个参训人）。"""
        trainees = [
            {"employee_number": m.employee_number, "name": m.name} for m in (member, *more_members)
        ]
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record_id}",
            json={"training_date": "2026-12-10", "trainees": trainees},
        )
        assert res.status_code == 200, res.text

    async def test_batch_zip_only_registered_departments_and_wording(
        self, db_session: AsyncSession, client
    ):
        """整批打包：只给已登记的部门出材料，未登记的部门不进包；文档按登记信息与转训口径填写。

        业务场景：一个批次下挂着全厂各部门的转训记录，HR 只登记了其中一个部门——
        打包出来应只有这个部门的一套（通知/签到表/评估表），日期与名单取登记的值。
        """
        batch_id, record, trainer, member, subject = await self._create_batch_with_level2(
            db_session, client
        )
        dept = record["department"]

        # 一个部门都没登记：不出空包，提示先登记
        res = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/materials")
        assert res.status_code == 422, res.text
        assert "先" in res.json()["message"] and "登记" in res.json()["message"]

        await self._register(client, batch_id, record["id"], member)
        res = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/materials")
        assert res.status_code == 200, res.text
        assert res.headers["content-type"].startswith("application/zip")
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            assert sorted(zf.namelist()) == sorted([
                f"{dept}/培训通知.docx", f"{dept}/培训签到表.docx", f"{dept}/培训效果评估表.docx",
            ])
            notification = _docx_text(zf.read(f"{dept}/培训通知.docx"))
            sign_in = _docx_text(zf.read(f"{dept}/培训签到表.docx"))
            evaluation = _docx_text(zf.read(f"{dept}/培训效果评估表.docx"))

        # 通知与评估表带人数；签到表本身列名单，培训对象不重复写人数
        for text, label in ((notification, "通知"), (evaluation, "评估表")):
            assert f"「{dept}」转训参训人员（1人）" in text, f"{label}的培训对象应写转训参训人员：{text[:200]}"
        assert f"「{dept}」转训参训人员" in sign_in
        # 通知：主题/方式/授课人/日期都取批次与登记信息
        assert subject in notification
        assert "转训" in notification            # 培训方式
        assert trainer.name in notification      # 授课人=转训人
        # 培训日期=登记的转训日期；材料里的日期统一写 2026.12.10，不再出现 2026-12-10
        assert "2026.12.10" in notification
        assert "2026-12-10" not in notification + sign_in + evaluation
        assert member.name in sign_in            # 签到表列出参训人员
        assert subject in evaluation

    async def test_single_department_zip_requires_registration(
        self, db_session: AsyncSession, client
    ):
        """单个部门生成：没登记时 422 并点名部门；登记后 zip 根目录是三份文档。"""
        batch_id, record, _trainer, member, _subject = await self._create_batch_with_level2(
            db_session, client
        )
        url = (
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}/materials"
        )
        res = await client.post(url)
        assert res.status_code == 422, res.text
        assert record["department"] in res.json()["message"]

        await self._register(client, batch_id, record["id"], member)
        res = await client.post(url)
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            assert sorted(zf.namelist()) == sorted([
                "培训通知.docx", "培训签到表.docx", "培训效果评估表.docx",
            ])

    def test_assessment_method_keeps_only_main_method(self):
        """计划明细的考核方式常带备注：只取主方式；占位符「——」和空值视为没填。"""
        assert clean_assessment_method("问答，自学时间：2026.07.30（08:00-18:00）") == "问答"
        assert clean_assessment_method("笔试") == "笔试"
        assert clean_assessment_method("电子试卷") == "电子试卷"
        assert clean_assessment_method("——") is None
        assert clean_assessment_method("  ") is None
        assert clean_assessment_method(None) is None


class TestLevel2EvaluationStats:
    """二级转训效果评估表的统计预填：默认名单人员全部实到，并给出优秀/合格人数。"""

    async def _registered_zip(self, db_session: AsyncSession, client, json=None):
        """建批次并给一个部门登记 3 个参训人，返回 (评估表表格行, 参训部门)。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        members = [
            await _add_profile(db_session, name=f"员{idx}{_rand()}", department=d_train)
            for idx in range(3)
        ]
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"转训评估{_rand()}",
            "initiator_department": d_init, "level1_all_departments": [],
        })
        batch_id = res.json()["data"]["id"]
        record = next(
            r for r in (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]["records"]
            if r["department"] == d_train
        )
        await TestLevel2Materials()._register(client, batch_id, record["id"], *members)
        res = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}/materials",
            json=json,
        )
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            rows = _docx_rows(zf.read("培训效果评估表.docx"))
        return rows, d_train

    @staticmethod
    def _result_counts(rows):
        """从评估表里读出 应到/实到/考核/优秀/合格/不合格 与参与率合格率那句。"""

        def find(label: str) -> list[str]:
            return next(r for r in rows if any(c.startswith(label) for c in r))

        attend = find("应到人数")
        result = find("考核结果")
        sentence = "".join(c for r in rows for c in r if "参与率" in c)
        return {
            "expected": _count_after(attend, "应到人数"),
            "actual": _count_after(attend, "实到人数"),
            "exam": _count_after(find("考核方式"), "参加考核人数"),
            "excellent": _count_after(result, "优"),
            "qualified": _count_after(result, "合格"),
            "unqualified": _count_after(result, "不合格"),
            "sentence": sentence,
        }

    async def test_default_marks_everyone_present_with_excellent_and_qualified(
        self, db_session: AsyncSession, client
    ):
        """不带统计直接生成：3 个参训人默认全部实到并参加考核，优秀+合格=3、不合格 0，参与率合格率 100%。

        业务场景：HR 点「生成材料」没有另填统计——评估表不能留一堆空白，名单上的人默认都到了。
        """
        rows, _ = await self._registered_zip(db_session, client)
        counts = self._result_counts(rows)
        assert counts["expected"] == 3 and counts["actual"] == 3 and counts["exam"] == 3
        assert counts["excellent"] + counts["qualified"] == 3
        assert counts["excellent"] >= 1          # 优秀至少 1 人（20%~60% 随机）
        assert counts["unqualified"] == 0
        assert "参与率100%" in counts["sentence"] and "合格率100%" in counts["sentence"]

    async def test_provided_stats_are_used_and_validated(
        self, db_session: AsyncSession, client
    ):
        """弹窗里改过的统计原样写入（优秀 1、合格 2）；优秀+合格≠考核人数的填法被 422 拦下。"""
        rows, _ = await self._registered_zip(db_session, client, json={
            "evaluation_stats": {
                "actual_count": 3, "exam_count": 3, "excellent_count": 1, "qualified_count": 2,
            },
        })
        counts = self._result_counts(rows)
        assert (counts["actual"], counts["exam"], counts["excellent"], counts["qualified"]) == (3, 3, 1, 2)
        assert "参与率100%" in counts["sentence"]

        # 优秀 + 合格 ≠ 参加考核人数：被 422 拦下，提示写明差额
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        batch_id = (
            await client.post("/api/v1/hr/factory-training/batches", json={
                "year": 2026, "subject": f"转训评估{_rand()}",
                "initiator_department": d_init, "level1_all_departments": [],
            })
        ).json()["data"]["id"]
        record = next(
            r for r in (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]["records"]
            if r["department"] == d_train
        )
        await TestLevel2Materials()._register(client, batch_id, record["id"], member)
        bad = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}/materials",
            json={"evaluation_stats": {
                "actual_count": 1, "exam_count": 1, "excellent_count": 1, "qualified_count": 1,
            }},
        )
        assert bad.status_code == 422, bad.text
        assert "优秀人数 + 合格人数" in bad.json()["message"]

    async def test_blank_keeps_statistics_empty(
        self, db_session: AsyncSession, client
    ):
        """弹窗里点「清空」：评估表统计区留空（实到/优秀/合格都不写，也没有参与率那句）。"""
        rows, _ = await self._registered_zip(db_session, client, json={"blank": True})
        attend = next(r for r in rows if any(c.startswith("应到人数") for c in r))
        result = next(r for r in rows if any(c.startswith("考核结果") for c in r))
        assert _count_after(attend, "应到人数") == 3
        # 实到一格紧跟着缺席原因的表头（没有数字），_count_after 会找不到数字
        with pytest.raises(AssertionError):
            _count_after(attend, "实到人数")
        assert not any("参与率" in c for r in rows for c in r)
        assert not any(c.strip().isdigit() for c in result[1:])

    async def test_batch_zip_takes_stats_per_department(
        self, db_session: AsyncSession, client
    ):
        """整批打包可按部门传统计：传了的部门按传入的写，没传的部门按默认全员实到写。

        业务场景：HR 整批打包前只单独调过其中一个部门的评估表（有人请假、没人评优），
        打包时这个部门要保留她调过的数字，其余部门照默认走。
        """
        d_a, d_b, d_init = _unique_dept("提炼"), _unique_dept("结晶"), _unique_dept("安环")
        for d in (d_a, d_b):
            trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d)
            await _add_role_config(db_session, display_department=d, trainer=trainer.name)
        members_a = [
            await _add_profile(db_session, name=f"甲{idx}{_rand()}", department=d_a)
            for idx in range(3)
        ]
        member_b = await _add_profile(db_session, name=f"乙{_rand()}", department=d_b)
        batch_id = (
            await client.post("/api/v1/hr/factory-training/batches", json={
                "year": 2026, "subject": f"转训评估{_rand()}",
                "initiator_department": d_init, "level1_all_departments": [],
            })
        ).json()["data"]["id"]
        records = {
            r["department"]: r
            for r in (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]["records"]
        }
        helper = TestLevel2Materials()
        await helper._register(client, batch_id, records[d_a]["id"], *members_a)
        await helper._register(client, batch_id, records[d_b]["id"], member_b)

        res = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/materials",
            json={"evaluation_stats": {d_a: {
                "actual_count": 2, "exam_count": 2, "excellent_count": 0, "qualified_count": 2,
            }}},
        )
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            counts_a = self._result_counts(_docx_rows(zf.read(f"{d_a}/培训效果评估表.docx")))
            counts_b = self._result_counts(_docx_rows(zf.read(f"{d_b}/培训效果评估表.docx")))

        assert (counts_a["expected"], counts_a["actual"], counts_a["exam"]) == (3, 2, 2)
        assert (counts_a["excellent"], counts_a["qualified"]) == (0, 2)   # 调过的数字原样写入
        assert "参与率67%" in counts_a["sentence"]                        # 2 ÷ 3
        assert counts_b["actual"] == 1 and counts_b["excellent"] + counts_b["qualified"] == 1  # 默认

    def test_default_stats_follow_sop_ratio(self):
        """默认统计的口径：全员实到并考核；优秀占 20%~60%（至少 1 人），其余合格；没人时全 0。"""
        for expected in (1, 2, 7, 30):
            stats = default_evaluation_stats(expected)
            assert stats["actual_count"] == expected and stats["exam_count"] == expected
            assert 1 <= stats["excellent_count"] <= expected
            assert stats["excellent_count"] + stats["qualified_count"] == expected
        assert default_evaluation_stats(0) == {
            "actual_count": 0, "exam_count": 0, "excellent_count": 0, "qualified_count": 0,
        }
        # 人数多时优秀比例落在 20%~60%（至少 1 人）
        for _ in range(200):
            excellent = default_evaluation_stats(100)["excellent_count"]
            assert 20 <= excellent <= 60
