"""在线学习的内容三张表：课程、小节、媒体资产（L1）。

L1 只解决「内容能进来」：课程带级次标签与必修选修（L3 按它自动指派），
小节是学习单元、一节挂一个媒体，媒体走「上传 → 处理 → 可播放」的管线。
小节版本号在换媒体时加一（L2 据此要求重学），改标题不加。
无外键约束；不出现「学时」——线上学习不折算学时，培训时间由 L2 按实际记。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.modules.safety.constants import COURSE_DRAFT, MEDIA_UPLOADING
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
