"""培训台账 — 业务规则测试。

覆盖培训台账的 CRUD、去重逻辑、通知来源创建等核心规则。
走 service 层（真实 DB 回滚）。
"""

import uuid
from datetime import date

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundException
from app.modules.hr.models import TrainingLedger
from app.modules.hr.schemas import TrainingLedgerCreate, TrainingLedgerUpdate
from app.modules.hr.service import TrainingLedgerService
from tests.modules.hr.conftest import _rand

# ── 辅助函数 ──

async def _make_training_ledger(
    db: AsyncSession,
    *,
    employee_number: str | None = None,
    training_date: date | None = None,
    training_subject: str = "安全生产培训",
) -> TrainingLedger:
    """经 service 创建一个培训台账记录并返回。"""
    svc = TrainingLedgerService(db)
    data = TrainingLedgerCreate(
        employee_number=employee_number or _rand("TL"),
        training_date=training_date or date.today(),
        training_subject=training_subject,
    )
    return await svc.create_record(data)


# ═══════════════════════════════════════════════════════════════
# 创建
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_create_training_ledger(db_session: AsyncSession) -> None:
    """正常创建培训台账记录，默认来源为 manual。"""
    record = await _make_training_ledger(db_session, training_subject="GMP培训")
    assert record.id is not None
    assert record.training_subject == "GMP培训"
    assert record.source_type == "manual"


@pytest.mark.asyncio
async def test_create_training_ledger_deduplication(db_session: AsyncSession) -> None:
    """同员工+同日期+同主题重复创建应返回已有记录（去重）。"""
    emp_no = _rand("DEDUP")
    train_date = date.today()
    subject = "重复培训主题"

    first = await _make_training_ledger(
        db_session, employee_number=emp_no, training_date=train_date, training_subject=subject
    )
    second = await _make_training_ledger(
        db_session, employee_number=emp_no, training_date=train_date, training_subject=subject
    )
    # 去重：第二次创建应返回同一条记录
    assert second.id == first.id


# ═══════════════════════════════════════════════════════════════
# 查询
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_get_training_ledger(db_session: AsyncSession) -> None:
    """按 ID 查询培训台账记录。"""
    record = await _make_training_ledger(db_session)
    svc = TrainingLedgerService(db_session)
    found = await svc.get_record(record.id)
    assert found.id == record.id
    assert found.training_subject == record.training_subject


@pytest.mark.asyncio
async def test_get_training_ledger_not_found_raises(db_session: AsyncSession) -> None:
    """查询不存在的培训台账记录应抛 NotFoundException。"""
    svc = TrainingLedgerService(db_session)
    with pytest.raises(NotFoundException):
        await svc.get_record(uuid.uuid4())


@pytest.mark.asyncio
async def test_list_training_ledgers_by_employee(db_session: AsyncSession) -> None:
    """按工号过滤培训台账列表。"""
    emp_no = _rand("FILTER")
    svc = TrainingLedgerService(db_session)
    record = await _make_training_ledger(db_session, employee_number=emp_no)

    records, total = await svc.list_records(employee_number=emp_no)
    assert total >= 1
    ids = [r.id for r in records]
    assert record.id in ids


@pytest.mark.asyncio
async def test_list_training_ledgers_by_date_range(db_session: AsyncSession) -> None:
    """按日期范围过滤培训台账，返回结果数应大于0。"""
    svc = TrainingLedgerService(db_session)
    today = date.today()
    await _make_training_ledger(db_session, training_date=today)

    records, total = await svc.list_records(date_from=today, date_to=today)
    assert total >= 1


# ═══════════════════════════════════════════════════════════════
# 更新
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_update_training_ledger(db_session: AsyncSession) -> None:
    """正常更新培训台账的考核结果。"""
    record = await _make_training_ledger(db_session)
    svc = TrainingLedgerService(db_session)
    data = TrainingLedgerUpdate(assessment_result="合格")
    updated = await svc.update_record(record.id, data)
    assert updated.assessment_result == "合格"


@pytest.mark.asyncio
async def test_update_nonexistent_training_ledger_raises(db_session: AsyncSession) -> None:
    """更新不存在的培训台账应抛 NotFoundException。"""
    svc = TrainingLedgerService(db_session)
    with pytest.raises(NotFoundException):
        await svc.update_record(uuid.uuid4(), TrainingLedgerUpdate(assessment_result="不存在"))


# ═══════════════════════════════════════════════════════════════
# 删除
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_delete_training_ledger(db_session: AsyncSession) -> None:
    """删除后查询应抛 NotFoundException。"""
    record = await _make_training_ledger(db_session)
    svc = TrainingLedgerService(db_session)
    await svc.delete_record(record.id)
    with pytest.raises(NotFoundException):
        await svc.get_record(record.id)


