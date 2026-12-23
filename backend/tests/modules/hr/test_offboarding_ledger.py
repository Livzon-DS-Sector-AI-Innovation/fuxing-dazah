"""离职台账（筛选 / 导出 / 保存视图 / 导出留痕）— 业务规则测试。

覆盖：各类筛选条件可单独 / 任意组合使用、列表带出证明状态（未开具 / 已开具 / 待签署 /
已签收 / 已过期）、签名图不进列表、导出字段可勾选且身份证脱敏、导出行为留痕、
常用条件保存为视图、台账接口全链路。真实 DB 回滚。
"""

import io
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from openpyxl import load_workbook
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.modules.hr.models import DepartureRecord
from app.modules.hr.offboarding import receipt
from app.modules.hr.offboarding import repository as repo
from app.modules.hr.offboarding.ledger import export as ledger_export
from app.modules.hr.offboarding.ledger import query as ledger_query
from app.modules.hr.offboarding.ledger import views as ledger_views
from app.modules.hr.offboarding.models import DepartureSavedView
from tests.modules.hr.conftest import _rand

TODAY = date.today()


# ── 测试数据 ───

async def _seed_ledger(db: AsyncSession) -> dict[str, str]:
    """三行互相可区分的台账数据，返回 {A/B/C: 姓名, dept: 部门}。

    A：补开证明并已在线签收（开具时间、签收方式、签收人都有）；
    B：什么都没办；
    C：存量——线下签过收（cert_sign_status=signed），平台没开过证明。
    部门名随机，与共享库其它数据隔离。
    """
    dept = _rand("台账部")
    stamp = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    name_a, name_b, name_c = f"线上甲{_rand()}", f"线下乙{_rand()}", f"线下丙{_rand()}"
    db.add_all([
        DepartureRecord(
            name=name_a, employee_number=f"LG{_rand()}", department=dept, position="操作工",
            offboarding_type="个人原因", gender="女", education="本科",
            id_card="350102199001011234", livo_entry_date=date(2019, 6, 1),
            offboarding_date=TODAY + timedelta(days=20),
            cert_issued_at=stamp, cert_sign_status="signed", cert_signed_at=stamp,
            cert_sign_name=name_a, cert_sign_channel="online",
        ),
        DepartureRecord(
            name=name_b, employee_number=f"LG{_rand()}", department=dept, position="操作工",
            offboarding_type="辞退", offboarding_reason=["部门劝退", "家庭原因"],
            employee_category="退休返聘", gender="男", education="大专",
            offboarding_date=TODAY - timedelta(days=10),
        ),
        DepartureRecord(
            name=name_c, employee_number=f"LG{_rand()}", department=dept, position="质检员",
            offboarding_type="辞职", gender="女", education="本科",
            offboarding_date=TODAY + timedelta(days=5), cert_sign_status="signed",
        ),
    ])
    await db.flush()
    return {"A": name_a, "B": name_b, "C": name_c, "dept": dept}


@pytest.fixture
async def seeded(db_session: AsyncSession) -> dict[str, str]:
    """台账测试数据（见 _seed_ledger）。"""
    return await _seed_ledger(db_session)


async def _names(db: AsyncSession, seeded: dict[str, str], **filters: Any) -> set[str]:
    rows, _total = await ledger_query.query(
        db, {"department": seeded["dept"], **filters}, scoped=None, page_size=200,
    )
    return {row["name"] for row in rows}


def _pick(seeded: dict[str, str], keys: str) -> set[str]:
    return {seeded[key] for key in keys}


# ═══════════════════════════════════════════════════════════════
# 列表：证明状态
# ═══════════════════════════════════════════════════════════════

async def test_query_carries_certificate_status(db_session: AsyncSession, seeded: dict[str, str]) -> None:
    """台账行带出证明状态：在线签收的是「已签收」且开具 / 签收信息齐全；没办过的「未开具」；
    存量线下签收的也算「已签收」。签名图 base64 不进列表。"""
    rows, total = await ledger_query.query(
        db_session, {"department": seeded["dept"]}, scoped=None, page_size=200,
    )
    assert total == 3
    by_name = {row["name"]: row for row in rows}
    assert all("cert_sign_image" not in row for row in rows)

    row_a = by_name[seeded["A"]]
    assert row_a["cert_status"] == "signed" and row_a["cert_status_label"] == "已签收"
    assert row_a["cert_issued"] is True and row_a["cert_signed"] is True
    assert row_a["cert_issued_at"] and row_a["cert_signed_at"] and row_a["cert_sign_name"] == seeded["A"]
    assert row_a["cert_sign_channel"] == "online"
    assert row_a["ledger_synced"] is False  # 测试直接写的行，不是飞书同步来的

    row_b = by_name[seeded["B"]]
    assert row_b["cert_status"] == "none" and row_b["cert_status_label"] == "未开具"
    assert row_b["cert_issued"] is False and row_b["cert_signed"] is False
    assert row_b["offboarding_reason"] == ["部门劝退", "家庭原因"]

    row_c = by_name[seeded["C"]]
    assert row_c["cert_status"] == "signed" and row_c["cert_signed"] is True
    assert row_c["cert_issued"] is False  # 存量：线下签收、平台未开证


