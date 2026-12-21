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
    KEY_FOLLOWUP_LEARN_DAYS,
    KEY_FOLLOWUP_NO_EXAM_DAYS,
    KEY_FOLLOWUP_REPEAT_DAYS,
    KEY_FOLLOWUP_SCORE_ERROR_HOURS,
    KEY_FOLLOWUP_SIGN_HOURS,
    KEY_FOLLOWUP_TASK_DAYS,
    KEY_FOLLOWUP_TEAM_CONFIRM_DAYS,
    KEY_FOLLOWUP_UNREACHED_DAYS,
    KEY_FOLLOWUP_WORK_CERT_HOURS,
    KEY_FREEZE_DAILY_TIME,
    KEY_FREEZE_ENABLED,
    KEY_FREEZE_LAST_RUN_DATE,
    KEY_FREEZE_TSA_URL,
    KEY_GRAY_DEPARTMENTS,
    KEY_LEARN_ASSIGN_DEADLINE_DAYS,
    KEY_LEARN_AUTO_ASSIGN_BY_LEVEL,
    KEY_LEARN_CHALLENGE_INTERVAL_MINUTES,
    KEY_LEARN_CHALLENGE_TIMEOUT_SECONDS,
    KEY_LEARN_DAILY_HOUR_CAP,
    KEY_LEARN_ENROLL_ID_CHECK,
    KEY_LEARN_FACE_INTERVAL_MINUTES,
    KEY_LEARN_FACE_LIVENESS,
    KEY_LEARN_FACE_MODE,
    KEY_LEARN_FACE_THRESHOLD,
    KEY_LEARN_FACE_WARNING,
    KEY_LEARN_GATE_REQUIRED,
    KEY_LEARN_MAX_UPLOAD_MB,
    KEY_LEARN_SNAPSHOT_RETENTION_DAYS,
    KEY_PASS_SCORE,
    KEY_PASS_SCORE_VERSION,
    KEY_PUSH_ENABLED,
    KEY_QUIET_END,
    KEY_QUIET_START,
    KEY_REMIND_DAYS,
    KEY_RESP_AUTO_ANNUAL_DATE,
    KEY_RESP_AUTO_ANNUAL_ENABLED,
    KEY_RESP_AUTO_ENROLL_NEW,
    KEY_RESP_BASE_APP_TOKEN,
    KEY_RESP_ENABLED,
    KEY_RESP_JUDGE_THRESHOLD,
    KEY_RESP_REMINDER_ENABLED,
    KEY_RESP_REMINDER_LAST_RUN_DATE,
    KEY_RESP_REMINDER_WEEKDAY,
    KEY_RESP_SIGNER_ROLE_ID,
    KEY_RESP_TABLE_ID,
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
    "bitable_person_table_id": BITABLE_TABLE_KEYS["person"],
    "bitable_person_field_ids": BITABLE_FIELD_ID_KEYS["person"],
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
    "sign_freeze_enabled": KEY_FREEZE_ENABLED,
    "sign_freeze_tsa_url": KEY_FREEZE_TSA_URL,
    "sign_freeze_daily_time": KEY_FREEZE_DAILY_TIME,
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
    "learn_daily_hour_cap": KEY_LEARN_DAILY_HOUR_CAP,
    "learn_challenge_interval_minutes": KEY_LEARN_CHALLENGE_INTERVAL_MINUTES,
    "learn_challenge_timeout_seconds": KEY_LEARN_CHALLENGE_TIMEOUT_SECONDS,
    "learn_max_upload_mb": KEY_LEARN_MAX_UPLOAD_MB,
    "learn_assign_deadline_days": KEY_LEARN_ASSIGN_DEADLINE_DAYS,
    "learn_auto_assign_by_level": KEY_LEARN_AUTO_ASSIGN_BY_LEVEL,
    "learn_gate_required": KEY_LEARN_GATE_REQUIRED,
    "followup_learn_days": KEY_FOLLOWUP_LEARN_DAYS,
    "learn_face_mode": KEY_LEARN_FACE_MODE,
    "learn_face_interval_minutes": KEY_LEARN_FACE_INTERVAL_MINUTES,
    "learn_face_liveness": KEY_LEARN_FACE_LIVENESS,
    "learn_face_threshold": KEY_LEARN_FACE_THRESHOLD,
    "learn_snapshot_retention_days": KEY_LEARN_SNAPSHOT_RETENTION_DAYS,
    "learn_enroll_id_check": KEY_LEARN_ENROLL_ID_CHECK,
    "resp_enabled": KEY_RESP_ENABLED,
    "resp_auto_enroll_new": KEY_RESP_AUTO_ENROLL_NEW,
    "resp_reminder_enabled": KEY_RESP_REMINDER_ENABLED,
    "resp_reminder_weekday": KEY_RESP_REMINDER_WEEKDAY,
    "resp_auto_annual_enabled": KEY_RESP_AUTO_ANNUAL_ENABLED,
    "resp_auto_annual_date": KEY_RESP_AUTO_ANNUAL_DATE,
    "resp_judge_threshold": KEY_RESP_JUDGE_THRESHOLD,
}

