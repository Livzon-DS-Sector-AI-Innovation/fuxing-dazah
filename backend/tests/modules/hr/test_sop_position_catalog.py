"""岗位目录清单：按板块并集带出草稿、整体保存、导出 Word、批量导出、数据范围与权限。

造数走和 test_sop_directory 同一套助手：目录文件用 python-docx 现做成 .docx 经上传接口导入，
岗位 / 板块勾选都走 HTTP。清单是「保存后归岗位自己」的一份明细，不参与入职培训取数。
"""

from __future__ import annotations

import re
from io import BytesIO
from typing import Any
from urllib.parse import unquote
from uuid import UUID
from zipfile import ZipFile

import pytest
from docx import Document
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.models import SopPositionCatalog, SopPositionCatalogItem
from app.modules.hr.service.position_catalog_list_generator import (
    generate_position_catalog_list_sync,
)
from app.modules.hr.template_utils import find_hr_template_bytes
from app.platform.identity.models import User
from tests.modules.hr.support import as_role, use_scope
from tests.modules.hr.test_sop_directory import (
    _catalog,
    _create_position,
    _dept,
    _filename,
    _import,
    _sections,
    _set_position_sections,
    _sop,
    _standard,
)

CATALOG = "/api/v1/hr/sop-catalog/directory"
BATCH_EXPORT = f"{CATALOG}/catalog-list/batch-export"
TRAINING_CATEGORIES = f"{CATALOG}/catalog-list/training-categories"
DOC_TITLE = "员工培训目录清单"


# ── 造数 ──


async def _seed_position(client: AsyncClient, name: str = "目录清单工") -> dict[str, Any]:
    """一个挂了两个板块的岗位：板块「发酵生产（二）」有 1、2 号文件，「提炼生产」有 2、3 号文件
    （2 号两板块共有，并集里只出现一次）。返回部门、岗位和两个板块。"""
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
    by_name = {section["name"]: section for section in await _sections(client, dept)}
    position = await _create_position(client, dept, name)
    await _set_position_sections(
        client, position["id"], [by_name["发酵生产（二）"]["id"], by_name["提炼生产"]["id"]]
    )
    return {"dept": dept, "position": position, "a": by_name["发酵生产（二）"], "b": by_name["提炼生产"]}


# ── 调接口 ──


async def _catalog_of(client: AsyncClient, position_id: str, *, draft: bool = False) -> dict[str, Any]:
    """岗位清单（draft=True 取当前板块并集），返回 data；状态码不是 200 直接让用例失败。"""
    url = f"{CATALOG}/{position_id}/catalog-list" + ("/draft" if draft else "")
    res = await client.get(url)
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()["data"]
    return data


async def _save(
    client: AsyncClient,
    position_id: str,
    items: list[dict[str, Any]],
    training_category: str | None = None,
    base_version: int | str | None = None,
    *,
    without_version: bool = False,
) -> Any:
    """整体保存清单，返回响应（用例自己断言状态码）。

    base_version 默认 None：先取当前清单的版本再保存——模拟真实前端「打开弹窗拿到版本、
    原样回传」（草稿传 "draft"）。取版本的 GET 不炸（外部门岗位的保存用例要先经过这一步、
    真正的断言落在 PUT 上）。要构造版本冲突的用例显式传 base_version；
    without_version=True 刻意不传（base_version 必填，接口应 422）。"""
    payload: dict[str, Any] = {"training_category": training_category, "items": items}
    if not without_version:
        if base_version is None:
            res = await client.get(
                f"{CATALOG}/{position_id}/catalog-list"
            )
            data = res.json()["data"] if res.status_code == 200 else None
            base_version = data["version"] if data and data["is_saved"] else "draft"
        payload["base_version"] = base_version
    return await client.put(f"{CATALOG}/{position_id}/catalog-list", json=payload)


def _line(number: str, name: str, **extra: Any) -> dict[str, Any]:
    """一条手填明细（不带 id = 新增）。"""
    return {"sop_number": number, "file_name": name, "source": "manual", **extra}


