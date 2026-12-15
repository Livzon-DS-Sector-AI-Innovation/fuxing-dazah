"""SOP 目录导入：上传 QA 下发的 GMP 文件目录（.doc / .docx），写入 SOP 主数据并挂到板块下。

一次上传 = 一个部门的一批文件，每个文件对应「一个板块 + 一个适用对象（+ 后缀）」：
1. 解析（sop_directory_parser）；单份失败不影响其它文件；
2. 命中过时文件库的编号直接剔除，不入库；
3. 文件主数据按编号 upsert；板块不存在就新建；文件挂到板块对应的分组下；
4. 勾了「重新上传比对」时，同一分组里上次上传带入、这次没有出现的文件从分组移除——没有别的板块
   引用它的，进过时文件库并从 SOP 目录剔除；别的板块还在用的，只是从这一组移除。
   手工添加到板块下的文件不参与比对，重新上传不会动它们。

文件名括号里的那段（管理制度、物料检验…）是板块名，不是岗位名——岗位在岗位目录里勾选板块。
"""

import asyncio
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import SopDocument, SopSection, SopSectionItem
from app.modules.hr.service.sop_directory import (
    RESOURCE_TYPE,
    SOURCE_UPLOAD,
    GroupKey,
    group_key,
    group_label,
)
from app.modules.hr.service.sop_directory_obsolete import (
    REMOVED_BY_OBSOLETE,
    chunks,
    documents_by_number,
    obsolete_numbers,
    retire_documents,
)
from app.modules.hr.service.sop_directory_parser import (
    CatalogEntry,
    CatalogKey,
    parse_catalog_document,
)
from app.platform.audit.service import record_audit_log

MAX_FILES = 100
SUPERSEDED_REASON = "重新上传目录后不再出现"

# 「板块 ID, 文件 ID, 对象, 后缀」→ 关联行
ItemKey = tuple[UUID, UUID, "str | None", "str | None"]


def _parse_files(
    files: Sequence[tuple[str, bytes]],
    department: str,
) -> list[tuple[str, Any, "str | None"]]:
    """逐份解析：(文件名, 解析结果, 失败原因)。解析不了的不抛，记下原因继续下一份。"""
    parsed: list[tuple[str, Any, str | None]] = []
    for filename, content in files:
        try:
            parsed.append(
                (filename, parse_catalog_document(content, filename, department), None)
            )
        except ValueError as e:
            parsed.append((filename, None, str(e)))
        except Exception:
            # 损坏的 OLE 容器、截断的 zip 等会抛各种底层异常
            parsed.append(
                (filename, None, "文件无法读取，请确认为 Word 文档（.doc / .docx）")
            )
    return parsed


def _entry(entry: CatalogEntry, key: CatalogKey, filename: str) -> dict[str, Any]:
    """导入结果里的一条明细。"""
    return {
        "sop_number": entry.sop_number,
        "file_name": entry.file_name,
        "section": key.position_name,
        "group": group_label(key.subject or None, key.variant or None, SOURCE_UPLOAD),
        "file": filename,
    }


