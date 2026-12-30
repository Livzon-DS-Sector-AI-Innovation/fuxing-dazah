"""培训域 ORM 模型。"""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.shared.base_model import BaseModel


class TrainingRosterProfile(BaseModel):
    """培训人员名单（脱敏独立数据集）。

    人员增减跟随员工档案同步（新增复制初值、离职/删除移除），
    字段值由培训管理独立维护，不被总表覆盖；只含白名单字段
    （2026-12-18 起学校/专业也进白名单、培训管理可编辑），
    敏感个人信息（身份证/出生/联系方式等）一律不存在。
    """

    __tablename__ = "training_roster_profiles"
    __table_args__ = (
        # 工号唯一：仅建唯一索引（与迁移一致，勿再叠 UniqueConstraint）
        Index("ix_training_roster_profiles_employee_number", "employee_number", unique=True),
        Index("ix_training_roster_profiles_department", "department"),
        {"schema": "hr"},
    )

    employee_number: Mapped[str] = mapped_column(String(32), nullable=False, comment="工号（关联键）")

    # ─── 基本信息（白名单镜像） ───
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="姓名")
    department: Mapped[str] = mapped_column(String(64), nullable=False, comment="体现部门")
    actual_department: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="实际部门")
    team: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="班组")
    position: Mapped[str] = mapped_column(String(64), nullable=False, comment="职位")
    duty: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="职务")
    job_category: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="岗位类别")
    level: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="级别")
    concurrent_departments: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="兼任部门")
    variety: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="品种")
    concurrent_variety: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="兼任品种")

    # ─── 教育与用工（白名单镜像） ───
    education: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="学历")
    graduation_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="毕业时间")
    school: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="学校（名单独立维护，进名单复制档案初值）")
    major: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
        comment="专业（名单独立维护，可留空——高中学历没有专业；进名单复制档案初值）",
    )
    status_category: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="用工性质")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="在职", server_default="在职", comment="人员状态",
    )
    # 只在名单维护、不随员工档案（档案没有这一列）：请假这类日常状态由培训管理标记
    work_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="在岗", server_default="在岗",
        comment="员工状态: 在岗, 产假, 病假, 事假",
    )

    # ─── 日期（白名单镜像） ───
    work_start_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="参加工作时间")
    factory_entry_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="进厂时间")
    livo_entry_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="入丽珠时间")
    hire_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="入职日期")
    departure_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="离职时间")

    # ─── 培训信息 ───
    certificates: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="证书")
    qualifications: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, comment="职称／职业资格（多选）")
    training_id: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="培训档案编号")
    dept_head_trainer: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="部门负责人/一级培训师")
    safety_training_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="入职安全培训日期")
    safety_training_score: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="入职安全培训成绩")
    culture_training_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="企业文化培训日期")
    gmp_training_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="GMP基础培训时间")

    # ─── 顺序（名单页「调整顺序」抽屉整部门快照写入） ───
    # 部门内的手动顺序（1..N）：排序键在部门顺序之后、职位自动序之前，NULL 排部门末尾；
    # 没调过的部门整列 NULL、维持自动序。改体现部门 / 复活时清空（顺序号只在所属部门内有意义）。
    sort_order: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="部门内手动顺序")


class TrainingVariety(BaseModel):
    """培训品种字典：名单「品种 / 兼任品种」下拉与授权「品种限定」的可选项来源。

    品种只在名单维护（员工档案没有这一列、同步不覆盖），字典是这些选项的维护入口。
    停用只从下拉里消失，名单上的存量值原样保留；删除仅限无人使用的品种（名单或授权
    还在引用时报错，引导先改名或停用）。改名连带更新名单品种/兼任品种与授权品种限定。
    """

    __tablename__ = "training_varieties"
    __table_args__ = (
        # 软删后可重加同名（部分唯一索引只约束未删除行），与 user_department_access 同款写法
        Index(
            "uq_training_varieties_name_active",
            "name",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="品种名")
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true",
        comment="启用中（false=停用，不出现在编辑下拉与授权选项）",
    )


