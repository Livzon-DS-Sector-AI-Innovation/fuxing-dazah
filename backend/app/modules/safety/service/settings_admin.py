"""模块设置的读取与维护。

对外是类型化的字段（扁平命名），落库是 safety.module_settings 的键值文本。
只写有变化的键，每个变化的键经 record_change 留一条变更记录。
"""

from __future__ import annotations

import json
from datetime import date
from datetime import time as dtime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.schemas import SafetySettingsIn, SafetySettingsOut
from app.modules.safety.service.change_log import (
    CONFIG_MAINTENANCE_REASON,
    ENTITY_MODULE_SETTING,
    Operator,
    record_change,
)
from app.modules.safety.service.config import (
    BITABLE_FIELD_ID_KEYS,
    BITABLE_TABLE_KEYS,
    KEY_ACCESS_SETUP_ERROR,
    KEY_BITABLE_APP_TOKEN,
    KEY_COMPANY_TRAINER,
    KEY_CORRECTION_RECIPIENT,
    KEY_DEFAULT_OFFICER,
    KEY_EMPLOYEE_ROLE_ID,
    KEY_ENABLED_DATE,
    KEY_GRAY_DEPARTMENTS,
    KEY_PASS_SCORE,
    KEY_PASS_SCORE_VERSION,
    KEY_PUSH_ENABLED,
    KEY_QUIET_END,
    KEY_QUIET_START,
    KEY_REMIND_DAYS,
    SETTING_DESCRIPTIONS,
    SafetySettings,
    load_settings,
)

#: 对外字段名 → 存储键
FIELD_KEYS: dict[str, str] = {
    "archive_enabled_date": KEY_ENABLED_DATE,
    "archive_gray_departments": KEY_GRAY_DEPARTMENTS,
    "exam_pass_score": KEY_PASS_SCORE,
    "exam_pass_score_version": KEY_PASS_SCORE_VERSION,
    "followup_remind_days": KEY_REMIND_DAYS,
    "push_enabled": KEY_PUSH_ENABLED,
    "push_quiet_start": KEY_QUIET_START,
    "push_quiet_end": KEY_QUIET_END,
    "trainer_company_name": KEY_COMPANY_TRAINER,
    "default_dept_officer_name": KEY_DEFAULT_OFFICER,
    "correction_recipient_name": KEY_CORRECTION_RECIPIENT,
    "bitable_app_token": KEY_BITABLE_APP_TOKEN,
    "bitable_employee_role_id": KEY_EMPLOYEE_ROLE_ID,
    "bitable_progress_table_id": BITABLE_TABLE_KEYS["progress"],
    "bitable_level_table_id": BITABLE_TABLE_KEYS["level"],
    "bitable_sign_table_id": BITABLE_TABLE_KEYS["sign"],
    "bitable_progress_field_ids": BITABLE_FIELD_ID_KEYS["progress"],
    "bitable_level_field_ids": BITABLE_FIELD_ID_KEYS["level"],
    "bitable_sign_field_ids": BITABLE_FIELD_ID_KEYS["sign"],
}

#: 系统写入、接口只读的设置字段：不能通过更新接口改，只随「当前值」一起读出
READ_ONLY_FIELDS: dict[str, str] = {
    "bitable_access_setup_error": KEY_ACCESS_SETUP_ERROR,
}

#: 每个对外字段的说明，给接口与以后的配置页用
FIELD_DESCRIPTIONS: dict[str, str] = {
    field: SETTING_DESCRIPTIONS[key]
    for field, key in (FIELD_KEYS | READ_ONLY_FIELDS).items()
    if key in SETTING_DESCRIPTIONS
}


def _encode(value: Any) -> str:
    """类型化的值 → 存储文本；None 与空容器按「未配置」存空串。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dtime):
        return value.strftime("%H:%M")
    if isinstance(value, (list, dict)):
        return json_dumps(value)
    return str(value).strip()


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def to_out(settings: SafetySettings) -> SafetySettingsOut:
    tables = settings.bitable_table_ids
    fields = settings.bitable_field_ids
    return SafetySettingsOut(
        archive_enabled_date=settings.enabled_date,
        archive_gray_departments=list(settings.gray_departments),
        exam_pass_score=settings.pass_score,
        exam_pass_score_version=settings.pass_score_version,
        followup_remind_days=settings.remind_days,
        push_enabled=settings.push_enabled,
        push_quiet_start=settings.quiet_start.strftime("%H:%M"),
        push_quiet_end=settings.quiet_end.strftime("%H:%M"),
        trainer_company_name=settings.company_trainer_name,
        default_dept_officer_name=settings.default_dept_officer_name,
        correction_recipient_name=settings.correction_recipient_name,
        bitable_app_token=settings.bitable_app_token,
        bitable_employee_role_id=settings.employee_role_id,
        bitable_access_setup_error=settings.access_setup_error,
        bitable_progress_table_id=tables.get("progress", ""),
        bitable_level_table_id=tables.get("level", ""),
        bitable_sign_table_id=tables.get("sign", ""),
        bitable_progress_field_ids=fields.get("progress", {}),
        bitable_level_field_ids=fields.get("level", {}),
        bitable_sign_field_ids=fields.get("sign", {}),
    )


async def get_settings_view(
    db: AsyncSession,
) -> tuple[SafetySettingsOut, dict[str, str]]:
    """读取当前设置（含默认值兜底）与字段说明。"""
    return to_out(await load_settings(db)), FIELD_DESCRIPTIONS


async def update_settings(
    db: AsyncSession,
    patch: SafetySettingsIn,
    *,
    operator: Operator,
    reason: str = CONFIG_MAINTENANCE_REASON,
) -> SafetySettingsOut:
    """按传入的字段更新：没传的不动，传 null 表示清空；只写有变化的键并逐键留痕。"""
    current = await repository.load_raw_settings(db)
    raw_updates: dict[str, str] = {}
    for field in patch.model_fields_set:
        key = FIELD_KEYS[field]
        raw = _encode(getattr(patch, field))
        if raw != current.get(key, ""):
            raw_updates[key] = raw

    if raw_updates:
        await repository.upsert_raw_settings(db, raw_updates)
        for key, raw in raw_updates.items():
            await record_change(
                db,
                archive_id=None,
                entity=ENTITY_MODULE_SETTING,
                entity_id=key,
                field_name=key,
                old_value=current.get(key),
                new_value=raw,
                operator=operator,
                reason=reason,
            )
    return to_out(await load_settings(db))

