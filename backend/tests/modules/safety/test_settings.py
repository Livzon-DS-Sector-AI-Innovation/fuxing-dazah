"""模块设置（service/config.py）：缺省兜底、保存回读、坏值回退。

设置存 safety.module_settings 键值表；库里没有的键用代码默认值兜底。
"""

from __future__ import annotations

from datetime import date
from datetime import time as dtime

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import ModuleSetting
from app.modules.safety.repository import upsert_raw_settings
from app.modules.safety.service.config import load_settings


async def _clear_settings(db_session: AsyncSession) -> None:
    await db_session.execute(delete(ModuleSetting))


async def test_settings_fall_back_to_defaults_when_never_saved(
    db_session: AsyncSession,
) -> None:
    await _clear_settings(db_session)

    settings = await load_settings(db_session)

    assert settings.enabled_date is None
    assert settings.gray_departments == ()
    assert settings.pass_score == 80
    assert settings.pass_score_version == "2026-12-03"
    assert settings.remind_days == {"company": 3, "department": 5, "team": 10}
    assert settings.push_enabled is False
    # 欢迎卡默认 21:00–次日 09:00 不发
    assert (settings.quiet_start, settings.quiet_end) == (dtime(21, 0), dtime(9, 0))
    assert settings.company_trainer_name == ""
    assert settings.bitable_app_token == ""
    # 三张表的键始终齐全（值待 bootstrap 回写），调用方不必自己记表名
    assert settings.bitable_table_ids == {"progress": "", "level": "", "sign": ""}
    assert settings.bitable_field_ids == {"progress": {}, "level": {}, "sign": {}}
    assert settings.not_ready_reason == "未配置启用日期"
    assert settings.transit_ready is False


async def test_auto_archive_reports_missing_gray_departments(
    db_session: AsyncSession,
) -> None:
    await upsert_raw_settings(
        db_session, {"archive.enabled_date": "2026-12-01"}
    )

    settings = await load_settings(db_session)

    assert settings.enabled_date == date(2026, 12, 1)
    assert settings.not_ready_reason == "未配置灰度部门名单"


async def test_saved_settings_round_trip(db_session: AsyncSession) -> None:
    await upsert_raw_settings(
        db_session,
        {
            "archive.enabled_date": "2026-12-01",
            "archive.gray_departments": '[" 一车间 ", "二车间", "一车间"]',
            "exam.pass_score": "90",
            "exam.pass_score_version": "v2",
            "followup.remind_days": '{"company": 2, "department": 4, "team": 8}',
            "push.enabled": "true",
            "push.quiet_start": "20:30",
            "push.quiet_end": "08:15",
            "trainer.company_name": "许垚鹏",
            "dept_officer.default_name": " 许垚鹏 ",
            "correction.recipient_name": "许康福",
            "bitable.app_token": "bascan",
            "bitable.progress_table_id": "tblp",
            "bitable.level_table_id": "tbll",
            "bitable.sign_table_id": "tbls",
            "bitable.progress_field_ids": '{"档案编号": "fld1"}',
            "bitable.level_field_ids": "{}",
            "bitable.sign_field_ids": '{"签字": "flds"}',
        },
    )

    settings = await load_settings(db_session)

    assert settings.enabled_date == date(2026, 12, 1)
    assert settings.gray_departments == ("一车间", "二车间")
    assert settings.pass_score == 90
    assert settings.pass_score_version == "v2"
    assert settings.remind_days == {"company": 2, "department": 4, "team": 8}
    assert settings.push_enabled is True
    assert (settings.quiet_start, settings.quiet_end) == (dtime(20, 30), dtime(8, 15))
    assert settings.company_trainer_name == "许垚鹏"
    assert settings.default_dept_officer_name == "许垚鹏"
    assert settings.correction_recipient_name == "许康福"
    assert settings.bitable_app_token == "bascan"
    assert settings.bitable_table_ids == {
        "progress": "tblp",
        "level": "tbll",
        "sign": "tbls",
    }
    assert settings.bitable_field_ids == {
        "progress": {"档案编号": "fld1"},
        "level": {},
        "sign": {"签字": "flds"},
    }
    assert settings.not_ready_reason is None
    assert settings.transit_ready is True


async def test_corrupt_stored_values_fall_back_to_defaults(
    db_session: AsyncSession,
) -> None:
    await upsert_raw_settings(
        db_session,
        {
            "archive.enabled_date": "不是日期",
            "archive.gray_departments": "不是JSON",
            "exam.pass_score": "abc",
            "followup.remind_days": "[1, 2]",
            "push.quiet_start": "晚上九点",
        },
    )

    settings = await load_settings(db_session)

    assert settings.enabled_date is None
    assert settings.gray_departments == ()
    assert settings.pass_score == 80
    assert settings.remind_days == {"company": 3, "department": 5, "team": 10}
    assert settings.quiet_start == dtime(21, 0)
