"""SOP 目录（重制）：岗位管理目录、SOP 主数据的查询与手工维护。

- 岗位管理目录：培训管理员按部门维护岗位，给岗位增删要培训的文件。文件只能从 SOP 主数据里挑，
  不能在岗位上新建或改写；
- SOP 主数据：一个编号一行，只由上传目录文件写入，页面上不提供删除——想让一份文件从目录里消失，
  走过时文件库。

过时文件库、导入分别在 sop_directory_obsolete.py / sop_directory_import.py。
数据范围：范围受限的用户只能看到、操作授权部门下的岗位和文件。
"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import SopDocument, SopPosition, SopPositionItem
from app.modules.hr.schemas.sop_directory import (
    SopPositionCreate,
    SopPositionItemsAdd,
    SopPositionRename,
)
from app.modules.hr.service.sop_directory_parser import normalize_directory_name
from app.modules.hr.service.training_department_order import (
    sort_by_training_department,
    sort_training_departments,
)
from app.platform.audit.service import record_audit_log
from app.shared.sql import escape_like

SOURCE_UPLOAD = "upload"
SOURCE_MANUAL = "manual"
NO_SUBJECT_LABEL = "未分对象"
MANUAL_LABEL = "手工添加"
RESOURCE_TYPE = "hr_sop_directory"


# ── 数据范围 ──


def visible_departments(hr_scope: HrAccessContext) -> frozenset[str] | None:
    """受限用户能看到的部门；None 表示不受限。"""
    if hr_scope.is_unrestricted:
        return None
    return frozenset(hr_scope.scoped_departments or ())


def keyword_filter(keyword: str | None, *columns: Any) -> list[Any]:
    """关键词按字面量匹配（转义 % 和 _），任一列命中即可。"""
    if not (keyword and keyword.strip()):
        return []
    pattern = f"%{escape_like(keyword.strip())}%"
    return [or_(*[column.ilike(pattern, escape="\\") for column in columns])]


async def document_scope_conditions(
    session: AsyncSession, hr_scope: HrAccessContext
) -> list[Any]:
    """受限用户看得到、引用得到的文件：授权部门的，加上挂在这几个部门的岗位下的（含已移除的关联）。

    同一份文件常出现在几个部门的目录里（QC 的检验规程也列在生产部门的目录中），主数据归第一个
    上传它的部门。只按主数据的部门卡的话，培训管理员把这类文件从岗位上移除后就再也加不回来。
    """
    scoped = visible_departments(hr_scope)
    if scoped is None:
        return []
    linked = (
        select(SopPositionItem.sop_document_id)
        .join(SopPosition, SopPosition.id == SopPositionItem.position_id)
        .where(SopPosition.department.in_(scoped), SopPosition.is_deleted.is_(False))
    )
    return [or_(SopDocument.department.in_(scoped), SopDocument.id.in_(linked))]


# ── 部门 ──


async def list_sop_directory_departments(
    session: AsyncSession, hr_scope: HrAccessContext
) -> list[str]:
    """目录里出现过的部门（岗位 ∪ 文件），按培训系统的部门顺序排。"""
    scoped = visible_departments(hr_scope)
    names: set[str] = set()
    for model, column in (
        (SopPosition, SopPosition.department),
        (SopDocument, SopDocument.department),
    ):
        stmt = (
            select(column)
            .where(model.is_deleted.is_(False), column.isnot(None))
            .distinct()
        )
        if scoped is not None:
            stmt = stmt.where(column.in_(scoped))
        names.update(row[0] for row in (await session.execute(stmt)).all())
    return sort_training_departments(names)


# ── 岗位 ──


def _position_dict(
    row: SopPosition, item_count: int = 0, group_count: int = 0
) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "department": row.department,
        "name": row.name,
        "item_count": item_count,
        "group_count": group_count,
    }


def group_label(subject: str | None, variant: str | None, source: str) -> str:
    """岗位下一组文件的名字：对象（后缀）；没写对象时按来源区分。"""
    if subject:
        return f"{subject}（{variant}）" if variant else subject
    return MANUAL_LABEL if source == SOURCE_MANUAL else NO_SUBJECT_LABEL


# 一条关联所属的分组：「对象, 后缀, 没对象时的来源」
GroupKey = tuple[str | None, str | None, str]


def group_key(item: SopPositionItem) -> GroupKey:
    """有适用对象时只看「对象 + 后缀」（手工加的并进同一组）；没对象时按来源区分——
    上传带入的叫「未分对象」，手工添加的叫「手工添加」。"""
    return (item.subject, item.variant, item.source if not item.subject else "")


async def _group_counts(
    session: AsyncSession, position_ids: Sequence[UUID]
) -> dict[UUID, tuple[int, int]]:
    """每个岗位下的文件数、分组数（分组口径见 group_key）。"""
    if not position_ids:
        return {}
    rows = await session.execute(
        select(
            SopPositionItem.position_id,
            SopPositionItem.subject,
            SopPositionItem.variant,
            SopPositionItem.source,
        )
        .where(
            SopPositionItem.position_id.in_(position_ids),
            SopPositionItem.is_deleted.is_(False),
        )
        .order_by(SopPositionItem.id)
    )
    counts: dict[UUID, list[Any]] = {}
    for position_id, subject, variant, source in rows.all():
        entry = counts.setdefault(position_id, [0, set()])
        entry[0] += 1
        entry[1].add((subject, variant, source if not subject else ""))
    return {pid: (entry[0], len(entry[1])) for pid, entry in counts.items()}


async def list_sop_positions(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    department: str | None = None,
    keyword: str | None = None,
) -> list[dict[str, Any]]:
    """岗位列表（带文件数、分组数）。全部部门视图下先按培训系统的部门顺序、部门内再按岗位先后。"""
    stmt = select(SopPosition).where(SopPosition.is_deleted.is_(False))
    scoped = visible_departments(hr_scope)
    if scoped is not None:
        stmt = stmt.where(SopPosition.department.in_(scoped))
    if department:
        stmt = stmt.where(SopPosition.department == department)
    for condition in keyword_filter(keyword, SopPosition.name):
        stmt = stmt.where(condition)
    rows = list(
        (
            await session.execute(
                stmt.order_by(SopPosition.sort_order, SopPosition.name, SopPosition.id)
            )
        )
        .scalars()
        .all()
    )
    if not department:
        # 稳定排序：部门内保持上面查出来的岗位先后
        rows = sort_by_training_department(rows, key=lambda row: row.department)
    counts = await _group_counts(session, [row.id for row in rows])
    return [_position_dict(row, *counts.get(row.id, (0, 0))) for row in rows]


async def _get_position(session: AsyncSession, position_id: UUID) -> SopPosition:
    row = (
        await session.execute(
            select(SopPosition).where(
                SopPosition.id == position_id, SopPosition.is_deleted.is_(False)
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, "岗位不存在或已删除")
    return row


async def _ensure_unique_name(
    session: AsyncSession, department: str, name: str, exclude: UUID | None = None
) -> None:
    stmt = select(SopPosition.id).where(
        SopPosition.department == department,
        SopPosition.name == name,
        SopPosition.is_deleted.is_(False),
    )
    if exclude is not None:
        stmt = stmt.where(SopPosition.id != exclude)
    if (await session.execute(stmt.limit(1))).first() is not None:
        raise HTTPException(409, f"「{department}」下已经有名为「{name}」的岗位")


async def create_sop_position(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    payload: SopPositionCreate,
) -> dict[str, Any]:
    """新增一个空岗位；之后再把文件加进来。"""
    department, name = (
        payload.department.strip(),
        normalize_directory_name(payload.name),
    )
    if not name:
        raise HTTPException(400, "岗位名称不能为空")
    hr_scope.ensure_dept_writable([department])
    await _ensure_unique_name(session, department, name)
    last = (
        await session.execute(
            select(func.max(SopPosition.sort_order)).where(
                SopPosition.department == department
            )
        )
    ).scalar()
    position = SopPosition(
        department=department,
        name=name,
        sort_order=(last or 0) + 10,
        created_by=hr_scope.user.id,
    )
    session.add(position)
    await session.flush()
    return _position_dict(position)


async def rename_sop_position(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    position_id: UUID,
    payload: SopPositionRename,
) -> dict[str, Any]:
    """岗位改名（文件关联不变）。"""
    name = normalize_directory_name(payload.name)
    if not name:
        raise HTTPException(400, "岗位名称不能为空")
    position = await _get_position(session, position_id)
    hr_scope.ensure_dept_writable([position.department])
    await _ensure_unique_name(session, position.department, name, exclude=position.id)
    position.name = name
    await session.flush()
    # UPDATE 后 updated_at 不回填到内存对象，按规矩重新查一次再返回
    row = await _get_position(session, position_id)
    counts = await _group_counts(session, [row.id])
    return _position_dict(row, *counts.get(row.id, (0, 0)))


async def delete_sop_position(
    session: AsyncSession, hr_scope: HrAccessContext, position_id: UUID
) -> dict[str, Any]:
    """删除岗位：连同它下面的文件关联一起软删。SOP 主数据不受影响。"""
    position = await _get_position(session, position_id)
    hr_scope.ensure_dept_writable([position.department])
    counts = await _group_counts(session, [position.id])
    await session.execute(
        update(SopPositionItem)
        .where(
            SopPositionItem.position_id == position.id,
            SopPositionItem.is_deleted.is_(False),
        )
        .values(is_deleted=True, removed_reason=None)
    )
    position.is_deleted = True
    await session.flush()
    summary = {
        "id": str(position.id),
        "department": position.department,
        "name": position.name,
        "removed_items": counts.get(position.id, (0, 0))[0],
    }
    await record_audit_log(
        session,
        action="hr.sop_directory.position.delete",
        user=hr_scope.user,
        resource_type=RESOURCE_TYPE,
        extra=summary,
    )
    return summary


# ── 岗位下的文件 ──


def _item_dict(item: SopPositionItem, document: SopDocument) -> dict[str, Any]:
    return {
        "id": str(item.id),
        "subject": item.subject,
        "variant": item.variant,
        "source": item.source,
        "sort_order": item.sort_order,
        "sop_document_id": str(document.id),
        "sop_number": document.sop_number,
        "file_name": document.file_name,
        "file_name_en": document.file_name_en,
        "file_type": document.file_type,
        "version": document.version,
        "effective_date": document.effective_date.isoformat()
        if document.effective_date
        else None,
    }


async def _load_items(
    session: AsyncSession,
    position_id: UUID,
    *,
    only_active: bool = True,
) -> list[tuple[SopPositionItem, SopDocument]]:
    """岗位下的文件关联（连同文件主数据）：先按分组的先后，再按组内顺序。"""
    stmt = (
        select(SopPositionItem, SopDocument)
        .join(SopDocument, SopDocument.id == SopPositionItem.sop_document_id)
        .where(SopPositionItem.position_id == position_id)
    )
    if only_active:
        stmt = stmt.where(
            SopPositionItem.is_deleted.is_(False), SopDocument.is_deleted.is_(False)
        )
    # 排序都落在存下来的序号上：同一事务写入的行 created_at 相同、id 是随机的，靠它们排不出稳定顺序
    stmt = stmt.order_by(
        SopPositionItem.group_order,
        SopPositionItem.sort_order,
        SopPositionItem.created_at,
        SopPositionItem.id,
    )
    return [(row[0], row[1]) for row in (await session.execute(stmt)).all()]


def _build_groups(
    rows: Sequence[tuple[SopPositionItem, SopDocument]],
) -> list[dict[str, Any]]:
    """按分组（group_key）归拢，保持先后顺序。"""
    groups: dict[GroupKey, dict[str, Any]] = {}
    for item, document in rows:
        key = group_key(item)
        group = groups.get(key)
        if group is None:
            group = {
                "subject": item.subject,
                "variant": item.variant,
                "source": item.source,
                "label": group_label(item.subject, item.variant, item.source),
                "items": [],
            }
            groups[key] = group
        # 同一组里既有上传带入的、又有手工加的，算上传组
        if item.source == SOURCE_UPLOAD:
            group["source"] = SOURCE_UPLOAD
        group["items"].append(_item_dict(item, document))
    return list(groups.values())


async def get_sop_position_detail(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    position_id: UUID,
) -> dict[str, Any]:
    """岗位详情：岗位本身 + 分好组的文件。"""
    position = await _get_position(session, position_id)
    hr_scope.ensure_can_access_department(position.department)
    rows = await _load_items(session, position.id)
    return {
        "position": _position_dict(position, len(rows), len(_build_groups(rows))),
        "groups": _build_groups(rows),
    }


async def add_sop_position_items(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    position_id: UUID,
    payload: SopPositionItemsAdd,
) -> dict[str, Any]:
    """把 SOP 目录里已有的文件加到岗位上。已在岗位下（同一组）的不重复加。

    加进已有的分组就排在那组的最后；是一个新的适用对象（或没写对象的手工组），就在岗位下新开一组、排在最后。
    """
    position = await _get_position(session, position_id)
    hr_scope.ensure_dept_writable([position.department])
    subject = (payload.subject or "").strip() or None
    variant = (payload.variant or "").strip() or None
    target_key = (subject, variant, SOURCE_MANUAL if not subject else "")

    wanted = list(dict.fromkeys(payload.sop_document_ids))
    documents = (
        (
            await session.execute(
                select(SopDocument).where(
                    SopDocument.id.in_(wanted), SopDocument.is_deleted.is_(False)
                )
            )
        )
        .scalars()
        .all()
    )
    found = {str(row.id): row for row in documents}
    missing = [str(doc_id) for doc_id in wanted if str(doc_id) not in found]
    if missing:
        raise HTTPException(
            400,
            f"有 {len(missing)} 份文件不在 SOP 目录里（已剔除或不存在），请刷新后重试",
        )
    # 受限用户只能引用自己看得到的文件（页面上的可选项也是这个口径）
    if visible_departments(hr_scope) is not None:
        visible_query = await session.execute(
            select(SopDocument.id).where(
                SopDocument.id.in_(wanted),
                *(await document_scope_conditions(session, hr_scope)),
            )
        )
        visible_ids = {row[0] for row in visible_query.all()}
        if any(row.id not in visible_ids for row in documents):
            raise HTTPException(
                403,
                "数据范围限制：所选文件属于其它部门、也没在本部门的岗位下使用，无权引用",
            )

    history = await _load_items(session, position.id, only_active=False)
    active_keys = {
        (item.sop_document_id, item.subject, item.variant)
        for item, _ in history
        if not item.is_deleted
    }
    # 之前手工移除过的同一组关联：恢复原行，不反复堆软删行
    removed = {
        (item.sop_document_id, group_key(item)): item
        for item, _ in history
        if item.is_deleted
    }
    # 分组排序：加进已有的组沿用它的序号，新组排在这个岗位的最后
    group_order = next(
        (item.group_order for item, _ in history if group_key(item) == target_key),
        max((item.group_order for item, _ in history), default=-1) + 1,
    )
    base_order = max(
        (item.sort_order for item, _ in history if group_key(item) == target_key),
        default=-1,
    )
    added = existed = 0
    for document in documents:
        key = (document.id, subject, variant)
        if key in active_keys:
            existed += 1
            continue
        revived = removed.get((document.id, target_key))
        if revived is not None:
            # 人工加回来的，从此按手工添加对待：之后的重新上传不拿它比对
            revived.is_deleted = False
            revived.removed_reason = None
            revived.source = SOURCE_MANUAL
            revived.group_order = group_order
        else:
            base_order += 1
            revived = SopPositionItem(
                position_id=position.id,
                sop_document_id=document.id,
                subject=subject,
                variant=variant,
                source=SOURCE_MANUAL,
                group_order=group_order,
                sort_order=base_order,
                created_by=hr_scope.user.id,
            )
            session.add(revived)
        added += 1
    await session.flush()
    rows = await _load_items(session, position.id)
    return {
        "added": added,
        "existed": existed,
        "detail": {
            "position": _position_dict(position, len(rows), len(_build_groups(rows))),
            "groups": _build_groups(rows),
        },
    }


async def remove_sop_position_item(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    position_id: UUID,
    item_id: UUID,
) -> dict[str, Any]:
    """从岗位上移除一份文件。只解除关联，SOP 主数据里还在，别的岗位照常引用。"""
    position = await _get_position(session, position_id)
    hr_scope.ensure_dept_writable([position.department])
    item = (
        await session.execute(
            select(SopPositionItem).where(
                SopPositionItem.id == item_id,
                SopPositionItem.position_id == position.id,
                SopPositionItem.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    if item is None:
        raise HTTPException(404, "这条文件关联不存在或已移除")
    document = (
        await session.execute(
            select(SopDocument.sop_number, SopDocument.file_name).where(
                SopDocument.id == item.sop_document_id
            )
        )
    ).first()
    item.is_deleted = True
    item.removed_reason = None
    await session.flush()
    return {
        "id": str(item_id),
        "sop_number": document[0] if document else "",
        "file_name": document[1] if document else "",
    }


# ── SOP 主数据 ──


async def list_sop_documents(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    *,
    department: str | None = None,
    file_type: str | None = None,
    keyword: str | None = None,
    linked: bool | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    """SOP 主数据分页列表，带每个编号被多少个岗位引用。

    linked：True 只看已关联岗位的，False 只看还没关联任何岗位的，None 不限。
    """
    active_items = (
        select(SopPositionItem.sop_document_id, func.count().label("n"))
        .where(SopPositionItem.is_deleted.is_(False))
        .group_by(SopPositionItem.sop_document_id)
        .subquery()
    )
    count_column = func.coalesce(active_items.c.n, 0)
    conditions: list[Any] = [SopDocument.is_deleted.is_(False)]
    conditions.extend(await document_scope_conditions(session, hr_scope))
    if department:
        conditions.append(SopDocument.department == department)
    if file_type:
        conditions.append(SopDocument.file_type == file_type)
    if linked is True:
        conditions.append(count_column > 0)
    elif linked is False:
        conditions.append(count_column == 0)
    conditions.extend(
        keyword_filter(
            keyword,
            SopDocument.sop_number,
            SopDocument.file_name,
            SopDocument.file_name_en,
        )
    )

    base = (
        select(SopDocument, count_column.label("n"))
        .outerjoin(active_items, active_items.c.sop_document_id == SopDocument.id)
        .where(*conditions)
    )
    total = (
        await session.execute(select(func.count()).select_from(base.subquery()))
    ).scalar() or 0
    # 排序落到唯一键上：编号并列（理论上没有）时分页才不会重行、漏行
    page_rows = (
        await session.execute(
            base.order_by(SopDocument.sop_number, SopDocument.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    result: list[dict[str, Any]] = []
    for document, linked_count in page_rows:
        result.append(
            {
                "id": str(document.id),
                "sop_number": document.sop_number,
                "file_name": document.file_name,
                "file_name_en": document.file_name_en,
                "file_type": document.file_type,
                "department": document.department,
                "version": document.version,
                "effective_date": document.effective_date.isoformat()
                if document.effective_date
                else None,
                "position_count": int(linked_count or 0),
            }
        )
    return result, total