class TrainingLedger(BaseModel):
    __tablename__ = "training_ledgers"
    __table_args__ = (
        Index("ix_training_ledgers_employee_number", "employee_number"),
        Index("ix_training_ledgers_training_date", "training_date"),
        {"schema": "hr"},
    )

    # 入职培训记录表导出写入的来源，以此判定入职培训已完成
    # （prejob 是岗前培训计划导出时写入，培训尚未开展，不算完成）
    SOURCE_PREJOB_EXPORT = "prejob_export"

    employee_number: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="工号"
    )
    training_date: Mapped[date] = mapped_column(
        Date, nullable=False, comment="培训日期"
    )
    training_subject: Mapped[str] = mapped_column(
        String(256), nullable=False, comment="培训课程/主题"
    )
    training_method: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="培训方式"
    )
    duration_hours: Mapped[float | None] = mapped_column(
        nullable=True, comment="课时"
    )
    location: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="培训地点"
    )
    trainer: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="培训单位/培训师"
    )
    assessment_result: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="考核成绩"
    )
    source_type: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="manual",
        server_default="manual",
        comment="来源: manual手动, notification培训通知关联",
    )
    source_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="来源ID"
    )
    remarks: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="备注"
    )


class TrainingLedgerPage(BaseModel):
    """培训台账专属页面配置（动态菜单持久化）"""

    __tablename__ = "training_ledger_pages"
    __table_args__ = (
        Index("ix_training_ledger_pages_employee_number", "employee_number", unique=True),
        {"schema": "hr"},
    )

    employee_number: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, comment="工号"
    )
    employee_name: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="员工姓名"
    )


class AnnualTrainingPlan(BaseModel):
    __tablename__ = "annual_training_plans"
    __table_args__ = (
        Index("ix_annual_training_plans_year", "year"),
        Index("ix_annual_training_plans_department", "department"),
        {"schema": "hr"},
    )

    year: Mapped[int] = mapped_column(Integer, nullable=False, comment="年度")
    department: Mapped[str] = mapped_column(String(64), nullable=False, comment="部门")
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="草稿",
        server_default="草稿",
        comment="状态: 草稿, 已确认",
    )

    items: Mapped[list["AnnualTrainingPlanItem"]] = relationship(
        "AnnualTrainingPlanItem",
        back_populates="plan",
        lazy="select",
        cascade="all, delete-orphan",
    )


class AnnualTrainingPlanItem(BaseModel):
    __tablename__ = "annual_training_plan_items"
    __table_args__ = (
        Index("ix_annual_training_plan_items_plan_id", "plan_id"),
        {"schema": "hr"},
    )

    plan_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.annual_training_plans.id"),
        nullable=False,
        comment="年度计划ID",
    )
    month: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="月份")
    trainee_count: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="培训人数")
    duration_hours: Mapped[float | None] = mapped_column(nullable=True, comment="课时")
    content_and_textbook: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="培训内容及使用教材"
    )
    target_audience: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="培训对象"
    )
    position_and_count: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="参加岗位/参加人数"
    )
    training_method: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="培训方式"
    )
    location: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="培训地点"
    )
    assessment_method: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="考核方式"
    )
    notes: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="注意事项"
    )
    training_hours: Mapped[float | None] = mapped_column(nullable=True, comment="培训学时")
    confirmer: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="确认者"
    )
    confirm_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="确认日期")
    remarks: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="备注"
    )
    tracking_status: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="培训跟踪: 完成, 未完成"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        comment="排序",
    )

    plan: Mapped["AnnualTrainingPlan"] = relationship(
        "AnnualTrainingPlan", back_populates="items", lazy="select"
    )


class HrTrainer(BaseModel):
    __tablename__ = "trainers"
    __table_args__ = (
        Index("ix_trainers_department", "department"),
        Index("ix_trainers_name", "name"),
        {"schema": "hr"},
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False)
    department: Mapped[str | None] = mapped_column(String(64))
    trainable_departments: Mapped[str | None] = mapped_column(Text, comment="可培训部门")
    qualification_scope: Mapped[str | None] = mapped_column(Text, comment="资格范围")
    certification_date: Mapped[date | None] = mapped_column(Date)
    confirmation_date: Mapped[date | None] = mapped_column(Date)
    confirmation_reminder: Mapped[date | None] = mapped_column(Date)
    is_level1: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="是否一级培训师")
    admin: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="培训管理员")
    remarks: Mapped[str | None] = mapped_column(Text)
    is_primary_trainer: Mapped[bool] = mapped_column(default=False, server_default="false")
    period: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="任期（如 2023.03.01起）")