def test_record_status_covers_every_state() -> None:
    """证明状态只看台账行上的几列：签收 > 待签署 > 已过期 > 开过证明 > 未开具。"""
    def status(**kwargs: Any) -> str:
        return receipt.record_status(DepartureRecord(name="x", department="d", position="p", **kwargs))

    assert status() == "none"
    assert status(cert_issued_at=datetime.now(UTC)) == "issued"
    assert status(cert_issued_at=datetime.now(UTC), cert_sign_status="expired") == "expired"
    assert status(cert_sign_status="pending") == "pending"
    assert status(cert_sign_status="pending", cert_sign_image="data:image/png;base64,AAAA") == "pending"
    assert status(cert_sign_status="signed") == "signed"


# ═══════════════════════════════════════════════════════════════
# 筛选：可单独使用
# ═══════════════════════════════════════════════════════════════

@pytest.mark.parametrize(("filters", "expected"), [
    ({"gender": "女"}, "AC"),
    ({"gender": "男"}, "B"),
    ({"education": "本科"}, "AC"),
    ({"education": "大专"}, "B"),
    ({"position": "质检员"}, "C"),
    ({"offboarding_type": "辞退"}, "B"),
    ({"offboarding_reason": "家庭原因"}, "B"),  # JSON 多选值包含
    ({"employee_category": "退休返聘"}, "B"),
    ({"cert_issued": True}, "A"),
    ({"cert_issued": False}, "BC"),
    ({"cert_signed": True}, "AC"),
    ({"cert_signed": False}, "B"),
])
async def test_single_filters(db_session: AsyncSession, seeded: dict[str, str], filters: dict[str, Any], expected: str) -> None:
    """每类筛选单独用各命中该命中的行：性别、学历、职位、离职类型、离职原因（多选包含）、用工类别、
    证明是否开具、是否签收。"""
    assert await _names(db_session, seeded, **filters) == _pick(seeded, expected)


async def test_date_range_keyword_and_combination(db_session: AsyncSession, seeded: dict[str, str]) -> None:
    """日期范围（单边/双边）、关键词（职位/部门模糊）、任意条件组合都要正确求交集；「%」当普通字符。"""
    assert await _names(db_session, seeded, offboarding_date_from=TODAY - timedelta(days=1)) == _pick(seeded, "AC")
    assert await _names(db_session, seeded, offboarding_date_to=TODAY) == _pick(seeded, "B")
    assert await _names(
        db_session, seeded,
        offboarding_date_from=TODAY - timedelta(days=15), offboarding_date_to=TODAY + timedelta(days=21),
    ) == _pick(seeded, "ABC")
    # 关键词：职位 / 部门
    assert await _names(db_session, seeded, keyword="质检") == _pick(seeded, "C")
    assert await _names(db_session, seeded, keyword=seeded["dept"][3:]) == _pick(seeded, "ABC")
    # 任意组合
    assert await _names(db_session, seeded, gender="女", education="本科") == _pick(seeded, "AC")
    assert await _names(db_session, seeded, gender="女", education="本科", cert_issued=True) == _pick(seeded, "A")
    assert await _names(db_session, seeded, cert_issued=False, cert_signed=True) == _pick(seeded, "C")
    assert await _names(db_session, seeded, gender="女", offboarding_type="辞退") == set()
    # 「%」是普通字符，不能匹配整表
    assert await _names(db_session, seeded, keyword="%") == set()


async def test_query_rejects_inverted_date_range(db_session: AsyncSession) -> None:
    """起始日期晚于截止日期的筛选直接拒绝，不返回空结果装作没事。"""
    with pytest.raises(AppException, match="起始日期不能晚于截止日期"):
        await ledger_query.query(
            db_session,
            {"offboarding_date_from": TODAY, "offboarding_date_to": TODAY - timedelta(days=1)},
            scoped=None,
        )


