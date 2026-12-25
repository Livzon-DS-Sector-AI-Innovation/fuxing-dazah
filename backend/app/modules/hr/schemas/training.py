"""培训域请求/响应模型。"""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class TrainingSignInSheetInput(BaseModel):
    training_date: date = Field(..., description="培训日期")
    training_time_start: str | None = Field(default=None, max_length=32, description="培训开始时间")
    training_time_end: str | None = Field(default=None, max_length=32, description="培训结束时间")
    face_to_face_time_start: str | None = Field(default=None, max_length=32, description="面授开始时间")
    face_to_face_time_end: str | None = Field(default=None, max_length=32, description="面授结束时间")
    self_study_time_start: str | None = Field(default=None, max_length=32, description="自学开始时间")
    self_study_time_end: str | None = Field(default=None, max_length=32, description="自学结束时间")
    face_date: date | None = Field(default=None, description="面授日期")
    self_study_date: date | None = Field(default=None, description="自学日期")
    self_study_date_end: date | None = Field(
        default=None, description="自学日期区间结束（2026-12-23 双模式自学时间可为区间；与 self_study_date 拼成「最早～最晚」）"
    )
    time_slots: list[dict[str, Any]] | None = Field(
        default=None, description="多时段列表，每项含 date/start/end；自学区间传 date_end（最早～最晚）"
    )
    department: str = Field(..., max_length=64, description="受训部门")
    training_subject: str | None = Field(default=None, max_length=128, description="培训主题")
    topic: str = Field(..., max_length=256, description="培训题目或内容概要")
    instructor: str | None = Field(default=None, max_length=64, description="授课人")
    location: str | None = Field(default=None, max_length=128, description="培训地点")
    training_method: str | None = Field(default=None, max_length=32, description="培训方式")
    assessment_method: str | None = Field(default=None, max_length=32, description="考核方式")
    employee_names: list[str] = Field(default_factory=list, description="应出席受训人员姓名列表")
    employee_numbers: list[str] | None = Field(default=None, description="应出席人员工号列表（提供时病假/产假按名单统计，厂级一级名单场景使用）")
    employee_departments: dict[str, str] = Field(default_factory=dict, description="员工姓名→部门映射")
    sick_count: int | None = Field(default=None, description="病假人数（无则0，后端自动统计）")
    maternity_count: int | None = Field(default=None, description="产假人数（无则0，后端自动统计）")
    trainee_group: str | None = Field(default=None, max_length=64, description="培训对象群体词（缺省「全体成员」；按标签选人时传标签名，如「班组长」）")
    trainee_target: str | None = Field(default=None, max_length=512, description="培训对象全文（提供时原样写入，不拼部门/群体词、不附人数和病产假；厂级一级培训用）")
    omit_leave_note: bool = Field(default=False, description="省略「（病假x人、产假y人除外）」附注（按标签选人时该口径为全部门统计，不适用）")
    remarks: str | None = Field(default=None, max_length=512, description="备注")
    training_purpose: str | None = Field(default=None, max_length=2000, description="培训目的（写入材料；登记表/厂级一级输入，二级复用）")


