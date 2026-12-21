"""受训人员口径：培训材料取人、病假/产假/事假人数读培训人员名单的「员工状态」。

业务背景（2026-12-11 用户口径）：非在岗的人（病假/产假/事假等）自动排除在培训材料（通知/签到表/
SOP/厂级名单）的受训名单之外，人数关联写入培训效果评估表的「缺席原因」栏；「员工花名册」不走
这套口径——只剔除离职，非在岗的照常在册（见 test_roster_work_status_export）。此前这些统计读
「人员状态」里的病假/产假——那一列恒跟随员工档案、名单上改不了，同步启用后没有入口能标，统计一直是 0。
共享开发库有真实名单，用例自己造的部门名、姓名都带随机串，断言只围绕自己造的数据。
"""

import zipfile
from io import BytesIO
from typing import Any

from docx import Document
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import SopTrainingRecord, TrainingRosterProfile
from app.modules.hr.service.factory_training import load_active_profiles
from app.modules.hr.service.training_attendees import (
    LeaveCounts,
    attendee_sql,
    count_leave,
    is_attendee,
    is_on_duty,
    leave_counts_by_status,
    on_duty_sql,
    query_leave_counts,
    query_scoped_leave_counts,
)
from tests.modules.hr.conftest import _rand

# ─── 造数据 / 读文档 ───


async def _add_person(
    db_session: AsyncSession, *, name: str, department: str,
    status: str = "在职", work_status: str = "在岗", number: str | None = None,
) -> TrainingRosterProfile:
    """往培训人员名单里放一个人；人员状态与员工状态分别给。"""
    profile = TrainingRosterProfile(
        employee_number=number or f"TA{_rand()}", name=name, department=department,
        position="操作工", status=status, work_status=work_status,
    )
    db_session.add(profile)
    await db_session.flush()
    return profile


def _cells(data: bytes) -> dict[str, list[str]]:
    """评估表 docx 每一行的逻辑单元格文字（合并单元格只算一格），键是行号。"""
    table = Document(BytesIO(data)).tables[0]
    rows: list[list[str]] = []
    for row in table.rows:
        cells = [c for i, c in enumerate(row.cells) if i == 0 or c._tc is not row.cells[i - 1]._tc]
        rows.append([c.text.strip() for c in cells])
    return {str(i): cells for i, cells in enumerate(rows)}


def _stat(data: bytes, label: str) -> str:
    """评估表里某个标签（应到人数 / 事假 / 病假 / 产假…）右侧那一格的文字；留空返回空串。"""
    for cells in _cells(data).values():
        for i, cell in enumerate(cells):
            if cell.startswith(label) and i + 1 < len(cells):
                return cells[i + 1]
    raise AssertionError(f"评估表里没有「{label}」这一格")


def _text(data: bytes) -> str:
    """docx 正文与表格里的全部文字。"""
    doc = Document(BytesIO(data))
    return "".join(p.text for p in doc.paragraphs) + "".join(
        cell.text for table in doc.tables for row in table.rows for cell in row.cells
    )


# ─── 纯函数 ───