class DeptTrainingPersonnel(BaseModel):
    """部门培训人员配置表：按部门配置培训管理员、部门负责人、安全员、一级培训师"""

    __tablename__ = "dept_training_personnel"
    __table_args__ = (
        Index("ix_dtp_department", "department"),
        Index("ix_dtp_display_department", "display_department"),
        {"schema": "hr"},
    )

    display_department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="体现部门"
    )
    variety: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="品种"
    )
    department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="部门"
    )
    training_admin: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="培训管理员（逗号分隔多人）"
    )
    department_head: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="部门负责人（逗号分隔多人）"
    )
    safety_officer: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="安全员（逗号分隔多人）"
    )
    level1_trainer: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="一级培训师（逗号分隔多人）"
    )


class FactoryTrainingBatch(BaseModel):
    """厂级培训批次：一级培训的场次登记，含参训名单快照，二级转训记录挂在其下。

    level1_roster 为生成时刻的名单快照（发起部门全员 + 勾选部门全员 +
    一级培训师/部门负责人/安全员，按工号去重），人员/角色配置变化后可刷新；
    level1_extras 是 HR 手动补充的人员，刷新时保留。
    trainer_text 是这场培训的授课人（培训师）：讲课的人不是学员，不进一级名单，
    也不进任何部门的二级名单。
    """

    __tablename__ = "factory_training_batches"
    __table_args__ = (
        Index("ix_factory_batch_year", "year"),
        Index("ix_factory_batch_status", "status"),
        Index("ix_factory_batch_plan_item", "plan_item_id"),
        {"schema": "hr"},
    )

    year: Mapped[int] = mapped_column(Integer, nullable=False, comment="年度")
    plan_item_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True,
        comment="关联的年度计划明细 ID（厂级计划里每条明细=一场培训，执行入口从明细发起）",
    )
    subject: Mapped[str] = mapped_column(String(256), nullable=False, comment="培训主题")
    initiator_department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="发起（主办）部门"
    )
    level1_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="一级培训日期")
    level1_time_start: Mapped[str | None] = mapped_column(
        String(16), nullable=True,
        comment="一级面授开始时间 HH:mm（2026-12-23：面授可自选钟点；空=按默认 08:00 推算，见 face_to_face_range）",
    )
    level1_time_end: Mapped[str | None] = mapped_column(
        String(16), nullable=True,
        comment="一级面授结束时间 HH:mm（选开始时间时按计划课时自动算出，可手动微调；空=生成时按课时推）",
    )
    level1_self_study_dates: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="双模式（面授+自学）的一级自学时间 [开始ISO日期, 结束ISO日期]（2026-12-23）："
                "不触发任何场次功能，只写进材料；纯自学/面授不用",
    )
    level1_all_departments: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True, comment="全员参加一级培训的部门（HR 发起时手动勾选）"
    )
    level1_include_roles: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="一级名单带出的角色分类（部门负责人/安全员/一级培训师；null=默认全部三类）",
    )
    level1_roster: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="一级名单快照 [{employee_number,name,department,roles,reasons}]",
    )
    level1_meta: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="快照元信息 {warnings:[], dept_plan:{}, computed_at}",
    )
    level1_extras: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True, comment="手动补充的一级人员 [{employee_number,name}]"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="进行中", server_default="进行中",
        comment="进行中/已完成",
    )
    remark: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="备注")
    trainer_text: Mapped[str | None] = mapped_column(
        String(256), nullable=True,
        comment="培训师（授课人）：年度计划明细带出，发起执行时可改；不进任何级别名单",
    )
    level1_exclusions: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="手动移出的一级人员 [{employee_number,name,department,roles,reasons}]；刷新名单时保留",
    )
    assessment_method: Mapped[str | None] = mapped_column(
        String(16), nullable=True,
        comment="实际考核方式：问答/笔试（空串=不出考核材料）；null=跟随年度计划明细的考核方式",
    )
    assessment_questions: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="考核题目快照 [{type,question,answer,score,source}]：一级材料与考核矩阵共用",
    )
    training_purpose: Mapped[str | None] = mapped_column(
        Text, nullable=True,
        comment="培训目的（厂级一级输入，各部门二级复用）：写入问答实操记录表/效果评估表（通知/签到表模板本身没有这个项目，不写）",
    )
    level1_ledgers_written_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
        comment="最近一次按一级名单写入培训台账时间",
    )
    level1_score_rows: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="一级问答记录表的定稿成绩 {sig:{questions,names}, rows:[{name,total_score,…}]}："
                "首次生成后存住，重导/写台账同一份（见 qa_auto_scores.ensure_stored_score_rows）",
    )
    level1_full_score_names: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True,
        comment="一级问答记录表的满分名单 [姓名]（12-16 用户「满分设置」）：恒满分、算进优秀人数、"
                "不参与随机；改了之后下一次出记录表/写台账重新定稿",
    )


