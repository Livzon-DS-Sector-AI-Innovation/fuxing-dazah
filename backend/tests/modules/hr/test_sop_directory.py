"""SOP 目录（重制）：上传导入、过时文件库、文件板块、SOP 主数据、权限与数据范围。

目录文件用 python-docx 现做成 .docx，一律经上传接口走完整链路（解析对 .doc / .docx 一视同仁，
旧版 .doc 的直读在 test_sop_directory_parser 里单独测）。文件名按 QA 下发的习惯写：
「文件目录(部门简称+编号-板块-对象) -中英文[后缀].docx」。
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from typing import Any

import pytest
from docx import Document
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import app.modules.hr.service.sop_directory_import as sop_directory_import
from app.main import app
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import (
    HrPosition,
    SopDocument,
    SopPosition,
    SopPositionSection,
    SopSection,
    SopSectionItem,
    TrainingRosterProfile,
)
from app.modules.hr.service.sop_directory import import_org_positions
from app.modules.hr.service.sop_directory_obsolete import documents_by_number
from app.modules.hr.service.sop_directory_parser import CatalogEntry, CatalogKey
from app.platform.audit.models import AuditLog
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand, _test_session_factory
from tests.modules.hr.support import as_role, use_scope

IMPORT = "/api/v1/hr/sop-catalog/import"
SECTIONS = "/api/v1/hr/sop-catalog/sections"
DIRECTORY = "/api/v1/hr/sop-catalog/directory"
DOCUMENTS = "/api/v1/hr/sop-catalog/documents"
OBSOLETE = "/api/v1/hr/sop-catalog/obsolete"
ROSTER_EDIT_OPTIONS = "/api/v1/hr/employee-sync/training-roster/edit-options"

# 测试用编号的部门段用 98：真实目录里没有这个部门代号，不会和库里已有的数据撞编号
_SERIAL_BASE = int(_rand(), 16) % 8000 + 1000
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


# ── 造数据 ──


def _sop(offset: int, version: str | None = None) -> str:
    """标准文件编号：部门段 98，流水号在本次运行的随机起点上递增，可带版本段。"""
    return f"SOP.98.{_SERIAL_BASE + offset:04d}" + (f".{version}" if version else "")


def _rec(offset: int, version: str | None = None) -> str:
    """记录编号（REC），流水号规则同 _sop。"""
    return f"REC.98.{_SERIAL_BASE + offset:04d}" + (f".{version}" if version else "")


def _file_name(offset: int) -> str:
    """第 offset 号测试文件的名称。"""
    return f"第{offset:02d}号测试文件"


def _dept() -> str:
    """一个只属于本用例的部门名。"""
    return _rand("测试部")


def _catalog(title: str, sections: dict[str, list[tuple[str, str]]]) -> bytes:
    """做一份 GMP 文件目录（.docx）：标题行 + 表头 + 若干分节 + 数据行。

    sections：分节名（标准文件 / 记录）→ [(文件名称, 编号), ...]。文件名称里用换行隔开中文和英文，
    读出来是同格里的两段（真实目录里中英文名就是这样排的）。
    """
    document = Document()
    table = document.add_table(rows=0, cols=4)
    head = table.add_row().cells
    head[0].merge(head[3]).text = title
    for cell, text in zip(
        table.add_row().cells, ("序号", "文件名称", "文件编号", "生效日期"), strict=True
    ):
        cell.text = text
    for section, entries in sections.items():
        cells = table.add_row().cells
        cells[0].merge(cells[3]).text = f"{section}\nSection"
        for index, (name, number) in enumerate(entries, start=1):
            cells = table.add_row().cells
            cells[0].text = str(index)
            cells[1].text = name
            cells[2].text = number
            cells[3].text = "2026年06月05日"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _filename(position: str, subject: str = "", suffix: str = "") -> str:
    """按 QA 的命名习惯造目录文件名；suffix 是「中英文」之后的后缀（A线 / REC）。"""
    inner = "-".join(part for part in ("测试部47", position, subject) if part)
    return f"文件目录({inner}) -中英文{suffix}.docx"


def _standard(*entries: str | tuple[str, str]) -> dict[str, list[tuple[str, str]]]:
    """只有一个「标准文件」分节的目录内容。每项是编号（名称自动编号）或 (名称, 编号)。"""
    rows = [
        (entry, _file_name(index)) if isinstance(entry, str) else entry
        for index, entry in enumerate(entries, start=1)
    ]
    return {"标准文件": rows}


# ── 调接口 ──


async def _import(
    client: AsyncClient,
    department: str,
    files: list[tuple[str, bytes]],
    *,
    mark_superseded: bool = True,
) -> dict[str, Any]:
    """经上传接口导入一批目录文件，返回 data；状态码不是 200 直接让用例失败。"""
    res = await client.post(
        IMPORT,
        data={
            "department": department,
            "mark_superseded": str(mark_superseded).lower(),
        },
        files=[
            ("files", (name, content, "application/octet-stream"))
            for name, content in files
        ],
    )
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()["data"]
    return data


async def _sections(
    client: AsyncClient, department: str | None = None
) -> list[dict[str, Any]]:
    """板块列表；给了部门就只看那个部门。"""
    res = await client.get(SECTIONS, params={"department": department})
    assert res.status_code == 200, res.text
    data: list[dict[str, Any]] = res.json()["data"]
    return data


async def _detail(client: AsyncClient, section_id: str) -> dict[str, Any]:
    """板块详情（板块 + 分好组的文件）。"""
    res = await client.get(f"{SECTIONS}/{section_id}")
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()["data"]
    return data


async def _labels(client: AsyncClient, section_id: str) -> list[str]:
    """板块详情里各分组的名字，按先后。"""
    return [group["label"] for group in (await _detail(client, section_id))["groups"]]


def _numbers(detail: dict[str, Any]) -> list[str]:
    """板块详情里全部文件的编号，按分组、组内顺序打平。"""
    return [item["sop_number"] for group in detail["groups"] for item in group["items"]]


async def _documents(client: AsyncClient, **params: Any) -> list[dict[str, Any]]:
    """SOP 主数据列表（按条件筛，分页拉全）。"""
    rows: list[dict[str, Any]] = []
    page = 1
    while True:
        res = await client.get(
            DOCUMENTS, params={**params, "page": page, "page_size": 200}
        )
        assert res.status_code == 200, res.text
        body = res.json()
        rows.extend(body["data"])
        if len(rows) >= body["meta"]["total"]:
            return rows
        page += 1


async def _document(client: AsyncClient, number: str) -> dict[str, Any] | None:
    """SOP 主数据里某个编号的那一行；不在目录里返回 None。"""
    return next(
        (
            row
            for row in await _documents(client, keyword=number)
            if row["sop_number"] == number
        ),
        None,
    )


async def _row(client: AsyncClient, number: str) -> dict[str, Any]:
    """SOP 主数据里某个编号的那一行；用例写到这里时它必须还在目录里。"""
    row = await _document(client, number)
    assert row is not None, f"{number} 不在 SOP 目录里"
    return row


async def _items(
    db: AsyncSession, *, section_id: str | None = None, sop_number: str | None = None
) -> list[SopSectionItem]:
    """直接查库：某个板块下、或某个编号上的全部关联行（含已软删的）。"""
    stmt = select(SopSectionItem)
    if section_id:
        stmt = stmt.where(SopSectionItem.section_id == section_id)
    if sop_number:
        stmt = stmt.join(
            SopDocument, SopDocument.id == SopSectionItem.sop_document_id
        ).where(SopDocument.sop_number == sop_number)
    return list((await db.execute(stmt)).scalars().all())


async def _add_obsolete(
    client: AsyncClient, numbers: list[str], **extra: Any
) -> dict[str, Any]:
    """手工登记过时编号，返回 data。"""
    res = await client.post(OBSOLETE, json={"numbers": numbers, **extra})
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()["data"]
    return data


async def _obsolete(client: AsyncClient, **params: Any) -> list[dict[str, Any]]:
    """过时文件库列表（按条件筛）。"""
    res = await client.get(OBSOLETE, params=params)
    assert res.status_code == 200, res.text
    data: list[dict[str, Any]] = res.json()["data"]
    return data


# ══ 上传导入 ══


async def test_import_builds_sections_groups_and_documents(
    client: AsyncClient,
) -> None:
    """测试目标：上传一批目录文件后，板块、适用对象分组、文件主数据都按文件建出来——同一板块的
    两份目录（两个适用对象）落到同一个板块下的两个分组；「标准文件」「记录」两个分节的文件都入库
    并用文件类型区分；编号去掉版本段入库、版本单独记，中英文件名各归各位。"""
    dept = _dept()
    file_tei = _catalog(
        "发酵生产：替考拉宁",
        {
            "标准文件": [
                (f"{_file_name(1)}\nTeicoplanin Fermentation Process", _sop(1, "003"))
            ],
            "记录": [(_file_name(2), _rec(2, "001"))],
        },
    )
    file_rap = _catalog("发酵生产：雷帕霉素", _standard((_file_name(3), _sop(3))))

    data = await _import(
        client,
        dept,
        [
            (_filename("发酵生产（二）", "替考拉宁"), file_tei),
            (_filename("发酵生产（二）", "雷帕霉素"), file_rap),
        ],
    )

    assert data["failed"] == [] and data["warnings"] == []
    assert (data["files"], data["entries"]) == (2, 3)
    assert data["sections_created"] == ["发酵生产（二）"]
    assert (data["documents_created"], data["linked_new"]) == (3, 3)
    assert data["skipped_obsolete"] == [] and data["obsoleted"] == []

    positions = await _sections(client, dept)
    assert [(p["name"], p["item_count"], p["group_count"]) for p in positions] == [
        ("发酵生产（二）", 3, 2)
    ]
    detail = await _detail(client, positions[0]["id"])
    assert [(g["label"], g["source"]) for g in detail["groups"]] == [
        ("替考拉宁", "upload"),
        ("雷帕霉素", "upload"),
    ]
    teicoplanin, rapamycin = (group["items"] for group in detail["groups"])
    assert [(i["sop_number"], i["file_type"], i["version"]) for i in teicoplanin] == [
        (_sop(1), "标准文件", "003"),
        (_rec(2), "记录", "001"),
    ]
    assert teicoplanin[0]["effective_date"] == "2026-06-05"
    assert teicoplanin[0]["file_name"] == _file_name(1)
    assert teicoplanin[0]["file_name_en"] == "Teicoplanin Fermentation Process"
    assert teicoplanin[1]["file_name_en"] is None
    assert [i["sop_number"] for i in rapamycin] == [_sop(3)]

    rows = await _documents(client, department=dept)
    assert {r["sop_number"] for r in rows} == {_sop(1), _rec(2), _sop(3)}
    assert all(r["section_count"] == 1 for r in rows)


async def test_reimport_is_idempotent_and_suffix_variants_stay_separate(
    client: AsyncClient,
) -> None:
    """测试目标：同一份目录原样再传一遍，不新增文件、板块、关联（重复上传无副作用）；文件名带后缀的
    另一份（-A线）是同一板块同一对象的另一个变体，自成一组，不顶掉没有后缀的那组。"""
    dept = _dept()
    base_name = _filename("发酵生产（二）", "替考拉宁")
    base = _catalog("发酵生产：替考拉宁", _standard(_sop(1), _sop(2)))

    first = await _import(client, dept, [(base_name, base)])
    assert (first["documents_created"], first["linked_new"]) == (2, 2)

    again = await _import(client, dept, [(base_name, base)])
    assert (again["documents_created"], again["documents_updated"]) == (0, 0)
    assert (again["linked_new"], again["entries"]) == (0, 2)
    assert again["sections_created"] == [] and again["obsoleted"] == []
    assert len(await _sections(client, dept)) == 1

    line_a = _catalog("发酵生产：替考拉宁", _standard(_sop(3)))
    variant = await _import(
        client, dept, [(_filename("发酵生产（二）", "替考拉宁", " -A线"), line_a)]
    )
    assert variant["sections_created"] == [] and variant["documents_created"] == 1

    position = (await _sections(client, dept))[0]
    assert (position["item_count"], position["group_count"]) == (3, 2)
    groups = (await _detail(client, position["id"]))["groups"]
    assert [g["label"] for g in groups] == ["替考拉宁", "替考拉宁（A线）"]
    assert [[i["sop_number"] for i in g["items"]] for g in groups] == [
        [_sop(1), _sop(2)],
        [_sop(3)],
    ]


async def test_import_skips_numbers_in_obsolete_library(client: AsyncClient) -> None:
    """测试目标：过时文件库里的编号，上传目录时直接剔除——不入 SOP 主数据、不挂到板块上，并在导入
    结果里列出剔了什么（哪份文件、哪个板块哪一组）；登记时小写、带版本号的编号同样算命中。"""
    dept = _dept()
    outcome = await _add_obsolete(client, [f"{_sop(1).lower()}.003"], reason="工艺作废")
    assert outcome["registered"] == 1

    catalog_name = _filename("发酵生产（二）", "替考拉宁")
    data = await _import(
        client,
        dept,
        [
            (
                catalog_name,
                _catalog("发酵生产：替考拉宁", _standard(_sop(1, "005"), _sop(2))),
            )
        ],
    )

    assert data["skipped_obsolete"] == [
        {
            "sop_number": _sop(1),
            "file_name": _file_name(1),
            "section": "发酵生产（二）",
            "group": "替考拉宁",
            "file": catalog_name,
        }
    ]
    assert (data["entries"], data["documents_created"]) == (1, 1)
    assert await _document(client, _sop(1)) is None
    position = (await _sections(client, dept))[0]
    assert _numbers(await _detail(client, position["id"])) == [_sop(2)]


async def test_concurrent_import_reuses_winning_transaction_row(
    db_session: AsyncSession,
    test_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试目标：两个并发导入同时带入同一个新编号，后到的一方撞 sop_documents 编号唯一索引后
    按保存点兜底：不抛错，改用并发赢家已提交的那一行复用合并（库里仍只有一行），本次写入的
    非空字段合并进去、赢家的空部门补齐，计数从 created 退回、记到 updated。"""
    number = _sop(9)
    # 并发赢家：另一个会话把这个新编号真实提交进库（回滚救不回已提交的行，测完物理删除）
    async with _test_session_factory() as other:
        winner = SopDocument(sop_number=number, file_name="并发赢家先到的行")
        other.add(winner)
        await other.flush()
        winner_id = winner.id
        await other.commit()

    # 复刻竞态时序：_upsert_documents 的初始读取发生在赢家提交之前（查不到它），
    # flush 才撞上唯一索引；恢复分支里的第二次读取照常走真查询
    real_documents_by_number = documents_by_number
    first_read = True

    async def staged_documents_by_number(
        session: AsyncSession, numbers: Sequence[str]
    ) -> dict[str, SopDocument]:
        """第一次调用返回空（赢家还不可见），之后委托真查询。"""
        nonlocal first_read
        if first_read:
            first_read = False
            return {}
        return await real_documents_by_number(session, numbers)

    monkeypatch.setattr(sop_directory_import, "documents_by_number", staged_documents_by_number)

    hr_scope = HrAccessContext(
        user=test_user,
        data_scope="all",
        department=None,
        employee_number=test_user.employee_no,
    )
    entry = CatalogEntry(sop_number=number, file_name="后到的目录行", version="002")
    groups: dict[CatalogKey, list[tuple[CatalogEntry, str]]] = {
        CatalogKey(position_name="并发板块", subject="并发对象"): [(entry, "目录文件.docx")],
    }
    result: dict[str, Any] = {"documents_created": 0, "documents_updated": 0}

    documents = await sop_directory_import._upsert_documents(
        db_session, hr_scope, groups, "并发导入部", result
    )

    # 不抛错即走到这里：复用的是赢家那一行，不是自己新建又被保存点回滚的那行
    assert documents[number].id == winner_id
    assert (documents[number].file_name, documents[number].version) == ("后到的目录行", "002")
    assert documents[number].department == "并发导入部"  # 赢家没填部门，本次上传补齐
    assert result == {"documents_created": 0, "documents_updated": 1}
    total = (await db_session.execute(
        select(func.count()).select_from(SopDocument).where(SopDocument.sop_number == number)
    )).scalar()
    assert total == 1

    # 收尾：先回滚本事务（释放赢家行上的更新锁），再物理删掉真实提交的那一行
    await db_session.rollback()
    async with _test_session_factory() as cleanup:
        await cleanup.execute(delete(SopDocument).where(SopDocument.sop_number == number))
        await cleanup.commit()


