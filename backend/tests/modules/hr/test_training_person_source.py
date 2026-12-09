"""培训管理取人数据源测试：一律以培训人员名单为准。

业务背景：培训管理里凡是「按人取数」的地方——资料下载的个人培训登记表、新员工入职
培训的各类文档、单人培训台账的表头（页面与导出）、选部门带人的下拉清单——都读培训
人员名单，和培训通知 / 签到表同一口径（部门只认体现部门）。名单是脱敏表，没有性别 /
出生年 / 毕业院校 / 专业，这几个字段按工号回查员工档案补齐：只补字段、不决定人。
共享开发库有真实名单，人员和部门全部用随机值隔离，断言只围绕自己造的数据。
"""

import io
import uuid
from datetime import date
from io import BytesIO

from docx import Document
from httpx import AsyncClient
from openpyxl import load_workbook
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.models import Employee, TrainingRosterProfile
from app.platform.identity.models import User


def _rand() -> str:
    return uuid.uuid4().hex[:8].upper()


async def _add_person(
    db_session: AsyncSession,
    *,
    archive_department: str,
    roster_department: str,
    position: str = "操作工",
    roster_position: str | None = None,
    status: str = "在职",
    hire_date: date = date(2026, 6, 1),
    qualifications: list[str] | None = None,
) -> tuple[Employee, TrainingRosterProfile]:
    """造一个档案与名单体现部门可以不同的人（真实数据里几百人两边不一致）。"""
    number = f"TP{_rand()}"
    name = f"培训人{_rand()}"
    employee = Employee(
        employee_number=number, name=name, department=archive_department,
        position=position, status=status, hire_date=hire_date,
        gender="女", education="本科", school="走查大学", major="制药工程",
        birth_year=1996,
    )
    db_session.add(employee)
    profile = TrainingRosterProfile(
        employee_number=number, name=name, department=roster_department,
        position=roster_position or position, status=status, hire_date=hire_date,
        education="本科", qualifications=qualifications,
    )
    db_session.add(profile)
    await db_session.flush()
    return employee, profile


def _docx_text(content: bytes) -> str:
    """取出 docx 的段落与表格文字，用于断言占位符被替换成了什么。"""
    doc = Document(BytesIO(content))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


async def _roster_departments(client: AsyncClient) -> dict[str, int]:
    resp = await client.get("/api/v1/hr/employee-sync/training-roster/departments")
    assert resp.status_code == 200, resp.text
    return {d["department"]: d["member_count"] for d in resp.json()["data"]}


