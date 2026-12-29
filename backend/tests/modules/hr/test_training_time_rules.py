"""培训时间规则测试（2026-12-23 用户口径，SOP 培训 + 厂级培训）。

三条规则：
1. 面授可选具体钟点（开始自选、结束按计划/登记的课时自动算出、可手动微调）：材料的
   「实施日期」带「日期 起—止」（如 2026.01.01 16:00—18:00），课时按时段分钟折算；
2. 纯自学：通知/评估/考核材料合并一份（厂级按「部门 × 操作人可见场次」归口、SOP 按勾选
   合并），签到表每场/每日一份，培训时间写各场日期的最早～最晚区间，每份签到表时间一致；
3. 双模式（面授+自学，厂级独有）：另选的自学时间写进全部材料（「面授：…；自学：…」），
   不触发任何场次功能；批次/场次没选钟点时面授回落按课时从 08:00 推。

共享开发库有真实名单，部门/姓名/文件名一律随机唯一值隔离，断言围绕自己造的数据做成员式判断。
"""

import json
import zipfile
from datetime import date
from io import BytesIO
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import (
    FactoryTrainingDeptRecord,
    SopTrainingEntry,
    SopTrainingRecord,
    TrainingRosterProfile,
)
from app.modules.hr.service.training_time_text import (
    TrainingTimeValueError,
    clean_time_of_day,
    dual_mode_text,
    face_time_text,
    normalize_self_study_dates,
    self_study_range_text,
    validate_time_pair,
)
from tests.modules.hr.test_factory_level1_assessment import _QA_QUESTIONS, _docx_text
from tests.modules.hr.test_factory_training import (
    _add_plan_item,
    _add_profile,
    _add_role_config,
    _unique_dept,
)

_BATCHES = "/api/v1/hr/factory-training/batches"


def _rand() -> str:
    return uuid4().hex[:8]


def _zip_files(content: bytes) -> dict[str, bytes]:
    """zip 响应体 → {文件名: 字节}。"""
    with zipfile.ZipFile(BytesIO(content)) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def _docx_texts(files: dict[str, bytes]) -> dict[str, str]:
    """zip 里每份 docx 的全文（段落 + 表格单元格）。"""
    return {name: _docx_text(data) for name, data in files.items()}


# ─── 时间文本/校验：纯函数 ───


class TestTrainingTimeTextUnit:
    def test_self_study_range_text(self) -> None:
        """自学区间文本：单日只写单日；多日写「最早～最晚」（2026.01.01～2026.01.03），不补钟点。"""
        assert self_study_range_text([date(2026, 1, 1)]) == "2026.01.01"
        assert self_study_range_text([date(2026, 1, 3), date(2026, 1, 1), date(2026, 1, 2)]) == (
            "2026.01.01～2026.01.03"
        )

    def test_face_time_text(self) -> None:
        """面授场次文本：选了钟点写「日期 起—止」，没选只写日期。"""
        assert face_time_text(date(2026, 1, 1), "16:00", "18:00") == "2026.01.01 16:00—18:00"
        assert face_time_text(date(2026, 1, 1), None, None) == "2026.01.01"

    def test_dual_mode_text(self) -> None:
        """双模式全文：「面授：日期 起—止；自学：区间」；自学没选只写面授段。"""
        assert dual_mode_text(
            date(2026, 1, 1), "16:00", "18:00",
            [date(2026, 1, 2), date(2026, 1, 5)],
        ) == "面授：2026.01.01 16:00—18:00；自学：2026.01.02～2026.01.05"
        assert dual_mode_text(date(2026, 1, 1), "16:00", "18:00", None) == (
            "面授：2026.01.01 16:00—18:00"
        )

    def test_clean_time_of_day_rules(self) -> None:
        """钟点入参只认 HH:mm（24 小时制）：空=清除，非法（9:00、25:00）报错；结束早于开始报错。"""
        assert clean_time_of_day(None, "x") is None
        assert clean_time_of_day("  ", "x") is None
        assert clean_time_of_day("16:00", "x") == "16:00"
        with pytest.raises(TrainingTimeValueError):
            clean_time_of_day("9:00", "开始时间")
        with pytest.raises(TrainingTimeValueError):
            clean_time_of_day("25:00", "开始时间")
        with pytest.raises(TrainingTimeValueError):
            validate_time_pair("18:00", "16:00")
        validate_time_pair("16:00", "18:00")  # 正常序不报错

    def test_normalize_self_study_dates(self) -> None:
        """自学时间入参：升序去重、超两个只留首尾（区间语义）；非法日期报错；空=清除。"""
        assert normalize_self_study_dates(["2026-01-05", "2026-01-02"]) == [
            date(2026, 1, 2), date(2026, 1, 5),
        ]
        assert normalize_self_study_dates(["2026-01-05"]) == [date(2026, 1, 5)]
        assert normalize_self_study_dates(["2026-01-01", "2026-01-09", "2026-01-05"]) == [
            date(2026, 1, 1), date(2026, 1, 9),
        ]
        assert normalize_self_study_dates([]) is None
        with pytest.raises(TrainingTimeValueError):
            normalize_self_study_dates(["不是日期"])


