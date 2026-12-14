"""在线学习子域的请求／响应模型（L1：媒体与课程库）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class LearnMediaOut(BaseModel):
    """一个媒体资产的对外视图（上传返回值与媒体详情共用）。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    media_type: str
    original_filename: str
    extension: str
    content_type: str
    size_bytes: int
    sha256: str
    status: str
    attempts: int
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    page_count: int | None = None
    last_error: str | None = None
    processed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


# ── 课程 ──


class CourseCreateIn(BaseModel):
    """新建课程（落成草稿）。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=128)
    level_tag: Literal["company", "department", "team", "common"]
    is_required: bool = False
    description: str | None = None


class CourseUpdateIn(BaseModel):
    """课程信息部分更新：没传的不动。已发布课程的这些改动直接生效（拍板 Q6A）。"""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=128)
    level_tag: Literal["company", "department", "team", "common"] | None = None
    is_required: bool | None = None
    description: str | None = None


class LessonOut(BaseModel):
    """一个小节（带所挂媒体的处理状态）。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    course_id: uuid.UUID
    title: str
    lesson_type: str
    media_id: uuid.UUID | None
    media_status: str | None = None
    media_filename: str | None = None
    version: int
    position: int


class CourseOut(BaseModel):
    """课程（列表行）。lesson_status_counts 供「转码中 n/m」展示。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    level_tag: str
    is_required: bool
    description: str | None
    status: str
    published_at: datetime | None
    lesson_count: int = 0
    total_duration_seconds: float | None = None
    lesson_status_counts: dict[str, int] = {}
    created_at: datetime
    updated_at: datetime


class CourseDetailOut(CourseOut):
    """课程详情（含按顺序的小节列表）。"""

    lessons: list[LessonOut] = []


class LessonCreateIn(BaseModel):
    """新增小节；media_id 可空（先建节后挂媒体）。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=128)
    lesson_type: Literal["video", "doc"]
    media_id: uuid.UUID | None = None


class LessonUpdateIn(BaseModel):
    """改标题；带 media_id 即换媒体（小节版本 +1）。"""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=128)
    media_id: uuid.UUID | None = None


class LessonReorderIn(BaseModel):
    """全量重排：按传入顺序写 position。"""

    model_config = ConfigDict(extra="forbid")

    lesson_ids: list[uuid.UUID] = Field(min_length=1)