async def test_scoped_departments_follow_hr_scope(db_session: AsyncSession, seeded: dict[str, str]) -> None:
    """数据范围收敛：限定部门只看该部门、无可见部门什么都看不到、范围外的部门查不到。"""
    async def names_in(scoped: set[str] | None) -> set[str]:
        rows, _total = await ledger_query.query(
            db_session, {"position": "质检员"}, scoped=scoped, page_size=500,
        )
        return {row["name"] for row in rows}

    assert await names_in({seeded["dept"]}) == {seeded["C"]}
    assert await names_in(set()) == set()  # 无可见部门
    assert await names_in({_rand("别的部")}) == set()


# ═══════════════════════════════════════════════════════════════
# 筛选选项 / 导出字段
# ═══════════════════════════════════════════════════════════════

async def test_filter_options_aggregate_existing_values(db_session: AsyncSession, seeded: dict[str, str]) -> None:
    """筛选下拉选项从现有数据聚合：部门/职位/离职类型/离职原因/用工类别都有值可选。"""
    options = await ledger_query.filter_options(db_session, {seeded["dept"]})
    assert seeded["dept"] in options["departments"]
    assert {"质检员", "操作工"} <= set(options["positions"])
    assert {"辞职", "辞退", "个人原因"} <= set(options["offboarding_types"])
    assert {"家庭原因", "部门劝退"} <= set(options["offboarding_reasons"])
    assert "退休返聘" in options["employee_categories"]


async def test_filter_options_drop_date_like_education(db_session: AsyncSession) -> None:
    """存量脏数据（学历列错位成日期、离职原因是标量）不进筛选选项，不给用户选出一堆乱码。"""
    dept = _rand("脏数据部")
    db_session.add(DepartureRecord(
        name="学历脏数据", department=dept, position="操作工", offboarding_type="辞职",
        education="1983/09/18", offboarding_reason="个人原因",  # 存量：学历列错位、离职原因为标量
    ))
    await db_session.flush()
    options = await ledger_query.filter_options(db_session, {dept})
    assert options["educations"] == [] and options["offboarding_reasons"] == []


def test_export_column_registry_is_consistent() -> None:
    """导出字段注册表自洽：key 不重复、默认勾选是注册表子集、分组只有三组；
    未注册的 key 拒绝，已注册的按传入顺序出列。"""
    keys = [column.key for column in ledger_export.EXPORT_COLUMNS]
    assert len(keys) == len(set(keys))
    assert set(ledger_export.DEFAULT_EXPORT_KEYS) <= set(keys)
    assert {column.group for column in ledger_export.EXPORT_COLUMNS} == {
        "人员信息", "离职信息", "证明信息",
    }
    # 办结单流程已删，这些列不能再出现在导出里
    assert not {"approval_node", "case_no", "admin_progress", "cert_issued_by"} & set(keys)
    with pytest.raises(AppException, match="未知的导出字段"):
        ledger_export.resolve_columns(["name", "password"])
    resolved = ledger_export.resolve_columns(["offboarding_date", "name"])
    assert [column.label for column in resolved] == ["离职日期", "姓名"]  # 按传入顺序出列


def test_export_sign_channel_by_origin() -> None:
    """「签收方式」列：线上签的写在线签字；存量有签名图是当面手写，没图是纸质登记；没签收留空。"""
    channel = ledger_export.COLUMN_BY_KEY["cert_sign_channel"].getter
    assert channel({"cert_signed": True, "cert_sign_channel": "online", "has_sign_image": True}) == "在线签字"
    assert channel({"cert_signed": True, "cert_sign_channel": None, "has_sign_image": True}) == "当面手写签名"
    assert channel({"cert_signed": True, "cert_sign_channel": None, "has_sign_image": False}) == "纸质签收登记"
    assert channel({"cert_signed": False, "cert_sign_channel": "online"}) == ""


# ═══════════════════════════════════════════════════════════════
# 导出：字段勾选 / 脱敏 / 留痕
# ═══════════════════════════════════════════════════════════════

EXPORT_KEYS = ["name", "id_card", "offboarding_reason", "cert_status", "cert_sign_channel", "entry_date"]


