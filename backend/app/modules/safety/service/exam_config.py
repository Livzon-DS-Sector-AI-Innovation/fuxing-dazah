"""考试配置的校验与问卷星核对（M3）。

设置接口保存考试相关字段时先走这里的预演校验，通过后才落库：
- 每一级开关开着必须配全试卷信息（vid、链接、卷名、题量、满分，链接合法）；
- 已配置的卷逐张调问卷内容接口核对满分与题量——对得上才放行；
- 问卷星未配置 ApiKey 或核对失败不拦保存，返回提示文本，由调用方写进
  「核对提示」设置键（系统写入、接口只读），在设置里可见。
"""

from __future__ import annotations

from app.core.exceptions import AppException
from app.modules.safety.constants import LEVEL_NAMES, Level
from app.modules.safety.service.config import SafetySettings
from app.modules.safety.wenjuanxing import credentials
from app.modules.safety.wenjuanxing.client import (
    WenjuanxingClient,
    WenjuanxingError,
    WenjuanxingUnavailableError,
)

#: 考试相关设置字段：改了其中任何一个就要跑一次核对
EXAM_SETTING_FIELDS: frozenset[str] = frozenset(
    {
        "exam_company_enabled",
        "exam_department_enabled",
        "exam_team_enabled",
        "exam_company_paper",
        "exam_department_paper",
        "exam_team_paper",
        "exam_retake_limit",
        "exam_retake_cooldown_hours",
    }
)

#: 核对允许的误差（满分是浮点数）
SCORE_TOLERANCE = 0.01


def open_wjx_client() -> WenjuanxingClient | None:
    """按环境变量取问卷星客户端；未配置 ApiKey 返回 None（调用方按不可达处理）。"""
    key = credentials.api_key()
    return WenjuanxingClient(key) if key else None


async def check_exam_config(
    *, settings: SafetySettings, client: WenjuanxingClient | None
) -> str:
    """校验预演后的考试配置，返回要写进「核对提示」的文本（空串＝正常）。

    开关开着没配全、或卷面与所填不一致 → 抛 400（调用方在这之前不能写库）；
    问卷星够不着 → 不拦保存，返回提示。
    """
    for level in Level:
        if not settings.exam_enabled_for(level.value):
            continue
        paper = settings.paper_for(level.value)
        if paper is None:
            raise AppException(
                message=f"{LEVEL_NAMES[level]}考试开关开着，请先配全试卷信息"
                "（vid、链接、卷名、题量、满分）"
            )

    configured = [
        (level, paper)
        for level in Level
        if (paper := settings.paper_for(level.value)) is not None
    ]
    if not configured:
        return ""

    if client is None or not client.available:
        return "问卷星未配置 ApiKey，本次保存的试卷信息未核对"

    for level, paper in configured:
        try:
            survey = await client.get_survey(paper.vid)
        except WenjuanxingError as exc:
            # 业务错误（卷不存在、ApiKey 没权限）＝最常见的配错方式：拒绝保存（第零节第 12 条）
            raise AppException(
                message=f"{LEVEL_NAMES[level]}试卷核对失败（{exc.message}），请检查 vid 与"
                "问卷星 ApiKey 的权限，本次保存被拒绝"
            ) from exc
        except WenjuanxingUnavailableError:
            return "问卷星连不上，本次保存的试卷信息未核对"
        if (
            survey.total_score is None
            or abs(survey.total_score - paper.total_score) > SCORE_TOLERANCE
            or survey.question_count != paper.question_count
        ):
            raise AppException(
                message=f"{LEVEL_NAMES[level]}试卷与问卷星对不上：所填 "
                f"{paper.total_score:g} 分/{paper.question_count} 题，"
                f"卷面 {survey.total_score if survey.total_score is not None else '?':g} 分/"
                f"{survey.question_count} 题（vid={paper.vid}）"
            )
    return ""


__all__ = [
    "EXAM_SETTING_FIELDS",
    "check_exam_config",
    "open_wjx_client",
]