# ══ 重新上传比对 ══


async def test_reupload_retires_files_that_disappeared(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """测试目标：重新上传同一份目录（板块 + 对象 + 后缀都相同）时，旧版有、新版没有的文件按过时处理——
    从板块移除、从 SOP 目录剔除、进过时文件库并标明是重新上传识别的；新旧都有的文件更新成新版本。
    剔除时在关联行上留记号，之后移出过时库才恢复得回来。"""
    dept = _dept()
    catalog_name = _filename("发酵生产（二）", "替考拉宁")
    await _import(
        client,
        dept,
        [(catalog_name, _catalog("发酵生产：替考拉宁", _standard(_sop(1), _sop(2))))],
    )

    data = await _import(
        client,
        dept,
        [
            (
                catalog_name,
                _catalog("发酵生产：替考拉宁", _standard(_sop(2, "004"), _sop(3))),
            )
        ],
    )

    assert data["detached"] == []
    assert data["obsoleted"] == [
        {
            "sop_number": _sop(1),
            "file_name": _file_name(1),
            "department": dept,
            "section": "发酵生产（二）",
            "group": "替考拉宁",
            "file": catalog_name,
        }
    ]
    assert data["documents_updated"] == 1
    assert await _document(client, _sop(1)) is None
    assert (await _row(client, _sop(2)))["version"] == "004"
    assert (await _row(client, _sop(3)))["section_count"] == 1

    position = (await _sections(client, dept))[0]
    assert _numbers(await _detail(client, position["id"])) == [_sop(2), _sop(3)]
    assert position["item_count"] == 2

    library = await _obsolete(client, department=dept)
    assert [
        (r["sop_number"], r["source"], r["reason"], r["file_name"]) for r in library
    ] == [(_sop(1), "upload", "重新上传目录后不再出现", _file_name(1))]

    removed = await _items(db_session, sop_number=_sop(1))
    assert [(row.is_deleted, row.removed_reason) for row in removed] == [
        (True, "obsolete")
    ]


async def test_reupload_only_detaches_files_other_sections_still_use(
    client: AsyncClient,
) -> None:
    """测试目标：重新上传后消失的文件，别的板块还在用的不能进过时文件库——只是从这个板块的这一组
    移除；文件仍留在 SOP 目录、仍挂在另一个板块上。是不是过时，看的是还有没有板块在用。"""
    dept = _dept()
    catalog_name = _filename("发酵生产（二）", "替考拉宁")
    await _import(
        client,
        dept,
        [
            (catalog_name, _catalog("发酵生产：替考拉宁", _standard(_sop(1), _sop(2)))),
            (
                _filename("提炼生产", "雷帕霉素"),
                _catalog("提炼生产：雷帕霉素", _standard(_sop(1), _sop(3))),
            ),
        ],
    )

    data = await _import(
        client,
        dept,
        [(catalog_name, _catalog("发酵生产：替考拉宁", _standard(_sop(2))))],
    )

    assert data["obsoleted"] == []
    assert data["detached"] == [
        {
            "sop_number": _sop(1),
            "file_name": _file_name(1),
            "section": "发酵生产（二）",
            "group": "替考拉宁",
            "file": catalog_name,
        }
    ]
    assert await _obsolete(client, department=dept) == []
    assert (await _row(client, _sop(1)))["section_count"] == 1

    by_name = {p["name"]: p for p in await _sections(client, dept)}
    assert _numbers(await _detail(client, by_name["发酵生产（二）"]["id"])) == [_sop(2)]
    assert _numbers(await _detail(client, by_name["提炼生产"]["id"])) == [
        _sop(1),
        _sop(3),
    ]


async def test_reupload_leaves_manually_added_files_alone(client: AsyncClient) -> None:
    """测试目标：SOP 文件管理员在板块上手工添加的文件不属于任何一份目录文件，重新上传时不参与比对——
    目录里没有它也不会被当成过时；手工添加时选了已有适用对象的，和上传带入的文件显示在同一组。"""
    dept = _dept()
    catalog_name = _filename("发酵生产（二）", "替考拉宁")
    await _import(
        client,
        dept,
        [(catalog_name, _catalog("发酵生产：替考拉宁", _standard(_sop(1), _sop(2))))],
    )
    await _import(
        client,
        dept,
        [
            (
                _filename("提炼生产", "雷帕霉素"),
                _catalog("提炼生产：雷帕霉素", _standard(_sop(3), _sop(4))),
            )
        ],
    )
    section_id = {p["name"]: p["id"] for p in await _sections(client, dept)}[
        "发酵生产（二）"
    ]
    shared_id = (await _row(client, _sop(3)))["id"]
    loose_id = (await _row(client, _sop(4)))["id"]
    for document_id, subject in ((shared_id, "替考拉宁"), (loose_id, None)):
        res = await client.post(
            f"{SECTIONS}/{section_id}/items",
            json={"sop_document_ids": [document_id], "subject": subject},
        )
        assert res.status_code == 200, res.text
        assert res.json()["meta"]["added"] == 1

    data = await _import(
        client,
        dept,
        [(catalog_name, _catalog("发酵生产：替考拉宁", _standard(_sop(1))))],
    )

    assert [o["sop_number"] for o in data["obsoleted"]] == [_sop(2)]
    assert data["detached"] == []
    groups = (await _detail(client, section_id))["groups"]
    assert [
        (g["label"], g["source"], [i["sop_number"] for i in g["items"]]) for g in groups
    ] == [
        ("替考拉宁", "upload", [_sop(1), _sop(3)]),
        ("手工添加", "manual", [_sop(4)]),
    ]
    assert [i["source"] for i in groups[0]["items"]] == ["upload", "manual"]
    assert await _document(client, _sop(3)) is not None
    assert await _document(client, _sop(4)) is not None


async def test_reupload_without_comparison_keeps_previous_files(
    client: AsyncClient,
) -> None:
    """测试目标：导入时不勾「重新上传比对」，旧版有、新版没有的文件原地保留——既不从板块移除，
    也不进过时文件库（上传补充件、不是整套替换时用）。"""
    dept = _dept()
    catalog_name = _filename("发酵生产（二）", "替考拉宁")
    await _import(
        client,
        dept,
        [(catalog_name, _catalog("发酵生产：替考拉宁", _standard(_sop(1), _sop(2))))],
    )

    data = await _import(
        client,
        dept,
        [(catalog_name, _catalog("发酵生产：替考拉宁", _standard(_sop(2), _sop(3))))],
        mark_superseded=False,
    )

    assert data["obsoleted"] == [] and data["detached"] == []
    position = (await _sections(client, dept))[0]
    assert position["item_count"] == 3
    # 这次目录里的按目录顺序排在前面，上次留下的排在后面
    assert _numbers(await _detail(client, position["id"])) == [
        _sop(2),
        _sop(3),
        _sop(1),
    ]
    assert await _obsolete(client, department=dept) == []


async def test_broken_file_does_not_block_the_rest_and_bad_input_is_rejected(
    client: AsyncClient,
) -> None:
    """测试目标：一批里有一份读不出来的文件，其余的照常导入，读不出的那份在结果里给出中文原因；
    扩展名不对的、空文件、一次超过 100 份、没选部门的，整批 400 且不写入任何数据。"""
    dept = _dept()
    good = _catalog("发酵生产：替考拉宁", _standard(_sop(1)))

    data = await _import(
        client,
        dept,
        [
            ("损坏.doc", _OLE_MAGIC + b"not a real compound document"),
            (_filename("发酵生产（二）", "替考拉宁"), good),
        ],
    )

    assert data["failed"] == [{"file": "损坏.doc", "error": "不是有效的 Word 文档"}]
    assert (data["files"], data["documents_created"]) == (2, 1)

    clean = _dept()  # 被拒的几批都往一个还没导入过的部门里传，传完它应该还是空的
    rejected = [
        ([("目录.pdf", b"%PDF-1.4")], clean, True),
        ([("空文件.docx", b"")], clean, True),
        ([(f"文件{i}.docx", b"x") for i in range(101)], clean, True),
        ([(_filename("发酵生产（二）", "替考拉宁"), good)], "  ", True),
    ]
    for files, department, mark_superseded in rejected:
        res = await client.post(
            IMPORT,
            data={
                "department": department,
                "mark_superseded": str(mark_superseded).lower(),
            },
            files=[
                ("files", (name, content, "application/octet-stream"))
                for name, content in files
            ],
        )
        assert res.status_code == 400, (files[0][0], res.text)

    assert await _sections(client, clean) == []
    assert await _documents(client, department=clean) == []


async def test_group_order_stays_put_across_uploads_and_manual_adds(
    client: AsyncClient,
) -> None:
    """测试目标：板块下各分组的先后是稳定的——按分组第一次出现的顺序排，重新上传不挪动已有分组；
    后来上传的变体、手工添加的那组依次排在后面。同一批导入的多个分组按文件先后排。"""
    dept = _dept()
    base_name = _filename("发酵生产（二）", "替考拉宁")
    base = _catalog("发酵生产：替考拉宁", _standard(_sop(1), _sop(2)))
    await _import(client, dept, [(base_name, base)])
    await _import(
        client,
        dept,
        [
            (
                _filename("发酵生产（二）", "替考拉宁", " -A线"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(3))),
            )
        ],
    )
    await _import(
        client,
        dept,
        [
            (
                _filename("发酵生产（二）", "雷帕霉素"),
                _catalog("发酵生产：雷帕霉素", _standard(_sop(4))),
            )
        ],
    )
    section_id = (await _sections(client, dept))[0]["id"]
    res = await client.post(
        f"{SECTIONS}/{section_id}/items",
        json={
            "sop_document_ids": [(await _row(client, _sop(4)))["id"]],
            "subject": "新剂型",
        },
    )
    assert res.status_code == 200, res.text

    expected = ["替考拉宁", "替考拉宁（A线）", "雷帕霉素", "新剂型"]
    assert await _labels(client, section_id) == expected

    await _import(
        client,
        dept,
        [(base_name, _catalog("发酵生产：替考拉宁", _standard(_sop(2), _sop(5))))],
    )
    assert await _labels(client, section_id) == expected
    detail = await _detail(client, section_id)
    first = detail["groups"][0]["items"]
    # 组内按目录里的行序，重新上传后跟着新目录走
    assert [item["sop_number"] for item in first] == [_sop(2), _sop(5)]
    assert detail["section"]["group_count"] == 4


