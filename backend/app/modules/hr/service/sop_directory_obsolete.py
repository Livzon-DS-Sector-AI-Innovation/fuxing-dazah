"""SOP 过时文件库：登记、移出，以及「把一份文件从目录里剔除 / 恢复」这两个底层动作。

过时库是唯一会让文件离开 SOP 目录的途径：
- 上传目录文件时，命中的编号直接跳过（sop_directory_import 调 obsolete_numbers）；
- 手工登记的、或重新上传目录后自动识别出的编号，从 SOP 主数据和所有板块下剔除，并记进库里；
- 移出过时库 = 撤销这次剔除：主数据和当初因过时剔除的板块文件关联原样恢复。关联行上的
  removed_reason='obsolete' 就是为此留的记号——手工移除的关联没有这个记号，不会被复活。
"""

from collections.abc import Iterable, Sequence
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import SopDocument, SopObsoleteDocument, SopSectionItem
from app.modules.hr.schemas.sop_directory import SopObsoleteAdd, SopObsoleteRemove
from app.modules.hr.service.sop_directory import (
    RESOURCE_TYPE,
    SOURCE_MANUAL,
    catalog_visible_departments,
    keyword_filter,
    visible_departments,
)
from app.modules.hr.service.sop_directory_parser import normalize_sop_number
from app.platform.audit.service import record_audit_log

REMOVED_BY_OBSOLETE = "obsolete"
_CHUNK = 500


def chunks(items: Sequence[Any]) -> Iterable[Sequence[Any]]:
    """IN 列表分批，免得一次上传几十份目录时一条 SQL 带上几千个参数。"""
    for start in range(0, len(items), _CHUNK):
        yield items[start : start + _CHUNK]


async def obsolete_numbers(session: AsyncSession, numbers: Iterable[str]) -> set[str]:
    """这批编号里哪些在过时库中（只看没移出的）。"""
    wanted = list(dict.fromkeys(numbers))
    found: set[str] = set()
    for chunk in chunks(wanted):
        rows = await session.execute(
            select(SopObsoleteDocument.sop_number).where(
                SopObsoleteDocument.sop_number.in_(chunk),
                SopObsoleteDocument.is_deleted.is_(False),
            )
        )
        found.update(row[0] for row in rows.all())
    return found


async def documents_by_number(
    session: AsyncSession, numbers: Sequence[str]
) -> dict[str, SopDocument]:
    """编号 → 主数据行（含已剔除的）。同一编号若有多行，取没被剔除的那行。"""
    by_number: dict[str, SopDocument] = {}
    for chunk in chunks(numbers):
        result = await session.execute(
            select(SopDocument)
            .where(SopDocument.sop_number.in_(chunk))
            .order_by(SopDocument.is_deleted)
        )
        for row in result.scalars().all():
            by_number.setdefault(row.sop_number, row)
    return by_number


async def _items_for_documents(
    session: AsyncSession, document_ids: Sequence[UUID]
) -> list[SopSectionItem]:
    if not document_ids:
        return []
    items: list[SopSectionItem] = []
    for chunk in chunks(document_ids):
        result = await session.execute(
            select(SopSectionItem).where(
                SopSectionItem.sop_document_id.in_(chunk),
                SopSectionItem.is_deleted.is_(False),
            )
        )
        items.extend(result.scalars().all())
    return items


def _entry(document: SopDocument | None, number: str) -> dict[str, Any]:
    return {
        "sop_number": number,
        "file_name": document.file_name if document else None,
        "department": document.department if document else None,
    }


