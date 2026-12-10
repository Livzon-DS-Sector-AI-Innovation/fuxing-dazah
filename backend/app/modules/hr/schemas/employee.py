"""员工档案与异动请求/响应模型，含敏感字段脱敏。"""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class EmployeeBase(BaseModel):
    # Core
    employee_number: str = Field(..., max_length=32, description="工号")
    name: str = Field(..., max_length=64, description="姓名")
    domain_account: str | None = Field(default=None, max_length=64, description="域账号")

    # Department & job
    department: str = Field(..., max_length=64, description="体现部门")
    position: str = Field(..., max_length=64, description="职位")
    job_category: str | None = Field(default=None, max_length=32, description="职类")
    level: str | None = Field(default=None, max_length=32, description="级别")
    certificates: str | None = Field(default=None, max_length=512, description="证书")

    # Personal
    gender: str | None = Field(default=None, max_length=8, description="性别")
    native_place: str | None = Field(default=None, max_length=64, description="籍贯")
    ethnicity: str | None = Field(default=None, max_length=32, description="民族")
    marital_status: str | None = Field(default=None, max_length=16, description="婚姻状况")
    household_type: str | None = Field(default=None, max_length=16, description="户籍类型")
    status_category: str | None = Field(default=None, max_length=32, description="统计类别")
    hr_analysis: str | None = Field(default=None, max_length=32, description="人力资源分析")

    # Birth
    birth_year: int | None = Field(default=None, description="出生年份")
    birth_month: int | None = Field(default=None, description="出生月份")
    birth_day: int | None = Field(default=None, description="出生日期")

    # Dates
    work_start_date: date | None = Field(default=None, description="参加工作时间")
    hire_date: date = Field(..., description="入职日期")
    graduation_date: date | None = Field(default=None, description="毕业时间")

    # Computed
    company_tenure: str | None = Field(default=None, max_length=32, description="司龄")

    # Education
    education: str | None = Field(default=None, max_length=16, description="学历")
    classification: str | None = Field(default=None, max_length=16, description="分类")
    school: str | None = Field(default=None, max_length=128, description="毕业学校")
    major: str | None = Field(default=None, max_length=64, description="专业")
    degree_type: str | None = Field(default=None, max_length=32, description="学位类型")
    graduation_certificate: str | None = Field(default=None, max_length=256, description="毕业证书")

    # ID & address
    id_card: str | None = Field(default=None, max_length=18, description="身份证号")
    id_card_expiry: str | None = Field(default=None, max_length=32, description="身份证到期日")
    current_address: str | None = Field(default=None, description="现住址")

    # Contract
    contract_start_date: date | None = Field(default=None, description="合同开始日期")
    contract_end_date: date | None = Field(default=None, description="合同结束日期")

    # Contact
    phone: str | None = Field(default=None, max_length=32, description="手机")
    emergency_contact_name: str | None = Field(
        default=None, max_length=64, description="紧急联系人姓名"
    )
    emergency_contact_phone: str | None = Field(
        default=None, max_length=32, description="紧急联系人电话"
    )
    emergency_contact_relation: str | None = Field(
        default=None, max_length=32, description="紧急联系人关系"
    )

    # Other
    transfer_history: str | None = Field(default=None, description="任命与岗位调动")
    status: str = Field(default="待审批", max_length=16, description="状态")
    sort_order: int | None = Field(default=None, description="Excel行序号")

    # Excel 扩展字段
    duty: str | None = Field(default=None, max_length=64, description="职务")
    report_grade: str | None = Field(default=None, max_length=32, description="报表用职级")
    departure_date: date | None = Field(default=None, description="离职时间")
    departure_reason: str | None = Field(default=None, max_length=64, description="离职原因")


class EmployeeCreate(EmployeeBase):
    pass


class EmployeeUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")

    employee_number: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, max_length=64)
    domain_account: str | None = Field(default=None, max_length=64)
    department: str | None = Field(default=None, max_length=64)
    position: str | None = Field(default=None, max_length=64)
    job_category: str | None = Field(default=None, max_length=32)
    level: str | None = Field(default=None, max_length=32)
    gender: str | None = Field(default=None, max_length=8)
    native_place: str | None = Field(default=None, max_length=64)
    ethnicity: str | None = Field(default=None, max_length=32)
    marital_status: str | None = Field(default=None, max_length=16)
    household_type: str | None = Field(default=None, max_length=16)
    status_category: str | None = Field(default=None, max_length=32)
    hr_analysis: str | None = Field(default=None, max_length=32)
    birth_year: int | None  = Field(default=None)
    birth_month: int | None  = Field(default=None)
    birth_day: int | None  = Field(default=None)
    work_start_date: date | None  = Field(default=None)
    hire_date: date | None  = Field(default=None)
    graduation_date: date | None  = Field(default=None)
    company_tenure: str | None = Field(default=None, max_length=32)
    education: str | None = Field(default=None, max_length=16)
    classification: str | None = Field(default=None, max_length=16)
    school: str | None = Field(default=None, max_length=128)
    major: str | None = Field(default=None, max_length=64)
    degree_type: str | None = Field(default=None, max_length=32)
    graduation_certificate: str | None = Field(default=None, max_length=256)
    id_card: str | None = Field(default=None, max_length=18)
    id_card_expiry: str | None = Field(default=None, max_length=32)
    current_address: str | None  = Field(default=None)
    contract_start_date: date | None  = Field(default=None)
    contract_end_date: date | None  = Field(default=None)
    phone: str | None = Field(default=None, max_length=32)
    emergency_contact_name: str | None = Field(default=None, max_length=64)
    emergency_contact_phone: str | None = Field(default=None, max_length=32)
    emergency_contact_relation: str | None = Field(default=None, max_length=32)
    certificates: str | None = Field(default=None, max_length=512)
    duty: str | None = Field(default=None, max_length=64)
    report_grade: str | None = Field(default=None, max_length=32)
    departure_date: date | None  = Field(default=None)
    departure_reason: str | None = Field(default=None, max_length=64)
    status: str | None = Field(default=None, max_length=16)


def _mask_id_card(value: str | None) -> str | None:
    """身份证脱敏：全部屏蔽"""
    if not value:
        return value
    return "*" * len(value)


class EmployeeResponse(EmployeeBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    feishu_open_id: str | None = None
    feishu_record_id: str | None = None
    feishu_synced_at: date | None = None
    candidate_id: UUID | None = Field(default=None, description="来源候选人（招聘入职回链）")
    created_at: datetime | None = None
    updated_at: datetime | None = None

    # 动态计算字段（优先于飞书静态值）
    computed_age: int | None = Field(default=None, description="从出生日期动态计算的年龄")
    computed_tenure: str | None = Field(default=None, description="从入职日期动态计算的司龄")
    computed_probation_end: date | None = Field(default=None, description="转正到期日（试用期员工；显式值优先否则入职+3月-1天）")
    computed_probation_days_left: int | None = Field(default=None, description="距转正到期天数（负数=已过期；非试用期为空）")


def mask_sensitive_fields(data: dict[str, Any], has_sensitive: bool) -> dict[str, Any]:
    """根据权限脱敏：无 hr:profile:sensitive 权限时屏蔽身份证/手写签名等敏感字段"""
    if has_sensitive:
        return data
    for key in ("id_card", "cert_sign_image", "id_card_expiry", "residence_address", "bank_account"):
        if data.get(key):
            data[key] = "*" * len(str(data[key]))
    return data


class TransferCreate(BaseModel):
    """创建异动记录的请求体"""
    employee_id: UUID
    transfer_type: str = Field(default="调动", max_length=16)
    from_department: str | None = Field(default=None, max_length=64)
    to_department: str | None = Field(default=None, max_length=64)
    from_position: str | None = Field(default=None, max_length=64)
    to_position: str | None = Field(default=None, max_length=64)
    effective_date: date
    reason: str | None = Field(default=None, max_length=256)
