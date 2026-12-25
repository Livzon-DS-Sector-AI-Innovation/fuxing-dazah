"""五金库机器人入库后台提交（agent_submit.submit_hardware_receipt）单测。

业务背景：确认卡点「确认入账」后，入账在 gateway 后台任务里执行。
service.accept_receipt 逐行写批次与流水，护栏可能在中途拦下（如共用类行未匹配
主数据）；后台任务捕获失败后还要提交「草稿置 failed」。入账若不包在保存点里，
前面行已写出的半截批次/流水会跟着一起落库——入库单仍是草稿，Web 端修正后再
入账就重复记账（2026-12-25 开发库实测）。

覆盖（全离线替身；假会话按真实保存点语义建模：保存点内写入在异常退出时丢弃）：
1. 入账中途被拦：真实原因直达失败回执，半截批次/流水全部回滚，入库单保持
   干净草稿；后台任务把草稿置 failed 并发失败回执。
2. 入账成功：单据 accepted、每行一条批次与流水、草稿 submitted、读回核对。
3. 幂等：单据已不是草稿（已入账/已拒收）时不再入账，草稿直接闭环。
4. 草稿缺入库单引用 / 入库单不存在：给出可操作的失败原因，不动账。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.modules.warehouse.agent import gateway
from app.modules.warehouse.agent import repository as agent_repository
from app.modules.warehouse.agent.pipeline import draft_flow
from app.modules.warehouse.agent.pipeline.draft_flow import DraftFlowError
from app.modules.warehouse.hardware import service as hw_service
from app.modules.warehouse.hardware.agent_submit import submit_hardware_receipt

OWNER = "ou_sender"


class _Row:
    """入库明细行替身：入账时写批次号（共用类行占库存）。"""

    def __init__(self, name: str) -> None:
        self.name = name
        self.lot_no: str | None = None


class _Receipt:
    """入库单替身：status draft → accepted。"""

    def __init__(self, receipt_no: str, *names: str) -> None:
        self.id: UUID = uuid4()
        self.receipt_no = receipt_no
        self.mode = "stocked"
        self.status = "draft"
        self.rows = [_Row(name) for name in names]


class _Draft:
    """已确认、等着后台入账的草稿（scene=hardware_receipt，aligned 存入库单引用）。"""

    def __init__(self, receipt: _Receipt | None) -> None:
        self.id: UUID = uuid4()
        self.draft_no = "WR20261225-009"
        self.scene = draft_flow.HARDWARE_RECEIPT_SCENE
        self.status = "confirmed"
        self.aligned: dict[str, Any] = {"receipt_id": str(receipt.id)} if receipt else {}
        self.created_by_open_id = OWNER
        self.chat_id = "oc_chat"


class _SavepointDB:
    """假会话，按真实保存点语义记账。

    begin_nested 内写入的批次/流水/单据状态在异常退出时全部丢弃（ROLLBACK TO
    SAVEPOINT），正常退出保留（RELEASE）——与 PostgreSQL + SQLAlchemy 行为一致。
    """

    def __init__(self, receipt: _Receipt | None) -> None:
        self.receipt = receipt
        self.movements: list[str] = []  # 已落库的入库流水（按品名）
        self.refreshed = 0
        self.flushed = 0

    async def get(self, model: Any, key: Any) -> Any:
        receipt = self.receipt
        if receipt is not None and receipt.id == key:
            return receipt
        return None

    async def refresh(self, instance: Any) -> None:
        self.refreshed += 1

    async def flush(self) -> None:
        self.flushed += 1

    @asynccontextmanager
    async def begin_nested(self) -> AsyncIterator[None]:
        receipt = self.receipt
        movements_before = list(self.movements)
        status_before = receipt.status if receipt is not None else None
        lots_before = [row.lot_no for row in receipt.rows] if receipt is not None else []
        try:
            yield
        except BaseException:
            self.movements[:] = movements_before
            if receipt is not None:
                receipt.status = str(status_before)
                for row, lot in zip(receipt.rows, lots_before, strict=True):
                    row.lot_no = lot
            raise


def _accept(fail_at_row: int | None = None) -> Callable[..., Any]:
    """替身入账：复刻 service.accept_receipt 的逐行口径。

    共用类行先写批次、再写入库流水；fail_at_row 指定在第几行被
    「共用类行必须匹配主数据」护栏拦下（此时前面的行已经写了批次与流水）。
    """

    async def fake(
        db: Any,
        receipt_id: UUID,
        *,
        inspected_by_warehouse: str,
        inspected_by_dept: str | None = None,
        user: Any = None,
        **_: Any,
    ) -> Any:
        receipt = db.receipt
        assert receipt is not None and receipt.id == receipt_id
        for index, row in enumerate(receipt.rows, 1):
            if index == fail_at_row:
                raise hw_service.HardwareError(
                    f"共用类行必须匹配主数据：{row.name}"
                    "（请人工指定物料，或整单按车间单独需求登记）"
                )
            row.lot_no = f"LOT-{index:03d}"
            db.movements.append(row.name)
        receipt.status = "accepted"
        return receipt

    return fake


def _as_session(db: Any) -> Any:
    """类型桥：假会话按真实会话传入（测试替身，运行时不做任何事）。"""

    return db


def _wire_background(
    monkeypatch: pytest.MonkeyPatch, db: _SavepointDB, draft: _Draft
) -> tuple[list[str], list[str]]:
    """把后台任务依赖的会话/发卡/回写换成离线替身；返回 (失败回执, 卡片状态) 收集列表。"""

    @asynccontextmanager
    async def session() -> AsyncIterator[_SavepointDB]:
        yield db

    async def get_draft(db_: Any, draft_id: UUID) -> Any:
        return draft if draft_id == draft.id else None

    replies: list[str] = []
    patched: list[str] = []

    async def reply(d: Any, reason: str) -> None:
        replies.append(reason)

    async def patch_card(d: Any, state: str) -> None:
        patched.append(state)

    monkeypatch.setattr(gateway, "_db_session", session)
    monkeypatch.setattr(agent_repository, "get_agent_draft", get_draft)
    monkeypatch.setattr(gateway, "_send_failure_reply", reply)
    monkeypatch.setattr(gateway, "_patch_confirm_card", patch_card)
    return replies, patched


class TestSubmitHardwareReceipt:
    """confirmed 草稿 → 入库单 accept → submitted（机器人「确认入账」的后台真身）。"""

    async def test_guard_failure_midway_leaves_a_clean_draft(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证入账在第 2 行被护栏拦下：真实原因抛给失败回执，第 1 行已写的批次与流水被回滚，入库单仍是干净草稿。"""
        receipt = _Receipt("WJK-RK-261225-010", "不锈钢球阀", "清单外物料")
        db = _SavepointDB(receipt)
        monkeypatch.setattr(hw_service, "accept_receipt", _accept(fail_at_row=2))
        draft = _Draft(receipt)

        with pytest.raises(DraftFlowError) as caught:
            await submit_hardware_receipt(_as_session(db), draft)

        assert "共用类行必须匹配主数据：清单外物料" in str(caught.value)
        assert "Web 入库台修正明细" in str(caught.value)
        assert db.movements == []
        assert all(row.lot_no is None for row in receipt.rows)
        assert receipt.status == "draft"
        # 草稿状态留给调用方决定（后台任务置 failed 并发失败回执）
        assert draft.status == "confirmed"

    async def test_success_posts_every_row_and_closes_the_draft(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证入账成功：每行生成批次并写一条入库流水，单据 accepted，草稿 submitted，回执带单号。"""
        receipt = _Receipt("WJK-RK-261225-011", "不锈钢球阀", "黄铜接头")
        db = _SavepointDB(receipt)
        monkeypatch.setattr(hw_service, "accept_receipt", _accept())
        draft = _Draft(receipt)

        note = await submit_hardware_receipt(_as_session(db), draft)

        assert note is not None and "入库单 WJK-RK-261225-011 已入账" in note
        assert receipt.status == "accepted"
        assert db.movements == ["不锈钢球阀", "黄铜接头"]
        assert [row.lot_no for row in receipt.rows] == ["LOT-001", "LOT-002"]
        assert draft.status == "submitted"
        assert db.refreshed == 1  # 读回核对

    @pytest.mark.parametrize("already", ["accepted", "rejected"])
    async def test_processed_receipt_is_not_posted_again(
        self, monkeypatch: pytest.MonkeyPatch, already: str
    ) -> None:
        """验证后台任务重复触发（单据已入账/已拒收）时不再入账，草稿直接闭环，库存不会重复加。"""
        receipt = _Receipt("WJK-RK-261225-012", "不锈钢球阀")
        receipt.status = already
        db = _SavepointDB(receipt)
        inner = _accept()
        posted: list[UUID] = []

        async def counting(db_: Any, receipt_id: UUID, **kwargs: Any) -> Any:
            posted.append(receipt_id)
            return await inner(db_, receipt_id, **kwargs)

        monkeypatch.setattr(hw_service, "accept_receipt", counting)
        draft = _Draft(receipt)

        note = await submit_hardware_receipt(_as_session(db), draft)

        assert posted == [] and db.movements == []
        assert draft.status == "submitted"
        assert note is not None and f"已是 {already} 状态" in note

    async def test_draft_without_receipt_reference_fails_before_posting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证草稿缺入库单引用时给出可操作的错误（提示重新发起识别），不会去动账。"""
        db = _SavepointDB(None)
        draft = _Draft(None)
        posted: list[UUID] = []

        async def spy(db_: Any, receipt_id: UUID, **_: Any) -> Any:
            posted.append(receipt_id)
            return None

        monkeypatch.setattr(hw_service, "accept_receipt", spy)

        with pytest.raises(DraftFlowError) as caught:
            await submit_hardware_receipt(_as_session(db), draft)

        assert "缺少入库单引用" in str(caught.value) and posted == []

    async def test_missing_receipt_fails_before_posting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证入库单已被删除时（后台任务晚到）报「入库单不存在」，不抛裸异常、不动账。"""
        receipt = _Receipt("WJK-RK-261225-014", "不锈钢球阀")
        db = _SavepointDB(None)  # 按引用查不到
        draft = _Draft(receipt)
        monkeypatch.setattr(hw_service, "accept_receipt", _accept())

        with pytest.raises(DraftFlowError) as caught:
            await submit_hardware_receipt(_as_session(db), draft)

        assert "入库单不存在" in str(caught.value)
        assert db.movements == []


class TestBackgroundSubmitTask:
    """gateway._run_submit_background：入账的善后——成功闭环，失败留干净草稿。"""

    async def test_failed_accept_marks_draft_failed_without_posting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证后台入账被护栏拦下：草稿置 failed、失败回执带真实原因，库里没有半截批次/流水。"""
        receipt = _Receipt("WJK-RK-261225-013", "不锈钢球阀", "清单外物料")
        db = _SavepointDB(receipt)
        draft = _Draft(receipt)
        replies, patched = _wire_background(monkeypatch, db, draft)
        monkeypatch.setattr(hw_service, "accept_receipt", _accept(fail_at_row=2))

        await gateway._run_submit_background(draft.id)

        assert draft.status == "failed"
        assert len(replies) == 1
        assert "共用类行必须匹配主数据：清单外物料" in replies[0]
        assert patched == ["failed"]
        assert db.movements == []
        assert all(row.lot_no is None for row in receipt.rows)
        assert receipt.status == "draft"

    async def test_successful_accept_closes_draft_and_marks_card_done(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证后台入账成功：草稿 submitted、原卡刷成已入账，不发失败回执。"""
        receipt = _Receipt("WJK-RK-261225-015", "不锈钢球阀")
        db = _SavepointDB(receipt)
        draft = _Draft(receipt)
        replies, patched = _wire_background(monkeypatch, db, draft)
        monkeypatch.setattr(hw_service, "accept_receipt", _accept())

        await gateway._run_submit_background(draft.id)

        assert draft.status == "submitted" and receipt.status == "accepted"
        assert db.movements == ["不锈钢球阀"]
        assert replies == [] and patched == ["done"]
