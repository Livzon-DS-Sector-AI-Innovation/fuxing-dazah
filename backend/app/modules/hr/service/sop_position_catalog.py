"""岗位目录清单：读（含按板块并集带出的草稿）、整体保存、导出、批量导出。

一个岗位一份清单。没保存过时按所挂板块文件的并集给草稿（不落库）；保存后清单归岗位自己，
板块再变不自动覆盖——想更新就「重新从板块带出」（重新取草稿）。清单不参与入职培训取数：
入职培训仍按板块并集（sop_directory._position_detail）。数据范围同岗位目录：受限用户只能
看、改授权部门岗位的清单。Word 生成见 position_catalog_list_generator。
"""

import asyncio
from collections.abc import Sequence
from datetime import date
from io import BytesIO
from typing import Any
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import (
    SopPosition,
    SopPositionCatalog,
    SopPositionCatalogItem,
)
from app.modules.hr.schemas.sop_position_catalog import (
    SopPositionCatalogItemInput,
    SopPositionCatalogSave,
)
from app.modules.hr.service import sop_directory as directory_svc
from app.modules.hr.service.position_catalog_list_generator import (
    generate_position_catalog_list_sync,
)
from app.modules.hr.service.training_template_store import (
    load_training_template_bytes,
    render_training_document,
)
from app.platform.audit.service import record_audit_log

TEMPLATE_KEY = "position_catalog_list"
DOC_TITLE = "员工培训目录清单"
SOURCE_SECTION = "section"
# 文件名里不能出现的字符（Windows / macOS 通用），换成下划线
_UNSAFE_FILENAME = str.maketrans({char: "_" for char in '\\/:*?"<>|\r\n\t'})


# ── 取数 ──


def _line(row: SopPositionCatalogItem) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "sop_document_id": str(row.sop_document_id) if row.sop_document_id else None,
        "sop_number": row.sop_number,
        "file_name": row.file_name,
        "section_name": row.section_name,
        "source": row.source,
        "sort_order": row.sort_order,
    }


def _draft_lines(detail: dict[str, Any]) -> list[dict[str, Any]]:
    """岗位文件清单（板块并集，已按文件去重）打平成草稿行：板块按勾选先后、组内按原顺序，来源记板块名。"""
    lines: list[dict[str, Any]] = []
    for group in detail["groups"]:
        for item in group["items"]:
            lines.append(
                {
                    "id": None,
                    "sop_document_id": str(item["sop_document_id"]),
                    "sop_number": item["sop_number"],
                    "file_name": item["file_name"],
                    "section_name": group["section_name"],
                    "source": SOURCE_SECTION,
                    "sort_order": len(lines),
                }
            )
    return lines


async def build_draft(session: AsyncSession, position: SopPosition) -> list[dict[str, Any]]:
    """这个岗位当前的板块并集草稿行（不落库）。"""
    return _draft_lines(await directory_svc._position_detail(session, position))


async def _load_catalog(
    session: AsyncSession, position_id: UUID, *, for_update: bool = False
) -> SopPositionCatalog | None:
    """岗位有效（未软删）的清单；没保存过返回 None。

    for_update 供保存路径用：锁住清单行，两个并发保存排队执行——后到者读到的是前者
    提交后的新版本，比对必不通过（409），不会再都拿同一版本通过（review 2nd-1）。
    """
    stmt = select(SopPositionCatalog).where(
        SopPositionCatalog.position_id == position_id,
        SopPositionCatalog.is_deleted.is_(False),
    )
    if for_update:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def _load_items(
    session: AsyncSession, catalog_id: UUID
) -> list[SopPositionCatalogItem]:
    """清单的有效明细，按清单内顺序。"""
    return list(
        (
            await session.execute(
                select(SopPositionCatalogItem)
                .where(
                    SopPositionCatalogItem.catalog_id == catalog_id,
                    SopPositionCatalogItem.is_deleted.is_(False),
                )
                .order_by(
                    SopPositionCatalogItem.sort_order,
                    SopPositionCatalogItem.created_at,
                    SopPositionCatalogItem.id,
                )
            )
        )
        .scalars()
        .all()
    )


