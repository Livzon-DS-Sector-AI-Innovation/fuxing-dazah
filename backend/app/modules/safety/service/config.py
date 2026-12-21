"""模块设置：键定义、默认值与类型化读取。

业务配置进数据库（safety.module_settings），不进环境变量。库里没有的键用
代码默认值兜底，库里存了坏值也回退默认值并告警——配置损坏不应让建档停摆。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from datetime import time as dtime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.public_api import normalize_department, normalize_name
from app.modules.safety import repository
from app.modules.safety.constants import (
    DEFAULT_QUIET_END,
    DEFAULT_QUIET_START,
    LEVEL_ORDER,
)

logger = logging.getLogger(__name__)

# ── 设置键 ──
KEY_ENABLED_DATE = "archive.enabled_date"
KEY_GRAY_DEPARTMENTS = "archive.gray_departments"
KEY_PASS_SCORE = "exam.pass_score"
KEY_PASS_SCORE_VERSION = "exam.pass_score_version"
KEY_REMIND_DAYS = "followup.remind_days"
KEY_PUSH_ENABLED = "push.enabled"
KEY_QUIET_START = "push.quiet_start"
KEY_QUIET_END = "push.quiet_end"
KEY_COMPANY_TRAINER = "trainer.company_name"
#: 没配分管安全员的部门，由这位默认分管安全员代行
KEY_DEFAULT_OFFICER = "dept_officer.default_name"
#: 待补正卡的收件人姓名（没配则取公司级培训师）
KEY_CORRECTION_RECIPIENT = "correction.recipient_name"
#: 待补正卡的收件人工号（有工号按工号解析，同名不干扰；优先于姓名）
KEY_CORRECTION_RECIPIENT_NO = "correction.recipient_employee_no"
#: 收件人解析的异常提示（系统写入、接口只读；空＝正常）
KEY_CORRECTION_RECIPIENT_WARNING = "correction.recipient_warning"
KEY_BITABLE_APP_TOKEN = "bitable.app_token"
#: 「员工只看本人那一行」权限方案：角色「员工」的 id（权限初始化后系统写回；空＝没做权限初始化）
KEY_EMPLOYEE_ROLE_ID = "bitable.employee_role_id"
#: 权限初始化最近一次的出错信息（系统写入、接口只读；空＝正常）
KEY_ACCESS_SETUP_ERROR = "bitable.access_setup_error"

# ── 考试配置（M3）──
KEY_EXAM_COMPANY_ENABLED = "exam.company_enabled"
KEY_EXAM_DEPARTMENT_ENABLED = "exam.department_enabled"
KEY_EXAM_TEAM_ENABLED = "exam.team_enabled"
KEY_EXAM_COMPANY_PAPER = "exam.company_paper"
KEY_EXAM_DEPARTMENT_PAPER = "exam.department_paper"
KEY_EXAM_TEAM_PAPER = "exam.team_paper"
KEY_EXAM_RETAKE_LIMIT = "exam.retake_limit"
KEY_EXAM_RETAKE_COOLDOWN_HOURS = "exam.retake_cooldown_hours"
#: 最近一次试卷核对的结果提示（系统写入、接口只读；空＝正常）
KEY_EXAM_CHECK_WARNING = "exam.check_warning"

# ── 签字配置（M4）──
#: 「签字人」角色的 id（权限初始化后系统写回；空＝没做签字权限初始化）
KEY_SIGNER_ROLE_ID = "bitable.signer_role_id"
#: 输入签字判定：平均笔画宽度达到它判「输入签字」（清除退回），像素
KEY_SIGN_TYPED_THRESHOLD = "sign.typed_stroke_threshold"
#: 输入签字判定的不确定带宽：落在 [阈值-带宽, 阈值) 按手写放行并标「判定不确定」
KEY_SIGN_TYPED_UNCERTAIN_BAND = "sign.typed_uncertain_band"
#: 同一个签字点连续退回这么多次标异常、发待补正卡，不再自动发卡
KEY_SIGN_MAX_RETURNS = "sign.max_returns"

# ── 跟进引擎（M5）──
#: 每日跟进轮的时刻（HH:MM）；到点当天跑一次
KEY_FOLLOWUP_DAILY_TIME = "followup.daily_time"
#: 同一情形两次催办的间隔天数；0＝只催一次
KEY_FOLLOWUP_REPEAT_DAYS = "followup.repeat_days"
#: 各情形的催办阈值：天数按自然日、小时按自然小时
KEY_FOLLOWUP_UNREACHED_DAYS = "followup.unreached_days"
KEY_FOLLOWUP_TEAM_CONFIRM_DAYS = "followup.team_confirm_days"
KEY_FOLLOWUP_TASK_DAYS = "followup.task_days"
KEY_FOLLOWUP_COMPLETE_DAYS = "followup.complete_days"
KEY_FOLLOWUP_EXAM_HOURS = "followup.exam_hours"
KEY_FOLLOWUP_NO_EXAM_DAYS = "followup.no_exam_days"
KEY_FOLLOWUP_SCORE_ERROR_HOURS = "followup.score_error_hours"
KEY_FOLLOWUP_SIGN_HOURS = "followup.sign_hours"
KEY_FOLLOWUP_WORK_CERT_HOURS = "followup.work_cert_hours"
#: 跟进轮的当天已跑标记（系统写入、接口只读；YYYY-MM-DD）
KEY_FOLLOWUP_LAST_RUN_DATE = "followup.last_run_date"
#: 取分步骤最近一次出错的时刻（系统写入、接口只读；空＝正常）
KEY_EXAM_LAST_SCORE_FETCH_ERROR_AT = "exam.last_score_fetch_error_at"

# ── 在线学习（L1 定义的 15 个键；分别从 L2/L3/L4 起生效）──
KEY_LEARN_DAILY_HOUR_CAP = "learn.daily_hour_cap"
KEY_LEARN_CHALLENGE_INTERVAL_MINUTES = "learn.challenge_interval_minutes"
KEY_LEARN_CHALLENGE_TIMEOUT_SECONDS = "learn.challenge_timeout_seconds"
KEY_LEARN_MAX_UPLOAD_MB = "learn.max_upload_mb"
KEY_LEARN_ASSIGN_DEADLINE_DAYS = "learn.assign_deadline_days"
KEY_LEARN_AUTO_ASSIGN_BY_LEVEL = "learn.auto_assign_by_level"
KEY_LEARN_GATE_REQUIRED = "learn.gate_required"
KEY_FOLLOWUP_LEARN_DAYS = "followup.learn_days"
KEY_LEARN_FACE_MODE = "learn.face_mode"
KEY_LEARN_FACE_INTERVAL_MINUTES = "learn.face_interval_minutes"
KEY_LEARN_FACE_LIVENESS = "learn.face_liveness"
KEY_LEARN_FACE_THRESHOLD = "learn.face_threshold"
KEY_LEARN_SNAPSHOT_RETENTION_DAYS = "learn.snapshot_retention_days"
KEY_LEARN_ENROLL_ID_CHECK = "learn.enroll_id_check"
#: 人脸凭证或服务的异常提示（系统写入、接口只读；空＝正常）
KEY_LEARN_FACE_WARNING = "learn.face_warning"

# ── 归档固化（签字事件链＋归档 PDF 冻结＋每日时间戳锚定）──
#: 固化总开关：签字观测、归档冻结、每日锚定都随它（true/false）
KEY_FREEZE_ENABLED = "sign.freeze_enabled"
#: RFC3161 时间戳服务地址（TSA）；空＝不做每日锚定（链与 PDF 冻结照常）
KEY_FREEZE_TSA_URL = "sign.freeze_tsa_url"
#: 每日锚定的时刻（HH:MM）；到点当天跑一次，失败当天内自动重试
KEY_FREEZE_DAILY_TIME = "sign.freeze_daily_time"
#: 锚定轮的当天已跑标记（系统写入、接口只读；YYYY-MM-DD）
KEY_FREEZE_LAST_RUN_DATE = "sign.freeze_last_run_date"

# ── 责任书在线签发（R1）──
#: 责任书签发总开关：关时全部调度步骤空转
KEY_RESP_ENABLED = "resp.enabled"
#: 独立 Base「责任书签署」的 app_token（bootstrap 跑通后系统写入、接口只读）
KEY_RESP_BASE_APP_TOKEN = "resp.base_app_token"
#: 责任书签字表的 table_id（系统写入、接口只读）
KEY_RESP_TABLE_ID = "resp.table_id"
#: 责任书「责任书签字人」角色的 id（权限初始化后系统写入、接口只读；空＝没做责任书权限初始化）
KEY_RESP_SIGNER_ROLE_ID = "resp.signer_role_id"
#: 新员工三级培训建档完成后自动创建责任书补签任务
KEY_RESP_AUTO_ENROLL_NEW = "resp.auto_enroll_new"
#: 每周自动催办开关
KEY_RESP_REMINDER_ENABLED = "resp.reminder_enabled"
#: 每周催办的星期（1=周一 … 7=周日）
KEY_RESP_REMINDER_WEEKDAY = "resp.reminder_weekday"
#: 年度任务定时自动发起开关（默认关：手动发起为主）
KEY_RESP_AUTO_ANNUAL_ENABLED = "resp.auto_annual_enabled"
#: 年度任务自动发起日期（MM-DD）
KEY_RESP_AUTO_ANNUAL_DATE = "resp.auto_annual_date"
#: 责任书输入签字判定阈值（平均笔画宽度，粗印刷体兜底网口径，同签字判定）
KEY_RESP_JUDGE_THRESHOLD = "resp.judge_threshold"
#: 每周催办／年度自动发起最近一次跑的日期（系统写入、接口只读；YYYY-MM-DD）
KEY_RESP_REMINDER_LAST_RUN_DATE = "resp.reminder_last_run_date"
#: 每周催办的星期合理范围
RESP_REMINDER_WEEKDAY_BOUNDS = (1, 7)

#: 每级的考试开关与试卷信息键（按级次 code 取）
EXAM_ENABLED_KEYS: dict[str, str] = {
    "company": KEY_EXAM_COMPANY_ENABLED,
    "department": KEY_EXAM_DEPARTMENT_ENABLED,
    "team": KEY_EXAM_TEAM_ENABLED,
}
EXAM_PAPER_KEYS: dict[str, str] = {
    "company": KEY_EXAM_COMPANY_PAPER,
    "department": KEY_EXAM_DEPARTMENT_PAPER,
    "team": KEY_EXAM_TEAM_PAPER,
}

#: 中转表「人员档案表」的 table_id 键（M6 三表合一：一人一行，培训＋签字全在一条记录）
BITABLE_TABLE_KEYS: dict[str, str] = {
    "person": "bitable.person_table_id",
}

#: 人员档案表的「字段名 → field_id」键
BITABLE_FIELD_ID_KEYS: dict[str, str] = {
    "person": "bitable.person_field_ids",
}

#: 人员档案表的中文名
BITABLE_TABLE_LABELS: dict[str, str] = {
    "person": "人员档案表",
}

SETTING_DESCRIPTIONS: dict[str, str] = {
    KEY_ENABLED_DATE: "启用日期：入职日期不早于它才自动建档；空＝不自动建档",
    KEY_GRAY_DEPARTMENTS: "灰度部门名单（JSON 数组）；空＝不自动建档",
    KEY_PASS_SCORE: "考试合格线（0–100 分）",
    KEY_PASS_SCORE_VERSION: "合格线版本",
    KEY_REMIND_DAYS: "各级催办天数（JSON 对象，键 company/department/team）",
    KEY_PUSH_ENABLED: "飞书推送开关（true/false，默认关）；它就是发卡总开关",
    KEY_QUIET_START: "欢迎卡静默时段的开始时刻（HH:MM）；与结束时刻相同＝不设静默时段",
    KEY_QUIET_END: "欢迎卡静默时段的结束时刻（HH:MM）",
    KEY_COMPANY_TRAINER: "公司级培训师姓名",
    KEY_DEFAULT_OFFICER: "默认分管安全员姓名：部门没配分管安全员时由这位代行",
    KEY_CORRECTION_RECIPIENT: "待补正卡收件人姓名；空＝发给公司级培训师",
    KEY_CORRECTION_RECIPIENT_NO: "待补正卡收件人工号（有工号按工号解析，同名不干扰；优先于姓名）",
    KEY_CORRECTION_RECIPIENT_WARNING: "收件人解析的异常提示（系统写入；空＝正常）",
    KEY_BITABLE_APP_TOKEN: "飞书中转表 Base 的 app_token",
    KEY_EMPLOYEE_ROLE_ID: "中转表「员工」角色的 id（权限初始化后由系统写回；空＝未做权限初始化）",
    KEY_ACCESS_SETUP_ERROR: "权限初始化最近一次的出错信息（系统写入；空＝正常）",
    KEY_EXAM_COMPANY_ENABLED: "公司级考试开关（true/false）；开着必须配全试卷信息",
    KEY_EXAM_DEPARTMENT_ENABLED: "部门级考试开关（一期关着，只留配置位）",
    KEY_EXAM_TEAM_ENABLED: "班组级考试开关（一期关着，只留配置位）",
    KEY_EXAM_COMPANY_PAPER: "公司级试卷信息（JSON：vid/url/title/question_count/total_score）",
    KEY_EXAM_DEPARTMENT_PAPER: "部门级试卷信息（JSON，同上）",
    KEY_EXAM_TEAM_PAPER: "班组级试卷信息（JSON，同上）",
    KEY_EXAM_RETAKE_LIMIT: "考试补考次数上限（不含首次）",
    KEY_EXAM_RETAKE_COOLDOWN_HOURS: "补考冷却时长（小时）",
    KEY_EXAM_CHECK_WARNING: "试卷核对最近一次的结果提示（系统写入；空＝正常）",
    KEY_SIGNER_ROLE_ID: "中转表「签字人」角色的 id（签字权限初始化后由系统写回；空＝未做签字权限初始化）",
    KEY_SIGN_TYPED_THRESHOLD: "输入签字判定的笔画宽度阈值（像素；达到判输入签字并清除退回）",
    KEY_SIGN_TYPED_UNCERTAIN_BAND: "输入签字判定的不确定带宽（像素；落在阈值下方带宽内按手写放行并标「判定不确定」）",
    KEY_SIGN_MAX_RETURNS: "同一签字点连续退回上限（达到标异常发待补正卡）",
    KEY_FOLLOWUP_DAILY_TIME: "每日跟进轮的时刻（HH:MM，默认 09:00）",
    KEY_FOLLOWUP_REPEAT_DAYS: "同一情形两次催办的间隔天数（0＝只催一次）",
    KEY_FOLLOWUP_UNREACHED_DAYS: "员工触达失败后多少天提醒部门级培训师（自然日）",
    KEY_FOLLOWUP_TEAM_CONFIRM_DAYS: "班组级负责人确认卡送出多少天没确认就催（自然日）",
    KEY_FOLLOWUP_TASK_DAYS: "确定培训时间卡送出多少天没确认就催培训师（自然日）",
    KEY_FOLLOWUP_COMPLETE_DAYS: "确认的培训日全部过去多少天还没点「培训已完成」就催（自然日，从最后选中日与送卡较晚者算）",
    KEY_FOLLOWUP_EXAM_HOURS: "考试邀请送出多少小时没取到成绩就催员工（自然小时）",
    KEY_FOLLOWUP_NO_EXAM_DAYS: "考试邀请送出多少天一直没考就提醒安环科线下催考（自然日）",
    KEY_FOLLOWUP_SCORE_ERROR_HOURS: "取分步骤出错多少小时后提醒安环科检查链路（自然小时）",
    KEY_FOLLOWUP_SIGN_HOURS: "签字卡送出多少小时没签就重发（自然小时）",
    KEY_FOLLOWUP_WORK_CERT_HOURS: "上岗证卡送出多少小时没签就重发（自然小时）",
    KEY_FOLLOWUP_LAST_RUN_DATE: "跟进轮最近一次跑的日期（系统写入；空＝还没跑过）",
    KEY_EXAM_LAST_SCORE_FETCH_ERROR_AT: "取分步骤最近一次出错的时刻（系统写入；空＝正常）",
    KEY_LEARN_DAILY_HOUR_CAP: "单日计入上限（小时）：防异常刷时长，超过的部分不计（L2 生效）",
    KEY_LEARN_CHALLENGE_INTERVAL_MINUTES: "点按验证间隔（分钟）：±25% 随机（L2 生效）",
    KEY_LEARN_CHALLENGE_TIMEOUT_SECONDS: "点按验证等待时限（秒）：超时暂停计时（L2 生效）",
    KEY_LEARN_MAX_UPLOAD_MB: "单个媒体上传上限（MB）",
    KEY_LEARN_ASSIGN_DEADLINE_DAYS: "手工指派学习任务的默认期限（天）；按级次自动指派的截止时间是该级最后一个选中培训日（没有选中日时按默认天数）（L2 生效）",
    KEY_LEARN_AUTO_ASSIGN_BY_LEVEL: "建档与级次启动时自动指派该级线上课（true/false）（L3 生效）",
    KEY_LEARN_GATE_REQUIRED: "必修线上课没学完时不能点「培训完成」（true/false）；课程下架后其任务暂不拦（L3 生效）",
    KEY_FOLLOWUP_LEARN_DAYS: "该级线上必修课送出多少天没学完就催（自然日）（L3 生效）",
    KEY_LEARN_FACE_MODE: "人脸核验模式（required=必做/optional=可选/off=关闭）；核验服务不可用时自动降级为点按验证（L4 生效）",
    KEY_LEARN_FACE_INTERVAL_MINUTES: "会话中人脸核验间隔（分钟）（L4 生效）",
    KEY_LEARN_FACE_LIVENESS: "人脸核验是否加静态活体（true/false）（L4 生效）",
    KEY_LEARN_FACE_THRESHOLD: "人脸比对相似度阈值（50–95）（L4 生效）",
    KEY_LEARN_SNAPSHOT_RETENTION_DAYS: "学习抓拍留存天数（0＝不清理）（L4 生效）",
    KEY_LEARN_ENROLL_ID_CHECK: "注册底照时是否核身份证二要素（true/false）（L4 生效）",
    KEY_LEARN_FACE_WARNING: "人脸凭证或服务的异常提示（系统写入；空＝正常）",
    KEY_FREEZE_ENABLED: "归档固化开关（true/false）：签字事件链、归档 PDF 冻结随它，每日时间戳锚定还要配 TSA 地址",
    KEY_FREEZE_TSA_URL: "RFC3161 时间戳服务地址（如 https://freetsa.org/tsr）；空＝不做每日锚定",
    KEY_FREEZE_DAILY_TIME: "每日时间戳锚定的时刻（HH:MM，默认 23:40）",
    KEY_FREEZE_LAST_RUN_DATE: "锚定轮最近一次跑的日期（系统写入；空＝还没跑过）",
    KEY_RESP_ENABLED: "责任书签发总开关（true/false）：关时全部责任书调度步骤空转",
    KEY_RESP_BASE_APP_TOKEN: "独立 Base「责任书签署」的 app_token（bootstrap 跑通后系统写入）",
    KEY_RESP_TABLE_ID: "责任书签字表的 table_id（bootstrap 跑通后系统写入）",
    KEY_RESP_SIGNER_ROLE_ID: "责任书「责任书签字人」角色的 id（权限初始化后系统写入；空＝未做责任书权限初始化）",
    KEY_RESP_AUTO_ENROLL_NEW: "新员工建档完成后自动创建责任书补签任务（true/false）",
    KEY_RESP_REMINDER_ENABLED: "每周自动催办未签者（true/false）",
    KEY_RESP_REMINDER_WEEKDAY: "每周催办的星期（1=周一 … 7=周日）",
    KEY_RESP_AUTO_ANNUAL_ENABLED: "年度任务定时自动发起（true/false，默认关：手动发起为主）",
    KEY_RESP_AUTO_ANNUAL_DATE: "年度任务自动发起日期（MM-DD，默认 01-05）",
    KEY_RESP_JUDGE_THRESHOLD: "责任书输入签字判定阈值（平均笔画宽度，1.0–20.0）",
    KEY_RESP_REMINDER_LAST_RUN_DATE: "每周催办／年度自动发起最近一次跑的日期（系统写入；空＝还没跑过）",
    **{
        key: f"中转表{BITABLE_TABLE_LABELS[name]}的 table_id"
        for name, key in BITABLE_TABLE_KEYS.items()
    },
    **{
        key: f"中转表{BITABLE_TABLE_LABELS[name]}的字段 id 映射（JSON 对象）"
        for name, key in BITABLE_FIELD_ID_KEYS.items()
    },
}

@dataclass(frozen=True, slots=True)
class ExamPaper:
    """一张考试卷的平台侧配置：vid、链接、卷名、题量、满分（及格分读不回，不存）。"""

    vid: str
    url: str
    title: str
    question_count: int
    total_score: float

    @property
    def is_configured(self) -> bool:
        """配置齐全且格式合法：链接必须是 http(s)，题量满分必须为正。"""
        return bool(
            self.vid
            and self.title
            and self.question_count > 0
            and self.total_score > 0
            and self.url.startswith(("http://", "https://"))
        )

    @classmethod
    def from_dict(cls, raw: Any, *, key: str) -> ExamPaper | None:
        """从设置里的 JSON 对象解析；坏值记日志并返回 None（回退「未配置」）。"""
        if not isinstance(raw, dict):
            if raw:
                logger.warning("safety 模块设置 %s 不是 JSON 对象，按未配置处理", key)
            return None
        try:
            paper = cls(
                vid=str(raw["vid"]).strip(),
                url=str(raw["url"]).strip(),
                title=str(raw["title"]).strip(),
                question_count=int(raw["question_count"]),
                total_score=float(raw["total_score"]),
            )
        except (KeyError, TypeError, ValueError):
            logger.warning("safety 模块设置 %s 缺字段或类型不对，按未配置处理", key)
            return None
        return paper if paper.is_configured else None


# ── 默认值（v8：80 分合格；催办天数为示例值；推送默认关；补考 2 次、冷却半天为示例值）──
DEFAULT_PASS_SCORE = 80
DEFAULT_PASS_SCORE_VERSION = "2026-12-03"
DEFAULT_REMIND_DAYS: dict[str, int] = {"company": 3, "department": 5, "team": 10}
DEFAULT_RETAKE_LIMIT = 2
DEFAULT_RETAKE_COOLDOWN_HOURS = 12
#: 补考设置的合理范围：范围外回默认值（防手滑配置把流程卡死）
RETAKE_LIMIT_BOUNDS = (0, 10)
RETAKE_COOLDOWN_BOUNDS = (1, 24 * 30)

# ── 跟进默认值（M5；阈值表见 M5 任务书第四节第 5 项，2026-12-09 拍板）──
DEFAULT_FOLLOWUP_TIME = dtime(9, 0)
DEFAULT_FOLLOWUP_REPEAT_DAYS = 7
#: 天数阈值范围（自然日）；小时阈值范围（自然小时）
FOLLOWUP_DAY_BOUNDS = (1, 90)
FOLLOWUP_HOUR_BOUNDS = (1, 24 * 30)
DEFAULT_FOLLOWUP_UNREACHED_DAYS = 1
DEFAULT_FOLLOWUP_TEAM_CONFIRM_DAYS = 2
DEFAULT_FOLLOWUP_TASK_DAYS = 2
DEFAULT_FOLLOWUP_COMPLETE_DAYS = 5
DEFAULT_FOLLOWUP_EXAM_HOURS = 48
DEFAULT_FOLLOWUP_NO_EXAM_DAYS = 3
DEFAULT_FOLLOWUP_SCORE_ERROR_HOURS = 1
DEFAULT_FOLLOWUP_SIGN_HOURS = 48
DEFAULT_FOLLOWUP_WORK_CERT_HOURS = 48

# ── 在线学习默认值与边界（L1；照分期实施方案 5.2 表）──
DEFAULT_LEARN_DAILY_HOUR_CAP = 8
LEARN_DAILY_HOUR_CAP_BOUNDS = (1, 24)
DEFAULT_LEARN_CHALLENGE_INTERVAL_MINUTES = 10
LEARN_CHALLENGE_INTERVAL_MINUTES_BOUNDS = (2, 60)
DEFAULT_LEARN_CHALLENGE_TIMEOUT_SECONDS = 90
LEARN_CHALLENGE_TIMEOUT_SECONDS_BOUNDS = (30, 300)
DEFAULT_LEARN_MAX_UPLOAD_MB = 500
LEARN_MAX_UPLOAD_MB_BOUNDS = (50, 2048)
DEFAULT_LEARN_ASSIGN_DEADLINE_DAYS = 14
LEARN_ASSIGN_DEADLINE_DAYS_BOUNDS = (1, 180)
DEFAULT_FOLLOWUP_LEARN_DAYS = 3
#: 人脸核验模式（required=必做/optional=可选/off=关闭）；核验服务不可用时自动降级
DEFAULT_LEARN_FACE_MODE = "required"
LEARN_FACE_MODES: tuple[str, ...] = ("required", "optional", "off")
DEFAULT_LEARN_FACE_INTERVAL_MINUTES = 30
LEARN_FACE_INTERVAL_MINUTES_BOUNDS = (10, 240)
DEFAULT_LEARN_FACE_LIVENESS = True
DEFAULT_LEARN_FACE_THRESHOLD = 70
LEARN_FACE_THRESHOLD_BOUNDS = (50, 95)
DEFAULT_LEARN_SNAPSHOT_RETENTION_DAYS = 0
LEARN_SNAPSHOT_RETENTION_DAYS_BOUNDS = (0, 3650)
DEFAULT_LEARN_ENROLL_ID_CHECK = False

DEFAULT_FREEZE_TIME = dtime(23, 40)

# ── 签字默认值（M4；阈值与带宽来自 2026-12-08 阶段 A1 九张样本实测，见 M4 开发报告）──
#: 平均笔画宽度达到它判「输入签字」：手写样本全域 3.9–5.1px，粗印刷体输入签字 5.9px
DEFAULT_TYPED_STROKE_THRESHOLD = 5.8
#: 不确定带宽：落在 [5.8-0.9, 5.8) = [4.9, 5.8) 的按手写放行并标「判定不确定」
DEFAULT_TYPED_UNCERTAIN_BAND = 0.9
#: 同一签字点连续退回上限（示例值）
DEFAULT_MAX_RETURNS = 3
#: 签字设置的合理范围：范围外回默认值
TYPED_THRESHOLD_BOUNDS = (1.0, 20.0)
TYPED_UNCERTAIN_BAND_BOUNDS = (0.0, 10.0)
MAX_RETURNS_BOUNDS = (1, 10)


@dataclass(frozen=True, slots=True)
class SafetySettings:
    """类型化的模块设置。"""

    enabled_date: date | None = None
    gray_departments: tuple[str, ...] = ()
    pass_score: int = DEFAULT_PASS_SCORE
    pass_score_version: str = DEFAULT_PASS_SCORE_VERSION
    remind_days: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_REMIND_DAYS))
    push_enabled: bool = False
    #: 欢迎卡的静默时段；两个时刻相等＝不设静默时段
    quiet_start: dtime = DEFAULT_QUIET_START
    quiet_end: dtime = DEFAULT_QUIET_END
    company_trainer_name: str = ""
    #: 默认分管安全员：部门没配时由这位代行部门级培训师
    default_dept_officer_name: str = ""
    #: 待补正卡的收件人
    correction_recipient_name: str = ""
    #: 待补正卡的收件人工号（优先于姓名解析）
    correction_recipient_employee_no: str = ""
    #: 收件人解析的异常提示（空＝正常）
    correction_recipient_warning: str = ""
    bitable_app_token: str = ""
    #: 「员工」角色的 id：空＝没做权限初始化
    employee_role_id: str = ""
    #: 权限初始化最近一次的出错信息
    access_setup_error: str = ""
    #: progress／level／sign → table_id
    bitable_table_ids: dict[str, str] = field(default_factory=dict)
    #: progress／level／sign → {字段名: field_id}
    bitable_field_ids: dict[str, dict[str, str]] = field(default_factory=dict)

    # ── 考试（M3）──
    exam_company_enabled: bool = False
    exam_department_enabled: bool = False
    exam_team_enabled: bool = False
    exam_company_paper: ExamPaper | None = None
    exam_department_paper: ExamPaper | None = None
    exam_team_paper: ExamPaper | None = None
    exam_retake_limit: int = DEFAULT_RETAKE_LIMIT
    exam_retake_cooldown_hours: int = DEFAULT_RETAKE_COOLDOWN_HOURS
    #: 试卷核对最近一次的结果提示（空＝正常）
    exam_check_warning: str = ""

    # ── 签字（M4）──
    #: 「签字人」角色的 id：空＝没做签字权限初始化
    signer_role_id: str = ""
    #: 输入签字判定：平均笔画宽度达到它判「输入签字」（清除退回）
    typed_stroke_threshold: float = DEFAULT_TYPED_STROKE_THRESHOLD
    #: 不确定带宽：落在 [阈值-带宽, 阈值) 按手写放行并标「判定不确定」
    typed_uncertain_band: float = DEFAULT_TYPED_UNCERTAIN_BAND
    #: 同一签字点连续退回上限
    sign_max_returns: int = DEFAULT_MAX_RETURNS

    # ── 跟进（M5）──
    #: 每日跟进轮的时刻
    followup_daily_time: dtime = DEFAULT_FOLLOWUP_TIME
    #: 同一情形两次催办的间隔天数；0＝只催一次
    followup_repeat_days: int = DEFAULT_FOLLOWUP_REPEAT_DAYS
    #: 各情形的催办阈值（自然日／自然小时）
    followup_unreached_days: int = DEFAULT_FOLLOWUP_UNREACHED_DAYS
    followup_team_confirm_days: int = DEFAULT_FOLLOWUP_TEAM_CONFIRM_DAYS
    followup_task_days: int = DEFAULT_FOLLOWUP_TASK_DAYS
    followup_complete_days: int = DEFAULT_FOLLOWUP_COMPLETE_DAYS
    followup_exam_hours: int = DEFAULT_FOLLOWUP_EXAM_HOURS
    followup_no_exam_days: int = DEFAULT_FOLLOWUP_NO_EXAM_DAYS
    followup_score_error_hours: int = DEFAULT_FOLLOWUP_SCORE_ERROR_HOURS
    followup_sign_hours: int = DEFAULT_FOLLOWUP_SIGN_HOURS
    followup_work_cert_hours: int = DEFAULT_FOLLOWUP_WORK_CERT_HOURS
    #: 跟进轮最近一次跑的日期（空＝还没跑过）
    followup_last_run_date: str = ""
    #: 取分步骤最近一次出错的时刻（空＝正常）
    score_fetch_error_at: str = ""

    # ── 在线学习（L1 定义的 15 个键）──
    #: 单日计入上限（小时），防异常刷时长（L2 生效）
    learn_daily_hour_cap: int = DEFAULT_LEARN_DAILY_HOUR_CAP
    #: 点按验证间隔（分钟），±25% 随机（L2 生效）
    learn_challenge_interval_minutes: int = DEFAULT_LEARN_CHALLENGE_INTERVAL_MINUTES
    #: 点按验证等待时限（秒）（L2 生效）
    learn_challenge_timeout_seconds: int = DEFAULT_LEARN_CHALLENGE_TIMEOUT_SECONDS
    #: 单个媒体上传上限（MB）（L1 就用）
    learn_max_upload_mb: int = DEFAULT_LEARN_MAX_UPLOAD_MB
    #: 手工指派学习任务的默认期限（天）（L2 生效）
    learn_assign_deadline_days: int = DEFAULT_LEARN_ASSIGN_DEADLINE_DAYS
    #: 建档与级次启动时自动指派该级线上课（L3 生效）
    learn_auto_assign_by_level: bool = True
    #: 必修线上课没学完时不能点「培训完成」（L3 生效）
    learn_gate_required: bool = True
    #: 该级线上必修课送出多少天没学完就催（自然日）（L3 生效）
    followup_learn_days: int = DEFAULT_FOLLOWUP_LEARN_DAYS
    #: 人脸核验模式；核验服务不可用时自动降级（L4 生效）
    learn_face_mode: str = DEFAULT_LEARN_FACE_MODE
    #: 会话中人脸核验间隔（分钟）（L4 生效）
    learn_face_interval_minutes: int = DEFAULT_LEARN_FACE_INTERVAL_MINUTES
    #: 人脸核验是否加静态活体（L4 生效）
    learn_face_liveness: bool = True
    #: 人脸比对相似度阈值（L4 生效）
    learn_face_threshold: int = DEFAULT_LEARN_FACE_THRESHOLD
    #: 学习抓拍留存天数，0 不清理（L4 生效）
    learn_snapshot_retention_days: int = DEFAULT_LEARN_SNAPSHOT_RETENTION_DAYS
    #: 注册底照时是否核身份证二要素（L4 生效）
    learn_enroll_id_check: bool = False
    #: 人脸凭证或服务的异常提示（系统写入；空＝正常）
    learn_face_warning: str = ""

    # ── 归档固化 ──
    #: 固化总开关：签字观测、归档 PDF 冻结随它；每日锚定另需配 TSA 地址
    freeze_enabled: bool = True
    #: RFC3161 时间戳服务地址；空＝不做每日锚定
    freeze_tsa_url: str = ""
    #: 每日锚定的时刻
    freeze_daily_time: dtime = DEFAULT_FREEZE_TIME
    #: 锚定轮最近一次跑的日期（空＝还没跑过）
    freeze_last_run_date: str = ""

    # ── 责任书在线签发（R1）──
    #: 责任书签发总开关：关时全部责任书调度步骤空转
    resp_enabled: bool = False
    #: 独立 Base「责任书签署」的 app_token：空＝没做责任书 bootstrap
    resp_base_app_token: str = ""
    #: 责任书签字表的 table_id
    resp_table_id: str = ""
    #: 「责任书签字人」角色的 id：空＝没做责任书权限初始化
    resp_signer_role_id: str = ""
    #: 新员工三级培训建档完成后自动创建责任书补签任务
    resp_auto_enroll_new: bool = True
    #: 每周自动催办未签者
    resp_reminder_enabled: bool = True
    #: 每周催办的星期（1=周一 … 7=周日）
    resp_reminder_weekday: int = 1
    #: 年度任务定时自动发起（默认关：手动发起为主）
    resp_auto_annual_enabled: bool = False
    #: 年度任务自动发起日期（MM-DD）
    resp_auto_annual_date: str = "01-05"
    #: 责任书输入签字判定阈值（同签字判定的兜底网口径）
    resp_judge_threshold: float = DEFAULT_TYPED_STROKE_THRESHOLD
    #: 每周催办／年度自动发起最近一次跑的日期（空＝还没跑过；年度侧用它判「当年发没发起过」）
    resp_reminder_last_run_date: str = ""

    def exam_enabled_for(self, level_code: str) -> bool:
        """某一级的考试开关是否打开。"""
        return bool(
            getattr(
                self,
                {
                    "company": "exam_company_enabled",
                    "department": "exam_department_enabled",
                    "team": "exam_team_enabled",
                }.get(level_code, ""),
                False,
            )
        )

    def paper_for(self, level_code: str) -> ExamPaper | None:
        """某一级配置的试卷；没配或坏值返回 None。"""
        attr = {
            "company": "exam_company_paper",
            "department": "exam_department_paper",
            "team": "exam_team_paper",
        }.get(level_code)
        return getattr(self, attr, None) if attr else None

    def exam_ready_for(self, level_code: str) -> bool:
        """某一级能不能发起考试：开关开着且试卷配置齐全。"""
        paper = self.paper_for(level_code)
        return self.exam_enabled_for(level_code) and paper is not None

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

    @property
    def access_enabled(self) -> bool:
        """有没有做权限初始化（「员工」角色的 id 已写回）。"""
        return bool(self.employee_role_id)

    @property
    def signer_access_enabled(self) -> bool:
        """有没有做签字权限初始化（「签字人」角色的 id 已写回）。"""
        return bool(self.signer_role_id)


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


def _parse_bounded_int(raw: str, *, bounds: tuple[int, int], default: int) -> int:
    """范围内的整数设置；没配、坏值或范围外都回默认值。"""
    low, high = bounds
    try:
        value = int(raw)
    except ValueError:
        if raw:
            logger.warning("safety 整数设置 %r 不在 %d–%d，已回退默认值", raw, low, high)
        return default
    return value if low <= value <= high else default


def _parse_bounded_float(raw: str, *, bounds: tuple[float, float], default: float) -> float:
    """范围内的小数设置；没配、坏值或范围外都回默认值。"""
    low, high = bounds
    try:
        value = float(raw)
    except ValueError:
        if raw:
            logger.warning("safety 小数设置 %r 不在 %s–%s，已回退默认值", raw, low, high)
        return default
    return value if low <= value <= high else default


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in {"true", "1", "yes", "on"}


def _parse_bool_or(raw: str, *, default: bool) -> bool:
    """布尔设置；没配或不是真假文本都回默认值（不猜）。"""
    text = raw.strip()
    if not text:
        return default
    lowered = text.lower()
    if lowered in {"true", "1", "yes", "on"}:
        return True
    if lowered in {"false", "0", "no", "off"}:
        return False
    logger.warning("safety 布尔设置 %r 不是真假文本，已回退默认值", raw)
    return default


def _parse_clock(raw: str, key: str, default: dtime) -> dtime:
    """时刻文本（HH:MM）；没配或配坏了回退默认值。"""
    text = raw.strip()
    if not text:
        return default
    try:
        return dtime.fromisoformat(text)
    except ValueError:
        logger.warning("safety 模块设置 %s 不是合法时刻 %r，已回退默认值", key, text)
        return default


def _parse_enum(raw: str, *, key: str, options: tuple[str, ...], default: str) -> str:
    """枚举设置；没配或不在选项里回默认值。"""
    text = raw.strip()
    if not text:
        return default
    if text in options:
        return text
    logger.warning("safety 模块设置 %s 不是合法取值 %r，已回退默认值", key, text)
    return default


def settings_from_kv(kv: Mapping[str, str]) -> SafetySettings:
    """从设置键值构造类型化设置；缺失键与坏值一律回退默认值（纯函数，便于预演）。"""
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

    papers = {
        code: _parse_paper(kv.get(key, ""), key)
        for code, key in EXAM_PAPER_KEYS.items()
    }

    return SafetySettings(
        enabled_date=enabled_date,
        gray_departments=_parse_gray_departments(kv.get(KEY_GRAY_DEPARTMENTS, "")),
        pass_score=_parse_pass_score(kv.get(KEY_PASS_SCORE, "").strip()),
        pass_score_version=kv.get(KEY_PASS_SCORE_VERSION, "").strip()
        or DEFAULT_PASS_SCORE_VERSION,
        remind_days=_parse_remind_days(kv.get(KEY_REMIND_DAYS, "")),
        push_enabled=_parse_bool(kv.get(KEY_PUSH_ENABLED, "")),
        quiet_start=_parse_clock(kv.get(KEY_QUIET_START, ""), KEY_QUIET_START, DEFAULT_QUIET_START),
        quiet_end=_parse_clock(kv.get(KEY_QUIET_END, ""), KEY_QUIET_END, DEFAULT_QUIET_END),
        company_trainer_name=normalize_name(kv.get(KEY_COMPANY_TRAINER, "")),
        default_dept_officer_name=normalize_name(kv.get(KEY_DEFAULT_OFFICER, "")),
        correction_recipient_name=normalize_name(kv.get(KEY_CORRECTION_RECIPIENT, "")),
        correction_recipient_employee_no=kv.get(KEY_CORRECTION_RECIPIENT_NO, "").strip(),
        correction_recipient_warning=kv.get(KEY_CORRECTION_RECIPIENT_WARNING, "").strip(),
        followup_daily_time=_parse_clock(
            kv.get(KEY_FOLLOWUP_DAILY_TIME, ""), KEY_FOLLOWUP_DAILY_TIME, DEFAULT_FOLLOWUP_TIME
        ),
        followup_repeat_days=_parse_bounded_int(
            kv.get(KEY_FOLLOWUP_REPEAT_DAYS, "").strip(),
            bounds=(0, 90),
            default=DEFAULT_FOLLOWUP_REPEAT_DAYS,
        ),
        followup_unreached_days=_parse_bounded_int(
            kv.get(KEY_FOLLOWUP_UNREACHED_DAYS, "").strip(),
            bounds=FOLLOWUP_DAY_BOUNDS,
            default=DEFAULT_FOLLOWUP_UNREACHED_DAYS,
        ),
        followup_team_confirm_days=_parse_bounded_int(
            kv.get(KEY_FOLLOWUP_TEAM_CONFIRM_DAYS, "").strip(),
            bounds=FOLLOWUP_DAY_BOUNDS,
            default=DEFAULT_FOLLOWUP_TEAM_CONFIRM_DAYS,
        ),
        followup_task_days=_parse_bounded_int(
            kv.get(KEY_FOLLOWUP_TASK_DAYS, "").strip(),
            bounds=FOLLOWUP_DAY_BOUNDS,
            default=DEFAULT_FOLLOWUP_TASK_DAYS,
        ),
        followup_complete_days=_parse_bounded_int(
            kv.get(KEY_FOLLOWUP_COMPLETE_DAYS, "").strip(),
            bounds=FOLLOWUP_DAY_BOUNDS,
            default=DEFAULT_FOLLOWUP_COMPLETE_DAYS,
        ),
        followup_exam_hours=_parse_bounded_int(
            kv.get(KEY_FOLLOWUP_EXAM_HOURS, "").strip(),
            bounds=FOLLOWUP_HOUR_BOUNDS,
            default=DEFAULT_FOLLOWUP_EXAM_HOURS,
        ),
        followup_no_exam_days=_parse_bounded_int(
            kv.get(KEY_FOLLOWUP_NO_EXAM_DAYS, "").strip(),
            bounds=FOLLOWUP_DAY_BOUNDS,
            default=DEFAULT_FOLLOWUP_NO_EXAM_DAYS,
        ),
        followup_score_error_hours=_parse_bounded_int(
            kv.get(KEY_FOLLOWUP_SCORE_ERROR_HOURS, "").strip(),
            bounds=FOLLOWUP_HOUR_BOUNDS,
            default=DEFAULT_FOLLOWUP_SCORE_ERROR_HOURS,
        ),
        followup_sign_hours=_parse_bounded_int(
            kv.get(KEY_FOLLOWUP_SIGN_HOURS, "").strip(),
            bounds=FOLLOWUP_HOUR_BOUNDS,
            default=DEFAULT_FOLLOWUP_SIGN_HOURS,
        ),
        followup_work_cert_hours=_parse_bounded_int(
            kv.get(KEY_FOLLOWUP_WORK_CERT_HOURS, "").strip(),
            bounds=FOLLOWUP_HOUR_BOUNDS,
            default=DEFAULT_FOLLOWUP_WORK_CERT_HOURS,
        ),
        followup_last_run_date=kv.get(KEY_FOLLOWUP_LAST_RUN_DATE, "").strip(),
        score_fetch_error_at=kv.get(KEY_EXAM_LAST_SCORE_FETCH_ERROR_AT, "").strip(),
        bitable_app_token=kv.get(KEY_BITABLE_APP_TOKEN, "").strip(),
        employee_role_id=kv.get(KEY_EMPLOYEE_ROLE_ID, "").strip(),
        access_setup_error=kv.get(KEY_ACCESS_SETUP_ERROR, "").strip(),
        bitable_table_ids=table_ids,
        bitable_field_ids=field_ids,
        exam_company_enabled=_parse_bool(kv.get(KEY_EXAM_COMPANY_ENABLED, "")),
        exam_department_enabled=_parse_bool(kv.get(KEY_EXAM_DEPARTMENT_ENABLED, "")),
        exam_team_enabled=_parse_bool(kv.get(KEY_EXAM_TEAM_ENABLED, "")),
        exam_company_paper=papers.get("company"),
        exam_department_paper=papers.get("department"),
        exam_team_paper=papers.get("team"),
        exam_retake_limit=_parse_bounded_int(
            kv.get(KEY_EXAM_RETAKE_LIMIT, "").strip(),
            bounds=RETAKE_LIMIT_BOUNDS,
            default=DEFAULT_RETAKE_LIMIT,
        ),
        exam_retake_cooldown_hours=_parse_bounded_int(
            kv.get(KEY_EXAM_RETAKE_COOLDOWN_HOURS, "").strip(),
            bounds=RETAKE_COOLDOWN_BOUNDS,
            default=DEFAULT_RETAKE_COOLDOWN_HOURS,
        ),
        exam_check_warning=kv.get(KEY_EXAM_CHECK_WARNING, "").strip(),
        signer_role_id=kv.get(KEY_SIGNER_ROLE_ID, "").strip(),
        typed_stroke_threshold=_parse_bounded_float(
            kv.get(KEY_SIGN_TYPED_THRESHOLD, "").strip(),
            bounds=TYPED_THRESHOLD_BOUNDS,
            default=DEFAULT_TYPED_STROKE_THRESHOLD,
        ),
        typed_uncertain_band=_parse_bounded_float(
            kv.get(KEY_SIGN_TYPED_UNCERTAIN_BAND, "").strip(),
            bounds=TYPED_UNCERTAIN_BAND_BOUNDS,
            default=DEFAULT_TYPED_UNCERTAIN_BAND,
        ),
        sign_max_returns=_parse_bounded_int(
            kv.get(KEY_SIGN_MAX_RETURNS, "").strip(),
            bounds=MAX_RETURNS_BOUNDS,
            default=DEFAULT_MAX_RETURNS,
        ),
        learn_daily_hour_cap=_parse_bounded_int(
            kv.get(KEY_LEARN_DAILY_HOUR_CAP, "").strip(),
            bounds=LEARN_DAILY_HOUR_CAP_BOUNDS,
            default=DEFAULT_LEARN_DAILY_HOUR_CAP,
        ),
        learn_challenge_interval_minutes=_parse_bounded_int(
            kv.get(KEY_LEARN_CHALLENGE_INTERVAL_MINUTES, "").strip(),
            bounds=LEARN_CHALLENGE_INTERVAL_MINUTES_BOUNDS,
            default=DEFAULT_LEARN_CHALLENGE_INTERVAL_MINUTES,
        ),
        learn_challenge_timeout_seconds=_parse_bounded_int(
            kv.get(KEY_LEARN_CHALLENGE_TIMEOUT_SECONDS, "").strip(),
            bounds=LEARN_CHALLENGE_TIMEOUT_SECONDS_BOUNDS,
            default=DEFAULT_LEARN_CHALLENGE_TIMEOUT_SECONDS,
        ),
        learn_max_upload_mb=_parse_bounded_int(
            kv.get(KEY_LEARN_MAX_UPLOAD_MB, "").strip(),
            bounds=LEARN_MAX_UPLOAD_MB_BOUNDS,
            default=DEFAULT_LEARN_MAX_UPLOAD_MB,
        ),
        learn_assign_deadline_days=_parse_bounded_int(
            kv.get(KEY_LEARN_ASSIGN_DEADLINE_DAYS, "").strip(),
            bounds=LEARN_ASSIGN_DEADLINE_DAYS_BOUNDS,
            default=DEFAULT_LEARN_ASSIGN_DEADLINE_DAYS,
        ),
        learn_auto_assign_by_level=_parse_bool_or(
            kv.get(KEY_LEARN_AUTO_ASSIGN_BY_LEVEL, ""), default=True
        ),
        learn_gate_required=_parse_bool_or(kv.get(KEY_LEARN_GATE_REQUIRED, ""), default=True),
        followup_learn_days=_parse_bounded_int(
            kv.get(KEY_FOLLOWUP_LEARN_DAYS, "").strip(),
            bounds=(1, 90),
            default=DEFAULT_FOLLOWUP_LEARN_DAYS,
        ),
        learn_face_mode=_parse_enum(
            kv.get(KEY_LEARN_FACE_MODE, ""),
            key=KEY_LEARN_FACE_MODE,
            options=LEARN_FACE_MODES,
            default=DEFAULT_LEARN_FACE_MODE,
        ),
        learn_face_interval_minutes=_parse_bounded_int(
            kv.get(KEY_LEARN_FACE_INTERVAL_MINUTES, "").strip(),
            bounds=LEARN_FACE_INTERVAL_MINUTES_BOUNDS,
            default=DEFAULT_LEARN_FACE_INTERVAL_MINUTES,
        ),
        learn_face_liveness=_parse_bool_or(kv.get(KEY_LEARN_FACE_LIVENESS, ""), default=True),
        learn_face_threshold=_parse_bounded_int(
            kv.get(KEY_LEARN_FACE_THRESHOLD, "").strip(),
            bounds=LEARN_FACE_THRESHOLD_BOUNDS,
            default=DEFAULT_LEARN_FACE_THRESHOLD,
        ),
        learn_snapshot_retention_days=_parse_bounded_int(
            kv.get(KEY_LEARN_SNAPSHOT_RETENTION_DAYS, "").strip(),
            bounds=LEARN_SNAPSHOT_RETENTION_DAYS_BOUNDS,
            default=DEFAULT_LEARN_SNAPSHOT_RETENTION_DAYS,
        ),
        learn_enroll_id_check=_parse_bool_or(kv.get(KEY_LEARN_ENROLL_ID_CHECK, ""), default=False),
        learn_face_warning=kv.get(KEY_LEARN_FACE_WARNING, "").strip(),
        freeze_enabled=_parse_bool_or(kv.get(KEY_FREEZE_ENABLED, ""), default=True),
        freeze_tsa_url=kv.get(KEY_FREEZE_TSA_URL, "").strip(),
        freeze_daily_time=_parse_clock(
            kv.get(KEY_FREEZE_DAILY_TIME, ""), KEY_FREEZE_DAILY_TIME, DEFAULT_FREEZE_TIME
        ),
        freeze_last_run_date=kv.get(KEY_FREEZE_LAST_RUN_DATE, "").strip(),
        resp_enabled=_parse_bool_or(kv.get(KEY_RESP_ENABLED, ""), default=False),
        resp_base_app_token=kv.get(KEY_RESP_BASE_APP_TOKEN, "").strip(),
        resp_table_id=kv.get(KEY_RESP_TABLE_ID, "").strip(),
        resp_signer_role_id=kv.get(KEY_RESP_SIGNER_ROLE_ID, "").strip(),
        resp_auto_enroll_new=_parse_bool_or(kv.get(KEY_RESP_AUTO_ENROLL_NEW, ""), default=True),
        resp_reminder_enabled=_parse_bool_or(kv.get(KEY_RESP_REMINDER_ENABLED, ""), default=True),
        resp_reminder_weekday=_parse_bounded_int(
            kv.get(KEY_RESP_REMINDER_WEEKDAY, "").strip(),
            bounds=RESP_REMINDER_WEEKDAY_BOUNDS,
            default=1,
        ),
        resp_auto_annual_enabled=_parse_bool_or(
            kv.get(KEY_RESP_AUTO_ANNUAL_ENABLED, ""), default=False
        ),
        resp_auto_annual_date=kv.get(KEY_RESP_AUTO_ANNUAL_DATE, "").strip() or "01-05",
        resp_judge_threshold=_parse_bounded_float(
            kv.get(KEY_RESP_JUDGE_THRESHOLD, "").strip(),
            bounds=TYPED_THRESHOLD_BOUNDS,
            default=DEFAULT_TYPED_STROKE_THRESHOLD,
        ),
        resp_reminder_last_run_date=kv.get(KEY_RESP_REMINDER_LAST_RUN_DATE, "").strip(),
    )


def _parse_paper(raw: str, key: str) -> ExamPaper | None:
    return ExamPaper.from_dict(_parse_json(raw, key), key=key)


async def load_settings(db: AsyncSession) -> SafetySettings:
    """读取模块设置，缺失键与坏值一律回退默认值。"""
    return settings_from_kv(await repository.load_raw_settings(db))
