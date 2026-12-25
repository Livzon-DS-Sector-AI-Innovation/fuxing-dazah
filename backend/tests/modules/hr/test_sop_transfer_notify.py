"""SOP 培训转训通知与登记创建人门禁测试（2026-12-24 四点改造）。

- 转训通知：预览只列没写台账的部门/场次；一人管多部门合并一条卡片；
  没配管理员/飞书找不到的人在结果里点名；草稿与全部写完时 422。
- 创建人门禁：编辑/删除/转培训只有创建人（或全量数据权限）可以；同部门别人创建的也改不了；
  存量行按 created_by 姓名兜底。
- 跨部门参训登记后，创建人在受限范围下仍能生成总表材料（涉及部门范围校验创建人放行）。
"""
import json
from datetime import UTC, date, datetime
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import (
    DeptTrainingPersonnel,
    SopTrainingEntry,
    SopTrainingRecord,
)
from app.platform.identity.models import User


def _rand() -> str:
    return uuid4().hex[:8]


async def _make_record(
    db_session: AsyncSession, *, initiator: str, involved: list[str], status: str = "已提交",
    creator: User | None = None, created_by: str | None = None,
) -> SopTrainingRecord:
    """造一条登记记录（不落二级表，条目由用例自己加）。"""
    rec = SopTrainingRecord(
        year="2026", file_name=f"转训通知{_rand()}", file_no=f"SOP-TN-{_rand()}",
        involved_departments=json.dumps(involved), status=status,
        initiator_department=initiator,
        creator_user_id=creator.id if creator else None,
        created_by=created_by,
    )
    db_session.add(rec)
    await db_session.flush()  # 先拿到 rec.id，条目才能挂上 record_id
    return rec


def _make_entry(
    db_session: AsyncSession, rec: SopTrainingRecord, department: str,
    *, ledger_written: bool = False, session_name: str | None = None,
    training_date: date | None = None, status: str = "待生成",
) -> SopTrainingEntry:
    entry = SopTrainingEntry(
        record_id=str(rec.id), department=department, status=status,
        session_name=session_name, training_date=training_date,
    )
    if ledger_written:
        entry.ledgers_written_at = datetime(2026, 12, 1, tzinfo=UTC)
    db_session.add(entry)
    return entry


def _make_admin_config(db_session: AsyncSession, department: str, admins: str) -> None:
    db_session.add(DeptTrainingPersonnel(
        display_department=department, training_admin=admins,
    ))


