"""离职管理请求/响应 Schema（pydantic v2，与 hr/schemas.py 保持一致）。

离职管理只剩补开证明：这里是他用到的字段契约。台账增强（筛选 / 导出 / 保存视图）
的契约在同目录 ledger/schemas.py；签署情况的响应结构见 receipt.sign_state。
"""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class CertificateFieldsIn(BaseModel):
    """生成离职证明用的字段：HR 在核对表单里确认过或改过的值。

    全部必填——证明是给员工带走的正式文件，入职日期这类台账可能缺的字段由 HR 补全，
    不带着空位生成。
    """

    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(..., min_length=1, max_length=64, description="姓名")
    id_number: str = Field(..., min_length=1, max_length=32, description="身份证号")
    entry_date: date = Field(..., description="入职日期")
    department: str = Field(..., min_length=1, max_length=64, description="部门")
    position: str = Field(..., min_length=1, max_length=64, description="岗位")
    leave_date: date = Field(..., description="离职日期")
    leave_reason: str = Field(..., min_length=1, max_length=64, description="离职原因（证明里「现因…」）")
    issued_date: date = Field(default_factory=date.today, description="落款日期，缺省今天")
