"""劳动合同 ORM 模型：一份合同一行，只记合同纸上写明的事实和扫描件归档情况。

合同的续签流转在飞书审批里完成，系统不做状态流转，只当电子劳动合同档案：
续签完成后由 HR 录入下一份合同并上传扫描件。签订次数是档案的排序键，
存量的历史合同由批量导入按时间顺序推算（见 seq_inference.py）。
"""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import Boolean, Date, DateTime, Index, Integer, String, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.base_model import BaseModel


class LaborContract(BaseModel):
    """劳动合同档案。

    期限（term_type / term_years）只是合同实际起止日期的归纳标签：整 3 年 / 整 6 年记
    标准期限，其余固定期限记实际年数，没有到期日即无固定期限。新签合同缺省按公司
    规则带出（第 1 次 3 年、第 2 次 6 年、第 3 次起无固定期限），但落库一律以合同
    实际日期为准。

    归档：archive_status unarchived/archived，合同行上的 archive_* 是当前版扫描件的
    冗余快照（列表免 join），版本明细见 ContractArchiveVersion。

    唯一约束 (employee_number, seq_no)：同一员工同一签订次数只有一份合同；只约束
    未删除的行——删掉以后允许重新录入同一份。
    """

    __tablename__ = "labor_contracts"
    __table_args__ = (
        Index("ix_labor_contracts_employee_number", "employee_number"),
        Index("ix_labor_contracts_department", "department"),
        Index("ix_labor_contracts_end_date", "end_date"),
        Index(
            "uq_labor_contracts_employee_seq",
            "employee_number",
            "seq_no",
            unique=True,
            postgresql_where=text("is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    # ─── 期限类型 ───
    TERM_FIXED_3Y = "fixed_3y"
    TERM_FIXED_6Y = "fixed_6y"
    TERM_FIXED = "fixed"  # 非标准固定期限（年数见 term_years）
    TERM_OPEN = "open"
    TERM_LABELS = {
        TERM_FIXED_3Y: "3 年",
        TERM_FIXED_6Y: "6 年",
        TERM_FIXED: "固定期限",
        TERM_OPEN: "无固定期限",
    }

    # ─── 来源 ───
    ORIGIN_MANUAL = "manual"
    ORIGIN_IMPORT = "import"
    ORIGIN_MIGRATION = "migration"
    ORIGIN_LABELS = {
        ORIGIN_MANUAL: "手工录入",
        ORIGIN_IMPORT: "批量导入",
        ORIGIN_MIGRATION: "离职台账建档",
    }

    # ─── 台账来源（虚拟合并行的来源标识，不是数据库字段）───
    SOURCE_CONTRACT = "contract"
    SOURCE_EMPLOYEE_ARCHIVE = "employee_archive"
    SOURCE_LABELS = {
        SOURCE_CONTRACT: "电子合同",
        SOURCE_EMPLOYEE_ARCHIVE: "员工档案合同期",
    }

    # ─── 员工快照（录入时固化，员工异动不回写历史合同行）───
    employee_number: Mapped[str] = mapped_column(
        String(32), nullable=False, comment="工号"
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False, comment="姓名")
    department: Mapped[str] = mapped_column(String(64), nullable=False, comment="部门")
    position: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="岗位")

    # ─── 合同本体 ───
    seq_no: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="签订次数（1 起算）"
    )
    term_type: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="期限类型: fixed_3y/fixed_6y/fixed/open"
    )
    term_years: Mapped[int | None] = mapped_column(
        Integer, nullable=True, comment="固定期限年数（open 为空；非标准期限记实际值）"
    )
    start_date: Mapped[date] = mapped_column(Date, nullable=False, comment="合同起始日")
    end_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="合同到期日（无固定期限为空）"
    )
    sign_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, comment="实际签订日（纸上没写或看不清时为空）"
    )
    remark: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="备注")

    # 来源：手工录入 / 批量导入各自显式写；早期迁移脚本写入的历史行保持 NULL
    origin: Mapped[str | None] = mapped_column(
        String(16),
        nullable=True,
        comment="来源: manual 手工录入 / import 批量导入 / migration 离职台账建档",
    )

    # ─── 电子归档 ───
    ARCHIVE_UNARCHIVED = "unarchived"
    ARCHIVE_ARCHIVED = "archived"
    ARCHIVE_LABELS = {
        ARCHIVE_UNARCHIVED: "未归档",
        ARCHIVE_ARCHIVED: "已归档",
    }
    archive_status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=ARCHIVE_UNARCHIVED,
        server_default=ARCHIVE_UNARCHIVED,
        comment="归档状态: unarchived/archived（已上传扫描件）",
    )
    archive_file_name: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="当前版扫描件展示名（工号+姓名+签订次数+起止日期，服务端生成）",
    )
    archive_uploaded_by: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, comment="最近一次归档人"
    )
    archive_uploaded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, comment="最近一次归档时间"
    )

    # ─── 只读辅助 ───
    @property
    def term_label(self) -> str:
        if self.term_type == self.TERM_FIXED:
            # term_years 为空仅见于起止日期不足一年的合同
            return "不足 1 年" if not self.term_years else f"{self.term_years} 年"
        return self.TERM_LABELS.get(self.term_type, self.term_type)

    @property
    def seq_label(self) -> str:
        if self.seq_no <= 1:
            return "第一次签订"
        if self.seq_no == 2:
            return "第二次续签"
        return f"第 {self.seq_no} 次续签"

    @property
    def origin_label(self) -> str:
        """来源文案；NULL（迁移脚本写入的历史行）按离职台账建档展示。"""
        origin = self.origin or self.ORIGIN_MIGRATION
        return self.ORIGIN_LABELS.get(origin, origin)


