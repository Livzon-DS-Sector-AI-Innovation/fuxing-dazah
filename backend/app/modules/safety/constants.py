"""安全模块的固定口径：级次、状态值、异常标记码。

培训不拆课次：每级一份内容清单加一个应修学时，合计 72 学时（全员）。
"""

from __future__ import annotations

import enum

ARCHIVE_NO_SEPARATOR = "-"


class Level(enum.StrEnum):
    """三级培训的级次。"""

    COMPANY = "company"
    DEPARTMENT = "department"
    TEAM = "team"


#: 级次顺序：上一级完成才启动下一级
LEVEL_ORDER: tuple[Level, ...] = (Level.COMPANY, Level.DEPARTMENT, Level.TEAM)

#: 级次中文名（v8 定名：公司级／部门级／班组级）
LEVEL_NAMES: dict[Level, str] = {
    Level.COMPANY: "公司级",
    Level.DEPARTMENT: "部门级",
    Level.TEAM: "班组级",
}

#: 各级应修学时：8 + 16 + 48 = 72
LEVEL_REQUIRED_HOURS: dict[Level, int] = {
    Level.COMPANY: 8,
    Level.DEPARTMENT: 16,
    Level.TEAM: 48,
}

# ── 总状态（主线：待建档 → 待启动 → 引导中 → 待签上岗证 → 已归档）──
STATUS_PENDING_ARCHIVE = "待建档"
STATUS_PENDING_START = "待启动"
STATUS_IN_PROGRESS = "引导中"
STATUS_PENDING_WORK_CERT = "待签上岗证"
STATUS_ARCHIVED = "已归档"
# 旁支
STATUS_UNREACHED = "触达失败"
STATUS_STALLED = "停滞"
STATUS_TERMINATED = "已终止"

# ── 级次状态（待启动 → 待约课 → 培训中 → … → 已完成）──
LEVEL_PENDING_START = "待启动"
LEVEL_PENDING_SCHEDULE = "待约课"
LEVEL_TRAINING = "培训中"
LEVEL_PENDING_EXAM = "待考试"
LEVEL_PENDING_RESULT = "待成绩回流"
LEVEL_PENDING_RETAKE = "待补考"
LEVEL_PENDING_SIGN = "待签字"
LEVEL_COMPLETED = "已完成"


class Issue(enum.StrEnum):
    """档案的异常标记码：建档或更正时发现的、需要安环科关注的情况。"""

    EMPLOYEE_FEISHU_UNRESOLVED = "EMPLOYEE_FEISHU_UNRESOLVED"
    COMPANY_TRAINER_UNSET = "COMPANY_TRAINER_UNSET"
    COMPANY_TRAINER_FEISHU_UNRESOLVED = "COMPANY_TRAINER_FEISHU_UNRESOLVED"
    DEPT_OFFICER_MISSING = "DEPT_OFFICER_MISSING"
    DEPT_OFFICER_FEISHU_UNRESOLVED = "DEPT_OFFICER_FEISHU_UNRESOLVED"
    DEPT_MANAGER_MISSING = "DEPT_MANAGER_MISSING"
    DEPT_MANAGER_FEISHU_UNRESOLVED = "DEPT_MANAGER_FEISHU_UNRESOLVED"
    TEAM_TRAINER_FEISHU_UNRESOLVED = "TEAM_TRAINER_FEISHU_UNRESOLVED"
    TEAM_CANDIDATES_NOT_FOUND = "TEAM_CANDIDATES_NOT_FOUND"
    TEAM_CANDIDATE_FALLBACK_MANAGER = "TEAM_CANDIDATE_FALLBACK_MANAGER"
    DIRECT_MANAGER_AMBIGUOUS = "DIRECT_MANAGER_AMBIGUOUS"


ISSUE_MESSAGES: dict[Issue, str] = {
    Issue.EMPLOYEE_FEISHU_UNRESOLVED: "员工飞书身份未解析",
    Issue.COMPANY_TRAINER_UNSET: "未配置公司级培训师",
    Issue.COMPANY_TRAINER_FEISHU_UNRESOLVED: "公司级培训师飞书身份未解析",
    Issue.DEPT_OFFICER_MISSING: "部门未配置分管安全员，待补正",
    Issue.DEPT_OFFICER_FEISHU_UNRESOLVED: "部门级培训师飞书身份未解析",
    Issue.DEPT_MANAGER_MISSING: "部门未配置负责人",
    Issue.DEPT_MANAGER_FEISHU_UNRESOLVED: "部门经理飞书身份未解析",
    Issue.TEAM_TRAINER_FEISHU_UNRESOLVED: "班组级培训负责人飞书身份未解析",
    Issue.TEAM_CANDIDATES_NOT_FOUND: "未找到班组级培训师候选",
    Issue.TEAM_CANDIDATE_FALLBACK_MANAGER: "未找到同工序班长，候选取自直属上级",
    Issue.DIRECT_MANAGER_AMBIGUOUS: "直属上级重名或不在员工表，候选只有姓名",
}


def make_issue(code: Issue, field: str | None = None) -> dict[str, str | None]:
    """一条异常标记：``{"code", "message", "field"}``。"""
    return {"code": code.value, "message": ISSUE_MESSAGES[code], "field": field}
