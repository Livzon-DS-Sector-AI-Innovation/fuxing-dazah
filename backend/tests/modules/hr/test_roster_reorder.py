"""「调整顺序」接口：整部门快照保存手动顺序 / 恢复自动序。

业务背景（2026-12-25）：名单页加「调整顺序」抽屉，HR 拖拽调整部门内的人员顺序，
花名册、个人培训登记表导出同序（排序行为本身见 test_training_roster_order）。
接口按提交顺序写整部门快照 1..N；reset=True 恢复自动序。宽容处理打开抽屉到
保存之间的并发变动：不属于该部门的工号跳过、漏提交的成员追加末尾。仅全量
数据范围可调（受限培训管理员看不到整部门名单，局部调序会打乱整部门编号）。
"""

from datetime import date

from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.employee_sync.service import EmployeeSyncService
from app.modules.hr.models import Employee, TrainingRosterProfile
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import as_role, use_scope

_REORDER_URL = "/api/v1/hr/employee-sync/training-roster/reorder"
_LIST_URL = "/api/v1/hr/employee-sync/training-roster"
_ENTRY_URL = "/api/v1/hr/employee-sync/training-roster/{}"


async def _add(
    db_session: AsyncSession, *,
    number: str, name: str, department: str,
    level: str = "S3", duty: str = "操作工", job_category: str = "生产",
) -> None:
    """往培训人员名单里放一个人；默认最基层，职级 / 职务可覆盖决定自动序。"""
    db_session.add(TrainingRosterProfile(
        employee_number=number, name=name, department=department, position="操作工",
        duty=duty, job_category=job_category, level=level, status="在职",
    ))
    await db_session.flush()


async def _put_reorder(
    client: AsyncClient, payload: dict[str, object],
) -> Response:
    """调「调整顺序」接口，返回响应（状态码由各用例自己断言）。"""
    return await client.put(_REORDER_URL, json=payload)


async def _dept_numbers(client: AsyncClient, department: str) -> list[str]:
    """名单接口返回的某部门工号先后（即名单页的行序）。"""
    res = await client.get(_LIST_URL, params={"department": department, "page_size": 500})
    assert res.status_code == 200, res.text
    return [row["employee_number"] for row in res.json()["data"]]


async def _profile(
    db_session: AsyncSession, number: str,
) -> TrainingRosterProfile:
    """按工号取名单行（本测试造的工号都唯一）。"""
    return (await db_session.execute(
        select(TrainingRosterProfile).where(
            TrainingRosterProfile.employee_number == number,
        )
    )).scalar_one()


