"""L1-02：learn 设置键（14 个可写＋``learn.face_warning`` 只读）与 settings meta。

方案 5.2 的 15 个键一次定义齐：默认值、边界（越界回默认）、坏值回默认；
``learn.face_mode`` 是本模块第一个枚举型设置；``meta`` 一次做全供 L4 设置页用。
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import ModuleSetting
from app.modules.safety.permissions import PERMISSIONS
from app.modules.safety.schemas import SafetySettingsIn
from app.modules.safety.service.config import settings_from_kv
from app.modules.safety.service.settings_admin import (
    FIELD_KEYS,
    READ_ONLY_FIELDS,
    build_settings_meta,
    to_out,
)

LEARN_DEFAULTS: dict[str, object] = {
    "learn_daily_hour_cap": 8,
    "learn_challenge_interval_minutes": 10,
    "learn_challenge_timeout_seconds": 90,
    "learn_max_upload_mb": 500,
    "learn_assign_deadline_days": 14,
    "learn_auto_assign_by_level": True,
    "learn_gate_required": True,
    "followup_learn_days": 3,
    "learn_face_mode": "required",
    "learn_face_interval_minutes": 30,
    "learn_face_liveness": True,
    "learn_face_threshold": 70,
    "learn_snapshot_retention_days": 0,
    "learn_enroll_id_check": False,
    "learn_face_warning": "",
}

BOUNDED_INT_FIELDS: list[tuple[str, int, int]] = [
    ("learn_daily_hour_cap", 1, 24),
    ("learn_challenge_interval_minutes", 2, 60),
    ("learn_challenge_timeout_seconds", 30, 300),
    ("learn_max_upload_mb", 50, 2048),
    ("learn_assign_deadline_days", 1, 180),
    ("learn_face_interval_minutes", 10, 240),
    ("learn_face_threshold", 50, 95),
    ("learn_snapshot_retention_days", 0, 3650),
    ("followup_learn_days", 1, 90),
]


def test_learn_defaults() -> None:
    settings = settings_from_kv({})
    for field, expected in LEARN_DEFAULTS.items():
        assert getattr(settings, field) == expected, field


@pytest.mark.parametrize(("field", "low", "high"), BOUNDED_INT_FIELDS)
def test_learn_bounded_int_edges_and_bad_values(
    field: str, low: int, high: int
) -> None:
    key = FIELD_KEYS[field]
    default = LEARN_DEFAULTS[field]
    assert getattr(settings_from_kv({key: str(low)}), field) == low
    assert getattr(settings_from_kv({key: str(high)}), field) == high
    # 越界与坏值一律回默认
    assert getattr(settings_from_kv({key: str(low - 1)}), field) == default
    assert getattr(settings_from_kv({key: str(high + 1)}), field) == default
    assert getattr(settings_from_kv({key: "abc"}), field) == default
    assert getattr(settings_from_kv({key: ""}), field) == default


def test_learn_bool_keys_parse() -> None:
    assert settings_from_kv({"learn.auto_assign_by_level": "false"}).learn_auto_assign_by_level is False
    assert settings_from_kv({"learn.gate_required": "false"}).learn_gate_required is False
    assert settings_from_kv({"learn.face_liveness": "false"}).learn_face_liveness is False
    assert settings_from_kv({"learn.enroll_id_check": "true"}).learn_enroll_id_check is True
    # 坏值回默认（不是 False）：乱写的文本按没配处理（L1 验收 P3）
    assert settings_from_kv({"learn.auto_assign_by_level": "bogus"}).learn_auto_assign_by_level is True
    assert settings_from_kv({"learn.gate_required": "maybe"}).learn_gate_required is True


def test_face_mode_enum_parse() -> None:
    def parse(raw: str) -> str:
        return settings_from_kv({"learn.face_mode": raw}).learn_face_mode

    assert parse("") == "required"
    assert parse("required") == "required"
    assert parse("optional") == "optional"
    assert parse("off") == "off"
    assert parse("bogus") == "required"  # 坏值回默认
    assert parse("REQUIRED") == "required"  # 大小写不认，回默认


def test_face_warning_is_read_only() -> None:
    assert "learn_face_warning" in READ_ONLY_FIELDS
    assert READ_ONLY_FIELDS["learn_face_warning"] == "learn.face_warning"
    assert "learn_face_warning" not in SafetySettingsIn.model_fields


def test_learn_writable_fields_in_input_schema() -> None:
    writable = [field for field in LEARN_DEFAULTS if field != "learn_face_warning"]
    for field in writable:
        assert field in SafetySettingsIn.model_fields, field


@pytest.mark.parametrize(
    ("field", "bad_value"),
    [
        ("learn_max_upload_mb", 10),
        ("learn_daily_hour_cap", 0),
        ("learn_challenge_timeout_seconds", 29),
        ("learn_face_threshold", 49),
        ("learn_face_interval_minutes", 9),
        ("learn_snapshot_retention_days", 3651),
        ("followup_learn_days", 0),
    ],
)
def test_input_schema_rejects_out_of_range(field: str, bad_value: int) -> None:
    with pytest.raises(ValidationError):
        SafetySettingsIn(**{field: bad_value})


def test_meta_covers_all_fields_with_structure() -> None:
    meta = build_settings_meta()
    assert set(meta) == set(FIELD_KEYS) | set(READ_ONLY_FIELDS)
    for name, entry in meta.items():
        assert entry["field"] == name
        assert entry["key"]
        assert entry["label"]
        assert entry["description"]
        assert entry["type"] in {"string", "int", "float", "bool", "date", "time", "json", "enum"}
        assert entry["group"] in {"archive", "exam", "sign", "followup", "learn", "resp"}
        assert entry["read_only"] is (name in READ_ONLY_FIELDS)
    # 在线学习分组：14 个 learn_* 字段；followup.learn_days 归跟进组
    learn_fields = {name for name, entry in meta.items() if entry["group"] == "learn"}
    assert learn_fields == {name for name in LEARN_DEFAULTS if name.startswith("learn_")}
    assert meta["followup_learn_days"]["group"] == "followup"
    # 枚举字段带选项；数值字段带 min/max
    assert meta["learn_face_mode"]["type"] == "enum"
    assert meta["learn_face_mode"]["options"] == ["required", "optional", "off"]
    assert meta["learn_max_upload_mb"]["min"] == 50
    assert meta["learn_max_upload_mb"]["max"] == 2048
    assert meta["learn_max_upload_mb"]["unit"] == "MB"
    assert meta["learn_max_upload_mb"]["default"] == 500
    # 默认值与「空库读出的接口输出」一致（经 to_out，date/time 已成接口形状）
    defaults = to_out(settings_from_kv({})).model_dump(mode="json")
    for name, entry in meta.items():
        assert entry["default"] == defaults[name], name


def test_permissions_include_learn_codes() -> None:
    codes = {perm.code for perm in PERMISSIONS}
    assert {"safety:learn:read", "safety:learn:manage"} <= codes


# ── API ──


async def _clear_settings(db_session: AsyncSession) -> None:
    for row in (await db_session.execute(select(ModuleSetting))).scalars().all():
        await db_session.delete(row)
    await db_session.flush()


async def test_settings_get_includes_learn_defaults_and_meta(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _clear_settings(db_session)

    res = await db_client.get("/api/v1/safety/settings")

    assert res.status_code == 200, res.text
    data = res.json()["data"]
    values = data["values"]
    for field, expected in LEARN_DEFAULTS.items():
        assert values[field] == expected, field
    assert "meta" in data
    assert data["meta"]["learn_max_upload_mb"]["default"] == 500
    assert data["meta"]["learn_face_warning"]["read_only"] is True


async def test_settings_put_updates_learn_keys(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _clear_settings(db_session)

    res = await db_client.put(
        "/api/v1/safety/settings",
        json={"learn_max_upload_mb": 300, "learn_face_mode": "optional"},
    )

    assert res.status_code == 200, res.text
    values = res.json()["data"]["values"]
    assert values["learn_max_upload_mb"] == 300
    assert values["learn_face_mode"] == "optional"


async def test_settings_put_rejects_read_only_and_out_of_range(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _clear_settings(db_session)

    res = await db_client.put(
        "/api/v1/safety/settings", json={"learn_face_warning": "手动改"}
    )
    assert res.status_code == 422  # extra=forbid：只读字段不在输入 schema

    res = await db_client.put(
        "/api/v1/safety/settings", json={"learn_max_upload_mb": 10}
    )
    assert res.status_code == 422

async def test_settings_runtime_status(db_client: AsyncClient) -> None:
    """GET /safety/settings 带只读 runtime 状态块（L4-06）：凭证/转码/学员数/警告。"""
    res = await db_client.get("/api/v1/safety/settings")
    assert res.status_code == 200, res.text
    runtime = res.json()["data"]["runtime"]
    assert isinstance(runtime["face_credentials_configured"], bool)
    assert isinstance(runtime["transcoder_ready"], bool)
    assert isinstance(runtime["active_learners"], int)
    assert "face_warning" in runtime
