"""模块设置接口：读取、部分更新、只写有变化的键并逐键留痕、校验与鉴权。"""

from __future__ import annotations

import json
from collections.abc import Iterator

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import ArchiveChangeLog, ModuleSetting
from tests.modules.safety.conftest import log_window

DEFAULTS: dict[str, object] = {
    "archive_enabled_date": None,
    "archive_gray_departments": [],
    "exam_pass_score": 80,
    "exam_pass_score_version": "2026-12-03",
    "followup_remind_days": {"company": 3, "department": 5, "team": 10},
    "push_enabled": False,
    "push_quiet_start": "21:00",
    "push_quiet_end": "09:00",
    "trainer_company_name": "",
    "default_dept_officer_name": "",
    "correction_recipient_name": "",
    "correction_recipient_employee_no": "",
    "correction_recipient_warning": "",
    "followup_daily_time": "09:00",
    "followup_repeat_days": 7,
    "followup_unreached_days": 1,
    "followup_team_confirm_days": 2,
    "followup_task_days": 2,
    "followup_complete_days": 5,
    "followup_exam_hours": 48,
    "followup_no_exam_days": 3,
    "followup_score_error_hours": 1,
    "followup_sign_hours": 48,
    "followup_work_cert_hours": 48,
    "followup_last_run_date": "",
    "exam_last_score_fetch_error_at": "",
    "bitable_app_token": "",
    "bitable_employee_role_id": "",
    "bitable_access_setup_error": "",
    "bitable_person_table_id": "",
    "bitable_person_field_ids": {},
    "exam_company_enabled": False,
    "exam_department_enabled": False,
    "exam_team_enabled": False,
    "exam_company_paper": None,
    "exam_department_paper": None,
    "exam_team_paper": None,
    "exam_retake_limit": 2,
    "exam_retake_cooldown_hours": 12,
    "exam_check_warning": "",
    "bitable_signer_role_id": "",
    "sign_typed_stroke_threshold": 5.8,
    "sign_typed_uncertain_band": 0.9,
    "sign_max_returns": 3,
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
    "sign_freeze_enabled": True,
    "sign_freeze_tsa_url": "",
    "sign_freeze_daily_time": "23:40",
    "freeze_last_run_date": "",
    "resp_enabled": False,
    "resp_base_app_token": "",
    "resp_table_id": "",
    "resp_signer_role_id": "",
    "resp_auto_enroll_new": True,
    "resp_reminder_enabled": True,
    "resp_reminder_weekday": 1,
    "resp_auto_annual_enabled": False,
    "resp_auto_annual_date": "01-05",
    "resp_judge_threshold": 5.8,
    "resp_reminder_last_run_date": "",
}


async def _clear_settings(db_session: AsyncSession) -> None:
    """清掉本事务内可见的设置行，让用例从默认值出发（不影响库里的真实配置）。"""
    for row in (await db_session.execute(select(ModuleSetting))).scalars().all():
        await db_session.delete(row)
    await db_session.flush()


async def _logs(db_session: AsyncSession) -> list[ArchiveChangeLog]:
    """本事务内写入的设置类变更记录。"""
    stmt = (
        select(ArchiveChangeLog)
        .where(
            ArchiveChangeLog.entity == "module_setting",
            ArchiveChangeLog.changed_at >= log_window.since,
        )
        .order_by(ArchiveChangeLog.created_at, ArchiveChangeLog.field_name)
    )
    return list((await db_session.execute(stmt)).scalars().all())


def _tuples(logs: list[ArchiveChangeLog]) -> list[tuple[str, str | None, str | None]]:
    return [(row.field_name, row.old_value, row.new_value) for row in logs]


# ── 读取 ──