# ─── 生成器：自学区间 / 双模式两段 / date_text 覆盖 ───


class TestGeneratorTimeFields:
    def _notif(self, **kw: Any) -> str:
        from app.modules.hr.schemas import TrainingNotificationInput
        from app.modules.hr.service.notification_document_generator import (
            generate_training_notification,
        )
        buf = generate_training_notification(TrainingNotificationInput(
            department="甲部门", training_date=date(2026, 1, 1), subject="主题",
            trainee_names=["张三"], **kw,
        ))
        return _docx_text(buf.getvalue())

    def test_notification_self_study_range_slot(self) -> None:
        """自学区间槽位：time_slots 带 date_end 渲染「2026.01.01～2026.01.03」，不写钟点。"""
        text = self._notif(time_slots=[{
            "date": "2026-01-01", "date_end": "2026-01-03", "start": "", "end": "",
        }])
        assert "2026.01.01～2026.01.03" in text
        assert "08:00" not in text

    def test_notification_dual_mode_with_self_range(self) -> None:
        """双模式：面授带钟点、自学区间拼「面授：…；自学：…」，课时仅按面授时段算。"""
        text = self._notif(
            face_date=date(2026, 1, 1),
            face_to_face_time_start="16:00",
            face_to_face_time_end="18:00",
            self_study_date=date(2026, 1, 2),
            self_study_date_end=date(2026, 1, 5),
        )
        assert "面授：2026.01.01 16:00—18:00；自学：2026.01.02～2026.01.05" in text
        assert "2小时" in text

    def test_signin_dual_mode_and_range(self) -> None:
        """签到表与通知同一套时间写法：面授/自学字段、date_end 区间都认。"""
        from app.modules.hr.schemas import TrainingSignInSheetInput
        from app.modules.hr.service.signin_document_generator import (
            generate_training_sign_in_sheet,
        )
        dual = generate_training_sign_in_sheet(TrainingSignInSheetInput(
            training_date=date(2026, 1, 1), department="甲部门", topic="主题",
            employee_names=["张三"],
            face_date=date(2026, 1, 1), face_to_face_time_start="16:00",
            face_to_face_time_end="18:00",
            self_study_date=date(2026, 1, 2), self_study_date_end=date(2026, 1, 5),
        ))
        assert "面授：2026.01.01 16:00—18:00；自学：2026.01.02～2026.01.05" in _docx_text(dual.getvalue())
        ranged = generate_training_sign_in_sheet(TrainingSignInSheetInput(
            training_date=date(2026, 1, 1), department="甲部门", topic="主题",
            employee_names=["张三"],
            time_slots=[{"date": "2026-01-01", "date_end": "2026-01-03", "start": "", "end": ""}],
        ))
        assert "2026.01.01～2026.01.03" in _docx_text(ranged.getvalue())

    def test_evaluation_and_qa_date_text_override(self) -> None:
        """评估表/问答记录表：date_text 设置时「实施日期」原样写全文，缺省回落只写日期（旧口径）。"""
        from app.modules.hr.service.evaluation_document_generator import (
            TrainingEvaluationInput,
            generate_training_evaluation,
        )
        from app.modules.hr.service.qa_record_generator import generate_qa_record

        ev = generate_training_evaluation(TrainingEvaluationInput(
            subject="主题", training_date=date(2026, 1, 1),
            date_text="2026.01.01 16:00—18:00", trainee_names=["张三"],
        ))
        assert "2026.01.01 16:00—18:00" in _docx_text(ev.getvalue())

        qa = generate_qa_record(
            training_content="主题", training_date=date(2026, 1, 1),
            date_text="2026.01.01 16:00—18:00", trainee_names=["张三"],
        )
        assert "2026.01.01 16:00—18:00" in _docx_text(qa.getvalue())

        # 缺省：只写培训日期（旧行为不变）
        ev_plain = generate_training_evaluation(TrainingEvaluationInput(
            subject="主题", training_date=date(2026, 1, 1), trainee_names=["张三"],
        ))
        assert "2026.01.01" in _docx_text(ev_plain.getvalue())


