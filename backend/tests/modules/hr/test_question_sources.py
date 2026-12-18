"""考核选题的题目来源：上传题目文件解析、不传材料按主题 AI 出题、试卷题不强制入库。

业务背景（12-08 用户）：问答考核原来只能从题库选题；现在考核矩阵的选题弹窗还能上传现成题目、
让 AI 出题（传培训材料，或只给培训主题）、手工录入。解析只返回题目供预览修改，不入库；
AI 生成的题要不要存题库由前端决定，接口不强制。
"""

import json
from collections.abc import AsyncGenerator
from io import BytesIO
from typing import Any
from uuid import uuid4

import pytest
from docx import Document
from httpx import AsyncClient, Response
from openpyxl import Workbook
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import config as hr_config
from app.modules.hr.ai_service import AiChatService
from app.modules.hr.service import ai_exam as ai_exam_service
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.test_factory_training import _add_plan_item

_EXAM = "/api/v1/hr/exam"


def _docx_bytes(lines: list[str] | None = None, table: list[list[str]] | None = None) -> bytes:
    """造一份 docx：若干段落，或一张表。"""
    doc = Document()
    for line in lines or []:
        doc.add_paragraph(line)
    if table:
        cells = doc.add_table(rows=len(table), cols=len(table[0]))
        for r, row in enumerate(table):
            for c, value in enumerate(row):
                cells.rows[r].cells[c].text = value
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _xlsx_bytes(rows: list[list[Any]]) -> bytes:
    workbook = Workbook()
    ws = workbook.active
    assert ws is not None
    for row in rows:
        ws.append(row)
    buf = BytesIO()
    workbook.save(buf)
    return buf.getvalue()


async def _parse(client: AsyncClient, filename: str, content: bytes) -> Response:
    return await client.post(
        f"{_EXAM}/parse-questions",
        files={"file": (filename, content, "application/octet-stream")},
    )


