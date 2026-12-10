"""模块设置的读取与维护。

对外是类型化的字段（扁平命名），落库是 safety.module_settings 的键值文本。
只写有变化的键，每个变化的键经 record_change 留一条变更记录。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date
from datetime import time as dtime
from typing import Any

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.schemas import ExamPaperOut, SafetySettingsIn, SafetySettingsOut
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
    KEY_CORRECTION_RECIPIENT_NO,
    KEY_CORRECTION_RECIPIENT_WARNING,
    KEY_DEFAULT_OFFICER,
    KEY_EMPLOYEE_ROLE_ID,
    KEY_ENABLED_DATE,
    KEY_EXAM_CHECK_WARNING,
    KEY_EXAM_COMPANY_ENABLED,
    KEY_EXAM_COMPANY_PAPER,
    KEY_EXAM_DEPARTMENT_ENABLED,
    KEY_EXAM_DEPARTMENT_PAPER,
    KEY_EXAM_LAST_SCORE_FETCH_ERROR_AT,
    KEY_EXAM_RETAKE_COOLDOWN_HOURS,
    KEY_EXAM_RETAKE_LIMIT,
    KEY_EXAM_TEAM_ENABLED,
    KEY_EXAM_TEAM_PAPER,
    KEY_FOLLOWUP_COMPLETE_DAYS,
    KEY_FOLLOWUP_DAILY_TIME,
    KEY_FOLLOWUP_EXAM_HOURS,
    KEY_FOLLOWUP_LAST_RUN_DATE,
    KEY_FOLLOWUP_NO_EXAM_DAYS,
    KEY_FOLLOWUP_REPEAT_DAYS,
    KEY_FOLLOWUP_SCORE_ERROR_HOURS,
    KEY_FOLLOWUP_SIGN_HOURS,
    KEY_FOLLOWUP_TASK_DAYS,
    KEY_FOLLOWUP_TEAM_CONFIRM_DAYS,
    KEY_FOLLOWUP_UNREACHED_DAYS,
    KEY_FOLLOWUP_WORK_CERT_HOURS,
    KEY_GRAY_DEPARTMENTS,
    KEY_PASS_SCORE,
    KEY_PASS_SCORE_VERSION,
    KEY_PUSH_ENABLED,
    KEY_QUIET_END,
    KEY_QUIET_START,
    KEY_REMIND_DAYS,
    KEY_SIGN_MAX_RETURNS,
    KEY_SIGN_TYPED_THRESHOLD,
    KEY_SIGN_TYPED_UNCERTAIN_BAND,
    KEY_SIGNER_ROLE_ID,
    SETTING_DESCRIPTIONS,
    SafetySettings,
    load_settings,
    settings_from_kv,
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
    "correction_recipient_employee_no": KEY_CORRECTION_RECIPIENT_NO,
    "bitable_app_token": KEY_BITABLE_APP_TOKEN,
    "bitable_employee_role_id": KEY_EMPLOYEE_ROLE_ID,
    "bitable_progress_table_id": BITABLE_TABLE_KEYS["progress"],
    "bitable_level_table_id": BITABLE_TABLE_KEYS["level"],
    "bitable_sign_table_id": BITABLE_TABLE_KEYS["sign"],
    "bitable_progress_field_ids": BITABLE_FIELD_ID_KEYS["progress"],
    "bitable_level_field_ids": BITABLE_FIELD_ID_KEYS["level"],
    "bitable_sign_field_ids": BITABLE_FIELD_ID_KEYS["sign"],
    "exam_company_enabled": KEY_EXAM_COMPANY_ENABLED,
    "exam_department_enabled": KEY_EXAM_DEPARTMENT_ENABLED,
    "exam_team_enabled": KEY_EXAM_TEAM_ENABLED,
    "exam_company_paper": KEY_EXAM_COMPANY_PAPER,
    "exam_department_paper": KEY_EXAM_DEPARTMENT_PAPER,
    "exam_team_paper": KEY_EXAM_TEAM_PAPER,
    "exam_retake_limit": KEY_EXAM_RETAKE_LIMIT,
    "exam_retake_cooldown_hours": KEY_EXAM_RETAKE_COOLDOWN_HOURS,
    "bitable_signer_role_id": KEY_SIGNER_ROLE_ID,
    "sign_typed_stroke_threshold": KEY_SIGN_TYPED_THRESHOLD,
    "sign_typed_uncertain_band": KEY_SIGN_TYPED_UNCERTAIN_BAND,
    "sign_max_returns": KEY_SIGN_MAX_RETURNS,
    "followup_daily_time": KEY_FOLLOWUP_DAILY_TIME,
    "followup_repeat_days": KEY_FOLLOWUP_REPEAT_DAYS,
    "followup_unreached_days": KEY_FOLLOWUP_UNREACHED_DAYS,
    "followup_team_confirm_days": KEY_FOLLOWUP_TEAM_CONFIRM_DAYS,
    "followup_task_days": KEY_FOLLOWUP_TASK_DAYS,
    "followup_complete_days": KEY_FOLLOWUP_COMPLETE_DAYS,
    "followup_exam_hours": KEY_FOLLOWUP_EXAM_HOURS,
    "followup_no_exam_days": KEY_FOLLOWUP_NO_EXAM_DAYS,
    "followup_score_error_hours": KEY_FOLLOWUP_SCORE_ERROR_HOURS,
    "followup_sign_hours": KEY_FOLLOWUP_SIGN_HOURS,
    "followup_work_cert_hours": KEY_FOLLOWUP_WORK_CERT_HOURS,
}

#: 系统写入、接口只读的设置字段：不能通过更新接口改，只随「当前值」一起读出
READ_ONLY_FIELDS: dict[str, str] = {
    "bitable_access_setup_error": KEY_ACCESS_SETUP_ERROR,
    "exam_check_warning": KEY_EXAM_CHECK_WARNING,
    "correction_recipient_warning": KEY_CORRECTION_RECIPIENT_WARNING,
    "followup_last_run_date": KEY_FOLLOWUP_LAST_RUN_DATE,
    "exam_last_score_fetch_error_at": KEY_EXAM_LAST_SCORE_FETCH_ERROR_AT,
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
    if isinstance(value, BaseModel):
        return json_dumps(value.model_dump(mode="json"))
    if isinstance(value, (list, dict)):
        return json_dumps(value)
    return str(value).strip()


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def plan_updates(patch: SafetySettingsIn, current_raw: Mapping[str, str]) -> dict[str, str]:
    """按传入字段算出要写的存储键值：没传的不动，传 null 表示清空，没变化的不写。

    纯函数：只算不写。设置接口先拿它预演（考试配置要先核对问卷星再落库），再交给
    update_settings 落库。
    """
    updates: dict[str, str] = {}
    for field in patch.model_fields_set:
        key = FIELD_KEYS[field]
        raw = _encode(getattr(patch, field))
        if raw != current_raw.get(key, ""):
            updates[key] = raw
    return updates


def project_settings(
    current_raw: Mapping[str, str], updates: Mapping[str, str]
) -> SafetySettings:
    """预演落库后的类型化设置（纯函数），供写库前的校验使用。"""
    return settings_from_kv({**current_raw, **updates})


def _paper_out(paper: Any) -> ExamPaperOut | None:
    return (
        ExamPaperOut(
            vid=paper.vid,
            url=paper.url,
            title=paper.title,
            question_count=paper.question_count,
            total_score=paper.total_score,
        )
        if paper is not None
        else None
    )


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
        correction_recipient_employee_no=settings.correction_recipient_employee_no,
        correction_recipient_warning=settings.correction_recipient_warning,
        bitable_app_token=settings.bitable_app_token,
        bitable_employee_role_id=settings.employee_role_id,
        bitable_access_setup_error=settings.access_setup_error,
        bitable_progress_table_id=tables.get("progress", ""),
        bitable_level_table_id=tables.get("level", ""),
        bitable_sign_table_id=tables.get("sign", ""),
        bitable_progress_field_ids=fields.get("progress", {}),
        bitable_level_field_ids=fields.get("level", {}),
        bitable_sign_field_ids=fields.get("sign", {}),
        exam_company_enabled=settings.exam_company_enabled,
        exam_department_enabled=settings.exam_department_enabled,
        exam_team_enabled=settings.exam_team_enabled,
        exam_company_paper=_paper_out(settings.exam_company_paper),
        exam_department_paper=_paper_out(settings.exam_department_paper),
        exam_team_paper=_paper_out(settings.exam_team_paper),
        exam_retake_limit=settings.exam_retake_limit,
        exam_retake_cooldown_hours=settings.exam_retake_cooldown_hours,
        exam_check_warning=settings.exam_check_warning,
        bitable_signer_role_id=settings.signer_role_id,
        sign_typed_stroke_threshold=settings.typed_stroke_threshold,
        sign_typed_uncertain_band=settings.typed_uncertain_band,
        sign_max_returns=settings.sign_max_returns,
        followup_daily_time=settings.followup_daily_time.strftime("%H:%M"),
        followup_repeat_days=settings.followup_repeat_days,
        followup_unreached_days=settings.followup_unreached_days,
        followup_team_confirm_days=settings.followup_team_confirm_days,
        followup_task_days=settings.followup_task_days,
        followup_complete_days=settings.followup_complete_days,
        followup_exam_hours=settings.followup_exam_hours,
        followup_no_exam_days=settings.followup_no_exam_days,
        followup_score_error_hours=settings.followup_score_error_hours,
        followup_sign_hours=settings.followup_sign_hours,
        followup_work_cert_hours=settings.followup_work_cert_hours,
        followup_last_run_date=settings.followup_last_run_date,
        exam_last_score_fetch_error_at=settings.score_fetch_error_at,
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
    """按传入的字段更新：没传的不动，传 null 表示清空；只写有变化的键并逐键留痕。

    写库前的校验（如考试配置核对问卷星）由调用方先做：plan_updates 算变更、
    project_settings 预演，通过后才进这里。
    """
    current = await repository.load_raw_settings(db)
    raw_updates = plan_updates(patch, current)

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



async def update_settings_checked(
    db: AsyncSession,
    patch: SafetySettingsIn,
    *,
    operator: Operator,
    reason: str = CONFIG_MAINTENANCE_REASON,
) -> SafetySettingsOut:
    """更新设置；考试相关字段先预演并核对问卷星，通过才落库。

    核对对不上 → 400（写库之前抛，什么都不留）；问卷星够不着 → 不拦保存，
    把「未核对」提示写进只读键随本次保存一起可见。
    """
    from app.modules.safety.service import (
        exam_config,  # 局部：设置模块只取考试模块的核对入口
    )

    check_warning: str | None = None  # None＝这次没动考试字段，不用写核对提示
    if patch.model_fields_set & exam_config.EXAM_SETTING_FIELDS:
        current_raw = await repository.load_raw_settings(db)
        settings_after = project_settings(current_raw, plan_updates(patch, current_raw))
        check_warning = await exam_config.check_exam_config(
            settings=settings_after, client=exam_config.open_wjx_client()
        )
    values = await update_settings(db, patch, operator=operator, reason=reason)
    if check_warning is not None:
        await repository.upsert_raw_settings(
            db, {KEY_EXAM_CHECK_WARNING: check_warning}
        )
        values = to_out(await load_settings(db))
    return values
