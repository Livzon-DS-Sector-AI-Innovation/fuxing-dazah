"""厂级一级培训材料「培训对象」口径测试。

业务背景（12-08 用户定）：培训通知、签到表、效果评估表、现场问答/实操记录表四份材料的
「培训对象」是同一句话——「发起部门、勾选部门…全体员工，及其余部门负责人/培训师/安全员」，
角色只写「一级名单带出的角色」里勾选的那几类。此前四份材料各写各的：
通知/签到/评估写「厂级」一级培训参训人员，问答记录表写「厂级」全体成员。
共享开发库有真实名单，本文件的部门名都用随机唯一值隔离。
"""

import uuid
import zipfile
from io import BytesIO

from docx import Document
from httpx import AsyncClient
from sqlalchemy import text as _sql_text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.factory_training_service import level1_trainee_target
from app.modules.hr.models import (
    AnnualTrainingPlan,
    AnnualTrainingPlanItem,
    TrainingRosterProfile,
)

# 用户给的实例：只勾了培训师
TRAINER_ONLY_TARGET = "高管、人力资源部、行政后勤部、财务部、采购部全体员工，及其余部门培训师"


def _rand() -> str:
    return uuid.uuid4().hex[:8].upper()


def _unique_dept(prefix: str) -> str:
    return f"{prefix}{_rand()}"


