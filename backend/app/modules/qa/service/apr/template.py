"""PQR 模板配置域：产品 / 段 / 列定义（含多值字段成组维护）/ 跨产品模板复制。"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.qa.models import (
    AprItem,
    AprItemCategory,
    AprProduct,
    AprSection,
    AprValueType,
)
from app.modules.qa.repository import apr as repo
from app.modules.qa.schemas.apr import (
    AprItemBase,
    AprItemCreate,
    AprItemsOrderIn,
    AprItemUpdate,
    AprProductCreate,
    AprProductUpdate,
    AprSectionCopyIn,
    AprSectionCreate,
    AprSectionUpdate,
)
from app.modules.qa.service.apr.common import (
    _actor_id,
    _display_name,
    _field_display_key,
    _get_item_or_404,
    _get_product_or_404,
    _get_section_or_404,
    _item_dict,
    _normalize_field_text,
    _product_dict,
    _section_dict,
)
from app.platform.identity.models import User


def _validate_limit_pairs(
    *,
    spec_min: float | None,
    spec_max: float | None,
    oot_min: float | None,
    oot_max: float | None,
    warn_min: float | None = None,
    warn_max: float | None = None,
    action_min: float | None = None,
    action_max: float | None = None,
) -> None:
    """标准/预警/警戒/行动区间下限不得大于上限（与 DB CheckConstraint 同口径）。"""
    if spec_min is not None and spec_max is not None and spec_min > spec_max:
        raise AppException(
            status_code=422, message="标准下限 spec_min 不能大于标准上限 spec_max。"
        )
    if oot_min is not None and oot_max is not None and oot_min > oot_max:
        raise AppException(
            status_code=422, message="预警下限 oot_min 不能大于预警上限 oot_max。"
        )
    if warn_min is not None and warn_max is not None and warn_min > warn_max:
        raise AppException(
            status_code=422, message="警戒下限 warn_min 不能大于警戒上限 warn_max。"
        )
    if action_min is not None and action_max is not None and action_min > action_max:
        raise AppException(
            status_code=422,
            message="行动下限 action_min 不能大于行动上限 action_max。",
        )


# 警戒/行动限：只属于「关键工艺参数 × 数值列」，其余类别不展示也不保留。
_CPP_LIMIT_FIELDS = ("warn_min", "warn_max", "action_min", "action_max")


def _cpp_limits_allowed(category: Any, value_type: Any) -> bool:
    """警戒/行动限是否生效；枚举或已归一的字符串都认。"""
    return bool(
        getattr(category, "value", category) == AprItemCategory.CPP.value
        and getattr(value_type, "value", value_type) == AprValueType.NUMBER.value
    )


def _clear_cpp_limits(data: dict[str, Any], current: Any = None) -> None:
    """非「关键工艺参数 × 数值列」时把警戒/行动限归一为空。

    入参带了值、或现值（current，AprItem 行）不为空都显式写成 None：前者拦住
    绕过前端直接调接口留下的悬空配置，后者在改类别/值类型时把旧配置一并
    清掉，避免之后切回关键工艺参数时趋势图冒出过时的限值。
    """
    for field in _CPP_LIMIT_FIELDS:
        if data.get(field) is not None or (
            current is not None and getattr(current, field) is not None
        ):
            data[field] = None


def _constraint_name(exc: IntegrityError) -> str:
    """取撞到的唯一索引名；取不到时退回异常文本（asyncpg 文本里也带约束名）。"""
    orig = getattr(exc, "orig", None)
    return str(getattr(orig, "constraint_name", None) or orig or exc)


def _product_conflict_message(exc: IntegrityError, *, code: str, name: str) -> str:
    """把产品唯一索引冲突翻译成可读的 409 文案。

    短码与名称各有部分唯一索引，预检后并发仍可能撞索引；按撞到的约束名
    分流，识别不出时给通用提示（不吞掉异常，仍以 409 返回）。
    """
    constraint = _constraint_name(exc)
    if "apr_products_name" in constraint:
        return f"产品名称 {name} 已存在"
    if "apr_products_code" in constraint:
        return f"产品短码 {code} 已存在"
    return "产品短码或产品名称已存在"


async def _ensure_product_unique(
    db: AsyncSession,
    *,
    code: str | None = None,
    name: str | None = None,
    exclude_id: uuid.UUID | None = None,
) -> None:
    """产品短码/名称预检；None 表示该字段不参与校验（编辑未改动的字段）。"""
    if code is not None:
        if await repo.find_product_by_code(db, code, exclude_id=exclude_id):
            raise AppException(status_code=409, message=f"产品短码 {code} 已存在")
    if name is not None:
        if await repo.find_product_by_name(db, name, exclude_id=exclude_id):
            raise AppException(status_code=409, message=f"产品名称 {name} 已存在")


async def list_products(
    db: AsyncSession, *, active_only: bool = False
) -> list[dict[str, Any]]:
    rows = await repo.list_products(db, active_only=active_only)
    counts = await repo.count_sections_and_items_by_product(db)
    return [
        _product_dict(
            r,
            section_count=counts.get(r.id, (0, 0))[0],
            item_count=counts.get(r.id, (0, 0))[1],
        )
        for r in rows
    ]


async def create_product(
    db: AsyncSession, payload: AprProductCreate, user: User | None
) -> dict[str, Any]:
    await _ensure_product_unique(db, code=payload.code, name=payload.name)
    row = AprProduct(
        code=payload.code,
        name=payload.name,
        name_en=payload.name_en,
        is_active=payload.is_active,
        sort_order=payload.sort_order,
        remark=payload.remark,
        created_by=_actor_id(user),
        updated_by=_actor_id(user),
    )
    try:
        # 预检后仍可能与他人并发撞 uq_qa_apr_products_code / _name，
        # 只回滚到 SAVEPOINT 转 409（deviation 同模式）。
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError as exc:
        raise AppException(
            status_code=409,
            message=_product_conflict_message(
                exc, code=payload.code, name=payload.name
            ),
        ) from None
    return _product_dict(row)


async def update_product(
    db: AsyncSession,
    product_id: uuid.UUID,
    payload: AprProductUpdate,
    user: User | None,
) -> dict[str, Any]:
    row = await _get_product_or_404(db, product_id)
    data = payload.model_dump(exclude_unset=True)
    await _ensure_product_unique(
        db,
        code=data["code"] if data.get("code") not in (None, row.code) else None,
        name=data["name"] if data.get("name") not in (None, row.name) else None,
        exclude_id=row.id,
    )
    for field, value in data.items():
        setattr(row, field, value)
    row.updated_by = _actor_id(user)
    new_code = data.get("code") or row.code
    new_name = data.get("name") or row.name
    try:
        # 并发下仍可能撞唯一索引，只回滚到 SAVEPOINT 转 409。
        async with db.begin_nested():
            await db.flush()
    except IntegrityError as exc:
        raise AppException(
            status_code=409,
            message=_product_conflict_message(exc, code=new_code, name=new_name),
        ) from None
    return _product_dict(row)


async def delete_product(
    db: AsyncSession, product_id: uuid.UUID, user: User | None
) -> None:
    row = await _get_product_or_404(db, product_id)
    if await repo.count_sections_of_product(db, product_id) > 0:
        raise AppException(
            status_code=409,
            message="该产品已配置模板段，请先删除全部模板段后再删除产品。",
        )
    row.is_deleted = True
    row.updated_by = _actor_id(user)
    await db.flush()

def _section_conflict_message(exc: IntegrityError, *, name: str) -> str:
    """段名唯一索引冲突 → 409 文案（同产品下段名唯一）。"""
    if "apr_sections_product_name" in _constraint_name(exc):
        return f"段名 {name} 在该产品下已存在"
    return "段名在该产品下已存在"


async def _ensure_section_name_unique(
    db: AsyncSession,
    product_id: uuid.UUID,
    name: str,
    *,
    exclude_id: uuid.UUID | None = None,
) -> None:
    if await repo.find_section_by_name(db, product_id, name, exclude_id=exclude_id):
        raise AppException(status_code=409, message=f"段名 {name} 在该产品下已存在")


async def list_sections(
    db: AsyncSession, product_id: uuid.UUID, *, with_items: bool = True
) -> list[dict[str, Any]]:
    rows = await repo.list_sections(db, product_id)
    result = []
    for r in rows:
        items = None
        if with_items:
            items = [
                _item_dict(i)
                for i in await repo.list_items(db, r.id, active_only=False)
            ]
        result.append(_section_dict(r, items=items))
    return result


async def create_section(
    db: AsyncSession, payload: AprSectionCreate, user: User | None
) -> dict[str, Any]:
    await _get_product_or_404(db, payload.product_id)
    await _ensure_section_name_unique(db, payload.product_id, payload.name)
    row = AprSection(
        product_id=payload.product_id,
        name=payload.name,
        data_kind=payload.data_kind.value,
        market=payload.market,
        stage=payload.stage,
        multi_row=payload.multi_row,
        sort_order=payload.sort_order,
        remark=payload.remark,
        created_by=_actor_id(user),
        updated_by=_actor_id(user),
    )
    try:
        # 预检后并发仍可能撞 uq_qa_apr_sections_product_name，转 409。
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError as exc:
        raise AppException(
            status_code=409,
            message=_section_conflict_message(exc, name=payload.name),
        ) from None
    return _section_dict(row)


async def update_section(
    db: AsyncSession,
    section_id: uuid.UUID,
    payload: AprSectionUpdate,
    user: User | None,
) -> dict[str, Any]:
    row = await _get_section_or_404(db, section_id)
    data = payload.model_dump(exclude_unset=True)
    if data.get("name") not in (None, row.name):
        await _ensure_section_name_unique(
            db, row.product_id, data["name"], exclude_id=row.id
        )
    # data_kind 序列化为枚举值落库
    if "data_kind" in data and data["data_kind"] is not None:
        data["data_kind"] = data["data_kind"].value
        # 数据类型决定列在汇总里的分组口径，段内已有列或批次后不允许再改，
        # 否则同一批数据会在「生产数据 / 检验结果」之间漂移。
        if data["data_kind"] != row.data_kind:
            item_count = len(await repo.list_items(db, section_id))
            batch_count = await repo.count_batches_of_section(db, section_id)
            if item_count or batch_count:
                existing: list[str] = []
                if item_count:
                    existing.append(f"{item_count} 个列定义")
                if batch_count:
                    existing.append(f"{batch_count} 条批次数据")
                raise AppException(
                    status_code=409,
                    message=(
                        f"该段已有 {'、'.join(existing)}，不能修改数据类型；"
                        "请新建模板段，或先清空列定义与批次。"
                    ),
                )
    for field, value in data.items():
        setattr(row, field, value)
    row.updated_by = _actor_id(user)
    try:
        # 并发下仍可能撞段名唯一索引，只回滚到 SAVEPOINT 转 409。
        async with db.begin_nested():
            await db.flush()
    except IntegrityError as exc:
        raise AppException(
            status_code=409,
            message=_section_conflict_message(exc, name=data.get("name") or row.name),
        ) from None
    return _section_dict(row)


async def delete_section(
    db: AsyncSession, section_id: uuid.UUID, user: User | None
) -> None:
    row = await _get_section_or_404(db, section_id)
    if await repo.count_batches_of_section(db, section_id) > 0:
        raise AppException(
            status_code=409,
            message="该段已登记批次数据，不能删除；可改为停用列定义保留历史。",
        )
    # 级联软删段下列定义（无批次即无值）。
    for item in await repo.list_items(db, section_id):
        item.is_deleted = True
        item.updated_by = _actor_id(user)
    row.is_deleted = True
    row.updated_by = _actor_id(user)
    await db.flush()


def _clone_section_row(
    source: AprSection,
    *,
    product_id: uuid.UUID,
    sort_order: int,
    actor_id: uuid.UUID | None,
) -> AprSection:
    """模板段字段克隆（不含段名/排序——由调用方给新值）。"""
    return AprSection(
        product_id=product_id,
        name=source.name,
        data_kind=source.data_kind,
        market=source.market,
        stage=source.stage,
        multi_row=source.multi_row,
        sort_order=sort_order,
        remark=source.remark,
        created_by=actor_id,
        updated_by=actor_id,
    )


def _clone_item_row(
    source: AprItem,
    *,
    section_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    group_id_map: dict[uuid.UUID, uuid.UUID],
) -> AprItem:
    """列定义字段克隆（is_active 等标记随源列，code 沿用——唯一作用域是段）。

    group_id_map 保证同一个多值字段的成员在副本里仍共用一个新 group id，
    而不是每个成员各生成一个、把整组拆散。
    """
    new_group_id = None
    if source.series_group_id is not None:
        new_group_id = group_id_map.setdefault(
            source.series_group_id, uuid.uuid4()
        )
    return AprItem(
        section_id=section_id,
        code=source.code,
        series_group_id=new_group_id,
        series_label=source.series_label,
        group_name=source.group_name,
        category=source.category,
        name_cn=source.name_cn,
        name_en=source.name_en,
        value_type=source.value_type,
        unit=source.unit,
        spec_text=source.spec_text,
        spec_min=source.spec_min,
        spec_max=source.spec_max,
        oot_min=source.oot_min,
        oot_max=source.oot_max,
        warn_min=source.warn_min,
        warn_max=source.warn_max,
        action_min=source.action_min,
        action_max=source.action_max,
        nd_policy=source.nd_policy,
        quick_values=list(source.quick_values or []),
        stat_precision=source.stat_precision,
        trend_enabled=source.trend_enabled,
        required=source.required,
        is_active=source.is_active,
        sort_order=source.sort_order,
        remark=source.remark,
        created_by=actor_id,
        updated_by=actor_id,
    )

async def _generate_item_code(db: AsyncSession, section_id: uuid.UUID) -> str:
    """code 未传时生成段内唯一短码。"""
    while True:
        code = f"it_{uuid.uuid4().hex[:8]}"
        if await repo.find_item_by_code(db, section_id, code) is None:
            return code


_SHARED_ITEM_FIELDS = (
    "group_name",
    "category",
    "name_cn",
    "name_en",
    "value_type",
    "unit",
    "spec_text",
    "spec_min",
    "spec_max",
    "oot_min",
    "oot_max",
    "warn_min",
    "warn_max",
    "action_min",
    "action_max",
    "nd_policy",
    "quick_values",
    "stat_precision",
    "trend_enabled",
    "required",
    "is_active",
    "remark",
)

# PATCH 里显式传 null 表示「清空」的字段；其余字段的 null 视为未传，
# 避免把 category/value_type 这类 NOT NULL 列写成 null 变 500。
_NULLABLE_ITEM_FIELDS = {
    "group_name",
    "name_en",
    "unit",
    "spec_text",
    "spec_min",
    "spec_max",
    "oot_min",
    "oot_max",
    "warn_min",
    "warn_max",
    "action_min",
    "action_max",
    "stat_precision",
    "remark",
}


def _item_columns(
    payload: AprItemBase,
    code: str,
    sort_order: int,
    *,
    series_group_id: uuid.UUID | None = None,
    series_label: str | None = None,
) -> dict[str, Any]:
    """把列定义入参摊平成 AprItem 字段（不含段与审计字段）。"""
    columns: dict[str, Any] = {
        "code": code,
        "series_group_id": series_group_id,
        "series_label": series_label,
        "group_name": payload.group_name,
        "category": payload.category.value,
        "name_cn": payload.name_cn,
        "name_en": payload.name_en,
        "value_type": payload.value_type.value,
        "unit": payload.unit,
        "spec_text": payload.spec_text,
        "spec_min": payload.spec_min,
        "spec_max": payload.spec_max,
        "oot_min": payload.oot_min,
        "oot_max": payload.oot_max,
        "warn_min": payload.warn_min,
        "warn_max": payload.warn_max,
        "action_min": payload.action_min,
        "action_max": payload.action_max,
        "nd_policy": payload.nd_policy.value,
        "quick_values": list(payload.quick_values or []),
        "stat_precision": payload.stat_precision,
        "trend_enabled": payload.trend_enabled,
        "required": payload.required,
        "sort_order": sort_order,
        "remark": payload.remark,
    }
    if not _cpp_limits_allowed(payload.category, payload.value_type):
        _clear_cpp_limits(columns)
    return columns


def _normalize_item_data(data: dict[str, Any]) -> dict[str, Any]:
    """PATCH 入参的枚举转字符串；过滤非可空字段的显式 null。"""
    data = {
        key: value
        for key, value in data.items()
        if value is not None or key in _NULLABLE_ITEM_FIELDS
    }
    if "category" in data and data["category"] is not None:
        data["category"] = data["category"].value
    if "nd_policy" in data and data["nd_policy"] is not None:
        data["nd_policy"] = data["nd_policy"].value
    if "value_type" in data and data["value_type"] is not None:
        data["value_type"] = (
            data["value_type"].value
            if isinstance(data["value_type"], AprValueType)
            else data["value_type"]
        )
    return data


async def _group_members(db: AsyncSession, row: AprItem) -> list[AprItem]:
    """当前列所在多值字段的全部成员（按显示顺序）；单值列返回自身。"""
    if row.series_group_id is None:
        return [row]
    members = await repo.list_series_members(
        db, row.section_id, row.series_group_id
    )
    return members or [row]


def _shared_config(source: AprItem, data: dict[str, Any]) -> dict[str, Any]:
    """共享配置：现值 + 本次 PATCH 覆盖，用于整组同步与新建成员。"""
    return {
        field: (data[field] if field in data else getattr(source, field))
        for field in _SHARED_ITEM_FIELDS
    }


def _apply_shared(
    member: AprItem, config: dict[str, Any], actor_id: uuid.UUID | None
) -> None:
    for field in _SHARED_ITEM_FIELDS:
        value = config[field]
        if field == "quick_values":
            value = list(value or [])
        setattr(member, field, value)
    member.updated_by = actor_id


async def _ensure_type_change_allowed(
    db: AsyncSession, members: list[AprItem], new_type: str
) -> None:
    """值类型换向会改变既有值的解释口径；多值字段只允许数值列。"""
    if new_type == AprValueType.TEXT.value:
        if len(members) > 1:
            raise AppException(
                status_code=422,
                message="多值字段只支持数值列；请先删除多余取值再改文字型。",
            )
        if await repo.has_numeric_values(db, members[0].id):
            raise AppException(
                status_code=422,
                message="该字段已录入数值，不能改为文字型；请新建列定义。",
            )
        return
    for member in members:
        if await repo.has_text_values(db, member.id):
            raise AppException(
                status_code=422,
                message=(
                    "该字段已录入文字值，不能改为数值型"
                    "（旧文字值会被按未检出计入统计）；请新建列定义。"
                ),
            )


async def _ensure_sort_order_outside_group(
    db: AsyncSession,
    section_id: uuid.UUID,
    sort_order: int,
    *,
    exclude_id: uuid.UUID | None = None,
) -> None:
    """显式列顺序不能落在多值字段的两个取值之间。

    录入页/汇总页按「相邻同组」切字段，导出按相邻合并表头：一条单值列插进
    字段内部会把一个字段拆成两半，列头只剩字段名、取值名丢掉，所以直接拒绝。
    """
    items = [
        item
        for item in await repo.list_items(db, section_id)
        if item.id != exclude_id
    ]
    # 新列排在 sort_order 相同的旧列之后（created_at 更大），插入点即 <= 的条数
    position = sum(1 for item in items if item.sort_order <= sort_order)
    if not 0 < position < len(items):
        return
    group_id = items[position - 1].series_group_id
    if group_id is None or items[position].series_group_id != group_id:
        return
    members = [item for item in items if item.series_group_id == group_id]
    raise AppException(
        status_code=422,
        message=(
            f"列顺序 {sort_order} 落在多值字段「{members[0].name_cn}」的取值之间"
            f"（{members[0].sort_order}–{members[-1].sort_order}）；"
            "请改用列表里的上移/下移，或换一个列顺序。"
        ),
    )


async def _ensure_field_name_unique(
    db: AsyncSession,
    section_id: uuid.UUID,
    *,
    name_cn: str,
    group_name: str | None,
    series_labels: list[str] | None = None,
    exclude_ids: set[uuid.UUID] | None = None,
) -> None:
    """同段内「同分组（空分组算一个分组）+ 同显示名」的启用列只能有一个。

    判重键与 Excel 导入匹配列同口径：名称/显示名（多值成员为「名称（取值）」）
    与分组名都做 NFKC 归一 + 去首尾空白；多值字段每个取值各占一个显示名，
    所以单值列「X（取值）」也会和同组多值字段 X 的该取值撞名。
    多值字段的成员共用名称，调用方把整组成员放进 exclude_ids，按一个字段比。
    只看启用列：停用是淘汰有值列的唯一方式，停用列再占名会让这个名字用不了。
    """
    group = (group_name or "").strip()
    group_key = _normalize_field_text(group_name)
    labels: list[str | None] = list(series_labels) if series_labels else [None]
    wanted_displays = [
        _display_name({"name_cn": name_cn, "series_label": label}) for label in labels
    ]
    wanted_by_key = {
        _normalize_field_text(display): display for display in wanted_displays
    }
    name_key = _normalize_field_text(name_cn)
    excluded = exclude_ids or set()
    for other in await repo.list_items(db, section_id, active_only=True):
        if other.id in excluded:
            continue
        if _normalize_field_text(other.group_name) != group_key:
            continue
        if _normalize_field_text(other.name_cn) == name_key:
            conflict_name = name_cn
        else:
            other_key = _field_display_key(other.name_cn, other.series_label)
            if other_key not in wanted_by_key:
                continue
            conflict_name = wanted_by_key[other_key]
        where = f"分组「{group}」下" if group else "未分组的列里"
        raise AppException(
            status_code=409,
            message=f"{where}已有同名列「{conflict_name}」，请换个名称或表头分组",
        )


async def create_item(
    db: AsyncSession, payload: AprItemCreate, user: User | None
) -> dict[str, Any]:
    """新增列定义；series_labels 非空时一次建 N 行同组字段（仅数值列）。"""
    # 同段列定义写入先锁段行：判重是「先查后写」，靠行锁让并发写排队。
    await _get_section_or_404(db, payload.section_id, for_update=True)
    labels = list(payload.series_labels)
    if labels and payload.value_type != AprValueType.NUMBER:
        raise AppException(status_code=422, message="只有数值列支持多值。")
    if labels and payload.sort_order is not None:
        raise AppException(
            status_code=422,
            message="多值字段不支持指定列顺序；请创建后在列表中上移/下移整组。",
        )
    base_code = payload.code
    if base_code and await repo.find_item_by_code(
        db, payload.section_id, base_code
    ) is not None:
        raise AppException(
            status_code=409, message=f"列编码 {base_code} 在该段内已存在"
        )
    await _ensure_field_name_unique(
        db,
        payload.section_id,
        name_cn=payload.name_cn,
        group_name=payload.group_name,
        series_labels=labels,
    )
    if payload.sort_order is not None:
        await _ensure_sort_order_outside_group(
            db, payload.section_id, payload.sort_order
        )
    base_sort = (
        payload.sort_order
        if payload.sort_order is not None
        else await repo.max_sort_order(db, payload.section_id) + 10
    )
    group_id = uuid.uuid4() if labels else None
    rows: list[AprItem] = []
    for index, label in enumerate(labels or [None]):
        code = base_code if index == 0 and base_code else (
            await _generate_item_code(db, payload.section_id)
        )
        row = AprItem(
            section_id=payload.section_id,
            **_item_columns(
                payload,
                code,
                base_sort + index * 10,
                series_group_id=group_id,
                series_label=label,
            ),
            created_by=_actor_id(user),
            updated_by=_actor_id(user),
        )
        db.add(row)
        rows.append(row)
    await db.flush()
    return _item_dict(rows[0])


async def update_item(
    db: AsyncSession,
    item_id: uuid.UUID,
    payload: AprItemUpdate,
    user: User | None,
) -> dict[str, Any]:
    """编辑列定义：共享字段同步整组；series 按期望列表对账成员。"""
    row = await _get_item_or_404(db, item_id)
    # 段行锁后再读一次列定义，避免等待期间别人改了名称/分组却按旧值判重。
    await _get_section_or_404(db, row.section_id, for_update=True)
    row = await _get_item_or_404(db, item_id)
    members = await _group_members(db, row)
    desired = payload.series
    data = _normalize_item_data(
        payload.model_dump(exclude_unset=True, exclude={"series"})
    )
    actor = _actor_id(user)

    new_code = data.get("code")
    if new_code and new_code != row.code:
        existing = await repo.find_item_by_code(db, row.section_id, new_code)
        if existing is not None and existing.id != row.id:
            raise AppException(
                status_code=409, message=f"列编码 {new_code} 在该段内已存在"
            )
    # 同分组内显示名唯一：只在名称/分组/取值真的变了或停用列重新启用时查；
    # 前端保存每次都重传名称/分组，按「字段是否在请求里」查会拦住存量重名列
    # 改其它属性。多值字段整组成员共用名称，按一个字段比。
    effective_name = data.get("name_cn", row.name_cn)
    effective_group = data.get("group_name", row.group_name)
    current_labels = [member.series_label for member in members if member.series_label]
    effective_labels: list[str]
    if desired is not None:
        effective_labels = (
            [spec.label for spec in desired] if len(desired) > 1 else []
        )
    else:
        effective_labels = current_labels
    current_keys = {
        _field_display_key(member.name_cn, member.series_label) for member in members
    }
    new_keys = (
        {_field_display_key(effective_name, label) for label in effective_labels}
        if effective_labels
        else {_field_display_key(effective_name, None)}
    )
    changed = (
        new_keys != current_keys
        or _normalize_field_text(effective_group)
        != _normalize_field_text(row.group_name)
    )
    reactivating = data.get("is_active") is True and not row.is_active
    if changed or reactivating:
        await _ensure_field_name_unique(
            db,
            row.section_id,
            name_cn=effective_name,
            group_name=effective_group,
            series_labels=effective_labels,
            exclude_ids={member.id for member in members},
        )
    new_sort = data.get("sort_order")
    if new_sort is not None and (
        desired is not None or row.series_group_id is not None
    ):
        raise AppException(
            status_code=422,
            message="多值字段请用列表上移/下移调整整段顺序，不要单独改列顺序。",
        )
    if new_sort is not None:
        await _ensure_sort_order_outside_group(
            db, row.section_id, new_sort, exclude_id=row.id
        )

    new_type = data.get("value_type", row.value_type)
    if new_type != row.value_type:
        await _ensure_type_change_allowed(db, members, new_type)
    if desired is not None:
        if new_type != AprValueType.NUMBER.value:
            raise AppException(status_code=422, message="只有数值列支持多值。")

    # 警戒/行动限只属于「关键工艺参数 × 数值列」：不符合时把本次带入的值和
    # 库里的旧值一起清掉，再做配对校验——否则悬空旧值会把一次合法的改类别
    # 请求拦成 422。
    if not _cpp_limits_allowed(data.get("category", row.category), new_type):
        _clear_cpp_limits(data, current=row)

    # PATCH 只带单边限度时 schema 层校验不到，合并现值后兜底一次，
    # 避免落库时撞 CheckConstraint 变 500。
    _validate_limit_pairs(
        spec_min=data.get("spec_min", row.spec_min),
        spec_max=data.get("spec_max", row.spec_max),
        oot_min=data.get("oot_min", row.oot_min),
        oot_max=data.get("oot_max", row.oot_max),
        warn_min=data.get("warn_min", row.warn_min),
        warn_max=data.get("warn_max", row.warn_max),
        action_min=data.get("action_min", row.action_min),
        action_max=data.get("action_max", row.action_max),
    )

    if desired is None:
        config = _shared_config(row, data)
        for member in members:
            _apply_shared(member, config, actor)
        if new_code and new_code != row.code:
            row.code = new_code
        if new_sort is not None:
            row.sort_order = new_sort
        await db.flush()
        return _item_dict(row)

    response = await _reconcile_series(
        db,
        row=row,
        members=members,
        desired=desired,
        data=data,
        new_code=new_code,
        actor=actor,
    )
    return _item_dict(response)


async def _reconcile_series(
    db: AsyncSession,
    *,
    row: AprItem,
    members: list[AprItem],
    desired: list[Any],
    data: dict[str, Any],
    new_code: str | None,
    actor: uuid.UUID | None,
) -> AprItem:
    """按 PATCH.series 完整期望列表对账一个多值字段。

    带 id 的成员保留并改名，不带 id 的新增，未出现的删除；删除前先整单
    校验「有值则拒绝」，避免删到一半才 422。成员数不足 2 时退化为单值列。
    """
    current_by_id = {member.id: member for member in members}
    desired_ids = [spec.id for spec in desired if spec.id is not None]
    for member_id in desired_ids:
        if member_id not in current_by_id:
            raise AppException(
                status_code=422,
                message="series 里包含不属于该多值字段的取值 id。",
            )
    kept_ids = set(desired_ids)
    if new_code and row.id not in kept_ids:
        raise AppException(
            status_code=422,
            message="不能删除当前列的同时修改列编码。",
        )
    if len(desired) == 1 and desired[0].id is None:
        raise AppException(
            status_code=422,
            message="多值字段至少需要 2 个取值；单值请保留原列。",
        )
    removed = [member for member in members if member.id not in kept_ids]
    for member in removed:
        if await repo.count_values_of_item(db, member.id) > 0:
            label = member.series_label or member.name_cn
            raise AppException(
                status_code=422,
                message=(
                    f"取值「{label}」已录入数据，不能删除；"
                    "请先清空该取值的数据。"
                ),
            )

    # 先取当前整段顺序，避免后面新增成员 autoflush 后又出现在查询结果里。
    current_items = await repo.list_items(db, row.section_id)
    group_ids = {member.id for member in members}
    position = next(
        (
            index
            for index, item in enumerate(current_items)
            if item.id in group_ids
        ),
        len(current_items),
    )

    group_id = row.series_group_id or uuid.uuid4()
    single = len(desired) == 1
    config = _shared_config(row, data)
    config["quick_values"] = list(config["quick_values"] or [])
    used_codes = await repo.list_item_codes(db, row.section_id)
    # 取值名改走两段式：唯一索引 uq_qa_apr_items_series_label 是语句级校验，
    # 一次请求里把「最低/最高」对调时，第一条 UPDATE 就会撞上另一行当前的名字。
    # 先把要改名的成员腾成临时唯一值并 flush，再在下面写最终名字。
    renaming = [
        current_by_id[spec.id]
        for spec in desired
        if spec.id is not None and current_by_id[spec.id].series_label != spec.label
    ]
    for member in renaming:
        # 单值列转多值时原列还没入组：先入组再写临时取值名，否则这一条 UPDATE
        # 是「有取值名无分组」，会撞 ck_qa_apr_items_series_pair。
        if member.series_group_id is None:
            member.series_group_id = group_id
        member.series_label = f"~{uuid.uuid4().hex[:12]}"
    if renaming:
        await db.flush()
    desired_members: list[AprItem] = []
    for spec in desired:
        if spec.id is not None:
            member = current_by_id[spec.id]
            _apply_shared(member, config, actor)
            member.series_group_id = None if single else group_id
            member.series_label = None if single else spec.label
            if member.id == row.id and new_code:
                member.code = new_code
                used_codes.add(new_code)
            desired_members.append(member)
            continue
        code = await _generate_item_code(db, row.section_id)
        while code in used_codes:
            code = await _generate_item_code(db, row.section_id)
        used_codes.add(code)
        member = AprItem(
            section_id=row.section_id,
            code=code,
            series_group_id=group_id,
            series_label=spec.label,
            sort_order=0,
            **config,
            created_by=actor,
            updated_by=actor,
        )
        db.add(member)
        desired_members.append(member)

    for member in removed:
        member.is_deleted = True
        member.updated_by = actor

    remaining = [
        item
        for item in current_items
        if item.id not in group_ids
        and item.id not in {member.id for member in desired_members}
    ]
    ordered = remaining[:position] + desired_members + remaining[position:]
    for index, item in enumerate(ordered, start=1):
        sort_order = index * 10
        if item.sort_order == sort_order:
            continue  # 顺序没变就别碰审计字段，否则改一个字段会把整段都标成本人修改
        item.sort_order = sort_order
        item.updated_by = actor
    await db.flush()
    return desired_members[0]


async def delete_item(
    db: AsyncSession, item_id: uuid.UUID, user: User | None
) -> dict[str, Any]:
    """整组删除：任一成员有历史值则整组停用，否则整组软删。"""
    row = await _get_item_or_404(db, item_id)
    members = await _group_members(db, row)
    has_values = (
        await repo.count_values_of_items(db, [member.id for member in members])
        > 0
    )
    for member in members:
        if has_values:
            member.is_active = False
        else:
            member.is_deleted = True
        member.updated_by = _actor_id(user)
    await db.flush()
    return _item_dict(row)


async def copy_template(
    db: AsyncSession,
    product_id: uuid.UUID,
    source_product_id: uuid.UUID,
    user: User | None,
) -> dict[str, Any]:
    """把源产品的段+列定义整树复制到目标产品（同产品线快速建模板）。"""
    await _get_product_or_404(db, product_id)
    if product_id == source_product_id:
        raise AppException(status_code=422, message="源产品与目标产品不能相同")
    if await repo.count_sections_of_product(db, product_id) > 0:
        raise AppException(
            status_code=409, message="目标产品已有模板段，不能覆盖式复制。"
        )
    source = await _get_product_or_404(db, source_product_id)
    source_sections = await repo.list_sections(db, source_product_id)
    if not source_sections:
        raise AppException(
            status_code=422, message=f"源产品 {source.name} 没有可复制的模板段。"
        )
    actor = _actor_id(user)
    copied_sections = 0
    copied_items = 0
    for s in source_sections:
        new_section = _clone_section_row(s, product_id=product_id, sort_order=s.sort_order, actor_id=actor)
        db.add(new_section)
        await db.flush()
        copied_sections += 1
        group_id_map: dict[uuid.UUID, uuid.UUID] = {}
        for i in await repo.list_items(db, s.id):
            db.add(
                _clone_item_row(
                    i,
                    section_id=new_section.id,
                    actor_id=actor,
                    group_id_map=group_id_map,
                )
            )
            copied_items += 1
    await db.flush()
    return {
        "product_id": str(product_id),
        "source_product_id": str(source_product_id),
        "sections": copied_sections,
        "items": copied_items,
    }


async def copy_section(
    db: AsyncSession,
    section_id: uuid.UUID,
    payload: AprSectionCopyIn,
    user: User | None,
) -> dict[str, Any]:
    """把源段复制为目标产品下的新段：建段+建列一个请求一个事务原子完成
    （替代前端「建段→批量建列→失败手动回滚」的两步写）。

    只复制启用的列定义（停用列跳过并在响应里透明报告），code/排序沿用源列。
    """
    source = await _get_section_or_404(db, section_id)
    await _get_product_or_404(db, payload.product_id)
    await _ensure_section_name_unique(db, payload.product_id, payload.name)
    actor = _actor_id(user)
    # 段排到目标产品段尾
    target_sections = await repo.list_sections(db, payload.product_id)
    next_sort_order = (
        max((s.sort_order for s in target_sections), default=0) + 10
    )
    new_section = _clone_section_row(
        source,
        product_id=payload.product_id,
        sort_order=next_sort_order,
        actor_id=actor,
    )
    new_section.name = payload.name
    try:
        # 预检后并发仍可能撞 uq_qa_apr_sections_product_name，转 409。
        async with db.begin_nested():
            db.add(new_section)
            await db.flush()
    except IntegrityError as exc:
        raise AppException(
            status_code=409,
            message=_section_conflict_message(exc, name=payload.name),
        ) from None
    source_items = await repo.list_items(db, section_id)
    items_to_copy = [i for i in source_items if i.is_active]
    group_id_map: dict[uuid.UUID, uuid.UUID] = {}
    for i in items_to_copy:
        db.add(
            _clone_item_row(
                i,
                section_id=new_section.id,
                actor_id=actor,
                group_id_map=group_id_map,
            )
        )
    await db.flush()
    return {
        "section": _section_dict(new_section),
        "items": len(items_to_copy),
        "skipped": len(source_items) - len(items_to_copy),
    }


async def reorder_items(
    db: AsyncSession,
    section_id: uuid.UUID,
    payload: AprItemsOrderIn,
    user: User | None,
) -> list[dict[str, Any]]:
    """整段列重排：按数组顺序重赋 sort_order=(位置+1)*10，单次写原子生效
    （替代逐列 PATCH——中途失败会乱序且无原子性）。

    请求必须恰好覆盖该段全部未删除列（含停用列），少列/多列/重复都 422，
    避免半重排状态。
    """
    await _get_section_or_404(db, section_id)
    items = await repo.list_items(db, section_id)
    existing_ids = {i.id for i in items}
    if len(set(payload.item_ids)) != len(payload.item_ids):
        raise AppException(status_code=422, message="列 id 列表里有重复项。")
    if any(i not in existing_ids for i in payload.item_ids):
        raise AppException(
            status_code=422,
            message="存在不属于该段（或已删除）的列定义。",
        )
    missing = existing_ids - set(payload.item_ids)
    if missing:
        raise AppException(
            status_code=422,
            message=(
                f"必须携带该段全部 {len(existing_ids)} 个列定义"
                f"（含停用列），当前只有 {len(payload.item_ids)} 个。"
            ),
        )
    by_id = {i.id: i for i in items}
    # 多值字段的成员必须作为一个连续块移动，否则前端按相邻成员分组会拆散。
    group_positions: dict[uuid.UUID, list[int]] = {}
    for position, item_id in enumerate(payload.item_ids):
        group_id = by_id[item_id].series_group_id
        if group_id is not None:
            group_positions.setdefault(group_id, []).append(position)
    for positions in group_positions.values():
        if positions != list(range(positions[0], positions[0] + len(positions))):
            raise AppException(
                status_code=422,
                message="同一多值字段的取值列必须相邻；请整体上移/下移该字段。",
            )
    for position, item_id in enumerate(payload.item_ids):
        row = by_id[item_id]
        row.sort_order = (position + 1) * 10
        row.updated_by = _actor_id(user)
    await db.flush()
    return [_item_dict(by_id[item_id]) for item_id in payload.item_ids]
