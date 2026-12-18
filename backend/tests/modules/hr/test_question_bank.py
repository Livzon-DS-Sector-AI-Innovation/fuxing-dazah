"""共享题库（/question-bank）：手工录入、检索、软删、题库 docx 导入（解析预览 → 完善基础信息 → 入库）、
主题选项（厂级 / 年度培训计划的培训内容）、培训时带出关联题库。"""

from io import BytesIO
from uuid import uuid4

import pytest
from docx import Document
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import (
    AnnualTrainingPlan,
    AnnualTrainingPlanItem,
    SopTrainingRecord,
)
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.test_factory_training import _add_plan_item
from tests.modules.hr.test_user_department_access_scopes import (
    _as_department_scoped_user,
)

_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_BASE = "/api/v1/hr/question-bank"


async def test_add_search_and_soft_delete(client: AsyncClient) -> None:
    """添加题目 → 关键词/文件编号检索 → 软删后不可见；未知 ID 删除 404。"""
    keyword = _rand("题")
    file_no = _rand("SOP")
    question = f"{keyword}型设备的清洁规程是什么？"
    res = await client.post(_BASE, json={
        "items": [
            {"file_no": file_no, "question": question, "answer": "按SOP执行清洁"},
            # 无题目的行被跳过
            {"file_no": file_no, "answer": "没有题目"},
        ],
        "source": "手工录入",
    })
    assert res.status_code == 200, res.text
    assert res.json()["data"]["inserted"] == 1

    by_kw = await client.get(_BASE, params={"keyword": keyword})
    assert by_kw.status_code == 200
    rows = by_kw.json()["data"]
    assert len(rows) == 1
    item = rows[0]
    assert item["file_no"] == file_no
    assert item["question"] == question
    assert item["answer"] == "按SOP执行清洁"
    assert by_kw.json()["meta"]["total"] == 1

    by_file = await client.get(_BASE, params={"file_no": file_no})
    assert len(by_file.json()["data"]) == 1

    dele = await client.delete(f"{_BASE}/{item['id']}")
    assert dele.status_code == 200
    after = await client.get(_BASE, params={"keyword": keyword})
    assert after.json()["data"] == []

    assert (await client.delete(f"{_BASE}/{uuid4()}")).status_code == 404


