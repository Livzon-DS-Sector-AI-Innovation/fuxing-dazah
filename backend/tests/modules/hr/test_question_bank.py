"""共享题库（/question-bank）：手工录入、检索、软删、培训记录 docx 导入。"""

from io import BytesIO
from uuid import uuid4

from docx import Document
from httpx import AsyncClient

from tests.modules.hr.conftest import _rand


async def test_add_search_and_soft_delete(client: AsyncClient) -> None:
    """添加题目 → 关键词/文件编号检索 → 软删后不可见；未知 ID 删除 404。"""
    keyword = _rand("题")
    file_no = _rand("SOP")
    question = f"{keyword}型设备的清洁规程是什么？"
    res = await client.post("/api/v1/hr/question-bank", json={
        "items": [
            {"file_no": file_no, "question": question, "answer": "按SOP执行清洁", "score": 10},
            # 无题目的行被跳过
            {"file_no": file_no, "answer": "没有题目"},
        ],
        "source": "手工录入",
    })
    assert res.status_code == 200, res.text
    assert res.json()["data"]["inserted"] == 1

    by_kw = await client.get("/api/v1/hr/question-bank", params={"keyword": keyword})
    assert by_kw.status_code == 200
    rows = by_kw.json()["data"]
    assert len(rows) == 1
    item = rows[0]
    assert item["file_no"] == file_no
    assert item["question"] == question
    assert item["answer"] == "按SOP执行清洁"
    assert by_kw.json()["meta"]["total"] == 1

    by_file = await client.get("/api/v1/hr/question-bank", params={"file_no": file_no})
    assert len(by_file.json()["data"]) == 1

    dele = await client.delete(f"/api/v1/hr/question-bank/{item['id']}")
    assert dele.status_code == 200
    after = await client.get("/api/v1/hr/question-bank", params={"keyword": keyword})
    assert after.json()["data"] == []

    assert (await client.delete(f"/api/v1/hr/question-bank/{uuid4()}")).status_code == 404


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


async def test_import_docx_extracts_questions(client: AsyncClient) -> None:
    """上传培训记录 docx：提取主题与问答题目入库；重复导入去重跳过。"""
    subject = _rand("主题")
    file_no = _rand("SOPQ")
    question = f"{subject}对应的首问检查要点有哪些？"
    content = _build_training_docx(subject, file_no, question)

    res = await client.post(
        "/api/v1/hr/question-bank/import-docx",
        files={"file": (f"{subject}.docx", content, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert res.status_code == 201, res.text
    data = res.json()["data"]
    assert data["subject"] == subject
    assert data["total"] == 2
    assert data["imported"] == 2
    assert data["skipped"] == 0

    by_kw = await client.get("/api/v1/hr/question-bank", params={"keyword": question})
    rows = by_kw.json()["data"]
    assert len(rows) >= 1
    assert rows[0]["source"] == "docx_import"
    assert rows[0]["file_no"] == file_no

    # 重复导入：同 file_no + question 全部跳过
    res2 = await client.post(
        "/api/v1/hr/question-bank/import-docx",
        files={"file": (f"{subject}.docx", content, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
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
    """上传段落式问答题库 docx：按「第X部分」设主题、考点并入答案、无编号可去重。"""
    subject = _rand("主题")
    content = _build_paragraph_bank_docx(subject)

    res = await client.post(
        "/api/v1/hr/question-bank/import-docx",
        files={"file": (f"{subject}.docx", content, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert res.status_code == 201, res.text
    data = res.json()["data"]
    assert data["total"] == 2
    assert data["imported"] == 2
    assert data["skipped"] == 0

    # 主题可检索；file_no 为空；答案含考点与要点
    by_kw = await client.get("/api/v1/hr/question-bank", params={"keyword": subject})
    assert by_kw.status_code == 200
    rows = by_kw.json()["data"]
    assert len(rows) == 2
    assert all(r["file_no"] is None for r in rows)
    assert all(r["source"] == "docx_import" for r in rows)
    assert any("【考点】" in r["answer"] for r in rows)
    first = next(r for r in rows if "商业道德" in r["question"])
    assert "《反不正当竞争法》第二条" in first["answer"]
    assert first["score"] == 10

    # 重复导入：file_no 为空也能按题干去重
    res2 = await client.post(
        "/api/v1/hr/question-bank/import-docx",
        files={"file": (f"{subject}.docx", content, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert res2.status_code == 201
    assert res2.json()["data"]["imported"] == 0
    assert res2.json()["data"]["skipped"] == 2


async def test_import_docx_rejects_bad_inputs(client: AsyncClient) -> None:
    """非 .docx 文件 → 400；无问答表的 docx → 400。"""
    res = await client.post(
        "/api/v1/hr/question-bank/import-docx",
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert res.status_code == 400
    assert ".docx" in res.json()["message"]

    doc = Document()  # 空文档：没有问答记录表
    buf = BytesIO()
    doc.save(buf)
    empty = await client.post(
        "/api/v1/hr/question-bank/import-docx",
        files={"file": ("empty.docx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert empty.status_code == 400
    assert "未从文档中提取到问答题目" in empty.json()["message"]


async def test_counts_by_file_nos(client: AsyncClient) -> None:
    """批量计数：无题编号返回 0 不跳过；软删的不计；重复编号去重。"""
    file_no = _rand("SOP")
    other = _rand("SOP")
    await client.post("/api/v1/hr/question-bank", json={
        "items": [
            {"file_no": file_no, "question": f"{file_no} 清洁浓度?", "answer": "0.5%", "score": 10},
            {"file_no": file_no, "question": f"{file_no} 清洁温度?", "answer": "室温", "score": 10},
        ],
    })
    assert (await client.get("/api/v1/hr/question-bank", params={"file_no": file_no})).json()["meta"]["total"] == 2

    res = await client.get("/api/v1/hr/question-bank/counts", params={"file_nos": f"{file_no},{other},{file_no}"})
    assert res.status_code == 200, res.text
    counts = res.json()["data"]["counts"]
    assert counts[file_no] == 2
    assert counts[other] == 0  # 无题编号也在结果里，便于前端展示「尚无题」

    # 软删后不计入
    rows = (await client.get("/api/v1/hr/question-bank", params={"file_no": file_no})).json()["data"]
    await client.delete(f"/api/v1/hr/question-bank/{rows[0]['id']}")
    counts_after = (await client.get(
        "/api/v1/hr/question-bank/counts", params={"file_nos": file_no},
    )).json()["data"]["counts"]
    assert counts_after[file_no] == 1

    # 空参数 → 空结果
    empty = await client.get("/api/v1/hr/question-bank/counts")
    assert empty.status_code == 200
    assert empty.json()["data"]["counts"] == {}