async def test_export_selected_columns_and_audit_log(db_session: AsyncSession, seeded: dict[str, str]) -> None:
    """按勾选字段导出（顺序同勾选）、身份证一律脱敏、筛选口径与列表一致；每次导出留痕
    （行数/操作人/条件/字段，条件的键与字段名转中文）。"""
    operator_id = uuid4()
    workbook, count, headers = await ledger_export.export_ledger(
        db_session, {"department": seeded["dept"], "cert_signed": True}, EXPORT_KEYS,
        scoped=None, operator_id=operator_id, operator_name="HR乙",
    )
    assert count == 2  # A（在线签收）和 C（存量线下签收），与列表同筛选口径

    sheet = workbook.active
    assert sheet is not None
    grid = list(sheet.iter_rows(values_only=True))
    assert list(grid[0]) == headers == [
        "姓名", "身份证号", "离职原因", "证明状态", "签收方式", "入职日期",
    ]
    by_name = {row[0]: row for row in grid[1:]}
    row_a, row_c = by_name[seeded["A"]], by_name[seeded["C"]]
    id_card = row_a[1]
    assert isinstance(id_card, str) and set(id_card) == {"*"} and len(id_card) == 18  # 身份证全部屏蔽
    assert row_a[2:6] == ("", "已签收", "在线签字", "2019-06-01")
    assert row_c[1] == ""  # 没有身份证号：留空
    assert row_c[3:5] == ("已签收", "纸质签收登记")  # 存量：没签名图按纸质登记

    log = (await repo.list_export_logs(db_session, module="departure", limit=1))[0]
    assert log.row_count == 2 and log.operator_name == "HR乙" and log.operator_id == operator_id
    assert log.filters == {"department": seeded["dept"], "cert_signed": True}
    assert log.columns == EXPORT_KEYS
    shown = ledger_export.export_log_dict(log)
    assert shown["filters"] == {"部门": seeded["dept"], "是否已签收": True}
    assert "身份证号" in shown["columns"] and "name" not in shown["columns"]


# ═══════════════════════════════════════════════════════════════
# 保存视图
# ═══════════════════════════════════════════════════════════════

async def test_saved_view_crud_and_ownership(db_session: AsyncSession) -> None:
    """常用条件存为视图：重名拒绝、未注册字段不落库、默认视图唯一、视图只属创建人（别人查/改/删都 404）。"""
    owner, stranger = uuid4(), uuid4()
    view = await ledger_views.create_view(
        db_session, owner, name="本月辞职",
        filters={"offboarding_type": "辞职", "cert_issued": True},
        columns=["name", "department", "不存在的字段"], is_default=True,
    )
    assert view.is_default is True
    assert view.columns == ["name", "department"]  # 注册表外的 key 不落库

    with pytest.raises(AppException, match="已有名为"):
        await ledger_views.create_view(db_session, owner, name="本月辞职", filters={}, columns=[])
    second = await ledger_views.create_view(
        db_session, owner, name="待签收", filters={}, columns=[], is_default=True,
    )
    defaults = [v for v in await ledger_views.list_views(db_session, owner) if v.is_default]
    assert [v.id for v in defaults] == [second.id]  # 同一人只保留一个默认视图

    updated = await ledger_views.update_view(
        db_session, owner, view.id, name="本月已开证", is_default=True, filters={"cert_issued": True},
    )
    assert updated.name == "本月已开证" and updated.filters == {"cert_issued": True}
    assert updated.is_default is True and second.is_default is False

    # 视图只属于创建人：别人看不到、改不了、删不了
    assert await ledger_views.list_views(db_session, stranger) == []
    with pytest.raises(NotFoundException):
        await ledger_views.update_view(db_session, stranger, view.id, name="越权改名")
    with pytest.raises(NotFoundException):
        await ledger_views.delete_view(db_session, stranger, view.id)

    await ledger_views.delete_view(db_session, owner, view.id)
    assert [v.id for v in await ledger_views.list_views(db_session, owner)] == [second.id]


async def test_update_view_keeps_fields_not_passed(db_session: AsyncSession) -> None:
    """改视图只覆盖传入的字段：只改名字时，筛选条件与导出字段原样保留。"""
    owner = uuid4()
    view = await ledger_views.create_view(
        db_session, owner, name="原视图", filters={"gender": "女"}, columns=["name"],
    )
    updated = await ledger_views.update_view(db_session, owner, view.id, name="新名字")
    assert updated.filters == {"gender": "女"} and updated.columns == ["name"]


async def test_view_dict_drops_filter_and_column_keys_removed_from_registry(
    db_session: AsyncSession,
) -> None:
    """旧的保存视图还带着已删除的筛选键和导出字段时，读出来要丢掉它们。

    场景：改版删了「办理状态」筛选与 approval_node 等导出列；升级前存的视图如果原样返回，
    导出会因未知字段 422，筛选对不上还会一直显示「已修改」。
    """
    view = DepartureSavedView(
        owner_user_id=uuid4(), name="旧视图",
        filters={"department": "人力资源部", "approval_status": "closed"},
        columns=["name", "approval_node"], is_default=False,
    )
    db_session.add(view)
    await db_session.flush()

    data = ledger_views.view_dict(view)

    assert data["filters"] == {"department": "人力资源部"}
    assert data["columns"] == ["name"]


