"""PQR 模板配置域：产品 / 段 / 列定义（含批量粘贴）/ 跨产品模板复制。"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.qa.models import AprItem, AprProduct, AprSection, AprValueType
from app.modules.qa.repository import apr as repo
from app.modules.qa.schemas.apr import (
    AprItemBase,
    AprItemCreate,
    AprItemsBulkCreate,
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
    _get_item_or_404,
    _get_product_or_404,
    _get_section_or_404,
    _item_dict,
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
) -> None:
    """标准/预警区间下限不得大于上限（与 DB CheckConstraint 同口径）。"""
    if spec_min is not None and spec_max is not None and spec_min > spec_max:
        raise AppException(
            status_code=422, message="标准下限 spec_min 不能大于标准上限 spec_max。"
        )
    if oot_min is not None and oot_max is not None and oot_min > oot_max:
        raise AppException(
            status_code=422, message="预警下限 oot_min 不能大于预警上限 oot_max。"
        )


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
) -> AprItem:
    """列定义字段克隆（is_active 等标记随源列，code 沿用——唯一作用域是段）。"""
    return AprItem(
        section_id=section_id,
        code=source.code,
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


def _item_columns(payload: AprItemBase, code: str, sort_order: int) -> dict[str, Any]:
    """把列定义入参摊平成 AprItem 字段（不含段与审计字段）。"""
    return {
        "code": code,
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
        "nd_policy": payload.nd_policy.value,
        "quick_values": list(payload.quick_values or []),
        "stat_precision": payload.stat_precision,
        "trend_enabled": payload.trend_enabled,
        "required": payload.required,
        "sort_order": sort_order,
        "remark": payload.remark,
    }


async def create_item(
    db: AsyncSession, payload: AprItemCreate, user: User | None
) -> dict[str, Any]:
    await _get_section_or_404(db, payload.section_id)
    code = payload.code
    if code:
        if await repo.find_item_by_code(db, payload.section_id, code) is not None:
            raise AppException(status_code=409, message=f"列编码 {code} 在该段内已存在")
    else:
        code = await _generate_item_code(db, payload.section_id)
    # 未显式给顺序时追加到段尾，避免新建列全部挤在 sort_order=0/10
    sort_order = (
        payload.sort_order
        if payload.sort_order is not None
        else await repo.max_sort_order(db, payload.section_id) + 10
    )
    row = AprItem(
        section_id=payload.section_id,
        **_item_columns(payload, code, sort_order),
        created_by=_actor_id(user),
        updated_by=_actor_id(user),
    )
    db.add(row)
    await db.flush()
    return _item_dict(row)


async def bulk_create_items(
    db: AsyncSession,
    section_id: uuid.UUID,
    payload: AprItemsBulkCreate,
    user: User | None,
) -> dict[str, Any]:
    """从 Excel 粘贴的列定义一次性建好：段内编码查重、顺序依次追加到段尾。

    任何一行的编码重复都会整体拒绝（不半截成功），便于用户改完再提交。
    """
    await _get_section_or_404(db, section_id)
    taken = await repo.list_item_codes(db, section_id)
    sort_order = await repo.max_sort_order(db, section_id)

    seen: set[str] = set()
    for index, draft in enumerate(payload.items, start=1):
        code = draft.code
        if not code:
            continue
        if code in taken or code in seen:
            raise AppException(
                status_code=409,
                message=f"第 {index} 行（{draft.name_cn}）列编码 {code} 在该段内已存在",
            )
        seen.add(code)

    rows: list[AprItem] = []
    for draft in payload.items:
        code = draft.code or await _generate_item_code(db, section_id)
        while code in taken:
            code = await _generate_item_code(db, section_id)
        taken.add(code)
        sort_order += 10
        row = AprItem(
            section_id=section_id,
            **_item_columns(draft, code, sort_order),
            created_by=_actor_id(user),
            updated_by=_actor_id(user),
        )
        db.add(row)
        rows.append(row)

    await db.flush()
    return {
        "section_id": str(section_id),
        "count": len(rows),
        "items": [_item_dict(row) for row in rows],
    }


async def update_item(
    db: AsyncSession,
    item_id: uuid.UUID,
    payload: AprItemUpdate,
    user: User | None,
) -> dict[str, Any]:
    row = await _get_item_or_404(db, item_id)
    data = payload.model_dump(exclude_unset=True)
    if "code" in data and data["code"] and data["code"] != row.code:
        existing = await repo.find_item_by_code(db, row.section_id, data["code"])
        if existing is not None and existing.id != row.id:
            raise AppException(
                status_code=409, message=f"列编码 {data['code']} 在该段内已存在"
            )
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
    # 值类型换向会改变既有值的解释口径：数值列改文字列会让历史数值失去
    # 标准限判定；文字列改数值列会把旧文字值按「未检出」计入统计（zero
    # 口径记 0）。两个方向都在有值时拒绝，引导新建列定义。
    new_type = data.get("value_type")
    if new_type is not None and new_type != row.value_type:
        if (
            new_type == AprValueType.TEXT.value
            and await repo.has_numeric_values(db, item_id)
        ):
            raise AppException(
                status_code=422,
                message="该项已录入数值，不能改为文字型；请新建列定义。",
            )
        if (
            new_type == AprValueType.NUMBER.value
            and await repo.has_text_values(db, item_id)
        ):
            raise AppException(
                status_code=422,
                message=(
                    "该项已录入文字值，不能改为数值型"
                    "（旧文字值会被按未检出计入统计）；请新建列定义。"
                ),
            )
    # PATCH 只带单边限度时 schema 层校验不到，合并现值后兜底一次，
    # 避免落库时撞 CheckConstraint 变 500。
    _validate_limit_pairs(
        spec_min=data.get("spec_min", row.spec_min),
        spec_max=data.get("spec_max", row.spec_max),
        oot_min=data.get("oot_min", row.oot_min),
        oot_max=data.get("oot_max", row.oot_max),
    )
    for field, value in data.items():
        setattr(row, field, value)
    row.updated_by = _actor_id(user)
    await db.flush()
    return _item_dict(row)


async def delete_item(
    db: AsyncSession, item_id: uuid.UUID, user: User | None
) -> dict[str, Any]:
    """有历史值时转为停用（保历史可解释），无值时软删。

    已锁定年度的历史展示由锁定快照负责，这里的停用/删除只影响后续年度的
    录入与实时视图，不会改变定稿年度的样子。
    """
    row = await _get_item_or_404(db, item_id)
    if await repo.count_values_of_item(db, item_id) > 0:
        row.is_active = False
        row.updated_by = _actor_id(user)
        await db.flush()
        return _item_dict(row)
    row.is_deleted = True
    row.updated_by = _actor_id(user)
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
        for i in await repo.list_items(db, s.id):
            db.add(_clone_item_row(i, section_id=new_section.id, actor_id=actor))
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
    for i in items_to_copy:
        db.add(_clone_item_row(i, section_id=new_section.id, actor_id=actor))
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
    for position, item_id in enumerate(payload.item_ids):
        row = by_id[item_id]
        row.sort_order = (position + 1) * 10
        row.updated_by = _actor_id(user)
    await db.flush()
    return [_item_dict(by_id[item_id]) for item_id in payload.item_ids]