class FactoryTrainingDeptRecord(BaseModel):
    """厂级二级培训（部门转训）记录：由该部门参加一级培训的角色人转训。

    trainers 是该部门的二级培训师（默认=参加一级培训的 一级培训师/部门负责人/安全员）；
    trainer_employee_number / trainer_name 保留首位培训师，兼容旧数据与台账讲师列。
    同部门可登记多场（分批次转训）：每场一条记录，session_name 区分（空=默认场次），
    每场各自的名单/日期/培训师/考核题/材料互相独立。
    """

    __tablename__ = "factory_training_dept_records"
    __table_args__ = (
        Index("ix_factory_rec_batch", "batch_id"),
        Index("ix_factory_rec_department", "department"),
        Index("ix_factory_rec_status", "status"),
        # 同部门允许多场（每场一条记录、session_name 区分）：同批次同部门场次名唯一，
        # 库级兜底用部分唯一索引（is_deleted=false，软删行不占位，不会重复添加→删除→再添加误伤），
        # 与迁移 bbb26a6e300d 同名同谓词——声明在模型里，autogenerate 才不会带出 drop_index
        Index(
            "ix_factory_dept_records_session_unique",
            "batch_id", "department", text("COALESCE(session_name, '')"),
            unique=True, postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    batch_id: Mapped[str] = mapped_column(
        String(36), nullable=False, comment="厂级培训批次 ID"
    )
    department: Mapped[str] = mapped_column(String(128), nullable=False, comment="转训部门")
    session_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
        comment="场次名称（同部门多场时的标识，如「第一批」；空=默认/唯一场次）",
    )
    trainer_employee_number: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="转训人工号（默认该部门一级培训师）"
    )
    trainer_name: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="转训人姓名")
    training_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="二级转训日期")
    time_start: Mapped[str | None] = mapped_column(
        String(16), nullable=True,
        comment="该场面授开始时间 HH:mm（2026-12-23：面授/双模式可选钟点；纯自学不用，空=材料只写日期）",
    )
    time_end: Mapped[str | None] = mapped_column(
        String(16), nullable=True,
        comment="该场面授结束时间 HH:mm（选开始时间时按计划课时自动算出，可手动微调）",
    )
    self_study_dates: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="双模式部门级自学时间 [开始ISO日期, 结束ISO日期]（2026-12-23）：登记弹窗按部门选、"
                "同步写到操作人可见的全部场次行（品种分组间互不覆盖）；只写进材料，不触发任何功能",
    )
    attachment_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="名单附件对象存储 key"
    )
    attachment_name: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="名单附件文件名")
    attachment_content_type: Mapped[str | None] = mapped_column(String(100), nullable=True, comment="附件 MIME")
    attachment_size: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="附件大小（字节）")
    trainees: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True, comment="二级参训名单 [{employee_number,name}]（已按工号去重、剔除一级人员）"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="待转训", server_default="待转训",
        comment="待转训/已完成",
    )
    ledgers_written_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="最近一次写入培训台账时间"
    )
    trainers: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="二级培训师 [{employee_number,name,role}]：该部门参加一级的角色人自动带入，登记时可改",
    )
    assessment_questions: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="这个部门自己选的考核题目快照 [{type,question,options,answer,score,source}]；null=用批次（一级）那套",
    )
    classification_tags: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="该场按分类拉人时选的标签（保存时快照，回显用；空=未按标签/手动名单）",
    )
    classification_creator: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
        comment="保存该场时解析分类标签的账号（分类按创建人隔离，2026-12-22）：跨账号改标签 422；"
                "空=该场没按标签选人/存量行",
    )
    manual_personnel: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="该场单独点选的人员快照 [{employee_number,name}]（2026-12-22：与分类标签并列取并集；"
                "空=没手动选人）。标签也空时才是部门全量人员",
    )
    score_rows: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="该场问答记录表的定稿成绩 {sig:{questions,names}, rows:[{name,total_score,…}]}："
                "首次生成后存住，重导/写台账同一份（见 qa_auto_scores.ensure_stored_score_rows）",
    )
    full_score_names: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True,
        comment="该场问答记录表的满分名单 [姓名]（12-16 用户「满分设置」）：恒满分、算进优秀人数、"
                "不参与随机；改了之后下一次出记录表/写台账重新定稿",
    )


