"""员工档案 ORM 模型：员工、异动记录、标签、自定义分类。"""

from datetime import date
from typing import Any
from uuid import UUID

# dateutil 未提供类型存根（typeshed 无 types-python-dateutil 安装）
from dateutil.relativedelta import relativedelta  # type: ignore[import-untyped]
from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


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
        String(64), nullable=True, comment="直属上级姓名"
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
            # 既有隐患（保持原行为，未修）：旧「年龄」列已在迁移 a9d4c2e77f10 删除，
            # 运行时没有 self.age —— birth_year 为空的员工走到这里会 AttributeError。
            return self.age  # type: ignore[attr-defined, no-any-return]  # fallback to stored value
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
        end: date = self.hire_date + relativedelta(months=months, days=-1)
        return end

    @property
    def computed_probation_days_left(self) -> int | None:
        """距转正到期天数（负数=已过期；非试用期返回 None）。"""
        end = self.computed_probation_end
        if end is None:
            return None
        return (end - date.today()).days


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


class EmployeeTag(BaseModel):
    """员工自定义分类标签，按创建人隔离数据。"""

    __tablename__ = "employee_tags"
    __table_args__ = (
        Index("ix_employee_tags_employee", "employee_number"),
        Index("ix_employee_tags_creator", "created_by"),
        # 活跃行按创建人唯一（分类按创建人隔离，2026-12-22 迁移 r6f2a9c4d8e1：
        # 各账号的同名标签互不相干，别的账号打过同名标签不挡当前账号打标）
        Index(
            "uq_employee_tags_active",
            "employee_number",
            "tag_name",
            "created_by",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    employee_number: Mapped[str] = mapped_column(String(32), nullable=False, comment="员工工号")
    tag_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="标签名称")
    # 有意覆盖基类的 created_by（UUID 外键列）：本表存创建人姓名字符串，列定义不变；
    # 与基类类型不兼容，注解用 Any 表达（不能写成 UUID，那与实际存值不符）
    created_by: Mapped[Any] = mapped_column(String(64), nullable=False, comment="创建人")


class EmployeeClassification(BaseModel):
    """员工自定义分类清单：培训管理员维护，员工档案以「下拉选项」形式选择。"""

    __tablename__ = "employee_classifications"
    __table_args__ = (
        Index("ix_employee_classifications_creator", "created_by"),
        {"schema": "hr"},
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="分类名称")
    # 有意覆盖基类的 created_by（UUID 外键列）：本表存创建人姓名字符串，列定义不变
    created_by: Mapped[Any] = mapped_column(String(64), nullable=False, comment="创建人")