def _docx_text(data: bytes) -> str:
    """docx 全文文字（段落 + 表格格子），用于断言材料上的培训对象。"""
    doc = Document(BytesIO(data))
    parts = [str(p.text) for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                parts.append(str(cell.text))
    return "\n".join(parts)


async def _add_profile(
    db_session: AsyncSession, *, name: str, department: str
) -> TrainingRosterProfile:
    profile = TrainingRosterProfile(
        employee_number=f"T{_rand()}", name=name, department=department,
        position="操作工", status="在职",
    )
    db_session.add(profile)
    await db_session.flush()
    return profile


async def _add_plan_item(db_session: AsyncSession) -> AnnualTrainingPlanItem:
    """建一份厂级年度计划和一条明细，返回明细。"""
    plan = AnnualTrainingPlan(year=2026, department="厂级", status="已确认")
    db_session.add(plan)
    await db_session.flush()
    item = AnnualTrainingPlanItem(
        plan_id=str(plan.id), month="2026-12",
        content_and_textbook=f"厂级培训{_rand()}", training_method="面授",
    )
    db_session.add(item)
    await db_session.flush()
    return item


class TestLevel1TraineeTarget:
    """文案函数 level1_trainee_target：部门全体员工 + 勾选的角色。"""

    def test_all_roles_checked_lists_every_role(self) -> None:
        """三类角色都勾选：部门用顿号连，后面接「全体员工，及其余部门负责人/培训师/安全员」。"""
        assert level1_trainee_target(["提炼一部", "AI创新部", "高管"], None) == (
            "提炼一部、AI创新部、高管全体员工，及其余部门负责人/培训师/安全员"
        )

    def test_only_checked_roles_are_written_in_fixed_order(self) -> None:
        """只写勾选的角色：只勾培训师就只写「及其余部门培训师」（用户实例）；勾两类的按
        负责人→培训师→安全员的固定顺序写，不跟传入顺序走。"""
        assert level1_trainee_target(
            ["高管", "人力资源部", "行政后勤部", "财务部", "采购部"], ["一级培训师"]
        ) == TRAINER_ONLY_TARGET
        assert level1_trainee_target(["甲部"], ["安全员", "一级培训师"]) == (
            "甲部全体员工，及其余部门培训师/安全员"
        )
        assert level1_trainee_target(["甲部"], ["部门负责人"]) == "甲部全体员工，及其余部门负责人"
        assert level1_trainee_target(["甲部"], ["安全员"]) == "甲部全体员工，及其余部门安全员"

    def test_no_role_checked_drops_the_other_departments_clause(self) -> None:
        """一类角色都没勾（空列表）：只写部门全体员工，不写「及其余部门…」。"""
        assert level1_trainee_target(["甲部", "乙部"], []) == "甲部、乙部全体员工"

    def test_unknown_roles_are_ignored(self) -> None:
        """传了不认识的角色名：不报错也不写进材料。"""
        assert level1_trainee_target(["甲部"], ["车间主任"]) == "甲部全体员工"

    def test_missing_roles_means_all_three(self) -> None:
        """旧批次没存勾选角色（None）：按全部三类写，与一级名单合成「None = 全部」的口径一致。"""
        assert level1_trainee_target(["甲部"], None) == (
            "甲部全体员工，及其余部门负责人/培训师/安全员"
        )

    def test_departments_deduplicated_and_blanks_dropped(self) -> None:
        """发起部门又被勾进「全员参加一级的部门」时只写一次；空部门名不写。"""
        assert level1_trainee_target(["甲部", "", "乙部", "甲部", None], []) == "甲部、乙部全体员工"

    def test_no_department_gives_empty_text(self) -> None:
        """一个部门都没有时返回空串：不写「及其余部门…」这种没有头的半句，调用方据此回落。"""
        assert level1_trainee_target([], None) == ""
        assert level1_trainee_target(["", None], ["一级培训师"]) == ""


class TestPageExportsShareOneTarget:
    """培训通知页厂级模式的四个导出：传同一句培训对象全文，四份材料写的就是这一句。"""

    async def test_four_documents_write_the_same_trainee_target(self, client: AsyncClient) -> None:
        """通知、签到表、评估表、问答记录表都原样写培训对象全文：不再各自拼「厂级」…，
        也不带人数和「病假0人、产假0人除外」附注——四份材料的培训对象一字不差。"""
        names = [f"学员{_rand()}{i}" for i in range(2)]
        notification = await client.post("/api/v1/hr/training-notification", json={
            "department": "厂级", "training_date": "2026-12-15",
            "subject": "合规培训", "training_method": "自学",
            "trainee_names": names, "trainee_target": TRAINER_ONLY_TARGET,
        })
        sign_in = await client.post("/api/v1/hr/training-sign-in-sheet", json={
            "training_date": "2026-12-15", "department": "厂级", "topic": "合规培训",
            "training_method": "自学", "employee_names": names,
            "employee_departments": {name: "高管" for name in names},
            "trainee_target": TRAINER_ONLY_TARGET,
        })
        evaluation = await client.post("/api/v1/hr/training-evaluation", json={
            "subject": "合规培训", "training_date": "2026-12-15", "department": "厂级",
            "trainee_names": names, "trainee_target": TRAINER_ONLY_TARGET,
        })
        qa_record = await client.post("/api/v1/hr/training-notification/export-qa-record", data={
            "training_content": "合规培训", "training_date": "2026-12-15",
            "training_method": "自学", "training_department": "厂级",
            "trainee_names_json": "[]", "trainee_target": TRAINER_ONLY_TARGET,
        })

        for label, res in (
            ("培训通知", notification), ("培训签到表", sign_in),
            ("培训效果评估表", evaluation), ("问答实操记录表", qa_record),
        ):
            assert res.status_code == 200, f"{label}：{res.text[:200]}"
            text = _docx_text(res.content)
            assert TRAINER_ONLY_TARGET in text, f"{label}的培训对象应为统一写法：{text[:400]}"
            # 旧的各写各的说法、「病假0人、产假0人除外」附注都不再出现
            # （评估表自带的「病假/产假」缺席原因统计栏是表里原有的，与培训对象无关，不在检查之列）
            for stale in ("一级培训参训人员", "全体成员", "「厂级」", "除外"):
                assert stale not in text, f"{label}不应再出现「{stale}」：{text[:400]}"

    async def test_qa_record_with_scores_writes_the_same_trainee_target(self, client: AsyncClient) -> None:
        """考核弹窗「导出实操记录表」（带错题成绩）走的是另一个接口，培训对象也要写同一句。"""
        res = await client.post(
            "/api/v1/hr/training-notification/export-qa-record-with-scores", json={
                "training_content": "合规培训", "training_date": "2026-12-15",
                "training_method": "问答", "training_department": "厂级",
                "questions_json": '[{"file_no":"SOP-1","question":"考点","answer":"是","score":10}]',
                "trainee_names_json": '["学员甲"]',
                "scores_json": '[{"name":"学员甲","wrong_questions":[],"total_score":10}]',
                "trainee_target": TRAINER_ONLY_TARGET,
            }
        )
        assert res.status_code == 200, res.text[:200]
        text = _docx_text(res.content)
        assert TRAINER_ONLY_TARGET in text
        assert "「厂级」" not in text and "全体成员" not in text

    async def test_blank_target_falls_back_to_group_wording(self, client: AsyncClient) -> None:
        """培训对象全文传空串（厂级模式还没选主办部门时页面会传空）：按原口径回落，
        不写出空白的培训对象。"""
        res = await client.post("/api/v1/hr/training-notification", json={
            "department": "厂级", "training_date": "2026-12-15",
            "subject": "合规培训", "trainee_names": ["学员甲"],
            "trainee_group": "一级培训参训人员", "trainee_target": "  ",
        })
        assert res.status_code == 200, res.text[:200]
        assert "「厂级」一级培训参训人员（1人）" in _docx_text(res.content)

    async def test_department_training_keeps_group_wording(self, client: AsyncClient) -> None:
        """部门级培训不传培训对象全文：照旧写「部门」全体成员及病产假附注——这次只统一厂级一级培训。"""
        res = await client.post("/api/v1/hr/training-notification", json={
            "department": "生产部", "training_date": "2026-12-15",
            "subject": "岗位操作培训", "trainee_names": ["学员甲", "学员乙"],
        })
        assert res.status_code == 200, res.text[:200]
        text = _docx_text(res.content)
        assert "「生产部」全体成员（2人）" in text
        assert "除外" in text


class TestBatchMaterialsShareTheTarget:
    """年度计划厂级板块「一键生成一级材料」：按批次的发起部门/勾选部门/勾选角色写同一句。"""

    async def test_batch_zip_uses_initiator_checked_departments_and_roles(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """批次勾了「AI创新部」全员参加一级、角色只勾培训师：通知/签到表/评估表的培训对象
        是「发起部门、AI创新部全体员工，及其余部门培训师」——和通知页导出的是同一句。"""
        d_init, d_all = _unique_dept("安环"), _unique_dept("智创")
        await _add_profile(db_session, name=f"发起{_rand()}", department=d_init)
        await _add_profile(db_session, name=f"全员{_rand()}", department=d_all)
        item = await _add_plan_item(db_session)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"GMP培训{_rand()}", "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-12-15",
            "level1_all_departments": [d_all], "include_roles": ["一级培训师"],
        })
        assert res.status_code == 201, res.text

        res2 = await client.post(
            f"/api/v1/hr/factory-training/batches/{res.json()['data']['id']}/level1-materials"
        )
        assert res2.status_code == 200, res2.text[:200]
        with zipfile.ZipFile(BytesIO(res2.content)) as zf:
            expected_target = f"{d_init}、{d_all}全体员工，及其余部门培训师"
            for name in ("培训通知.docx", "培训签到表.docx", "培训效果评估表.docx"):
                text = _docx_text(zf.read(name))
                assert expected_target in text, f"{name}的培训对象：{text[:400]}"
                assert "一级培训参训人员" not in text

    async def test_old_batch_without_saved_roles_writes_all_three_roles(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """功能上线前发起的批次没存勾选角色（当时三类都带）：一键材料按三类角色写，
        不因为这一列是空就把「及其余部门…」漏掉。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发起{_rand()}", department=d_init)
        item = await _add_plan_item(db_session)
        res = await client.post("/api/v1/hr/factory-training/batches", json={
            "year": 2026, "subject": f"GMP培训{_rand()}", "initiator_department": d_init,
            "plan_item_id": str(item.id), "level1_date": "2026-12-15",
        })
        assert res.status_code == 201, res.text
        batch_id = res.json()["data"]["id"]

        # 把勾选角色这一列清空，模拟功能上线前的旧批次
        await db_session.execute(
            _sql_text(
                "UPDATE hr.factory_training_batches SET level1_include_roles = NULL "
                "WHERE id = :id"
            ),
            {"id": batch_id},
        )
        await db_session.flush()

        res2 = await client.post(
            f"/api/v1/hr/factory-training/batches/{batch_id}/level1-materials"
        )
        assert res2.status_code == 200, res2.text[:200]
        with zipfile.ZipFile(BytesIO(res2.content)) as zf:
            notification = _docx_text(zf.read("培训通知.docx"))
        assert f"{d_init}全体员工，及其余部门负责人/培训师/安全员" in notification


class TestSavedAssessmentExports:
    """考核矩阵（通知页 / 考核历史页）：建场次时存下培训对象，按场次导出记录表 / 评估表照它写。"""

    async def _saved_assessment_id(self, client: AsyncClient, subject: str) -> str:
        """按主题在「厂级」场次里找到刚存的那一场。"""
        res = await client.get(
            "/api/v1/hr/qa-assessments", params={"department": "厂级", "page_size": 100}
        )
        assert res.status_code == 200, res.text[:200]
        return str(next(a["id"] for a in res.json()["data"] if a["subject"] == subject))

    async def test_saved_target_is_written_on_record_and_evaluation_export(self, client: AsyncClient) -> None:
        """厂级一级培训建考核场次时带培训对象全文：之后导出问答记录表、效果评估表写的都是这一句
        （评估表不再把受训人姓名一个个拼上去），与通知 / 签到表一致。"""
        subject = f"合规培训{_rand()}"
        res = await client.post("/api/v1/hr/qa-assessments", json={
            "subject": subject, "department": "厂级", "training_date": "2026-12-15",
            "training_method": "问答",
            "questions": [{"file_no": "SOP-1", "question": "考点", "answer": "是", "score": 10}],
            "question_count": 1, "trainee_names": ["学员甲", "学员乙"],
            "trainee_target": TRAINER_ONLY_TARGET,
        })
        assert res.status_code == 201, res.text[:200]
        aid = res.json()["data"]["id"]

        record = await client.get(f"/api/v1/hr/qa-assessments/{aid}/export-record")
        evaluation = await client.get(f"/api/v1/hr/qa-assessments/{aid}/export-evaluation")
        for label, exported in (("问答实操记录表", record), ("培训效果评估表", evaluation)):
            assert exported.status_code == 200, f"{label}：{exported.text[:200]}"
            text = _docx_text(exported.content)
            assert TRAINER_ONLY_TARGET in text, f"{label}的培训对象：{text[:400]}"
            assert "「厂级」" not in text and "全体成员" not in text
            assert "学员甲、学员乙" not in text  # 评估表不再把姓名拼在培训对象里

    async def test_with_scores_export_stores_target_for_later_reexport(self, client: AsyncClient) -> None:
        """考核弹窗「导出实操记录表（含错题）」会顺手存一场考核：存的场次也带上培训对象，
        之后在考核历史里重新导出记录表，写的还是这一句。"""
        subject = f"带成绩培训{_rand()}"
        res = await client.post(
            "/api/v1/hr/training-notification/export-qa-record-with-scores", json={
                "training_content": subject, "training_date": "2026-12-15",
                "training_method": "问答", "training_department": "厂级",
                "questions_json": '[{"file_no":"SOP-1","question":"考点","answer":"是","score":10}]',
                "trainee_names_json": '["学员甲"]',
                "scores_json": '[{"name":"学员甲","wrong_questions":[],"total_score":10}]',
                "trainee_target": TRAINER_ONLY_TARGET,
            }
        )
        assert res.status_code == 200, res.text[:200]
        aid = await self._saved_assessment_id(client, subject)
        reexport = await client.get(f"/api/v1/hr/qa-assessments/{aid}/export-record")
        assert reexport.status_code == 200, reexport.text[:200]
        assert TRAINER_ONLY_TARGET in _docx_text(reexport.content)

    async def test_assessment_without_target_keeps_old_wording(self, client: AsyncClient) -> None:
        """部门级培训建场次不带培训对象全文：导出记录表照旧写「部门」全体成员、评估表照旧写姓名——
        只统一厂级一级培训，其余入口的行为不变。"""
        subject = f"部门级培训{_rand()}"
        res = await client.post("/api/v1/hr/qa-assessments", json={
            "subject": subject, "department": "生产部", "training_date": "2026-12-15",
            "training_method": "问答",
            "questions": [{"file_no": "SOP-1", "question": "考点", "answer": "是", "score": 10}],
            "question_count": 1, "trainee_names": ["学员甲", "学员乙"],
        })
        assert res.status_code == 201, res.text[:200]
        aid = res.json()["data"]["id"]
        # 部门级场次导出评估表，培训对象写的是有成绩的人（先录成绩才有）
        saved = await client.put(f"/api/v1/hr/qa-assessments/{aid}/scores", json={
            "assessed_date": "2026-12-15",
            "scores": [
                {"employee_name": "学员甲", "wrong_questions": []},
                {"employee_name": "学员乙", "wrong_questions": []},
            ],
        })
        assert saved.status_code == 200, saved.text[:200]
        record = await client.get(f"/api/v1/hr/qa-assessments/{aid}/export-record")
        evaluation = await client.get(f"/api/v1/hr/qa-assessments/{aid}/export-evaluation")
        record_text = _docx_text(record.content)
        evaluation_text = _docx_text(evaluation.content)
        assert "「生产部」全体成员" in record_text
        assert "学员甲、学员乙" in evaluation_text and "全体成员" not in evaluation_text