async def _payload(
    session: AsyncSession,
    position: SopPosition,
    *,
    items: list[dict[str, Any]],
    is_saved: bool,
    training_category: str | None,
    version: int = 0,
) -> dict[str, Any]:
    counts = await directory_svc._position_link_counts(session, [position.id])
    return {
        "position": directory_svc._position_dict(
            position, *counts.get(position.id, (0, 0))
        ),
        "is_saved": is_saved,
        "training_category": training_category,
        "items": items,
        # 乐观版本（review 9）：保存时原样带回（base_version），后端对不上就 409
        "version": version,
    }


async def get_position_catalog(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    position_id: UUID,
    *,
    draft: bool = False,
) -> dict[str, Any]:
    """岗位清单。draft=False：保存过用保存的明细，没保存过给板块并集的草稿；
    draft=True：一律给当前的板块并集（「重新从板块带出」），保存状态和培训类别照实返回。"""
    position = await directory_svc._get_position(session, position_id)
    hr_scope.ensure_can_access_department(position.department)
    catalog = await _load_catalog(session, position.id)
    if catalog is None:
        items, category = await build_draft(session, position), None
    elif draft:
        items, category = await build_draft(session, position), catalog.training_category
    else:
        items, category = (
            [_line(row) for row in await _load_items(session, catalog.id)],
            catalog.training_category,
        )
    return await _payload(
        session, position, items=items, is_saved=catalog is not None,
        training_category=category,
        version=catalog.version if catalog else 0,
    )


async def list_training_categories(session: AsyncSession) -> list[str]:
    """已保存的清单上用过的培训类别（去重），给手填框做联想选项。"""
    rows = await session.execute(
        select(SopPositionCatalog.training_category)
        .where(
            SopPositionCatalog.is_deleted.is_(False),
            SopPositionCatalog.training_category.is_not(None),
        )
        .distinct()
    )
    return sorted({text.strip() for text in rows.scalars() if text and text.strip()})


# ── 保存 ──


def _normalize_lines(items: Sequence[SopPositionCatalogItemInput]) -> list[dict[str, Any]]:
    """去空白并逐行校验：文件名称必填（行号从 1 起，报给界面）。"""
    lines: list[dict[str, Any]] = []
    for index, item in enumerate(items, start=1):
        file_name = item.file_name.strip()
        if not file_name:
            raise HTTPException(400, f"第 {index} 行的文件名称不能为空")
        lines.append(
            {
                "id": item.id,
                "sop_document_id": item.sop_document_id,
                "sop_number": item.sop_number.strip(),
                "file_name": file_name,
                "section_name": (item.section_name or "").strip() or None,
                "source": item.source,
            }
        )
    return lines


