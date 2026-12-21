"""在线学习子域的请求／响应模型（L1：媒体与课程库）。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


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


def _strip_title(value: object) -> object:
    """先剥空格再进长度校验：全空格标题剥成空串，被 min_length 拦下。"""
    return value.strip() if isinstance(value, str) else value


class CourseCreateIn(BaseModel):
    """新建课程（落成草稿）。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=128)
    level_tag: Literal["company", "department", "team", "common"]
    is_required: bool = False
    description: str | None = None

    @field_validator("title", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return _strip_title(value)


class CourseUpdateIn(BaseModel):
    """课程信息部分更新：没传的不动。已发布课程的这些改动直接生效（拍板 Q6A）。"""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=128)
    level_tag: Literal["company", "department", "team", "common"] | None = None
    is_required: bool | None = None
    description: str | None = None

    @field_validator("title", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return _strip_title(value)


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

    @field_validator("title", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return _strip_title(value)


class LessonUpdateIn(BaseModel):
    """改标题；带 media_id 即换媒体（小节版本 +1）。"""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=128)
    media_id: uuid.UUID | None = None

    @field_validator("title", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return _strip_title(value)


class LessonReorderIn(BaseModel):
    """全量重排：按传入顺序写 position。"""

    model_config = ConfigDict(extra="forbid")

    lesson_ids: list[uuid.UUID] = Field(min_length=1)


# ── 学习任务（L2）──


class AssignmentCreateIn(BaseModel):
    """批量指派：一门课＋若干工号／若干部门（部门按名字，归一后匹配，取并集）。"""

    model_config = ConfigDict(extra="forbid")

    course_id: uuid.UUID
    employee_nos: list[str] = Field(default_factory=list, max_length=200)
    departments: list[str] = Field(default_factory=list, max_length=50)
    deadline_at: datetime | None = None

    @model_validator(mode="after")
    def _require_targets(self) -> AssignmentCreateIn:
        if not self.employee_nos and not self.departments:
            raise ValueError("指派对象不能为空：工号与部门至少给一个")
        return self


class AssignmentOut(BaseModel):
    """任务行（列表与抽屉用）：快照列＋状态＋截止＋发卡版次。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    employee_no: str
    employee_name: str
    department: str | None
    course_id: uuid.UUID
    course_title: str
    level_tag: str
    is_required: bool
    archive_id: uuid.UUID | None
    archive_level: str | None
    status: str
    deadline_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None
    card_dedupe_version: int
    studied_seconds: int = 0
    card_status: str | None = None


class AssignmentDeadlineIn(BaseModel):
    """改截止时间；传 null 取消限制。"""

    model_config = ConfigDict(extra="forbid")

    deadline_at: datetime | None = None


class AssignmentCreateOut(BaseModel):
    """指派结果：建了几条、跳过谁、谁没有平台账号、谁在在职名单里找不到。"""

    created: int
    skipped: list[dict[str, str]]
    no_account: list[str]
    # 工号 dict 带 employee_no、部门 dict 带 department，都带 reason
    unknown_targets: list[dict[str, str]] = []


class LessonProgressItem(BaseModel):
    """任务详情里一个小节的进度行。"""

    lesson_id: uuid.UUID
    title: str
    lesson_type: str
    position: int
    version: int
    studied_seconds: int
    completed: bool


class AssignmentDetailOut(BaseModel):
    """单人任务详情（抽屉展开与 L4 台账用）。"""

    id: uuid.UUID
    employee_no: str
    employee_name: str
    department: str | None
    course_id: uuid.UUID
    course_title: str
    level_tag: str
    is_required: bool
    archive_id: uuid.UUID | None
    archive_level: str | None
    status: str
    deadline_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None
    card_dedupe_version: int
    card_status: str | None
    studied_seconds: int
    lessons: list[LessonProgressItem]


class FaceProfileResetIn(BaseModel):
    """重置底照（L4-05）：必须写原因（留痕）。"""

    reason: str = Field(min_length=1, max_length=200)


class FaceLibraryPhotoOut(BaseModel):
    """照片库照片的元数据（不含图片内容；看原图走带权限的照片接口）。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    employee_no: str
    employee_name: str
    version: int
    content_type: str
    size_bytes: int
    photo_sha256: str
    source: str | None = None
    note: str | None = None
    uploaded_at: datetime


class FaceLibraryUploadOut(BaseModel):
    """照片库上传结果：照片元数据＋是否替换了已有照片。"""

    photo: FaceLibraryPhotoOut
    replaced: bool