#: 系统写入、接口只读的设置字段：不能通过更新接口改，只随「当前值」一起读出
READ_ONLY_FIELDS: dict[str, str] = {
    "bitable_access_setup_error": KEY_ACCESS_SETUP_ERROR,
    "exam_check_warning": KEY_EXAM_CHECK_WARNING,
    "correction_recipient_warning": KEY_CORRECTION_RECIPIENT_WARNING,
    "followup_last_run_date": KEY_FOLLOWUP_LAST_RUN_DATE,
    "exam_last_score_fetch_error_at": KEY_EXAM_LAST_SCORE_FETCH_ERROR_AT,
    "learn_face_warning": KEY_LEARN_FACE_WARNING,
    "freeze_last_run_date": KEY_FREEZE_LAST_RUN_DATE,
    "resp_base_app_token": KEY_RESP_BASE_APP_TOKEN,
    "resp_table_id": KEY_RESP_TABLE_ID,
    "resp_signer_role_id": KEY_RESP_SIGNER_ROLE_ID,
    "resp_reminder_last_run_date": KEY_RESP_REMINDER_LAST_RUN_DATE,
}

#: 每个对外字段的说明，给接口与以后的配置页用
FIELD_DESCRIPTIONS: dict[str, str] = {
    field: SETTING_DESCRIPTIONS[key]
    for field, key in (FIELD_KEYS | READ_ONLY_FIELDS).items()
    if key in SETTING_DESCRIPTIONS
}

# ── 设置 meta（L4 设置页按它渲染分组表单；结构照 spec-L1.md）──