async def save_position_catalog(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    position_id: UUID,
    payload: SopPositionCatalogSave,
) -> dict[str, Any]:
    """整体保存岗位清单（全量替换）：培训类别 + 明细。

    明细带 id 的是已有行（含软删的历史行，原样复活并改内容 / 位置），不带的是新增；不在这次
    保存里的有效行软删。保存后清单就归岗位自己，板块再变不跟着动。

    乐观版本（review 2nd-1 收口）：入参 base_version 必填（打开时的 version；打开时还没
    保存过传 "draft"）。并发防护靠三层——
    1. 先锁岗位行（与删除岗位互斥：删除先提交则这里 404，不再往已删岗位挂明细）；
    2. 再锁清单行（FOR UPDATE，两个保存排队，后到者读到前者提交后的版本）；
    3. 版本比对 + 唯一索引兜底，对不上 409 让他重新加载。
    不传版本 pydantic 直接 422：接口随本 PR 新增，没有旧客户端可兼容。
    """
    position = await directory_svc._get_position(session, position_id, for_update=True)
    hr_scope.ensure_dept_writable([position.department])
    lines = _normalize_lines(payload.items)

    catalog = await _load_catalog(session, position.id, for_update=True)
    if payload.base_version == "draft":
        # 打开时还没保存过（草稿）：现在库里已经有保存的清单 = 打开之后别人先存了
        if catalog is not None:
            raise HTTPException(409, "这份清单刚被别人保存过，请重新加载后再改")
    elif catalog is None or catalog.version != payload.base_version:
        # 打开后清单被别人保存过（版本对不上）或被删（岗位删连带，正常走不到，兜底）
        raise HTTPException(409, "这份清单刚被别人保存过，请重新加载后再改")
    history: dict[UUID, SopPositionCatalogItem] = {}
    if catalog is None:
        catalog = SopPositionCatalog(
            # version 语义 = 已保存次数：首存从 0 起步，收尾统一 +1 后为 1（草稿恒 0）
            position_id=position.id, created_by=hr_scope.user.id, version=0
        )
        session.add(catalog)
        # 先落清单行拿到 id（INSERT 走 RETURNING，id 回填），明细才挂得上去；
        # 两个人同时第一次保存同一个岗位——唯一索引兜底，冲突转 409（flush 在 try 里）
        try:
            await session.flush()
        except IntegrityError:
            raise HTTPException(409, "这份清单刚被别人保存过，请重新加载后再改")
    else:
        # 这个清单下的全部明细，含软删的历史行：带 id 的行原样复活并改内容 / 位置
        history = {
            row.id: row
            for row in (
                await session.execute(
                    select(SopPositionCatalogItem).where(
                        SopPositionCatalogItem.catalog_id == catalog.id
                    )
                )
            ).scalars()
        }

    # 同一行 id 传了两次时，第二次按新增处理，免得两行内容写到同一行上互相覆盖
    reused: set[UUID] = set()
    for order, line in enumerate(lines):
        line_id: UUID | None = line["id"]
        row = (
            history.get(line_id)
            if line_id is not None and line_id not in reused
            else None
        )
        if row is None:
            row = SopPositionCatalogItem(catalog_id=catalog.id, created_by=hr_scope.user.id)
            session.add(row)
        else:
            reused.add(row.id)
        row.sop_document_id = line["sop_document_id"]
        row.sop_number = line["sop_number"]
        row.file_name = line["file_name"]
        row.section_name = line["section_name"]
        row.source = line["source"]
        row.sort_order = order
        row.is_deleted = False
    # 不在这次保存里的有效行软删
    for row in history.values():
        if not row.is_deleted and row.id not in reused:
            row.is_deleted = True

    category = (payload.training_category or "").strip() or None
    catalog.training_category = category
    catalog.updated_by = hr_scope.user.id
    # 每次保存显式 +1（review 2nd-1）：updated_at 靠 onupdate，只改明细、表头没变时行不发
    # UPDATE、版本会原地不动；version 变了 ORM 必发 UPDATE，版本必然前进
    catalog.version = (catalog.version or 0) + 1
    try:
        await session.flush()
    except IntegrityError:
        # 两个人同时第一次保存同一个岗位的清单——唯一索引兜底，冲突转 409（文案统一，
        # 前端按「重新加载」给重新加载入口）
        raise HTTPException(409, "这份清单刚被别人保存过，请重新加载后再改")
    await record_audit_log(
        session,
        action="hr.sop_directory.catalog.save",
        user=hr_scope.user,
        resource_type=directory_svc.RESOURCE_TYPE,
        extra={
            "id": str(position.id),
            "department": position.department,
            "name": position.name,
            "training_category": category,
            "items": len(lines),
        },
    )
    # UPDATE 后 updated_at 不回填到内存对象，按规矩重新查一次再返回
    return await get_position_catalog(session, hr_scope, position_id)


async def soft_delete_position_catalog(session: AsyncSession, position_id: UUID) -> None:
    """删除岗位时连带软删它的清单和明细；没保存过清单就什么都不做。"""
    catalog = await _load_catalog(session, position_id)
    if catalog is None:
        return
    await session.execute(
        update(SopPositionCatalogItem)
        .where(
            SopPositionCatalogItem.catalog_id == catalog.id,
            SopPositionCatalogItem.is_deleted.is_(False),
        )
        .values(is_deleted=True)
    )
    catalog.is_deleted = True
    await session.flush()


# ── 导出 ──


def _export_filename(position: SopPosition) -> str:
    return f"{DOC_TITLE}_{position.department}_{position.name}.docx".translate(
        _UNSAFE_FILENAME
    )


def _export_data(
    position: SopPosition,
    training_category: str | None,
    lines: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "department": position.department,
        "position_name": position.name,
        "training_category": training_category or "",
        "items": [
            {"sop_number": line["sop_number"], "file_name": line["file_name"]}
            for line in lines
        ],
    }


async def export_position_catalog(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    position_id: UUID,
) -> tuple[BytesIO, str]:
    """导出一个岗位的「员工培训目录清单」（Word）：保存过用保存的明细，没保存过按板块并集现算。

    没有明细时 400 点名，不给一份只有表头的空清单。
    """
    position = await directory_svc._get_position(session, position_id)
    hr_scope.ensure_can_access_department(position.department)
    catalog = await _load_catalog(session, position.id)
    if catalog is None:
        lines, category = await build_draft(session, position), None
    else:
        lines, category = (
            [_line(row) for row in await _load_items(session, catalog.id)],
            catalog.training_category,
        )
    if not lines:
        raise HTTPException(400, f"「{position.name}」的清单没有明细，未生成")
    data = _export_data(position, category, lines)
    buffer = await render_training_document(
        session, TEMPLATE_KEY,
        lambda template_bytes: generate_position_catalog_list_sync(
            data, template_bytes=template_bytes
        ),
    )
    return buffer, _export_filename(position)