class SopCatalog(BaseModel):
    __tablename__ = "sop_catalog"
    __table_args__ = (
        Index("ix_sop_catalog_department", "department"),
        Index("ix_sop_catalog_category", "category"),
        {"schema": "hr"},
    )

    file_name: Mapped[str] = mapped_column(String(256), nullable=False)
    sop_number: Mapped[str | None] = mapped_column(String(64))
    category: Mapped[str | None] = mapped_column(String(128))
    department: Mapped[str | None] = mapped_column(String(128))
    position_name: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="适用岗位")


class PositionTraining(BaseModel):
    """岗位培训内容关联表：岗位 → 培训类别 → SOP/文件"""
    __tablename__ = "position_trainings"
    __table_args__ = (
        Index("ix_pt_position", "position_name"),
        Index("ix_pt_department", "department"),
        {"schema": "hr"},
    )

    position_name: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="岗位名称"
    )
    department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="所属部门"
    )
    variety: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="品种"
    )
    training_category: Mapped[str] = mapped_column(
        String(256), nullable=False, comment="培训类别"
    )
    trainer: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="培训师"
    )
    training_method: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="培训方式"
    )
    sop_number: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="SOP编号"
    )
    file_name: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="文件名称"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="排序"
    )


class ExamPaper(BaseModel):
    """AI 生成/手工组卷的笔试试卷，可保存后复用下载。"""
    __tablename__ = "exam_papers"
    __table_args__ = (
        Index("ix_exam_papers_department", "department"),
        Index("ix_exam_papers_subject", "subject"),
        {"schema": "hr"},
    )

    subject: Mapped[str] = mapped_column(String(256), nullable=False, comment="培训内容/主题")
    department: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="培训部门")
    training_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="培训日期")
    training_method: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="培训方式")
    questions: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, comment="题目快照")
    full_score: Mapped[int] = mapped_column(Integer, nullable=False, default=100, server_default="100")
    pass_line: Mapped[int] = mapped_column(Integer, nullable=False, default=60, server_default="60")
    choice_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    true_false_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    multi_choice_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    fill_blank_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="AI生成", server_default="AI生成")


class QuestionBank(BaseModel):
    """共享题库：问答考核从题库选题。"""

    __tablename__ = "question_bank"
    __table_args__ = (
        Index("ix_question_bank_file_no", "file_no"),
        Index("ix_question_bank_plan_item", "plan_item_id"),
        Index("ix_question_bank_sop_record", "sop_record_id"),
        {"schema": "hr"},
    )

    file_no: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="SOP/文件编号")
    sop_record_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True,
        comment="关联的 SOP 培训登记表记录 ID（12-18 题库关联登记记录）：挂了记录的题严格绑定该条登记，"
                "只归它（含其二级表条目）带出；没挂记录的题仍按 file_no 匹配兜底",
    )
    question: Mapped[str] = mapped_column(Text, nullable=False, comment="题目")
    answer: Mapped[str | None] = mapped_column(Text, nullable=True, comment="参考答案")
    source: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="来源：手工录入 / docx_import")
    subject: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="关联主题（检索用）")
    plan_item_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True,
        comment="关联的年度计划明细 ID：厂级培训计划（年度计划的厂级那份）或部门年度培训计划的培训内容；"
                "培训时按它带出关联题库，没关联计划的为空",
    )
    usage_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="被引用次数")