class TestTrainingRegistrationSource:
    async def test_registration_follows_roster_department_and_position(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """个人培训登记表按名单取人：部门是名单的体现部门、岗位是名单的职位、职称是名单的资格。

        选名单上的部门能导出这个人；选档案里的部门（名单里没有在职人员）点名提示，
        不给一页占位符没填的空模板。
        """
        archive_dept, roster_dept = f"档案部{_rand()}", f"名单部{_rand()}"
        employee, profile = await _add_person(
            db_session, archive_department=archive_dept, roster_department=roster_dept,
            roster_position="名单岗位", qualifications=["初级药师", "执业药师"],
        )

        by_roster = await client.get(
            "/api/v1/hr/training-registration", params={"department": roster_dept},
        )
        assert by_roster.status_code == 200, by_roster.text
        text = _docx_text(by_roster.content)
        assert profile.name in text
        assert roster_dept in text and "名单岗位" in text
        assert "初级药师、执业药师" in text  # 「职 称」栏：名单的职称／职业资格多项用顿号连
        assert archive_dept not in text

        by_archive = await client.get(
            "/api/v1/hr/training-registration", params={"department": archive_dept},
        )
        assert by_archive.status_code == 404, by_archive.text
        assert "在培训人员名单中没有在职人员" in by_archive.text

    async def test_registration_fills_archive_only_fields_and_skips_departed(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """性别 / 毕业院校 / 专业名单里没有，按工号回查员工档案补上；离职的人不导出。"""
        dept = f"登记部{_rand()}"
        _, staying = await _add_person(db_session, archive_department=dept, roster_department=dept)
        _, left = await _add_person(
            db_session, archive_department=dept, roster_department=dept, status="离职",
        )

        res = await client.get("/api/v1/hr/training-registration", params={"department": dept})
        assert res.status_code == 200, res.text
        text = _docx_text(res.content)
        assert staying.name in text
        for archive_only in ("女", "走查大学", "制药工程"):
            assert archive_only in text
        assert left.name not in text


class TestOnboardingTrainingDocuments:
    async def test_training_record_uses_roster_department(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """新员工培训记录的体现部门写名单的体现部门；性别按工号回查档案补上。"""
        archive_dept, roster_dept = f"档案部{_rand()}", f"名单部{_rand()}"
        _, profile = await _add_person(
            db_session, archive_department=archive_dept, roster_department=roster_dept,
        )

        res = await client.post(
            f"/api/v1/hr/employees/{profile.employee_number}/training-record",
            json={"training_items": []},
        )
        assert res.status_code == 200, res.text
        text = _docx_text(res.content)
        assert profile.name in text and roster_dept in text and "女" in text
        assert archive_dept not in text

    async def test_prejob_plan_accepts_archive_uuid_entry(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """岗前培训计划的旧入口按员工档案主键传参，仍能导出，人员信息取自名单。"""
        archive_dept, roster_dept = f"档案部{_rand()}", f"名单部{_rand()}"
        employee, profile = await _add_person(
            db_session, archive_department=archive_dept, roster_department=roster_dept,
        )

        res = await client.post(
            f"/api/v1/hr/employees/{employee.id}/prejob-training-plan",
            json={"training_items": []},
        )
        assert res.status_code == 200, res.text
        text = _docx_text(res.content)
        assert profile.name in text and roster_dept in text and "走查大学" in text
        assert archive_dept not in text

    async def test_person_missing_from_roster_is_not_found(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """只在员工档案、不在培训人员名单的人：培训文档一律 404，不回落档案。"""
        number = f"ARCH{_rand()}"
        db_session.add(Employee(
            employee_number=number, name=f"只在档案{_rand()}", department=f"档案部{_rand()}",
            position="操作工", status="在职", hire_date=date(2026, 6, 1),
        ))
        await db_session.flush()

        res = await client.post(
            f"/api/v1/hr/employees/{number}/training-record", json={"training_items": []},
        )
        assert res.status_code == 404, res.text
        assert "培训人员名单里没有工号" in res.text

    async def test_restricted_user_cannot_export_outside_scope(
        self, db_session: AsyncSession, test_user: User, client: AsyncClient,
    ) -> None:
        """数据范围受限的人只能给授权部门的人员出培训文档，点名其它部门返回 403。"""
        mine, other = f"授权部{_rand()}", f"未授权部{_rand()}"
        _, inside = await _add_person(db_session, archive_department=mine, roster_department=mine)
        _, outside = await _add_person(
            db_session, archive_department=other, roster_department=other,
        )

        async def _scoped() -> HrAccessContext:
            return HrAccessContext(
                user=test_user, data_scope="department", department=mine,
                employee_number=test_user.employee_no, scoped_departments=frozenset({mine}),
            )

        app.dependency_overrides[get_hr_scope] = _scoped
        allowed = await client.post(
            f"/api/v1/hr/employees/{inside.employee_number}/training-record",
            json={"training_items": []},
        )
        assert allowed.status_code == 200, allowed.text
        denied = await client.post(
            f"/api/v1/hr/employees/{outside.employee_number}/training-record",
            json={"training_items": []},
        )
        assert denied.status_code == 403, denied.text


class TestTrainingLedgerExportHeader:
    async def test_ledger_excel_header_comes_from_roster(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """单人培训台账 Excel 表头的姓名 / 部门 / 岗位取名单，性别回查档案。"""
        archive_dept, roster_dept = f"档案部{_rand()}", f"名单部{_rand()}"
        _, profile = await _add_person(
            db_session, archive_department=archive_dept, roster_department=roster_dept,
            roster_position="名单岗位",
        )

        res = await client.get(
            "/api/v1/hr/training-ledgers/export", params={"employee_number": profile.employee_number},
        )
        assert res.status_code == 200, res.text
        # worksheets[0] 即导出文件的唯一页签（员工培训台账）
        ws = load_workbook(io.BytesIO(res.content)).worksheets[0]
        assert ws["B3"].value == profile.name
        assert ws["D3"].value == "女"
        assert ws["B4"].value == roster_dept
        assert ws["D4"].value == "名单岗位"

    async def test_page_header_is_the_same_data_as_export(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """个人培训台账页屏幕上的表头与 Excel 导出共用一份数据：姓名 / 部门 / 岗位与导出逐项相同。"""
        archive_dept, roster_dept = f"档案部{_rand()}", f"名单部{_rand()}"
        _, profile = await _add_person(
            db_session, archive_department=archive_dept, roster_department=roster_dept,
            roster_position="名单岗位",
        )
        params = {"employee_number": profile.employee_number}

        page = await client.get("/api/v1/hr/training-ledgers/person", params=params)
        assert page.status_code == 200, page.text
        header = page.json()["data"]
        exported = await client.get("/api/v1/hr/training-ledgers/export", params=params)
        assert exported.status_code == 200, exported.text
        ws = load_workbook(io.BytesIO(exported.content)).worksheets[0]
        assert (header["name"], header["gender"]) == (ws["B3"].value, ws["D3"].value)
        assert (header["department"], header["position"]) == (ws["B4"].value, ws["D4"].value)
        assert archive_dept not in page.text

    async def test_page_header_rejects_person_missing_from_roster(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """只在员工档案、不在培训人员名单的人：台账页表头同样 404，不回落档案。"""
        number = f"ARCH{_rand()}"
        db_session.add(Employee(
            employee_number=number, name=f"只在档案{_rand()}", department=f"档案部{_rand()}",
            position="操作工", status="在职", hire_date=date(2026, 6, 1),
        ))
        await db_session.flush()

        res = await client.get("/api/v1/hr/training-ledgers/person", params={"employee_number": number})
        assert res.status_code == 404, res.text
        assert "培训人员名单里没有工号" in res.text


class TestRosterDepartmentsEndpoint:
    async def test_lists_roster_departments_with_active_members(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """选部门带人的下拉清单 = 名单上的体现部门；只剩离职人员的部门不在清单里。"""
        live_dept, left_dept = f"在册部{_rand()}", f"离职部{_rand()}"
        await _add_person(db_session, archive_department=live_dept, roster_department=live_dept)
        await _add_person(
            db_session, archive_department=left_dept, roster_department=left_dept, status="离职",
        )

        departments = await _roster_departments(client)
        assert departments.get(live_dept) == 1
        assert left_dept not in departments

    async def test_departments_respect_data_scope(
        self, db_session: AsyncSession, test_user: User, client: AsyncClient,
    ) -> None:
        """数据范围受限的人只看到授权部门。"""
        mine, other = f"授权部{_rand()}", f"未授权部{_rand()}"
        await _add_person(db_session, archive_department=mine, roster_department=mine)
        await _add_person(db_session, archive_department=other, roster_department=other)

        async def _scoped() -> HrAccessContext:
            return HrAccessContext(
                user=test_user, data_scope="department", department=mine,
                employee_number=test_user.employee_no, scoped_departments=frozenset({mine}),
            )

        app.dependency_overrides[get_hr_scope] = _scoped
        departments = await _roster_departments(client)
        assert mine in departments
        assert other not in departments
