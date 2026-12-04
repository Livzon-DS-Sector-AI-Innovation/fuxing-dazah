"""模块设置：键定义、默认值与类型化读取。

业务配置进数据库（safety.module_settings），不进环境变量。库里没有的键用
代码默认值兜底，库里存了坏值也回退默认值并告警——配置损坏不应让建档停摆。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.public_api import normalize_department, normalize_name
from app.modules.safety import repository
from app.modules.safety.constants import LEVEL_ORDER

logger = logging.getLogger(__name__)

# ── 设置键 ──
KEY_ENABLED_DATE = "archive.enabled_date"
KEY_GRAY_DEPARTMENTS = "archive.gray_departments"
KEY_PASS_SCORE = "exam.pass_score"
KEY_PASS_SCORE_VERSION = "exam.pass_score_version"
KEY_REMIND_DAYS = "followup.remind_days"
KEY_PUSH_ENABLED = "push.enabled"
KEY_COMPANY_TRAINER = "trainer.company_name"
KEY_BITABLE_APP_TOKEN = "bitable.app_token"

#: 中转表三张表的 table_id 键（progress 进度总表／level 进度级次表／sign 签字表）
BITABLE_TABLE_KEYS: dict[str, str] = {
    "progress": "bitable.progress_table_id",
    "level": "bitable.level_table_id",
    "sign": "bitable.sign_table_id",
}

#: 三张表各自的「字段名 → field_id」键
BITABLE_FIELD_ID_KEYS: dict[str, str] = {
    "progress": "bitable.progress_field_ids",
    "level": "bitable.level_field_ids",
    "sign": "bitable.sign_field_ids",
}

#: 三张表的中文名
BITABLE_TABLE_LABELS: dict[str, str] = {
    "progress": "进度总表",
    "level": "进度级次表",
    "sign": "签字表",
}

SETTING_DESCRIPTIONS: dict[str, str] = {
    KEY_ENABLED_DATE: "启用日期：入职日期不早于它才自动建档；空＝不自动建档",
    KEY_GRAY_DEPARTMENTS: "灰度部门名单（JSON 数组）；空＝不自动建档",
    KEY_PASS_SCORE: "考试合格线（0–100 分）",
    KEY_PASS_SCORE_VERSION: "合格线版本",
    KEY_REMIND_DAYS: "各级催办天数（JSON 对象，键 company/department/team）",
    KEY_PUSH_ENABLED: "飞书推送开关（true/false，默认关）",
    KEY_COMPANY_TRAINER: "公司级培训师姓名",
    KEY_BITABLE_APP_TOKEN: "飞书中转表 Base 的 app_token",
    **{
        key: f"中转表{BITABLE_TABLE_LABELS[name]}的 table_id"
        for name, key in BITABLE_TABLE_KEYS.items()
    },
    **{
        key: f"中转表{BITABLE_TABLE_LABELS[name]}的字段 id 映射（JSON 对象）"
        for name, key in BITABLE_FIELD_ID_KEYS.items()
    },
}

# ── 默认值（v8：80 分合格；催办天数为示例值；推送默认关）──
DEFAULT_PASS_SCORE = 80
DEFAULT_PASS_SCORE_VERSION = "2026-12-03"
DEFAULT_REMIND_DAYS: dict[str, int] = {"company": 3, "department": 5, "team": 10}


@dataclass(frozen=True, slots=True)
class SafetySettings:
    """类型化的模块设置。"""

    enabled_date: date | None = None
    gray_departments: tuple[str, ...] = ()
    pass_score: int = DEFAULT_PASS_SCORE
    pass_score_version: str = DEFAULT_PASS_SCORE_VERSION
    remind_days: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_REMIND_DAYS))
    push_enabled: bool = False
    company_trainer_name: str = ""
    bitable_app_token: str = ""
    #: progress／level／sign → table_id
    bitable_table_ids: dict[str, str] = field(default_factory=dict)
    #: progress／level／sign → {字段名: field_id}
    bitable_field_ids: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def not_ready_reason(self) -> str | None:
        """自动建档未就绪的原因；None 表示可以建档。"""
        if self.enabled_date is None:
            return "未配置启用日期"
        if not self.gray_departments:
            return "未配置灰度部门名单"
        return None

    @property
    def transit_ready(self) -> bool:
        """中转表是否已初始化到可以写记录（Base 与三张表的 table_id 齐全）。"""
        return bool(self.bitable_app_token) and all(
            self.bitable_table_ids.get(key) for key in BITABLE_TABLE_KEYS
        )


def _parse_date(raw: str) -> date | None:
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _parse_json(raw: str, key: str) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        logger.warning("safety 模块设置 %s 不是合法 JSON，已回退默认值", key)
        return None


def _parse_gray_departments(raw: str) -> tuple[str, ...]:
    parsed = _parse_json(raw, KEY_GRAY_DEPARTMENTS)
    if not isinstance(parsed, list):
        return ()
    result: list[str] = []
    for entry in parsed:
        if not isinstance(entry, str):
            continue
        name = normalize_department(entry)
        if name and name not in result:
            result.append(name)
    return tuple(result)


def _parse_remind_days(raw: str) -> dict[str, int]:
    parsed = _parse_json(raw, KEY_REMIND_DAYS)
    if not isinstance(parsed, dict):
        return dict(DEFAULT_REMIND_DAYS)
    result = dict(DEFAULT_REMIND_DAYS)
    for level in (level.value for level in LEVEL_ORDER):
        value = parsed.get(level)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            result[level] = value
    return result


def _parse_mapping(raw: str, key: str) -> dict[str, str]:
    parsed = _parse_json(raw, key)
    if not isinstance(parsed, dict):
        return {}
    return {str(k): str(v) for k, v in parsed.items() if k and v}


def _parse_pass_score(raw: str) -> int:
    try:
        score = int(raw)
    except ValueError:
        if raw:
            logger.warning("safety 合格线 %r 不是整数，已回退默认值", raw)
        return DEFAULT_PASS_SCORE
    return score if 0 <= score <= 100 else DEFAULT_PASS_SCORE


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in {"true", "1", "yes", "on"}


async def load_settings(db: AsyncSession) -> SafetySettings:
    """读取模块设置，缺失键与坏值一律回退默认值。"""
    kv = await repository.load_raw_settings(db)

    table_ids = {
        name: kv.get(key, "").strip() for name, key in BITABLE_TABLE_KEYS.items()
    }
    field_ids = {
        name: _parse_mapping(kv.get(key, ""), key)
        for name, key in BITABLE_FIELD_ID_KEYS.items()
    }
    enabled_raw = kv.get(KEY_ENABLED_DATE, "").strip()
    enabled_date = _parse_date(enabled_raw)
    if enabled_raw and enabled_date is None:
        logger.warning("safety 启用日期 %r 不是合法日期，按未配置处理", enabled_raw)

    return SafetySettings(
        enabled_date=enabled_date,
        gray_departments=_parse_gray_departments(kv.get(KEY_GRAY_DEPARTMENTS, "")),
        pass_score=_parse_pass_score(kv.get(KEY_PASS_SCORE, "").strip()),
        pass_score_version=kv.get(KEY_PASS_SCORE_VERSION, "").strip()
        or DEFAULT_PASS_SCORE_VERSION,
        remind_days=_parse_remind_days(kv.get(KEY_REMIND_DAYS, "")),
        push_enabled=_parse_bool(kv.get(KEY_PUSH_ENABLED, "")),
        company_trainer_name=normalize_name(kv.get(KEY_COMPANY_TRAINER, "")),
        bitable_app_token=kv.get(KEY_BITABLE_APP_TOKEN, "").strip(),
        bitable_table_ids=table_ids,
        bitable_field_ids=field_ids,
    )