# ═══════════════════════════════════════════════════════════════
# 通知来源创建
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_create_from_notification(db_session: AsyncSession) -> None:
    """通过培训通知来源创建台账记录。"""
    svc = TrainingLedgerService(db_session)
    emp_no = _rand("NOTIFY")
    today = date.today()

    record = await svc.create_from_notification(
        employee_number=emp_no,
        training_date=today,
        training_subject="通知培训",
        training_method="线上",
        trainer="张讲师",
    )
    assert record is not None
    assert record.employee_number == emp_no
    assert record.source_type == "notification"


@pytest.mark.asyncio
async def test_create_from_notification_deduplication(db_session: AsyncSession) -> None:
    """同 source_id 的通知重复创建应返回已有记录。"""
    svc = TrainingLedgerService(db_session)
    emp_no = _rand("NDEDUP")
    today = date.today()
    source_id = _rand("SRC")

    first = await svc.create_from_notification(
        employee_number=emp_no,
        training_date=today,
        training_subject="通知培训2",
        training_method="线下",
        trainer="李讲师",
        source_id=source_id,
    )
    second = await svc.create_from_notification(
        employee_number=emp_no,
        training_date=today,
        training_subject="通知培训2",
        training_method="线下",
        trainer="李讲师",
        source_id=source_id,
    )
    assert second is not None
    assert first is not None
    assert second.id == first.id


# ═══════════════════════════════════════════════════════════════
# 过滤已离职员工
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_list_training_ledgers_excludes_departed_employees(db_session: AsyncSession) -> None:
    """离职员工的培训记录不应出现在列表中。"""
    from sqlalchemy import select as sel

    from app.modules.hr.models import OnboardingRecord
    from app.modules.hr.schemas import EmployeeCreate
    from app.modules.hr.service import EmployeeService

    dept = _rand("EXCLUDE")

    # 创建在职员工及其培训台账
    emp1_svc = EmployeeService(db_session)
    active_emp = await emp1_svc.create_employee(EmployeeCreate(
        employee_number=_rand("ACTIVE"),
        name="在职员工",
        department=dept,
        position="操作工",
        hire_date=date.today(),
    ))
    await _make_training_ledger(
        db_session, employee_number=active_emp.employee_number, training_subject="在职培训"
    )

    # 创建离职员工的培训台账（先创建员工，再将入职台账标记为不在职）
    departed_emp = await emp1_svc.create_employee(EmployeeCreate(
        employee_number=_rand("DEPARTED"),
        name="离职员工",
        department=dept,
        position="操作工",
        hire_date=date.today(),
    ))
    await _make_training_ledger(
        db_session, employee_number=departed_emp.employee_number, training_subject="离职员工培训"
    )

    # 将该员工的入职记录标记为不在职
    r = await db_session.execute(
        sel(OnboardingRecord).where(
            OnboardingRecord.employee_number == departed_emp.employee_number,
            OnboardingRecord.is_deleted.is_(False),
        )
    )
    onboarding = r.scalar_one()
    onboarding.is_employed = "否"
    await db_session.flush()

    # 列表查询 → 不应包含离职员工的培训记录
    svc = TrainingLedgerService(db_session)
    records, _ = await svc.list_records()
    # 共享库存量行随日期排序，测试行（培训日期=今天）可能在默认 20 条的第一页之外：
    # 取大页容量，断言只针对本测试创建的两个工号
    records, _ = await svc.list_records(page_size=5000)
    emp_nos = {rec.employee_number for rec in records}
    assert departed_emp.employee_number not in emp_nos, "离职员工的培训记录不应出现在列表中"
    assert active_emp.employee_number in emp_nos, "在职员工的培训记录应在列表中"


# ═══════════════════════════════════════════════════════════════
# API 层
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_api_get_training_ledgers(client: AsyncClient) -> None:
    """GET /api/v1/hr/training-ledgers 返回 200。"""
    resp = await client.get("/api/v1/hr/training-ledgers")
    assert resp.status_code == 200
    body = resp.json()
    assert "data" in body


@pytest.mark.asyncio
async def test_api_create_and_get_training_ledger(client: AsyncClient) -> None:
    """POST 创建培训台账→GET 详情验证。"""
    emp_no = _rand("API")
    resp = await client.post("/api/v1/hr/training-ledgers", json={
        "employee_number": emp_no,
        "training_date": str(date.today()),
        "training_subject": "API培训主题",
    })
    assert resp.status_code == 201
    record_id = resp.json()["data"]["id"]

    resp2 = await client.get(f"/api/v1/hr/training-ledgers/{record_id}")
    assert resp2.status_code == 200
    assert resp2.json()["data"]["training_subject"] == "API培训主题"