class QaAssessment(BaseModel):
    """问答考核场次：含选题快照与受训人员名单。"""

    __tablename__ = "qa_assessments"
    __table_args__ = (
        Index("ix_qa_assessments_department", "department"),
        Index("ix_qa_assessments_subject", "subject"),
        {"schema": "hr"},
    )

    subject: Mapped[str] = mapped_column(String(256), nullable=False, comment="培训内容/主题")
    department: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="培训部门")
    training_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="培训日期")
    training_method: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="培训方式")
    assessment_method: Mapped[str | None] = mapped_column(String(32), nullable=True, default="问答", comment="考核方式：笔试/问答")
    trainer: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="培训师")
    questions: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True, comment="题目快照")
    question_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="题目数量")
    full_score: Mapped[int] = mapped_column(Integer, nullable=False, default=100, server_default="100", comment="满分")
    excellent_line: Mapped[int] = mapped_column(Integer, nullable=False, default=90, server_default="90", comment="优秀线")
    pass_line: Mapped[int] = mapped_column(Integer, nullable=False, default=80, server_default="80", comment="合格线")
    trainee_names: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True, comment="受训人员姓名列表")
    # 培训对象全文：厂级一级培训建场次时记下「发起部门、勾选部门全体员工，及其余部门带出的角色」，
    # 之后导出问答记录表 / 效果评估表照这句写，与培训通知、签到表一致；没存过的按原口径写
    trainee_target: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="培训对象全文（空则按部门口径写）"
    )


class QaAssessmentScore(BaseModel):
    """问答考核成绩：按人一行，记录错题与总分。"""

    __tablename__ = "qa_assessment_scores"
    __table_args__ = (
        Index("ix_qa_scores_assessment", "assessment_id"),
        Index("ix_qa_scores_employee", "employee_name"),
        {"schema": "hr"},
    )

    assessment_id: Mapped[UUID] = mapped_column(nullable=False, comment="考核场次 ID")
    employee_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="员工姓名")
    employee_number: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="员工工号")
    wrong_questions: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True, comment="错题序号（1-indexed）")
    total_score: Mapped[float] = mapped_column(Float, nullable=False, default=100, server_default="100", comment="总分（满分固定 100、每题可 x.5，总分可为小数）")
    grade: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="等级：优秀/合格/不合格")
    result_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="成绩说明（错题多时长文本，不限长）")
    assessed_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="考核日期")


class SopTrainingMaster(BaseModel):
    """SOP 培训统筹总表，记录发起部门、关联 SOP 和培训状态。"""

    __tablename__ = "sop_training_masters"
    __table_args__ = (
        Index("ix_sop_master_department", "department"),
        Index("ix_sop_master_status", "status"),
        {"schema": "hr"},
    )

    department: Mapped[str] = mapped_column(String(128), nullable=False, comment="发起部门")
    sop_ids: Mapped[str | None] = mapped_column(Text, nullable=True, comment="关联 SOP 条目 ID，JSON 数组")
    trainer: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="培训师")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="草稿", server_default="草稿", comment="草稿/已提交/已转训")
    # 有意覆盖基类的 created_by（UUID 外键列）：本表存创建人姓名字符串，列定义不变
    created_by: Mapped[Any] = mapped_column(String(64), nullable=True, comment="创建人")
    related_departments: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="关联相关部门（二级表按此自动生成），JSON 数组"
    )


