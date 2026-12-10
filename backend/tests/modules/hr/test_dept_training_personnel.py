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

from app.modules.hr.models import DeptTrainingPersonnel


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
