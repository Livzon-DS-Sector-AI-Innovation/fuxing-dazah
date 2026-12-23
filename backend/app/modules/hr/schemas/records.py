"""老厂三张台账的请求/响应模型。"""

from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.hr.schemas.employee import EmployeeResponse


class OffboardingRecordBase(BaseModel):
    employee_id: UUID = Field(..., description="员工ID")
    offboarding_date: date = Field(..., description="离职日期")
    offboarding_type: str = Field(default="辞职", max_length=16, description="离职类型")
    reason: str | None = Field(default=None, max_length=512, description="离职原因")
    handover_status: str = Field(default="待交接", max_length=16, description="交接状态")
    notes: str | None = Field(default=None, max_length=512, description="备注")


class OffboardingRecordCreate(OffboardingRecordBase):
    pass


class OffboardingRecordUpdate(BaseModel):
    employee_id: UUID | None = Field(default=None)
    offboarding_date: date | None = Field(default=None)
    offboarding_type: str | None = Field(default=None, max_length=16)
    reason: str | None = Field(default=None, max_length=512)
    handover_status: str | None = Field(default=None, max_length=16)
    notes: str | None = Field(default=None, max_length=512)


class OffboardingRecordResponse(OffboardingRecordBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    employee: EmployeeResponse | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class DepartureRecordBase(BaseModel):
    # Basic
    name: str = Field(..., max_length=64, description="姓名")
    employee_number: str | None = Field(default=None, max_length=32, description="工号（飞书离职人员管理表同步）")
    department: str = Field(..., max_length=64, description="体现部门")
    team: str | None = Field(default=None, max_length=64, description="班组")
    position: str = Field(..., max_length=64, description="职位")
    duty: str | None = Field(default=None, max_length=64, description="职务")
    rank: str | None = Field(default=None, max_length=16, description="职级（如 S5）")
    rank_category: str | None = Field(default=None, max_length=32, description="岗位职级")
    job_category: str | None = Field(default=None, max_length=64, description="职类")
    employee_category: str | None = Field(default=None, max_length=64, description="员工性质（转正员工/退休返聘等）")
    gender: str | None = Field(default=None, max_length=8, description="性别")
    status_category: str | None = Field(default=None, max_length=64, description="统计类别（人力资源分析）")

    # Dates
    livo_entry_date: date | None = Field(default=None, description="入丽珠时间")
    factory_entry_date: date | None = Field(default=None, description="进厂时间")
    work_start_date: date | None = Field(default=None, description="参加工作时间")
    offboarding_date: date | None = Field(default=None, description="离职日期")
    company_tenure_at_leave: str | None = Field(default=None, max_length=64, description="离职时司龄")

    # Education
    education: str | None = Field(default=None, max_length=16, description="学历")
    school: str | None = Field(default=None, max_length=128, description="毕业学校")
    major: str | None = Field(default=None, max_length=64, description="专业")
    degree_type: str | None = Field(default=None, max_length=32, description="学位类型")
    classification: str | None = Field(default=None, max_length=16, description="分类")

    # Personal
    id_card: str | None = Field(default=None, max_length=18, description="身份证号")
    id_card_expiry: date | None = Field(default=None, description="身份证有效期")
    native_place: str | None = Field(default=None, max_length=64, description="籍贯")
    ethnicity: str | None = Field(default=None, max_length=32, description="民族")
    household_type: str | None = Field(default=None, max_length=128, description="户籍类型")
    marital_status: str | None = Field(default=None, max_length=32, description="婚姻状况")
    political_status: str | None = Field(default=None, max_length=64, description="政治面貌")
    residence_address: str | None = Field(default=None, max_length=256, description="居住地址")

    # Contact
    phone: str | None = Field(default=None, max_length=32, description="手机")
    emergency_contact_name: str | None = Field(default=None, max_length=64, description="紧急联系人姓名")
    emergency_contact_phone: str | None = Field(default=None, max_length=32, description="紧急联系人电话")
    emergency_contact_relation: str | None = Field(default=None, max_length=64, description="紧急联系人|关系")
    bank_account: str | None = Field(default=None, max_length=128, description="银行卡号")

    # Contract
    contract_type: str | None = Field(default=None, max_length=64, description="合同期限")
    contract_start_date: date | None = Field(default=None, description="合同开始日期")
    contract_end_date: date | None = Field(default=None, description="合同结束日期")

    # Work history
    transfer_history: str | None = Field(default=None, description="异动记录")

    # Offboarding specific
    offboarding_type: str = Field(default="辞职", max_length=16, description="离职类型")
    offboarding_reason: list[str] | None = Field(default=None, description="离职原因")
    offboarding_reason_2: list[str] | None = Field(default=None, description="离职原因2")
    offboarding_remarks: list[str] | None = Field(default=None, description="离职备注")

    # Other
    remarks: str | None = Field(default=None, description="备注")
    certificates: str | None = Field(default=None, description="证书")


class DepartureRecordCreate(DepartureRecordBase):
    pass


class DepartureRecordUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str | None = Field(default=None, max_length=64)
    department: str | None = Field(default=None, max_length=64)
    team: str | None = Field(default=None, max_length=64)
    position: str | None = Field(default=None, max_length=64)
    job_category: str | None = Field(default=None, max_length=32)
    gender: str | None = Field(default=None, max_length=8)
    status_category: str | None = Field(default=None, max_length=32)
    livo_entry_date: date | None = Field(default=None)
    factory_entry_date: date | None = Field(default=None)
    work_start_date: date | None = Field(default=None)
    offboarding_date: date | None = Field(default=None)
    company_tenure_at_leave: str | None = Field(default=None, max_length=32)
    education: str | None = Field(default=None, max_length=16)
    school: str | None = Field(default=None, max_length=128)
    major: str | None = Field(default=None, max_length=64)
    classification: str | None = Field(default=None, max_length=16)
    id_card: str | None = Field(default=None, max_length=18)
    native_place: str | None = Field(default=None, max_length=64)
    household_type: str | None = Field(default=None, max_length=16)
    marital_status: str | None = Field(default=None, max_length=16)
    political_status: str | None = Field(default=None, max_length=32)
    phone: str | None = Field(default=None, max_length=32)
    emergency_contact_phone: str | None = Field(default=None, max_length=32)
    emergency_contact_relation: str | None = Field(default=None, max_length=32)
    bank_account: str | None = Field(default=None, max_length=32)
    contract_type: str | None = Field(default=None, max_length=32)
    transfer_history: str | None = Field(default=None)
    offboarding_type: str | None = Field(default=None, max_length=16)
    offboarding_reason: list[str] | None = Field(default=None)
    offboarding_reason_2: list[str] | None = Field(default=None)
    offboarding_remarks: list[str] | None = Field(default=None)
    remarks: list[str] | None = Field(default=None)


class DepartureRecordResponse(DepartureRecordBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    feishu_record_id: str | None = None
    feishu_synced_at: date | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    # 离职证明开具与签收
    cert_issued_at: datetime | None = Field(default=None, description="解除劳动关系证明开具时间（发起签署时回写）")
    cert_sign_status: str | None = None
    cert_signed_at: datetime | None = None
    cert_sign_name: str | None = None
    cert_sign_image: str | None = None
    cert_sign_channel: str | None = None


class OnboardingRecordBase(BaseModel):
    # Core
    seq_number: int | None = Field(default=None, description="编号")
    employee_number: str = Field(..., max_length=32, description="工号")
    name: str = Field(..., max_length=64, description="姓名")
    domain_account: str | None = Field(default=None, max_length=64, description="域账号")

    # Department & job
    department: str = Field(..., max_length=64, description="体现部门")
    team: str | None = Field(default=None, max_length=64, description="班组")
    position: str = Field(..., max_length=64, description="岗位")
    job_category: str | None = Field(default=None, max_length=32, description="职类")
    status_category: str | None = Field(default=None, max_length=32, description="统计类别")

    # Employment status
    is_employed: str | None = Field(default=None, max_length=8, description="是否在职")

    # Dates
    hire_date: date = Field(..., description="入职时间")
    factory_entry_date: date | None = Field(default=None, description="进厂时间")
    livo_entry_date: date | None = Field(default=None, description="入丽珠时间")
    work_start_date: date | None = Field(default=None, description="参加工作时间")
    graduation_date: date | None = Field(default=None, description="毕业时间")
    birth_month: int | None = Field(default=None, description="出生月份")
    birth_day: int | None = Field(default=None, description="出生日期")

    # Contract
    contract_type: str | None = Field(default=None, max_length=32, description="合同期限")
    contract_start_date: date | None = Field(default=None, description="第一次合同起点")
    contract_end_date: date | None = Field(default=None, description="第一次合同终止")
    contract_start_2: date | None = Field(default=None, description="第二次合同起点")
    contract_end_2: date | None = Field(default=None, description="第二次合同终止")
    contract_start_3: date | None = Field(default=None, description="第三次合同起点")
    contract_end_3: date | None = Field(default=None, description="第三次合同终止")
    contract_start_4: date | None = Field(default=None, description="第四次合同起点")
    contract_end_4: date | None = Field(default=None, description="第四次合同终止")

    # Computed
    age: int | None = Field(default=None, description="年龄")
    work_years: int | None = Field(default=None, description="工作年限")
    factory_tenure: str | None = Field(default=None, max_length=32, description="厂龄")
    company_tenure: str | None = Field(default=None, max_length=32, description="司龄")
    hire_month: str | None = Field(default=None, max_length=16, description="入职月份")

    # Education
    school: str | None = Field(default=None, max_length=128, description="毕业学校")
    education: str | None = Field(default=None, max_length=16, description="学历")
    major: str | None = Field(default=None, max_length=64, description="专业")
    classification: str | None = Field(default=None, max_length=16, description="分类")

    # Personal
    id_card: str | None = Field(default=None, max_length=18, description="身份证号")
    id_card_expiry: str | None = Field(default=None, max_length=32, description="身份证到期日")
    id_card_address: str | None = Field(default=None, description="身份证地址|家庭地址")
    current_address: str | None = Field(default=None, description="现住址")
    marital_status: str | None = Field(default=None, max_length=16, description="婚姻状况")
    household_type: str | None = Field(default=None, max_length=16, description="户籍类型")
    political_status: str | None = Field(default=None, max_length=32, description="政治面貌")

    # Contact
    phone: str | None = Field(default=None, max_length=32, description="手机")
    email: str | None = Field(default=None, max_length=128, description="邮箱")
    emergency_contact_phone: str | None = Field(default=None, max_length=32, description="紧急联系人电话")
    emergency_contact_relation: str | None = Field(default=None, max_length=32, description="紧急联系人|关系")

    # Banking
    bank_account: str | None = Field(default=None, max_length=32, description="银行卡号")
    bank_account_location: str | None = Field(default=None, max_length=32, description="银行卡开户地")

    # Other
    training_id: str | None = Field(default=None, max_length=32, description="培训档案编号")
    transfer_history: str | None = Field(default=None, description="异动记录")
    remarks: list[str] | None = Field(default=None, description="备注")


class OnboardingRecordCreate(OnboardingRecordBase):
    pass


class OnboardingRecordUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")

    seq_number: int | None = Field(default=None)
    employee_number: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, max_length=64)
    domain_account: str | None = Field(default=None, max_length=64)
    department: str | None = Field(default=None, max_length=64)
    team: str | None = Field(default=None, max_length=64)
    position: str | None = Field(default=None, max_length=64)
    job_category: str | None = Field(default=None, max_length=32)
    status_category: str | None = Field(default=None, max_length=32)
    is_employed: str | None = Field(default=None, max_length=8)
    hire_date: date | None = Field(default=None)
    factory_entry_date: date | None = Field(default=None)
    livo_entry_date: date | None = Field(default=None)
    work_start_date: date | None = Field(default=None)
    graduation_date: date | None = Field(default=None)
    birth_month: int | None = Field(default=None)
    birth_day: int | None = Field(default=None)
    contract_type: str | None = Field(default=None, max_length=32)
    contract_start_date: date | None = Field(default=None)
    contract_end_date: date | None = Field(default=None)
    contract_start_2: date | None = Field(default=None)
    contract_end_2: date | None = Field(default=None)
    contract_start_3: date | None = Field(default=None)
    contract_end_3: date | None = Field(default=None)
    contract_start_4: date | None = Field(default=None)
    contract_end_4: date | None = Field(default=None)
    age: int | None = Field(default=None)
    work_years: int | None = Field(default=None)
    factory_tenure: str | None = Field(default=None, max_length=32)
    company_tenure: str | None = Field(default=None, max_length=32)
    hire_month: str | None = Field(default=None, max_length=16)
    school: str | None = Field(default=None, max_length=128)
    education: str | None = Field(default=None, max_length=16)
    major: str | None = Field(default=None, max_length=64)
    classification: str | None = Field(default=None, max_length=16)
    id_card: str | None = Field(default=None, max_length=18)
    id_card_expiry: str | None = Field(default=None, max_length=32)
    id_card_address: str | None = Field(default=None)
    current_address: str | None = Field(default=None)
    marital_status: str | None = Field(default=None, max_length=16)
    household_type: str | None = Field(default=None, max_length=16)
    political_status: str | None = Field(default=None, max_length=32)
    phone: str | None = Field(default=None, max_length=32)
    email: str | None = Field(default=None, max_length=128)
    emergency_contact_phone: str | None = Field(default=None, max_length=32)
    emergency_contact_relation: str | None = Field(default=None, max_length=32)
    bank_account: str | None = Field(default=None, max_length=32)
    bank_account_location: str | None = Field(default=None, max_length=32)
    training_id: str | None = Field(default=None, max_length=32)
    transfer_history: str | None = Field(default=None)
    remarks: list[str] | None = Field(default=None)


class OnboardingRecordResponse(OnboardingRecordBase):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    feishu_record_id: str | None = None
    feishu_synced_at: date | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
