"""年度计划明细改动 → 已发起的厂级培训执行批次同步。

业务背景：厂级计划「一条明细=一场培训」，发起执行时把明细的 培训内容 / 实施日期 / 培训师
带到批次上（培训主题 / 一级培训日期 / 授课人），之后两处各存各的——明细改了，进入执行
看到的还是发起时的值（2026-12-16 用户报「编辑页修改了厂级计划，进入执行以后信息匹配不上」）。

这里从业务上验证：
- 编辑弹窗保存、重传 Excel 之后，已发起的执行批次按年度计划明细现在的值走；
- 年度计划是源头（用户口径「两边不能同步吗」）：发起执行时在弹窗里另设的主题 / 日期 / 授课人，
  之后保存一次计划就按计划改，不区分这次有没有改这一项；
- 年度计划里空着的项不动执行里的值；带不过去的要说清楚原因（二级场次的转训日期早于新的一级日期等），
  且不影响明细保存；
- 执行页可以按年度计划整场同步（对齐本功能上线前就对不上的批次）。
部门与姓名都用随机唯一值，不碰共享开发库里的真实数据。
"""

import uuid
from datetime import date
from io import BytesIO
from typing import Any

from httpx import AsyncClient
from openpyxl import Workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import (
    AnnualTrainingPlan,
    AnnualTrainingPlanItem,
    DeptTrainingPersonnel,
    TrainingRosterProfile,
)

_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
# 「厂级」是固定的部门名：重传 Excel 的用例用远离真实数据的年度隔离，免得撞上库里已有的厂级计划
_UPLOAD_YEAR = 2095


def _rand() -> str:
    return uuid.uuid4().hex[:8].upper()


def _unique_dept(prefix: str) -> str:
    return f"{prefix}{_rand()}"


async def _add_profile(db_session: AsyncSession, *, name: str, department: str) -> TrainingRosterProfile:
    profile = TrainingRosterProfile(
        employee_number=f"T{_rand()}", name=name, department=department,
        position="操作工", status="在职", work_status="在岗",
    )
    db_session.add(profile)
    await db_session.flush()
    return profile


async def _launch(
    db_session: AsyncSession,
    client: AsyncClient,
    *,
    content: str | None = None,
    plan_date: date | None = date(2026, 12, 15),
    trainer: str | None = None,
    launch_trainer: str | None = None,
    members: list[str] | None = None,
    subject: str | None = None,
    level1_date: str | None = "2026-12-15",
) -> dict[str, Any]:
    """建一条厂级计划明细并从它「执行」发起培训，返回 {plan, item, batch, initiator}。

    发起弹窗把明细的培训内容 / 实施日期 / 培训师带成批次的培训主题 / 一级培训日期 / 授课人；
    subject / level1_date / launch_trainer 相当于在弹窗里把带出的值改了（launch_trainer 缺省=计划的培训师）。
    members 是发起部门里额外加的名单人员。
    """
    d_init = _unique_dept("安环")
    await _add_profile(db_session, name=f"发起{_rand()}", department=d_init)
    for name in members or []:
        await _add_profile(db_session, name=name, department=d_init)
    content = content or f"合规培训{_rand()}"
    plan = AnnualTrainingPlan(year=2026, department="厂级", status="已确认")
    db_session.add(plan)
    await db_session.flush()
    item = AnnualTrainingPlanItem(
        plan_id=str(plan.id), month="2026-12", content_and_textbook=content,
        confirm_date=plan_date, position_and_count=trainer,
    )
    db_session.add(item)
    await db_session.flush()
    body: dict[str, Any] = {
        "year": 2026, "subject": subject or content, "initiator_department": d_init,
        "plan_item_id": str(item.id), "level1_date": level1_date,
    }
    if trainer is not None or launch_trainer is not None:
        body["trainer_text"] = launch_trainer if launch_trainer is not None else trainer
    res = await client.post("/api/v1/hr/factory-training/batches", json=body)
    assert res.status_code == 201, res.text
    return {"plan": plan, "item": item, "batch": res.json()["data"], "initiator": d_init}