def _zip_catalogs(
    template_bytes: bytes, jobs: Sequence[tuple[str, dict[str, Any]]]
) -> BytesIO:
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for filename, data in jobs:
            archive.writestr(
                filename,
                generate_position_catalog_list_sync(
                    data, template_bytes=template_bytes
                ).read(),
            )
    buffer.seek(0)
    return buffer


async def export_position_catalogs_batch(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    department: str | None = None,
    keyword: str | None = None,
    state: str | None = None,
) -> tuple[BytesIO, str]:
    """批量导出：筛选（部门 / 关键词 / 挂板块状态 / 数据范围）与岗位列表同一口径，每个岗位
    一份，打包 zip。

    保存过清单的用保存的明细，没保存过的按板块并集现算；没有明细的岗位不进压缩包。
    state=linked / unlinked 与列表页的状态筛选同口径（review 23：导出不能比列表多出岗位）。
    逐份生成是同步的 CPU 活，放线程里跑，不卡事件循环。
    """
    listed = await directory_svc.list_sop_positions(session, hr_scope, department, keyword)
    if state in ("linked", "unlinked"):
        listed = [
            item for item in listed
            if (int(item["section_count"] or 0) > 0) == (state == "linked")
        ]
    if not listed:
        raise HTTPException(400, "没有符合条件的岗位，未生成")
    rows_by_id = {
        row.id: row
        for row in (
            await session.execute(
                select(SopPosition).where(
                    SopPosition.id.in_([UUID(item["id"]) for item in listed])
                )
            )
        ).scalars()
    }
    positions = [rows_by_id[UUID(item["id"])] for item in listed]
    catalogs_by_position = {
        catalog.position_id: catalog
        for catalog in (
            await session.execute(
                select(SopPositionCatalog).where(
                    SopPositionCatalog.position_id.in_([row.id for row in positions]),
                    SopPositionCatalog.is_deleted.is_(False),
                )
            )
        ).scalars()
    }
    items_by_catalog: dict[UUID, list[SopPositionCatalogItem]] = {}
    if catalogs_by_position:
        for row in (
            await session.execute(
                select(SopPositionCatalogItem)
                .where(
                    SopPositionCatalogItem.catalog_id.in_(
                        [catalog.id for catalog in catalogs_by_position.values()]
                    ),
                    SopPositionCatalogItem.is_deleted.is_(False),
                )
                .order_by(
                    SopPositionCatalogItem.sort_order,
                    SopPositionCatalogItem.created_at,
                    SopPositionCatalogItem.id,
                )
            )
        ).scalars():
            items_by_catalog.setdefault(row.catalog_id, []).append(row)

    jobs: list[tuple[str, dict[str, Any]]] = []
    # 没保存过清单的岗位统一按板块并集现算草稿：两条查询批量预取（review 24），
    # 别每个岗位各查两轮
    unsaved = [row for row in positions if row.id not in catalogs_by_position]
    drafts = {
        position_id: _draft_lines(detail)
        for position_id, detail in (
            await directory_svc.position_details_batch(session, unsaved)
        ).items()
    }
    for position in positions:
        catalog = catalogs_by_position.get(position.id)
        if catalog is None:
            lines, category = drafts.get(position.id, []), None
        else:
            lines, category = (
                [_line(row) for row in items_by_catalog.get(catalog.id, [])],
                catalog.training_category,
            )
        if lines:
            jobs.append((_export_filename(position), _export_data(position, category, lines)))
    if not jobs:
        raise HTTPException(400, "筛选出的岗位都没有清单明细，未生成")

    template_bytes, _source = await load_training_template_bytes(session, TEMPLATE_KEY)
    buffer = await asyncio.to_thread(_zip_catalogs, template_bytes, jobs)
    scope = (department or "全部岗位").translate(_UNSAFE_FILENAME)
    return buffer, f"{DOC_TITLE}_{scope}_{date.today():%Y%m%d}.zip"