# ══ 文件板块（原「岗位管理目录」，收的是 QA 目录的板块） ══


async def test_sections_in_all_departments_view_follow_training_department_order(
    client: AsyncClient,
) -> None:
    """测试目标：「全部部门」视图下板块不按导入先后混排，先按培训系统的部门顺序（高管、QA、QC…仓储…）归拢，
    部门内再按板块的先后；只看一个部门时不受影响。"""
    late, early = f"仓储部{_rand()}", f"高管{_rand()}"  # 仓储在培训顺序里排在高管之后
    for department, position in ((late, "仓库"), (early, "板块职责一")):
        await _import(
            client,
            department,
            [
                (
                    _filename(position, "测试对象"),
                    _catalog(f"{position}：测试对象", _standard(_sop(1))),
                )
            ],
        )

    # 开发库里有真人导入的板块，只看这两个测试部门在「全部部门」里的相对先后
    order = [
        p["department"]
        for p in await _sections(client)
        if p["department"] in (early, late)
    ]
    assert order == [early, late]  # 高管的板块排在仓储的前面，尽管它后导入
    assert [p["name"] for p in await _sections(client, late)] == ["仓库"]


async def test_section_create_rename_delete(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """测试目标：SOP 文件管理员可以新增空板块、给板块改名，同一部门下不能重名（半角 / 全角括号算同名）；
    删除板块只带走它下面的文件关联，SOP 主数据里的文件还在、可以再挂到别的板块上。
    2026-12-29 起板块维护归 SOP 文件管理员，培训管理员只有查看。"""
    dept = _dept()
    res = await client.post(
        SECTIONS, json={"department": dept, "name": "无菌配制(二)"}
    )
    assert res.status_code == 201, res.text
    created = res.json()["data"][0]
    assert (created["name"], created["item_count"], created["group_count"]) == (
        "无菌配制（二）",
        0,
        0,
    )

    res = await client.post(
        SECTIONS, json={"department": dept, "name": "无菌配制（二）"}
    )
    assert res.status_code == 409, res.text
    res = await client.post(SECTIONS, json={"department": dept, "name": "   "})
    assert res.status_code == 400, res.text

    await _import(
        client,
        dept,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1))),
            )
        ],
    )
    document_id = (await _row(client, _sop(1)))["id"]
    res = await client.post(
        f"{SECTIONS}/{created['id']}/items",
        json={"sop_document_ids": [document_id], "subject": "小容量注射剂"},
    )
    assert res.status_code == 200, res.text

    res = await client.put(
        f"{SECTIONS}/{created['id']}", json={"name": "无菌配制（三）"}
    )
    assert res.status_code == 200, res.text
    renamed = await _detail(client, created["id"])
    assert renamed["section"]["name"] == "无菌配制（三）"
    assert [g["label"] for g in renamed["groups"]] == ["小容量注射剂"]
    assert renamed["groups"][0]["items"][0]["source"] == "manual"

    res = await client.put(
        f"{SECTIONS}/{created['id']}", json={"name": "发酵生产（二）"}
    )
    assert res.status_code == 409, res.text

    res = await client.delete(f"{SECTIONS}/{created['id']}")
    assert res.status_code == 200, res.text
    assert [p["name"] for p in await _sections(client, dept)] == ["发酵生产（二）"]
    res = await client.get(f"{SECTIONS}/{created['id']}")
    assert res.status_code == 404, res.text

    rows = await _items(db_session, section_id=created["id"])
    assert [(row.is_deleted, row.removed_reason) for row in rows] == [(True, None)]
    assert (await _row(client, _sop(1)))[
        "section_count"
    ] == 1  # 还挂在「发酵生产（二）」上

    uploaded_id = (await _sections(client, dept))[0]["id"]
    res = await client.delete(f"{SECTIONS}/{uploaded_id}")
    assert res.status_code == 200, res.text
    assert (await _row(client, _sop(1)))["section_count"] == 0
    unlinked = await _documents(client, department=dept, linked="false")
    assert [r["sop_number"] for r in unlinked] == [_sop(1)]
    assert await _documents(client, department=dept, linked="true") == []