async def _edit_plan_item(
    client: AsyncClient, plan: AnnualTrainingPlan, item: AnnualTrainingPlanItem, **fields: Any,
) -> dict[str, Any]:
    """走编辑弹窗同款接口保存计划明细（弹窗整行回传，这里只传改动的字段），返回响应 data。"""
    res = await client.put(
        f"/api/v1/hr/annual-training-plans/{plan.id}/items/{item.id}", json=fields,
    )
    assert res.status_code == 200, res.text
    return res.json()["data"]


async def _batch_detail(client: AsyncClient, batch_id: str) -> dict[str, Any]:
    """进入培训执行时页面拿到的批次详情。"""
    res = await client.get(f"/api/v1/hr/factory-training/batches/{batch_id}")
    assert res.status_code == 200, res.text
    return res.json()["data"]


async def _register_level2(
    client: AsyncClient, batch_id: str, department: str, member: TrainingRosterProfile, training_date: str,
) -> None:
    """给批次下某个部门登记一场二级转训（转训日期 + 参训名单）。"""
    detail = await _batch_detail(client, batch_id)
    record = next(r for r in detail["records"] if r["department"] == department)
    res = await client.put(
        f"/api/v1/hr/factory-training/batches/{batch_id}/records/{record['id']}",
        json={
            "training_date": training_date,
            "trainees": [{"employee_number": member.employee_number, "name": member.name}],
        },
    )
    assert res.status_code == 200, res.text


async def _launch_with_level2(
    db_session: AsyncSession, client: AsyncClient,
) -> dict[str, Any]:
    """发起一场一级日期 12-01 的培训，其中「提炼X」部门有角色人参加一级、走二级转训。

    返回 _launch 的结果，另带 level2_department / member（该部门的二级参训人）。
    """
    d_train = _unique_dept("提炼")
    trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
    member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
    db_session.add(DeptTrainingPersonnel(
        display_department=d_train, department=d_train, level1_trainer=trainer.name,
    ))
    await db_session.flush()
    ctx = await _launch(
        db_session, client, plan_date=date(2026, 12, 1), level1_date="2026-12-01",
    )
    ctx["level2_department"] = d_train
    ctx["member"] = member
    return ctx