# ═══════════════════════════════════════════════════════════════
# API 层
# ═══════════════════════════════════════════════════════════════

async def test_api_ledger_end_to_end(client: AsyncClient, db_session: AsyncSession, seeded: dict[str, str]) -> None:
    """台账接口全链路：查询（含身份证脱敏/排序白名单）、筛选选项、导出字段清单、按勾选导出、导出留痕、保存视图增删改查。"""
    queried = await client.post("/api/v1/hr/departure-ledger/query", json={
        "department": seeded["dept"], "gender": "女", "page_size": 50,
    })
    assert queried.status_code == 200, queried.text
    body = queried.json()
    assert body["meta"]["total"] == 2
    assert {row["name"] for row in body["data"]} == _pick(seeded, "AC")
    assert all("cert_sign_image" not in row for row in body["data"])
    a_row = next(row for row in body["data"] if row["name"] == seeded["A"])
    assert set(a_row["id_card"]) == {"*"}  # 测试用户无敏感权限：身份证屏蔽
    assert a_row["cert_status"] == "signed" and a_row["cert_status_label"] == "已签收"

    bad = await client.post("/api/v1/hr/departure-ledger/query", json={"sort_by": "id_card"})
    assert bad.status_code == 422  # 排序字段白名单

    options = (await client.get("/api/v1/hr/departure-ledger/filter-options")).json()["data"]
    assert seeded["dept"] in options["departments"]

    columns = (await client.get("/api/v1/hr/departure-ledger/export-columns")).json()["data"]
    assert len(columns["columns"]) == len(ledger_export.EXPORT_COLUMNS)
    assert set(columns["default_keys"]) == set(ledger_export.DEFAULT_EXPORT_KEYS)

    exported = await client.post("/api/v1/hr/departure-ledger/export", json={
        "department": seeded["dept"], "gender": "女",
        "columns": ["name", "id_card", "cert_status", "cert_sign_channel"],
    })
    assert exported.status_code == 200, exported.text
    sheet = load_workbook(io.BytesIO(exported.content)).active
    assert sheet is not None
    grid = list(sheet.iter_rows(values_only=True))
    assert list(grid[0]) == ["姓名", "身份证号", "证明状态", "签收方式"]
    names: set[str] = set()
    for row in grid[1:]:
        name_cell = row[0]
        assert isinstance(name_cell, str)
        names.add(name_cell)
        assert row[2] == "已签收"
    assert names == _pick(seeded, "AC")
    # 身份证有值的一律屏蔽，没值的留空
    id_cells = [row[1] for row in grid[1:]]
    assert all(isinstance(value, str) and set(value) == {"*"} for value in id_cells if value)
    assert any(not value for value in id_cells)  # 线下行 C 没有身份证号：留空（openpyxl 读回是 None）

    unknown = await client.post("/api/v1/hr/departure-ledger/export", json={"columns": ["nope"]})
    assert unknown.status_code == 422

    logs = (await client.get("/api/v1/hr/departure-ledger/export-logs")).json()["data"]
    assert logs[0]["row_count"] == 2 and logs[0]["operator_name"] == "HR测试员"
    assert logs[0]["filters"] == {"部门": seeded["dept"], "性别": "女"}

    # 保存视图：存 → 列 → 改 → 删
    created = await client.post("/api/v1/hr/departure-ledger/saved-views", json={
        "name": "女员工未开证", "filters": {"gender": "女", "cert_issued": False},
        "columns": ["name", "cert_status"], "is_default": True,
    })
    assert created.status_code == 200, created.text
    view = created.json()["data"]
    assert view["filters"] == {"gender": "女", "cert_issued": False} and view["is_default"] is True

    listed = (await client.get("/api/v1/hr/departure-ledger/saved-views")).json()["data"]
    assert [v["id"] for v in listed] == [view["id"]]

    renamed = await client.put(f"/api/v1/hr/departure-ledger/saved-views/{view['id']}", json={
        "name": "未开证", "filters": {"cert_issued": False}, "columns": ["name"],
    })
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["data"]["name"] == "未开证"
    assert renamed.json()["data"]["is_default"] is False

    assert (await client.delete(f"/api/v1/hr/departure-ledger/saved-views/{view['id']}")).status_code == 200
    assert (await client.delete(f"/api/v1/hr/departure-ledger/saved-views/{view['id']}")).status_code == 404
    assert (await client.get("/api/v1/hr/departure-ledger/saved-views")).json()["data"] == []
