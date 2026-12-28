"""厂级培训两级化测试：一级名单合成与去重、批次/二级记录、写台账、覆盖核查、材料、转训通知。

业务背景：厂级培训不是全厂一次性培训，而是一级集中培训（发起部门全员 +
HR 勾选部门全员 + 一级培训师/部门负责人/安全员）+ 各部门二级转训，
全厂一人有且仅一条参训记录（一人身兼数职只算一次）；
授课人（年度计划「培训师」列）不是学员，一级、二级名单都不进；
参加一级培训的角色人自动成为该部门的二级培训师。
共享开发库有真实名单/角色配置，本文件所有部门与姓名都用随机唯一值隔离，
断言一律围绕自己造的数据做成员式判断。
"""

import io
import re
import uuid
import zipfile
from datetime import date
from io import BytesIO
from typing import Any

import pytest
from httpx import AsyncClient
from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.hr.models import (
    AnnualTrainingPlan,
    AnnualTrainingPlanItem,
    DeptTrainingPersonnel,
    FactoryTrainingBatch,
    FactoryTrainingDeptRecord,
    TrainingLedger,
    TrainingRosterProfile,
)
from app.modules.hr.service.factory_training import (
    _batch_response,
    _record_response,
    apply_extras,
    clean_trainer_text,
    compute_level1_roster,
    resolve_lecturers,
    split_role_names,
    split_trainer_names,
)
from app.modules.hr.service.factory_training_materials import (
    clean_assessment_method,
    default_evaluation_stats,
    face_to_face_range,
    level1_time_fields,
)
from app.modules.hr.service.factory_training_notify import (
    build_cascade_card,
    collect_cascade_tasks,
    preview_cascade_notify,
    send_cascade_notify,
)


def _rand() -> str:
    return uuid.uuid4().hex[:8].upper()


def _unique_dept(prefix: str) -> str:
    return f"{prefix}{_rand()}"


async def _add_session(client: AsyncClient, batch_id: str, dept: str, session_name: str | None):
    """加一场（review 2nd-4：POST /records 单条接口已删，测试改走整批保存——弹窗同口径）：
    当前该部门场次原样 + 新场一行。返回响应（data=批次详情带全量 records）。"""
    detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
    sessions = [
        {
            "record_id": r["id"],
            "session_name": r.get("session_name"),
            "training_date": r.get("training_date"),
            "classification_tags": r.get("classification_tags") or None,
            "status": r.get("status") or "待转训",
        }
        for r in detail["records"] if r["department"] == dept
    ]
    sessions.append({"session_name": session_name, "training_date": None})
    return await client.put(
        f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
        json={"department": dept, "sessions": sessions},
    )

async def _add_profile(
    db_session: AsyncSession,
    *,
    name: str,
    department: str,
    status: str = "在职",
    number: str | None = None,
    position: str = "操作工",
    work_status: str = "在岗",
) -> TrainingRosterProfile:
    profile = TrainingRosterProfile(
        employee_number=number or f"T{_rand()}",
        name=name,
        department=department,
        position=position,
        status=status,
        work_status=work_status,
    )
    db_session.add(profile)
    await db_session.flush()
    return profile


