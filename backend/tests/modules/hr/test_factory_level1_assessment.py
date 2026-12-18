"""厂级一级材料的考核材料：按考核方式出 问答实操记录表 / 试卷 + 参考答案，考核方式可在批次上改、题目存批次。

业务背景（12-08 用户）：厂级一级培训要像 SOP 全套材料那样一键出齐，考核材料按实际考核方式区分——
问答是一份现场问答/实操记录表（考官拿着逐人问、逐人记），笔试是学员卷人手一份、不能带答案，
参考答案单独给阅卷的人。年度计划明细的考核方式在页面上改不了，这场实际怎么考记在培训执行批次上。
共享开发库有真实名单/角色配置，断言一律围绕自己造的数据做成员式判断。
"""

import zipfile
from io import BytesIO
from typing import Any

from docx import Document
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import AnnualTrainingPlanItem
from app.modules.hr.service.assessment_questions import (
    normalize_question,
    normalize_questions,
    question_text,
    to_record_rows,
)
from app.modules.hr.service.exam_paper_generator import (
    exam_sections,
    generate_exam_answer_key_docx,
    generate_exam_paper_docx,
)
from tests.modules.hr.conftest import _rand
from tests.modules.hr.test_factory_training import (
    _add_plan_item,
    _add_profile,
    _add_role_config,
    _batch_record,
    _unique_dept,
)

_BATCHES = "/api/v1/hr/factory-training/batches"
_PAPER = "培训试卷.docx"
_ANSWER_KEY = "试卷参考答案.docx"
_QA_RECORD = "问答实操记录表.docx"
_COMMON = ["培训通知.docx", "培训签到表.docx", "培训效果评估表.docx"]


async def _create(
    db_session: AsyncSession, client: AsyncClient, d_init: str, subject: str, **item_fields: Any
) -> tuple[str, AnnualTrainingPlanItem]:
    """建一条厂级计划明细（fields 透传：考核方式/培训方式/课时）并发起执行，返回 (批次 ID, 明细)。"""
    _, item = await _add_plan_item(db_session, content_and_textbook=subject, **item_fields)
    res = await client.post(_BATCHES, json={
        "year": 2026, "subject": subject, "initiator_department": d_init,
        "plan_item_id": str(item.id), "level1_date": "2026-06-01",
    })
    assert res.status_code == 201, res.text
    return res.json()["data"]["id"], item


async def _save_questions(
    client: AsyncClient, batch_id: str, questions: list[dict[str, Any]]
) -> dict[str, Any]:
    res = await client.put(f"{_BATCHES}/{batch_id}/questions", json={"questions": questions})
    assert res.status_code == 200, res.text
    data: dict[str, Any] = res.json()["data"]
    return data


