"""数据管理「测试数据分类」接口测试。"""

from datetime import date
from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import models as hr_models
from tests.modules.hr.conftest import _rand


class TestTestDataCategory:
    async def test_list_and_clear(self, client: AsyncClient, db_session: AsyncSession) -> None:
        """测试数据分类：汇总计数 + 一键清空（硬删，清空后归零）。"""
        db_session.add(hr_models.Employee(
            name="员工甲", employee_number=f"SOP{_rand()}", department="甲部门",
            position="测试岗", status="在职", hire_date=date(2026, 1, 1),
        ))
        await db_session.flush()

        r = await client.get("/api/v1/hr/data-management/test-data")
        assert r.status_code == 200
        data = r.json()["data"]
        assert data["total"] >= 1
        emp_row = next(t for t in data["tables"] if t["table"] == "employees")
        assert emp_row["count"] >= 1

        r = await client.post("/api/v1/hr/data-management/clear-test-data")
        assert r.status_code == 200

        r = await client.get("/api/v1/hr/data-management/test-data")
        assert r.status_code == 200
        assert r.json()["data"]["total"] == 0


class TestEmailLogsTable:
    async def test_email_logs_listed_and_clearable(
        self, client: AsyncClient, db_session: AsyncSession,
    ) -> None:
        """邮件通知记录表在数据管理里可见、可勾选清空；系统设置与岗位表仍然不开放。"""
        tables_url = "/api/v1/hr/data-management/tables"

        async def fetch_tables() -> list[dict[str, Any]]:
            r = await client.get(tables_url)
            assert r.status_code == 200, r.text
            tables: list[dict[str, Any]] = r.json()["data"]
            return tables

        def email_logs_row(tables: list[dict[str, Any]]) -> dict[str, Any] | None:
            return next((t for t in tables if t["table"] == "email_logs"), None)

        before = email_logs_row(await fetch_tables())
        assert before is not None, "邮件通知记录表应出现在数据管理里"
        assert before["label"] == "邮件通知记录"

        db_session.add_all([
            hr_models.EmailLog(email_type="offer", recipient="a@example.com", subject="录用通知", status="sent"),
            hr_models.EmailLog(email_type="offer", recipient="b@example.com", subject="录用通知", status="failed"),
        ])
        await db_session.flush()
        after_seed = email_logs_row(await fetch_tables())
        assert after_seed is not None
        assert after_seed["count"] == before["count"] + 2

        r = await client.post("/api/v1/hr/data-management/clear", json=["email_logs"])
        assert r.status_code == 200, r.text
        assert r.json()["data"]["cleared"] == ["email_logs"]
        cleared = email_logs_row(await fetch_tables())
        assert cleared is not None
        assert cleared["count"] == 0

        # 放开邮件通知记录不影响原来的排除项
        names = {t["table"] for t in await fetch_tables()}
        assert "system_settings" not in names
        assert "positions" not in names