async def _add_role_config(
    db_session: AsyncSession,
    *,
    display_department: str,
    admin: str | None = None,
    head: str | None = None,
    safety: str | None = None,
    trainer: str | None = None,
    variety: str | None = None,
) -> DeptTrainingPersonnel:
    row = DeptTrainingPersonnel(
        display_department=display_department,
        variety=variety,
        department=display_department,
        training_admin=admin,
        department_head=head,
        safety_officer=safety,
        level1_trainer=trainer,
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def _add_plan_item(
    db_session: AsyncSession, **fields: Any
) -> tuple[AnnualTrainingPlan, AnnualTrainingPlanItem]:
    """建一份厂级年度计划和一条明细（fields 透传给明细，如培训师/培训方式/课时），返回 (计划, 明细)。"""
    plan = AnnualTrainingPlan(year=2026, department="厂级", status="已确认")
    db_session.add(plan)
    await db_session.flush()
    item = AnnualTrainingPlanItem(
        plan_id=str(plan.id), month="2026-12",
        content_and_textbook=fields.pop("content_and_textbook", f"厂级培训{_rand()}"),
        **fields,
    )
    db_session.add(item)
    await db_session.flush()
    return plan, item


async def _batch_record(client: AsyncClient, batch_id: str, department: str) -> dict[str, Any]:
    """取批次下某个部门的二级转训记录。"""
    detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
    return next(r for r in detail["records"] if r["department"] == department)


def _rows_by_number(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {r["employee_number"]: r for r in rows}


# ─── 纯函数 ───


class TestSplitRoleNames:
    def test_role_names_split_by_common_separators(self) -> None:
        """角色列的逗号/中文逗号/顿号/分号分隔都能拆出姓名并去重。"""
        assert split_role_names("张三，李四、王五;张三") == ["张三", "李四", "王五"]
        assert split_role_names(None) == []
        assert split_role_names("  ") == []


# ─── 一级名单合成 ───


class TestComputeLevel1Roster:
    async def test_initiator_and_checked_departments_all_in_roster(
        self, db_session: AsyncSession
    ) -> None:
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
    ) -> None:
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

    async def test_non_attendee_statuses_excluded(self, db_session: AsyncSession) -> None:
        """员工状态非在岗（病假/产假/事假）和离职/待审批不出席（不进名单）、「未分类」不是体现部门不参与。

        请假与否看名单的「员工状态」（2026-12-11 起），不再看人员状态。
        """
        d = _unique_dept("测试部")
        for work_status in ("病假", "产假", "事假"):
            await _add_profile(db_session, name=f"{work_status}人{_rand()}", department=d, work_status=work_status)
        for status in ("离职", "待审批"):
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

    async def test_dept_plan_modes_and_suggestions(self, db_session: AsyncSession) -> None:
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

    async def test_ambiguous_role_name_warns_and_skips(self, db_session: AsyncSession) -> None:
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

    async def test_fallback_trainer_from_hr_trainers_table(self, db_session: AsyncSession) -> None:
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

        有可出席人员的部门在清单里；「未分类」不是体现部门、只剩请假人员（员工状态非在岗）
        的部门带不出人，都不在清单里。
        """
        d_live, d_leave = _unique_dept("在册"), _unique_dept("休假")
        await _add_profile(db_session, name=f"在册人{_rand()}", department=d_live)
        await _add_profile(db_session, name=f"未分人{_rand()}", department="未分类")
        for work_status in ("病假", "产假"):
            await _add_profile(db_session, name=f"{work_status}{_rand()}", department=d_leave, work_status=work_status)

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
    async def test_include_roles_subset_filters_roster(self, db_session: AsyncSession) -> None:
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
        # 能不能开展二级看有没有角色人参加一级（12-08：参加一级的角色人自动是二级培训师）：
        # 「发酵」的培训师没参加一级，开展不了二级 → 建议全员参加一级；
        # 「质保」的负责人参加了，走二级，负责人就是二级培训师
        assert result["dept_plan"][d_train]["mode"] == "none"
        assert d_train in result["suggested_departments"]
        assert result["dept_plan"][d_head_dept]["mode"] == "level2"
        assert result["dept_plan"][d_head_dept]["trainers"] == [head.name]

    async def test_batch_persists_include_roles_and_refresh_keeps(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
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
    def test_extras_merged_dedup_and_warned(self) -> None:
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
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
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
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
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

    async def test_refresh_keeps_manual_extras(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """手动补充的人员在刷新快照后保留。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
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

    async def test_coverage_covers_level1_and_level2_union(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """覆盖核查：一级∪二级并集去重后，已覆盖的人不再出现在未覆盖名单。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)

        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"年度培训{_rand()}",
            "initiator_department": d_init, "level1_date": "2026-12-01",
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
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """二级记录按部门归属做数据范围校验：越界部门操作返回 403。"""
        from app.main import app
        from app.modules.hr.deps import HrAccessContext

        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"年度培训{_rand()}", "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]
        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        next(r["id"] for r in detail["records"] if r["department"] == d_train)

        class _U:
            name = "受限员"
            employee_no = "R001"

        async def _restricted_scope() -> HrAccessContext:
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
            from app.modules.hr.service.factory_training import (
                _ensure_record_in_scope,
            )
            ctx = await _restricted_scope()
            record = FactoryTrainingDeptRecord(department=d_train)
            with pytest.raises(Exception) as exc_info:
                _ensure_record_in_scope(ctx, record)
            assert "数据范围限制" in str(exc_info.value)
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(original)

    async def test_manual_trainees_dedup_against_level1(self, db_session: AsyncSession, client: AsyncClient) -> None:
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

    async def test_trainer_must_have_attended_level1(self, db_session: AsyncSession, client: AsyncClient) -> None:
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
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """写台账：一人一条（方式取年度计划明细的培训方式、讲师=转训人），重复调用查重跳过。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        subject = f"2026年度安全培训{_rand()}"
        _, item = await _add_plan_item(
            db_session, content_and_textbook=subject, training_method="自学"
        )
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject, "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-12-01",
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
        assert res3.status_code == 200, res3.text
        # 2026-12-25 全量覆盖口径：再写一次=旧行软删、按同口径重写，活跃行不重复
        assert res3.json()["data"]["written"] == 1

        ledgers = (
            await db_session.execute(
                select(TrainingLedger).where(
                    TrainingLedger.training_subject == subject,
                    TrainingLedger.employee_number == member.employee_number,
                    TrainingLedger.is_deleted == False,  # noqa: E712
                )
            )
        ).scalars().all()
        assert len(ledgers) == 1
        assert ledgers[0].training_method == "自学"  # 方式取年度计划明细，不再写「转训」
        assert ledgers[0].trainer == trainer.name
        assert ledgers[0].training_date == date(2026, 12, 10)

    async def test_write_ledgers_requires_date_and_trainees(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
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

    async def test_write_level1_ledgers_writes_roster_and_dedups(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """一级写台账：按一级名单一人一条（方式取年度计划明细、来源=factory_l1、讲师=授课人），
        重复调用查重跳过并回写最近写入时间。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        subject = f"2026年度厂级培训{_rand()}"
        _, item = await _add_plan_item(
            db_session, content_and_textbook=subject, training_method="面授"
        )
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject, "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-12-01",
        })
        assert res.status_code in (200, 201), res.text
        batch_id = res.json()["data"]["id"]
        # 名单人数不假设：本地库各部角色配置都会进一级名单，只要求训师在其中
        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        roster_numbers = {r["employee_number"] for r in detail["level1_roster"]}
        assert trainer.employee_number in roster_numbers
        res2 = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/write-level1-ledger")
        assert res2.status_code == 200, res2.text
        data = res2.json()["data"]
        # 一人一条、写完回写时间
        assert data["written"] == len(roster_numbers)
        assert data["level1_ledgers_written_at"]
        rows = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.training_subject == subject,
                TrainingLedger.employee_number == trainer.employee_number,
            )
        )).scalars().all()
        assert len(rows) == 1
        assert rows[0].source_type == "factory_l1"
        assert rows[0].training_method == "面授"
        assert rows[0].training_date == date(2026, 12, 1)

        res3 = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/write-level1-ledger")
        assert res3.status_code == 200
        assert res3.json()["data"]["written"] == 0
        assert res3.json()["data"]["skipped"] == len(roster_numbers)

    async def test_write_level1_ledgers_excludes_lecturer_flagged_rows(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """review 3：存量批次的一级快照里留着带「授课人」标记的行（早于「授课人不进名单」口径），
        一级写台账时授课人不写成学员，只写真实学员。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        lecturer = await _add_profile(db_session, name=f"讲师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=member.name)
        subject = f"2026年度厂级培训{_rand()}"
        _, item = await _add_plan_item(
            db_session, content_and_textbook=subject, training_method="面授"
        )
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject, "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-12-01",
        })
        assert res.status_code in (200, 201), res.text
        batch_id = res.json()["data"]["id"]
        # 模拟存量快照：直接把授课人行补进 level1_roster（带「授课人」标记）
        batch = await db_session.get(FactoryTrainingBatch, uuid.UUID(batch_id))
        roster = list(batch.level1_roster or [])
        roster.append({
            "employee_number": lecturer.employee_number,
            "name": lecturer.name,
            "department": d_train,
            "roles": ["授课人"],
            "position": "讲师",
        })
        batch.level1_roster = roster
        await db_session.commit()

        res2 = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/write-level1-ledger")
        assert res2.status_code == 200, res2.text
        written = res2.json()["data"]["written"]
        # 名单里有授课人+学员，写入数 = 快照里非授课人行数
        trainee_rows = [r for r in roster if "授课人" not in (r.get("roles") or [])]
        assert written == len(trainee_rows)

        lecturer_ledgers = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.training_subject == subject,
                TrainingLedger.employee_number == lecturer.employee_number,
            )
        )).scalars().all()
        assert lecturer_ledgers == []  # 授课人不写台账
        member_ledgers = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.training_subject == subject,
                TrainingLedger.employee_number == member.employee_number,
            )
        )).scalars().all()
        assert len(member_ledgers) == 1 and member_ledgers[0].source_type == "factory_l1"

    async def test_write_level1_ledgers_requires_level1_date(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """没填一级培训日期时一级写台账被 422 拦截。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"年度培训{_rand()}", "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]
        res2 = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/write-level1-ledger")
        assert res2.status_code == 422


class TestLedgerQaScores:
    """问答考核写台账带出定稿成绩（12-15 用户：台账考核成绩与问答记录表纸面同一份）。

    成绩在首次导出/写台账时随机生成并「定稿」存住（批次/场次上），题目和名单
    没变就一直沿用；笔试或没题目不出分，考核成绩留空。
    """

    async def _qa_batch(
        self,
        db_session: AsyncSession,
        client: AsyncClient,
        *,
        method: str = "问答",
        with_questions: bool = True,
    ) -> tuple[str, TrainingRosterProfile, str, str]:
        """搭一场考核批次：训师（进一级名单）、3 题×10 分（可选），返回 (batch_id, 训师, 主题, 训师部门)。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        subject = f"2026年度厂级培训{_rand()}"
        _, item = await _add_plan_item(
            db_session, content_and_textbook=subject, training_method="面授"
        )
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject, "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-12-01",
        })
        assert res.status_code in (200, 201), res.text
        batch_id = res.json()["data"]["id"]
        res2 = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}",
            json={"assessment_method": method},
        )
        assert res2.status_code == 200, res2.text
        if with_questions:
            res3 = await client.put(
                f"/api/v1/hr/factory-training/batches/{batch_id}/questions",
                json={"questions": [
                    {"type": "问答", "question": f"第{i}题考点", "answer": "答案", "score": 10}
                    for i in range(1, 4)
                ]},
            )
            assert res3.status_code == 200, res3.text
        return batch_id, trainer, subject, d_train

    async def _level1_ledger(
        self, db_session: AsyncSession, subject: str, number: str
    ) -> TrainingLedger:
        """按主题+工号取写台账生成的唯一一行。"""
        rows = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.training_subject == subject,
                TrainingLedger.employee_number == number,
            )
        )).scalars().all()
        assert len(rows) == 1
        return rows[0]

    async def test_write_level1_ledgers_carries_qa_scores(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """问答考核的一级写台账：考核成绩带出定稿分数，批次上存下定稿块。

        没先导材料直接写台账也现定稿一份并存回批次——之后重导纸面就是这批分数。
        """
        batch_id, trainer, subject, _ = await self._qa_batch(db_session, client)
        res = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/write-level1-ledger"
        )
        assert res.status_code == 200, res.text
        ledger = await self._level1_ledger(db_session, subject, trainer.employee_number)
        stored = (await db_session.get(FactoryTrainingBatch, uuid.UUID(batch_id))).level1_score_rows
        assert stored and stored["rows"], "写台账应把定稿成绩存回批次"
        by_name = {r["name"]: r["total_score"] for r in stored["rows"]}
        assert ledger.assessment_result is not None
        assert ledger.assessment_result.isdigit()
        assert int(ledger.assessment_result) == by_name[trainer.name]

    async def test_level1_qa_scores_frozen_across_export_and_ledger(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """导出一级材料把成绩定稿存住：重导同一份，写台账带出与纸面一致的分数。

        定稿前导出即随机、重导重随机；定稿后题目/名单没变就沿用（12-15 用户口径）。
        """
        batch_id, trainer, subject, _ = await self._qa_batch(db_session, client)
        res = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/level1-materials"
        )
        assert res.status_code == 200, res.text
        stored = (await db_session.get(FactoryTrainingBatch, uuid.UUID(batch_id))).level1_score_rows
        assert stored and stored["rows"], "导出应把定稿成绩存到批次上"
        # 重导沿用同一份：分数逐人相同（不重新随机）
        res_again = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/level1-materials"
        )
        assert res_again.status_code == 200, res_again.text
        stored_again = (
            await db_session.get(FactoryTrainingBatch, uuid.UUID(batch_id))
        ).level1_score_rows
        assert stored_again["rows"] == stored["rows"]
        # 写台账带出的成绩与定稿（纸面）一致
        res2 = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/write-level1-ledger"
        )
        assert res2.status_code == 200, res2.text
        ledger = await self._level1_ledger(db_session, subject, trainer.employee_number)
        by_name = {r["name"]: r["total_score"] for r in stored["rows"]}
        assert int(ledger.assessment_result) == by_name[trainer.name]

    async def test_write_ledgers_for_record_carries_qa_scores(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """问答考核的二级写台账：考核成绩带出该场定稿分数并存回场次。

        场次自己没导过材料也现定稿一份存回 record.score_rows，台账与纸面同一份。
        """
        batch_id, trainer, subject, d_train = await self._qa_batch(db_session, client)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        record_id = (await _batch_record(client, batch_id, d_train))["id"]
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record_id}",
            json={
                "training_date": "2026-12-10",
                "trainees": [{"employee_number": member.employee_number, "name": member.name}],
            },
        )
        assert res.status_code == 200, res.text
        res2 = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record_id}/write-ledger"
        )
        assert res2.status_code == 200, res2.text
        assert res2.json()["data"]["written"] == 1
        ledgers = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.training_subject == subject,
                TrainingLedger.employee_number == member.employee_number,
            )
        )).scalars().all()
        assert len(ledgers) == 1
        stored = (
            await db_session.get(FactoryTrainingDeptRecord, uuid.UUID(record_id))
        ).score_rows
        assert stored and stored["rows"], "二级写台账应把定稿成绩存回场次"
        by_name = {r["name"]: r["total_score"] for r in stored["rows"]}
        assert ledgers[0].assessment_result is not None
        assert int(ledgers[0].assessment_result) == by_name[member.name]

    async def test_ledger_scores_blank_without_questions_or_for_written(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """问答没题目、或考核方式是笔试：写台账不带成绩（考核成绩留空人工登记）。

        没题目纸面本来就留空手写、笔试成绩来自卷面——都没有可带的定稿分数。
        """
        batch_id, trainer, subject, _ = await self._qa_batch(
            db_session, client, with_questions=False
        )
        res = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/write-level1-ledger"
        )
        assert res.status_code == 200, res.text
        ledger = await self._level1_ledger(db_session, subject, trainer.employee_number)
        assert ledger.assessment_result is None

        batch_id2, trainer2, subject2, _ = await self._qa_batch(
            db_session, client, method="笔试"
        )
        res2 = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id2}/write-level1-ledger"
        )
        assert res2.status_code == 200, res2.text
        ledger2 = await self._level1_ledger(db_session, subject2, trainer2.employee_number)
        assert ledger2.assessment_result is None

    async def test_write_level1_ledgers_writes_roster_and_dedups(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """一级写台账：按一级名单一人一条（方式取年度计划明细、来源=factory_l1、讲师=授课人），
        重复调用查重跳过并回写最近写入时间。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        subject = f"2026年度厂级培训{_rand()}"
        _, item = await _add_plan_item(
            db_session, content_and_textbook=subject, training_method="面授"
        )
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject, "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-12-01",
        })
        assert res.status_code in (200, 201), res.text
        batch_id = res.json()["data"]["id"]
        # 名单人数不假设：本地库各部角色配置都会进一级名单，只要求训师在其中
        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        roster_numbers = {r["employee_number"] for r in detail["level1_roster"]}
        assert trainer.employee_number in roster_numbers
        res2 = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/write-level1-ledger")
        assert res2.status_code == 200, res2.text
        data = res2.json()["data"]
        # 一人一条、写完回写时间
        assert data["written"] == len(roster_numbers)
        assert data["level1_ledgers_written_at"]
        rows = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.training_subject == subject,
                TrainingLedger.employee_number == trainer.employee_number,
            )
        )).scalars().all()
        assert len(rows) == 1
        assert rows[0].source_type == "factory_l1"
        assert rows[0].training_method == "面授"
        assert rows[0].training_date == date(2026, 12, 1)

        res3 = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/write-level1-ledger")
        assert res3.status_code == 200
        assert res3.json()["data"]["written"] == 0
        assert res3.json()["data"]["skipped"] == len(roster_numbers)

    async def test_write_level1_ledgers_excludes_lecturer_flagged_rows(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """review 3：存量批次的一级快照里留着带「授课人」标记的行（早于「授课人不进名单」口径），
        一级写台账时授课人不写成学员，只写真实学员。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        lecturer = await _add_profile(db_session, name=f"讲师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=member.name)
        subject = f"2026年度厂级培训{_rand()}"
        _, item = await _add_plan_item(
            db_session, content_and_textbook=subject, training_method="面授"
        )
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject, "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-12-01",
        })
        assert res.status_code in (200, 201), res.text
        batch_id = res.json()["data"]["id"]
        # 模拟存量快照：直接把授课人行补进 level1_roster（带「授课人」标记）
        batch = await db_session.get(FactoryTrainingBatch, uuid.UUID(batch_id))
        roster = list(batch.level1_roster or [])
        roster.append({
            "employee_number": lecturer.employee_number,
            "name": lecturer.name,
            "department": d_train,
            "roles": ["授课人"],
            "position": "讲师",
        })
        batch.level1_roster = roster
        await db_session.commit()

        res2 = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/write-level1-ledger")
        assert res2.status_code == 200, res2.text
        written = res2.json()["data"]["written"]
        # 名单里有授课人+学员，写入数 = 快照里非授课人行数
        trainee_rows = [r for r in roster if "授课人" not in (r.get("roles") or [])]
        assert written == len(trainee_rows)

        lecturer_ledgers = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.training_subject == subject,
                TrainingLedger.employee_number == lecturer.employee_number,
            )
        )).scalars().all()
        assert lecturer_ledgers == []  # 授课人不写台账
        member_ledgers = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.training_subject == subject,
                TrainingLedger.employee_number == member.employee_number,
            )
        )).scalars().all()
        assert len(member_ledgers) == 1 and member_ledgers[0].source_type == "factory_l1"

    async def test_write_level1_ledgers_requires_level1_date(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """没填一级培训日期时一级写台账被 422 拦截。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"年度培训{_rand()}", "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]
        res2 = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/write-level1-ledger")
        assert res2.status_code == 422


# ─── 批次关联年度计划明细 ───


class TestBatchPlanItemBinding:
    async def test_create_with_plan_item_binds_and_dedups(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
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

    async def test_list_filter_by_plan_item(self, db_session: AsyncSession, client: AsyncClient) -> None:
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

    async def test_create_with_unknown_plan_item_404(self, client: AsyncClient) -> None:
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
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """三角色简表（序号/体现部门/品种/安全员/部门负责人/一级培训师，HR 附件同格式）按表头识别导入。"""
        d1, d2 = _unique_dept("精制"), _unique_dept("提炼")
        wb = Workbook()
        ws = wb.active
        assert ws is not None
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
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """旧版位置式格式（表头不可识别）：按固定列序解析，安全员列为空不报错。"""
        d = _unique_dept("采购")
        wb = Workbook()
        ws = wb.active
        assert ws is not None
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

    async def test_upload_rejects_legacy_xls(self, client: AsyncClient) -> None:
        """平台口径：旧版 .xls 一律拒收（提示另存为 .xlsx）。"""
        res = await client.post(
            "/api/v1/hr/dept-training-personnel/upload",
            files={"file": ("名单.xls", b"fake", "application/vnd.ms-excel")},
        )
        assert res.status_code == 400


# ─── 通知病产假按名单统计 ───


class TestLeaveCountsByEmployeeNumbers:
    async def test_level1_roster_preview_and_notification_with_numbers(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """名单合成接口返回去重后的一级名单；通知接口传工号名单时（厂级一级口径）正常出文档。"""
        d_init, d_out = _unique_dept("采购"), _unique_dept("安环")
        in_list = await _add_profile(db_session, name=f"单内{_rand()}", department=d_init, work_status="病假")
        await _add_profile(db_session, name=f"单外{_rand()}", department=d_out, work_status="病假")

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
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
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


def _text_after(data: bytes, label: str) -> str:
    """docx 表格里某个标签格（如「授课人」）右侧那一格的文字。"""
    for row in _docx_rows(data):
        for i, cell in enumerate(row):
            if cell.startswith(label) and i + 1 < len(row):
                return row[i + 1].strip()
    raise AssertionError(f"材料里没找到「{label}」格")


class TestLevel2Materials:
    async def _create_batch_with_level2(
        self, db_session: AsyncSession, client: AsyncClient, training_method: str = "自学",
    ) -> tuple[str, dict[str, Any], TrainingRosterProfile, TrainingRosterProfile, str]:
        """建一个带二级记录的批次（发起部门与转训部门都是随机唯一值），返回批次与二级记录。

        批次挂一条计划明细（培训方式默认=自学）：二级材料与台账的培训方式跟一级一样取年度计划明细。
        """
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        subject = f"数据完整性转训{_rand()}"
        _, item = await _add_plan_item(
            db_session, content_and_textbook=subject, training_method=training_method
        )
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject,
            "initiator_department": d_init, "level1_all_departments": [],
            "plan_item_id": str(item.id), "level1_date": "2026-12-01",
        })
        assert res.status_code == 201, res.text
        batch_id = res.json()["data"]["id"]
        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        record = next(r for r in detail["records"] if r["department"] == d_train)
        return batch_id, record, trainer, member, subject

    async def _register(
        self,
        client: AsyncClient,
        batch_id: str,
        record_id: str,
        member: TrainingRosterProfile,
        *more_members: TrainingRosterProfile,
    ) -> None:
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
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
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
            notification_docx = zf.read(f"{dept}/培训通知.docx")
            evaluation_docx = zf.read(f"{dept}/培训效果评估表.docx")
            notification = _docx_text(notification_docx)
            sign_in = _docx_text(zf.read(f"{dept}/培训签到表.docx"))
            evaluation = _docx_text(evaluation_docx)

        # 培训对象写「X部门全体员工」（跟一级材料同一写法，不带人数）；签到表本身列名单
        for text, label in ((notification, "通知"), (evaluation, "评估表")):
            assert f"{dept}全体员工" in text, f"{label}的培训对象应写部门全体员工：{text[:200]}"
        assert f"{dept}全体员工" in sign_in
        # 通知：主题/方式/日期取批次与登记信息
        assert subject in notification
        assert "自学" in notification            # 培训方式跟一级一样取年度计划明细，不再写「转训」
        # 纯自学没有授课人：转训人不印在通知和评估表上，授课人格写横杠
        assert _text_after(notification_docx, "授课人") == "—"
        assert _text_after(evaluation_docx, "培训师") == "—"
        assert trainer.name not in notification + evaluation
        # 培训日期=登记的转训日期；材料里的日期统一写 2026.12.10，不再出现 2026-12-10
        assert "2026.12.10" in notification
        assert "2026-12-10" not in notification + sign_in + evaluation
        assert member.name in sign_in            # 签到表列出参训人员
        assert subject in evaluation

    async def test_trainer_printed_when_plan_has_face_to_face(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """计划明细的培训方式带面授：二级转训的授课人=转训人，照常印在通知和评估表上。

        业务场景：「纯自学不写授课人」只管自学——有面授环节的转训（面授、面授+自学）是转训人在讲，
        材料上要写他的名字，不能因为培训方式里带「自学」两个字被划掉。
        """
        for method in ("面授", "面授+自学"):
            batch_id, record, trainer, member, _subject = await self._create_batch_with_level2(
                db_session, client, training_method=method
            )
            await self._register(client, batch_id, record["id"], member)
            res = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/materials")
            assert res.status_code == 200, res.text
            dept = record["department"]
            with zipfile.ZipFile(BytesIO(res.content)) as zf:
                notification = zf.read(f"{dept}/培训通知.docx")
                evaluation = zf.read(f"{dept}/培训效果评估表.docx")
            assert method in _docx_text(notification)
            assert _text_after(notification, "授课人") == trainer.name
            assert _text_after(evaluation, "培训师") == trainer.name

    async def test_single_department_zip_requires_registration(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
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

    def test_assessment_method_keeps_only_main_method(self) -> None:
        """计划明细的考核方式常带备注：只取主方式；占位符「——」和空值视为没填。"""
        assert clean_assessment_method("问答，自学时间：2026.07.30（08:00-18:00）") == "问答"
        assert clean_assessment_method("笔试") == "笔试"
        assert clean_assessment_method("电子试卷") == "电子试卷"
        assert clean_assessment_method("——") is None
        assert clean_assessment_method("  ") is None
        assert clean_assessment_method(None) is None


class TestLevel2EvaluationStats:
    """二级转训效果评估表的统计预填：默认名单人员全部实到，并给出优秀/合格人数。"""

    async def _registered_zip(
        self, db_session: AsyncSession, client: AsyncClient, json: dict[str, Any] | None = None
    ) -> tuple[list[list[str]], str]:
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
            "level1_date": "2026-12-01",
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
    def _result_counts(rows: list[list[str]]) -> dict[str, Any]:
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
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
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
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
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
                "level1_date": "2026-12-01",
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

    async def test_evaluation_counts_leave_by_work_status(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """二级评估表「缺席原因」栏按该部门培训名单的「员工状态」统计（2026-12-11）。

        业务场景：部门登记了 1 人参训，另有病假、产假、事假各 1 人——他们不在参训名单里、
        不占应到，病假/产假人数写进评估表；事假栏 = 名单上标事假的人（1）+ 应到而未到的人
        （参训的人到了，0）。
        """
        materials = TestLevel2Materials()
        batch_id, record, _trainer, member, _subject = await materials._create_batch_with_level2(
            db_session, client
        )
        dept = record["department"]
        leave_names = []
        for work_status in ("病假", "产假", "事假"):
            person = await _add_profile(
                db_session, name=f"{work_status}人{_rand()}", department=dept, work_status=work_status,
            )
            leave_names.append(person.name)
        await materials._register(client, batch_id, record["id"], member)

        res = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}/materials"
        )
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            # 单个部门的材料包不带部门目录
            rows = _docx_rows(zf.read("培训效果评估表.docx"))
            sign_in = _docx_text(zf.read("培训签到表.docx"))

        counts = self._result_counts(rows)
        assert (counts["expected"], counts["actual"]) == (1, 1)  # 应到只有登记参训的那个人

        def leave_count(label: str) -> int:
            return _count_after(next(r for r in rows if any(c.startswith(label) for c in r)), label)

        assert leave_count("病假") == 1
        assert leave_count("产假") == 1
        assert leave_count("事假") == 1
        # 签到表列的是登记的参训名单，不带动请假的人
        assert member.name in sign_in
        for name in leave_names:
            assert name not in sign_in

    async def test_blank_keeps_statistics_empty(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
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
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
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
                "level1_date": "2026-12-01",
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

    def test_default_stats_follow_sop_ratio(self) -> None:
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


# ─── 授课人不是学员（12-08：培训师不出现在任何级别的签到表） ───


class TestLecturerNotTrainee:
    """授课人（年度计划「培训师」列里的名单员工）是来讲课的：一级、二级名单都不进，覆盖核查不算漏训。"""

    def test_trainer_text_splits_into_names_and_ignores_placeholders(self) -> None:
        """「培训师」列多人写法按顿号/空格拆成姓名；斜杠描述保留原词；纯横杠当没填。"""
        assert split_trainer_names("吴志华 、王昭成、王凤景") == ["吴志华", "王昭成", "王凤景"]
        assert split_trainer_names("教材/自学") == ["教材", "自学"]
        assert split_trainer_names("——") == [] and split_trainer_names(None) == []
        assert clean_trainer_text("  吴志华 、 王昭成 ") == "吴志华 、 王昭成"
        assert clean_trainer_text("——") is None

    async def test_resolve_lecturers_matches_unique_name_and_flags_ambiguous(
        self, db_session: AsyncSession
    ) -> None:
        """姓名在名单里唯一就是授课人；同名多条判断不了是哪位，不剔除并提示；非人名描述不算授课人。"""
        lecturer = await _add_profile(db_session, name=f"讲师{_rand()}", department=_unique_dept("质保"))
        twin_name = f"同名{_rand()}"
        await _add_profile(db_session, name=twin_name, department=_unique_dept("菌种"))
        await _add_profile(db_session, name=twin_name, department=_unique_dept("发酵"))

        lecturers, warnings = await resolve_lecturers(
            db_session, f"{lecturer.name}、{twin_name}、外部机构"
        )
        assert [item["employee_number"] for item in lecturers] == [lecturer.employee_number]
        assert len(warnings) == 1 and twin_name in warnings[0]

    async def test_lecturer_flagged_in_roster_and_keeps_own_department_cascadable(
        self, db_session: AsyncSession
    ) -> None:
        """授课人留在名单快照里打「授课人」标记：不算学员、部门归属不变；
        他同时是某部门角色人时（如安全员讲安全课），那个部门照常能开展二级，他就是二级培训师。"""
        d_init, d_train = _unique_dept("安环"), _unique_dept("提炼")
        lecturer = await _add_profile(db_session, name=f"讲师{_rand()}", department=d_init)
        teaching_safety = await _add_profile(db_session, name=f"讲课安全{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, safety=teaching_safety.name)

        result = await compute_level1_roster(
            db_session, initiator_department=d_init, level1_all_departments=[],
            lecturer_numbers={lecturer.employee_number, teaching_safety.employee_number},
        )
        rows = _rows_by_number(result["rows"])
        assert rows[lecturer.employee_number]["roles"] == ["授课人"]
        assert rows[teaching_safety.employee_number]["roles"] == ["安全员", "授课人"]
        assert result["dept_plan"][d_init]["mode"] == "level1_all"
        assert result["dept_plan"][d_train]["mode"] == "level2"  # 不因为安全员是授课人就整部门去一级
        assert result["dept_plan"][d_train]["trainers"] == [teaching_safety.name]
        assert d_train not in result["suggested_departments"]

    async def test_batch_from_plan_item_keeps_lecturer_out_of_every_roster(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """从计划明细发起执行：授课人不进一级名单，二级勾选时被服务端剔除，覆盖核查不算漏训。

        业务场景：年度计划「培训师」写的是本厂员工，这位员工同时是发起部门的人——
        过去会被当成学员带进一级签到表（表上既是授课人又是学员）。
        """
        d_init, d_train = _unique_dept("安环"), _unique_dept("提炼")
        lecturer = await _add_profile(db_session, name=f"讲师{_rand()}", department=d_init)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        safety = await _add_profile(db_session, name=f"安全{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, safety=safety.name)
        _, item = await _add_plan_item(db_session, position_and_count=f"{lecturer.name} 、外部机构")

        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"法规培训{_rand()}", "initiator_department": d_init,
            "plan_item_id": str(item.id), "include_roles": ["安全员"],
        })
        assert res.status_code == 201, res.text
        data = res.json()["data"]
        assert data["trainer_text"] == f"{lecturer.name} 、外部机构"
        assert [item_["employee_number"] for item_ in data["lecturers"]] == [lecturer.employee_number]
        assert lecturer.employee_number not in _rows_by_number(data["level1_roster"])

        record = await _batch_record(client, data["id"], d_train)
        res2 = await client.put(
            f"/api/v1/hr/factory-training/batches/{data['id']}/records/{record['id']}",
            json={"trainees": [
                {"employee_number": lecturer.employee_number, "name": lecturer.name},
                {"employee_number": member.employee_number, "name": member.name},
            ]},
        )
        assert res2.status_code == 200, res2.text
        assert res2.json()["data"]["trainees"] == [
            {"employee_number": member.employee_number, "name": member.name}
        ]

        coverage = (
            await client.get(f"/api/v1/hr/factory-training/batches/{data['id']}/coverage")
        ).json()["data"]
        uncovered = {row["employee_number"] for row in coverage["uncovered"]}
        assert lecturer.employee_number not in uncovered  # 讲过这门课，不算漏训
        assert member.employee_number not in uncovered

    async def test_trainer_text_on_create_overrides_plan_column(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """发起执行时填了培训师以填的为准：传空串=这场没有授课人，不再回落计划明细。"""
        d_init = _unique_dept("安环")
        lecturer = await _add_profile(db_session, name=f"讲师{_rand()}", department=d_init)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        _, item = await _add_plan_item(db_session, position_and_count=lecturer.name)

        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"外聘培训{_rand()}", "initiator_department": d_init,
            "plan_item_id": str(item.id), "trainer_text": "",
        })
        data = res.json()["data"]
        assert data["lecturers"] == [] and data["trainer_text"] is None
        assert lecturer.employee_number in _rows_by_number(data["level1_roster"])

    async def test_roster_preview_drops_lecturer_when_trainer_text_given(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """还没发起执行时通知页现算一级名单：带了授课人文本，名单里的授课人同样被剔除。"""
        d_init = _unique_dept("安环")
        lecturer = await _add_profile(db_session, name=f"讲师{_rand()}", department=d_init)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)

        plain = (await client.post("/api/v1/hr/factory-training/level1-roster", json={
            "initiator_department": d_init, "level1_all_departments": [],
        })).json()["data"]
        dropped = (await client.post("/api/v1/hr/factory-training/level1-roster", json={
            "initiator_department": d_init, "level1_all_departments": [],
            "trainer_text": lecturer.name,
        })).json()["data"]
        assert lecturer.employee_number in _rows_by_number(plain["rows"])
        assert lecturer.employee_number not in _rows_by_number(dropped["rows"])


# ─── 二级培训师（12-08：参加一级的角色人自动成为二级培训师） ───


class TestLevel2Trainers:
    """二级培训师默认 = 该部门参加一级培训的角色人；人工改过的在刷新名单后保留。"""

    async def test_safety_officer_attending_level1_is_default_trainer(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """只勾「安全员」参加一级：安全员自动成为该部门的二级培训师，不再只认一级培训师。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        safety = await _add_profile(db_session, name=f"安全{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(db_session, display_department=d_train, safety=safety.name)

        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"安全培训{_rand()}", "initiator_department": d_init,
            "include_roles": ["安全员"],
        })
        assert res.status_code == 201, res.text
        record = await _batch_record(client, res.json()["data"]["id"], d_train)
        assert record["trainers"] == [{
            "employee_number": safety.employee_number, "name": safety.name, "role": "安全员",
        }]
        assert record["trainer_name"] == safety.name

    async def test_all_attending_role_holders_become_trainers_in_role_order(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """三类角色都参加一级时都是该部门二级培训师，按 一级培训师→部门负责人→安全员 排。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        head = await _add_profile(db_session, name=f"负责{_rand()}", department=d_train)
        safety = await _add_profile(db_session, name=f"安全{_rand()}", department=d_train)
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(
            db_session, display_department=d_train, head=head.name, safety=safety.name,
            trainer=trainer.name,
        )

        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"三级培训{_rand()}", "initiator_department": d_init,
        })
        record = await _batch_record(client, res.json()["data"]["id"], d_train)
        assert [(t["employee_number"], t["role"]) for t in record["trainers"]] == [
            (trainer.employee_number, "一级培训师"),
            (head.employee_number, "部门负责人"),
            (safety.employee_number, "安全员"),
        ]

    async def test_manual_trainer_change_survives_refresh_and_default_follows_roster(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """人工删减过的二级培训师在名单重算后保留；没动过的跟着最新一级名单重算。"""
        d_edited, d_auto, d_init = _unique_dept("提炼甲"), _unique_dept("提炼乙"), _unique_dept("安环")
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        people = {}
        for dept in (d_edited, d_auto):
            trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=dept)
            safety = await _add_profile(db_session, name=f"安全{_rand()}", department=dept)
            await _add_profile(db_session, name=f"员一{_rand()}", department=dept)
            await _add_role_config(
                db_session, display_department=dept, safety=safety.name, trainer=trainer.name
            )
            people[dept] = (trainer, safety)

        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"刷新培训{_rand()}", "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]
        edited_trainer, _ = people[d_edited]
        auto_trainer, auto_safety = people[d_auto]

        # 人工把「提炼甲」的培训师删到只剩一级培训师
        edited = await _batch_record(client, batch_id, d_edited)
        res2 = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{edited['id']}",
            json={"trainers": [{"employee_number": edited_trainer.employee_number}]},
        )
        assert res2.status_code == 200, res2.text
        assert res2.json()["data"]["trainers"][0]["name"] == edited_trainer.name  # 姓名按一级名单补齐

        # 改勾角色：安全员不再参加一级 → 没动过的「提炼乙」默认培训师跟着只剩一级培训师
        res3 = await client.put(f"/api/v1/hr/factory-training/batches/{batch_id}", json={
            "include_roles": ["一级培训师"],
        })
        assert res3.status_code == 200, res3.text
        assert [t["employee_number"] for t in (await _batch_record(client, batch_id, d_edited))["trainers"]] == [
            edited_trainer.employee_number
        ]
        auto = await _batch_record(client, batch_id, d_auto)
        assert [t["employee_number"] for t in auto["trainers"]] == [auto_trainer.employee_number]
        assert auto_safety.employee_number not in _rows_by_number(res3.json()["data"]["level1_roster"])

    async def test_trainers_must_have_attended_level1(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """二级培训师换成没参加一级培训的人会被 422 拦截。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        outsider = await _add_profile(db_session, name=f"圈外{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"拦截培训{_rand()}", "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]
        record = await _batch_record(client, batch_id, d_train)
        res2 = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}",
            json={"trainers": [{"employee_number": outsider.employee_number}]},
        )
        assert res2.status_code == 422
        assert "须已参加一级培训" in res2.json()["message"]

    async def test_legacy_single_trainer_field_syncs_into_trainers(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """旧前端只传单个转训人工号的写法仍然可用，并同步进二级培训师列表。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        other = await _add_profile(db_session, name=f"同训{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(db_session, display_department=d_train, trainer=f"{trainer.name},{other.name}")
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"兼容培训{_rand()}", "initiator_department": d_init,
            "include_roles": ["一级培训师"],
        })
        batch_id = res.json()["data"]["id"]
        record = await _batch_record(client, batch_id, d_train)
        res2 = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}",
            json={"trainer_employee_number": trainer.employee_number},
        )
        assert res2.status_code == 200, res2.text
        assert res2.json()["data"]["trainers"] == [{
            "employee_number": trainer.employee_number, "name": trainer.name, "role": "",
        }]

    async def test_record_training_date_not_before_level1_date(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """二级转训日期不得早于一级培训日期：一级日期没填不让登记、早于一级的 422、当天可以。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"日期培训{_rand()}", "initiator_department": d_init,
        })
        batch_id = res.json()["data"]["id"]
        record = await _batch_record(client, batch_id, d_train)
        url = f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}"

        # 一级培训日期还没填：登记转训日期直接 422，提示先填一级日期
        res2 = await client.put(url, json={"training_date": "2026-12-10"})
        assert res2.status_code == 422, res2.text
        assert "一级培训日期" in res2.json()["message"]

        # 补上一级日期后：早于它的 422；同一天（含名单）可以登记
        res3 = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}",
            json={"level1_date": "2026-12-05"},
        )
        assert res3.status_code == 200, res3.text
        res4 = await client.put(url, json={"training_date": "2026-12-01"})
        assert res4.status_code == 422, res4.text
        assert "不能早于" in res4.json()["message"]
        res5 = await client.put(url, json={
            "training_date": "2026-12-05",
            "trainees": [{"employee_number": member.employee_number, "name": member.name}],
        })
        assert res5.status_code == 200, res5.text
        assert res5.json()["data"]["training_date"] == "2026-12-05"

    async def test_ledger_trainer_lists_every_level2_trainer(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """二级培训师有多位时，台账的讲师列把他们都写上。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        safety = await _add_profile(db_session, name=f"安全{_rand()}", department=d_train)
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(
            db_session, display_department=d_train, safety=safety.name, trainer=trainer.name
        )
        subject = f"台账培训{_rand()}"
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject, "initiator_department": d_init,
            "level1_date": "2026-12-01",
        })
        batch_id = res.json()["data"]["id"]
        record = await _batch_record(client, batch_id, d_train)
        res2 = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}",
            json={
                "training_date": "2026-12-10",
                "trainees": [{"employee_number": member.employee_number, "name": member.name}],
            },
        )
        assert res2.status_code == 200, res2.text
        res3 = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}/write-ledger"
        )
        assert res3.status_code == 200, res3.text
        ledgers = (
            await db_session.execute(
                select(TrainingLedger).where(
                    TrainingLedger.training_subject == subject,
                    TrainingLedger.employee_number == member.employee_number,
                )
            )
        ).scalars().all()
        assert len(ledgers) == 1
        assert ledgers[0].trainer == f"{trainer.name}、{safety.name}"


# ─── 一级培训材料（12-08：仿照二级一键生成一套） ───


class TestLevel1Materials:
    """一级培训一键生成 培训通知 + 签到表 + 效果评估表：名单取一级名单快照，口径取年度计划明细。"""

    async def test_zip_has_three_documents_filled_from_batch_and_plan(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """一键生成一级材料：三份文件，名单取一级名单、方式/课时/考核/地点取计划，授课人不在签到表上。"""
        d_init = _unique_dept("安环")
        lecturer = await _add_profile(db_session, name=f"讲师{_rand()}", department=d_init)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_init)
        _, item = await _add_plan_item(
            db_session, position_and_count=lecturer.name, training_method="面授",
            duration_hours=2, assessment_method="笔试", location="一号会议室",
        )
        subject = f"GMP培训{_rand()}"
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject, "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-06-01",
        })
        assert res.status_code == 201, res.text
        batch_id = res.json()["data"]["id"]

        res2 = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/level1-materials"
        )
        assert res2.status_code == 200, res2.text
        with zipfile.ZipFile(BytesIO(res2.content)) as zf:
            assert sorted(zf.namelist()) == sorted([
                "培训通知.docx", "培训签到表.docx", "培训效果评估表.docx",
            ])
            notification = _docx_text(zf.read("培训通知.docx"))
            sign_in = _docx_text(zf.read("培训签到表.docx"))
            evaluation = _docx_text(zf.read("培训效果评估表.docx"))

        assert subject in notification
        assert lecturer.name in notification       # 授课人写在通知上
        # 培训对象统一写法：发起部门全体员工 + 其余部门带出的角色（没勾角色 = 全部三类）
        trainee_target = f"{d_init}全体员工，及其余部门负责人/培训师/安全员"
        assert trainee_target in notification
        assert "08:00—10:00" in notification and "2小时" in notification  # 08:00 起按计划课时
        assert "笔试" in notification and "一号会议室" in notification
        # 授课人不进签到表；培训对象三份材料同一句（评估表只写统计，不列人名）
        assert member.name in sign_in and lecturer.name not in sign_in and trainee_target in sign_in
        assert trainee_target in evaluation and lecturer.name in evaluation

    async def test_requires_level1_date_and_roster(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """没填一级培训日期时不出材料，提示先填日期。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"无日期培训{_rand()}", "initiator_department": d_init,
        })
        res2 = await client.post(
            f"/api/v1/hr/factory-training/batches/{res.json()['data']['id']}/level1-materials"
        )
        assert res2.status_code == 422
        assert "一级培训日期" in res2.json()["message"]

    def test_time_fields_follow_plan_training_method(self) -> None:
        """一级时间字段按培训方式组装：面授按课排出时段（没写按 08:00—12:00）、批次选了钟点用选的；
        纯自学只写日期；双模式面授带时段、自学回落一级日期或用批次选的区间（12-23 培训时间规则）。"""
        batch = FactoryTrainingBatch(
            year=2026, subject="x", initiator_department="d", level1_date=date(2026, 6, 1)
        )
        slots, start, end, date_text = level1_time_fields(
            batch, AnnualTrainingPlanItem(training_method="面授", duration_hours=1.5)
        )
        assert slots == {"time_slots": [{"date": "2026-06-01", "start": "08:00", "end": "09:30"}]}
        assert (start, end) == ("08:00", "09:30")
        assert date_text == "2026.06.01 08:00—09:30"

        slots, start, end, date_text = level1_time_fields(
            batch, AnnualTrainingPlanItem(training_method="自学", duration_hours=2)
        )
        assert slots == {"time_slots": [{"date": "2026-06-01", "start": "", "end": ""}]}
        assert start is None and end is None
        assert date_text is None  # 纯自学与旧口径一致只写日期

        # 批次上选了钟点（2026-12-23：结束按课时自动算、可手动微调）：面授用选的
        batch_picked = FactoryTrainingBatch(
            year=2026, subject="x", initiator_department="d", level1_date=date(2026, 6, 1),
            level1_time_start="16:00", level1_time_end="18:00",
        )
        slots, start, end, date_text = level1_time_fields(
            batch_picked, AnnualTrainingPlanItem(training_method="面授", duration_hours=2)
        )
        assert slots == {"time_slots": [{"date": "2026-06-01", "start": "16:00", "end": "18:00"}]}
        assert date_text == "2026.06.01 16:00—18:00"

        # 双模式：批次选了自学时间用区间；没选回落一级日期（旧口径）
        slots, start, end, date_text = level1_time_fields(
            FactoryTrainingBatch(
                year=2026, subject="x", initiator_department="d", level1_date=date(2026, 6, 1),
                level1_self_study_dates=["2026-06-02", "2026-06-05"],
            ),
            AnnualTrainingPlanItem(training_method="自学+面授", duration_hours=None),
        )
        assert slots == {
            "face_date": date(2026, 6, 1), "face_to_face_time_start": "08:00",
            "face_to_face_time_end": "12:00",
            "self_study_date": date(2026, 6, 2), "self_study_date_end": date(2026, 6, 5),
        }
        assert date_text == "面授：2026.06.01 08:00—12:00；自学：2026.06.02～2026.06.05"

        slots, start, end, date_text = level1_time_fields(
            batch, AnnualTrainingPlanItem(training_method="自学+面授", duration_hours=None)
        )
        assert slots == {
            "face_date": date(2026, 6, 1), "face_to_face_time_start": "08:00",
            "face_to_face_time_end": "12:00", "self_study_date": date(2026, 6, 1),
            "self_study_date_end": None,
        }
        assert date_text == "面授：2026.06.01 08:00—12:00；自学：2026.06.01"
        assert face_to_face_range(None) == ("08:00", "12:00")
        assert face_to_face_range(30) == ("08:00", "12:00")  # 不合理的课时回落默认