@pytest.mark.asyncio
async def test_api_delete_training_ledger(client: AsyncClient) -> None:
    """DELETE 培训台账后 GET 返回 404。"""
    emp_no = _rand("DEL")
    resp = await client.post("/api/v1/hr/training-ledgers", json={
        "employee_number": emp_no,
        "training_date": str(date.today()),
        "training_subject": "待删培训",
    })
    record_id = resp.json()["data"]["id"]

    await client.delete(f"/api/v1/hr/training-ledgers/{record_id}")
    resp2 = await client.get(f"/api/v1/hr/training-ledgers/{record_id}")
    assert resp2.status_code == 404


# ═══════════════════════════════════════════════════════════════
# 批量删除
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_api_batch_delete_training_ledgers(
    client: AsyncClient, db_session: AsyncSession
) -> None:
    """批量删除：软删勾选记录（返回删除数、详情查不到），不存在/已删的 id 跳过。"""
    first = await _make_training_ledger(db_session, training_subject="批量删甲")
    second = await _make_training_ledger(db_session, training_subject="批量删乙")
    ghost = uuid.uuid4()

    resp = await client.post("/api/v1/hr/training-ledgers/batch-delete", json={
        "ids": [str(first.id), str(second.id), str(ghost)],
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["deleted"] == 2

    for record_id in (first.id, second.id):
        detail = await client.get(f"/api/v1/hr/training-ledgers/{record_id}")
        assert detail.status_code == 404

    resp2 = await client.post("/api/v1/hr/training-ledgers/batch-delete", json={
        "ids": [str(first.id)],
    })
    assert resp2.status_code == 200
    assert resp2.json()["data"]["deleted"] == 0


@pytest.mark.asyncio
async def test_batch_delete_restricted_out_of_scope_raises(db_session: AsyncSession) -> None:
    """受限用户批量删除：任一越界整批 403，且范围内那条也不被删（全有全无）。"""
    from app.core.exceptions import ForbiddenException
    from app.modules.hr.deps import HrAccessContext
    from app.modules.hr.models import TrainingRosterProfile
    from app.modules.hr.service.training_ledgers import batch_delete_training_ledgers

    class _U:
        name = "测试员"
        employee_no = "TEST001"

    def _dept_scope() -> HrAccessContext:
        return HrAccessContext(
            user=_U(),  # type: ignore[arg-type]
            data_scope="department",
            department="甲部门",
            employee_number="TEST001",
            scoped_departments=frozenset({"甲部门"}),
        )

    in_no, out_no = _rand("IN"), _rand("OUT")
    db_session.add(TrainingRosterProfile(
        employee_number=in_no, name="范围内", department="甲部门",
        position="操作工", status="在职", work_status="在岗",
    ))
    db_session.add(TrainingRosterProfile(
        employee_number=out_no, name="范围外", department="乙部门",
        position="操作工", status="在职", work_status="在岗",
    ))
    await db_session.flush()
    in_rec = await _make_training_ledger(db_session, employee_number=in_no)
    out_rec = await _make_training_ledger(db_session, employee_number=out_no)

    with pytest.raises(ForbiddenException):
        await batch_delete_training_ledgers(db_session, _dept_scope(), [in_rec.id, out_rec.id])
    # 全有全无：越界抛出前没有任何记录被软删
    still_there = await TrainingLedgerService(db_session).get_record(in_rec.id)
    assert still_there.id == in_rec.id

@pytest.mark.asyncio
async def test_list_scope_matches_actual_department(
    db_session: AsyncSession, test_user: object,
) -> None:
    """受限列表口径：体现部门 OR 实际部门 任一命中即可见（与写入口径一致）。

    业务目标：写入口径接受「体现部门=装配车间、实际部门=安环部」的安环部
    受限用户；此前列表只按体现部门过滤，该用户刚写入的台账行永远不可见。
    """
    from sqlalchemy import select

    from app.modules.hr.models import TrainingRosterProfile
    from tests.modules.hr.support import scoped_override

    scope = await scoped_override(
        test_user, frozenset({"安环部scope测试"}),
    )()

    def _mk(number: str, dept: str, actual: str | None) -> TrainingRosterProfile:
        return TrainingRosterProfile(
            employee_number=number, name=f"scope{number}",
            department=dept, actual_department=actual, position="操作工",
        )

    db_session.add_all([
        _mk(_rand("S1"), "装配车间scope测试", "安环部scope测试"),  # 实际部门命中
        _mk(_rand("S2"), "安环部scope测试", None),                 # 体现部门命中
        _mk(_rand("S3"), "装配车间scope测试", "生产部scope测试"),   # 都不命中
    ])
    await db_session.flush()

    stmt = scope.apply_list_scope(select(TrainingRosterProfile), TrainingRosterProfile)
    rows = (await db_session.execute(stmt)).scalars().all()
    assert len(rows) == 2
    assert any(r.actual_department == "安环部scope测试" for r in rows)
    assert all(r.department != "装配车间scope测试" or r.actual_department == "安环部scope测试" for r in rows)


async def test_admin_source_types_filter(db_session: AsyncSession, client: AsyncClient) -> None:
    """SOP 专属台账的来源筛选：source_types=sop_training 只出 SOP 来源的记录，其他来源不混进来。"""
    from app.modules.hr.models import TrainingRosterProfile

    # 管理员总览 join 名单取部门：给两条记录补上名单行（与管理员总览其他用例同口径）
    dept = f"SOP台账部{_rand()}"
    sop = await _make_training_ledger(db_session, training_subject=f"SOP培训{_rand()}")
    sop.source_type = "sop_training"
    other = await _make_training_ledger(db_session, training_subject=f"通知培训{_rand()}")
    other.source_type = "notification"
    for rec in (sop, other):
        db_session.add(TrainingRosterProfile(
            employee_number=rec.employee_number, name=f"台账员{_rand()}",
            department=dept, position="操作工", status="在职", work_status="在岗",
        ))
    await db_session.flush()

    filtered = await client.get("/api/v1/hr/training-ledgers/admin", params={
        "source_types": "sop_training", "page_size": 100,
    })
    assert filtered.status_code == 200, filtered.text
    subjects = {r["training_subject"] for r in filtered.json()["data"]}
    assert sop.training_subject in subjects
    assert other.training_subject not in subjects

    stats = await client.get("/api/v1/hr/training-ledgers/admin/stats", params={
        "source_types": "sop_training",
    })
    assert stats.status_code == 200, stats.text

    departments = await client.get("/api/v1/hr/training-ledgers/admin/departments", params={
        "source_types": "sop_training",
    })
    assert departments.status_code == 200, departments.text


async def _ledger_with_scores(db: AsyncSession, subject: str, results: list[str | None]) -> None:
    """给同一个培训主题建一批台账记录并填上成绩，同时补上名单行（管理员统计按名单取范围）。"""
    from app.modules.hr.models import TrainingRosterProfile

    for result in results:
        rec = await _make_training_ledger(db, training_subject=subject)
        rec.assessment_result = result
        db.add(TrainingRosterProfile(
            employee_number=rec.employee_number, name=f"统计员{_rand()}",
            department="统计测试部", position="操作工", status="在职", work_status="在岗",
        ))
    await db.flush()


async def test_admin_stats_cards(db_session: AsyncSession, client: AsyncClient) -> None:
    """台账统计六张卡的口径：「实到人数」只数填了成绩的记录（空白不算）；合格 = 等级文字
    「合格 / 优秀」或分数 ≥ 80（带单位的「85分」也按分数算）；合格率以有成绩的记录为分母，
    没填成绩的不算不合格；平均分只算数字成绩（90、75、85 → 83.3），等级文字不参与。"""
    subject = f"统计口径{_rand()}"
    await _ledger_with_scores(db_session, subject, ["90", "合格", "优秀", "75", "不合格", "85分", None, " "])

    res = await client.get("/api/v1/hr/training-ledgers/admin/stats", params={"training_subject": subject})

    assert res.status_code == 200, res.text
    assert res.json()["data"] == {
        "total_count": 8, "assessed_count": 6, "qualified_count": 4, "unqualified_count": 2,
        "pass_rate": "67%", "avg_score": 83.3,
    }


async def test_admin_stats_no_numeric_scores(db_session: AsyncSession, client: AsyncClient) -> None:
    """成绩全是等级文字时平均分为空（不拿折算出的分值去平均）；一条成绩都没填时合格率 0%、
    不合格人数 0——没填成绩不能被算成不合格。"""
    grades, blank = f"等级成绩{_rand()}", f"无成绩{_rand()}"
    await _ledger_with_scores(db_session, grades, ["合格", "不合格"])
    await _ledger_with_scores(db_session, blank, [None, " "])

    for subject, expected in (
        (grades, {"total_count": 2, "assessed_count": 2, "qualified_count": 1, "unqualified_count": 1,
                  "pass_rate": "50%", "avg_score": None}),
        (blank, {"total_count": 2, "assessed_count": 0, "qualified_count": 0, "unqualified_count": 0,
                 "pass_rate": "0%", "avg_score": None}),
    ):
        res = await client.get("/api/v1/hr/training-ledgers/admin/stats", params={"training_subject": subject})
        assert res.status_code == 200, res.text
        assert res.json()["data"] == expected
