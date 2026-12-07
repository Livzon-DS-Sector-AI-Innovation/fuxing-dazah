"""Quality 模块请求/响应 Schema。"""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

# ─── 液相解析相关（已有）───


class QualityStandardOut(BaseModel):
    name: str
    limit: float | None = None
    operator: str = "≤"


class ImpurityPeakAreaOut(BaseModel):
    name: str
    first: float
    second: float


class ImpurityResultOut(BaseModel):
    name: str
    first_percent: float
    second_percent: float
    limit: float | None = None
    is_pass: bool = True


class CalculatedResultOut(BaseModel):
    name: str
    first_percent: float
    second_percent: float
    rounded_first: float
    rounded_second: float
    limit: float | None = None
    is_pass: bool = True


class LcReportOut(BaseModel):
    product_name: str = ""
    batch_number: str = ""
    form_id: str = ""
    standard_type: str = ""
    total_peak_area_a_first: float = 0
    total_peak_area_a_second: float = 0
    main_peak_area_a_first: float = 0
    main_peak_area_a_second: float = 0
    total_impurity_area_first: float = 0
    total_impurity_area_second: float = 0
    any_unknown_impurity_first: float = 0
    any_unknown_impurity_second: float = 0
    main_peak_area_b_first: float = 0
    main_peak_area_b_second: float = 0
    impurity_peaks: list[ImpurityPeakAreaOut] = Field(default_factory=list)
    vancomycin_b: CalculatedResultOut | None = None
    total_impurities: CalculatedResultOut | None = None
    impurity_results: list[ImpurityResultOut] = Field(default_factory=list)
    standards: list[QualityStandardOut] = Field(default_factory=list)
    all_pass: bool = True


class UploadLcResponse(BaseModel):
    filename: str
    report: LcReportOut
    record_id: uuid.UUID | None = None  # 持久化后的记录 ID
    task_link: dict[str, Any] | None = None  # 自动关联的检验任务信息：{task_id, filled, unmatched}
    components: list[dict[str, Any]] | None = None  # 模板配置通用解析的组分结果（旧解析器为 None）


# ─── 液相计算表模板配置维护 ───


class LcTemplateConfigOut(BaseModel):
    """液相模板配置（表号→取值配置）。"""

    id: uuid.UUID
    table_no: str
    product_name: str
    sop_no: str | None = None
    description: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class LcTemplateConfigCreate(BaseModel):
    """新增液相模板配置。"""

    table_no: str = Field(max_length=50, description="计算表表号，如 EX-HA-8329-002")
    product_name: str = Field(max_length=200)
    sop_no: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=200)
    config: dict[str, Any] = Field(default_factory=dict, description="取值配置 JSON")


class LcTemplateConfigUpdate(BaseModel):
    """更新液相模板配置（仅提供的字段生效）。"""

    product_name: str | None = Field(default=None, max_length=200)
    sop_no: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=200)
    config: dict[str, Any] | None = None


# ─── 峰结果汇总（Empower 导出的 PDF，解析预览与导出共用，不落库）───


class PeakResultNoteOut(BaseModel):
    """校验备注。"""

    level: str = Field(description="warn = 警告（需要人核对），info = 提示")
    text: str


class PeakResultPeakOut(BaseModel):
    """一个峰的结果。"""

    no: int | None = Field(description="峰号；报告没有峰号列时按出现顺序编号")
    name: str = Field(description="峰名；报告里没命名的峰为空字符串")
    category: str = Field(description="主峰 / 已命名峰 / 未命名峰")
    rt: float = Field(description="保留时间（分钟），照抄报告")
    rrt: float | None = Field(description="保留时间 / 主峰保留时间，按设置的小数位四舍五入")
    pct_area: float | None = Field(description="% 面积；报告里本来就是空的为 null，不补 0")
    area: float | None = Field(description="面积；报告里本来就是空的为 null，不补 0")


class PeakResultSampleOut(BaseModel):
    """一个样品的完整峰表及校验结果。"""

    label: str
    column: str = Field(description="在汇总表里的列名（批号），重名时带 (2)、(3)")
    filename: str
    pages: list[int] = Field(description="峰表所在的 PDF 页码")
    collected_at: datetime | None = Field(description="采集时间；认不出时为 null，原文见 collected_raw")
    collected_raw: str | None = None
    main_name: str = Field(description="实际用作主峰的峰名（报告里的写法）")
    main_rt: float = Field(description="主峰保留时间（分钟），即 RRT 的分母")
    rrt_digits: int
    rt_decimals: int = Field(description="报告里保留时间的小数位")
    pct_decimals: int = Field(description="报告里 % 面积的小数位")
    peak_count: int
    peak_range: str = Field(description="峰号范围，例如 1-52")
    area_sum: float | None = Field(description="有面积的峰相加")
    report_total_area: float | None = Field(description="报告合计行的面积")
    pct_sum: float | None = Field(description="% 面积相加")
    status: str = Field(description="OK / 警告")
    notes: list[PeakResultNoteOut]
    peaks: list[PeakResultPeakOut]


class PeakResultFailureOut(BaseModel):
    """一份没解析出来的文件（或其中一个样品）。"""

    filename: str
    reason: str


class PeakSummaryRowOut(BaseModel):
    """汇总表（峰 x 批号）的一行；页面显示的和导出的 Excel 是同一张表。"""

    label: str = Field(
        description="行名「RRT 0.76（杂质A）」；未命名峰只有「RRT 0.46」，"
        "按容差并了几档 RRT 的在括号里带范围「RRT 0.48（0.46~0.51）」"
    )
    name: str = Field(description="峰名（各批里出现最多的写法）；未命名峰为空字符串")
    cells: list[float | str | None] = Field(
        description="各批格子里的 % 面积，顺序同 samples：一个值是数字，没有值是 null（显示为 /），"
        "几个值是用「、」连起来的文本"
    )
    is_main: bool = Field(description="是不是主峰行")
    aliases: list[str] = Field(
        default_factory=list, description="同一个峰在报告里的其它写法（不分大小写、空格和标点，已并到这一行）"
    )


class PeakResultsOut(BaseModel):
    """峰结果汇总的解析结果。"""

    main_name: str
    rrt_digits: int
    rrt_tolerance: float = Field(description="未命名峰并行的 RRT 容差；0 = 要 RRT 完全相同")
    pct_decimals: int = Field(description="汇总表格子里 % 面积的显示位数（取各份报告里最多的）")
    samples: list[PeakResultSampleOut]
    summary: list[PeakSummaryRowOut]
    failures: list[PeakResultFailureOut]