# ─── 厂级：纯自学材料合并（部门一套 + 每场一份签到表） ───


class TestFactorySelfStudyMaterials:
    """纯自学（计划培训方式=自学）的厂级二级材料：通知/评估/考核按「部门 × 操作人可见
    场次」合并一份，签到表每场一份，全部材料培训时间写各场日期的最早～最晚区间。"""

    async def _make_batch(
        self, db_session: AsyncSession, client: AsyncClient, *,
        assessment_method: str | None = None,
    ) -> tuple[str, str, TrainingRosterProfile, TrainingRosterProfile]:
        """建一批培训方式=自学的批次（转训部门有一名真实培训师进角色配置、两名学员），
        返回 (批次, 部门, 学员甲, 学员乙)。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member_a = await _add_profile(db_session, name=f"学甲{_rand()}", department=d_train)
        member_b = await _add_profile(db_session, name=f"学乙{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        fields: dict[str, Any] = {"training_method": "自学"}
        if assessment_method:
            fields["assessment_method"] = assessment_method
        _, item = await _add_plan_item(db_session, content_and_textbook=f"自学合并{_rand()}", **fields)
        res = await client.post(_BATCHES, json={
            "year": 2026, "subject": f"自学合并{_rand()}",
            "initiator_department": d_init, "plan_item_id": str(item.id),
            "level1_date": "2026-12-01",
        })
        assert res.status_code == 201, res.text
        return res.json()["data"]["id"], d_train, member_a, member_b

    async def _sync_sessions(
        self, client: AsyncClient, batch_id: str, dept: str, rows: list[dict[str, Any]],
    ) -> None:
        """整批保存某部门的场次（行字段透传：日期/标签/点选/钟点/部门级自学时间）。"""
        res = await client.put(f"{_BATCHES}/{batch_id}/dept-sessions", json={
            "department": dept, "sessions": rows,
        })
        assert res.status_code == 200, res.text

    @pytest.mark.asyncio
    async def test_self_study_merges_per_department_with_session_signins(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """自学批次两场都登记后打包：部门一套（通知/评估/问答记录表各 1 份、人员=两场并集）
        + 每场一份签到表（各场自己的名单），全部材料培训时间写「最早～最晚」区间、
        每份签到表时间一致，签到表文件名带场次名区分。"""
        batch_id, dept, member_a, member_b = await self._make_batch(
            db_session, client, assessment_method="问答",
        )
        detail = (await client.get(f"{_BATCHES}/{batch_id}")).json()["data"]
        default_id = next(r["id"] for r in detail["records"] if r["department"] == dept)
        # 批次考核题目（问答）：合并的问答记录表用这套题
        res = await client.put(f"{_BATCHES}/{batch_id}/questions", json={"questions": _QA_QUESTIONS})
        assert res.status_code == 200, res.text
        await self._sync_sessions(client, batch_id, dept, [
            {"record_id": default_id, "training_date": "2026-12-10",
             "manual_employee_numbers": [member_a.employee_number]},
            {"session_name": "第二批", "training_date": "2026-12-20",
             "manual_employee_numbers": [member_b.employee_number]},
        ])

        res = await client.post(f"{_BATCHES}/{batch_id}/materials")
        assert res.status_code == 200, res.text
        files = _zip_files(res.content)
        texts = _docx_texts(files)
        # 部门一套：通知/评估/问答各 1 份，签到表每场 1 份（多场带场次名；存量默认场次保留原名）
        assert sorted(files) == sorted([
            f"{dept}/培训通知.docx",
            f"{dept}/培训效果评估表.docx",
            f"{dept}/问答实操记录表.docx",
            f"{dept}/培训签到表（默认场次）.docx",
            f"{dept}/培训签到表（第二批）.docx",
        ])
        range_text = "2026.12.10～2026.12.20"
        notif = texts[f"{dept}/培训通知.docx"]
        assert range_text in notif
        # 合并的培训对象：两场都是点选 → 「X部门 指定人员」（给了全文时通知不列人名）
        assert f"{dept} 指定人员" in notif
        # 每份签到表时间一致：都写同一个区间，名单各场自己的
        sign_a = texts[f"{dept}/培训签到表（默认场次）.docx"]
        sign_b = texts[f"{dept}/培训签到表（第二批）.docx"]
        assert range_text in sign_a and range_text in sign_b
        assert member_a.name in sign_a and member_b.name not in sign_a
        assert member_b.name in sign_b and member_a.name not in sign_b
        # 合并的问答记录表：并集名单、同一区间
        qa = texts[f"{dept}/问答实操记录表.docx"]
        assert range_text in qa
        assert member_a.name in qa and member_b.name in qa

    @pytest.mark.asyncio
    async def test_self_study_excludes_dept_trainers_from_signin_and_stats(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """二级培训师不当自学学员（2026-12-23 用户补充口径）：生成时按当前培训师剔除——
        快照里带着培训师的存量场次（培训师是登记之后才选上的），签到表名单与合并的
        问答记录表/评估统计都不含培训师本人。"""
        batch_id, dept, member_a, member_b = await self._make_batch(
            db_session, client, assessment_method="问答",
        )
        detail = (await client.get(f"{_BATCHES}/{batch_id}")).json()["data"]
        default_id = next(r["id"] for r in detail["records"] if r["department"] == dept)
        await self._sync_sessions(client, batch_id, dept, [
            {"record_id": default_id, "training_date": "2026-12-10",
             "manual_employee_numbers": [member_a.employee_number, member_b.employee_number]},
        ])
        # 存量场景：培训师是保存后才选上的，快照里直接带着培训师本人
        record = (await db_session.execute(
            select(FactoryTrainingDeptRecord).where(
                FactoryTrainingDeptRecord.id == default_id,
            )
        )).scalar_one()
        trainer = record.trainers[0]
        record.trainees = [
            *record.trainees,
            {"employee_number": trainer["employee_number"], "name": trainer["name"]},
        ]
        await db_session.commit()

        res = await client.post(f"{_BATCHES}/{batch_id}/materials")
        assert res.status_code == 200, res.text
        texts = _docx_texts(_zip_files(res.content))
        sign = texts[f"{dept}/培训签到表.docx"]
        qa = texts[f"{dept}/问答实操记录表.docx"]
        assert member_a.name in sign and member_b.name in sign
        assert trainer["name"] not in sign  # 培训师不出现在自学签到表上
        assert trainer["name"] not in qa  # 评估统计/考核名单同口径，不含培训师

    @pytest.mark.asyncio
    async def test_self_study_single_session_export_is_department_set(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """自学模式行内「生成材料」也出该部门整套（根目录平铺）；单场签到表不带场次名后缀。"""
        batch_id, dept, member_a, _member_b = await self._make_batch(db_session, client)
        detail = (await client.get(f"{_BATCHES}/{batch_id}")).json()["data"]
        default_id = next(r["id"] for r in detail["records"] if r["department"] == dept)
        await self._sync_sessions(client, batch_id, dept, [
            {"record_id": default_id, "training_date": "2026-12-10",
             "manual_employee_numbers": [member_a.employee_number]},
        ])
        res = await client.post(f"{_BATCHES}/{batch_id}/records/{default_id}/materials")
        assert res.status_code == 200, res.text
        files = _zip_files(res.content)
        assert sorted(files) == sorted([
            "培训通知.docx", "培训签到表.docx", "培训效果评估表.docx",
        ])
        assert "2026.12.10" in _docx_texts(files)["培训通知.docx"]

    @pytest.mark.asyncio
    async def test_self_study_session_rejects_bad_clock_time(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """场次行传了非法钟点（非 HH:mm）保存被 422 拦下——钟点校验不按培训方式放水。"""
        batch_id, dept, member_a, _member_b = await self._make_batch(db_session, client)
        detail = (await client.get(f"{_BATCHES}/{batch_id}")).json()["data"]
        default_id = next(r["id"] for r in detail["records"] if r["department"] == dept)
        res = await client.put(f"{_BATCHES}/{batch_id}/dept-sessions", json={
            "department": dept,
            "sessions": [{"record_id": default_id, "training_date": "2026-12-10",
                          "manual_employee_numbers": [member_a.employee_number],
                          "time_start": "9:00"}],
        })
        assert res.status_code == 422, res.text
        assert "HH:mm" in res.json()["message"]


# ─── 厂级：面授钟点 / 双模式自学时间 ───


class TestFactoryFaceTimeSlots:
    async def _make_batch(
        self, db_session: AsyncSession, client: AsyncClient, *, training_method: str,
        duration_hours: float | None = None,
    ) -> tuple[str, str, TrainingRosterProfile, TrainingRosterProfile]:
        """建一批指定培训方式的批次（转训部门有一名真实培训师进角色配置、两名学员），
        返回 (批次, 转训部门, 学员甲, 学员乙)。"""
        d_train, d_init = _unique_dept("提炼"), _unique_dept("安环")
        trainer = await _add_profile(db_session, name=f"训师{_rand()}", department=d_train)
        member_a = await _add_profile(db_session, name=f"学甲{_rand()}", department=d_train)
        member_b = await _add_profile(db_session, name=f"学乙{_rand()}", department=d_train)
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        await _add_role_config(db_session, display_department=d_train, trainer=trainer.name)
        fields: dict[str, Any] = {"training_method": training_method}
        if duration_hours is not None:
            fields["duration_hours"] = duration_hours
        _, item = await _add_plan_item(db_session, content_and_textbook=f"钟点{_rand()}", **fields)
        res = await client.post(_BATCHES, json={
            "year": 2026, "subject": f"钟点{_rand()}",
            "initiator_department": d_init, "plan_item_id": str(item.id),
            "level1_date": "2026-12-01",
        })
        assert res.status_code == 201, res.text
        return res.json()["data"]["id"], d_train, member_a, member_b

    async def _register_session(
        self, client: AsyncClient, batch_id: str, dept: str,
        member: TrainingRosterProfile, *,
        time_start: str | None = None, time_end: str | None = None,
        self_study_dates: list[str] | None = None,
    ) -> str:
        """登记该部门唯一一场（更新自动生成的默认场次，点选一个学员），可带钟点/部门级
        自学时间，返回场次记录 ID。"""
        detail = (await client.get(f"{_BATCHES}/{batch_id}")).json()["data"]
        default_id = next(r["id"] for r in detail["records"] if r["department"] == dept)
        row: dict[str, Any] = {
            "record_id": default_id,
            "training_date": "2026-12-10",
            "manual_employee_numbers": [member.employee_number],
        }
        if time_start is not None:
            row["time_start"] = time_start
        if time_end is not None:
            row["time_end"] = time_end
        payload: dict[str, Any] = {"department": dept, "sessions": [row]}
        if self_study_dates is not None:
            payload["self_study_dates"] = self_study_dates
        res = await client.put(f"{_BATCHES}/{batch_id}/dept-sessions", json=payload)
        assert res.status_code == 200, res.text
        detail = (await client.get(f"{_BATCHES}/{batch_id}")).json()["data"]
        return next(r["id"] for r in detail["records"] if r["department"] == dept)

    async def _record_materials(
        self, client: AsyncClient, batch_id: str, record_id: str,
    ) -> dict[str, str]:
        """单场材料（根目录平铺）的 docx 全文。"""
        res = await client.post(f"{_BATCHES}/{batch_id}/records/{record_id}/materials")
        assert res.status_code == 200, res.text
        return _docx_texts(_zip_files(res.content))

    @pytest.mark.asyncio
    async def test_face_session_writes_clock_times(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """面授场次选了钟点：通知/签到/评估的实施日期写「日期 起—止」，课时按时段折算（2小时）。"""
        batch_id, dept, member_a, _b = await self._make_batch(
            db_session, client, training_method="面授", duration_hours=2,
        )
        record_id = await self._register_session(
            client, batch_id, dept, member_a, time_start="16:00", time_end="18:00",
        )
        texts = await self._record_materials(client, batch_id, record_id)
        assert "2026.12.10 16:00—18:00" in texts["培训通知.docx"]
        assert "2小时" in texts["培训通知.docx"]
        assert "2026.12.10 16:00—18:00" in texts["培训签到表.docx"]
        assert "2026.12.10 16:00—18:00" in texts["培训效果评估表.docx"]

    @pytest.mark.asyncio
    async def test_face_session_without_times_keeps_date_only(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """面授场次没选钟点：沿用旧口径只写日期——二级不替管理员虚构 08:00 时段。"""
        batch_id, dept, member_a, _b = await self._make_batch(
            db_session, client, training_method="面授", duration_hours=2,
        )
        record_id = await self._register_session(client, batch_id, dept, member_a)
        texts = await self._record_materials(client, batch_id, record_id)
        notif = texts["培训通知.docx"]
        assert "2026.12.10" in notif
        assert "08:00" not in notif and "16:00" not in notif

    @pytest.mark.asyncio
    async def test_dual_mode_session_writes_both_segments(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """双模式场次：面授钟点 + 部门级自学时间都写进材料（面授：…；自学：…）；
        自学时间只写材料，不产生任何场次功能（该部门仍只有登记的这场）。"""
        batch_id, dept, member_a, _b = await self._make_batch(
            db_session, client, training_method="面授+自学", duration_hours=2,
        )
        record_id = await self._register_session(
            client, batch_id, dept, member_a,
            time_start="16:00", time_end="18:00",
            self_study_dates=["2026-12-03", "2026-12-04"],
        )
        detail = (await client.get(f"{_BATCHES}/{batch_id}")).json()["data"]
        dept_records = [r for r in detail["records"] if r["department"] == dept]
        assert len(dept_records) == 1  # 自学时间不添加场次
        texts = await self._record_materials(client, batch_id, record_id)
        both = "面授：2026.12.10 16:00—18:00；自学：2026.12.03～2026.12.04"
        assert both in texts["培训通知.docx"]
        assert both in texts["培训签到表.docx"]
        assert both in texts["培训效果评估表.docx"]

    @pytest.mark.asyncio
    async def test_dual_mode_falls_back_to_plan_hours_and_session_date(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """双模式没选钟点/自学时间：面授按计划课时从 08:00 推（与一级同一口径）、自学回落该场日期。"""
        batch_id, dept, member_a, _b = await self._make_batch(
            db_session, client, training_method="自学+面授",
        )
        record_id = await self._register_session(client, batch_id, dept, member_a)
        texts = await self._record_materials(client, batch_id, record_id)
        assert "面授：2026.12.10 08:00—12:00；自学：2026.12.10" in texts["培训通知.docx"]

    @pytest.mark.asyncio
    async def test_level1_picked_times_and_self_range(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """一级材料：批次上选了面授钟点（结束没存按课时推）与双模式自学时间时用选的；
        课时按钟点折算写进通知与评估表。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        _, item = await _add_plan_item(
            db_session, content_and_textbook=f"一级钟点{_rand()}",
            training_method="面授+自学", duration_hours=1.5,
        )
        res = await client.post(_BATCHES, json={
            "year": 2026, "subject": f"一级钟点{_rand()}",
            "initiator_department": d_init, "plan_item_id": str(item.id),
            "level1_date": "2026-12-01",
            "level1_time_start": "14:00",
            "level1_self_study_dates": ["2026-12-02", "2026-12-05"],
        })
        assert res.status_code == 201, res.text
        batch_id = res.json()["data"]["id"]
        res = await client.post(f"{_BATCHES}/{batch_id}/level1-materials")
        assert res.status_code == 200, res.text
        texts = _docx_texts(_zip_files(res.content))
        both = "面授：2026.12.01 14:00—15:30；自学：2026.12.02～2026.12.05"
        assert both in texts["培训通知.docx"]
        assert "1.5小时" in texts["培训通知.docx"]
        assert both in texts["培训效果评估表.docx"]

    @pytest.mark.asyncio
    async def test_batch_create_rejects_bad_clock_time(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """发起执行传了非法钟点（9:00）被 422 拦下，批次不落库。"""
        d_init = _unique_dept("安环")
        await _add_profile(db_session, name=f"发一{_rand()}", department=d_init)
        _, item = await _add_plan_item(
            db_session, content_and_textbook=f"一级钟点{_rand()}", training_method="面授",
        )
        res = await client.post(_BATCHES, json={
            "year": 2026, "subject": f"一级钟点{_rand()}",
            "initiator_department": d_init, "plan_item_id": str(item.id),
            "level1_date": "2026-12-01", "level1_time_start": "9:00",
        })
        assert res.status_code == 422, res.text
        assert "HH:mm" in res.json()["message"]


# ─── SOP 二级表：R 按日期分组签到 / T 时段并列 ───


class TestSopEntryTimeMaterials:
    async def _make_record(
        self, db_session: AsyncSession, *, method: str,
    ) -> SopTrainingRecord:
        """建一条登记（涉及「甲部门」），返回记录。

        complete_time 带一级培训日期（2026.01.01）：二级转训日期下限对齐厂级二级
        （2026-12-25），场次日期必须不早于它。
        """
        rec = SopTrainingRecord(
            year="2026", file_name=f"时间规则{method}{_rand()}",
            file_no=f"SOP-TT-{_rand()}", method=method, status="已提交",
            involved_departments=json.dumps(["甲部门"]), initiator_department="甲部门",
            complete_time="2026.01.01(14:00-15:00)",
        )
        db_session.add(rec)
        await db_session.flush()
        return rec

    async def _add_entry(
        self, db_session: AsyncSession, record_id: str, *, training_date: str | None = None,
        time_start: str | None = None, time_end: str | None = None, person_name: str | None = None,
        record_id_override: str | None = None, method: str | None = None,
    ) -> SopTrainingEntry:
        """给某条登记的「甲部门」加一个场次条目（可带日期/钟点/人员/培训方式）。"""
        entry = SopTrainingEntry(
            record_id=record_id_override or record_id, department="甲部门",
            training_date=date.fromisoformat(training_date) if training_date else None,
            time_start=time_start, time_end=time_end, method=method,
            personnel=json.dumps([{
                "name": person_name or f"学员{_rand()}", "employee_number": f"N{_rand()}",
            }]),
        )
        db_session.add(entry)
        await db_session.flush()
        return entry

    @pytest.mark.asyncio
    async def test_r_merged_groups_signin_by_date(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """R（自学）勾选同文件两场（日期不同）合并生成：通知/评估一份（并集、区间
        2026.01.05～2026.01.08），签到表按日期各一份、时间同区间、名单各场自己的。"""
        rec = await self._make_record(db_session, method="R")
        e1 = await self._add_entry(
            db_session, str(rec.id), training_date="2026-01-05", person_name="自甲",
        )
        e2 = await self._add_entry(
            db_session, str(rec.id), training_date="2026-01-08", person_name="自乙",
        )

        res = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials",
            json={"ids": [str(e1.id), str(e2.id)]},
        )
        assert res.status_code == 200, res.text
        files = _zip_files(res.content)
        texts = _docx_texts(files)
        assert sorted(files) == sorted([
            "培训通知.docx", "培训效果评估表.docx",
            "培训签到表（2026.01.05）.docx", "培训签到表（2026.01.08）.docx",
        ])
        range_text = "2026.01.05～2026.01.08"
        assert range_text in texts["培训通知.docx"]
        assert range_text in texts["培训签到表（2026.01.05）.docx"]
        assert range_text in texts["培训签到表（2026.01.08）.docx"]
        assert "自甲" in texts["培训签到表（2026.01.05）.docx"]
        assert "自乙" not in texts["培训签到表（2026.01.05）.docx"]
        assert "自乙" in texts["培训签到表（2026.01.08）.docx"]

    @pytest.mark.asyncio
    async def test_r_same_date_cross_file_merges_one_signin(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """R（自学）跨文件勾选同一天的两条：合并出一份签到表（并集名单），单组不带日期后缀；
        区间退化为单日。"""
        rec_a = await self._make_record(db_session, method="R")
        rec_b = await self._make_record(db_session, method="R")
        e1 = await self._add_entry(
            db_session, str(rec_a.id), training_date="2026-01-05", person_name="文甲",
        )
        e2 = await self._add_entry(
            db_session, str(rec_b.id), training_date="2026-01-05", person_name="文乙",
        )
        res = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials",
            json={"ids": [str(e1.id), str(e2.id)]},
        )
        assert res.status_code == 200, res.text
        files = _zip_files(res.content)
        texts = _docx_texts(files)
        assert sorted(files) == sorted([
            "培训通知.docx", "培训签到表.docx", "培训效果评估表.docx",
        ])
        assert "2026.01.05" in texts["培训通知.docx"]
        sign = texts["培训签到表.docx"]
        assert "文甲" in sign and "文乙" in sign  # 同日并集一份

    @pytest.mark.asyncio
    async def test_t_merged_joins_time_slots(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """T（面授）勾选两场各带钟点：合并一套，实施日期写两个时段「；」并列，课时按合计折算。"""
        rec = await self._make_record(db_session, method="T")
        e1 = await self._add_entry(
            db_session, str(rec.id), training_date="2026-01-05",
            time_start="16:00", time_end="18:00", person_name="面甲",
        )
        e2 = await self._add_entry(
            db_session, str(rec.id), training_date="2026-01-08",
            time_start="09:00", time_end="11:00", person_name="面乙",
        )
        res = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials",
            json={"ids": [str(e1.id), str(e2.id)]},
        )
        assert res.status_code == 200, res.text
        texts = _docx_texts(_zip_files(res.content))
        notif = texts["培训通知.docx"]
        assert "2026.01.05 16:00—18:00；2026.01.08 09:00—11:00" in notif
        assert "4小时" in notif  # 两个时段合计 4 小时

    @pytest.mark.asyncio
    async def test_t_override_on_r_record_generates_face_materials(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """培训方式按场次自选（2026-12-29）：登记是 R（自学），场次覆盖成 T（面授）后
        按面授分支出材料——签到表单份不按日期拆、实施日期写时段；与跟随 R 的场次
        混选合并生成被 422 拦下。"""
        rec = await self._make_record(db_session, method="R")
        e_face = await self._add_entry(
            db_session, str(rec.id), training_date="2026-01-05",
            time_start="16:00", time_end="18:00", person_name="面授员", method="T",
        )
        res = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials",
            json={"ids": [str(e_face.id)]},
        )
        assert res.status_code == 200, res.text
        files = _zip_files(res.content)
        texts = _docx_texts(files)
        # T（面授）分支：签到表单份（不按日期拆成「培训签到表（日期）」）、通知写时段
        assert "培训签到表.docx" in files
        assert not any(name.startswith("培训签到表（") for name in files)
        assert "2026.01.05 16:00—18:00" in texts["培训通知.docx"]

        # 混选（覆盖 T 的 + 跟随 R 的）→ 422 拦下，提示分开勾选
        e_self = await self._add_entry(
            db_session, str(rec.id), training_date="2026-01-08", person_name="自学员",
        )
        mixed = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials",
            json={"ids": [str(e_face.id), str(e_self.id)]},
        )
        assert mixed.status_code == 422, mixed.text
        assert "培训方式不一致" in mixed.json()["message"]

    @pytest.mark.asyncio
    async def test_entry_sessions_persist_and_validate_clock_time(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """安排场次保存 T 场次的钟点（存库回显）；非法钟点 400 拦下。"""
        rec = await self._make_record(db_session, method="T")
        res = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": "甲部门", "sessions": [{
                "training_date": "2026-01-05", "time_start": "16:00", "time_end": "18:00",
            }]},
        )
        assert res.status_code == 200, res.text
        entry = res.json()["data"]["entries"][0]
        assert entry["time_start"] == "16:00" and entry["time_end"] == "18:00"

        bad = await client.put(
            f"/api/v1/hr/sop-training-records/{rec.id}/entry-sessions",
            json={"department": "甲部门", "sessions": [{
                "training_date": "2026-01-06", "time_start": "9:00",
            }]},
        )
        assert bad.status_code == 400, bad.text
        assert "HH:mm" in bad.json()["message"]


