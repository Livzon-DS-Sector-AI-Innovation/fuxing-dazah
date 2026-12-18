"""培训材料里的日期写法：数据格的日期统一写成 2026.12.08（不再出现 2026-12-08）。

业务背景（12-08 用户）：生成的培训资料里日期写法混杂——培训通知 / 签到表的培训日期是
2026-12-08，效果评估表是 2026.12.08，新员工培训记录的报到日期是 2026-12-08。统一成
效果评估表的点分写法。例外是培训通知落款的签发日期：纸质表单的落款行本身就是
「年/Y　月/M　日/D」的固定结构，保持「2026年12月08日」。

各生成器用仓库默认模板直接出文档，核对文档里实际写出来的字；接口层再按真实业务流
（前端传 ISO 日期）走一遍四个导出接口。
"""

import re
from datetime import date, datetime
from io import BytesIO
from typing import Any

from docx import Document
from httpx import AsyncClient

from app.modules.hr.docx_markers import iter_document_paragraphs
from app.modules.hr.service.training_person import TrainingPerson

# 文档里不该再出现的 ISO 日期（前后不接数字或连字符，避免误伤编号、电话）
ISO_DATE_RE = re.compile(r"(?<![\d-])\d{4}-\d{2}-\d{2}(?![\d-])")
HIRE_DATE = date(2026, 12, 8)
GRADUATION_DATE = date(2024, 6, 30)


def _docx_text(data: bytes) -> str:
    """docx 全文文字（正文 + 表格格子 + 页眉页脚），用于核对写出来的日期。"""
    return "\n".join(
        "".join(r.text or "" for r in p.runs) for p in iter_document_paragraphs(Document(BytesIO(data)))
    )


def _person() -> TrainingPerson:
    """一名 2026.12.08 入职、2024.06.30 毕业的培训人员名单人员（不连库，直接构造）。"""
    return TrainingPerson(
        employee_number="TD001", name="张三", department="甲部门", position="操作工",
        job_category=None, status="在职", hire_date=HIRE_DATE, education="本科",
        graduation_date=GRADUATION_DATE,
    )


def _with_marker(data: bytes, old: str, new: str) -> bytes:
    """把模板里某个标记换成另一种写法（标记被 Word 拆成多段 run，按整段重写）。"""
    doc = Document(BytesIO(data))
    for paragraph in iter_document_paragraphs(doc):
        full = "".join(r.text or "" for r in paragraph.runs)
        if old in full and paragraph.runs:
            paragraph.runs[0].text = full.replace(old, new)
            for run in paragraph.runs[1:]:
                run.text = ""
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


class TestFormatDocDate:
    def test_dates_and_iso_text_are_written_dotted(self) -> None:
        """日期对象、带时间的 datetime、接口传来的 ISO 文本，一律写成 2026.12.08（月日补零）。"""
        from app.modules.hr.docx_dates import format_doc_date

        assert format_doc_date(date(2026, 12, 8)) == "2026.12.08"
        assert format_doc_date(date(2026, 1, 5)) == "2026.01.05"
        assert format_doc_date(datetime(2026, 12, 8, 9, 30)) == "2026.12.08"
        assert format_doc_date("2026-12-08") == "2026.12.08"
        assert format_doc_date("2026-12-08 08:00") == "2026.12.08"

    def test_missing_date_is_blank_and_unknown_text_is_kept(self) -> None:
        """没有日期留空；认不出的文本原样保留（可能是人工填的说明，不能吞掉）。"""
        from app.modules.hr.docx_dates import format_doc_date

        assert format_doc_date(None) == ""
        assert format_doc_date("") == ""
        assert format_doc_date("  ") == ""
        assert format_doc_date("2024.06") == "2024.06"
        assert format_doc_date("见附件") == "见附件"