class TrainingNotificationInput(BaseModel):
    department: str = Field(..., max_length=64, description="主办部门")
    training_date: date = Field(..., description="培训日期")
    subject: str = Field(..., max_length=128, description="培训主题")
    training_time_start: str | None = Field(default=None, max_length=32, description="培训开始时间")
    training_time_end: str | None = Field(default=None, max_length=32, description="培训结束时间")
    face_to_face_time_start: str | None = Field(default=None, max_length=32, description="面授开始时间")
    face_to_face_time_end: str | None = Field(default=None, max_length=32, description="面授结束时间")
    self_study_time_start: str | None = Field(default=None, max_length=32, description="自学开始时间")
    self_study_time_end: str | None = Field(default=None, max_length=32, description="自学结束时间")
    face_date: date | None = Field(default=None, description="面授日期")
    self_study_date: date | None = Field(default=None, description="自学日期")
    self_study_date_end: date | None = Field(
        default=None, description="自学日期区间结束（2026-12-23 双模式自学时间可为区间；与 self_study_date 拼成「最早～最晚」）"
    )
    time_slots: list[dict[str, Any]] | None = Field(
        default=None, description="多时段列表，每项含 date/start/end；自学区间传 date_end（最早～最晚）"
    )
    location: str | None = Field(default=None, max_length=128, description="培训地点")
    trainer: str | None = Field(default=None, max_length=64, description="培训师")
    training_method: str | None = Field(default=None, max_length=32, description="培训方式")
    assessment_method: str | None = Field(default=None, max_length=32, description="考核方式")
    content: str | None = Field(default=None, max_length=512, description="培训内容")
    trainee_names: list[str] = Field(default_factory=list, description="培训人员姓名列表")
    employee_numbers: list[str] | None = Field(default=None, description="培训人员工号列表（提供时病假/产假按名单统计，厂级一级名单场景使用）")
    trainee_target: str | None = Field(default=None, max_length=512, description="培训对象全文（提供时原样写入，不拼部门/群体词、不附人数和病产假；厂级一级培训用）")
    sick_count: int | None = Field(default=None, description="病假人数（无则0，后端自动统计）")
    maternity_count: int | None = Field(default=None, description="产假人数（无则0，后端自动统计）")
    trainee_group: str | None = Field(default=None, max_length=64, description="培训对象群体词（缺省「全体成员」；按标签选人时传标签名，如「班组长」）")
    omit_leave_note: bool = Field(default=False, description="省略「（病假x人、产假y人除外）」附注（按标签选人时该口径为全部门统计，不适用）")
    issuer_department: str | None = Field(default=None, max_length=64, description="落款部门")

    training_purpose: str | None = Field(default=None, max_length=2000, description="培训目的（写入材料；登记表/厂级一级输入，二级复用）")


class TrainingEvaluationInput(BaseModel):
    subject: str = Field(..., max_length=256, description="培训主题")
    training_date: date | None = Field(default=None, description="培训日期")
    date_text: str | None = Field(
        default=None, max_length=256,
        description="培训时间全文（2026-12-23：自学区间/面授钟点/双模式两段），设置时「实施日期」原样写入；缺省写培训日期",
    )
    training_time_start: str | None = Field(default=None, max_length=32)
    training_time_end: str | None = Field(default=None, max_length=32)
    duration_hours: float | None = Field(default=None, description="学时")
    training_method: str | None = Field(default=None, max_length=32)
    trainer: str | None = Field(default=None, max_length=64)
    trainee_names: list[str] = Field(default_factory=list)
    assessment_method: str | None = Field(default=None, max_length=32)
    department: str | None = Field(default=None, max_length=64, description="培训部门")
    trainee_group: str | None = Field(default=None, max_length=64, description="培训对象群体词（缺省「全体成员」；按标签选人时传标签名，如「班组长」）")
    # 训后统计区（通知页「导出效果评估表」按页面预览的数字传入；都不传 = 统计区留空）
    expected_count: int | None = Field(default=None, description="应到人数")
    actual_count: int | None = Field(default=None, description="实到人数")
    exam_count: int | None = Field(default=None, description="参加考核人数")
    excellent_count: int | None = Field(default=None, description="优秀人数")
    qualified_count: int | None = Field(default=None, description="合格人数")
    unqualified_count: int | None = Field(default=None, description="不合格人数")
    personal_leave: int | None = Field(default=None, description="事假人数")
    sick_leave: int | None = Field(default=None, description="病假人数")
    maternity_leave: int | None = Field(default=None, description="产假人数")
    participation_rate: str | None = Field(default=None, max_length=16, description="参与率，如 100%")
    pass_rate: str | None = Field(default=None, max_length=16, description="合格率，如 100%")