async def _upsert_documents(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    groups: dict[CatalogKey, list[tuple[CatalogEntry, str]]],
    department: str,
    result: dict[str, Any],
) -> dict[str, SopDocument]:
    """文件主数据按编号 upsert（之前被剔除、又移出过时库的行在这里放回来）。"""
    sources: dict[str, tuple[CatalogEntry, str]] = {}
    for entries in groups.values():
        for entry, filename in entries:
            sources.setdefault(entry.sop_number, (entry, filename))
    documents = await documents_by_number(session, list(sources))
    for number, (entry, filename) in sources.items():
        document = documents.get(number)
        # 这次没写的字段（如英文名）保留原值，不拿空值覆盖
        fields = {
            "file_name": entry.file_name,
            "file_name_en": entry.file_name_en,
            "file_type": entry.file_type,
            "version": entry.version,
            "effective_date": entry.effective_date,
            "source_file": filename[:256],
        }
        if document is None:
            documents[number] = SopDocument(
                sop_number=number,
                department=department,
                created_by=hr_scope.user.id,
                **fields,
            )
            result["documents_created"] += 1
            # add 必须放在保存点里面：begin_nested 一进入会先 flush 掉会话里其它待写
            # 对象、保存点在这之后才开——INSERT 若发生在保存点外，撞唯一索引时整笔
            # 事务一起回滚，恢复分支没机会跑（对象也已被逐出会话、接着查询只会
            # PendingRollbackError），和没兜底一样 500
            try:
                async with session.begin_nested():
                    session.add(documents[number])
                    await session.flush()
            except IntegrityError:
                # review 2nd-3：并发导入同时带入同一个新编号——唯一索引兜底。
                # 保存点回滚刚插入的行（对象随保存点一并被逐出，不用手动 expunge），
                # 改按并发赢家的已提交行复用合并，不 500
                existing = (await documents_by_number(session, [number])).get(number)
                if existing is None:
                    raise
                for fname, value in fields.items():
                    if value is not None and getattr(existing, fname) != value:
                        setattr(existing, fname, value)
                existing.department = existing.department or department
                existing.is_deleted = False
                documents[number] = existing
                result["documents_created"] -= 1
                result["documents_updated"] += 1
            continue
        was_retired = document.is_deleted
        changed = [
            name
            for name, value in fields.items()
            if value is not None and getattr(document, name) != value
        ]
        for name in changed:
            setattr(document, name, fields[name])
        document.department = document.department or department
        document.is_deleted = False
        if changed or was_retired:
            result["documents_updated"] += 1
    await session.flush()
    return documents


async def _link_groups(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    groups: dict[CatalogKey, list[tuple[CatalogEntry, str]]],
    sections: dict[str, SopSection],
    documents: dict[str, SopDocument],
    result: dict[str, Any],
    mark_superseded: bool,
) -> list[tuple[SopSectionItem, CatalogKey]]:
    """把每份文件挂到板块对应的分组下；返回「这次没再出现」的旧关联，留给调用方判定是否过时。

    比对按文件 ID 做：消失的文件不在这一批里，不能指望从这一批的主数据里查到它。
    """
    active: dict[ItemKey, SopSectionItem] = {}
    removed: dict[ItemKey, SopSectionItem] = {}
    for chunk in chunks([section.id for section in sections.values()]):
        query = await session.execute(
            select(SopSectionItem)
            .where(SopSectionItem.section_id.in_(chunk))
            .order_by(SopSectionItem.created_at)
        )
        for link in query.scalars().all():
            item_key = (
                link.section_id,
                link.sop_document_id,
                link.subject,
                link.variant,
            )
            (removed if link.is_deleted else active)[item_key] = link

    # 分组在板块内的先后：已有的组（含之前移除过的）沿用原序号，这次新出现的组排在该板块最后
    rank_of_group: dict[tuple[UUID, GroupKey], int] = {}
    next_rank: dict[UUID, int] = {}
    for link in [*active.values(), *removed.values()]:
        scoped = (link.section_id, group_key(link))
        rank_of_group[scoped] = min(
            rank_of_group.get(scoped, link.group_order), link.group_order
        )
        next_rank[link.section_id] = (
            max(next_rank.get(link.section_id, -1), link.group_order) + 1
        )

    pending: list[tuple[SopSectionItem, CatalogKey]] = []
    for key, entries in groups.items():
        section = sections[key.position_name]
        subject, variant = key.subject or None, key.variant or None
        scoped = (section.id, (subject, variant, "" if subject else SOURCE_UPLOAD))
        if scoped not in rank_of_group:
            rank_of_group[scoped] = next_rank.get(section.id, 0)
            next_rank[section.id] = rank_of_group[scoped] + 1
        group_order = rank_of_group[scoped]
        # 这一组里上次上传带入的关联：重新上传只在它们之间比对，手工添加的不动
        previous = [
            link
            for link in active.values()
            if link.section_id == section.id
            and link.source == SOURCE_UPLOAD
            and (link.subject, link.variant) == (subject, variant)
        ]
        fresh_ids: set[UUID] = set()
        for order, (entry, filename) in enumerate(entries):
            document = documents[entry.sop_number]
            fresh_ids.add(document.id)
            item_key = (section.id, document.id, subject, variant)
            linked = active.get(item_key)
            if linked is not None:
                # 这份目录现在带入了它：之前是手工加的，也从现在起按上传带入的对待
                linked.source = SOURCE_UPLOAD
                linked.group_order = group_order
                linked.sort_order = order
                linked.source_file = filename[:256]
                continue
            # 之前从这组移除过的关联：恢复原行，不反复堆软删行
            revived = removed.get(item_key)
            if revived is None:
                revived = SopSectionItem(
                    section_id=section.id,
                    sop_document_id=document.id,
                    subject=subject,
                    variant=variant,
                    created_by=hr_scope.user.id,
                )
                session.add(revived)
            revived.is_deleted, revived.removed_reason, revived.source = (
                False,
                None,
                SOURCE_UPLOAD,
            )
            revived.group_order = group_order
            revived.sort_order = order
            revived.source_file = filename[:256]
            active[item_key] = revived
            result["linked_new"] += 1
        # 这一组里不是这次目录带来的、又留下来的关联（手工添加的；不比对时上次留下的）排在
        # 本次目录的文件后面，彼此之间保持原有先后
        leftovers = sorted(
            (
                link
                for link in active.values()
                if link.section_id == section.id
                and (link.subject, link.variant) == (subject, variant)
                and link.sop_document_id not in fresh_ids
                and (link.source != SOURCE_UPLOAD or not mark_superseded)
            ),
            key=lambda link: (link.sort_order, link.created_at, link.id),
        )
        for offset, link in enumerate(leftovers, start=len(entries)):
            link.group_order = group_order
            link.sort_order = offset
        if mark_superseded:
            pending.extend(
                (link, key)
                for link in previous
                if link.sop_document_id not in fresh_ids
            )
    for link, _ in pending:
        link.is_deleted = True
        link.removed_reason = REMOVED_BY_OBSOLETE
    await session.flush()
    return pending