class TestParseQuestionFile:
    async def test_docx_with_question_answer_header_table(self, client: AsyncClient) -> None:
        """Word 里带「题目 / 参考答案」表头的表：按表头取列，分值也带出来。"""
        content = _docx_bytes(table=[
            ["序号", "题目\nQuestion", "参考答案\nAnswer", "分值"],
            ["1", "进入洁净区先做什么？", "更衣洗手", "5"],
            ["2", "发现偏差后第一步？", "上报", "10"],
        ])
        res = await _parse(client, "安全培训题.docx", content)
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert [(q["question"], q["answer"], q["score"]) for q in data["questions"]] == [
            ("进入洁净区先做什么？", "更衣洗手", 5),
            ("发现偏差后第一步？", "上报", 10),
        ]
        assert data["subject"] == "安全培训题"

    async def test_docx_numbered_lines_skip_instructions(self, client: AsyncClient) -> None:
        """Word 里一行题一行答的写法：「1. 本题库共 2 题」这类使用说明不会被当成题目。"""
        content = _docx_bytes([
            "使用说明", "1. 本题库共 2 题，供培训现场口头问答使用。",
            "1. 数据完整性指的是什么？", "答：数据完整、准确、可追溯",
            "2、发现记录写错怎么办", "参考答案：划线签名并注明日期",
        ])
        res = await _parse(client, "问答题库.docx", content)
        assert res.status_code == 200, res.text
        assert [(q["question"], q["answer"]) for q in res.json()["data"]["questions"]] == [
            ("数据完整性指的是什么？", "数据完整、准确、可追溯"),
            ("发现记录写错怎么办", "划线签名并注明日期"),
        ]

    async def test_xlsx_header_table_passes_type_column(self, client: AsyncClient) -> None:
        """Excel 题目表：按表头取列，「题型」列也带出来（后面前端/后端按它认单选、判断）。"""
        content = _xlsx_bytes([
            ["序号", "题型", "题目", "答案", "分数"],
            [1, "单选", "GMP 的全称？", "药品生产质量管理规范", 5],
            [2, "判断", "SOP 可以随手改", "错误", 5],
        ])
        res = await _parse(client, "gmp题库.xlsx", content)
        assert res.status_code == 200, res.text
        questions = res.json()["data"]["questions"]
        assert [(q["type"], q["question"], q["answer"]) for q in questions] == [
            ("单选", "GMP 的全称？", "药品生产质量管理规范"),
            ("判断", "SOP 可以随手改", "错误"),
        ]

    async def test_xlsx_without_header_takes_first_two_columns(self, client: AsyncClient) -> None:
        """Excel 没写表头：按前两列是题目、答案，行首的序号列跳过。"""
        content = _xlsx_bytes([[1, "洁净区压差多少帕？", "≥10Pa", 10], [2, "更衣顺序？", "外→内"]])
        res = await _parse(client, "无表头.xlsx", content)
        assert res.status_code == 200, res.text
        assert [(q["question"], q["answer"], q["score"]) for q in res.json()["data"]["questions"]] == [
            ("洁净区压差多少帕？", "≥10Pa", 10), ("更衣顺序？", "外→内", 10),
        ]

    async def test_txt_one_line_question_one_line_answer(self, client: AsyncClient) -> None:
        """Txt 一行题一行答：UTF-8、GBK 编码都认。"""
        res = await _parse(client, "偏差.txt", "1. 什么是偏差？\n答：偏离规定的情况\n2. 怎么处理\n答：上报".encode())
        assert res.status_code == 200, res.text
        assert [(q["question"], q["answer"]) for q in res.json()["data"]["questions"]] == [
            ("什么是偏差？", "偏离规定的情况"), ("怎么处理", "上报"),
        ]
        gbk = "1. 什么是偏差？\n答：偏离规定的情况".encode("gbk")
        res2 = await _parse(client, "偏差2.txt", gbk)
        assert res2.status_code == 200, res2.text
        assert res2.json()["data"]["questions"][0]["answer"] == "偏离规定的情况"

    async def test_rejects_unsupported_format_and_files_without_questions(self, client: AsyncClient) -> None:
        """不支持的格式、识别不出题目的文件都返回 400 并说明原因；没传文件 400。"""
        res = await _parse(client, "题目.pdf", b"%PDF-1.4")
        assert res.status_code == 400 and "仅支持" in res.json()["message"]

        res2 = await _parse(client, "空的.docx", _docx_bytes(lines=["只有一段说明文字"]))
        assert res2.status_code == 400 and "识别出题目" in res2.json()["message"]

        res3 = await client.post(f"{_EXAM}/parse-questions")
        assert res3.status_code in (400, 422)


def _valid_exam_result(marker: str = "") -> dict[str, Any]:
    """假的 AI 返回；marker 拼进题干，断言题库里有没有这道题时不会被共享库的真实题目干扰。"""
    return {
        "choice_questions": [{
            "question": f"洁净区对非洁净区应保持____{marker}", "options": [
                {"label": "A", "text": "正压"}, {"label": "B", "text": "负压"},
                {"label": "C", "text": "常压"}, {"label": "D", "text": "无所谓"},
            ], "answer": "A",
        }],
        "true_false_questions": [{"question": "SOP 可以随手修改", "answer": "错误"}],
    }


@pytest.fixture
def ai_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """配置 AI 密钥，让接口走大模型分支（大模型本身在用例里替换成假的）。"""
    monkeypatch.setattr(hr_config, "HR_AI_API_KEY", "sk-test")


