"""SOP 目录（重制）：文件板块、岗位目录、SOP 主数据的查询与手工维护。

- 文件板块：QA 文件目录的收纳单位（管理制度、物料检验…），上传目录文件自动建，SOP 文件管理员
  可以改名 / 删除、手工增删板块下的文件（2026-12-29 起培训管理员收回，只读）。文件只能从
  SOP 主数据里挑，不能在板块下新建或改写；
- 岗位目录：检验员这类真岗位，勾选若干板块。岗位的培训文件清单 = 所挂板块文件的并集（同一份
  文件只出现一次）；板块文件变了，岗位清单跟着变。岗位目录同时是培训系统的岗位主数据：
  培训人员名单编辑弹窗的「职位」下拉从这里取（2026-12-17 起不再读人事的职位表），存量职位
  由 import_org_positions（岗位目录页的「从人事岗位导入」）一次性带过来；
- SOP 主数据：一个编号一行，只由上传目录文件写入，页面上不提供删除——想让一份文件从目录里消失，
  走过时文件库。

过时文件库、导入分别在 sop_directory_obsolete.py / sop_directory_import.py。
数据范围：看全部、改授权部门——持有培训管理 / 岗位目录管理 / SOP 文件目录管理权限的
受限用户读目录不再按授权部门卡（2026-12-23 口径，板块、文件、部门筛选、岗位勾板块全可见），
写操作（板块增删改名、加移文件、岗位维护、过时登记）仍按授权部门卡；只有读权限的
受限用户维持授权部门口径。
"""

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext, has_any_permission
from app.modules.hr.models import (
    HrPosition,
    SopDocument,
    SopPosition,
    SopPositionSection,
    SopSection,
    SopSectionItem,
    TrainingRosterProfile,
)
from app.modules.hr.schemas.sop_directory import (
    MAX_POSITION_NAME_LENGTH,
    SopPositionCreate,
    SopPositionRename,
    SopPositionSectionsSet,
    SopSectionCreate,
    SopSectionItemsAdd,
    SopSectionRename,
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


async def catalog_visible_departments(
    session: AsyncSession, hr_scope: HrAccessContext
) -> frozenset[str] | None:
    """SOP 目录「看」的范围（2026-12-23 用户口径）；None 表示不受限。

    板块是全公司共享的 GMP 文件目录收纳单位，岗位要跨部门勾板块——受限的培训管理员
    看不到就勾不到。持有培训管理 / 岗位目录管理 / SOP 文件目录管理权限的受限用户读目录
    （板块列表、板块详情、文件清单、部门筛选、岗位勾板块、过时库列表）不再按授权部门卡；
    只有读权限的受限用户（部门负责人）维持授权部门口径。写操作不走这里：板块增删改名、
    加移文件、过时登记仍由 ensure_dept_writable / _ensure_in_scope 按授权部门卡。
    2026-12-29 起培训管理员不能改文件板块（收回），但读全部的口径不变——岗位勾板块
    跨部门，看不见就没法维护岗位；SOP 文件管理员同样看全部。
    """
    if hr_scope.is_unrestricted:
        return None
    if await has_any_permission(
        session,
        hr_scope.user,
        "hr:training:manage",
        "hr:training:position:manage",
        "hr:training:sop_catalog:manage",
    ):
        return None
    return visible_departments(hr_scope)


def keyword_filter(keyword: str | None, *columns: Any) -> list[Any]:
    """关键词按字面量匹配（转义 % 和 _），任一列命中即可。"""
    if not (keyword and keyword.strip()):
        return []
    pattern = f"%{escape_like(keyword.strip())}%"
    return [or_(*[column.ilike(pattern, escape="\\") for column in columns])]


async def document_scope_conditions(
    session: AsyncSession, hr_scope: HrAccessContext
) -> list[Any]:
    """受限用户看得到、引用得到的文件：授权部门的，加上挂在这几个部门的板块下的（含已移除的关联）。

    同一份文件常出现在几个部门的目录里（QC 的检验规程也列在生产部门的目录中），主数据归第一个
    上传它的部门。只按主数据的部门卡的话，培训管理员把这类文件从板块里移除后就再也加不回来。
    口径随 catalog_visible_departments：培训管理员看全部部门的文件，只有读权限的受限用户照旧。
    """
    scoped = await catalog_visible_departments(session, hr_scope)
    if scoped is None:
        return []
    linked = (
        select(SopSectionItem.sop_document_id)
        .join(SopSection, SopSection.id == SopSectionItem.section_id)
        .where(SopSection.department.in_(scoped), SopSection.is_deleted.is_(False))
    )
    return [or_(SopDocument.department.in_(scoped), SopDocument.id.in_(linked))]


# ── 部门 ──


async def list_sop_directory_departments(
    session: AsyncSession, hr_scope: HrAccessContext
) -> dict[str, list[str]]:
    """目录里出现过的部门（板块 ∪ 文件），按培训系统的部门顺序排。

    两个口径（2026-12-23）：departments = 页面筛选下拉用的可见部门（培训管理员全部可见）；
    managed = 新建板块 / 岗位可选的部门，恒为授权部门（全量用户 = 全部部门）——写操作
    仍按授权部门卡，下拉不能给出一个点了必 403 的选项。
    """
    scoped = await catalog_visible_departments(session, hr_scope)
    names: set[str] = set()
    for model, column in (
        (SopSection, SopSection.department),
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
    departments = sort_training_departments(names)
    if hr_scope.is_unrestricted:
        managed = departments
    else:
        managed = sort_training_departments(hr_scope.scoped_departments or ())
    return {"departments": departments, "managed": managed}


# ── 文件板块 ──


def _section_dict(
    row: SopSection, item_count: int = 0, group_count: int = 0, can_manage: bool = True
) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "department": row.department,
        "name": row.name,
        "item_count": item_count,
        "group_count": group_count,
        # 2026-12-23 起管理员看得到全部部门的板块，写操作限授权部门；2026-12-29 起
        # 板块改名 / 删除、添加 / 移除文件只归 SOP 文件管理员——行上的按钮按它显隐
        "can_manage": can_manage,
    }


def group_label(subject: str | None, variant: str | None, source: str) -> str:
    """板块下一组文件的名字：对象（后缀）；没写对象时按来源区分。"""
    if subject:
        return f"{subject}（{variant}）" if variant else subject
    return MANUAL_LABEL if source == SOURCE_MANUAL else NO_SUBJECT_LABEL


# 一条关联所属的分组：「对象, 后缀, 没对象时的来源」
GroupKey = tuple[str | None, str | None, str]


def group_key(item: SopSectionItem) -> GroupKey:
    """有适用对象时只看「对象 + 后缀」（手工加的并进同一组）；没对象时按来源区分——
    上传带入的叫「未分对象」，手工添加的叫「手工添加」。"""
    return (item.subject, item.variant, item.source if not item.subject else "")


async def _group_counts(
    session: AsyncSession, section_ids: Sequence[UUID]
) -> dict[UUID, tuple[int, int]]:
    """每个板块下的文件数、分组数（分组口径见 group_key）。"""
    if not section_ids:
        return {}
    rows = await session.execute(
        select(
            SopSectionItem.section_id,
            SopSectionItem.subject,
            SopSectionItem.variant,
            SopSectionItem.source,
        )
        .where(
            SopSectionItem.section_id.in_(section_ids),
            SopSectionItem.is_deleted.is_(False),
        )
        .order_by(SopSectionItem.id)
    )
    counts: dict[UUID, list[Any]] = {}
    for section_id, subject, variant, source in rows.all():
        entry = counts.setdefault(section_id, [0, set()])
        entry[0] += 1
        entry[1].add((subject, variant, source if not subject else ""))
    return {sid: (entry[0], len(entry[1])) for sid, entry in counts.items()}


async def list_sop_sections(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    department: str | None = None,
    keyword: str | None = None,
) -> list[dict[str, Any]]:
    """板块列表（带文件数、分组数）。全部部门视图下先按培训系统的部门顺序、部门内再按板块先后。

    2026-12-23 用户口径：持有培训管理 / 岗位目录管理权限的受限用户看得到全部部门的板块
    （岗位要跨部门勾板块，看不到就勾不到）；只有读权限的受限用户仍按授权部门收。
    写操作仍按数据范围（ensure_dept_writable），行上的 can_manage 按授权部门下发。
    """
    stmt = select(SopSection).where(SopSection.is_deleted.is_(False))
    scoped = await catalog_visible_departments(session, hr_scope)
    if scoped is not None:
        stmt = stmt.where(SopSection.department.in_(scoped))
    if department:
        stmt = stmt.where(SopSection.department == department)
    for condition in keyword_filter(keyword, SopSection.name):
        stmt = stmt.where(condition)
    rows = list(
        (
            await session.execute(
                stmt.order_by(SopSection.sort_order, SopSection.name, SopSection.id)
            )
        )
        .scalars()
        .all()
    )
    if not department:
        # 稳定排序：部门内保持上面查出来的板块先后
        rows = sort_by_training_department(rows, key=lambda row: row.department)
    counts = await _group_counts(session, [row.id for row in rows])
    writable = (
        frozenset()
        if hr_scope.is_unrestricted
        else frozenset(hr_scope.scoped_departments or ())
    )
    return [
        _section_dict(
            row,
            *counts.get(row.id, (0, 0)),
            can_manage=hr_scope.is_unrestricted or row.department in writable,
        )
        for row in rows
    ]


async def _get_section(session: AsyncSession, section_id: UUID) -> SopSection:
    row = (
        await session.execute(
            select(SopSection).where(
                SopSection.id == section_id, SopSection.is_deleted.is_(False)
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, "板块不存在或已删除")
    return row


async def _ensure_unique_section_name(
    session: AsyncSession, department: str, name: str, exclude: UUID | None = None
) -> None:
    stmt = select(SopSection.id).where(
        SopSection.department == department,
        SopSection.name == name,
        SopSection.is_deleted.is_(False),
    )
    if exclude is not None:
        stmt = stmt.where(SopSection.id != exclude)
    if (await session.execute(stmt.limit(1))).first() is not None:
        raise HTTPException(409, f"「{department}」下已经有名为「{name}」的板块")


async def create_sop_section(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    payload: SopSectionCreate,
) -> dict[str, Any]:
    """新增一个空板块；之后再把文件加进来。"""
    department, name = (
        payload.department.strip(),
        normalize_directory_name(payload.name),
    )
    if not name:
        raise HTTPException(400, "板块名称不能为空")
    hr_scope.ensure_dept_writable([department])
    await _ensure_unique_section_name(session, department, name)
    last = (
        await session.execute(
            select(func.max(SopSection.sort_order)).where(
                SopSection.department == department
            )
        )
    ).scalar()
    section = SopSection(
        department=department,
        name=name,
        sort_order=(last or 0) + 10,
        created_by=hr_scope.user.id,
    )
    session.add(section)
    try:
        await session.flush()
    except IntegrityError:
        # review 2nd-3：并发建同名板块——先查后写挡不住，唯一索引兜底，冲突转 409
        raise HTTPException(409, f"「{department}」下已经有名为「{name}」的板块")
    return _section_dict(section)


async def rename_sop_section(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    section_id: UUID,
    payload: SopSectionRename,
) -> dict[str, Any]:
    """板块改名（文件关联不变）。"""
    name = normalize_directory_name(payload.name)
    if not name:
        raise HTTPException(400, "板块名称不能为空")
    section = await _get_section(session, section_id)
    hr_scope.ensure_dept_writable([section.department])
    await _ensure_unique_section_name(session, section.department, name, exclude=section.id)
    section.name = name
    try:
        await session.flush()
    except IntegrityError:
        raise HTTPException(409, f"「{section.department}」下已经有名为「{name}」的板块")
    # UPDATE 后 updated_at 不回填到内存对象，按规矩重新查一次再返回
    row = await _get_section(session, section_id)
    counts = await _group_counts(session, [row.id])
    return _section_dict(row, *counts.get(row.id, (0, 0)))


async def delete_sop_section(
    session: AsyncSession, hr_scope: HrAccessContext, section_id: UUID
) -> dict[str, Any]:
    """删除板块：连同它下面的文件关联一起软删。SOP 主数据不受影响；挂它的岗位文件清单会随之变短。"""
    section = await _get_section(session, section_id)
    hr_scope.ensure_dept_writable([section.department])
    counts = await _group_counts(session, [section.id])
    await session.execute(
        update(SopSectionItem)
        .where(
            SopSectionItem.section_id == section.id,
            SopSectionItem.is_deleted.is_(False),
        )
        .values(is_deleted=True, removed_reason=None)
    )
    await session.execute(
        update(SopPositionSection)
        .where(
            SopPositionSection.section_id == section.id,
            SopPositionSection.is_deleted.is_(False),
        )
        .values(is_deleted=True)
    )
    section.is_deleted = True
    await session.flush()
    summary = {
        "id": str(section.id),
        "department": section.department,
        "name": section.name,
        "removed_items": counts.get(section.id, (0, 0))[0],
    }
    await record_audit_log(
        session,
        action="hr.sop_directory.section.delete",
        user=hr_scope.user,
        resource_type=RESOURCE_TYPE,
        extra=summary,
    )
    return summary


# ── 板块下的文件 ──


def _item_dict(item: SopSectionItem, document: SopDocument) -> dict[str, Any]:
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
    section_id: UUID,
    *,
    only_active: bool = True,
) -> list[tuple[SopSectionItem, SopDocument]]:
    """板块下的文件关联（连同文件主数据）：先按分组的先后，再按组内顺序。"""
    stmt = (
        select(SopSectionItem, SopDocument)
        .join(SopDocument, SopDocument.id == SopSectionItem.sop_document_id)
        .where(SopSectionItem.section_id == section_id)
    )
    if only_active:
        stmt = stmt.where(
            SopSectionItem.is_deleted.is_(False), SopDocument.is_deleted.is_(False)
        )
    # 排序都落在存下来的序号上：同一事务写入的行 created_at 相同、id 是随机的，靠它们排不出稳定顺序
    stmt = stmt.order_by(
        SopSectionItem.group_order,
        SopSectionItem.sort_order,
        SopSectionItem.created_at,
        SopSectionItem.id,
    )
    return [(row[0], row[1]) for row in (await session.execute(stmt)).all()]


def _build_groups(
    rows: Sequence[tuple[SopSectionItem, SopDocument]],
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


async def get_sop_section_detail(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    section_id: UUID,
) -> dict[str, Any]:
    """板块详情：板块本身 + 分好组的文件。管理员可看全部部门的板块（行上写操作按 can_manage 收口）。"""
    section = await _get_section(session, section_id)
    scoped = await catalog_visible_departments(session, hr_scope)
    if scoped is not None and section.department not in scoped:
        raise HTTPException(
            403, f"数据范围限制：仅可查看授权部门的板块（{section.department}）"
        )
    rows = await _load_items(session, section.id)
    can_manage = hr_scope.is_unrestricted or (
        section.department in (hr_scope.scoped_departments or ())
    )
    return {
        "section": _section_dict(
            section, len(rows), len(_build_groups(rows)), can_manage=can_manage
        ),
        "groups": _build_groups(rows),
    }


async def add_sop_section_items(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    section_id: UUID,
    payload: SopSectionItemsAdd,
) -> dict[str, Any]:
    """把 SOP 目录里已有的文件加到板块下。已在板块下（同一组）的不重复加。

    加进已有的分组就排在那组的最后；是一个新的适用对象（或没写对象的手工组），就在板块下新开一组、排在最后。
    """
    section = await _get_section(session, section_id)
    hr_scope.ensure_dept_writable([section.department])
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
    # 受限用户只能引用自己看得到的文件（页面上的可选项也是这个口径）；培训管理员
    # 看得到全部文件，这里不再拦（2026-12-23 口径）
    if await catalog_visible_departments(session, hr_scope) is not None:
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
                "数据范围限制：所选文件属于其它部门、也没在本部门的板块下使用，无权引用",
            )

    history = await _load_items(session, section.id, only_active=False)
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
    # 分组排序：加进已有的组沿用它的序号，新组排在这个板块的最后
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
            revived = SopSectionItem(
                section_id=section.id,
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
    rows = await _load_items(session, section.id)
    return {
        "added": added,
        "existed": existed,
        "detail": {
            "section": _section_dict(section, len(rows), len(_build_groups(rows))),
            "groups": _build_groups(rows),
        },
    }


async def remove_sop_section_item(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    section_id: UUID,
    item_id: UUID,
) -> dict[str, Any]:
    """从板块里移除一份文件。只解除关联，SOP 主数据里还在，别的板块照常引用。"""
    section = await _get_section(session, section_id)
    hr_scope.ensure_dept_writable([section.department])
    item = (
        await session.execute(
            select(SopSectionItem).where(
                SopSectionItem.id == item_id,
                SopSectionItem.section_id == section.id,
                SopSectionItem.is_deleted.is_(False),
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


# ── 岗位目录 ──


def _position_dict(
    row: SopPosition, section_count: int = 0, file_count: int = 0
) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "department": row.department,
        "name": row.name,
        "section_count": section_count,
        "file_count": file_count,
    }


async def _position_link_counts(
    session: AsyncSession, position_ids: Sequence[UUID]
) -> dict[UUID, tuple[int, int]]:
    """每个岗位挂的板块数、文件数（所挂板块下有效文件的并集，同一份文件只算一次）。"""
    if not position_ids:
        return {}
    rows = await session.execute(
        select(
            SopPositionSection.position_id,
            func.count(func.distinct(SopPositionSection.section_id)),
            func.count(func.distinct(SopSectionItem.sop_document_id)),
        )
        # review 2nd-9：outerjoin——岗位挂的板块还没有文件时也要统计到（内连接会让整行消失，
        # 列表显示 0 个板块、详情页却是 1 个）
        .outerjoin(
            SopSectionItem,
            (SopSectionItem.section_id == SopPositionSection.section_id)
            & SopSectionItem.is_deleted.is_(False),
        )
        .where(
            SopPositionSection.position_id.in_(position_ids),
            SopPositionSection.is_deleted.is_(False),
        )
        .group_by(SopPositionSection.position_id)
    )
    return {
        row[0]: (int(row[1] or 0), int(row[2] or 0)) for row in rows.all()
    }


async def list_sop_positions(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    department: str | None = None,
    keyword: str | None = None,
) -> list[dict[str, Any]]:
    """岗位列表（带板块数、文件数）。全部部门视图下先按培训系统的部门顺序、部门内再按岗位先后。"""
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
        rows = sort_by_training_department(rows, key=lambda row: row.department)
    counts = await _position_link_counts(session, [row.id for row in rows])
    return [_position_dict(row, *counts.get(row.id, (0, 0))) for row in rows]


async def _get_position(
    session: AsyncSession, position_id: UUID, *, for_update: bool = False
) -> SopPosition:
    # for_update：写路径（保存清单 / 删除岗位）锁岗位行——保存与删除并发时后到者等前者
    # 提交，不会再往已删岗位上挂明细（review 2nd-1）；SQLite 忽略 FOR UPDATE，无碍
    stmt = select(SopPosition).where(
        SopPosition.id == position_id, SopPosition.is_deleted.is_(False)
    )
    if for_update:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise HTTPException(404, "岗位不存在或已删除")
    return row


async def _ensure_unique_position_name(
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
    """新增一个空岗位；之后勾选板块把文件带进来。"""
    department, name = (
        payload.department.strip(),
        normalize_directory_name(payload.name),
    )
    if not name:
        raise HTTPException(400, "岗位名称不能为空")
    hr_scope.ensure_dept_writable([department])
    await _ensure_unique_position_name(session, department, name)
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
    try:
        await session.flush()
    except IntegrityError:
        # review 11：并发同时建同名岗位——先查后写挡不住，唯一索引兜底，冲突转 409
        raise HTTPException(409, f"「{department}」下已经有名为「{name}」的岗位")
    return _position_dict(position)


async def rename_sop_position(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    position_id: UUID,
    payload: SopPositionRename,
) -> tuple[dict[str, Any], int]:
    """岗位改名（板块关联不变），返回 (岗位, 名单上跟着改名的人数)。

    名单的「职位」存的是岗位名：同部门、职位是旧名的在册人员一并改成新名，否则名单上留着
    旧名、下拉里也对不上。别的部门同名职位的、已移出名单的不动。
    """
    name = normalize_directory_name(payload.name)
    if not name:
        raise HTTPException(400, "岗位名称不能为空")
    position = await _get_position(session, position_id)
    hr_scope.ensure_dept_writable([position.department])
    await _ensure_unique_position_name(session, position.department, name, exclude=position.id)
    old_name = position.name
    position.name = name
    try:
        await session.flush()
    except IntegrityError:
        raise HTTPException(409, f"「{position.department}」下已经有名为「{name}」的岗位")
    # 名单跟着改是要留痕的：改名写审计日志，带上跟着改的人数
    result = await session.execute(
        update(TrainingRosterProfile)
        .where(
            TrainingRosterProfile.department == position.department,
            TrainingRosterProfile.position == old_name,
            TrainingRosterProfile.is_deleted.is_(False),
        )
        .values(position=name)
    )
    # DML 的返回运行时是 CursorResult（带 rowcount），静态类型 Result 上没有该属性
    renamed = result.rowcount if isinstance(result, CursorResult) else 0
    await record_audit_log(
        session,
        action="hr.sop_directory.position.rename",
        user=hr_scope.user,
        resource_type=RESOURCE_TYPE,
        extra={
            "id": str(position.id),
            "department": position.department,
            "old_name": old_name,
            "name": name,
            "roster_rows_renamed": renamed,
        },
    )
    # UPDATE 后 updated_at 不回填到内存对象，按规矩重新查一次再返回
    row = await _get_position(session, position_id)
    counts = await _position_link_counts(session, [row.id])
    return _position_dict(row, *counts.get(row.id, (0, 0))), renamed


async def delete_sop_position(
    session: AsyncSession, hr_scope: HrAccessContext, position_id: UUID
) -> dict[str, Any]:
    """删除岗位：连同它勾选的板块关联、它的目录清单一起软删。板块、板块下的文件和其它岗位不受影响。"""
    # 锁岗位行再软删（review 2nd-1）：与保存清单并发时两下排队——保存先提交，这里照删
    # （整岗连带软删）；删除先提交，保存那边的 _get_position 读到已删 404，不留孤儿明细
    position = await _get_position(session, position_id, for_update=True)
    hr_scope.ensure_dept_writable([position.department])
    counts = await _position_link_counts(session, [position.id])
    await session.execute(
        update(SopPositionSection)
        .where(
            SopPositionSection.position_id == position.id,
            SopPositionSection.is_deleted.is_(False),
        )
        .values(is_deleted=True)
    )
    # 清单服务要借这里的岗位文件并集算草稿，模块级互相 import 会绕成环，用到时再导
    from app.modules.hr.service.sop_position_catalog import soft_delete_position_catalog

    await soft_delete_position_catalog(session, position.id)
    position.is_deleted = True
    await session.flush()
    summary = {
        "id": str(position.id),
        "department": position.department,
        "name": position.name,
        "removed_sections": counts.get(position.id, (0, 0))[0],
    }
    await record_audit_log(
        session,
        action="hr.sop_directory.position.delete",
        user=hr_scope.user,
        resource_type=RESOURCE_TYPE,
        extra=summary,
    )
    return summary


async def import_org_positions(
    session: AsyncSession, hr_scope: HrAccessContext
) -> dict[str, int]:
    """把人事「岗位管理」页维护的职位表一次性复制进岗位目录（岗位目录页的「从人事岗位导入」）。

    培训名单的职位下拉改读岗位目录后，存量职位靠这里带过来（数据范围受限的管理员导入不了
    整张职位表，只放全量范围）。按「部门 + 岗位名」比对：岗位目录里已有的（含手工建的、
    已删除的）原样保留，不动它的板块和排序，只补缺的；职位表里重复的活跃行只建一个。新岗位
    排在该部门现有岗位之后，彼此保持职位表的先后。只在这一次读职位表——培训与人事的岗位
    从此各管各的，之后互不同步。返回 {"created": 新建数, "skipped": 已有/重复/超长而跳过数,
    "overlength": 因超长跳过的数}。
    """
    if not hr_scope.is_unrestricted:
        raise HTTPException(403, "只有数据范围为全部的管理员可以导入人事职位表")
    org_rows = (await session.execute(
        select(HrPosition.department, HrPosition.name)
        .where(HrPosition.is_deleted.is_(False))
        .order_by(HrPosition.department, HrPosition.sort_order, HrPosition.name)
    )).all()
    # 已删除的也算已有：重复跑不把培训管理员删掉的岗位再捞回来（岗位自由删）
    have = {
        (department.strip(), normalize_directory_name(name))
        for department, name in (await session.execute(
            select(SopPosition.department, SopPosition.name)
        )).all()
    }
    # 新岗位接着该部门最后一个岗位往后排（含已删除的，与手工新增同一口径）
    last_sort: dict[str, int] = {
        department: int(last or 0)
        for department, last in (await session.execute(
            select(SopPosition.department, func.max(SopPosition.sort_order))
            .group_by(SopPosition.department)
        )).all()
    }
    next_sort = {department: last + 10 for department, last in last_sort.items()}

    created = skipped = overlength = 0
    for org_department, org_name in org_rows:
        department, name = (org_department or "").strip(), normalize_directory_name(org_name or "")
        # 岗位名超长（职位表是 128 列，培训名单的职位列只有 64）跳过不建：这种岗位建出来
        # 在培训名单编辑里选不上也存不进（review 2nd-4），别硬截断造假名字
        if department and name and len(name) > MAX_POSITION_NAME_LENGTH:
            overlength += 1
            skipped += 1
            continue
        if not department or not name or (department, name) in have:
            skipped += 1
            continue
        have.add((department, name))
        sort_order = next_sort.get(department, 10)
        next_sort[department] = sort_order + 10
        session.add(SopPosition(department=department, name=name, sort_order=sort_order))
        created += 1
    try:
        await session.flush()
    except IntegrityError:
        # 两个全量管理员同时导入：后到者撞部门内唯一索引（review 2nd-3）——转 409 让他重试，
        # 重试时对方建的都已在库里、幂等跳过，不能裸抛 500
        raise HTTPException(409, "岗位刚被别人导入过，请重试")
    await record_audit_log(
        session,
        action="hr.sop_directory.position.import_org",
        user=hr_scope.user,
        resource_type=RESOURCE_TYPE,
        extra={"created": created, "skipped": skipped, "overlength": overlength},
    )
    return {"created": created, "skipped": skipped, "overlength": overlength}


async def _load_position_links(
    session: AsyncSession, position_id: UUID
) -> list[tuple[SopPositionSection, SopSection]]:
    """岗位挂的板块，按勾选先后排。"""
    rows = await session.execute(
        select(SopPositionSection, SopSection)
        .join(SopSection, SopSection.id == SopPositionSection.section_id)
        .where(
            SopPositionSection.position_id == position_id,
            SopPositionSection.is_deleted.is_(False),
            SopSection.is_deleted.is_(False),
        )
        .order_by(
            SopPositionSection.sort_order,
            SopPositionSection.created_at,
            SopPositionSection.id,
        )
    )
    return [(row[0], row[1]) for row in rows.all()]


async def _position_detail(
    session: AsyncSession, position: SopPosition
) -> dict[str, Any]:
    """岗位详情（不含权限判断）：挂的板块 + 文件清单（板块并集，同一份文件只出现一次）。"""
    links = await _load_position_links(session, position.id)
    return _assemble_position_detail(
        position, links, await _section_items_by_section(
            session, [section.id for _, section in links]
        ),
    )


def _assemble_position_detail(
    position: SopPosition,
    links: list[tuple[SopPositionSection, SopSection]],
    items_by_section: dict[UUID, list[tuple[SopSectionItem, SopDocument]]],
) -> dict[str, Any]:
    """按预取的板块关联和文件行拼一个岗位的详情（并集去重口径见 _position_detail）。"""
    sections: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    seen_documents: set[UUID] = set()
    for link, section in links:
        section_rows = items_by_section.get(section.id, [])
        sections.append(
            {
                "id": str(section.id),
                "name": section.name,
                "file_count": len(section_rows),
            }
        )
        for group in _build_groups(section_rows):
            fresh = [item for item in group["items"] if item["sop_document_id"] not in seen_documents]
            if not fresh:
                continue
            for item in fresh:
                seen_documents.add(item["sop_document_id"])
            groups.append(
                {
                    "section_id": str(section.id),
                    "section_name": section.name,
                    "subject": group["subject"],
                    "variant": group["variant"],
                    "label": group["label"],
                    "source": group["source"],
                    "items": fresh,
                }
            )
    file_count = len(seen_documents)
    return {
        "position": _position_dict(position, len(links), file_count),
        "sections": sections,
        "groups": groups,
    }


async def _section_items_by_section(
    session: AsyncSession, section_ids: Sequence[UUID],
) -> dict[UUID, list[tuple[SopSectionItem, SopDocument]]]:
    """一批板块下的文件行（板块内按原顺序），按板块分组。"""
    if not section_ids:
        return {}
    items_by_section: dict[UUID, list[tuple[SopSectionItem, SopDocument]]] = {}
    rows = await session.execute(
        select(SopSectionItem, SopDocument)
        .join(SopDocument, SopDocument.id == SopSectionItem.sop_document_id)
        .where(
            SopSectionItem.section_id.in_(list(section_ids)),
            SopSectionItem.is_deleted.is_(False),
            SopDocument.is_deleted.is_(False),
        )
        .order_by(
            SopSectionItem.section_id,
            SopSectionItem.group_order,
            SopSectionItem.sort_order,
            SopSectionItem.created_at,
            SopSectionItem.id,
        )
    )
    for item, document in rows.all():
        items_by_section.setdefault(item.section_id, []).append((item, document))
    return items_by_section


async def position_details_batch(
    session: AsyncSession, positions: Sequence[SopPosition],
) -> dict[UUID, dict[str, Any]]:
    """一批岗位的详情（口径与 _position_detail 一致）：两条查询预取全部板块关联和文件行，
    再按岗位拼装——批量导出别每个岗位查两轮（review 24）。"""
    if not positions:
        return {}
    link_map: dict[UUID, list[tuple[SopPositionSection, SopSection]]] = {}
    section_ids: set[UUID] = set()
    for link, section in (await session.execute(
        select(SopPositionSection, SopSection)
        .join(SopSection, SopSection.id == SopPositionSection.section_id)
        .where(
            SopPositionSection.position_id.in_([p.id for p in positions]),
            SopPositionSection.is_deleted.is_(False),
            SopSection.is_deleted.is_(False),
        )
        .order_by(
            SopPositionSection.position_id,
            SopPositionSection.sort_order,
            SopPositionSection.created_at,
            SopPositionSection.id,
        )
    )).all():
        link_map.setdefault(link.position_id, []).append((link, section))
        section_ids.add(section.id)
    items_by_section = await _section_items_by_section(session, list(section_ids))
    return {
        position.id: _assemble_position_detail(
            position, link_map.get(position.id, []), items_by_section
        )
        for position in positions
    }


async def get_sop_position_detail(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    position_id: UUID,
) -> dict[str, Any]:
    """岗位详情：岗位本身 + 挂的板块 + 文件清单（板块并集）。"""
    position = await _get_position(session, position_id)
    hr_scope.ensure_can_access_department(position.department)
    return await _position_detail(session, position)


async def set_sop_position_sections(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    position_id: UUID,
    payload: SopPositionSectionsSet,
) -> dict[str, Any]:
    """整体保存岗位勾选的板块（全量替换，界面是勾选列表）。

    口径（2026-12-18 用户改）：岗位可以挂任意部门的板块，不再局限于本部门——跨部门挂
    会把别的部门上传时重新整理的文件也带进本岗位的清单，这是预期行为。数据范围照旧：
    受限管理员只能改自己授权部门的岗位（ensure_dept_writable）；勾的板块跟随目录的
    可见口径（catalog_visible_departments，2026-12-23 起培训管理员全部可见）——
    之前被授权部门卡住，跨部门勾板块实际勾不到，这次口径才真正落地。
    """
    position = await _get_position(session, position_id)
    hr_scope.ensure_dept_writable([position.department])
    wanted = list(dict.fromkeys(payload.section_ids))
    sections_by_id: dict[UUID, SopSection] = {}
    if wanted:
        rows = (
            (
                await session.execute(
                    select(SopSection).where(
                        SopSection.id.in_(wanted), SopSection.is_deleted.is_(False)
                    )
                )
            )
            .scalars()
            .all()
        )
        sections_by_id = {row.id: row for row in rows}
        missing = [str(sid) for sid in wanted if sid not in sections_by_id]
        if missing:
            raise HTTPException(400, "有板块已被删除或不存在，请刷新后重试")
        scoped = await catalog_visible_departments(session, hr_scope)
        if scoped is not None:
            out_of_scope = sorted(
                {
                    row.department
                    for row in sections_by_id.values()
                    if row.department not in scoped
                }
            )
            if out_of_scope:
                raise HTTPException(
                    403, f"数据范围限制：不能勾选数据范围外的板块（{'、'.join(out_of_scope)}）"
                )

    history = await session.execute(
        select(SopPositionSection).where(SopPositionSection.position_id == position.id)
    )
    existing = {row.section_id: row for row in history.scalars().all()}
    keep = set(sections_by_id)
    for section_id, link in existing.items():
        if section_id not in keep and not link.is_deleted:
            link.is_deleted = True
    for order, section_id in enumerate(wanted):
        new_link = existing.get(section_id)
        if new_link is None:
            new_link = SopPositionSection(
                position_id=position.id,
                section_id=section_id,
                created_by=hr_scope.user.id,
            )
            session.add(new_link)
        new_link.is_deleted = False
        new_link.sort_order = order
    await session.flush()
    return await _position_detail(session, position)


# ── SOP 主数据 ──


async def list_sop_documents(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    *,
    department: str | None = None,
    file_type: str | None = None,
    keyword: str | None = None,
    linked: bool | None = None,
    section_id: UUID | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    """SOP 主数据分页列表，带每个编号被多少个板块引用。

    linked：True 只看已关联板块的，False 只看还没关联任何板块的，None 不限。
    """
    active_items = (
        select(SopSectionItem.sop_document_id, func.count().label("n"))
        .where(SopSectionItem.is_deleted.is_(False))
        .group_by(SopSectionItem.sop_document_id)
        .subquery()
    )
    count_column = func.coalesce(active_items.c.n, 0)
    conditions: list[Any] = [SopDocument.is_deleted.is_(False)]
    conditions.extend(await document_scope_conditions(session, hr_scope))
    if department:
        conditions.append(SopDocument.department == department)
    if file_type:
        conditions.append(SopDocument.file_type == file_type)
    if section_id:
        conditions.append(SopDocument.id.in_(
            select(SopSectionItem.sop_document_id).where(
                SopSectionItem.section_id == section_id,
                SopSectionItem.is_deleted.is_(False),
            )
        ))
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
                "section_count": int(linked_count or 0),
            }
        )
    return result, total
