"""离职台账查询：筛选 + 行装配 + 筛选选项。

台账 = 结果数据（hr.departure_records：飞书离职人员管理表同步）。每行带出证明状态
（未开具 / 待签署 / 已签收 / 已过期 / 已撤销）：读的是补开证明签署回写到行上的几列
（见 offboarding/receipt.py），查询本身不碰签字服务。分页在 SQL 层完成。
"""

import logging
import re
from typing import Any

from sqlalchemy import ColumnElement, Select, String, asc, cast, desc, func, or_, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, ForbiddenException
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import DepartureRecord
from app.modules.hr.offboarding import receipt
from app.modules.hr.schemas import DepartureRecordResponse, mask_sensitive_fields

logger = logging.getLogger(__name__)

_SORT_FIELDS = ("offboarding_date", "name", "department")
# 学历列里混着源表错位带进来的日期（「1983/09/18」），不配当筛选选项
_DATE_LIKE = re.compile(r"\d{4}\s*[/\-年.]\s*\d{1,2}")
_OPTION_KEYS = (
    "departments", "positions", "offboarding_types",
    "genders", "educations", "employee_categories",
)


def scoped_departments(ctx: HrAccessContext, department: str | None) -> set[str] | None:
    """数据范围与离职台账列表同口径：不限 → None；self_only → 403；否则授权部门集合。"""
    if ctx.is_unrestricted:
        return None
    if not ctx.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    if department and department not in ctx.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可查看授权部门")
    return set(ctx.scoped_departments)


def _like(value: str) -> str:
    """模糊匹配串；转义 % 和 _，否则用户输入「%」能匹配出整表。"""
    escaped = value.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _base_select(filters: dict[str, Any], scoped: set[str] | None) -> Select[Any]:
    """筛选后的台账行 id；计数与取页都从它派生，口径一致。"""
    stmt = (
        select(DepartureRecord.id.label("record_id"))
        .where(DepartureRecord.is_deleted.is_(False))
    )
    conditions: list[ColumnElement[bool]] = []
    if scoped is not None:
        conditions.append(DepartureRecord.department.in_(scoped))

    keyword = (filters.get("keyword") or "").strip()
    if keyword:
        like = _like(keyword)
        conditions.append(or_(
            DepartureRecord.name.ilike(like, escape="\\"),
            DepartureRecord.employee_number.ilike(like, escape="\\"),
            DepartureRecord.department.ilike(like, escape="\\"),
            DepartureRecord.position.ilike(like, escape="\\"),
        ))
    for key, column in (
        ("department", DepartureRecord.department),
        ("position", DepartureRecord.position),
        ("offboarding_type", DepartureRecord.offboarding_type),
        ("gender", DepartureRecord.gender),
        ("education", DepartureRecord.education),
        ("employee_category", DepartureRecord.employee_category),
    ):
        if filters.get(key):
            conditions.append(column == filters[key])
    if filters.get("offboarding_reason"):
        # 离职原因是 JSON 多选列，存量数据里还混有标量。不能直接 CAST 成文本再匹配：
        # json 类型原样保留输入文本，库里的中文是 \uXXXX 转义形态，用中文匹配不到；
        # 先转 jsonb（解码转义）再转文本，数组 / 标量两种形态都能按「包含」命中
        reason_text = cast(cast(DepartureRecord.offboarding_reason, JSONB), String)
        conditions.append(reason_text.ilike(_like(filters["offboarding_reason"]), escape="\\"))

    date_from = filters.get("offboarding_date_from")
    date_to = filters.get("offboarding_date_to")
    if date_from and date_to and date_from > date_to:
        raise AppException(message="离职日期区间：起始日期不能晚于截止日期")
    if date_from:
        conditions.append(DepartureRecord.offboarding_date >= date_from)
    if date_to:
        conditions.append(DepartureRecord.offboarding_date <= date_to)

    if filters.get("cert_issued") is True:
        conditions.append(DepartureRecord.cert_issued_at.is_not(None))
    elif filters.get("cert_issued") is False:
        conditions.append(DepartureRecord.cert_issued_at.is_(None))
    if filters.get("cert_signed") is True:
        conditions.append(DepartureRecord.cert_sign_status == "signed")
    elif filters.get("cert_signed") is False:
        conditions.append(or_(
            DepartureRecord.cert_sign_status.is_(None),
            DepartureRecord.cert_sign_status != "signed",
        ))
    return stmt.where(*conditions)


