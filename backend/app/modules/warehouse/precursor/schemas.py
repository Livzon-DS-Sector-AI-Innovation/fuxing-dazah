"""易制毒三表 API 契约（Pydantic v2）。数量一律用字符串承载，避免浮点丢精度。"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field


class _FromAttributes(BaseModel):
    """从 balance.py 的 dataclass 结果直接装配。"""

    model_config = ConfigDict(from_attributes=True)


class PrecursorConfigResponse(BaseModel):
    """配置状态：坐标是否齐全、缺哪些项（app_token 脱敏）。"""

    configured: bool
    missing: list[str]
    base_token_masked: str | None
    inbound_table_id: str | None
    outbound_table_id: str | None
    balance_table_id: str | None
    material_names: list[str]


class PrecursorInboundRow(_FromAttributes):
    cert: str
    cert_display: str
    name: str
    qty: str
    unit: str
    date: str
    doc_no: str
    supplier: str
    batch: str
    grade: str


class PrecursorOutboundRow(_FromAttributes):
    cert: str
    cert_display: str
    name: str
    qty: str
    unit: str
    date: str
    doc_no: str
    dept: str
    batch: str
    grade: str


class PrecursorSignoff(_FromAttributes):
    """一处签名：签的人（只在页面展示，不进导出件）。"""

    names: list[str] = Field(default_factory=list)


class PrecursorBalanceLine(_FromAttributes):
    dept: str
    qty: str | None
    date_from: str | None
    date_to: str | None
    date_text: str | None
    balance: str
    # 早于签名字段上线时保存的报表数据没有这两项
    user_sign: PrecursorSignoff = Field(default_factory=PrecursorSignoff)
    picker_sign: PrecursorSignoff = Field(default_factory=PrecursorSignoff)


class PrecursorBalanceGroup(_FromAttributes):
    cert: str
    cert_display: str
    batch: str
    name: str
    display_name: str
    grade: str
    unit: str
    has_inbound: bool
    inbound_qty: str | None
    inbound_date: str | None
    opening: str | None
    lines: list[PrecursorBalanceLine]
    closing: str
    negative: bool
    # 所属月份 YYYY-MM；早于该字段上线时保存的报表数据没有它
    month: str = ""
    keeper_sign: PrecursorSignoff = Field(default_factory=PrecursorSignoff)


class PrecursorStockItem(_FromAttributes):
    name: str
    unit: str
    values: dict[str, str | None]


class PrecursorWarning(_FromAttributes):
    code: str
    message: str
    count: int
    samples: list[str]


class PrecursorSignReminderSummary(BaseModel):
    """生成当月平衡表后发出的签字提醒概要：提醒谁去签、哪些人发不到。

    发送在后台进行，这里是名单不是结果；前端保存报表数据时会原样带回，导出不用它。
    """

    month: str
    recipients: int  # 要提醒的人数
    unsigned: int    # 待签字的处数
    # 有待签事项但发不到的人（人员列没选成人员，取不到 open_id）
    unreachable: list[str] = Field(default_factory=list)
    # 仓储通知总闸处于演练模式：只落日志，没有真发
    dry_run: bool = False


class PrecursorReportResponse(_FromAttributes):
    """一个时间段的三表 + 现存量 + 异常提示。"""

    start_date: date
    end_date: date
    period_label: str
    is_whole_month: bool
    inbound_rows: list[PrecursorInboundRow]
    outbound_rows: list[PrecursorOutboundRow]
    balance_groups: list[PrecursorBalanceGroup]
    stock_months: list[str]
    stock_items: list[PrecursorStockItem]
    warnings: list[PrecursorWarning]
    source_inbound_count: int
    source_outbound_count: int
    generated_at: datetime
    # 平衡表读自飞书月度平衡表的哪些月份（时间段覆盖的自然月）
    balance_months: list[str] = Field(default_factory=list)
    # 生成的是当月平衡表且有人要提醒签字时才有；其余情况为 null
    sign_reminder: PrecursorSignReminderSummary | None = None