class TrainingLedgerBase(BaseModel):
    employee_number: str = Field(..., max_length=32, description="工号")
    training_date: date = Field(..., description="培训日期")
    training_subject: str = Field(..., max_length=256, description="培训课程/主题")
    training_method: str | None = Field(default=None, max_length=32, description="培训方式")
    duration_hours: float | None = Field(default=None, description="课时")
    location: str | None = Field(default=None, max_length=128, description="培训地点")
    trainer: str | None = Field(default=None, max_length=128, description="培训单位/培训师")
    assessment_result: str | None = Field(default=None, max_length=16, description="考核成绩")
    source_type: str = Field(default="manual", max_length=16, description="来源: manual, notification")
    source_id: str | None = Field(default=None, max_length=64, description="来源ID")
    remarks: str | None = Field(default=None, max_length=512, description="备注")


class TrainingLedgerCreate(TrainingLedgerBase):
    pass


class TrainingLedgerUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_number: str | None = Field(default=None, max_length=32)
    training_date: date | None = Field(default=None)
    training_subject: str | None = Field(default=None, max_length=256)
    training_method: str | None = Field(default=None, max_length=32)
    duration_hours: float | None = Field(default=None)
    location: str | None = Field(default=None, max_length=128)
    trainer: str | None = Field(default=None, max_length=128)
    assessment_result: str | None = Field(default=None, max_length=16)
    source_type: str | None = Field(default=None, max_length=16)
    source_id: str | None = Field(default=None, max_length=64)
    remarks: str | None = Field(default=None, max_length=512)


