"""五金库库存明细增删改与飞书多维表实时镜像同步单测（全部 mock 飞书接口，不打外网）。"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from app.modules.warehouse.hardware import mirror_sync, service
from app.modules.warehouse.hardware.schemas import MaterialUpdate
from app.platform.integrations.feishu.bitable import BitableAPIError


def _make_material(
    *,
    mid: UUID | None = None,
    name: str = "304不锈钢弯头",
    spec: str | None = "DN25",
    unit: str = "个",
    category: str = "金属管件",
    code: str | None = "ERP-001",
    location_no: str | None = "G-3",
    managed_class: str = "stocked",
    active: bool = True,
    is_deleted: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=mid or uuid4(),
        name=name,
        spec=spec,
        unit=unit,
        category=category,
        code=code,
        location_no=location_no,
        managed_class=managed_class,
        active=active,
        is_deleted=is_deleted,
        direct_dept=None,
        inspect_class=None,
        safety_stock=Decimal("0"),
        max_stock=None,
        monthly_demands=None,
        lead_time_days=None,
        secondary_holder=None,
        no_expiry=None,
        remark=None,
        updated_by=None,
    )


@pytest.fixture(autouse=True)
def _reset_mirror_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个用例重置进程内映射缓存与锁，并注入测试用镜像坐标和凭证。"""
    mirror_sync.invalidate_record_map()
    monkeypatch.setattr(mirror_sync, "_reconcile_lock", None)
    monkeypatch.setattr(mirror_sync, "_mirror_target", lambda: ("base_test", "tbl_test"))
    monkeypatch.setattr(mirror_sync, "_credentials", lambda: ("app_id", "app_secret"))


class TestBuildMaterialFieldsAndEligibility:
    def test_build_material_fields_includes_empty_code_to_clear_remote_cell(self) -> None:
        """验证平台清空物料编码后，镜像 payload 显式携带空字符串以清空飞书原编码单元格。"""
        mat = _make_material(code=None, location_no="A-1")
        fields = mirror_sync.build_material_fields(mat, Decimal("10"), Decimal("2"))
        assert fields[mirror_sync.F_CODE] == ""
        assert fields[mirror_sync.F_LOCATION_NO] == "A-1"
        assert fields[mirror_sync.F_ON_HAND] == 10.0
        assert fields[mirror_sync.F_RESERVED] == 2.0
        assert fields[mirror_sync.F_AVAILABLE] == 8.0

    def test_fields_diff_detects_cleared_code(self) -> None:
        """验证当飞书旧记录仍有编码、平台已清空编码时，差异比对能识别为需要更新。"""
        mat = _make_material(code=None, location_no="A-1")
        expected = mirror_sync.build_material_fields(mat, Decimal("0"), Decimal("0"))
        current = {**expected, mirror_sync.F_CODE: "OLD-CODE"}
        assert mirror_sync._fields_diff(current, expected) is True

    def test_mirror_eligibility_rules(self) -> None:
        """验证镜像准入规则：仅未删、启用、共用类且有非空位号的物料可进入飞书镜像。"""
        assert mirror_sync._is_mirror_eligible(_make_material()) is True
        assert mirror_sync._is_mirror_eligible(_make_material(is_deleted=True)) is False
        assert mirror_sync._is_mirror_eligible(_make_material(active=False)) is False
        assert mirror_sync._is_mirror_eligible(_make_material(managed_class="direct")) is False
        assert mirror_sync._is_mirror_eligible(_make_material(location_no=None)) is False
        assert mirror_sync._is_mirror_eligible(_make_material(location_no="   ")) is False