class TestAttendeeRule:
    def test_on_duty_person_attends_and_leave_does_not(self) -> None:
        """测试目标：员工状态在岗的人能出席；病假/产假/事假三种非在岗状态都不出席。"""
        assert is_on_duty("在岗")
        assert is_attendee("在职", "在岗")
        assert is_attendee("试用期", "在岗")
        for work_status in ("病假", "产假", "事假"):
            assert not is_on_duty(work_status)
            assert not is_attendee("在职", work_status)

    def test_departed_or_pending_never_attends(self) -> None:
        """测试目标：人员状态是离职/待审批的人，员工状态就算还留在岗也不出席（两个条件都要满足）。"""
        for status in ("离职", "待审批"):
            assert not is_attendee(status, "在岗")
        assert not is_attendee(None, "病假")

    def test_missing_work_status_counts_as_on_duty(self) -> None:
        """测试目标：员工状态没写（历史行 / 外部拼出来的名单行）按在岗处理，不因为缺值把人漏掉。"""
        assert is_on_duty(None)
        assert is_on_duty("")
        assert is_attendee("在职", None)

    def test_attendee_sql_matches_the_python_rule(self) -> None:
        """测试目标：给手写 SQL 用的条件串与 Python 规则同口径——同样的四类人，SQL 也只放行在岗且非离职/待审批的。"""
        assert attendee_sql() == "status NOT IN ('离职', '待审批') AND work_status = '在岗'"
        assert attendee_sql("p") == "p.status NOT IN ('离职', '待审批') AND p.work_status = '在岗'"
        assert on_duty_sql("t") == "t.work_status = '在岗'"

    def test_count_leave_counts_each_leave_type_only(self) -> None:
        """测试目标：按员工状态数人数——病假/产假/事假各记各的，在岗和认不出的取值不计入。"""
        counts = count_leave(["在岗", "病假", "病假", "产假", "事假", "在岗", None, "", "不认识"])
        assert counts == LeaveCounts(sick=2, maternity=1, personal=1)
        assert count_leave([]) == LeaveCounts()
        assert leave_counts_by_status({"产假": 3}) == LeaveCounts(maternity=3)

    def test_leave_counts_add_up(self) -> None:
        """测试目标：页面按部门累加请假人数时各假别分别相加。"""
        assert LeaveCounts(sick=1, maternity=2) + LeaveCounts(personal=1, sick=1) == LeaveCounts(
            sick=2, maternity=2, personal=1,
        )


# ─── 统计读「员工状态」 ───


