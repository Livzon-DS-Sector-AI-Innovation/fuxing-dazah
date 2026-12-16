"""职位（HrPosition）维护 — 业务规则测试。

覆盖：编制人数维护（按部门+职位名，未知职位 404、同部门同名才生效）、
按名称删除职位（软删并联动软删岗位培训配置 / SOP 目录条目）、
职位部门清单与受限数据范围下的可见性。
"""

from typing import Any
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import get_hr_scope
from app.modules.hr.models import HrPosition, PositionTraining, SopCatalog
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import scoped_override


async def _create_position(client: AsyncClient, department: str, name: str,
                           headcount: int | None = None) -> dict[str, Any]:
    """经 API 创建一个职位并返回响应 data。"""
    resp = await client.post("/api/v1/hr/positions", json={
        "department": department, "name": name, "headcount": headcount,
    })
    assert resp.status_code == 201, resp.text
    data: dict[str, Any] = resp.json()["data"]
    return data


async def _active_positions(db: AsyncSession, department: str, name: str) -> list[HrPosition]:
    return list((await db.execute(
        select(HrPosition).where(
            HrPosition.department == department,
            HrPosition.name == name,
            HrPosition.is_deleted.is_(False),
        )
    )).scalars().all())


async def test_update_headcount_persists(db_session: AsyncSession, client: AsyncClient) -> None:
    """维护编制人数：按部门+职位名定位并落库，人力看板编制达成率以此为数据源。"""
    dept = _rand("编制部")
    name = _rand("岗位")
    await _create_position(client, dept, name)

    resp = await client.put(
        f"/api/v1/hr/positions/by-name/{name}",
        params={"department": dept}, json={"headcount": 5},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["headcount"] == 5

    rows = await _active_positions(db_session, dept, name)
    assert len(rows) == 1 and rows[0].headcount == 5


async def test_update_headcount_unknown_position_404(client: AsyncClient) -> None:
    """不存在的职位（部门+名称组合无活跃行）维护编制 → 404。"""
    resp = await client.put(
        f"/api/v1/hr/positions/by-name/{_rand('不存在的岗位')}",
        params={"department": _rand("不存在的部门")}, json={"headcount": 1},
    )
    assert resp.status_code == 404, resp.text


async def test_update_headcount_isolated_per_department(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """同名职位按 department 区分：改 A 部门的编制不影响 B 部门同名职位。"""
    name = _rand("同名岗位")
    dept_a, dept_b = _rand("甲部"), _rand("乙部")
    await _create_position(client, dept_a, name, headcount=1)
    await _create_position(client, dept_b, name, headcount=2)

    resp = await client.put(
        f"/api/v1/hr/positions/by-name/{name}",
        params={"department": dept_a}, json={"headcount": 9},
    )
    assert resp.status_code == 200, resp.text

    rows_a = await _active_positions(db_session, dept_a, name)
    rows_b = await _active_positions(db_session, dept_b, name)
    assert rows_a[0].headcount == 9
    assert rows_b[0].headcount == 2


async def test_delete_position_soft_deletes_linked_trainings_and_sop(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """按名称删除职位：职位软删（保留历史可恢复），且联动软删该部门该岗位的
    岗位培训配置与 SOP 目录条目；其它部门的同名岗位不受影响。"""
    dept = _rand("删除部")
    other_dept = _rand("保留部")
    name = _rand("被删岗位")
    await _create_position(client, dept, name)
    await _create_position(client, other_dept, name)
    db_session.add_all([
        PositionTraining(department=dept, position_name=name,
                         training_category="安全管理", file_name="受限空间作业规程"),
        SopCatalog(department=dept, position_name=name,
                   category="安全管理", sop_number=f"S-{_rand('')}", file_name="动火作业规程"),
        # 其它部门的同名岗位培训/SOP：不应被联动软删
        PositionTraining(department=other_dept, position_name=name,
                         training_category="质量管理", file_name="偏差处理规程"),
    ])
    await db_session.flush()

    resp = await client.delete(
        f"/api/v1/hr/positions/by-name/{name}", params={"department": dept},
    )
    assert resp.status_code == 200, resp.text

    assert await _active_positions(db_session, dept, name) == []
    assert len(await _active_positions(db_session, other_dept, name)) == 1

    pt = (await db_session.execute(
        select(PositionTraining).where(
            PositionTraining.department == dept, PositionTraining.position_name == name,
        )
    )).scalars().all()
    assert all(r.is_deleted for r in pt)
    kept_pt = (await db_session.execute(
        select(PositionTraining).where(
            PositionTraining.department == other_dept,
            PositionTraining.position_name == name,
            PositionTraining.is_deleted.is_(False),
        )
    )).scalars().all()
    assert len(kept_pt) == 1

    sop = (await db_session.execute(
        select(SopCatalog).where(
            SopCatalog.department == dept, SopCatalog.position_name == name,
        )
    )).scalars().all()
    assert sop and all(r.is_deleted for r in sop)


async def test_delete_unknown_position_404(client: AsyncClient) -> None:
    """删除不存在的职位 → 404，不做任何联动清理。"""
    resp = await client.delete(
        f"/api/v1/hr/positions/by-name/{_rand('没有的岗位')}",
        params={"department": _rand("没有的部门")},
    )
    assert resp.status_code == 404, resp.text


async def test_position_departments_lists_active_and_respects_scope(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """GET /positions/departments 只列仍有活跃职位的部门；数据范围受限时
    只返回授权部门（岗位管理页按范围收敛，写操作才有意义）。"""
    dept_a, dept_b = _rand("可见部"), _rand("受限部")
    await _create_position(client, dept_a, _rand("岗位A"))
    await _create_position(client, dept_b, _rand("岗位B"))
    # 软删职位所在的部门不应出现在清单里
    db_session.add(HrPosition(
        id=uuid4(), department=_rand("已删部"), name=_rand("旧岗位"), is_deleted=True,
    ))
    await db_session.flush()

    resp = await client.get("/api/v1/hr/positions/departments")
    assert resp.status_code == 200, resp.text
    depts = set(resp.json()["data"])
    assert {dept_a, dept_b} <= depts

    app.dependency_overrides[get_hr_scope] = scoped_override(test_user, frozenset({dept_b}))
    try:
        scoped = await client.get("/api/v1/hr/positions/departments")
        assert scoped.status_code == 200, scoped.text
        assert set(scoped.json()["data"]) == {dept_b}

        # 职位列表同样收敛：只看得到授权部门的职位
        lst = await client.get("/api/v1/hr/positions")
        assert lst.status_code == 200, lst.text
        assert {r["department"] for r in lst.json()["data"]} == {dept_b}
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_soft_deleted_position_name_can_be_recreated(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """软删职位不占用同名唯一性：同部门同名可重建（删除后加错岗位能恢复新增）。"""
    dept = _rand("重建部")
    name = _rand("重建岗位")
    await _create_position(client, dept, name)
    resp = await client.delete(
        f"/api/v1/hr/positions/by-name/{name}", params={"department": dept},
    )
    assert resp.status_code == 200, resp.text

    again = await client.post("/api/v1/hr/positions", json={
        "department": dept, "name": name, "headcount": 4,
    })
    assert again.status_code == 201, again.text

    # 创建后维护编制要能定位到新行（不混入软删行）
    upd = await client.put(
        f"/api/v1/hr/positions/by-name/{name}",
        params={"department": dept}, json={"headcount": 6},
    )
    assert upd.status_code == 200, upd.text
    rows = await _active_positions(db_session, dept, name)
    assert len(rows) == 1 and rows[0].headcount == 6