def sign_channel(row: dict[str, Any]) -> str:
    """签收方式的说法：线上签的写「在线签字」；存量行有签名图是当面手写，否则纸质登记。"""
    if not row.get("cert_signed"):
        return ""
    if row.get("cert_sign_channel") == receipt.CHANNEL_ONLINE:
        return "在线签字"
    return "当面手写签名" if row.get("has_sign_image") else "纸质签收登记"


def row_dict(record: DepartureRecord) -> dict[str, Any]:
    """台账行 → 接口行（证明状态按 receipt.record_status 的口径现算）。"""
    data = DepartureRecordResponse.model_validate(record).model_dump(mode="json")
    # 签名图 base64 不进列表 / 导出（线上签的签名图走补开证明的签名图接口）
    has_sign_image = bool(data.pop("cert_sign_image", None))
    status = receipt.record_status(record)
    data.update(
        has_sign_image=has_sign_image,
        cert_status=status,
        cert_status_label=receipt.STATUS_LABELS[status],
        cert_issued=bool(record.cert_issued_at),
        cert_signed=record.cert_sign_status == "signed",
        # 台账行来自飞书离职表同步（离职日期 / 类型以飞书表为准）
        ledger_synced=bool(record.feishu_record_id),
    )
    return data


async def query(
    db: AsyncSession,
    filters: dict[str, Any],
    *,
    scoped: set[str] | None,
    sort_by: str = "offboarding_date",
    sort_order: str = "desc",
    page: int = 1,
    page_size: int = 20,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """分页查询；limit 非空时不分页、最多取 limit 行（导出用）。返回 (行, 总数)。"""
    base = _base_select(filters, scoped).subquery()
    total = int((await db.execute(
        select(func.count()).select_from(base)
    )).scalar_one())

    sort_column = getattr(
        DepartureRecord, sort_by if sort_by in _SORT_FIELDS else "offboarding_date",
    )
    order = desc(sort_column) if sort_order == "desc" else asc(sort_column)
    stmt = (
        select(DepartureRecord)
        .join(base, base.c.record_id == DepartureRecord.id)
        .order_by(order, DepartureRecord.name, DepartureRecord.id)
    )
    if limit is None:
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)
    else:
        stmt = stmt.limit(limit)
    rows = (await db.execute(stmt)).scalars().all()
    return [row_dict(record) for record in rows], total


def mask_rows(rows: list[dict[str, Any]], has_sensitive: bool) -> list[dict[str, Any]]:
    """无敏感信息权限时屏蔽身份证等字段（与台账详情接口同一口径）。"""
    return [mask_sensitive_fields(row, has_sensitive) for row in rows]


async def filter_options(db: AsyncSession, scoped: set[str] | None) -> dict[str, Any]:
    """筛选下拉选项：聚合台账现有取值（按数据范围收敛，跟随飞书源表变化）。"""
    stmt = select(
        DepartureRecord.department, DepartureRecord.position, DepartureRecord.offboarding_type,
        DepartureRecord.gender, DepartureRecord.education, DepartureRecord.employee_category,
        DepartureRecord.offboarding_reason,
    ).where(DepartureRecord.is_deleted.is_(False))
    if scoped is not None:
        stmt = stmt.where(DepartureRecord.department.in_(scoped))

    buckets: dict[str, set[str]] = {key: set() for key in (*_OPTION_KEYS, "offboarding_reasons")}
    for row in (await db.execute(stmt)).all():
        for key, value in zip(_OPTION_KEYS, row[:6], strict=True):
            if value is not None and str(value).strip():
                if key == "educations" and _DATE_LIKE.search(str(value)):
                    continue
                buckets[key].add(str(value).strip())
        reasons = row.offboarding_reason
        if isinstance(reasons, list):
            buckets["offboarding_reasons"].update(
                reason.strip() for reason in reasons
                if isinstance(reason, str) and reason.strip()
            )
    return {key: sorted(values) for key, values in buckets.items()}