async def test_add_items_only_references_existing_documents(
    client: AsyncClient,
) -> None:
    """测试目标：给板块添加文件只能引用 SOP 目录里已有的，不能在板块上新建——不存在的 ID 400；
    已在板块下（同一组）的不重复添加；已进过时文件库、从目录里剔除的不能再加。"""
    dept = _dept()
    await _import(
        client,
        dept,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1), _sop(2))),
            )
        ],
    )
    by_number = {n: (await _row(client, n))["id"] for n in (_sop(1), _sop(2))}
    res = await client.post(SECTIONS, json={"department": dept, "name": "无菌配制"})
    target_id = res.json()["data"][0]["id"]
    url = f"{SECTIONS}/{target_id}/items"

    res = await client.post(url, json={"sop_document_ids": [by_number[_sop(1)]]})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["meta"]["added"] == 1
    assert [
        (g["label"], [i["sop_number"] for i in g["items"]])
        for g in body["data"]["groups"]
    ] == [("手工添加", [_sop(1)])]

    res = await client.post(url, json={"sop_document_ids": [by_number[_sop(1)]]})
    assert res.status_code == 200, res.text
    assert res.json()["meta"]["added"] == 0
    assert res.json()["message"] == "所选文件都已在板块下"

    # 同一份文件可以按不同适用对象再加一次（与上传的分组规则一致）
    res = await client.post(
        url, json={"sop_document_ids": [by_number[_sop(1)]], "subject": "冻干粉针"}
    )
    assert res.status_code == 200, res.text
    assert res.json()["meta"]["added"] == 1

    res = await client.post(
        url, json={"sop_document_ids": ["00000000-0000-0000-0000-000000000000"]}
    )
    assert res.status_code == 400, res.text
    assert "不在 SOP 目录里" in res.json()["message"]

    await _add_obsolete(client, [_sop(2)])
    res = await client.post(url, json={"sop_document_ids": [by_number[_sop(2)]]})
    assert res.status_code == 400, res.text


async def test_removing_an_item_keeps_the_document_for_other_sections(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """测试目标：从板块上移除一份文件只解除这一处关联——SOP 主数据里还在、别的板块照常引用；
    之后再添加回来是恢复原来那一行关联，库里不会多出一条。"""
    dept = _dept()
    await _import(
        client,
        dept,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1))),
            ),
            (
                _filename("提炼生产", "雷帕霉素"),
                _catalog("提炼生产：雷帕霉素", _standard(_sop(1))),
            ),
        ],
    )
    section_id = {p["name"]: p["id"] for p in await _sections(client, dept)}[
        "发酵生产（二）"
    ]
    document_id = (await _row(client, _sop(1)))["id"]
    item_id = (await _detail(client, section_id))["groups"][0]["items"][0]["id"]

    res = await client.delete(f"{SECTIONS}/{section_id}/items/{item_id}")
    assert res.status_code == 200, res.text
    assert res.json()["message"] == "已从板块移除"

    detail = await _detail(client, section_id)
    assert (detail["section"]["item_count"], detail["groups"]) == (0, [])
    assert (await _row(client, _sop(1)))["section_count"] == 1
    rows = await _items(db_session, section_id=section_id)
    assert [(row.is_deleted, row.removed_reason) for row in rows] == [(True, None)]

    res = await client.delete(f"{SECTIONS}/{section_id}/items/{item_id}")
    assert res.status_code == 404, res.text

    res = await client.post(
        f"{SECTIONS}/{section_id}/items",
        json={"sop_document_ids": [document_id], "subject": "替考拉宁"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["meta"]["added"] == 1
    assert _numbers(await _detail(client, section_id)) == [_sop(1)]
    rows = await _items(db_session, section_id=section_id)
    assert [(row.is_deleted, row.removed_reason) for row in rows] == [(False, None)]
    assert len(rows) == 1


# ══ SOP 目录（主数据） ══


async def test_document_list_searches_and_filters(client: AsyncClient) -> None:
    """测试目标：SOP 目录页的列表支持按编号 / 名称关键词搜索、按文件类型和部门筛选、按「是否已关联
    板块」筛选，每行带被多少个板块引用；关键词里的 % 和 _ 按字面量匹配，不会当成通配符。"""
    dept, other = _dept(), _dept()
    await _import(
        client,
        dept,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog(
                    "发酵生产：替考拉宁",
                    {
                        "标准文件": [
                            ("替考拉宁发酵工艺规程\nTeicoplanin Process", _sop(1))
                        ],
                        "记录": [("替考拉宁批生产记录", _rec(2))],
                    },
                ),
            ),
            (
                _filename("提炼生产", "雷帕霉素"),
                _catalog(
                    "提炼生产：雷帕霉素",
                    {"标准文件": [("100%酒精配制工艺规程", _sop(3))]},
                ),
            ),
        ],
    )
    await _import(
        client,
        other,
        [(_filename("仓储管理", ""), _catalog("仓储管理", _standard(_sop(4))))],
    )

    async def found(**params: Any) -> list[str]:
        """在 dept 范围内按条件搜，返回排序后的编号。"""
        return sorted(
            r["sop_number"] for r in await _documents(client, department=dept, **params)
        )

    assert await found() == sorted([_sop(1), _rec(2), _sop(3)])
    assert await found(file_type="记录") == [_rec(2)]
    assert await found(file_type="标准文件") == sorted([_sop(1), _sop(3)])
    assert await found(keyword="工艺规程") == sorted([_sop(1), _sop(3)])
    assert await found(keyword="teicoplanin") == [_sop(1)]  # 英文名也能搜，不分大小写
    assert await found(keyword=_sop(3)[4:]) == [_sop(3)]
    assert await found(keyword="%") == [_sop(3)]  # 百分号按字面量匹配，不是通配符
    assert await found(keyword="_") == []
    assert await found(linked="true") == sorted([_sop(1), _rec(2), _sop(3)])
    assert await _documents(client, department=dept, linked="false") == []

    page = await client.get(
        DOCUMENTS, params={"department": dept, "page": 2, "page_size": 2}
    )
    assert page.status_code == 200, page.text
    assert (len(page.json()["data"]), page.json()["meta"]["total"]) == (1, 3)


# ══ 过时文件库 ══


async def test_manual_obsolete_removes_everywhere_and_restore_brings_back(
    client: AsyncClient,
) -> None:
    """测试目标：手工登记过时编号 = 立即从 SOP 目录和所有板块上剔除并进库；移出过时库 = 撤销这次
    剔除，主数据和当初因过时剔除的板块关联原样恢复。恢复只认「因过时剔除」的关联：之前手工移除
    的不跟着回来；库里其余的编号不受影响。"""
    dept = _dept()
    await _import(
        client,
        dept,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1), _sop(2))),
            ),
            (
                _filename("提炼生产", "雷帕霉素"),
                _catalog("提炼生产：雷帕霉素", _standard((_file_name(3), _sop(3)))),
            ),
        ],
    )
    by_name = {p["name"]: p["id"] for p in await _sections(client, dept)}
    fermentation, extraction = by_name["发酵生产（二）"], by_name["提炼生产"]
    shared_id = (await _row(client, _sop(3)))["id"]
    res = await client.post(
        f"{SECTIONS}/{fermentation}/items", json={"sop_document_ids": [shared_id]}
    )
    assert res.status_code == 200, res.text
    removed_id = next(
        item["id"]
        for item in (await _detail(client, fermentation))["groups"][0]["items"]
        if item["sop_number"] == _sop(2)
    )
    res = await client.delete(f"{SECTIONS}/{fermentation}/items/{removed_id}")
    assert res.status_code == 200, res.text

    outcome = await _add_obsolete(client, [_sop(1), _sop(3)], reason="版本作废")

    assert (outcome["requested"], outcome["registered"]) == (2, 2)
    assert outcome["already_obsolete"] == [] and outcome["not_in_directory"] == []
    assert sorted(o["sop_number"] for o in outcome["documents"]) == sorted(
        [_sop(1), _sop(3)]
    )
    assert sorted(
        (o["sop_number"], o["file_name"]) for o in outcome["items"]
    ) == sorted(
        [(_sop(1), _file_name(1)), (_sop(3), _file_name(3)), (_sop(3), _file_name(3))]
    )
    assert (await _detail(client, fermentation))["groups"] == []
    assert (await _detail(client, extraction))["groups"] == []
    assert await _document(client, _sop(1)) is None
    assert await _document(client, _sop(3)) is None
    library = await _obsolete(client, department=dept)
    assert {(r["sop_number"], r["source"], r["reason"]) for r in library} == {
        (_sop(1), "manual", "版本作废"),
        (_sop(3), "manual", "版本作废"),
    }

    again = await _add_obsolete(client, [_sop(1)])
    assert (again["registered"], again["already_obsolete"]) == (0, [_sop(1)])

    stale_id = next(r["id"] for r in library if r["sop_number"] == _sop(3))
    res = await client.post(f"{OBSOLETE}/remove", json={"ids": [stale_id]})
    assert res.status_code == 200, res.text
    restored = res.json()["data"]
    assert (restored["removed"], restored["numbers"]) == (1, [_sop(3)])
    assert (restored["restored_documents"], restored["restored_items"]) == (1, 2)
    assert _numbers(await _detail(client, extraction)) == [_sop(3)]
    # 发酵生产（二）上：1 号仍过时，2 号是手工移除的不恢复，3 号是手工添加、因过时剔除后恢复
    detail = await _detail(client, fermentation)
    assert [
        (g["label"], [i["sop_number"] for i in g["items"]]) for g in detail["groups"]
    ] == [("手工添加", [_sop(3)])]
    assert await _document(client, _sop(1)) is None
    assert (await _row(client, _sop(3)))["section_count"] == 2
    assert [r["sop_number"] for r in await _obsolete(client, department=dept)] == [
        _sop(1)
    ]

    res = await client.post(
        f"{OBSOLETE}/remove", json={"ids": ["00000000-0000-0000-0000-000000000000"]}
    )
    assert res.status_code == 404, res.text