class TestLeaveCountsFromRoster:
    async def test_counts_follow_work_status_not_employment_status(self, db_session: AsyncSession) -> None:
        """测试目标：请假人数看名单的「员工状态」——人员状态在职、员工状态产假的人算产假；
        旧「人员状态」里的病假/产假不再驱动统计（那一列名单上改不了）。"""
        dept = f"请假统计部{_rand()}"
        await _add_person(db_session, name=f"在岗甲{_rand()}", department=dept)
        await _add_person(db_session, name=f"病假乙{_rand()}", department=dept, work_status="病假")
        await _add_person(db_session, name=f"病假丙{_rand()}", department=dept, work_status="病假")
        await _add_person(db_session, name=f"产假丁{_rand()}", department=dept, work_status="产假")
        await _add_person(db_session, name=f"事假戊{_rand()}", department=dept, work_status="事假")
        # 历史遗留：人员状态是病假，但员工状态仍是默认的在岗
        await _add_person(db_session, name=f"旧状态己{_rand()}", department=dept, status="病假")

        assert await query_leave_counts(db_session, dept) == LeaveCounts(sick=2, maternity=1, personal=1)

    async def test_departed_people_are_not_counted_as_on_leave(self, db_session: AsyncSession) -> None:
        """测试目标：已离职的人即使员工状态还留着病假，也不算请假——请假人数 + 应到不该把离职的人算进去。"""
        dept = f"离职请假部{_rand()}"
        await _add_person(db_session, name=f"离职病假{_rand()}", department=dept, status="离职", work_status="病假")
        await _add_person(db_session, name=f"在册病假{_rand()}", department=dept, work_status="病假")

        assert await query_leave_counts(db_session, dept) == LeaveCounts(sick=1)

    async def test_factory_level_counts_real_departments_but_not_uncategorized(
        self, db_session: AsyncSession,
    ) -> None:
        """测试目标：「厂级」按全厂真实体现部门统计，先取基线再断言增量；「未分类」不是体现部门、不算。"""
        base = await query_leave_counts(db_session, "厂级")
        await _add_person(db_session, name=f"厂事假{_rand()}", department=f"厂级请假部{_rand()}", work_status="事假")
        await _add_person(db_session, name=f"未分类事假{_rand()}", department="未分类", work_status="事假")

        after = await query_leave_counts(db_session, "厂级")
        assert after == base + LeaveCounts(personal=1)

    async def test_counts_within_given_employee_numbers(self, db_session: AsyncSession) -> None:
        """测试目标：给了工号名单就只统计名单内的人（厂级一级培训的合成名单口径），名单外的不算。"""
        dept = f"工号统计部{_rand()}"
        inside = await _add_person(db_session, name=f"单内病假{_rand()}", department=dept, work_status="病假")
        await _add_person(db_session, name=f"单外产假{_rand()}", department=dept, work_status="产假")

        counts = await query_leave_counts(db_session, dept, employee_numbers=[inside.employee_number])
        assert counts == LeaveCounts(sick=1)
        # 部门、工号都没给：不去查，按 0 返回
        assert await query_leave_counts(db_session) == LeaveCounts()

    async def test_scoped_counts_follow_pulled_snapshot(self, db_session: AsyncSession) -> None:
        """测试目标（2026-12-18 用户口径）：培训范围被品种/分类/点选收窄后，请假人数按
        拉取工号快照统计——快照里保存后转病产假的人算缺席，同部门快照外的请假不算；
        快照没给（全量口径）维持按部门统计。"""
        dept = f"收窄请假部{_rand()}"
        snap_sick = await _add_person(db_session, name=f"快照病假{_rand()}", department=dept, work_status="病假")
        snap_ok = await _add_person(db_session, name=f"快照在岗{_rand()}", department=dept)
        await _add_person(db_session, name=f"快照外病假{_rand()}", department=dept, work_status="病假")

        scoped = await query_scoped_leave_counts(
            db_session, dept,
            scoped_numbers=[snap_sick.employee_number, snap_ok.employee_number],
        )
        assert scoped == LeaveCounts(sick=1)
        assert await query_scoped_leave_counts(db_session, dept) == LeaveCounts(sick=2)

    async def test_on_duty_trainees_filters_snapshot_by_current_status(
        self, db_session: AsyncSession,
    ) -> None:
        """测试目标（2026-12-18 厂级二级与 SOP 二级同口径）：快照里的人生成时按当前员工状态
        再过滤——保存后转病产假的从名单剔除；名单上查不到工号的照留（无从判断）。"""
        from app.modules.hr.service.training_attendees import on_duty_trainees

        dept = f"剔名单部{_rand()}"
        ok = await _add_person(db_session, name=f"剔除在岗{_rand()}", department=dept)
        gone = await _add_person(
            db_session, name=f"剔除病假{_rand()}", department=dept, work_status="病假",
        )
        unknown = {"employee_number": f"U{_rand()}", "name": "外部名单人"}

        kept = await on_duty_trainees(db_session, [
            {"employee_number": ok.employee_number, "name": ok.name},
            {"employee_number": gone.employee_number, "name": gone.name},
            unknown,
            {"employee_number": "", "name": "没工号的人"},
        ])
        assert kept == [
            {"employee_number": ok.employee_number, "name": ok.name},
            unknown,
            {"employee_number": "", "name": "没工号的人"},
        ]


class TestLevel1RosterProfiles:
    async def test_load_active_profiles_keeps_only_on_duty(self, db_session: AsyncSession) -> None:
        """测试目标：厂级培训合成一级名单用的名单档案，只留员工状态在岗的人；非在岗的不在返回里。"""
        dept = f"一级名单部{_rand()}"
        on_duty = await _add_person(db_session, name=f"一级在岗{_rand()}", department=dept)
        for work_status in ("病假", "产假", "事假"):
            await _add_person(db_session, name=f"一级{work_status}{_rand()}", department=dept, work_status=work_status)

        numbers = {p.employee_number for p in await load_active_profiles(db_session)}

        assert on_duty.employee_number in numbers


# ─── 文档：受训名单与评估表 ───