class TestNotificationAndSignInDates:
    def _notification(self, **kwargs: Any) -> str:
        from app.modules.hr.service.notification_document_generator import (
            TrainingNotificationInput,
            generate_training_notification,
        )

        fields = {"department": "甲部门", "training_date": HIRE_DATE, "subject": "测试培训"}
        return _docx_text(generate_training_notification(
            TrainingNotificationInput(**{**fields, **kwargs}),
        ).getvalue())

    def test_training_date_with_time_slot_is_dotted(self) -> None:
        """培训通知页单模式：时段里的 ISO 日期写进培训日期格时变成 2026.12.08 08:00—12:00。"""
        text = self._notification(
            time_slots=[{"date": "2026-12-08", "start": "08:00", "end": "12:00"}],
        )
        assert "2026.12.08 08:00—12:00" in text
        assert not ISO_DATE_RE.search(text)

    def test_dual_mode_dates_are_dotted(self) -> None:
        """「面授+自学」：面授和自学两个日期都是点分写法，自学仍只写日期。"""
        text = self._notification(
            training_method="面授+自学", face_date=HIRE_DATE,
            face_to_face_time_start="08:00", face_to_face_time_end="12:00",
            self_study_date=date(2026, 12, 9),
        )
        assert "面授：2026.12.08 08:00—12:00；自学：2026.12.09" in text
        assert not ISO_DATE_RE.search(text)

    def test_training_date_without_time_is_dotted(self) -> None:
        """SOP 培训打包不带时段：培训日期只写 2026.12.08（以前是 2026-12-08）。"""
        text = self._notification()
        assert "2026.12.08" in text
        assert not ISO_DATE_RE.search(text)

    def test_issue_date_keeps_year_month_day_form(self) -> None:
        """通知落款的签发日期是表单自带的「年 月 日」结构：仍写 2026年12月08日，不改成点分。"""
        text = self._notification(issue_date=date(2026, 12, 8))
        assert "2026年12月08日" in text

    def test_sign_in_sheet_training_date_is_dotted(self) -> None:
        """签到表与通知同口径：培训日期写 2026.12.08，多时段逐个转换。"""
        from app.modules.hr.schemas import TrainingSignInSheetInput
        from app.modules.hr.service.signin_document_generator import (
            generate_training_sign_in_sheet,
        )

        text = _docx_text(generate_training_sign_in_sheet(TrainingSignInSheetInput(
            training_date=HIRE_DATE, department="甲部门", topic="测试培训",
            employee_names=["李四", "王五"],
            time_slots=[
                {"date": "2026-12-08", "start": "08:00", "end": "12:00"},
                {"date": "2026-12-09", "start": "", "end": ""},
            ],
        )).getvalue())
        assert "2026.12.08 08:00—12:00；2026.12.09" in text
        assert not ISO_DATE_RE.search(text)


class TestAssessmentDocumentsDates:
    def test_evaluation_training_date_is_dotted(self) -> None:
        """效果评估表原本就是点分写法，统一后保持不变。"""
        from app.modules.hr.service.evaluation_document_generator import (
            TrainingEvaluationInput,
            generate_training_evaluation,
        )

        text = _docx_text(generate_training_evaluation(TrainingEvaluationInput(
            subject="测试培训", training_date=HIRE_DATE,
        )).getvalue())
        assert "2026.12.08" in text
        assert not ISO_DATE_RE.search(text)

    def test_qa_record_training_and_assessed_dates_are_dotted(self) -> None:
        """问答实操记录表：表头培训日期和每位受训人的考核日期都是点分写法。

        考核日期有的调用方传 ISO 文本（通知页带成绩导出），有的传日期对象（考核历史导出），
        两种都要转换；只给名单不给成绩时考核日期留空。
        """
        from app.modules.hr.service.qa_record_generator import generate_qa_record

        buf = generate_qa_record(
            training_content="测试培训", training_date=HIRE_DATE, training_department="甲部门",
            questions=[{"file_no": "SOP-1", "question": "考点", "answer": "是", "score": 10}],
            scores=[
                {"name": "李四", "assessed_date": "2026-12-08", "total_score": 10},
                {"name": "王五", "assessed_date": HIRE_DATE, "total_score": 8},
            ],
        )
        text = _docx_text(buf.getvalue())
        assert "2026.12.08" in text  # 表头培训日期
        assert not ISO_DATE_RE.search(text)
        # 记录表是「考题表 + 得分表」两张表，受训人行在第二张——两张表的行一起找
        rows = {
            name: [c.text for c in row.cells]
            for table in Document(BytesIO(buf.getvalue())).tables for row in table.rows
            for name in ("李四", "王五") if name in "".join(c.text for c in row.cells)
        }
        for name in ("李四", "王五"):
            assert "2026.12.08" in rows[name], f"{name} 的考核日期应为点分写法：{rows[name]}"

        blank = _docx_text(generate_qa_record(
            training_content="测试培训", training_date=HIRE_DATE, trainee_names=["李四"],
        ).getvalue())
        assert "{考核日期}" not in blank  # 没有成绩时考核日期清空，不留标记
        assert not ISO_DATE_RE.search(blank)

    def test_assessment_score_sheet_training_date_is_dotted(self) -> None:
        """实操考核成绩单：信息行的培训日期由接口传来的 ISO 文本写成 2026.12.08。"""
        from app.modules.hr.service.assessment_score_generator import (
            generate_assessment_score_sheet,
        )

        text = "\n".join(p.text for p in Document(BytesIO(generate_assessment_score_sheet(
            training_content="测试培训", training_date="2026-12-08", department="甲部门",
            scores=[{"name": "李四", "department": "甲部门", "score": 95}],
        ).getvalue())).paragraphs)
        assert "培训日期：2026.12.08" in text
        assert not ISO_DATE_RE.search(text)