async def test_obsolete_registration_normalizes_numbers_and_reports_unknown_ones(
    client: AsyncClient,
) -> None:
    """测试目标：登记过时编号容忍写法差异（带版本号、小写、S0P 笔误、部门段不补零），都归到同一个
    编号；认不出的逐条报出来、不影响其余登记；目录里还没出现的编号也登记得上，下次上传遇到照样剔除。"""
    dept = _dept()
    serial = f"{_SERIAL_BASE + 2:04d}"
    outcome = await _add_obsolete(
        client, [f"{_sop(1).lower()}.003", f"s0p.98.{serial}", "不是编号", ""]
    )

    assert outcome["registered"] == 2
    assert outcome["not_in_directory"] == [_sop(1), _sop(2)]
    assert (
        outcome["documents"] == [] and outcome["items"] == []
    )  # 目录里没有，什么都没剔除
    assert outcome["errors"] == ["「不是编号」不是有效的文件编号"]
    assert [r["sop_number"] for r in await _obsolete(client, keyword=_sop(1))] == [
        _sop(1)
    ]
    assert [r["sop_number"] for r in await _obsolete(client, keyword=_sop(2))] == [
        _sop(2)
    ]

    data = await _import(
        client,
        dept,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1), _sop(2))),
            )
        ],
    )
    assert sorted(s["sop_number"] for s in data["skipped_obsolete"]) == [
        _sop(1),
        _sop(2),
    ]
    assert (data["entries"], data["documents_created"]) == (0, 0)
    assert data["sections_created"] == []
    assert await _sections(client, dept) == []

    res = await client.post(OBSOLETE, json={"numbers": ["随便写的"]})
    assert res.status_code == 400, res.text


async def test_obsolete_registration_counts_only_files_really_removed(
    client: AsyncClient,
) -> None:
    """测试目标：一次登记里有的编号在目录里、有的目录里没有——结果里「剔除了几份文件」只数真从目录里
    拿走的，目录里没有的单独列出；页面上按它报数，不能把没找到的也算成剔除。"""
    dept = _dept()
    await _import(
        client,
        dept,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1))),
            )
        ],
    )

    outcome = await _add_obsolete(client, [_sop(1), _sop(2)], reason="工艺作废")

    assert outcome["registered"] == 2
    assert [entry["sop_number"] for entry in outcome["documents"]] == [_sop(1)]
    assert outcome["not_in_directory"] == [_sop(2)]
    assert [item["sop_number"] for item in outcome["items"]] == [_sop(1)]


async def test_department_options_come_from_sections_and_documents(
    client: AsyncClient,
) -> None:
    """测试目标：页面上的部门下拉 = 目录里出现过的部门（板块 ∪ 文件），不必先在组织架构里维护；
    只新建了空板块的部门也出现在下拉里。"""
    empty, uploaded = _dept(), _dept()
    res = await client.post(SECTIONS, json={"department": empty, "name": "仓储管理"})
    assert res.status_code == 201, res.text
    await _import(
        client,
        uploaded,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1))),
            )
        ],
    )

    res = await client.get(f"{DIRECTORY}/departments")
    assert res.status_code == 200, res.text
    # 2026-12-23 起双口径：departments=筛选下拉的可见部门，managed=新建可选的授权部门
    assert {empty, uploaded} <= set(res.json()["data"]["departments"])


# ══ 权限与数据范围 ══


async def test_scoped_admin_sees_all_but_writes_own_departments(
    client: AsyncClient, test_user: User
) -> None:
    """测试目标：数据范围受限的 SOP 文件管理员（只勾「管理SOP文件目录」）看得到全部部门的
    板块 / 文件 / 过时库（2026-12-23 口径沿用，岗位要跨部门勾板块，看不到就勾不到），但写操作
    仍限授权部门——往别的部门上传、建板块、改名删除别人的板块、给别人的板块加文件、登记
    别的部门的过时编号都是 403；别的部门的文件可以引用（部门清单上的操作按钮按 can_manage
    收口）。改口径前（写操作还认培训管理时）这个角色所有写操作都过不了门禁，本用例全 403。"""
    own, other = _dept(), _dept()
    for department, offset in ((own, 1), (other, 2)):
        await _import(
            client,
            department,
            [
                (
                    _filename("发酵生产（二）", "替考拉宁"),
                    _catalog("发酵生产：替考拉宁", _standard(_sop(offset))),
                )
            ],
        )
    other_document = (await _row(client, _sop(2)))["id"]
    other_section = (await _sections(client, other))[0]["id"]
    own_section = (await _sections(client, own))[0]["id"]
    use_scope(app, test_user, frozenset({own}))

    with as_role({"hr:training:sop_catalog:manage"}):
        # 看全部：部门下拉给全部部门（managed 只给授权部门），板块列表、文件清单全可见。
        # 测试库是共享库（还有别的部门的历史数据），断言用「包含」
        res = await client.get(f"{DIRECTORY}/departments")
        assert res.status_code == 200, res.text
        payload = res.json()["data"]
        assert {own, other} <= set(payload["departments"])
        assert payload["managed"] == [own]
        rows = await _sections(client)
        by_department = {r["department"]: r for r in rows if r["department"] in (own, other)}
        assert set(by_department) == {own, other}
        assert by_department[own]["can_manage"] is True
        assert by_department[other]["can_manage"] is False
        numbers = [r["sop_number"] for r in await _documents(client)]
        assert {_sop(1), _sop(2)} <= set(numbers)
        # 别的部门的板块点得开（详情可看，can_manage=False）
        assert (await _detail(client, other_section))["section"]["can_manage"] is False
        assert (await _detail(client, own_section))["section"]["can_manage"] is True

        # 写仍限授权部门
        catalog = _catalog("发酵生产（二）：替考拉宁", _standard(_sop(3)))
        res = await client.post(
            IMPORT,
            data={"department": other, "mark_superseded": "true"},
            files=[("files", (_filename("发酵生产（二）", "雷帕霉素"), catalog))],
        )
        assert res.status_code == 403, res.text
        res = await client.post(SECTIONS, json={"department": other, "name": "新板块"})
        assert res.status_code == 403, res.text
        res = await client.put(f"{SECTIONS}/{other_section}", json={"name": "改名"})
        assert res.status_code == 403, res.text
        res = await client.delete(f"{SECTIONS}/{other_section}")
        assert res.status_code == 403, res.text
        res = await client.post(f"{SECTIONS}/{other_section}/items", json={"sop_document_ids": [other_document]})
        assert res.status_code == 403, res.text
        res = await client.post(OBSOLETE, json={"numbers": [_sop(2)]})
        assert res.status_code == 403, res.text

        # 授权部门内的操作照常；别的部门的文件引用得进来（文件清单对管理员全可见）
        res = await client.post(
            f"{SECTIONS}/{own_section}/items", json={"sop_document_ids": [other_document]}
        )
        assert res.status_code == 200, res.text
        assert res.json()["meta"]["added"] == 1
        res = await client.post(OBSOLETE, json={"numbers": [_sop(1)]})
        assert res.status_code == 200, res.text
        assert _sop(1) in [r["sop_number"] for r in await _obsolete(client)]
        assert await _document(client, _sop(2)) is not None  # 别部门的主数据文件也查得到


async def test_scoped_training_admin_cannot_write_own_department_sections_either(
    client: AsyncClient, test_user: User
) -> None:
    """测试目标：收回培训管理员「更改本部门 SOP 目录」的权限是整体收回（2026-12-29 口径）——
    范围限本部门的培训管理员在自己授权部门里建板块也是 403（卡在门禁，不是数据范围），
    岗位目录的新建照常放行（岗位留给了培训管理员，过了门禁后卡在业务校验）。"""
    own = _dept()
    await _import(
        client,
        own,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1))),
            )
        ],
    )
    use_scope(app, test_user, frozenset({own}))

    with as_role({"hr:training:manage", "hr:training:read"}):
        res = await client.get(SECTIONS)
        assert res.status_code == 200, res.text  # 看得到（读不收回）
        res = await client.post(SECTIONS, json={"department": own, "name": "新板块"})
        assert res.status_code == 403, res.text  # 本部门也改不了：权限整体收回
        res = await client.post(OBSOLETE, json={"numbers": [_sop(1)]})
        assert res.status_code == 403, res.text
        # 岗位目录还归他：过了门禁后卡在空名业务校验
        res = await client.post(DIRECTORY, json={"department": own, "name": "  "})
        assert res.status_code == 400, res.text


async def test_scoped_read_only_user_still_limited_to_granted_departments(
    client: AsyncClient, test_user: User
) -> None:
    """测试目标：只有培训查看权限（没有培训管理 / 岗位目录管理 / SOP 文件目录管理权限）的受限
    用户不享受「看全部」——板块、文件、部门下拉仍按授权部门收，别的部门的板块详情 403
    （2026-12-23 口径只对管理员放开）。"""
    own, other = _dept(), _dept()
    for department, offset in ((own, 1), (other, 2)):
        await _import(
            client,
            department,
            [
                (
                    _filename("发酵生产（二）", "替考拉宁"),
                    _catalog("发酵生产：替考拉宁", _standard(_sop(offset))),
                )
            ],
        )
    other_section = (await _sections(client, other))[0]["id"]
    use_scope(app, test_user, frozenset({own}))

    with as_role({"hr:training:read"}):
        res = await client.get(f"{DIRECTORY}/departments")
        assert res.status_code == 200, res.text
        payload = res.json()["data"]
        assert set(payload["departments"]) == {own}
        assert payload["managed"] == [own]
        assert [p["department"] for p in await _sections(client)] == [own]
        assert [r["sop_number"] for r in await _documents(client)] == [_sop(1)]
        res = await client.get(f"{SECTIONS}/{other_section}")
        assert res.status_code == 403, res.text
        assert await _document(client, _sop(2)) is None