async def _materials(client: AsyncClient, batch_id: str) -> dict[str, bytes]:
    """生成一级材料，返回 {zip 内文件名: docx 字节}。"""
    res = await client.post(f"{_BATCHES}/{batch_id}/level1-materials")
    assert res.status_code == 200, res.text
    with zipfile.ZipFile(BytesIO(res.content)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _docx_text(data: bytes) -> str:
    """docx 全文：正文段落 + 表格单元格。"""
    doc = Document(BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


def _docx_paragraphs(data: bytes) -> list[str]:
    return [p.text for p in Document(BytesIO(data)).paragraphs]


def _table_rows(data: bytes) -> list[list[str]]:
    """各表逐行的单元格文字（合并单元格去重），行按表序接起来。

    问答记录表是「考题表 + 得分表」两张表，受训人行在第二张——不能只看第一张表。
    """
    rows = []
    for table in Document(BytesIO(data)).tables:
        for row in table.rows:
            cells, seen = [], set()
            for cell in row.cells:
                if cell._tc not in seen:
                    seen.add(cell._tc)
                    cells.append(cell.text.strip())
            rows.append(cells)
    return rows


_QA_QUESTIONS: list[dict[str, Any]] = [
    {"type": "问答", "question": "发现偏差后第一步做什么？", "answer": "立即上报", "score": 10, "source": "上传"},
    {"question": "记录写错了怎么改", "answer": "划线签名并注明日期", "score": 10, "source": "手工录入"},
]
_EXAM_QUESTIONS: list[dict[str, Any]] = [
    {
        "type": "choice", "question": "进入洁净区前应做什么？",
        "options": [{"label": "A", "text": "洗手更衣"}, {"label": "B", "text": "直接进入"}],
        "answer": "A", "score": 10, "source": "AI生成",
    },
    {"question": "SOP 文件可以随手修改", "answer": "错误", "score": 10, "source": "题库"},
    {"question": "培训后要填写____", "answer": "培训记录", "score": 10, "source": "题库"},
    {"question": "数据完整性指什么？", "answer": "数据完整、准确、可追溯", "score": 10, "source": "题库"},
]


class TestWrittenExamMaterials:
    async def test_paper_has_no_answers_and_answer_key_is_separate(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """考核方式是笔试：多出学员卷和单独一份参考答案；试卷按题型分区、不带答案，答案只在参考答案里。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_init)
        subject = f"数据完整性培训{_rand()}"
        batch_id, _ = await _create(
            db_session, client, d_init, subject, training_method="面授", assessment_method="笔试"
        )
        data = await _save_questions(client, batch_id, _EXAM_QUESTIONS)
        # 没写题型的按特征认回来：答案「正确/错误」是判断题、题干带下划线是填空题、其余是问答题
        assert [q["type"] for q in data["assessment_questions"]] == ["choice", "true_false", "fill_blank", "qa"]
        assert data["assessment_method"] == "笔试" and data["assessment_method_source"] == "plan"

        files = await _materials(client, batch_id)
        assert sorted(files) == sorted([*_COMMON, _PAPER, _ANSWER_KEY])
        paper = _docx_text(files[_PAPER])
        key = _docx_text(files[_ANSWER_KEY])
        # 学员卷：四个分区按 单选→判断→填空→问答 排，题干都在，答案都不在
        assert [line for line in _docx_paragraphs(files[_PAPER]) if line.startswith(("一、", "二、", "三、", "四、"))] == [
            "一、单选题（共1题）", "二、判断题（共1题）", "三、填空题（共1题）", "四、问答题（共1题）",
        ]
        for question in _EXAM_QUESTIONS:
            assert question["question"] in paper
        assert f"{subject}试题" in paper
        # 选项内容印在卷子上，但答案不印：选择题没有答案行，其余题的答案一个都不出现，也没有「参考答案」标题
        assert "参考答案" not in paper
        for answer in ("错误", "培训记录", "数据完整、准确、可追溯"):
            assert answer not in paper
        # 参考答案：单独一份，选择题连选项内容一起写
        assert "参考答案" in key and "满分 40 分" in key
        for answer in ("A. 洗手更衣", "错误", "培训记录", "数据完整、准确、可追溯"):
            assert answer in key
        # 三份通用材料上的考核方式写笔试
        assert "笔试" in _docx_text(files["培训通知.docx"])
        assert "笔试" in _docx_text(files["培训效果评估表.docx"])

    async def test_written_exam_without_questions_omits_paper(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """考核方式是笔试但没设置题目：不出试卷和参考答案（空白卷没法印），其余三份照出。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_init)
        batch_id, _ = await _create(
            db_session, client, d_init, f"法规培训{_rand()}", assessment_method="笔试"
        )
        files = await _materials(client, batch_id)
        assert sorted(files) == sorted(_COMMON)


class TestQaMaterials:
    async def test_record_sheet_auto_fills_score_columns(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """考核方式是问答：多出一份现场问答/实操记录表——考题印在上面（带参考答案），
        受训人一人一行，得分情况导出时按考核矩阵随机赋分的口径自动生成（12-10 用户拍板，
        不再留空手写）：答题结果写明错题或全对、考核日期随培训日期写出、总分为数字。"""
        d_init = _unique_dept("安环")
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_init)
        subject = f"廉洁培训{_rand()}"
        batch_id, _ = await _create(
            db_session, client, d_init, subject, training_method="面授", assessment_method="问答"
        )
        await _save_questions(client, batch_id, _QA_QUESTIONS)

        files = await _materials(client, batch_id)
        assert sorted(files) == sorted([*_COMMON, _QA_RECORD])
        rows = _table_rows(files[_QA_RECORD])
        text = _docx_text(files[_QA_RECORD])
        assert subject in text
        assert _QA_QUESTIONS[0]["question"] in text and "立即上报" in text
        assert _QA_QUESTIONS[1]["question"] in text and "划线签名并注明日期" in text
        # 培训对象与通知/签到表同一句
        assert f"{d_init}全体员工，及其余部门负责人/培训师/安全员" in text
        trainee_rows = [row for row in rows if row and row[0] == member.name]
        assert len(trainee_rows) == 1
        result, assessed, total = trainee_rows[0][1:]
        # 得分情况：写明错题或全对。名单除发起部门成员外还带全厂角色人（共享库数据不定），
        # 成员抽到优秀档是全对满分、抽到合格档按「优秀恒高于合格」口径被压到线下（第X题错误），
        # 档位分布由带 seed 的单测（test_qa_auto_scores）覆盖，这里只断言自动生成了成绩
        assert result == "全对，所有题目回答正确" or "题错误" in result
        assert assessed  # 考核日期跟着培训日期写出
        assert total.isdigit() and 0 <= int(total) <= 20
        assert "问答" in _docx_text(files["培训通知.docx"])

    async def test_record_sheet_without_questions_keeps_blank_rows(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """问答但没设置题目：记录表照出，考题区留空白行供现场手写（同 SOP 全套材料的做法）。"""
        d_init = _unique_dept("安环")
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_init)
        batch_id, _ = await _create(
            db_session, client, d_init, f"环保培训{_rand()}", assessment_method="问答"
        )
        files = await _materials(client, batch_id)
        assert sorted(files) == sorted([*_COMMON, _QA_RECORD])
        rows = _table_rows(files[_QA_RECORD])
        assert any(row and row[0] == member.name for row in rows)
        # 考题区：表头之后是 5 个空白行（生成器的固定口径）
        header_index = next(i for i, row in enumerate(rows) if any("考题" in cell for cell in row))
        assert all(not cell for row in rows[header_index + 1: header_index + 6] for cell in row)

    async def test_method_with_self_study_note_uses_main_method(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """年度计划里「问答，自学时间：…」这种带备注的写法：按主方式「问答」出记录表。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_init)
        batch_id, _ = await _create(
            db_session, client, d_init, f"自学问答培训{_rand()}",
            training_method="自学+面授", assessment_method="问答，自学时间：2026.09.29（08:00-18:00）",
        )
        files = await _materials(client, batch_id)
        assert sorted(files) == sorted([*_COMMON, _QA_RECORD])


class TestMethodResolution:
    async def test_empty_or_other_method_adds_no_assessment_document(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """年度计划没填考核方式、或填的不是问答/笔试（如电子试卷）：不出考核材料，三份照出。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_init)

        blank_id, _ = await _create(db_session, client, d_init, f"拓展培训{_rand()}")
        files = await _materials(client, blank_id)
        assert sorted(files) == sorted(_COMMON)
        detail = (await client.get(f"{_BATCHES}/{blank_id}")).json()["data"]
        assert detail["assessment_method"] is None and detail["assessment_method_override"] is None

        e_id, _ = await _create(
            db_session, client, d_init, f"数据安全培训{_rand()}", assessment_method="电子试卷"
        )
        files = await _materials(client, e_id)
        assert sorted(files) == sorted(_COMMON)
        assert "电子试卷" in _docx_text(files["培训通知.docx"])  # 通用材料上照计划写

    async def test_override_on_batch_replaces_plan_method_and_can_be_reset(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """这场实际怎么考以批次上改的为准：改成问答就出记录表；改成「不出考核材料」三份上的考核方式留空；
        改回 null 重新跟随年度计划。二级转训材料也按同一个考核方式写。"""
        d_init, d_train = _unique_dept("安环"), _unique_dept("提炼")
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member = await _add_profile(db_session, name=f"员一{_rand()}", department=d_train)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        batch_id, _ = await _create(
            db_session, client, d_init, f"GMP培训{_rand()}", assessment_method="笔试"
        )

        res = await client.put(f"{_BATCHES}/{batch_id}", json={"assessment_method": "问答"})
        assert res.status_code == 200, res.text
        assert res.json()["data"]["assessment_method"] == "问答"
        assert res.json()["data"]["assessment_method_source"] == "batch"
        await _save_questions(client, batch_id, _QA_QUESTIONS)
        files = await _materials(client, batch_id)
        assert _QA_RECORD in files and _PAPER not in files
        assert "问答" in _docx_text(files["培训通知.docx"])

        # 二级转训材料：考核方式跟着批次上改的
        record = await _batch_record(client, batch_id, d_train)
        res = await client.put(f"{_BATCHES}/{batch_id}/records/{record['id']}", json={
            "training_date": "2026-12-10",
            "trainees": [{"employee_number": member.employee_number, "name": member.name}],
        })
        assert res.status_code == 200, res.text
        level2 = await client.post(f"{_BATCHES}/{batch_id}/records/{record['id']}/materials")
        assert level2.status_code == 200, level2.text
        with zipfile.ZipFile(BytesIO(level2.content)) as zf:
            assert "问答" in _docx_text(zf.read("培训通知.docx"))

        # 改成不出考核材料：考核方式留空，材料上写「—」
        res = await client.put(f"{_BATCHES}/{batch_id}", json={"assessment_method": ""})
        assert res.status_code == 200, res.text
        assert res.json()["data"]["assessment_method"] is None
        assert res.json()["data"]["assessment_method_override"] == ""
        files = await _materials(client, batch_id)
        assert sorted(files) == sorted(_COMMON)

        # 改回跟随年度计划
        res = await client.put(f"{_BATCHES}/{batch_id}", json={"assessment_method": None})
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["assessment_method"] == "笔试" and data["assessment_method_source"] == "plan"

    async def test_unknown_override_is_rejected(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """批次上的考核方式只认 问答 / 笔试 / 不出考核材料，别的值 422。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_init)
        batch_id, _ = await _create(db_session, client, d_init, f"校验培训{_rand()}")
        res = await client.put(f"{_BATCHES}/{batch_id}", json={"assessment_method": "实操"})
        assert res.status_code == 422
        assert "考核方式" in res.json()["message"]

    async def test_saving_questions_is_a_snapshot_that_can_be_cleared(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """题目存批次：题干为空的行丢弃、分值转成数字；之后从题库删了这道题也不影响（存的是快照）；传空清除。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"员一{_rand()}", department=d_init)
        batch_id, _ = await _create(db_session, client, d_init, f"快照培训{_rand()}", assessment_method="笔试")
        data = await _save_questions(client, batch_id, [
            {"type": "qa", "question": "  第一题？  ", "answer": "答案一", "score": "5", "source": "题库", "bank_id": "x"},
            {"question": "", "answer": "空题干"},
        ])
        assert data["assessment_questions"] == [{
            "type": "qa", "question": "第一题？", "options": [], "answer": "答案一", "score": 5,
            "source": "题库", "file_no": None,
        }]
        assert (await _save_questions(client, batch_id, []))["assessment_questions"] == []


class TestPureHelpers:
    def test_exam_sections_order_and_sequential_numbering(self) -> None:
        """试卷分区按 单选→判断→多选→填空→问答 排，空题型不出：只有判断题时标题是「一、判断题」。"""
        sections = exam_sections([
            {"type": "qa", "question": "问答题"},
            {"type": "true_false", "question": "判断题"},
            {"type": "choice", "question": "单选题"},
        ])
        assert [name for name, _ in sections] == ["单选题", "判断题", "问答题"]
        assert [len(qs) for _, qs in sections] == [1, 1, 1]

        paper = generate_exam_answer_key_docx(
            subject="GMP", questions=[{"type": "true_false", "question": "判断题", "answer": "正确", "score": 10}],
        )
        paragraphs = [p.text for p in Document(paper).paragraphs]
        assert "GMP试题 参考答案" in paragraphs
        assert "一、判断题（共1题）" in paragraphs
        assert "1. 正确（10分）" in paragraphs

    def test_answer_key_shares_the_paper_template(self) -> None:
        """参考答案和学员卷用同一份试卷模板：纸张、标题一个样，学员卷的「制定人 / 姓名 / 得分」栏不带进来。"""
        questions = [{"type": "qa", "question": "问答？", "answer": "答", "score": 10}]
        key = Document(generate_exam_answer_key_docx(subject="GMP", questions=questions))
        paper = Document(generate_exam_paper_docx(subject="GMP", questions=questions))
        key_section, paper_section = key.sections[0], paper.sections[0]
        assert (key_section.page_width, key_section.page_height) == (paper_section.page_width, paper_section.page_height)
        assert key_section.left_margin == paper_section.left_margin
        key_text = "\n".join(p.text for p in key.paragraphs)
        assert key_text.startswith("GMP试题 参考答案") and "满分 10 分" in key_text
        assert "制定人" not in key_text and "培训日期" not in key_text
        assert "1. 答（10分）" in key_text

    def test_paper_keeps_each_question_on_one_page(self) -> None:
        """试卷上一道题的题干、选项、作答线都设了「与下段同页」：分页只落在题和题之间；
        分值紧跟题号写（放在行尾的话行将满时会被拆成两行）；
        选项和题干同字号（以前选项用的是模板默认的小一号字）。"""
        paper = Document(generate_exam_paper_docx(subject="GMP", questions=[{
            "type": "choice", "question": "单选题？", "score": 10,
            "options": [{"label": "A", "text": "甲"}, {"label": "B", "text": "乙"}],
        }, {"type": "qa", "question": "问答题？", "score": 5}]))
        paragraphs = paper.paragraphs
        texts = [p.text for p in paragraphs]
        stem = texts.index("1.（10分）单选题？")
        assert texts[stem + 1:stem + 3] == ["    A. 甲", "    B. 乙"]
        assert all(paragraphs[i].paragraph_format.keep_with_next for i in (stem, stem + 1, stem + 2))
        qa = texts.index("2.（5分）问答题？")
        assert all(paragraphs[i].paragraph_format.keep_with_next for i in (qa, qa + 1, qa + 2))
        sizes = [paragraphs[i].runs[0].font.size for i in (stem, stem + 1, stem + 2)]
        assert all(size is not None and size.pt == 12 for size in sizes)
        # 分区标题也不孤零零留在页底
        heading = texts.index("一、单选题（共1题）")
        assert paragraphs[heading].paragraph_format.keep_with_next

    def test_options_merged_in_bank_stem_are_split_out(self) -> None:
        """题库的题选项是并在题干里的（每行一个「A. 选项」）：规整时拆成题干 + 选项，
        试卷上和别的选择题排得一样，参考答案能连选项内容写；问答实操记录表上仍然并回题干。"""
        question = normalize_question({
            "question": "洁净区压差应保持（  ）\nA. 正压\nB. 负压\nC. 常压\nD. 无所谓", "answer": "C", "file_no": "题库-1",
            "score": 10,  # 12-17 选题赋分：分值在选题时赋，纯函数测试按已赋分口径
        })
        assert question is not None
        assert question["type"] == "choice"
        assert question["question"] == "洁净区压差应保持（  ）"
        assert question["options"] == [
            {"label": "A", "text": "正压"}, {"label": "B", "text": "负压"}, {"label": "C", "text": "常压"}, {"label": "D", "text": "无所谓"},
        ]
        assert question_text(question) == "洁净区压差应保持（  ）\nA. 正压\nB. 负压\nC. 常压\nD. 无所谓"
        key = Document(generate_exam_answer_key_docx(subject="GMP", questions=[question]))
        assert "1. C. 常压（10分）" in [p.text for p in key.paragraphs]

        # 不像选项的就不拆：只有一行、字母不连着、或者选项中间夹了别的行
        for text in [
            "下面说法正确的是（  ）\nA. 甲",
            "下面说法正确的是（  ）\nA. 甲\nC. 丙",
            "下面说法正确的是（  ）\nA. 甲\n以上都不对\nB. 乙",
        ]:
            kept = normalize_question({"question": text, "answer": "A"})
            assert kept is not None and kept["question"] == text and kept["options"] == []

    def test_record_rows_flatten_options_into_question(self) -> None:
        """问答实操记录表的题目行：选择题把选项并进题干，只留 编号/题干/答案/分值 四个字段。"""
        rows = to_record_rows(normalize_questions([{
            "type": "choice", "question": "进入洁净区前应做什么？",
            "options": [{"label": "A", "text": "洗手"}, {"label": "B", "text": "更衣"}],
            "answer": "A", "score": 5, "file_no": "SOP.01",
        }]))
        assert rows == [{
            "file_no": "SOP.01", "question": "进入洁净区前应做什么？\nA. 洗手\nB. 更衣", "answer": "A", "score": 5,
        }]