class TestAiQuestionsWithoutMaterial:
    async def test_qa_by_topic_sends_subject_to_ai(self, client: AsyncClient, ai_key: None, monkeypatch: pytest.MonkeyPatch) -> None:
        """不上传材料、只给培训主题：按主题让 AI 出简短问答，提示词里带着主题、说明没有材料。"""
        captured: dict[str, Any] = {}

        async def fake_stream_chat(
            self: AiChatService, messages: list[dict[str, str]], **kwargs: object,
        ) -> AsyncGenerator[dict[str, str], None]:
            captured["prompt"] = messages[0]["content"]
            yield {"type": "content", "text": json.dumps({"title": "廉洁", "questions": [
                {"type": "问答", "question": "收受供应商礼品怎么办？", "answer": "婉拒并上报", "score": 10},
            ]}, ensure_ascii=False)}

        monkeypatch.setattr("app.modules.hr.ai_service.AiChatService.stream_chat", fake_stream_chat)
        res = await client.post(f"{_EXAM}/generate-qa", data={"subject": "廉洁从业培训", "question_count": "3"})
        assert res.status_code == 200, res.text
        assert res.json()["data"]["questions"][0]["question"] == "收受供应商礼品怎么办？"
        assert "廉洁从业培训" in captured["prompt"]
        assert "没有培训材料" in captured["prompt"]

    async def test_qa_with_material_still_sends_it(self, client: AsyncClient, ai_key: None, monkeypatch: pytest.MonkeyPatch) -> None:
        """上传了培训材料：提示词里带的是材料内容（原有行为不变）。"""
        captured: dict[str, Any] = {}

        async def fake_stream_chat(
            self: AiChatService, messages: list[dict[str, str]], **kwargs: object,
        ) -> AsyncGenerator[dict[str, str], None]:
            captured["prompt"] = messages[0]["content"]
            yield {"type": "content", "text": json.dumps({"questions": [
                {"type": "问答", "question": "问？", "answer": "答", "score": 10},
            ]}, ensure_ascii=False)}

        monkeypatch.setattr("app.modules.hr.ai_service.AiChatService.stream_chat", fake_stream_chat)
        res = await client.post(
            f"{_EXAM}/generate-qa",
            files={"file": ("材料.txt", "操作人员必须经培训合格后上岗。".encode(), "text/plain")},
            data={"subject": "上岗培训"},
        )
        assert res.status_code == 200, res.text
        assert "操作人员必须经培训合格后上岗" in captured["prompt"]

    async def test_qa_by_topic_needs_subject_and_ai_key(self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
        """既没材料又没主题 → 400；服务器没配 AI 密钥 → 400 说明原因，不报 500。"""
        res = await client.post(f"{_EXAM}/generate-qa", data={"question_count": "3"})
        assert res.status_code == 400 and "培训主题" in res.json()["message"]

        monkeypatch.setattr(hr_config, "HR_AI_API_KEY", "")
        res2 = await client.post(f"{_EXAM}/generate-qa", data={"subject": "廉洁培训"})
        assert res2.status_code == 400 and "HR_AI_API_KEY" in res2.json()["message"]

    async def test_exam_by_topic_without_saving_to_bank(self, client: AsyncClient, ai_key: None, monkeypatch: pytest.MonkeyPatch) -> None:
        """按主题出笔试题（单选/判断）：save_to_bank=false 时只返回题目，题库里不多出题目。"""
        async def fake_call_json(prompt: str, system_prompt: str | None = None,
                                 model: str | None = None, api_key: str | None = None) -> dict[str, Any]:
            assert "数据完整性培训" in prompt and "培训主题" in prompt
            return _valid_exam_result(marker)

        monkeypatch.setattr("app.modules.hr.ai_service.AiChatService.call_json", fake_call_json)
        marker = _rand("标记")
        keyword = marker
        res = await client.post(f"{_EXAM}/generate", data={
            "subject": f"数据完整性培训{keyword}", "save_to_bank": "false",
            "choice_count": "1", "true_false_count": "1",
        })
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["choice_questions"][0]["answer"] == "A"
        assert data["bank_inserted"] == 0
        bank = await client.get("/api/v1/hr/question-bank", params={"keyword": marker})
        assert bank.json()["data"] == []

    async def test_exam_needs_a_question_type_and_has_no_local_fallback_by_topic(
        self, client: AsyncClient, ai_key: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """题型题数全是 0 → 400；只给主题时 AI 出不了题就直接报错（没有材料没法本地规则兜底）。"""
        res = await client.post(f"{_EXAM}/generate", data={"subject": "培训", "choice_count": "0", "true_false_count": "0"})
        assert res.status_code == 400 and "题数" in res.json()["message"]

        async def broken_call_json(*args: object, **kwargs: object) -> dict[str, Any]:
            raise RuntimeError("LLM unavailable")

        monkeypatch.setattr("app.modules.hr.ai_service.AiChatService.call_json", broken_call_json)
        res2 = await client.post(f"{_EXAM}/generate", data={"subject": "培训", "choice_count": "1"})
        assert res2.status_code == 400 and "AI 出题失败" in res2.json()["message"]

    async def test_service_topic_mode_without_key_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """服务层：没配密钥时按主题出题报「未配置」；传了空文件仍是「未检测到文本内容」（原有口径）。"""
        monkeypatch.setattr(hr_config, "HR_AI_API_KEY", "")
        with pytest.raises(ValueError, match="未配置 HR_AI_API_KEY"):
            await ai_exam_service.generate_exam(None, subject="培训")
        with pytest.raises(ValueError, match="未检测到文本内容"):
            await ai_exam_service.generate_exam(b"", "材料.txt")


class TestSyncToBank:
    async def test_empty_file_no_stores_subject_and_dedupes(self, client: AsyncClient) -> None:
        """年度计划这类没有 SOP 编号的培训：file_no 传空串 → 不设编号、按主题归类；重复同步不重复入库。"""
        subject = _rand("归类主题")
        questions = [{"question": f"{subject} 第一步做什么？", "answer": "上报", "score": 10}]
        first = await client.post(f"{_EXAM}/sync-qa-to-bank", json={
            "file_no": "", "subject": subject, "questions": questions,
        })
        assert first.status_code == 200, first.text
        assert first.json()["data"]["inserted"] == 1
        again = await client.post(f"{_EXAM}/sync-qa-to-bank", json={
            "file_no": "", "subject": subject, "questions": questions,
        })
        assert again.json()["data"]["inserted"] == 0  # 编号为空时也按题干去重

        bank = await client.get("/api/v1/hr/question-bank", params={"keyword": subject})
        rows = bank.json()["data"]
        assert len(rows) == 1 and rows[0]["file_no"] is None and rows[0]["source"] == "AI生成"

    async def test_missing_file_no_key_keeps_subject_as_number(self, client: AsyncClient) -> None:
        """老写法（AI 出题页）：不传 file_no 这个键时拿主题当编号，行为不变。"""
        subject = _rand("旧写法主题")
        res = await client.post(f"{_EXAM}/sync-qa-to-bank", json={
            "subject": subject, "questions": [{"question": f"{subject} 问？", "answer": "答"}],
        })
        assert res.status_code == 200, res.text
        bank = await client.get("/api/v1/hr/question-bank", params={"file_no": subject})
        assert bank.json()["data"][0]["file_no"] == subject

    async def test_source_and_file_no_are_stored_as_given(self, client: AsyncClient) -> None:
        """选题弹窗存题库：带了文件编号和来源（上传 / 手工录入）的题，题库里照实记，按编号搜得到。"""
        number = _rand("ZZ-SOP")
        subject = _rand("带编号的培训")
        for source, stem in (("上传", "上传题"), ("手工录入", "手工题")):
            res = await client.post(f"{_EXAM}/sync-qa-to-bank", json={
                "file_no": number, "subject": subject, "source": source,
                "questions": [{"question": f"{number} {stem}：先做什么？", "answer": "先报告", "score": 10}],
            })
            assert res.status_code == 200, res.text
            assert res.json()["data"]["inserted"] == 1

        # 按编号搜到这两道题，来源照实记；按主题也搜得到（检索接口不回主题字段，用检索结果反证归类）
        bank = await client.get("/api/v1/hr/question-bank", params={"file_no": number})
        rows = bank.json()["data"]
        assert {row["source"] for row in rows} == {"上传", "手工录入"}
        assert all(row["file_no"] == number for row in rows)
        by_subject = await client.get("/api/v1/hr/question-bank", params={"keyword": subject})
        assert {row["file_no"] for row in by_subject.json()["data"]} == {number}

    async def test_unknown_source_falls_back_to_ai(self, client: AsyncClient) -> None:
        """来源没传或传了不认识的值：按 AI 生成记（AI 出题页的老写法不传来源，行为不变）。"""
        subject = _rand("来源兜底")
        for payload in ({"subject": subject}, {"subject": subject, "source": "随便写的"}):
            res = await client.post(f"{_EXAM}/sync-qa-to-bank", json={
                **payload, "questions": [{"question": f"{subject} {payload.get('source', '没传')}？", "answer": "答"}],
            })
            assert res.status_code == 200, res.text
        bank = await client.get("/api/v1/hr/question-bank", params={"file_no": subject})
        assert [row["source"] for row in bank.json()["data"]] == ["AI生成", "AI生成"]

    async def test_plan_item_id_is_stored_and_missing_one_is_ignored(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """选题弹窗存题库时带上这场培训的计划明细：题库里记上关联，培训时按计划带得出；
        明细已经删了就当没关联，同步照样成功（存题库是顺带的事，不连累主流程）。"""
        _, item = await _add_plan_item(db_session, content_and_textbook=f"厂级计划主题{_rand()}")
        subject = _rand("带计划存题库")
        res = await client.post(f"{_EXAM}/sync-qa-to-bank", json={
            "file_no": "", "subject": subject, "source": "上传", "plan_item_id": str(item.id),
            "questions": [{"question": f"{subject} 上传的题？", "answer": "答", "score": 10}],
        })
        assert res.status_code == 200, res.text
        rows = (await client.get("/api/v1/hr/question-bank", params={"keyword": subject})).json()["data"]
        assert [(row["subject"], row["plan_item_id"]) for row in rows] == [(subject, str(item.id))]

        res = await client.post(f"{_EXAM}/sync-qa-to-bank", json={
            "file_no": "", "subject": subject, "source": "上传", "plan_item_id": str(uuid4()),
            "questions": [{"question": f"{subject} 明细已删时的题？", "answer": "答", "score": 10}],
        })
        assert res.status_code == 200, res.text
        rows = (await client.get("/api/v1/hr/question-bank", params={"keyword": subject})).json()["data"]
        assert {row["plan_item_id"] for row in rows} == {str(item.id), None}

    async def test_sop_record_binding_and_triple_dedup(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """SOP 登记选题里「存入题库」：题上写 sop_record_id（同编号其它登记不串题）；去重按
        （编号, 题干, 登记记录）三元组——同一题已绑在别的登记上时不算重复，当前登记照样入库；
        登记不在数据范围内时 403（与题库导入同一口径）。"""
        from app.modules.hr.models import SopTrainingRecord

        file_no = _rand("SYNC")
        rec_a = SopTrainingRecord(
            year="2026", file_name=f"同步登记{_rand()}", file_no=file_no, status="草稿",
            initiator_department="QA",
        )
        rec_b = SopTrainingRecord(
            year="2025", file_name=f"同步登记旧{_rand()}", file_no=file_no, status="草稿",
            initiator_department="QA",
        )
        db_session.add_all([rec_a, rec_b])
        await db_session.flush()
        question = f"{file_no} 存题库绑定的题？"

        # 登记范围外的用户绑不上：403（test_user 默认全量，这里用不存在的用户上下文不好造，
        # 直接验证 200 路径 + 三元组去重；403 路径在 test_question_bank 里按部门范围覆盖）
        res = await client.post(f"{_EXAM}/sync-qa-to-bank", json={
            "file_no": file_no, "subject": "SOP登记", "source": "上传",
            "sop_record_id": str(rec_a.id),
            "questions": [{"question": question, "answer": "答", "score": 10}],
        })
        assert res.status_code == 200, res.text
        assert res.json()["data"]["inserted"] == 1

        # 同一登记再同步：三元组命中，不重复入库
        again = await client.post(f"{_EXAM}/sync-qa-to-bank", json={
            "file_no": file_no, "subject": "SOP登记", "source": "上传",
            "sop_record_id": str(rec_a.id),
            "questions": [{"question": question, "answer": "答", "score": 10}],
        })
        assert again.json()["data"]["inserted"] == 0

        # 同一题绑到另一条登记：不算重复（旧二元组判重会把它当重复跳过），照入
        other = await client.post(f"{_EXAM}/sync-qa-to-bank", json={
            "file_no": file_no, "subject": "SOP登记", "source": "上传",
            "sop_record_id": str(rec_b.id),
            "questions": [{"question": question, "answer": "答", "score": 10}],
        })
        assert other.status_code == 200, other.text
        assert other.json()["data"]["inserted"] == 1

        rows = (await client.get(
            "/api/v1/hr/question-bank", params={"keyword": question},
        )).json()["data"]
        assert sorted(str(r["sop_record_id"]) for r in rows) == sorted([str(rec_a.id), str(rec_b.id)])

        # 绑定的题不漏进没绑定的检索（同编号第三条登记视角）
        rec_c = SopTrainingRecord(
            year="2024", file_name=f"同步登记三{_rand()}", file_no=file_no, status="草稿",
            initiator_department="QA",
        )
        db_session.add(rec_c)
        await db_session.flush()
        rows_c = (await client.get(
            "/api/v1/hr/question-bank",
            params={"sop_record_id": str(rec_c.id), "keyword": question},
        )).json()["data"]
        assert rows_c == [], "同编号其它登记不能按 file_no 兜底串到绑定的题"

    async def test_sop_record_binding_rejects_out_of_scope(
        self, db_session: AsyncSession, client: AsyncClient, test_user: User,
    ) -> None:
        """存题库绑定登记的数据范围（review 2nd-4 测试补充）：受限培训管理员把题同步到别的
        部门发起的登记上 403；发起部门为空的登记同样拒绝（fail-closed，与题库导入同口径）。"""
        from app.main import app
        from app.modules.hr.models import SopTrainingRecord
        from tests.modules.hr.support import use_scope

        own, other = f"同步本部{_rand()}", f"同步他部{_rand()}"
        rec_own = SopTrainingRecord(
            year="2026", file_name=f"范围登记甲{_rand()}", status="草稿",
            initiator_department=own,
        )
        rec_other = SopTrainingRecord(
            year="2026", file_name=f"范围登记乙{_rand()}", status="草稿",
            initiator_department=other,
        )
        rec_empty = SopTrainingRecord(
            year="2026", file_name=f"范围登记丙{_rand()}", status="草稿",
            initiator_department=None,
        )
        db_session.add_all([rec_own, rec_other, rec_empty])
        await db_session.flush()

        use_scope(app, test_user, frozenset({own}))
        for rec, tip in ((rec_other, "别的部门发起的登记"), (rec_empty, "发起部门为空的登记")):
            res = await client.post(f"{_EXAM}/sync-qa-to-bank", json={
                "file_no": f"SOP403-{rec.id.hex[:6]}", "subject": "范围绑定", "source": "上传",
                "sop_record_id": str(rec.id),
                "questions": [{"question": f"{tip}的同步题？", "answer": "答", "score": 10}],
            })
            assert res.status_code == 403, f"{tip}应 403：{res.text}"
        ok = await client.post(f"{_EXAM}/sync-qa-to-bank", json={
            "file_no": f"SOP403-{rec_own.id.hex[:6]}", "subject": "范围绑定", "source": "上传",
            "sop_record_id": str(rec_own.id),
            "questions": [{"question": "自己部门的同步题？", "answer": "答", "score": 10}],
        })
        assert ok.status_code == 200, ok.text
