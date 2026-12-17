"""厂级二级转训的按部门选题与考核材料：考核方式是问答/笔试时，二级材料也出对应的考核材料，
题目按部门存——这个部门自己选过用自己那套，没选过用批次（一级）那套。

业务背景（12-10 用户）：二级转训要跟一级一样——问答要能选题目。二级转训考的是同一场
培训的内容，大多数部门直接用一级那套题，不用每个部门都选一遍；要不一样的部门在
「生成材料」弹窗的考核材料区里自己选（题库 / 上传 / AI 生成 / 手工录入都行）。
共享开发库有真实名单/角色配置，本文件所有部门与姓名都用随机唯一值隔离，
断言一律围绕自己造的数据做成员式判断。
"""

import zipfile
from io import BytesIO
from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import TrainingRosterProfile
from tests.modules.hr.conftest import _rand
from tests.modules.hr.test_factory_level1_assessment import (
    _ANSWER_KEY,
    _COMMON,
    _EXAM_QUESTIONS,
    _PAPER,
    _QA_QUESTIONS,
    _docx_text,
)
from tests.modules.hr.test_factory_training import (
    _add_plan_item,
    _add_profile,
    _add_role_config,
    _unique_dept,
)

_BATCHES = "/api/v1/hr/factory-training/batches"
_QA_RECORD = "问答实操记录表.docx"


async def _registered_level2(
    db_session: AsyncSession, client: AsyncClient, *, method: str = "问答",
) -> tuple[str, dict[str, Any], TrainingRosterProfile, TrainingRosterProfile, str]:
    """建一场带考核方式的厂级培训并登记一个部门的二级转训。

    返回 (批次 ID, 二级记录 dict, 转训人, 参训人, 培训主题)。
    """
    d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
    trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
    member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
    await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
    subject = f"二级转训考核{_rand()}"
    _, item = await _add_plan_item(
        db_session, content_and_textbook=subject, assessment_method=method,
        training_method="自学",
    )
    res = await client.post(_BATCHES, json={
        "year": 2026, "subject": subject, "initiator_department": d_init,
        "plan_item_id": str(item.id), "level1_date": "2026-06-01",
    })
    assert res.status_code == 201, res.text
    batch_id = res.json()["data"]["id"]
    detail = (await client.get(f"{_BATCHES}/{batch_id}")).json()["data"]
    record = next(r for r in detail["records"] if r["department"] == d_train)
    res = await client.put(f"{_BATCHES}/{batch_id}/records/{record['id']}", json={
        "training_date": "2026-12-20",
        "trainees": [{"employee_number": member.employee_number, "name": member.name}],
    })
    assert res.status_code == 200, res.text
    return batch_id, record, trainer, member, subject


async def _save_record_questions(
    client: AsyncClient, batch_id: str, record_id: str, payload: dict[str, Any],
) -> dict[str, Any]:
    """保存一个部门的考核题目，返回批次详情（含各部门 records）。"""
    res = await client.put(
        f"{_BATCHES}/{batch_id}/records/{record_id}/questions", json=payload,
    )
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()["data"]
    return data


