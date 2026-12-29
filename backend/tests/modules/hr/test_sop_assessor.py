"""SOP 登记表「考核人」测试（2026-12-29）

口径（用户拍板）：考核方式=问答时可设置考核人，默认发起部门一级培训师、登记人可改；
问答考核材料里——签到表上以普通签到行出现（姓名+部门，不带任何「考核人」标注），
问答实操记录表上不出现（考核人不被自己考核：参训名单里的考核人从受训人/得分行剔除）。
"""

import io
import json
import zipfile

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import SopTrainingRecord


def _docx_text(content: bytes) -> str:
    """抽取 docx 全文（段落 + 表格单元格），断言材料内容用。"""
    from docx import Document

    doc = Document(io.BytesIO(content))
    parts = [p.text for p in doc.paragraphs]
    for t in doc.tables:
        for row in t.rows:
            for cell in row.cells:
                parts.extend(p.text for p in cell.paragraphs)
    return "\n".join(parts)


def _docx_text_from_zip(zip_content: bytes, member: str) -> str:
    """从材料 zip 里取指定 docx 的全文（断言包内材料内容用）。"""
    with zipfile.ZipFile(io.BytesIO(zip_content)) as zf:
        return _docx_text(zf.read(member))


async def _make_qa_record(
    db_session: AsyncSession, *, assessor: str | None, assessment: str = "问答",
) -> SopTrainingRecord:
    """造一条可直接生成全套材料的问答登记记录（涉及部门乙部门、发起部门 QA）。"""
    r = SopTrainingRecord(
        # 文件名不能含「考核人」三字：它会流进签到表「培训内容」格，
        # 与「签到表全文不出现『考核人』标注」的断言冲突
        year="2026", file_name="现场问答测试文件", file_no="SOP-ASSESSOR-001",
        method="T", assessment_method=assessment, status="已提交",
        involved_departments=json.dumps(["乙部门"]), initiator_department="QA",
        assessor=assessor,
        # 题目快照：让问答记录表出自动得分（无题时定稿名单为空，名单断言无从验证）
        assessment_questions=[
            {"type": "问答", "question": "现场要点一？", "answer": "要点一答案", "score": 5},
            {"type": "问答", "question": "现场要点二？", "answer": "要点二答案", "score": 5},
        ],
    )
    db_session.add(r)
    await db_session.flush()
    return r


def _seed_trainees(db_session: AsyncSession) -> None:
    """参训名单：QA 部门张三、李四（在岗）；乙部门一级培训师王培训师。"""
    from app.modules.hr.models import DeptTrainingPersonnel, TrainingRosterProfile

    db_session.add(TrainingRosterProfile(
        employee_number="ASSESS001", name="张三", department="QA",
        position="操作工", status="在职", work_status="在岗",
    ))
    db_session.add(TrainingRosterProfile(
        employee_number="ASSESS002", name="李四", department="QA",
        position="操作工", status="在职", work_status="在岗",
    ))
    db_session.add(DeptTrainingPersonnel(
        display_department="乙部门", department="乙部门", level1_trainer="王培训师",
    ))


