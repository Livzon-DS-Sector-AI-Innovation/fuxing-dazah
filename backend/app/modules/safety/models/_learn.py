"""在线学习的数据表：内容三张（L1）＋学习五张（L2）。

L1：课程、小节、媒体资产——「内容能进来」。小节版本号在换媒体时加一
（L2 据此要求重学），改标题不加。
L2：学习任务、小节进度、学习会话、事件（只追加）、学习记录（按日汇总）。
进度与会话只引用「小节 id＋版本」，版本对不上就当没学过；不得假设旧媒体
文件存在（换下的媒体会被真删）。
无外键约束；软删行不占部分唯一索引；线上内容不折算线下课时口径，
培训时间由服务器按实际记。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.safety.constants import (
    ASSIGNMENT_NOT_STARTED,
    ASSIGNMENT_SOURCE_MANUAL,
    COURSE_DRAFT,
    LESSON_VIDEO,
    MEDIA_UPLOADING,
    PHOTO_SOURCE_SELFIE,
    SESSION_ACTIVE,
)
from app.shared.base_model import BaseModel


class LearnCourse(BaseModel):
    """一门在线课程。"""

    __tablename__ = "learn_courses"
    __table_args__ = (
        Index("ix_safety_learn_courses_status", "status"),
        Index("ix_safety_learn_courses_level_tag", "level_tag"),
        {"schema": "safety"},
    )

    title: Mapped[str] = mapped_column(String(128), nullable=False, comment="课程名称")
    level_tag: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="级次标签（company/department/team/common）"
    )
    is_required: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        comment="必修（true）或选修（false）",
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True, comment="简介")
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=COURSE_DRAFT,
        server_default=COURSE_DRAFT,
        comment="课程状态（draft/published/unpublished）",
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="最近一次发布时间"
    )


class LearnLesson(BaseModel):
    """一个小节：一门课的学习单元，一个小节挂一个媒体。"""

    __tablename__ = "learn_lessons"
    __table_args__ = (
        Index("ix_safety_learn_lessons_course_id", "course_id"),
        {"schema": "safety"},
    )

    course_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        comment="所属课程（learn_courses.id，不建外键）",
    )
    title: Mapped[str] = mapped_column(String(128), nullable=False, comment="小节标题")
    lesson_type: Mapped[str] = mapped_column(
        String(8), nullable=False, comment="小节类型（video/doc）"
    )
    media_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
        comment="挂的媒体（learn_media.id，不建外键；发布前必须已挂）",
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
        comment="小节版本号：换媒体加一（L2 据此要求重学），改标题不加",
    )
    position: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
        comment="同课程内的顺序（1 递增）",
    )


class LearnMedia(BaseModel):
    """一个媒体资产：原片与成品、SHA-256、处理状态机、认领租约。"""

    __tablename__ = "learn_media"
    __table_args__ = (
        Index("ix_safety_learn_media_status", "status"),
        {"schema": "safety"},
    )

    media_type: Mapped[str] = mapped_column(
        String(8), nullable=False, comment="媒体类型（video/doc）"
    )
    original_filename: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="原文件名（safe_filename 后）"
    )
    extension: Mapped[str] = mapped_column(
        String(8), nullable=False, comment="扩展名（mp4/mov/pdf/jpg/jpeg/png）"
    )
    content_type: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="入库 MIME（白名单映射，浏览器值不作依据）"
    )
    size_bytes: Mapped[int] = mapped_column(
        BigInteger, nullable=False, comment="实际字节数（读到的，非声明值）"
    )
    sha256: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="原文件 SHA-256（边读边算）"
    )
    original_key: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="原片存储键 learn/{媒体id}/original.{ext}"
    )
    processed_key: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="成品存储键 learn/{媒体id}/video.mp4；未转码时指向原片键",
    )
    processed_sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="成品 SHA-256（取流 ETag 用）"
    )
    cover_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="封面存储键 learn/{媒体id}/cover.jpg"
    )
    cover_sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="封面 SHA-256（取流 ETag 用）"
    )
    duration_seconds: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="视频时长（秒）"
    )
    width: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="视频或图片宽（像素）"
    )
    height: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="视频或图片高（像素）"
    )
    page_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="PDF 页数"
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=MEDIA_UPLOADING,
        server_default=MEDIA_UPLOADING,
        comment="处理状态（uploading/pending/processing/ready/untranscoded/failed）",
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="已尝试次数（上限 3，用尽标失败）",
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="下次尝试时间（失败退避）"
    )
    last_error: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="最近一次错误摘要（不记整段输出）"
    )
    claim_token: Mapped[str | None] = mapped_column(
        String(36), nullable=True, comment="处理认领号（认领时写入）"
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="认领租约到期时间（超时视为进程被杀）"
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="处理完成时间"
    )
    objects_cleaned_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        comment="软删后存储对象已清理的时间（清理轮的进度标记；为空=待清理）",
    )


class LearnAssignment(BaseModel):
    """一个学习任务：谁、哪门课、截止时间；带档案 id 与级次（L3 汇总用）。

    工号/姓名/部门/课程名/级次/必修都是指派时的快照；「逾期」是按
    deadline_at 算出来的显示状态，不单独存列。
    """

    __tablename__ = "learn_assignments"
    __table_args__ = (
        Index("ix_safety_learn_assignments_employee_no", "employee_no"),
        Index("ix_safety_learn_assignments_course_id", "course_id"),
        Index("ix_safety_learn_assignments_status", "status"),
        # L3 的档案汇总/门槛/催办/进度全部按 archive_id 取数
        Index("ix_safety_learn_assignments_archive_id", "archive_id"),
        # 同人同课同时至多一个「未完成」任务（并发双击也建不出第二条；
        # 已完成/已撤回的不占——新一轮指派、撤回后再指派都允许）
        Index(
            "uq_safety_learn_assignments_open",
            "employee_no",
            "course_id",
            unique=True,
            postgresql_where=text("is_deleted = false AND status IN ('not_started', 'in_progress')"),
        ),
        {"schema": "safety"},
    )

    employee_no: Mapped[str] = mapped_column(String(32), nullable=False, comment="工号（HR 口径）")
    employee_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="姓名（指派时快照）")
    department: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="部门（指派时快照）"
    )
    recipient_feishu_user_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="收件人飞书账号（发卡用；没有平台账号为空）"
    )
    course_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="课程（learn_courses.id，不建外键）"
    )
    course_title: Mapped[str] = mapped_column(String(128), nullable=False, comment="课程名快照")
    level_tag: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="课程级次标签快照（company/department/team/common）"
    )
    is_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false", comment="必修（true）或选修快照"
    )
    archive_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="档案 id（training_archives.id，L3 汇总用；无档案为空）"
    )
    archive_level: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="档案上的级次（课程通用时挂档案当前级）"
    )
    source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=ASSIGNMENT_SOURCE_MANUAL,
        server_default=ASSIGNMENT_SOURCE_MANUAL,
        comment="来源（manual 手工指派 / by_level 按级次自动指派，L3 用）",
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=ASSIGNMENT_NOT_STARTED,
        server_default=ASSIGNMENT_NOT_STARTED,
        comment="任务状态（not_started/in_progress/completed/recalled）",
    )
    deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="截止时间（空＝不设限）"
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="首次开会话时间"
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="完成时间（晚于 deadline 即逾期完成）"
    )
    card_dedupe_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
        comment="发卡去重键版次（重发任务卡时 +1）",
    )
    abnormal_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="标记异常的时间（人脸最终失败/超时暂停时；台账「异常待处理」）"
    )
    abnormal_reason: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="异常原因（face_failed/face_timeout）；管理员「处理」后落 resolved_at"
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="异常处理时间（管理员点「处理」）；非空＝异常已处理"
    )


class LearnLessonProgress(BaseModel):
    """一个任务里一个小节（同一版本）的学习进度：学到哪、记了多少。

    唯一键（任务、小节、小节版本）用部分唯一索引：换媒体版本 +1 后旧行作废、
    新版本另起一行；改标题不加版本（进度不丢）。
    """

    __tablename__ = "learn_lesson_progress"
    __table_args__ = (
        Index(
            "uq_safety_learn_lesson_progress_row",
            "assignment_id",
            "lesson_id",
            "lesson_version",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "safety"},
    )

    assignment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="任务（learn_assignments.id，不建外键）"
    )
    lesson_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="小节（learn_lessons.id，不建外键）"
    )
    lesson_version: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="小节版本（进度按版本判定，版本对不上＝没学过）"
    )
    studied_seconds: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, server_default="0",
        comment="已记入秒数（随心跳累加，浮点——每拍不取整，展示层再取整）",
    )
    video_boundary_seconds: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="视频已看分界线（秒；回看不重复计）"
    )
    doc_last_page: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="教材当前读到页"
    )
    doc_max_page: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="教材读到过的最远页（学完判定用）"
    )
    doc_page_seconds_map: Mapped[dict[str, float] | None] = mapped_column(
        JSON,
        nullable=True,
        comment="每页已累计秒数 {页码: 秒}（每页 180 秒上限的基数；按小节版本累计，翻页/重开不清零）",
    )
    completed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false", comment="是否学完"
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="学完时间"
    )


class LearnSession(BaseModel):
    """一次学习会话：服务器计时的载体；状态全在数据库（后端单进程部署）。

    一次只有一台设备在学：新开会话把这个人其它进行中的会话按「被顶掉」结束。
    验证计数：点按（发出/通过/超时）本期记实；人脸两列 L4 才用，本期恒 0。
    """

    __tablename__ = "learn_sessions"
    __table_args__ = (
        Index(
            "uq_safety_learn_sessions_token",
            "session_token",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        Index("ix_safety_learn_sessions_employee_status", "employee_no", "status"),
        {"schema": "safety"},
    )

    assignment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="任务（learn_assignments.id，不建外键）"
    )
    lesson_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="小节（learn_lessons.id，不建外键）"
    )
    lesson_version: Mapped[int] = mapped_column(Integer, nullable=False, comment="小节版本")
    employee_no: Mapped[str] = mapped_column(String(32), nullable=False, comment="工号")
    session_token: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="对外会话标识（uuid hex；路由按 token＋工号定位）"
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, comment="开始时间"
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="结束时间"
    )
    end_reason: Mapped[str | None] = mapped_column(
        String(24), nullable=True, comment="结束原因（normal/preempted/challenge_timeout/recalled；空＝未结束）"
    )
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="最近一次心跳（2 分钟无心跳按已结束处理）"
    )
    recorded_seconds: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, server_default="0",
        comment="本次会话累计记入秒数（浮点——每拍不取整，展示层再取整）",
    )
    wall_seconds: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, server_default="0", comment="活跃墙钟累计（会话累计≤墙钟×1.05）"
    )
    video_boundary_seconds: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="本次会话推进到的已看分界线"
    )
    doc_page: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="教材当前页")
    doc_page_seconds: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=0,
        server_default="0",
        comment="（已不用）每页 180 秒上限改为「小节总上限＝页数×180」后不再维护",
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=SESSION_ACTIVE,
        server_default=SESSION_ACTIVE,
        comment="会话状态（active/awaiting_challenge/paused/ended）",
    )
    challenge_type: Mapped[str | None] = mapped_column(
        String(8), nullable=True, comment="待验证类型（tap；face L4 接）"
    )
    challenge_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="待验证 id（发出验证时生成）"
    )
    challenge_issued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="验证发出时间"
    )
    challenge_deadline_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="验证时限（超时转暂停）"
    )
    challenge_threshold_seconds: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
        comment="下次验证的有效时长阈值（间隔 ±25% 随机；开会话/验证通过时重掷）",
    )
    challenge_progress_seconds: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=0,
        server_default="0",
        comment="自上次验证（或会话开始）以来累计的有效时长",
    )
    challenge_issued: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="点按验证发出次数"
    )
    challenge_passed: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="点按验证通过次数"
    )
    challenge_timeout: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="点按验证超时次数"
    )
    face_issued: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="人脸核验发出次数（L4）"
    )
    face_passed: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="人脸核验通过次数（L4）"
    )
    face_threshold_seconds: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
        comment="下次人脸核验的有效时长阈值（face_interval_minutes ±25% 随机；开会话/通过后重掷）",
    )
    face_progress_seconds: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, server_default="0", comment="自上次人脸核验（或会话开始）累计的有效时长"
    )
    face_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="本次人脸核验已提交次数（最多 3，用尽转暂停）"
    )


class LearnEvent(BaseModel):
    """学习留痕事件（只追加，不更新不删除）：会话起止、被顶掉、验证、异常、上限、完成。"""

    __tablename__ = "learn_events"
    __table_args__ = (
        Index("ix_safety_learn_events_employee_no", "employee_no"),
        Index("ix_safety_learn_events_assignment", "assignment_id"),
        {"schema": "safety"},
    )

    employee_no: Mapped[str] = mapped_column(String(32), nullable=False, comment="工号")
    assignment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="任务（可空的系统级事件留空）"
    )
    lesson_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="小节"
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="会话"
    )
    event_type: Mapped[str] = mapped_column(String(32), nullable=False, comment="事件类型")
    detail: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="摘要（JSON 文本，简短，不含敏感内容）"
    )


class LearnStudyRecord(BaseModel):
    """学习记录（按日汇总行）：人＋任务＋小节（版本）＋日期＋类型一行，记入秒数随心跳累加。

    按天一行、随心跳累加而不是会话结束时汇总——进程被杀也不丢已记时间。
    日期按 APP_TZ 自然日。
    """

    __tablename__ = "learn_study_records"
    __table_args__ = (
        Index(
            "uq_safety_learn_study_records_row",
            "employee_no",
            "assignment_id",
            "lesson_id",
            "lesson_version",
            "study_date",
            "record_type",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        Index("ix_safety_learn_study_records_employee_date", "employee_no", "study_date"),
        {"schema": "safety"},
    )

    employee_no: Mapped[str] = mapped_column(String(32), nullable=False, comment="工号")
    assignment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="任务（learn_assignments.id，不建外键）"
    )
    lesson_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, comment="小节（learn_lessons.id，不建外键）"
    )
    lesson_version: Mapped[int] = mapped_column(Integer, nullable=False, comment="小节版本")
    study_date: Mapped[date] = mapped_column(
        Date, nullable=False, comment="自然日（APP_TZ 口径）"
    )
    record_type: Mapped[str] = mapped_column(
        String(8), nullable=False, default=LESSON_VIDEO, server_default=LESSON_VIDEO,
        comment="类型（video/doc）",
    )
    recorded_seconds: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, server_default="0",
        comment="当日该小节累计记入秒数（浮点——每拍不取整，展示层再取整）",
    )

class LearnFaceProfile(BaseModel):
    """一个人的有效底照（L4-02）：一人一条（软删后可重新注册/重新同步）。

    人脸照片是敏感个人信息：对象存在私有前缀 ``safety/learn/face/`` 下、
    只走带权限接口；授权按版本留痕（版本＋文本哈希在行上，同意另有事件）。
    底照不受抓拍留存期影响，只在管理员「重置底照」时删除对象。
    底照来源两选一：``photo_source=library``（员工照片库，字节存
    ``learn_face_library.photo_data``，``source_ref`` 指向照片库行）或
    ``selfie``（工人自拍注册，对象在 ``photo_object_key``）。
    """

    __tablename__ = "learn_face_profiles"
    __table_args__ = (
        Index(
            "uq_safety_learn_face_profiles_employee",
            "employee_no",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "safety"},
    )

    employee_no: Mapped[str] = mapped_column(String(32), nullable=False, comment="工号（HR 口径）")
    employee_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="姓名（注册时快照）")
    consent_version: Mapped[str] = mapped_column(String(32), nullable=False, comment="同意的授权文本版本（face-consent/v1）")
    consent_sha256: Mapped[str] = mapped_column(String(64), nullable=False, comment="同意文本的 SHA-256（版本＋哈希留痕）")
    photo_object_key: Mapped[str] = mapped_column(String(128), nullable=False, comment="底照对象键（safety/learn/face/{id}.jpg）")
    photo_sha256: Mapped[str] = mapped_column(String(64), nullable=False, comment="底照文件 SHA-256")
    id_check_done: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
        comment="注册时是否做了身份证二要素核验（结果不留，号码不落库）",
    )
    enrolled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, comment="注册（生效）时间")
    photo_source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=PHOTO_SOURCE_SELFIE,
        server_default=PHOTO_SOURCE_SELFIE,
        comment="底照来源（selfie 自主注册 / library 员工照片库）",
    )
    source_ref: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="来源标识（照片库来源时为照片库行 id；本人注册为空）",
    )


class LearnFaceLibrary(BaseModel):
    """员工照片库（L4b）：人脸核验底照的公司来源，照片字节直接存数据库。

    外部系统（HR/人事/安环科）经开放上传接口按工号登记照片：一人一条活行
    （部分唯一索引：工号 where 未删除），重新上传时旧行软删、版本号加一。
    照片属敏感个人信息：字节只在本表 ``photo_data`` 列与同步出的核验底照
    对象（私有前缀）里，接口返回一律不带图片内容，不写日志、不落静态目录。
    """

    __tablename__ = "learn_face_library"
    __table_args__ = (
        Index(
            "uq_safety_learn_face_library_employee",
            "employee_no",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        Index("ix_safety_learn_face_library_employee_no", "employee_no"),
        {"schema": "safety"},
    )

    employee_no: Mapped[str] = mapped_column(String(32), nullable=False, comment="工号（HR 口径）")
    employee_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="姓名（上传时快照）")
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
        comment="版本号：同一工号每次上传自增（旧行软删留档）",
    )
    content_type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="照片类型（image/jpeg / image/png）"
    )
    photo_data: Mapped[bytes] = mapped_column(
        LargeBinary, nullable=False, comment="照片原始字节（存数据库）"
    )
    photo_sha256: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="照片字节的 SHA-256 校验值"
    )
    size_bytes: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="照片字节数"
    )
    source: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="来源标识（上传方自报，如 hr_sync / 人事系统）"
    )
    note: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="备注"
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, comment="最近一次上传（生效）时间"
    )


class LearnSnapshot(BaseModel):
    """一张人脸抓拍的审计行（L4-04）：注册与核验提交各建一行，图片到期删、结果永远保留。

    对象键可空——活体不过与超时没有可留的照片（或按隐私不保留图片）。
    """

    __tablename__ = "learn_snapshots"
    __table_args__ = (
        Index("ix_safety_learn_snapshots_employee", "employee_no"),
        Index("ix_safety_learn_snapshots_created", "created_at"),
        {"schema": "safety"},
    )

    employee_no: Mapped[str] = mapped_column(String(32), nullable=False, comment="工号")
    assignment_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="任务（注册抓拍无任务为空）"
    )
    lesson_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="小节（注册抓拍无小节为空）"
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="会话（注册抓拍无会话为空）"
    )
    challenge_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="本次核验挑战 id（注册为空）"
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False, comment="类型（enroll 注册 / verify 核验）")
    result: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="结果（passed/failed/liveness_failed）"
    )
    score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="比对相似度分（0–100；活体不过/注册无分为空）"
    )
    object_key: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="抓拍图对象键（safety/learn/face/…；空＝没有留图）"
    )
    object_deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="对象删除时间（到期清理；空＝对象还在）"
    )
