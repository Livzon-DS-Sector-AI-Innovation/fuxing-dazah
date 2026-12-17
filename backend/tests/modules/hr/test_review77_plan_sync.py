"""PR #77 评审：年度计划明细 → 执行批次的自动同步（权限、旧批次授课人、重传结果提示）。

业务背景（2026-12-16 用户口径「两边同步」）：年度计划是源头，明细一保存（编辑弹窗 / 重传 Excel）
培训主题 / 一级培训日期 / 授课人就按明细带到已发起的培训执行批次。评审指出三处：

- 自动同步会改写执行批次（重算一级名单快照、增删二级转训记录），可只有年度计划权限的人也走得通——
  同样的操作在执行页要点「同步年度计划」，要培训管理权限；
- 加授课人列之前发起的旧批次授课人为空、页面回落显示计划的培训师，计划换了培训师却判成「没变」，
  名单快照不重算；
- 重传 Excel 的同步结果被丢弃：日期晚于已登记二级场次而没同步，上传的人完全不知道。
"""

from io import BytesIO
from typing import Any
from unittest.mock import patch
from uuid import UUID

import pytest
from httpx import AsyncClient
from openpyxl import Workbook
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import (
    DeptTrainingPersonnel,
    FactoryTrainingBatch,
    TrainingRosterProfile,
)
from app.platform.identity.models import User
from tests.modules.hr.test_plan_item_batch_sync import (
    _UPLOAD_YEAR,
    _XLSX_MIME,
    _add_profile,
    _batch_detail,
    _edit_plan_item,
    _launch,
    _rand,
    _register_level2,
    _unique_dept,
)
from tests.modules.hr.test_user_department_access_scopes import (
    _as_department_scoped_user,
)

_HR = "/api/v1/hr"


