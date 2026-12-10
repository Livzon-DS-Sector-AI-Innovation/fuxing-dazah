"""离职合同台账 · 规则与建档（P3）：终止方式判定、离职人员按离职记录建档、人工项维护。

- 终止方式 = 人工更正值 > 自动判定（没有任何合同信息 = 无合同记录；否则离职日期不早于
  合同到期日 = 到期终止，再按离职类型归类），离职类型取值以离职台账真实数据为准
  （个人原因/实习结束/退休/部门劝退/调合成公司…）
- 合同是电子档案，没有状态流转：离职人员合同按工号从 hr.labor_contracts 实时聚合，
  终止方式由离职记录与合同到期日现算，不往合同行上写终止状态
- 没有合同行的历史离职人员，归档扫描件时按离职记录合同信息建一份合同

列表查询与行装配见 departure_ledger.py。
"""

import logging
from collections.abc import Iterator
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.models import LaborContract
from app.modules.hr.labor_contract.service import term_from_dates
from app.modules.hr.models import DepartureRecord

logger = logging.getLogger(__name__)

# ─── 合同终止方式（需求：终止/解除方式）───
TERMINATION_EXPIRY = "expiry"          # 合同到期终止
TERMINATION_RESIGN = "resign"          # 员工辞职解除
TERMINATION_EMPLOYER = "employer"      # 公司解除
TERMINATION_NEGOTIATED = "negotiated"  # 协商解除
TERMINATION_RETIRE = "retire"          # 退休终止
TERMINATION_TRANSFER = "transfer"      # 调动转签解除
TERMINATION_OTHER = "other"            # 其他
TERMINATION_NONE = "none"              # 无合同记录（自动判定结果，不可人工选）
TERMINATION_LABELS = {
    TERMINATION_EXPIRY: "合同到期终止",
    TERMINATION_RESIGN: "员工辞职解除",
    TERMINATION_EMPLOYER: "公司解除",
    TERMINATION_NEGOTIATED: "协商解除",
    TERMINATION_RETIRE: "退休终止",
    TERMINATION_TRANSFER: "调动转签解除",
    TERMINATION_OTHER: "其他",
    TERMINATION_NONE: "无合同记录",
}
# 人工更正可选值（「无合同记录」不是一种方式，由数据决定）
TERMINATION_CHOICES = tuple(k for k in TERMINATION_LABELS if k != TERMINATION_NONE)

# 离职类型 → 终止方式；未列出的归「其他」（SQL 判定表达式在 departure_ledger 复用）
RETIRE_TYPES = ("退休",)
EXPIRY_TYPES = ("合同到期", "实习结束", "退休返聘到期")
RESIGN_TYPES = ("辞职", "个人原因")
EMPLOYER_TYPES = ("辞退", "部门劝退", "劝退", "裁员")
NEGOTIATED_TYPES = ("协商解除", "协商", "协商离职", "双方协商解除")
TRANSFER_TYPES = ("调合成公司", "调动", "转签")

# ─── 离职证明开具/送达状态 ───
CERT_PENDING = "pending"
CERT_ISSUED = "issued"
CERT_DELIVERING = "delivering"
CERT_SIGNED = "signed"
CERT_LABELS = {
    CERT_PENDING: "未开具",
    CERT_ISSUED: "已开具",
    CERT_DELIVERING: "送达中",
    CERT_SIGNED: "已签收",
}

# 离职办结单状态字面量（OffboardingCase.STATUS_*；其模型懒导入，避免模块间硬依赖）
CASE_SIGNED = "signed"
CASE_CLOSED = "closed"
CASE_DELIVERING = "delivering"
CASE_CANCELED = "canceled"

_CHUNK = 500


def chunks(items: list[Any], size: int = _CHUNK) -> Iterator[list[Any]]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


# ═══════════════════════════════════════════════════════════════
# 判定规则（纯函数；SQL 侧的同序表达式见 departure_ledger，一致性由测试保证）
# ═══════════════════════════════════════════════════════════════