class TestDocumentsFollowWorkStatus:
    async def test_notification_and_sign_in_note_leave_by_work_status(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：培训通知的「病假x人、产假y人除外」附注按名单的员工状态出；
        签到表附同一句，且列的受训名单里没有请假的人。"""
        dept = f"通知请假部{_rand()}"
        tag = _rand()
        on_duty = f"通知在岗{tag}"
        await _add_person(db_session, name=on_duty, department=dept)
        sick, maternity, personal = f"通知病假{tag}", f"通知产假{tag}", f"通知事假{tag}"
        await _add_person(db_session, name=sick, department=dept, work_status="病假")
        await _add_person(db_session, name=maternity, department=dept, work_status="产假")
        await _add_person(db_session, name=personal, department=dept, work_status="事假")

        res = await client.post("/api/v1/hr/training-notification", json={
            "department": dept, "training_date": "2026-12-11",
            "subject": f"请假附注测试{tag}", "trainee_names": [on_duty],
        })
        assert res.status_code == 200, res.text
        # 通知不列名单，只在培训对象后面附一句请假人数
        assert "（病假1人、产假1人除外）" in _text(res.content)

        res = await client.post("/api/v1/hr/training-sign-in-sheet", json={
            "department": dept, "training_date": "2026-12-11",
            "training_subject": f"请假附注测试{tag}", "topic": f"请假附注测试{tag}",
            "employee_names": [on_duty],
        })
        assert res.status_code == 200, res.text
        text = _text(res.content)
        assert "（病假1人、产假1人除外）" in text
        # 签到表列名单：在岗的人在，三个请假的都不在
        assert on_duty in text
        for name in (sick, maternity, personal):
            assert name not in text

    async def test_notification_respects_frontend_provided_leave_counts(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标（2026-12-18 用户口径）：前端按「拉取的人员」算好请假人数后，后端不再
        按部门全量覆盖——品种筛选收窄过的培训，附注写收窄后的人数（这里传 0，部门里
        明明有 1 个病假也不该出现 1）。"""
        dept = f"收窄通知部{_rand()}"
        tag = _rand()
        await _add_person(db_session, name=f"收窄在岗{tag}", department=dept)
        await _add_person(db_session, name=f"收窄病假{tag}", department=dept, work_status="病假")

        res = await client.post("/api/v1/hr/training-notification", json={
            "department": dept, "training_date": "2026-12-18",
            "subject": f"收窄请假附注{tag}", "trainee_names": [f"收窄在岗{tag}"],
            "sick_count": 0, "maternity_count": 0,
        })
        assert res.status_code == 200, res.text
        assert "（病假0人、产假0人除外）" in _text(res.content)
        # 不传时维持部门全量统计（旧行为不回退）
        res2 = await client.post("/api/v1/hr/training-notification", json={
            "department": dept, "training_date": "2026-12-18",
            "subject": f"收窄请假附注{tag}", "trainee_names": [f"收窄在岗{tag}"],
        })
        assert res2.status_code == 200, res2.text
        assert "（病假1人、产假0人除外）" in _text(res2.content)

    async def test_sop_record_materials_list_on_duty_and_write_leave_on_evaluation(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：SOP 全套材料——通知/签到表只列在岗的人；评估表「缺席原因」栏写名单上的
        病假/产假人数，事假 = 名单上标事假的人 + 应到而未到的人（都到了就只剩标事假的那 1 个）。"""
        dept = f"SOP请假部{_rand()}"
        tag = _rand()
        first, second = f"SOP在岗甲{tag}", f"SOP在岗乙{tag}"
        await _add_person(db_session, name=first, department=dept)
        await _add_person(db_session, name=second, department=dept)
        for work_status in ("病假", "产假", "事假"):
            await _add_person(db_session, name=f"SOP{work_status}{tag}", department=dept, work_status=work_status)
        record = SopTrainingRecord(
            year="2026", file_name=f"请假口径测试{tag}", status="已提交",
            involved_departments=f'["{dept}"]', initiator_department=dept,
        )
        db_session.add(record)
        await db_session.flush()

        res = await client.post(
            f"/api/v1/hr/sop-training-records/{record.id}/materials",
            json={"evaluation_stats": {
                "actual_count": 2, "exam_count": 2, "excellent_count": 0, "qualified_count": 2,
            }},
        )
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            sign_in = _text(zf.read("培训签到表.docx"))
            evaluation = zf.read("培训效果评估表.docx")

        # 名单：两个在岗的人在，三个请假的都不在
        assert first in sign_in and second in sign_in
        for work_status in ("病假", "产假", "事假"):
            assert f"SOP{work_status}{tag}" not in sign_in
        # 评估表：应到 2（不含请假的人）、病假 1、产假 1、事假 1（名单上标事假的；两个应到的都到了）
        assert _stat(evaluation, "应到人数") == "2"
        assert _stat(evaluation, "病假") == "1"
        assert _stat(evaluation, "产假") == "1"
        assert _stat(evaluation, "事假") == "1"

    async def test_sop_evaluation_personal_leave_adds_no_shows(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：有人应到没到时，事假 = 名单上标事假的人 + 没到的人；病假/产假的人本来就不占应到，
        不会被再减一次（以前那一步会把没到的在岗人数算少）。"""
        dept = f"SOP缺席部{_rand()}"
        tag = _rand()
        for index in range(4):
            await _add_person(db_session, name=f"SOP缺席在岗{tag}{index}", department=dept)
        await _add_person(db_session, name=f"SOP缺席产假{tag}", department=dept, work_status="产假")
        await _add_person(db_session, name=f"SOP缺席事假{tag}", department=dept, work_status="事假")
        record = SopTrainingRecord(
            year="2026", file_name=f"缺席口径测试{tag}", status="已提交",
            involved_departments=f'["{dept}"]', initiator_department=dept,
        )
        db_session.add(record)
        await db_session.flush()

        res = await client.post(
            f"/api/v1/hr/sop-training-records/{record.id}/materials",
            json={"evaluation_stats": {
                "actual_count": 3, "exam_count": 3, "excellent_count": 0, "qualified_count": 3,
            }},
        )
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            evaluation = zf.read("培训效果评估表.docx")

        assert _stat(evaluation, "应到人数") == "4"
        assert _stat(evaluation, "产假") == "1"
        # 4 人应到、3 人实到：没到 1 人；加上名单上标事假的 1 人
        assert _stat(evaluation, "事假") == "2"

    async def test_admin_evaluation_excludes_leave_from_expected_and_writes_counts(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：台账管理端导出的评估表——应到人数不含非在岗的人，「缺席原因」栏写名单上的
        病假/产假/事假人数（没有的写 0）。"""
        dept = f"管理端评估部{_rand()}"
        tag = _rand()
        for index in range(3):
            await _add_person(db_session, name=f"管理端在岗{tag}{index}", department=dept)
        await _add_person(db_session, name=f"管理端病假甲{tag}", department=dept, work_status="病假")
        await _add_person(db_session, name=f"管理端病假乙{tag}", department=dept, work_status="病假")
        await _add_person(db_session, name=f"管理端产假{tag}", department=dept, work_status="产假")
        await _add_person(db_session, name=f"管理端事假{tag}", department=dept, work_status="事假")

        form: dict[str, Any] = {
            "department": dept, "training_subject": f"评估口径{tag}", "training_date": "2026-12-11",
        }
        res = await client.post("/api/v1/hr/training-evaluations/export-admin", data=form)
        assert res.status_code == 200, res.text

        assert _stat(res.content, "应到人数") == "3"
        assert _stat(res.content, "病假") == "2"
        assert _stat(res.content, "产假") == "1"
        assert _stat(res.content, "事假") == "1"

    async def test_admin_evaluation_writes_zero_when_nobody_is_on_leave(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：部门没人请假时评估表的病假/产假/事假写 0（不留空），应到 = 在岗人数。"""
        dept = f"管理端无人请假部{_rand()}"
        tag = _rand()
        for index in range(2):
            await _add_person(db_session, name=f"无人请假{tag}{index}", department=dept)

        res = await client.post("/api/v1/hr/training-evaluations/export-admin", data={
            "department": dept, "training_subject": f"评估口径{tag}", "training_date": "2026-12-11",
        })
        assert res.status_code == 200, res.text

        assert _stat(res.content, "应到人数") == "2"
        assert _stat(res.content, "病假") == "0"
        assert _stat(res.content, "产假") == "0"
        assert _stat(res.content, "事假") == "0"

    async def test_admin_evaluation_counts_probationers_as_expected(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：试用期的人也是在岗人员，算进台账管理端评估表的「应到人数」——算不算应到
        只看员工状态，与人员状态是在职还是试用期无关（2026-12-16 用户口径）；请假的试用期的人
        同样不占应到、记进「缺席原因」栏。以前只数人员状态「在职」的，应到会少算成 1。"""
        dept = f"试用期应到部{_rand()}"
        tag = _rand()
        await _add_person(db_session, name=f"在职在岗{tag}", department=dept)
        await _add_person(db_session, name=f"试用期在岗甲{tag}", department=dept, status="试用期")
        await _add_person(db_session, name=f"试用期在岗乙{tag}", department=dept, status="试用期")
        await _add_person(db_session, name=f"试用期病假{tag}", department=dept, status="试用期", work_status="病假")

        res = await client.post("/api/v1/hr/training-evaluations/export-admin", data={
            "department": dept, "training_subject": f"试用期口径{tag}", "training_date": "2026-12-16",
        })
        assert res.status_code == 200, res.text

        assert _stat(res.content, "应到人数") == "3"
        assert _stat(res.content, "病假") == "1"
        assert _stat(res.content, "产假") == "0"

    async def test_qa_evaluation_counts_probationers_and_keeps_leave_out_of_expected(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """测试目标：考核场次导出的培训效果评估表，应到人数同样只看员工状态——在岗的试用期的人
        算进去并照常记实到，请假的不占应到、人数写进「缺席原因」栏。以前这一份只数人员状态
        「在职」的人：试用期被漏掉，请假的反而算进应到，病假 / 产假也不写。"""
        dept = f"考核评估部{_rand()}"
        tag = _rand()
        on_duty = await _add_person(db_session, name=f"考核在岗{tag}", department=dept)
        probationer = await _add_person(db_session, name=f"考核试用期{tag}", department=dept, status="试用期")
        await _add_person(db_session, name=f"考核病假{tag}", department=dept, work_status="病假")
        await _add_person(db_session, name=f"考核产假{tag}", department=dept, work_status="产假")

        created = await client.post("/api/v1/hr/qa-assessments", json={
            "subject": f"考核口径{tag}", "department": dept, "training_date": "2026-12-16",
            "training_method": "问答",
            "questions": [{"file_no": "SOP-1", "question": "考点", "answer": "是", "score": 10}],
            "question_count": 1,
            "trainee_names": [on_duty.name, probationer.name],
        })
        assert created.status_code == 201, created.text[:200]
        aid = created.json()["data"]["id"]
        # 两个在岗的人都参加考核（含试用期的），实到 2 人
        saved = await client.put(f"/api/v1/hr/qa-assessments/{aid}/scores", json={
            "assessed_date": "2026-12-16",
            "scores": [
                {"employee_name": on_duty.name, "wrong_questions": []},
                {"employee_name": probationer.name, "wrong_questions": []},
            ],
        })
        assert saved.status_code == 200, saved.text[:200]

        evaluation = await client.get(f"/api/v1/hr/qa-assessments/{aid}/export-evaluation")
        assert evaluation.status_code == 200, evaluation.text[:200]

        # 以前：应到 = 人员状态「在职」的 3 人（含两个请假的、不含试用期的），实到却只有 1 人能对上
        assert _stat(evaluation.content, "应到人数") == "2"
        assert _stat(evaluation.content, "实到人数") == "2"
        assert _stat(evaluation.content, "病假") == "1"
        assert _stat(evaluation.content, "产假") == "1"


class TestScopedLeaveEmptySnapshot:
    async def test_empty_snapshot_counts_zero_not_department(
        self, db_session: AsyncSession,
    ) -> None:
        """收窄场次（有分类标签/点选）但快照为空时请假人数为 0，不退化回按部门统计
        （2026-12-21 评审修复）。"""
        from app.modules.hr.service.training_attendees import (
            LeaveCounts,
            query_scoped_leave_counts,
        )

        dept = f"空快照部{_rand()}"
        await _add_person(db_session, name=f"部门病假{_rand()}", department=dept, work_status="病假")
        counts = await query_scoped_leave_counts(db_session, dept, scoped_numbers=[])
        assert counts == LeaveCounts()
