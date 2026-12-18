"""内训师名录导出测试：模板行克隆、筛选与数据范围同列表、模板自维护接线。

名录是给人签字的正式文件（附件 9）：每名内训师一行，表头与签署行原样保留。
共享开发库有真实内训师台账，人员全部用随机部门名隔离，断言只围绕自己造的数据。
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from io import BytesIO
from typing import Any
from urllib.parse import quote

import pytest
from docx import Document
from docx.document import Document as DocumentObject
from docx.oxml.ns import qn
from docx.table import _Cell, _Row
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.models import HrTrainer
from app.modules.hr.service import training_template_store as store
from app.modules.hr.service.trainer_directory_generator import (
    generate_trainer_directory_sync,
)
from app.modules.hr.service.training_template_registry import TEMPLATES_BY_KEY
from app.modules.hr.template_utils import find_hr_template_bytes
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand

TEMPLATE_KEY = "trainer_directory"


# ───────────────────────── 造数据 / 读导出件 ─────────────────────────


async def _add_trainer(
    db_session: AsyncSession,
    *,
    name: str,
    department: str,
    trainable_departments: str | None = None,
    qualification_scope: str | None = "相关知识及SOP培训",
    is_level1: str | None = "-",
    is_deleted: bool = False,
    certification_date: date | None = date(2024, 3, 5),
    confirmation_date: date | None = date(2025, 4, 2),
    remarks: str | None = None,
) -> HrTrainer:
    """造一名内训师；可培训部门缺省与所在部门相同。"""
    trainer = HrTrainer(
        name=name, department=department,
        trainable_departments=trainable_departments if trainable_departments is not None else department,
        qualification_scope=qualification_scope,
        certification_date=certification_date, confirmation_date=confirmation_date,
        is_level1=is_level1, is_deleted=is_deleted, remarks=remarks,
    )
    db_session.add(trainer)
    await db_session.flush()
    return trainer


def _rows(doc: DocumentObject) -> list[list[str]]:
    """表格每行各单元格文字；合并单元格只取一次（与导出件读到的一致）。"""
    result: list[list[str]] = []
    for row in doc.tables[0].rows:
        cells: list[str] = []
        seen: list[Any] = []
        for cell in row.cells:
            if any(cell._tc is tc for tc in seen):
                continue
            seen.append(cell._tc)
            cells.append(cell.text)
        result.append(cells)
    return result


def _last_cell(row: _Row) -> _Cell:
    """行里最后一个真实单元格（「备注」格）。行内有合并单元格，按 row.cells 下标取会错位。"""
    return _Cell(row._tr.tc_lst[-1], row.table)


def _document_text(doc: DocumentObject) -> str:
    """正文 + 页眉的全部文字，查残留标记和某个名字在不在整份文件里。"""
    parts = ["".join(t.text or "" for t in doc.element.body.iter(qn("w:t")))]
    for section in doc.sections:
        for part in (section.header, section.footer):
            if not part.is_linked_to_previous:
                parts.extend(p.text for p in part.paragraphs)
    return "\n".join(parts)


def _data_rows(content: bytes) -> list[list[str]]:
    """导出件的数据行（去掉表头与签署行）。"""
    rows = _rows(Document(BytesIO(content)))
    return [row for row in rows[1:] if "制定人" not in "".join(row)]


def _trainer(name: str, **overrides: Any) -> dict[str, Any]:
    return {
        "name": name,
        "trainable_departments": f"{name}可培训部门",
        "qualification_scope": f"{name}资格范围",
        "certification_date": "2024-03-05",
        "confirmation_date": date(2025, 4, 2),
        "remarks": None,
        "department": None,
        **overrides,
    }


@contextmanager
def _scope(departments: frozenset[str], test_user: User, own: str | None = None) -> Iterator[None]:
    """把当前请求的数据范围换成「只授权这几个部门」，用完还原（不动 client 夹具的其它覆盖）。"""
    previous = app.dependency_overrides.get(get_hr_scope)

    async def _scoped() -> HrAccessContext:
        return HrAccessContext(
            user=test_user, data_scope="department", department=own,
            employee_number=test_user.employee_no, scoped_departments=departments,
        )

    app.dependency_overrides[get_hr_scope] = _scoped
    try:
        yield
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_hr_scope, None)
        else:
            app.dependency_overrides[get_hr_scope] = previous


# ───────────────────────── 注册表 ↔ 默认模板 ─────────────────────────


def test_default_template_markers_all_registered() -> None:
    """名录默认模板里的每个标记都登记在注册表：HR 下载默认模板改完传回时，
    上传向导不会把模板自带的标记报成「不被识别」。"""
    tdef = TEMPLATES_BY_KEY[TEMPLATE_KEY]
    registered = {m.name for m in tdef.markers}
    assert set(store.default_template_markers(TEMPLATE_KEY)) <= registered
    # 克隆靠它定位模板行，两个循环标记必须成对必填，缺一个上传就被拒
    assert "{#内训师}" in tdef.required_markers and "{/内训师}" in tdef.required_markers


# ───────────────────────── 生成器 ─────────────────────────


class TestTrainerDirectoryGenerator:
    def test_rows_cloned_per_trainer_and_signoff_row_kept(self) -> None:
        """每名内训师克隆出一行、序号从 1 连续；表头文字不变，签署行跟在数据之后，全文无残留标记。"""
        trainers = [_trainer("甲"), _trainer("乙"), _trainer("丙")]

        doc = Document(generate_trainer_directory_sync(trainers))
        rows = _rows(doc)

        assert rows[0][0].startswith("序号") and rows[0][1].startswith("姓名")
        assert len(rows) == 1 + len(trainers) + 1
        for seq, trainer in enumerate(trainers, start=1):
            assert rows[seq] == [
                str(seq), trainer["name"], trainer["trainable_departments"],
                trainer["qualification_scope"], "2024.03.05", "2025.04.02", "",
            ]
        assert "制定人" in rows[-1][0] and "审核人" in rows[-1][2]
        text = _document_text(doc)
        assert "{" not in text and "}" not in text

    def test_optional_markers_remark_and_own_department(self) -> None:
        """自定义模板写了可选的 {备注} {所属部门}：导出填上备注与所在部门；不写就没有这两项。"""
        default = find_hr_template_bytes(TEMPLATE_KEY)
        custom = Document(BytesIO(default))
        template_row = custom.tables[0].rows[1]
        template_row.cells[2].text = "{可培训部门}（{所属部门}）"
        _last_cell(template_row).text = "{备注}"
        buf = BytesIO()
        custom.save(buf)
        trainer = _trainer("甲", remarks="兼任内训师", department="质量保证部")

        with_optional = _rows(Document(generate_trainer_directory_sync([trainer], template_bytes=buf.getvalue())))
        assert with_optional[1][2] == "甲可培训部门（质量保证部）"
        assert with_optional[1][6] == "兼任内训师"

        without = _rows(Document(generate_trainer_directory_sync([trainer])))
        assert without[1][2] == "甲可培训部门" and without[1][6] == ""

    def test_blank_fields_and_date_formats(self) -> None:
        """资格范围 / 日期没填的格子留空（不出现 None），不写横杠；日期一律点分写法，date 与 ISO 文本都认。"""
        blank = _trainer("甲", qualification_scope=None, trainable_departments=None,
                         certification_date=None, confirmation_date=None)
        iso = _trainer("乙", confirmation_date="2026-12-12")

        rows = _rows(Document(generate_trainer_directory_sync([blank, iso])))

        assert rows[1] == ["1", "甲", "", "", "", "", ""]
        assert rows[2][4] == "2024.03.05" and rows[2][5] == "2026.12.12"

    def test_no_trainers_or_missing_template_row_rejected(self) -> None:
        """空名单或模板行定位不到一律 400（review 2nd-7，与岗位目录清单生成器同一口径）：
        接口层已提前拦下、这里不可达，但契约保持一致——不留空行兜底，{$index+1} 这类
        符号开头的标记在兜底路径会留成字面量。"""
        with pytest.raises(HTTPException) as empty:
            generate_trainer_directory_sync([])
        assert empty.value.status_code == 400

        # 模板行搬到表格外（段落里）：_find_template_row 定位不到 → 400
        default = find_hr_template_bytes(TEMPLATE_KEY)
        broken = Document(BytesIO(default))
        table = broken.tables[0]
        row = table.rows[1]
        row._tr.getparent().remove(row._tr)
        buf = BytesIO()
        broken.save(buf)
        with pytest.raises(HTTPException) as missing:
            generate_trainer_directory_sync([_trainer("甲")], template_bytes=buf.getvalue())
        assert missing.value.status_code == 400
        assert "明细模板行" in missing.value.detail


# ───────────────────────── 导出接口 ─────────────────────────


class TestTrainerDirectoryExport:
    async def test_export_lists_active_trainers_in_list_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """导出的是该部门全部未删除的内训师，先后与台账列表一致；已删除的不出；文件名带部门。"""
        r = _rand()
        dept = f"名录部{r}"
        for name in (f"吴{r}", f"廖{r}", f"段{r}"):
            await _add_trainer(db_session, name=name, department=dept)
        removed = await _add_trainer(db_session, name=f"已删{r}", department=dept, is_deleted=True)

        res = await client.get("/api/v1/hr/trainers/export", params={"department": dept})
        assert res.status_code == 200, res.text
        assert res.headers["content-type"].startswith(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        assert res.headers["content-disposition"] == f"attachment; filename*=utf-8''{quote(f'内训师名录_{dept}.docx')}"

        listed = await client.get("/api/v1/hr/trainers", params={"department": dept, "page_size": 200})
        assert listed.status_code == 200, listed.text
        # 列表与导出走同一份筛选与排序：两边人名先后必须一致

        exported = _data_rows(res.content)
        assert [row[1] for row in exported] == [row["name"] for row in listed.json()["data"]]
        assert [row[0] for row in exported] == [str(i) for i in range(1, len(exported) + 1)]
        assert all(row[2] == dept for row in exported)
        text = _document_text(Document(BytesIO(res.content)))
        assert len(exported) == 3 and removed.name not in text and "{" not in text

    async def test_export_follows_training_department_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """不选部门整份导出：部门按培训系统的部门顺序排（高管在前、行政在后），不是按姓名先排。"""
        r = _rand()
        top, bottom = f"高管{r}", f"行政部{r}"
        await _add_trainer(db_session, name=f"甲{r}", department=top)
        await _add_trainer(db_session, name=f"乙{r}", department=bottom)

        res = await client.get("/api/v1/hr/trainers/export")
        assert res.status_code == 200, res.text
        assert res.headers["content-disposition"] == f"attachment; filename*=utf-8''{quote('内训师名录.docx')}"

        exported = [row[1] for row in _data_rows(res.content)]
        assert exported.index(f"甲{r}") < exported.index(f"乙{r}")

    async def test_export_follows_keyword_and_level1_filters(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """导出带当前筛选：关键词只留匹配的人，一级培训师筛选只留「是」的人。"""
        r = _rand()
        dept = f"筛选部{r}"
        await _add_trainer(db_session, name=f"张{r}", department=dept, is_level1="一级培训师")
        await _add_trainer(db_session, name=f"李{r}", department=dept, trainable_departments="QA、QC")
        await _add_trainer(db_session, name=f"王{r}", department=dept, is_level1="一级培训师")

        by_name = _data_rows((await client.get(
            "/api/v1/hr/trainers/export", params={"department": dept, "keyword": f"张{r}"},
        )).content)
        assert [row[1] for row in by_name] == [f"张{r}"]

        by_trainable = _data_rows((await client.get(
            "/api/v1/hr/trainers/export", params={"department": dept, "keyword": "QC"},
        )).content)
        assert [row[1] for row in by_trainable] == [f"李{r}"]

        level1 = _data_rows((await client.get(
            "/api/v1/hr/trainers/export", params={"department": dept, "is_level1": "一级培训师"},
        )).content)
        assert {row[1] for row in level1} == {f"张{r}", f"王{r}"}

    async def test_no_match_returns_404_not_empty_template(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """没有符合条件的内训师时 404 点名原因，不给一份只有表头的空名录。"""
        dept = f"空名录部{_rand()}"
        await _add_trainer(db_session, name=f"甲{_rand()}", department=dept)

        missing_dept = await client.get("/api/v1/hr/trainers/export", params={"department": f"无此部门{_rand()}"})
        assert missing_dept.status_code == 404, missing_dept.text
        assert "没有符合条件的内训师" in missing_dept.json()["message"]

        no_keyword_match = await client.get(
            "/api/v1/hr/trainers/export", params={"department": dept, "keyword": "查不到的人"},
        )
        assert no_keyword_match.status_code == 404, no_keyword_match.text

    async def test_restricted_user_exports_only_scoped_departments(
        self, db_session: AsyncSession, test_user: User, client: AsyncClient,
    ) -> None:
        """授权两个部门的人：不选部门导出的是这两个部门的内训师，别的部门不出；选授权内的部门照常导出。"""
        r = _rand()
        mine_a, mine_b, other = f"授权甲部{r}", f"授权乙部{r}", f"未授权部{r}"
        await _add_trainer(db_session, name=f"甲部人{r}", department=mine_a)
        await _add_trainer(db_session, name=f"乙部人{r}", department=mine_b)
        await _add_trainer(db_session, name=f"外人{r}", department=other)

        with _scope(frozenset({mine_a, mine_b}), test_user, own=mine_a):
            res = await client.get("/api/v1/hr/trainers/export")
            assert res.status_code == 200, res.text
            names = {row[1] for row in _data_rows(res.content)}
            assert names == {f"甲部人{r}", f"乙部人{r}"}

            one_dept = await client.get("/api/v1/hr/trainers/export", params={"department": mine_b})
            assert one_dept.status_code == 200, one_dept.text
            assert [row[1] for row in _data_rows(one_dept.content)] == [f"乙部人{r}"]

    async def test_out_of_scope_department_rejected_for_list_and_export(
        self, db_session: AsyncSession, test_user: User, client: AsyncClient,
    ) -> None:
        """范围受限的人点名授权外的部门：列表与导出都 403。

        以前列表不拦：只授权一个部门的人被静默换成自己部门的数据，授权多个部门的人
        能拿到别的部门的内训师；导出与列表共用同一份筛选后两边口径一致。
        """
        r = _rand()
        mine, other = f"本部门{r}", f"别部门{r}"
        await _add_trainer(db_session, name=f"本部门人{r}", department=mine)
        await _add_trainer(db_session, name=f"别部门人{r}", department=other)

        for scoped in (frozenset({mine}), frozenset({mine, f"另一授权部{r}"})):
            with _scope(scoped, test_user, own=mine):
                listed = await client.get("/api/v1/hr/trainers", params={"department": other})
                assert listed.status_code == 403, listed.text
                exported = await client.get("/api/v1/hr/trainers/export", params={"department": other})
                assert exported.status_code == 403, exported.text

                # 点名自己授权的部门照常
                own_list = await client.get("/api/v1/hr/trainers", params={"department": mine})
                assert own_list.status_code == 200 and [t["name"] for t in own_list.json()["data"]] == [f"本部门人{r}"]
                own_export = await client.get("/api/v1/hr/trainers/export", params={"department": mine})
                assert own_export.status_code == 200, own_export.text

    async def test_restricted_user_without_department_gets_403(
        self, db_session: AsyncSession, test_user: User, client: AsyncClient,
    ) -> None:
        """数据范围受限但一个部门都没解析出来：导出 403，不能放开成全公司的内训师。"""
        await _add_trainer(db_session, name=f"甲{_rand()}", department=f"部门{_rand()}")

        with _scope(frozenset(), test_user):
            res = await client.get("/api/v1/hr/trainers/export")
            assert res.status_code == 403, res.text

    async def test_export_uses_current_custom_template(
        self, db_session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """有人上传过自定义名录模板：导出用当前自定义版，且按名录的注册键取模板。"""
        dept = f"自定义部{_rand()}"
        await _add_trainer(db_session, name=f"甲{_rand()}", department=dept)
        custom = Document(BytesIO(find_hr_template_bytes(TEMPLATE_KEY)))
        _last_cell(custom.tables[0].rows[0]).text = "备注\nRemark（自定义模板XYZ）"
        buf = BytesIO()
        custom.save(buf)

        loaded_keys: list[str] = []

        async def _fake_load(_db: AsyncSession, key: str) -> tuple[bytes, str]:
            loaded_keys.append(key)
            return buf.getvalue(), "custom"

        monkeypatch.setattr(store, "load_training_template_bytes", _fake_load)

        res = await client.get("/api/v1/hr/trainers/export", params={"department": dept})
        assert res.status_code == 200, res.text
        assert loaded_keys == [TEMPLATE_KEY]
        assert "自定义模板XYZ" in _rows(Document(BytesIO(res.content)))[0][6]