# ─── SOP 总表：材料培训时间取「课时/完成时间」 ───


class TestSopMasterTimeSource:
    async def _make_master(
        self, db_session: AsyncSession, *, method: str, complete_time: str | None,
        training_date: str | None = None,
    ) -> SopTrainingRecord:
        """建一条登记（发起部门有一名在册学员），返回记录。"""
        dept = f"总表时间部{_rand()}"
        db_session.add(TrainingRosterProfile(
            name=f"在册{_rand()}", employee_number=f"N{_rand()}", department=dept,
            position="工程师", status="在职",
        ))
        await db_session.flush()
        rec = SopTrainingRecord(
            year="2026", file_name=f"总表时间{_rand()}", file_no=f"SOP-TT-{_rand()}",
            method=method, assessment_method="阅读并理解",
            complete_time=complete_time, training_date=training_date,
            involved_departments=json.dumps([dept]), status="已提交",
            initiator_department=dept,
        )
        db_session.add(rec)
        await db_session.flush()
        return rec

    async def _notif_text(self, client: AsyncClient, rec: SopTrainingRecord) -> str:
        res = await client.post(f"/api/v1/hr/sop-training-records/{rec.id}/materials")
        assert res.status_code == 200, res.text
        return _docx_texts(_zip_files(res.content))["培训通知.docx"]

    @pytest.mark.asyncio
    async def test_t_uses_complete_time_range(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """T（面授）：取登记「课时」的日期+时段——实施日期写「日期 起—止」、课时按分钟折算，
        不再写生成当天。"""
        today_dot = date.today().strftime("%Y.%m.%d")
        rec = await self._make_master(
            db_session, method="T", complete_time="2026.01.05(09:00-11:00)",
        )
        notif = await self._notif_text(client, rec)
        assert "2026.01.05 09:00—11:00" in notif
        assert "2小时" in notif
        assert today_dot not in notif

    @pytest.mark.asyncio
    async def test_r_uses_complete_date_not_today(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """R（自学）：取登记「完成时间」日期，只写日期不记钟点。"""
        today_dot = date.today().strftime("%Y.%m.%d")
        rec = await self._make_master(
            db_session, method="R", complete_time="2026.01.10",
        )
        notif = await self._notif_text(client, rec)
        assert "2026.01.10" in notif
        assert today_dot not in notif

    @pytest.mark.asyncio
    async def test_falls_back_to_training_date_then_today(
        self, db_session: AsyncSession, client: AsyncClient
    ) -> None:
        """课时/完成时间没填：回落登记表「培训日期」（存量的两位月日按登记年份补全）；
        再没有回落生成当天（旧行为兜底）。"""
        rec = await self._make_master(
            db_session, method="R", complete_time=None, training_date="01.05",
        )
        notif = await self._notif_text(client, rec)
        assert "2026.01.05" in notif

        today_dot = date.today().strftime("%Y.%m.%d")
        rec_today = await self._make_master(
            db_session, method="R", complete_time=None, training_date=None,
        )
        notif_today = await self._notif_text(client, rec_today)
        assert today_dot in notif_today