class SopTrainingRecord(BaseModel):
    """SOP 培训文件登记表：每年一张登记表，每行一个培训文件（对齐 010版 Excel 模板）。"""

    __tablename__ = "sop_training_records"
    __table_args__ = (
        Index("ix_sop_record_year", "year"),
        Index("ix_sop_record_status", "status"),
        {"schema": "hr"},
    )

    year: Mapped[str] = mapped_column(String(4), nullable=False, comment="登记年份，如 2026")
    training_date: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="培训日期，如 01.05")
    file_name: Mapped[str] = mapped_column(String(512), nullable=False, comment="文件名称（合并登记时为「；」连接的展示串）")
    file_no: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="文件编号（SOP编号，(CA)前缀=草案；合并登记时为「；」连接）")
    files: Mapped[str | None] = mapped_column(Text, nullable=True, comment="登记的培训文件列表 JSON [{file_name, file_no}]；空=单文件（看 file_name/file_no）")
    effective_date: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="生效日期，草案填——")
    method: Mapped[str | None] = mapped_column(String(4), nullable=True, comment="培训方式：R（按完成时间）/ T（按课时）")
    assessment_method: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="考核方式：阅读并理解/问答/笔试（空=按培训方式取默认）")
    assessment_questions: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="该登记自己选的考核题目快照 [{type,question,answer,score,source}]（12-17 生成材料选题赋分）："
                "null=按登记文件的编号从题库自动带出；材料/台账优先用快照",
    )
    training_purpose: Mapped[str | None] = mapped_column(
        Text, nullable=True,
        comment="培训目的（登记表一级输入，二级自动复用）：写入问答实操记录表/效果评估表（通知/签到表模板本身没有这个项目，不写）",
    )
    complete_time: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="R：培训完成时间；T：培训课时（日期+时段）")
    trainer: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="培训师（集中培训时填写）")
    assessor: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
        comment="考核人（考核方式=问答时可设置）：默认发起部门一级培训师、登记人可改；"
                "问答考核材料：签到表上以普通签到行出现（无「考核人」标注）、"
                "不出现在问答实操记录表（2026-12-29）",
    )
    trainees: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="培训对象，默认「X部门全体员工及参训部门培训师」")
    involved_departments: Mapped[str | None] = mapped_column(Text, nullable=True, comment="培训涉及部门，JSON 数组")
    change_note: Mapped[str | None] = mapped_column(Text, nullable=True, comment="变更内容（新制订/修改原因）")
    color: Mapped[str] = mapped_column(
        String(32), nullable=False, default="新增", server_default="新增",
        comment="变更类型：新增/撤销/修改，多选按「；」连接（2026-12-29）",
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="草稿", server_default="草稿", comment="草稿/已提交")
    initiator_department: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="发起部门（主办部门）")
    # 有意覆盖基类的 created_by（UUID 外键列）：本表存登记人姓名字符串，列定义不变
    created_by: Mapped[Any] = mapped_column(String(64), nullable=True, comment="登记人")
    # 创建人账号（identity.users.id）：编辑/删除/转培训/转训通知仅创建人 + 全量数据权限可操作
    # （2026-12-24）。created_by 是姓名串、同名多账号区分不了，权限判定以这一列为准；
    # 存量行没有值时按姓名兜底比对
    creator_user_id: Mapped[UUID | None] = mapped_column(
        Uuid, nullable=True, comment="创建人账号 ID（identity.users.id）"
    )
    score_rows: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="总表全套材料里问答记录表的定稿成绩 {sig:{questions,names}, rows:[{name,total_score,…}]}："
                "首次生成后存住，重导同一份（见 qa_auto_scores.ensure_stored_score_rows）",
    )
    full_score_names: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True,
        comment="总表全套材料里问答记录表的满分名单 [姓名]（12-16 用户「满分设置」）：恒满分、"
                "算进优秀人数、不参与随机；改了之后下一次出记录表重新定稿",
    )


