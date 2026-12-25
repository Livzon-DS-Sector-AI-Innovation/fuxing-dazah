"""员工档案多维表格同步测试：值转换、upsert 复活、白名单脱敏、全量对账。

bitable API 全部 monkeypatch（不真连飞书）；Redis 锁 monkeypatch 放行。
"""

import asyncio
import uuid
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import event, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import redis as core_redis
from app.core.time import APP_TZ
from app.modules.hr import models as hr_models
from app.modules.hr.employee_sync import bitable_client as bc
from app.modules.hr.employee_sync import config as sync_config
from app.modules.hr.employee_sync import scheduled
from app.modules.hr.employee_sync import service as sync_service
from app.modules.hr.employee_sync.mapping import convert_source_fields
from app.modules.hr.models import TrainingRosterProfile
from app.modules.hr.repository import EmployeeRepository
from app.modules.hr.service import EmployeeService
from app.platform.scheduler.strategies import is_due
from tests.modules.hr.conftest import _rand


async def _write_config(db_session: AsyncSession, **overrides: Any) -> None:
    """写入完整可用的同步配置。"""
    values = {
        sync_config.KEY_ENABLED: "true",
        sync_config.KEY_APP_TOKEN: "app_test_token",
        sync_config.KEY_SOURCE_TABLE_ID: "tbl_source",
        sync_config.KEY_SOURCE_TABLE_NAME: "员工档案",
    }
    values.update(overrides)
    await sync_config.save_config_values(db_session, values)


# ─── 值转换 ───


class TestTokenCleaning:
    """粘贴完整链接/带查询串的 token 清洗（脏 token 会被飞书路由到元数据接口，表现为空表列表）。"""

    def test_clean_app_token(self) -> None:
        """粘贴的 app_token 带空白/查询串/完整链接都能清洗出纯 token。"""
        assert bc.clean_app_token(" Bic6bL8HHaoqqjs99acc9s1bnMg ") == "Bic6bL8HHaoqqjs99acc9s1bnMg"
        assert bc.clean_app_token("Bic6bL8HHaoqqjs99acc9s1bnMg?table=tbl123&view=vew456") == "Bic6bL8HHaoqqjs99acc9s1bnMg"
        assert (
            bc.clean_app_token("https://j0eukrlohu.feishu.cn/base/Bic6bL8HHaoqqjs99acc9s1bnMg?table=tbl18mDH9QcCdw8a")
            == "Bic6bL8HHaoqqjs99acc9s1bnMg"
        )

    def test_clean_table_id(self) -> None:
        """粘贴的 table_id 带空白/视图参数/完整链接都能清洗出纯 table_id。"""
        assert bc.clean_table_id(" tbl18mDH9QcCdw8a ") == "tbl18mDH9QcCdw8a"
        assert bc.clean_table_id("tbl18mDH9QcCdw8a?view=vewkDkaNxe") == "tbl18mDH9QcCdw8a"
        assert (
            bc.clean_table_id("https://j0eukrlohu.feishu.cn/base/Bic6bL8HHaoqqjs99acc9s1bnMg?table=tbl18mDH9QcCdw8a&view=vewkDkaNxe")
            == "tbl18mDH9QcCdw8a"
        )


class TestMapping:
    def test_ms_timestamp_and_text_dates(self) -> None:
        """日期列兼容毫秒时间戳与「YYYY/MM/DD」文本两种源格式。"""
        data = convert_source_fields(
            {"工号": "E001", "姓名": "张三", "入职日期": 1705276800000, "毕业时间": "2024/01/15"},
            reset_missing=False,
        )
        assert data["employee_number"] == "E001"
        assert data["hire_date"] == date(2024, 1, 15)
        assert data["graduation_date"] == date(2024, 1, 15)

    def test_segment_text_values_flattened(self) -> None:
        """拉取 API 的文本字段值为 segment 数组 [{"text": ...}]，需归一为纯文本。"""
        data = convert_source_fields(
            {"工号": [{"text": "111000002", "type": "text"}],
             "姓名": [{"text": "张", "type": "text"}, {"text": "三", "type": "text"}],
             "身份证号": []},
            reset_missing=False,
        )
        assert data["employee_number"] == "111000002"
        assert data["name"] == "张三"
        assert "id_card" not in data  # 空 segment 不写入

    def test_excel_serial_and_unwrapped_values(self) -> None:
        """培训日期列可能是 Excel 序列号（42671）；单选/日期可能是单元素数组包裹。"""
        data = convert_source_fields(
            {"工号": ["111000002"], "入职日期": [1477238400000],
             "毕业时间": 42671, "部门": ["optABC"]},
            reset_missing=False,
        )
        assert data["employee_number"] == "111000002"
        assert data["hire_date"] == date(2016, 10, 24)
        assert data["graduation_date"] == date(2016, 10, 28)
        assert data["department"] == "optABC"  # 无翻译表时原样保留（部门→体现部门）

    def test_option_maps_translate_single_select_ids(self) -> None:
        """单选字段的选项 ID 经 schema 翻译表转成选项文本。"""
        maps = {"部门": {"optABC": "财务部"}}
        data = convert_source_fields(
            {"工号": "E1", "部门": ["optABC"]}, reset_missing=False, option_maps=maps,
        )
        assert data["department"] == "财务部"

    def test_birth_date_column_splits_to_ymd(self) -> None:
        """「出生年月」列（内部键 _birth_date）拆为年/月/日，本身不入 data。"""
        data = convert_source_fields(
            {"工号": "E001", "出生年月": 631152000000},  # 1990-01-01
            reset_missing=False,
        )
        assert data["birth_year"] == 1990
        assert data["birth_month"] == 1
        assert data["birth_day"] == 1
        assert "_birth_date" not in data

    def test_event_style_values(self) -> None:
        """WS 事件推送的值均为字符串：日期是毫秒串、司龄是文本，同样能转换。"""
        # WS 事件值均为字符串：日期是毫秒串，多选是 JSON 串
        data = convert_source_fields(
            {"工号": "E001", "入职日期": "1705276800000", "司龄": "3年2个月"},
            reset_missing=False,
        )
        assert data["hire_date"] == date(2024, 1, 15)
        assert data["company_tenure"] == "3年2个月"

    def test_status_placeholder_skipped(self) -> None:
        """源表占位符「—」不算有效人员状态，不写入。"""
        data = convert_source_fields({"工号": "E001", "人员状态": "—"}, reset_missing=False)
        assert "status" not in data

    def test_reset_missing_clears_absent_columns(self) -> None:
        """全量模式（reset_missing=True）把源表缺失的列清空；增量模式不动未出现的字段。"""
        data = convert_source_fields({"工号": "E001"}, reset_missing=True)
        assert data.get("school") is None
        assert data.get("id_card") is None
        # 增量模式不动未出现的字段
        patch_data = convert_source_fields({"工号": "E001"}, reset_missing=False)
        assert "school" not in patch_data

    def test_sensitive_columns_map_for_local_but_not_copy(self) -> None:
        """源表列照常进本地全量表；脱敏白名单含学校/专业（96f48ec2 起名单可编辑），
        身份证等敏感列仍不复制。"""
        data = convert_source_fields(
            {"工号": "E001", "专业": "药学", "毕业学校": "某大学", "身份证号": "4401..."},
            reset_missing=False,
        )
        assert data["major"] == "药学"
        assert data["school"] == "某大学"
        assert data["id_card"] == "4401..."
        assert "major" in sync_config.TRAINING_ROSTER_FIELDS.values()
        assert "school" in sync_config.TRAINING_ROSTER_FIELDS.values()
        assert "id_card" not in sync_config.TRAINING_ROSTER_FIELDS.values()


# ─── upsert 与软删复活 ───


class TestUpsertFromBitable:
    async def test_soft_deleted_employee_revived(self, db_session: AsyncSession) -> None:
        """同工号在远端再次出现时复活软删行（改回新名），不新建重复员工。"""
        repo = EmployeeRepository(db_session)
        number = f"E{_rand()}"
        employee = hr_models.Employee(
            name="旧名", employee_number=number, department="测试部",
            position="工程师", status="在职", hire_date=date(2020, 1, 1),
        )
        db_session.add(employee)
        await db_session.flush()
        employee.is_deleted = True  # 模拟历史软删除
        await db_session.flush()

        revived, is_new = await repo.upsert_from_bitable(
            convert_source_fields({"工号": number, "姓名": "新名"}, reset_missing=False),
            "rec_new_1",
        )
        assert is_new is False
        assert revived.is_deleted is False
        assert revived.name == "新名"
        assert revived.feishu_record_id == "rec_new_1"

    async def test_create_defaults(self, db_session: AsyncSession) -> None:
        """源表缺部门/状态的新员工落库时给兜底值：未分类部门、在职、当天入职。"""
        repo = EmployeeRepository(db_session)
        number = f"E{_rand()}"
        employee, is_new = await repo.upsert_from_bitable(
            convert_source_fields({"工号": number, "姓名": "李四"}, reset_missing=False),
            "rec_new_2",
        )
        assert is_new is True
        assert employee.department == "未分类"
        assert employee.status == "在职"
        assert employee.hire_date is not None

    async def test_missing_number_rejected(self, db_session: AsyncSession) -> None:
        """没有工号的脏行直接拒绝（工号是对齐主键），不允许造出无主员工。"""
        repo = EmployeeRepository(db_session)
        with pytest.raises(ValueError, match="工号"):
            await repo.upsert_from_bitable({"name": "无名"}, "rec_new_3")


# ─── 脱敏白名单字段提取 ───


class TestTrainingRoster:
    async def test_roster_outputs_whitelist_only(
        self, db_session: AsyncSession,
    ) -> None:
        """培训脱敏名单：只输出白名单字段，敏感字段绝不出现在响应里。"""
        number = f"E{_rand()}"
        db_session.add(hr_models.Employee(
            name="王五", employee_number=number, department="质控部", position="QC",
            status="在职", hire_date=date(2023, 6, 1),
            school="某大学", major="药学", id_card="440104199001010000",
            phone="13800000000",
            education="本科",
        ))
        await db_session.flush()

        service = sync_service.EmployeeSyncService(db_session)
        added, _removed, _status = await service.sync_roster_membership()
        assert added >= 1  # 至少包含本测试员工（共享库可能有其他新员工）
        rows, total = await service.training_roster(keyword=number)
        assert total == 1
        row = rows[0]
        assert row["employee_number"] == number
        assert row["name"] == "王五"
        assert row["education"] == "本科"
        # 学校/专业已随 96f48ec2 进名单白名单（可编辑）；其余敏感字段绝不出接口
        # （整个 key 不存在，而非置空）
        assert row["school"] == "某大学"
        assert row["major"] == "药学"
        for key in ("id_card", "phone", "birth_year", "marital_status",
                    "emergency_contact_name", "native_place"):
            assert key not in row


    async def test_roster_school_major_fall_back_to_archive_when_null(
        self, db_session: AsyncSession,
    ) -> None:
        """学校/专业迁移不回填（仓库规则）：名单值 NULL = 从未填写，列表按工号回查
        员工档案兜底；空串 = 编辑时明确清空，保持空串不回落（2026-12-21 评审口径）。"""
        number = f"E{_rand()}"
        db_session.add(hr_models.Employee(
            name="兜底甲", employee_number=number, department="质控部", position="QC",
            status="在职", hire_date=date(2023, 6, 1),
            school="兜底大学", major="兜底专业", education="本科",
        ))
        db_session.add(hr_models.TrainingRosterProfile(
            employee_number=number, name="兜底甲", department="质控部", position="QC",
            status="在职", hire_date=date(2023, 6, 1), school=None, major=None,
        ))
        await db_session.flush()

        service = sync_service.EmployeeSyncService(db_session)
        rows, _total = await service.training_roster(keyword=number)
        assert len(rows) == 1
        assert rows[0]["school"] == "兜底大学"
        assert rows[0]["major"] == "兜底专业"

        # 空串 = 明确清空：不回落档案
        profile = (await db_session.execute(
            select(TrainingRosterProfile).where(
                TrainingRosterProfile.employee_number == number,
            )
        )).scalar_one()
        profile.school = ""
        profile.major = ""
        await db_session.flush()
        rows, _total = await service.training_roster(keyword=number)
        assert rows[0]["school"] == "" and rows[0]["major"] == ""


# ─── 全量对账（mock bitable） ───


def _mock_bitable(
    monkeypatch: pytest.MonkeyPatch,
    *,
    source_records: list[dict[str, Any]],
    source_fields: list[dict[str, Any]] | None = None,
) -> None:
    """mock 平台 bitable 适配器（源表只读；同步不写飞书）。"""
    source_fields = source_fields if source_fields is not None else []

    async def _list_all_records(
        app_token: str, table_id: str, **kwargs: Any,
    ) -> list[dict[str, Any]]:
        return list(source_records if table_id == "tbl_source" else [])

    async def _list_fields(
        app_token: str, table_id: str, **kwargs: Any,
    ) -> list[dict[str, Any]]:
        return list(source_fields)

    monkeypatch.setattr(bc, "list_all_records", _list_all_records)
    monkeypatch.setattr(bc, "list_fields", _list_fields)
    monkeypatch.setattr(bc, "list_tables", AsyncMock(return_value=[]))