# ─── 转训通知（12-08：按部门汇总，飞书通知各部门培训管理员） ───


class TestCascadeNotify:
    """转训通知：一个部门一条待转训清单，飞书卡片发给该部门培训管理员；可随时重新下发。"""

    async def _two_batches(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> tuple[AnnualTrainingPlan, AnnualTrainingPlanItem, list[str], str, str, TrainingRosterProfile, str]:
        """建一份厂级年度计划、两条明细各发起一个批次，返回 (计划, 首条明细, 两个批次, 部门与人员)。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        d_x, d_y = _unique_dept("提炼"), _unique_dept("仓储")
        trainer_x = await _add_profile(db_session, name=f"转甲{_rand()}", department=d_x)
        trainer_y = await _add_profile(db_session, name=f"转乙{_rand()}", department=d_y)
        admin_x = f"管理员{_rand()}"
        await _add_role_config(
            db_session, display_department=d_x, trainer=trainer_x.name, admin=admin_x
        )
        await _add_role_config(db_session, display_department=d_y, trainer=trainer_y.name)
        plan, item_a = await _add_plan_item(db_session, content_and_textbook="数据安全培训")
        item_b = AnnualTrainingPlanItem(
            plan_id=str(plan.id), month="2026-11", content_and_textbook="环保培训",
        )
        db_session.add(item_b)
        await db_session.flush()
        batch_ids = []
        for item in (item_a, item_b):
            res = await client.post("/api/v1/hr/factory-training/batches", json={
                "year": 2026, "subject": item.content_and_textbook,
                "initiator_department": d_init, "plan_item_id": str(item.id),
                "level1_date": "2026-06-01",
            })
            assert res.status_code == 201, res.text
            batch_ids.append(res.json()["data"]["id"])
        return plan, item_a, batch_ids, d_x, d_y, trainer_x, admin_x

    async def test_tasks_list_only_pending_contents_of_this_plan_per_department(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """按部门汇总待转训内容：登记完成的不列、别的计划的批次不算、明细删了的批次也不算。"""
        plan, item_a, (batch_a, batch_b), d_x, d_y, trainer_x, admin_x = await self._two_batches(
            db_session, client
        )
        # 「提炼」在环保培训里已登记完成 → 只剩数据安全培训待转训
        done = await _batch_record(client, batch_b, d_x)
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_b}/records/{done['id']}",
            json={"status": "已完成"},
        )
        assert res.status_code == 200, res.text
        # 另一份年度计划的批次不属于这份计划
        _, other_item = await _add_plan_item(db_session, content_and_textbook="别的计划培训")
        res2 = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": "别的计划培训", "initiator_department": d_y,
            "plan_item_id": str(other_item.id),
        })
        assert res2.status_code == 201, res2.text

        tasks = {t["department"]: t for t in await collect_cascade_tasks(db_session, str(plan.id))}
        assert [c["batch_id"] for c in tasks[d_x]["contents"]] == [batch_a]
        assert tasks[d_x]["contents"][0]["trainers"] == [trainer_x.name]
        assert tasks[d_x]["admins"] == [admin_x]
        # 两个批次在同一事务里建的，创建时间相同、先后不保证：这里只比内容，不比顺序
        assert sorted(c["batch_id"] for c in tasks[d_y]["contents"]) == sorted([batch_a, batch_b])
        assert tasks[d_y]["admins"] == []  # 没配培训管理员
        assert all(c["subject"] != "别的计划培训" for t in tasks.values() for c in t["contents"])

        # 明细删了（批次不能再从年度计划进入）→ 不再算这份计划的待转训
        item_a.is_deleted = True
        tasks_after = {t["department"]: t for t in await collect_cascade_tasks(db_session, str(plan.id))}
        assert all(c["batch_id"] != batch_a for t in tasks_after.values() for c in t["contents"])

    def test_card_lists_each_content_with_dates_and_trainers(self) -> None:
        """卡片正文按部门分段、逐条列内容，带一级培训日期/转训人/已定的转训日期，按钮直达年度计划。"""
        card = build_cascade_card(
            [{"department": "提炼部", "contents": [{
                "batch_id": "b1", "subject": "数据安全培训", "level1_date": "2026-06-01",
                "training_date": "2026-12-10", "trainers": ["张三", "李四"],
            }]}],
            "王管理员",
            "https://hr.example.com/hr/training/annual-plan?id=p1",
        )
        assert card["header"]["title"]["content"] == "厂级培训二级转训通知"
        text = card["elements"][0]["text"]["content"]
        assert "**培训管理员**：王管理员" in text
        assert "**提炼部**\n1. 数据安全培训（一级培训 2026-06-01，转训人：张三、李四，已定 2026-12-10 转训）" in text
        assert card["elements"][1]["actions"][0]["url"].endswith("/hr/training/annual-plan?id=p1")

    async def test_send_one_card_per_admin_and_reports_skips(
        self, db_session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """一位培训管理员管几个部门只收一条卡片；没配管理员的部门、飞书找不到的人、发送失败的人分别点名。"""
        plan, _, (batch_a, _), d_x, d_y, trainer_x, admin_x = await self._two_batches(
            db_session, client
        )
        # 同一位培训管理员还管着「发酵」；「菌种」配了两位管理员
        d_z, d_w = _unique_dept("发酵"), _unique_dept("菌种")
        staff_z = await _add_profile(db_session, name=f"员丙{_rand()}", department=d_z)
        staff_w = await _add_profile(db_session, name=f"员丁{_rand()}", department=d_w)
        admin_w, admin_v = f"管理员乙{_rand()}", f"管理员丙{_rand()}"
        await _add_role_config(db_session, display_department=d_z, trainer=staff_z.name, admin=admin_x)
        await _add_role_config(
            db_session, display_department=d_w, trainer=staff_w.name, admin=f"{admin_w},{admin_v}"
        )
        # 角色配置是建批次之后才加的：刷新名单快照，让这两个部门生成二级转训记录
        refreshed = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_a}/roster/refresh"
        )
        assert refreshed.status_code == 200, refreshed.text

        sent: list[tuple[str, dict[str, Any]]] = []

        async def fake_lookup(name: str) -> str | None:
            # 管理员乙能找到；管理员丙没登录过系统找不到；别人一律找不到
            if name == admin_x:
                return "ou_x"
            return "ou_w" if name == admin_w else None

        async def fake_send(open_id: str, card: dict[str, Any]) -> bool:
            sent.append((open_id, card))
            return open_id != "ou_w"  # 管理员乙这条发送失败

        monkeypatch.setattr("app.modules.hr.feishu_review_service._lookup_open_id", fake_lookup)
        monkeypatch.setattr("app.modules.hr.feishu_review_service._send_card", fake_send)

        preview = await preview_cascade_notify(db_session, str(plan.id))
        dept_x = next(d for d in preview["departments"] if d["department"] == d_x)
        assert dept_x["admins"] == [{"name": admin_x, "reachable": True}]
        assert d_y in preview["no_admin_departments"]

        result = await send_cascade_notify(db_session, str(plan.id))
        cards_for_x = [card for open_id, card in sent if open_id == "ou_x"]
        assert len(cards_for_x) == 1  # 管两个部门只发一条
        text = cards_for_x[0]["elements"][0]["text"]["content"]
        assert f"**{d_x}**" in text and f"**{d_z}**" in text and "数据安全培训" in text
        # 共享库里真实部门的培训管理员在这套假查找下一律找不到，只断言自己造的人
        assert result["notified"] == [admin_x]
        assert d_y in result["no_admin_departments"]
        assert admin_v in result["unreachable_admins"] and admin_x not in result["unreachable_admins"]
        assert result["failed_admins"] == [admin_w]

    async def test_send_without_pending_content_is_rejected(self, db_session: AsyncSession) -> None:
        """这份计划下一条待转训都没有时不能发空通知，422 提示先发起执行。"""
        plan, _ = await _add_plan_item(db_session, content_and_textbook="还没执行的培训")
        with pytest.raises(AppException) as exc_info:
            await send_cascade_notify(db_session, str(plan.id))
        assert exc_info.value.status_code == 422
        assert "先" in exc_info.value.message


# ─── 接口层：转训通知预览/发送、一级材料 ───


class TestCascadeNotifyApi:
    """年度计划页的两个入口：发送前先看确认清单，再发飞书。"""

    async def test_preview_and_send_routes(self, db_session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """预览接口返回各部门待转训清单与培训管理员可达性；发送接口返回发送结果。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        d_x = _unique_dept("提炼")
        admin_x = f"管理员{_rand()}"
        staff_x = await _add_profile(db_session, name=f"员甲{_rand()}", department=d_x)
        await _add_role_config(
            db_session, display_department=d_x, trainer=staff_x.name, admin=admin_x
        )
        plan, item = await _add_plan_item(db_session, content_and_textbook="接口测试培训")
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": "接口测试培训", "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-06-01",
        })
        assert res.status_code == 201, res.text
        sent: list[dict[str, Any]] = []

        async def fake_lookup(name: str) -> str | None:
            return "ou_x" if name == admin_x else None

        async def fake_send(open_id: str, card: dict[str, Any]) -> bool:
            sent.append(card)
            return True

        monkeypatch.setattr("app.modules.hr.feishu_review_service._lookup_open_id", fake_lookup)
        monkeypatch.setattr("app.modules.hr.feishu_review_service._send_card", fake_send)

        preview = await client.get(
            f"/api/v1/hr/factory-training/plans/{plan.id}/cascade-notify-preview"
        )
        assert preview.status_code == 200, preview.text
        data = preview.json()["data"]
        assert data["content_count"] >= 1
        assert any(d["department"] == d_x for d in data["departments"])

        sent_result = await client.post(
            f"/api/v1/hr/factory-training/plans/{plan.id}/cascade-notify"
        )
        assert sent_result.status_code == 200, sent_result.text
        assert sent_result.json()["data"]["notified"] == [admin_x]
        assert len(sent) == 1 and "接口测试培训" in sent[0]["elements"][0]["text"]["content"]