class SopTrainingEntry(BaseModel):
    """SOP 培训二级表：登记提交后按培训涉及部门自动生成的部门级培训记录。

    同部门同登记可加多场（分批次培训）：手工加的场次条目 session_name 区分（空=默认条目），
    每条各自的分类/人员/培训师/完成时间/材料互相独立；_sync_entries 只按涉及部门收敛，
    不会动涉及部门下的附加场次。
    """

    __tablename__ = "sop_training_entries"
    __table_args__ = (
        Index("ix_sop_entry_record", "record_id"),
        Index("ix_sop_entry_department", "department"),
        Index("ix_sop_entry_status", "status"),
        {"schema": "hr"},
    )

    record_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, comment="登记表记录 ID"
    )
    department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="培训部门"
    )
    session_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
        comment="场次名称（同部门多场时的标识，如「第一批」；空=默认/唯一条目）",
    )
    trainer: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="培训师（生成材料时自动带出当前培训师）")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="待生成", server_default="待生成", comment="待生成/已生成"
    )
    method: Mapped[str | None] = mapped_column(
        String(4), nullable=True,
        comment="培训方式：R（按完成时间）/ T（按课时）；空=跟随登记记录（一级）"
                "（2026-12-29 二级培训管理员可按场次自选）",
    )
    complete_time: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="该部门培训完成时间/课时")
    training_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="转训日期（分场次安排里按场填；空=材料按当天落）"
    )
    time_start: Mapped[str | None] = mapped_column(
        String(16), nullable=True,
        comment="该场面授开始时间 HH:mm（2026-12-23：T（面授）场次可选钟点，结束按登记的课时时长自动算；R（自学）不用）",
    )
    time_end: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="该场面授结束时间 HH:mm（自动算出，可手动微调）",
    )
    classification: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="自定义分类，多选按「；」连接（对应创建人员工标签）"
    )
    classification_creator: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
        comment="保存该场时解析分类标签的账号（分类按创建人隔离，2026-12-22）：跨账号改标签 422；"
                "空=该场没按标签选人/存量行",
    )
    personnel: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="分类人员，JSON 数组：[{\"employee_number\":\"\",\"name\":\"\"}]"
    )
    manual_personnel: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="该场单独点选的人员快照 [{employee_number,name}]（2026-12-18：与分类标签并列取并集；"
                "空=没手动选人）。标签也空时才是部门全量人员",
    )
    generated_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="生成材料操作人")
    generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="生成材料时间"
    )
    ledgers_written_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="最近一次写入培训台账时间"
    )
    score_rows: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="该条目问答记录表的定稿成绩 {sig:{questions,names}, rows:[{name,total_score,…}]}："
                "首次生成后存住，重导/写台账同一份（见 qa_auto_scores.ensure_stored_score_rows）",
    )
    full_score_names: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True,
        comment="该条目问答记录表的满分名单 [姓名]（12-16 用户「满分设置」）：恒满分、算进优秀人数、"
                "不参与随机；改了之后下一次出记录表/写台账重新定稿",
    )
    questions: Mapped[list[Any] | None] = mapped_column(
        JSON, nullable=True,
        comment="该条目自己选的考核题目快照 [{type,question,answer,score,source}]（12-17 选题赋分）："
                "null=按登记记录的文件编号从题库自动带出；空列表=明确清空（不出考核材料）",
    )


class QaScoreBlock(BaseModel):
    """问答记录表定稿成绩块：培训通知页直接导出时按内容指纹存取。

    通知页直接导出没有可挂的记录（厂级存批次/场次、SOP 存登记记录/条目），同一场培训
    （同题、同名单、同培训日期）重导按 block_key 找回同一份分数。
    """

    __tablename__ = "qa_score_blocks"
    __table_args__ = (
        # 部分唯一索引（is_deleted=false）：软删行不占位，不会重复添加→删除→再添加误伤
        Index(
            "uq_qa_score_blocks_key", "block_key",
            unique=True, postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    block_key: Mapped[str] = mapped_column(
        String(64), nullable=False,
        comment="内容指纹：题目内容+分值、去重名单、培训日期的 SHA-256（qa_auto_scores.score_block_key）",
    )
    score_rows: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False,
        comment="定稿成绩 {sig:{questions,names}, rows:[{name,total_score,result_text,assessed_date}]}",
    )
    training_content: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="培训内容（留档用，不参与指纹）"
    )
    training_department: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="受训部门（留档用，不参与指纹）"
    )


class TrainingExportTemplateVersion(BaseModel):
    """培训导出模板的自定义版本：换传即升版本（旧行保留可回滚），无当前版时回退仓库默认模板。

    当前版唯一：部分唯一索引 (template_key) WHERE is_current AND NOT is_deleted；
    上传人/时间取 BaseModel 的 created_by/created_at。文件存对象存储
    （storage_key 用英文安全字符），template_key 对应
    training_template_registry.TEMPLATES 中的注册项。
    """

    __tablename__ = "training_export_templates"
    __table_args__ = (
        Index("ix_training_tpl_key", "template_key"),
        Index(
            "uq_training_tpl_current",
            "template_key",
            unique=True,
            postgresql_where=text("is_current = true AND is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    template_key: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="模板注册键（training_template_registry）"
    )
    version_no: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="版本号（1 起算）"
    )
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true",
        comment="是否当前使用版本（false=历史版或已被恢复默认）",
    )
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False, comment="对象存储 key")
    file_name: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="展示/下载文件名（用户上传时的文件名）"
    )
    content_type: Mapped[str] = mapped_column(
        String(100), nullable=False, default="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        server_default="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        comment="MIME 类型（docx 的 MIME 串 71 字符，列宽放宽到 100）",
    )
    size: Mapped[int] = mapped_column(Integer, nullable=False, comment="文件大小（字节）")
    remark: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="备注")