def derive_termination_type(
    offboarding_type: str | None, offboarding_date: date | None,
    contract_end: date | None, *, has_contract: bool = True,
) -> str:
    """自动判定合同终止方式。

    没有任何合同信息 → 无合同记录（合同都没有，谈不上怎么终止）；否则
    退休 > 到期类离职类型 > 离职日期不早于合同到期日（合同已期满）> 辞职类 >
    公司解除类 > 协商解除类 > 调动转签类 > 其他。
    """
    if not has_contract:
        return TERMINATION_NONE
    if offboarding_type in RETIRE_TYPES:
        return TERMINATION_RETIRE
    if offboarding_type in EXPIRY_TYPES:
        return TERMINATION_EXPIRY
    if contract_end is not None and offboarding_date is not None and offboarding_date >= contract_end:
        return TERMINATION_EXPIRY
    if offboarding_type in RESIGN_TYPES:
        return TERMINATION_RESIGN
    if offboarding_type in EMPLOYER_TYPES:
        return TERMINATION_EMPLOYER
    if offboarding_type in NEGOTIATED_TYPES:
        return TERMINATION_NEGOTIATED
    if offboarding_type in TRANSFER_TYPES:
        return TERMINATION_TRANSFER
    return TERMINATION_OTHER


def term_label(term_type: str | None, term_years: int | None) -> str | None:
    if term_type is None:
        return None
    if term_type == LaborContract.TERM_FIXED:
        return "不足 1 年" if not term_years else f"{term_years} 年"
    return LaborContract.TERM_LABELS.get(term_type, term_type)


def derive_certificate_status(departure: DepartureRecord, case: Any = None) -> str:
    """离职证明开具/送达状态：有离职办结单以办结单为准（case 为空即没有办结单），否则看台账签收/开具字段。"""
    case_status = getattr(case, "status", None)
    # 签收优先于开具：手写签名与纸质登记都会回写台账 cert_sign_status，办结单上另记纸质签收时间
    if departure.cert_sign_status == "signed" or getattr(case, "paper_signed_at", None):
        return CERT_SIGNED
    if case_status in (CASE_SIGNED, CASE_CLOSED):
        return CERT_SIGNED
    if case_status == CASE_DELIVERING:
        return CERT_DELIVERING
    if getattr(case, "cert_issued_at", None) or departure.cert_issued_at:
        return CERT_ISSUED
    return CERT_PENDING


def can_build_from_departure(departure: DepartureRecord | None) -> bool:
    """离职记录能否按自带合同信息建档：有工号且有可用的合同起始日。"""
    if departure is None:
        return False
    return bool(departure.employee_number) and bool(
        departure.contract_start_date or departure.livo_entry_date
    )


# ═══════════════════════════════════════════════════════════════
# 建档 / 人工项维护
# ═══════════════════════════════════════════════════════════════

async def ensure_departure_contract(
    db: AsyncSession, departure: DepartureRecord, *, user: Any = None,
) -> LaborContract:
    """没有合同行的离职人员，按离职记录合同信息建一份合同（扫描件归档用）。

    已有合同行时返回签订次数最高的一份，不重复建档。
    """
    if not departure.employee_number:
        raise AppException(message="该离职记录没有工号，无法关联合同档案")
    existing = await repo.list_by_employee(db, departure.employee_number)
    if existing:
        return existing[-1]
    start = departure.contract_start_date or departure.livo_entry_date
    if start is None:
        raise AppException(message="该离职记录缺少合同起始日期，无法建立合同档案，请先补录")
    end = departure.contract_end_date
    if end is not None and end < start:  # 脏数据：到期日早于起始日按无固定期限处理
        end = None
    term_type, term_years = term_from_dates(start, end)
    contract = LaborContract(
        employee_number=departure.employee_number,
        name=departure.name,
        department=departure.department,
        position=departure.position,
        seq_no=1,
        term_type=term_type,
        term_years=term_years,
        start_date=start,
        end_date=end,
        sign_date=None,
        origin=LaborContract.ORIGIN_MIGRATION,
        remark="离职合同台账建档（按离职记录合同信息）",
        created_by=user.id if user is not None else None,
    )
    db.add(contract)
    await db.flush()
    logger.info("离职合同台账建档: %s（离职记录 %s）", departure.employee_number, departure.id)
    return contract


async def update_procedure(
    db: AsyncSession, departure: DepartureRecord, *, termination_type: str | None,
    approval_ref: str | None, separation_process_no: str | None,
    original_status: str, user: Any = None,
) -> None:
    """维护离职合同台账的人工项：终止方式更正 / 审批依据 / 流程单号 / 原件回收状态。"""
    if termination_type and termination_type not in TERMINATION_CHOICES:
        raise AppException(message="合同终止方式取值不合法")
    if original_status not in DepartureRecord.ORIGINAL_STATUS_LABELS:
        raise AppException(message="合同原件回收状态取值不合法")
    departure.contract_termination_type = (termination_type or "").strip() or None  # 清空=恢复自动判定
    departure.contract_approval_ref = (approval_ref or "").strip() or None
    departure.separation_process_no = (separation_process_no or "").strip() or None
    departure.contract_original_status = original_status
    departure.updated_by = user.id if user is not None else None
    await db.flush()