class TestEditPlanItemSyncsExecution:
    """年度计划行内「编辑」保存：已发起的培训执行跟着改。"""

    async def test_content_and_date_changes_reach_execution(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """编辑弹窗改了培训内容和实施日期：执行页的培训主题、一级培训日期跟着变。

        业务场景：发起执行之后，HR 回年度计划把这场培训的内容写全、实施日期改到 12-21；
        此前执行页一直停在发起时的旧主题、旧日期，从执行页出的通知和签到表也是旧的。
        """
        ctx = await _launch(db_session, client)
        new_content = "负责任营销/多元化/反歧视、反骚扰、反强迫劳动"
        data = await _edit_plan_item(
            client, ctx["plan"], ctx["item"], content_and_textbook=new_content, confirm_date="2026-12-21",
        )
        assert data["batch_sync"] == {"synced": ["培训主题", "一级培训日期"], "skipped": []}
        assert data["content_and_textbook"] == new_content and data["confirm_date"] == "2026-12-21"

        detail = await _batch_detail(client, ctx["batch"]["id"])
        assert detail["subject"] == new_content
        assert detail["level1_date"] == "2026-12-21"

    async def test_launch_values_are_replaced_by_plan_on_any_save(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """发起执行时在弹窗里另设的主题和日期，之后保存一次计划（哪怕只改备注）也一律按年度计划。

        业务场景（用户口径「两边不能同步吗」）：年度计划是源头，执行里的培训主题 / 一级培训日期
        跟它保持一致；不区分「这次有没有改这一项」，免得两边各说各话。
        """
        short = f"反歧视、反骚扰，合规培训{_rand()}"
        ctx = await _launch(db_session, client, subject=short, level1_date="2026-12-01")
        data = await _edit_plan_item(client, ctx["plan"], ctx["item"], notes="带安全帽")
        assert data["batch_sync"] == {"synced": ["培训主题", "一级培训日期"], "skipped": []}

        detail = await _batch_detail(client, ctx["batch"]["id"])
        assert detail["subject"] == ctx["item"].content_and_textbook
        assert detail["level1_date"] == "2026-12-15"

    async def test_changing_the_same_plan_field_overrides_launch_value(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """发起时另设过一级培训日期：改了明细的实施日期，执行里以年度计划为准。"""
        ctx = await _launch(db_session, client, level1_date="2026-12-01")
        data = await _edit_plan_item(client, ctx["plan"], ctx["item"], confirm_date="2026-12-21")
        assert data["batch_sync"] == {"synced": ["一级培训日期"], "skipped": []}
        assert (await _batch_detail(client, ctx["batch"]["id"]))["level1_date"] == "2026-12-21"

    async def test_new_date_after_registered_level2_sessions_is_not_synced(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """新的一级日期晚于已登记的二级场次：一级培训日期先不同步并说明原因，明细照常保存。

        业务场景：某部门的二级转训已经登记在 12-10，HR 把计划里的一级培训日期改到 12-21。
        二级转训不能早于一级培训，所以执行页的一级日期保持 12-01，并提示先把二级场次改到 12-21 之后；
        年度计划本身保存成功——计划是源头，不该被执行数据挡住。
        """
        ctx = await _launch_with_level2(db_session, client)
        await _register_level2(
            client, ctx["batch"]["id"], ctx["level2_department"], ctx["member"], "2026-12-10",
        )

        data = await _edit_plan_item(client, ctx["plan"], ctx["item"], confirm_date="2026-12-21")
        assert data["confirm_date"] == "2026-12-21"
        sync = data["batch_sync"]
        assert sync["synced"] == []
        assert [s["label"] for s in sync["skipped"]] == ["一级培训日期"]
        assert "早于 2026-12-21" in sync["skipped"][0]["reason"]
        assert (await _batch_detail(client, ctx["batch"]["id"]))["level1_date"] == "2026-12-01"

    async def test_new_trainer_becomes_lecturer_and_leaves_trainee_roster(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """明细换了培训师：执行页的授课人跟着换，新授课人从一级学员名单里移出。

        业务场景：计划里原来写的是外部机构，后来改成厂内员工讲课——他来讲课，
        不能再作为学员出现在一级签到表上。
        """
        lecturer_name = f"讲师{_rand()}"
        ctx = await _launch(db_session, client, trainer="外部机构", members=[lecturer_name])
        before = await _batch_detail(client, ctx["batch"]["id"])
        lecturer = next(r for r in before["level1_roster"] if r["name"] == lecturer_name)

        data = await _edit_plan_item(
            client, ctx["plan"], ctx["item"], position_and_count=lecturer_name,
        )
        assert data["batch_sync"] == {"synced": ["授课人"], "skipped": []}

        after = await _batch_detail(client, ctx["batch"]["id"])
        assert after["trainer_text"] == lecturer_name
        assert lecturer["employee_number"] not in {r["employee_number"] for r in after["level1_roster"]}
        assert [row["name"] for row in after["lecturers"]] == [lecturer_name]

    async def test_clearing_plan_date_keeps_execution_date(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """清空了明细的实施日期：执行页的一级培训日期不会被清掉（出材料、写台账都要它），并说明原因。"""
        ctx = await _launch(db_session, client)
        data = await _edit_plan_item(client, ctx["plan"], ctx["item"], confirm_date=None)
        sync = data["batch_sync"]
        assert sync["synced"] == []
        assert sync["skipped"] == [{
            "field": "level1_date", "label": "一级培训日期", "reason": "年度计划没填实施日期",
        }]
        assert (await _batch_detail(client, ctx["batch"]["id"]))["level1_date"] == "2026-12-15"

    async def test_empty_plan_trainer_keeps_execution_lecturer(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """年度计划没填培训师、发起时在弹窗里手填了授课人：保存计划不会把执行里的授课人清掉，并说明原因。"""
        ctx = await _launch(db_session, client, launch_trainer="张三")
        data = await _edit_plan_item(client, ctx["plan"], ctx["item"], notes="只改备注")
        assert data["batch_sync"] == {
            "synced": [],
            "skipped": [{"field": "trainer_text", "label": "授课人", "reason": "年度计划没填培训师"}],
        }
        assert (await _batch_detail(client, ctx["batch"]["id"]))["trainer_text"] == "张三"

    async def test_overlong_content_is_not_used_as_subject(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """培训内容超过培训主题的长度上限：内容照常保存，执行页主题保持原值并说明原因。"""
        ctx = await _launch(db_session, client)
        data = await _edit_plan_item(client, ctx["plan"], ctx["item"], content_and_textbook="培" * 300)
        assert len(data["content_and_textbook"]) == 300
        sync = data["batch_sync"]
        assert sync["synced"] == []
        assert [s["label"] for s in sync["skipped"]] == ["培训主题"]
        assert "256" in sync["skipped"][0]["reason"]
        assert (await _batch_detail(client, ctx["batch"]["id"]))["subject"] == ctx["batch"]["subject"]

    async def test_item_without_execution_reports_nothing(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """明细还没发起执行：保存只改计划，响应里没有同步结果。"""
        ctx = await _launch(db_session, client)
        # 另建一条没发起执行的明细
        other = AnnualTrainingPlanItem(
            plan_id=str(ctx["plan"].id), month="2026-11", content_and_textbook=f"未执行培训{_rand()}",
        )
        db_session.add(other)
        await db_session.flush()
        data = await _edit_plan_item(client, ctx["plan"], other, confirm_date="2026-11-11")
        assert "batch_sync" not in data
        assert data["confirm_date"] == "2026-11-11"


class TestReuploadExcelSyncsExecution:
    """重传 Excel（按内容 + 月份匹配到同一条明细原地更新）：和页面编辑一样要带到执行。"""

    async def _upload(self, client: AsyncClient, content: str, impl_date: str) -> dict[str, Any]:
        """传一份只有一行厂级培训的年度计划 Excel，返回导入结果。"""
        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(["年度", "体现部门", "部门", "培训内容", "培训对象", "实施日期"])
        ws.append([_UPLOAD_YEAR, "厂级", "人力资源部", content, "公司全体员工", impl_date])
        buf = BytesIO()
        wb.save(buf)
        res = await client.post(
            "/api/v1/hr/annual-training-plans/upload",
            files={"file": ("计划.xlsx", buf.getvalue(), _XLSX_MIME)},
        )
        assert res.status_code == 200, res.text
        return res.json()["data"]

    async def _factory_item(self, db_session: AsyncSession, content: str) -> AnnualTrainingPlanItem:
        """隔离年度的厂级计划里这条培训内容对应的明细。"""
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

    async def test_reupload_with_new_date_follows_into_execution(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """重传 Excel 改了已发起执行的厂级明细的实施日期：执行批次的一级培训日期跟着改。

        业务场景：HR 习惯直接改 Excel 再传一遍（匹配到同一条明细原地更新），
        和在页面上编辑是同一件事，执行页同样不能停在旧日期。
        """
        content = f"消防培训{_rand()}"
        first = await self._upload(client, content, "2026-12-15")
        assert first["created"] == 1
        item = await self._factory_item(db_session, content)
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发起{_rand()}", department=d_init)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": _UPLOAD_YEAR, "subject": content, "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-12-15",
        })
        assert res.status_code == 201, res.text
        batch_id = res.json()["data"]["id"]

        second = await self._upload(client, content, "2026-12-21")
        assert second["updated"] == 1 and second["created"] == 0

        assert (await _batch_detail(client, batch_id))["level1_date"] == "2026-12-21"

    async def test_reupload_of_unchanged_rows_still_aligns_launch_values(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """原样重传（内容没变）也会把发起时另设的培训主题按年度计划改过来，和页面保存是同一个规则。"""
        content = f"环保培训{_rand()}"
        await self._upload(client, content, "2026-12-15")
        item = await self._factory_item(db_session, content)
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发起{_rand()}", department=d_init)
        short = f"环保专题{_rand()}"
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": _UPLOAD_YEAR, "subject": short, "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-12-01",
        })
        assert res.status_code == 201, res.text
        batch_id = res.json()["data"]["id"]

        await self._upload(client, content, "2026-12-15")

        detail = await _batch_detail(client, batch_id)
        assert detail["subject"] == content
        assert detail["level1_date"] == "2026-12-15"


class TestSyncFromExecutionPage:
    """执行页「同步年度计划」：修复已经对不上的批次。"""

    async def test_sync_overwrites_launch_values_with_plan(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """一键把发起时单独设的主题和日期按年度计划现在的值覆盖。

        业务场景：计划早就改了、执行页还停在发起时的值（本功能上线前产生的数据），
        没有这个入口就只能删掉批次重新发起，各部门的二级登记全丢。
        """
        short = f"合规专题{_rand()}"
        ctx = await _launch(db_session, client, subject=short, level1_date="2026-12-01")
        plan_content = ctx["item"].content_and_textbook

        res = await client.post(
            f"/api/v1/hr/factory-training/batches/{ctx['batch']['id']}/sync-plan-item",
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["plan_sync"] == {"synced": ["培训主题", "一级培训日期"], "skipped": []}
        assert data["subject"] == plan_content
        assert data["level1_date"] == "2026-12-15"
        # 再进一次执行页，看到的也是同步后的值
        detail = await _batch_detail(client, ctx["batch"]["id"])
        assert detail["subject"] == plan_content and detail["level1_date"] == "2026-12-15"

    async def test_sync_still_skips_date_blocked_by_level2_sessions(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """同步时新的一级日期晚于已登记的二级场次：主题照常同步，日期跳过并说明原因。"""
        short = f"安全专题{_rand()}"
        d_train = _unique_dept("提炼")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        db_session.add(DeptTrainingPersonnel(
            display_department=d_train, department=d_train, level1_trainer=trainer.name,
        ))
        await db_session.flush()
        ctx = await _launch(
            db_session, client, subject=short, plan_date=date(2026, 12, 21), level1_date="2026-12-01",
        )
        await _register_level2(
            client, ctx["batch"]["id"], d_train, member, "2026-12-10",
        )

        res = await client.post(
            f"/api/v1/hr/factory-training/batches/{ctx['batch']['id']}/sync-plan-item",
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["plan_sync"]["synced"] == ["培训主题"]
        assert [s["label"] for s in data["plan_sync"]["skipped"]] == ["一级培训日期"]
        assert data["subject"] == ctx["item"].content_and_textbook
        assert data["level1_date"] == "2026-12-01"

    async def test_sync_without_plan_item_is_422(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """发起时没带年度计划明细的批次没有可同步的内容：422 说明原因，批次不变。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发起{_rand()}", department=d_init)
        subject = f"无计划批次{_rand()}"
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": subject, "initiator_department": d_init,
            "level1_date": "2026-12-15",
        })
        assert res.status_code == 201, res.text
        batch_id = res.json()["data"]["id"]
        assert (await _batch_detail(client, batch_id))["plan_item"] is None

        res = await client.post(f"/api/v1/hr/factory-training/batches/{batch_id}/sync-plan-item")
        assert res.status_code == 422
        assert "年度计划明细" in res.json()["message"]
        detail = await _batch_detail(client, batch_id)
        assert detail["subject"] == subject and detail["level1_date"] == "2026-12-15"


class TestBatchDetailCarriesPlanItem:
    """批次接口带出关联明细现在的值：执行页靠它发现主题 / 日期和年度计划对不上。"""

    async def test_detail_carries_current_plan_values(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """明细改了之后，批次详情里的 plan_item 就是明细现在的值。"""
        ctx = await _launch(db_session, client, trainer="外部机构")
        assert (await _batch_detail(client, ctx["batch"]["id"]))["plan_item"] == {
            "is_deleted": False,
            "content_and_textbook": ctx["item"].content_and_textbook,
            "confirm_date": "2026-12-15",
            "position_and_count": "外部机构",
        }

        await _edit_plan_item(
            client, ctx["plan"], ctx["item"], content_and_textbook="新内容", confirm_date="2026-12-21",
        )
        assert (await _batch_detail(client, ctx["batch"]["id"]))["plan_item"] == {
            "is_deleted": False,
            "content_and_textbook": "新内容",
            "confirm_date": "2026-12-21",
            "position_and_count": "外部机构",
        }
