"""部门安全员配置接口：读取、新增或覆盖、逐字段留痕、鉴权。"""

from __future__ import annotations

from collections.abc import Iterator

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import ArchiveChangeLog, DeptSafetyOfficer
from tests.modules.safety.conftest import add_dept_officer, unique_tag

URL = "/api/v1/safety/dept-officers"


async def _logs(db_session: AsyncSession, dept: str) -> list[tuple[str, str | None, str | None]]:
    stmt = select(ArchiveChangeLog).where(
        ArchiveChangeLog.entity == "dept_safety_officer",
        ArchiveChangeLog.entity_id == dept,
    ).order_by(ArchiveChangeLog.changed_at, ArchiveChangeLog.created_at)
    rows = (await db_session.execute(stmt)).scalars().all()
    return [(row.field_name, row.old_value, row.new_value) for row in rows]


async def test_get_lists_config_filtered_by_keyword(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    tag = unique_tag()
    dept = f"M1TEST-{tag}车间"
    await add_dept_officer(
        db_session,
        dept,
        safety_officer="M1TEST-安全员甲",
        leader="M1TEST-负责人",
        supervisor="M1TEST-领导",
    )

    res = await db_client.get(URL, params={"keyword": tag})

    assert res.status_code == 200, res.text
    assert res.json()["data"] == [
        {
            "department_name": dept,
            "leader_name": "M1TEST-负责人",
            "supervising_leader_name": "M1TEST-领导",
            "safety_officer_name": "M1TEST-安全员甲",
        }
    ]
    everything = (await db_client.get(URL)).json()["data"]
    assert any(row["department_name"] == dept for row in everything)


async def test_put_creates_then_updates_with_field_level_logs(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    tag = unique_tag()
    dept = f"M1TEST-{tag}车间"

    created = await db_client.put(
        URL,
        json={"department_name": f" {dept}　", "safety_officer_name": "安全员甲"},
    )

    assert created.status_code == 200, created.text
    body = created.json()["data"]
    assert body == {
        "department_name": dept,  # 部门名已归一
        "leader_name": None,
        "supervising_leader_name": None,
        "safety_officer_name": "安全员甲",
    }
    assert await _logs(db_session, dept) == [("safety_officer_name", None, "安全员甲")]

    # 覆盖：只动了负责人，安全员原样 → 只多一条负责人的记录
    updated = await db_client.put(
        URL,
        json={
            "department_name": dept,
            "leader_name": "负责人乙",
            "safety_officer_name": "安全员甲",
        },
    )
    assert updated.status_code == 200
    assert updated.json()["data"]["leader_name"] == "负责人乙"
    assert await _logs(db_session, dept) == [  # 按时间先后
        ("safety_officer_name", None, "安全员甲"),
        ("leader_name", None, "负责人乙"),
    ]

    # 同样的内容再提交一次：没有变化，不产生记录
    await db_client.put(
        URL,
        json={"department_name": dept, "leader_name": "负责人乙", "safety_officer_name": "安全员甲"},
    )
    assert len(await _logs(db_session, dept)) == 2

    # 清空安全员：留一条「安全员甲 → 空」
    cleared = await db_client.put(
        URL, json={"department_name": dept, "safety_officer_name": None}
    )
    assert cleared.status_code == 200
    assert cleared.json()["data"]["safety_officer_name"] is None
    assert (await _logs(db_session, dept))[-1] == (
        "safety_officer_name",
        "安全员甲",
        None,
    )
    # 未传的字段保持不变
    assert cleared.json()["data"]["leader_name"] == "负责人乙"


async def test_put_logs_operator_and_reason(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    dept = f"M1TEST-{unique_tag()}车间"

    await db_client.put(
        URL,
        json={"department_name": dept, "supervising_leader_name": "领导丙"},
    )

    row = (
        (
            await db_session.execute(
                select(ArchiveChangeLog).where(
                    ArchiveChangeLog.entity == "dept_safety_officer"
                )
            )
        )
        .scalars()
        .all()
    )[-1]
    assert row.operator_type == "user"
    assert row.operator_name == "safety测试用户"
    assert row.archive_id is None


async def test_put_requires_a_department_name(db_client: AsyncClient) -> None:
    res = await db_client.put(URL, json={"department_name": "   "})

    assert res.status_code == 422


async def test_dept_officers_are_invisible_without_permission(
    db_client: AsyncClient, no_safety_permissions: Iterator[None]
) -> None:
    assert (await db_client.get(URL)).status_code == 403


async def test_read_permission_cannot_write_dept_officers(
    db_client: AsyncClient, read_only_permissions: Iterator[None]
) -> None:
    assert (await db_client.get(URL)).status_code == 200
    res = await db_client.put(URL, json={"department_name": "一车间"})
    assert res.status_code == 403


async def test_put_revives_a_soft_deleted_config_and_logs_it(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    tag = unique_tag()
    dept = f"M1TEST-{tag}车间"
    await add_dept_officer(db_session, dept, safety_officer="安全员甲")
    row = (
        await db_session.execute(
            select(DeptSafetyOfficer).where(DeptSafetyOfficer.department_name == dept)
        )
    ).scalar_one()
    row.is_deleted = True
    await db_session.flush()

    res = await db_client.put(
        URL, json={"department_name": dept, "safety_officer_name": "安全员甲"}
    )

    assert res.status_code == 200, res.text
    assert res.json()["data"]["safety_officer_name"] == "安全员甲"
    assert row.is_deleted is False
    # 重新启用也是修改：留一条记录；安全员姓名没变，不留
    assert await _logs(db_session, dept) == [("is_deleted", "true", "false")]