class TestLevel2Sessions:
    """同部门多场（分批次转训）：加一场、场次名唯一性、名单刷新不误删、材料 zip 场次目录、
    台账按场次日期各写各的、覆盖核查取所有场次名单的并集。"""

    async def _create_batch_with_level2(
        self, db_session: AsyncSession, client: AsyncClient, training_method: str = "自学",
    ) -> tuple[str, dict[str, Any], TrainingRosterProfile, TrainingRosterProfile, TrainingRosterProfile, str]:
        """建一个带二级记录的批次（部门随机唯一值），返回 (批次ID, 默认二级记录, 训师, 学员甲, 学员乙, 主题)。

        批次挂一条计划明细（培训方式默认=自学，2026-12-23 起可传「面授」走每场一套的路径）；
        训师进该部门角色配置（成为二级培训师），学员甲/乙只在培训名单里（不参加一级，可被勾成二级学员）。
        """
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member_a = await _add_profile(db_session, name=f"员甲{_rand()}", department=d_train)
        member_b = await _add_profile(db_session, name=f"员乙{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        subject = f"分批次转训{_rand()}"
        _, item = await _add_plan_item(
            db_session, content_and_textbook=subject, training_method=training_method
        )
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject,
            "initiator_department": d_init, "level1_all_departments": [],
            "plan_item_id": str(item.id), "level1_date": "2026-12-01",
        })
        assert res.status_code == 201, res.text
        batch_id = res.json()["data"]["id"]
        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        record = next(r for r in detail["records"] if r["department"] == d_train)
        return batch_id, record, trainer, member_a, member_b, d_train

    async def _register(
        self, client: AsyncClient, batch_id: str, record_id: str,
        member: TrainingRosterProfile, training_date: str = "2026-12-10",
    ) -> None:
        """登记某一场：填转训日期并勾选参训名单。"""
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record_id}",
            json={
                "training_date": training_date,
                "trainees": [{"employee_number": member.employee_number, "name": member.name}],
            },
        )
        assert res.status_code == 200, res.text

    def _records_for(self, detail: dict[str, Any], department: str) -> list[dict[str, Any]]:
        return [r for r in detail["records"] if r["department"] == department]

    async def test_add_session_creates_second_record_for_same_department(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """同部门加一场：同一批次同一部门出现两条记录，各自带场次名、默认场次名保持空。

        业务场景：部门 30 人分两周各训 15 人——每场一条记录、各自登记日期与名单。
        """
        batch_id, record, _trainer, _a, _b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        assert record["session_name"] is None  # 存量口径：自动建的记录没有场次名
        res = await _add_session(client, batch_id, dept, "第一批")
        assert res.status_code == 200, res.text
        records = self._records_for(res.json()["data"], dept)
        assert len(records) == 2
        named = next(r for r in records if r["session_name"] == "第一批")
        assert named["status"] == "待转训"

    async def test_add_session_rejects_department_not_in_level2_plan(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """部门不走这一批的二级转训（不在 dept_plan 的 level2 集合）时不给加场。"""
        batch_id, _record, _trainer, _a, _b, _dept = await self._create_batch_with_level2(
            db_session, client
        )
        res = await _add_session(client, batch_id, _unique_dept("未参与"), "第一批")
        assert res.status_code == 422, res.text

    async def test_session_name_uniqueness_within_department(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """同部门场次名唯一：整批保存具名重名 422、再建默认场次自动命名；改名撞已有场次名 422、改回空撞默认 422。"""
        batch_id, record, _trainer, _a, _b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        first = await _add_session(client, batch_id, dept, "第一批")
        assert first.status_code == 200, first.text
        named_id = next(
            r for r in self._records_for(first.json()["data"], dept)
            if r["session_name"] == "第一批"
        )["id"]

        dup = await _add_session(client, batch_id, dept, "第一批")
        assert dup.status_code == 422, dup.text
        # 再建默认场次不再 422：整批保存自动命名「第二批」（旧单条接口的拦截已随接口删除）
        second_default = await _add_session(client, batch_id, dept, None)
        assert second_default.status_code == 200, second_default.text
        names = sorted(r["session_name"] or "" for r in self._records_for(second_default.json()["data"], dept))
        assert names == ["", "第一批", "第二批"]

        rename = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{named_id}",
            json={"session_name": "第一批"},  # 原名原改（排除自己）应放行
        )
        assert rename.status_code == 200, rename.text
        clash = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{named_id}",
            json={"session_name": "第二批"},  # 撞已自动命名的第二批
        )
        assert clash.status_code == 422, clash.text
        rename_free = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{named_id}",
            json={"session_name": "第三批"},  # 空闲名放行
        )
        assert rename_free.status_code == 200, rename_free.text
        back_to_default = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{named_id}",
            json={"session_name": ""},  # 撞默认场次（record 那条就是空场次名）
        )
        assert back_to_default.status_code == 422, back_to_default.text

    async def test_refresh_roster_keeps_manual_sessions(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """刷新一级名单后手动加的场次不被清掉（部门还在二级计划里，同步只管部门级存亡）。"""
        batch_id, record, trainer, member, _b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        added = await _add_session(client, batch_id, dept, "第一批")
        assert added.status_code == 200, added.text
        await self._register(client, batch_id, record["id"], member)

        refreshed = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/roster/refresh"
        )
        assert refreshed.status_code == 200, refreshed.text
        records = self._records_for(refreshed.json()["data"], dept)
        assert len(records) == 2
        assert any(r["session_name"] == "第一批" for r in records)
        # 已登记过的默认场次名单也还在（刷新不碰认领过的记录）
        default_record = next(r for r in records if r["session_name"] is None)
        assert {t["employee_number"] for t in default_record["trainees"]} == {member.employee_number}

    async def test_batch_zip_uses_session_subfolders_for_multi_session_department(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """面授批次同部门两场都登记后整批打包：每场一套、zip 里按 部门/场次 分文件夹，两场材料互不覆盖。

        （2026-12-23 培训时间规则：纯自学改为部门合并一套 + 每场一份签到表，不再按场次分文件夹，
        见 TestFactorySelfStudyMaterials；面授保持每场一套。）"""
        batch_id, record, _trainer, member_a, member_b, dept = await self._create_batch_with_level2(
            db_session, client, training_method="面授"
        )
        added = await _add_session(client, batch_id, dept, "第一批")
        named_id = next(
            r for r in self._records_for(added.json()["data"], dept)
            if r["session_name"] == "第一批"
        )["id"]
        await self._register(client, batch_id, record["id"], member_a, "2026-12-10")
        await self._register(client, batch_id, named_id, member_b, "2026-12-11")

        res = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/materials")
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            names = zf.namelist()
            assert f"{dept}/默认场次/培训通知.docx" in names
            assert f"{dept}/第一批/培训通知.docx" in names
            assert len([n for n in names if n.endswith("培训通知.docx")]) == 2

    async def test_write_ledgers_per_session_dedupes_same_person_same_date(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """台账按场次各写各的：不同日期各写一条；同一人同一天两场只写一条（既有查重键）。"""
        batch_id, record, _trainer, member_a, _b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        added = await _add_session(client, batch_id, dept, "第一批")
        named_id = next(
            r for r in self._records_for(added.json()["data"], dept)
            if r["session_name"] == "第一批"
        )["id"]
        # 两场都勾同一个学员甲，日期不同
        await self._register(client, batch_id, record["id"], member_a, "2026-12-10")
        await self._register(client, batch_id, named_id, member_a, "2026-12-11")

        first = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}/write-ledger"
        )
        assert first.status_code == 200, first.text
        assert first.json()["data"]["written"] == 1
        second = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{named_id}/write-ledger"
        )
        assert second.status_code == 200, second.text
        assert second.json()["data"]["written"] == 1  # 日期不同，不算重复
        rewrite = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}/write-ledger"
        )
        assert rewrite.status_code == 200, rewrite.text
        # 2026-12-25 全量覆盖口径：本场的行先清后写（written=1）；另一场写的 12-11 行不动
        assert rewrite.json()["data"]["written"] == 1
        active_rows = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.employee_number == member_a.employee_number,
                TrainingLedger.is_deleted == False,  # noqa: E712
            )
        )).scalars().all()
        assert sorted((r.training_date.isoformat(),) for r in active_rows) == [
            ("2026-12-10",), ("2026-12-11",),
        ]

    async def test_rewrite_ledger_overwrites_date_changed_rows(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """重写台账=全量覆盖（2026-12-25「做错可纠」）：改了转训日期再写，旧日期的行软删、
        按新日期重写——不留「对不上场次」的旧行；其他来源同主题的行不动。"""
        batch_id, record, _trainer, member_a, _b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        await self._register(client, batch_id, record["id"], member_a, "2026-12-10")
        first = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}/write-ledger"
        )
        assert first.status_code == 200 and first.json()["data"]["written"] == 1, first.text

        # 改日期（做错可纠），再写台账
        await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}",
            json={"training_date": "2026-12-22"},
        )
        second = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}/write-ledger"
        )
        assert second.status_code == 200 and second.json()["data"]["written"] == 1, second.text
        rows = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.employee_number == member_a.employee_number,
                TrainingLedger.source_type == "factory_l2",
            )
        )).scalars().all()
        active = [r for r in rows if not r.is_deleted]
        assert [(r.training_date.isoformat(),) for r in active] == [("2026-12-22",)]
        assert {r.training_date.isoformat() for r in rows if r.is_deleted} == {"2026-12-10"}

    async def test_sync_sessions_allows_editing_ledger_written_session(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """2026-12-25「做错可纠」：已写台账/已完成的场次，场次名/日期/钟点在整批保存里都能改——
        此前这些字段被 422 锁死。改完重写台账即按新口径全量覆盖。"""
        batch_id, record, _trainer, member_a, _b, dept = await self._create_batch_with_level2(
            db_session, client, training_method="面授",
        )
        await self._register(client, batch_id, record["id"], member_a, "2026-12-10")
        written = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}/write-ledger"
        )
        assert written.status_code == 200 and written.json()["data"]["written"] == 1, written.text

        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        target = next(r for r in detail["records"] if r["id"] == record["id"])
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [{
                "record_id": target["id"],
                "session_name": "改名第一批",
                "training_date": "2026-12-15",
                "time_start": "09:00",
                "time_end": "11:00",
                "status": "已完成",
                "manual_employee_numbers": [member_a.employee_number],
            }]},
        )
        assert res.status_code == 200, res.text
        saved = next(
            r for r in res.json()["data"]["records"]
            if r["id"] == target["id"]
        )
        assert saved["session_name"] == "改名第一批"
        assert saved["training_date"] == "2026-12-15"
        assert saved["time_start"] == "09:00" and saved["time_end"] == "11:00"

    async def test_coverage_takes_union_of_all_sessions(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """覆盖核查口径：一人参加任一场次即算已覆盖；所有场次都缺席才进未覆盖名单。"""
        batch_id, record, _trainer, member_a, member_b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        added = await _add_session(client, batch_id, dept, "第一批")
        named_id = next(
            r for r in self._records_for(added.json()["data"], dept)
            if r["session_name"] == "第一批"
        )["id"]
        await self._register(client, batch_id, record["id"], member_a)
        await self._register(client, batch_id, named_id, member_b, "2026-12-11")

        res = await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}/coverage")
        assert res.status_code == 200, res.text
        numbers = {p["employee_number"] for p in res.json()["data"]["uncovered"]}
        assert member_a.employee_number not in numbers
        assert member_b.employee_number not in numbers