@pytest.fixture
def _no_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """绕过 Redis 同步锁。"""
    monkeypatch.setattr(sync_service.EmployeeSyncService, "acquire_lock", AsyncMock(return_value=True))
    monkeypatch.setattr(sync_service.EmployeeSyncService, "release_lock", AsyncMock())


class _FakeRedis:
    """最小 Redis 替身：只实现同步锁用到的 set(nx)/get/eval。"""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def set(
        self, key: str, value: str, ex: int | None = None, nx: bool = False,
    ) -> bool | None:
        if nx and key in self.data:
            return None
        self.data[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def eval(self, script: str, numkeys: int, key: str, token: str) -> int:
        # 与 _RELEASE_LUA 的 CAS 删除语义等价
        if self.data.get(key) == token:
            del self.data[key]
            return 1
        return 0


class TestReconcileLock:
    """同步锁：持锁令牌 + 只删自己的锁（TTL 过期后不能误删下一轮的锁）。"""

    async def test_acquire_returns_owner_token_and_rejects_concurrent(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """锁被持有期间第二个同步进不来；持锁方拿到属主令牌用于安全释放。"""
        fake = _FakeRedis()
        monkeypatch.setattr(core_redis, "redis_client", fake)
        service = sync_service.EmployeeSyncService(AsyncMock())

        token = await service.acquire_lock()
        assert isinstance(token, str) and token
        assert await service.acquire_lock() is None

    async def test_release_only_deletes_own_lock(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """TTL 过期后锁已易主：旧属主释放时不能误删新一轮的锁。"""
        fake = _FakeRedis()
        fake.data[sync_service._LOCK_KEY] = "other-owner"
        monkeypatch.setattr(core_redis, "redis_client", fake)

        await sync_service.EmployeeSyncService(AsyncMock()).release_lock("my-token")

        assert fake.data.get(sync_service._LOCK_KEY) == "other-owner"


class TestReconcile:
    async def test_full_reconcile_creates_updates_and_deletes(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """全量对账三件事：远端新员工新建、在线员工更新、远端已删的同步员工软删；
        从未同步过的手动行不受影响，坏行只记错误不断整体。"""
        await _write_config(db_session)
        # reconcile 中途会 commit（源数据先落库），回滚式测试 session 需屏蔽防泄漏
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        number_keep, number_gone, number_new = f"E{_rand()}", f"E{_rand()}", f"E{_rand()}"

        # 本地已有：一个仍在线（远端存在）、一个已从远端删除
        keeper = hr_models.Employee(
            name="旧名", employee_number=number_keep, department="测试部",
            position="工程师", status="在职", hire_date=date(2020, 1, 1),
            feishu_record_id="rec_keep",
        )
        gone = hr_models.Employee(
            name="已删", employee_number=number_gone, department="测试部",
            position="工程师", status="在职", hire_date=date(2020, 1, 1),
            feishu_record_id="rec_gone",
        )
        db_session.add_all([keeper, gone])
        await db_session.flush()
        # 从未同步过的手动行：不受远端缺失影响
        manual = hr_models.Employee(
            name="手动", employee_number=f"E{_rand()}", department="测试部",
            position="工程师", status="在职", hire_date=date(2020, 1, 1),
        )
        db_session.add(manual)
        await db_session.flush()

        source_records = [
            {"record_id": "rec_keep", "fields": {"工号": number_keep, "姓名": "新名"}},
            {"record_id": "rec_new", "fields": {
                "工号": number_new, "姓名": "新人", "体现部门": "生产部", "职位": "操作工",
            }},
            # 缺工号的脏行：跳过并报错
            {"record_id": "rec_bad", "fields": {"姓名": "无工号"}},
        ]
        _mock_bitable(monkeypatch, source_records=source_records)

        service = sync_service.EmployeeSyncService(db_session)
        stats = await service.reconcile()

        assert stats["created"] == 1
        assert stats["updated"] == 1
        # 共享测试库可能已有其他飞书同步员工（不在 mock 远端集合内，同样会被软删）
        assert stats["deleted"] >= 1
        assert any("工号" in e for e in stats["errors"])
        assert stats["roster_added"] >= 1  # 新人进入名单

        repo = EmployeeRepository(db_session)
        keeper_row = await repo.get_by_employee_number(number_keep)
        assert keeper_row is not None and keeper_row.name == "新名"
        gone_row = await repo.get_by_employee_number(number_gone, include_deleted=True)
        assert gone_row is not None and gone_row.is_deleted is True
        manual_row = await repo.get_by_employee_number(manual.employee_number)
        assert manual_row is not None and manual_row.is_deleted is False
        new_row = await repo.get_by_employee_number(number_new)
        assert new_row is not None and new_row.department == "生产部"
        # 新员工自动生成培训台账页
        page = await db_session.execute(
            select(hr_models.TrainingLedgerPage).where(
                hr_models.TrainingLedgerPage.employee_number == number_new)
        )
        assert page.scalar_one_or_none() is not None

    async def test_no_write_when_source_unchanged(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """源表无变化时不得重写同步时间戳（否则每晚全量员工无谓 UPDATE、updated_at 漂移）。"""
        await _write_config(db_session)
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        number = f"E{_rand()}"
        sentinel = date(2020, 1, 1)
        db_session.add(hr_models.Employee(
            name="张三", employee_number=number, department="测试部", position="工程师",
            status="在职", hire_date=date(2020, 1, 1),
            feishu_record_id="rec_same", feishu_synced_at=sentinel,
        ))
        await db_session.flush()

        _mock_bitable(monkeypatch, source_records=[{
            "record_id": "rec_same",
            "fields": {"工号": number, "姓名": "张三", "体现部门": "测试部", "职位": "工程师"},
        }])
        stats = await sync_service.EmployeeSyncService(db_session).reconcile()

        assert stats["updated"] == 1
        row = await EmployeeRepository(db_session).get_by_employee_number(number)
        assert row is not None
        assert row.feishu_synced_at == sentinel  # 无变化 → 不刷新同步时间戳

    async def test_bad_row_does_not_block_other_rows(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """一条坏行只影响本行（批量失败后逐行降级），同批其他行照常入库。"""
        await _write_config(db_session)
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        good1, bad, good2 = f"E{_rand()}", f"E{_rand()}", f"E{_rand()}"
        _mock_bitable(monkeypatch, source_records=[
            {"record_id": "rec_good1", "fields": {"工号": good1, "姓名": "好一"}},
            {"record_id": "rec_bad", "fields": {"工号": bad, "姓名": "坏行"}},
            {"record_id": "rec_good2", "fields": {"工号": good2, "姓名": "好二"}},
        ])

        orig = EmployeeRepository.upsert_from_bitable

        async def _fail_bad(
            self: EmployeeRepository, data: dict[str, Any], record_id: str,
            **kwargs: Any,
        ) -> tuple[hr_models.Employee, bool]:
            if record_id == "rec_bad":
                raise RuntimeError("模拟坏数据")
            return await orig(self, data, record_id, **kwargs)

        monkeypatch.setattr(EmployeeRepository, "upsert_from_bitable", _fail_bad)
        stats = await sync_service.EmployeeSyncService(db_session).reconcile()

        assert any("模拟坏数据" in e for e in stats["errors"])
        repo = EmployeeRepository(db_session)
        assert await repo.get_by_employee_number(good1) is not None
        assert await repo.get_by_employee_number(good2) is not None
        assert await repo.get_by_employee_number(bad, include_deleted=True) is None
        assert stats["created"] == 2

    async def test_batch_failure_keeps_existing_rows_updateable(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """批量失败逐行降级时，本批已改动的存量行必须能继续更新（回滚后对象被 expire）。"""
        await _write_config(db_session)
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        good, bad = f"E{_rand()}", f"E{_rand()}"
        db_session.add_all([
            hr_models.Employee(
                name="旧名一", employee_number=good, department="测试部",
                position="工程师", status="在职", hire_date=date(2020, 1, 1),
                feishu_record_id="rec_good_update",
            ),
            hr_models.Employee(
                name="旧名二", employee_number=bad, department="测试部",
                position="工程师", status="在职", hire_date=date(2020, 1, 1),
                feishu_record_id="rec_bad_update",
            ),
        ])
        await db_session.flush()
        _mock_bitable(monkeypatch, source_records=[
            {"record_id": "rec_good_update", "fields": {"工号": good, "姓名": "新名一"}},
            # 姓名超 varchar(64) → 批量 flush 失败，触发逐行降级
            {"record_id": "rec_bad_update", "fields": {"工号": bad, "姓名": "x" * 200}},
        ])

        stats = await sync_service.EmployeeSyncService(db_session).reconcile()

        assert any("工号" in e for e in stats["errors"])
        row = await EmployeeRepository(db_session).get_by_employee_number(good)
        assert row is not None and row.name == "新名一"

    async def test_retry_after_failed_insert_same_number(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """首条新建失败后，同工号的后续记录必须重新插入（不能写到已被回滚的游离对象）。"""
        await _write_config(db_session)
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        number = f"E{_rand()}"
        _mock_bitable(monkeypatch, source_records=[
            {"record_id": "rec_first", "fields": {"工号": number, "姓名": "首次"}},
            {"record_id": "rec_second", "fields": {"工号": number, "姓名": "重试"}},
        ])

        orig = EmployeeService._sync_employee_training

        async def _fail_first(self: EmployeeService, employee: hr_models.Employee) -> None:
            if employee.feishu_record_id == "rec_first":
                raise RuntimeError("台账失败")
            await orig(self, employee)

        monkeypatch.setattr(EmployeeService, "_sync_employee_training", _fail_first)
        stats = await sync_service.EmployeeSyncService(db_session).reconcile()

        assert any("台账失败" in e for e in stats["errors"])
        row = await EmployeeRepository(db_session).get_by_employee_number(number)
        assert row is not None
        assert row.name == "重试"
        assert row.feishu_record_id == "rec_second"

    async def test_roster_edit_survives_reconcile(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """名单独立编辑后，总表对账不得覆盖编辑值（总表只影响人员增减）。"""
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        number = f"E{_rand()}"
        db_session.add(hr_models.Employee(
            name="郑九", employee_number=number, department="测试部", position="QC",
            status="在职", hire_date=date(2024, 1, 1), education="本科",
        ))
        await db_session.flush()
        await _write_config(db_session)

        service = sync_service.EmployeeSyncService(db_session)
        await service.sync_roster_membership()
        await service.update_roster_entry(number, {"education": "硕士"})

        # 总表对账：该员工学历仍是"本科"（模拟远端源表值）
        _mock_bitable(monkeypatch, source_records=[{
            "record_id": "rec_edit_keep", "fields": {"工号": number, "学历": "本科"},
        }])
        await service.reconcile()

        rows, total = await service.training_roster(keyword=number)
        assert total == 1
        assert rows[0]["education"] == "硕士"  # 编辑值未被覆盖

        # 人员移出：员工软删后名单同步移除
        emp = await EmployeeRepository(db_session).get_by_employee_number(number)
        assert emp is not None
        emp.is_deleted = True
        await db_session.flush()
        _added, removed, _status = await service.sync_roster_membership()
        assert removed >= 1
        _rows, total_after = await service.training_roster(keyword=number)
        assert total_after == 0


class TestChunkFallback:
    """批量落库失败后的逐行降级：多批推进 + 回滚后的索引重载范围。"""

    @staticmethod
    def _track_full_employee_scans(session: AsyncSession) -> list[int]:
        """记录无 WHERE 的员工表全量 SELECT：预加载允许一次，降级重载必须带条件。"""
        scans: list[int] = []

        def _track(state: Any) -> None:
            stmt = state.statement
            if (
                state.is_select
                and stmt.get_final_froms() == [hr_models.Employee.__table__]
                and stmt.whereclause is None
            ):
                scans.append(1)

        event.listen(session.sync_session, "do_orm_execute", _track)
        return scans

    @staticmethod
    def _existing(number: str, name: str, record_id: str) -> hr_models.Employee:
        return hr_models.Employee(
            name=name, employee_number=number, department="测试部",
            position="工程师", status="在职", hire_date=date(2020, 1, 1),
            feishu_record_id=record_id,
        )

    async def test_fallback_reloads_only_rows_of_the_failed_batch(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """批失败只重载本批涉及的行（工号 + record_id）；降级后其余行、后续批照常入库。

        被顶替的旧行只能按 record_id 找回：重载若漏掉它，回滚后读过期属性会抛
        MissingGreenlet，顶替者这行就同步不进来。
        """
        await _write_config(db_session)
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        monkeypatch.setattr(sync_service, "_CHUNK_SIZE", 2)
        moved, old_owner, bad, bad2, kept = (f"E{_rand()}" for _ in range(5))
        db_session.add_all([
            self._existing(old_owner, "被顶替", "rec_moved"),
            self._existing(bad, "旧名乙", "rec_bad"),
            self._existing(bad2, "旧名丁", "rec_bad2"),
            self._existing(kept, "旧名丙", "rec_ok"),
        ])
        await db_session.flush()
        # 两批都在批量 flush 处失败（姓名超长），各自逐行重放
        _mock_bitable(monkeypatch, source_records=[
            {"record_id": "rec_moved", "fields": {"工号": moved, "姓名": "顶替者"}},
            {"record_id": "rec_bad", "fields": {"工号": bad, "姓名": "x" * 200}},
            {"record_id": "rec_bad2", "fields": {"工号": bad2, "姓名": "x" * 200}},
            {"record_id": "rec_ok", "fields": {"工号": kept, "姓名": "新名丙"}},
        ])
        scans = self._track_full_employee_scans(db_session)

        stats = await sync_service.EmployeeSyncService(db_session).reconcile()

        repo = EmployeeRepository(db_session)
        moved_row = await repo.get_by_employee_number(moved)
        assert moved_row is not None and moved_row.feishu_record_id == "rec_moved"
        old_row = await repo.get_by_employee_number(old_owner, include_deleted=True)
        assert old_row is not None and old_row.is_deleted is True
        assert old_row.feishu_record_id is None
        for number, name in ((bad, "旧名乙"), (bad2, "旧名丁"), (kept, "新名丙")):
            row = await repo.get_by_employee_number(number)
            assert row is not None and row.name == name
        assert sum(1 for e in stats["errors"] if e.startswith(f"工号 {bad}")) == 1
        assert sum(1 for e in stats["errors"] if e.startswith(f"工号 {bad2}")) == 1
        assert stats["created"] == 1
        assert len(scans) == 1  # 仅预加载一次

    async def test_insert_rolled_back_when_later_statement_in_batch_fails(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """批内新员工 INSERT 已执行、同次 flush 的后续语句才失败：重放不得残留或重复。"""
        await _write_config(db_session)
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        monkeypatch.setattr(sync_service, "_CHUNK_SIZE", 2)
        number, kept = f"E{_rand()}", f"E{_rand()}"
        # 同工号的软删台账页：新员工的台账页 INSERT 撞唯一约束
        db_session.add(hr_models.TrainingLedgerPage(
            employee_number=number, employee_name="历史", is_deleted=True,
        ))
        db_session.add(self._existing(kept, "旧名丙", "rec_ok"))
        await db_session.flush()
        _mock_bitable(monkeypatch, source_records=[
            {"record_id": "rec_new", "fields": {"工号": number, "姓名": "新人"}},
            {"record_id": "rec_ok", "fields": {"工号": kept, "姓名": "新名丙"}},
        ])

        stats = await sync_service.EmployeeSyncService(db_session).reconcile()

        assert any(e.startswith(f"工号 {number}") for e in stats["errors"])
        repo = EmployeeRepository(db_session)
        assert await repo.get_by_employee_number(number, include_deleted=True) is None
        kept_row = await repo.get_by_employee_number(kept)
        assert kept_row is not None and kept_row.name == "新名丙"
        pages = await db_session.execute(
            select(func.count()).select_from(hr_models.TrainingLedgerPage).where(
                hr_models.TrainingLedgerPage.employee_number == number,
            )
        )
        assert pages.scalar_one() == 1  # 只剩预置的软删行
        assert stats["created"] == 0


class TestExtraTablesFetch:
    """定编数表、离职台账表的拉取与源表并行（落库仍排在主循环之后）。"""

    @staticmethod
    async def _bind_extra_tables(db_session: AsyncSession) -> None:
        await _write_config(
            db_session,
            **{
                sync_config.KEY_HEADCOUNT_TABLE_ID: "tbl_headcount",
                sync_config.KEY_DEPARTURE_TABLE_ID: "tbl_departure",
            },
        )

    @staticmethod
    def _patch_bitable(
        monkeypatch: pytest.MonkeyPatch, list_all_records: Any, list_fields: Any,
    ) -> None:
        monkeypatch.setattr(bc, "list_all_records", list_all_records)
        monkeypatch.setattr(bc, "list_fields", list_fields)
        monkeypatch.setattr(bc, "list_tables", AsyncMock(return_value=[]))

    async def test_extra_tables_fetch_in_parallel_with_source(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """定编表、离职表的拉取与源表（记录 + schema）同时发出：任一返回前其余都已启动。"""
        await self._bind_extra_tables(db_session)
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        number, department, left = f"E{_rand()}", f"部门{_rand()}", f"E{_rand()}"
        # 串行实现下先发出的拉取会一直等到超时
        expected = {
            ("records", "tbl_source"), ("fields", "tbl_source"),
            ("records", "tbl_headcount"), ("records", "tbl_departure"),
        }
        started: set[tuple[str, str]] = set()
        all_started = asyncio.Event()

        async def _gate(kind: str, table_id: str) -> None:
            started.add((kind, table_id))
            if expected <= started:
                all_started.set()
            await asyncio.wait_for(all_started.wait(), timeout=5)

        async def _list_all_records(
            app_token: str, table_id: str, **kwargs: Any,
        ) -> list[dict[str, Any]]:
            await _gate("records", table_id)
            return list({
                "tbl_source": [{"record_id": "rec_new", "fields": {"工号": number, "姓名": "新人"}}],
                "tbl_headcount": [
                    {"record_id": "hc_1", "fields": {"部门": department, "部门定编": 5}},
                ],
                "tbl_departure": [
                    {"record_id": "dep_1", "fields": {
                        "工号": left, "姓名": "离职人", "离职日期": 1705276800000,
                    }},
                ],
            }.get(table_id, []))

        async def _list_fields(
            app_token: str, table_id: str, **kwargs: Any,
        ) -> list[dict[str, Any]]:
            await _gate("fields", table_id)
            column = "工号" if table_id == "tbl_source" else "离职原因"
            return [{"field_name": column}]

        self._patch_bitable(monkeypatch, _list_all_records, _list_fields)

        stats = await sync_service.EmployeeSyncService(db_session).reconcile()

        # 四路拉取在任一返回前全部启动；离职表 schema 在其记录返回后接着发出
        assert expected <= started
        assert ("fields", "tbl_departure") in started
        assert await EmployeeRepository(db_session).get_by_employee_number(number) is not None
        headcount, departures = stats["headcount"], stats["departures"]
        assert headcount["created"] == 1 and headcount["total"] == 1 and not headcount["errors"]
        assert departures["created"] == 1 and departures["total"] == 1
        assert not departures["errors"]

    async def test_extra_table_fetch_failure_degrades_to_stats_error(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """附加表拉取失败只降级为 stats 错误，不阻断员工档案同步与其余附加表。"""
        await self._bind_extra_tables(db_session)
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        number, left = f"E{_rand()}", f"E{_rand()}"

        async def _list_all_records(
            app_token: str, table_id: str, **kwargs: Any,
        ) -> list[dict[str, Any]]:
            if table_id == "tbl_headcount":
                raise bc.BitableAPIError("无定编表读取权限")
            return list({
                "tbl_source": [{"record_id": "rec_new", "fields": {"工号": number, "姓名": "新人"}}],
                "tbl_departure": [
                    {"record_id": "dep_1", "fields": {"工号": left, "姓名": "离职人"}},
                ],
            }.get(table_id, []))

        self._patch_bitable(monkeypatch, _list_all_records, AsyncMock(return_value=[]))

        stats = await sync_service.EmployeeSyncService(db_session).reconcile()

        assert await EmployeeRepository(db_session).get_by_employee_number(number) is not None
        assert "无定编表读取权限" in stats["headcount"]["error"]
        assert stats["departures"]["created"] == 1 and not stats["departures"]["errors"]

    async def test_source_failure_cancels_pending_extra_fetches(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """源表拉取失败时，仍在途的附加表预取必须被取消，不留孤儿任务。"""
        await self._bind_extra_tables(db_session)
        cancelled: set[str] = set()

        async def _list_all_records(
            app_token: str, table_id: str, **kwargs: Any,
        ) -> list[dict[str, Any]]:
            if table_id == "tbl_source":
                raise bc.BitableAPIError("源表拉取失败")
            try:
                await asyncio.Event().wait()  # 永不返回：模拟慢请求
            except asyncio.CancelledError:
                cancelled.add(table_id)
                raise
            return []

        self._patch_bitable(monkeypatch, _list_all_records, AsyncMock(return_value=[]))

        with pytest.raises(bc.BitableAPIError):
            await sync_service.EmployeeSyncService(db_session).reconcile()

        assert cancelled == {"tbl_headcount", "tbl_departure"}


class TestRosterStatusSync:
    async def test_status_syncs_from_master_but_edits_survive(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """人员状态随总表对账同步；其余编辑字段不被覆盖；status 不可手动编辑。"""
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        number = f"E{_rand()}"
        db_session.add(hr_models.Employee(
            name="周十", employee_number=number, department="测试部", position="QC",
            status="在职", hire_date=date(2024, 1, 1), education="本科",
        ))
        await db_session.flush()
        await _write_config(db_session)

        service = sync_service.EmployeeSyncService(db_session)
        await service.sync_roster_membership()
        await service.update_roster_entry(number, {"education": "硕士"})

        # 总表状态变为病假 → 对账后名单状态跟随，学历编辑保留
        emp = await EmployeeRepository(db_session).get_by_employee_number(number)
        assert emp is not None
        emp.status = "病假"
        await db_session.flush()
        _mock_bitable(monkeypatch, source_records=[{
            "record_id": "rec_status", "fields": {"工号": number, "姓名": "周十"},
        }])
        await service.reconcile()

        rows, total = await service.training_roster(keyword=number)
        assert total == 1
        assert rows[0]["status"] == "病假"      # 状态随总表同步
        assert rows[0]["education"] == "硕士"   # 编辑字段不被覆盖

        # status 不在可编辑白名单内：尝试修改无效
        await service.update_roster_entry(number, {"status": "离职"})
        rows2, _ = await service.training_roster(keyword=number)
        assert rows2[0]["status"] == "病假"


class TestRosterActualDepartmentMirror:
    """姓名、实际部门恒跟随员工档案（2026-12-10 用户口径：按档案走、更新时联动）。

    同人员状态：不走跟随配置、人员/部门例外挡不住，每轮对账覆盖，名单上一律
    不可改；实际部门在档案空部门时兜底「未分类」（与体现部门同款）。用例一律用
    随机工号，断言只围绕自己造的行（测试库连着开发库的真实名单）。
    """

    async def test_membership_mirrors_name_and_actual_department(self, db_session: AsyncSession) -> None:
        """每轮对账把名单姓名、实际部门镜像成档案值：旧值（换数据源前的残留 / 手填）
        被覆盖，体现部门保持名单本地值不动。"""
        number = f"F{_rand()}"
        db_session.add(hr_models.Employee(
            name="李四档案名", employee_number=number, department="档案现部门", position="QC",
            status="在职", hire_date=date(2024, 1, 1),
        ))
        db_session.add(hr_models.TrainingRosterProfile(
            name="李四名单名", employee_number=number, department="名单体现部",
            actual_department="旧架构残留部门", position="QC", status="在职",
        ))
        await db_session.flush()
        service = sync_service.EmployeeSyncService(db_session)

        _added, _removed, synced = await service.sync_roster_membership()

        rows, _total = await service.training_roster(keyword=number)
        assert synced >= 1
        assert rows[0]["name"] == "李四档案名"              # 姓名被镜像覆盖
        assert rows[0]["actual_department"] == "档案现部门"  # 旧值被镜像覆盖
        assert rows[0]["department"] == "名单体现部"         # 体现部门是培训用列，不被覆盖

    async def test_empty_archive_department_falls_back_to_uncategorized(
        self, db_session: AsyncSession,
    ) -> None:
        """档案部门为空 → 名单实际部门写「未分类」，与体现部门的兜底同款（列上不出现空白）。"""
        number = f"F{_rand()}"
        db_session.add(hr_models.Employee(
            name="王空部", employee_number=number, department="", position="QC",
            status="在职", hire_date=date(2024, 1, 1),
        ))
        db_session.add(hr_models.TrainingRosterProfile(
            name="王空部", employee_number=number, department="未分类",
            actual_department="旧部门", position="QC", status="在职",
        ))
        await db_session.flush()

        await sync_service.EmployeeSyncService(db_session).sync_roster_membership()

        rows, _total = await sync_service.EmployeeSyncService(db_session).training_roster(
            keyword=number,
        )
        assert rows[0]["actual_department"] == "未分类"

    async def test_new_member_gets_archive_values_as_initial(
        self, db_session: AsyncSession,
    ) -> None:
        """新员工进名单：姓名、实际部门初值 = 档案值。实际部门档案已无同名列，以前恒写空。"""
        number = f"F{_rand()}"
        db_session.add(hr_models.Employee(
            name="赵新", employee_number=number, department="新部门", position="QC",
            status="在职", hire_date=date(2024, 1, 1),
        ))
        await db_session.flush()

        await sync_service.EmployeeSyncService(db_session).sync_roster_membership()

        rows, total = await sync_service.EmployeeSyncService(db_session).training_roster(
            keyword=number,
        )
        assert total == 1
        assert rows[0]["name"] == "赵新"
        assert rows[0]["actual_department"] == "新部门"

    async def test_archive_department_change_syncs_roster_immediately(
        self, db_session: AsyncSession,
    ) -> None:
        """同步未启用时没有定时对账兜底：档案编辑改部门后，名单实际部门当场联动（同人员状态）。"""
        from app.modules.hr.schemas import EmployeeUpdate
        from app.modules.hr.service import EmployeeService

        number = f"F{_rand()}"
        db_session.add(hr_models.Employee(
            name="钱动", employee_number=number, department="调出部门", position="QC",
            status="在职", hire_date=date(2024, 1, 1),
        ))
        await db_session.flush()
        await sync_service.EmployeeSyncService(db_session).sync_roster_membership()

        repo = EmployeeRepository(db_session)
        employee = await repo.get_by_employee_number(number)
        assert employee is not None, "刚造的员工档案应当查得到"
        await EmployeeService(db_session).update_employee(
            employee.id, EmployeeUpdate(department="调入部门"),
        )

        rows, _total = await sync_service.EmployeeSyncService(db_session).training_roster(
            keyword=number,
        )
        assert rows[0]["actual_department"] == "调入部门"

    async def test_roster_edit_ignores_name_and_actual_department(
        self, db_session: AsyncSession,
    ) -> None:
        """名单编辑接口对姓名、实际部门一律忽略（2026-12-10 起对所有人，不再走受限 403）：
        同一笔里的其它字段照常保存。"""
        number = f"F{_rand()}"
        db_session.add(hr_models.TrainingRosterProfile(
            name="孙恒随", employee_number=number, department="体现部",
            actual_department="档案部", position="QC", status="在职",
        ))
        await db_session.flush()
        service = sync_service.EmployeeSyncService(db_session)

        await service.update_roster_entry(
            number, {"name": "手改名字", "actual_department": "手改部门", "education": "本科"},
        )
        db_session.expire_all()
        rows, _total = await service.training_roster(keyword=number)
        assert rows[0]["education"] == "本科"
        assert rows[0]["name"] == "孙恒随"              # 恒跟随：手改被忽略
        assert rows[0]["actual_department"] == "档案部"  # 恒跟随：手改被忽略


class TestRosterScope:
    async def test_roster_department_scope(self, db_session: AsyncSession) -> None:
        """受限用户（按授权部门）只能看到授权范围内的名单行，且不能越权编辑。"""
        dept_a, dept_b = f"授权甲部{_rand()}", f"授权乙部{_rand()}"
        for name, no, dept in [
            ("范围内甲", f"A{_rand()}", dept_a),
            ("范围外乙", f"B{_rand()}", dept_b),
        ]:
            db_session.add(hr_models.TrainingRosterProfile(
                name=name, employee_number=no, department=dept,
                position="QC", status="在职",
            ))
        await db_session.flush()

        service = sync_service.EmployeeSyncService(db_session)
        rows, total = await service.training_roster(scoped_departments={dept_a})
        assert total == 1
        assert rows[0]["department"] == dept_a

        # 越权编辑范围外条目 → PermissionError
        rows_b, _total_b = await service.training_roster(scoped_departments={dept_b})
        out_number = rows_b[0]["employee_number"]
        with pytest.raises(PermissionError):
            await service.update_roster_entry(out_number, {}, scoped_departments={dept_a})
        # 范围内可正常编辑
        in_number = rows[0]["employee_number"]
        await service.update_roster_entry(in_number, {"education": "本科"}, scoped_departments={dept_a})

    async def test_scoped_admin_can_move_person_to_any_department(self, db_session: AsyncSession) -> None:
        """培训管理员可以把授权范围内的人改到任何部门（2026-12-09 用户口径：培训管理员保留
        修改培训人员名单的功能，体现部门不按登录人的数据范围过滤）。数据范围只管「能改谁」：
        人改出授权范围后就不在该管理员的名单里，也不能再改。"""
        dept_a, dept_b = f"授权甲部{_rand()}", f"范围外乙部{_rand()}"
        number = f"A{_rand()}"
        db_session.add(hr_models.TrainingRosterProfile(
            name="范围内甲", employee_number=number, department=dept_a,
            position="QC", status="在职",
        ))
        await db_session.flush()
        service = sync_service.EmployeeSyncService(db_session)

        await service.update_roster_entry(
            number, {"department": dept_b}, scoped_departments={dept_a},
        )
        db_session.expire_all()
        rows, _total = await service.training_roster(keyword=number)
        assert rows[0]["department"] == dept_b
        scoped_rows, _total = await service.training_roster(scoped_departments={dept_a})
        assert number not in {row["employee_number"] for row in scoped_rows}
        # 已经不在授权范围内：这个管理员不能再改这个人
        with pytest.raises(PermissionError):
            await service.update_roster_entry(
                number, {"team": "一班"}, scoped_departments={dept_a},
            )

    async def test_scoped_admin_name_and_actual_department_are_locked(
        self, db_session: AsyncSession,
    ) -> None:
        """姓名、实际部门恒跟随员工档案（2026-12-10 用户口径）：对谁都不可改——
        数据范围受限的培训管理员传了也被忽略（不再 403），同笔其它字段照常保存；
        「能改谁」的范围校验照旧（范围外的人整笔 403，另有用例覆盖）。"""
        dept_a = f"授权甲部{_rand()}"
        number = f"B{_rand()}"
        db_session.add(hr_models.TrainingRosterProfile(
            name="范围内乙", employee_number=number, department=dept_a,
            actual_department=dept_a, position="QC", status="在职",
        ))
        await db_session.flush()
        service = sync_service.EmployeeSyncService(db_session)

        await service.update_roster_entry(
            number,
            {"name": "改过的名字", "actual_department": f"别处{_rand()}", "education": "本科"},
            scoped_departments={dept_a},
        )
        db_session.expire_all()
        rows, _total = await service.training_roster(keyword=number)
        assert rows[0]["name"] == "范围内乙"            # 恒跟随：手改被忽略
        assert rows[0]["actual_department"] == dept_a   # 恒跟随：手改被忽略
        assert rows[0]["education"] == "本科"           # 同笔其它字段照常保存

    async def test_unrestricted_user_name_and_actual_department_are_locked(
        self, db_session: AsyncSession,
    ) -> None:
        """全量范围的人（人事）也不能在名单上改姓名、实际部门：恒跟随档案（2026-12-10
        用户口径），传了被忽略、值保持不变——要改去员工档案维护。"""
        number = f"D{_rand()}"
        db_session.add(hr_models.TrainingRosterProfile(
            name="笔误的名字", employee_number=number, department=f"任意部{_rand()}",
            actual_department="旧部门", position="QC", status="在职",
        ))
        await db_session.flush()
        service = sync_service.EmployeeSyncService(db_session)

        await service.update_roster_entry(
            number, {"name": "更正后的名字", "actual_department": "新部门"},
        )
        db_session.expire_all()
        rows, _total = await service.training_roster(keyword=number)
        assert rows[0]["name"] == "笔误的名字"      # 恒跟随：手改被忽略
        assert rows[0]["actual_department"] == "旧部门"

    async def test_scoped_admin_saves_row_echoing_out_of_scope_departments(self, db_session: AsyncSession) -> None:
        """编辑弹窗是整行回传的：体现部门在授权范围内、实际部门在范围外的人，只改学历也必须
        能保存——回传的两个部门值原样不动（以前按回传的部门值拦，这个人连学历都改不了）。"""
        dept_a, dept_b = f"授权甲部{_rand()}", f"范围外乙部{_rand()}"
        number = f"C{_rand()}"
        db_session.add(hr_models.TrainingRosterProfile(
            name="两边部门不同", employee_number=number, department=dept_a,
            actual_department=dept_b, position="QC", status="在职",
        ))
        await db_session.flush()
        service = sync_service.EmployeeSyncService(db_session)

        await service.update_roster_entry(
            number,
            {"education": "本科", "department": dept_a, "actual_department": dept_b, "position": "QC"},
            scoped_departments={dept_a},
        )
        db_session.expire_all()
        rows, _total = await service.training_roster(keyword=number)
        assert rows[0]["education"] == "本科"
        assert rows[0]["department"] == dept_a
        assert rows[0]["actual_department"] == dept_b


# ─── 品种列（签到表品种筛选链路） ───


class TestRosterVariety:
    """修复：TrainingRosterProfile 曾缺 variety/concurrent_variety 映射，
    employee-varieties 500、名单编辑品种静默丢失、输出恒 None。"""

    async def test_variety_in_roster_output_and_editable(self, db_session: AsyncSession) -> None:
        """名单输出带品种列，且品种/兼任品种能通过名单编辑落库。"""
        number = f"E{_rand()}"
        db_session.add(hr_models.TrainingRosterProfile(
            name="赵一", employee_number=number, department="质控部", position="QC",
            status="在职", variety="胶囊、颗粒",
        ))
        await db_session.flush()

        service = sync_service.EmployeeSyncService(db_session)
        rows, total = await service.training_roster(keyword=number)
        assert total == 1
        assert rows[0]["variety"] == "胶囊、颗粒"

        # 名单编辑品种落库（修复前 setattr 到未映射属性，静默不落库）
        await service.update_roster_entry(
            number, {"variety": "原料药", "concurrent_variety": "片剂"},
        )
        db_session.expire_all()
        rows2, _total = await service.training_roster(keyword=number)
        assert rows2[0]["variety"] == "原料药"
        assert rows2[0]["concurrent_variety"] == "片剂"

    async def test_employee_varieties_endpoint(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """品种筛选下拉接口：按部门返回去重排序后的品种集合。"""
        dept = f"质控{_rand()}"
        db_session.add(hr_models.TrainingRosterProfile(
            name="钱二", employee_number=f"E{_rand()}", department=dept, position="QC",
            status="在职", variety="胶囊、颗粒",
        ))
        await db_session.flush()

        res = await client.get(
            "/api/v1/hr/employee-varieties", params={"department": dept},
        )
        assert res.status_code == 200  # 修复前：select 未映射列必 500
        assert res.json()["data"] == sorted(["胶囊", "颗粒"])

    async def test_employee_varieties_only_display_department(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """品种关键词只取体现部门人员：兼任部门在本部门的人不参与（与带入人员口径一致）。"""
        dept, other = f"质控{_rand()}", f"兼任他部{_rand()}"
        db_session.add_all([
            hr_models.TrainingRosterProfile(
                name="孙三", employee_number=f"E{_rand()}", department=dept, position="QC",
                status="在职", variety="胶囊",
            ),
            hr_models.TrainingRosterProfile(
                name="李四", employee_number=f"E{_rand()}", department=other, position="QC",
                status="在职", variety="颗粒", concurrent_departments=dept,
            ),
        ])
        await db_session.flush()

        res = await client.get(
            "/api/v1/hr/employee-varieties", params={"department": dept},
        )
        assert res.status_code == 200
        assert res.json()["data"] == ["胶囊"]

    async def test_employee_varieties_factory_level_spans_all(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """「厂级」品种取全厂真实体现部门的并集；「未分类」不是体现部门、不算。"""
        db_session.add_all([
            hr_models.TrainingRosterProfile(
                name="周五", employee_number=f"E{_rand()}", department=f"品种甲部{_rand()}",
                position="QC", status="在职", variety="胶囊",
            ),
            hr_models.TrainingRosterProfile(
                name="吴七", employee_number=f"E{_rand()}", department=f"品种乙部{_rand()}",
                position="QC", status="在职", variety="颗粒",
            ),
            hr_models.TrainingRosterProfile(
                name="周未分类", employee_number=f"E{_rand()}", department="未分类",
                position="QC", status="在职", variety="未分类专属品种",
            ),
        ])
        await db_session.flush()

        res = await client.get(
            "/api/v1/hr/employee-varieties", params={"department": "厂级"},
        )
        assert res.status_code == 200
        data = res.json()["data"]
        assert "胶囊" in data and "颗粒" in data
        assert "未分类专属品种" not in data


class TestRosterDepartmentScope:
    """按部门取人只认体现部门（2026-11-25 口径）：实际部门/兼任部门命中不带入。"""

    async def test_department_filter_uses_display_department_only(self, db_session: AsyncSession) -> None:
        """按部门取人只认体现部门：档案实际部门/兼任部门命中的人不带入。"""
        dept, other = f"体现甲部{_rand()}", f"体现乙部{_rand()}"
        for name, no, d, actual, concurrent in [
            ("体现甲", f"E{_rand()}", dept, None, None),
            ("实际乙", f"E{_rand()}", other, dept, None),
            ("兼任丙", f"E{_rand()}", other, None, dept),
        ]:
            db_session.add(hr_models.TrainingRosterProfile(
                name=name, employee_number=no, department=d, actual_department=actual,
                concurrent_departments=concurrent, position="QC", status="在职",
            ))
        await db_session.flush()

        rows, total = await sync_service.EmployeeSyncService(db_session).training_roster(department=dept)
        assert total == 1
        assert [r["name"] for r in rows] == ["体现甲"]

    async def test_factory_level_pulls_every_department(self, db_session: AsyncSession) -> None:
        """「厂级」= 全厂培训：各真实体现部门的人都带入；「未分类」不是体现部门、不带入。

        测试库连开发库（读有真实名单），断言只针对本用例造的行。
        """
        for name, no, dept in [
            ("厂级甲", f"E{_rand()}", f"体现丙部{_rand()}"),
            ("厂级乙", f"E{_rand()}", f"体现丁部{_rand()}"),
            ("厂级未分类", f"E{_rand()}", "未分类"),
        ]:
            db_session.add(hr_models.TrainingRosterProfile(
                name=name, employee_number=no, department=dept,
                position="QC", status="在职",
            ))
        await db_session.flush()

        rows, _total = await sync_service.EmployeeSyncService(db_session).training_roster(
            department="厂级", page_size=100_000,
        )
        names = [r["name"] for r in rows]
        assert "厂级甲" in names and "厂级乙" in names
        assert "厂级未分类" not in names


# ─── 同步启用期间的只读守卫 ───


class TestEmployeeReadOnlyGuard:
    """修复：同步启用后 create/update/delete 必须后端拦截（前端隐藏不是守卫）。"""

    async def test_writes_blocked_when_sync_ready(self, db_session: AsyncSession) -> None:
        """同步启用后员工档案的手工新建/编辑/删除全部 409 拦截（以飞书源表为准）。"""
        from app.core.exceptions import AppException
        from app.modules.hr.schemas import EmployeeCreate, EmployeeUpdate
        from app.modules.hr.service import EmployeeService

        await _write_config(db_session)  # enabled=true → is_ready
        svc = EmployeeService(db_session)
        number = f"E{_rand()}"

        with pytest.raises(AppException) as ei:
            await svc.create_employee(EmployeeCreate(
                employee_number=number, name="守卫甲",
                department="测试部", position="QC", hire_date=date(2024, 1, 1),
            ))
        assert ei.value.status_code == 409

        # 先关同步建出员工，再开同步验证 update/delete 同样被拦
        await sync_config.save_config_values(
            db_session, {sync_config.KEY_ENABLED: "false"},
        )
        employee = await svc.create_employee(EmployeeCreate(
            employee_number=number, name="守卫甲",
            department="测试部", position="QC", hire_date=date(2024, 1, 1),
        ))
        await _write_config(db_session)
        with pytest.raises(AppException):
            await svc.update_employee(employee.id, EmployeeUpdate(status="离职"))
        with pytest.raises(AppException):
            await svc.delete_employee(employee.id)


# ─── 手工改状态 → 名单即时跟随 ───


class TestManualStatusSync:
    """修复：update_employee 改状态后名单 status 必须即时同步（对账 5 分钟兜底不够）。"""

    async def test_update_employee_status_syncs_roster(self, db_session: AsyncSession) -> None:
        """档案里改人员状态后培训名单的状态立即跟随，不等下一轮对账。"""
        from app.modules.hr.schemas import EmployeeUpdate
        from app.modules.hr.service import EmployeeService

        number = f"E{_rand()}"
        db_session.add(hr_models.Employee(
            name="孙三", employee_number=number, department="测试部", position="QC",
            status="在职", hire_date=date(2024, 1, 1),
        ))
        await db_session.flush()
        await sync_service.EmployeeSyncService(db_session).sync_roster_membership()

        repo = EmployeeRepository(db_session)
        employee = await repo.get_by_employee_number(number)
        assert employee is not None
        await EmployeeService(db_session).update_employee(
            employee.id, EmployeeUpdate(status="产假"),
        )

        rows, _total = await sync_service.EmployeeSyncService(db_session).training_roster(
            keyword=number,
        )
        assert rows[0]["status"] == "产假"


# ─── 源表改工号：record_id 归属迁移 ───


class TestRecordIdMigration:
    """修复：record_id 无唯一约束，源表改工号会遗留重复行且旧行永不被清理。"""

    async def test_record_id_moves_to_new_number(self, db_session: AsyncSession) -> None:
        """源表改工号后 record_id 归属迁移到新工号，旧行按删除处理不再悬挂。"""
        repo = EmployeeRepository(db_session)
        number_a, number_b = f"A{_rand()}", f"B{_rand()}"
        db_session.add(hr_models.Employee(
            name="甲", employee_number=number_a, department="测试部", position="QC",
            status="在职", hire_date=date(2024, 1, 1), feishu_record_id="rec_x",
        ))
        await db_session.flush()

        # 源表把该行工号从 A 改为 B：同一 record_id 现在对应新工号
        emp_b, is_new = await repo.upsert_from_bitable(
            convert_source_fields({"工号": number_b, "姓名": "乙"}, reset_missing=False),
            "rec_x",
        )
        assert is_new is True

        stale = await repo.get_by_employee_number(number_a, include_deleted=True)
        assert stale is not None
        assert stale.is_deleted is True          # 旧行按删除处理，不再悬挂
        assert stale.feishu_record_id is None    # record_id 归属已迁移
        got = await repo.get_by_feishu_record_id("rec_x")
        assert got is not None and got.id == emp_b.id


# ─── 每日一次守卫（调度器 last_run 不跨重启，靠 last_sync_at 去重） ───


class TestSyncedTodayGuard:
    """每天 16:00 对账的守卫：今天 16:00 之后同步过（含手动）就跳过，服务重启不会多对一轮。"""

    def _cfg(self, last_sync_at: str) -> sync_config.EmployeeSyncConfig:
        return sync_config.EmployeeSyncConfig(
            enabled=True, app_token="app_test_token",
            source_table_id="tbl_source", last_sync_at=last_sync_at,
        )

    def test_task_scheduled_at_four_pm(self) -> None:
        """定时任务定在每天 16:00：上午启动不会立刻对账，到 16:00 才跑第一轮。"""
        schedule = scheduled.EMPLOYEE_SYNC_TASK.schedule
        assert is_due(schedule, None, datetime(2026, 11, 11, 10, 0, tzinfo=APP_TZ)) is False
        assert is_due(schedule, None, datetime(2026, 11, 11, 16, 0, tzinfo=APP_TZ)) is True

    def test_never_synced_runs(self) -> None:
        """从未同步过（last_sync_at 为空）：重启触发的对账照常执行。"""
        assert scheduled._synced_today(self._cfg(""), datetime(2026, 11, 11, 17, 0)) is False

    def test_invalid_last_sync_at_runs(self) -> None:
        """last_sync_at 是坏值时不能卡死对账：视同从未同步，照常执行。"""
        assert scheduled._synced_today(self._cfg("not-a-date"), datetime(2026, 11, 11, 17, 0)) is False

    def test_synced_after_sync_time_skips(self) -> None:
        """今天 16:00 之后同步过（定时跑过，或之后手动点过）：重启触发的这一轮跳过。"""
        now = datetime(2026, 11, 11, 18, 0)
        assert scheduled._synced_today(self._cfg("2026-11-11T16:00:00"), now) is True
        assert scheduled._synced_today(self._cfg("2026-11-11T17:30:00"), now) is True

    def test_morning_manual_sync_keeps_daily_run(self) -> None:
        """上午手动同步过不算数：16:00 这一轮照常对账，每天对一次下班前最新的源表。"""
        assert scheduled._synced_today(self._cfg("2026-11-11T10:30:00"), datetime(2026, 11, 11, 16, 0)) is False

    def test_missed_sync_runs_on_restart(self) -> None:
        """停机错过了 16:00：下次启动（晚于 16:00）补跑一轮，不会一直空着到第二天。"""
        assert scheduled._synced_today(self._cfg("2026-11-10T16:00:00"), datetime(2026, 11, 11, 17, 0)) is False


class TestRunEmployeeSyncRefreshesCertificates:
    """定时任务的整体编排：飞书对账提交之后刷新离职证明的签署情况（顺序不能反——刷新逐行
    提交）；飞书同步没启用时跳过对账但照常刷新；今天 16:00 之后同步过则整轮跳过。"""

    class _Session:
        def __init__(self) -> None:
            self.events: list[str] = []

        async def commit(self) -> None:
            self.events.append("commit")

        async def rollback(self) -> None:
            self.events.append("rollback")

    def _ready(self, last_sync_at: str = "") -> sync_config.EmployeeSyncConfig:
        return sync_config.EmployeeSyncConfig(
            enabled=True, app_token="app_test_token",
            source_table_id="tbl_source", last_sync_at=last_sync_at,
        )

    @staticmethod
    def _bind(monkeypatch: pytest.MonkeyPatch, cfg: sync_config.EmployeeSyncConfig, session: "_Session") -> None:
        class _Ctx:
            async def __aenter__(self) -> object:
                return session

            async def __aexit__(self, *exc: object) -> None:
                return None

        monkeypatch.setattr(scheduled, "async_session_factory", lambda: _Ctx())
        monkeypatch.setattr(scheduled, "load_config", AsyncMock(return_value=cfg))

    @staticmethod
    def _wire(monkeypatch: pytest.MonkeyPatch, session: "_Session") -> tuple[SimpleNamespace, AsyncMock]:
        reconcile = AsyncMock(
            side_effect=lambda _cfg: session.events.append("reconcile")
            or {"created": 0, "updated": 0, "deleted": 0, "errors": []},
        )
        service = SimpleNamespace(reconcile=reconcile)
        refresh = AsyncMock(side_effect=lambda _db: session.events.append("refresh") or 0)
        monkeypatch.setattr(scheduled, "EmployeeSyncService", lambda _db: service)
        monkeypatch.setattr(scheduled.receipt, "refresh_open_records_best_effort", refresh)
        return service, refresh

    async def test_reconcile_committed_before_signature_refresh(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """飞书同步就绪：对账 → 提交 → 刷新签署情况。刷新要排在提交之后，否则它逐行提交时
        会把还没提交的对账结果一并带出去，出错回滚又会把对账撤掉。"""
        session = self._Session()
        self._bind(monkeypatch, self._ready(), session)
        _service, refresh = self._wire(monkeypatch, session)

        await scheduled.run_employee_sync()

        assert session.events == ["reconcile", "commit", "refresh"]
        refresh.assert_awaited_once_with(session)

    async def test_refreshes_even_when_feishu_sync_is_not_ready(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """飞书同步没启用：不做对账，签署情况照常刷新——补开证明不依赖飞书配置。"""
        session = self._Session()
        self._bind(monkeypatch, sync_config.EmployeeSyncConfig(), session)
        service, refresh = self._wire(monkeypatch, session)

        await scheduled.run_employee_sync()

        service.reconcile.assert_not_awaited()
        assert session.events == ["refresh"]
        refresh.assert_awaited_once_with(session)

    @staticmethod
    def _freeze_now_at_five_pm(monkeypatch: pytest.MonkeyPatch) -> None:
        """把任务里的「现在」钉在 17:00：守卫按「今天 16:00 之后同步过没」判断，不能随真实时间变。"""
        class _FivePm(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:  # type: ignore[override]
                return datetime(2026, 11, 11, 17, 0)

        monkeypatch.setattr(scheduled, "datetime", _FivePm)

    async def test_skips_everything_when_synced_today(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """今天 16:00 之后已自动 / 手动同步过：服务重启触发的这一轮里，对账和签署刷新都不跑，
        每天至多一轮。"""
        session = self._Session()
        self._freeze_now_at_five_pm(monkeypatch)
        self._bind(monkeypatch, self._ready("2026-11-11T16:00:00"), session)
        service, refresh = self._wire(monkeypatch, session)

        await scheduled.run_employee_sync()

        service.reconcile.assert_not_awaited()
        refresh.assert_not_awaited()
        assert session.events == []


# ─── hire_date 兜底只作用于新建分支 ───


class TestHireDateNotResetToToday:
    """修复：_ensure_required 曾对缺失 hire_date 填 today，每轮对账把存量员工
    入职日期刷成当天；修复后源表缺失保留本地值（列 NOT NULL），新建行走 insert 兜底。"""

    async def test_reconcile_missing_hire_date_not_today(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """源表缺入职日期时保留本地值；不再每轮对账把存量员工的入职日期刷成当天。"""
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        number = f"E{_rand()}"
        db_session.add(hr_models.Employee(
            name="李九", employee_number=number, department="测试部", position="QC",
            status="在职", hire_date=date(2020, 5, 1), feishu_record_id="rec_hd",
        ))
        await db_session.flush()
        await _write_config(db_session)

        # 源表整行无「入职日期」列
        _mock_bitable(monkeypatch, source_records=[{
            "record_id": "rec_hd", "fields": {"工号": number, "姓名": "李九"},
        }])
        await sync_service.EmployeeSyncService(db_session).reconcile()

        employee = await EmployeeRepository(db_session).get_by_employee_number(number)
        assert employee is not None
        assert employee.hire_date == date(2020, 5, 1)  # 保留本地值，不刷成当天


class TestReconcileRowIsolation:
    async def test_bad_row_does_not_abort_following_rows(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """单行 flush 失败只回滚本行，后续记录仍能落库。"""
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        await _write_config(db_session)
        bad_number, good_number = f"E{_rand()}", f"E{_rand()}"
        _mock_bitable(monkeypatch, source_records=[
            # 姓名超 varchar(64) → flush 失败
            {"record_id": "rec_bad_long", "fields": {"工号": bad_number, "姓名": "x" * 200}},
            {"record_id": "rec_good_after_bad", "fields": {
                "工号": good_number, "姓名": "好人", "体现部门": "生产部", "职位": "操作工",
            }},
        ])

        stats = await sync_service.EmployeeSyncService(db_session).reconcile()
        assert any("工号" in e for e in stats["errors"])
        row = await EmployeeRepository(db_session).get_by_employee_number(good_number)
        assert row is not None and row.name == "好人"


class TestBindingConfigGuard:
    async def test_enable_rejects_table_without_employee_number(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """启用同步前校验源表必须含「工号」列（对齐主键），缺列直接拒绝绑定。"""
        async def _list_tables(
            app_token: str, *, page_size: int = 100,
        ) -> list[dict[str, Any]]:
            return [{"table_id": "tbl_source", "name": "员工档案"}]

        async def _list_fields(
            app_token: str, table_id: str, *, page_size: int = 100,
        ) -> list[dict[str, Any]]:
            return [{"field_name": "姓名"}]

        monkeypatch.setattr(bc, "list_tables", _list_tables)
        monkeypatch.setattr(bc, "list_fields", _list_fields)

        service = sync_service.EmployeeSyncService(db_session)
        with pytest.raises(ValueError, match="工号"):
            await service.save_binding_config(
                enabled=True, app_token="app_test_token",
                source_table_id="tbl_source",
            )


# ─── 新数据源（飞书「员工信息表」）列名适配 ───


class TestNewSourceAliases:
    """新数据源列名别名与语义变更：部门→体现部门、岗位→职位等。"""

    def test_department_semantics_changed(self) -> None:
        """源表「部门」直接落 department（体现部门），不再进 actual_department。"""
        data = convert_source_fields(
            {"工号": "E001", "部门": "财务部", "岗位": "会计", "职能分类": "职能"},
            reset_missing=False,
        )
        assert data["department"] == "财务部"
        assert data["position"] == "会计"
        assert data["job_category"] == "职能"

    def test_new_alias_columns(self) -> None:
        """新数据源的全部别名列（户口/出生日期/紧急联系人等）逐一映射到本地字段。"""
        data = convert_source_fields({
            "工号": "E001", "户口类型": "城镇", "出生日期": 631152000000,  # 1990-01-01
            "学习形式": "全日制", "联系电话": "13800000000", "居住地址": "某市某区",
            "紧急联系人-姓名": "张三", "紧急联系人-联系电话": "13900000000",
            "紧急联系人-关系": "配偶", "离职日期": 1705276800000,  # 2024-01-15
            "任命与岗位调动": "2024 调岗", "岗位职级": "技术职级", "司龄": "3年",
            "民族": "汉族", "离职原因": "个人原因",
            "学位类型": "工学学士", "毕业证书": "证书编号X", "人力资源分析": "技术一线",
        }, reset_missing=False)
        assert data["household_type"] == "城镇"
        assert data["birth_year"] == 1990 and data["birth_month"] == 1
        assert data["classification"] == "全日制"
        assert data["phone"] == "13800000000"
        assert data["current_address"] == "某市某区"
        assert data["emergency_contact_name"] == "张三"
        assert data["emergency_contact_phone"] == "13900000000"
        assert data["emergency_contact_relation"] == "配偶"
        assert data["departure_date"] == date(2024, 1, 15)
        assert data["transfer_history"] == "2024 调岗"
        assert data["report_grade"] == "技术职级"
        assert data["company_tenure"] == "3年"
        assert data["ethnicity"] == "汉族"
        assert data["departure_reason"] == "个人原因"
        assert data["degree_type"] == "工学学士"
        assert data["graduation_certificate"] == "证书编号X"
        assert data["hr_analysis"] == "技术一线"

    def test_derive_gender_birth_from_id_card(self) -> None:
        """源表未提供 gender/出生日期时从身份证号派生（第17位奇偶、第7-14位）。"""
        # 奇数位 → 男；偶数位 → 女
        data = convert_source_fields({
            "工号": "E001", "身份证号": "440104199001011234",
        }, reset_missing=False)
        assert data["gender"] == "男"  # 第17位 3 → 奇数
        assert data["birth_year"] == 1990 and data["birth_month"] == 1
        assert data["birth_day"] == 1

        data = convert_source_fields({
            "工号": "E002", "身份证号": "440104199202022345",
        }, reset_missing=False)
        assert data["gender"] == "女"  # 第17位 4 → 偶数
        assert data["birth_year"] == 1992 and data["birth_month"] == 2
        assert data["birth_day"] == 2

    def test_derive_does_not_override_source_values(self) -> None:
        """源表显式提供的 gender/出生日期优先，派生只补空。"""
        data = convert_source_fields({
            "工号": "E001", "身份证号": "440104199001011234",
            "性别": "女",  # 与身份证奇偶（男）相反：以源表为准
        }, reset_missing=False)
        assert data["gender"] == "女"
        # 出生日期列已给出时不覆盖
        data = convert_source_fields({
            "工号": "E002", "身份证号": "440104199202022345",
            "出生日期": 631152000000,  # 1990-01-01，与身份证(1992-02-02)不同
        }, reset_missing=False)
        assert data["birth_year"] == 1990 and data["birth_month"] == 1

    def test_derive_skips_invalid_id_card(self) -> None:
        """15 位老证 / 短号不派生；18 位但日期段非法时只阻断出生派生。"""
        for id_card in ("440104900101123", "123"):  # 15 位老证 / 短号
            data = convert_source_fields({"工号": "E003", "身份证号": id_card},
                                         reset_missing=False)
            assert "gender" not in data
            assert "birth_year" not in data
        # 13 月非法：性别（第 17 位有效）仍派生，出生日期不派生
        data = convert_source_fields({"工号": "E004", "身份证号": "440104199013011234"},
                                     reset_missing=False)
        assert data["gender"] == "男"
        assert "birth_year" not in data

    def test_employee_account_user_field_to_open_id(self) -> None:
        """「员工账号」人员列取 users[].id 写 feishu_open_id（不是姓名拼接）。"""
        data = convert_source_fields(
            {"工号": "E001", "员工账号": {"users": [{"id": "ou_abc123", "name": "王五"}]}},
            reset_missing=False,
        )
        assert data["feishu_open_id"] == "ou_abc123"

    def test_option_id_translated_for_new_aliases(self) -> None:
        """新数据源的单选列（部门/岗位职级）的选项 ID 同样经翻译表转文本。"""
        maps = {"部门": {"optD": "财务部"}, "岗位职级": {"optG": "主操"}}
        data = convert_source_fields(
            {"工号": "E001", "部门": "optD", "岗位职级": "optG"},
            reset_missing=False, option_maps=maps,
        )
        assert data["department"] == "财务部"
        assert data["report_grade"] == "主操"

    async def test_reconcile_new_source_columns(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """新数据源全链路：部门/岗位语义、员工账号 open_id、状态派生进名单。"""
        monkeypatch.setattr(db_session, "commit", AsyncMock())
        await _write_config(db_session)
        number = f"E{_rand()}"
        _mock_bitable(
            monkeypatch,
            source_records=[{
                "record_id": "rec_new_src", "fields": {
                    "工号": number, "姓名": "新源",
                    "部门": ["optFIN"], "岗位": ["optACC"],
                    "员工性质": ["optPROB"],
                    "入职日期": 1705276800000,
                    "员工账号": {"users": [{"id": "ou_new_src", "name": "新源"}]},
                },
            }],
            source_fields=[
                {"field_name": "部门", "property": {"options": [
                    {"id": "optFIN", "name": "财务部"},
                ]}},
                {"field_name": "岗位", "property": {"options": [
                    {"id": "optACC", "name": "会计"},
                ]}},
                {"field_name": "员工性质", "property": {"options": [
                    {"id": "optPROB", "name": "试用期"},
                ]}},
            ],
        )
        await sync_service.EmployeeSyncService(db_session).reconcile()

        employee = await EmployeeRepository(db_session).get_by_employee_number(number)
        assert employee is not None
        assert employee.department == "财务部"
        assert employee.position == "会计"
        assert employee.status_category == "试用期"
        assert employee.status == "试用期"  # 派生（源表无「人员状态」列）
        assert employee.feishu_open_id == "ou_new_src"


class TestStatusDerivation:
    """源表无「人员状态」列时按离职日期/员工性质派生。"""

    def test_departure_date_implies_left(self) -> None:
        """源表无状态列时，有离职日期即视为离职。"""
        data = convert_source_fields(
            {"工号": "E001", "离职日期": 1705276800000},
            reset_missing=False, has_status_column=False,
        )
        assert data["status"] == "离职"

    def test_probation_category_implies_probation(self) -> None:
        """员工性质是试用期/实习类 → 状态派生为「试用期」。"""
        for category in ("试用期", "实习转试用", "实习生"):
            data = convert_source_fields(
                {"工号": "E001", "员工性质": category},
                reset_missing=False, has_status_column=False,
            )
            assert data["status"] == "试用期", category

    def test_regular_employee_defaults_active(self) -> None:
        """转正员工且无离职日期 → 状态派生为「在职」。"""
        data = convert_source_fields(
            {"工号": "E001", "员工性质": "转正员工"},
            reset_missing=False, has_status_column=False,
        )
        assert data["status"] == "在职"

    def test_status_column_present_disables_derivation(self) -> None:
        """源表有「人员状态」列时以列值为准，不做派生（有离职日期也依列值）。"""
        data = convert_source_fields(
            {"工号": "E001", "人员状态": "产假", "离职日期": 1705276800000},
            reset_missing=False, has_status_column=True,
        )
        assert data["status"] == "产假"

    async def test_leave_status_protected_on_upsert(
        self, db_session: AsyncSession,
    ) -> None:
        """本地病假/产假不被派生值覆盖；离职始终生效。"""
        repo = EmployeeRepository(db_session)
        number = f"E{_rand()}"
        db_session.add(hr_models.Employee(
            name="护假", employee_number=number, department="测试部", position="QC",
            status="病假", hire_date=date(2024, 1, 1),
        ))
        await db_session.flush()

        await repo.upsert_from_bitable(
            convert_source_fields(
                {"工号": number, "员工性质": "转正员工"},
                reset_missing=False, has_status_column=False,
            ), "rec_leave_1",
        )
        employee = await repo.get_by_employee_number(number)
        assert employee is not None
        assert employee.status == "病假"

        await repo.upsert_from_bitable(
            convert_source_fields(
                {"工号": number, "离职日期": 1705276800000},
                reset_missing=False, has_status_column=False,
            ), "rec_leave_2",
        )
        employee = await repo.get_by_employee_number(number)
        assert employee is not None
        assert employee.status == "离职"


class TestRosterLevelCopy:
    """修复：新进名单初值缺 level → report_level 的 S/M 分级对新成员失效。"""

    async def test_initial_copy_includes_level(self, db_session: AsyncSession) -> None:
        """新进名单初值带级别（level），报表 S/M 分级对新成员即刻生效。"""
        number = f"E{_rand()}"
        db_session.add(hr_models.Employee(
            name="等 M", employee_number=number, department="测试部", position="QC",
            status="在职", hire_date=date(2024, 1, 1), level="M2",
        ))
        await db_session.flush()

        service = sync_service.EmployeeSyncService(db_session)
        await service.sync_roster_membership()
        rows, total = await service.training_roster(keyword=number)
        assert total == 1
        # level 不在输出白名单（key 不存在），但派生 report_level 已生效
        assert "level" not in rows[0]
        assert rows[0]["report_level"] == "经理级"  # M 序列保底（无 level 时为其他人员）

    async def test_level_editable_via_update(self, db_session: AsyncSession) -> None:
        """级别可在名单上编辑，改完报表职级随之更新。"""
        number = f"E{_rand()}"
        db_session.add(hr_models.TrainingRosterProfile(
            name="可编", employee_number=number, department="测试部",
            position="QC", status="在职",
        ))
        await db_session.flush()

        service = sync_service.EmployeeSyncService(db_session)
        await service.update_roster_entry(number, {"level": "M2"})
        rows, _total = await service.training_roster(keyword=number)
        assert rows[0]["report_level"] == "经理级"


class TestRosterOrgRefresh:
    """换数据源后的一次性名单对齐：刷新组织字段、保留培训字段、空值补齐。"""

    async def test_refresh_org_fields(self, db_session: AsyncSession) -> None:
        """换数据源后的一次性名单对齐：组织字段刷成档案值、培训字段保留、空值从档案补齐；dry_run 只统计不落库。"""
        number = f"E{_rand()}"
        db_session.add(hr_models.Employee(
            name="新名", employee_number=number, department="新部门", position="新岗位",
            status="在职", hire_date=date(2024, 1, 1), education="本科",
            certificates="GMP 证书",
        ))
        db_session.add(hr_models.TrainingRosterProfile(
            name="旧名", employee_number=number, department="旧部门",
            position="旧岗位", status="在职", education="大专",
            training_id="PX-001", dept_head_trainer="王培训",
            safety_training_date=date(2024, 3, 1), variety="胶囊",
        ))
        await db_session.flush()

        service = sync_service.EmployeeSyncService(db_session)

        # dry_run 只统计不落库
        preview = await service.refresh_roster_org_fields(dry_run=True)
        assert preview["dry_run"] is True
        rows, _total = await service.training_roster(keyword=number)
        assert rows[0]["department"] == "旧部门"

        result = await service.refresh_roster_org_fields(dry_run=False)
        assert result["dry_run"] is False
        assert result["changed"] >= 1
        assert "department" in result["field_changes"]
        assert "position" in result["field_changes"]

        rows2, _total2 = await service.training_roster(keyword=number)
        assert rows2[0]["name"] == "旧名"   # 姓名已改恒跟随（不在刷新桶），本次刷新不碰
        assert rows2[0]["department"] == "新部门"
        assert rows2[0]["position"] == "新岗位"
        assert rows2[0]["education"] == "本科"
        # 培训字段与品种保留名单本地值
        assert rows2[0]["training_id"] == "PX-001"
        assert rows2[0]["dept_head_trainer"] == "王培训"
        assert rows2[0]["safety_training_date"] == date(2024, 3, 1)
        assert rows2[0]["variety"] == "胶囊"
        # certificates 名单为空时从档案补齐
        assert rows2[0]["certificates"] == "GMP 证书"


# ─── 名单字段「跟随档案」规则 ───


class TestRosterFollow:
    """全局字段规则 + 按工号例外；未配置即现状（只有人员状态跟随）。

    用例一律用随机工号 + employee_numbers 限定范围，配置读取打桩：
    测试库连着开发库，全局规则不得扫到真实名单数据，也不受 KV 里遗留配置影响。
    """

    @staticmethod
    async def _seed(
        db_session: AsyncSession,
    ) -> tuple[hr_models.Employee, hr_models.TrainingRosterProfile]:
        """一名员工 + 对应名单行，字段值刻意各不相同，便于断言哪些被覆盖。"""
        number = f"E{_rand()}"
        employee = hr_models.Employee(
            name="档案名", employee_number=number, department="档案部", position="档案岗",
            duty="档案职务", status="在职", hire_date=date(2024, 1, 1), education="本科",
        )
        profile = hr_models.TrainingRosterProfile(
            employee_number=number, name="名单名", department="名单部", position="名单岗",
            duty="名单职务", status="在职", education="硕士", team="一班",
        )
        db_session.add_all([employee, profile])
        await db_session.flush()
        return employee, profile

    @staticmethod
    def _stub_config(
        monkeypatch: pytest.MonkeyPatch, cfg: sync_config.RosterFollowConfig,
    ) -> None:
        """配置读取固定返回给定规则（不读共享 KV）。"""
        async def _fake_load(_session: AsyncSession) -> sync_config.RosterFollowConfig:
            return cfg

        monkeypatch.setattr(sync_service, "load_roster_follow_config", _fake_load)

    async def test_follow_overwrites_only_configured_fields(
        self, db_session: AsyncSession,
    ) -> None:
        """设为跟随的字段被档案值覆盖；未配置跟随的字段保留名单本地值。"""
        employee, profile = await self._seed(db_session)
        cfg = sync_config.RosterFollowConfig(fields=frozenset({"department", "education"}))

        stats = await sync_service.EmployeeSyncService(db_session).sync_roster_follow_fields(
            cfg, employee_numbers={employee.employee_number},
        )

        assert stats["changed"] == 1
        assert stats["field_changes"] == {"department": 1, "education": 1}
        await db_session.refresh(profile)
        assert profile.department == "档案部"   # 设为跟随：档案值覆盖
        assert profile.education == "本科"
        assert profile.name == "名单名"        # 未设为跟随：名单值保留
        assert profile.position == "名单岗"
        assert profile.duty == "名单职务"
        assert profile.team == "一班"

    async def test_dry_run_reports_without_writing(self, db_session: AsyncSession) -> None:
        """dry_run 预览统计将要覆盖的量，但不真正写库。"""
        employee, profile = await self._seed(db_session)
        cfg = sync_config.RosterFollowConfig(fields=frozenset({"department"}))

        stats = await sync_service.EmployeeSyncService(db_session).sync_roster_follow_fields(
            cfg, dry_run=True, employee_numbers={employee.employee_number},
        )

        assert stats["dry_run"] is True
        assert stats["field_changes"] == {"department": 1}
        await db_session.refresh(profile)
        assert profile.department == "名单部"   # 预览不落库

    async def test_member_mode_overrides_global(self, db_session: AsyncSession) -> None:
        """人员级「全部手动」压过全局跟随；人员级「全部跟随」在全局没配置时也生效。"""
        employee, profile = await self._seed(db_session)
        number = employee.employee_number
        service = sync_service.EmployeeSyncService(db_session)

        # 「全部手动」：全局设了跟随也不动
        manual = sync_config.RosterFollowConfig(
            fields=frozenset({"department"}), member_modes={number: "manual"},
        )
        stats = await service.sync_roster_follow_fields(manual, employee_numbers={number})
        assert stats["changed"] == 0

        # 「全部跟随档案」：全局没设也全跟（仅限可配置字段；姓名已改恒跟随、不在此列）
        follow_all = sync_config.RosterFollowConfig(member_modes={number: "follow"})
        stats = await service.sync_roster_follow_fields(follow_all, employee_numbers={number})
        assert stats["changed"] == 1
        await db_session.refresh(profile)
        assert profile.name == "名单名"        # 姓名恒跟随、不走本配置：此处不动
        assert profile.department == "档案部"
        assert profile.position == "档案岗"
        assert profile.duty == "档案职务"
        assert profile.education == "本科"
        assert profile.team == "一班"          # 档案无此字段：保留名单值

    async def test_department_rule_matches_profile_department(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """部门例外按**员工档案**里的部门匹配，不按名单上的体现部门。

        真实数据里名单上的部门名常是旧架构（档案里已拆分/合并/改名）：按名单部门匹配的
        规则在「体现部门」跟随一次后就再也匹配不到人。另验：人员例外覆盖部门例外；
        别的部门不受影响。
        """
        dept, other = _rand("跟随部"), _rand("别部")
        stale = _rand("名单旧部门")   # 名单上残留的旧部门名
        e1, p1 = await self._seed(db_session)
        e2, p2 = await self._seed(db_session)
        e3, p3 = await self._seed(db_session)
        # 前两人档案里同属一个部门，名单上还挂着旧部门名；第三人档案与名单都在别的部门
        e1.department = e2.department = dept
        p1.department = p2.department = stale
        e3.department = p3.department = other
        await db_session.flush()
        service = sync_service.EmployeeSyncService(db_session)
        cfg = sync_config.RosterFollowConfig(
            department_modes={dept: "follow"},
            member_modes={e2.employee_number: "manual"},
        )
        self._stub_config(monkeypatch, cfg)

        # 不限定范围：随机部门名保证扫不到真实名单
        stats = await service.sync_roster_follow_fields(cfg)

        assert stats["changed"] == 1
        for profile in (p1, p2, p3):
            await db_session.refresh(profile)
        assert p1.name == "名单名"        # 姓名恒跟随、不走本配置：部门例外也不碰
        assert p1.department == dept      # 体现部门也跟随 → 名单部门名与档案一致
        assert p2.name == "名单名"        # 人员例外覆盖部门例外
        assert p2.department == stale
        assert p3.name == "名单名"        # 别的部门不受影响
        row1, _ = await service.training_roster(keyword=e1.employee_number)
        assert (row1[0]["follow_mode"], row1[0]["follow_source"]) == ("follow", "department")
        row2, _ = await service.training_roster(keyword=e2.employee_number)
        assert (row2[0]["follow_mode"], row2[0]["follow_source"]) == ("manual", "member")

        # 名单上的旧部门名配了规则也不生效（规则只认档案部门）
        stale_cfg = sync_config.RosterFollowConfig(department_modes={stale: "follow"})
        stats = await service.sync_roster_follow_fields(
            stale_cfg, employee_numbers={e2.employee_number},
        )
        assert stats["changed"] == 0

        # 部门例外设为「全部手动」：全局设了跟随也不动这个部门，别的部门照常跟随。
        # 全局字段非空时必须限定人员范围——不限定会按全局规则扫到共享库里的真实名单
        shield = sync_config.RosterFollowConfig(
            fields=frozenset({"position"}), department_modes={dept: "manual"},
        )
        stats = await service.sync_roster_follow_fields(
            shield,
            employee_numbers={e1.employee_number, e2.employee_number, e3.employee_number},
        )
        assert stats["changed"] == 1
        for profile in (p1, p2, p3):
            await db_session.refresh(profile)
        assert p1.name == "名单名"        # 部门「全部手动」挡住了全局跟随
        assert p2.name == "名单名"
        assert p3.name == "名单名"        # 姓名恒跟随、不走本配置：全局规则也不碰
        assert p3.position == "档案岗"

        # 部门例外下，跟随字段同样不接受手改；手动字段照常保存
        self._stub_config(monkeypatch, cfg)
        await service.update_roster_entry(e1.employee_number, {"name": "手改名", "team": "三班"})
        await db_session.refresh(p1)
        assert p1.name == "名单名"        # 姓名恒跟随：手改被忽略，值保持不变
        assert p1.team == "三班"

    async def test_manual_mode_still_tracks_status(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """「全部手动」只豁免可配置字段；人员状态恒跟随（病假/产假/离职统计靠它）。"""
        employee, profile = await self._seed(db_session)
        self._stub_config(monkeypatch, sync_config.RosterFollowConfig(
            member_modes={employee.employee_number: "manual"},
        ))
        employee.status = "病假"
        await db_session.flush()

        await sync_service.EmployeeSyncService(db_session).sync_roster_membership()

        await db_session.refresh(profile)
        assert profile.status == "病假"

    async def test_unconfigured_is_noop(self, db_session: AsyncSession) -> None:
        """没有任何字段跟随时是空操作：不限定范围也不扫任何数据。"""
        await self._seed(db_session)

        stats = await sync_service.EmployeeSyncService(db_session).sync_roster_follow_fields(
            sync_config.RosterFollowConfig(),
        )

        assert stats == {"total": 0, "changed": 0, "field_changes": {}, "dry_run": False}

    async def test_config_roundtrip_and_tolerant_load(
        self, db_session: AsyncSession,
    ) -> None:
        """KV 往返保真；损坏 JSON / 代码演进后的未知字段按容错处理，不让对账整体失败。"""
        original = await sync_config.load_roster_follow_config(db_session)
        try:
            cfg = sync_config.parse_roster_follow_config(
                ["department", "level"], {" E1 ": "follow", "": "manual", "E2": "manual"},
                {" 研发部 ": "follow"},
            )
            await sync_config.save_roster_follow_config(db_session, cfg)
            await db_session.flush()
            assert await sync_config.load_roster_follow_config(db_session) == cfg

            await sync_config.save_config_values(db_session, {
                sync_config.KEY_ROSTER_FOLLOW: "{坏 JSON",
            })
            await db_session.flush()
            assert await sync_config.load_roster_follow_config(db_session) \
                == sync_config.RosterFollowConfig()

            await sync_config.save_config_values(db_session, {sync_config.KEY_ROSTER_FOLLOW: (
                '{"fields": ["department", "nope"], '
                '"member_modes": {"E1": "follow", "E2": "weird"}, '
                '"department_modes": {"研发部": "manual", "生产部": "odd"}}'
            )})
            await db_session.flush()
            loaded = await sync_config.load_roster_follow_config(db_session)
            assert loaded.fields == frozenset({"department"})
            assert loaded.member_modes == {"E1": "follow"}
            assert loaded.department_modes == {"研发部": "manual"}
        finally:
            await sync_config.save_roster_follow_config(db_session, original)

    def test_parse_rejects_unknown_field_and_mode(self) -> None:
        """人员状态、姓名、实际部门不开放配置（恒跟随）；未知字段/模式报错，防拼写错误静默失效。"""
        with pytest.raises(ValueError, match="不可配置"):
            sync_config.parse_roster_follow_config(["status"], None)
        with pytest.raises(ValueError, match="不可配置"):
            sync_config.parse_roster_follow_config(["actual_department"], None)
        with pytest.raises(ValueError, match="不可配置"):
            sync_config.parse_roster_follow_config(["name"], None)
        with pytest.raises(ValueError, match="未知的人员跟随模式"):
            sync_config.parse_roster_follow_config([], {"E1": "whatever"})
        with pytest.raises(ValueError, match="未知的部门跟随模式"):
            sync_config.parse_roster_follow_config([], None, {"研发部": "whatever"})
        assert sync_config.parse_roster_follow_config(None, None) \
            == sync_config.RosterFollowConfig()

    def test_options_partition_roster_columns(self) -> None:
        """候选项三分：可配置 / 恒跟随（人员状态 + 姓名 + 实际部门）/ 档案无来源；不重不漏，不含工号。"""
        options = sync_config.roster_follow_options()

        attrs = [o["attr"] for group in options.values() for o in group]

        assert len(attrs) == len(set(attrs))
        assert "employee_number" not in attrs
        assert {o["attr"] for o in options["followable"]} \
            == set(sync_config.ROSTER_FOLLOWABLE_FIELDS)
        # 恒跟随：人员状态（统计依赖）+ 姓名/实际部门（2026-12-10 起镜像档案，不可关闭）
        assert [o["attr"] for o in options["locked"]] == ["status", "name", "actual_department"]
        assert next(
            o["label"] for o in options["locked"] if o["attr"] == "actual_department"
        ) == "实际部门"   # 列名「部门」在配置页写作「实际部门」，避免与体现部门混淆
        assert next(
            o["label"] for o in options["locked"] if o["attr"] == "name"
        ) == "姓名"
        assert next(
            o["label"] for o in options["followable"] if o["attr"] == "level"
        ) == "级别（报表用职级）"
        assert {o["attr"] for o in options["followable"] + options["locked"]} | {
            o["attr"] for o in options["unsupported"]
        } | {"employee_number"} == set(sync_config.TRAINING_ROSTER_FIELDS.values()) | {"level"}

    async def test_edit_ignores_followed_fields(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """跟随档案的字段不接受手动编辑（改了也会被下一轮对账覆盖）；手动字段照常保存。"""
        employee, profile = await self._seed(db_session)
        self._stub_config(monkeypatch, sync_config.RosterFollowConfig(
            fields=frozenset({"department"}),
        ))

        await sync_service.EmployeeSyncService(db_session).update_roster_entry(
            employee.employee_number, {"department": "手改部", "team": "二班"},
        )

        await db_session.refresh(profile)
        assert profile.department == "名单部"
        assert profile.team == "二班"

    async def test_employee_edit_applies_follow_immediately(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """同步未启用时没有定时对账兜底：档案编辑后，跟随字段当场对齐名单。"""
        from app.modules.hr.schemas import EmployeeUpdate
        from app.modules.hr.service import EmployeeService

        employee, profile = await self._seed(db_session)
        self._stub_config(monkeypatch, sync_config.RosterFollowConfig(
            fields=frozenset({"position"}),
        ))
        monkeypatch.setattr(EmployeeService, "_ensure_employees_writable", AsyncMock())

        await EmployeeService(db_session).update_employee(
            employee.id, EmployeeUpdate(position="新岗位", duty="新职务"),
        )

        await db_session.refresh(profile)
        assert profile.position == "新岗位"   # 跟随字段：即时对齐
        assert profile.duty == "名单职务"     # 未跟随：不动

    async def test_reconcile_applies_follow_rules(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, _no_lock: None,
    ) -> None:
        """每轮对账按规则覆盖；未配置时对账不动名单字段（现状）。"""
        employee, profile = await self._seed(db_session)
        number = employee.employee_number
        record_id = f"rec_{_rand()}"
        employee.feishu_record_id = record_id
        await db_session.flush()
        await _write_config(db_session)
        service = sync_service.EmployeeSyncService(db_session)
        _mock_bitable(monkeypatch, source_records=[{
            "record_id": record_id,
            "fields": {"工号": number, "姓名": "对账新名", "体现部门": "对账部"},
        }])

        self._stub_config(monkeypatch, sync_config.RosterFollowConfig())
        stats = await service.reconcile()
        assert stats["roster_fields_synced"] == 0
        await db_session.refresh(profile)
        assert profile.name == "对账新名"     # 姓名恒跟随档案：与跟随配置无关，对账即镜像
        assert profile.department == "名单部"  # 未设跟随：体现部门不动

        # 该人设为「全部跟随档案」：下一轮对账即覆盖
        self._stub_config(monkeypatch, sync_config.RosterFollowConfig(
            member_modes={number: "follow"},
        ))
        stats = await service.reconcile()
        assert stats["roster_fields_synced"] == 1
        await db_session.refresh(profile)
        assert profile.name == "对账新名"
        assert profile.department == "对账部"

    async def test_refresh_org_fields_skips_manual_exceptions(
        self, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """一次性组织刷新不覆盖「全部手动」例外（借调/兼任名单本地维护）；无例外时按原口径刷新。"""
        employee, profile = await self._seed(db_session)
        service = sync_service.EmployeeSyncService(db_session)

        manual = sync_config.RosterFollowConfig(
            member_modes={employee.employee_number: "manual"},
        )
        self._stub_config(monkeypatch, manual)
        await service.refresh_roster_org_fields(dry_run=False)
        await db_session.refresh(profile)
        assert profile.department == "名单部"   # 手动例外：刷新不碰
        assert profile.position == "名单岗"
        assert profile.education == "硕士"

        self._stub_config(monkeypatch, sync_config.RosterFollowConfig())
        await service.refresh_roster_org_fields(dry_run=False)
        await db_session.refresh(profile)
        assert profile.department == "档案部"   # 无例外：按端点口径覆盖
        assert profile.position == "档案岗"
        assert profile.education == "本科"


# ─── 名单「员工状态」（在岗/产假/病假/事假） ───


class TestRosterWorkStatus:
    """员工状态由培训管理在名单上维护：员工档案没有这一列，不复制、不跟随、不被对账覆盖。

    用例一律用随机工号，断言只围绕自己造的名单行（测试库连着开发库的真实名单）。
    """

    @staticmethod
    async def _add_roster(db_session: AsyncSession) -> hr_models.TrainingRosterProfile:
        """造一行名单；不指定员工状态，要看的是默认值。"""
        profile = hr_models.TrainingRosterProfile(
            employee_number=f"E{_rand()}", name="状态人", department="测试部",
            position="QC", status="在职",
        )
        db_session.add(profile)
        await db_session.flush()
        return profile

    async def test_row_without_status_is_on_duty(self, db_session: AsyncSession) -> None:
        """没写员工状态的名单行（存量数据补列、绕过 ORM 写入的行）默认是「在岗」。"""
        number = f"E{_rand()}"
        # 裸 INSERT：不经过 ORM 的默认值，只靠数据库列默认值兜底
        await db_session.execute(
            insert(hr_models.TrainingRosterProfile).values(
                id=uuid.uuid4(), employee_number=number, name="存量人",
                department="测试部", position="QC",
            )
        )
        rows, total = await sync_service.EmployeeSyncService(db_session).training_roster(
            keyword=number,
        )
        assert total == 1
        assert rows[0]["work_status"] == "在岗"

    async def test_entering_roster_starts_on_duty_and_revive_resets(
        self, db_session: AsyncSession,
    ) -> None:
        """新进名单的人从「在岗」开始（不从员工档案复制）；标了请假后移出名单、
        工号重新出现时视为全新进入名单——回到「在岗」，不带着旧的请假标记回来。"""
        number = f"E{_rand()}"
        db_session.add(hr_models.Employee(
            name="进名单", employee_number=number, department="测试部", position="QC",
            status="在职", hire_date=date(2024, 1, 1),
        ))
        await db_session.flush()
        service = sync_service.EmployeeSyncService(db_session)

        await service.sync_roster_membership()
        rows, total = await service.training_roster(keyword=number)
        assert total == 1
        assert rows[0]["work_status"] == "在岗"

        await service.update_roster_entry(number, {"work_status": "产假"})
        profile = (await db_session.execute(
            select(hr_models.TrainingRosterProfile).where(
                hr_models.TrainingRosterProfile.employee_number == number,
            )
        )).scalar_one()
        profile.is_deleted = True  # 移出名单
        await db_session.flush()

        await service.sync_roster_membership()
        rows, total = await service.training_roster(keyword=number)
        assert total == 1
        assert rows[0]["work_status"] == "在岗"

    async def test_hand_created_employee_enters_roster_on_duty(
        self, db_session: AsyncSession,
    ) -> None:
        """同步未启用时在员工档案里手工新建员工，人同样进名单且是「在岗」；
        同工号留着旧的软删名单行时把它复活，不沿用旧行上的请假标记。"""
        number = f"E{_rand()}"
        stale = hr_models.TrainingRosterProfile(
            employee_number=number, name="旧名单行", department="测试部",
            position="QC", status="在职", work_status="病假",
        )
        stale.is_deleted = True
        db_session.add(stale)
        await db_session.flush()

        from app.modules.hr.schemas import EmployeeCreate

        await EmployeeService(db_session).create_employee(EmployeeCreate(
            employee_number=number, name="手工新建", department="测试部",
            position="QC", hire_date=date(2024, 1, 1),
        ))
        rows, total = await sync_service.EmployeeSyncService(db_session).training_roster(
            keyword=number,
        )
        assert total == 1
        assert rows[0]["name"] == "手工新建"
        assert rows[0]["work_status"] == "在岗"

    async def test_update_accepts_four_statuses_and_rejects_others(
        self, db_session: AsyncSession,
    ) -> None:
        """四个员工状态都能保存并原样带出；允许取值以外或清空被拒，
        且被拒那一笔里顺带提交的其它字段也不落库。"""
        number = (await self._add_roster(db_session)).employee_number
        service = sync_service.EmployeeSyncService(db_session)

        for work_status in ("产假", "病假", "事假", "在岗"):
            await service.update_roster_entry(number, {"work_status": work_status})
            rows, _total = await service.training_roster(keyword=number)
            assert rows[0]["work_status"] == work_status

        for bad in ("年假", "", None):
            with pytest.raises(sync_service.RosterInvalidFieldError):
                await service.update_roster_entry(
                    number, {"work_status": bad, "team": "三班"},
                )
        rows, _total = await service.training_roster(keyword=number)
        assert rows[0]["work_status"] == "在岗"
        assert rows[0]["team"] is None

    async def test_archive_sync_never_touches_work_status(
        self, db_session: AsyncSession,
    ) -> None:
        """员工状态只属于名单：全部字段设为跟随档案、以及组织字段一次性刷新，
        都不覆盖它（对照：同一人的体现部门确实被刷成了档案值）。"""
        number = f"E{_rand()}"
        db_session.add_all([
            hr_models.Employee(
                name="档案名", employee_number=number, department="档案部",
                position="QC", status="在职", hire_date=date(2024, 1, 1),
            ),
            hr_models.TrainingRosterProfile(
                employee_number=number, name="名单名", department="名单部",
                position="QC", status="在职", work_status="病假",
            ),
        ])
        await db_session.flush()
        service = sync_service.EmployeeSyncService(db_session)

        await service.sync_roster_follow_fields(
            sync_config.RosterFollowConfig(member_modes={number: "follow"}),
            employee_numbers={number},
        )
        await service.refresh_roster_org_fields(dry_run=False)
        rows, _total = await service.training_roster(keyword=number)
        assert rows[0]["department"] == "档案部"
        assert rows[0]["work_status"] == "病假"

    def test_work_status_is_roster_only_in_follow_options(self) -> None:
        """「跟随设置」的候选项里，员工状态归在「只能在名单维护」，
        不出现在可跟随字段里（档案没有来源，设成跟随也无处可取）。"""
        options = sync_config.roster_follow_options()

        assert "work_status" not in sync_config.ROSTER_FOLLOWABLE_FIELDS
        assert "work_status" not in sync_config.ROSTER_INITIAL_FIELDS
        assert {"attr": "work_status", "label": "员工状态"} in options["unsupported"]