async def retire_documents(
    session: AsyncSession,
    numbers: Sequence[str],
    *,
    reason: str | None,
    source: str,
    user_id: UUID | None,
) -> dict[str, Any]:
    """把这些编号对应的文件从 SOP 目录和所有板块下剔除，并登记进过时库。

    目录里找不到的编号也登记（之后上传遇到它照样跳过）。已在库里的不重复登记。
    返回四个清单，给调用方报数和记审计：registered（本次新登记 / 恢复登记的编号）、
    documents（这次真从目录里剔除的）、missing（目录里本来就没有的）、items（被解除的板块文件关联）。
    """
    numbers = list(dict.fromkeys(numbers))
    documents = await documents_by_number(session, numbers)
    live = {number: doc for number, doc in documents.items() if not doc.is_deleted}
    live_by_id = {doc.id: doc for doc in live.values()}

    removed_items: list[dict[str, Any]] = []
    for item in await _items_for_documents(session, list(live_by_id)):
        item.is_deleted = True
        item.removed_reason = REMOVED_BY_OBSOLETE
        document = live_by_id[item.sop_document_id]
        removed_items.append(
            {"sop_number": document.sop_number, "file_name": document.file_name}
        )
    for document in live.values():
        document.is_deleted = True

    registered: list[str] = []
    existing: dict[str, SopObsoleteDocument] = {}
    for chunk in chunks(numbers):
        result = await session.execute(
            select(SopObsoleteDocument).where(SopObsoleteDocument.sop_number.in_(chunk))
        )
        for row in result.scalars().all():
            # 移出后又登记的，取没被移出的那行；都移出了就取最先建的
            existing.setdefault(row.sop_number, row)
            if not row.is_deleted:
                existing[row.sop_number] = row
    for number in numbers:
        snapshot = documents.get(number)
        library_row = existing.get(number)
        if library_row is not None and not library_row.is_deleted:
            continue  # 已在库里
        if library_row is None:
            library_row = SopObsoleteDocument(sop_number=number, created_by=user_id)
            session.add(library_row)
        library_row.is_deleted = False
        library_row.source = source
        library_row.reason = reason
        if snapshot is not None:
            library_row.file_name, library_row.file_name_en = (
                snapshot.file_name,
                snapshot.file_name_en,
            )
            library_row.department, library_row.version = (
                snapshot.department,
                snapshot.version,
            )
            library_row.effective_date = snapshot.effective_date
        registered.append(number)
    await session.flush()
    return {
        "registered": registered,
        "documents": [
            _entry(live[number], number) for number in registered if number in live
        ],
        "missing": [number for number in registered if number not in live],
        "items": removed_items,
    }


async def restore_documents(
    session: AsyncSession, rows: Sequence[SopObsoleteDocument]
) -> dict[str, Any]:
    """撤销剔除：主数据恢复、当初因过时剔除的板块文件关联恢复。"""
    numbers = [row.sop_number for row in rows]
    restored_documents = 0
    document_ids: list[UUID] = []
    for number_chunk in chunks(numbers):
        result = await session.execute(
            select(SopDocument).where(SopDocument.sop_number.in_(number_chunk))
        )
        all_rows = result.scalars().all()
        live_numbers = {doc.sop_number for doc in all_rows if not doc.is_deleted}
        for document in all_rows:
            # 同一编号已有在用的行（移出过时库后重新上传过），不把旧行也放回来
            if document.is_deleted and document.sop_number not in live_numbers:
                document.is_deleted = False
                restored_documents += 1
                document_ids.append(document.id)
    restored_items = 0
    for item in await _removed_by_obsolete(session, document_ids):
        item.is_deleted = False
        item.removed_reason = None
        restored_items += 1
    for row in rows:
        row.is_deleted = True
    await session.flush()
    return {"restored_documents": restored_documents, "restored_items": restored_items}


async def _removed_by_obsolete(
    session: AsyncSession, document_ids: Sequence[UUID]
) -> list[SopSectionItem]:
    items: list[SopSectionItem] = []
    for chunk in chunks(document_ids):
        result = await session.execute(
            select(SopSectionItem).where(
                SopSectionItem.sop_document_id.in_(chunk),
                SopSectionItem.is_deleted.is_(True),
                SopSectionItem.removed_reason == REMOVED_BY_OBSOLETE,
            )
        )
        items.extend(result.scalars().all())
    return items


# ── 过时文件库的查询与手工维护 ──


