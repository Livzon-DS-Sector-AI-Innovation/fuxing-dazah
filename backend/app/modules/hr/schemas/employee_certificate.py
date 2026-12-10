"""员工证件资料库请求模型（自 api/employee_certificates.py 原样搬入）。"""

from datetime import date

from pydantic import BaseModel, Field


class RequirementPayload(BaseModel):
    category: str = Field(min_length=1, max_length=32)
    applies_to: str = Field(min_length=1, max_length=16, description="all=全员 / key_position=仅重点岗位")


class CertificateUpdatePayload(BaseModel):
    certificate_name: str | None = Field(None, max_length=128)
    certificate_no: str | None = Field(None, max_length=64)
    issue_date: date | None = None
    expiry_date: date | None = None
    is_permanent: bool | None = None
    remark: str | None = Field(None, max_length=512)