async def _record_materials(
    client: AsyncClient, batch_id: str, record_id: str,
) -> dict[str, bytes]:
    """生成单个部门的二级转训材料，返回 {zip 内文件名: docx 字节}。"""
    res = await client.post(f"{_BATCHES}/{batch_id}/records/{record_id}/materials")
    assert res.status_code == 200, res.text
    with zipfile.ZipFile(BytesIO(res.content)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


class TestRecordQuestionsEndpoint:
    """按部门选题接口：存自己那套、不传（null）回到跟随批次、空列表明确清空。"""

    async def test_save_own_reset_and_clear(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """部门选题存到自己名下；不传 questions 回到用批次那套；空列表=明确清空。

        三种状态的返回都要带 records（批次级返回约定），且记录里的题目与操作对应。
        """
        batch_id, record, _trainer, _member, _subject = await _registered_level2(
            db_session, client
        )
        rid = record["id"]

        # 存自己那套：题干为空的行丢弃，其余保留
        data = await _save_record_questions(client, batch_id, rid, {"questions": [
            *_QA_QUESTIONS, {"question": "   ", "answer": "被丢弃"},
        ]})
        saved = next(r for r in data["records"] if r["id"] == rid)
        assert len(saved["assessment_questions"]) == 2
        assert "records" in data  # 二级转训登记页签靠它，不能空

        # 不传 questions（null）= 改回跟随批次那套
        data = await _save_record_questions(client, batch_id, rid, {})
        saved = next(r for r in data["records"] if r["id"] == rid)
        assert saved["assessment_questions"] is None

        # 空列表 = 这个部门明确清空（不是跟随）
        data = await _save_record_questions(client, batch_id, rid, {"questions": []})
        saved = next(r for r in data["records"] if r["id"] == rid)
        assert saved["assessment_questions"] == []

    async def test_own_questions_do_not_touch_batch_set(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """给部门存题不动批次（一级）那套题：两套互不影响。"""
        batch_id, record, _trainer, _member, _subject = await _registered_level2(
            db_session, client
        )
        res = await client.put(f"{_BATCHES}/{batch_id}/questions", json={"questions": _QA_QUESTIONS})
        assert res.status_code == 200, res.text
        own: list[dict[str, Any]] = [{"question": f"部门专属题{_rand()}", "answer": "答案", "score": 10}]
        data = await _save_record_questions(client, batch_id, record["id"], {"questions": own})
        assert len(next(
            r for r in data["records"] if r["id"] == record["id"]
        )["assessment_questions"]) == 1
        assert len(data["assessment_questions"]) == 2  # 批次那套原样


class TestLevel2AssessmentMaterials:
    """二级转训材料按考核方式出考核材料，题目按部门走（默认批次那套）。"""

    async def test_qa_materials_follow_batch_questions_by_default(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """考核方式是问答、部门没自己选题：多出一份问答实操记录表，印批次（一级）那套题。

        记录表按二级口径填：培训对象=「部门全体员工」（跟一级材料同一写法）、授课人=转训人、
        方式取年度计划明细（自学，不再写「转训」）、日期=登记的转训日期（统一写成 2026.12.20），
        参训人一人一行。
        """
        batch_id, record, _trainer, member, subject = await _registered_level2(
            db_session, client
        )
        res = await client.put(f"{_BATCHES}/{batch_id}/questions", json={"questions": _QA_QUESTIONS})
        assert res.status_code == 200, res.text

        files = await _record_materials(client, batch_id, record["id"])
        assert sorted(files) == sorted([*_COMMON, _QA_RECORD])
        sheet = _docx_text(files[_QA_RECORD])
        for q in _QA_QUESTIONS:
            assert q["question"] in sheet
        assert f"{record['department']}全体员工" in sheet
        assert member.name in sheet
        assert "自学" in sheet
        assert "2026.12.20" in sheet
        assert subject in sheet  # 培训内容=批次主题

    async def test_own_questions_override_batch_set_in_materials(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """部门自己选了题：记录表印自己那套，不再印批次那套。"""
        batch_id, record, _trainer, _member, _subject = await _registered_level2(
            db_session, client
        )
        res = await client.put(f"{_BATCHES}/{batch_id}/questions", json={"questions": _QA_QUESTIONS})
        assert res.status_code == 200, res.text
        own: list[dict[str, Any]] = [{"question": f"部门专属题{_rand()}", "answer": "自己那套答案", "score": 10}]
        await _save_record_questions(client, batch_id, record["id"], {"questions": own})

        files = await _record_materials(client, batch_id, record["id"])
        sheet = _docx_text(files[_QA_RECORD])
        assert own[0]["question"] in sheet
        for q in _QA_QUESTIONS:
            assert q["question"] not in sheet

    async def test_reset_back_to_batch_questions_in_materials(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """部门改回跟随批次（不传 questions）后：记录表重新印批次那套题。"""
        batch_id, record, _trainer, _member, _subject = await _registered_level2(
            db_session, client
        )
        res = await client.put(f"{_BATCHES}/{batch_id}/questions", json={"questions": _QA_QUESTIONS})
        assert res.status_code == 200, res.text
        own: list[dict[str, Any]] = [{"question": f"部门专属题{_rand()}", "answer": "答案", "score": 10}]
        await _save_record_questions(client, batch_id, record["id"], {"questions": own})
        await _save_record_questions(client, batch_id, record["id"], {})

        files = await _record_materials(client, batch_id, record["id"])
        sheet = _docx_text(files[_QA_RECORD])
        for q in _QA_QUESTIONS:
            assert q["question"] in sheet
        assert own[0]["question"] not in sheet

    async def test_cleared_record_questions_print_blank_rows(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """部门明确清空了题目：记录表照出、考题区没有题目（留空白行手写），其余三份不受影响。"""
        batch_id, record, _trainer, _member, _subject = await _registered_level2(
            db_session, client
        )
        res = await client.put(f"{_BATCHES}/{batch_id}/questions", json={"questions": _QA_QUESTIONS})
        assert res.status_code == 200, res.text
        await _save_record_questions(client, batch_id, record["id"], {"questions": []})

        files = await _record_materials(client, batch_id, record["id"])
        assert sorted(files) == sorted([*_COMMON, _QA_RECORD])
        sheet = _docx_text(files[_QA_RECORD])
        for q in _QA_QUESTIONS:
            assert q["question"] not in sheet

    async def test_qa_materials_without_any_questions_still_generated(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """问答、批次和部门都没题：记录表照出（考题区空白手写），一级口径同款。"""
        batch_id, record, _trainer, _member, _subject = await _registered_level2(
            db_session, client
        )
        files = await _record_materials(client, batch_id, record["id"])
        assert sorted(files) == sorted([*_COMMON, _QA_RECORD])

    async def test_written_exam_materials_use_batch_questions(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """考核方式是笔试：二级材料多出试卷和参考答案，题目取批次那套（部门没自选）。"""
        batch_id, record, _trainer, _member, subject = await _registered_level2(
            db_session, client, method="笔试",
        )
        res = await client.put(f"{_BATCHES}/{batch_id}/questions", json={"questions": _EXAM_QUESTIONS})
        assert res.status_code == 200, res.text

        files = await _record_materials(client, batch_id, record["id"])
        assert sorted(files) == sorted([*_COMMON, _PAPER, _ANSWER_KEY])
        paper = _docx_text(files[_PAPER])
        assert f"{subject}试题" in paper
        for q in _EXAM_QUESTIONS:
            assert q["question"] in paper
        assert "参考答案" not in paper  # 学员卷不带答案
        key = _docx_text(files[_ANSWER_KEY])
        assert "参考答案" in key

    async def test_written_exam_without_questions_omits_paper(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """笔试但没有任何题目：不出试卷（空白卷没法印），其余三份照出。"""
        batch_id, record, _trainer, _member, _subject = await _registered_level2(
            db_session, client, method="笔试",
        )
        files = await _record_materials(client, batch_id, record["id"])
        assert sorted(files) == sorted(_COMMON)

    async def test_batch_override_no_assessment_method_omits_assessment_docs(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """这场培训实际不出考核材料（批次上改成空串）：二级材料也不出，即使计划填了问答。"""
        batch_id, record, _trainer, _member, _subject = await _registered_level2(
            db_session, client, method="问答",
        )
        res = await client.put(f"{_BATCHES}/{batch_id}", json={"assessment_method": ""})
        assert res.status_code == 200, res.text
        files = await _record_materials(client, batch_id, record["id"])
        assert sorted(files) == sorted(_COMMON)

    async def test_batch_pack_includes_assessment_docs_per_department(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """打包全部二级转训材料：每个已登记部门的文件夹里也带各自的考核材料。"""
        batch_id, record, _trainer, _member, _subject = await _registered_level2(
            db_session, client
        )
        res = await client.put(f"{_BATCHES}/{batch_id}/questions", json={"questions": _QA_QUESTIONS})
        assert res.status_code == 200, res.text
        res = await client.post(f"{_BATCHES}/{batch_id}/materials")
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(BytesIO(res.content)) as zf:
            names = zf.namelist()
            dept = record["department"]
            assert sorted(
                n for n in names if n.startswith(f"{dept}/")
            ) == sorted([f"{dept}/{name}" for name in [*_COMMON, _QA_RECORD]])


class TestQuestionPool:
    """二级转训选题的题目池（12-10 用户：二级只能选一级培训生成的题库）：

    池 = 批次上存的那套 + 题库里按这场培训主题归档的题；其他主题的题不进池，
    重复的题以批次那套为准。这批题就是二级「设置题目」弹窗里唯一能勾的来源。
    """

    async def test_pool_is_batch_set_plus_bank_rows_of_this_subject(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """批次题 + 同主题题库题都在池里；其他主题的题不进池；重复题以批次那套为准。"""
        from app.modules.hr.models import QuestionBank

        batch_id, _record, _trainer, _member, subject = await _registered_level2(
            db_session, client
        )
        res = await client.put(f"{_BATCHES}/{batch_id}/questions", json={"questions": [_QA_QUESTIONS[0]]})
        assert res.status_code == 200, res.text
        # 题库：同主题归档的一道、其他主题的一道、和批次题同题干的重复题（分值/答案不同）
        db_session.add(QuestionBank(subject=subject, question=f"同主题题库题{_rand()}", answer="参考答案A", score=5, source="题库"))
        db_session.add(QuestionBank(subject="别的培训主题", question=f"其他主题题库题{_rand()}", answer="参考答案B", score=5, source="题库"))
        db_session.add(QuestionBank(subject=subject, question=_QA_QUESTIONS[0]["question"], answer="题库里的重复答案", score=99, source="题库"))
        await db_session.flush()

        res = await client.get(f"{_BATCHES}/{batch_id}/question-pool")
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["subject"] == subject
        texts = [q["question"] for q in data["questions"]]
        # 批次那套 + 同主题题库题都在池里；其他主题的不在
        assert _QA_QUESTIONS[0]["question"] in texts
        assert any(t.startswith("同主题题库题") for t in texts)
        assert not any(t.startswith("其他主题题库题") for t in texts)
        # 重复题以批次那套为准：答案和分值取批次上的，不是题库里的
        dup = next(q for q in data["questions"] if q["question"] == _QA_QUESTIONS[0]["question"])
        assert dup["answer"] == _QA_QUESTIONS[0]["answer"]
        assert dup["score"] == 10

    async def test_pool_empty_when_nothing_generated(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """一级还没生成任何题（批次没存、题库没归档）：池是空的，弹窗里会提示先去一级设置。"""
        batch_id, _record, _trainer, _member, subject = await _registered_level2(
            db_session, client
        )
        res = await client.get(f"{_BATCHES}/{batch_id}/question-pool")
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["subject"] == subject
        assert data["questions"] == []

    async def test_pool_includes_bank_rows_linked_to_plan_item(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """上传题库时主题选的是这条计划（记了计划明细、主题与培训主题不同）：二级题目池也带得出。

        一级和二级看到的是同一批关联题库，不依赖一级有没有先设置题目；
        池里的题库题带着所属题库的主题，二级弹窗按它标出是哪份题库的题。
        """
        from app.modules.hr.models import QuestionBank

        batch_id, _record, _trainer, _member, subject = await _registered_level2(
            db_session, client
        )
        plan_item_id = (await client.get(f"{_BATCHES}/{batch_id}")).json()["data"]["plan_item_id"]
        assert plan_item_id  # 这场培训关联着年度计划明细（一条明细=一场培训）
        plan_subject = f"计划里的培训内容{_rand()}"
        linked_question = f"关联计划的题库题{_rand()}"
        db_session.add(QuestionBank(
            subject=plan_subject, plan_item_id=plan_item_id,
            question=linked_question, answer="参考答案C", score=5, source="题库",
        ))
        await db_session.flush()

        res = await client.get(f"{_BATCHES}/{batch_id}/question-pool")
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["questions"] == [{
            "type": "qa", "question": linked_question, "options": [],
            "answer": "参考答案C", "score": 5, "source": "题库",
            "file_no": None, "subject": plan_subject,
        }]