class TestDeptSessionSync:
    """分场次安排（日期 + 分类标签/单独点人选人）：一个部门的场次整批保存——按标签快照名单、
    单独点选与标签混合取并集、无标签不动手动名单、日期不得早于一级、列表外场次删除并连带
    清除它写入的二级台账（2026-12-23 起，已完成/已写台账也照删；对方品种的场次原样保留）。"""

    async def _create_batch_with_level2(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> tuple[str, dict[str, Any], TrainingRosterProfile, TrainingRosterProfile, TrainingRosterProfile, str]:
        """复用 TestLevel2Sessions 的建批助手（该助手不依赖 self，借实例直接委托）。"""
        return await TestLevel2Sessions._create_batch_with_level2(self, db_session, client)

    def _records_for(self, detail: dict[str, Any], department: str) -> list[dict[str, Any]]:
        """取某部门在本批里的全部场次记录（同 TestLevel2Sessions 口径）。"""
        return [r for r in detail["records"] if r["department"] == department]

    async def _register(
        self, client: AsyncClient, batch_id: str, record_id: str,
        member: TrainingRosterProfile, training_date: str = "2026-12-10",
    ) -> None:
        """登记某一场：填转训日期并勾选参训名单（同 TestLevel2Sessions 口径）。"""
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record_id}",
            json={
                "training_date": training_date,
                "trainees": [{"employee_number": member.employee_number, "name": member.name}],
            },
        )
        assert res.status_code == 200, res.text

    async def _tag(self, db_session: AsyncSession, member: TrainingRosterProfile, tag_name: str) -> None:
        """给员工打分类标签（created_by=测试用户姓名，分类拉人按创建人隔离）。"""
        from app.modules.hr.models import EmployeeTag

        db_session.add(EmployeeTag(
            employee_number=member.employee_number, tag_name=tag_name, created_by="HR测试员",
        ))
        await db_session.flush()

    async def test_sync_snapshots_trainees_from_tags(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """行带标签：保存时按标签把人算好快照进该场名单——一级人员（训师）被剔除、
        学员保留、标签本身存进 classification_tags 供回显、返回被剔除人数。"""
        batch_id, _record, trainer, member_a, member_b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        tag = f"白班{_rand()}"
        for m in (trainer, member_a, member_b):
            await self._tag(db_session, m, tag)

        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {"training_date": "2026-12-20", "classification_tags": [tag]},
                {"session_name": "第一批", "training_date": "2026-12-25", "classification_tags": [tag]},
            ]},
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        records = [r for r in data["records"] if r["department"] == dept]
        assert len(records) == 2
        default = next(r for r in records if r["session_name"] is None)
        named = next(r for r in records if r["session_name"] == "第一批")
        for row in (default, named):
            numbers = {t["employee_number"] for t in row["trainees"]}
            assert numbers == {member_a.employee_number, member_b.employee_number}
            assert row["classification_tags"] == [tag]
            assert row["training_date"] in ("2026-12-20", "2026-12-25")
            assert row["status"] == "待转训"
        # 训师已参加一级，按二级学员口径被剔除并计数
        assert data["trainees_dropped"] == 2

    async def test_sync_row_without_tags_keeps_manual_trainees(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """行不带标签 = 全量人员：该部门在册在职在岗的人进名单（一级人员训师被剔除），
        标签清空、日期照存。"""
        batch_id, record, _trainer, member_a, member_b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {"record_id": record["id"], "training_date": "2026-12-21"},
            ]},
        )
        assert res.status_code == 200, res.text
        kept = next(
            r for r in res.json()["data"]["records"] if r["id"] == record["id"]
        )
        numbers = {t["employee_number"] for t in kept["trainees"]}
        assert numbers == {member_a.employee_number, member_b.employee_number}
        assert kept["classification_tags"] is None  # 全量不挂标签
        assert kept["training_date"] == "2026-12-21"

    async def test_sync_manual_personnel_only_picks_specific_people(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """行只单独点人、不选标签（2026-12-22）：该场人员 = 点选的人（不是全量），
        点选快照存 manual_personnel 供回显，分类标签为空。"""
        batch_id, record, _trainer, member_a, member_b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {
                    "record_id": record["id"],
                    "training_date": "2026-12-20",
                    "manual_employee_numbers": [member_a.employee_number, member_b.employee_number],
                },
            ]},
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        row = self._records_for(data, dept)[0]
        assert {t["employee_number"] for t in row["trainees"]} == {
            member_a.employee_number, member_b.employee_number,
        }
        assert {p["employee_number"] for p in row["manual_personnel"]} == {
            member_a.employee_number, member_b.employee_number,
        }
        assert row["classification_tags"] is None
        assert data["trainees_missing"] == 0

    async def test_sync_manual_and_tags_union_with_dedupe(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """标签与单独点选混合（2026-12-22）：人员 = 标签人 ∪ 点选人（重复工号只留一份）；
        点选的已参加一级人员不可当二级学员，计 trainees_missing。"""
        batch_id, record, trainer, member_a, member_b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        tag = f"混选{_rand()}"
        for m in (trainer, member_a, member_b):
            await self._tag(db_session, m, tag)

        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {
                    "record_id": record["id"],
                    "training_date": "2026-12-20",
                    "classification_tags": [tag],
                    # member_b 与标签重复；trainer 已参加一级（点选口径不可选）
                    "manual_employee_numbers": [member_b.employee_number, trainer.employee_number],
                },
            ]},
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        row = self._records_for(data, dept)[0]
        assert {t["employee_number"] for t in row["trainees"]} == {
            member_a.employee_number, member_b.employee_number,
        }
        assert [p["employee_number"] for p in row["manual_personnel"]] == [member_b.employee_number]
        assert data["trainees_dropped"] == 2, "标签带入的训师 + 与点选重复的工号各计一次剔除"
        assert data["trainees_missing"] == 1, "已参加一级的点选工号应计数剔除"

    async def test_sync_manual_number_outside_department_dropped_and_counted(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """点选的工号不在该部门全量人员池里（离职/调走/别的部门）：剔除并计数回报，
        不塞进该场人员。"""
        batch_id, record, _trainer, member_a, _member_b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {
                    "record_id": record["id"],
                    "training_date": "2026-12-20",
                    "manual_employee_numbers": [member_a.employee_number, f"GONE{_rand()}"],
                },
            ]},
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        row = self._records_for(data, dept)[0]
        assert [t["employee_number"] for t in row["trainees"]] == [member_a.employee_number]
        assert data["trainees_missing"] == 1, "池里没有的工号应计数剔除"

    async def test_sync_manual_numbers_all_invalid_does_not_fall_back_to_whole_department(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """单独点了人但工号全都没解析出来时不能静默落成全部门人员：422 让管理员知道点选没生效。"""
        batch_id, record, _trainer, _member_a, _member_b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {
                    "record_id": record["id"],
                    "training_date": "2026-12-20",
                    "manual_employee_numbers": [f"GONE1{_rand()}", f"GONE2{_rand()}"],
                },
            ]},
        )
        assert res.status_code == 422, res.text

    async def test_sync_blocks_removing_tags_created_by_another_account(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """原标签由其他账号创建（2026-12-22）：当前账号取消勾选（想落成全量）422——
        不能管理别人标签选中的人。"""
        batch_id, record, _trainer, member_a, _member_b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        rec = await db_session.get(FactoryTrainingDeptRecord, record["id"])
        assert rec is not None
        rec.classification_tags = ["别人白班"]
        rec.classification_creator = "别人"
        rec.trainees = [{"employee_number": member_a.employee_number, "name": member_a.name}]
        await db_session.flush()

        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {"record_id": record["id"], "training_date": "2026-12-20"},
            ]},
        )
        assert res.status_code == 422, res.text
        assert "由其他账号创建" in res.text

    async def test_sync_keeps_stored_trainees_when_tags_unchanged(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """同名标签跨账号（2026-12-22）：当前账号有同名标签但人不同，标签未改动保存时
        保留原快照（不悄悄替换成当前账号标签的人），日期照常更新。"""
        batch_id, record, _trainer, member_a, member_b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        tag = f"同名{_rand()}"
        for m in (member_a, member_b):
            await self._tag(db_session, m, tag)  # 当前账号自己的同名标签（人不同）
        rec = await db_session.get(FactoryTrainingDeptRecord, record["id"])
        assert rec is not None
        rec.classification_tags = [tag]
        rec.classification_creator = "别人"
        rec.trainees = [{"employee_number": "GONE1", "name": "原名单甲"}]
        await db_session.flush()

        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {
                    "record_id": record["id"],
                    "training_date": "2026-12-22",
                    "classification_tags": [tag],
                },
            ]},
        )
        assert res.status_code == 200, res.text
        row = next(
            r for r in self._records_for(res.json()["data"], dept) if r["id"] == record["id"]
        )
        # 名单仍是别人存的原快照，没有被当前账号的同名标签替换
        assert [t["employee_number"] for t in row["trainees"]] == ["GONE1"]
        assert row["training_date"] == "2026-12-22"

    async def test_sync_auto_names_sessions_when_multiple_rows(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """多场时场次名自动命名：第一条空名保持默认场次，其余空名按「第一批/第二批」顺延；
        单场留空仍是默认场次。"""
        batch_id, record, _trainer, _a, _b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {"record_id": record["id"], "training_date": "2026-12-20"},
                {"training_date": "2026-12-25"},
                {"training_date": "2026-12-28"},
            ]},
        )
        assert res.status_code == 200, res.text
        records = self._records_for(res.json()["data"], dept)
        names = sorted(r["session_name"] or "" for r in records)
        assert names == ["", "第一批", "第二批"]
        single = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {"record_id": record["id"], "training_date": "2026-12-20"},
            ]},
        )
        assert single.status_code == 200, single.text
        assert self._records_for(single.json()["data"], dept)[0]["session_name"] is None

    async def test_sync_date_requires_level1_date_and_not_earlier(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """日期口径与登记一致：一级日期没填时安排场次日期 422；早于一级 422；当天及以后放行。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        _, item = await _add_plan_item(db_session, content_and_textbook=f"无一级日期{_rand()}", training_method="自学")
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"无一级日期{_rand()}",
            "initiator_department": d_init, "level1_all_departments": [],
            "plan_item_id": str(item.id),
        })
        assert res.status_code == 201, res.text
        batch_id = res.json()["data"]["id"]
        detail = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        record = next(r for r in detail["records"] if r["department"] == d_train)

        missing = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": d_train, "sessions": [{"training_date": "2026-12-20"}]},
        )
        assert missing.status_code == 422, missing.text

        put = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}",
            json={"level1_date": "2026-12-01"},
        )
        assert put.status_code == 200, put.text
        early = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": d_train, "sessions": [{"training_date": "2026-11-30"}]},
        )
        assert early.status_code == 422, early.text
        ok = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": d_train, "sessions": [
                {"record_id": record["id"], "training_date": "2026-12-01"},
            ]},
        )
        assert ok.status_code == 200, ok.text

    async def test_sync_rejects_duplicate_session_names_in_payload(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """一次保存里两行用同一场次名（含两行都留空撞默认场次）422，不落任何一行。"""
        batch_id, _record, _trainer, _a, _b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        dup = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {"session_name": "第一批", "training_date": "2026-12-20"},
                {"session_name": "第一批", "training_date": "2026-12-25"},
            ]},
        )
        assert dup.status_code == 422, dup.text
        # 两条空场次名不再算重复：多场时自动命名（第一条留默认、第二条补「第一批」）
        dup_default = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {"record_id": next(r for r in self._records_for(
                    (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"],
                    dept,
                ) if r["session_name"] is None)["id"], "training_date": "2026-12-20"},
                {"training_date": "2026-12-25"},
            ]},
        )
        assert dup_default.status_code == 200, dup_default.text
        names = sorted(r["session_name"] or "" for r in self._records_for(dup_default.json()["data"], dept))
        assert names == ["", "第一批"]

    async def test_sync_deletes_removed_untouched_session_and_protects_finished(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """列表里删掉的场次：没登记过的软删；已写台账/已完成的也能删——场次与它写的二级台账
        连带软删（2026-12-23 用户口径：登记错了要能整场删干净），别的来源台账不受影响。"""
        batch_id, record, _trainer, member_a, _b, dept = await self._create_batch_with_level2(
            db_session, client
        )
        await _add_session(client, batch_id, dept, "第一批")

        # 保留默认场、去掉「第一批」：未登记过，可删
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": [
                {"record_id": record["id"], "training_date": "2026-12-20"},
            ]},
        )
        assert res.status_code == 200, res.text
        remaining = self._records_for(res.json()["data"], dept)
        assert [r["id"] for r in remaining] == [record["id"]]

        # 默认场已写台账后再从列表里去掉：照删，场次与其台账连带软删
        await self._register(client, batch_id, record["id"], member_a)
        write = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}/write-ledger"
        )
        assert write.status_code == 200, write.text
        deleted = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": dept, "sessions": []},
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["data"]["deleted"]["sessions"] == 1
        assert deleted.json()["data"]["deleted"]["ledgers"] >= 1
        assert self._records_for(deleted.json()["data"], dept) == []
        active_ledgers = (await db_session.execute(
            select(func.count()).select_from(TrainingLedger).where(
                TrainingLedger.source_type == "factory_l2",
                TrainingLedger.source_id == record["id"],
                TrainingLedger.is_deleted == False,  # noqa: E712
            )
        )).scalar_one()
        assert active_ledgers == 0

    async def test_sync_rejects_department_not_in_level2_plan(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """部门不走这一批的二级转训时不给安排场次（与加一场同一道门槛）。"""
        batch_id, _record, _trainer, _a, _b, _dept = await self._create_batch_with_level2(
            db_session, client
        )
        res = await client.put(
            f"/api/v1/hr/factory-training/batches/{batch_id}/dept-sessions",
            json={"department": _unique_dept("未参与"), "sessions": [
                {"training_date": "2026-12-20"},
            ]},
        )
        assert res.status_code == 422, res.text


# ─── 满分设置（12-16 用户：问答记录表上选中的人恒满分、算进优秀人数、不参与随机） ───


async def _full_score_batch(
    db_session: AsyncSession, client: AsyncClient,
) -> tuple[str, TrainingRosterProfile, str, str]:
    """搭一场问答考核的批次：训师进一级名单、10 题 × 10 分（满分 100，优秀线 90、合格线 80）。

    题目分值细，随机出来的优秀是 90、合格是 80，只有满分设置选中的人才是 100——断言能分清。
    返回 (batch_id, 训师, 主题, 训师部门)。
    """
    d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
    trainer = await _add_profile(db_session, name=f"满分训师{_rand()}", department=d_train)
    await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
    subject = f"满分设置厂级培训{_rand()}"
    _, item = await _add_plan_item(
        db_session, content_and_textbook=subject, training_method="面授", assessment_method="问答"
    )
    res = await client.post("/api/v1/hr/factory-training/batches", json={
        "year": 2026, "subject": subject, "initiator_department": d_init,
        "plan_item_id": str(item.id), "level1_date": "2026-12-01",
    })
    assert res.status_code in (200, 201), res.text
    batch_id = res.json()["data"]["id"]
    res2 = await client.put(
        f"/api/v1/hr/factory-training/batches/{batch_id}/questions",
        json={"questions": [
            {"type": "问答", "question": f"满分考点{i}", "answer": "答案", "score": 10}
            for i in range(1, 11)
        ]},
    )
    assert res2.status_code == 200, res2.text
    return batch_id, trainer, subject, d_train


def _qa_record_rows(zip_bytes: bytes) -> dict[str, tuple[str, str]]:
    """从材料包的问答实操记录表里取「姓名 → (得分情况, 总分)」（合并格子压掉连续重复后是 4 列）。

    记录表是「考题表 + 得分表」两张表，受训人行在第二张——两张表的行都要找。
    """
    from docx import Document

    with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
        doc = Document(BytesIO(zf.read("问答实操记录表.docx")))
    rows: dict[str, tuple[str, str]] = {}
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text for c in row.cells]
            parts = [c for i, c in enumerate(cells) if i == 0 or c != cells[i - 1]]
            if len(parts) == 4 and parts[0].strip() and parts[3].strip().isdigit():
                rows[parts[0].strip()] = (parts[1].strip(), parts[3].strip())
    return rows


class TestFullScoreSetting:
    """问答实操记录表的「满分设置」：选中的人恒满分、算进优秀人数、不参与随机。

    名单存在批次（一级）/ 部门场次（二级）上，生成材料出记录表与写台账读同一份设置；
    改了名单之后，下一次出记录表 / 写台账按新名单重新定稿。
    """

    _BASE = "/api/v1/hr/factory-training/batches"

    async def _level1_rows(self, client: AsyncClient, batch_id: str) -> dict[str, tuple[str, str]]:
        res = await client.post(f"{self._BASE}/{batch_id}/level1-materials")
        assert res.status_code == 200, res.text
        return _qa_record_rows(res.content)

    async def test_level1_full_score_people_are_full_on_paper_and_in_ledger(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """一级：保存满分名单后出一级材料，选中的人在问答记录表上恒满分「全对」，重导不变；
        写台账带出的考核成绩就是这个满分。

        不在一级名单里的人保存时被丢弃，响应里只剩名单上的人。
        """
        batch_id, trainer, subject, _ = await _full_score_batch(db_session, client)
        res = await client.put(
            f"{self._BASE}/{batch_id}/level1-full-scores",
            json={"names": [trainer.name, "查无此人"]},
        )
        assert res.status_code == 200, res.text
        assert res.json()["data"]["level1_full_score_names"] == [trainer.name]

        first = await self._level1_rows(client, batch_id)
        assert first[trainer.name] == ("全对，所有题目回答正确", "100")
        assert (await self._level1_rows(client, batch_id))[trainer.name] == first[trainer.name]

        write = await client.post(f"{self._BASE}/{batch_id}/write-level1-ledger")
        assert write.status_code == 200, write.text
        ledgers = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.training_subject == subject,
                TrainingLedger.employee_number == trainer.employee_number,
            )
        )).scalars().all()
        assert len(ledgers) == 1 and ledgers[0].assessment_result == "100"

    async def test_level1_clearing_full_score_list_refinalizes(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """一级：把满分名单清空后再出材料，原来恒满分的人回到随机（不再满分），纸面与写台账都是新的一份。"""
        batch_id, trainer, subject, _ = await _full_score_batch(db_session, client)
        set_res = await client.put(
            f"{self._BASE}/{batch_id}/level1-full-scores", json={"names": [trainer.name]},
        )
        assert set_res.status_code == 200, set_res.text
        assert (await self._level1_rows(client, batch_id))[trainer.name][1] == "100"

        clear = await client.put(f"{self._BASE}/{batch_id}/level1-full-scores", json={"names": []})
        assert clear.status_code == 200, clear.text
        assert clear.json()["data"]["level1_full_score_names"] == []
        after = (await self._level1_rows(client, batch_id))[trainer.name][1]
        # 满分 100 只有满分设置能给；随机出来的是优秀 90 或合格 80
        assert after in ("90", "80"), after
        write = await client.post(f"{self._BASE}/{batch_id}/write-level1-ledger")
        assert write.status_code == 200, write.text
        ledgers = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.training_subject == subject,
                TrainingLedger.employee_number == trainer.employee_number,
            )
        )).scalars().all()
        assert len(ledgers) == 1 and ledgers[0].assessment_result == after

    async def test_record_full_score_setting_applies_to_level2_paper_and_ledger(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """二级：满分名单按场次存，只认这场参训名单里的人；这个部门的二级材料里选中的人恒满分，
        二级写台账带出满分。"""
        batch_id, trainer, subject, d_train = await _full_score_batch(db_session, client)
        member = await _add_profile(db_session, name=f"满分员{_rand()}", department=d_train)
        record_id = (await _batch_record(client, batch_id, d_train))["id"]
        register = await client.put(
            f"{self._BASE}/{batch_id}/records/{record_id}",
            json={
                "training_date": "2026-12-10",
                "trainees": [{"employee_number": member.employee_number, "name": member.name}],
            },
        )
        assert register.status_code == 200, register.text
        res = await client.put(
            f"{self._BASE}/{batch_id}/records/{record_id}/full-scores",
            # 训师参加的是一级、不是这场二级的学员：不在参训名单里，丢弃
            json={"names": [member.name, trainer.name]},
        )
        assert res.status_code == 200, res.text
        record = next(r for r in res.json()["data"]["records"] if r["id"] == record_id)
        assert record["full_score_names"] == [member.name]

        export = await client.post(f"{self._BASE}/{batch_id}/records/{record_id}/materials")
        assert export.status_code == 200, export.text
        assert _qa_record_rows(export.content)[member.name] == ("全对，所有题目回答正确", "100")

        write = await client.post(f"{self._BASE}/{batch_id}/records/{record_id}/write-ledger")
        assert write.status_code == 200, write.text
        ledgers = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.training_subject == subject,
                TrainingLedger.employee_number == member.employee_number,
            )
        )).scalars().all()
        assert len(ledgers) == 1 and ledgers[0].assessment_result == "100"

    async def test_full_score_names_must_be_a_list(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """满分名单必须是姓名列表：传字符串整个请求 422，不会把一个字符串当成一个姓名存进去。"""
        batch_id, _trainer, _subject, _ = await _full_score_batch(db_session, client)
        res = await client.put(
            f"{self._BASE}/{batch_id}/level1-full-scores", json={"names": "张三"},
        )
        assert res.status_code == 422, res.text


class TestLevel2DocumentsLeaveScope:
    """二级材料请假人数按「拉取的人员」归口（2026-12-18 用户口径）：标签选人按场次快照统计，
    全量记录维持部门口径。"""

    @staticmethod
    def _eval_stat(data: bytes, label: str) -> str:
        """评估表 docx 里某个标签右侧那格的文字（合并单元格只算一格，同 test_training_attendees 口径）。"""
        from docx import Document

        table = Document(BytesIO(data)).tables[0]
        for row in table.rows:
            cells = [c for i, c in enumerate(row.cells) if i == 0 or c._tc is not row.cells[i - 1]._tc]
            texts = [c.text.strip() for c in cells]
            for i, cell in enumerate(texts):
                if cell.startswith(label) and i + 1 < len(texts):
                    return texts[i + 1]
        raise AssertionError(f"评估表里没有「{label}」这一格")

    @staticmethod
    def _doc_text(data: bytes) -> str:
        """docx 正文与表格里的全部文字。"""
        from docx import Document

        doc = Document(BytesIO(data))
        return "".join(p.text for p in doc.paragraphs) + "".join(
            cell.text for table in doc.tables for row in table.rows for cell in row.cells
        )

    async def test_narrowed_record_counts_leave_within_snapshot(
        self, db_session: AsyncSession,
    ) -> None:
        """标签选人：请假人数只数拉取快照里的人（保存后转病假算缺席），同部门快照外的病假不算；
        没选标签的全量记录维持按部门统计（部门里两个病假都算）。
        名单同样按当前员工状态剔除（2026-12-18）：保存后转病假的人不进签到表、不占应到。"""
        from app.modules.hr.service.factory_training_materials import (
            build_level2_documents,
        )

        d_train = _unique_dept("二转")
        batch = FactoryTrainingBatch(
            year=2026, subject=f"二级请假{_rand()}", initiator_department="QA",
        )
        db_session.add(batch)
        await db_session.flush()
        attendee = await _add_profile(db_session, name=f"快照在岗{_rand()}", department=d_train)
        gone_sick = await _add_profile(
            db_session, name=f"快照病假{_rand()}", department=d_train, work_status="病假",
        )
        await _add_profile(db_session, name=f"快照外病假{_rand()}", department=d_train, work_status="病假")

        def _record(**overrides: Any) -> FactoryTrainingDeptRecord:
            return FactoryTrainingDeptRecord(
                batch_id=str(batch.id), department=d_train,
                trainers=[{"employee_number": attendee.employee_number, "name": attendee.name}],
                training_date=date(2026, 12, 18),
                trainees=[
                    {"employee_number": attendee.employee_number, "name": attendee.name},
                    {"employee_number": gone_sick.employee_number, "name": gone_sick.name},
                ],
                **overrides,
            )

        narrowed = _record(classification_tags=["班组长"], session_name="标签场")
        db_session.add(narrowed)
        await db_session.flush()
        docs = await build_level2_documents(db_session, batch, narrowed, None, None)
        by_name = dict(docs)
        evaluation = by_name["培训效果评估表.docx"]
        assert self._eval_stat(evaluation, "病假") == "1"
        # 应到人数 = 快照里仍在岗的人（保存后转病假的已从名单剔除）
        assert self._eval_stat(evaluation, "应到人数") == "1"
        sign_in = self._doc_text(by_name["培训签到表.docx"])
        assert attendee.name in sign_in
        assert gone_sick.name not in sign_in

        full = _record(session_name="全量场")
        db_session.add(full)
        await db_session.flush()
        docs = await build_level2_documents(db_session, batch, full, None, None)
        evaluation = next(b for name, b in docs if name == "培训效果评估表.docx")
        assert self._eval_stat(evaluation, "病假") == "2"


@pytest.mark.asyncio
async def test_responses_mask_people_for_variety_scope(db_session: AsyncSession) -> None:
    """品种限定下批次响应与二级记录的人员快照按可见工号屏蔽（2026-12-21 口径）：
    记录本身照常可见、培训师不屏蔽、无品种限定时原样返回全量。"""
    d = _unique_dept("品种屏蔽")
    mine = await _add_profile(db_session, name="我方人", department=d)
    other = await _add_profile(db_session, name="对方人", department=d)
    batch = FactoryTrainingBatch(
        year=2026, subject="品种屏蔽批次", initiator_department=d,
        level1_roster=[
            {"employee_number": mine.employee_number, "name": mine.name,
             "department": d, "roles": [], "reasons": []},
            {"employee_number": other.employee_number, "name": other.name,
             "department": d, "roles": [], "reasons": []},
        ],
    )
    db_session.add(batch)
    await db_session.flush()
    record = FactoryTrainingDeptRecord(
        batch_id=str(batch.id), department=d,
        trainer_employee_number=other.employee_number, trainer_name=other.name,
        trainers=[{"employee_number": other.employee_number, "name": other.name, "role": "培训师"}],
        trainees=[
            {"employee_number": mine.employee_number, "name": mine.name},
            {"employee_number": other.employee_number, "name": other.name},
        ],
    )
    db_session.add(record)
    await db_session.flush()

    visible = frozenset({str(mine.employee_number)})

    masked_batch = await _batch_response(db_session, batch, visible=visible)
    assert [r["employee_number"] for r in masked_batch["level1_roster"]] == [str(mine.employee_number)]
    full_batch = await _batch_response(db_session, batch, visible=None)
    assert len(full_batch["level1_roster"]) == 2

    masked_rec = _record_response(record, visible=visible)
    assert [t["employee_number"] for t in masked_rec["trainees"]] == [str(mine.employee_number)]
    # 培训师不屏蔽（2026-12-21 口径）
    assert masked_rec["trainers"][0]["employee_number"] == str(other.employee_number)
    assert masked_rec["trainer_name"] == other.name
    assert len(_record_response(record, visible=None)["trainees"]) == 2


@pytest.mark.asyncio
async def test_write_ledgers_for_record_narrows_to_visible(
    db_session: AsyncSession, test_user: Any,
) -> None:
    """品种限定下写台账只写可见工号（2026-12-21 口径「不可改动别人的信息」）：对方的人不写。"""
    from app.modules.hr.service.factory_training import write_ledgers_for_record

    d = _unique_dept("台账收窄")
    mine = await _add_profile(db_session, name="我方人", department=d)
    other = await _add_profile(db_session, name="对方人", department=d)
    batch = FactoryTrainingBatch(year=2026, subject="台账收窄批次", initiator_department=d)
    db_session.add(batch)
    await db_session.flush()
    record = FactoryTrainingDeptRecord(
        batch_id=str(batch.id), department=d, training_date=date.today(),
        trainees=[
            {"employee_number": mine.employee_number, "name": mine.name},
            {"employee_number": other.employee_number, "name": other.name},
        ],
    )
    db_session.add(record)
    await db_session.flush()

    result = await write_ledgers_for_record(
        db_session, batch, record, operator_id=test_user.id,
        visible=frozenset({str(mine.employee_number)}),
    )
    assert result["written"] == 1
    rows = (await db_session.execute(
        select(TrainingLedger).where(TrainingLedger.source_id == str(record.id))
    )).scalars().all()
    assert [r.employee_number for r in rows] == [str(mine.employee_number)]
    # 快照本身不被动：对方的人仍在场次名单里
    assert {t["employee_number"] for t in record.trainees} == {
        str(mine.employee_number), str(other.employee_number),
    }


@pytest.mark.asyncio
async def test_narrowed_score_rows_for_reuses_or_freshens(db_session: AsyncSession) -> None:
    """品种收窄下的成绩行：块盖得住就沿用、盖不住只给我的人现随机，不影响块本身。"""
    from app.modules.hr.service.qa_auto_scores import (
        ensure_stored_score_rows,
        narrowed_score_rows_for,
    )

    questions = [
        {"type": "问答", "question": "题1", "answer": "答", "score": 10, "source": None},
    ]
    stored = ensure_stored_score_rows(
        None, questions, ["我方人", "对方人"], date(2026, 12, 21),
    )
    assert stored is not None
    # 块盖得住（题目没变、两人都在块里）→ 沿用块里的分
    reused = narrowed_score_rows_for(stored, questions, ["我方人"], date(2026, 12, 22))
    assert reused is not None and [r["name"] for r in reused] == ["我方人"]
    assert reused[0]["total_score"] == next(
        r["total_score"] for r in stored["rows"] if r["name"] == "我方人"
    )
    assert reused[0]["assessed_date"] == "2026-12-22"  # 考核日期跟着这一次的
    # 块盖不住（块里没这个人）→ 只给我的人现随机，返回的行不含别人
    fresh = narrowed_score_rows_for(stored, questions, ["新人"], date(2026, 12, 21))
    assert fresh is not None and [r["name"] for r in fresh] == ["新人"]
    assert len(fresh) == 1




class TestFactorySessionClaimIsolation:
    """厂级二级转训的场次级登记认领隔离（2026-12-24 口径，取代 12-22 的品种屏蔽）。

    同部门的两个受限培训管理员：批次详情/登记弹窗看得到公共场次（空壳/全量登记的）和
    自己登记的场次，其他管理员登记认领的场次看不见也碰不得——整批保存删不掉对方场次，
    乐观锁只比对可见场次，撞名给语境提示；直达写接口对对方场次 403。
    """

    @staticmethod
    async def _ensure_user(
        db_session: AsyncSession, user_id: uuid.UUID, name: str = "受限员",
    ) -> None:
        """给手工上下文的账号 ID 落一条 identity.users 行——created_by 是外键，
        受限管理员的认领写入要有真实账号行（生产环境登录人天然有，测试里手工造）。"""
        from sqlalchemy import select as _select

        from app.platform.identity.models import User

        exists = (await db_session.execute(
            _select(User).where(User.id == user_id)
        )).scalar_one_or_none()
        if exists is None:
            db_session.add(User(id=user_id, name=name))
            await db_session.flush()

    @staticmethod
    def _ctx(dept: str, user_id: uuid.UUID, visible: frozenset[str]) -> Any:
        """构造「部门范围 + 指定账号」的手工 HrAccessContext（不走授权数据，直测认领口径）。

        user_id 是认领归属的比对键（created_by）；visible 是品种对「人」的收窄，只影响
        名单屏蔽与取人池，不再影响场次可见性（2026-12-24 起场次按认领人判）。
        """
        from app.modules.hr.deps import HrAccessContext

        class _U:
            id = user_id
            name = "受限员"
            employee_no = "R001"

        return HrAccessContext(
            user=_U(),  # type: ignore[arg-type]
            data_scope="department",
            department=dept,
            employee_number="R001",
            scoped_departments=frozenset({dept}),
            visible_employee_numbers=visible,
        )

    @staticmethod
    def _full_ctx(user_id: uuid.UUID) -> Any:
        """全量数据权限账号的手工上下文：所有范围校验直通、登记不认领（场次恒公共）。"""
        from app.modules.hr.deps import HrAccessContext

        class _U:
            id = user_id
            name = "全量员"
            employee_no = "F001"

        return HrAccessContext(
            user=_U(),  # type: ignore[arg-type]
            data_scope="all",
            department=None,
            employee_number="F001",
            scoped_departments=frozenset(),
            visible_employee_numbers=None,
        )

    async def _setup_two_claimed_sessions(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> tuple[str, dict[str, Any], str, dict[str, Any], TrainingRosterProfile, TrainingRosterProfile, str, uuid.UUID]:
        """建批次并让「管理员乙」认领两场：乙一次保存给默认场次排上人（空壳→有内容即认领）
        并新建「B场」——两场都归乙，对其他受限管理员（甲）都不可见。

        返回 (批次ID, 默认场次记录, B场记录ID, B场记录, 学员甲, 学员乙, 部门, 乙的账号ID)。
        """
        from app.modules.hr.schemas.factory_training import (
            DeptSessionRow,
            DeptSessionsSyncBody,
        )
        from app.modules.hr.service.factory_training import sync_dept_sessions

        batch_id, record, _trainer, member_a, member_b, dept = (
            await TestLevel2Sessions._create_batch_with_level2(self, db_session, client)
        )
        user_b = uuid.uuid4()
        await self._ensure_user(db_session, user_b, "管理员乙")
        ctx_b = self._ctx(dept, user_b, frozenset({member_b.employee_number}))
        # 乙的视角一次保存两场（默认场次此时还是公共空壳，对乙可见）
        await sync_dept_sessions(db_session, ctx_b, batch_id, DeptSessionsSyncBody(
            department=dept,
            sessions=[
                DeptSessionRow(
                    record_id=record["id"], training_date=date(2026, 12, 10),
                    manual_employee_numbers=[member_b.employee_number],
                ),
                DeptSessionRow(
                    session_name="B场", training_date=date(2026, 12, 12),
                    manual_employee_numbers=[member_b.employee_number],
                ),
            ],
        ))
        b_row = next(
            r for r in (await client.get(
                f"/api/v1/hr/factory-training/batches/{batch_id}"
            )).json()["data"]["records"]
            if r["department"] == dept and r["session_name"] == "B场"
        )
        return batch_id, record, b_row["id"], b_row, member_a, member_b, dept, user_b

    async def test_batch_detail_hides_other_admins_sessions(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """批次详情只出自己看得见的场次：受限账号看不到其他管理员登记认领的两场，
        无限量权限账号全都能看。

        业务场景：管理员甲打开批次详情，「二级转训登记」页签里没有乙登记的场次
        （日期/培训师/名单完全不出现）——看不到也改不了。
        """
        from app.modules.hr.service.factory_training import (
            _batch_detail_response,
            get_batch_or_404,
        )

        batch_id, record, _b_id, b_row, member_a, _member_b, dept, _user_b = (
            await self._setup_two_claimed_sessions(db_session, client)
        )
        batch = await get_batch_or_404(db_session, batch_id)

        # 甲（和乙不同的账号）：乙登记认领的两场都不出列表
        ctx = self._ctx(dept, uuid.uuid4(), frozenset({member_a.employee_number}))
        data = await _batch_detail_response(db_session, batch, ctx)
        assert [r["id"] for r in data["records"] if r["department"] == dept] == []
        # 全量视角：两场都在（12-21 人员屏蔽口径不变）
        full = (await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")).json()["data"]
        ids = {r["id"] for r in full["records"] if r["department"] == dept}
        assert {record["id"], b_row["id"]} <= ids

    async def test_sync_keeps_invisible_sessions_intact(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """整批保存不删对方场次：受限账号的提交列表里只有自己的新场次，
        看不见的场次（日期/名单/状态）原样保留——一次保存绝不能把别人的登记清掉。"""
        from app.modules.hr.schemas.factory_training import (
            DeptSessionRow,
            DeptSessionsSyncBody,
        )
        from app.modules.hr.service.factory_training import sync_dept_sessions

        batch_id, record, _b_id, _b_row, member_a, member_b, dept, _user_b = (
            await self._setup_two_claimed_sessions(db_session, client)
        )
        user_a = uuid.uuid4()
        await self._ensure_user(db_session, user_a, "管理员甲")
        ctx = self._ctx(dept, user_a, frozenset({member_a.employee_number}))

        data = await sync_dept_sessions(db_session, ctx, batch_id, DeptSessionsSyncBody(
            department=dept,
            sessions=[DeptSessionRow(
                session_name="甲的场次", training_date=date(2026, 12, 15),
                manual_employee_numbers=[member_a.employee_number],
            )],
        ))
        # 回显只带自己的场次
        assert [r["session_name"] for r in data["records"] if r["department"] == dept] == ["甲的场次"]
        # 库里：对方两场原样保留 + 自己新场次
        rows = (await db_session.execute(
            select(FactoryTrainingDeptRecord).where(
                FactoryTrainingDeptRecord.batch_id == batch_id,
                FactoryTrainingDeptRecord.department == dept,
                FactoryTrainingDeptRecord.is_deleted == False,  # noqa: E712
            )
        )).scalars().all()
        by_name = {r.session_name: r for r in rows}
        assert set(by_name) == {None, "B场", "甲的场次"}
        # 对方的默认场次：乙的名单与日期分毫未动
        kept_default = by_name[None]
        assert [t["employee_number"] for t in kept_default.trainees] == [member_b.employee_number]
        assert kept_default.training_date == date(2026, 12, 10)
        assert kept_default.status == "待转训"
        assert by_name["甲的场次"].trainees == [
            {"employee_number": member_a.employee_number, "name": member_a.name},
        ]

    async def test_sync_optimistic_lock_ignores_invisible_sessions(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """乐观锁只比对可见场次：其他管理员刚保存过的场次不把自己误判成「他处变更」；
        自己看得见的场次在他处变更后照常 422 拦截。

        业务场景：弹窗基线（opened_at）只从看得见的场次算——对方在你看不见的地方
        登记，不该把你的保存顶回去；但看得见的场次被人改过，仍然要拦。
        """
        from datetime import UTC, datetime

        from fastapi import HTTPException

        from app.modules.hr.schemas.factory_training import (
            DeptSessionRow,
            DeptSessionsSyncBody,
        )
        from app.modules.hr.service.factory_training import sync_dept_sessions

        batch_id, _record, _b_id, _b_row, member_a, _member_b, dept, _user_b = (
            await self._setup_two_claimed_sessions(db_session, client)
        )
        user_a = uuid.uuid4()
        await self._ensure_user(db_session, user_a, "管理员甲")
        ctx = self._ctx(dept, user_a, frozenset({member_a.employee_number}))
        # 基线取过去时间：乙两场刚保存过（updated_at=现在），但甲看不见 → 不拦，保存成功
        first = await sync_dept_sessions(db_session, ctx, batch_id, DeptSessionsSyncBody(
            department=dept,
            sessions=[DeptSessionRow(
                session_name="甲的场次", training_date=date(2026, 12, 15),
                manual_employee_numbers=[member_a.employee_number],
            )],
            opened_at=datetime(2020, 1, 1, tzinfo=UTC),
        ))
        mine_id = next(
            r["id"] for r in first["records"]
            if r["department"] == dept and r["session_name"] == "甲的场次"
        )
        # 自己可见的场次在基线之后被他处保存过（上一行刚保存过）→ 422 拦截
        with pytest.raises(HTTPException) as exc_info:
            await sync_dept_sessions(db_session, ctx, batch_id, DeptSessionsSyncBody(
                department=dept,
                sessions=[DeptSessionRow(
                    record_id=mine_id, session_name="甲的场次", training_date=date(2026, 12, 16),
                    manual_employee_numbers=[member_a.employee_number],
                )],
                opened_at=datetime(2020, 1, 1, tzinfo=UTC),
            ))
        assert exc_info.value.status_code == 422
        assert "他处变更" in str(exc_info.value.detail)

    async def test_sync_default_name_collision_prompts_rename(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """默认场次名被对方占用：受限账号再存默认场次会撞唯一索引——给语境明确的
        提示（而不是无声的 IntegrityError「保存冲突」），引导换个场次名。"""
        from fastapi import HTTPException

        from app.modules.hr.schemas.factory_training import (
            DeptSessionRow,
            DeptSessionsSyncBody,
        )
        from app.modules.hr.service.factory_training import sync_dept_sessions

        batch_id, _record, _b_id, _b_row, member_a, _member_b, dept, _user_b = (
            await self._setup_two_claimed_sessions(db_session, client)
        )
        ctx = self._ctx(dept, uuid.uuid4(), frozenset({member_a.employee_number}))

        with pytest.raises(HTTPException) as exc_info:
            await sync_dept_sessions(db_session, ctx, batch_id, DeptSessionsSyncBody(
                department=dept,
                sessions=[DeptSessionRow(
                    training_date=date(2026, 12, 15),
                    manual_employee_numbers=[member_a.employee_number],
                )],
            ))
        assert exc_info.value.status_code == 422
        assert "默认场次" in str(exc_info.value.detail)
        assert "其他培训管理员" in str(exc_info.value.detail)

    async def test_sync_auto_names_yield_to_invisible_taken_names(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """自动编号给看不见的占名让位：其他管理员占了「第一批」，自己补名的空名场次
        顺延成「第二批」——两个管理员各自补名不会撞进唯一索引。

        业务场景：甲先用默认场次登记自己的人，乙（看不到甲的默认场次）再存一场
        「第一批」；甲回头加第二场不填名——自动编号跳过被占的「第一批」。
        """
        from app.modules.hr.schemas.factory_training import (
            DeptSessionRow,
            DeptSessionsSyncBody,
        )
        from app.modules.hr.service.factory_training import sync_dept_sessions

        batch_id, record, _trainer, member_a, member_b, dept = (
            await TestLevel2Sessions._create_batch_with_level2(self, db_session, client)
        )
        user_a = uuid.uuid4()
        user_b = uuid.uuid4()
        await self._ensure_user(db_session, user_a, "管理员甲")
        await self._ensure_user(db_session, user_b, "管理员乙")
        # 甲先占默认场次（自己的账号保存，只可见甲的人）
        await sync_dept_sessions(db_session,
            self._ctx(dept, user_a, frozenset({member_a.employee_number})),
            batch_id, DeptSessionsSyncBody(
                department=dept,
                sessions=[DeptSessionRow(
                    record_id=record["id"], training_date=date(2026, 12, 15),
                    manual_employee_numbers=[member_a.employee_number],
                )],
            ))
        # 乙（另一个账号）看不到甲的默认场次，存一场「第一批」
        await sync_dept_sessions(db_session,
            self._ctx(dept, user_b, frozenset({member_b.employee_number})),
            batch_id, DeptSessionsSyncBody(
                department=dept,
                sessions=[DeptSessionRow(
                    session_name="第一批", training_date=date(2026, 12, 12),
                    manual_employee_numbers=[member_b.employee_number],
                )],
            ))
        # 甲再补一场空名场次：自动编号跳过被乙占住的「第一批」
        data = await sync_dept_sessions(db_session,
            self._ctx(dept, user_a, frozenset({member_a.employee_number})),
            batch_id, DeptSessionsSyncBody(
                department=dept,
                sessions=[
                    DeptSessionRow(
                        record_id=record["id"], training_date=date(2026, 12, 15),
                        manual_employee_numbers=[member_a.employee_number],
                    ),
                    DeptSessionRow(
                        training_date=date(2026, 12, 16),
                        manual_employee_numbers=[member_a.employee_number],
                    ),
                ],
            ))
        names = {r["session_name"] for r in data["records"] if r["department"] == dept}
        assert names == {None, "第二批"}
        # 库里三场俱全：甲的默认、乙的第一批（不可见但保留）、甲的第二批
        stored = (await db_session.execute(
            select(FactoryTrainingDeptRecord.session_name).where(
                FactoryTrainingDeptRecord.batch_id == batch_id,
                FactoryTrainingDeptRecord.department == dept,
                FactoryTrainingDeptRecord.is_deleted == False,  # noqa: E712
            )
        )).scalars().all()
        assert set(stored) == {None, "第一批", "第二批"}

    async def test_direct_write_apis_reject_invisible_session(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """直达写接口的场次可见性守卫：受限账号对其他管理员认领的场次改名单 → 403
        （部门范围校验通过，但场次是别人登记的——看不见碰不得）。"""
        from app.core.exceptions import ForbiddenException
        from app.modules.hr.schemas.factory_training import FactoryRecordUpdateBody
        from app.modules.hr.service.factory_training import update_record

        batch_id, record, _b_id, _b_row, member_a, _member_b, dept, _user_b = (
            await self._setup_two_claimed_sessions(db_session, client)
        )
        ctx = self._ctx(dept, uuid.uuid4(), frozenset({member_a.employee_number}))

        with pytest.raises(ForbiddenException) as exc_info:
            await update_record(db_session, ctx, batch_id, record["id"], FactoryRecordUpdateBody(
                training_date=date(2026, 12, 20),
                trainees=[{"employee_number": member_a.employee_number, "name": member_a.name}],
            ))
        assert "其他培训管理员" in str(exc_info.value)

    async def test_coverage_output_masks_other_variety_people(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """覆盖核查的展示按可见集收口：核查计算保持全厂口径（自己品种的人是否被
        对方场次覆盖照样算得对），但名单里不出对方品种的人。"""
        from app.modules.hr.service.factory_training import (
            compute_coverage,
            get_batch_or_404,
        )

        batch_id, _record, _b_id, _b_row, member_a, member_b, dept, _user_b = (
            await self._setup_two_claimed_sessions(db_session, client)
        )
        # 覆盖核查是按「人」收口的品种口径，与认领无关——乙被对方场次覆盖了；甲没参加任何场次
        batch = await get_batch_or_404(db_session, batch_id)

        # 只可见甲：未覆盖名单里有甲（我的、确实漏训），没有乙（对方的）
        mine_only = await compute_coverage(
            db_session, batch, visible=frozenset({member_a.employee_number}),
        )
        numbers = {p["employee_number"] for p in mine_only["uncovered"]}
        assert member_a.employee_number in numbers
        assert member_b.employee_number not in numbers
        # 也可见乙：乙仍不在未覆盖名单（对方场次确实覆盖了她——全厂计算口径保持）
        both = await compute_coverage(
            db_session, batch,
            visible=frozenset({member_a.employee_number, member_b.employee_number}),
        )
        numbers_both = {p["employee_number"] for p in both["uncovered"]}
        assert member_a.employee_number in numbers_both
        assert member_b.employee_number not in numbers_both
        assert both["covered_count"] >= 1

    async def test_batch_materials_only_export_visible_sessions(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """打包全部材料只含看得见的场次：受限账号导出的 zip 里只有自己登记的场次材料，
        其他管理员认领的场次整场跳过（不再被「名单屏蔽后为空」422 炸掉整包）。

        2026-12-23 培训时间规则（计划方式=自学）：通知按「部门 × 操作人可见场次」合并一份
        （按操作人权限归口）——受限账号只见自己那一场（签到表不带场次名），全量账号三场合并
        一套、签到表每场一份（带场次名后缀）。
        """
        import zipfile as zf_mod

        from app.modules.hr.service.factory_training import export_batch_materials

        batch_id, _record, _b_id, _b_row, member_a, _member_b, dept, _user_b = (
            await self._setup_two_claimed_sessions(db_session, client)
        )
        # 自己也登记一场（服务级保存：只动自己看得见的场次），避免「全空 422」
        from app.modules.hr.schemas.factory_training import (
            DeptSessionRow,
            DeptSessionsSyncBody,
        )
        from app.modules.hr.service.factory_training import sync_dept_sessions

        user_a = uuid.uuid4()
        await self._ensure_user(db_session, user_a, "管理员甲")
        ctx = self._ctx(dept, user_a, frozenset({member_a.employee_number}))
        await sync_dept_sessions(db_session, ctx, batch_id, DeptSessionsSyncBody(
            department=dept,
            sessions=[DeptSessionRow(
                session_name="甲的场次", training_date=date(2026, 12, 15),
                manual_employee_numbers=[member_a.employee_number],
            )],
        ))

        buf, _subject = await export_batch_materials(db_session, batch_id, None, ctx)
        names = zf_mod.ZipFile(buf).namelist()
        notices = [n for n in names if n.endswith("培训通知.docx")]
        # 只剩自己那一场：通知合并一份（单场签到表不带场次名后缀），对方的场次完全不在
        assert notices == [f"{dept}/培训通知.docx"]
        assert f"{dept}/培训签到表.docx" in names
        assert all("B场" not in n for n in names)

        # 全量视角：同部门三场合并一套——通知一份、签到表每场一份（带场次名区分）
        buf_all, _ = await export_batch_materials(db_session, batch_id, None, None)
        names_all = zf_mod.ZipFile(buf_all).namelist()
        assert [n for n in names_all if n.endswith("培训通知.docx")] == [f"{dept}/培训通知.docx"]
        assert sorted(n for n in names_all if "培训签到表" in n) == sorted([
            f"{dept}/培训签到表（默认场次）.docx",
            f"{dept}/培训签到表（B场）.docx",
            f"{dept}/培训签到表（甲的场次）.docx",
        ])
        # 全部场次都被别的管理员认领 → 明确 422（而不是空 zip）
        from app.core.exceptions import AppException

        with pytest.raises(AppException) as exc_info:
            await export_batch_materials(
                db_session, batch_id, None,
                self._ctx(dept, uuid.uuid4(), frozenset({f"看不见的{_rand()}"})),
            )
        assert "其他培训管理员" in str(exc_info.value)

    async def test_placeholder_claimed_on_first_save(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """空壳→有内容的首次保存认领：公共默认场次被受限管理员排上人后归他名下
        （created_by 落账号 ID），其他受限管理员从此看不见它。"""
        from app.modules.hr.schemas.factory_training import (
            DeptSessionRow,
            DeptSessionsSyncBody,
        )
        from app.modules.hr.service.factory_training import (
            get_batch_or_404,
            sync_dept_sessions,
        )

        batch_id, record, _trainer, member_a, _member_b, dept = (
            await TestLevel2Sessions._create_batch_with_level2(self, db_session, client)
        )
        # 保存前：自动生成的默认场次是公共空壳，created_by 为空
        stored = (await db_session.execute(
            select(FactoryTrainingDeptRecord).where(
                FactoryTrainingDeptRecord.id == record["id"]
            )
        )).scalar_one()
        assert stored.created_by is None

        user_b = uuid.uuid4()
        await self._ensure_user(db_session, user_b, "管理员乙")
        await sync_dept_sessions(db_session,
            self._ctx(dept, user_b, frozenset({_member_b.employee_number})),
            batch_id, DeptSessionsSyncBody(
                department=dept,
                sessions=[DeptSessionRow(
                    record_id=record["id"], training_date=date(2026, 12, 10),
                    manual_employee_numbers=[_member_b.employee_number],
                )],
            ))
        # 首次保存认领：created_by 落保存人账号 ID
        await db_session.refresh(stored)
        assert stored.created_by == user_b
        # 另一个受限管理员（甲）从此看不见这场
        batch = await get_batch_or_404(db_session, batch_id)
        from app.modules.hr.service.factory_training import _batch_detail_response

        data = await _batch_detail_response(
            db_session, batch,
            self._ctx(dept, uuid.uuid4(), frozenset({member_a.employee_number})),
        )
        assert [r["id"] for r in data["records"] if r["department"] == dept] == []

    async def test_unrestricted_register_keeps_session_public(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """全量账号登记不认领：场次恒公共，每个受限管理员都看得到——人员名单仍按
        各自可见工号集屏蔽（品种只收窄人，2026-12-24 口径）。"""
        from app.modules.hr.schemas.factory_training import (
            DeptSessionRow,
            DeptSessionsSyncBody,
        )
        from app.modules.hr.service.factory_training import (
            _batch_detail_response,
            get_batch_or_404,
            sync_dept_sessions,
        )

        batch_id, record, _trainer, member_a, member_b, dept = (
            await TestLevel2Sessions._create_batch_with_level2(self, db_session, client)
        )
        # 全量账号给默认场次排上人（两种人各一个：甲可见的与乙可见的）
        await sync_dept_sessions(db_session, self._full_ctx(uuid.uuid4()), batch_id,
            DeptSessionsSyncBody(
                department=dept,
                sessions=[DeptSessionRow(
                    record_id=record["id"], training_date=date(2026, 12, 10),
                    manual_employee_numbers=[member_a.employee_number, member_b.employee_number],
                )],
            ))
        # 全量登记不认领：created_by 仍为空
        stored = (await db_session.execute(
            select(FactoryTrainingDeptRecord).where(
                FactoryTrainingDeptRecord.id == record["id"]
            )
        )).scalar_one()
        assert stored.created_by is None

        batch = await get_batch_or_404(db_session, batch_id)
        # 两个受限管理员都看得见这场（公共），名单各按自己的可见集屏蔽
        for member in (member_a, member_b):
            data = await _batch_detail_response(
                db_session, batch,
                self._ctx(dept, uuid.uuid4(), frozenset({member.employee_number})),
            )
            rows = [r for r in data["records"] if r["department"] == dept]
            assert [r["id"] for r in rows] == [record["id"]]
            assert [t["employee_number"] for t in rows[0]["trainees"]] == [
                member.employee_number,
            ]

    async def test_new_named_session_claimed_at_creation(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """弹窗里新建的具名场次创建即认领：受限管理员加的场次立刻归自己名下，
        其他管理员看不见（新增场次是操作人主动发起的登记）。"""
        from app.modules.hr.schemas.factory_training import (
            DeptSessionRow,
            DeptSessionsSyncBody,
        )
        from app.modules.hr.service.factory_training import sync_dept_sessions

        batch_id, _record, _trainer, member_a, _member_b, dept = (
            await TestLevel2Sessions._create_batch_with_level2(self, db_session, client)
        )
        user_a = uuid.uuid4()
        await self._ensure_user(db_session, user_a, "管理员甲")
        data = await sync_dept_sessions(db_session,
            self._ctx(dept, user_a, frozenset({member_a.employee_number})),
            batch_id, DeptSessionsSyncBody(
                department=dept,
                sessions=[DeptSessionRow(
                    session_name="甲新建场", training_date=date(2026, 12, 15),
                    manual_employee_numbers=[member_a.employee_number],
                )],
            ))
        new_id = next(
            r["id"] for r in data["records"]
            if r["department"] == dept and r["session_name"] == "甲新建场"
        )
        stored = (await db_session.execute(
            select(FactoryTrainingDeptRecord).where(
                FactoryTrainingDeptRecord.id == new_id
            )
        )).scalar_one()
        assert stored.created_by == user_a

    async def test_claimant_account_deleted_releases_session(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """认领人账号软删（离职停用）后场次重归公共：其他受限管理员重新看得见——
        离职管理员的登记不该跟着消失成无主死数据。"""
        from sqlalchemy import update

        from app.modules.hr.service.factory_training import (
            _batch_detail_response,
            get_batch_or_404,
        )
        from app.platform.identity.models import User

        batch_id, record, b_id, _b_row, member_a, _member_b, dept, user_b = (
            await self._setup_two_claimed_sessions(db_session, client)
        )
        batch = await get_batch_or_404(db_session, batch_id)
        ctx_a = self._ctx(dept, uuid.uuid4(), frozenset({member_a.employee_number}))

        # 乙在职：甲看不到乙认领的默认场次
        data = await _batch_detail_response(db_session, batch, ctx_a)
        assert record["id"] not in {r["id"] for r in data["records"] if r["department"] == dept}
        # 乙离职（通讯录同步软删账号）——setup 已落账号行，这里只翻软删标记
        await db_session.execute(
            update(User).where(User.id == user_b).values(is_deleted=True)
        )
        await db_session.flush()
        # 甲重新看得见乙的两场（认领失效、整场重归公共；人员按甲的可见集屏蔽）
        data = await _batch_detail_response(db_session, batch, ctx_a)
        rows = [r for r in data["records"] if r["department"] == dept]
        assert {r["id"] for r in rows} == {record["id"], b_id}
