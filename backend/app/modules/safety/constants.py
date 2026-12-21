"""安全模块的固定口径：级次、状态值、异常标记码。

培训不拆课次：每级一份内容清单加一个应修学时，合计 72 学时（全员）。
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime, timedelta
from datetime import time as dtime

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

# ── 发卡出口的发送状态 ──
DELIVERY_PENDING = "pending"  # 待发（含退避等待中）
DELIVERY_SENDING = "sending"  # 发送中
DELIVERY_SENT = "sent"  # 已发
DELIVERY_UNREACHABLE = "unreachable"  # 收件人没有飞书账号
DELIVERY_FAILED = "failed"  # 重试耗尽
DELIVERY_LOST = "lost"  # 发出请求后结果不明，不自动重发
DELIVERY_SUPERSEDED = "superseded"  # 已作废：培训师变更后另发了新卡，这张再被点击按过期处理
#: 调度统计里「推送开关没打开」的跳过原因
PUSH_OFF_REASON = "推送开关未打开"

# ── 卡片类型与受众 ──
CARD_WELCOME = "welcome"  # 欢迎卡（员工）
CARD_TASK = "task"  # 任务卡（各级培训师；公司级／部门级／班组级共用）
CARD_NOTICE = "notice"  # 上课通知卡（员工）
CARD_TEAM_CONFIRM = "team_confirm"  # 班组级确认卡（部门级培训师）
CARD_CORRECTION = "correction"  # 待补正卡（安环科）
CARD_RESULT = "result"  # 结果卡：原地更新不了原卡时补发给操作人
CARD_EXAM_INVITE = "exam_invite"  # 考试邀请卡（员工；补考用同型卡，类型区分留 05 卡）
CARD_EXAM_RESULT = "exam_result"  # 成绩卡（员工；合格／不合格）
CARD_SIGN = "sign"  # 签字卡（员工／培训师；退回卡用同型卡加原因行）
CARD_WORK_CERT = "work_cert"  # 上岗证卡（部门经理）
CARD_LEARN_TASK = "learn_task"  # 学习任务卡（员工；L2 在线学习，指向 /learn 页）
CARD_RESP_SIGN = "resp_sign"  # 责任书签署卡（应签人本人；深链直达责任书签字表那一行）
CARD_RESP_RETURNED = "resp_returned"  # 责任书退回卡（输入签字被清除，请本人手写重签）
CARD_RESP_NOTICE = "resp_notice"  # 责任书通知卡（安环科收件人；年度任务自动发起等）

#: 卡片类型的中文名（留痕原因、接口与页面共用）
CARD_NAMES: dict[str, str] = {
    CARD_WELCOME: "欢迎卡",
    CARD_TASK: "确定培训时间卡",
    CARD_NOTICE: "上课通知卡",
    CARD_TEAM_CONFIRM: "班组级确认卡",
    CARD_CORRECTION: "待补正卡",
    CARD_RESULT: "结果卡",
    CARD_EXAM_INVITE: "考试邀请卡",
    CARD_EXAM_RESULT: "成绩卡",
    CARD_SIGN: "签字卡",
    CARD_WORK_CERT: "上岗证卡",
    CARD_RESP_SIGN: "责任书签署卡",
    CARD_RESP_RETURNED: "责任书退回卡",
    CARD_RESP_NOTICE: "责任书通知卡",
}

AUDIENCE_EMPLOYEE = "employee"
AUDIENCE_COMPANY_TRAINER = "company_trainer"
AUDIENCE_DEPT_TRAINER = "dept_trainer"
AUDIENCE_TEAM_TRAINER = "team_trainer"
AUDIENCE_DEPT_MANAGER = "dept_manager"
AUDIENCE_SAFETY_OFFICE = "safety_office"
AUDIENCE_RESULT = "result"  # 结果卡：收件人在入队时就定好，写在卡片参数里

#: 受众 → 档案上这个人的飞书账号字段（发卡时按它取收件人；结果卡的收件人在卡片参数里，不在这张表上）
AUDIENCE_ACCOUNT_FIELDS: dict[str, str] = {
    AUDIENCE_EMPLOYEE: "feishu_user_id",
    AUDIENCE_COMPANY_TRAINER: "company_trainer_feishu_user_id",
    AUDIENCE_DEPT_TRAINER: "department_trainer_feishu_user_id",
    AUDIENCE_TEAM_TRAINER: "team_trainer_feishu_user_id",
    AUDIENCE_DEPT_MANAGER: "department_manager_feishu_user_id",
}

#: 受众 → 档案上这个人的姓名字段（留痕记「谁点的」、卡片上的称呼都用它）
AUDIENCE_NAME_FIELDS: dict[str, str] = {
    AUDIENCE_EMPLOYEE: "name",
    AUDIENCE_COMPANY_TRAINER: "company_trainer_name",
    AUDIENCE_DEPT_TRAINER: "department_trainer_name",
    AUDIENCE_TEAM_TRAINER: "team_trainer_name",
    AUDIENCE_DEPT_MANAGER: "department_manager_name",
}

#: 受众在卡片和待补正卡上的称呼
AUDIENCE_LABELS: dict[str, str] = {
    AUDIENCE_EMPLOYEE: "员工",
    AUDIENCE_COMPANY_TRAINER: "公司级培训师",
    AUDIENCE_DEPT_TRAINER: "部门级培训师",
    AUDIENCE_TEAM_TRAINER: "班组级培训负责人",
    AUDIENCE_DEPT_MANAGER: "部门经理",
    AUDIENCE_SAFETY_OFFICE: "安环科",
}

# ── 卡片上按钮的动作名（写在按钮 value 的 "a" 里；普通按钮的回调不回传 name，只能按它路由） ──
ACTION_CONFIRM_SCHEDULE = "confirm_schedule"  # 确定培训时间卡：确定选中的培训日（M6 取代约课）
ACTION_COMPLETE = "complete"  # 确定培训时间卡：培训已完成
ACTION_ACK = "ack"  # 上课通知卡：收到
ACTION_CONFIRM_TEAM = "confirm_team"  # 班组级确认卡：从候选里确认负责人
ACTION_ASSIGN_TEAM = "assign_team"  # 班组级确认卡：指定他人（填姓名）

#: 发给员工的卡：这些卡触达不了时，总状态显示「触达失败」
EMPLOYEE_CARD_TYPES: frozenset[str] = frozenset(
    {CARD_WELCOME, CARD_NOTICE, CARD_EXAM_INVITE, CARD_EXAM_RESULT, CARD_SIGN, CARD_LEARN_TASK}
)
#: 算「触达不了」的发送状态
UNREACHED_DELIVERY_STATUSES: frozenset[str] = frozenset(
    {DELIVERY_UNREACHABLE, DELIVERY_FAILED}
)

# ── 发送重试与复查 ──
#: 发送失败后的重试间隔；首次发送之后再重试这么多次，用尽标「失败」
SEND_RETRY_BACKOFF: tuple[timedelta, ...] = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(hours=1),
    timedelta(hours=3),
    timedelta(hours=6),
    timedelta(hours=12),
    timedelta(hours=24),
)
MAX_SEND_ATTEMPTS = 1 + len(SEND_RETRY_BACKOFF)
#: 「无法触达」的卡隔多久再看一次账号有没有补上
UNREACHABLE_RECHECK_INTERVAL = timedelta(minutes=15)
#: 停在「发送中」超过这么久：发出请求后进程崩溃，结果不明，标「丢失」
SEND_CLAIM_TIMEOUT = timedelta(minutes=10)
#: 发卡接口返回「账号不存在」的业务码（2026-12-07 真机实测）
UNKNOWN_USER_CODE = 99992360
#: 中转表查看权限授予失败后最多尝试这么多次，用尽标异常
ACCESS_MAX_ATTEMPTS = 5

#: 欢迎卡的静默时段（只有欢迎卡受约束）；两个时刻相等＝不设静默时段
DEFAULT_QUIET_START = dtime(21, 0)
DEFAULT_QUIET_END = dtime(9, 0)

#: 排序兜底下界（带时区）：库里读出的时间是 aware，拿 naive 的 datetime.min 比会炸（M5 顺手修 6）
TIME_FLOOR = datetime(1970, 1, 1, tzinfo=UTC)

# ── 卡片回调事件的处理状态 ──
EVENT_RECEIVED = "received"  # 已入库，待处理
EVENT_PROCESSING = "processing"  # 处理中
EVENT_DONE = "done"  # 已处理
EVENT_REJECTED = "rejected"  # 已拒绝（不是本人、已处理过、不认识的操作等）
EVENT_FAILED = "failed"  # 处理出错，等待重试
EVENT_DEAD = "dead"  # 重试耗尽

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

# ── 级次状态（待启动 → 待确认时间 → 培训中 → … → 已完成；M6 起取代「待约课」）──
LEVEL_PENDING_START = "待启动"
LEVEL_PENDING_SCHEDULE = "待约课"
#: M6：预选已生成、等培训师「确定培训时间」（取代「待约课」的推进语义）
LEVEL_PENDING_CONFIRM = "待确认时间"
LEVEL_TRAINING = "培训中"
LEVEL_PENDING_EXAM = "待考试"
LEVEL_PENDING_RESULT = "待成绩回流"
LEVEL_PENDING_RETAKE = "待补考"
LEVEL_PENDING_SIGN = "待签字"
LEVEL_COMPLETED = "已完成"

# ── 考试（M3）──
#: 一场考试的两次状态：发出邀请等作答 → 取到分
EXAM_PENDING_ANSWER = "待作答"
EXAM_SCORED = "已取分"
#: 旁支：更正「重开考试」作废的场次（token 已被消耗却取不到分，另开新场次推进）
EXAM_VOIDED = "已作废"
#: 考核结果（场次表与中转表口径）
EXAM_RESULT_PASS = "合格"
EXAM_RESULT_FAIL = "不合格"
#: 异常标记里标考试级次的字段名协议（写 exam.<level_code>，读时剥前缀）
EXAM_ISSUE_FIELD_PREFIX = "exam."


def exam_issue_field(level_code: str) -> str:
    """考试异常标记的 field 值，如 exam.company。"""
    return f"{EXAM_ISSUE_FIELD_PREFIX}{level_code}"


def exam_level_of_issue_field(field: str | None) -> str:
    """从异常标记的 field 里取级次 code（不是考试标记时返回空串）。"""
    return (field or "").removeprefix(EXAM_ISSUE_FIELD_PREFIX)


# ── 签字（M4）──
#: 签字的三个角色面：每级两行（受教育人＝员工、教育人＝该级培训师），上岗证一行（部门经理）
SIGN_ROLE_EDUCATEE = "educatee"
SIGN_ROLE_EDUCATOR = "educator"
SIGN_ROLE_MANAGER = "manager"
#: 上岗证签字点的级次值（平台签字记录与签字表「级次」列都用它，不是三级之一）
SIGN_LEVEL_WORK_CERT = "work_cert"

SIGN_ROLE_NAMES: dict[str, str] = {
    SIGN_ROLE_EDUCATEE: "受教育人",
    SIGN_ROLE_EDUCATOR: "教育人",
    SIGN_ROLE_MANAGER: "部门经理",
}

# ── 人员档案表（M6 三表合一）──
#: 中转表只剩一张「人员档案表」：一人一行，培训记录＋七个签字＋批准上岗日期全在一条记录
PERSON_TABLE_NAME = "人员档案表"
#: 每级培训天数（每天 8 学时：公司 8、部门 16、班组 48，总 72 小时）
LEVEL_DAY_COUNTS: dict[str, int] = {
    Level.COMPANY.value: 1,
    Level.DEPARTMENT.value: 2,
    Level.TEAM.value: 6,
}
#: 签字点 → 人员档案表的签字附件字段名（一人一行，七个签字字段）
PERSON_SIGN_FIELDS: dict[tuple[str, str], str] = {
    (Level.COMPANY.value, SIGN_ROLE_EDUCATEE): "公司级受教育人签字",
    (Level.COMPANY.value, SIGN_ROLE_EDUCATOR): "公司级教育人签字",
    (Level.DEPARTMENT.value, SIGN_ROLE_EDUCATEE): "部门级受教育人签字",
    (Level.DEPARTMENT.value, SIGN_ROLE_EDUCATOR): "部门级教育人签字",
    (Level.TEAM.value, SIGN_ROLE_EDUCATEE): "班组级受教育人签字",
    (Level.TEAM.value, SIGN_ROLE_EDUCATOR): "班组级教育人签字",
    (SIGN_LEVEL_WORK_CERT, SIGN_ROLE_MANAGER): "上岗证签字",
}


def person_sign_field(level_code: str, sign_role: str) -> str:
    """签字点在人员档案表上的签字附件字段名；未知的点返回空串。"""
    return PERSON_SIGN_FIELDS.get((level_code, sign_role), "")

#: 签字记录的状态：待建行 → 待签 → 已取证；旁支：不一致（修改人不符或行被改）、已作废（换签字人）
SIGN_ROW_PENDING = "待建行"
SIGN_PENDING_SIGN = "待签"
SIGN_CAPTURED = "已取证"
SIGN_MISMATCHED = "不一致"
SIGN_VOIDED = "已作废"

#: 异常标记里标签字点的字段名协议（写 sign.<level>.<role>，读时剥前缀）
SIGN_ISSUE_FIELD_PREFIX = "sign."


def sign_issue_field(level_code: str, sign_role: str) -> str:
    """签字异常标记的 field 值，如 sign.company.educatee。"""
    return f"{SIGN_ISSUE_FIELD_PREFIX}{level_code}.{sign_role}"


def sign_point_of_issue_field(field: str | None) -> tuple[str, str]:
    """从异常标记的 field 里取（级次 code, 签字角色）；不是签字标记时返回空串。"""
    rest = (field or "").removeprefix(SIGN_ISSUE_FIELD_PREFIX)
    level, _, role = rest.partition(".")
    return (level, role) if level and role else ("", "")


class Issue(enum.StrEnum):
    """档案的异常标记码：建档或更正时发现的、需要安环科关注的情况。"""

    EMPLOYEE_FEISHU_UNRESOLVED = "EMPLOYEE_FEISHU_UNRESOLVED"
    COMPANY_TRAINER_UNSET = "COMPANY_TRAINER_UNSET"
    COMPANY_TRAINER_FEISHU_UNRESOLVED = "COMPANY_TRAINER_FEISHU_UNRESOLVED"
    DEPT_OFFICER_MISSING = "DEPT_OFFICER_MISSING"
    DEPT_OFFICER_DELEGATED = "DEPT_OFFICER_DELEGATED"
    DEPT_OFFICER_FEISHU_UNRESOLVED = "DEPT_OFFICER_FEISHU_UNRESOLVED"
    DEPT_MANAGER_MISSING = "DEPT_MANAGER_MISSING"
    DEPT_MANAGER_FEISHU_UNRESOLVED = "DEPT_MANAGER_FEISHU_UNRESOLVED"
    TEAM_TRAINER_FEISHU_UNRESOLVED = "TEAM_TRAINER_FEISHU_UNRESOLVED"
    TEAM_CANDIDATES_NOT_FOUND = "TEAM_CANDIDATES_NOT_FOUND"
    TEAM_CANDIDATE_FALLBACK_MANAGER = "TEAM_CANDIDATE_FALLBACK_MANAGER"
    DIRECT_MANAGER_AMBIGUOUS = "DIRECT_MANAGER_AMBIGUOUS"
    EXAM_RETAKE_EXHAUSTED = "EXAM_RETAKE_EXHAUSTED"
    ACCESS_NOT_GRANTED = "ACCESS_NOT_GRANTED"
    SIGN_ROW_NOT_BUILT = "SIGN_ROW_NOT_BUILT"
    SIGN_ACCESS_NOT_GRANTED = "SIGN_ACCESS_NOT_GRANTED"
    SIGN_TYPED_REJECTED = "SIGN_TYPED_REJECTED"
    SIGN_MISMATCHED = "SIGN_MISMATCHED"
    SIGN_IMAGE_UNREADABLE = "SIGN_IMAGE_UNREADABLE"


ISSUE_MESSAGES: dict[Issue, str] = {
    Issue.EMPLOYEE_FEISHU_UNRESOLVED: "员工飞书身份未解析",
    Issue.COMPANY_TRAINER_UNSET: "未配置公司级培训师",
    Issue.COMPANY_TRAINER_FEISHU_UNRESOLVED: "公司级培训师飞书身份未解析",
    Issue.DEPT_OFFICER_MISSING: "部门未配置分管安全员，待补正",
    Issue.DEPT_OFFICER_DELEGATED: "部门未配置分管安全员，由默认分管安全员代行",
    Issue.DEPT_OFFICER_FEISHU_UNRESOLVED: "部门级培训师飞书身份未解析",
    Issue.DEPT_MANAGER_MISSING: "部门未配置负责人",
    Issue.DEPT_MANAGER_FEISHU_UNRESOLVED: "部门经理飞书身份未解析",
    Issue.TEAM_TRAINER_FEISHU_UNRESOLVED: "班组级培训负责人飞书身份未解析",
    Issue.TEAM_CANDIDATES_NOT_FOUND: "未找到班组级培训师候选",
    Issue.TEAM_CANDIDATE_FALLBACK_MANAGER: "未找到同工序班长，候选取自直属上级",
    Issue.DIRECT_MANAGER_AMBIGUOUS: "直属上级重名或不在员工表，候选只有姓名",
    Issue.EXAM_RETAKE_EXHAUSTED: "考试补考次数已用完仍不合格，待安环科安排线下重新培训",
    Issue.ACCESS_NOT_GRANTED: f"中转表查看权限授予失败（已重试 {ACCESS_MAX_ATTEMPTS} 次）",
    Issue.SIGN_ROW_NOT_BUILT: "签字表建行失败（已重试用尽），待安环科处理",
    Issue.SIGN_ACCESS_NOT_GRANTED: "签字表查看权限授予失败（已重试用尽），待安环科处理",
    Issue.SIGN_TYPED_REJECTED: "签字被判定为输入签字并多次退回，待安环科处理",
    Issue.SIGN_MISMATCHED: "签字记录的修改人与应签人不一致或行内容被改，待安环科处理",
    Issue.SIGN_IMAGE_UNREADABLE: "签名图无法读取（文件损坏或超限），待当事人重签",
}


def make_issue(code: Issue, field: str | None = None) -> dict[str, str | None]:
    """一条异常标记：``{"code", "message", "field"}``。"""
    return {"code": code.value, "message": ISSUE_MESSAGES[code], "field": field}


# ── 在线学习（L1；课程库与媒体处理管线，学习与计时在 L2）──
#: 课程带级次标签：三级之外还有「通用」（不挂在某一级的课）
LEARN_LEVEL_TAGS: tuple[str, ...] = ("company", "department", "team", "common")

COURSE_DRAFT = "draft"  # 草稿
COURSE_PUBLISHED = "published"  # 已发布
COURSE_UNPUBLISHED = "unpublished"  # 已下架
COURSE_STATUS_NAMES: dict[str, str] = {
    COURSE_DRAFT: "草稿",
    COURSE_PUBLISHED: "已发布",
    COURSE_UNPUBLISHED: "已下架",
}

LESSON_VIDEO = "video"  # 视频小节
LESSON_DOC = "doc"  # 教材小节（PDF、图片）

# ── 媒体处理状态（六态固定）──
MEDIA_UPLOADING = "uploading"  # 上传中
MEDIA_PENDING = "pending"  # 待处理
MEDIA_PROCESSING = "processing"  # 处理中
MEDIA_READY = "ready"  # 就绪
MEDIA_UNTRANSCODED = "untranscoded"  # 未转码（无 ffmpeg 环境，原片可播）
MEDIA_FAILED = "failed"  # 处理失败（重试耗尽）
#: 终态（处理任务不再扫）
MEDIA_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {MEDIA_READY, MEDIA_UNTRANSCODED, MEDIA_FAILED}
)
#: 可发布／可挂上已发布课程的媒体状态
MEDIA_PUBLISHABLE_STATUSES: frozenset[str] = frozenset({MEDIA_READY, MEDIA_UNTRANSCODED})
#: 还在处理链路里走的状态（列表页「转码中 n/m」与轮询的判断用；不含 failed）
MEDIA_IN_FLIGHT_STATUSES: frozenset[str] = frozenset(
    {MEDIA_UPLOADING, MEDIA_PENDING, MEDIA_PROCESSING}
)

# ── 在线学习 · 学习任务（L2）──
ASSIGNMENT_NOT_STARTED = "not_started"  # 还没开过会话
ASSIGNMENT_IN_PROGRESS = "in_progress"  # 开过会话但没学完
ASSIGNMENT_COMPLETED = "completed"  # 全部小节学完（「逾期完成」由时间对比得出，不存列）
ASSIGNMENT_RECALLED = "recalled"  # 已撤回（可再指派新一轮）
#: 未完成的任务状态（门槛/催办/「未完成唯一」索引的统一口径）
ASSIGNMENT_OPEN_STATUSES: tuple[str, str] = (ASSIGNMENT_NOT_STARTED, ASSIGNMENT_IN_PROGRESS)
ASSIGNMENT_STATUS_NAMES: dict[str, str] = {
    ASSIGNMENT_NOT_STARTED: "待开始",
    ASSIGNMENT_IN_PROGRESS: "进行中",
    ASSIGNMENT_COMPLETED: "已完成",
    ASSIGNMENT_RECALLED: "已撤回",
}
#: 工人端页签口径：进行中/待开始/已完成（已撤回不出现在工人端）
ASSIGNMENT_VISIBLE_STATUSES: frozenset[str] = frozenset(
    {ASSIGNMENT_NOT_STARTED, ASSIGNMENT_IN_PROGRESS, ASSIGNMENT_COMPLETED}
)

ASSIGNMENT_SOURCE_MANUAL = "manual"  # 管理员手工指派（L2）
ASSIGNMENT_SOURCE_BY_LEVEL = "by_level"  # 按级次自动指派（L3，留位）

# ── 学习会话 ──
SESSION_ACTIVE = "active"  # 进行中（计时）
SESSION_AWAITING_CHALLENGE = "awaiting_challenge"  # 等验证（不计时）
SESSION_PAUSED = "paused"  # 已暂停（验证超时等；恢复不补记）
SESSION_ENDED = "ended"  # 已结束
SESSION_ACTIVE_STATUSES: frozenset[str] = frozenset(
    {SESSION_ACTIVE, SESSION_AWAITING_CHALLENGE, SESSION_PAUSED}
)

SESSION_END_NORMAL = "normal"  # 正常结束（含 2 分钟无心跳的惰性判定）
SESSION_END_PREEMPTED = "preempted"  # 被新会话顶掉
SESSION_END_CHALLENGE_TIMEOUT = "challenge_timeout"  # 验证超时收尾（保留语义，暂停态另存）
SESSION_END_RECALLED = "recalled"  # 任务撤回
SESSION_END_REASONS: frozenset[str | None] = frozenset(
    {SESSION_END_NORMAL, SESSION_END_PREEMPTED, SESSION_END_CHALLENGE_TIMEOUT, SESSION_END_RECALLED, None}
)

# ── 随机验证类型（本期只有点按；人脸 L4 接）──
CHALLENGE_TAP = "tap"
CHALLENGE_FACE = "face"  # L4：开课必核＋间隔随机的人脸核验

# ── 事件类型（learn_events 只追加留痕）──
EVENT_SESSION_STARTED = "session_started"
EVENT_SESSION_ENDED = "session_ended"
EVENT_PREEMPTED = "preempted"
EVENT_CHALLENGE_ISSUED = "challenge_issued"
EVENT_CHALLENGE_PASSED = "challenge_passed"
EVENT_CHALLENGE_TIMEOUT = "challenge_timeout"
EVENT_ABNORMAL_SEEK = "abnormal_seek"
EVENT_DAILY_CAP_REACHED = "daily_cap_reached"
EVENT_LESSON_COMPLETED = "lesson_completed"
EVENT_COURSE_COMPLETED = "course_completed"
EVENT_LATE_COMPLETION = "late_completion"
EVENT_ASSIGNMENT_RECALLED = "assignment_recalled"
EVENT_ASSIGNMENT_RESET = "assignment_reset"

# ── L4 人脸核验 ──
EVENT_FACE_ISSUED = "face_issued"
EVENT_FACE_PASSED = "face_passed"
EVENT_FACE_FAILED = "face_failed"
EVENT_FACE_TIMEOUT = "face_timeout"
EVENT_FACE_CONSENT_ACCEPTED = "face_consent_accepted"
EVENT_FACE_SNAPSHOT_VIEWED = "face_snapshot_viewed"
EVENT_FACE_PROFILE_RESET = "face_profile_reset"

#: 抓拍类型
SNAPSHOT_ENROLL = "enroll"
SNAPSHOT_VERIFY = "verify"
#: 抓拍结果
SNAPSHOT_PASSED = "passed"
SNAPSHOT_FAILED = "failed"
SNAPSHOT_LIVENESS_FAILED = "liveness_failed"

#: 人脸暂停原因（台账「已暂停」显示、任务异常标记的 reason 取值）
FACE_PAUSE_FAILED = "face_failed"
FACE_PAUSE_TIMEOUT = "face_timeout"

#: 会话中一次核验最多提交几次（首拍＋重试 2 次）
FACE_MAX_ATTEMPTS = 3

#: 底照来源（learn_face_profiles.photo_source）：自拍注册 / 员工照片库
PHOTO_SOURCE_SELFIE = "selfie"
PHOTO_SOURCE_LIBRARY = "library"

# ── 责任书在线签发（R1）──
#: 模板状态：启用中（可发起任务）/ 停用（历史引用保留）
RESP_TEMPLATE_ACTIVE = "active"
RESP_TEMPLATE_RETIRED = "retired"
#: 任务类型与状态
RESP_TASK_KIND_ANNUAL = "annual"
RESP_TASK_KIND_ONBOARDING = "onboarding"
RESP_TASK_IN_PROGRESS = "in_progress"
RESP_TASK_COMPLETED = "completed"
RESP_TASK_CLOSED = "closed"
#: 签署记录状态：待建行 → 待签 → 已取证 → 已固化；旁支：不一致、已作废（删行重建）
RESP_STATUS_ROW_PENDING = "待建行"
RESP_STATUS_PENDING_SIGN = "待签"
RESP_STATUS_CAPTURED = "已取证"
RESP_STATUS_FROZEN = "已固化"
RESP_STATUS_INCONSISTENT = "不一致"
RESP_STATUS_VOIDED = "已作废"
#: 适用对象（R1 只做工人；预留上级会签）
RESP_AUDIENCE_WORKER = "worker"
#: 责任书编号前缀
RESP_NO_PREFIX = "RZS"
#: 独立 Base 名（与三级档案 Base 隔离：高级权限/默认角色/角色数上限都互不干扰）
RESP_BASE_NAME = "责任书签署"
#: 责任书签字表（Base 里只有这一张业务表）
RESP_TABLE_NAME = "责任书签字表"
#: 签字人角色（记录规则＝「应签人」包含访问者本人；字段级只放签字可编辑）
RESP_SIGNER_ROLE_NAME = "责任书签字人"

#: 责任书签字表的字段名（bootstrap 建列、建行 payload、角色规则都按名引用）
RESP_FIELD_RESP_NO = "责任书编号"
RESP_FIELD_SIGNER = "应签人"
RESP_FIELD_NAME = "姓名"
RESP_FIELD_DEPARTMENT = "部门"
RESP_FIELD_YEAR = "年度"
RESP_FIELD_TEMPLATE_VERSION = "模板版本"
RESP_FIELD_ATTACHMENT = "责任书文件"
RESP_FIELD_SIGNATURE = "签字"
RESP_FIELD_SIGNED_PDF = "签署责任书"
RESP_FIELD_UPDATED_AT = "最后更新时间"
RESP_FIELD_MODIFIED_BY = "修改人"
