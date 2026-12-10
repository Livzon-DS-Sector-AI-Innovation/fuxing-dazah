"""HR business ORM models live here."""

from datetime import date, datetime, time
from typing import Any
from uuid import UUID

from dateutil.relativedelta import relativedelta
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
    Time,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.shared.base_model import BaseModel


class HrDepartment(BaseModel):
    __tablename__ = "departments"
    __table_args__ = (
        Index("ix_departments_code", "code"),
        {"schema": "hr"},
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="部门名称")
    code: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, comment="部门编码"
    )
    description: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="部门描述"
    )
    department_manager_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="部门负责人（转正审批第二级）"
    )
    supervising_leader_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="分管领导（转正审批第三级）"
    )


class Employee(BaseModel):
    __tablename__ = "employees"
    __table_args__ = (
        Index("ix_employees_department", "department"),
        Index("ix_employees_status", "status"),
        Index("ix_employees_employee_number", "employee_number"),
        Index("ix_employees_feishu_record_id", "feishu_record_id"),
        Index("ix_employees_candidate_id", "candidate_id"),
        {"schema": "hr"},
    )

    # ─── Core identifiers ───
    employee_number: Mapped[str] = mapped_column(
        String(32), unique=True, nullable=False, comment="工号"
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="姓名")
    domain_account: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="域账号"
    )

    # ─── Department & job ───
    department: Mapped[str] = mapped_column(String(64), nullable=False, comment="体现部门")
    position: Mapped[str] = mapped_column(String(64), nullable=False, comment="职位")
    job_category: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="职类"
    )
    level: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="级别")

    # ─── Personal info ───
    gender: Mapped[str | None] = mapped_column(
        String(8), nullable=True, comment="性别"
    )
    native_place: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="籍贯"
    )
    ethnicity: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="民族"
    )
    marital_status: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="婚姻状况"
    )
    household_type: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="户籍类型"
    )
    status_category: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="统计类别"
    )
    hr_analysis: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="人力资源分析（生产辅助/后勤服务等）"
    )

    # ─── Birth date (split as in Feishu) ───
    birth_year: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="出生年份"
    )
    birth_month: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="出生月份"
    )
    birth_day: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="出生日期"
    )

    # ─── Dates ───
    work_start_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="参加工作时间"
    )
    hire_date: Mapped[date] = mapped_column(Date, nullable=False, comment="入职日期")
    graduation_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="毕业时间"
    )

    # ─── Computed tenure (read-only mirrors of Feishu formulas) ───
    company_tenure: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="司龄（飞书公式）"
    )

    # ─── Education ───
    education: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="学历"
    )
    classification: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="分类：全日制/非全日制"
    )
    school: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="毕业学校"
    )
    major: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="专业"
    )
    degree_type: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="学位类型"
    )
    graduation_certificate: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="毕业证书"
    )

    # ─── ID & address ───
    id_card: Mapped[str | None] = mapped_column(
        String(18), nullable=True, comment="身份证号"
    )
    id_card_expiry: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="身份证到期日"
    )
    current_address: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="现住址"
    )

    # ─── Contract ───
    contract_start_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="合同开始日期（第一次）"
    )
    contract_end_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="合同结束日期（第一次）"
    )

    # ─── Contact ───
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="手机")
    emergency_contact_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="紧急联系人姓名"
    )
    emergency_contact_phone: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="紧急联系人电话"
    )
    emergency_contact_relation: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="紧急联系人关系"
    )

    # ─── Work history ───
    transfer_history: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="任命与岗位调动"
    )

    # ─── Status ───
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="待审批",
        server_default="待审批",
        comment="状态: 在职, 离职, 试用期, 待审批, 病假, 产假",
    )

    # ─── Sort order ───
    sort_order: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="Excel行序号"
    )

    # ─── Excel 导入扩展字段 ───
    duty: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="职务"
    )
    report_grade: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="报表用职级"
    )
    departure_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="离职时间"
    )
    departure_reason: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="离职原因"
    )
    certificates: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="证书"
    )

    # ─── 招聘来源回链（onboard 时写入；历史员工为空）───
    candidate_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("hr.candidates.id"),
        nullable=True, comment="来源候选人（招聘入职回链）",
    )
    probation_end_date: Mapped[date | None] = mapped_column(
        Date, nullable=True,
        comment="转正到期日（空=按时长配置派生；试用期延长时写入新日期）",
    )
    # ─── 试用期管理（重点岗位/直属上级：飞书源表同步或 HR 维护）───
    is_key_position: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True,
        comment="是否重点岗位（影响试用期时长/安全考试节点/应交证件清单）",
    )
    direct_manager_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="直属上级姓名（转正评估第一级）"
    )

    # ─── Feishu sync metadata ───
    feishu_open_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="飞书 open_id"
    )
    feishu_record_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="飞书多维表格 record_id"
    )
    feishu_synced_at: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="上次飞书同步时间"
    )

    # ─── 动态计算属性 ───

    @property
    def computed_age(self) -> int | None:
        """从出生日期动态计算年龄（优于飞书静态值；非法日期容错防 500）。"""
        if not self.birth_year:
            return self.age  # fallback to stored value
        today = date.today()
        age = today.year - self.birth_year
        if self.birth_month:
            if self.birth_day:
                try:
                    birthday_this_year = date(today.year, self.birth_month, self.birth_day)
                except ValueError:
                    # 数据源存在非法日期（如 2 月 30 日），退回按月份粗算或存值
                    if 1 <= self.birth_month <= 12 and today.month < self.birth_month:
                        age -= 1
                    return age
                if today < birthday_this_year:
                    age -= 1
            elif today.month < self.birth_month:
                age -= 1
        return age

    @property
    def computed_tenure(self) -> str | None:
        """从入职日期动态计算司龄。"""
        if not self.hire_date:
            return self.company_tenure  # fallback to stored value
        today = date.today()
        delta = today - self.hire_date
        years = delta.days // 365
        months = (delta.days % 365) // 30
        if years > 0:
            return f"{years}年{months}个月"
        return f"{months}个月"

    @property
    def computed_tenure_years(self) -> float | None:
        """司龄（年，数值格式，用于统计）。"""
        if not self.hire_date:
            return None
        delta = date.today() - self.hire_date
        return round(delta.days / 365.25, 1)

    # 试用期类别集合（时长按 probation_config 配置：一般/重点岗位两档）
    _PROBATION_CATEGORIES = {"试用期", "实习转试用", "实习生"}

    @property
    def computed_probation_end(self) -> date | None:
        """转正到期日：显式值优先（延长后写入），否则按时长配置派生（入职+N月-1天）。"""
        from app.modules.hr.probation_config import probation_months

        if self.status_category not in self._PROBATION_CATEGORIES:
            return None
        if self.probation_end_date:
            return self.probation_end_date
        if not self.hire_date:
            return None
        months = probation_months(self.is_key_position)
        return self.hire_date + relativedelta(months=months, days=-1)

    @property
    def computed_probation_days_left(self) -> int | None:
        """距转正到期天数（负数=已过期；非试用期返回 None）。"""
        end = self.computed_probation_end
        if end is None:
            return None
        return (end - date.today()).days