async def _resolve_superseded(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    pending: list[tuple[SopSectionItem, CatalogKey]],
    groups: dict[CatalogKey, list[tuple[CatalogEntry, str]]],
    result: dict[str, Any],
) -> None:
    """这次没再出现的旧关联：文件没有别的板块在用 → 过时；还有板块在用 → 只是从这一组移除。"""
    documents_by_id: dict[UUID, SopDocument] = {}
    for chunk in chunks([link.sop_document_id for link, _ in pending]):
        query = await session.execute(
            select(SopDocument).where(SopDocument.id.in_(chunk))
        )
        for document in query.scalars().all():
            documents_by_id[document.id] = document
    used_ids: set[UUID] = set()
    for chunk in chunks([link.sop_document_id for link, _ in pending]):
        query = await session.execute(
            select(SopSectionItem.sop_document_id)
            .where(
                SopSectionItem.sop_document_id.in_(chunk),
                SopSectionItem.is_deleted.is_(False),
            )
            .distinct()
        )
        used_ids.update(row[0] for row in query.all())
    # 编号 → (它原来所在的分组, 这次重新上传的那份文件名)
    retired: dict[str, tuple[CatalogKey, str]] = {}
    for link, key in pending:
        document = documents_by_id[link.sop_document_id]
        if link.sop_document_id in used_ids:
            link.removed_reason = None
            result["detached"].append(
                {
                    "sop_number": document.sop_number,
                    "file_name": document.file_name,
                    "section": key.position_name,
                    "group": group_label(
                        key.subject or None, key.variant or None, SOURCE_UPLOAD
                    ),
                    "file": groups[key][0][1],
                }
            )
        else:
            retired.setdefault(document.sop_number, (key, groups[key][0][1]))
    if not retired:
        return
    outcome = await retire_documents(
        session,
        list(retired),
        reason=SUPERSEDED_REASON,
        source=SOURCE_UPLOAD,
        user_id=hr_scope.user.id,
    )
    for entry in outcome["documents"]:
        key, filename = retired[entry["sop_number"]]
        result["obsoleted"].append(
            {
                **entry,
                "section": key.position_name,
                "group": group_label(
                    key.subject or None, key.variant or None, SOURCE_UPLOAD
                ),
                "file": filename,
            }
        )