async def test_scoped_admin_keeps_access_to_shared_files_used_by_own_positions(
    client: AsyncClient, test_user: User
) -> None:
    """测试目标：同一份文件出现在两个部门的目录里时，主数据归第一个上传的部门。范围受限的
    SOP 文件管理员看得到全部文件（2026-12-23 起），把共享文件从板块里移除后看得见、加得回来，
    只属于别的部门的文件也引用得进来——以前「移除后加不回」的死角随「看全部」一起消除。"""
    own, other = _dept(), _dept()
    await _import(
        client,
        other,
        [
            (
                _filename("质量控制", "替考拉宁"),
                _catalog("质量控制：替考拉宁", _standard(_sop(1), _sop(2))),
            )
        ],
    )
    await _import(
        client,
        own,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1), _sop(3))),
            )
        ],
    )
    section_id = (await _sections(client, own))[0]["id"]
    shared_id = (await _row(client, _sop(1)))["id"]
    hidden_id = (await _row(client, _sop(2)))["id"]  # 主数据在别的部门目录里
    use_scope(app, test_user, frozenset({own}))

    with as_role({"hr:training:sop_catalog:manage"}):
        async def own_numbers() -> list[str]:
            """受限视角下 SOP 目录里能看到、没按部门筛的文件编号（共享库里有历史数据，只挑本次造的）。"""
            wanted = {_sop(1), _sop(2), _sop(3)}
            return sorted(
                row["sop_number"] for row in await _documents(client) if row["sop_number"] in wanted
            )

        assert await own_numbers() == sorted([_sop(1), _sop(2), _sop(3)])
        item_id = next(
            item["id"]
            for group in (await _detail(client, section_id))["groups"]
            for item in group["items"]
            if item["sop_number"] == _sop(1)
        )
        res = await client.delete(f"{SECTIONS}/{section_id}/items/{item_id}")
        assert res.status_code == 200, res.text
        assert await own_numbers() == sorted([_sop(1), _sop(2), _sop(3)])  # 移除后仍然看得到

        res = await client.post(
            f"{SECTIONS}/{section_id}/items", json={"sop_document_ids": [shared_id]}
        )
        assert res.status_code == 200, res.text
        assert res.json()["meta"]["added"] == 1  # 加得回来

        # 只属于别的部门主数据的文件也加得进来：板块内容本来就跨部门共享
        res = await client.post(
            f"{SECTIONS}/{section_id}/items", json={"sop_document_ids": [hidden_id]}
        )
        assert res.status_code == 200, res.text
        assert res.json()["meta"]["added"] == 1


async def test_scoped_admin_position_list_stays_scoped_but_links_any_sections(
    client: AsyncClient, test_user: User
) -> None:
    """测试目标：岗位目录对培训管理员仍按授权部门收（岗位是各部门自己维护的，看别部门岗位
    没有意义），但岗位可以跨部门勾板块（2026-12-18 定的口径，2026-12-23 起真正落地——
    之前板块列表被授权部门卡住，跨部门勾选实际勾不到）。"""
    own, other = _dept(), _dept()
    for department in (own, other):
        await _import(
            client,
            department,
            [
                (
                    _filename("发酵生产（二）", "替考拉宁"),
                    _catalog("发酵生产：替考拉宁", _standard(_sop(1))),
                )
            ],
        )
        res = await client.post(DIRECTORY, json={"department": department, "name": "操作工"})
        assert res.status_code == 201, res.text
    other_section = (await _sections(client, other))[0]["id"]
    own_position = (await _create_position(client, own, "检验员"))["id"]
    use_scope(app, test_user, frozenset({own}))

    # 岗位列表仍只见授权部门（own 建了「操作工」「检验员」两个岗位，other 的「操作工」不出现）
    res = await client.get(DIRECTORY)
    assert res.status_code == 200, res.text
    assert sorted(p["department"] for p in res.json()["data"]) == sorted([own, own])

    # 给本部门岗位勾上别的部门的板块：允许（跨部门勾板块）
    res = await client.put(
        f"{DIRECTORY}/{own_position}/sections", json={"section_ids": [other_section]}
    )
    assert res.status_code == 200, res.text
    assert res.json()["message"] == "已挂上 1 个板块"
    # 勾完的岗位文件清单带上别的部门板块里的文件
    detail = await _position_detail(client, own_position)
    assert detail["sections"][0]["id"] == other_section


async def test_read_only_training_role_cannot_write(client: AsyncClient) -> None:
    """测试目标：只有培训查看权限的角色能看 SOP 目录（板块、文件、过时库、部门下拉），但不能上传、
    改板块、登记或移出过时编号；一个培训权限都没有的角色连看都不行。"""
    dept = _dept()
    await _import(
        client,
        dept,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1))),
            )
        ],
    )
    section_id = (await _sections(client, dept))[0]["id"]
    catalog = _catalog("发酵生产：替考拉宁", _standard(_sop(2)))

    with as_role({"hr:training:read"}):
        for url, params in (
            (f"{DIRECTORY}/departments", None),
            (SECTIONS, {"department": dept}),
            (f"{SECTIONS}/{section_id}", None),
            (DOCUMENTS, None),
            (OBSOLETE, None),
        ):
            res = await client.get(url, params=params)
            assert res.status_code == 200, (url, res.text)

        res = await client.post(
            IMPORT,
            data={"department": dept, "mark_superseded": "true"},
            files=[("files", (_filename("发酵生产（二）", "替考拉宁"), catalog))],
        )
        assert res.status_code == 403, res.text
        res = await client.post(SECTIONS, json={"department": dept, "name": "新板块"})
        assert res.status_code == 403, res.text
        res = await client.put(f"{SECTIONS}/{section_id}", json={"name": "改名"})
        assert res.status_code == 403, res.text
        res = await client.delete(f"{SECTIONS}/{section_id}")
        assert res.status_code == 403, res.text
        res = await client.post(OBSOLETE, json={"numbers": [_sop(1)]})
        assert res.status_code == 403, res.text
        res = await client.post(
            f"{OBSOLETE}/remove", json={"ids": ["00000000-0000-0000-0000-000000000000"]}
        )
        assert res.status_code == 403, res.text

    with as_role({"hr:profile:read"}):
        for url in (f"{DIRECTORY}/departments", DIRECTORY, DOCUMENTS, OBSOLETE):
            res = await client.get(url)
            assert res.status_code == 403, (url, res.text)

    assert (await _detail(client, section_id))["section"]["name"] == "发酵生产（二）"


async def test_imported_rows_record_who_and_what_they_came_from(
    client: AsyncClient, db_session: AsyncSession, test_user: User
) -> None:
    """测试目标：导入写入的每一行都留得下追溯信息——板块、文件、关联记着是谁导入的，文件和关联记着
    是从哪份目录文件带来的；导入、删除板块、登记过时这几个改变目录的动作都进审计日志。"""
    dept = _dept()
    catalog_name = _filename("发酵生产（二）", "替考拉宁")
    await _import(
        client,
        dept,
        [(catalog_name, _catalog("发酵生产：替考拉宁", _standard(_sop(1))))],
    )

    rows = (
        await db_session.execute(
            select(
                SopSection.created_by, SopDocument.created_by, SopDocument.source_file
            )
            .join(SopSectionItem, SopSectionItem.section_id == SopSection.id)
            .join(SopDocument, SopDocument.id == SopSectionItem.sop_document_id)
            .where(SopDocument.sop_number == _sop(1))
        )
    ).all()
    assert [(str(row[0]), str(row[1]), row[2]) for row in rows] == [
        (str(test_user.id), str(test_user.id), catalog_name)
    ]
    items = await _items(db_session, sop_number=_sop(1))
    assert [(str(row.created_by), row.source, row.source_file) for row in items] == [
        (str(test_user.id), "upload", catalog_name)
    ]

    section_id = (await _sections(client, dept))[0]["id"]
    res = await client.delete(f"{SECTIONS}/{section_id}")
    assert res.status_code == 200, res.text
    await _add_obsolete(client, [_sop(1)])

    actions = (
        await db_session.execute(
            select(AuditLog.action, func.count())
            # 只看这个测试用户产生的：开发库里真人导入留下的审计记录也在同一张表里
            .where(
                AuditLog.action.like("hr.sop_directory.%"),
                AuditLog.user_id == test_user.id,
            )
            .group_by(AuditLog.action)
        )
    ).all()
    assert sorted((row[0], row[1]) for row in actions) == [
        ("hr.sop_directory.import", 1),
        ("hr.sop_directory.obsolete.add", 1),
        ("hr.sop_directory.section.delete", 1),
    ]


# ══ 岗位目录（真岗位：检验员这类，勾选板块得到文件清单） ══


async def _create_position(client: AsyncClient, department: str, name: str) -> dict[str, Any]:
    """新增一个岗位，返回 data；状态码不是 201 直接让用例失败。"""
    res = await client.post(DIRECTORY, json={"department": department, "name": name})
    assert res.status_code == 201, res.text
    data: dict[str, Any] = res.json()["data"][0]
    return data


async def _position_detail(client: AsyncClient, position_id: str) -> dict[str, Any]:
    """岗位详情（岗位 + 挂的板块 + 文件并集）。"""
    res = await client.get(f"{DIRECTORY}/{position_id}")
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()["data"]
    return data


def _position_numbers(detail: dict[str, Any]) -> list[str]:
    """岗位文件清单里的编号，按板块先后、组内顺序打平。"""
    return [item["sop_number"] for group in detail["groups"] for item in group["items"]]


async def _set_position_sections(
    client: AsyncClient, position_id: str, section_ids: list[str]
) -> dict[str, Any]:
    """整体保存岗位勾选的板块，返回 data；状态码不是 200 直接让用例失败。"""
    res = await client.put(
        f"{DIRECTORY}/{position_id}/sections", json={"section_ids": section_ids}
    )
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()["data"]
    return data