async def test_get_returns_default_values_and_descriptions(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _clear_settings(db_session)

    res = await db_client.get("/api/v1/safety/settings")

    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["values"] == DEFAULTS
    assert set(data["descriptions"]) == set(DEFAULTS)
    assert "入职日期" in data["descriptions"]["archive_enabled_date"]


# ── 更新 ──


async def test_put_writes_only_provided_keys_and_logs_each_change(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _clear_settings(db_session)

    res = await db_client.put(
        "/api/v1/safety/settings",
        json={
            "archive_enabled_date": "2026-12-01",
            "archive_gray_departments": [" 一车间 ", "二车间"],
            "push_enabled": True,
        },
    )

    assert res.status_code == 200, res.text
    values = res.json()["data"]["values"]
    assert values == {
        **DEFAULTS,
        "archive_enabled_date": "2026-12-01",
        "archive_gray_departments": ["一车间", "二车间"],
        "push_enabled": True,
    }
    # 每个有变化的键一条变更记录：原值、新值、操作人、原因
    logs = await _logs(db_session)
    assert _tuples(logs) == [
        ("archive.enabled_date", None, "2026-12-01"),
        ("archive.gray_departments", None, '["一车间", "二车间"]'),
        ("push.enabled", None, "true"),
    ]
    assert {row.operator_type for row in logs} == {"user"}
    assert {row.operator_name for row in logs} == {"safety测试用户"}
    assert {row.reason for row in logs} == {"后台配置维护"}


async def test_put_with_same_values_logs_nothing(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _clear_settings(db_session)
    await db_client.put("/api/v1/safety/settings", json={"trainer_company_name": "许垚鹏"})
    assert len(await _logs(db_session)) == 1

    res = await db_client.put("/api/v1/safety/settings", json={"trainer_company_name": "许垚鹏"})

    assert res.status_code == 200
    assert len(await _logs(db_session)) == 1  # 没有变化就不产生记录


async def test_put_can_clear_a_value_with_null(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _clear_settings(db_session)
    await db_client.put("/api/v1/safety/settings", json={"archive_enabled_date": "2026-12-01"})

    res = await db_client.put(
        "/api/v1/safety/settings", json={"archive_enabled_date": None}
    )

    assert res.status_code == 200
    assert res.json()["data"]["values"]["archive_enabled_date"] is None
    assert _tuples(await _logs(db_session))[-1] == ("archive.enabled_date", "2026-12-01", "")


async def test_saved_values_drive_the_scan_config(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _clear_settings(db_session)

    await db_client.put(
        "/api/v1/safety/settings",
        json={
            "archive_enabled_date": "2026-12-01",
            "archive_gray_departments": ["一车间"],
            "exam_pass_score": 90,
            "followup_remind_days": {"company": 2, "department": 4, "team": 8},
            "bitable_app_token": "bascan",
            "bitable_person_table_id": "tblp",
            "bitable_person_field_ids": {"档案编号": "fld1"},
        },
    )

    stored = {
        row.key: row.value
        for row in (await db_session.execute(select(ModuleSetting))).scalars().all()
    }
    assert json.loads(stored["archive.gray_departments"]) == ["一车间"]
    assert stored["exam.pass_score"] == "90"
    assert json.loads(stored["followup.remind_days"]) == {
        "company": 2,
        "department": 4,
        "team": 8,
    }
    assert stored["bitable.person_field_ids"] == json.dumps(
        {"档案编号": "fld1"}, ensure_ascii=False
    )


# ── 校验与鉴权 ──


async def test_put_rejects_invalid_values(db_client: AsyncClient) -> None:
    base = "/api/v1/safety/settings"
    assert (
        await db_client.put(base, json={"exam_pass_score": 200})
    ).status_code == 422
    assert (
        await db_client.put(base, json={"archive_enabled_date": "不是日期"})
    ).status_code == 422
    assert (
        await db_client.put(base, json={"followup_remind_days": {"company": -1}})
    ).status_code == 422
    assert (
        await db_client.put(base, json={"followup_remind_days": {"nolevel": 1}})
    ).status_code == 422
    assert (
        await db_client.put(base, json={"archive_gray_departments": "一车间"})
    ).status_code == 422
    assert (
        await db_client.put(base, json={"push_quiet_start": "25:99"})
    ).status_code == 422


async def test_quiet_hours_round_trip_as_hh_mm(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _clear_settings(db_session)

    res = await db_client.put(
        "/api/v1/safety/settings",
        json={"push_quiet_start": "22:00", "push_quiet_end": "10:30"},
    )

    assert res.status_code == 200, res.text
    values = res.json()["data"]["values"]
    assert (values["push_quiet_start"], values["push_quiet_end"]) == ("22:00", "10:30")
    stored = {
        row.key: row.value
        for row in (await db_session.execute(select(ModuleSetting))).scalars().all()
    }
    assert (stored["push.quiet_start"], stored["push.quiet_end"]) == ("22:00", "10:30")


async def test_settings_are_invisible_without_permission(
    db_client: AsyncClient, no_safety_permissions: Iterator[None]
) -> None:
    assert (await db_client.get("/api/v1/safety/settings")).status_code == 403


async def test_read_permission_cannot_write_settings(
    db_client: AsyncClient, read_only_permissions: Iterator[None]
) -> None:
    assert (await db_client.get("/api/v1/safety/settings")).status_code == 200
    assert (
        await db_client.put("/api/v1/safety/settings", json={"push_enabled": True})
    ).status_code == 403


# ── 签字设置（M4）──


async def test_sign_settings_round_trip(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _clear_settings(db_session)

    res = await db_client.put(
        "/api/v1/safety/settings",
        json={
            "sign_typed_stroke_threshold": 6.5,
            "sign_typed_uncertain_band": 1.2,
            "sign_max_returns": 5,
        },
    )

    assert res.status_code == 200, res.text
    values = res.json()["data"]["values"]
    assert (
        values["sign_typed_stroke_threshold"],
        values["sign_typed_uncertain_band"],
        values["sign_max_returns"],
    ) == (6.5, 1.2, 5)
    logs = await _logs(db_session)
    # 同一事务里时间戳可能同刻度，落库顺序不保证：按集合比较「每键一条」
    assert sorted(_tuples(logs)) == sorted([
        ("sign.typed_stroke_threshold", None, "6.5"),
        ("sign.typed_uncertain_band", None, "1.2"),
        ("sign.max_returns", None, "5"),
    ])


async def test_sign_settings_reject_out_of_range(
    db_client: AsyncClient,
) -> None:
    base = "/api/v1/safety/settings"
    assert (
        await db_client.put(base, json={"sign_typed_stroke_threshold": 0.5})
    ).status_code == 422
    assert (
        await db_client.put(base, json={"sign_typed_uncertain_band": -1})
    ).status_code == 422
    assert (
        await db_client.put(base, json={"sign_max_returns": 0})
    ).status_code == 422


async def test_followup_keys_round_trip_and_bounds(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    """跟进（M5）新键：时刻/天数/小时都能读写；范围外 422；只读键不可写。"""
    await _clear_settings(db_session)
    base = "/api/v1/safety/settings"

    res = await db_client.put(
        base,
        json={
            "followup_daily_time": "08:30",
            "followup_repeat_days": 5,
            "followup_task_days": 3,
            "followup_exam_hours": 24,
        },
    )
    assert res.status_code == 200, res.text
    values = res.json()["data"]["values"]
    assert values["followup_daily_time"] == "08:30"
    assert values["followup_repeat_days"] == 5
    assert values["followup_task_days"] == 3
    assert values["followup_exam_hours"] == 24

    assert (
        await db_client.put(base, json={"followup_repeat_days": 200})
    ).status_code == 422
    assert (
        await db_client.put(base, json={"followup_task_days": 0})
    ).status_code == 422

    # 只读键：不在可写清单里，传了也不生效
    res = await db_client.put(base, json={"followup_last_run_date": "hack"})
    assert res.status_code == 422
    assert (
        await db_client.get(base)
    ).json()["data"]["values"]["followup_last_run_date"] == ""