async def import_sop_catalog_files(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    files: Sequence[tuple[str, bytes]],
    *,
    department: str,
    mark_superseded: bool = True,
) -> dict[str, Any]:
    """把一批目录文件导入某个部门，返回各项计数和需要给用户看的明细。"""
    department = department.strip()
    if not department:
        raise HTTPException(400, "请选择这批文件所属的部门")
    if not files:
        raise HTTPException(400, "没有收到文件")
    if len(files) > MAX_FILES:
        raise HTTPException(400, f"一次最多上传 {MAX_FILES} 份文件，请分批上传")
    hr_scope.ensure_dept_writable([department])

    result: dict[str, Any] = {
        "files": len(files),
        "failed": [],
        "entries": 0,
        "linked_new": 0,
        "documents_created": 0,
        "documents_updated": 0,
        "sections_created": [],
        "skipped_obsolete": [],
        "obsoleted": [],
        "detached": [],
        "warnings": [],
    }
    # 解析是纯 CPU，放到线程里，免得一次传几十份时卡住事件循环。
    # 再按「板块 + 对象 + 后缀」归并：同一组可能来自多份文件（文件名只差个编号的两份）
    groups: dict[CatalogKey, list[tuple[CatalogEntry, str]]] = {}
    parsed_files = await asyncio.to_thread(_parse_files, files, department)
    for filename, catalog, error in parsed_files:
        if catalog is None:
            result["failed"].append({"file": filename, "error": error})
            continue
        result["warnings"].extend(
            {"file": filename, "message": warning} for warning in catalog.warnings
        )
        for entry in catalog.entries:
            groups.setdefault(catalog.key, []).append((entry, filename))

    # 命中过时文件库的直接剔除；同一组里重复的编号只留第一条
    obsolete = await obsolete_numbers(
        session,
        [entry.sop_number for entries in groups.values() for entry, _ in entries],
    )
    for key in list(groups):
        kept: list[tuple[CatalogEntry, str]] = []
        seen: set[str] = set()
        for entry, filename in groups[key]:
            if entry.sop_number in obsolete:
                result["skipped_obsolete"].append(_entry(entry, key, filename))
            elif entry.sop_number not in seen:
                seen.add(entry.sop_number)
                kept.append((entry, filename))
        if kept:
            groups[key] = kept
        else:
            del groups[key]
    result["entries"] = sum(len(entries) for entries in groups.values())

    # 板块：部门下已有的复用，没有的新建
    query = await session.execute(
        select(SopSection).where(
            SopSection.department == department,
            SopSection.is_deleted.is_(False),
        )
    )
    sections = {section.name: section for section in query.scalars().all()}
    order_query = await session.execute(
        select(SopSection.sort_order)
        .where(SopSection.department == department)
        .order_by(SopSection.sort_order.desc())
        .limit(1)
    )
    next_order = (order_query.scalar() or 0) + 10
    for key in groups:
        if key.position_name in sections:
            continue
        sections[key.position_name] = SopSection(
            department=department,
            name=key.position_name,
            sort_order=next_order,
            created_by=hr_scope.user.id,
        )
        session.add(sections[key.position_name])
        result["sections_created"].append(key.position_name)
        next_order += 10
    await session.flush()

    documents = await _upsert_documents(session, hr_scope, groups, department, result)
    pending = await _link_groups(
        session,
        hr_scope,
        groups,
        sections,
        documents,
        result,
        mark_superseded,
    )
    if pending:
        await _resolve_superseded(session, hr_scope, pending, groups, result)

    await record_audit_log(
        session,
        action="hr.sop_directory.import",
        user=hr_scope.user,
        resource_type=RESOURCE_TYPE,
        extra={
            "department": department,
            "files": len(files),
            "failed": len(result["failed"]),
            "entries": result["entries"],
            "linked_new": result["linked_new"],
            "documents_created": result["documents_created"],
            "sections_created": result["sections_created"],
            "skipped_obsolete": len(result["skipped_obsolete"]),
            "obsoleted": len(result["obsoleted"]),
            "detached": len(result["detached"]),
            "mark_superseded": mark_superseded,
        },
    )
    return result