#: 对外字段 → 中文名
FIELD_LABELS: dict[str, str] = {
    "archive_enabled_date": "启用日期",
    "archive_gray_departments": "灰度部门名单",
    "push_enabled": "飞书推送开关",
    "push_quiet_start": "静默时段开始",
    "push_quiet_end": "静默时段结束",
    "trainer_company_name": "公司级培训师",
    "default_dept_officer_name": "默认分管安全员",
    "correction_recipient_name": "待补正卡收件人",
    "correction_recipient_employee_no": "待补正卡收件人工号",
    "correction_recipient_warning": "收件人解析提示",
    "bitable_app_token": "中转表 Base 地址",
    "bitable_employee_role_id": "「员工」角色 id",
    "bitable_person_table_id": "人员档案表 table_id",
    "bitable_person_field_ids": "人员档案表字段映射",
    "bitable_signer_role_id": "「签字人」角色 id",
    "bitable_access_setup_error": "权限初始化出错提示",
    "exam_pass_score": "考试合格线",
    "exam_pass_score_version": "合格线版本",
    "exam_company_enabled": "公司级考试开关",
    "exam_department_enabled": "部门级考试开关",
    "exam_team_enabled": "班组级考试开关",
    "exam_company_paper": "公司级试卷配置",
    "exam_department_paper": "部门级试卷配置",
    "exam_team_paper": "班组级试卷配置",
    "exam_retake_limit": "补考次数上限",
    "exam_retake_cooldown_hours": "补考冷却时长",
    "exam_check_warning": "试卷核对提示",
    "exam_last_score_fetch_error_at": "取分出错时刻",
    "sign_typed_stroke_threshold": "输入签字判定阈值",
    "sign_typed_uncertain_band": "判定不确定带宽",
    "sign_max_returns": "签字连续退回上限",
    "sign_freeze_enabled": "归档固化开关",
    "sign_freeze_tsa_url": "时间戳服务地址",
    "sign_freeze_daily_time": "每日锚定时刻",
    "freeze_last_run_date": "锚定最近跑的日期",
    "followup_remind_days": "各级催办天数",
    "followup_daily_time": "每日跟进时刻",
    "followup_repeat_days": "催办重复间隔",
    "followup_unreached_days": "触达失败提醒",
    "followup_team_confirm_days": "班组确认催办",
    "followup_task_days": "培训时间确认催办",
    "followup_complete_days": "培训完成催办",
    "followup_exam_hours": "考试取分催办",
    "followup_no_exam_days": "未考试提醒",
    "followup_score_error_hours": "取分异常提醒",
    "followup_sign_hours": "签字催办",
    "followup_work_cert_hours": "上岗证催办",
    "followup_last_run_date": "跟进轮最近跑的日期",
    "learn_daily_hour_cap": "单日计入上限",
    "learn_challenge_interval_minutes": "点按验证间隔",
    "learn_challenge_timeout_seconds": "验证等待时限",
    "learn_max_upload_mb": "媒体大小上限",
    "learn_assign_deadline_days": "指派默认期限",
    "learn_auto_assign_by_level": "自动指派",
    "learn_gate_required": "必修课推卷门槛",
    "learn_face_mode": "人脸核验模式",
    "learn_face_interval_minutes": "人脸核验间隔",
    "learn_face_liveness": "人脸静态活体",
    "learn_face_threshold": "人脸相似度阈值",
    "learn_snapshot_retention_days": "抓拍留存天数",
    "learn_enroll_id_check": "底照身份证核验",
    "learn_face_warning": "人脸服务异常提示",
    "followup_learn_days": "线上必修课催办",
    "resp_enabled": "责任书签发开关",
    "resp_base_app_token": "责任书 Base 地址",
    "resp_table_id": "责任书签字表 table_id",
    "resp_signer_role_id": "「责任书签字人」角色 id",
    "resp_auto_enroll_new": "入职自动补签",
    "resp_reminder_enabled": "每周自动催办",
    "resp_reminder_weekday": "每周催办日",
    "resp_auto_annual_enabled": "年度自动发起",
    "resp_auto_annual_date": "年度发起日期",
    "resp_judge_threshold": "输入签字判定阈值",
    "resp_reminder_last_run_date": "每周催办最近跑的日期",
}

#: 对外字段 → 类型（settings 页的控件形态；json=结构化文本，enum=下拉）
FIELD_TYPES: dict[str, str] = {
    "archive_enabled_date": "date",
    "archive_gray_departments": "json",
    "push_enabled": "bool",
    "push_quiet_start": "time",
    "push_quiet_end": "time",
    "trainer_company_name": "string",
    "default_dept_officer_name": "string",
    "correction_recipient_name": "string",
    "correction_recipient_employee_no": "string",
    "correction_recipient_warning": "string",
    "bitable_app_token": "string",
    "bitable_employee_role_id": "string",
    "bitable_person_table_id": "string",
    "bitable_person_field_ids": "json",
    "bitable_signer_role_id": "string",
    "bitable_access_setup_error": "string",
    "exam_pass_score": "int",
    "exam_pass_score_version": "string",
    "exam_company_enabled": "bool",
    "exam_department_enabled": "bool",
    "exam_team_enabled": "bool",
    "exam_company_paper": "json",
    "exam_department_paper": "json",
    "exam_team_paper": "json",
    "exam_retake_limit": "int",
    "exam_retake_cooldown_hours": "int",
    "exam_check_warning": "string",
    "exam_last_score_fetch_error_at": "string",
    "sign_typed_stroke_threshold": "float",
    "sign_typed_uncertain_band": "float",
    "sign_max_returns": "int",
    "sign_freeze_enabled": "bool",
    "sign_freeze_tsa_url": "string",
    "sign_freeze_daily_time": "time",
    "freeze_last_run_date": "string",
    "followup_remind_days": "json",
    "followup_daily_time": "time",
    "followup_repeat_days": "int",
    "followup_unreached_days": "int",
    "followup_team_confirm_days": "int",
    "followup_task_days": "int",
    "followup_complete_days": "int",
    "followup_exam_hours": "int",
    "followup_no_exam_days": "int",
    "followup_score_error_hours": "int",
    "followup_sign_hours": "int",
    "followup_work_cert_hours": "int",
    "followup_last_run_date": "string",
    "learn_daily_hour_cap": "int",
    "learn_challenge_interval_minutes": "int",
    "learn_challenge_timeout_seconds": "int",
    "learn_max_upload_mb": "int",
    "learn_assign_deadline_days": "int",
    "learn_auto_assign_by_level": "bool",
    "learn_gate_required": "bool",
    "learn_face_mode": "enum",
    "learn_face_interval_minutes": "int",
    "learn_face_liveness": "bool",
    "learn_face_threshold": "int",
    "learn_snapshot_retention_days": "int",
    "learn_enroll_id_check": "bool",
    "learn_face_warning": "string",
    "followup_learn_days": "int",
    "resp_enabled": "bool",
    "resp_auto_enroll_new": "bool",
    "resp_reminder_enabled": "bool",
    "resp_reminder_weekday": "int",
    "resp_auto_annual_enabled": "bool",
    "resp_auto_annual_date": "string",
    "resp_judge_threshold": "float",
    "resp_base_app_token": "string",
    "resp_table_id": "string",
    "resp_signer_role_id": "string",
    "resp_reminder_last_run_date": "string",
}

