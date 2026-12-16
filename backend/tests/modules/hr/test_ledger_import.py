"""台账 Excel 导入（/api/v1/hr/ledger-import/*）— 业务规则测试。

两步预检式导入：模板下载（固定列头+灰色示例行）、precheck（解析+查重统计，
不写库）、commit（duplicate_mode=skip 跳过 / overwrite 以非空值覆盖，键字段与
空值不动原值）、受限部门越权行跳过计数、行级隔离（单行失败不拖垮其余行）、
非 .xlsx 拒收、未知台账类型 404。覆盖入职（onboarding）与离职（departure）两本台账。
"""

from datetime import date
from io import BytesIO
from typing import Any

from httpx import AsyncClient
from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.models import DepartureRecord, OnboardingRecord
from app.modules.hr.service.ledger_import import (
    DEPARTURE_SPEC,
    ONBOARDING_SPEC,
)
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import use_scope

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx_bytes(headers: list[str], rows: list[list[Any]]) -> bytes:
    """按模板列头 + 数据行构造导入文件内容（列顺序无关，按表头名匹配）。"""
    wb = Workbook()
    ws = wb.active
    assert ws is not None  # 新建工作簿必有活动表
    ws.append(headers)
    for row in rows:
        ws.append(row)
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def _onboarding_headers() -> list[str]:
    return [c.header for c in ONBOARDING_SPEC.columns]


def _departure_headers() -> list[str]:
    return [c.header for c in DEPARTURE_SPEC.columns]


async def _count_onboarding(db: AsyncSession, department: str) -> int:
    return (await db.execute(
        select(func.count()).select_from(OnboardingRecord).where(
            OnboardingRecord.department == department,
            OnboardingRecord.is_deleted.is_(False),
        )
    )).scalar() or 0


# ─── 模板 ───


async def test_onboarding_template_has_fixed_headers_and_example(client: AsyncClient) -> None:
    """模板下载：列头与导入规格一致（导出→修改→再导入闭环），含 1 行灰色示例。"""
    resp = await client.get("/api/v1/hr/ledger-import/onboarding/template")
    assert resp.status_code == 200, resp.text
    assert "spreadsheetml" in resp.headers["content-type"]

    ws = load_workbook(BytesIO(resp.content)).active
    assert ws is not None  # 导出的工作簿必有活动表
    rows = list(ws.iter_rows(values_only=True))
    assert list(rows[0]) == _onboarding_headers()
    assert list(rows[1]) == list(ONBOARDING_SPEC.example_row)


async def test_unknown_ledger_type_404(client: AsyncClient) -> None:
    """未知台账类型：模板/预检/落库三个端点都 404（新台账需先登记 spec）。"""
    assert (await client.get(
        "/api/v1/hr/ledger-import/no-such-ledger/template",
    )).status_code == 404

    pre = await client.post(
        "/api/v1/hr/ledger-import/no-such-ledger/precheck",
        files={"file": ("x.xlsx", _xlsx_bytes(["工号"], [["1"]]), XLSX_MIME)},
    )
    assert pre.status_code == 404, pre.text

    commit = await client.post(
        "/api/v1/hr/ledger-import/no-such-ledger/commit",
        data={"duplicate_mode": "skip"},
        files={"file": ("x.xlsx", _xlsx_bytes(["工号"], [["1"]]), XLSX_MIME)},
    )
    assert commit.status_code == 404, commit.text


async def test_non_xlsx_file_rejected(client: AsyncClient) -> None:
    """只收 .xlsx（旧 .xls / csv 一律 400 并提示另存），避免解析器误读出脏数据。"""
    resp = await client.post(
        "/api/v1/hr/ledger-import/onboarding/precheck",
        files={"file": ("legacy.xls", b"not excel", "application/vnd.ms-excel")},
    )
    assert resp.status_code == 400, resp.text
    assert ".xlsx" in resp.json()["message"]


# ─── 预检 ───