async def test_position_file_list_is_union_of_linked_sections(
    client: AsyncClient,
) -> None:
    """测试目标：岗位勾选板块后，文件清单 = 所挂板块文件的并集——两个板块共有的文件只出现一次；
    板块勾选的先后决定清单里板块分组的先后；列表页的板块数 / 文件数按并集口径；清空勾选后清单为空。"""
    dept = _dept()
    await _import(
        client,
        dept,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1), _sop(2))),
            ),
            (
                _filename("提炼生产", "雷帕霉素"),
                _catalog("提炼生产：雷帕霉素", _standard(_sop(2), _sop(3))),
            ),
        ],
    )
    by_name = {p["name"]: p for p in await _sections(client, dept)}
    fermentation, extraction = by_name["发酵生产（二）"], by_name["提炼生产"]

    created = await _create_position(client, dept, "发酵提取工")
    assert (created["name"], created["section_count"], created["file_count"]) == (
        "发酵提取工",
        0,
        0,
    )

    # 只挂第一个板块：清单就是它的文件
    detail = await _set_position_sections(client, created["id"], [fermentation["id"]])
    assert [s["name"] for s in detail["sections"]] == ["发酵生产（二）"]
    assert [g["section_name"] for g in detail["groups"]] == ["发酵生产（二）"]
    assert _position_numbers(detail) == [_sop(1), _sop(2)]
    assert detail["position"]["file_count"] == 2

    # 再挂第二个板块：两板块共有的 2 号文件只出现一次，且排在前一个板块出现过的位置
    detail = await _set_position_sections(
        client, created["id"], [fermentation["id"], extraction["id"]]
    )
    assert [(s["name"], s["file_count"]) for s in detail["sections"]] == [
        ("发酵生产（二）", 2),
        ("提炼生产", 2),
    ]
    assert [g["section_name"] for g in detail["groups"]] == [
        "发酵生产（二）",
        "提炼生产",
    ]
    assert _position_numbers(detail) == [_sop(1), _sop(2), _sop(3)]
    assert (detail["position"]["section_count"], detail["position"]["file_count"]) == (
        2,
        3,
    )

    # 反过来勾：板块分组跟着勾选先后走，并集去重不受影响
    detail = await _set_position_sections(
        client, created["id"], [extraction["id"], fermentation["id"]]
    )
    assert [g["section_name"] for g in detail["groups"]] == ["提炼生产", "发酵生产（二）"]
    assert _position_numbers(detail) == [_sop(2), _sop(3), _sop(1)]

    positions = await client.get(DIRECTORY, params={"department": dept})
    assert [(p["name"], p["section_count"], p["file_count"]) for p in positions.json()["data"]] == [
        ("发酵提取工", 2, 3)
    ]

    # 清空勾选：清单变空，板块本身不受影响
    detail = await _set_position_sections(client, created["id"], [])
    assert (detail["sections"], detail["groups"]) == ([], [])
    assert (await _sections(client, dept)) != []


async def test_position_create_rename_delete_and_section_link_rules(
    client: AsyncClient, db_session: AsyncSession, test_user: User
) -> None:
    """测试目标：岗位按部门手工维护——新增（全角括号归一、部门内不重名）、改名、删除（带走板块关联，
    板块和文件不受影响）；勾选板块可跨部门、勾已删除的板块 400；这些动作里删除进审计日志。"""
    dept, other = _dept(), _dept()
    created = await _create_position(client, dept, "QC检验员(化学)")
    assert created["name"] == "QC检验员（化学）"

    res = await client.post(
        DIRECTORY, json={"department": dept, "name": "QC检验员（化学）"}
    )
    assert res.status_code == 409, res.text
    res = await client.post(DIRECTORY, json={"department": dept, "name": "   "})
    assert res.status_code == 400, res.text

    res = await client.put(
        f"{DIRECTORY}/{created['id']}", json={"name": "QC检验员（微生物）"}
    )
    assert res.status_code == 200, res.text
    assert (await _position_detail(client, created["id"]))["position"]["name"] == (
        "QC检验员（微生物）"
    )

    # 板块勾选规则：不存在的 ID、其它部门的板块都不行
    await _import(
        client,
        dept,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1))),
            )
        ],
    )
    await _import(
        client,
        other,
        [
            (
                _filename("提炼生产", "雷帕霉素"),
                _catalog("提炼生产：雷帕霉素", _standard(_sop(2))),
            )
        ],
    )
    own_section = (await _sections(client, dept))[0]["id"]
    other_section = (await _sections(client, other))[0]["id"]

    res = await client.put(
        f"{DIRECTORY}/{created['id']}/sections",
        json={"section_ids": ["00000000-0000-0000-0000-000000000000"]},
    )
    assert res.status_code == 400, res.text
    res = await client.put(
        f"{DIRECTORY}/{created['id']}/sections",
        json={"section_ids": [own_section, other_section]},
    )
    # 2026-12-18 口径变更：岗位可挂任意部门的板块，跨部门勾选照常通过
    assert res.status_code == 200, res.text
    assert res.json()["data"]["position"]["file_count"] == 2

    # 勾上的板块被删除后：岗位详情里不再出现它（关联随之软删），岗位本身还在
    detail = await _set_position_sections(client, created["id"], [own_section])
    assert detail["position"]["file_count"] == 1
    res = await client.delete(f"{SECTIONS}/{own_section}")
    assert res.status_code == 200, res.text
    detail = await _position_detail(client, created["id"])
    assert (detail["sections"], detail["groups"]) == ([], [])
    assert detail["position"]["file_count"] == 0

    # 删除岗位：板块关联软删，板块、文件、其它部门的岗位都不受影响
    await _create_position(client, other, "提炼操作工")
    res = await client.delete(f"{DIRECTORY}/{created['id']}")
    assert res.status_code == 200, res.text
    res = await client.get(f"{DIRECTORY}/{created['id']}")
    assert res.status_code == 404, res.text
    assert [p["name"] for p in (await client.get(DIRECTORY, params={"department": dept})).json()["data"]] == []

    links = (
        await db_session.execute(
            select(SopPositionSection).where(
                SopPositionSection.position_id == created["id"]
            )
        )
    ).scalars().all()
    assert all(link.is_deleted for link in links)

    actions = (
        await db_session.execute(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.action == "hr.sop_directory.position.delete",
                AuditLog.user_id == test_user.id,
            )
        )
    ).scalar()
    assert actions == 1


async def _add_roster_person(
    db_session: AsyncSession, department: str, position: str, *, is_deleted: bool = False,
) -> str:
    """造一名单人员（工号随机），返回工号；is_deleted=True 表示已移出名单。"""
    number = _rand("ROST")
    db_session.add(TrainingRosterProfile(
        employee_number=number, name="名单员工", department=department, position=position,
        status="在职", is_deleted=is_deleted,
    ))
    await db_session.flush()
    return number


async def _roster_positions(
    db_session: AsyncSession, numbers: Sequence[str],
) -> dict[str, str]:
    """这些工号在名单上的职位：工号 → 职位。"""
    rows = await db_session.execute(
        select(TrainingRosterProfile.employee_number, TrainingRosterProfile.position)
        .where(TrainingRosterProfile.employee_number.in_(numbers))
    )
    return {number: position for number, position in rows.all()}


async def test_position_rename_cascades_to_roster_and_delete_leaves_roster_alone(
    client: AsyncClient, db_session: AsyncSession, test_user: User,
) -> None:
    """测试目标：岗位目录是培训名单的职位来源，改名要跟着改名单——同部门、职位是旧名的在册
    人员一并改成新名，提示里带上人数；别的部门同名职位的、已移出名单的、别的职位都不动，
    并写审计日志。删除岗位不拦（自由删）：名单上的人保留原来的职位名，只是名单编辑的职位
    下拉里不再有这个岗位。"""
    dept, other = _dept(), _dept()
    created = await _create_position(client, dept, "发酵操作工")
    same_dept = [await _add_roster_person(db_session, dept, "发酵操作工") for _ in range(2)]
    other_dept = await _add_roster_person(db_session, other, "发酵操作工")
    removed = await _add_roster_person(db_session, dept, "发酵操作工", is_deleted=True)
    other_position = await _add_roster_person(db_session, dept, "提炼操作工")

    res = await client.put(f"{DIRECTORY}/{created['id']}", json={"name": "发酵工"})
    assert res.status_code == 200, res.text
    assert res.json()["message"] == "已保存，名单上 2 人的职位同步改名"
    assert res.json()["data"]["name"] == "发酵工"
    assert await _roster_positions(
        db_session, [*same_dept, other_dept, removed, other_position]
    ) == {
        same_dept[0]: "发酵工",
        same_dept[1]: "发酵工",
        other_dept: "发酵操作工",
        removed: "发酵操作工",
        other_position: "提炼操作工",
    }
    extras = (await db_session.execute(
        select(AuditLog.extra).where(
            AuditLog.action == "hr.sop_directory.position.rename",
            AuditLog.user_id == test_user.id,
        )
    )).scalars().all()
    assert extras == [{
        "id": created["id"], "department": dept, "old_name": "发酵操作工", "name": "发酵工",
        "roster_rows_renamed": 2,
    }]

    res = await client.delete(f"{DIRECTORY}/{created['id']}")
    assert res.status_code == 200, res.text
    assert await _roster_positions(db_session, same_dept) == {number: "发酵工" for number in same_dept}
    res = await client.get(ROSTER_EDIT_OPTIONS)
    assert res.status_code == 200, res.text
    listed = {(p["department"], p["name"]) for p in res.json()["data"]["positions"]}
    assert (dept, "发酵工") not in listed