class TrainingRosterProfile(BaseModel):
    """培训人员名单（脱敏独立数据集）。

    人员增减跟随员工档案同步（新增复制初值、离职/删除移除），
    字段值由培训管理独立维护，不被总表覆盖；只含白名单字段，
    敏感个人信息（身份证/学校/专业/出生/联系方式等）一律不存在。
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


class OffboardingRecord(BaseModel):
    __tablename__ = "offboarding_records"
    __table_args__ = (
        Index("ix_offboarding_employee_id", "employee_id"),
        Index("ix_offboarding_date", "offboarding_date"),
        {"schema": "hr"},
    )

    employee_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.employees.id"),
        nullable=False,
        comment="员工ID",
    )
    offboarding_date: Mapped[date] = mapped_column(
        Date, nullable=False, comment="离职日期"
    )
    offboarding_type: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="辞职",
        server_default="辞职",
        comment="离职类型: 辞职, 辞退, 合同到期, 退休, 其他",
    )
    reason: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="离职原因"
    )
    handover_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="待交接",
        server_default="待交接",
        comment="交接状态: 待交接, 交接中, 已完成",
    )
    notes: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="备注"
    )

    employee: Mapped["Employee"] = relationship("Employee", lazy="select")


class DepartureRecord(BaseModel):
    __tablename__ = "departure_records"
    __table_args__ = (
        Index("ix_departure_department", "department"),
        Index("ix_departure_offboarding_date", "offboarding_date"),
        Index("ix_departure_feishu_record_id", "feishu_record_id"),
        Index("ix_departure_employee_number", "employee_number"),
        {"schema": "hr"},
    )

    # ─── Basic info ───
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="姓名")
    employee_number: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="工号（飞书离职人员管理表同步；关联员工档案）"
    )
    department: Mapped[str] = mapped_column(String(64), nullable=False, comment="部门")
    team: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="班组")
    position: Mapped[str] = mapped_column(String(64), nullable=False, comment="职位")
    duty: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="职务")
    rank: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="职级（如 S5）")
    rank_category: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="岗位职级（职业技能岗位/技术职级等）"
    )
    job_category: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="职类")
    employee_category: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="员工性质（转正员工/退休返聘等；看板按用工性质月度离职分组用）"
    )
    gender: Mapped[str | None] = mapped_column(String(8), nullable=True, comment="性别")
    status_category: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="统计类别（人力资源分析：生产一线/生产辅助等）")

    # ─── Dates & tenure ───
    livo_entry_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="入丽珠时间")
    factory_entry_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="进厂时间")
    work_start_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="参加工作时间")
    offboarding_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="离职日期")
    company_tenure_at_leave: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="离职时司龄")

    # ─── Education ───
    education: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="学历")
    school: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="毕业学校")
    major: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="专业")
    degree_type: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="学位类型")
    classification: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="分类：全日制/非全日制")

    # ─── Personal ───
    id_card: Mapped[str | None] = mapped_column(String(18), nullable=True, comment="身份证号")
    id_card_expiry: Mapped[date | None] = mapped_column(Date, nullable=True, comment="身份证有效期")
    native_place: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="籍贯")
    ethnicity: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="民族")
    household_type: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="户籍类型")
    marital_status: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="婚姻状况")
    political_status: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="政治面貌")
    residence_address: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="居住地址（敏感，展示时脱敏）"
    )

    # ─── Contact ───
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="手机")
    emergency_contact_name: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="紧急联系人姓名")
    emergency_contact_phone: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="紧急联系人电话")
    emergency_contact_relation: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="紧急联系人|关系")
    bank_account: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="银行卡号")

    # ─── Contract ───
    contract_type: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="合同期限")
    contract_start_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="合同开始日期")
    contract_end_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="合同结束日期")

    # ─── Work history ───
    transfer_history: Mapped[str | None] = mapped_column(Text, nullable=True, comment="异动（含曾经工作部门、岗位)")

    # ─── Offboarding specific ───
    offboarding_type: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="辞职",
        server_default="辞职",
        comment="离职类型: 辞职, 辞退, 合同到期, 退休, 其他",
    )
    offboarding_reason: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True, comment="离职原因（多选）"
    )
    offboarding_reason_2: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True, comment="离职原因2（多选）"
    )
    offboarding_remarks: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True, comment="离职备注（多选）"
    )

    # ─── Other ───
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注")
    certificates: Mapped[str | None] = mapped_column(Text, nullable=True, comment="证书")

    # ─── Feishu sync metadata ───
    feishu_record_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="飞书多维表格 record_id"
    )
    feishu_synced_at: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="上次飞书同步时间"
    )

    # ─── 离职证明签收 ───
    # 系统只在公司内网可达，员工签收不走外部链接：到人事办公室在公司电脑上手写签名，
    # 或在纸质件上签字后由 HR 登记；下面几列是签收结果（employee_sync 同步不触碰）。
    cert_issued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="解除劳动关系证明开具时间（离职办理流程回写）"
    )
    cert_sign_status: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="签收状态: signed（存量数据里可能有早期线上签字留下的 pending）"
    )
    cert_signed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="签收时间"
    )
    cert_sign_image: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="手写签名图片 base64（人事办公室电脑上当面手写）"
    )
    cert_sign_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="签收人姓名"
    )

    # ─── 离职合同台账（劳动合同管理 P3）───
    # 合同信息（历次起止/签订次数/最后期限/终止方式/终止日期）按工号从 labor_contracts
    # 实时聚合、不落快照；这里只存必须人工维护的项。
    ORIGINAL_UNRECOVERED = "unrecovered"
    ORIGINAL_RECOVERED = "recovered"
    ORIGINAL_WAIVED = "waived"
    ORIGINAL_STATUS_LABELS = {
        ORIGINAL_UNRECOVERED: "未回收",
        ORIGINAL_RECOVERED: "已回收",
        ORIGINAL_WAIVED: "无需回收",
    }
    contract_termination_type: Mapped[str | None] = mapped_column(
        String(24), nullable=True,
        comment="合同终止方式人工更正值；空=按合同到期日与离职类型自动判定",
    )
    contract_approval_ref: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="审批依据（审批实例/流程单号，人工补录）"
    )
    separation_process_no: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
        comment="离职流程单号（人工补录；有离职办结单时以办结单编号为准）",
    )
    contract_original_status: Mapped[str] = mapped_column(
        String(16), nullable=False,
        default=ORIGINAL_UNRECOVERED, server_default=ORIGINAL_UNRECOVERED,
        comment="合同原件回收状态: unrecovered 未回收 / recovered 已回收 / waived 无需回收",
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


class OnboardingRecord(BaseModel):
    __tablename__ = "onboarding_records"
    __table_args__ = (
        Index("ix_onboarding_employee_number", "employee_number"),
        Index("ix_onboarding_department", "department"),
        Index("ix_onboarding_hire_date", "hire_date"),
        Index("ix_onboarding_feishu_record_id", "feishu_record_id"),
        {"schema": "hr"},
    )

    # ─── Core identifiers ───
    seq_number: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="编号（飞书自动编号）"
    )
    employee_number: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="工号"
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="姓名")
    domain_account: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="域账号"
    )

    # ─── Department & job ───
    department: Mapped[str] = mapped_column(String(64), nullable=False, comment="部门")
    team: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="班组")
    position: Mapped[str] = mapped_column(String(64), nullable=False, comment="岗位")
    job_category: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="职类"
    )
    status_category: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="统计类别"
    )

    # ─── Employment status ───
    is_employed: Mapped[str | None] = mapped_column(
        String(8), nullable=True, comment="是否在职: 是/否"
    )

    # ─── Dates ───
    hire_date: Mapped[date] = mapped_column(Date, nullable=False, comment="入职时间")
    factory_entry_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="进厂时间"
    )
    livo_entry_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="入丽珠时间"
    )
    work_start_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="参加工作时间"
    )
    graduation_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="毕业时间"
    )
    birth_month: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="出生月份"
    )
    birth_day: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="出生日期"
    )

    # ─── Contract ───
    contract_type: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="合同期限"
    )
    contract_start_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="第一次合同起点"
    )
    contract_end_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="第一次合同终止"
    )
    contract_start_2: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="第二次合同起点"
    )
    contract_end_2: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="第二次合同终止"
    )
    contract_start_3: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="第三次合同起点"
    )
    contract_end_3: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="第三次合同终止"
    )
    contract_start_4: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="第四次合同起点"
    )
    contract_end_4: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="第四次合同终止"
    )

    # ─── Computed (read-only mirrors of Feishu formulas) ───
    age: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="年龄（飞书公式）"
    )
    work_years: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="工作年限（飞书公式）"
    )
    factory_tenure: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="厂龄（飞书公式）"
    )
    company_tenure: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="司龄（飞书公式）"
    )
    hire_month: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="入职月份（飞书公式）"
    )

    # ─── Education ───
    school: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="毕业学校"
    )
    education: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="学历"
    )
    major: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="专业"
    )
    classification: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="分类：全日制/非全日制"
    )

    # ─── Personal info ───
    id_card: Mapped[str | None] = mapped_column(
        String(18), nullable=True, comment="身份证号"
    )
    id_card_expiry: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="身份证到期日"
    )
    id_card_address: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="身份证地址|家庭地址"
    )
    current_address: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="现住址"
    )
    marital_status: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="婚姻状况"
    )
    household_type: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="户籍类型"
    )
    political_status: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="政治面貌"
    )

    # ─── Contact ───
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="手机")
    email: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="邮箱"
    )
    emergency_contact_phone: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="紧急联系人电话"
    )
    emergency_contact_relation: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="紧急联系人|关系"
    )

    # ─── Banking ───
    bank_account: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="银行卡号"
    )
    bank_account_location: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="银行卡开户地"
    )

    # ─── Other ───
    training_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="培训档案编号"
    )
    transfer_history: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="异动（含曾经工作部门、岗位)"
    )
    remarks: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True, comment="备注（多选）"
    )

    # ─── Source ───
    source: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="来源: feishu/approval"
    )

    # ─── Feishu sync metadata ───
    feishu_record_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="飞书多维表格 record_id"
    )
    feishu_synced_at: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="上次飞书同步时间"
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


# ─── Trainer ───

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


# ─── Department Training Personnel ───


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


# ─── 厂级培训（一级集中 + 部门二级转训） ───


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
    level1_all_departments: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="全员参加一级培训的部门（HR 发起时手动勾选）"
    )
    level1_include_roles: Mapped[list | None] = mapped_column(
        JSON, nullable=True,
        comment="一级名单带出的角色分类（部门负责人/安全员/一级培训师；null=默认全部三类）",
    )
    level1_roster: Mapped[list | None] = mapped_column(
        JSON, nullable=True,
        comment="一级名单快照 [{employee_number,name,department,roles,reasons}]",
    )
    level1_meta: Mapped[dict | None] = mapped_column(
        JSON, nullable=True,
        comment="快照元信息 {warnings:[], dept_plan:{}, computed_at}",
    )
    level1_extras: Mapped[list | None] = mapped_column(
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
    level1_exclusions: Mapped[list | None] = mapped_column(
        JSON, nullable=True,
        comment="手动移出的一级人员 [{employee_number,name,department,roles,reasons}]；刷新名单时保留",
    )
    assessment_method: Mapped[str | None] = mapped_column(
        String(16), nullable=True,
        comment="实际考核方式：问答/笔试（空串=不出考核材料）；null=跟随年度计划明细的考核方式",
    )
    assessment_questions: Mapped[list | None] = mapped_column(
        JSON, nullable=True,
        comment="考核题目快照 [{type,question,answer,score,source}]：一级材料与考核矩阵共用",
    )


class FactoryTrainingDeptRecord(BaseModel):
    """厂级二级培训（部门转训）记录：由该部门参加一级培训的角色人转训。

    trainers 是该部门的二级培训师（默认=参加一级培训的 一级培训师/部门负责人/安全员）；
    trainer_employee_number / trainer_name 保留首位培训师，兼容旧数据与台账讲师列。
    """

    __tablename__ = "factory_training_dept_records"
    __table_args__ = (
        Index("ix_factory_rec_batch", "batch_id"),
        Index("ix_factory_rec_department", "department"),
        Index("ix_factory_rec_status", "status"),
        UniqueConstraint("batch_id", "department", name="uq_factory_rec_batch_dept"),
        {"schema": "hr"},
    )

    batch_id: Mapped[str] = mapped_column(
        String(36), nullable=False, comment="厂级培训批次 ID"
    )
    department: Mapped[str] = mapped_column(String(128), nullable=False, comment="转训部门")
    trainer_employee_number: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="转训人工号（默认该部门一级培训师）"
    )
    trainer_name: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="转训人姓名")
    training_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="二级转训日期")
    attachment_key: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="名单附件对象存储 key"
    )
    attachment_name: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="名单附件文件名")
    attachment_content_type: Mapped[str | None] = mapped_column(String(100), nullable=True, comment="附件 MIME")
    attachment_size: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="附件大小（字节）")
    trainees: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="二级参训名单 [{employee_number,name}]（已按工号去重、剔除一级人员）"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="待转训", server_default="待转训",
        comment="待转训/已完成",
    )
    ledgers_written_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="最近一次写入培训台账时间"
    )
    trainers: Mapped[list | None] = mapped_column(
        JSON, nullable=True,
        comment="二级培训师 [{employee_number,name,role}]：该部门参加一级的角色人自动带入，登记时可改",
    )
    assessment_questions: Mapped[list | None] = mapped_column(
        JSON, nullable=True,
        comment="这个部门自己选的考核题目快照 [{type,question,options,answer,score,source}]；null=用批次（一级）那套",
    )


# ─── SOP Catalog ───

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


class HrPosition(BaseModel):
    """部门职位表：按部门存储可选职位列表"""
    __tablename__ = "positions"
    __table_args__ = (
        Index("ix_positions_department", "department"),
        {"schema": "hr"},
    )

    department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="部门名称"
    )
    name: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="职位名称"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="排序"
    )
    headcount: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="编制人数（人力看板编制达成率依据）"
    )
    # 招聘岗位信息：每个岗位一份可复用的岗位描述。新建岗位需求时带出到需求上（需求存的是当时的副本，可单独改）
    recruitment_duties: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="招聘岗位信息：岗位职责"
    )
    recruitment_requirements: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="招聘岗位信息：任职要求"
    )


class HeadcountPlan(BaseModel):
    """部门定编表：随员工档案同步从飞书多维表格「定编数」表单向拉取。

    现有人数/缺编不在本表存储：页面按 hr.employees 实时统计（口径更准），
    飞书手填的「现有人数」仅留档 source_current_count 供对账参考。
    """

    __tablename__ = "headcount_plans"
    __table_args__ = (
        UniqueConstraint("department", name="uq_headcount_plans_department"),
        Index("ix_headcount_plans_record_id", "feishu_record_id"),
        {"schema": "hr"},
    )

    department: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="部门名称（与定编表一致）"
    )
    department_quota: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0",
        comment="部门定编人数",
    )
    position_detail: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default="",
        comment="岗位明细原文（如「经理×1; 副经理×1」）",
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="排序"
    )
    source_current_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="飞书表手填「现有人数」（仅参考，不做计算口径）"
    )
    feishu_record_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="飞书多维表格 record_id"
    )
    feishu_synced_at: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="上次飞书同步时间"
    )


class HrIncidentRecord(BaseModel):
    """工伤/劳动纠纷台账（人力看板用工风险指标数据源）。"""

    __tablename__ = "hr_incident_records"
    __table_args__ = (
        Index("ix_hr_incident_type", "incident_type"),
        Index("ix_hr_incident_occurred_date", "occurred_date"),
        {"schema": "hr"},
    )

    incident_type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="work_injury 工伤 / labor_dispute 劳动纠纷"
    )
    employee_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="当事人姓名"
    )
    employee_number: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="当事人工号"
    )
    department: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="所属部门"
    )
    occurred_date: Mapped[str | None] = mapped_column(
        String(32), nullable=True, comment="发生日期 YYYY-MM-DD"
    )
    description: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="情况描述"
    )
    status: Mapped[str] = mapped_column(
        String(32), default="processing", server_default="processing",
        comment="processing 处理中 / closed 已结案"
    )
    remark: Mapped[str | None] = mapped_column(String(200), nullable=True, comment="备注")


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
    questions: Mapped[dict | None] = mapped_column(JSON, nullable=True, comment="题目快照")
    full_score: Mapped[int] = mapped_column(Integer, nullable=False, default=100, server_default="100")
    pass_line: Mapped[int] = mapped_column(Integer, nullable=False, default=60, server_default="60")
    choice_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    true_false_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    multi_choice_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    fill_blank_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="AI生成", server_default="AI生成")


# ─── QA 题库与问答考核 ───


class QuestionBank(BaseModel):
    """共享题库：问答考核从题库选题。"""

    __tablename__ = "question_bank"
    __table_args__ = (
        Index("ix_question_bank_file_no", "file_no"),
        {"schema": "hr"},
    )

    file_no: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="SOP/文件编号")
    question: Mapped[str] = mapped_column(Text, nullable=False, comment="题目")
    answer: Mapped[str | None] = mapped_column(Text, nullable=True, comment="参考答案")
    score: Mapped[int | None] = mapped_column(Integer, nullable=True, default=10, comment="分值")
    source: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="来源：手工录入 / docx_import")
    subject: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="关联主题（检索用）")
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
    questions: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="题目快照")
    question_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="题目数量")
    full_score: Mapped[int] = mapped_column(Integer, nullable=False, default=100, server_default="100", comment="满分")
    excellent_line: Mapped[int] = mapped_column(Integer, nullable=False, default=90, server_default="90", comment="优秀线")
    pass_line: Mapped[int] = mapped_column(Integer, nullable=False, default=80, server_default="80", comment="合格线")
    trainee_names: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="受训人员姓名列表")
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
    wrong_questions: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="错题序号（1-indexed）")
    total_score: Mapped[int] = mapped_column(Integer, nullable=False, default=100, server_default="100", comment="总分")
    grade: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="等级：优秀/合格/不合格")
    result_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="成绩说明（错题多时长文本，不限长）")
    assessed_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="考核日期")


class SystemSetting(BaseModel):
    """系统设置键值表"""

    __tablename__ = "system_settings"
    __table_args__ = (
        UniqueConstraint("key"),
        Index("ix_system_settings_key", "key", unique=True),
        {"schema": "hr"},
    )

    key: Mapped[str] = mapped_column(String(64), nullable=False, comment="配置键")
    value: Mapped[str] = mapped_column(Text, server_default="", nullable=False, comment="配置值")
    description: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="说明")


class EmailLog(BaseModel):
    """邮件发送日志"""

    __tablename__ = "email_logs"
    __table_args__ = (
        Index("ix_email_logs_employee_id", "employee_id"),
        {"schema": "hr"},
    )

    email_type: Mapped[str] = mapped_column(String(32), nullable=False, comment="类型: offer / departure_cert")
    employee_id: Mapped[UUID | None] = mapped_column(ForeignKey("hr.employees.id"), nullable=True, comment="员工ID")
    employee_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    recipient: Mapped[str] = mapped_column(String(256), nullable=False, comment="收件邮箱")
    subject: Mapped[str] = mapped_column(String(256), nullable=False, comment="邮件主题")
    status: Mapped[str] = mapped_column(String(16), server_default="sent", nullable=False, comment="sent / failed")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True, comment="失败原因")


class TransferRecord(BaseModel):
    """员工异动记录"""

    __tablename__ = "transfer_records"
    __table_args__ = (
        Index("ix_transfer_records_employee_id", "employee_id"),
        Index("ix_transfer_records_effective_date", "effective_date"),
        {"schema": "hr"},
    )

    employee_id: Mapped[UUID] = mapped_column(nullable=False, comment="员工ID")
    transfer_type: Mapped[str] = mapped_column(String(16), nullable=False, server_default="调动", comment="类型: 晋升/转岗/产假复岗（档案页异动记录维护）")
    from_department: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="原部门")
    to_department: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="新部门")
    from_position: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="原岗位")
    to_position: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="新岗位")
    effective_date: Mapped[date] = mapped_column(Date, nullable=False, comment="生效日期")
    reason: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="原因")
    approval_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="审批单号")
    remark: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="备注")


# ─── 招聘：岗位需求 ───


class ResumeScreeningResult(BaseModel):
    """AI 简历筛选结果：按岗位要求对 PDF 简历全文打分排名，辅助初筛过滤。

    报告结构对齐培训管理的《岗位适配度分析+复试推荐意见》范例，并按 HR 飞书
    AI 直聘筛选表补充：候选人信息卡片 / 核心评价一句话 / 四维分组打分 / 人才分类。
    """

    __tablename__ = "resume_screening_results"
    __table_args__ = (
        Index("ix_rsr_job_requirement", "job_requirement_id"),
        Index("ix_rsr_total_score", "total_score"),
        Index("ix_rsr_candidate", "candidate_id"),
        {"schema": "hr"},
    )

    job_requirement_id: Mapped[UUID] = mapped_column(nullable=False, comment="筛选时依据的岗位需求")
    # 岗位侧候选人简历直接初筛时回链候选人（上传初筛→转候选人的老链路为空）
    candidate_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联的候选人（岗位侧直接初筛时回写）")
    # JD 快照：岗位要求后续被编辑也不影响历史筛选结果的解读
    jd_snapshot: Mapped[str] = mapped_column(Text, nullable=False, comment="筛选时的岗位要求文本快照")
    file_name: Mapped[str] = mapped_column(String(256), nullable=False, comment="简历文件名")
    resume_file_path: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="简历 PDF 存储路径（转候选人时挂到 resume_url）",
    )
    candidate_name: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="AI 从简历中识别的姓名",
    )
    core_evaluation: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="核心评价一句话：优势+但书+待确认点（对齐 AI 直聘表）",
    )
    talent_category: Mapped[str | None] = mapped_column(
        String(2), nullable=True, comment="人才分类：A-关键人才/B-潜力人才/C-普通简历",
    )
    candidate_profile: Mapped[dict | None] = mapped_column(
        JSON, nullable=True,
        comment="候选人信息卡片（AI 结构化解析）：{education, school, major, current_position, "
                "current_company, expected_position, intended_city, work_years, age, gender, "
                "employment_status, skills, phone, email}",
    )
    dimension_assessment: Mapped[dict | None] = mapped_column(
        JSON, nullable=True,
        comment="能力维度评估：{组: [{label, text}]}，四组固定（专业能力/基础匹配/发展潜力/软实力），"
                "基础匹配项带 ✅/⚠️/❌ 标记",
    )
    match_report: Mapped[str | None] = mapped_column(
        Text, nullable=True,
        comment="候选人匹配度报告全文（信息卡片+评估概览+维度评估+综合结论，结构化字段拼装，可直接转发）",
    )

    total_score: Mapped[int] = mapped_column(Integer, nullable=False, comment="综合胜任度总分 0-100")
    recommendation: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="推荐档位：强烈推荐/推荐/待定/不推荐",
    )
    # ── 适配度分析报告 ──
    advantages: Mapped[list[dict] | None] = mapped_column(
        JSON, nullable=True, comment="优势分析：[{title, detail}]",
    )
    flaws: Mapped[list[dict] | None] = mapped_column(
        JSON, nullable=True, comment="核心硬伤：[{title, detail}]",
    )
    score_table: Mapped[list[dict] | None] = mapped_column(
        JSON, nullable=True,
        comment="胜任度打分表：[{group, dimension, score, comment}]（四组固定：专业能力/基础匹配/发展潜力/软实力，组内维度按岗位定制）",
    )
    final_verdict: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="最终推荐意见结论（一句话）",
    )
    final_reasons: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True, comment="最终推荐意见支撑理由：[string]",
    )
    resume_excerpt: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="简历全文开头摘录（回看/复筛用）",
    )
    model_version: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="AI 模型版本")
    created_by_name: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="筛选操作人")


class JobRequirement(BaseModel):
    __tablename__ = "job_requirements"
    __table_args__ = (
        Index("ix_job_req_department", "department"),
        Index("ix_job_req_status", "status"),
        {"schema": "hr"},
    )

    position_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="岗位名称")
    department: Mapped[str] = mapped_column(String(64), nullable=False, comment="需求部门")
    headcount: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1", comment="招聘人数")
    hired_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0", comment="已入职人数")
    requirements: Mapped[str | None] = mapped_column(Text, nullable=True, comment="岗位要求描述")
    duties: Mapped[str | None] = mapped_column(Text, nullable=True, comment="岗位职责描述（胜任度报告「岗位要求回顾」用）")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="招聘中", server_default="招聘中", comment="招聘中/已关闭")
    urgency: Mapped[str | None] = mapped_column(String(8), nullable=True, comment="紧急程度")
    owner: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="用人部门负责人姓名")
    deadline: Mapped[date | None] = mapped_column(Date, nullable=True, comment="期望到岗日期")


# ─── 招聘：候选人 ───


class Candidate(BaseModel):
    __tablename__ = "candidates"
    __table_args__ = (
        Index("ix_candidates_status", "status"),
        Index("ix_candidates_email", "email"),
        Index("ix_candidates_job_requirement_id", "job_requirement_id"),
        {"schema": "hr"},
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="姓名")
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="手机")
    email: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="邮箱")
    position: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="应聘岗位")
    department: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="部门")
    gender: Mapped[str | None] = mapped_column(String(8), nullable=True, comment="性别")
    school: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="学校")
    education: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="学历")
    major: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="专业")
    graduation_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="毕业时间")
    resume_url: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="简历文件路径")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="待筛选", server_default="待筛选", comment="状态: 待筛选/已筛选/待部门审核/面试中/已面试/录用中/已录用/待入职审批/已入职/已拒绝")
    recommendation_level: Mapped[str | None] = mapped_column(String(8), nullable=True, comment="推荐等级")
    match_report: Mapped[str | None] = mapped_column(Text, nullable=True, comment="匹配报告")
    job_requirement_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联岗位需求")
    candidate_type: Mapped[str] = mapped_column(String(8), nullable=False, default="职能", server_default="职能", comment="候选人类型: 普工/职能")
    offer_status: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="Offer状态: 已发送/已接受/已拒绝/已过期")
    offer_sent_at: Mapped[date | None] = mapped_column(Date, nullable=True, comment="Offer发送时间")
    source: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="简历来源")
    expected_salary: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="期望薪资")
    current_company: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="当前公司")
    work_years: Mapped[int | None] = mapped_column(Integer, nullable=True, comment="工作年限")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注")


# ─── 招聘：候选人状态流转日志 ───


class CandidateStatusLog(BaseModel):
    __tablename__ = "candidate_status_logs"
    __table_args__ = (
        Index("ix_csl_candidate_id", "candidate_id"),
        {"schema": "hr"},
    )

    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    from_status: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="原状态")
    to_status: Mapped[str] = mapped_column(String(16), nullable=False, comment="新状态")
    operator: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="操作人")
    remark: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="备注")


# ─── 招聘：面试记录 ───


class Interview(BaseModel):
    # 允许非 Mapped 注解存在（calendar_sync_error 为运行期属性，不映射列）
    __allow_unmapped__ = True
    __tablename__ = "interviews"
    __table_args__ = (
        Index("ix_interviews_candidate_id", "candidate_id"),
        Index("ix_interviews_interview_date", "interview_date"),
        Index("ix_interviews_interviewer_date", "interviewer", "interview_date"),
        {"schema": "hr"},
    )

    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    job_requirement_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联岗位需求")
    interview_type: Mapped[str] = mapped_column(String(16), nullable=False, default="初试", server_default="初试", comment="初试/复试/终试")
    interview_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="面试日期")
    start_time: Mapped[time | None] = mapped_column(Time, nullable=True, comment="面试开始时间（钟点）")
    end_time: Mapped[time | None] = mapped_column(Time, nullable=True, comment="面试结束时间（钟点）")
    interviewer: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="面试官")
    location: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="面试地点")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="待安排", server_default="待安排", comment="待安排/已安排/已完成/已取消")
    transcript_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="面试逐字稿（HR粘贴）")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注")
    calendar_event_id: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="飞书日历事件ID")
    # 面试官评分卡推送记录：推送后面试官在飞书卡上直接打分提交，回写人工面试评价
    score_push_open_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="最近一次评分卡推送的面试官 open_id")
    score_pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="最近一次评分卡推送时间")

    # 非持久化属性（非 Mapped 注解，SQLAlchemy 不映射）：
    # 飞书日历同步失败原因，服务层赋值、随响应返回供前端提示
    calendar_sync_error: str | None = None


class InterviewStatusLog(BaseModel):
    """面试状态流转日志（镜像 CandidateStatusLog 模式）。"""

    __tablename__ = "interview_status_logs"
    __table_args__ = (
        Index("ix_isl_interview_id", "interview_id"),
        {"schema": "hr"},
    )

    interview_id: Mapped[UUID] = mapped_column(nullable=False, comment="面试ID")
    from_status: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="原状态")
    to_status: Mapped[str] = mapped_column(String(16), nullable=False, comment="新状态")
    operator: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="操作人")
    remark: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="备注")


class InterviewFeedback(BaseModel):
    """人工面试评价：面试官结构化打分与结论（区别于 AI 胜任度报告）。

    每场面试一条（部分唯一索引）；dimensions 为固定四维度
    [{name, score(1-5), comment}]。
    """

    __tablename__ = "interview_feedbacks"
    __table_args__ = (
        Index(
            "uq_if_interview", "interview_id", unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    interview_id: Mapped[UUID] = mapped_column(nullable=False, comment="面试ID")
    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    evaluator: Mapped[str] = mapped_column(String(64), nullable=False, comment="评价人（面试官）")
    dimensions: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="维度评分 [{name, score(1-5), comment}]"
    )
    overall_comment: Mapped[str | None] = mapped_column(Text, nullable=True, comment="总体评价")
    result: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="结论：通过/待定/不通过"
    )


# ─── 招聘：候选人胜任度分析报告（多维度） ───


class CandidateAnalysisReport(BaseModel):
    """候选人胜任度多维分析报告：面试记录提交后 AI 自动生成。

    维度评分/星级/优势风险/综合评分/推荐等级/面试建议/培养建议。
    """

    __tablename__ = "candidate_analysis_reports"
    __table_args__ = (
        Index("ix_car_candidate", "candidate_id"),
        Index(
            "uq_car_interview", "interview_id", unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    job_requirement_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联岗位需求")
    interview_id: Mapped[UUID] = mapped_column(nullable=False, comment="关联面试记录")
    basic_info: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="候选人基本信息 [{label, value}]（AI 从简历正文/面试记录提取）"
    )
    jd_review: Mapped[str | None] = mapped_column(Text, nullable=True, comment="岗位要求回顾原文（生成时从JD拷贝存档）")
    dimensions: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="维度评估 [{name, score, star, assessment}]"
    )
    strengths: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="核心优势 [str]")
    risks: Mapped[list | None] = mapped_column(JSON, nullable=True, comment="潜在风险 [str]")
    total_score: Mapped[float | None] = mapped_column(Float, nullable=True, comment="综合胜任度评分（0-100）")
    recommend_level: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="推荐等级：强烈推荐/推荐/待定/不推荐"
    )
    interview_suggestions: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="面试建议 [str]（联动写入面试备注）"
    )
    training_suggestions: Mapped[list | None] = mapped_column(
        JSON, nullable=True, comment="录用后培养建议 [str]"
    )
    raw_text: Mapped[str | None] = mapped_column(Text, nullable=True, comment="AI 原始输出")
    model_version: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="模型版本")
    generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="生成时间"
    )


# ─── 招聘：AI 面试评估 ───


class CandidateAiEvaluation(BaseModel):
    __tablename__ = "candidate_ai_evaluations"
    __table_args__ = (
        Index("ix_cae_candidate_id", "candidate_id"),
        Index("ix_cae_interview_id", "interview_id"),
        {"schema": "hr"},
    )

    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    job_requirement_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联岗位需求")
    interview_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联面试记录")

    # 评分（1-10）
    jd_match_score: Mapped[float | None] = mapped_column(nullable=True, comment="JD匹配度")
    professional_score: Mapped[float | None] = mapped_column(nullable=True, comment="专业能力")
    communication_score: Mapped[float | None] = mapped_column(nullable=True, comment="沟通表达")
    learning_score: Mapped[float | None] = mapped_column(nullable=True, comment="学习能力")
    stability_score: Mapped[float | None] = mapped_column(nullable=True, comment="稳定性评估")
    overall_score: Mapped[float | None] = mapped_column(nullable=True, comment="综合评分")

    # 文本评价
    strengths: Mapped[str | None] = mapped_column(Text, nullable=True, comment="优势")
    weaknesses: Mapped[str | None] = mapped_column(Text, nullable=True, comment="不足")
    ai_summary: Mapped[str | None] = mapped_column(Text, nullable=True, comment="AI综合评价")
    risk_flags: Mapped[str | None] = mapped_column(Text, nullable=True, comment="风险提示")

    # 快照与元数据
    jd_text_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True, comment="评估时JD快照")
    transcript_snapshot: Mapped[str | None] = mapped_column(Text, nullable=True, comment="评估时逐字稿快照")
    model_version: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="AI模型版本")
    evaluated_at: Mapped[datetime | None] = mapped_column(nullable=True, comment="评估时间")


# ─── 招聘：候选人推送审核 ───


class CandidateReview(BaseModel):
    __tablename__ = "candidate_reviews"
    __table_args__ = (
        Index("ix_cr_candidate_id", "candidate_id"),
        Index("ix_cr_status", "status"),
        Index("ix_cr_reviewer", "reviewer"),
        {"schema": "hr"},
    )

    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    job_requirement_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="关联岗位需求")
    pushed_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="推送人(HR)")
    push_note: Mapped[str | None] = mapped_column(Text, nullable=True, comment="推送备注")
    reviewer: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="审核人(用人部门负责人)")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="待审核", server_default="待审核", comment="待审核/已同意/已拒绝")
    review_comment: Mapped[str | None] = mapped_column(Text, nullable=True, comment="审核意见")
    reviewed_at: Mapped[datetime | None] = mapped_column(nullable=True, comment="审核时间")
    review_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="部门审核", server_default="部门审核",
        comment="部门审核 / 入职审批"
    )


class OnboardingTask(BaseModel):
    """入职子任务（体检、资料审核、合同签署、入职培训）"""

    __tablename__ = "onboarding_tasks"
    __table_args__ = (
        Index("ix_onboarding_tasks_candidate", "candidate_id"),
        {"schema": "hr"},
    )

    candidate_id: Mapped[UUID] = mapped_column(nullable=False, comment="候选人ID")
    task_type: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="任务类型：体检/资料审核/合同签署/入职培训"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="待完成", server_default="待完成",
        comment="待完成 / 已完成"
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, comment="排序")
    completed_at: Mapped[datetime | None] = mapped_column(nullable=True, comment="完成时间")
    completed_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="完成人")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注")


# ─── 员工自定义分类标签 ───


class EmployeeTag(BaseModel):
    """员工自定义分类标签，按创建人隔离数据。"""

    __tablename__ = "employee_tags"
    __table_args__ = (
        Index("ix_employee_tags_employee", "employee_number"),
        Index("ix_employee_tags_creator", "created_by"),
        # 活跃行唯一（与 fix_batch2_manual 迁移一致，防 autogenerate 误删）
        Index(
            "uq_employee_tags_active",
            "employee_number",
            "tag_name",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    employee_number: Mapped[str] = mapped_column(String(32), nullable=False, comment="员工工号")
    tag_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="标签名称")
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, comment="创建人")


class EmployeeClassification(BaseModel):
    """员工自定义分类清单：培训管理员维护，员工档案以「下拉选项」形式选择。"""

    __tablename__ = "employee_classifications"
    __table_args__ = (
        Index("ix_employee_classifications_creator", "created_by"),
        {"schema": "hr"},
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="分类名称")
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, comment="创建人")


# ─── SOP 培训统筹总表 ───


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
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="创建人")
    related_departments: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="关联相关部门（二级表按此自动生成），JSON 数组"
    )


# ─── SOP 培训文件登记表 ───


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
    complete_time: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="R：培训完成时间；T：培训课时（日期+时段）")
    trainer: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="培训师（集中培训时填写）")
    trainees: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="培训对象，默认「X部门全体员工及相关部门培训师」")
    involved_departments: Mapped[str | None] = mapped_column(Text, nullable=True, comment="培训涉及部门，JSON 数组")
    change_note: Mapped[str | None] = mapped_column(Text, nullable=True, comment="变更内容（新制订/修改原因）")
    color: Mapped[str] = mapped_column(String(8), nullable=False, default="新增", server_default="新增", comment="新增/撤销/修改")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="草稿", server_default="草稿", comment="草稿/已提交")
    initiator_department: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="发起部门（主办部门）")
    created_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="登记人")


# ─── SOP 培训二级表（按部门） ───


class SopTrainingEntry(BaseModel):
    """SOP 培训二级表：登记提交后按培训涉及部门自动生成的部门级培训记录。"""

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
    trainer: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="培训师（生成材料时自动带出当前培训师）")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="待生成", server_default="待生成", comment="待生成/已生成"
    )
    complete_time: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="该部门培训完成时间/课时")
    classification: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="自定义分类，多选按「；」连接（对应创建人员工标签）"
    )
    personnel: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="分类人员，JSON 数组：[{\"employee_number\":\"\",\"name\":\"\"}]"
    )
    generated_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="生成材料操作人")
    generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="生成材料时间"
    )


# ─── 培训导出模板（用户自维护） ───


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


# ─── HR 内部多部门数据范围 ───


class HrUserDepartmentAccess(BaseModel):
    """多部门访问权限：允许用户访问其本部门之外的其他部门数据。"""

    __tablename__ = "user_department_access"
    __table_args__ = (
        Index("ix_uda_user_id", "user_id"),
        Index("uq_uda_user_dept_active", "user_id", "department", unique=True,
              postgresql_where=text("is_deleted = false")),
        {"schema": "hr"},
    )

    user_id: Mapped[UUID] = mapped_column(nullable=False, comment="用户ID (identity.users)")
    department: Mapped[str] = mapped_column(String(128), nullable=False, comment="可访问的部门名称")
    # 可管理内容：空 = 全部内容；取值见 hr.grant_scopes.GRANT_SCOPES。培训人员名单是基础项，不用列在这里
    scopes: Mapped[list[str] | None] = mapped_column(
        JSON, nullable=True,
        comment="可管理内容（空=全部）；培训人员名单恒生效，其余取值见 grant_scopes",
    )


# ─── 月度绩效考核 ───

class MonthlyPerformanceEvaluation(BaseModel):
    """月度部门负责人绩效考核主表"""

    __tablename__ = "monthly_performance_evaluations"
    __table_args__ = (
        Index("ix_mpe_department", "department"),
        Index("ix_mpe_month", "evaluation_month"),
        Index("ix_mpe_status", "status"),
        {"schema": "hr"},
    )

    department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="部门名称"
    )
    department_head: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="部门负责人姓名"
    )
    evaluator_leader: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="分管领导姓名"
    )
    evaluation_month: Mapped[str] = mapped_column(
        String(7), nullable=False, comment="考核月份 YYYY-MM"
    )
    headcount: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="考核定编"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default="draft",
        comment="状态: draft/self_submitted/leader_scored/confirmed",
    )
    self_submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="自评提交时间"
    )
    leader_submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="领导评分提交时间"
    )
    final_score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="部门加权总分（多项目评分保存后自动计算）"
    )

    items: Mapped[list["PerformanceEvaluationItem"]] = relationship(
        "PerformanceEvaluationItem", back_populates="evaluation",
        lazy="select", cascade="all, delete-orphan",
    )


class PerformanceEvaluationItem(BaseModel):
    """绩效考核指标明细"""

    __tablename__ = "performance_evaluation_items"
    __table_args__ = (
        Index("ix_pei_evaluation_id", "evaluation_id"),
        {"schema": "hr"},
    )

    evaluation_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.monthly_performance_evaluations.id"),
        nullable=False, comment="关联考核主表",
    )
    category: Mapped[str] = mapped_column(
        String(16), nullable=False, default="key_work",
        comment="类别: key_work/routine_work/reward_penalty",
    )
    indicator: Mapped[str] = mapped_column(
        String(256), nullable=False, comment="考核指标"
    )
    standard: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="考核标准/目标"
    )
    weight: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, comment="权重(%)"
    )
    self_score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="自评分"
    )
    leader_score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="分管领导评分"
    )
    final_score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="核定分"
    )
    completion: Mapped[str | None] = mapped_column(
        String(512), nullable=True, comment="完成情况"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="排序"
    )

    evaluation: Mapped["MonthlyPerformanceEvaluation"] = relationship(
        "MonthlyPerformanceEvaluation", back_populates="items",
    )


class PerformanceCategory(BaseModel):
    """考核项目配置（环保/安全/质量/人才/生产/综合 等）"""

    __tablename__ = "performance_categories"
    __table_args__ = (
        Index("ix_pc_is_active", "is_active"),
        {"schema": "hr"},
    )

    name: Mapped[str] = mapped_column(
        String(64), nullable=False, comment="考核项目名称"
    )
    weight: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, comment="权重(%)"
    )
    evaluator: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="项目负责人姓名"
    )
    is_active: Mapped[bool] = mapped_column(
        default=True, server_default="true", comment="是否启用"
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0", comment="排序"
    )


class PerformanceDeptWeight(BaseModel):
    """各部门 × 考核项目 的权重配置"""

    __tablename__ = "performance_dept_weights"
    __table_args__ = (
        Index("ix_pdw_category_dept", "category_id", "department"),
        {"schema": "hr"},
    )

    category_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.performance_categories.id"),
        nullable=False, comment="关联考核项目",
    )
    department: Mapped[str] = mapped_column(
        String(128), nullable=False, comment="部门名称"
    )
    weight: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, comment="该部门此项目权重(%)"
    )


class PerformanceCategoryScore(BaseModel):
    """各部门 × 考核项目 × 月度 的评分明细（含部门独立权重）"""

    __tablename__ = "performance_category_scores"
    __table_args__ = (
        Index("ix_pcs_evaluation_id", "evaluation_id"),
        Index("ix_pcs_category_id", "category_id"),
        {"schema": "hr"},
    )

    evaluation_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.monthly_performance_evaluations.id"),
        nullable=False, comment="关联考核主表",
    )
    category_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.performance_categories.id"),
        nullable=False, comment="关联考核项目",
    )
    weight: Mapped[float] = mapped_column(
        Float, nullable=False, default=0, comment="该部门此项目权重(%)"
    )
    score: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="分数(0-100)"
    )
    scored_by: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="评分人"
    )
    scored_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="评分时间"
    )


# ─── 员工档案：新员工信息收集（飞书机器人表单卡片） ───


class EmployeeInfoCollection(BaseModel):
    """新员工基本信息自填收集任务。

    HR 发起 → 机器人私发表单卡片 → 员工飞书内提交（回调 upsert form_data）
    → HR 审核采纳（写飞书 Base 源表，同步链路拉回档案）或驳回（重发卡片）。
    同一员工同时只允许一个进行中任务（sent/submitted，部分唯一索引保证）。
    """

    __tablename__ = "employee_info_collections"
    __table_args__ = (
        Index(
            "uq_eic_employee_active",
            "employee_id",
            unique=True,
            postgresql_where=text("status IN ('sent', 'submitted') AND is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    employee_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.employees.id"),
        nullable=False, comment="员工档案ID",
    )
    open_id: Mapped[str] = mapped_column(String(64), nullable=False, comment="卡片接收人飞书open_id")
    card_message_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="表单卡片消息ID")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="sent", server_default="sent",
        comment="sent已发待填/submitted已提交待审/approved已采纳/rejected已驳回",
    )
    form_data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=True, comment="员工提交的字段值 {orm字段: 值}")
    reject_reason: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="驳回原因")
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="员工提交时间")
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="审核人")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="审核时间")


# ─── 员工档案：试用期转正评估（三级审批链） ───


class ProbationReview(BaseModel):
    """试用期转正评估：直属上级评 → 部门经理审 → 分管领导审（飞书卡片逐级流转）。

    三级全同意自动生效（回写源表「员工性质」=正式，同步派生将产出在职，
    避免每日对账把本地在职打回试用期）；直属上级「不通过」或后级「退回」
    直接完结；HR 可对 pending_step3 记录在面板兜底确认生效（源表回写失败
    重试入口）。延长 = 写 probation_end_date 后重走一轮。
    """

    __tablename__ = "probation_reviews"
    __table_args__ = (
        Index(
            "uq_pr_employee_active",
            "employee_id",
            unique=True,
            postgresql_where=text(
                "status IN ('pending_step1', 'pending_step2', 'pending_step3') AND is_deleted = false"
            ),
        ),
        {"schema": "hr"},
    )

    employee_id: Mapped[UUID] = mapped_column(
        ForeignKey("hr.employees.id"),
        nullable=False, comment="员工档案ID",
    )
    current_step: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1",
        comment="当前审批级: 1直属上级/2部门经理/3分管领导",
    )
    # ── 三级审批人（平台卡流程发起时解析保存；飞书原生发起时留空）──
    direct_manager_name: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="直属上级姓名")
    direct_manager_open_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="直属上级飞书open_id")
    dept_manager_name: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="部门经理姓名")
    dept_manager_open_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="部门经理飞书open_id")
    leader_name: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="分管领导姓名")
    leader_open_id: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="分管领导飞书open_id")
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending_step1", server_default="pending_step1",
        comment="pending_step1直属上级待评/pending_step2部门经理待审/pending_step3分管领导待审"
                "/effective已生效/rejected未通过或退回/cancelled已取消",
    )
    # ── 第一级：直属上级评估 ──
    conclusion: Mapped[str | None] = mapped_column(
        String(8), nullable=True, comment="直属上级结论: 通过/延长/不通过",
    )
    comment: Mapped[str | None] = mapped_column(Text, nullable=True, comment="直属上级评语")
    proposed_probation_end: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="延长时建议的新到期日",
    )
    direct_manager_decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="直属上级提交时间",
    )
    # ── 第二级：部门经理审批 ──
    dept_manager_decision: Mapped[str | None] = mapped_column(
        String(8), nullable=True, comment="部门经理审批: 同意/退回",
    )
    dept_manager_comment: Mapped[str | None] = mapped_column(Text, nullable=True, comment="部门经理审批意见")
    dept_manager_decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="部门经理审批时间",
    )
    # ── 第三级：分管领导审批 ──
    leader_decision: Mapped[str | None] = mapped_column(
        String(8), nullable=True, comment="分管领导审批: 同意/退回",
    )
    leader_comment: Mapped[str | None] = mapped_column(Text, nullable=True, comment="分管领导审批意见")
    leader_decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="分管领导审批时间",
    )
    hr_note: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="HR 附注/生效回写重试说明")
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="HR 操作人（兜底生效/取消）")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, comment="HR 操作时间")
    # ── 员工飞书原生发起（转正申请审批流程）──
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="platform", server_default="platform",
        comment="流程来源: platform 平台三级卡片 / feishu 员工飞书原生审批发起",
    )
    feishu_instance_code: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="飞书原生审批实例码（source=feishu）",
    )
    current_node: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="飞书审批当前节点名（approval_task 事件同步）",
    )
    employee_summary: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="员工个人总结（飞书表单回读）",
    )
    safety_exam_note: Mapped[str | None] = mapped_column(
        String(256), nullable=True, comment="安全考试情况（飞书表单回读，重点岗位跟进用）",
    )
    extend_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
        comment="部门经理建议延长试用期（并行补充卡片，不阻塞飞书审批）",
    )
    extend_card_sent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false",
        comment="延长建议卡片已私发（approval_task 事件重复到达防重发）",
    )
    extend_to: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="建议延长至",
    )
    extend_by: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="延长建议人（部门经理）",
    )
    extend_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="延长建议提交时间",
    )
    # ── 部门经理评估意见（飞书审批「部门经理审批」节点的并行补充卡片，不阻塞审批）──
    manager_conclusion: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="评估结论: agree同意转正/extend建议延长",
    )
    manager_opinion: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="评估意见（归入员工档案）",
    )
    manager_open_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="评估意见提交人 open_id",
    )


# ─── 员工证件资料库 ───


class EmployeeCertificate(BaseModel):
    """员工证件：按员工+类别归档，换证/补交上传新版本（旧版本保留可查）。

    当前版本唯一：部分唯一索引 (employee_id, category) WHERE is_current
    AND NOT is_deleted；上传新版本 = 旧行 is_current=false + 新行 version_no+1。
    原件存对象存储（storage_key），调阅/下载经后端代理并记审计。
    """

    __tablename__ = "employee_certificates"
    __table_args__ = (
        Index("ix_emp_cert_employee", "employee_id"),
        Index("ix_emp_cert_category", "category"),
        Index(
            "uq_emp_cert_current",
            "employee_id", "category",
            unique=True,
            postgresql_where=text("is_current = true AND is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    CATEGORY_ID_CARD = "id_card"
    CATEGORY_GRADUATION = "graduation"
    CATEGORY_PROFESSIONAL = "professional_qualification"
    CATEGORY_SPECIAL_OPERATION = "special_operation"
    CATEGORY_HEALTH = "health"
    CATEGORY_OTHER = "other"
    CATEGORIES = (
        CATEGORY_ID_CARD, CATEGORY_GRADUATION, CATEGORY_PROFESSIONAL,
        CATEGORY_SPECIAL_OPERATION, CATEGORY_HEALTH, CATEGORY_OTHER,
    )
    CATEGORY_LABELS = {
        CATEGORY_ID_CARD: "身份证",
        CATEGORY_GRADUATION: "学历证",
        CATEGORY_PROFESSIONAL: "职业资格证",
        CATEGORY_SPECIAL_OPERATION: "特种作业操作证",
        CATEGORY_HEALTH: "健康证",
        CATEGORY_OTHER: "其他",
    }

    employee_id: Mapped[UUID] = mapped_column(nullable=False, comment="员工档案ID")
    category: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="证件类别（见 CATEGORIES）",
    )
    certificate_name: Mapped[str | None] = mapped_column(
        String(128), nullable=True, comment="证件名称（如：低压电工证）",
    )
    certificate_no: Mapped[str | None] = mapped_column(
        String(64), nullable=True, comment="证件号码（输出时脱敏）",
    )
    issue_date: Mapped[date | None] = mapped_column(Date, nullable=True, comment="发证日期")
    expiry_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="有效期至（长期有效时为空）",
    )
    is_permanent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false", comment="长期有效",
    )
    version_no: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1",
        comment="版本号（同员工同类别递增，1 为首版）",
    )
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true", comment="是否当前版本",
    )
    storage_key: Mapped[str] = mapped_column(String(256), nullable=False, comment="对象存储key")
    filename: Mapped[str] = mapped_column(String(255), nullable=False, comment="原始文件名")
    content_type: Mapped[str] = mapped_column(String(64), nullable=False, comment="MIME类型")
    size: Mapped[int] = mapped_column(Integer, nullable=False, comment="文件大小（字节）")
    remark: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="备注")


class CertificateRequirement(BaseModel):
    """应交证件配置：按适用范围维护清单，供缺件标注（待补交）计算。

    缺件 = 应交（applies_to=all ∪ 重点岗位追加 key_position）− 已交
    （该员工该类别存在 is_current 证件）。
    """

    __tablename__ = "certificate_requirements"
    __table_args__ = (
        Index(
            "uq_cert_req_active",
            "category", "applies_to",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    APPLIES_ALL = "all"
    APPLIES_KEY_POSITION = "key_position"

    category: Mapped[str] = mapped_column(String(32), nullable=False, comment="证件类别")
    applies_to: Mapped[str] = mapped_column(
        String(16), nullable=False,
        comment="适用范围: all全员必交/key_position仅重点岗位追加",
    )


class ProbationSafetyExam(BaseModel):
    """试用期安全考试结果（安全办线下组织后录入）。

    重点岗位入职满 60 天须参加安全办考试；有任一合格记录方可发起转正审批。
    """

    __tablename__ = "probation_safety_exams"
    __table_args__ = (
        Index("ix_pse_employee", "employee_id"),
        {"schema": "hr"},
    )

    employee_id: Mapped[UUID] = mapped_column(nullable=False, comment="员工档案ID")
    exam_date: Mapped[date] = mapped_column(Date, nullable=False, comment="考试日期")
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False, comment="是否合格")
    score: Mapped[float | None] = mapped_column(Float, nullable=True, comment="分数")
    entered_by: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="录入人（安全办）")
    remark: Mapped[str | None] = mapped_column(String(256), nullable=True, comment="备注")


class ProbationRemindLog(BaseModel):
    """试用期节点提醒记录（每员工每类型只提醒一次，防重复轰炸）。"""

    __tablename__ = "probation_remind_logs"
    __table_args__ = (
        Index(
            "uq_prl_once",
            "employee_id", "remind_type",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    TYPE_SAFETY_EXAM_60D = "safety_exam_60d"
    TYPE_PROBATION_30D = "probation_30d"

    employee_id: Mapped[UUID] = mapped_column(nullable=False, comment="员工档案ID")
    remind_type: Mapped[str] = mapped_column(
        String(32), nullable=True,
        comment="提醒类型: safety_exam_60d满60天安全考试/probation_30d转正前30天",
    )
    reminded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, comment="提醒时间")


# 职称评审子包模型注册到同一 metadata（alembic env 只 import 模块级 models）
from app.modules.hr.title_review import (
    models as title_review_models,  # noqa: E402, F401
)