#: 对外字段 → 设置页分组（建档/考试/签字/跟进/在线学习）
FIELD_GROUPS: dict[str, str] = {
    "archive_enabled_date": "archive",
    "archive_gray_departments": "archive",
    "push_enabled": "archive",
    "push_quiet_start": "archive",
    "push_quiet_end": "archive",
    "trainer_company_name": "archive",
    "default_dept_officer_name": "archive",
    "correction_recipient_name": "archive",
    "correction_recipient_employee_no": "archive",
    "correction_recipient_warning": "archive",
    "bitable_app_token": "archive",
    "bitable_employee_role_id": "archive",
    "bitable_person_table_id": "archive",
    "bitable_person_field_ids": "archive",
    "bitable_signer_role_id": "archive",
    "bitable_access_setup_error": "archive",
    "exam_pass_score": "exam",
    "exam_pass_score_version": "exam",
    "exam_company_enabled": "exam",
    "exam_department_enabled": "exam",
    "exam_team_enabled": "exam",
    "exam_company_paper": "exam",
    "exam_department_paper": "exam",
    "exam_team_paper": "exam",
    "exam_retake_limit": "exam",
    "exam_retake_cooldown_hours": "exam",
    "exam_check_warning": "exam",
    "exam_last_score_fetch_error_at": "exam",
    "sign_typed_stroke_threshold": "sign",
    "sign_typed_uncertain_band": "sign",
    "sign_max_returns": "sign",
    "sign_freeze_enabled": "sign",
    "sign_freeze_tsa_url": "sign",
    "sign_freeze_daily_time": "sign",
    "freeze_last_run_date": "sign",
    "followup_remind_days": "followup",
    "followup_daily_time": "followup",
    "followup_repeat_days": "followup",
    "followup_unreached_days": "followup",
    "followup_team_confirm_days": "followup",
    "followup_task_days": "followup",
    "followup_complete_days": "followup",
    "followup_exam_hours": "followup",
    "followup_no_exam_days": "followup",
    "followup_score_error_hours": "followup",
    "followup_sign_hours": "followup",
    "followup_work_cert_hours": "followup",
    "followup_last_run_date": "followup",
    "learn_daily_hour_cap": "learn",
    "learn_challenge_interval_minutes": "learn",
    "learn_challenge_timeout_seconds": "learn",
    "learn_max_upload_mb": "learn",
    "learn_assign_deadline_days": "learn",
    "learn_auto_assign_by_level": "learn",
    "learn_gate_required": "learn",
    "learn_face_mode": "learn",
    "learn_face_interval_minutes": "learn",
    "learn_face_liveness": "learn",
    "learn_face_threshold": "learn",
    "learn_snapshot_retention_days": "learn",
    "learn_enroll_id_check": "learn",
    "learn_face_warning": "learn",
    "followup_learn_days": "followup",
    "resp_enabled": "resp",
    "resp_auto_enroll_new": "resp",
    "resp_reminder_enabled": "resp",
    "resp_reminder_weekday": "resp",
    "resp_auto_annual_enabled": "resp",
    "resp_auto_annual_date": "resp",
    "resp_judge_threshold": "resp",
    "resp_base_app_token": "resp",
    "resp_table_id": "resp",
    "resp_signer_role_id": "resp",
    "resp_reminder_last_run_date": "resp",
}