class TestOnboardingDocumentsDates:
    def test_training_record_dates_are_dotted(self) -> None:
        """新员工培训记录：报到日期写 2026.12.08，转正日期（入职+3个月-1天）写 2027.03.07。"""
        from app.modules.hr.service.training_record_generator import (
            generate_training_record,
        )

        text = _docx_text(generate_training_record(_person()).getvalue())
        assert "2026.12.08" in text
        assert "2027.03.07" in text
        assert not ISO_DATE_RE.search(text)
        assert "{入职日期}" not in text and "+3M-1day}" not in text

    def test_onboarding_training_record_dates_are_dotted(self) -> None:
        """员工档案页的入职培训记录（另一个入口）同样是点分写法。"""
        from app.modules.hr.service.document_generator import (
            generate_onboarding_training_record,
        )

        text = _docx_text(generate_onboarding_training_record(_person()).getvalue())
        assert "2026.12.08" in text
        assert "2027.03.07" in text
        assert not ISO_DATE_RE.search(text)

    def test_work_permit_date_range_is_dotted(self) -> None:
        """上岗证：培训起止日期取计划最早和最晚一天，写成 2026.12.01 ~ 2026.12.20。"""
        from app.modules.hr.service.work_permit_generator import generate_work_permit

        text = _docx_text(generate_work_permit(_person(), training_items=[
            {"content": "SOP-A", "trainer": "张三", "plan_date": "2026-12-20"},
            {"content": "SOP-B", "trainer": "李四", "plan_date": "2026-12-01"},
        ]).getvalue())
        assert "2026.12.01 ~ 2026.12.20" in text
        assert not ISO_DATE_RE.search(text)

    def test_prejob_plan_dates_are_dotted(self) -> None:
        """岗前培训计划：毕业时间、入职日期、每条培训的计划完成期限都是点分写法。"""
        from app.modules.hr.service.prejob_document_generator import (
            generate_prejob_training_plan,
        )

        text = _docx_text(generate_prejob_training_plan(_person(), [
            {"training_category": "SOP-A", "trainer": "张三", "training_method": "面授",
             "plan_date": "2026-12-01"},
        ], "操作工").getvalue())
        assert "2024.06.30" in text  # 毕业时间
        assert "2026.12.08" in text  # 入职日期
        assert "2026.12.01" in text  # 计划完成期限
        assert not ISO_DATE_RE.search(text)