class TestAutoSyncRequiresBatchManagePermission:
    """明细保存后的自动同步，权限口径同执行页「同步年度计划」。"""

    @pytest.mark.asyncio
    async def test_plan_only_user_saves_item_without_touching_execution(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """只有年度计划权限的人改厂级计划：计划照常保存，执行批次一行不动，并说明哪几项没同步。

        业务场景：各部门报计划的培训专员只有「年度计划」权限。他把厂级计划的实施日期改到 12-21——
        此前这一下保存会顺手改掉已发起的培训执行批次（重算一级名单快照、增删二级转训记录），
        而同样的操作在执行页要培训管理权限、他会吃 403。
        """

        async def _plan_only(user_id: str, db: object) -> set[str]:
            return {"hr:training:plan"}

        ctx = await _launch(db_session, client)
        with patch("app.platform.permission.deps.get_user_permissions", new=_plan_only):
            data = await _edit_plan_item(client, ctx["plan"], ctx["item"], confirm_date="2026-12-21")
        assert data["confirm_date"] == "2026-12-21"
        sync = data["batch_sync"]
        assert sync["synced"] == []
        assert [s["label"] for s in sync["skipped"]] == ["一级培训日期"]
        assert "没有培训执行批次的管理权限" in sync["skipped"][0]["reason"]
        assert (await _batch_detail(client, ctx["batch"]["id"]))["level1_date"] == "2026-12-15"

        # 有权限的人进执行页点「同步年度计划」，一下就对齐了
        res = await client.post(f"{_HR}/factory-training/batches/{ctx['batch']['id']}/sync-plan-item")
        assert res.status_code == 200, res.text
        assert res.json()["data"]["level1_date"] == "2026-12-21"

    @pytest.mark.asyncio
    async def test_plan_only_user_reupload_does_not_touch_execution_either(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """同一口径覆盖重传 Excel：没有执行批次管理权限的人重传，只导计划、不动执行。"""

        async def _plan_only(user_id: str, db: object) -> set[str]:
            return {"hr:training:plan"}

        content = f"权限校验培训{_rand()}"
        await _upload(client, content, "2026-12-15")
        item = await _factory_item(db_session, content)
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发起{_rand()}", department=d_init)
        res = await client.post(f"{_HR}/factory-training/batches", json={
            "year": _UPLOAD_YEAR, "subject": content, "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-12-15",
        })
        assert res.status_code == 201, res.text
        batch_id = res.json()["data"]["id"]

        with patch("app.platform.permission.deps.get_user_permissions", new=_plan_only):
            data, _message = await _upload(client, content, "2026-12-21", with_message=True)
        assert data["updated"] == 1
        assert data["batch_sync"]["synced_rows"] == 0
        assert [s["label"] for s in data["batch_sync"]["skipped"]] == ["一级培训日期"]
        assert "没有培训执行批次的管理权限" in data["batch_sync"]["skipped"][0]["reason"]
        assert (await _batch_detail(client, batch_id))["level1_date"] == "2026-12-15"

    @pytest.mark.asyncio
    async def test_department_training_admin_still_syncs(
        self, db_session: AsyncSession, client: AsyncClient, test_user: User,
    ) -> None:
        """有培训管理权限、有部门范围的培训管理员改厂级计划明细：执行批次照常同步（回归）。"""
        ctx = await _launch(db_session, client)
        test_user.department = _unique_dept("安环")
        await db_session.flush()

        with _as_department_scoped_user(test_user):
            data = await _edit_plan_item(
                client, ctx["plan"], ctx["item"], confirm_date="2026-12-21",
            )
        assert data["batch_sync"] == {"synced": ["一级培训日期"], "skipped": []}
        assert (await _batch_detail(client, ctx["batch"]["id"]))["level1_date"] == "2026-12-21"


class TestOldBatchWithoutStoredTrainer:
    """加授课人列之前发起的批次：授课人为空，页面回落显示计划明细的培训师。"""

    @pytest.mark.asyncio
    async def test_plan_trainer_change_recomputes_snapshot_for_old_batch(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """旧批次的计划换了培训师：授课人落到批次上，名单快照重算——新授课人不再是学员。

        业务场景：这场培训的计划原来写的是外部机构，后来改成厂内员工讲课。页面上授课人
        一直跟着计划显示（回落），看起来已经换了人；但快照里的授课人标记、各部门二级培训师
        还是发起时按旧培训师算的——新授课人仍然挂在一级学员名单里。
        """
        lecturer_name = f"讲师{_rand()}"
        ctx = await _launch(db_session, client, trainer="外部机构", members=[lecturer_name])
        batch = await db_session.get(FactoryTrainingBatch, UUID(ctx["batch"]["id"]))
        assert batch is not None
        batch.trainer_text = None  # 加这一列之前发起的批次没存授课人
        await db_session.flush()
        before = await _batch_detail(client, ctx["batch"]["id"])
        assert before["trainer_text"] == "外部机构"  # 页面回落显示计划的培训师
        assert lecturer_name in {r["name"] for r in before["level1_roster"]}

        data = await _edit_plan_item(
            client, ctx["plan"], ctx["item"], position_and_count=lecturer_name,
        )
        # 授课人在页面上本来就跟计划走，看不出变化，不报「已同步」；快照确实重算了
        assert data["batch_sync"] == {"synced": [], "skipped": []}
        after = await _batch_detail(client, ctx["batch"]["id"])
        assert after["trainer_text"] == lecturer_name
        assert lecturer_name not in {r["name"] for r in after["level1_roster"]}
        assert [row["name"] for row in after["lecturers"]] == [lecturer_name]

    @pytest.mark.asyncio
    async def test_unchanged_trainer_on_old_batch_only_fills_the_column(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """旧批次保存计划时授课人没变：把计划上的授课人落到批次上，名单不变、不报同步项。"""
        lecturer_name = f"讲师{_rand()}"
        ctx = await _launch(db_session, client, trainer=lecturer_name, members=[lecturer_name])
        batch = await db_session.get(FactoryTrainingBatch, UUID(ctx["batch"]["id"]))
        assert batch is not None
        batch.trainer_text = None
        await db_session.flush()
        before = await _batch_detail(client, ctx["batch"]["id"])

        data = await _edit_plan_item(client, ctx["plan"], ctx["item"], notes="只改备注")

        assert data["batch_sync"] == {"synced": [], "skipped": []}
        after = await _batch_detail(client, ctx["batch"]["id"])
        assert after["trainer_text"] == lecturer_name
        assert [r["employee_number"] for r in after["level1_roster"]] == [
            r["employee_number"] for r in before["level1_roster"]
        ]
        refreshed = await db_session.get(FactoryTrainingBatch, UUID(ctx["batch"]["id"]))
        assert refreshed is not None and refreshed.trainer_text == lecturer_name


async def _upload(
    client: AsyncClient, content: str, impl_date: str, *, with_message: bool = False,
) -> Any:
    """传一份只有一行厂级培训的年度计划 Excel；with_message 时返回 (导入结果, 提示文案)。"""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["年度", "体现部门", "部门", "培训内容", "培训对象", "实施日期"])
    ws.append([_UPLOAD_YEAR, "厂级", "人力资源部", content, "公司全体员工", impl_date])
    buf = BytesIO()
    wb.save(buf)
    res = await client.post(
        f"{_HR}/annual-training-plans/upload",
        files={"file": ("计划.xlsx", buf.getvalue(), _XLSX_MIME)},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    return (body["data"], body.get("message") or "") if with_message else body["data"]


async def _factory_item(db_session: AsyncSession, content: str) -> Any:
    """隔离年度的厂级计划里这条培训内容对应的明细。"""
    from sqlalchemy import select

    from app.modules.hr.models import AnnualTrainingPlan, AnnualTrainingPlanItem

    stmt = (
        select(AnnualTrainingPlanItem)
        .join(AnnualTrainingPlan, AnnualTrainingPlanItem.plan_id == AnnualTrainingPlan.id)
        .where(
            AnnualTrainingPlan.year == _UPLOAD_YEAR,
            AnnualTrainingPlan.department == "厂级",
            AnnualTrainingPlanItem.content_and_textbook == content,
            AnnualTrainingPlanItem.is_deleted.is_(False),
        )
    )
    return (await db_session.execute(stmt)).scalar_one()


async def _launch_uploaded_with_level2(
    db_session: AsyncSession, client: AsyncClient, content: str,
) -> tuple[str, str, TrainingRosterProfile]:
    """传计划 → 从明细发起执行（一级日期 12-01），其中「提炼X」部门有角色人参加一级、走二级转训。

    返回 (batch_id, 二级部门, 该部门的二级参训人)。
    """
    d_train = _unique_dept("提炼")
    trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
    member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
    db_session.add(DeptTrainingPersonnel(
        display_department=d_train, department=d_train, level1_trainer=trainer.name,
    ))
    d_init = _unique_dept("安环")
    await _add_profile(db_session, name=f"发起{_rand()}", department=d_init)
    await db_session.flush()
    await _upload(client, content, "2026-12-15")
    item = await _factory_item(db_session, content)
    res = await client.post(f"{_HR}/factory-training/batches", json={
        "year": _UPLOAD_YEAR, "subject": content, "initiator_department": d_init,
        "plan_item_id": str(item.id), "level1_date": "2026-12-01",
    })
    assert res.status_code == 201, res.text
    return res.json()["data"]["id"], d_train, member


class TestReuploadReportsBatchSync:
    """重传 Excel：带到培训执行的结果进上传结果与提示，没带过去的要说清楚。"""

    @pytest.mark.asyncio
    async def test_reupload_reports_items_not_synced(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """重传后新日期晚于已登记的二级场次、没同步到执行：上传结果和提示里写明是哪一行哪一项、为什么。

        业务场景：HR 改了 Excel 重传，实施日期从 12-15 改到 12-21，而某部门的二级转训已经
        登记在 12-10。二级转训不能早于一级培训，执行页的一级日期保持 12-01——此前上传结果
        里只字不提，页面指南却写着「保存提示里会写同步了哪几项」。
        """
        content = f"重传提示培训{_rand()}"
        batch_id, d_train, member = await _launch_uploaded_with_level2(db_session, client, content)
        await _register_level2(client, batch_id, d_train, member, "2026-12-10")

        data, message = await _upload(client, content, "2026-12-21", with_message=True)

        assert data["updated"] == 1
        sync = data["batch_sync"]
        assert sync["synced_rows"] == 0
        assert len(sync["skipped"]) == 1
        skipped = sync["skipped"][0]
        assert (skipped["row"], skipped["label"], skipped["field"]) == (2, "一级培训日期", "level1_date")
        assert "早于 2026-12-21" in skipped["reason"]
        assert "1 项没同步到培训执行" in message
        assert (await _batch_detail(client, batch_id))["level1_date"] == "2026-12-01"

    @pytest.mark.asyncio
    async def test_reupload_reports_synced_batches(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """重传后执行批次跟着改了：提示里写「N 场培训的执行批次已按计划同步」，没有跳过项。"""
        content = f"重传同步培训{_rand()}"
        batch_id, _d_train, _member = await _launch_uploaded_with_level2(db_session, client, content)

        data, message = await _upload(client, content, "2026-12-21", with_message=True)

        assert data["batch_sync"] == {"synced_rows": 1, "skipped": []}
        assert "1 场培训的执行批次已按计划同步" in message
        assert "没同步" not in message
        assert (await _batch_detail(client, batch_id))["level1_date"] == "2026-12-21"