#: 数值字段的可选 min/max 与单位（meta 里只在有值时输出）
_FIELD_BOUNDS: dict[str, tuple[int | float, int | float]] = {
    "exam_pass_score": (0, 100),
    "exam_retake_limit": (0, 10),
    "exam_retake_cooldown_hours": (1, 720),
    "sign_typed_stroke_threshold": (1.0, 20.0),
    "sign_typed_uncertain_band": (0.0, 10.0),
    "sign_max_returns": (1, 10),
    "followup_repeat_days": (0, 90),
    "followup_unreached_days": (1, 90),
    "followup_team_confirm_days": (1, 90),
    "followup_task_days": (1, 90),
    "followup_complete_days": (1, 90),
    "followup_exam_hours": (1, 720),
    "followup_no_exam_days": (1, 90),
    "followup_score_error_hours": (1, 720),
    "followup_sign_hours": (1, 720),
    "followup_work_cert_hours": (1, 720),
    "followup_learn_days": (1, 90),
    "learn_daily_hour_cap": (1, 24),
    "learn_challenge_interval_minutes": (2, 60),
    "learn_challenge_timeout_seconds": (30, 300),
    "learn_max_upload_mb": (50, 2048),
    "learn_assign_deadline_days": (1, 180),
    "learn_face_interval_minutes": (10, 240),
    "learn_face_threshold": (50, 95),
    "learn_snapshot_retention_days": (0, 3650),
    "resp_reminder_weekday": (1, 7),
    "resp_judge_threshold": (1.0, 20.0),
}

_FIELD_UNITS: dict[str, str] = {
    "exam_pass_score": "分",
    "exam_retake_cooldown_hours": "小时",
    "sign_typed_stroke_threshold": "像素",
    "sign_typed_uncertain_band": "像素",
    "followup_repeat_days": "天",
    "followup_unreached_days": "天",
    "followup_team_confirm_days": "天",
    "followup_task_days": "天",
    "followup_complete_days": "天",
    "followup_exam_hours": "小时",
    "followup_no_exam_days": "天",
    "followup_score_error_hours": "小时",
    "followup_sign_hours": "小时",
    "followup_work_cert_hours": "小时",
    "followup_learn_days": "天",
    "learn_daily_hour_cap": "小时",
    "learn_challenge_interval_minutes": "分钟",
    "learn_challenge_timeout_seconds": "秒",
    "learn_max_upload_mb": "MB",
    "learn_assign_deadline_days": "天",
    "learn_face_interval_minutes": "分钟",
    "learn_face_threshold": "%",
    "learn_snapshot_retention_days": "天",
}

_FIELD_ENUM_OPTIONS: dict[str, list[str]] = {
    "learn_face_mode": ["required", "optional", "off"],
}


def build_settings_meta() -> dict[str, dict[str, Any]]:
    """每个设置字段的 meta（L4 设置页渲染用）：字段名、存储键、中文名、说明、类型、分组、默认值、范围、单位、枚举选项、是否只读。

    纯代码生成：默认值取「空库读出」的 to_out 结果，与实际默认值天然一致。
    """
    defaults = to_out(SafetySettings()).model_dump(mode="json")
    meta: dict[str, dict[str, Any]] = {}
    for field, key in (FIELD_KEYS | READ_ONLY_FIELDS).items():
        entry: dict[str, Any] = {
            "field": field,
            "key": key,
            "label": FIELD_LABELS[field],
            "description": SETTING_DESCRIPTIONS.get(key, ""),
            "type": FIELD_TYPES[field],
            "group": FIELD_GROUPS[field],
            "default": defaults[field],
            "read_only": field in READ_ONLY_FIELDS,
        }
        if field in _FIELD_BOUNDS:
            low, high = _FIELD_BOUNDS[field]
            entry["min"] = low
            entry["max"] = high
        if field in _FIELD_UNITS:
            entry["unit"] = _FIELD_UNITS[field]
        if field in _FIELD_ENUM_OPTIONS:
            entry["options"] = _FIELD_ENUM_OPTIONS[field]
        meta[field] = entry
    return meta