class TestTransferNotifyPreview:
    @pytest.mark.asyncio
    async def test_preview_lists_pending_departments_only(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """预览只列还没写台账的部门：台账写完的部门不再出现（内容随进度更新）。"""
        own, done = f"待转部{_rand()}", f"已完部{_rand()}"
        rec = await _make_record(db_session, initiator="QA", involved=[own, done])
        _make_entry(db_session, rec, own, session_name="第一批", training_date=date(2026, 12, 20))
        _make_entry(db_session, rec, done, ledger_written=True)
        _make_admin_config(db_session, own, "管理员甲")
        await db_session.flush()

        async def _fake_lookup(name: str) -> str | None:
            return "ou_x" if name == "管理员甲" else None

        with patch(
            "app.modules.hr.feishu_review_service._lookup_open_id", new=_fake_lookup,
        ):
            res = await client.get(f"/api/v1/hr/sop-training-records/{rec.id}/transfer-notify-preview")
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert [d["department"] for d in data["departments"]] == [own]
        assert data["departments"][0]["sessions"][0]["session_name"] == "第一批"
        assert data["departments"][0]["admins"] == [
            {"name": "管理员甲", "reachable": True},
        ]
        assert data["no_admin_departments"] == []

    @pytest.mark.asyncio
    async def test_preview_rejects_draft(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """草稿还没生成二级表：422 提示先转培训。"""
        rec = await _make_record(db_session, initiator="QA", involved=["甲"], status="草稿")
        await db_session.flush()
        res = await client.get(f"/api/v1/hr/sop-training-records/{rec.id}/transfer-notify-preview")
        assert res.status_code == 422, res.text
        assert "转培训" in res.json()["message"]

    @pytest.mark.asyncio
    async def test_preview_rejects_when_all_ledger_written(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """所有场次都写完台账：422 没有待转训内容。"""
        rec = await _make_record(db_session, initiator="QA", involved=["甲"])
        _make_entry(db_session, rec, "甲", ledger_written=True)
        await db_session.flush()
        res = await client.get(f"/api/v1/hr/sop-training-records/{rec.id}/transfer-notify-preview")
        assert res.status_code == 422, res.text

    @pytest.mark.asyncio
    async def test_preview_flags_departments_without_admin(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """没配培训管理员的部门：进 no_admin_departments 点名，不阻塞其他部门。"""
        no_admin = f"无管理部{_rand()}"
        rec = await _make_record(db_session, initiator="QA", involved=[no_admin])
        _make_entry(db_session, rec, no_admin)
        await db_session.flush()
        res = await client.get(f"/api/v1/hr/sop-training-records/{rec.id}/transfer-notify-preview")
        assert res.status_code == 200, res.text
        assert res.json()["data"]["no_admin_departments"] == [no_admin]


class TestTransferNotifySend:
    @pytest.mark.asyncio
    async def test_send_groups_departments_by_admin(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """一人管多部门只发一条卡片（按部门分段）；卡片带文件与深链按钮。"""
        d1, d2 = f"合并一部{_rand()}", f"合并二部{_rand()}"
        rec = await _make_record(db_session, initiator="QA", involved=[d1, d2])
        _make_entry(db_session, rec, d1, training_date=date(2026, 12, 20), status="已生成")
        _make_entry(db_session, rec, d2, session_name="第二批")
        _make_admin_config(db_session, d1, "管理员乙")
        _make_admin_config(db_session, d2, "管理员乙")
        await db_session.flush()

        sent: list[tuple[str, dict[str, Any]]] = []

        async def _fake_lookup(name: str) -> str | None:
            return f"ou_{name}"

        async def _fake_send(open_id: str, card: dict[str, Any]) -> bool:
            sent.append((open_id, card))
            return True

        with patch("app.modules.hr.feishu_review_service._lookup_open_id", new=_fake_lookup), \
             patch("app.modules.hr.feishu_review_service._send_card", new=_fake_send):
            res = await client.post(f"/api/v1/hr/sop-training-records/{rec.id}/transfer-notify")

        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["notified"] == ["管理员乙"]
        assert len(sent) == 1, "一人管多部门应合并为一条卡片"
        content = sent[0][1]["elements"][0]["text"]["content"]
        assert d1 in content and d2 in content
        assert "材料已生成" in content and "材料待生成" in content
        assert rec.file_name in content
        # 深链直达这条登记的二级表
        button = sent[0][1]["elements"][1]["actions"][0]
        assert button["url"].endswith(f"/hr/training/sop-secondary?record={rec.id}")

    @pytest.mark.asyncio
    async def test_send_reports_unreachable_admin(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """飞书里找不到的人记入 unreachable_admins，不影响发送结果统计。"""
        dept = f"失联部{_rand()}"
        rec = await _make_record(db_session, initiator="QA", involved=[dept])
        _make_entry(db_session, rec, dept)
        _make_admin_config(db_session, dept, "失联人")
        await db_session.flush()

        async def _fake_lookup(name: str) -> str | None:
            return None

        async def _fake_send(open_id: str, card: dict[str, Any]) -> bool:  # pragma: no cover
            raise AssertionError("找不到 open_id 不应发送")

        with patch("app.modules.hr.feishu_review_service._lookup_open_id", new=_fake_lookup), \
             patch("app.modules.hr.feishu_review_service._send_card", new=_fake_send):
            res = await client.post(f"/api/v1/hr/sop-training-records/{rec.id}/transfer-notify")

        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["notified"] == []
        assert data["unreachable_admins"] == ["失联人"]


class TestRecordCreatorGate:
    @pytest.mark.asyncio
    async def test_non_creator_same_department_cannot_modify(
        self, db_session: AsyncSession, client: AsyncClient, test_user: User,
    ) -> None:
        """同部门但不是创建人：编辑/删除/转培训全部 403（2026-12-24「A 不可以修改 B 创建的登记」）。"""
        from app.main import app
        from tests.modules.hr.support import use_scope

        own = f"门禁本部{_rand()}"
        rec = await _make_record(db_session, initiator=own, involved=[own], created_by="别的同事")
        await db_session.flush()

        use_scope(app, test_user, frozenset({own}))
        res_put = await client.put(f"/api/v1/hr/sop-training-records/{rec.id}", json={"year": "2026"})
        res_del = await client.delete(f"/api/v1/hr/sop-training-records/{rec.id}")
        res_sub = await client.post(f"/api/v1/hr/sop-training-records/{rec.id}/submit")
        assert res_put.status_code == 403, res_put.text
        assert res_del.status_code == 403, res_del.text
        assert res_sub.status_code == 403, res_sub.text

    @pytest.mark.asyncio
    async def test_creator_passes_gate_even_out_of_scope_departments(
        self, db_session: AsyncSession, client: AsyncClient, test_user: User,
    ) -> None:
        """创建人在受限范围下仍能编辑自己的跨部门参训登记，并生成总表材料
        （涉及部门超出授权范围也放行——创建人链路，_ensure_departments_in_scope 创建人放行）。"""
        from app.main import app
        from tests.modules.hr.support import use_scope

        own, other = f"创建本部{_rand()}", f"参训他部{_rand()}"
        rec = await _make_record(db_session, initiator=own, involved=[own, other], creator=test_user)
        _make_entry(db_session, rec, own)
        await db_session.flush()

        use_scope(app, test_user, frozenset({own}))
        res_put = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}",
            json={"involved_departments": [own, other]},
        )
        assert res_put.status_code == 200, res_put.text

        res_mat = await client.post(f"/api/v1/hr/sop-training-records/{rec.id}/materials")
        assert res_mat.status_code == 200, res_mat.text

    @pytest.mark.asyncio
    async def test_legacy_creator_matched_by_name(
        self, db_session: AsyncSession, client: AsyncClient, test_user: User,
    ) -> None:
        """存量行没有 creator_user_id：按 created_by 姓名兜底比对，姓名对得上就算创建人。"""
        from app.main import app
        from tests.modules.hr.support import use_scope

        own = f"存量本部{_rand()}"
        rec = await _make_record(
            db_session, initiator=own, involved=[own], created_by=test_user.name,
        )
        await db_session.flush()

        use_scope(app, test_user, frozenset({own}))
        res = await client.put(f"/api/v1/hr/sop-training-records/{rec.id}", json={"year": "2026"})
        assert res.status_code == 200, res.text

    @pytest.mark.asyncio
    async def test_unrestricted_admin_can_modify_others(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """全量数据权限的 HR 保留例外：仍可修改别人创建的登记（兜底处理）。"""
        rec = await _make_record(db_session, initiator="QA", involved=["QA"], created_by="别的同事")
        await db_session.flush()
        res = await client.put(f"/api/v1/hr/sop-training-records/{rec.id}", json={"year": "2026"})
        assert res.status_code == 200, res.text

    @pytest.mark.asyncio
    async def test_list_carries_can_manage_flag(
        self, db_session: AsyncSession, client: AsyncClient, test_user: User,
    ) -> None:
        """列表按当前用户带 can_manage：自己的登记 True、别人创建的 False（受限范围下）。"""
        from app.main import app
        from tests.modules.hr.support import use_scope

        own = f"列标本部{_rand()}"
        rec_own = await _make_record(db_session, initiator=own, involved=[own], creator=test_user)
        rec_peer = await _make_record(db_session, initiator=own, involved=[own], created_by="别的同事")
        await db_session.flush()

        use_scope(app, test_user, frozenset({own}))
        res = await client.get(
            "/api/v1/hr/sop-training-records", params={"year": "2026"},
        )
        assert res.status_code == 200, res.text
        rows = {r["id"]: r["can_manage"] for r in res.json()["data"]}
        assert rows[str(rec_own.id)] is True
        assert rows[str(rec_peer.id)] is False


class TestTraineeTargetFallback:
    @pytest.mark.asyncio
    async def test_create_fallback_names_participating_departments(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """登记不填培训对象时的兜底全文：「发起部门」全体员工及「参训部门」培训师
        （与四份材料同一口径，前后端同一写法）。"""
        res = await client.post("/api/v1/hr/sop-training-records", json={
            "year": "2026",
            "file_name": f"兜底口径{_rand()}",
            "file_no": f"SOP-FB-{_rand()}",
            "involved_departments": ["乙部门", "丙部门"],
            "initiator_department": "甲部门",
        })
        assert res.status_code == 201, res.text
        rec_id = res.json()["data"]["id"]
        rec = await db_session.get(SopTrainingRecord, rec_id)
        assert rec is not None
        assert rec.trainees == "「甲部门」全体员工及「乙部门、丙部门」培训师"
