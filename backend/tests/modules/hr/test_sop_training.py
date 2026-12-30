"""SOP 培训文件登记表 + 二级表接口测试"""

import io
import json
import zipfile
from datetime import date, datetime
from typing import Any
from uuid import uuid4

import pytest
from docx import Document
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import (
    SopTrainingEntry,
    SopTrainingRecord,
    TrainingRosterProfile,
)
from app.platform.identity.models import User


def _docx_text(content: bytes) -> str:
    """抽取 docx 全文（段落 + 表格单元格），断言材料内容用。"""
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


class TestSopRegisterFlow:
    @pytest.mark.asyncio
    async def test_create_record_is_draft_and_submit_creates_entries(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """登记先保存草稿；点「提交/通知」后自动为各涉及部门生成二级表记录"""
        res = await client.post("/api/v1/hr/sop-training-records", json={
            "year": "2026",
            "training_date": "01.05",
            "file_name": "硫酸多黏菌素B内控质量标准",
            "file_no": "SOP.02.8219.001",
            "effective_date": "2026.01.07",
            "method": "T",
            "involved_departments": ["甲部门", "乙部门", "甲部门"],  # 重复部门应去重
            "initiator_department": "QA",
        })
        assert res.status_code == 201, res.text
        data = res.json()["data"]

        # 草稿阶段不生成二级表
        rows0 = (await db_session.execute(
            text("SELECT count(*) FROM hr.sop_training_entries WHERE record_id = :rid AND is_deleted = false"),
            {"rid": data["id"]},
        )).scalar()
        assert rows0 == 0

        # 提交/通知 → 生成二级表
        res_sub = await client.post(f"/api/v1/hr/sop-training-records/{data['id']}/submit")
        assert res_sub.status_code == 200, res_sub.text
        rows = (await db_session.execute(
            text("SELECT department, status FROM hr.sop_training_entries WHERE record_id = :rid AND is_deleted = false ORDER BY department"),
            {"rid": data["id"]},
        )).fetchall()
        assert [r[0] for r in rows] == ["乙部门", "甲部门"]
        assert all(r[1] == "待生成" for r in rows)

        # 列表按年查询，培训对象自动生成
        res2 = await client.get("/api/v1/hr/sop-training-records", params={"year": "2026"})
        hit = next(r for r in res2.json()["data"] if r["id"] == data["id"])
        assert hit["trainees"] == "「QA」全体员工及「甲部门、乙部门」培训师"
        assert hit["color"] == "新增"
        assert hit["status"] == "已提交"

    @pytest.mark.asyncio
    async def test_update_record_syncs_entries(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """编辑涉及部门 → 新增缺失部门、移除未生成材料的已取消部门"""
        from app.modules.hr.models import SopTrainingEntry, SopTrainingRecord
        r = SopTrainingRecord(
            year="2026", file_name="测试文件", status="已提交",
            involved_departments='["旧部门", "保留部门"]',
        )
        db_session.add(r)
        await db_session.flush()  # 先拿到 r.id
        # 模拟提交时已生成的二级表记录
        db_session.add(SopTrainingEntry(record_id=str(r.id), department="旧部门"))
        db_session.add(SopTrainingEntry(record_id=str(r.id), department="保留部门"))
        await db_session.flush()
        await client.put(f"/api/v1/hr/sop-training-records/{r.id}", json={"involved_departments": ["保留部门", "新部门"]})
        rows = (await db_session.execute(
            text("SELECT department FROM hr.sop_training_entries WHERE record_id = :rid AND is_deleted = false ORDER BY department"),
            {"rid": str(r.id)},
        )).fetchall()
        assert [x[0] for x in rows] == ["保留部门", "新部门"]
        deleted = (await db_session.execute(
            text("SELECT count(*) FROM hr.sop_training_entries WHERE record_id = :rid AND is_deleted = true"),
            {"rid": str(r.id)},
        )).scalar()
        assert deleted == 1

    @pytest.mark.asyncio
    async def test_create_record_multi_change_type(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """变更类型可多选（2026-12-29）：数组入参按固定顺序归一化成「新增；修改」；
        列表按单值包含匹配能筛出多选行；非法值 400。"""
        res = await client.post("/api/v1/hr/sop-training-records", json={
            "year": "2026",
            "file_name": "多选变更类型文件",
            "file_no": "SOP.00.0000.002",
            "color": ["修改", "新增"],
            "involved_departments": ["甲部门"],
        })
        assert res.status_code == 201, res.text
        rid = res.json()["data"]["id"]
        stored = (await db_session.execute(
            text("SELECT color FROM hr.sop_training_records WHERE id = :rid"),
            {"rid": rid},
        )).scalar()
        assert stored == "新增；修改"

        # 勾「新增」能筛出「新增；修改」的行（包含匹配，不要求整串相等）
        res_list = await client.get(
            "/api/v1/hr/sop-training-records", params={"year": "2026", "color": "新增"},
        )
        hits = [r for r in res_list.json()["data"] if r["id"] == rid]
        assert len(hits) == 1

        # 「；」连接串入参同样兼容（前端编辑回显后按串提交）
        res_str = await client.post("/api/v1/hr/sop-training-records", json={
            "year": "2026",
            "file_name": "串式多选变更类型",
            "color": "撤销；新增",
        })
        assert res_str.status_code == 201, res_str.text
        stored_str = (await db_session.execute(
            text("SELECT color FROM hr.sop_training_records WHERE id = :rid"),
            {"rid": res_str.json()["data"]["id"]},
        )).scalar()
        assert stored_str == "新增；撤销"

        # 非法值 400（不是静默吞掉）
        res_bad = await client.post("/api/v1/hr/sop-training-records", json={
            "year": "2026",
            "file_name": "非法变更类型",
            "color": ["换版"],
        })
        assert res_bad.status_code == 400
        assert "变更类型" in res_bad.json()["message"]

    @pytest.mark.asyncio
    async def test_update_record_multi_change_type(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """编辑变更类型：多选更新归一化存储；空/清空不改历史值（color 非空列）。"""
        r = SopTrainingRecord(
            year="2026", file_name="改多选前文件", color="新增",
            involved_departments='["甲部门"]',
        )
        db_session.add(r)
        await db_session.flush()

        res = await client.put(f"/api/v1/hr/sop-training-records/{r.id}", json={
            "color": ["撤销", "修改"],
        })
        assert res.status_code == 200, res.text
        stored = (await db_session.execute(
            text("SELECT color FROM hr.sop_training_records WHERE id = :rid"),
            {"rid": str(r.id)},
        )).scalar()
        assert stored == "修改；撤销"

        # 空/清空不改历史数据
        res_empty = await client.put(f"/api/v1/hr/sop-training-records/{r.id}", json={"color": []})
        assert res_empty.status_code == 200, res_empty.text
        kept = (await db_session.execute(
            text("SELECT color FROM hr.sop_training_records WHERE id = :rid"),
            {"rid": str(r.id)},
        )).scalar()
        assert kept == "修改；撤销"

        # 非法值 400
        res_bad = await client.put(f"/api/v1/hr/sop-training-records/{r.id}", json={
            "color": ["作废"],
        })
        assert res_bad.status_code == 400

    async def _make_generation_entry(
        self, db_session: AsyncSession, department: str, classification: str | None = None
    ) -> SopTrainingEntry:
        """造一条可直接生成材料的二级表记录（登记记录 + 分类人员）。"""
        from app.modules.hr.models import SopTrainingRecord
        rec = SopTrainingRecord(
            year="2026", file_name=f"生成即完成{uuid4().hex[:8]}", file_no=f"SOP-GEN-{uuid4().hex[:8]}",
            involved_departments=json.dumps([department]), status="已提交",
            initiator_department="QA",
        )
        db_session.add(rec)
        await db_session.flush()
        e = SopTrainingEntry(
            record_id=str(rec.id), department=department, classification=classification,
            personnel=json.dumps([{"employee_number": f"T{uuid4().hex[:8]}", "name": "张三"}]),
        )
        db_session.add(e)
        await db_session.flush()
        return e

    @pytest.mark.asyncio
    async def test_generation_marks_status_and_trainer(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """生成材料即完成：状态置已生成，自动带出该部门当前培训师"""
        from app.modules.hr.models import DeptTrainingPersonnel
        db_session.add(DeptTrainingPersonnel(
            display_department="甲部门", department="甲部门",
            level1_trainer="张培训师",
        ))
        e = await self._make_generation_entry(db_session, "甲部门")

        res = await client.post("/api/v1/hr/sop-training-entries/batch-materials", json={"ids": [str(e.id)]})
        assert res.status_code == 200, res.text
        await db_session.refresh(e)
        assert e.status == "已生成"
        assert e.trainer == "张培训师"

    @pytest.mark.asyncio
    async def test_batch_generation_marks_each_department(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """勾选多条一起生成：每条自动带出本部门当前培训师并置已生成"""
        from app.modules.hr.models import DeptTrainingPersonnel
        db_session.add(DeptTrainingPersonnel(
            display_department="甲部门", department="甲部门", level1_trainer="张培训师"))
        db_session.add(DeptTrainingPersonnel(
            display_department="乙部门", department="乙部门", level1_trainer="李培训师"))
        e1 = await self._make_generation_entry(db_session, "甲部门")
        e2 = await self._make_generation_entry(db_session, "乙部门")
        e3 = await self._make_generation_entry(db_session, "甲部门")  # 未勾选，状态不动

        res = await client.post("/api/v1/hr/sop-training-entries/batch-materials", json={"ids": [str(e1.id), str(e2.id)]})
        assert res.status_code == 200, res.text
        await db_session.refresh(e1)
        await db_session.refresh(e2)
        await db_session.refresh(e3)
        assert e1.status == "已生成" and e1.trainer == "张培训师"
        assert e2.status == "已生成" and e2.trainer == "李培训师"
        assert e3.status == "待生成"

    @pytest.mark.asyncio
    async def test_generation_auto_links_classification_tags(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """生成材料自动关联分类：涉及人员写入员工标签（幂等）。"""
        from app.modules.hr.models import EmployeeTag

        e = await self._make_generation_entry(db_session, "甲部门", classification="新员工")

        res = await client.post("/api/v1/hr/sop-training-entries/batch-materials", json={"ids": [str(e.id)]})
        assert res.status_code == 200, res.text

        tags = (await db_session.execute(
            select(EmployeeTag).where(
                EmployeeTag.tag_name == "新员工",
                EmployeeTag.is_deleted == False,  # noqa: E712
            )
        )).scalars().all()
        assert len(tags) == 1

        # 幂等：再次生成不重复打标（状态已生成直接跳过，标签数不变）
        res = await client.post("/api/v1/hr/sop-training-entries/batch-materials", json={"ids": [str(e.id)]})
        assert res.status_code == 200
        tags2 = (await db_session.execute(
            select(EmployeeTag).where(
                EmployeeTag.tag_name == "新员工",
                EmployeeTag.is_deleted == False,  # noqa: E712
            )
        )).scalars().all()
        assert len(tags2) == len(tags)

    @pytest.mark.asyncio
    async def test_update_entry_complete_time(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """二级表填写完成时间/课时"""
        from app.modules.hr.models import SopTrainingEntry
        e = SopTrainingEntry(record_id=None, department="甲部门")
        db_session.add(e)
        await db_session.flush()
        res = await client.put(f"/api/v1/hr/sop-training-entries/{e.id}", json={
            "complete_time": "2026.01.05(14:00-15:00)",
            "classification": "新员工",
        })
        assert res.status_code == 200, res.text
        await db_session.refresh(e)
        assert e.complete_time == "2026.01.05(14:00-15:00)"
        assert e.classification == "新员工"

    @pytest.mark.asyncio
    async def test_classifications_and_personnel(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """分类选项 + 按分类拉取人员（选项 = 当前用户的清单 ∪ 标签；人员跨部门联动）"""
        from datetime import date as _date

        from app.modules.hr.models import (
            Employee,
            EmployeeClassification,
            EmployeeTag,
            TrainingRosterProfile,
        )
        db_session.add(Employee(
            employee_number="SOP001", name="员工甲", department="甲部门",
            position="操作工", status="在职", hire_date=_date.today(),
        ))
        # 分类人员口径 = 培训人员名单（脱敏独立数据集），需同时存在名单行
        db_session.add(TrainingRosterProfile(
            employee_number="SOP001", name="员工甲", department="甲部门",
            position="操作工", status="在职",
        ))
        # 跨部门联动：乙部门的人打了同一标签，同样带出（不按记录部门过滤）
        db_session.add(Employee(
            employee_number="SOP002", name="员工乙", department="乙部门",
            position="操作工", status="在职", hire_date=_date.today(),
        ))
        db_session.add(TrainingRosterProfile(
            employee_number="SOP002", name="员工乙", department="乙部门",
            position="操作工", status="在职",
        ))
        # 当前用户（HR测试员）建的清单 + 打的标签
        db_session.add(EmployeeClassification(name="新员工", created_by="HR测试员"))
        db_session.add(EmployeeTag(employee_number="SOP001", tag_name="新员工", created_by="HR测试员"))
        db_session.add(EmployeeTag(employee_number="SOP002", tag_name="新员工", created_by="HR测试员"))
        # 直接打标签（无清单）的分类：同样出现
        db_session.add(EmployeeTag(employee_number="SOP001", tag_name="分类1", created_by="HR测试员"))
        # 他人创建的：不出现
        db_session.add(EmployeeClassification(name="别人的分类", created_by="其他人"))
        db_session.add(EmployeeTag(employee_number="SOP001", tag_name="别人的标签", created_by="其他人"))
        await db_session.flush()

        res = await client.get("/api/v1/hr/sop-training-entries/classifications")
        assert res.status_code == 200, res.text
        names = [d["tag_name"] for d in res.json()["data"]]
        # 本人的清单 + 本人打的标签都出现；他人的不出现
        assert "新员工" in names
        assert "分类1" in names
        assert "别人的分类" not in names
        assert "别人的标签" not in names
        assert any(d["tag_name"] == "新员工" and d["count"] == 2 for d in res.json()["data"])

        res2 = await client.get("/api/v1/hr/sop-training-entries/personnel", params={"classification": "新员工"})
        assert res2.status_code == 200, res2.text
        people = res2.json()["data"]
        assert {p["name"] for p in people} == {"员工甲", "员工乙"}

        # 多分类取并集且去重（SOP001 同时在「新员工」「分类1」里只出现一次）
        res3 = await client.get(
            "/api/v1/hr/sop-training-entries/personnel",
            params=[("classification", "新员工"), ("classification", "分类1")],
        )
        assert res3.status_code == 200, res3.text
        people3 = res3.json()["data"]
        assert {p["name"] for p in people3} == {"员工甲", "员工乙"}
        assert len(people3) == 2

    @pytest.mark.asyncio
    async def test_dept_trainers_lookup(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """选择涉及部门 → 自动关联各对应部门一级培训师（被培训人员）"""
        from app.modules.hr.models import DeptTrainingPersonnel
        dept_a = f"部门{uuid4().hex[:6]}"
        dept_b = f"部门{uuid4().hex[:6]}"
        db_session.add(DeptTrainingPersonnel(
            display_department=dept_a, department=dept_a, level1_trainer="张培训师"))
        await db_session.flush()
        res = await client.get("/api/v1/hr/sop-training-records/dept-trainers",
                               params=[("departments", dept_a), ("departments", dept_b)])
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data[0] == {"department": dept_a, "trainer": "张培训师"}
        assert data[1] == {"department": dept_b, "trainer": None}

    @pytest.mark.asyncio
    async def test_dept_trainers_lookup_batch_falls_back_to_trainers_ledger(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """批量查一级培训师的兜底分支（登记表弹窗拿全部名单部门过滤用）：配置表没配的部门
        取内训师台账 is_level1 的最早一条，同一次请求里两种来源混着来也各自对。"""
        from app.modules.hr.models import DeptTrainingPersonnel, HrTrainer
        dept_config = f"配置部{uuid4().hex[:6]}"
        dept_ledger = f"台账部{uuid4().hex[:6]}"
        dept_none = f"都没配部{uuid4().hex[:6]}"
        db_session.add(DeptTrainingPersonnel(
            display_department=dept_config, department=dept_config, level1_trainer="张培训师"))
        db_session.add(HrTrainer(
            name="李培训师", department=dept_ledger, is_level1="一级培训师"))
        db_session.add(HrTrainer(
            name="王培训师", department=dept_ledger, is_level1="-"))
        await db_session.flush()
        res = await client.get("/api/v1/hr/sop-training-records/dept-trainers", params=[
            ("departments", dept_config), ("departments", dept_ledger), ("departments", dept_none),
        ])
        assert res.status_code == 200, res.text
        assert res.json()["data"] == [
            {"department": dept_config, "trainer": "张培训师"},
            {"department": dept_ledger, "trainer": "李培训师"},
            {"department": dept_none, "trainer": None},
        ]

    @pytest.mark.asyncio
    async def test_export_records_xlsx(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """导出登记表（对齐模板版式）"""
        from app.modules.hr.models import SopTrainingRecord
        db_session.add(SopTrainingRecord(
            year="2026", training_date="01.05", file_name="测试文件",
            file_no="SOP.00.0000.001", method="R", color="新增",
            involved_departments='["甲部门"]',
        ))
        await db_session.flush()
        res = await client.get("/api/v1/hr/sop-training-records/export", params={"year": "2026"})
        assert res.status_code == 200, res.text
        assert res.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.spreadsheetml")


# ─── 全套材料生成（P0a/P1a）───


async def _add_entry(client: AsyncClient, rec_id: str, dept: str, session_name: str | None):
    """加一条场次（review 2nd-4：POST /sop-training-entries 已删，改走整批保存——弹窗同口径）：
    当前该部门条目原样 + 新条目一行。返回响应（data={entries, trainees_dropped}）。"""
    entries = (await client.get(
        "/api/v1/hr/sop-training-entries", params={"record_id": rec_id, "department": dept},
    )).json()["data"]
    sessions = [
        {"entry_id": e["id"], "session_name": e.get("session_name"), "training_date": e.get("training_date")}
        for e in entries
    ]
    sessions.append({"session_name": session_name})
    return await client.put(
        f"/api/v1/hr/sop-training-records/{rec_id}/entry-sessions",
        json={"department": dept, "sessions": sessions},
    )

def _rand(prefix: str = "") -> str:
    return f"{prefix}{uuid4().hex[:8].upper()}"





class TestMaterialsHelpers:
    async def test_query_leave_counts(self, db_session: AsyncSession) -> None:
        """病产假人数按体现部门统计（看名单的「员工状态」）：实际部门在本部门、体现部门在别处的人不算进来。"""
        from app.modules.hr import models as hr_models
        from app.modules.hr.service.training_attendees import (
            LeaveCounts,
            query_leave_counts,
        )

        dept, other = f"材料测试部{_rand()}", f"材料他部{_rand()}"
        for name, no, work_status, d in [
            ("病假甲", f"B{_rand()}", "病假", dept),
            ("产假乙", f"M{_rand()}", "产假", dept),
            ("在职丙", f"Z{_rand()}", "在岗", dept),
            # 体现部门在别处、实际部门在本部门的产假：不算本部门（只认体现部门）
            ("产假丁", f"M{_rand()}", "产假", other),
        ]:
            # 统计口径 = 培训人员名单（脱敏独立数据集）
            db_session.add(hr_models.TrainingRosterProfile(
                name=name, employee_number=no, department=d,
                actual_department=dept if d == other else None,
                position="工程师", status="在职", work_status=work_status,
            ))
        await db_session.flush()
        assert await query_leave_counts(db_session, dept) == LeaveCounts(sick=1, maternity=1)

    async def test_lookup_exam_questions_by_file_no(self, db_session: AsyncSession) -> None:
        """组卷按文件编号查题库：只取本文件编号的题，别的编号（OTHER）不混进来。"""
        from app.modules.hr import models as hr_models
        from app.modules.hr.service.sop_training import _lookup_exam_questions

        file_no = f"SOP-{_rand()}"
        q1 = hr_models.QuestionBank(file_no=file_no, question="题目一", answer="答案一", source="手工录入")
        q2 = hr_models.QuestionBank(file_no="OTHER", question="题目二", answer="答案二", source="手工录入")
        db_session.add_all([q1, q2])
        await db_session.flush()
        questions = await _lookup_exam_questions(db_session, [file_no])
        assert len(questions) == 1
        assert questions[0]["question"] == "题目一"

    def test_generate_exam_docx(self) -> None:
        """组卷生成器对给定题目产出一个非空的 docx（zip 签名完整）。"""
        from app.modules.hr.service.sop_training import _generate_exam_docx

        buf = _generate_exam_docx("测试主题", [
            {"file_no": "SOP-1", "question": "题目一", "answer": "答案一", "score": 10},
        ])
        content = buf.getvalue()
        assert len(content) > 0
        # docx zip 签名
        assert content[:2] == b"PK"

    async def test_entry_personnel_excludes_leave(self, db_session: AsyncSession) -> None:
        """二级表分类人员拉取：排除病假/产假；跨部门联动带出，受限用户只看授权部门。"""
        from app.modules.hr import models as hr_models
        from app.modules.hr.api.sop_training import (
            sop_entry_classifications,
            sop_entry_personnel,
        )
        from app.modules.hr.deps import HrAccessContext

        dept, other = f"拉人测试部{_rand()}", f"拉人他部{_rand()}"
        tag = f"分类{_rand()}"
        for name, no, work_status, d in [
            ("正常甲", f"N{_rand()}", "在岗", dept),
            ("病假乙", f"B{_rand()}", "病假", dept),
            ("产假丙", f"M{_rand()}", "产假", dept),
            ("事假戊", f"P{_rand()}", "事假", dept),
            ("他部丁", f"S{_rand()}", "在岗", other),
        ]:
            # 人员口径 = 培训人员名单（脱敏独立数据集）；请假看「员工状态」
            db_session.add(hr_models.TrainingRosterProfile(
                name=name, employee_number=no, department=d,
                position="工程师", status="在职", work_status=work_status,
            ))
            await db_session.flush()
            db_session.add(hr_models.EmployeeTag(
                employee_number=no, tag_name=tag, created_by="口径测试员",
            ))
        await db_session.flush()

        class _U:
            name = "口径测试员"
            employee_number = "TEST001"

        def _scope(data_scope: str, scoped: frozenset[str]) -> HrAccessContext:
            return HrAccessContext(
                user=_U(),  # type: ignore[arg-type]
                data_scope=data_scope,
                department=None,
                employee_number="TEST001",
                scoped_departments=scoped,
            )

        # 全范围用户：跨部门联动，标签成员全部带出（员工状态非在岗的仍排除）
        res = await sop_entry_personnel(
            classification=[tag], session=db_session, hr_scope=_scope("all", frozenset()),
        )
        names = [row["name"] for row in json.loads(bytes(res.body))["data"]]
        assert set(names) == {"正常甲", "他部丁"}

        res = await sop_entry_classifications(session=db_session, hr_scope=_scope("all", frozenset()))
        counts = {row["tag_name"]: row["count"] for row in json.loads(bytes(res.body))["data"]}
        assert counts.get(tag) == 2

        # 受限用户：只返回授权部门内的人员
        res = await sop_entry_personnel(
            classification=[tag], session=db_session, hr_scope=_scope("department", frozenset({dept})),
        )
        names = [row["name"] for row in json.loads(bytes(res.body))["data"]]
        assert names == ["正常甲"]

        res = await sop_entry_classifications(session=db_session, hr_scope=_scope("department", frozenset({dept})))
        counts = {row["tag_name"]: row["count"] for row in json.loads(bytes(res.body))["data"]}
        assert counts.get(tag) == 1

    @pytest.mark.asyncio
    async def test_entry_multi_classification_and_tags(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """分类多选：PUT 以「；」连接存储（去重/清洗）；生成打标每人写全部所选分类标签。"""
        from app.modules.hr.models import SopTrainingEntry
        from app.modules.hr.service.sop_training import _link_classification_tags

        e = SopTrainingEntry(record_id=None, department="甲部门")
        db_session.add(e)
        await db_session.flush()

        # PUT 多选：「；」连接存储，重复与空段清洗
        res = await client.put(f"/api/v1/hr/sop-training-entries/{e.id}", json={
            "classification": "多选甲；多选乙；多选甲； ",
            "personnel": [],
        })
        assert res.status_code == 200, res.text
        await db_session.refresh(e)
        assert e.classification == "多选甲；多选乙"

        # 生成材料打标：每位涉及人员写入全部所选分类标签，幂等可重跑
        e.personnel = json.dumps([{"employee_number": "MC001", "name": "多选丙"}], ensure_ascii=False)
        await _link_classification_tags(db_session, e, "多选打标员")
        await _link_classification_tags(db_session, e, "多选打标员")
        rows = (await db_session.execute(
            text(
                "SELECT tag_name FROM hr.employee_tags "
                "WHERE employee_number = 'MC001' AND is_deleted = false AND created_by = '多选打标员'"
            ),
        )).fetchall()
        assert sorted(r[0] for r in rows) == ["多选乙", "多选甲"]


class TestDeptTrainerLookup:
    """部门一级培训师查找链：配置表优先，内训师台账兜底（is_level1 取值口径统一）。"""

    @pytest.mark.asyncio
    async def test_lookup_prefers_config_table(self, db_session: AsyncSession) -> None:
        """配置表有值时优先返回，不看内训师台账。"""
        from app.modules.hr.models import DeptTrainingPersonnel, HrTrainer
        from app.modules.hr.service.sop_training import _lookup_level1_trainer
        db_session.add(DeptTrainingPersonnel(
            display_department="甲部门", department="甲部门", level1_trainer="张培训师"))
        db_session.add(HrTrainer(name="王讲师", department="甲部门", is_level1="一级培训师"))
        await db_session.flush()
        assert await _lookup_level1_trainer(db_session, "甲部门") == "张培训师"

    @pytest.mark.asyncio
    async def test_lookup_falls_back_to_trainers_ledger(self, db_session: AsyncSession) -> None:
        """配置表未配置 → 兜底取内训师台账 is_level1=一级培训师（页面新增口径）的行。"""
        from app.modules.hr.models import HrTrainer
        from app.modules.hr.service.sop_training import _lookup_level1_trainer
        db_session.add(HrTrainer(name="王讲师", department="乙部门", is_level1="一级培训师"))
        db_session.add(HrTrainer(name="李讲师", department="乙部门", is_level1="-"))
        await db_session.flush()
        assert await _lookup_level1_trainer(db_session, "乙部门") == "王讲师"

    @pytest.mark.asyncio
    async def test_lookup_fallback_matches_legacy_yes_value(self, db_session: AsyncSession) -> None:
        """历史存量 is_level1=是 仍可兜底命中。"""
        from app.modules.hr.models import HrTrainer
        from app.modules.hr.service.sop_training import _lookup_level1_trainer
        db_session.add(HrTrainer(name="陈讲师", department="乙部门", is_level1="是"))
        await db_session.flush()
        assert await _lookup_level1_trainer(db_session, "乙部门") == "陈讲师"

    @pytest.mark.asyncio
    async def test_lookup_empty_when_nothing_configured(self, db_session: AsyncSession) -> None:
        """两级都无数据 → 返回 None（不阻塞登记）。"""
        from app.modules.hr.service.sop_training import _lookup_level1_trainer
        assert await _lookup_level1_trainer(db_session, "无配置部门") is None


class TestTrainerUploadLevel1Normalization:
    """上传内训师 Excel 时 is_level1 取值归一化到页面口径（一级培训师 / -）。"""

    @pytest.mark.asyncio
    async def test_upload_normalizes_is_level1_values(self, db_session: AsyncSession) -> None:
        """上传内训师 Excel 时「是/false」等写法归一化成页面口径（一级培训师 / -）后落库。"""
        import io

        from openpyxl import Workbook

        from app.modules.hr.models import HrTrainer
        from app.modules.hr.service import EmployeeService

        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(["姓名", "部门", "是否一级培训师"])
        ws.append(["归一甲", "甲部门", "是"])
        ws.append(["归一乙", "乙部门", "false"])
        buf = io.BytesIO()
        wb.save(buf)
        result = await EmployeeService(db_session).upload_trainers(buf.getvalue())
        assert result["created"] == 2

        rows = (await db_session.execute(
            select(HrTrainer).where(HrTrainer.name.in_(["归一甲", "归一乙"]))
        )).scalars().all()
        assert {r.name: r.is_level1 for r in rows} == {
            "归一甲": "一级培训师",
            "归一乙": "-",
        }


class TestRecordWriteLedgers:
    """登记表一键写台账（12-17 用户）：全部条目一次写完，查重跳过，成绩口径与单条一致。"""

    @pytest.mark.asyncio
    async def test_record_write_ledgers_writes_all_entries_and_dedups(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """两条目一次写完：各按自己的人员写、来源=SOP培训；再点一次=全量覆盖重写
        （2026-12-25「做错可纠」：旧行软删按现口径重写，同口径下活跃行数不变）。"""
        from app.modules.hr.models import TrainingLedger, TrainingRosterProfile

        dept_a, dept_b = f"整表甲部{_rand()}", f"整表乙部{_rand()}"
        rec, default_a = await TestSopEntrySessions()._record_with_default_entry(db_session, dept_a)
        e_b = SopTrainingEntry(record_id=str(rec.id), department=dept_b)
        db_session.add(e_b)
        # 两条目都没配分类人员：按各部门的培训名单在册参训人员兜底
        people = []
        for dept, prefix in ((dept_a, "整表员A"), (dept_b, "整表员B")):
            for i in range(2):
                no = f"RW{uuid4().hex[:6]}"
                people.append((no, f"{prefix}{i}"))
                db_session.add(TrainingRosterProfile(
                    employee_number=no, name=f"{prefix}{i}", department=dept,
                    position="操作工", status="在职", work_status="在岗",
                ))
        await db_session.flush()

        res = await client.post(
            f"/api/v1/hr/sop-training-records/{rec.id}/write-ledgers",
            json={"training_date": "2026-12-17"},
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["entries"] == 2 and data["written"] == 4 and data["skipped"] == 0

        rows = (await db_session.execute(
            select(TrainingLedger).where(TrainingLedger.source_type == "sop_training")
        )).scalars().all()
        sop_rows = [r for r in rows if r.training_date.isoformat() == "2026-12-17"]
        assert {r.employee_number for r in sop_rows} == {no for no, _ in people}
        assert all(r.source_id in {str(default_a.id), str(e_b.id)} for r in sop_rows)

        again = await client.post(
            f"/api/v1/hr/sop-training-records/{rec.id}/write-ledgers",
            json={"training_date": "2026-12-17"},
        )
        assert again.status_code == 200, again.text
        assert again.json()["data"]["written"] == 4
        # 旧的 4 行软删、新的 4 行活跃——活跃行仍是同一批人，不重复
        active_rows = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.source_type == "sop_training",
                TrainingLedger.is_deleted.is_(False),
            )
        )).scalars().all()
        assert {r.employee_number for r in active_rows} == {no for no, _ in people}
        all_rows = (await db_session.execute(
            select(TrainingLedger).where(TrainingLedger.source_type == "sop_training")
        )).scalars().all()
        assert len(all_rows) == 8  # 旧 4（软删）+ 新 4（活跃）

    @pytest.mark.asyncio
    async def test_record_write_ledgers_rejects_without_entries(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """没有二级表条目的登记：一键写台账 422 提示先安排场次。"""
        rec = SopTrainingRecord(
            year="2026", file_name=f"无条目{uuid4().hex[:8]}",
            involved_departments=json.dumps([f"无条目部{_rand()}"]), status="已提交",
            initiator_department="QA",
        )
        db_session.add(rec)
        await db_session.flush()
        res = await client.post(
            f"/api/v1/hr/sop-training-records/{rec.id}/write-ledgers",
            json={"training_date": "2026-12-17"},
        )
        assert res.status_code == 422, res.text


class TestSopEntrySessions:
    """SOP 二级表同部门多场（分批次培训）：加一场、场次名唯一、删除仅限待生成、
    编辑登记不清掉涉及部门下的手动场次、导出清单带场次列。"""

    async def _record_with_default_entry(
        self, db_session: AsyncSession, department: str = "甲部门"
    ) -> tuple[SopTrainingRecord, SopTrainingEntry]:
        """造一条已提交登记 + 该部门默认二级表条目，返回 (登记记录, 默认条目)。"""
        rec = SopTrainingRecord(
            year="2026", file_name=f"分批培训{uuid4().hex[:8]}",
            involved_departments=json.dumps([department]), status="已提交",
            initiator_department="QA",
        )
        db_session.add(rec)
        await db_session.flush()
        e = SopTrainingEntry(record_id=str(rec.id), department=department)
        db_session.add(e)
        await db_session.flush()
        return rec, e

    @pytest.mark.asyncio
    async def test_create_entry_adds_session_for_involved_department(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """同部门加一场：涉及部门下出现第二条条目，带场次名、状态待生成。"""
        rec, _default = await self._record_with_default_entry(db_session)
        res = await _add_entry(client, str(rec.id), "甲部门", "第一批")
        assert res.status_code == 200, res.text
        created = next(e for e in res.json()["data"]["entries"] if e["session_name"] == "第一批")
        assert created["session_name"] == "第一批"
        assert created["status"] == "待生成"
        rows = (await db_session.execute(
            text("SELECT session_name FROM hr.sop_training_entries "
                 "WHERE record_id = :rid AND is_deleted = false ORDER BY created_at"),
            {"rid": str(rec.id)},
        )).fetchall()
        # 同事务内两条目的 created_at 可能相同，先后不定——断言与顺序无关
        assert sorted(r[0] or "" for r in rows) == ["", "第一批"]

    @pytest.mark.asyncio
    async def test_create_entry_rejects_outside_department_and_duplicates(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """加场拦截：部门不在涉及部门 400、具名重名 400、再建默认条目 400。"""
        rec, _default = await self._record_with_default_entry(db_session)
        outside = await _add_entry(client, str(rec.id), "丙部门", "第一批")
        assert outside.status_code == 400, outside.text
        first = await _add_entry(client, str(rec.id), "甲部门", "第一批")
        assert first.status_code == 200, first.text
        dup = await _add_entry(client, str(rec.id), "甲部门", "第一批")
        assert dup.status_code == 400, dup.text
        # 再建默认条目不再 400：整批保存自动命名「第二批」（旧单条接口的拦截已随接口删除）
        second_default = await _add_entry(client, str(rec.id), "甲部门", None)
        assert second_default.status_code == 200, second_default.text
        assert any(e["session_name"] == "第二批" for e in second_default.json()["data"]["entries"])

    @pytest.mark.asyncio
    async def test_delete_entry_cascades_ledger_rows(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """删除场次（2026-12-25「做错可纠」）：不限「待生成」——已生成/已写台账的也能删（软删），
        且该场次写进台账的行（source_id 指着条目）连带软删；其他来源/别的条目的台账行不动。"""
        rec, _default = await self._record_with_default_entry(db_session)
        created = await _add_entry(client, str(rec.id), "甲部门", "第一批")
        entry_id = next(e for e in created.json()["data"]["entries"] if e["session_name"] == "第一批")["id"]
        deleted = await client.delete(f"/api/v1/hr/sop-training-entries/{entry_id}")
        assert deleted.status_code == 200, deleted.text
        alive = (await db_session.execute(
            text("SELECT count(*) FROM hr.sop_training_entries "
                 "WHERE id = :eid AND is_deleted = false"),
            {"eid": entry_id},
        )).scalar()
        assert alive == 0

        from app.modules.hr.models import TrainingLedger
        generated = SopTrainingEntry(
            record_id=str(rec.id), department="甲部门", session_name="已生成场", status="已生成",
        )
        db_session.add(generated)
        await db_session.flush()
        # 该场次写进台账的行 + 一条别家来源的同主题行（不该被动）
        db_session.add_all([
            TrainingLedger(
                employee_number="E001", training_date=date(2026, 12, 1),
                training_subject="某SOP", source_type="sop_training", source_id=str(generated.id),
            ),
            TrainingLedger(
                employee_number="E002", training_date=date(2026, 12, 1),
                training_subject="某SOP", source_type="sop_training", source_id=str(generated.id),
            ),
            TrainingLedger(
                employee_number="E003", training_date=date(2026, 12, 1),
                training_subject="某SOP", source_type="manual",
            ),
        ])
        await db_session.flush()
        ok = await client.delete(f"/api/v1/hr/sop-training-entries/{generated.id}")
        assert ok.status_code == 200, ok.text
        counts = (await db_session.execute(
            text("SELECT source_type, count(*) FROM hr.training_ledgers "
                 "WHERE training_subject = '某SOP' AND is_deleted = false "
                 "GROUP BY source_type"),
        )).fetchall()
        # 本场写的那批全清，手动来源的行原样保留
        assert dict(counts) == {("manual"): 1}

    @pytest.mark.asyncio
    async def test_update_record_keeps_manual_sessions_of_involved_departments(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """编辑登记触发条目同步时：涉及部门下的手动场次保留；部门被移出时默认与场次一起清掉。"""
        rec, _default = await self._record_with_default_entry(db_session)
        created = await _add_entry(client, str(rec.id), "甲部门", "第一批")
        assert created.status_code == 200, created.text

        kept = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}",
            json={"involved_departments": ["甲部门"]},
        )
        assert kept.status_code == 200, kept.text
        rows = (await db_session.execute(
            text("SELECT session_name FROM hr.sop_training_entries "
                 "WHERE record_id = :rid AND is_deleted = false"),
            {"rid": str(rec.id)},
        )).fetchall()
        assert {r[0] for r in rows} == {None, "第一批"}

        removed = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}",
            json={"involved_departments": ["乙部门"]},
        )
        assert removed.status_code == 200, removed.text
        rows = (await db_session.execute(
            text("SELECT department, is_deleted FROM hr.sop_training_entries "
                 "WHERE record_id = :rid"),
            {"rid": str(rec.id)},
        )).fetchall()
        # 部门被移出：甲部门的默认条目与手动场次（都未生成）一起清掉；新涉及部门补一条默认条目
        assert all(r[1] for r in rows if r[0] == "甲部门")
        assert any(r[0] == "乙部门" and not r[1] for r in rows)

    @pytest.mark.asyncio
    async def test_export_includes_session_column(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """二级表清单导出带「场次」列：表头含场次、行值写场次名（默认条目留空）。"""
        import io

        from openpyxl import load_workbook

        rec, _default = await self._record_with_default_entry(db_session)
        created = await _add_entry(client, str(rec.id), "甲部门", "第一批")
        assert created.status_code == 200, created.text

        res = await client.get("/api/v1/hr/sop-training-entries/export")
        assert res.status_code == 200, res.text
        wb = load_workbook(io.BytesIO(res.content))
        ws = wb.active
        assert ws is not None
        headers = [c.value for c in ws[1]]
        assert "场次" in headers
        idx = headers.index("场次")
        body = {
            (row[0].value, row[idx].value)
            for row in ws.iter_rows(min_row=2) if row[0].value == "甲部门"
        }
        assert ("甲部门", None) in body or ("甲部门", "") in body  # 默认条目场次留空
        assert ("甲部门", "第一批") in body


# ─── 二级表写入培训台账 ───


class TestSopWriteLedgers:
    async def _entry(
        self, db_session: AsyncSession, *, department: str,
        file_name: str, personnel: list[dict[str, str]] | None,
        trainer: str | None = None,
    ) -> SopTrainingEntry:
        """造一条可写台账的二级表记录（登记记录 + 可选分类人员）。"""
        from app.modules.hr.models import SopTrainingRecord
        rec = SopTrainingRecord(
            year="2026", file_name=file_name, file_no=f"SOP-WL-{uuid4().hex[:8]}",
            involved_departments=json.dumps([department]), status="已提交",
            initiator_department="QA",
        )
        db_session.add(rec)
        await db_session.flush()
        e = SopTrainingEntry(
            record_id=str(rec.id), department=department, trainer=trainer,
            personnel=json.dumps(personnel) if personnel is not None else None,
        )
        db_session.add(e)
        await db_session.flush()
        return e

    @pytest.mark.asyncio
    async def test_write_ledgers_uses_personnel_and_dedups(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """配了分类人员的条目按人员写台账：一人一条（主题=登记文件名、讲师=条目培训师、
        来源=SOP培训），重复调用查重跳过并回写最近写入时间。"""
        from app.modules.hr.models import TrainingLedger

        file_name = f"写台账{uuid4().hex[:8]}"
        e = await self._entry(
            db_session, department="甲部门", file_name=file_name, trainer="张培训师",
            personnel=[
                {"employee_number": f"WL{uuid4().hex[:6]}", "name": "学员甲"},
                {"employee_number": f"WL{uuid4().hex[:6]}", "name": "学员乙"},
            ],
        )
        res = await client.post(
            f"/api/v1/hr/sop-training-entries/{e.id}/write-ledger",
            json={"training_date": "2026-12-14"},
        )
        assert res.status_code == 200, res.text
        assert res.json()["data"]["written"] == 2

        rows = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.source_type == "sop_training",
                TrainingLedger.source_id == str(e.id),
            )
        )).scalars().all()
        assert len(rows) == 2
        assert {r.employee_number for r in rows} == {
            p["employee_number"] for p in json.loads(e.personnel or "[]")
        }
        assert all(r.training_subject == file_name for r in rows)
        assert all(r.trainer == "张培训师" for r in rows)
        await db_session.refresh(e)
        assert e.ledgers_written_at is not None

        res2 = await client.post(
            f"/api/v1/hr/sop-training-entries/{e.id}/write-ledger",
            json={"training_date": "2026-12-14"},
        )
        assert res2.status_code == 200
        # 2026-12-25 全量覆盖口径：再写一次=旧行软删、按同口径重写（written=2），
        # 活跃行仍是这两人、不重复
        assert res2.json()["data"]["written"] == 2
        active_rows = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.source_type == "sop_training",
                TrainingLedger.source_id == str(e.id),
                TrainingLedger.is_deleted.is_(False),
            )
        )).scalars().all()
        assert {r.employee_number for r in active_rows} == {
            p["employee_number"] for p in json.loads(e.personnel or "[]")
        }

    @pytest.mark.asyncio
    async def test_write_ledgers_falls_back_to_department_roster(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """没配分类人员的条目按该部门培训名单在册参训人员写：病假/离职的人不写。"""
        from app.modules.hr.models import TrainingRosterProfile

        dept = f"写台账部门{uuid4().hex[:6]}"
        db_session.add(TrainingRosterProfile(
            employee_number=f"WL{uuid4().hex[:6]}", name="在岗", department=dept,
            position="操作工", status="在职", work_status="在岗",
        ))
        db_session.add(TrainingRosterProfile(
            employee_number=f"WL{uuid4().hex[:6]}", name="病假", department=dept,
            position="操作工", status="在职", work_status="病假",
        ))
        db_session.add(TrainingRosterProfile(
            employee_number=f"WL{uuid4().hex[:6]}", name="离职", department=dept,
            position="操作工", status="离职", work_status="在岗",
        ))
        await db_session.flush()
        e = await self._entry(
            db_session, department=dept, file_name=f"兜底{uuid4().hex[:8]}", personnel=None,
        )
        res = await client.post(
            f"/api/v1/hr/sop-training-entries/{e.id}/write-ledger",
            json={"training_date": "2026-12-14"},
        )
        assert res.status_code == 200, res.text
        assert res.json()["data"]["written"] == 1  # 只有在岗的人写台账

    @pytest.mark.asyncio
    async def test_write_ledgers_requires_date(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """没选培训日期时写台账被 422 拦截。"""
        e = await self._entry(
            db_session, department="甲部门", file_name=f"没日期{uuid4().hex[:8]}",
            personnel=[{"employee_number": f"WL{uuid4().hex[:6]}", "name": "学员"}],
        )
        res = await client.post(f"/api/v1/hr/sop-training-entries/{e.id}/write-ledger", json={})
        assert res.status_code == 422

    @pytest.mark.asyncio
    async def test_rewrite_ledgers_overwrites_previous_rows(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """重写台账=全量覆盖（2026-12-25「做错可纠」）：改了名单/日期再写，本条目上一次写的
        行全部软删、按新名单新日期重写——不留「对不上场次」的旧行；其他来源同主题的行不动。"""
        from app.modules.hr.models import TrainingLedger

        file_name = f"重写台账{uuid4().hex[:8]}"
        e = await self._entry(
            db_session, department="甲部门", file_name=file_name,
            personnel=[{"employee_number": "RW001", "name": "旧学员"}],
        )
        first = await client.post(
            f"/api/v1/hr/sop-training-entries/{e.id}/write-ledger",
            json={"training_date": "2026-12-14"},
        )
        assert first.status_code == 200, first.text
        assert first.json()["data"]["written"] == 1

        # 名单换了人（做错可纠），日期也改
        e.personnel = json.dumps([{"employee_number": "RW002", "name": "新学员"}])
        await db_session.flush()
        second = await client.post(
            f"/api/v1/hr/sop-training-entries/{e.id}/write-ledger",
            json={"training_date": "2026-12-20"},
        )
        assert second.status_code == 200, second.text
        assert second.json()["data"]["written"] == 1

        rows = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.source_type == "sop_training",
                TrainingLedger.source_id == str(e.id),
            )
        )).scalars().all()
        # 旧行（RW002 之外）软删，活跃行只有新学员按新日期写的那条
        active = [r for r in rows if not r.is_deleted]
        assert [(r.employee_number, r.training_date.isoformat()) for r in active] == [
            ("RW002", "2026-12-20"),
        ]
        soft_deleted = [r for r in rows if r.is_deleted]
        assert {r.employee_number for r in soft_deleted} == {"RW001"}

    @pytest.mark.asyncio
    async def test_rewrite_ledgers_keeps_other_sources_dedup(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """重写时其他来源（手动）同工号+同日期+同主题的行保留并查重跳过——不写成真重复。"""
        from app.modules.hr.models import TrainingLedger

        file_name = f"重写保留{uuid4().hex[:8]}"
        e = await self._entry(
            db_session, department="甲部门", file_name=file_name,
            personnel=[{"employee_number": "RW100", "name": "学员"}],
        )
        db_session.add(TrainingLedger(
            employee_number="RW100", training_date=date(2026, 12, 14),
            training_subject=file_name, source_type="manual",
        ))
        await db_session.flush()
        res = await client.post(
            f"/api/v1/hr/sop-training-entries/{e.id}/write-ledger",
            json={"training_date": "2026-12-14"},
        )
        assert res.status_code == 200, res.text
        assert res.json()["data"]["written"] == 0
        assert res.json()["data"]["skipped"] == 1
        rows = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.employee_number == "RW100",
                TrainingLedger.is_deleted.is_(False),
            )
        )).scalars().all()
        assert len(rows) == 1 and rows[0].source_type == "manual"

    @pytest.mark.asyncio
    async def test_rewrite_ledgers_keeps_on_leave_person_rows(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """review 1 回归：已入账、后来请假的名单成员，重写台账时旧行保留——
        只因当前病假被在岗过滤的人不是「名单移除」，不能把人家写过的培训记录删掉。"""
        from app.modules.hr.models import TrainingLedger, TrainingRosterProfile

        file_name = f"重写请假{uuid4().hex[:8]}"
        numbers = [f"LV{uuid4().hex[:6]}" for _ in range(2)]
        db_session.add_all([
            TrainingRosterProfile(
                employee_number=numbers[0], name="在岗甲", department="甲部门",
                position="操作工", status="在职", work_status="在岗",
            ),
            TrainingRosterProfile(
                employee_number=numbers[1], name="请假乙", department="甲部门",
                position="操作工", status="在职", work_status="在岗",
            ),
        ])
        await db_session.flush()
        e = await self._entry(
            db_session, department="甲部门", file_name=file_name,
            personnel=[
                {"employee_number": numbers[0], "name": "在岗甲"},
                {"employee_number": numbers[1], "name": "请假乙"},
            ],
        )
        first = await client.post(
            f"/api/v1/hr/sop-training-entries/{e.id}/write-ledger",
            json={"training_date": "2026-12-14"},
        )
        assert first.status_code == 200, first.text
        assert first.json()["data"]["written"] == 2

        # 乙转病假后重写台账：乙不进新名单（written=1），但乙的旧行必须还在
        profile_b = (await db_session.execute(
            select(TrainingRosterProfile).where(
                TrainingRosterProfile.employee_number == numbers[1],
            )
        )).scalar_one()
        profile_b.work_status = "病假"
        await db_session.flush()
        second = await client.post(
            f"/api/v1/hr/sop-training-entries/{e.id}/write-ledger",
            json={"training_date": "2026-12-14"},
        )
        assert second.status_code == 200, second.text
        assert second.json()["data"]["written"] == 1

        rows = (await db_session.execute(
            select(TrainingLedger).where(
                TrainingLedger.source_type == "sop_training",
                TrainingLedger.source_id == str(e.id),
            )
        )).scalars().all()
        active = [r for r in rows if not r.is_deleted]
        # 乙的旧行保留（active），甲重写了一条新的（active）；甲旧行软删
        assert sorted(r.employee_number for r in active) == sorted(numbers)
        soft_deleted = [r for r in rows if r.is_deleted]
        assert {r.employee_number for r in soft_deleted} == {numbers[0]}


class TestSopRecordDateFloorOnUpdate:
    """review 7：二级转训日期下限的反向守卫——改一级培训日期不能绕过下限。"""

    @pytest.mark.asyncio
    async def test_update_record_rejects_later_level1_date_with_earlier_entries(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """一级日期 12-05、场次 12-06（合法）之后把登记培训日期改到 12-10：
        场次早于新一级日期，保存 400；改回不晚于场次的日期照常放行。"""
        rec = SopTrainingRecord(
            year="2026", file_name=f"日期下限{uuid4().hex[:8]}",
            involved_departments=json.dumps(["甲部门"]), status="已提交",
            initiator_department="QA", training_date="2026-12-05",
        )
        db_session.add(rec)
        await db_session.flush()
        e = SopTrainingEntry(
            record_id=str(rec.id), department="甲部门",
            training_date=date(2026, 12, 6),
        )
        db_session.add(e)
        await db_session.flush()

        bad = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}",
            json={"training_date": "2026-12-10"},
        )
        assert bad.status_code == 400, bad.text
        assert "早于" in bad.json().get("detail", bad.text)

        ok = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}",
            json={"training_date": "2026-12-06"},
        )
        assert ok.status_code == 200, ok.text


class TestSopEntrySessionSync:
    """分场次安排（日期 + 分类标签选人）：同登记一个部门的场次整批保存——
    按标签快照人员并落转训日期、无标签不动手动人员、已写台账的场次改得动（做错可纠）、
    材料按条目日期落。"""

    def _rand(self) -> str:
        return uuid4().hex[:8]

    async def _make_record(
        self, db_session: AsyncSession, departments: list[str]
    ) -> SopTrainingRecord:
        """造一条已提交的登记记录（涉及部门=departments）。

        complete_time 带一级培训日期（2026.01.01）：二级转训日期下限对齐厂级二级
        （2026-12-25），场次日期必须不早于它。
        """
        rec = SopTrainingRecord(
            year="2026", file_name=f"分场次{uuid4().hex[:8]}", file_no=f"SOP-SYNC-{uuid4().hex[:8]}",
            involved_departments=json.dumps(departments), status="已提交",
            initiator_department="QA", complete_time="2026.01.01(14:00-15:00)",
        )
        db_session.add(rec)
        await db_session.flush()
        return rec

    async def _tag(self, db_session: AsyncSession, employee_number: str, tag_name: str) -> None:
        """打分类标签（created_by=测试用户姓名，分类拉人按创建人隔离）。"""
        from app.modules.hr.models import EmployeeTag

        db_session.add(EmployeeTag(
            employee_number=employee_number, tag_name=tag_name, created_by="HR测试员",
        ))
        await db_session.flush()

    def _entries(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        return data["entries"]

    @pytest.mark.asyncio
    async def test_sync_creates_entries_with_tag_snapshot_and_date(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """行带标签：保存时按标签把人快照进该场人员、标签与转训日期各自落库；
        同场同登记两条（默认+具名）各自独立。"""
        from app.modules.hr.models import TrainingRosterProfile

        dept = f"仓储部{uuid4().hex[:6]}"
        nos = [f"WL{uuid4().hex[:6]}", f"WL{uuid4().hex[:6]}"]
        for i, no in enumerate(nos):
            db_session.add(TrainingRosterProfile(
                employee_number=no, name=f"学员{i}", department=dept, position="操作工",
            ))
        tag = f"白班{uuid4().hex[:4]}"
        for no in nos:
            await self._tag(db_session, no, tag)
        rec = await self._make_record(db_session, [dept])

        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {"training_date": "2026-12-20", "classification": [tag]},
                {"session_name": "第一批", "training_date": "2026-12-25", "classification": [tag]},
            ]},
        )
        assert res.status_code == 200, res.text
        entries = self._entries(res.json()["data"])
        assert len(entries) == 2
        default = next(e for e in entries if e["session_name"] is None)
        named = next(e for e in entries if e["session_name"] == "第一批")
        for e in (default, named):
            assert sorted(p["employee_number"] for p in e["personnel"]) == sorted(nos)
            assert e["training_date"] in ("2026-12-20", "2026-12-25")
            assert tag in (e["classification"] or "")
            assert e["status"] == "待生成"

    @pytest.mark.asyncio
    async def test_sync_manual_numbers_all_invalid_does_not_fall_back_to_whole_department(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """只传无效点选工号（2026-12-21 评审修复）：不能静默落成全部门人员，
        400 报出、且不写入任何人员。"""
        from app.modules.hr.models import TrainingRosterProfile

        dept = f"点选部{uuid4().hex[:6]}"
        nos = [f"WL{uuid4().hex[:6]}", f"WL{uuid4().hex[:6]}"]
        for i, no in enumerate(nos):
            db_session.add(TrainingRosterProfile(
                employee_number=no, name=f"在岗学员{i}", department=dept, position="操作工",
            ))
        rec = await self._make_record(db_session, [dept])
        db_session.add(SopTrainingEntry(record_id=str(rec.id), department=dept))
        await db_session.flush()
        entries = (await client.get(
            "/api/v1/hr/sop-training-entries", params={"record_id": str(rec.id), "department": dept},
        )).json()["data"]
        entry_id = entries[0]["id"]

        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {
                    "entry_id": entry_id,
                    "training_date": "2026-12-21",
                    "manual_employee_numbers": [f"WL不存在{uuid4().hex[:6]}"],
                },
            ]},
        )
        assert res.status_code == 400, res.text
        assert "都不在部门在岗人员池里" in res.text
        # 条目没有写进全部门人员
        refreshed = (await client.get(
            "/api/v1/hr/sop-training-entries", params={"record_id": str(rec.id), "department": dept},
        )).json()["data"]
        saved = next(e for e in refreshed if e["id"] == entry_id)
        assert saved["personnel"] == []

    @pytest.mark.asyncio
    async def test_sync_blocks_removing_tags_created_by_another_account(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """原标签由其他账号创建（2026-12-22）：当前账号取消勾选（想落成全量）或换成自己的
        标签都要 400——不能管理别人标签选中的人。"""
        from app.modules.hr.models import SopTrainingEntry, TrainingRosterProfile

        dept = f"跨账部{uuid4().hex[:6]}"
        no = f"WL{uuid4().hex[:6]}"
        db_session.add(TrainingRosterProfile(
            employee_number=no, name="原标签学员", department=dept, position="操作工",
        ))
        rec = await self._make_record(db_session, [dept])
        db_session.add(SopTrainingEntry(
            record_id=str(rec.id), department=dept,
            classification="别人白班", classification_creator="别人",
            personnel=json.dumps([{"employee_number": no, "name": "原标签学员"}]),
        ))
        await db_session.flush()
        entries = (await client.get(
            "/api/v1/hr/sop-training-entries", params={"record_id": str(rec.id), "department": dept},
        )).json()["data"]
        entry_id = entries[0]["id"]

        removed = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {"entry_id": entry_id, "training_date": "2026-12-21"},
            ]},
        )
        assert removed.status_code == 400, removed.text
        assert "由其他账号创建" in removed.text

        replaced = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {"entry_id": entry_id, "training_date": "2026-12-21", "classification": ["我的标签"]},
            ]},
        )
        assert replaced.status_code == 400, replaced.text
        assert "由其他账号创建" in replaced.text

    @pytest.mark.asyncio
    async def test_sync_keeps_stored_personnel_when_tags_unchanged(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """同名标签跨账号（2026-12-22）：当前账号有同名标签但人不同，标签未改动保存时
        保留原快照（不悄悄替换成当前账号标签的人），日期照常更新。"""
        from app.modules.hr.models import SopTrainingEntry, TrainingRosterProfile

        dept = f"同名部{uuid4().hex[:6]}"
        nos = [f"WL{uuid4().hex[:6]}", f"WL{uuid4().hex[:6]}"]
        for i, no in enumerate(nos):
            db_session.add(TrainingRosterProfile(
                employee_number=no, name=f"同名学员{i}", department=dept, position="操作工",
            ))
        tag = f"白班{uuid4().hex[:4]}"
        for no in nos:
            await self._tag(db_session, no, tag)  # 当前账号自己的同名标签（人不同）
        rec = await self._make_record(db_session, [dept])
        db_session.add(SopTrainingEntry(
            record_id=str(rec.id), department=dept,
            classification=tag, classification_creator="别人",
            personnel=json.dumps([{"employee_number": "GONE1", "name": "原名单甲"}]),
        ))
        await db_session.flush()
        entries = (await client.get(
            "/api/v1/hr/sop-training-entries", params={"record_id": str(rec.id), "department": dept},
        )).json()["data"]
        entry_id = entries[0]["id"]

        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {"entry_id": entry_id, "training_date": "2026-12-22", "classification": [tag]},
            ]},
        )
        assert res.status_code == 200, res.text
        refreshed = (await client.get(
            "/api/v1/hr/sop-training-entries", params={"record_id": str(rec.id), "department": dept},
        )).json()["data"]
        saved = next(e for e in refreshed if e["id"] == entry_id)
        # 名单仍是别人存的原快照，没有被当前账号的同名标签替换
        assert [p["employee_number"] for p in saved["personnel"]] == ["GONE1"]
        assert saved["training_date"] == "2026-12-22"

    @pytest.mark.asyncio
    async def test_sync_own_tags_can_be_removed_even_when_empty(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """自己的标签（2026-12-22）：就算现在拉不到人了也能改——取消勾选落全量，
        不受跨账号拦截影响。"""
        from app.modules.hr.models import SopTrainingEntry, TrainingRosterProfile

        dept = f"自标部{uuid4().hex[:6]}"
        no = f"WL{uuid4().hex[:6]}"
        db_session.add(TrainingRosterProfile(
            employee_number=no, name="自标学员", department=dept, position="操作工",
        ))
        tag = f"夜班{uuid4().hex[:4]}"
        await self._tag(db_session, no, tag)
        rec = await self._make_record(db_session, [dept])
        db_session.add(SopTrainingEntry(
            record_id=str(rec.id), department=dept,
            classification=tag, classification_creator="HR测试员",
            personnel=json.dumps([{"employee_number": no, "name": "自标学员"}]),
        ))
        await db_session.flush()
        entries = (await client.get(
            "/api/v1/hr/sop-training-entries", params={"record_id": str(rec.id), "department": dept},
        )).json()["data"]
        entry_id = entries[0]["id"]

        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {"entry_id": entry_id, "training_date": "2026-12-21"},
            ]},
        )
        assert res.status_code == 200, res.text
        refreshed = (await client.get(
            "/api/v1/hr/sop-training-entries", params={"record_id": str(rec.id), "department": dept},
        )).json()["data"]
        saved = next(e for e in refreshed if e["id"] == entry_id)
        assert saved["classification"] is None  # 落成全量
        assert [p["employee_number"] for p in saved["personnel"]] == [no]

    @pytest.mark.asyncio
    async def test_sync_rows_without_tags_snapshots_all_department(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """行不带标签 = 全量人员：该部门培训名单在册在职在岗的人快照进条目人员，
        分类清空、转训日期照存。"""
        from app.modules.hr.models import TrainingRosterProfile

        dept = f"质量部{uuid4().hex[:6]}"
        nos = [f"WL{uuid4().hex[:6]}", f"WL{uuid4().hex[:6]}"]
        for i, no in enumerate(nos):
            db_session.add(TrainingRosterProfile(
                employee_number=no, name=f"全量学员{i}", department=dept, position="操作工",
            ))
        rec = await self._make_record(db_session, [dept])
        db_session.add(SopTrainingEntry(record_id=str(rec.id), department=dept))
        await db_session.flush()
        entries = (await client.get(
            "/api/v1/hr/sop-training-entries", params={"record_id": str(rec.id), "department": dept},
        )).json()["data"]
        entry_id = entries[0]["id"]

        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {"entry_id": entry_id, "training_date": "2026-12-21"},
            ]},
        )
        assert res.status_code == 200, res.text
        kept = self._entries(res.json()["data"])[0]
        assert sorted(p["employee_number"] for p in kept["personnel"]) == sorted(nos)
        assert kept["classification"] is None  # 全量不挂分类
        assert kept["training_date"] == "2026-12-21"

    @pytest.mark.asyncio
    async def test_sync_manual_personnel_only_picks_specific_people(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """行只单独点人、不选标签（2026-12-18）：该场人员 = 点选的人（不是全量），
        点选快照存 manual_personnel 供回显，分类为空。"""
        from app.modules.hr.models import TrainingRosterProfile

        dept = f"点选部{uuid4().hex[:6]}"
        nos = [f"WL{uuid4().hex[:6]}" for _ in range(3)]
        for i, no in enumerate(nos):
            db_session.add(TrainingRosterProfile(
                employee_number=no, name=f"点选学员{i}", department=dept, position="操作工",
            ))
        rec = await self._make_record(db_session, [dept])

        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {"training_date": "2026-12-20", "manual_employee_numbers": [nos[0], nos[1]]},
            ]},
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        entry = self._entries(data)[0]
        assert sorted(p["employee_number"] for p in entry["personnel"]) == sorted(nos[:2])
        assert sorted(p["employee_number"] for p in entry["manual_personnel"]) == sorted(nos[:2])
        assert entry["classification"] is None
        assert data["trainees_missing"] == 0

    @pytest.mark.asyncio
    async def test_sync_manual_and_tags_union_with_dedupe(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """标签与单独点选混合（2026-12-18）：人员 = 标签人 ∪ 点选人（重复工号只留一份）。"""
        from app.modules.hr.models import TrainingRosterProfile

        dept = f"混选部{uuid4().hex[:6]}"
        nos = [f"WL{uuid4().hex[:6]}" for _ in range(3)]
        for i, no in enumerate(nos):
            db_session.add(TrainingRosterProfile(
                employee_number=no, name=f"混选学员{i}", department=dept, position="操作工",
            ))
        tag = f"混选组{uuid4().hex[:4]}"
        for no in nos[:2]:
            await self._tag(db_session, no, tag)
        rec = await self._make_record(db_session, [dept])

        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {
                    "training_date": "2026-12-20",
                    "classification": [tag],
                    "manual_employee_numbers": [nos[1], nos[2]],  # nos[1] 与标签重复
                },
            ]},
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        entry = self._entries(data)[0]
        assert sorted(p["employee_number"] for p in entry["personnel"]) == sorted(nos)
        assert sorted(p["employee_number"] for p in entry["manual_personnel"]) == sorted(nos[1:])
        assert data["trainees_dropped"] == 1, "标签与点选重复的工号应计一次剔除"
        assert data["trainees_missing"] == 0

    @pytest.mark.asyncio
    async def test_sync_manual_number_outside_department_dropped_and_counted(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """点选的工号不在该部门全量人员池里（离职/调走/别的部门）：剔除并计数回报，
        不塞进该场人员。"""
        from app.modules.hr.models import TrainingRosterProfile

        dept = f"剔除部{uuid4().hex[:6]}"
        no = f"WL{uuid4().hex[:6]}"
        db_session.add(TrainingRosterProfile(
            employee_number=no, name="在池学员", department=dept, position="操作工",
        ))
        rec = await self._make_record(db_session, [dept])

        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {
                    "training_date": "2026-12-20",
                    "manual_employee_numbers": [no, f"GONE{uuid4().hex[:6]}"],
                },
            ]},
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        entry = self._entries(data)[0]
        assert [p["employee_number"] for p in entry["personnel"]] == [no]
        assert data["trainees_missing"] == 1, "池里没有的工号应计数剔除"

    @pytest.mark.asyncio
    async def test_sync_auto_names_sessions_when_multiple_rows(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """多场时场次名自动命名：第一条空名保持默认条目，其余空名按「第一批/第二批」顺延。"""
        dept = f"雁栖部{uuid4().hex[:6]}"
        rec = await self._make_record(db_session, [dept])
        db_session.add(SopTrainingEntry(record_id=str(rec.id), department=dept))
        await db_session.flush()

        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {"training_date": "2026-12-20"},
                {"training_date": "2026-12-25"},
            ]},
        )
        assert res.status_code == 200, res.text
        entries = self._entries(res.json()["data"])
        names = sorted(e["session_name"] or "" for e in entries)
        assert names == ["", "第一批"]

    @pytest.mark.asyncio
    async def test_sync_rejects_duplicate_names_and_deletes_cascade_ledger(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """一次保存里场次名重复 400；2026-12-25「做错可纠」：列表里去掉已生成/已写台账的
        条目不再 400——直接删条目并连带软删它写进台账的行。"""
        dept = f"发酵部{uuid4().hex[:6]}"
        rec = await self._make_record(db_session, [dept])
        generated = SopTrainingEntry(
            record_id=str(rec.id), department=dept, session_name="第一批", status="已生成",
        )
        db_session.add(generated)
        ledgers_written = SopTrainingEntry(
            record_id=str(rec.id), department=dept, session_name="第二批",
            status="待生成", ledgers_written_at=datetime.now(),
        )
        db_session.add(ledgers_written)
        await db_session.flush()

        dup = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {"session_name": "第三批"},
                {"session_name": "第三批"},
            ]},
        )
        assert dup.status_code == 400, dup.text

        from app.modules.hr.models import TrainingLedger
        # 「已生成」的场写进台账的行（删场时该连带清掉）
        db_session.add(TrainingLedger(
            employee_number="E100", training_date=date(2026, 12, 1),
            training_subject="某SOP", source_type="sop_training", source_id=str(generated.id),
        ))
        await db_session.flush()

        # 列表只留「第二批」：「第一批」（已生成）被整批删除，台账行连带软删
        drop_generated = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {"entry_id": str(ledgers_written.id), "session_name": "第二批"},
            ]},
        )
        assert drop_generated.status_code == 200, drop_generated.text
        alive = (await db_session.execute(
            text("SELECT count(*) FROM hr.sop_training_entries "
                 "WHERE record_id = :rid AND is_deleted = false"),
            {"rid": str(rec.id)},
        )).scalar()
        assert alive == 1
        ledger_alive = (await db_session.execute(
            text("SELECT count(*) FROM hr.training_ledgers "
                 "WHERE source_id = :sid AND is_deleted = false"),
            {"sid": str(generated.id)},
        )).scalar()
        assert ledger_alive == 0

        # 全列表清空：「已写台账、待生成」的也删得掉（此前是 400）
        drop_all = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": []},
        )
        assert drop_all.status_code == 200, drop_all.text

    @pytest.mark.asyncio
    async def test_sync_allows_editing_ledger_written_entry(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """2026-12-25「做错可纠」：已生成/已写台账的场次，场次名/日期/钟点/人员都能改——
        改完重写台账即按新口径全量覆盖。此前这些字段被 400 锁死。"""
        dept = f"纠错部{uuid4().hex[:6]}"
        rec = await self._make_record(db_session, [dept])
        from app.modules.hr.models import TrainingRosterProfile
        db_session.add(TrainingRosterProfile(
            employee_number="FIX002", name="新名单", department=dept,
            position="操作工", status="在职", work_status="在岗",
        ))
        e = SopTrainingEntry(
            record_id=str(rec.id), department=dept, session_name="第一批",
            status="已生成", ledgers_written_at=datetime.now(),
            training_date=date(2026, 12, 10),
            personnel=json.dumps([{"employee_number": "FIX001", "name": "旧名单"}]),
        )
        db_session.add(e)
        await db_session.flush()

        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [{
                "entry_id": str(e.id), "session_name": "改名批",
                "training_date": "2026-12-22", "time_start": "09:00", "time_end": "11:00",
                "manual_employee_numbers": ["FIX002"],
            }]},
        )
        assert res.status_code == 200, res.text
        await db_session.refresh(e)
        assert e.session_name == "改名批"
        assert e.training_date == date(2026, 12, 22)
        assert e.time_start == "09:00" and e.time_end == "11:00"
        assert {p["employee_number"] for p in json.loads(e.personnel)} == {"FIX002"}

    @pytest.mark.asyncio
    async def test_generated_materials_use_entry_training_date(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """分场次安排里填了转训日期：生成的培训通知按它落培训日期（没填的按当天）。"""
        from app.modules.hr.models import DeptTrainingPersonnel

        dept = f"包装部{uuid4().hex[:6]}"
        db_session.add(DeptTrainingPersonnel(
            display_department=dept, department=dept, level1_trainer="张培训师",
        ))
        rec = SopTrainingRecord(
            year="2026", file_name=f"落日期{uuid4().hex[:8]}", file_no=f"SOP-DATE-{uuid4().hex[:8]}",
            involved_departments=json.dumps([dept]), status="已提交", initiator_department="QA",
        )
        db_session.add(rec)
        await db_session.flush()
        e = SopTrainingEntry(
            record_id=str(rec.id), department=dept, training_date=date(2026, 12, 20),
            personnel=json.dumps([{"employee_number": f"WL{uuid4().hex[:6]}", "name": "学员"}]),
        )
        db_session.add(e)
        await db_session.flush()

        res = await client.post("/api/v1/hr/sop-training-entries/batch-materials", json={"ids": [str(e.id)]})
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(io.BytesIO(res.content)) as zf:
            text = _docx_text(zf.read("培训通知.docx"))
        assert "2026.12.20" in text

    @pytest.mark.asyncio
    async def test_export_entries_includes_training_date_column(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """导出培训清单含「转训日期」列：表头在「状态」之后，值 = 条目日期。"""
        from io import BytesIO as _BytesIO

        from openpyxl import load_workbook

        dept = f"设备部{uuid4().hex[:6]}"
        rec = await self._make_record(db_session, [dept])
        db_session.add(SopTrainingEntry(
            record_id=str(rec.id), department=dept, training_date=date(2026, 12, 22),
        ))
        await db_session.flush()

        res = await client.get("/api/v1/hr/sop-training-entries/export", params={"department": dept})
        assert res.status_code == 200, res.text
        wb = load_workbook(_BytesIO(res.content))
        ws = wb.active
        assert ws is not None
        headers = [c.value for c in ws[1]]
        assert "转训日期" in headers
        row = [c.value for c in ws[2]]
        assert row[headers.index("转训日期")] == "2026-12-22"

    @pytest.mark.asyncio
    async def test_sync_sets_per_session_method(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """培训方式按场次自选（2026-12-29）：行带 method=T 落条目自己的值（own_method）、
        method 字段返回生效值；不带/传空=跟随一级（own_method=null）；
        已覆盖的行再传空清回跟随。"""
        dept = f"质检部{uuid4().hex[:6]}"
        rec = await self._make_record(db_session, [dept])
        rec.method = "R"
        await db_session.flush()

        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {"training_date": "2026-12-20", "method": "T"},
                {"session_name": "自学场", "training_date": "2026-12-21", "method": None},
            ]},
        )
        assert res.status_code == 200, res.text
        entries = self._entries(res.json()["data"])
        face = next(e for e in entries if e["session_name"] is None)
        follow = next(e for e in entries if e["session_name"] == "自学场")
        # 自选 T 的行：own_method 落库、生效值=T、一级基准仍是 R
        assert face["own_method"] == "T"
        assert face["method"] == "T"
        assert face["record_method"] == "R"
        # 跟随的行：own_method=null、生效值取一级的 R
        assert follow["own_method"] is None
        assert follow["method"] == "R"
        assert follow["record_method"] == "R"

        # 已覆盖的行再传空 = 清回跟随一级
        res_clear = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [
                {"entry_id": face["id"], "training_date": "2026-12-20", "method": None},
                {"entry_id": follow["id"], "session_name": "自学场",
                 "training_date": "2026-12-21", "method": None},
            ]},
        )
        assert res_clear.status_code == 200, res_clear.text
        cleared = next(
            e for e in self._entries(res_clear.json()["data"]) if e["id"] == face["id"]
        )
        assert cleared["own_method"] is None
        assert cleared["method"] == "R"

    @pytest.mark.asyncio
    async def test_sync_method_key_absent_keeps_existing(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """分场次保存的行不带 method 键：不动条目现值（旧客户端兼容）——
        已自选 T 的条目再按不带 key 的载荷保存后仍是 T。"""
        dept = f"生产部{uuid4().hex[:6]}"
        rec = await self._make_record(db_session, [dept])
        rec.method = "R"
        await db_session.flush()
        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [{"method": "T"}]},
        )
        assert res.status_code == 200, res.text
        entry = self._entries(res.json()["data"])[0]

        res_keep = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [{"entry_id": entry["id"]}]},
        )
        assert res_keep.status_code == 200, res_keep.text
        kept = self._entries(res_keep.json()["data"])[0]
        assert kept["own_method"] == "T"
        assert kept["method"] == "T"

    @pytest.mark.asyncio
    async def test_sync_rejects_invalid_method(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """场次培训方式非法值 400：只认 R / T / 空（跟随一级）。"""
        dept = f"工程部{uuid4().hex[:6]}"
        rec = await self._make_record(db_session, [dept])
        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": dept, "sessions": [{"method": "X"}]},
        )
        assert res.status_code == 400
        assert "培训方式" in res.json()["message"]

    @pytest.mark.asyncio
    async def test_update_entry_method_override(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """条目编辑接口也能改培训方式（与分场次整批保存同口径）：T 覆盖、空清回跟随。"""
        dept = f"安环部{uuid4().hex[:6]}"
        rec = await self._make_record(db_session, [dept])
        rec.method = "T"
        await db_session.flush()
        e = SopTrainingEntry(record_id=str(rec.id), department=dept)
        db_session.add(e)
        await db_session.flush()

        res = await client.put(f"/api/v1/hr/sop-training-entries/{e.id}", json={"method": "R"})
        assert res.status_code == 200, res.text
        res_list = await client.get(
            "/api/v1/hr/sop-training-entries", params={"record_id": str(rec.id)},
        )
        hit = next(x for x in res_list.json()["data"] if x["id"] == str(e.id))
        assert hit["own_method"] == "R"
        assert hit["method"] == "R"
        assert hit["record_method"] == "T"

        res_clear = await client.put(
            f"/api/v1/hr/sop-training-entries/{e.id}", json={"method": None},
        )
        assert res_clear.status_code == 200, res_clear.text
        res_list2 = await client.get(
            "/api/v1/hr/sop-training-entries", params={"record_id": str(rec.id)},
        )
        hit2 = next(x for x in res_list2.json()["data"] if x["id"] == str(e.id))
        assert hit2["own_method"] is None
        assert hit2["method"] == "T"

    @pytest.mark.asyncio
    async def test_batch_materials_rejects_mixed_methods(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """勾选的场次培训方式生效值不一致（R 与 T 混合）→ 422 拦下，
        提示分开勾选生成（一套材料只能有一种培训方式的排版）。"""
        dept = f"研发部{uuid4().hex[:6]}"
        rec = await self._make_record(db_session, [dept])
        rec.method = "R"
        await db_session.flush()
        e1 = SopTrainingEntry(
            record_id=str(rec.id), department=dept,
            personnel=json.dumps([{"employee_number": f"M1{uuid4().hex[:6]}", "name": "学员一"}]),
        )
        e2 = SopTrainingEntry(
            record_id=str(rec.id), department=dept, method="T",
            personnel=json.dumps([{"employee_number": f"M2{uuid4().hex[:6]}", "name": "学员二"}]),
        )
        db_session.add_all([e1, e2])
        await db_session.flush()

        res = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials",
            json={"ids": [str(e1.id), str(e2.id)]},
        )
        assert res.status_code == 422, res.text
        assert "培训方式不一致" in res.json()["message"]

        # 都归 R 后不拦：一条显式 R、一条清回跟随一级（一级是 R）
        e1.method = "R"
        e2.method = None
        await db_session.flush()
        res_ok = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials",
            json={"ids": [str(e1.id), str(e2.id)]},
        )
        assert res_ok.status_code == 200, res_ok.text

    @pytest.mark.asyncio
    async def test_export_entries_shows_effective_method(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """导出培训清单的「培训方式」列写生效值：条目自选 T（一级是 R）导出 T；
        跟随的行导出一级的 R。"""
        from io import BytesIO as _BytesIO

        from openpyxl import load_workbook

        dept = f"质量部{uuid4().hex[:6]}"
        rec = await self._make_record(db_session, [dept])
        rec.method = "R"
        await db_session.flush()
        e_override = SopTrainingEntry(
            record_id=str(rec.id), department=dept, method="T",
            session_name="面授场",
        )
        e_follow = SopTrainingEntry(record_id=str(rec.id), department=dept)
        db_session.add_all([e_override, e_follow])
        await db_session.flush()

        res = await client.get("/api/v1/hr/sop-training-entries/export", params={"department": dept})
        assert res.status_code == 200, res.text
        wb = load_workbook(_BytesIO(res.content))
        ws = wb.active
        assert ws is not None
        headers = [c.value for c in ws[1]]
        method_col = headers.index("培训方式")
        by_session = {
            (row[headers.index("场次")] or "默认"): row[method_col]
            for row in ([c.value for c in r] for r in ws.iter_rows(min_row=2))
        }
        assert by_session["面授场"] == "T"
        assert by_session["默认"] == "R"


class TestSopQaScoreFinalization:
    """SOP 问答实操记录表成绩定稿（12-15 用户：与厂级同口径）。

    成绩在首次生成记录表时随机生成并存住（二级表存条目上、总表全套材料存登记记录上），
    重导、写台账都是同一批分数；题目或名单变了才重新定稿。
    """

    async def _qa_record(
        self, db_session: AsyncSession, *, departments: list[str],
        assessment: str = "问答", with_questions: bool = True,
    ) -> SopTrainingRecord:
        """造一条登记记录和它对应的题库题（5 题 × 10 分，编号随机，不撞库里的题）。"""
        from app.modules.hr.models import QuestionBank

        file_no = f"SOP-FZ-{uuid4().hex[:8]}"
        if with_questions:
            db_session.add_all([
                QuestionBank(
                    file_no=file_no, question=f"定稿考点{i}", answer="答案", source="手工录入",
                )
                for i in range(1, 6)
            ])
        rec = SopTrainingRecord(
            year="2026", file_name=f"定稿{uuid4().hex[:8]}", file_no=file_no,
            involved_departments=json.dumps(departments), status="已提交",
            initiator_department="QA", assessment_method=assessment,
        )
        db_session.add(rec)
        await db_session.flush()
        return rec

    async def _entry(
        self, db_session: AsyncSession, rec: SopTrainingRecord, department: str, names: list[str],
    ) -> tuple[SopTrainingEntry, list[dict[str, str]]]:
        """给登记记录造一条带分类人员的二级表条目，返回（条目, 人员）。"""
        people = [{"employee_number": f"FZ{uuid4().hex[:6]}", "name": n} for n in names]
        e = SopTrainingEntry(
            record_id=str(rec.id), department=department, personnel=json.dumps(people),
        )
        db_session.add(e)
        await db_session.flush()
        return e, people

    @staticmethod
    def _paper_scores(content: bytes, names: list[str]) -> dict[str, str]:
        """从材料包的问答实操记录表里取「姓名 → 总分」（受训人行压掉合并格子的重复后是 4 列）。

        记录表是「考题表 + 得分表」两张表，受训人行在第二张——两张表的行都要找。
        """
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            doc = Document(io.BytesIO(zf.read("问答实操记录表.docx")))
        scores: dict[str, str] = {}
        for table in doc.tables:
            for row in table.rows:
                cells = [c.text for c in row.cells]
                parts = [c for i, c in enumerate(cells) if i == 0 or c != cells[i - 1]]
                if parts[0].strip() in names:
                    assert len(parts) == 4 and parts[3].strip(), f"受训人行应带总分：{parts}"
                    scores[parts[0].strip()] = parts[3].strip()
        assert set(scores) == set(names), f"记录表上应每人一行：{scores}"
        return scores

    async def _ledger_scores(
        self, db_session: AsyncSession, client: AsyncClient, entry: SopTrainingEntry,
        people: list[dict[str, str]],
    ) -> dict[str, str | None]:
        """写台账并返回「姓名 → 台账考核成绩」（没出分的为 None）。"""
        from app.modules.hr.models import TrainingLedger

        res = await client.post(
            f"/api/v1/hr/sop-training-entries/{entry.id}/write-ledger", json={"training_date": "2026-12-14"},
        )
        assert res.status_code == 200, res.text
        rows = (await db_session.execute(
            select(TrainingLedger).where(TrainingLedger.source_id == str(entry.id))
        )).scalars().all()
        by_number = {r.employee_number: r.assessment_result for r in rows}
        return {p["name"]: by_number[p["employee_number"]] for p in people}

    @staticmethod
    def _names(prefix: str, count: int) -> list[str]:
        return [f"{prefix}{uuid4().hex[:6]}{i}" for i in range(1, count + 1)]

    @pytest.mark.asyncio
    async def test_entry_materials_freeze_scores_and_ledger_carries_them(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """二级表条目出问答记录表：重导分数不变，写台账带出的考核成绩就是纸面上那份。"""
        names = self._names("学员", 4)
        rec = await self._qa_record(db_session, departments=["定稿部"])
        e, people = await self._entry(db_session, rec, "定稿部", names)
        await _set_entry_questions(client, str(e.id), count=5, stem="定稿考点")

        first = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials", json={"ids": [str(e.id)]},
        )
        assert first.status_code == 200, first.text
        second = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials", json={"ids": [str(e.id)]},
        )
        assert second.status_code == 200, second.text
        paper = self._paper_scores(first.content, names)
        assert self._paper_scores(second.content, names) == paper, "重导问答记录表应与首次同一份分数"
        assert all(s.isdigit() for s in paper.values())
        assert e.score_rows and e.score_rows["sig"]["names"] == names

        assert await self._ledger_scores(db_session, client, e, people) == paper

    @pytest.mark.asyncio
    async def test_write_ledger_before_export_finalizes_scores(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """没出过记录表就直接写台账：现定稿并带上分数，之后再生成材料的纸面与台账一致。"""
        names = self._names("学员", 3)
        rec = await self._qa_record(db_session, departments=["定稿部"])
        e, people = await self._entry(db_session, rec, "定稿部", names)
        await _set_entry_questions(client, str(e.id), count=5, stem="定稿考点")

        ledger = await self._ledger_scores(db_session, client, e, people)
        assert all((s or "").isdigit() for s in ledger.values()), ledger

        paper = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials", json={"ids": [str(e.id)]},
        )
        assert paper.status_code == 200, paper.text
        assert self._paper_scores(paper.content, names) == ledger

    @pytest.mark.asyncio
    async def test_single_entry_ledger_follows_merged_paper(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """两条目合并生成一套材料后：单条写台账沿用合并纸面上的分数，单独重导、再合并重导都不变。"""
        names_a, names_b = self._names("甲员", 2), self._names("乙员", 2)
        rec = await self._qa_record(db_session, departments=["甲部", "乙部"])
        e1, people_a = await self._entry(db_session, rec, "甲部", names_a)
        e2, people_b = await self._entry(db_session, rec, "乙部", names_b)
        await _set_entry_questions(client, str(e1.id), count=5, stem="定稿考点")
        await _set_entry_questions(client, str(e2.id), count=5, stem="定稿考点")

        merged = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials",
            json={"ids": [str(e1.id), str(e2.id)]},
        )
        assert merged.status_code == 200, merged.text
        paper = self._paper_scores(merged.content, names_a + names_b)

        ledger_a = await self._ledger_scores(db_session, client, e1, people_a)
        assert ledger_a == {n: paper[n] for n in names_a}

        alone = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials", json={"ids": [str(e1.id)]},
        )
        assert alone.status_code == 200, alone.text
        assert self._paper_scores(alone.content, names_a) == {n: paper[n] for n in names_a}

        merged_again = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials",
            json={"ids": [str(e1.id), str(e2.id)]},
        )
        assert merged_again.status_code == 200, merged_again.text
        assert self._paper_scores(merged_again.content, names_a + names_b) == paper

    @pytest.mark.asyncio
    async def test_record_materials_blank_scores_without_assignment(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """总表全套材料的问答记录表（12-17 起）：总表没有选题赋分界面，题目按编号从题库
        自动带出且无分值——自动成绩下线，纸面留空手写，登记记录上不存定稿。"""
        from app.modules.hr.models import TrainingRosterProfile

        tag = uuid4().hex[:6]
        dept = f"总表定稿部{tag}"
        names = [f"总表员{tag}{i}" for i in range(1, 4)]
        db_session.add_all([
            TrainingRosterProfile(
                employee_number=f"FZ{uuid4().hex[:6]}", name=n, department=dept,
                position="操作工", status="在职", work_status="在岗",
            )
            for n in names
        ])
        rec = await self._qa_record(db_session, departments=[dept])
        rec.initiator_department = dept
        await db_session.flush()

        first = await client.post(f"/api/v1/hr/sop-training-records/{rec.id}/materials", json={})
        assert first.status_code == 200, first.text
        # 每人一行、总分格留空（无分值 → 无自动成绩）
        with zipfile.ZipFile(io.BytesIO(first.content)) as zf:
            doc = Document(io.BytesIO(zf.read("问答实操记录表.docx")))
        seen: set[str] = set()
        for table in doc.tables:  # 记录表是「考题表 + 得分表」两张，受训人行在第二张
            for row in table.rows:
                cells = [c.text for c in row.cells]
                parts = [c for i, c in enumerate(cells) if i == 0 or c != cells[i - 1]]
                if parts[0].strip() in names:
                    seen.add(parts[0].strip())
                    assert all(not p.strip().isdigit() for p in parts), f"总分应留空手写：{parts}"
        assert seen == set(names)
        assert rec.score_rows is None

    @pytest.mark.asyncio
    async def test_record_questions_snapshot_priority_and_endpoint(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """登记表考核题目（12-17 生成材料选题赋分）：存了快照用快照（重导同一套），
        null=恢复按文件编号从题库自动带出；材料预览回传 effective questions 与是否自定义。"""
        rec = await self._qa_record(db_session, departments=["快照部"])

        # 初始：无快照 → 题库自动带出 5 题，questions_custom=false
        res = await client.get(f"/api/v1/hr/sop-training-records/{rec.id}/materials-preview")
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["questions_custom"] is False
        assert len(data["questions"]) == 5

        snapshot = [
            {"type": "问答题", "question": "快照题1", "answer": "快照答1", "score": 20},
            {"type": "问答题", "question": "快照题2", "answer": "快照答2", "score": 20},
        ]
        res = await client.put(f"/api/v1/hr/sop-training-records/{rec.id}/questions", json={"questions": snapshot})
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        # 落库经过 normalize_questions（题型/字段规整），断言题干与分值即可
        assert [q["question"] for q in data["assessment_questions"]] == ["快照题1", "快照题2"]
        assert all(q["score"] == 20 for q in data["assessment_questions"])

        res = await client.get(f"/api/v1/hr/sop-training-records/{rec.id}/materials-preview")
        data = res.json()["data"]
        assert data["questions_custom"] is True
        assert [q["question"] for q in data["questions"]] == ["快照题1", "快照题2"]

        # null 恢复自动带题
        res = await client.put(f"/api/v1/hr/sop-training-records/{rec.id}/questions", json={"questions": None})
        assert res.status_code == 200, res.text
        assert res.json()["data"]["assessment_questions"] is None

    @pytest.mark.asyncio
    async def test_record_materials_use_snapshot_scores_and_training_purpose(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """总表材料：题目用快照（带分值 → 出自动成绩）；培训目的只写进评估/问答实操两类材料。

        2026-12-25 用户口径：培训通知书、签到表的模板本身没有「培训目的」这个项目，
        12-17 一并插的行已撤——两类导出不再出现培训目的；效果评估表、问答实操
        记录表（模板原本就有）照写。
        """
        from app.modules.hr.models import TrainingRosterProfile

        tag = uuid4().hex[:6]
        dept = f"目的部{tag}"
        names = [f"目的员{tag}{i}" for i in range(1, 4)]
        db_session.add_all([
            TrainingRosterProfile(
                employee_number=f"FZ{uuid4().hex[:6]}", name=n, department=dept,
                position="操作工", status="在职", work_status="在岗",
            )
            for n in names
        ])
        rec = await self._qa_record(db_session, departments=[dept])
        rec.initiator_department = dept
        rec.assessment_questions = [
            {"type": "问答题", "question": "快照题1", "answer": "快照答1", "score": 20},
            {"type": "问答题", "question": "快照题2", "answer": "快照答2", "score": 20},
        ]
        rec.training_purpose = f"全员掌握新版 SOP 操作（目的测试{tag}）"
        await db_session.flush()

        res = await client.post(f"/api/v1/hr/sop-training-records/{rec.id}/materials", json={})
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(io.BytesIO(res.content)) as zf:
            notif = Document(io.BytesIO(zf.read("培训通知.docx")))
            signin = Document(io.BytesIO(zf.read("培训签到表.docx")))
            qa = Document(io.BytesIO(zf.read("问答实操记录表.docx")))
            eval_doc = Document(io.BytesIO(zf.read("培训效果评估表.docx")))
        def _texts(doc):
            texts = [p.text for p in doc.paragraphs]
            for t in doc.tables:
                for row in t.rows:
                    for c in row.cells:
                        texts.append(c.text)
            return "".join(texts)
        for doc in (qa, eval_doc):
            assert rec.training_purpose in _texts(doc), f"培训目的应写入材料：{_texts(doc)[:200]}"
        # 通知/签到表：模板本身没有培训目的栏（2026-12-25 用户口径），导出不出现——
        # 不管用的模板是仓库默认还是 DB 自定义版，都不该把目的值写上去
        assert rec.training_purpose not in _texts(notif), "培训通知书不应出现培训目的"
        assert rec.training_purpose not in _texts(signin), "培训签到表不应出现培训目的"
        # 快照带分值：问答记录表出自动成绩（每人总分 40），不再是空白手写
        qa_texts = [p.text for p in qa.paragraphs]
        for t in qa.tables:
            for row in t.rows:
                for c in row.cells:
                    qa_texts.append(c.text)
        assert any("40" in x for x in qa_texts), "快照题 2×20 分应有 40 分总分出现"
        # 定稿成绩存住
        await db_session.refresh(rec)
        assert rec.score_rows is not None

    @pytest.mark.asyncio
    async def test_record_materials_long_trainee_group_many_departments(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """总表全套材料·培训对象拼接超长不再 500（2026-12-29 生产修复）。

        12-24 口径下群体词按「全体员工及「参训部门」培训师」拼全部参训部门，
        生产实测 22 个参训部门拼出 166 字，撞上四个材料输入模型 trainee_group
        旧限长 64 → pydantic 校验炸成未捕获 500（生成材料弹英文报错）。
        本用例造同规模登记：生成材料应 200，且四份材料的培训对象都写完整拼接文案。
        """
        from app.modules.hr.models import TrainingRosterProfile

        tag = uuid4().hex[:6]
        dept = f"长培训对象发起部{tag}"
        names = [f"长对象员{tag}{i}" for i in range(1, 3)]
        db_session.add_all([
            TrainingRosterProfile(
                employee_number=f"FZ{uuid4().hex[:6]}", name=n, department=dept,
                position="操作工", status="在职", work_status="在岗",
            )
            for n in names
        ])
        # 发起部门之外再勾 22 个参训部门，拼接文案远超旧限 64 字
        others = [f"参训部{tag}第{i}部" for i in range(1, 23)]
        rec = await self._qa_record(db_session, departments=[dept] + others)
        rec.initiator_department = dept
        await db_session.flush()

        expected = f"全体员工及「{'、'.join(others)}」培训师"
        assert len(expected) > 64, "回归前提：拼接文案确实超出旧限长 64"

        res = await client.post(f"/api/v1/hr/sop-training-records/{rec.id}/materials", json={})
        assert res.status_code == 200, res.text
        with zipfile.ZipFile(io.BytesIO(res.content)) as zf:
            for name in ("培训通知.docx", "培训签到表.docx", "问答实操记录表.docx", "培训效果评估表.docx"):
                doc = Document(io.BytesIO(zf.read(name)))
                texts = [p.text for p in doc.paragraphs]
                for t in doc.tables:
                    for row in t.rows:
                        for c in row.cells:
                            texts.append(c.text)
                assert expected in "".join(texts), f"{name} 应写入完整培训对象拼接文案"

    @pytest.mark.asyncio
    async def test_written_exam_and_missing_questions_carry_no_scores(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """笔试考核、或问答但题库里没有对应编号的题：记录表不出分，台账考核成绩留空。"""
        names = self._names("学员", 2)
        written = await self._qa_record(db_session, departments=["笔试部"], assessment="笔试")
        e_written, people_written = await self._entry(db_session, written, "笔试部", names)
        assert await self._ledger_scores(db_session, client, e_written, people_written) == dict.fromkeys(names)

        no_questions = await self._qa_record(db_session, departments=["无题部"], with_questions=False)
        e_no, people_no = await self._entry(db_session, no_questions, "无题部", names)
        assert await self._ledger_scores(db_session, client, e_no, people_no) == dict.fromkeys(names)
        res = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials", json={"ids": [str(e_no.id)]},
        )
        assert res.status_code == 200, res.text
        assert e_no.score_rows is None


# 复用定稿用例的取分 / 写台账助手（新类不继承它——继承会把那批用例再收集一遍）
_paper_scores = TestSopQaScoreFinalization._paper_scores
_unique_names = TestSopQaScoreFinalization._names


async def _ledger_scores(
    db_session: AsyncSession, client: AsyncClient, entry: SopTrainingEntry,
    people: list[dict[str, str]],
) -> dict[str, str | None]:
    """写台账并返回「姓名 → 台账考核成绩」（没出分的为 None）。"""
    return await TestSopQaScoreFinalization()._ledger_scores(db_session, client, entry, people)


async def _set_entry_questions(
    client: AsyncClient, entry_id: str, *, count: int = 10, stem: str = "满分考点",
) -> None:
    """12-17 选题赋分：给条目存一套带分值的题（生成材料弹窗选题后保存的口径）。"""
    res = await client.put(
        f"/api/v1/hr/sop-training-entries/{entry_id}/questions",
        json={"questions": [
            {"type": "qa", "question": f"{stem}{i}", "answer": "答案", "score": 10}
            for i in range(1, count + 1)
        ]},
    )
    assert res.status_code == 200, res.text


async def _fine_qa_record(db_session: AsyncSession, *, departments: list[str]) -> SopTrainingRecord:
    """造一条问答考核的登记记录和它的题库题：10 题 × 10 分（满分 100，优秀线 90、合格线 80）。

    题目分值细，随机出来的优秀是 90、合格是 80，只有满分设置选中的人才是 100——断言能分清。
    """
    from app.modules.hr.models import QuestionBank

    file_no = f"SOP-MF-{uuid4().hex[:8]}"
    db_session.add_all([
        QuestionBank(
            file_no=file_no, question=f"满分考点{i}", answer="答案", source="手工录入",
        )
        for i in range(1, 11)
    ])
    rec = SopTrainingRecord(
        year="2026", file_name=f"满分{uuid4().hex[:8]}", file_no=file_no,
        involved_departments=json.dumps(departments), status="已提交",
        initiator_department="QA", assessment_method="问答",
    )
    db_session.add(rec)
    await db_session.flush()
    return rec


async def _entry_with_people(
    db_session: AsyncSession, rec: SopTrainingRecord, department: str, names: list[str],
) -> tuple[SopTrainingEntry, list[dict[str, str]]]:
    """给登记记录造一条带分类人员的二级表条目，返回（条目, 人员）。"""
    people = [{"employee_number": f"MF{uuid4().hex[:6]}", "name": n} for n in names]
    e = SopTrainingEntry(
        record_id=str(rec.id), department=department, personnel=json.dumps(people),
    )
    db_session.add(e)
    await db_session.flush()
    return e, people


class TestSopFullScoreSetting:
    """SOP 问答记录表的「满分设置」（12-16 用户）：选中的人恒满分、算进优秀人数、不参与随机。

    二级表按条目存（合并生成时选的人按姓名落到各自所在的条目），总表全套材料按登记记录存；
    出记录表与写台账读同一份设置，改了之后下一次出记录表 / 写台账重新定稿。
    """

    _ENTRIES = "/api/v1/hr/sop-training-entries"
    _RECORDS = "/api/v1/hr/sop-training-records"

    @pytest.mark.asyncio
    async def test_entry_full_score_people_are_full_on_paper_and_in_ledger(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """二级表单条：设了满分的人记录表上恒满分、写台账带出满分、重导同一份；名单外的人保存时丢弃。"""
        names = _unique_names("满分员", 4)
        rec = await _fine_qa_record(db_session, departments=["满分部"])
        e, people = await _entry_with_people(db_session, rec, "满分部", names)
        await _set_entry_questions(client, str(e.id))

        res = await client.put(f"{self._ENTRIES}/full-scores", json={"ids": [str(e.id)], "names": [names[0], "查无此人"]})
        assert res.status_code == 200, res.text
        assert res.json()["data"]["full_scores"] == {str(e.id): [names[0]]}

        first = await client.post(f"{self._ENTRIES}/batch-materials", json={"ids": [str(e.id)]})
        assert first.status_code == 200, first.text
        paper = _paper_scores(first.content, names)
        assert paper[names[0]] == "100"
        assert all(score in ("90", "80") for name, score in paper.items() if name != names[0]), paper
        again = await client.post(f"{self._ENTRIES}/batch-materials", json={"ids": [str(e.id)]})
        assert _paper_scores(again.content, names) == paper, "重导应沿用同一份分数"
        assert await _ledger_scores(db_session, client, e, people) == paper

    @pytest.mark.asyncio
    async def test_merged_entries_keep_each_ones_full_score_people(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """勾选两条合并生成：选的人按姓名落到各自所在的条目；合并纸、单条写台账、单独重导、再合并都不变。"""
        names_a, names_b = _unique_names("甲满", 3), _unique_names("乙满", 3)
        rec = await _fine_qa_record(db_session, departments=["满分甲部", "满分乙部"])
        e1, people_a = await _entry_with_people(db_session, rec, "满分甲部", names_a)
        e2, people_b = await _entry_with_people(db_session, rec, "满分乙部", names_b)
        await _set_entry_questions(client, str(e1.id))
        await _set_entry_questions(client, str(e2.id))

        preview = await client.post(
            f"{self._ENTRIES}/materials-preview", json={"ids": [str(e1.id), str(e2.id)]},
        )
        assert preview.status_code == 200, preview.text
        preview_data = preview.json()["data"]
        assert preview_data["assessment_method"] == "问答"
        assert [p["name"] for p in preview_data["trainees"]] == names_a + names_b
        assert preview_data["full_score_names"] == [], "还没设过满分名单"

        res = await client.put(f"{self._ENTRIES}/full-scores", json={
            "ids": [str(e1.id), str(e2.id)], "names": [names_a[0], names_b[0], names_a[0]],
        })
        assert res.status_code == 200, res.text
        assert res.json()["data"]["full_scores"] == {str(e1.id): [names_a[0]], str(e2.id): [names_b[0]]}
        preview_again = await client.post(
            f"{self._ENTRIES}/materials-preview", json={"ids": [str(e1.id), str(e2.id)]},
        )
        assert sorted(preview_again.json()["data"]["full_score_names"]) == sorted([names_a[0], names_b[0]])

        merged = await client.post(
            f"{self._ENTRIES}/batch-materials", json={"ids": [str(e1.id), str(e2.id)]},
        )
        assert merged.status_code == 200, merged.text
        paper = _paper_scores(merged.content, names_a + names_b)
        assert paper[names_a[0]] == "100" and paper[names_b[0]] == "100"

        ledger_a = await _ledger_scores(db_session, client, e1, people_a)
        ledger_b = await _ledger_scores(db_session, client, e2, people_b)
        assert ledger_a == {n: paper[n] for n in names_a} and ledger_b == {n: paper[n] for n in names_b}

        alone = await client.post(f"{self._ENTRIES}/batch-materials", json={"ids": [str(e1.id)]})
        assert _paper_scores(alone.content, names_a) == {n: paper[n] for n in names_a}
        merged_again = await client.post(
            f"{self._ENTRIES}/batch-materials", json={"ids": [str(e1.id), str(e2.id)]},
        )
        assert _paper_scores(merged_again.content, names_a + names_b) == paper

    @pytest.mark.asyncio
    async def test_changing_full_score_list_refinalizes_on_next_ledger_and_export(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """定稿之后换了满分的人：还没重新出记录表就直接写台账，按新名单重新定稿；之后出的纸面与台账一致。"""
        names = _unique_names("换满", 4)
        rec = await _fine_qa_record(db_session, departments=["换满部"])
        e, people = await _entry_with_people(db_session, rec, "换满部", names)
        await _set_entry_questions(client, str(e.id))
        first = await client.put(f"{self._ENTRIES}/full-scores", json={"ids": [str(e.id)], "names": [names[0]]})
        assert first.status_code == 200, first.text
        paper = await client.post(f"{self._ENTRIES}/batch-materials", json={"ids": [str(e.id)]})
        assert _paper_scores(paper.content, names)[names[0]] == "100"

        swapped = await client.put(f"{self._ENTRIES}/full-scores", json={"ids": [str(e.id)], "names": [names[1]]})
        assert swapped.status_code == 200, swapped.text
        ledger = await _ledger_scores(db_session, client, e, people)
        assert ledger[names[1]] == "100" and ledger[names[0]] in ("90", "80"), ledger
        re_export = await client.post(f"{self._ENTRIES}/batch-materials", json={"ids": [str(e.id)]})
        assert _paper_scores(re_export.content, names) == ledger

    @pytest.mark.asyncio
    async def test_record_materials_apply_full_score_setting(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """总表全套材料：预览带出受训人员名单和满分名单；设了满分的人在记录表上恒满分，重导同一份。"""
        from app.modules.hr.models import TrainingRosterProfile

        tag = uuid4().hex[:6]
        dept = f"满分总表部{tag}"
        names = [f"满分总表员{tag}{i}" for i in range(1, 4)]
        db_session.add_all([
            TrainingRosterProfile(
                employee_number=f"MF{uuid4().hex[:6]}", name=n, department=dept,
                position="操作工", status="在职", work_status="在岗",
            )
            for n in names
        ])
        rec = await _fine_qa_record(db_session, departments=[dept])
        rec.initiator_department = dept
        await db_session.flush()

        preview = await client.get(f"{self._RECORDS}/{rec.id}/materials-preview")
        assert preview.status_code == 200, preview.text
        data = preview.json()["data"]
        assert data["assessment_method"] == "问答"
        assert [p["name"] for p in data["trainees"]] == names
        assert data["full_score_names"] == []

        res = await client.put(f"{self._RECORDS}/{rec.id}/full-scores", json={"names": [names[1], "查无此人"]})
        assert res.status_code == 200, res.text
        assert res.json()["data"]["full_score_names"] == [names[1]]

        first = await client.post(f"{self._RECORDS}/{rec.id}/materials", json={})
        assert first.status_code == 200, first.text
        # 12-17 起总表没有选题赋分界面：题目按编号自动带出且无分值，记录表总分留空手写
        with zipfile.ZipFile(io.BytesIO(first.content)) as zf:
            doc = Document(io.BytesIO(zf.read("问答实操记录表.docx")))
        seen: set[str] = set()
        for table in doc.tables:  # 记录表是「考题表 + 得分表」两张，受训人行在第二张
            for row in table.rows:
                cells = [c.text for c in row.cells]
                parts = [c for i, c in enumerate(cells) if i == 0 or c != cells[i - 1]]
                if parts[0].strip() in names:
                    seen.add(parts[0].strip())
                    assert all(not p.strip().isdigit() for p in parts), f"总分应留空手写：{parts}"
        assert seen == set(names)
        second = await client.post(f"{self._RECORDS}/{rec.id}/materials", json={})
        assert second.status_code == 200, second.text

    @pytest.mark.asyncio
    async def test_full_score_payload_validation(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """入参校验：names 不是列表 422；二级表没勾条目 400、条目不存在 404——不会存进半截名单。"""
        names = _unique_names("校验", 2)
        rec = await _fine_qa_record(db_session, departments=["校验部"])
        e, _people = await _entry_with_people(db_session, rec, "校验部", names)

        bad_record = await client.put(f"{self._RECORDS}/{rec.id}/full-scores", json={"names": names[0]})
        assert bad_record.status_code == 422, bad_record.text
        bad_entry = await client.put(f"{self._ENTRIES}/full-scores", json={"ids": [str(e.id)], "names": "张三"})
        assert bad_entry.status_code == 422, bad_entry.text
        no_ids = await client.put(f"{self._ENTRIES}/full-scores", json={"ids": [], "names": names})
        assert no_ids.status_code == 400, no_ids.text
        missing = await client.put(f"{self._ENTRIES}/full-scores", json={"ids": [str(uuid4())], "names": names})
        assert missing.status_code == 404, missing.text
        detail = (await client.get(f"{self._RECORDS}")).json()["data"]
        assert next(r for r in detail if r["id"] == str(rec.id))["full_score_names"] == []


class TestSopQuestionBinding:
    """二级表题目口径（12-18 严格绑定）：条目快照 → 登记记录快照 → 按编号从题库带出。

    合并生成材料取各条目有效题目的并集；登记表存了选题快照后，二级表材料与写台账
    跟随同一套题与分值；一键写台账对登记下每条条目逐条校验数据范围。
    """

    _ENTRIES = "/api/v1/hr/sop-training-entries"
    _RECORDS = "/api/v1/hr/sop-training-records"

    @pytest.mark.asyncio
    async def test_merged_materials_combine_each_entrys_questions(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """勾选两条不同登记的条目合并生成材料：问答记录表的题目是两条各自有效题目的并集，
        谁的题都不丢（12-18 修复：以前只用循环最后一条的题目）。"""
        rec_a = await _fine_qa_record(db_session, departments=["合并取题部"])
        rec_b = await _fine_qa_record(db_session, departments=["合并取题部"])
        e_a, _ = await _entry_with_people(db_session, rec_a, "合并取题部", _unique_names("合并甲", 2))
        e_b, _ = await _entry_with_people(db_session, rec_b, "合并取题部", _unique_names("合并乙", 2))
        # 两条条目各自选了不同的题（条目快照）
        await _set_entry_questions(client, str(e_a.id), stem="甲条目考点")
        await _set_entry_questions(client, str(e_b.id), stem="乙条目考点")

        res = await client.post(
            f"{self._ENTRIES}/batch-materials", json={"ids": [str(e_a.id), str(e_b.id)]},
        )
        assert res.status_code == 200, res.text
        body = _docx_text_from_zip(res.content, "问答实操记录表.docx")
        assert "甲条目考点1" in body, "第一条条目的题应在记录表上"
        assert "乙条目考点1" in body, "第二条条目的题也应在记录表上，不能只剩最后一条的"

    @pytest.mark.asyncio
    async def test_entry_materials_and_ledger_follow_record_snapshot(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """登记表存了选题快照（带分值）后：条目没自己选题（questions 为 null）时，二级表
        生成材料与写台账都用登记的这套题与分值——不回落到题库自动带出的无分值题
        （那条路会让写台账 422、纸面分值与登记表对不上）。"""
        names = _unique_names("快照学员", 2)
        rec = await _fine_qa_record(db_session, departments=["快照部"])
        e, people = await _entry_with_people(db_session, rec, "快照部", names)
        snapshot = [
            {"type": "qa", "question": f"登记快照题{i}", "answer": "答案", "score": 10}
            for i in range(1, 4)
        ]
        res = await client.put(f"{self._RECORDS}/{rec.id}/questions", json={"questions": snapshot})
        assert res.status_code == 200, res.text

        # 写台账跟随登记快照出分（若回落题库的无分值题会 422）
        scores = await _ledger_scores(db_session, client, e, people)
        assert all((s or "").isdigit() for s in scores.values()), scores
        # 纸面题目也是登记快照这套
        paper = await client.post(f"{self._ENTRIES}/batch-materials", json={"ids": [str(e.id)]})
        assert paper.status_code == 200, paper.text
        body = _docx_text_from_zip(paper.content, "问答实操记录表.docx")
        assert "登记快照题1" in body and "满分考点1" not in body

    @pytest.mark.asyncio
    async def test_record_questions_creator_gate(
        self, db_session: AsyncSession, client: AsyncClient, test_user: User,
    ) -> None:
        """保存登记考核题目按创建人判（2026-12-24「A 不可以修改 B 创建的登记」，与编辑/删除同口径）：
        受限培训管理员只能改自己创建的登记的题目快照——同部门别人创建的、别的部门发起的、
        发起部门为空的记录都拒绝（fail-closed）。"""
        from app.main import app
        from tests.modules.hr.support import use_scope

        own, other = f"选题本部{uuid4().hex[:6]}", f"选题他部{uuid4().hex[:6]}"
        rec_own = await _fine_qa_record(db_session, departments=[own])
        rec_own.initiator_department = own
        rec_own.creator_user_id = test_user.id  # 本人创建
        rec_peer = await _fine_qa_record(db_session, departments=[own])
        rec_peer.initiator_department = own
        rec_peer.created_by = "别的同事"  # 同部门、但不是本人创建
        rec_other = await _fine_qa_record(db_session, departments=[other])
        rec_other.initiator_department = other
        rec_empty = await _fine_qa_record(db_session, departments=["空发起部"])
        rec_empty.initiator_department = None
        await db_session.flush()

        use_scope(app, test_user, frozenset({own}))
        snapshot = [{"type": "qa", "question": "越权题", "answer": "答", "score": 10}]
        for rec, tip in (
            (rec_peer, "同部门别人创建的登记"),
            (rec_other, "别的部门发起的登记"),
            (rec_empty, "发起部门为空的登记"),
        ):
            res = await client.put(
                f"{self._RECORDS}/{rec.id}/questions", json={"questions": snapshot},
            )
            assert res.status_code == 403, f"{tip}应 403：{res.text}"
        assert (await db_session.get(
            SopTrainingRecord, rec_peer.id
        )).assessment_questions is None, "越权的保存不能落库"

        res = await client.put(
            f"{self._RECORDS}/{rec_own.id}/questions", json={"questions": snapshot},
        )
        assert res.status_code == 200, res.text

    @pytest.mark.asyncio
    async def test_record_write_ledgers_rejects_out_of_scope_stale_entry(
        self, db_session: AsyncSession, client: AsyncClient, test_user: User,
    ) -> None:
        """一键写台账逐条校验条目数据范围：登记的涉及部门都在授权范围、但下面还留着别的
        部门的旧条目（移出涉及部门后 _sync_entries 不删已生成的条目）时，受限管理员
        一键写台账 403——不能借登记级校验把别的部门的台账行写进去。"""
        from app.main import app
        from tests.modules.hr.support import use_scope

        own, other = f"一键授权部{uuid4().hex[:6]}", f"一键越权部{uuid4().hex[:6]}"
        rec = SopTrainingRecord(
            year="2026", file_name=f"一键{uuid4().hex[:8]}", file_no=f"SOP-YJ-{uuid4().hex[:8]}",
            involved_departments=json.dumps([own]), status="已提交",
            initiator_department="QA", assessment_method="问答",
        )
        db_session.add(rec)
        await db_session.flush()
        stale = SopTrainingEntry(
            record_id=str(rec.id), department=other,
            personnel=json.dumps([
                {"employee_number": f"YJ{uuid4().hex[:6]}", "name": f"越权学员{uuid4().hex[:4]}"}
            ]),
        )
        db_session.add(stale)
        await db_session.flush()

        use_scope(app, test_user, frozenset({own}))
        res = await client.post(
            f"{self._RECORDS}/{rec.id}/write-ledgers", json={"training_date": "2026-12-18"},
        )
        assert res.status_code == 403, res.text
        from app.modules.hr.models import TrainingLedger
        rows = (await db_session.execute(
            select(TrainingLedger).where(TrainingLedger.source_id == str(stale.id))
        )).scalars().all()
        assert rows == [], "越权条目不应写进台账"

    @pytest.mark.asyncio
    async def test_written_exam_requires_scores_and_omits_zero(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """二级笔试（12-18 review）：自动带出的题没有分值时生成材料 422（提示先选题赋分）；
        选题赋分后试卷印上分值，无分值的题不印「（0分）」。"""
        from app.modules.hr.models import QuestionBank

        file_no = f"SOP-BS-{uuid4().hex[:8]}"
        db_session.add_all([
            QuestionBank(file_no=file_no, question=f"笔试考点{i}", answer="答案", source="手工录入")
            for i in range(1, 4)
        ])
        rec = SopTrainingRecord(
            year="2026", file_name=f"笔试赋分{uuid4().hex[:8]}", file_no=file_no,
            involved_departments=json.dumps(["笔试赋分部"]), status="已提交",
            initiator_department="QA", assessment_method="笔试",
        )
        db_session.add(rec)
        await db_session.flush()
        e, _ = await _entry_with_people(
            db_session, rec, "笔试赋分部", _unique_names("笔试学员", 2),
        )

        # 没选题赋分：题库自动带出的题都是 0 分，生成材料 422
        res = await client.post(f"{self._ENTRIES}/batch-materials", json={"ids": [str(e.id)]})
        assert res.status_code == 422, res.text
        assert "还没有分值" in res.json()["message"]

        # 选题赋分后：试卷里印分值、有满分行
        await _set_entry_questions(client, str(e.id), count=3, stem="笔试考点")
        res2 = await client.post(f"{self._ENTRIES}/batch-materials", json={"ids": [str(e.id)]})
        assert res2.status_code == 200, res2.text
        paper = _docx_text_from_zip(res2.content, "培训试卷.docx")
        assert "笔试考点1（10分）" in paper
        assert "（0分）" not in paper
        assert "满分：30 分" in paper


class TestSopEntryVarietyMasking:
    """品种限定下二级表列表的人员快照屏蔽（2026-12-21 口径）：记录可见、只屏蔽「对方」的人。"""

    @pytest.mark.asyncio
    async def test_list_entries_masks_personnel_for_variety_scope(self, db_session: AsyncSession) -> None:
        from app.modules.hr.deps import HrAccessContext
        from app.modules.hr.service.sop_training import list_sop_entries

        d = f"屏蔽部{_rand()}"
        rec = SopTrainingRecord(year="2026", file_name="屏蔽测试文件", initiator_department=d)
        db_session.add(rec)
        await db_session.flush()
        e = SopTrainingEntry(
            record_id=str(rec.id), department=d,
            personnel=json.dumps([
                {"employee_number": "V001", "name": "我方人"},
                {"employee_number": "V002", "name": "对方人"},
            ], ensure_ascii=False),
            manual_personnel=[
                {"employee_number": "V001", "name": "我方人"},
                {"employee_number": "V002", "name": "对方人"},
            ],
        )
        db_session.add(e)
        await db_session.flush()

        class _U:
            name = "受限员"
            employee_no = "R001"

        ctx = HrAccessContext(
            user=_U(),  # type: ignore[arg-type]
            data_scope="department",
            department=d,
            employee_number="R001",
            scoped_departments=frozenset({d}),
            visible_employee_numbers=frozenset({"V001"}),
        )
        rows = await list_sop_entries(db_session, ctx, None, None, None)
        assert len(rows) == 1
        row = rows[0]
        # 记录（部门级转训内容）照常可见，快照与人数只算可见工号
        assert row["file_name"] == "屏蔽测试文件"
        assert row["personnel_count"] == 1
        assert [p["employee_number"] for p in row["personnel"]] == ["V001"]
        assert [p["employee_number"] for p in row["manual_personnel"]] == ["V001"]

        # 没有品种限定的全量范围：原样返回全量
        full_ctx = HrAccessContext(
            user=_U(),  # type: ignore[arg-type]
            data_scope="all",
            department=None,
            employee_number="R001",
        )
        full = await list_sop_entries(db_session, full_ctx, None, None, None)
        assert full[0]["personnel_count"] == 2
        assert len(full[0]["manual_personnel"]) == 2


class TestSopEntryVarietySaveMerge:
    """品种限定下的分场次保存不能覆盖对方品种的人（2026-12-21 口径）。"""

    @pytest.mark.asyncio
    async def test_sync_entry_sessions_preserves_invisible_people(self, db_session: AsyncSession) -> None:
        from app.modules.hr.deps import HrAccessContext
        from app.modules.hr.service.sop_training import sync_sop_entry_sessions

        d = f"保存合部{_rand()}"
        mine = TrainingRosterProfile(
            employee_number="M001", name="我方人", department=d,
            position="操作工", status="在职", work_status="在岗",
        )
        other = TrainingRosterProfile(
            employee_number="O001", name="对方人", department=d,
            position="操作工", status="在职", work_status="在岗",
        )
        db_session.add_all([mine, other])
        await db_session.flush()
        rec = SopTrainingRecord(
            year="2026", file_name="合并测试", initiator_department=d,
            involved_departments=json.dumps([d], ensure_ascii=False),
        )
        db_session.add(rec)
        await db_session.flush()
        e = SopTrainingEntry(
            record_id=str(rec.id), department=d,
            personnel=json.dumps([
                {"employee_number": "M001", "name": "我方人"},
                {"employee_number": "O001", "name": "对方人"},
            ], ensure_ascii=False),
        )
        db_session.add(e)
        await db_session.flush()

        class _U:
            name = "受限员"
            employee_no = "R001"

        ctx = HrAccessContext(
            user=_U(),  # type: ignore[arg-type]
            data_scope="department",
            department=d,
            employee_number="R001",
            scoped_departments=frozenset({d}),
            visible_employee_numbers=frozenset({"M001"}),
        )
        # 全量行（无标签无点选）：重算只会得到我方的人，对方的人必须被合并保留
        await sync_sop_entry_sessions(db_session, ctx, str(rec.id), {
            "department": d,
            "sessions": [{
                "entry_id": str(e.id),
                "session_name": None,
                "classification": None,
                "manual_employee_numbers": [],
            }],
        })
        rows = (await db_session.execute(
            select(SopTrainingEntry).where(
                SopTrainingEntry.id == e.id, SopTrainingEntry.is_deleted == False,  # noqa: E712
            )
        )).scalars().all()
        assert len(rows) == 1
        personnel = json.loads(rows[0].personnel)
        assert {p["employee_number"] for p in personnel} == {"M001", "O001"}


class TestSopEntrySessionClaimIsolation:
    """二级表条目的登记认领隔离（2026-12-24 口径，取代 12-22 的品种屏蔽）。

    同部门的受限培训管理员：条目列表看得到公共条目（空壳/全量登记的）和自己登记的，
    其他管理员认领的看不见也碰不得——分场次整批保存不删对方条目、乐观锁只比对可见
    条目、自动编号给看不见的占名让位；直达接口（条目编辑/写台账）对对方条目 403，
    一键写台账只写看得见的条目。
    """

    @staticmethod
    async def _ensure_user(db_session: AsyncSession, name: str) -> Any:
        """造一个真实 identity.users 行：条目 created_by 是外键（认领写入），写台账的
        created_by 也认它——受限管理员的 ctx.user 直接用这个真实行。"""
        from app.platform.identity.models import User

        user = User(id=uuid4(), name=name, employee_no=f"E{uuid4().hex[:8]}")
        db_session.add(user)
        await db_session.flush()
        return user

    @staticmethod
    def _ctx(dept: str, visible: frozenset[str], user: Any) -> Any:
        """构造「部门范围 + 指定账号」的手工 HrAccessContext：user 是认领归属的比对键，
        也是写台账时 created_by 外键的落点（直测认领口径，不走授权数据）。"""
        from app.modules.hr.deps import HrAccessContext

        return HrAccessContext(
            user=user,
            data_scope="department",
            department=dept,
            employee_number=getattr(user, "employee_no", None),
            scoped_departments=frozenset({dept}),
            visible_employee_numbers=visible,
        )

    @staticmethod
    def _full_ctx() -> Any:
        """全量数据权限的手工上下文：所有范围校验直通、登记不认领（条目恒公共）。"""
        from app.modules.hr.deps import HrAccessContext

        class _U:
            id = uuid4()
            name = "全量员"
            employee_no = "R002"

        return HrAccessContext(
            user=_U(),  # type: ignore[arg-type]
            data_scope="all", department=None, employee_number="R002",
        )

    async def _setup(
        self, db_session: AsyncSession
    ) -> tuple[str, str, str, SopTrainingEntry, SopTrainingEntry, SopTrainingEntry, Any, Any]:
        """造一条登记（一个部门）+ 两个受限管理员的账号 + 四个条目：甲认领的「甲场」、
        乙认领的默认条目、乙认领的「第一批」、公共空壳条目「空壳场」。

        返回 (部门, 甲工号, 乙工号, 甲场, 乙默认, 乙第一批, 甲账号, 乙账号)。"""
        d = f"隔离部{_rand()}"
        mine_no, other_no = f"JM{uuid4().hex[:6]}", f"JO{uuid4().hex[:6]}"
        user_a = await self._ensure_user(db_session, "管理员甲")
        user_b = await self._ensure_user(db_session, "管理员乙")
        db_session.add_all([
            TrainingRosterProfile(
                employee_number=mine_no, name="甲品种人", department=d,
                position="操作工", status="在职", work_status="在岗",
            ),
            TrainingRosterProfile(
                employee_number=other_no, name="乙品种人", department=d,
                position="操作工", status="在职", work_status="在岗",
            ),
        ])
        rec = SopTrainingRecord(
            year="2026", file_name=f"隔离文件{_rand()}", initiator_department=d,
            involved_departments=json.dumps([d], ensure_ascii=False),
            # 一级培训日期（2026-12-25 二级转训日期下限）：场次日期不能早于它
            complete_time="2026.01.01(14:00-15:00)",
        )
        db_session.add(rec)
        await db_session.flush()
        e_mine = SopTrainingEntry(
            record_id=str(rec.id), department=d, session_name="甲场",
            training_date=date(2026, 12, 10),
            created_by=user_a.id,
            personnel=json.dumps(
                [{"employee_number": mine_no, "name": "甲品种人"}], ensure_ascii=False
            ),
        )
        e_other_default = SopTrainingEntry(
            record_id=str(rec.id), department=d,
            created_by=user_b.id,
            personnel=json.dumps(
                [{"employee_number": other_no, "name": "乙品种人"}], ensure_ascii=False
            ),
        )
        e_first = SopTrainingEntry(
            record_id=str(rec.id), department=d, session_name="第一批",
            training_date=date(2026, 12, 12),
            created_by=user_b.id,
            personnel=json.dumps(
                [{"employee_number": other_no, "name": "乙品种人"}], ensure_ascii=False
            ),
        )
        e_empty = SopTrainingEntry(record_id=str(rec.id), department=d, session_name="空壳场")
        db_session.add_all([e_mine, e_other_default, e_first, e_empty])
        await db_session.flush()
        return d, mine_no, other_no, e_mine, e_other_default, e_first, user_a, user_b

    async def test_list_entries_filters_other_admins_rows(
        self, db_session: AsyncSession
    ) -> None:
        """条目列表整行过滤：其他管理员认领的条目不出列表，自己的与公共空壳条目照常；
        全量数据权限账号看全量（12-21 人员行屏蔽口径叠加在其上）。"""
        from app.modules.hr.service.sop_training import list_sop_entries

        d, mine_no, _other_no, e_mine, _e_other, _e_first, user_a, _user_b = (
            await self._setup(db_session)
        )
        # 空壳条目对所有人公共可见（谁先排上内容就归谁）
        e_empty = (await db_session.execute(
            select(SopTrainingEntry).where(SopTrainingEntry.session_name == "空壳场")
        )).scalars().one()

        rows = await list_sop_entries(
            db_session, self._ctx(d, frozenset({mine_no}), user_a), None, d, None,
        )
        assert {r["id"] for r in rows} == {str(e_mine.id), str(e_empty.id)}

        # 全量视角：四条全在
        rows_all = await list_sop_entries(
            db_session, self._full_ctx(), None, d, None,
        )
        assert len(rows_all) == 4

    async def test_sync_keeps_invisible_entries_intact(
        self, db_session: AsyncSession
    ) -> None:
        """分场次整批保存不删对方条目：受限账号提交列表里只有自己的条目与新场，
        看不见的条目（日期/名单/状态）原样保留；自己的公共空壳条目不提交才会被删。"""
        from app.modules.hr.service.sop_training import sync_sop_entry_sessions

        d, mine_no, _other_no, e_mine, e_other, e_first, user_a, _user_b = (
            await self._setup(db_session)
        )
        rec_id = e_mine.record_id
        assert rec_id is not None
        e_empty = (await db_session.execute(
            select(SopTrainingEntry).where(SopTrainingEntry.session_name == "空壳场")
        )).scalars().one()

        result = await sync_sop_entry_sessions(
            db_session, self._ctx(d, frozenset({mine_no}), user_a), rec_id, {
                "department": d,
                "sessions": [
                    {"entry_id": str(e_mine.id), "session_name": "甲场", "training_date": "2026-12-10",
                     "classification": None, "manual_employee_numbers": [mine_no]},
                    {"session_name": "A2场", "training_date": "2026-12-16",
                     "classification": None, "manual_employee_numbers": [mine_no]},
                ],
            })
        # 回显只有自己的两条
        assert {r["session_name"] for r in result["entries"]} == {"甲场", "A2场"}
        # 对方两条原样保留（没被软删、名单与日期分毫未动）；公共空壳条目未提交 → 按口径删除
        await db_session.refresh(e_other)
        await db_session.refresh(e_first)
        await db_session.refresh(e_empty)
        assert not e_other.is_deleted and not e_first.is_deleted
        assert json.loads(e_other.personnel)[0]["employee_number"] != mine_no
        assert e_other.training_date is None
        assert json.loads(e_first.personnel)[0]["name"] == "乙品种人"
        assert e_first.training_date == date(2026, 12, 12)
        assert e_empty.is_deleted

    async def test_sync_optimistic_lock_ignores_invisible_entries(
        self, db_session: AsyncSession
    ) -> None:
        """乐观锁只比对可见条目：其他管理员刚保存过的条目（时间戳已顶起）不把自己
        误判成「他处变更」；自己看得见的条目在他处变更后照常 400 拦截。

        注：测试事务里 now() 是事务开始时间，UPDATE 顶不起时间戳——
        「他处保存」用手工顶起 updated_at 模拟，只测比较范围这个语义。
        """
        from datetime import timedelta

        from app.modules.hr.service.sop_training import sync_sop_entry_sessions

        d, mine_no, _other_no, e_mine, e_other, e_first, user_a, _user_b = (
            await self._setup(db_session)
        )
        rec_id = e_mine.record_id
        assert rec_id is not None
        assert e_mine.updated_at is not None
        # 弹窗打开时的基线 = 自己可见条目的最新 updated_at（前端就是这么取的）
        baseline = e_mine.updated_at.isoformat()
        future = e_mine.updated_at + timedelta(seconds=1)
        # 模拟乙刚保存过：乙的两条时间戳顶起（对甲不可见）
        e_other.updated_at = future
        e_first.updated_at = future
        await db_session.flush()

        # 对方条目 updated_at > 基线，但不可见 → 不拦，保存成功
        await sync_sop_entry_sessions(
            db_session, self._ctx(d, frozenset({mine_no}), user_a), rec_id, {
                "department": d,
                "sessions": [
                    {"entry_id": str(e_mine.id), "session_name": "甲场", "training_date": "2026-12-11",
                     "classification": None, "manual_employee_numbers": [mine_no]},
                ],
                "opened_at": baseline,
            })
        # 自己可见的条目在他处变更后（时间戳顶起）→ 400 拦截
        e_mine.updated_at = future
        await db_session.flush()
        with pytest.raises(Exception) as exc_info:
            await sync_sop_entry_sessions(
                db_session, self._ctx(d, frozenset({mine_no}), user_a), rec_id, {
                    "department": d,
                    "sessions": [
                        {"entry_id": str(e_mine.id), "session_name": "甲场", "training_date": "2026-12-12",
                         "classification": None, "manual_employee_numbers": [mine_no]},
                    ],
                    "opened_at": baseline,
                })
        assert "他处变更" in str(exc_info.value)

    async def test_sync_default_name_collision_prompts_rename(
        self, db_session: AsyncSession
    ) -> None:
        """默认条目名被对方占用：受限账号再存默认名条目给语境明确的提示，
        引导换名（而不是落进库层同名冲突）。"""
        from app.modules.hr.service.sop_training import sync_sop_entry_sessions

        d, mine_no, _other_no, e_mine, _e_other, _e_first, user_a, _user_b = (
            await self._setup(db_session)
        )
        rec_id = e_mine.record_id
        assert rec_id is not None

        with pytest.raises(Exception) as exc_info:
            await sync_sop_entry_sessions(
                db_session, self._ctx(d, frozenset({mine_no}), user_a), rec_id, {
                    "department": d,
                    "sessions": [
                        {"session_name": None, "training_date": "2026-12-15",
                         "classification": None, "manual_employee_numbers": [mine_no]},
                    ],
                })
        assert "默认条目" in str(exc_info.value)
        assert "其他培训管理员" in str(exc_info.value)

    async def test_sync_auto_names_yield_to_invisible_taken_names(
        self, db_session: AsyncSession
    ) -> None:
        """自动编号给看不见的占名让位：其他管理员占了「第一批」，自己补名的空名条目
        顺延成「第二批」——两个管理员各自补名不会撞名。"""
        from app.modules.hr.service.sop_training import sync_sop_entry_sessions

        d = f"让位部{_rand()}"
        mine_no, other_no = f"YM{uuid4().hex[:6]}", f"YO{uuid4().hex[:6]}"
        user_a = await self._ensure_user(db_session, "管理员甲")
        user_b = await self._ensure_user(db_session, "管理员乙")
        db_session.add_all([
            TrainingRosterProfile(
                employee_number=mine_no, name="甲品种人", department=d,
                position="操作工", status="在职", work_status="在岗",
            ),
            TrainingRosterProfile(
                employee_number=other_no, name="乙品种人", department=d,
                position="操作工", status="在职", work_status="在岗",
            ),
        ])
        rec = SopTrainingRecord(
            year="2026", file_name=f"让位文件{_rand()}", initiator_department=d,
            involved_departments=json.dumps([d], ensure_ascii=False),
            # 一级培训日期（2026-12-25 二级转训日期下限）：场次日期不能早于它
            complete_time="2026.01.01(14:00-15:00)",
        )
        db_session.add(rec)
        await db_session.flush()
        default = SopTrainingEntry(record_id=str(rec.id), department=d)
        db_session.add(default)
        await db_session.flush()

        # 甲先占默认条目（空壳时对所有人公共可见，排上人即认领归甲）
        await sync_sop_entry_sessions(
            db_session, self._ctx(d, frozenset({mine_no}), user_a), str(rec.id), {
                "department": d,
                "sessions": [{"entry_id": str(default.id), "session_name": None,
                              "classification": None, "manual_employee_numbers": [mine_no]}],
            })
        # 乙（看不到甲的默认条目）存一场「第一批」
        await sync_sop_entry_sessions(
            db_session, self._ctx(d, frozenset({other_no}), user_b), str(rec.id), {
                "department": d,
                "sessions": [{"session_name": "第一批", "training_date": "2026-12-12",
                              "classification": None, "manual_employee_numbers": [other_no]}],
            })
        # 甲再补一场空名条目：自动编号跳过被乙占住的「第一批」
        result = await sync_sop_entry_sessions(
            db_session, self._ctx(d, frozenset({mine_no}), user_a), str(rec.id), {
                "department": d,
                "sessions": [
                    {"entry_id": str(default.id), "session_name": None,
                     "classification": None, "manual_employee_numbers": [mine_no]},
                    {"session_name": None, "training_date": "2026-12-16",
                     "classification": None, "manual_employee_numbers": [mine_no]},
                ],
            })
        assert {r["session_name"] for r in result["entries"]} == {None, "第二批"}
        stored = (await db_session.execute(
            select(SopTrainingEntry.session_name).where(
                SopTrainingEntry.record_id == str(rec.id),
                SopTrainingEntry.is_deleted == False,  # noqa: E712
            )
        )).scalars().all()
        assert set(stored) == {None, "第一批", "第二批"}

    async def test_write_record_ledgers_skips_invisible_entries(
        self, db_session: AsyncSession
    ) -> None:
        """一键写台账只写看得见的条目：其他管理员认领的条目整条跳过（不再被它的
        「屏蔽后名单为空」422 把整次写入炸掉）；全部条目都被别的管理员认领才 422。"""
        from app.modules.hr.models import TrainingLedger
        from app.modules.hr.service.sop_training import write_record_ledgers

        # 最小场景：一条登记、两个条目（甲认领的 + 乙认领的），不带空壳条目（空壳会走部门名单兜底另写）
        d = f"台账隔离部{_rand()}"
        mine_no, other_no = f"LM{uuid4().hex[:6]}", f"LO{uuid4().hex[:6]}"
        user_a = await self._ensure_user(db_session, "管理员甲")
        user_b = await self._ensure_user(db_session, "管理员乙")
        db_session.add_all([
            TrainingRosterProfile(
                employee_number=mine_no, name="甲品种人", department=d,
                position="操作工", status="在职", work_status="在岗",
            ),
            TrainingRosterProfile(
                employee_number=other_no, name="乙品种人", department=d,
                position="操作工", status="在职", work_status="在岗",
            ),
        ])
        rec = SopTrainingRecord(
            year="2026", file_name=f"台账隔离文件{_rand()}", initiator_department=d,
            involved_departments=json.dumps([d], ensure_ascii=False),
        )
        db_session.add(rec)
        await db_session.flush()
        e_mine = SopTrainingEntry(
            record_id=str(rec.id), department=d, session_name="甲场",
            training_date=date(2026, 12, 10),
            created_by=user_a.id,
            personnel=json.dumps(
                [{"employee_number": mine_no, "name": "甲品种人"}], ensure_ascii=False
            ),
        )
        e_other = SopTrainingEntry(
            record_id=str(rec.id), department=d, session_name="乙场",
            training_date=date(2026, 12, 12),
            created_by=user_b.id,
            personnel=json.dumps(
                [{"employee_number": other_no, "name": "乙品种人"}], ensure_ascii=False
            ),
        )
        db_session.add_all([e_mine, e_other])
        await db_session.flush()

        result = await write_record_ledgers(
            db_session, self._ctx(d, frozenset({mine_no}), user_a),
            rec.id, date(2026, 12, 22),
        )
        assert result["entries"] == 1
        assert result["written"] == 1
        rows = (await db_session.execute(
            select(TrainingLedger).where(TrainingLedger.source_type == "sop_training")
        )).scalars().all()
        mine_rows = [r for r in rows if r.source_id == str(e_mine.id)]
        other_rows = [r for r in rows if r.source_id == str(e_other.id)]
        assert [r.employee_number for r in mine_rows] == [mine_no]
        assert other_rows == []

        # 乙的视角重写：只写乙场，甲场被跳过
        result_b = await write_record_ledgers(
            db_session, self._ctx(d, frozenset({other_no}), user_b),
            rec.id, date(2026, 12, 22),
        )
        assert result_b["entries"] == 1 and result_b["written"] == 1
        rows_b = (await db_session.execute(
            select(TrainingLedger).where(TrainingLedger.source_type == "sop_training")
        )).scalars().all()
        assert [r.employee_number for r in rows_b if r.source_id == str(e_other.id)] == [other_no]
        # 全部条目都被别的管理员认领 → 明确 422（而不是把整次写入炸掉）
        user_c = await self._ensure_user(db_session, "管理员丙")
        with pytest.raises(Exception) as exc_info:
            await write_record_ledgers(
                db_session, self._ctx(d, frozenset({mine_no, other_no}), user_c),
                rec.id, date(2026, 12, 22),
            )
        assert "其他培训管理员" in str(exc_info.value)

    async def test_update_entry_rejects_invisible(
        self, db_session: AsyncSession
    ) -> None:
        """直达条目编辑接口的可见性守卫：受限账号对其他管理员认领的默认条目
        改培训师 → 403（部门过了但条目是别人登记的——看不见碰不得）。"""
        from app.modules.hr.service.sop_training import update_sop_entry

        d, mine_no, _other_no, _e_mine, e_other, _e_first, user_a, _user_b = (
            await self._setup(db_session)
        )
        with pytest.raises(Exception) as exc_info:
            await update_sop_entry(
                db_session, self._ctx(d, frozenset({mine_no}), user_a),
                e_other.id, {"trainer": "甲训师"},
            )
        assert "其他培训管理员" in str(exc_info.value)

    async def test_placeholder_claimed_on_first_save(
        self, db_session: AsyncSession
    ) -> None:
        """空壳→有内容的首次保存认领：公共默认条目被受限管理员排上人（分场次保存）
        或单条编辑填上培训师后归他名下（created_by 落账号 ID），其他管理员从此看不见。"""
        from app.modules.hr.service.sop_training import (
            list_sop_entries,
            sync_sop_entry_sessions,
            update_sop_entry,
        )

        d = f"认领部{_rand()}"
        mine_no, other_no = f"CM{uuid4().hex[:6]}", f"CO{uuid4().hex[:6]}"
        user_a = await self._ensure_user(db_session, "管理员甲")
        user_b = await self._ensure_user(db_session, "管理员乙")
        db_session.add_all([
            TrainingRosterProfile(
                employee_number=mine_no, name="甲品种人", department=d,
                position="操作工", status="在职", work_status="在岗",
            ),
        ])
        rec = SopTrainingRecord(
            year="2026", file_name=f"认领文件{_rand()}", initiator_department=d,
            involved_departments=json.dumps([d], ensure_ascii=False),
        )
        db_session.add(rec)
        await db_session.flush()
        default = SopTrainingEntry(record_id=str(rec.id), department=d)
        db_session.add(default)
        await db_session.flush()

        # 分场次保存排上人 → 认领归甲
        await sync_sop_entry_sessions(
            db_session, self._ctx(d, frozenset({mine_no}), user_a), str(rec.id), {
                "department": d,
                "sessions": [{"entry_id": str(default.id), "session_name": None,
                              "classification": None, "manual_employee_numbers": [mine_no]}],
            })
        await db_session.refresh(default)
        assert default.created_by == user_a.id
        # 乙（另一个受限管理员）列表里看不见它了
        rows_b = await list_sop_entries(
            db_session, self._ctx(d, frozenset({other_no}), user_b), None, d, None,
        )
        assert str(default.id) not in {r["id"] for r in rows_b}

        # 乙再建自己的默认条目、单条编辑填培训师 → 认领归乙
        own = SopTrainingEntry(record_id=str(rec.id), department=d)
        db_session.add(own)
        await db_session.flush()
        await update_sop_entry(
            db_session, self._ctx(d, frozenset({other_no}), user_b), own.id,
            {"trainer": "乙训师"},
        )
        await db_session.refresh(own)
        assert own.created_by == user_b.id

    async def test_unrestricted_register_keeps_entry_public(
        self, db_session: AsyncSession
    ) -> None:
        """全量账号登记不认领：条目恒公共，每个受限管理员都看得到——人员名单仍按
        各自可见工号集屏蔽（品种只收窄人，2026-12-24 口径）。"""
        from app.modules.hr.service.sop_training import (
            list_sop_entries,
            sync_sop_entry_sessions,
        )

        d = f"公共部{_rand()}"
        mine_no, other_no = f"PM{uuid4().hex[:6]}", f"PO{uuid4().hex[:6]}"
        user_a = await self._ensure_user(db_session, "管理员甲")
        user_b = await self._ensure_user(db_session, "管理员乙")
        db_session.add_all([
            TrainingRosterProfile(
                employee_number=mine_no, name="甲品种人", department=d,
                position="操作工", status="在职", work_status="在岗",
            ),
            TrainingRosterProfile(
                employee_number=other_no, name="乙品种人", department=d,
                position="操作工", status="在职", work_status="在岗",
            ),
        ])
        rec = SopTrainingRecord(
            year="2026", file_name=f"公共文件{_rand()}", initiator_department=d,
            involved_departments=json.dumps([d], ensure_ascii=False),
        )
        db_session.add(rec)
        await db_session.flush()
        default = SopTrainingEntry(record_id=str(rec.id), department=d)
        db_session.add(default)
        await db_session.flush()

        # 全量账号给默认条目排上人（甲可见的人 + 乙可见的人）
        await sync_sop_entry_sessions(db_session, self._full_ctx(), str(rec.id), {
            "department": d,
            "sessions": [{"entry_id": str(default.id), "session_name": None,
                          "classification": None,
                          "manual_employee_numbers": [mine_no, other_no]}],
        })
        await db_session.refresh(default)
        # 全量登记不认领：created_by 仍为空
        assert default.created_by is None
        # 两个受限管理员都看得见这条公共条目，人员各按自己的可见集屏蔽
        rows_a = await list_sop_entries(
            db_session, self._ctx(d, frozenset({mine_no}), user_a), None, d, None,
        )
        assert [r["id"] for r in rows_a] == [str(default.id)]
        assert [p["employee_number"] for p in rows_a[0]["personnel"]] == [mine_no]
        rows_b = await list_sop_entries(
            db_session, self._ctx(d, frozenset({other_no}), user_b), None, d, None,
        )
        assert [r["id"] for r in rows_b] == [str(default.id)]
        assert [p["employee_number"] for p in rows_b[0]["personnel"]] == [other_no]