async def test_import_positions_fills_gaps_once_and_keeps_existing(
    client: AsyncClient, db_session: AsyncSession, test_user: User,
) -> None:
    """测试目标：岗位目录页的「从人事岗位导入」把人事职位表的职位补进岗位目录。岗位目录里
    已有的（手工建的、已删除的）原样保留，排序和板块不动，只建缺的——重复跑不会把培训管理
    员删掉的岗位捞回来；职位表里重复的活跃行只建一个、空名字不建、名字按手工新增的口径归一
    （半角括号转全角）；新岗位排在该部门现有岗位之后并保持职位表的先后。再跑一遍什么都不建。
    同步完，名单编辑的职位下拉里能看到新岗位。"""
    hr_scope = HrAccessContext(
        user=test_user, data_scope="all", department=None,
        employee_number=test_user.employee_no,
    )
    # 跑在共享库上、函数同步的是整张职位表：先同步一遍把库里真实的职位带进来（事务内，用例
    # 结束回滚），之后的 created / skipped 就只反映本用例造的数据
    baseline = await import_org_positions(db_session, hr_scope)
    dept, other = _dept(), _dept()
    db_session.add_all([
        HrPosition(department=dept, name="班组长", sort_order=10),
        HrPosition(department=dept, name="操作工", sort_order=20),
        # 历史数据：同一职位有重复的活跃行
        HrPosition(department=dept, name="操作工", sort_order=30),
        HrPosition(department=dept, name=" 检验员(微生物) ", sort_order=40),
        HrPosition(department=other, name="包装工", sort_order=10),
        HrPosition(department=other, name="   ", sort_order=20),
        # 职位表是 128 列：超过培训名单 position 列宽（64）的名字建不得，跳过并计数
        HrPosition(department=other, name="超" * 65, sort_order=30),
    ])
    kept = SopPosition(department=dept, name="操作工", sort_order=5)
    deleted = SopPosition(department=other, name="包装工", sort_order=7, is_deleted=True)
    db_session.add_all([kept, deleted])
    await db_session.flush()

    result = await import_org_positions(db_session, hr_scope)
    # 之前同步过的职位表行（基线新建 + 基线跳过）这一次全部跳过，再加本用例跳过的 5 条
    # （重复操作工、空名字、超长名、两部门已有的包装工）
    assert result == {
        "created": 2, "skipped": baseline["created"] + baseline["skipped"] + 5,
        "overlength": 1,
    }
    listed = (await client.get(DIRECTORY, params={"department": dept})).json()["data"]
    assert [(p["name"], p["section_count"]) for p in listed] == [
        ("操作工", 0), ("班组长", 0), ("检验员（微生物）", 0),
    ]
    assert (await db_session.execute(
        select(SopPosition).where(SopPosition.department == other)
    )).scalars().all() == [deleted], "超长名没有建出来"
    kept_sort = await db_session.scalar(
        select(SopPosition.sort_order).where(SopPosition.id == kept.id)
    )
    assert kept_sort == 5

    # 重复跑：什么都不建
    assert await import_org_positions(db_session, hr_scope) == {
        "created": 0, "skipped": result["skipped"] + 2, "overlength": 1,
    }

    res = await client.get(ROSTER_EDIT_OPTIONS)
    assert res.status_code == 200, res.text
    positions = {(p["department"], p["name"]) for p in res.json()["data"]["positions"]}
    assert {(dept, "班组长"), (dept, "检验员（微生物）"), (dept, "操作工")} <= positions
    assert (other, "包装工") not in positions


async def test_import_org_positions_endpoint_full_scope_creates_and_audits(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    """测试目标：「从人事岗位导入」走 HTTP 的全量口径（review 2nd-3 测试补充）——全量管理员
    POST 200、写审计日志（含 created/skipped/overlength）；导入是幂等的，审计每跑一次记一条。"""
    res = await client.post(f"{DIRECTORY}/import-organization")
    assert res.status_code == 200, res.text
    first = res.json()["data"]

    # 事务里直接查审计：动作名对上、extra 带上三个计数
    logs = (await db_session.execute(
        select(AuditLog).where(
            AuditLog.action == "hr.sop_directory.position.import_org"
        ).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    )).scalars().all()
    assert logs, "导入要写审计日志"
    assert set(logs[0].extra) >= {"created", "skipped", "overlength"}
    assert logs[0].extra["created"] == first["created"]

    # 紧接着再跑：幂等，created=0，审计再记一条
    again = await client.post(f"{DIRECTORY}/import-organization")
    assert again.status_code == 200, again.text
    assert again.json()["data"]["created"] == 0
    logs2 = (await db_session.execute(
        select(AuditLog).where(
            AuditLog.action == "hr.sop_directory.position.import_org"
        ).order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
    )).scalars().all()
    assert len(logs2) == len(logs) + 1


async def test_import_org_positions_read_role_gets_403(client: AsyncClient) -> None:
    """测试目标：只有培训查看权限的角色调「从人事岗位导入」是 403——导入是写操作（review
    2nd-3 测试补充）。"""
    with as_role({"hr:training:read"}):
        res = await client.post(f"{DIRECTORY}/import-organization")
    assert res.status_code == 403, res.text


async def test_import_org_positions_conflict_maps_to_409(
    db_session: AsyncSession, test_user: User, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """测试目标：两个全量管理员同时导入、后到者撞部门内唯一索引时不裸抛 500——
    flush 的 IntegrityError 映射成 409 让人重试（重试幂等）。用 monkeypatch 让 flush
    抛一次冲突模拟并发到货。"""
    hr_scope = HrAccessContext(
        user=test_user, data_scope="all", department=None,
        employee_number=test_user.employee_no,
    )
    db_session.add(HrPosition(department=_dept(), name="并发岗", sort_order=10))
    await db_session.flush()

    original_flush = db_session.flush

    async def _flush_once_conflict() -> None:
        if _flush_once_conflict.armed:  # type: ignore[attr-defined]
            _flush_once_conflict.armed = False  # type: ignore[attr-defined]
            raise IntegrityError("unique", None, Exception("simulated"))
        await original_flush()

    _flush_once_conflict.armed = True  # type: ignore[attr-defined]
    monkeypatch.setattr(db_session, "flush", _flush_once_conflict)

    with pytest.raises(HTTPException) as err:
        await import_org_positions(db_session, hr_scope)
    assert err.value.status_code == 409, "唯一索引冲突应转 409，不能裸抛 500"


async def test_import_org_positions_endpoint_scoped_admin_gets_403(
    client: AsyncClient, test_user: User,
) -> None:
    """测试目标：数据范围受限的培训管理员调不了「从人事岗位导入」——导入的是整张职位表，
    会建出授权部门以外的岗位，接口只放全量范围（403 而不是悄悄跳过别的部门）。"""
    use_scope(app, test_user, frozenset({_dept()}))
    res = await client.post(f"{DIRECTORY}/import-organization")
    assert res.status_code == 403, res.text


async def test_position_can_mount_sections_from_other_departments(
    client: AsyncClient,
) -> None:
    """测试目标（2026-12-18 口径变更）：岗位挂载的板块不再局限于本部门——全量管理员可以
    把别的部门的板块挂到自己部门的岗位上，文件清单是两边板块文件的并集。"""
    own, other = _dept(), _dept()
    await _import(
        client,
        own,
        [( _filename("发酵生产（二）", "替考拉宁"),
           _catalog("发酵生产：替考拉宁", _standard(_sop(1))))],
    )
    await _import(
        client,
        other,
        [( _filename("提炼生产", "雷帕霉素"),
           _catalog("提炼生产：雷帕霉素", _standard(_sop(2))))],
    )
    own_section = (await _sections(client, own))[0]["id"]
    other_section = (await _sections(client, other))[0]["id"]

    created = await _create_position(client, own, "发酵工")
    detail = await _set_position_sections(client, created["id"], [own_section, other_section])
    assert detail["position"]["file_count"] == 2, "本部门 + 跨部门的板块文件都应进清单"
    assert _position_numbers(detail) == [_sop(1), _sop(2)]



async def test_position_scoped_admin_and_readonly_permissions(
    client: AsyncClient, test_user: User
) -> None:
    """测试目标：岗位目录沿用板块的权限口径——数据范围受限的培训管理员只能在自己部门建岗位、
    不能在别的部门建；只有培训查看权限的角色能看岗位但不能建、改名、勾板块、删除。

    2026-12-18 口径变更：岗位可挂任意部门的板块（不再限于本部门）；2026-12-23 起板块列表对
    培训管理员全部可见，跨部门勾板块真正落地——范围外部门的板块也勾得上（以前被授权部门卡住，
    勾不到）。"""
    own, other = _dept(), _dept()
    await _import(
        client,
        own,
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1))),
            )
        ],
    )
    await _import(
        client,
        other,
        [
            (
                _filename("提炼生产", "雷帕霉素"),
                _catalog("提炼生产：雷帕霉素", _standard(_sop(2))),
            )
        ],
    )
    own_section = (await _sections(client, own))[0]["id"]
    other_section = (await _sections(client, other))[0]["id"]
    use_scope(app, test_user, frozenset({own}))

    created = await _create_position(client, own, "发酵工")
    res = await client.post(DIRECTORY, json={"department": other, "name": "提炼工"})
    assert res.status_code == 403, res.text
    # 板块开放可见：别的部门的板块可以挂到本部门岗位（2026-12-22）
    res = await client.put(
        f"{DIRECTORY}/{created['id']}/sections",
        json={"section_ids": [other_section]},
    )
    assert res.status_code == 200, res.text  # 培训管理员看得到全部板块，跨部门勾板块放行
    assert res.json()["message"] == "已挂上 1 个板块"
    detail = await _set_position_sections(client, created["id"], [own_section])
    assert detail["position"]["file_count"] == 1

    with as_role({"hr:training:read"}):
        res = await client.get(DIRECTORY, params={"department": own})
        assert res.status_code == 200, res.text
        res = await client.get(f"{DIRECTORY}/{created['id']}")
        assert res.status_code == 200, res.text
        res = await client.post(DIRECTORY, json={"department": own, "name": "新岗位"})
        assert res.status_code == 403, res.text
        res = await client.put(
            f"{DIRECTORY}/{created['id']}", json={"name": "改名"}
        )
        assert res.status_code == 403, res.text
        res = await client.put(
            f"{DIRECTORY}/{created['id']}/sections",
            json={"section_ids": [own_section]},
        )
        assert res.status_code == 403, res.text
        res = await client.delete(f"{DIRECTORY}/{created['id']}")
        assert res.status_code == 403, res.text