class TestReorderApi:
    async def test_reorder_saves_full_department_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：保存整部门手动顺序后名单页立即生效、库里的顺序号是 1..N 快照；
        同时证明 /reorder 没被 /training-roster/{employee_number} 路径参数路由吞掉
        （被吞会按工号查「reorder」这个人、404）。"""
        tag = _rand()
        dept = f"调序接口部{tag}"
        n1, n2 = f"RO{tag}01", f"RO{tag}02"
        await _add(db_session, number=n1, name=f"调序人{tag}1", department=dept)
        await _add(
            db_session, number=n2, name=f"调序人{tag}2", department=dept,
            level="M3", duty="经理", job_category="管理",
        )
        # 自动序是 2（经理）在前；保存成 1 在前
        res = await _put_reorder(client, {"department": dept, "employee_numbers": [n1, n2]})

        assert res.status_code == 200, res.text
        body = res.json()
        assert body["data"] == {"updated": 2, "skipped": 0, "appended": 0}
        assert await _dept_numbers(client, dept) == [n1, n2]
        assert (await _profile(db_session, n1)).sort_order == 1
        assert (await _profile(db_session, n2)).sort_order == 2

    async def test_duplicate_or_empty_numbers_rejected(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：重复工号、空列表都 400 拒绝并给中文提示——抽屉提交的是整部门快照，
        重复会让 1..N 编号错位，空列表等于误操作。"""
        tag = _rand()
        dept = f"调序校验部{tag}"
        n1, n2 = f"RO{tag}01", f"RO{tag}02"
        await _add(db_session, number=n1, name=f"调序人{tag}1", department=dept)
        await _add(db_session, number=n2, name=f"调序人{tag}2", department=dept)

        dup = await _put_reorder(client, {
            "department": dept, "employee_numbers": [n1, n1],
        })
        assert dup.status_code == 400
        assert "重复" in dup.json()["message"]

        empty = await _put_reorder(client, {"department": dept, "employee_numbers": []})
        assert empty.status_code == 400
        assert "至少" in empty.json()["message"]

    async def test_numbers_not_in_department_are_skipped(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：提交里不属于该部门的工号（打开抽屉到保存之间被改去别的部门的人）跳过、
        计入 skipped，其余按提交顺序生效——不让一次并发变动把整笔保存打回来。"""
        tag = _rand()
        dept_a, dept_b = f"调序甲部{tag}", f"调序乙部{tag}"
        a1, a2, b1 = f"RO{tag}01", f"RO{tag}02", f"RO{tag}03"
        await _add(db_session, number=a1, name=f"调序人{tag}1", department=dept_a)
        await _add(db_session, number=a2, name=f"调序人{tag}2", department=dept_a)
        await _add(db_session, number=b1, name=f"调序人{tag}3", department=dept_b)

        res = await _put_reorder(client, {
            "department": dept_a, "employee_numbers": [b1, a2, a1],
        })

        assert res.status_code == 200, res.text
        assert res.json()["data"] == {"updated": 2, "skipped": 1, "appended": 0}
        # 别的部门的人没被写进甲部门的顺序号
        assert (await _profile(db_session, b1)).sort_order is None
        assert await _dept_numbers(client, dept_a) == [a2, a1]

    async def test_missing_members_appended_at_end(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：该部门有而提交列表没有的行（打开抽屉到保存之间新同步进名单的人）
        追加在末尾、计入 appended，不打断已提交的相对顺序。"""
        tag = _rand()
        dept = f"调序缺行部{tag}"
        n1, n2, n3 = f"RO{tag}01", f"RO{tag}02", f"RO{tag}03"
        await _add(db_session, number=n1, name=f"调序人{tag}1", department=dept)
        await _add(db_session, number=n2, name=f"调序人{tag}2", department=dept)
        await _add(db_session, number=n3, name=f"调序人{tag}3", department=dept)

        res = await _put_reorder(client, {
            "department": dept, "employee_numbers": [n3, n1],
        })

        assert res.status_code == 200, res.text
        assert res.json()["data"] == {"updated": 2, "skipped": 0, "appended": 1}
        assert await _dept_numbers(client, dept) == [n3, n1, n2]

    async def test_reset_restores_auto_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：reset 恢复自动序——拖乱了想回「报表用职级 → 职级」的默认排序，
        一键还原；没调过的部门 reset 也照常 200（幂等）。"""
        tag = _rand()
        dept = f"调序还原部{tag}"
        n1, n2 = f"RO{tag}01", f"RO{tag}02"
        await _add(db_session, number=n1, name=f"调序人{tag}1", department=dept)
        await _add(
            db_session, number=n2, name=f"调序人{tag}2", department=dept,
            level="M3", duty="经理", job_category="管理",
        )
        await _put_reorder(client, {"department": dept, "employee_numbers": [n1, n2]})
        assert await _dept_numbers(client, dept) == [n1, n2]

        res = await _put_reorder(client, {"department": dept, "reset": True})

        assert res.status_code == 200, res.text
        assert (await _profile(db_session, n1)).sort_order is None
        # 回到自动序：经理在前
        assert await _dept_numbers(client, dept) == [n2, n1]

    async def test_restricted_scope_forbidden(
        self, db_session: AsyncSession, client: AsyncClient, test_user: User,
    ) -> None:
        """测试目标：数据范围受限的培训管理员 403——他看不到整部门名单，提交的只是
        子集，局部调序会与其余行的旧编号错位、打乱整部门顺序。"""
        tag = _rand()
        dept = f"调序权限部{tag}"
        await _add(db_session, number=f"RO{tag}01", name=f"调序人{tag}1", department=dept)
        use_scope(app, test_user, frozenset({dept}))

        res = await _put_reorder(client, {
            "department": dept, "employee_numbers": [f"RO{tag}01"],
        })

        assert res.status_code == 403, res.text
        assert "数据范围" in res.json()["message"]

    async def test_without_manage_permission_forbidden(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：只有读权限的账号 403——调序是写操作，权限口径与编辑名单条目一致
        （hr:training:manage）。"""
        tag = _rand()
        dept = f"调序只读部{tag}"
        await _add(db_session, number=f"RO{tag}01", name=f"调序人{tag}1", department=dept)

        with as_role({"hr:training:read"}):
            res = await _put_reorder(client, {
                "department": dept, "employee_numbers": [f"RO{tag}01"],
            })

        assert res.status_code == 403, res.text


class TestDepartmentChangeClearsOrder:
    async def test_moving_person_clears_manual_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：把人改到别的部门后，原部门的手动顺序号作废（顺序号只在所属部门内有
        意义），这个人在新部门没有顺序号、排在手动排过的人后面。"""
        tag = _rand()
        dept_a, dept_b = f"调序甲部{tag}", f"调序乙部{tag}"
        a1, b1 = f"RO{tag}01", f"RO{tag}02"
        await _add(db_session, number=a1, name=f"调序人{tag}1", department=dept_a)
        await _add(db_session, number=b1, name=f"调序人{tag}2", department=dept_b)
        await _put_reorder(client, {"department": dept_a, "employee_numbers": [a1]})
        await _put_reorder(client, {"department": dept_b, "employee_numbers": [b1]})
        assert (await _profile(db_session, a1)).sort_order == 1

        res = await client.put(_ENTRY_URL.format(a1), json={"department": dept_b})

        assert res.status_code == 200, res.text
        moved = await _profile(db_session, a1)
        assert moved.department == dept_b
        assert moved.sort_order is None
        # 新部门里：有手动顺序号的人在前，改过来的按 NULL 排末尾
        assert await _dept_numbers(client, dept_b) == [b1, a1]

    async def test_revive_clears_manual_order(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：员工软删后重新出现（复活视为全新进入名单）时手动顺序号不跟着带回来——
        名单顺序是活人的在职排布，不跨名单生命周期。"""
        tag = _rand()
        dept = f"调序复活部{tag}"
        number = f"RO{tag}01"
        db_session.add(Employee(
            name=f"调序人{tag}1", employee_number=number, department=dept,
            position="QC", status="在职", hire_date=date(2023, 6, 1),
        ))
        await _add(db_session, number=number, name=f"调序人{tag}1", department=dept)
        profile = await _profile(db_session, number)
        profile.sort_order = 1
        # 模拟历史软删除（人后来又回到员工档案，对账时复活）
        profile.is_deleted = True
        await db_session.flush()

        service = EmployeeSyncService(db_session)
        await service.sync_roster_membership()
        revived = await _profile(db_session, number)

        assert revived.is_deleted is False
        assert revived.sort_order is None