async def test_manual_add_stores_topic_and_plan_link(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    """手工添加也是题库的基础信息：没关联计划时主题照填的存；关联了计划明细，主题以计划的培训内容为准。"""
    _, item = await _add_plan_item(db_session, content_and_textbook=f"厂级计划主题{_rand()}")
    question_linked = f"关联计划的手工题{_rand()}"
    question_free = f"没关联计划的手工题{_rand()}"

    res = await client.post(_BASE, json={
        "items": [{"question": question_linked, "answer": "答", "subject": "随手填的主题"}],
        "plan_item_id": str(item.id),
    })
    assert res.status_code == 200, res.text
    res = await client.post(_BASE, json={
        "items": [{"question": question_free, "answer": "答", "subject": "手输的主题"}],
    })
    assert res.status_code == 200, res.text

    rows = {
        r["question"]: r
        for r in (await client.get(_BASE, params={"keyword": "手工题"})).json()["data"]
    }
    assert rows[question_linked]["subject"] == item.content_and_textbook
    assert rows[question_linked]["plan_item_id"] == str(item.id)
    assert rows[question_free]["subject"] == "手输的主题"
    assert rows[question_free]["plan_item_id"] is None

    # 关联的计划明细不存在：400，不静默存成没关联
    bad = await client.post(_BASE, json={
        "items": [{"question": f"不该入库{_rand()}"}], "plan_item_id": str(uuid4()),
    })
    assert bad.status_code == 400
    assert "关联的培训计划不存在" in bad.json()["message"]


async def test_missing_answer_and_long_number_follow_real_table_constraints(client: AsyncClient) -> None:
    """不填答案的手工题、没写答案要点的导入题都能入库；超长编号截到 64 位。

    库里 hr.question_bank 的 answer 是 NOT NULL、file_no 是 varchar(64)（与 ORM 模型有出入）：
    直接存 NULL / 超长值会 500（12-16 走查时手工添加不填答案就报了）。
    score 列已随 0649ee423da7 删除：分值在选题时赋，题库不带分值。
    """
    question = f"不填答案的手工题{_rand()}"
    long_no = _rand("SOP") * 6  # 远超 64 位
    res = await client.post(_BASE, json={
        "items": [{"question": question, "file_no": long_no}],
    })
    assert res.status_code == 200, res.text
    rows = (await client.get(_BASE, params={"keyword": "不填答案的手工题"})).json()["data"]
    assert len(rows) == 1
    assert rows[0]["answer"] == ""
    assert "score" not in rows[0]
    assert rows[0]["file_no"] == long_no[:64]

    # 段落式题库里没写答案要点的题：解析出的 answer 是 None，入库存空串
    doc = Document()
    doc.add_paragraph("没有答案要点的题库")
    doc.add_paragraph(f"1．问：{f'没写答案的导入题{_rand()}'}？")
    doc.add_paragraph("附：现场问答记录表")
    buf = BytesIO()
    doc.save(buf)
    res = await _import(client, buf.getvalue(), "no-answer.docx", subject="没有答案要点的主题")
    assert res.status_code == 201, res.text
    assert res.json()["data"]["imported"] == 1
    rows = (await client.get(_BASE, params={"keyword": "没写答案的导入题"})).json()["data"]
    assert [r["answer"] for r in rows] == [""]


def _build_training_docx(subject: str, file_no: str, question: str) -> bytes:
    """构造带「培训内容」表 + 问答记录表的培训记录 docx。"""
    doc = Document()

    info = doc.add_table(rows=1, cols=2)
    info.rows[0].cells[0].text = "培训内容"
    info.rows[0].cells[1].text = f"Training content {subject}"

    qa = doc.add_table(rows=4, cols=5)
    qa.rows[0].cells[0].text = "文件编号"
    qa.rows[0].cells[1].text = "考题"
    qa.rows[0].cells[2].text = "答案"
    qa.rows[1].cells[0].text = "1"
    qa.rows[1].cells[1].text = file_no
    qa.rows[1].cells[2].text = question
    qa.rows[1].cells[3].text = "按SOP执行"
    qa.rows[1].cells[4].text = "10"
    qa.rows[2].cells[0].text = "2"
    qa.rows[2].cells[1].text = file_no
    qa.rows[2].cells[2].text = f"{question}（追问）"
    qa.rows[2].cells[3].text = "复述一遍"
    qa.rows[2].cells[4].text = "10"
    qa.rows[3].cells[0].text = "姓名"  # 数据区结束行

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


async def _import(client: AsyncClient, content: bytes, filename: str, **fields: str) -> Response:
    """带基础信息上传题库文档（multipart：file + subject / file_no / plan_item_id）。"""
    return await client.post(
        f"{_BASE}/import-docx",
        files={"file": (filename, content, _DOCX_MIME)},
        data=fields,
    )


async def test_import_docx_extracts_questions(client: AsyncClient) -> None:
    """上传培训记录 docx：基础信息完善后入库，重复导入去重跳过。"""
    subject = _rand("主题")
    file_no = _rand("SOPQ")
    question = f"{subject}对应的首问检查要点有哪些？"
    content = _build_training_docx(subject, file_no, question)

    res = await _import(client, content, f"{subject}.docx", subject=subject, file_no=file_no)
    assert res.status_code == 201, res.text
    data = res.json()["data"]
    assert data["subject"] == subject
    assert data["total"] == 2
    assert data["imported"] == 2
    assert data["skipped"] == 0
    assert data["plan_item_id"] is None

    by_kw = await client.get(_BASE, params={"keyword": question})
    rows = by_kw.json()["data"]
    assert len(rows) >= 1
    assert rows[0]["source"] == "docx_import"
    assert rows[0]["file_no"] == file_no
    # 这份题库的主题写在每一道题上
    assert all(r["subject"] == subject for r in rows)

    # 重复导入：同 file_no + question 全部跳过
    res2 = await _import(client, content, f"{subject}.docx", subject=subject, file_no=file_no)
    assert res2.status_code == 201
    assert res2.json()["data"]["imported"] == 0
    assert res2.json()["data"]["skipped"] == 2


def _build_paragraph_bank_docx(subject: str) -> bytes:
    """构造段落式问答题库 docx：第X部分 + N．问：/考点/答（要点）/要点，附记录表。"""
    doc = Document()
    doc.add_paragraph(f"{subject} 培训现场口头问答题库")
    doc.add_paragraph("使用说明")
    doc.add_paragraph("1. 本题库共 2 题，供培训现场口头问答使用。")
    doc.add_paragraph(f"第一部分　{subject}（2 题）")
    doc.add_paragraph("1．问：法律上是怎么要求企业遵守商业道德的？")
    doc.add_paragraph("考点：商业道德的法律依据")
    doc.add_paragraph("答（要点）：")
    doc.add_paragraph("· 《反不正当竞争法》第二条")
    doc.add_paragraph("· 商业道德是道德的法律化")
    doc.add_paragraph("2．问：什么是商业贿赂？")
    doc.add_paragraph("考点：商业贿赂定义")
    doc.add_paragraph("答（要点）：")
    doc.add_paragraph("· 为谋取交易机会给予不当利益")
    doc.add_paragraph("附：现场问答记录表")
    record = doc.add_table(rows=2, cols=3)  # 记录表无考题/答案表头，不应被解析
    record.rows[0].cells[0].text = "姓名"
    record.rows[0].cells[1].text = "抽答题号"
    record.rows[0].cells[2].text = "回答情况"

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


async def test_import_docx_paragraph_bank(client: AsyncClient) -> None:
    """上传段落式问答题库 docx：考点并入答案、无编号可去重；整份题库的主题是上传者完善的那个。"""
    subject = _rand("主题")
    content = _build_paragraph_bank_docx(subject)
    topic = f"上传者选的主题{_rand()}"

    res = await _import(client, content, f"{subject}.docx", subject=topic)
    assert res.status_code == 201, res.text
    data = res.json()["data"]
    assert data["total"] == 2
    assert data["imported"] == 2
    assert data["skipped"] == 0

    # file_no 为空；答案含考点与要点；主题统一是上传者完善的（不再是文档里「第X部分」的标题）
    by_kw = await client.get(_BASE, params={"keyword": topic})
    assert by_kw.status_code == 200
    rows = by_kw.json()["data"]
    assert len(rows) == 2
    assert all(r["file_no"] is None for r in rows)
    assert all(r["source"] == "docx_import" for r in rows)
    assert all(r["subject"] == topic for r in rows)
    assert any("【考点】" in r["answer"] for r in rows)
    first = next(r for r in rows if "商业道德" in r["question"])
    assert "《反不正当竞争法》第二条" in first["answer"]

    # 重复导入：file_no 为空也能按题干去重
    res2 = await _import(client, content, f"{subject}.docx", subject=topic)
    assert res2.status_code == 201
    assert res2.json()["data"]["imported"] == 0
    assert res2.json()["data"]["skipped"] == 2


async def test_import_docx_rejects_bad_inputs(client: AsyncClient) -> None:
    """非 .docx 文件 → 400；无问答表的 docx → 400；没完善主题 → 400 且不入库。"""
    res = await _import(client, b"hello", "notes.txt", subject="有主题也没用")
    assert res.status_code == 400
    assert ".docx" in res.json()["message"]

    doc = Document()  # 空文档：没有问答记录表
    buf = BytesIO()
    doc.save(buf)
    empty = await _import(client, buf.getvalue(), "empty.docx", subject="有主题")
    assert empty.status_code == 400
    assert "未从文档中提取到问答题目" in empty.json()["message"]

    file_no = _rand("SOP")
    question = f"没填主题不该入库的题{_rand()}"
    content = _build_training_docx(_rand("主题"), file_no, question)
    no_subject = await _import(client, content, "no-subject.docx", file_no=file_no)
    assert no_subject.status_code == 400
    assert "请完善题库主题" in no_subject.json()["message"]
    assert (await client.get(_BASE, params={"keyword": question})).json()["data"] == []


async def test_parse_preview_does_not_write(client: AsyncClient) -> None:
    """解析预览只返回题目和文档里认到的主题 / 编号，不入库；各题编号不一致时不预填 SOP号。"""
    subject = _rand("主题")
    file_no_a, file_no_b = _rand("SOPA"), _rand("SOPB")
    question = f"{subject}的首问{_rand()}"
    content = _build_training_docx(subject, file_no_a, question)

    res = await client.post(f"{_BASE}/parse", files={"file": ("预览.docx", content, _DOCX_MIME)})
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["subject"] == subject
    assert data["file_no"] == file_no_a  # 两题同一个编号：拿它预填 SOP号
    assert data["total"] == 2
    assert data["questions"][0]["question"] == question
    # 只解析不入库
    assert (await client.get(_BASE, params={"keyword": question})).json()["data"] == []

    # 一张培训记录表里两个编号：没有「共用的编号」，不预填
    doc = Document()
    info = doc.add_table(rows=1, cols=2)
    info.rows[0].cells[0].text = "培训内容"
    info.rows[0].cells[1].text = subject
    qa = doc.add_table(rows=4, cols=5)
    qa.rows[0].cells[0].text = "文件编号"
    qa.rows[0].cells[1].text = "考题"
    qa.rows[0].cells[2].text = "答案"
    for row, number, text in zip(qa.rows[1:3], (file_no_a, file_no_b), ("甲问题", "乙问题"), strict=True):
        row.cells[0].text = "1"
        row.cells[1].text = number
        row.cells[2].text = text
        row.cells[3].text = "答案"
        row.cells[4].text = "10"
    qa.rows[3].cells[0].text = "姓名"
    buf = BytesIO()
    doc.save(buf)
    mixed = await client.post(f"{_BASE}/parse", files={"file": ("两个编号.docx", buf.getvalue(), _DOCX_MIME)})
    assert mixed.status_code == 200, mixed.text
    assert mixed.json()["data"]["file_no"] is None
    assert mixed.json()["data"]["total"] == 2

    bad = await client.post(f"{_BASE}/parse", files={"file": ("notes.txt", b"hi", "text/plain")})
    assert bad.status_code == 400


async def test_import_sop_number_filled_or_kept(client: AsyncClient) -> None:
    """SOP号填了写进这份题库的每一道题；没填保留文档里各题自带的文件编号。"""
    subject = _rand("主题")
    row_file_no = _rand("SOP")
    question_kept = f"保留文档编号的题{_rand()}"
    content_kept = _build_training_docx(subject, row_file_no, question_kept)
    res = await _import(client, content_kept, "kept.docx", subject=subject)
    assert res.status_code == 201, res.text
    assert res.json()["data"]["file_no"] is None
    rows = (await client.get(_BASE, params={"keyword": question_kept})).json()["data"]
    assert {r["file_no"] for r in rows} == {row_file_no}

    typed_no = _rand("SOPT")
    question_typed = f"用填的SOP号的题{_rand()}"
    content_typed = _build_training_docx(subject, _rand("SOP"), question_typed)
    res = await _import(client, content_typed, "typed.docx", subject=subject, file_no=typed_no)
    assert res.status_code == 201, res.text
    assert res.json()["data"]["file_no"] == typed_no
    rows = (await client.get(_BASE, params={"file_no": typed_no})).json()["data"]
    assert {r["file_no"] for r in rows} == {typed_no}
    assert {r["subject"] for r in rows} == {subject}


async def _add_department_plan_item(
    db_session: AsyncSession, content: str,
) -> tuple[AnnualTrainingPlanItem, str]:
    """建一份部门年度计划和一条明细（不是厂级那份），返回 (明细, 部门名)。"""
    department = f"质检部{_rand()}"
    plan = AnnualTrainingPlan(year=2026, department=department, status="已确认")
    db_session.add(plan)
    await db_session.flush()
    item = AnnualTrainingPlanItem(plan_id=str(plan.id), month="2026-11", content_and_textbook=content)
    db_session.add(item)
    await db_session.flush()
    return item, department


async def test_plan_topics_list_factory_and_annual(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    """主题的可选项 = 年度培训计划的培训内容：「厂级」那份标成厂级培训计划，其余标成年度培训计划。"""
    marker = _rand("计划主题")
    _, factory_item = await _add_plan_item(db_session, content_and_textbook=f"{marker}厂级")
    annual_item, department = await _add_department_plan_item(db_session, f"{marker}部门")

    res = await client.get(f"{_BASE}/plan-topics", params={"keyword": marker})
    assert res.status_code == 200, res.text
    topics = {t["id"]: t for t in res.json()["data"]}
    factory_topic = topics[str(factory_item.id)]
    assert factory_topic["plan_kind"] == "factory"
    assert factory_topic["subject"] == factory_item.content_and_textbook
    assert factory_topic["department"] == "厂级"
    assert factory_topic["year"] == 2026
    annual_topic = topics[str(annual_item.id)]
    assert annual_topic["plan_kind"] == "annual"
    assert annual_topic["department"] == department
    assert annual_topic["subject"] == f"{marker}部门"
    # 关键词不匹配的计划明细不返回
    assert len(topics) == 2


async def test_import_links_plan_and_training_brings_out_bank(
    db_session: AsyncSession, client: AsyncClient
) -> None:
    """主题从厂级培训计划里选 → 题库记上那条计划明细；培训时按计划带出，主题后来改过也带得出。

    没关联计划、但主题和这场培训一致的题库也带出（存量题库、其它年份 / 部门计划的同主题）；
    主题和计划都对不上的不带出。
    """
    _, item = await _add_plan_item(db_session, content_and_textbook=f"厂级计划主题{_rand()}")
    plan_subject = item.content_and_textbook
    linked_question = f"关联计划的题库题{_rand()}"
    content = _build_training_docx("文档里的主题", "SOP-LINK-1", linked_question)
    res = await _import(
        client, content, "linked.docx", subject="随手填的主题", file_no="SOP-LINK-1",
        plan_item_id=str(item.id),
    )
    assert res.status_code == 201, res.text
    data = res.json()["data"]
    # 关联了计划：主题以计划的培训内容为准，不采用手填的
    assert data["subject"] == plan_subject
    assert data["plan_item_id"] == str(item.id)
    rows = (await client.get(_BASE, params={"keyword": linked_question})).json()["data"]
    assert {r["subject"] for r in rows} == {plan_subject}
    assert {r["plan_item_id"] for r in rows} == {str(item.id)}

    # 同主题、没关联计划；以及不相干的题
    same_topic_question = f"同主题没关联的题{_rand()}"
    other_question = f"不相干的题{_rand()}"
    await client.post(_BASE, json={"items": [
        {"question": same_topic_question, "answer": "答", "subject": plan_subject},
        {"question": other_question, "answer": "答", "subject": "别的培训主题"},
    ]})

    # 培训时带出：这场培训的主题已经改过，靠计划明细关联照样带出（同主题的对不上改过的主题，不在内）
    res = await client.get(f"{_BASE}/linked", params={
        "plan_item_id": str(item.id), "subject": "发起执行时改过的主题",
    })
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    texts = [q["question"] for q in data["questions"]]
    assert set(texts) == {linked_question, f"{linked_question}（追问）"}
    assert data["total"] == 2
    assert data["banks"] == [{"subject": plan_subject, "file_no": "SOP-LINK-1", "question_count": 2}]

    # 主题没改过（还是计划里的培训内容）：计划关联的 + 同主题没关联的都带出，不相干的不在
    data = (await client.get(f"{_BASE}/linked", params={
        "plan_item_id": str(item.id), "subject": plan_subject,
    })).json()["data"]
    texts = [q["question"] for q in data["questions"]]
    assert linked_question in texts
    assert same_topic_question in texts
    assert not any(t.startswith("不相干的题") for t in texts)
    assert data["total"] == len(texts) == 3
    # 按题库（主题 + SOP号）分组计数
    banks = {(b["subject"], b["file_no"]): b["question_count"] for b in data["banks"]}
    assert banks == {(plan_subject, "SOP-LINK-1"): 2, (plan_subject, None): 1}

    # 只按主题带出（通知页只有主题）；两个条件都没有返回空
    only_subject = (await client.get(f"{_BASE}/linked", params={"subject": plan_subject})).json()["data"]
    assert len(only_subject["questions"]) == 3
    assert (await client.get(f"{_BASE}/linked")).json()["data"] == {
        "questions": [], "banks": [], "total": 0,
    }

    # 检索支持按主题 / 关联计划精确筛
    by_plan = (await client.get(_BASE, params={"plan_item_id": str(item.id)})).json()
    assert by_plan["meta"]["total"] == 2
    by_subject = (await client.get(_BASE, params={"subject": plan_subject})).json()
    assert by_subject["meta"]["total"] == 3

    # 关联的计划明细不存在 / 已删：400，不静默存成没关联
    bad = await _import(client, content, "bad.docx", subject="主题", plan_item_id=str(uuid4()))
    assert bad.status_code == 400
    assert "关联的培训计划不存在" in bad.json()["message"]


async def test_counts_by_file_nos(client: AsyncClient) -> None:
    """批量计数：无题编号返回 0 不跳过；软删的不计；重复编号去重。"""
    file_no = _rand("SOP")
    other = _rand("SOP")
    await client.post(_BASE, json={
        "items": [
            {"file_no": file_no, "question": f"{file_no} 清洁浓度?", "answer": "0.5%"},
            {"file_no": file_no, "question": f"{file_no} 清洁温度?", "answer": "室温"},
        ],
    })
    assert (await client.get(_BASE, params={"file_no": file_no})).json()["meta"]["total"] == 2

    res = await client.get(f"{_BASE}/counts", params={"file_nos": f"{file_no},{other},{file_no}"})
    assert res.status_code == 200, res.text
    counts = res.json()["data"]["counts"]
    assert counts[file_no] == 2
    assert counts[other] == 0  # 无题编号也在结果里，便于前端展示「尚无题」

    # 软删后不计入
    rows = (await client.get(_BASE, params={"file_no": file_no})).json()["data"]
    await client.delete(f"{_BASE}/{rows[0]['id']}")
    counts_after = (await client.get(
        f"{_BASE}/counts", params={"file_nos": file_no},
    )).json()["data"]["counts"]
    assert counts_after[file_no] == 1

    # 空参数 → 空结果
    empty = await client.get(f"{_BASE}/counts")
    assert empty.status_code == 200
    assert empty.json()["data"]["counts"] == {}


# ─── PR #77 评审修复的回归 ───


async def test_import_truncates_overlong_sop_number_to_column_width(client: AsyncClient) -> None:
    """导入时手填 / 预检带出的超长 SOP号按库里 file_no 的列宽截断，不再 500。

    业务场景：解析预览会把文档里认出的编号回填到 SOP号 输入框，上传者也可以手填。手工添加一直按
    file_no 的列宽（64，部分环境手工建表时的宽度）截断，导入这条路却按 128 截——65~128 位的编号
    在这些环境插入时撞列宽报 500。
    """
    subject = _rand("主题")
    question = f"超长编号的导入题{_rand()}"
    long_no = _rand("SOP") * 8  # 远超 64 位
    content = _build_training_docx(subject, _rand("SOP"), question)

    res = await _import(client, content, "long.docx", subject=subject, file_no=long_no)

    assert res.status_code == 201, res.text
    assert res.json()["data"]["file_no"] == long_no[:64]
    rows = (await client.get(_BASE, params={"keyword": question})).json()["data"]
    assert {r["file_no"] for r in rows} == {long_no[:64]}


@pytest.mark.asyncio
async def test_linking_plan_item_outside_visible_scope_is_rejected(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """受限用户关联不到自己看不见的计划明细：手工添加、导入都 403，题不入库；厂级计划照常能关联。

    业务场景：主题下拉只列得出这个人看得见的计划（厂级 / 自己上传 / 授权部门的存量计划），
    但接口此前只按 ID 查存在——换成别的部门的计划明细 ID 照样收下，导入接口还把那条明细的
    培训内容当主题回出来，等于能探到别的部门的计划。
    """

    other_item, _other_dept = await _add_department_plan_item(db_session, f"别部门的计划{_rand()}")
    _, factory_item = await _add_plan_item(db_session, content_and_textbook=f"厂级可见计划{_rand()}")
    test_user.department = _rand("本部门")
    await db_session.flush()
    question = f"越权关联的题{_rand()}"
    docx = _build_training_docx("越权主题", _rand("SOP"), question)

    with _as_department_scoped_user(test_user):
        res = await client.post(_BASE, json={
            "items": [{"question": question, "answer": "答"}],
            "plan_item_id": str(other_item.id),
        })
        assert res.status_code == 403, res.text
        assert "不在你的可见范围内" in res.json()["message"]

        res = await _import(
            client, docx, "other.docx", subject="越权主题", plan_item_id=str(other_item.id),
        )
        assert res.status_code == 403, res.text

        # 厂级计划对解析得出部门的培训管理员可见：照常关联，主题以计划的培训内容为准
        res = await client.post(_BASE, json={
            "items": [{"question": f"{question}厂级", "answer": "答"}],
            "plan_item_id": str(factory_item.id),
        })
        assert res.status_code == 200, res.text

    assert (await client.get(_BASE, params={"keyword": question})).json()["data"][0][
        "plan_item_id"
    ] == str(factory_item.id)

@pytest.mark.asyncio
async def test_search_scope_filter_and_plan_kind(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """归属板块（12-17）：scope 筛选按 归属（SOP培训=有编号 / 厂级计划=「厂级」计划的明细 /
    年度计划=其余计划明细 / 其它=两者都空）过滤，行上带出 plan_kind。"""
    sop_no = _rand("SCOP")
    sop_question = f"SOP板块题{_rand()}"
    await client.post(_BASE, json={
        "items": [{"question": sop_question, "answer": "答", "file_no": sop_no, "subject": "SOP主题"}],
    })
    _, factory_item = await _add_plan_item(db_session, content_and_textbook=f"厂级选题主题{_rand()}")
    factory_question = f"厂级板块题{_rand()}"
    await client.post(_BASE, json={
        "items": [{"question": factory_question, "answer": "答"}],
        "plan_item_id": str(factory_item.id),
    })
    annual_item, _annual_dept = await _add_department_plan_item(db_session, f"年度选题主题{_rand()}")
    annual_question = f"年度板块题{_rand()}"
    await client.post(_BASE, json={
        "items": [{"question": annual_question, "answer": "答"}],
        "plan_item_id": str(annual_item.id),
    })
    other_question = f"手输主题题{_rand()}"
    await client.post(_BASE, json={
        "items": [{"question": other_question, "answer": "答", "subject": "手输主题"}],
    })

    async def scope_questions(scope: str) -> list[str]:
        res = await client.get(_BASE, params={"scope": scope, "page_size": 200})
        assert res.status_code == 200, res.text
        return [row["question"] for row in res.json()["data"]]

    sop_rows = await scope_questions("sop")
    assert sop_question in sop_rows and factory_question not in sop_rows and annual_question not in sop_rows and other_question not in sop_rows
    factory_rows = await scope_questions("factory")
    assert factory_question in factory_rows and sop_question not in factory_rows and annual_question not in factory_rows
    annual_rows = await scope_questions("annual")
    assert annual_question in annual_rows and factory_question not in annual_rows and sop_question not in annual_rows
    other_rows = await scope_questions("other")
    assert other_question in other_rows and sop_question not in other_rows and factory_question not in other_rows

    # 行上带 plan_kind：厂级计划的题是 factory、年度计划的是 annual
    res = await client.get(_BASE, params={"keyword": factory_question})
    assert res.json()["data"][0]["plan_kind"] == "factory"
    res = await client.get(_BASE, params={"keyword": annual_question})
    assert res.json()["data"][0]["plan_kind"] == "annual"


# ─── SOP 培训登记表记录关联（12-18 严格绑定） ───


async def _make_sop_record(
    db_session: AsyncSession,
    *,
    year: str = "2026",
    file_no: str | None = None,
    file_name: str | None = None,
) -> SopTrainingRecord:
    """造一条没删的登记表记录（草稿就够题库关联用）。"""
    rec = SopTrainingRecord(
        year=year, file_name=file_name or f"登记文件{_rand()}", file_no=file_no, status="草稿",
    )
    db_session.add(rec)
    await db_session.flush()
    return rec


async def test_add_bound_to_sop_record_strict(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """手工添加挂登记记录：严格绑定该条登记——同文件的其他登记看不到，挂了其他登记的题不漏进来。"""
    file_no = _rand("SOPR")
    rec_a = await _make_sop_record(db_session, file_no=file_no)
    rec_b = await _make_sop_record(db_session, year="2025", file_no=file_no)

    bound_q = f"挂在登记A的题{_rand()}"
    legacy_q = f"没挂登记的存量题{_rand()}"
    res = await client.post(_BASE, json={
        "items": [{"question": bound_q, "file_no": file_no, "answer": "绑A的答案"}],
        "sop_record_id": str(rec_a.id),
    })
    assert res.status_code == 200, res.text
    assert res.json()["data"]["inserted"] == 1
    await client.post(_BASE, json={"items": [{"question": legacy_q, "file_no": file_no, "answer": "存量答案"}]})

    # 登记 A：挂它的题 + 没挂登记的存量题都看得到
    rows_a = (await client.get(_BASE, params={"sop_record_id": str(rec_a.id)})).json()["data"]
    assert {r["question"] for r in rows_a} >= {bound_q, legacy_q}
    bound_row = next(r for r in rows_a if r["question"] == bound_q)
    assert bound_row["sop_record_id"] == str(rec_a.id)

    # 登记 B（同文件编号）：挂在 A 上的题不漏进来，只看得到存量题
    rows_b = (await client.get(_BASE, params={"sop_record_id": str(rec_b.id)})).json()["data"]
    assert bound_q not in [r["question"] for r in rows_b]
    assert legacy_q in [r["question"] for r in rows_b]

    # 板块筛选：挂了记录的题也算 SOP培训
    rows_sop = (await client.get(_BASE, params={"scope": "sop", "keyword": bound_q})).json()["data"]
    assert [r["question"] for r in rows_sop] == [bound_q]

    # 关联的登记记录不存在：400
    bad = await client.post(_BASE, json={
        "items": [{"question": "挂不存在的登记"}], "sop_record_id": str(uuid4()),
    })
    assert bad.status_code == 400, bad.text


async def test_search_with_file_no_and_record_id_uses_binding_for_bound_rows(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """检索同时带 file_no + sop_record_id 的分支（review 2nd-4 测试补充）：绑定题的归属看
    记录不看编号——题上存的是拼接编号、跟 file_no 对不上也要出来；file_no 只筛未绑定的
    存量题；挂在别的登记上的题即使编号匹配也不进来。"""
    file_no = _rand("SOPX")
    rec_a = await _make_sop_record(db_session, file_no=file_no)
    rec_b = await _make_sop_record(db_session, year="2025", file_no=file_no)

    # 绑定题存一个和 file_no 完全对不上的拼接编号（合并登记的口径）
    bound_q = f"组合检索的绑定题{_rand()}"
    await client.post(_BASE, json={
        "items": [{"question": bound_q, "file_no": f"{file_no}拼接", "answer": "答"}],
        "sop_record_id": str(rec_a.id),
    })
    # 挂在别的登记上、编号匹配的题：不进 A 的组合检索
    other_bound_q = f"挂在B的组合检索题{_rand()}"
    await client.post(_BASE, json={
        "items": [{"question": other_bound_q, "file_no": file_no, "answer": "答"}],
        "sop_record_id": str(rec_b.id),
    })
    # 编号不匹配的存量题：file_no 筛掉
    await client.post(_BASE, json={"items": [{"question": f"编号不符的存量题{_rand()}", "file_no": f"别的{_rand()}", "answer": "答"}]})
    # 编号匹配的存量题：照常带出
    matched_q = f"编号匹配的存量题{_rand()}"
    await client.post(_BASE, json={"items": [{"question": matched_q, "file_no": file_no, "answer": "答"}]})

    rows = (await client.get(_BASE, params={
        "file_no": file_no, "sop_record_id": str(rec_a.id),
    })).json()["data"]
    questions = {r["question"] for r in rows}
    assert bound_q in questions, "绑定题按记录归属，编号对不上也要出来"
    assert matched_q in questions, "编号匹配的未绑定存量题照常带出"
    assert other_bound_q not in questions, "挂在别的登记上的题不能按编号漏进来"


async def test_import_docx_bound_to_sop_record(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """docx 导入挂登记记录：整份题库绑到那条登记；去重按（编号, 题干, 登记）算——别的登记再导同一份照入。"""
    subject = _rand("主题")
    file_no = _rand("SOPI")
    question = f"{subject}绑登记的导入题"
    content = _build_training_docx(subject, file_no, question)
    rec_a = await _make_sop_record(db_session, file_no=file_no)
    rec_b = await _make_sop_record(db_session, year="2025", file_no=file_no)

    res = await _import(
        client, content, f"{subject}.docx", subject=subject, file_no=file_no, sop_record_id=str(rec_a.id),
    )
    assert res.status_code == 201, res.text
    assert res.json()["data"]["imported"] == 2
    assert res.json()["data"]["sop_record_id"] == str(rec_a.id)

    # 同一登记再导同一份：按（编号, 题干, 登记）去重全部跳过
    res2 = await _import(
        client, content, f"{subject}.docx", subject=subject, file_no=file_no, sop_record_id=str(rec_a.id),
    )
    assert res2.json()["data"]["imported"] == 0
    assert res2.json()["data"]["skipped"] == 2

    # 另一条登记导同一份：不撞 A 的去重，照入
    res3 = await _import(
        client, content, f"{subject}.docx", subject=subject, file_no=file_no, sop_record_id=str(rec_b.id),
    )
    assert res3.json()["data"]["imported"] == 2

    rows_a = (await client.get(_BASE, params={"sop_record_id": str(rec_a.id), "keyword": question})).json()["data"]
    rows_b = (await client.get(_BASE, params={"sop_record_id": str(rec_b.id), "keyword": question})).json()["data"]
    assert len(rows_a) == 2 and len(rows_b) == 2
    assert all(r["sop_record_id"] == str(rec_a.id) for r in rows_a)
    assert all(r["sop_record_id"] == str(rec_b.id) for r in rows_b)


async def test_lookup_exam_questions_strict_binding(db_session: AsyncSession) -> None:
    """出题取数：挂了登记的题只归那条登记；没挂登记的按编号兜底；同编号的其他登记不串题。"""
    from app.modules.hr.models import QuestionBank
    from app.modules.hr.service.sop_training import _lookup_exam_questions

    file_no = _rand("SOPL")
    rec_a = await _make_sop_record(db_session, file_no=file_no)
    rec_b = await _make_sop_record(db_session, year="2025", file_no=file_no)
    db_session.add_all([
        QuestionBank(
            question="绑登记A的出题", answer="答A", source="手工录入",
            file_no=file_no, subject="出题取数", sop_record_id=str(rec_a.id),
        ),
        QuestionBank(
            question="没挂登记的出题", answer="答存量", source="手工录入",
            file_no=file_no, subject="出题取数",
        ),
    ])
    await db_session.flush()

    qs_a = await _lookup_exam_questions(db_session, [file_no], [str(rec_a.id)])
    assert {q["question"] for q in qs_a} == {"绑登记A的出题", "没挂登记的出题"}
    qs_b = await _lookup_exam_questions(db_session, [file_no], [str(rec_b.id)])
    assert [q["question"] for q in qs_b] == ["没挂登记的出题"]
    # 没传登记记录：只按编号取没挂登记的题
    qs_none = await _lookup_exam_questions(db_session, [file_no])
    assert [q["question"] for q in qs_none] == ["没挂登记的出题"]
    # 编号里没有的登记绑定题不会漏进来
    qs_other = await _lookup_exam_questions(db_session, [f"{_rand('OTHER')}"], [str(rec_a.id)])
    assert [q["question"] for q in qs_other] == ["绑登记A的出题"]


async def test_qbank_counts_includes_bound_questions(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """题库计数（12-18 严格绑定口径）：绑定题按登记记录 ID 归属计数（题上存的编号对不上也不丢
    ——合并登记存过拼接编号、改过编号的题都算得出），file_no 只数没挂登记的存量题；
    只按编号数时不把别的登记绑定的题算进来。"""
    file_no = _rand("SOPC")
    rec = await _make_sop_record(db_session, file_no=file_no)
    # 绑定的题故意存一个和编号对不上的 file_no：归属看记录，不看编号
    await client.post(_BASE, json={
        "items": [{"question": f"计数绑定的题{_rand()}", "file_no": f"拼接{file_no}", "answer": "答"}],
        "sop_record_id": str(rec.id),
    })
    await client.post(_BASE, json={
        "items": [{"question": f"计数存量的题{_rand()}", "file_no": file_no, "answer": "答"}],
    })

    with_record = (await client.get(
        f"{_BASE}/counts", params={"file_nos": file_no, "record_ids": str(rec.id)},
    )).json()["data"]["counts"]
    assert with_record[file_no] == 1, "file_no 只数未绑定的存量题"
    assert with_record[str(rec.id)] == 1, "绑定题按记录 ID 计数，编号对不上也不丢"
    without_record = (await client.get(
        f"{_BASE}/counts", params={"file_nos": file_no},
    )).json()["data"]["counts"]
    assert without_record[file_no] == 1
    assert str(rec.id) not in without_record


async def test_linked_bank_excludes_other_records_bound_questions(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """关联题库（培训时自动带出）：带登记上下文时只出该登记绑定的题 + 未绑定的兜底题——
    同编号两条登记（跨年重新登记）互不串题（12-18 修复：以前 A 绑的题会出现在 B 的
    「关联题库」页签里，能被「全部加入已选」带进 B 的题目快照）。"""
    file_no = _rand("SOPLK")
    subject = f"关联主题{_rand()}"
    rec_a = await _make_sop_record(db_session, file_no=file_no, file_name=subject)
    rec_b = await _make_sop_record(db_session, year="2025", file_no=file_no, file_name=subject)
    bound_q = f"绑登记A的关联题{_rand()}"
    legacy_q = f"未绑定的兜底题{_rand()}"
    # bound_q 带主题入库（review 2nd-4 补强）：不带主题时按主题过滤的旧实现也能把它滤掉、
    # 负向断言假通过——带上主题后这道题「本该」出现在 B 里，全靠 record 绑定把它拦住
    await client.post(_BASE, json={
        "items": [{"question": bound_q, "file_no": file_no, "answer": "答", "subject": subject}],
        "sop_record_id": str(rec_a.id),
    })
    await client.post(_BASE, json={
        "items": [{"question": legacy_q, "file_no": file_no, "answer": "答", "subject": subject}],
    })

    linked_b = (await client.get(
        f"{_BASE}/linked",
        params={"subject": subject, "sop_record_id": str(rec_b.id)},
    )).json()["data"]
    questions_b = {q["question"] for q in linked_b["questions"]}
    assert bound_q not in questions_b, "登记 B 的关联题库不能出现 A 绑定的题"
    assert legacy_q in questions_b, "未绑定的兜底题照常带出"

    linked_a = (await client.get(
        f"{_BASE}/linked",
        params={"subject": subject, "sop_record_id": str(rec_a.id)},
    )).json()["data"]
    questions_a = {q["question"] for q in linked_a["questions"]}
    assert {bound_q, legacy_q} <= questions_a


async def test_add_question_rejects_record_out_of_scope(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """题库绑定登记的数据范围校验：受限培训管理员不能把题绑到别的部门发起的登记上（403）；
    发起部门为空的记录对受限用户同样拒绝（fail-closed），全量范围不受影响。"""
    from app.main import app
    from tests.modules.hr.support import use_scope

    own, other = f"题库绑定本部{_rand()}", f"题库绑定他部{_rand()}"
    own_rec = await _make_sop_record(db_session, file_no=_rand("SOPOW"))
    own_rec.initiator_department = own
    other_rec = await _make_sop_record(db_session, file_no=_rand("SOPOX"))
    other_rec.initiator_department = other
    empty_rec = await _make_sop_record(db_session, file_no=_rand("SOPEN"))
    await db_session.flush()

    use_scope(app, test_user, frozenset({own}))
    res_other = await client.post(_BASE, json={
        "items": [{"question": "绑别人的登记"}], "sop_record_id": str(other_rec.id),
    })
    assert res_other.status_code == 403, res_other.text
    res_empty = await client.post(_BASE, json={
        "items": [{"question": "绑无部门的登记"}], "sop_record_id": str(empty_rec.id),
    })
    assert res_empty.status_code == 403, res_empty.text
    res_own = await client.post(_BASE, json={
        "items": [{"question": f"绑自己部门的登记{_rand()}"}], "sop_record_id": str(own_rec.id),
    })
    assert res_own.status_code == 200, res_own.text
