"""资料下载·员工花名册测试：数据源是培训人员名单（脱敏表），部门只认体现部门。

业务背景：培训通知/签到表按培训人员名单的体现部门取人，花名册是培训签到用的表，
要和它们对得上——同一个人档案与名单的体现部门不同时，以名单为准。
共享开发库有真实名单，人员全部用随机工号/部门名隔离，断言只围绕自己造的数据。
"""

import uuid
import zipfile
from datetime import date
from io import BytesIO

from docx import Document
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.models import Employee, TrainingRosterProfile
from app.modules.hr.training_template_store import load_training_template_bytes
from app.platform.identity.models import User


def _rand() -> str:
    return uuid.uuid4().hex[:8].upper()


async def _add_person(
    db_session: AsyncSession,
    *,
    name: str,
    archive_department: str,
    roster_department: str,
    status: str = "在职",
    gender: str = "男",
) -> TrainingRosterProfile:
    """造一个档案与名单体现部门可以不同的人，返回名单行。"""
    number = f"RX{_rand()}"
    db_session.add(Employee(
        name=name, employee_number=number, department=archive_department,
        position="操作工", status=status, hire_date=date(2020, 1, 1),
        gender=gender, education="本科",
    ))
    await db_session.flush()
    profile = TrainingRosterProfile(
        employee_number=number, name=name, department=roster_department,
        position="操作工", status=status, hire_date=date(2020, 1, 1), education="本科",
    )
    db_session.add(profile)
    await db_session.flush()
    return profile


def _table_rows(content: bytes) -> list[list[str]]:
    """花名册 docx 的表格行（每行是各单元格文字），不依赖列位置：自定义模板可能改列。"""
    doc = Document(BytesIO(content))
    return [[cell.text for cell in row.cells] for row in doc.tables[0].rows]


def _row_of(content: bytes, name: str) -> list[str]:
    """名字所在的数据行；人不在花名册里时直接判定失败。"""
    rows = [row for row in _table_rows(content) if any(name in cell for cell in row)]
    assert rows, f"「{name}」不在花名册里"
    return rows[0]


def _header_xml(content: bytes) -> str:
    """花名册 docx 的页眉正文（word/header1.xml 去掉 XML 声明），逐字节比较用。

    python-docx 回存会把声明写成单引号、声明后的换行归一成 LF（内容不变），
    比较前摘掉声明和它后面的换行。
    """
    with zipfile.ZipFile(BytesIO(content)) as zf:
        raw = zf.read("word/header1.xml").decode("utf-8")
    return raw.split("?>", 1)[-1].lstrip()


class TestRosterExportSource:
    async def test_roster_department_wins_over_archive_department(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """档案与名单的体现部门不同的人，花名册按名单的体现部门归部门。

        选名单上的部门能导出这个人、行里写的是名单部门；选档案里的部门导不出。
        """
        r = _rand()
        roster_dept, archive_dept = f"名单部{r}", f"档案部{r}"
        name = f"名单人{r}"
        await _add_person(
            db_session, name=name,
            archive_department=archive_dept, roster_department=roster_dept,
        )

        by_roster = await client.get("/api/v1/hr/roster", params={"department": roster_dept})
        assert by_roster.status_code == 200, by_roster.text
        row = _row_of(by_roster.content, name)
        assert any(roster_dept in cell for cell in row)
        assert not any(archive_dept in cell for cell in row)

        by_archive = await client.get("/api/v1/hr/roster", params={"department": archive_dept})
        assert by_archive.status_code == 200, by_archive.text
        assert name not in {
            cell for row in _table_rows(by_archive.content) for cell in row
        }

    async def test_gender_filled_from_archive_and_departed_excluded(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """名单没有性别列：按工号回查员工档案补上；离职的人不出现在花名册里。"""
        r = _rand()
        dept = f"花名册部{r}"
        staying = await _add_person(
            db_session, name=f"在职人{r}",
            archive_department=dept, roster_department=dept, gender="女",
        )
        left = await _add_person(
            db_session, name=f"离职人{r}",
            archive_department=dept, roster_department=dept, status="离职",
        )

        res = await client.get("/api/v1/hr/roster", params={"department": dept})
        assert res.status_code == 200, res.text
        row = _row_of(res.content, staying.name)
        assert "女" in row
        assert "本科" in row
        assert left.name not in {cell for row in _table_rows(res.content) for cell in row}

    async def test_restricted_user_only_exports_scoped_departments(
        self, db_session: AsyncSession, test_user: User, client: AsyncClient,
    ) -> None:
        """数据范围受限的人：不选部门只导出授权部门的名单，点名要未授权的部门返回 403。"""
        r = _rand()
        mine, other = f"授权部{r}", f"未授权部{r}"
        inside = await _add_person(
            db_session, name=f"授权人{r}", archive_department=mine, roster_department=mine,
        )
        outside = await _add_person(
            db_session, name=f"未授权人{r}", archive_department=other, roster_department=other,
        )

        async def _scoped() -> HrAccessContext:
            return HrAccessContext(
                user=test_user, data_scope="department", department=mine,
                employee_number=test_user.employee_no, scoped_departments=frozenset({mine}),
            )

        app.dependency_overrides[get_hr_scope] = _scoped
        res = await client.get("/api/v1/hr/roster")
        assert res.status_code == 200, res.text
        text = "\n".join(cell for row in _table_rows(res.content) for cell in row)
        assert inside.name in text
        assert outside.name not in text

        denied = await client.get("/api/v1/hr/roster", params={"department": other})
        assert denied.status_code == 403


class TestRosterExportHeader:
    async def test_header_page_number_kept_verbatim(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """导出原样保留模板页眉：页码「第␣␣页，共␣␣页」模板写成什么样就导出什么样。

        页眉页码是表单格式的一部分（SOP 表单的手填空线），生成器曾往页眉
        「第/共」后面补「____」，用户真实表单模板本身带下划线空格空线，
        导出变成「第____␣␣页」既跟模板对不上又被挤到换行。护栏：导出文件
        的页眉逐字节等于当次导出加载的模板（自定义版优先，无则仓库默认）的页眉。
        """
        r = _rand()
        dept = f"页眉部{r}"
        person = await _add_person(
            db_session, name=f"页眉人{r}", archive_department=dept, roster_department=dept,
        )
        source, _source_kind = await load_training_template_bytes(db_session, "roster")

        res = await client.get("/api/v1/hr/roster", params={"department": dept})
        assert res.status_code == 200, res.text
        assert person.name in {cell for row in _table_rows(res.content) for cell in row}
        assert _header_xml(res.content) == _header_xml(source)