class TestRealtimeSyncMaterial:
    @pytest.mark.asyncio
    async def test_sync_material_creates_record_for_new_eligible_material(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证新增共用类且带位号的物料时，实时同步调用批量新建接口并回填缓存映射。"""
        mat = _make_material(code="NEW-01", location_no="Z-9")
        db = SimpleNamespace(get=AsyncMock(return_value=mat))
        created_payloads: list[list[dict[str, Any]]] = []

        async def _fake_list_all(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
            return []

        async def _fake_batch_create(
            _base: str, _table: str, records: list[dict[str, Any]], **_kwargs: Any
        ) -> list[str]:
            created_payloads.append(records)
            return ["rec_new_1"]

        monkeypatch.setattr(
            "app.platform.integrations.feishu.bitable.list_all_records", _fake_list_all
        )
        monkeypatch.setattr(
            "app.platform.integrations.feishu.bitable.batch_create_records", _fake_batch_create
        )
        monkeypatch.setattr(
            mirror_sync, "_stock_values", AsyncMock(return_value={str(mat.id): (Decimal("0"), Decimal("0"))})
        )

        rid = await mirror_sync.sync_material(db, mat.id)  # type: ignore[arg-type]
        assert rid == "rec_new_1"
        assert len(created_payloads) == 1
        assert created_payloads[0][0][mirror_sync.F_CODE] == "NEW-01"
        assert created_payloads[0][0][mirror_sync.F_LOCATION_NO] == "Z-9"
        assert mirror_sync._record_map is not None
        assert mirror_sync._record_map[str(mat.id)] == "rec_new_1"

    @pytest.mark.asyncio
    async def test_sync_material_updates_code_and_location_and_recovers_1254043(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证修改编码与位号时实时更新飞书记录；若缓存 record_id 失效（1254043）则重拉后重试成功。"""
        mat = _make_material(code="CODE-NEW", location_no="B-8")
        pid = str(mat.id)
        db = SimpleNamespace(get=AsyncMock(return_value=mat))
        mirror_sync._record_map = {pid: "rec_stale"}

        update_calls: list[tuple[str, dict[str, Any]]] = []

        async def _fake_update(
            _base: str, _table: str, record_id: str, fields: dict[str, Any], **_kwargs: Any
        ) -> None:
            update_calls.append((record_id, fields))
            if record_id == "rec_stale":
                raise BitableAPIError("1254043 RecordIdNotFound")

        async def _fake_list_all(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
            return [{"record_id": "rec_fresh", "fields": {mirror_sync.F_PLATFORM_ID: pid}}]

        monkeypatch.setattr(
            "app.platform.integrations.feishu.bitable.update_record", _fake_update
        )
        monkeypatch.setattr(
            "app.platform.integrations.feishu.bitable.list_all_records", _fake_list_all
        )
        monkeypatch.setattr(
            mirror_sync, "_stock_values", AsyncMock(return_value={pid: (Decimal("5"), Decimal("1"))})
        )

        rid = await mirror_sync.sync_material(db, mat.id)  # type: ignore[arg-type]
        assert rid == "rec_fresh"
        assert [c[0] for c in update_calls] == ["rec_stale", "rec_fresh"]
        assert update_calls[1][1][mirror_sync.F_CODE] == "CODE-NEW"
        assert update_calls[1][1][mirror_sync.F_LOCATION_NO] == "B-8"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "override",
        [
            {"is_deleted": True},
            {"active": False},
            {"location_no": None},
            {"managed_class": "direct"},
        ],
    )
    async def test_sync_material_deletes_remote_record_when_ineligible(
        self, monkeypatch: pytest.MonkeyPatch, override: dict[str, Any]
    ) -> None:
        """验证物料被软删、停用、清空位号或改为直发类后，实时从飞书多维表删除对应记录并清缓存。"""
        mat = _make_material(**override)
        pid = str(mat.id)
        db = SimpleNamespace(get=AsyncMock(return_value=mat))
        mirror_sync._record_map = {pid: "rec_to_delete"}
        deleted_ids: list[str] = []

        async def _fake_delete(_base: str, _table: str, record_id: str, **_kwargs: Any) -> None:
            deleted_ids.append(record_id)

        monkeypatch.setattr(mirror_sync, "_delete_record", _fake_delete)

        rid = await mirror_sync.sync_material(db, mat.id)  # type: ignore[arg-type]
        assert rid == ""
        assert deleted_ids == ["rec_to_delete"]
        assert pid not in mirror_sync._record_map


class TestAfterCommitHookAndServiceGuards:
    @pytest.mark.asyncio
    async def test_schedule_after_commit_fires_only_on_commit_not_rollback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证镜像同步钩子在事务提交后才触发执行，事务回滚时不触发向飞书的写入。"""
        listeners: dict[str, list[Any]] = {"after_commit": [], "after_soft_rollback": []}

        def _fake_listen(_target: Any, name: str, fn: Any, once: bool = False) -> None:
            listeners[name].append(fn)

        monkeypatch.setattr("sqlalchemy.event.listen", _fake_listen)

        sync_sess = SimpleNamespace(in_transaction=lambda: True)
        db = SimpleNamespace(sync_session=sync_sess)

        ran_commit = False

        async def _job_commit() -> None:
            nonlocal ran_commit
            ran_commit = True

        mirror_sync._schedule_after_commit(db, _job_commit, label="commit_case")  # type: ignore[arg-type]
        await asyncio.sleep(0)
        assert ran_commit is False  # 未 commit 前绝不执行
        for fn in listeners["after_commit"]:
            fn(sync_sess)
        await asyncio.sleep(0)
        assert ran_commit is True

        # 回滚场景：即使后续同会话再 commit 也不执行被回滚的任务
        listeners["after_commit"].clear()
        listeners["after_soft_rollback"].clear()
        ran_rollback = False

        async def _job_rollback() -> None:
            nonlocal ran_rollback
            ran_rollback = True

        mirror_sync._schedule_after_commit(db, _job_rollback, label="rollback_case")
        for fn in listeners["after_soft_rollback"]:
            fn(sync_sess, None)
        for fn in listeners["after_commit"]:
            fn(sync_sess)
        await asyncio.sleep(0)
        assert ran_rollback is False

    @pytest.mark.asyncio
    async def test_update_material_clears_nullable_fields_and_triggers_hook(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证编辑物料显式清空编码和位号时能置为 None、保留未传字段，并触发实时镜像同步钩子。"""
        mat = _make_material(code="OLD-1", location_no="G-3", spec="DN50")
        hooked: list[UUID] = []

        class _FakeResult:
            def scalar_one(self) -> Any:
                return mat

        db = SimpleNamespace(
            get=AsyncMock(return_value=mat),
            flush=AsyncMock(),
            execute=AsyncMock(return_value=_FakeResult()),
        )
        monkeypatch.setattr(service, "_ensure_material_unique", AsyncMock())
        monkeypatch.setattr(
            mirror_sync, "hook_material_upserted", lambda _db, mid: hooked.append(mid)
        )

        payload = MaterialUpdate(code="", location_no=None)
        updated = await service.update_material(db, mat.id, payload)  # type: ignore[arg-type]

        assert updated.code is None
        assert updated.location_no is None
        assert updated.spec == "DN50"  # 未传字段保持不变
        assert hooked == [mat.id]

    @pytest.mark.asyncio
    async def test_delete_material_blocks_when_stock_or_reserved_positive(self) -> None:
        """验证存在在手库存或预扣量时禁止删除物料，保护单据与账实一致。"""
        mat = _make_material()

        class _StockResult:
            def one(self) -> tuple[Decimal, Decimal]:
                return (Decimal("10"), Decimal("0"))

        db = SimpleNamespace(
            get=AsyncMock(return_value=mat),
            execute=AsyncMock(return_value=_StockResult()),
        )

        with pytest.raises(service.HardwareError, match="仍有在手库存") as exc_info:
            await service.delete_material(db, mat.id)  # type: ignore[arg-type]
        assert exc_info.value.status_code == 409
        assert mat.is_deleted is False

    @pytest.mark.asyncio
    async def test_delete_material_soft_deletes_zero_stock_and_triggers_mirror_delete(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """验证零库存无预扣物料删除时执行软删除，并触发飞书镜像实时删除钩子。"""
        mat = _make_material()
        hooked: list[UUID] = []

        class _StockResult:
            def one(self) -> tuple[Decimal, Decimal]:
                return (Decimal("0"), Decimal("0"))

        class _RefetchResult:
            def scalar_one(self) -> Any:
                return mat

        db = SimpleNamespace(
            get=AsyncMock(return_value=mat),
            flush=AsyncMock(),
            execute=AsyncMock(side_effect=[_StockResult(), _RefetchResult()]),
        )
        monkeypatch.setattr(
            mirror_sync, "hook_material_deleted", lambda _db, mid: hooked.append(mid)
        )

        deleted = await service.delete_material(db, mat.id)  # type: ignore[arg-type]
        assert deleted.is_deleted is True
        assert deleted.active is False
        assert hooked == [mat.id]