class TrainingLedgerResponse(TrainingLedgerBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    created_at: datetime | None = None
    updated_at: datetime | None = None


class TrainingLedgerListResponse(BaseModel):
    code: int
    message: str
    data: list[TrainingLedgerResponse]
    meta: dict[str, Any] | None = None


class TrainingLedgerPageCreate(BaseModel):
    employee_number: str = Field(..., max_length=32, description="工号")
    employee_name: str = Field(..., max_length=64, description="员工姓名")


class TrainingLedgerPageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    employee_number: str
    employee_name: str
    department: str | None = Field(default=None, max_length=64, description="所属部门")
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AnnualTrainingPlanBase(BaseModel):
    year: int = Field(..., description="年度")
    department: str = Field(..., max_length=64, description="体现部门")
    status: str = Field(default="草稿", max_length=16, description="状态: 草稿, 已确认")


class AnnualTrainingPlanCreate(AnnualTrainingPlanBase):
    pass


class AnnualTrainingPlanUpdate(BaseModel):
    year: int | None = Field(default=None, description="年度")
    department: str | None = Field(default=None, max_length=64, description="部门")
    status: str | None = Field(default=None, max_length=16, description="状态")


class AnnualTrainingPlanResponse(AnnualTrainingPlanBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    # 上传人（created_by 由上传/新建链路写入，存量老计划为空；uploader_name 由列表接口反查 identity.users 回填）
    created_by: UUID | None = None
    uploader_name: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AnnualTrainingPlanListResponse(BaseModel):
    code: int
    message: str
    data: list[AnnualTrainingPlanResponse]
    meta: dict[str, Any] | None = None


class AnnualTrainingPlanItemBase(BaseModel):
    month: str | None = Field(default=None, max_length=16, description="月份/季度")
    trainee_count: int | None = Field(default=None, description="培训人数")
    duration_hours: float | None = Field(default=None, description="课时")
    content_and_textbook: str | None = Field(default=None, max_length=512, description="培训内容及使用教材")
    target_audience: str | None = Field(default=None, max_length=256, description="培训对象")
    position_and_count: str | None = Field(default=None, max_length=256, description="参加岗位/参加人数")
    training_method: str | None = Field(default=None, max_length=64, description="培训方式")
    location: str | None = Field(default=None, max_length=128, description="培训地点")
    assessment_method: str | None = Field(default=None, max_length=64, description="考核方式")
    notes: str | None = Field(default=None, max_length=512, description="注意事项")
    training_hours: float | None = Field(default=None, description="培训学时")
    confirmer: str | None = Field(default=None, max_length=64, description="确认者")
    confirm_date: date | None = Field(default=None, description="确认日期")
    remarks: str | None = Field(default=None, max_length=512, description="备注")
    tracking_status: str | None = Field(default=None, max_length=16, description="培训跟踪: 完成, 未完成")
    sort_order: int = Field(default=0, description="排序")


class AnnualTrainingPlanItemCreate(AnnualTrainingPlanItemBase):
    pass


class AnnualTrainingPlanItemUpdate(BaseModel):
    month: str | None = Field(default=None, max_length=16)
    trainee_count: int | None = Field(default=None)
    duration_hours: float | None = Field(default=None)
    content_and_textbook: str | None = Field(default=None, max_length=512)
    target_audience: str | None = Field(default=None, max_length=256)
    position_and_count: str | None = Field(default=None, max_length=256)
    training_method: str | None = Field(default=None, max_length=64)
    training_hours: float | None = Field(default=None)
    confirmer: str | None = Field(default=None, max_length=64)
    confirm_date: date | None = Field(default=None)
    remarks: str | None = Field(default=None, max_length=512)
    tracking_status: str | None = Field(default=None, max_length=16)
    sort_order: int | None = Field(default=None)


class AnnualTrainingPlanItemResponse(AnnualTrainingPlanItemBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    plan_id: UUID
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AnnualTrainingPlanItemBatchUpdate(BaseModel):
    items: list[AnnualTrainingPlanItemCreate] = Field(default_factory=list, description="明细列表")


class TrainerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    department: str | None = None
    trainable_departments: str | None = None
    qualification_scope: str | None = None
    certification_date: date | None = None
    confirmation_date: date | None = None
    confirmation_reminder: date | None = None
    remarks: str | None = None
    is_primary_trainer: bool = False
    is_level1: str | None = None
    admin: str | None = None
    period: str | None = None
    created_at: datetime | None = None


class TrainerListResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: list[TrainerResponse] = Field(default_factory=list)
    meta: dict[str, Any] | None = None


class DeptTrainingPersonnelResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    display_department: str
    variety: str | None = None
    department: str
    training_admin: str | None = None
    department_head: str | None = None
    safety_officer: str | None = None
    level1_trainer: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class DeptTrainingPersonnelCreate(BaseModel):
    display_department: str = Field(..., max_length=128)
    variety: str | None = Field(default=None, max_length=64)
    department: str = Field(..., max_length=128)
    training_admin: str | None = Field(default=None, max_length=256)
    department_head: str | None = Field(default=None, max_length=256)
    safety_officer: str | None = Field(default=None, max_length=256)
    level1_trainer: str | None = Field(default=None, max_length=256)


class DeptTrainingPersonnelUpdate(BaseModel):
    display_department: str | None = Field(default=None, max_length=128)
    variety: str | None = Field(default=None, max_length=64)
    department: str | None = Field(default=None, max_length=128)
    training_admin: str | None = Field(default=None, max_length=256)
    department_head: str | None = Field(default=None, max_length=256)
    safety_officer: str | None = Field(default=None, max_length=256)
    level1_trainer: str | None = Field(default=None, max_length=256)


class DeptTrainingPersonnelListResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: list[DeptTrainingPersonnelResponse] = Field(default_factory=list)
    meta: dict[str, Any] | None = None


class SopCatalogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    file_name: str
    sop_number: str | None = None
    category: str | None = None
    department: str | None = None
    position_name: str | None = None


class BatchScoreItem(BaseModel):
    id: UUID
    assessment_result: str | None = None


class BatchScoreUpdate(BaseModel):
    records: list[BatchScoreItem]


class SopCatalogListResponse(BaseModel):
    code: int = 0
    message: str = "ok"
    data: list[SopCatalogResponse] = Field(default_factory=list)
    meta: dict[str, Any] | None = None