def _obsolete_dict(row: SopObsoleteDocument) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "sop_number": row.sop_number,
        "file_name": row.file_name,
        "file_name_en": row.file_name_en,
        "department": row.department,
        "version": row.version,
        "effective_date": row.effective_date.isoformat()
        if row.effective_date
        else None,
        "reason": row.reason,
        "source": row.source,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def list_sop_obsolete(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    *,
    department: str | None = None,
    keyword: str | None = None,
    source: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[dict[str, Any]], int]:
    """过时文件库分页列表，最近进库的排前面。管理员（培训 / 岗位目录 / SOP 文件）看全部部门（2026-12-23 口径）。"""
    conditions: list[Any] = [SopObsoleteDocument.is_deleted.is_(False)]
    scoped = await catalog_visible_departments(session, hr_scope)
    if scoped is not None:
        # 登记时目录里找不到的编号没有部门，受限用户看不到也管不着
        conditions.append(SopObsoleteDocument.department.in_(scoped))
    if department:
        conditions.append(SopObsoleteDocument.department == department)
    if source:
        conditions.append(SopObsoleteDocument.source == source)
    conditions.extend(
        keyword_filter(
            keyword, SopObsoleteDocument.sop_number, SopObsoleteDocument.file_name
        )
    )

    total = (
        await session.execute(
            select(func.count()).select_from(SopObsoleteDocument).where(*conditions)
        )
    ).scalar() or 0
    rows = (
        (
            await session.execute(
                select(SopObsoleteDocument)
                .where(*conditions)
                .order_by(SopObsoleteDocument.created_at.desc(), SopObsoleteDocument.id)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    return [_obsolete_dict(row) for row in rows], total


async def _ensure_in_scope(
    hr_scope: HrAccessContext, departments: Iterable[str | None]
) -> None:
    scoped = visible_departments(hr_scope)
    if scoped is None:
        return
    outside = sorted({dept for dept in departments if dept and dept not in scoped})
    if outside:
        raise HTTPException(
            403, f"数据范围限制：无权处理其它部门的文件（{'、'.join(outside)}）"
        )


async def add_sop_obsolete(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    payload: SopObsoleteAdd,
) -> dict[str, Any]:
    """手工登记过时编号：登记的同时从 SOP 目录和所有板块下剔除。"""
    numbers: list[str] = []
    errors: list[str] = []
    for raw in payload.numbers:
        text = raw.strip()
        if not text:
            continue
        try:
            number = normalize_sop_number(text)[0]
        except ValueError:
            errors.append(f"「{text}」不是有效的文件编号")
            continue
        if number not in numbers:
            numbers.append(number)
    if not numbers:
        raise HTTPException(400, "；".join(errors) or "请填写文件编号")

    documents = await documents_by_number(session, numbers)
    await _ensure_in_scope(
        hr_scope,
        [doc.department if not doc.is_deleted else None for doc in documents.values()],
    )
    already = await obsolete_numbers(session, numbers)
    to_register = [number for number in numbers if number not in already]
    outcome = await retire_documents(
        session,
        to_register,
        reason=(payload.reason or "").strip() or None,
        source=SOURCE_MANUAL,
        user_id=hr_scope.user.id,
    )
    await record_audit_log(
        session,
        action="hr.sop_directory.obsolete.add",
        user=hr_scope.user,
        resource_type=RESOURCE_TYPE,
        extra={
            "numbers": to_register,
            "source": SOURCE_MANUAL,
            "removed_documents": len(outcome["documents"]),
            "removed_items": len(outcome["items"]),
        },
    )
    return {
        "requested": len(numbers),
        "registered": len(to_register),
        "already_obsolete": sorted(already & set(numbers)),
        "not_in_directory": outcome["missing"],
        "documents": outcome["documents"],
        "items": outcome["items"],
        "errors": errors,
    }


async def remove_sop_obsolete(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    payload: SopObsoleteRemove,
) -> dict[str, Any]:
    """移出过时库 = 撤销剔除：主数据、当初因过时剔除的板块文件关联原样恢复。"""
    rows = (
        (
            await session.execute(
                select(SopObsoleteDocument).where(
                    SopObsoleteDocument.id.in_(payload.ids),
                    SopObsoleteDocument.is_deleted.is_(False),
                )
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        raise HTTPException(404, "所选记录已不在过时文件库里")
    await _ensure_in_scope(hr_scope, [row.department for row in rows])
    outcome = await restore_documents(session, rows)
    await record_audit_log(
        session,
        action="hr.sop_directory.obsolete.remove",
        user=hr_scope.user,
        resource_type=RESOURCE_TYPE,
        extra={"numbers": [row.sop_number for row in rows], **outcome},
    )
    return {
        "removed": len(rows),
        "numbers": [row.sop_number for row in rows],
        **outcome,
    }