class TestRosterAndRegistrationDates:
    def test_registration_dates_are_dotted(self) -> None:
        """个人培训登记表：进公司时间、毕业时间写点分；模板里的过滤器写法照常识别。"""
        from app.modules.hr.service.training_registration_generator import (
            generate_training_registration_sync,
        )

        text = _docx_text(generate_training_registration_sync([{
            "姓名": "张三", "体现部门": "甲部门",
            "毕业时间": "2024-06-30", "入职日期": "2026-12-08",
        }]).getvalue())
        assert "2024.06.30" in text and "2026.12.08" in text
        assert not ISO_DATE_RE.search(text)
        assert "{入职日期" not in text and "{毕业时间" not in text

    def test_registration_fills_plain_date_marker(self) -> None:
        """自定义模板把日期标记写成不带过滤器的 {入职日期}：也要填上，不把标记露在导出里。"""
        from app.modules.hr.service.training_registration_generator import (
            generate_training_registration_sync,
        )
        from app.modules.hr.template_utils import find_hr_template_bytes

        template = _with_marker(find_hr_template_bytes("training_registration"), " customDate:'YYYY.MM.DD'", "")
        text = _docx_text(generate_training_registration_sync([{
            "姓名": "张三", "体现部门": "甲部门", "毕业时间": "2024-06-30", "入职日期": "2026-12-08",
        }], template_bytes=template).getvalue())
        assert "2024.06.30" in text and "2026.12.08" in text
        assert not ISO_DATE_RE.search(text)
        assert "{入职日期" not in text and "{毕业时间" not in text

    def test_roster_hire_date_is_dotted(self) -> None:
        """培训花名册：每行入职日期写 2026.12.08；不带过滤器的 {入职日期} 也填。"""
        from app.modules.hr.service.roster_generator import generate_roster_sync
        from app.modules.hr.template_utils import find_hr_template_bytes

        # 行元素按 generate_roster_sync 的入参口径标注（str/date 可空），兼容两种调用
        employees: list[tuple[str | None, str | None, str | None, str | None, date | str | None, str | None]] = [
            ("张三", "甲部门", "男", "本科", HIRE_DATE, "在职"),
            ("李四", "甲部门", "女", "本科", date(2020, 1, 1), "在职"),
        ]
        default = _docx_text(generate_roster_sync(employees, "甲部门").getvalue())
        plain = _docx_text(generate_roster_sync(
            employees, "甲部门",
            template_bytes=_with_marker(
                find_hr_template_bytes("roster"), "|customDate:'YYYY.MM.DD'", "",
            ),
        ).getvalue())
        for text in (default, plain):
            assert "2026.12.08" in text and "2020.01.01" in text
            assert not ISO_DATE_RE.search(text)
            assert "{入职日期" not in text


class TestPageExportsThroughApi:
    async def test_page_exports_write_dotted_dates(self, client: AsyncClient) -> None:
        """培训通知页的四个导出按真实业务流走一遍：表单传 ISO 日期，导出的 Word 里只有点分日期。"""
        payload = {"training_date": "2026-12-15", "department": "甲部门", "subject": "合规培训"}
        exports = [
            ("培训通知", client.post("/api/v1/hr/training-notification", json={
                **payload,
                "time_slots": [{"date": "2026-12-15", "start": "08:00", "end": "12:00"}],
            })),
            ("签到表", client.post("/api/v1/hr/training-sign-in-sheet", json={
                **payload, "topic": "合规培训", "employee_names": ["李四"],
                "time_slots": [{"date": "2026-12-15", "start": "08:00", "end": "12:00"}],
            })),
            ("效果评估表", client.post("/api/v1/hr/training-evaluation", json=payload)),
            ("问答记录表", client.post("/api/v1/hr/training-notification/export-qa-record", data={
                "training_content": "合规培训", "training_date": "2026-12-15",
                "training_department": "甲部门",
            })),
        ]
        for label, response in exports:
            res = await response
            assert res.status_code == 200, f"{label}：{res.text[:200]}"
            text = _docx_text(res.content)
            assert "2026.12.15" in text, f"{label}应有点分写法的培训日期"
            assert not ISO_DATE_RE.search(text), f"{label}不应再出现 2026-12-15"
