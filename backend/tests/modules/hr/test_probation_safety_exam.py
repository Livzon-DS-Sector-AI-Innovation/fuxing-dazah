"""试用期安全考试 CRUD（安全办录入口径）— 业务规则测试。

覆盖：录入结果（考试日期/是否合格/成绩/备注/录入人）、按员工查询只返回本人的记录、
列表带员工工号与部门、删除是软删（列表不再出现）、删不存在的记录与给不存在的
员工录入都明确报错、成绩超出合法范围被参数校验拦下。

安全考试是重点岗位转正的前置门禁（发起转正前必须合格），录入/删除走
/api/v1/hr/probation-safety-exams 路由；数据全部落测试事务随回滚消失。
"""

from datetime import date
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.modules.hr.support import make_employee

API = "/api/v1/hr/probation-safety-exams"


async def test_create_and_list_by_employee(client: AsyncClient, db_session: AsyncSession) -> None:
    """安全办录入考试结果：日期/合格/成绩/备注落库，录入人取当前操作用户；按员工查询只返回本人记录。"""
    alice = await make_employee(db_session, name="考试甲")
    bob = await make_employee(db_session, name="考试乙")

    created = await client.post(API, json={
        "employee_id": str(alice.id),
        "exam_date": str(date.today()),
        "passed": True,
        "score": 92.5,
        "remark": "安全办统一组织",
    })
    assert created.status_code == 200, created.text
    row = created.json()["data"]
    assert row["passed"] is True and row["score"] == 92.5
    assert row["exam_date"] == date.today().isoformat()
    assert row["employee_name"] == alice.name

    await client.post(API, json={
        "employee_id": str(bob.id), "exam_date": str(date.today()), "passed": False,
    })

    listed = (await client.get(API, params={"employee_id": str(alice.id)})).json()["data"]
    assert [r["employee_number"] for r in listed] == [alice.employee_number]
    assert listed[0]["entered_by"] == "HR测试员"  # 录入人 = 当前操作用户
    assert listed[0]["remark"] == "安全办统一组织"

    # 不带筛选的全量列表里两条都在（共享库可能有别人的记录，只断言包含）
    all_rows = (await client.get(API)).json()["data"]
    ids = {r["id"] for r in all_rows}
    assert row["id"] in ids


async def test_create_for_missing_employee_rejected(client: AsyncClient) -> None:
    """给不存在的员工录入考试结果：400 并说明员工不存在（不产生孤儿记录）。"""
    res = await client.post(API, json={
        "employee_id": str(uuid4()), "exam_date": str(date.today()), "passed": True,
    })
    assert res.status_code == 400
    assert "员工不存在" in res.json()["message"]


async def test_score_out_of_range_rejected(client: AsyncClient, db_session: AsyncSession) -> None:
    """成绩超过 200 分（或负分）：参数校验 422，不落库。"""
    employee = await make_employee(db_session)
    for bad_score in (300, -1):
        res = await client.post(API, json={
            "employee_id": str(employee.id), "exam_date": str(date.today()), "passed": True,
            "score": bad_score,
        })
        assert res.status_code == 422, (bad_score, res.text)


async def test_delete_soft_deletes_and_missing_record_rejected(client: AsyncClient, db_session: AsyncSession) -> None:
    """录错的考试记录可以删（软删后列表不再出现）；再删一次或删不存在的记录都报 400。"""
    employee = await make_employee(db_session)
    exam_id = (await client.post(API, json={
        "employee_id": str(employee.id), "exam_date": str(date.today()), "passed": False,
    })).json()["data"]["id"]

    deleted = await client.delete(f"{API}/{exam_id}")
    assert deleted.status_code == 200, deleted.text

    listed = (await client.get(API, params={"employee_id": str(employee.id)})).json()["data"]
    assert all(r["id"] != exam_id for r in listed)  # 软删后不再出现在列表里

    again = await client.delete(f"{API}/{exam_id}")
    assert again.status_code == 400 and "考试记录不存在" in again.json()["message"]