class TestAssessorCrud:
    @pytest.mark.asyncio
    async def test_assessor_roundtrip_and_update(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """考核人存取往返：创建入库、列表回显；编辑改名生效；清空写回 null。"""
        res = await client.post("/api/v1/hr/sop-training-records", json={
            "year": "2026",
            "file_name": "考核人往返测试",
            "file_no": "SOP-ASSESSOR-002",
            "method": "T",
            "assessment_method": "问答",
            "involved_departments": ["乙部门"],
            "initiator_department": "QA",
            "assessor": " 赵考核 ",  # 前后空格应被 strip
        })
        assert res.status_code == 201, res.text
        rid = res.json()["data"]["id"]
        stored = (await db_session.execute(
            text("SELECT assessor FROM hr.sop_training_records WHERE id = :rid"),
            {"rid": rid},
        )).scalar()
        assert stored == "赵考核"

        # 列表回显（编辑弹窗据此回填）
        res_list = await client.get("/api/v1/hr/sop-training-records", params={"year": "2026"})
        hit = next(r for r in res_list.json()["data"] if r["id"] == rid)
        assert hit["assessor"] == "赵考核"

        # 编辑改名
        res_upd = await client.put(f"/api/v1/hr/sop-training-records/{rid}", json={
            "assessor": "钱复核",
        })
        assert res_upd.status_code == 200, res_upd.text
        assert (await db_session.execute(
            text("SELECT assessor FROM hr.sop_training_records WHERE id = :rid"),
            {"rid": rid},
        )).scalar() == "钱复核"

        # 清空（前端空串/ null 都算清空）
        res_clear = await client.put(f"/api/v1/hr/sop-training-records/{rid}", json={
            "assessor": "",
        })
        assert res_clear.status_code == 200, res_clear.text
        assert (await db_session.execute(
            text("SELECT assessor FROM hr.sop_training_records WHERE id = :rid"),
            {"rid": rid},
        )).scalar() is None

    @pytest.mark.asyncio
    async def test_assessor_too_long_rejected(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """考核人超列宽（>64 字）在创建和编辑两处都按 400 拒绝，不落库报 DataError。"""
        res = await client.post("/api/v1/hr/sop-training-records", json={
            "year": "2026",
            "file_name": "考核人超长测试",
            "involved_departments": ["乙部门"],
            "assessor": "长" * 65,
        })
        assert res.status_code == 400
        assert "考核人" in res.json()["message"]

        r = await _make_qa_record(db_session, assessor=None)
        res_upd = await client.put(
            f"/api/v1/hr/sop-training-records/{r.id}", json={"assessor": "长" * 65},
        )
        assert res_upd.status_code == 400
        assert "考核人" in res_upd.json()["message"]


class TestAssessorMaterials:
    @pytest.mark.asyncio
    async def test_assessor_on_signin_not_on_qa_record(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """考核人（不在参训名单里）：签到表补一条普通签到行（无「考核人」标注），
        问答实操记录表不出现考核人。"""
        _seed_trainees(db_session)
        r = await _make_qa_record(db_session, assessor="赵考核")
        await db_session.flush()

        res = await client.post(f"/api/v1/hr/sop-training-records/{r.id}/materials")
        assert res.status_code == 200, res.text

        signin_text = _docx_text_from_zip(res.content, "培训签到表.docx")
        # 签到表：参训人 + 考核人都在（考核人作为普通签到行）
        assert "张三" in signin_text and "李四" in signin_text and "王培训师" in signin_text
        assert "赵考核" in signin_text
        # 签到表全文不得出现「考核人」字样（不带标注的要求）
        assert "考核人" not in signin_text

        qa_text = _docx_text_from_zip(res.content, "问答实操记录表.docx")
        # 问答实操记录表：只有被考核的参训人，考核人不出现
        assert "张三" in qa_text and "李四" in qa_text and "王培训师" in qa_text
        assert "赵考核" not in qa_text

    @pytest.mark.asyncio
    async def test_assessor_in_roster_excluded_from_qa_record(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """考核人本身在参训名单里（如本部门在册员工）：签到表照常保留一条，
        问答实操记录表剔除他的受训行/得分行（不被自己考核）。"""
        _seed_trainees(db_session)
        # 李四是 QA 在册员工，同时被设为考核人
        r = await _make_qa_record(db_session, assessor="李四")
        await db_session.flush()

        res = await client.post(f"/api/v1/hr/sop-training-records/{r.id}/materials")
        assert res.status_code == 200, res.text

        signin_text = _docx_text_from_zip(res.content, "培训签到表.docx")
        # 签到表保留李四（且只出现一条，不重复补行）
        assert signin_text.count("李四") == 1
        assert "考核人" not in signin_text

        qa_text = _docx_text_from_zip(res.content, "问答实操记录表.docx")
        assert "李四" not in qa_text
        assert "张三" in qa_text and "王培训师" in qa_text
        # 定稿成绩也不给考核人行（名单剔除后存回的行里没有他）
        stored = (await db_session.execute(
            text("SELECT score_rows FROM hr.sop_training_records WHERE id = :rid"),
            {"rid": str(r.id)},
        )).scalar()
        row_names = [row["name"] for row in (stored or {}).get("rows") or []]
        assert "李四" not in row_names
        assert "张三" in row_names

    @pytest.mark.asyncio
    async def test_materials_without_assessor_unchanged(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """未设考核人：材料与原来完全一致——签到表与问答实操记录表都含全部参训人。"""
        _seed_trainees(db_session)
        r = await _make_qa_record(db_session, assessor=None)
        await db_session.flush()

        res = await client.post(f"/api/v1/hr/sop-training-records/{r.id}/materials")
        assert res.status_code == 200, res.text

        signin_text = _docx_text_from_zip(res.content, "培训签到表.docx")
        qa_text = _docx_text_from_zip(res.content, "问答实操记录表.docx")
        for name in ("张三", "李四", "王培训师"):
            assert name in signin_text
            assert name in qa_text

    @pytest.mark.asyncio
    async def test_written_assessment_ignores_assessor(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """考核方式非问答（笔试）：考核人不进签到表（assessor 只在问答考核生效）。"""
        _seed_trainees(db_session)
        r = await _make_qa_record(db_session, assessor="赵考核", assessment="笔试")
        await db_session.flush()

        res = await client.post(f"/api/v1/hr/sop-training-records/{r.id}/materials")
        assert res.status_code == 200, res.text

        signin_text = _docx_text_from_zip(res.content, "培训签到表.docx")
        assert "赵考核" not in signin_text

    @pytest.mark.asyncio
    async def test_level2_materials_not_affected_by_assessor(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """二级表材料不受登记记录考核人影响（记录级考核人只作用于总表全套材料）。"""
        from app.modules.hr.models import SopTrainingEntry

        _seed_trainees(db_session)
        r = await _make_qa_record(db_session, assessor="赵考核")
        e = SopTrainingEntry(
            record_id=str(r.id), department="乙部门",
            personnel=json.dumps([
                {"employee_number": "L2001", "name": "乙员工甲"},
                {"employee_number": "L2002", "name": "乙员工乙"},
            ]),
        )
        db_session.add(e)
        await db_session.flush()

        res = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials", json={"ids": [str(e.id)]},
        )
        assert res.status_code == 200, res.text

        signin_text = _docx_text_from_zip(res.content, "培训签到表.docx")
        qa_text = _docx_text_from_zip(res.content, "问答实操记录表.docx")
        assert "乙员工甲" in signin_text and "乙员工乙" in signin_text
        # 总表登记的考核人（QA 的赵考核）不出现在二级部门的材料上
        assert "赵考核" not in signin_text
        assert "赵考核" not in qa_text
