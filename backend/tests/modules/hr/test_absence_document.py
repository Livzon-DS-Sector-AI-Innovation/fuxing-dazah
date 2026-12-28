"""缺席人员名单（2026-12-24 用户需求）：生成培训材料打包时随附名单上当前非在岗
（病假/产假/事假等）的人员，没有缺席人员不出这份材料。

覆盖：
- 生成器：{培训内容} 与缺席行（序号/姓名/部门/缺席原因）按模板填、无残留标记；
- absent_trainees / absent_department_members：与 on_duty_trainees 互补的取人口径；
- 厂级二级材料打包：登记后有人转病假 → zip 里有缺席人员名单且只列非在岗的人；
  全员在岗 → 不出这份材料。
"""

from io import BytesIO

from docx import Document
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.service.absence_document_generator import generate_absence_list
from app.modules.hr.service.training_attendees import (
    absent_department_members,
    absent_trainees,
)
from tests.modules.hr.conftest import _rand
from tests.modules.hr.test_factory_level2_questions import (
    _record_materials,
    _registered_level2,
)
from tests.modules.hr.test_factory_training import _add_profile, _unique_dept

_BATCHES = "/api/v1/hr/factory-training/batches"


def _table_rows(data: bytes) -> list[list[str]]:
    doc = Document(BytesIO(data))
    return [[cell.text for cell in row.cells] for row in doc.tables[0].rows]


class TestAbsenceDocumentGenerator:
    """生成器本身：纯函数、不依赖数据库。"""

    def test_fills_title_and_clones_absence_rows(self) -> None:
        buf = generate_absence_list("环境管理培训", [
            {"name": "张伟晶", "department": "菌种中心", "reason": "产假"},
            {"name": "黄秉新", "department": "提炼工程一部", "reason": "病假"},
        ])
        doc = Document(buf)
        paras = [p.text for p in doc.paragraphs if p.text.strip()]
        assert paras[0] == "环境管理培训"
        rows = _table_rows(buf.getvalue())
        assert rows[0][:4] == ["序号", "姓名", "部门", "缺席原因"]
        assert rows[1][:4] == ["1", "张伟晶", "菌种中心", "产假"]
        assert rows[2][:4] == ["2", "黄秉新", "提炼工程一部", "病假"]
        # 完成情况/确认人留空手写；没有残留标记
        assert rows[1][4] == "" and rows[1][5] == ""
        assert not any("{" in cell for row in rows for cell in row)

    def test_other_non_on_duty_status_written_verbatim(self) -> None:
        """缺席原因照写员工状态原文（不止病假/产假/事假三种）。"""
        buf = generate_absence_list("SOP培训", [
            {"name": "某人", "department": "车间", "reason": "非在岗"},
        ])
        assert _table_rows(buf.getvalue())[1][3] == "非在岗"


class TestAbsentTrainees:
    """缺席取人口径：与 on_duty_trainees 互补、离职不算缺席。"""

    async def test_only_current_non_on_duty_included(
        self, db_session: AsyncSession,
    ) -> None:
        dept = _unique_dept("提取")
        on_duty = await _add_profile(db_session, name="在岗员", department=dept)
        sick = await _add_profile(db_session, name="病员", department=dept, work_status="病假")
        maternity = await _add_profile(db_session, name="产员", department=dept, work_status="产假")
        personal = await _add_profile(db_session, name="事员", department=dept, work_status="事假")
        left = await _add_profile(db_session, name="离员", department=dept, work_status="病假", status="离职")
        await db_session.flush()

        snapshot = [
            {"employee_number": p.employee_number, "name": p.name}
            for p in (on_duty, sick, maternity, personal, left)
        ]
        absent = await absent_trainees(db_session, snapshot)
        assert {row["name"] for row in absent} == {"病员", "产员", "事员"}
        by_name = {row["name"]: row for row in absent}
        assert by_name["病员"]["reason"] == "病假"
        assert by_name["产员"]["reason"] == "产假"
        assert by_name["事员"]["reason"] == "事假"
        assert by_name["病员"]["department"] == dept
        # 按姓名排序
        assert [row["name"] for row in absent] == sorted(row["name"] for row in absent)

    async def test_unknown_numbers_and_empty_snapshot(
        self, db_session: AsyncSession,
    ) -> None:
        """名单上查不到的工号无从判断、不列入；空名单直接空结果。"""
        assert await absent_trainees(db_session, []) == []
        assert await absent_trainees(db_session, [
            {"employee_number": "NO_SUCH_PERSON", "name": "不存在"},
        ]) == []


class TestAbsentDepartmentMembers:
    """部门全量口径：该部门当前非在岗的人（全量场次的缺席名单与请假人数同口径）。"""

    async def test_department_scope(self, db_session: AsyncSession) -> None:
        dept = _unique_dept("合成")
        other = _unique_dept("其他")
        await _add_profile(db_session, name="本部病员", department=dept, work_status="病假")
        await _add_profile(db_session, name="别部病员", department=other, work_status="病假")
        await _add_profile(db_session, name="本部在岗", department=dept)
        await db_session.flush()

        absent = await absent_department_members(db_session, dept, None)
        assert [row["name"] for row in absent] == ["本部病员"]
        assert absent[0]["reason"] == "病假"
        assert absent[0]["department"] == dept


class TestLevel2MaterialsAbsenceList:
    """厂级二级材料打包：有人转非在岗才随附缺席人员名单。"""

    async def test_absence_list_added_after_member_goes_on_leave(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        batch_id, record, _trainer, member, _subject = await _registered_level2(
            db_session, client,
        )
        # 再加一名参训人（先登记，之后转病假）
        leaver = await _add_profile(
            db_session, name=f"病员{_rand()}", department=member.department,
        )
        res = await client.put(f"{_BATCHES}/{batch_id}/records/{record['id']}", json={
            "training_date": "2026-12-20",
            "trainees": [
                {"employee_number": member.employee_number, "name": member.name},
                {"employee_number": leaver.employee_number, "name": leaver.name},
            ],
        })
        assert res.status_code == 200, res.text

        # 全员在岗：不出缺席人员名单
        materials = await _record_materials(client, batch_id, record["id"])
        assert "缺席人员名单.docx" not in materials

        # 转病假后重新生成：名单里只有非在岗的人、缺席原因写员工状态
        leaver.work_status = "病假"
        await db_session.flush()
        materials = await _record_materials(client, batch_id, record["id"])
        assert "缺席人员名单.docx" in materials
        rows = _table_rows(materials["缺席人员名单.docx"])
        assert [row[:4] for row in rows[1:]] == [["1", leaver.name, member.department, "病假"]]