def _numbers(catalog: dict[str, Any]) -> list[str]:
    """清单明细的文件编号，按清单顺序。"""
    return [item["sop_number"] for item in catalog["items"]]


def _rows_xml(docx_bytes: bytes) -> list[str]:
    """docx 正文里的全部表格行 XML（按先后）。"""
    with ZipFile(BytesIO(docx_bytes)) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    return re.findall(r"<w:tr[ >].*?</w:tr>", xml, flags=re.S)


def _table_texts(docx_bytes: bytes) -> list[str]:
    """docx 第一个表格逐行的文字；合并格在 row.cells 里会重复出现，按格子元素去重。"""
    texts: list[str] = []
    for row in Document(BytesIO(docx_bytes)).tables[0].rows:
        seen: list[Any] = []
        parts: list[str] = []
        for cell in row.cells:
            if cell._tc in seen:
                continue
            seen.append(cell._tc)
            parts.append(cell.text)
        texts.append("".join(parts))
    return texts


# ══ 读：没保存过给板块并集的草稿 ══


async def test_unsaved_catalog_returns_draft_from_sections(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """测试目标：岗位没保存过清单时，读到的明细 = 所挂板块文件的并集（共有文件只出现一次、
    按板块勾选先后排，与岗位详情的文件清单一致），每行记着来自哪个板块、没有 id；
    is_saved 为 false、培训类别为空；草稿不落库。"""
    seeded = await _seed_position(client)
    position_id = seeded["position"]["id"]

    catalog = await _catalog_of(client, position_id)

    assert catalog["is_saved"] is False
    assert catalog["training_category"] is None
    assert catalog["position"]["name"] == "目录清单工"
    assert _numbers(catalog) == [_sop(1), _sop(2), _sop(3)]
    assert [
        (item["section_name"], item["source"], item["id"], item["sort_order"])
        for item in catalog["items"]
    ] == [
        ("发酵生产（二）", "section", None, 0),
        ("发酵生产（二）", "section", None, 1),
        ("提炼生产", "section", None, 2),
    ]
    detail = (await client.get(f"{CATALOG}/{position_id}")).json()["data"]
    assert [(item["sop_number"], item["file_name"], item["sop_document_id"]) for item in catalog["items"]] == [
        (item["sop_number"], item["file_name"], item["sop_document_id"])
        for group in detail["groups"]
        for item in group["items"]
    ]
    rows = (
        await db_session.execute(
            select(SopPositionCatalog).where(SopPositionCatalog.position_id == position_id)
        )
    ).scalars().all()
    assert rows == [], "草稿只是现算的，不该落库"


# ══ 保存 ══


async def test_saved_catalog_is_independent_of_sections_until_reseeded(
    client: AsyncClient,
) -> None:
    """测试目标：保存后清单归岗位自己——板块里的文件再变，读到的清单不变；
    「重新从板块带出」（草稿接口）才反映板块的最新并集，且不动已保存的内容和培训类别。"""
    seeded = await _seed_position(client)
    position_id = seeded["position"]["id"]
    draft = await _catalog_of(client, position_id)
    third, first = draft["items"][2], draft["items"][0]  # 留 3 号、1 号，去掉 2 号并调换顺序
    res = await _save(
        client,
        position_id,
        [{**third, "file_name": "改名后的三号文件"}, first, _line("", "公司管理制度培训")],
        training_category="岗位培训",
    )
    assert res.status_code == 200, res.text
    assert "清单 3 行" in res.json()["message"]

    saved = await _catalog_of(client, position_id)
    assert saved["is_saved"] is True
    assert saved["training_category"] == "岗位培训"
    assert _numbers(saved) == [_sop(3), _sop(1), ""]
    assert saved["items"][0]["file_name"] == "改名后的三号文件"
    assert saved["items"][0]["section_name"] == "提炼生产"
    assert saved["items"][2]["source"] == "manual"

    # 板块多了一份 4 号文件：已保存的清单不变，草稿才有它
    await _import(
        client,
        seeded["dept"],
        [
            (
                _filename("发酵生产（二）", "替考拉宁"),
                _catalog("发酵生产：替考拉宁", _standard(_sop(1), _sop(2), _sop(4))),
            )
        ],
    )
    assert _numbers(await _catalog_of(client, position_id)) == [_sop(3), _sop(1), ""]
    reseeded = await _catalog_of(client, position_id, draft=True)
    assert reseeded["is_saved"] is True
    assert reseeded["training_category"] == "岗位培训"
    assert _numbers(reseeded) == [_sop(1), _sop(2), _sop(4), _sop(3)]


async def test_save_is_full_replacement_and_reuses_row_ids(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """测试目标：再次保存是全量替换——带 id 的行复用原来那行（id 不变）、顺序按传入顺序、
    不在这次保存里的行软删；不带 id 的行新增；同一 id 传两次时第二次按新增处理，不互相覆盖；
    清空保存后仍是「已保存的空清单」，不回退成板块草稿。"""
    seeded = await _seed_position(client)
    position_id = seeded["position"]["id"]
    draft = await _catalog_of(client, position_id)

    assert (await _save(client, position_id, draft["items"], "岗位培训")).status_code == 200
    first = await _catalog_of(client, position_id)
    by_number = {item["sop_number"]: item for item in first["items"]}

    third, first_row, manual = by_number[_sop(3)], by_number[_sop(1)], _line("TEM.01", "手填项")
    assert (
        await _save(client, position_id, [third, first_row, manual, dict(third)])
    ).status_code == 200
    second = await _catalog_of(client, position_id)
    assert _numbers(second) == [_sop(3), _sop(1), "TEM.01", _sop(3)]
    assert [item["sort_order"] for item in second["items"]] == [0, 1, 2, 3]
    assert [item["id"] for item in second["items"][:2]] == [third["id"], first_row["id"]]
    assert second["items"][3]["id"] not in {third["id"], first_row["id"]}
    removed = (
        await db_session.execute(
            select(SopPositionCatalogItem).where(SopPositionCatalogItem.sop_number == _sop(2))
        )
    ).scalars().all()
    assert len(removed) == 1 and removed[0].is_deleted is True, "2 号文件那次没保存，原行应软删"

    assert (await _save(client, position_id, [], "岗位培训")).status_code == 200
    emptied = await _catalog_of(client, position_id)
    assert emptied["is_saved"] is True
    assert emptied["items"] == []
    assert emptied["training_category"] == "岗位培训"


async def test_save_rejects_stale_version(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """测试目标：两人同时编辑同一份清单，后提交的带旧版本（base_version）保存 → 409，
    不会用旧快照覆盖前者（review 9：全量替换没有版本校验时后到者静默丢前者的改动）。
    草稿哨兵同理：A 打开时还是草稿，别人先存过，A 带 "draft" 再保存 → 409。
    版本对得上照常保存；不传版本 → 422（必填，没有旧客户端可兼容）。"""
    seeded = await _seed_position(client)
    position_id = seeded["position"]["id"]
    draft = await _catalog_of(client, position_id)
    assert draft["version"] == 0, "没保存过（草稿）版本应为 0"

    # A 先保存（A 打开时是草稿，版本传 "draft"）
    first = await _save(
        client, position_id, draft["items"], "岗位培训", "draft",
    )
    assert first.status_code == 200, first.text
    saved = await _catalog_of(client, position_id)
    assert saved["version"] == 1, "首次保存后版本应为 1（version = 已保存次数）"

    # B 也拿着打开时的草稿版本（"draft"）再保存：A 已经先存了，B 409，A 的内容原样保留
    stale = await _save(client, position_id, [], "B的类别", "draft")
    assert stale.status_code == 409, stale.text
    assert "重新加载" in stale.json()["message"]
    kept = await _catalog_of(client, position_id)
    assert kept["training_category"] == "岗位培训"
    assert _numbers(kept) == _numbers(saved)

    # B 还拿着 A 存完那个时刻的旧整数版本再改一版再保存：中间 A 又存了一次 → 409
    stale_int = await _save(client, position_id, [], "B的类别", saved["version"])
    await _save(client, position_id, kept["items"], "A的类别", kept["version"])
    resaved = await _catalog_of(client, position_id)
    assert resaved["version"] > saved["version"], "再次保存版本必须前进"
    stale_int = await _save(client, position_id, [], "B的类别", saved["version"])
    assert stale_int.status_code == 409, stale_int.text
    assert _numbers(await _catalog_of(client, position_id)) == _numbers(resaved), (
        "409 的保存不能覆盖他处的新内容"
    )

    # 带当前版本保存：通过，版本继续往前走
    fresh = await _save(
        client, position_id, kept["items"], "B的类别", resaved["version"],
    )
    assert fresh.status_code == 200, fresh.text
    advanced = await _catalog_of(client, position_id)
    assert advanced["training_category"] == "B的类别"
    assert advanced["version"] == resaved["version"] + 1


async def test_save_version_always_advances(client: AsyncClient) -> None:
    """测试目标：版本必须每次保存都前进（review 2nd-1）——只改明细、表头字段（培训类别）
    一个都没变的保存也要 +1；此前拿 updated_at 当版本时这种保存行不发 UPDATE、版本原地不动。"""
    seeded = await _seed_position(client)
    position_id = seeded["position"]["id"]
    saved = await _save(client, position_id, [], "岗位培训", "draft")
    assert saved.status_code == 200, saved.text
    snapshot = await _catalog_of(client, position_id)

    # 原样重存：培训类别、明细全没变
    again = await _save(
        client, position_id, snapshot["items"], snapshot["training_category"],
        snapshot["version"],
    )
    assert again.status_code == 200, again.text
    repeated = await _catalog_of(client, position_id)
    assert repeated["version"] == snapshot["version"] + 1, "内容没变的保存版本也要 +1"


async def test_save_without_version_is_rejected(client: AsyncClient) -> None:
    """测试目标：base_version 必填（review 2nd-1 收口）——不传 422，不存在「不传不校验」
    的旁路（接口随本 PR 新增，没有旧客户端可兼容）。"""
    seeded = await _seed_position(client)
    position_id = seeded["position"]["id"]
    draft = await _catalog_of(client, position_id)

    res = await _save(
        client, position_id, draft["items"], "岗位培训", without_version=True,
    )
    assert res.status_code == 422, res.text
    assert (await _catalog_of(client, position_id))["is_saved"] is False


async def test_save_after_position_deleted_is_404(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """测试目标：保存与删除岗位并发的口径（review 2nd-1）——岗位先被删除（连带软删清单），
    之后落进来的保存请求 404，不会把清单复活、留下孤儿明细。"""
    seeded = await _seed_position(client)
    position_id = seeded["position"]["id"]
    saved = await _save(client, position_id, [], "岗位培训", "draft")
    assert saved.status_code == 200, saved.text

    res = await client.delete(f"{CATALOG}/{position_id}")
    assert res.status_code == 200, res.text
    # 删除后按保存流程再打：_get_position 锁住读到的已是删除后的状态 → 404
    stale = await _save(client, position_id, [], "迟到的类别", "draft")
    assert stale.status_code == 404, stale.text
    orphan = (await db_session.execute(
        select(SopPositionCatalogItem)
        .join(SopPositionCatalog, SopPositionCatalog.id == SopPositionCatalogItem.catalog_id)
        .where(SopPositionCatalog.position_id == UUID(position_id))
    )).scalars().all()
    assert all(row.is_deleted for row in orphan), "岗位删了不能再有有效清单明细"


async def test_save_rejects_blank_file_name_with_row_number(client: AsyncClient) -> None:
    """测试目标：明细的文件名称去空白后不能为空，报错带行号；整次保存不落库。"""
    seeded = await _seed_position(client)
    position_id = seeded["position"]["id"]

    res = await _save(client, position_id, [_line("A", "有名字"), _line("B", "   ")])

    assert res.status_code == 400, res.text
    assert "第 2 行的文件名称不能为空" in res.json()["message"]
    assert (await _catalog_of(client, position_id))["is_saved"] is False


# ══ 导出 ══


async def test_export_fills_header_clones_rows_and_keeps_signature_last(
    client: AsyncClient,
) -> None:
    """测试目标：导出的 Word 表头三个标记换成部门 / 岗位 / 培训类别，明细行数 = 清单行数，
    签署行仍在最后，全文没有残留标记；表头三行标了「标题行重复」，表头与首条明细、
    末条明细与签署行设了同页（keepNext）；文件名带部门和岗位。"""
    seeded = await _seed_position(client)
    position_id = seeded["position"]["id"]
    draft = await _catalog_of(client, position_id)
    items = [draft["items"][0], draft["items"][2], _line("", "公司管理制度培训")]
    assert (await _save(client, position_id, items, "岗位培训")).status_code == 200

    res = await client.get(f"{CATALOG}/{position_id}/catalog-list/export")

    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    assert unquote(res.headers["content-disposition"]) == (
        f"attachment; filename*=utf-8''{DOC_TITLE}_{seeded['dept']}_目录清单工.docx"
    )
    texts = _table_texts(res.content)
    assert len(texts) == 3 + 3 + 1
    assert "目录清单工" in texts[0] and seeded["dept"] in texts[0]
    assert texts[1] == "培训类别岗位培训"
    assert texts[3] == "第01号测试文件" + _sop(1)
    assert texts[4] == "第02号测试文件" + _sop(3)
    assert texts[5] == "公司管理制度培训"
    assert texts[-1].startswith("编制人/日期") and "审核人/日期" in texts[-1]
    assert not any("{" in text for text in texts), "导出文件里不该残留 {标记}"

    rows = _rows_xml(res.content)
    header = [index for index, row in enumerate(rows) if "<w:tblHeader" in row]
    kept = [index for index, row in enumerate(rows) if "<w:keepNext" in row]
    assert header == [0, 1, 2]
    assert kept == [0, 1, 2, len(rows) - 2]


async def test_export_uses_draft_when_never_saved(client: AsyncClient) -> None:
    """测试目标：没保存过清单的岗位也能直接导出，明细按板块并集现算，培训类别留空。"""
    seeded = await _seed_position(client)

    res = await client.get(f"{CATALOG}/{seeded['position']['id']}/catalog-list/export")

    assert res.status_code == 200, res.text
    texts = _table_texts(res.content)
    assert len(texts) == 3 + 3 + 1
    assert texts[1] == "培训类别"


async def test_export_without_lines_is_rejected(client: AsyncClient) -> None:
    """测试目标：岗位没有明细（没挂板块，或保存成了空清单）时不给只有表头的空清单，400 点名。"""
    dept = _dept()
    empty = await _create_position(client, dept, "空岗位")

    res = await client.get(f"{CATALOG}/{empty['id']}/catalog-list/export")

    assert res.status_code == 400, res.text
    assert "没有明细" in res.json()["message"]
    assert (await _save(client, empty["id"], [], "岗位培训")).status_code == 200
    res = await client.get(f"{CATALOG}/{empty['id']}/catalog-list/export")
    assert res.status_code == 400, res.text


async def test_batch_export_zips_one_docx_per_position_with_lines(client: AsyncClient) -> None:
    """测试目标：批量导出按岗位列表的筛选口径（部门 / 关键词）出 zip，每个有明细的岗位一份、
    文件名带部门和岗位；没有明细的岗位不进压缩包；筛不到岗位或有岗位但都没明细时 400。"""
    seeded = await _seed_position(client, "批量甲")
    await _create_position(client, seeded["dept"], "批量乙")  # 没挂板块：没有明细
    saved = await _catalog_of(client, seeded["position"]["id"])
    assert (
        await _save(client, seeded["position"]["id"], saved["items"][:1], "岗位培训")
    ).status_code == 200

    res = await client.get(BATCH_EXPORT, params={"department": seeded["dept"]})

    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("application/zip")
    zip_name = unquote(res.headers["content-disposition"]).split("utf-8''")[-1]
    assert zip_name.startswith(f"{DOC_TITLE}_{seeded['dept']}_") and zip_name.endswith(".zip")
    with ZipFile(BytesIO(res.content)) as archive:
        names = archive.namelist()
        texts = _table_texts(archive.read(names[0]))
    assert names == [f"{DOC_TITLE}_{seeded['dept']}_批量甲.docx"]
    assert len(texts) == 3 + 1 + 1
    assert "批量甲" in texts[0] and "岗位培训" in texts[1]

    only_empty = await client.get(
        BATCH_EXPORT, params={"department": seeded["dept"], "keyword": "批量乙"}
    )
    assert only_empty.status_code == 400, only_empty.text
    assert "都没有清单明细" in only_empty.json()["message"]
    nobody = await client.get(BATCH_EXPORT, params={"keyword": "不存在的岗位"})
    assert nobody.status_code == 400, nobody.text


async def test_training_categories_list_used_values(client: AsyncClient) -> None:
    """测试目标：培训类别联想词 = 已保存清单上用过的值，去重；没填的不出现。"""
    seeded = await _seed_position(client)
    other = await _create_position(client, seeded["dept"], "联想乙")
    blank = await _create_position(client, seeded["dept"], "联想丙")
    for position_id, category in (
        (seeded["position"]["id"], "安全培训"),
        (other["id"], "岗位培训"),
        (blank["id"], "  "),
    ):
        assert (await _save(client, position_id, [_line("A", "x")], category)).status_code == 200

    res = await client.get(TRAINING_CATEGORIES)

    assert res.status_code == 200, res.text
    assert {"安全培训", "岗位培训"} <= set(res.json()["data"])


# ══ 删除联动 ══


async def test_deleting_position_soft_deletes_its_catalog(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """测试目标：删除岗位时它的清单和明细一并软删；岗位删了清单接口随之 404，不留孤儿数据。"""
    seeded = await _seed_position(client)
    position_id = seeded["position"]["id"]
    draft = await _catalog_of(client, position_id)
    assert (await _save(client, position_id, draft["items"], "岗位培训")).status_code == 200

    assert (await client.delete(f"{CATALOG}/{position_id}")).status_code == 200

    assert (await client.get(f"{CATALOG}/{position_id}/catalog-list")).status_code == 404
    catalogs = (
        await db_session.execute(
            select(SopPositionCatalog).where(SopPositionCatalog.position_id == position_id)
        )
    ).scalars().all()
    items = (
        await db_session.execute(
            select(SopPositionCatalogItem).where(
                SopPositionCatalogItem.catalog_id.in_([row.id for row in catalogs])
            )
        )
    ).scalars().all()
    assert len(catalogs) == 1 and catalogs[0].is_deleted is True
    assert len(items) == 3 and all(row.is_deleted for row in items)


# ══ 数据范围与权限 ══


async def test_scoped_admin_can_only_touch_own_department_catalog(
    client: AsyncClient, test_user: User
) -> None:
    """测试目标：数据范围受限的培训管理员只能看、改、导自己授权部门岗位的清单；
    别的部门岗位的清单读 / 保存 / 导出都是 403，批量导出按部门筛不到岗位时 400。"""
    seeded = await _seed_position(client)
    other_position = await _create_position(client, _dept(), "外部门岗位")
    position_id = seeded["position"]["id"]
    use_scope(app, test_user, frozenset({seeded["dept"]}))

    catalog = await _catalog_of(client, position_id)
    assert (await _save(client, position_id, catalog["items"], "岗位培训")).status_code == 200
    assert (await client.get(f"{CATALOG}/{position_id}/catalog-list/export")).status_code == 200
    assert (await client.get(BATCH_EXPORT, params={"department": seeded["dept"]})).status_code == 200

    for response in (
        await client.get(f"{CATALOG}/{other_position['id']}/catalog-list"),
        await _save(client, other_position["id"], [_line("A", "x")]),
        await client.get(f"{CATALOG}/{other_position['id']}/catalog-list/export"),
    ):
        assert response.status_code == 403, response.text
    assert (await client.get(BATCH_EXPORT)).status_code == 200
    only_other = await client.get(BATCH_EXPORT, params={"department": "不存在的部门"})
    assert only_other.status_code == 400, only_other.text


async def test_read_role_views_and_exports_but_only_manage_roles_save(client: AsyncClient) -> None:
    """测试目标：只有培训查看权限的人能看清单、能导出，保存 403；
    只有独立岗位目录权限（没有培训管理）的培训管理员照样能保存。
    保存走真实流程（带 base_version）——权限拦截发生在入参校验之后，裸载荷只会先吃 422。"""
    seeded = await _seed_position(client)
    position_id = seeded["position"]["id"]

    with as_role({"hr:training:read"}):
        assert (await client.get(f"{CATALOG}/{position_id}/catalog-list")).status_code == 200
        assert (await client.get(f"{CATALOG}/{position_id}/catalog-list/export")).status_code == 200
        assert (await client.get(BATCH_EXPORT)).status_code == 200
        assert (await _save(client, position_id, [_line("A", "x")], "岗位培训")).status_code == 403

    with as_role({"hr:training:position:manage"}):
        res = await _save(client, position_id, [_line("A", "x")], "岗位培训")
    assert res.status_code == 200, res.text
    assert _numbers(res.json()["data"]) == ["A"]


# ══ 生成器 ══


def test_generator_marks_repeating_header_and_keeps_signature_attached() -> None:
    """测试目标：生成器在默认模板上克隆出与明细等量的行、表头标记全部替换；模板行以上三行
    标「标题行重复」，表头三行和末条明细带 keepNext（表头跟首条明细、末条明细跟签署行同页），
    没有残留标记。"""
    items = [{"sop_number": f"SOP.98.{index:04d}", "file_name": f"第{index}号文件"} for index in range(5)]

    output = generate_position_catalog_list_sync(
        {"department": "甲部", "position_name": "乙岗", "training_category": "岗位培训", "items": items}
    )

    texts = _table_texts(output.getvalue())
    assert len(texts) == 3 + 5 + 1
    assert texts[0] == "部门甲部岗位乙岗  "  # 模板里岗位名称格自带两个尾随空格
    assert texts[1] == "培训类别岗位培训"
    assert texts[3:8] == [f"第{index}号文件SOP.98.{index:04d}" for index in range(5)]
    assert texts[-1] == "编制人/日期审核人/日期"
    rows = _rows_xml(output.getvalue())
    header = [index for index, row in enumerate(rows) if "<w:tblHeader" in row]
    kept = [index for index, row in enumerate(rows) if "<w:keepNext" in row]
    assert header == [0, 1, 2]
    assert kept == [0, 1, 2, len(rows) - 2]


def test_generator_rejects_empty_items_and_missing_template_row() -> None:
    """测试目标：生成器对空明细和模板行定位不到一律 400（review 2nd-7）——两个新生成器
    契约一致：不留空行兜底（{$index+1} 这类符号开头的标记新正则不清、会留成字面量）。"""
    with pytest.raises(HTTPException) as empty:
        generate_position_catalog_list_sync(
            {"department": "甲部", "position_name": "乙岗", "training_category": "培训", "items": []}
        )
    assert empty.value.status_code == 400

    # 模板行搬到表格外（段落里）：_find_template_row 定位不到 → 400
    default = find_hr_template_bytes("position_catalog_list")
    broken = Document(BytesIO(default))
    table = broken.tables[0]
    row = table.rows[3]  # 明细模板行（表头三行之后）
    row._tr.getparent().remove(row._tr)
    buf = BytesIO()
    broken.save(buf)
    with pytest.raises(HTTPException) as missing:
        generate_position_catalog_list_sync(
            {
                "department": "甲部", "position_name": "乙岗", "training_category": "培训",
                "items": [{"sop_number": "A", "file_name": "文件"}],
            },
            template_bytes=buf.getvalue(),
        )
    assert missing.value.status_code == 400
    assert "明细模板行" in missing.value.detail
