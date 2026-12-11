"""部门培训人员表（内训师 → 部门培训人员表页签）保存接口回归。

业务背景：HR 在页面上维护各部门的培训管理员 / 部门负责人 / 安全员 / 一级培训师，
除了上传 Excel，还可以点「新增」建一行、点「编辑」改已有行（比如给某个部门补培训管理员）。
两条路保存后都要把库里那一行原样回显给页面。

2026-12-09 线上「编辑 → 保存」报英文：更新接口改完直接序列化 ORM 对象，
读 updated_at 触发懒加载（MissingGreenlet）→ 500，事务回滚，改动没存上。
共享开发库里有真实配置，本文件部门名一律用随机唯一值隔离。
"""

import uuid

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import DeptTrainingPersonnel, TrainingRosterProfile


def _unique_dept(prefix: str) -> str:
    """随机唯一部门名，避免与共享库里的真实配置撞车。"""
    return f"{prefix}{uuid.uuid4().hex[:8]}"


class TestDeptTrainingPersonnelSave:
    async def test_create_returns_saved_row(self, client: AsyncClient) -> None:
        """新增一行并填培训管理员：返回 201，回显的就是刚填的内容，且带上创建 / 更新时间。"""
        dept = _unique_dept("新增部")
        res = await client.post(
            "/api/v1/hr/dept-training-personnel",
            json={"display_department": dept, "department": dept, "training_admin": "测试管理员甲"},
        )
        assert res.status_code == 201, res.text
        data = res.json()["data"]
        assert data["display_department"] == dept
        assert data["training_admin"] == "测试管理员甲"
        assert data["created_at"] and data["updated_at"]

    async def test_edit_saves_training_admin_on_existing_row(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """给已有部门补培训管理员（线上报错的那一步）：保存成功、库里确实改了、其它角色人原样保留。"""
        dept = _unique_dept("编辑部")
        row = DeptTrainingPersonnel(
            display_department=dept, department=dept, safety_officer="测试安全员乙",
        )
        db_session.add(row)
        await db_session.flush()

        # 与页面一致：编辑弹窗带出整行，改完培训管理员后整行回传
        res = await client.put(
            f"/api/v1/hr/dept-training-personnel/{row.id}",
            json={
                "display_department": dept, "department": dept, "training_admin": "测试管理员丙",
                "department_head": None, "safety_officer": "测试安全员乙", "level1_trainer": None,
            },
        )

        assert res.status_code == 200, res.text
        assert res.json()["message"] == "更新成功"
        data = res.json()["data"]
        assert data["training_admin"] == "测试管理员丙"
        assert data["updated_at"], "回显应带更新时间"

        saved = (
            await db_session.execute(
                select(DeptTrainingPersonnel).where(DeptTrainingPersonnel.id == row.id)
            )
        ).scalar_one()
        assert saved.training_admin == "测试管理员丙"
        assert saved.safety_officer == "测试安全员乙", "没改的角色人不能被冲掉"
        assert saved.display_department == dept

    async def test_edit_missing_row_returns_404(self, client: AsyncClient) -> None:
        """编辑一条不存在的记录：给出 404，而不是 500。"""
        dept = _unique_dept("不存在部")
        res = await client.put(
            f"/api/v1/hr/dept-training-personnel/{uuid.uuid4()}",
            json={"display_department": dept, "department": dept, "training_admin": "测试管理员丁"},
        )
        assert res.status_code == 404, res.text


class TestDeptPersonnelNameOptions:
    """编辑弹窗四个人员字段（培训管理员/部门负责人/安全员/一级培训师）的下拉选项接口。

    业务背景：这几个字段以前是纯手输，打错字通知就按姓名找不到人。改成下拉后
    选项 = 该行「体现部门」的在职名单人员（2026-12-10 用户口径：本部门为主，
    名单外的人保留手输），所以选项必须只出本部门、只出在职的。
    """

    @staticmethod
    async def _add_roster(
        db_session: AsyncSession, *, department: str, name: str,
        status: str = "在职", is_deleted: bool = False,
    ) -> TrainingRosterProfile:
        profile = TrainingRosterProfile(
            employee_number=f"OPT-{uuid.uuid4().hex[:12]}", name=name,
            department=department, position="操作工", status=status, is_deleted=is_deleted,
        )
        db_session.add(profile)
        await db_session.flush()
        return profile

    async def test_options_only_active_members_of_display_department(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """选项 = 该体现部门的在职人员：在职的进选项，离职的不进，别的部门的人不串进来。"""
        dept = _unique_dept("选项部")
        other = _unique_dept("别部")
        await self._add_roster(db_session, department=dept, name="测试在职甲")
        await self._add_roster(db_session, department=dept, name="测试离职乙", status="离职")
        await self._add_roster(db_session, department=other, name="测试别部丙")

        res = await client.get(
            "/api/v1/hr/dept-training-personnel/name-options",
            params={"display_department": dept},
        )
        assert res.status_code == 200, res.text
        names = res.json()["data"]["names"]
        assert "测试在职甲" in names
        assert "测试离职乙" not in names, "离职的人不该再被选为部门角色人"
        assert "测试别部丙" not in names, "选项只出本体现部门（本部门为主）"

    async def test_options_exclude_deleted_and_dedupe_same_name(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """已删除的名单行不进选项；同部门两条同名记录只出一个名字（存的是姓名串，重复没意义）。"""
        dept = _unique_dept("去重部")
        await self._add_roster(db_session, department=dept, name="测试同名丁")
        await self._add_roster(db_session, department=dept, name="测试同名丁")
        await self._add_roster(db_session, department=dept, name="测试已删戊", is_deleted=True)

        res = await client.get(
            "/api/v1/hr/dept-training-personnel/name-options",
            params={"display_department": dept},
        )
        assert res.status_code == 200, res.text
        names = res.json()["data"]["names"]
        assert names.count("测试同名丁") == 1
        assert "测试已删戊" not in names

    async def test_options_require_display_department(self, client: AsyncClient) -> None:
        """不传体现部门：422——选项必须锚定部门，不做全量兜底（全量名单约 1200 人，容易选错人）。"""
        res = await client.get("/api/v1/hr/dept-training-personnel/name-options")
        assert res.status_code == 422, res.text