class ContractArchiveVersion(BaseModel):
    """合同扫描件的历次归档：一份合同一个合并文件，再传即新增一次归档（旧的保留可查）。

    界面口径：version_no 即「归档次数」（第几次归档），is_current 的那次是当前扫描件；
    代码标识与接口路径沿用 version。
    当前版唯一：部分唯一索引 (contract_id) WHERE is_current AND NOT is_deleted；
    归档人/时间取 BaseModel 的 created_by/created_at。原件存对象存储
    （storage_key 用英文安全字符），展示/下载名按需求规则由服务端生成。
    """

    __tablename__ = "contract_archive_versions"
    __table_args__ = (
        Index("ix_contract_archive_contract", "contract_id"),
        Index(
            "uq_contract_archive_current",
            "contract_id",
            unique=True,
            postgresql_where=text("is_current = true AND is_deleted = false"),
        ),
        {"schema": "hr"},
    )

    SOURCE_SINGLE = "single"
    SOURCE_BATCH = "batch"

    contract_id: Mapped[UUID] = mapped_column(
        nullable=False, comment="劳动合同 ID（逻辑关联，无外键）"
    )
    version_no: Mapped[int] = mapped_column(
        Integer, nullable=False, comment="版本号（1 起算）"
    )
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true",
        comment="是否当前版本",
    )
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False, comment="对象存储 key")
    file_name: Mapped[str] = mapped_column(
        String(255), nullable=False, comment="展示/下载文件名（工号+姓名+签订次数+起止日期）"
    )
    content_type: Mapped[str] = mapped_column(String(64), nullable=False, comment="MIME 类型")
    size: Mapped[int] = mapped_column(Integer, nullable=False, comment="文件大小（字节）")
    reason: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="换传原因（已有扫描件再上传时必填；首次上传为空）",
    )
    remark: Mapped[str | None] = mapped_column(String(512), nullable=True, comment="备注")
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default=SOURCE_SINGLE, server_default=SOURCE_SINGLE,
        comment="来源: single 单个上传 / batch 批量导入",
    )


class ContractAccessLog(BaseModel):
    """合同扫描件调阅/下载留痕。

    与平台审计双写：平台审计是全站统一流水，本表供合同详情按合同聚合展示。
    """

    __tablename__ = "contract_access_logs"
    __table_args__ = (
        Index("ix_contract_access_contract", "contract_id"),
        Index("ix_contract_access_created", "created_at"),
        {"schema": "hr"},
    )

    ACTION_VIEW = "view"
    ACTION_DOWNLOAD = "download"
    ACTION_LABELS = {ACTION_VIEW: "在线查看", ACTION_DOWNLOAD: "下载"}

    contract_id: Mapped[UUID] = mapped_column(nullable=False, comment="劳动合同 ID（逻辑关联，无外键）")
    version_id: Mapped[UUID | None] = mapped_column(
        nullable=True, comment="被调阅的扫描件版本 ID"
    )
    viewer_id: Mapped[UUID | None] = mapped_column(nullable=True, comment="调阅人用户 ID")
    viewer_name: Mapped[str] = mapped_column(String(64), nullable=False, comment="调阅人姓名")
    action: Mapped[str] = mapped_column(
        String(16), nullable=False, comment="调阅动作: view 在线查看 / download 下载"
    )