async def runtime_status(db: AsyncSession, values: SafetySettingsOut) -> dict[str, Any]:
    """设置页顶部状态带的只读运行状态（L4-06）：不在可改字段里，接口附带给。

    - ``face_credentials_configured``：腾讯云人脸核验凭证是否已配置；
    - ``transcoder_ready``：ffmpeg/ffprobe 是否就绪（视频转码能不能跑）；
    - ``active_learners``：有未完成学习任务的去重人数（费用估算默认值）；
    - ``face_warning``：与 values 同源的降级提示（前端直接拿它变警告条）。
    """
    from sqlalchemy import func, select  # noqa: PLC0415

    from app.core.config import get_settings  # noqa: PLC0415
    from app.modules.safety.constants import ASSIGNMENT_OPEN_STATUSES  # noqa: PLC0415
    from app.modules.safety.models import LearnAssignment  # noqa: PLC0415
    from app.modules.safety.service.learn_transcode import (
        FfmpegTranscoder,  # noqa: PLC0415
    )

    app_settings = get_settings()
    learners = int(
        (
            await db.execute(
                select(func.count(func.distinct(LearnAssignment.employee_no))).where(
                    LearnAssignment.is_deleted.is_(False),
                    LearnAssignment.status.in_(ASSIGNMENT_OPEN_STATUSES),
                )
            )
        ).scalar_one()
    )
    return {
        "face_credentials_configured": bool(
            app_settings.SAFETY_FACE_SECRET_ID and app_settings.SAFETY_FACE_SECRET_KEY
        ),
        "transcoder_ready": await FfmpegTranscoder().available(),
        "active_learners": learners,
        "face_warning": values.learn_face_warning or "",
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
        bitable_person_table_id=tables.get("person", ""),
        bitable_person_field_ids=fields.get("person", {}),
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
        learn_daily_hour_cap=settings.learn_daily_hour_cap,
        learn_challenge_interval_minutes=settings.learn_challenge_interval_minutes,
        learn_challenge_timeout_seconds=settings.learn_challenge_timeout_seconds,
        learn_max_upload_mb=settings.learn_max_upload_mb,
        learn_assign_deadline_days=settings.learn_assign_deadline_days,
        learn_auto_assign_by_level=settings.learn_auto_assign_by_level,
        learn_gate_required=settings.learn_gate_required,
        followup_learn_days=settings.followup_learn_days,
        learn_face_mode=settings.learn_face_mode,
        learn_face_interval_minutes=settings.learn_face_interval_minutes,
        learn_face_liveness=settings.learn_face_liveness,
        learn_face_threshold=settings.learn_face_threshold,
        learn_snapshot_retention_days=settings.learn_snapshot_retention_days,
        learn_enroll_id_check=settings.learn_enroll_id_check,
        learn_face_warning=settings.learn_face_warning,
        sign_freeze_enabled=settings.freeze_enabled,
        sign_freeze_tsa_url=settings.freeze_tsa_url,
        sign_freeze_daily_time=settings.freeze_daily_time.strftime("%H:%M"),
        freeze_last_run_date=settings.freeze_last_run_date,
        resp_enabled=settings.resp_enabled,
        resp_base_app_token=settings.resp_base_app_token,
        resp_table_id=settings.resp_table_id,
        resp_signer_role_id=settings.resp_signer_role_id,
        resp_auto_enroll_new=settings.resp_auto_enroll_new,
        resp_reminder_enabled=settings.resp_reminder_enabled,
        resp_reminder_weekday=settings.resp_reminder_weekday,
        resp_auto_annual_enabled=settings.resp_auto_annual_enabled,
        resp_auto_annual_date=settings.resp_auto_annual_date,
        resp_judge_threshold=settings.resp_judge_threshold,
        resp_reminder_last_run_date=settings.resp_reminder_last_run_date,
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


async def update_system_settings(
    db: AsyncSession,
    values: Mapping[str, str],
    *,
    operator: Operator,
    reason: str,
) -> None:
    """系统写路径：回写只读设置键（bootstrap 的 token／table_id、权限初始化的角色 id）。

    只读键不在接口的可写字段里（READ_ONLY_FIELDS），只能由系统在跑通对应步骤后写回；
    没变化的键不写也不留痕，变化的键逐键记一条变更记录。不提交事务，由调用方随业务
    一起 commit。
    """
    current = await repository.load_raw_settings(db)
    updates = {key: value for key, value in values.items() if current.get(key, "") != value}
    if not updates:
        return
    await repository.upsert_raw_settings(db, updates)
    for key, raw in updates.items():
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