async def test_precheck_counts_duplicates_and_errors_without_writing(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """预检只核对不落库：返回新增/重复/错误计数与明细（重复行带行号和查重键，
    错误行带行号和缺漏列名），台账行数保持不变。"""
    dept = _rand("预检部")
    dup_no = _rand("DUP")
    db_session.add(OnboardingRecord(
        employee_number=dup_no, name="库里已有", department=dept, position="操作工",
        hire_date=date(2026, 1, 10), is_employed="是",
    ))
    await db_session.flush()
    before = await _count_onboarding(db_session, dept)

    rows = [
        # 新增行
        [_rand("NEW"), "新员工", dept, "班组长", "2026-03-01", "", "", "", "", "是"],
        # 与库中同工号 → 重复
        [dup_no, "库里已有", dept, "操作工", "2026-02-01", "", "", "", "", "是"],
        # 必填列「部门」为空 → 解析错误
        [_rand("ERR"), "错误行", "", "操作工", "2026-03-05", "", "", "", "", ""],
    ]
    resp = await client.post(
        "/api/v1/hr/ledger-import/onboarding/precheck",
        files={"file": ("入职台账.xlsx", _xlsx_bytes(_onboarding_headers(), rows), XLSX_MIME)},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["total"] == 2  # 错误行不计入待导入行数
    assert data["new_count"] == 1
    assert data["duplicate_count"] == 1
    assert data["error_count"] == 1
    assert data["errors"] and "第 4 行" in data["errors"][0] and "部门" in data["errors"][0]
    assert data["duplicates"][0]["key"] == dup_no
    assert data["skipped_scope"] == 0

    # 预检不写库
    await db_session.flush()
    assert await _count_onboarding(db_session, dept) == before


async def test_precheck_flags_in_file_duplicates(db_session: AsyncSession, client: AsyncClient) -> None:
    """文件内部同查重键出现多行：第二行起也按重复计数（不是只跟库里的比）。"""
    no = _rand("INDUP")
    rows = [
        [no, "首行", "甲部门", "操作工", "2026-01-05", "", "", "", "", "是"],
        [no, "次行", "甲部门", "操作工", "2026-01-05", "", "", "", "", "是"],
    ]
    resp = await client.post(
        "/api/v1/hr/ledger-import/onboarding/precheck",
        files={"file": ("a.xlsx", _xlsx_bytes(_onboarding_headers(), rows), XLSX_MIME)},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["total"] == 2
    assert data["new_count"] == 1
    assert data["duplicate_count"] == 1


# ─── 落库（入职台账） ───


async def test_commit_skip_mode_keeps_existing_row(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """skip 模式：重复行原样跳过（旧数据不被覆盖），只导入新增行。"""
    dept = _rand("跳过部")
    dup_no = _rand("SKIP")
    db_session.add(OnboardingRecord(
        employee_number=dup_no, name="老员工", department=dept, position="旧岗位",
        hire_date=date(2026, 1, 10), phone="13800000000", is_employed="是",
    ))
    await db_session.flush()

    rows = [
        [dup_no, "老员工", dept, "新岗位", "2026-01-10", "", "", "", "13911111111", "是"],
        [_rand("NEW"), "新员工", dept, "操作工", "2026-04-01", "", "", "", "", "是"],
    ]
    resp = await client.post(
        "/api/v1/hr/ledger-import/onboarding/commit",
        data={"duplicate_mode": "skip"},
        files={"file": ("a.xlsx", _xlsx_bytes(_onboarding_headers(), rows), XLSX_MIME)},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["created"] == 1
    assert data["skipped"] == 1
    assert data["updated"] == 0
    assert data["errors"] == []

    kept = (await db_session.execute(
        select(OnboardingRecord).where(OnboardingRecord.employee_number == dup_no)
    )).scalars().one()
    assert kept.position == "旧岗位"  # 跳过 = 旧数据原样保留
    assert kept.phone == "13800000000"
    assert await _count_onboarding(db_session, dept) == 2


async def test_commit_overwrite_mode_updates_non_key_fields_and_keeps_blanks(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """overwrite 模式：命中行的非键字段以 Excel 非空值为准（空值不动原值，
    避免「我没填」误清已有数据）；查重键字段本身不被改写。"""
    dept = _rand("覆盖部")
    dup_no = _rand("OW")
    db_session.add(OnboardingRecord(
        employee_number=dup_no, name="老员工", department=dept, position="旧岗位",
        hire_date=date(2026, 1, 10), phone="13800000000", is_employed="是",
    ))
    await db_session.flush()

    # phone 留空 → 不清掉原手机号；岗位改为「新岗位」→ 覆盖
    rows = [[dup_no, "老员工", dept, "新岗位", "2026-01-10", "本科", "", "", "", "是"]]
    resp = await client.post(
        "/api/v1/hr/ledger-import/onboarding/commit",
        data={"duplicate_mode": "overwrite"},
        files={"file": ("a.xlsx", _xlsx_bytes(_onboarding_headers(), rows), XLSX_MIME)},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["updated"] == 1 and data["created"] == 0 and data["skipped"] == 0

    kept = (await db_session.execute(
        select(OnboardingRecord).where(OnboardingRecord.employee_number == dup_no)
    )).scalars().one()
    assert kept.position == "新岗位"  # 非键字段被覆盖
    assert kept.education == "本科"
    assert kept.phone == "13800000000"  # 空值不动原值
    assert kept.hire_date == date(2026, 1, 10)  # 查重键字段不被改写


async def test_commit_invalid_duplicate_mode_400(db_session: AsyncSession, client: AsyncClient) -> None:
    """duplicate_mode 只支持 overwrite / skip，其它取值 400（宁可不导也不能猜）。"""
    rows = [[_rand("X"), "某人", _rand("部"), "岗", "2026-01-01", "", "", "", "", ""]]
    resp = await client.post(
        "/api/v1/hr/ledger-import/onboarding/commit",
        data={"duplicate_mode": "whatever"},
        files={"file": ("a.xlsx", _xlsx_bytes(_onboarding_headers(), rows), XLSX_MIME)},
    )
    assert resp.status_code == 400, resp.text


async def test_commit_skips_out_of_scope_rows(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """受限部门范围：授权外部门的行在预检即计「越权跳过」，落库时也不写入；
    授权部门内的行正常导入。"""
    in_dept, out_dept = _rand("授权部"), _rand("越权部")
    rows = [
        [_rand("IN"), "授权员工", in_dept, "操作工", "2026-05-01", "", "", "", "", "是"],
        [_rand("OUT"), "越权员工", out_dept, "操作工", "2026-05-02", "", "", "", "", "是"],
    ]
    use_scope(app, test_user, frozenset({in_dept}))

    pre = await client.post(
        "/api/v1/hr/ledger-import/onboarding/precheck",
        files={"file": ("a.xlsx", _xlsx_bytes(_onboarding_headers(), rows), XLSX_MIME)},
    )
    assert pre.status_code == 200, pre.text
    assert pre.json()["data"]["skipped_scope"] == 1
    assert pre.json()["data"]["new_count"] == 1

    commit = await client.post(
        "/api/v1/hr/ledger-import/onboarding/commit",
        data={"duplicate_mode": "overwrite"},
        files={"file": ("a.xlsx", _xlsx_bytes(_onboarding_headers(), rows), XLSX_MIME)},
    )
    assert commit.status_code == 200, commit.text
    data = commit.json()["data"]
    assert data["created"] == 1
    assert data["skipped_scope"] == 1

    assert await _count_onboarding(db_session, in_dept) == 1
    assert await _count_onboarding(db_session, out_dept) == 0


async def test_commit_row_failure_does_not_poison_other_rows(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """行级隔离：某一行落库失败（如工号超长撞列宽）只回滚本行并计入 errors，
    其余行照常导入——脏行不拖垮整批。"""
    dept = _rand("隔离部")
    good_no = _rand("GOOD")
    rows = [
        [good_no, "正常行", dept, "操作工", "2026-06-01", "", "", "", "", "是"],
        ["超" * 40, "坏行", dept, "操作工", "2026-06-02", "", "", "", "", "是"],
    ]
    resp = await client.post(
        "/api/v1/hr/ledger-import/onboarding/commit",
        data={"duplicate_mode": "skip"},
        files={"file": ("a.xlsx", _xlsx_bytes(_onboarding_headers(), rows), XLSX_MIME)},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["created"] == 1
    assert len(data["errors"]) == 1
    assert "第 3 行" in data["errors"][0]

    imported = (await db_session.execute(
        select(OnboardingRecord).where(OnboardingRecord.department == dept)
    )).scalars().all()
    assert [r.employee_number for r in imported] == [good_no]


# ─── 落库（离职台账） ───


async def test_departure_commit_new_and_overwrite(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """离职台账导入：新工号新增；已有工号 overwrite 时以非空值覆盖离职类型等
    非键字段（离职台账的存量数据靠导入修正）。"""
    dept = _rand("离职导入部")
    dup_no = _rand("DPOW")
    db_session.add(DepartureRecord(
        name="离职老记录", employee_number=dup_no, department=dept, position="操作工",
        offboarding_type="辞职", offboarding_date=date(2026, 1, 31),
    ))
    await db_session.flush()

    rows = [
        [_rand("新离职"), _rand("NEWNO"), dept, "", "班组长", "", "", "", "2026-05-20", "", "辞退", "", "", "", ""],
        ["离职老记录", dup_no, dept, "", "操作工", "", "", "", "2026-01-31", "", "合同到期", "", "", "", ""],
    ]
    resp = await client.post(
        "/api/v1/hr/ledger-import/departure/commit",
        data={"duplicate_mode": "overwrite"},
        files={"file": ("a.xlsx", _xlsx_bytes(_departure_headers(), rows), XLSX_MIME)},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["created"] == 1
    assert data["updated"] == 1

    kept = (await db_session.execute(
        select(DepartureRecord).where(DepartureRecord.employee_number == dup_no)
    )).scalars().one()
    assert kept.offboarding_type == "合同到期"  # 非键字段被覆盖
    assert kept.position == "操作工"  # Excel 同值不改写也无害

    created = (await db_session.execute(
        select(DepartureRecord).where(DepartureRecord.department == dept)
    )).scalars().all()
    assert len(created) == 2


async def test_departure_precheck_duplicate_by_employee_number(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """离职台账查重键=工号：与库中同工号的行在预检阶段计重复（不写库）。"""
    dept = _rand("离职预检部")
    no = _rand("DPDUP")
    db_session.add(DepartureRecord(
        name="已有离职", employee_number=no, department=dept, position="操作工",
        offboarding_type="辞职",
    ))
    await db_session.flush()
    before = (await db_session.execute(
        select(func.count()).select_from(DepartureRecord).where(
            DepartureRecord.department == dept,
            DepartureRecord.is_deleted.is_(False),
        )
    )).scalar()

    rows = [["同名不同人", no, dept, "", "操作工", "", "", "", "2026-03-01", "", "辞退", "", "", "", ""]]
    resp = await client.post(
        "/api/v1/hr/ledger-import/departure/precheck",
        files={"file": ("a.xlsx", _xlsx_bytes(_departure_headers(), rows), XLSX_MIME)},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["duplicate_count"] == 1 and data["new_count"] == 0
    assert data["dup_key_display"] == "工号"

    await db_session.flush()
    after = (await db_session.execute(
        select(func.count()).select_from(DepartureRecord).where(
            DepartureRecord.department == dept,
            DepartureRecord.is_deleted.is_(False),
        )
    )).scalar()
    assert after == before  # 预检不落库
