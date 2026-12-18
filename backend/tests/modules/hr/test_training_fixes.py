"""培训板块审计修复的回归测试（先失败后修复）。"""

import json
from datetime import date
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext


def _ctx(data_scope: str, scoped: set[str] | None = None) -> HrAccessContext:
    from tests.modules.hr.conftest import _ALL_HR_PERMS  # noqa: F401
    class _U:
        name = "测试员"
        employee_no = "TEST001"
    return HrAccessContext(
        user=_U(),  # type: ignore[arg-type]
        data_scope=data_scope,
        department=next(iter(scoped)) if scoped else None,
        employee_number="TEST001",
        scoped_departments=frozenset(scoped or set()),
    )


def _row(table, label: str):
    """按行首标签找表格行：模板加行（培训目的）后行号会挪，按标签定位不跟行号耦合。"""
    return next(r for r in table.rows if r.cells[0].text.strip().startswith(label))


def _row_containing(table, fragment: str):
    """按整行文本找统计区这类首格不是独立标签的行（应到人数 / 参加考核人数 / 考核结果）。"""
    return next(r for r in table.rows if fragment in "".join(c.text for c in r.cells))


class TestDocumentGenerators:
    def test_notification_issue_date_line_left_blank(self) -> None:
        """落款的签发日期不写：落款日期行留空给员工手写，导出文档不出现系统填的年月日。"""
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.notification_document_generator import (
            TrainingNotificationInput,
            generate_training_notification,
        )

        buf = generate_training_notification(TrainingNotificationInput(
            department="甲部门", training_date=date(2026, 11, 11), subject="测试培训",
        ))
        doc = Document(BytesIO(buf.getvalue()))
        # 落款日期行是正文第 2 段（部门/Dept 行之后），留空供手写
        assert doc.paragraphs[1].text.strip() == ""
        assert "{签发日期}" not in doc.paragraphs[1].text

    def test_notification_self_study_without_time_keeps_date_and_dashes_hours(self) -> None:
        """自学没有固定培训时间：日期照写（不带时间）、课时写横杠；时段里的 ISO 日期写成 2026.12.15。"""
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.notification_document_generator import (
            TrainingNotificationInput,
            generate_training_notification,
        )

        buf = generate_training_notification(TrainingNotificationInput(
            department="甲级", training_date=date(2026, 12, 15), subject="测试培训",
            training_method="自学", assessment_method="问答",
            time_slots=[{"date": "2026-12-15", "start": "", "end": ""}],
        ))
        table = Document(BytesIO(buf.getvalue())).tables[0]
        assert _row(table, "培训日期").cells[1].text == "2026.12.15"
        assert _row(table, "培训日期").cells[3].text == "—"
        assert _row(table, "培训方式").cells[1].text == "自学"

    def test_training_purpose_written_into_all_three_documents(self) -> None:
        """培训目的写入通知 / 签到 / 评估三类材料，没填时写横杠（与其它空项同口径）。

        业务场景：SOP 登记表 / 厂级一级填了培训目的，同一包材料里的通知、签到表、评估表
        都要带上；漏填的按没填处理写「—」，不留空白格。
        """
        from io import BytesIO

        from docx import Document

        from app.modules.hr.schemas import TrainingSignInSheetInput
        from app.modules.hr.service.evaluation_document_generator import (
            TrainingEvaluationInput,
            generate_training_evaluation,
        )
        from app.modules.hr.service.notification_document_generator import (
            TrainingNotificationInput,
            generate_training_notification,
        )
        from app.modules.hr.service.signin_document_generator import (
            generate_training_sign_in_sheet,
        )

        purpose = "全员掌握新版 SOP 的操作要点与变更内容"
        notification = Document(BytesIO(generate_training_notification(
            TrainingNotificationInput(
                department="甲级", training_date=date(2026, 12, 15), subject="测试培训",
                training_purpose=purpose,
            ),
        ).getvalue())).tables[0]
        signin = Document(BytesIO(generate_training_sign_in_sheet(
            TrainingSignInSheetInput(
                training_date=date(2026, 12, 15), department="甲级", topic="测试培训",
                training_purpose=purpose,
            ),
        ).getvalue())).tables[0]
        evaluation = Document(BytesIO(generate_training_evaluation(
            TrainingEvaluationInput(subject="测试培训", training_purpose=purpose),
        ).getvalue())).tables[0]
        assert _row(notification, "培训目的").cells[1].text == purpose
        assert _row(signin, "培训目的").cells[1].text == purpose
        assert _row(evaluation, "培训目的").cells[1].text == purpose

        # 没填：写横杠，不留空白格
        blank_notification = Document(BytesIO(generate_training_notification(
            TrainingNotificationInput(
                department="甲级", training_date=date(2026, 12, 15), subject="测试培训",
            ),
        ).getvalue())).tables[0]
        assert _row(blank_notification, "培训目的").cells[1].text == "—"

        # 保存入口允许 2000 字（review 11）：生成材料的输入模型不能还卡 512，513 字也要能出材料
        long_purpose = "长" * 513
        long_notification = Document(BytesIO(generate_training_notification(
            TrainingNotificationInput(
                department="甲级", training_date=date(2026, 12, 15), subject="测试培训",
                training_purpose=long_purpose,
            ),
        ).getvalue())).tables[0]
        assert _row(long_notification, "培训目的").cells[1].text == long_purpose
        long_signin = Document(BytesIO(generate_training_sign_in_sheet(
            TrainingSignInSheetInput(
                training_date=date(2026, 12, 15), department="甲级", topic="测试培训",
                training_purpose=long_purpose,
            ),
        ).getvalue())).tables[0]
        assert _row(long_signin, "培训目的").cells[1].text == long_purpose
        long_evaluation = Document(BytesIO(generate_training_evaluation(
            TrainingEvaluationInput(subject="测试培训", training_purpose=long_purpose),
        ).getvalue())).tables[0]
        assert _row(long_evaluation, "培训目的").cells[1].text == long_purpose

    def test_notification_dual_mode_self_study_records_date_only(self) -> None:
        """面授+自学：面授写日期时间，自学只写日期，课时按面授算；两种方式的日期都是点分写法。"""
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.notification_document_generator import (
            TrainingNotificationInput,
            generate_training_notification,
        )

        buf = generate_training_notification(TrainingNotificationInput(
            department="甲级", training_date=date(2026, 12, 15), subject="测试培训",
            training_method="面授+自学",
            face_date=date(2026, 12, 15),
            face_to_face_time_start="08:00", face_to_face_time_end="12:00",
            self_study_date=date(2026, 12, 16),
            self_study_time_start="", self_study_time_end="",
        ))
        table = Document(BytesIO(buf.getvalue())).tables[0]
        assert _row(table, "培训日期").cells[1].text == "面授：2026.12.15 08:00—12:00；自学：2026.12.16"
        assert _row(table, "培训日期").cells[3].text == "4小时"

    def test_notification_self_study_prints_dash_instead_of_trainer(self) -> None:
        """培训方式是自学：授课人格写横杠，年度计划「培训师」列带过来的人名不印在通知上。

        业务场景：年度计划里培训方式填了自学、培训师列却带着人，导出的通知上「培训方式：自学」
        旁边印着授课人——授课人是面授才有的，自学没有授课人，这一格按没填处理写「—」。
        """
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.notification_document_generator import (
            TrainingNotificationInput,
            generate_training_notification,
        )

        buf = generate_training_notification(TrainingNotificationInput(
            department="甲级", training_date=date(2026, 12, 28), subject="负责任营销",
            trainer="张讲师", training_method="自学",
            time_slots=[{"date": "2026-12-28", "start": "", "end": ""}],
        ))
        table = Document(BytesIO(buf.getvalue())).tables[0]
        assert _row(table, "培训方式").cells[1].text == "自学"
        assert _row(table, "培训方式").cells[3].text == "—"

    def test_notification_face_to_face_keeps_trainer(self) -> None:
        """面授照常写授课人：横杠只针对自学，不能把有授课人的培训也划掉。"""
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.notification_document_generator import (
            TrainingNotificationInput,
            generate_training_notification,
        )

        buf = generate_training_notification(TrainingNotificationInput(
            department="甲级", training_date=date(2026, 12, 28), subject="负责任营销",
            trainer="张讲师", training_method="面授",
            time_slots=[{"date": "2026-12-28", "start": "08:00", "end": "12:00"}],
        ))
        table = Document(BytesIO(buf.getvalue())).tables[0]
        assert _row(table, "培训方式").cells[1].text == "面授"
        assert _row(table, "培训方式").cells[3].text == "张讲师"

    def test_notification_dual_mode_keeps_trainer(self) -> None:
        """面授+自学 / 自学+面授 有面授环节，授课人照常写：不因为培训方式里带「自学」被划掉。"""
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.notification_document_generator import (
            TrainingNotificationInput,
            generate_training_notification,
        )

        for method in ("面授+自学", "自学+面授"):
            buf = generate_training_notification(TrainingNotificationInput(
                department="甲级", training_date=date(2026, 12, 28), subject="负责任营销",
                trainer="张讲师", training_method=method,
                face_date=date(2026, 12, 28),
                face_to_face_time_start="08:00", face_to_face_time_end="12:00",
                self_study_date=date(2026, 12, 29),
            ))
            table = Document(BytesIO(buf.getvalue())).tables[0]
            assert _row(table, "培训方式").cells[1].text == method
            assert _row(table, "培训方式").cells[3].text == "张讲师"

    def test_notification_blank_fields_are_dashed(self) -> None:
        """没填的项（授课人/培训地点等）导出时写横杠，不留空白格。"""
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.notification_document_generator import (
            TrainingNotificationInput,
            generate_training_notification,
        )

        buf = generate_training_notification(TrainingNotificationInput(
            department="甲级", training_date=date(2026, 12, 15), subject="测试培训",
            trainer="  ", location=None,
            time_slots=[{"date": "2026-12-15", "start": "08:00", "end": "12:00"}],
        ))
        table = Document(BytesIO(buf.getvalue())).tables[0]
        assert _row(table, "培训日期").cells[1].text == "2026.12.15 08:00—12:00"
        assert _row(table, "培训日期").cells[3].text == "4小时"
        assert _row(table, "培训方式").cells[1].text == "—"
        assert _row(table, "培训方式").cells[3].text == "—"
        assert _row(table, "培训地点").cells[1].text == "—"
        assert _row(table, "考核方式").cells[1].text == "—"

    def test_notification_without_any_time_falls_back_to_training_date(self) -> None:
        """不带时段的调用方（SOP 培训文档打包）仍回落到培训日期，空项同样写横杠。"""
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.notification_document_generator import (
            TrainingNotificationInput,
            generate_training_notification,
        )

        buf = generate_training_notification(TrainingNotificationInput(
            department="甲级", training_date=date(2026, 11, 11), subject="测试培训",
        ))
        table = Document(BytesIO(buf.getvalue())).tables[0]
        assert _row(table, "培训日期").cells[1].text == "2026.11.11"
        assert _row(table, "培训日期").cells[3].text == "—"
        assert _row(table, "培训方式").cells[1].text == "—"

    def test_signin_slot_without_time_keeps_date(self) -> None:
        """签到表与通知同口径：没时间的时段只写日期，课时/空项写横杠。"""
        from io import BytesIO

        from docx import Document

        from app.modules.hr.schemas import TrainingSignInSheetInput
        from app.modules.hr.service.signin_document_generator import (
            generate_training_sign_in_sheet,
        )

        buf = generate_training_sign_in_sheet(TrainingSignInSheetInput(
            training_date=date(2026, 12, 15), department="甲级", topic="测试",
            training_method="自学", time_slots=[{"date": "2026-12-15", "start": "", "end": ""}],
        ))
        table = Document(BytesIO(buf.getvalue())).tables[0]
        assert _row(table, "培训日期").cells[1].text == "2026.12.15"
        assert _row(table, "培训课时").cells[1].text == "—"
        assert _row(table, "培训课时").cells[3].text == "—"

    def test_evaluation_blank_fields_are_dashed(self) -> None:
        """评估表与通知/签到表同口径：没填的项（课时/培训师/考核方式）导出时写横杠，不留空白格。

        业务场景：厂级一级培训是自学、年度计划没写培训师——课时和培训师没有内容可写，
        导出的评估表这两格要划线（以前留白，同一包材料里的通知和签到表却是横杠）。
        """
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.evaluation_document_generator import (
            TrainingEvaluationInput,
            generate_training_evaluation,
        )

        buf = generate_training_evaluation(TrainingEvaluationInput(
            subject="负责任营销", training_date=date(2026, 12, 21),
            training_method="自学", department="厂级",
        ))
        table = Document(BytesIO(buf.getvalue())).tables[0]
        # 填了的项照常写
        assert _row(table, "培训内容").cells[1].text == "负责任营销"
        assert _row(table, "培训日期").cells[1].text == "2026.12.21"
        assert _row(table, "培训方式").cells[1].text == "自学"
        # 没填的项写横杠
        assert _row(table, "培训日期").cells[11].text == "—"       # 课时
        assert _row(table, "培训方式").cells[11].text == "—"       # 培训师
        assert _row(table, "考核方式").cells[1].text == "—"        # 考核方式

    def test_evaluation_self_study_prints_dash_instead_of_trainer(self) -> None:
        """培训方式是自学：培训师格写横杠，与同一套材料里的培训通知同口径（授课人是面授才有的）。

        业务场景：厂级二级转训的评估表培训方式取年度计划明细（自学）、培训师取转训人——
        通知上授课人已经划线，同一包里的评估表不能再印着转训人的名字。面授和双模式照常写。
        """
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.evaluation_document_generator import (
            TrainingEvaluationInput,
            generate_training_evaluation,
        )

        def trainer_cell(method: str) -> str:
            buf = generate_training_evaluation(TrainingEvaluationInput(
                subject="负责任营销", training_date=date(2026, 12, 28),
                training_method=method, trainer="张讲师", department="甲级",
            ))
            return _row(
                Document(BytesIO(buf.getvalue())).tables[0], "培训方式",
            ).cells[11].text

        assert trainer_cell("自学") == "—"
        assert trainer_cell("面授") == "张讲师"
        assert trainer_cell("自学+面授") == "张讲师"

    def test_evaluation_all_header_fields_dashed_when_only_subject_given(self) -> None:
        """只传培训主题：培训信息栏其余六格全部写横杠，一格都不留白（纯空格也算没填）。

        业务场景：台账管理端导出评估表时年度计划里日期/课时/方式/培训师/考核方式都没填，
        导出的表上这些格子统一划线。
        """
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.evaluation_document_generator import (
            TrainingEvaluationInput,
            generate_training_evaluation,
        )

        buf = generate_training_evaluation(TrainingEvaluationInput(subject="测试培训", trainer="  "))
        table = Document(BytesIO(buf.getvalue())).tables[0]
        assert _row(table, "培训日期").cells[1].text == "—"        # 培训日期
        assert _row(table, "培训日期").cells[11].text == "—"       # 课时
        assert _row(table, "培训方式").cells[1].text == "—"        # 培训方式
        assert _row(table, "培训方式").cells[11].text == "—"       # 培训师
        assert _row(table, "培训对象").cells[1].text.endswith("—")  # 培训对象（格内前面带「部门/班组/人员」栏名）
        assert _row(table, "考核方式").cells[1].text == "—"        # 考核方式

    def test_evaluation_statistics_area_stays_blank_for_hand_filling(self) -> None:
        """统计区不受横杠规则影响：没提供统计时应到/实到/考核结果仍然留空，留给培训后手填。"""
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.evaluation_document_generator import (
            TrainingEvaluationInput,
            generate_training_evaluation,
        )

        buf = generate_training_evaluation(TrainingEvaluationInput(subject="测试培训"))
        table = Document(BytesIO(buf.getvalue())).tables[0]
        assert _row(table, "培训日期").cells[11].text == "—"       # 培训信息栏：课时划线
        assert _row_containing(table, "应到人数").cells[2].text == ""   # 应到人数
        assert _row_containing(table, "应到人数").cells[6].text == ""   # 实到人数
        assert _row_containing(table, "事假").cells[14].text == ""      # 事假
        assert _row_containing(table, "参加考核人数").cells[10].text == ""  # 参加考核人数
        assert _row(table, "考核结果").cells[3].text == ""      # 考核结果·优

    def test_qa_record_blank_header_fields_are_dashed_but_handwriting_stays_blank(self) -> None:
        """问答实操记录表与同套材料同口径：表头里系统该填的项（内容/日期/方式/对象）没内容时写横杠。

        业务场景：考核历史里导出记录表，场次没填培训日期、也没填部门——这两格写横杠而不是留白；
        培训目的一栏系统没有数据来源、历来手写，受训人的得分/考核日期/总分是考核现场手写，都保持留空。
        """
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.qa_record_generator import generate_qa_record

        buf = generate_qa_record(
            training_content="合规培训", training_method="问答", trainee_names=["学员甲"],
        )
        doc = Document(BytesIO(buf.getvalue()))
        table = doc.tables[0]
        assert table.rows[0].cells[3].text == "合规培训"
        assert table.rows[2].cells[3].text == "—"        # 培训日期（场次没填）
        assert table.rows[2].cells[7].text == "问答"
        assert table.rows[3].cells[3].text == "—"        # 培训部门/对象（没填部门）
        # 手填项保持留空
        assert table.rows[1].cells[3].text == ""         # 培训目的
        # 受训人行在第二张表（得分表）——两张表的行一起找
        trainee = next(r for t in doc.tables for r in t.rows if r.cells[0].text.strip() == "学员甲")
        assert trainee.cells[2].text == ""               # 得分情况
        assert trainee.cells[6].text == ""               # 考核日期
        assert trainee.cells[8].text == ""               # 总分

    def test_qa_record_questions_without_sop_number_are_dashed_in_file_no(self) -> None:
        """问答实操记录表：考题没带 SOP 编号时「文件编号」栏写「——」，不留白。

        业务场景：年度计划的培训从关联题库带题，或者选题时没填「编号」，题目没有 SOP 号——
        以前导出的记录表上这几格是空白，看着像漏印（2026-12-17 用户：空格自动写「——」）。
        同一张表里有编号的题照写编号；题号 / 考题 / 答案 / 分数不受影响。
        """
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.assessment_questions import to_record_rows
        from app.modules.hr.service.qa_record_generator import generate_qa_record

        # 关联题库带出的题（没编号）、编号只打了空格的题、有编号的题：走厂级材料同一条转换
        questions = to_record_rows([
            {"type": "qa", "question": "发生火灾第一步做什么", "answer": "报警", "score": 10},
            {"type": "qa", "question": "灭火器怎么用", "answer": "提拔握压", "score": 10, "file_no": "  "},
            {"type": "qa", "question": "洁净区行为规范", "answer": "见 SOP", "score": 10, "file_no": "SOP.QC.0001"},
        ])
        table = Document(BytesIO(generate_qa_record(
            training_content="2026 年度安全培训", questions=questions, trainee_names=["学员甲"],
        ).getvalue())).tables[0]
        rows = {r.cells[4].text: r for r in table.rows}      # 考题格 → 这一行
        assert rows["发生火灾第一步做什么"].cells[1].text == "——"     # 文件编号（题目没编号）
        assert rows["灭火器怎么用"].cells[1].text == "——"             # 文件编号（编号只有空格也算没填）
        assert rows["洁净区行为规范"].cells[1].text == "SOP.QC.0001"  # 有编号照写
        first = rows["发生火灾第一步做什么"]
        assert first.cells[0].text == "1"                   # 题号
        assert first.cells[7].text == "报警"                # 答案
        assert first.cells[8].text == "10"                  # 分数

    def test_qa_record_handwriting_rows_stay_blank_without_questions(self) -> None:
        """没题目时考题区保留的 5 个空白手写行整行留空（含「文件编号」栏）——「——」只写给有题但没编号的行。"""
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.qa_record_generator import generate_qa_record

        table = Document(BytesIO(generate_qa_record(training_content="新员工培训").getvalue())).tables[0]
        header_idx = next(i for i, r in enumerate(table.rows) if r.cells[0].text.startswith("序号"))
        blank_rows = table.rows[header_idx + 1:header_idx + 6]
        assert len(blank_rows) == 5
        assert all(c.text == "" for r in blank_rows for c in r.cells)

    def test_registration_empty_records_removes_loop_markers(self) -> None:
        """台账为空时生成培训登记表：模板循环标记（{#台账}/{/台账}）不残留在正文里。"""
        from io import BytesIO

        from docx import Document

        from app.modules.hr.service.training_registration_generator import (
            generate_training_registration_sync,
        )

        buf = generate_training_registration_sync([])
        doc = Document(BytesIO(buf.getvalue()))
        body = "\n".join(p.text for p in doc.paragraphs)
        assert "{#台账}" not in body and "{/台账}" not in body

    def test_signin_multi_page_header_keeps_blank_page_number_fields(self) -> None:
        """签到表页眉的「第/共」页码栏不再自动生成 Word 页码域：清成空白、栏目保留，员工打印后手写。"""
        from io import BytesIO

        from docx import Document

        from app.modules.hr.schemas import TrainingSignInSheetInput
        from app.modules.hr.service.signin_document_generator import (
            generate_training_sign_in_sheet,
        )

        names = [f"员工{i:02d}" for i in range(30)]
        buf = generate_training_sign_in_sheet(TrainingSignInSheetInput(
            training_date=date(2026, 11, 11), department="生产部", topic="测试",
            employee_names=names,
            employee_departments={n: "生产部" for n in names},
        ))
        doc = Document(BytesIO(buf.getvalue()))
        header = doc.sections[0].header
        xml = header._element.xml
        assert 'w:instr=" PAGE "' not in xml and 'w:instr=" NUMPAGES "' not in xml
        text = "\n".join(p.text for p in header.paragraphs)
        assert "第   页" in text and "共   页" in text
        assert "{页码}" not in text and "{总页数}" not in text


class TestTrainingEvaluationEndpoint:
    @pytest.mark.asyncio
    async def test_basic_payload_does_not_500(self, client: AsyncClient) -> None:
        """评估表接口只传主题的最简请求也返回 200，不因缺统计字段而 500。"""
        res = await client.post("/api/v1/hr/training-evaluation", json={"subject": "测试培训"})
        assert res.status_code == 200, res.text

    @staticmethod
    def _docx_rows(data: bytes) -> list[list[str]]:
        """评估表逐行的格子文字；合并单元格在 python-docx 里会按网格列重复，相邻重复只留一个。"""
        from io import BytesIO

        from docx import Document

        rows = []
        for row in Document(BytesIO(data)).tables[0].rows:
            cells: list[str] = []
            for cell in row.cells:
                value = cell.text.strip()
                if not cells or value != cells[-1]:
                    cells.append(value)
            rows.append(cells)
        return rows

    @pytest.mark.asyncio
    async def test_post_training_stats_are_written(self, client: AsyncClient) -> None:
        """通知页「导出效果评估表」：页面上填的统计写进表格（应到/实到/优秀/合格 + 参与率合格率那句）。

        业务场景：一级培训导出评估表时，名单 3 人到了 2 人、1 人优秀 1 人合格——
        导出的表里这些数字要和页面预览一致，优秀/合格人数不能再是空白。
        """
        res = await client.post("/api/v1/hr/training-evaluation", json={
            "subject": "数据完整性培训", "trainee_names": ["甲", "乙", "丙"],
            "department": "厂级",
            # 厂级一级培训：页面传培训对象全文（与通知/签到/问答记录表同一句），不再传群体词
            "trainee_target": "安环部、质量部全体员工，及其余部门负责人/培训师/安全员",
            "expected_count": 3, "actual_count": 2, "exam_count": 2,
            "excellent_count": 1, "qualified_count": 1, "unqualified_count": 0,
            "personal_leave": 1, "sick_leave": 0, "maternity_leave": 0,
            "participation_rate": "67%", "pass_rate": "100%",
        })
        assert res.status_code == 200, res.text
        rows = self._docx_rows(res.content)
        joined = "\n".join("|".join(r) for r in rows)
        assert "安环部、质量部全体员工，及其余部门负责人/培训师/安全员" in joined
        assert "参与率67%" in joined and "合格率100%" in joined

        def row_starting(label: str) -> list[str]:
            return next(r for r in rows if any(c.startswith(label) for c in r))

        attend = row_starting("应到人数")
        assert attend[attend.index(next(c for c in attend if c.startswith("应到人数"))) + 1] == "3"
        assert attend[attend.index(next(c for c in attend if c.startswith("实到人数"))) + 1] == "2"
        result = row_starting("考核结果")
        assert result[result.index(next(c for c in result if c.startswith("优"))) + 1] == "1"
        assert result[result.index(next(c for c in result if c.startswith("合格"))) + 1] == "1"

    @pytest.mark.asyncio
    async def test_without_stats_the_statistics_area_stays_blank(self, client: AsyncClient) -> None:
        """不传统计（旧调用方只传培训信息）：应到/实到/优秀这些格子保持空白，不写 0 也不写评价句。"""
        res = await client.post("/api/v1/hr/training-evaluation", json={"subject": "测试培训"})
        assert res.status_code == 200, res.text
        joined = "\n".join("|".join(r) for r in self._docx_rows(res.content))
        assert "参与率" not in joined
        attend = next(r for r in self._docx_rows(res.content) if any(c.startswith("应到人数") for c in r))
        idx = next(i for i, c in enumerate(attend) if c.startswith("应到人数"))
        assert attend[idx + 1] == ""          # 应到人数留空


class TestSopBatchMaterials:
    @pytest.mark.asyncio
    async def test_batch_materials_uses_record_method(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """二级表批量生成材料按登记记录的培训方式出包：接口返回 zip 而不是报错。"""
        from app.modules.hr.models import SopTrainingEntry, SopTrainingRecord

        rec = SopTrainingRecord(
            year="2026", file_name="测试文件", file_no="SOP-T-001",
            method="T", involved_departments='["甲部门"]', status="已提交",
        )
        db_session.add(rec)
        await db_session.flush()
        entry = SopTrainingEntry(
            record_id=str(rec.id), department="甲部门",
            personnel=json.dumps([{"name": "张三", "employee_number": "T001"}]),
        )
        db_session.add(entry)
        await db_session.flush()

        res = await client.post(
            "/api/v1/hr/sop-training-entries/batch-materials",
            json={"ids": [str(entry.id)]},
        )
        assert res.status_code == 200, res.text
        assert res.headers["content-type"] == "application/zip"


class TestQaCorrectness:
    @pytest.mark.asyncio
    async def test_low_total_paper_derives_grade_lines(self, client: AsyncClient) -> None:
        """低总分试卷（4 题×10 分）的分数线按百分比折算：满分 40 时优秀线 36、合格线 32。"""
        res = await client.post("/api/v1/hr/qa-assessments", json={
            "subject": "低分试卷", "department": "甲部门",
            "questions": [{"question": f"题{i}", "answer": "答", "score": 10} for i in range(4)],
            "question_count": 4, "trainee_names": ["张三"],
        })
        assert res.status_code == 201, res.text
        aid = res.json()["data"]["id"]
        detail = await client.get(f"/api/v1/hr/qa-assessments/{aid}")
        a = detail.json()["data"]["assessment"]
        assert a["full_score"] == 40
        assert a["excellent_line"] == 36
        assert a["pass_line"] == 32

    @pytest.mark.asyncio
    async def test_same_name_scores_kept_separately(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """同名不同工号的两条成绩分开落行（100/75），按工号区分不互相覆盖。"""
        from app.modules.hr.models import QaAssessment, TrainingRosterProfile

        for no in ("1001", "1002"):
            db_session.add(TrainingRosterProfile(
                employee_number=no, name="张三", department="甲部门",
                position="操作工", status="在职",
            ))
        aid = uuid4()
        db_session.add(QaAssessment(
            id=aid, subject="同名测试", department="甲部门", full_score=100,
            excellent_line=90, pass_line=80, question_count=4,
            questions=[{"question": f"题{i}", "answer": "答", "score": 25} for i in range(4)],
            trainee_names=["张三"],
        ))
        await db_session.flush()

        res = await client.put(f"/api/v1/hr/qa-assessments/{aid}/scores", json={
            "assessed_date": "2026-11-11",
            "scores": [
                {"employee_name": "张三", "employee_number": "1001", "wrong_questions": []},
                {"employee_name": "张三", "employee_number": "1002", "wrong_questions": [1]},
            ],
        })
        assert res.status_code == 200, res.text
        rows = (await db_session.execute(
            text("SELECT employee_number, total_score FROM hr.qa_assessment_scores "
                 "WHERE assessment_id = :aid AND is_deleted = false ORDER BY employee_number"),
            {"aid": aid},
        )).fetchall()
        assert [r[0] for r in rows] == ["1001", "1002"]
        assert [r[1] for r in rows] == [100, 75]

    @pytest.mark.asyncio
    async def test_random_scores_low_total_paper_writes_rows(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """低总分（40 分）试卷随机生成成绩：两个受训人各落一行 score 记录。"""
        from app.modules.hr.models import QaAssessment, TrainingRosterProfile

        for no, name in (("3001", "甲"), ("3002", "乙")):
            db_session.add(TrainingRosterProfile(
                employee_number=no, name=name, department="甲部门",
                position="操作工", status="在职",
            ))
        aid = uuid4()
        db_session.add(QaAssessment(
            id=aid, subject="随机测试", department="甲部门", full_score=40,
            excellent_line=90, pass_line=80, question_count=4,
            questions=[{"question": f"题{i}", "answer": "答", "score": 10} for i in range(4)],
            trainee_names=["甲", "乙"],
        ))
        await db_session.flush()

        res = await client.post(
            f"/api/v1/hr/qa-assessments/{aid}/random-scores",
            params={"excellent_ratio": 0.5},
        )
        assert res.status_code == 200, res.text
        assert res.json()["data"]["generated"] == 2
        rows = (await db_session.execute(
            text("SELECT employee_number, total_score FROM hr.qa_assessment_scores "
                 "WHERE assessment_id = :aid AND is_deleted = false ORDER BY employee_number"),
            {"aid": aid},
        )).fetchall()
        assert [r[0] for r in rows] == ["3001", "3002"]

    @pytest.mark.asyncio
    async def test_scores_without_employee_number_resolve_in_department(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """成绩不带工号时在场次部门内按姓名解析台账工号，不会串到别的部门的同名员工。"""
        from app.modules.hr.models import QaAssessment, TrainingRosterProfile

        for no, dept in (("4001", "甲部门"), ("4002", "乙部门")):
            db_session.add(TrainingRosterProfile(
                employee_number=no, name="丙", department=dept,
                position="操作工", status="在职",
            ))
        aid = uuid4()
        db_session.add(QaAssessment(
            id=aid, subject="无工号测试", department="甲部门", full_score=100,
            excellent_line=90, pass_line=80, question_count=1,
            questions=[{"question": "题", "answer": "答", "score": 100}],
            trainee_names=["丙"],
        ))
        await db_session.flush()

        res = await client.put(f"/api/v1/hr/qa-assessments/{aid}/scores", json={
            "scores": [{"employee_name": "丙", "wrong_questions": []}],
        })
        assert res.status_code == 200, res.text
        ledger_no = (await db_session.execute(
            text("SELECT employee_number FROM hr.training_ledgers "
                 "WHERE training_subject = '无工号测试' AND is_deleted = false"),
        )).scalar()
        assert ledger_no == "4001"  # 只匹配本场次部门，不串到乙部门同名

    @pytest.mark.asyncio
    async def test_sync_ledger_updates_existing_result(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """同步台账命中同工号+同主题的已有记录时更新考核结果（80→95），不重复建行。"""
        from app.modules.hr.models import QaAssessment, QaAssessmentScore

        aid = uuid4()
        db_session.add(QaAssessment(
            id=aid, subject="同步测试", department="甲部门", training_date=date(2026, 11, 11),
            full_score=100, excellent_line=90, pass_line=80, question_count=1,
            questions=[{"question": "题", "answer": "答", "score": 100}],
            trainee_names=["张三"],
        ))
        db_session.add(QaAssessmentScore(
            assessment_id=aid, employee_name="张三", employee_number="2001",
            total_score=95, grade="优秀", assessed_date=date(2026, 11, 11),
        ))
        await db_session.execute(
            text("INSERT INTO hr.training_ledgers "
                 "(id, employee_number, training_date, training_subject, assessment_result, source_type) "
                 "VALUES (gen_random_uuid(), '2001', :d, '同步测试', '80', 'qa_assessment')"),
            {"d": date(2026, 11, 11)},
        )
        await db_session.flush()

        res = await client.post(f"/api/v1/hr/qa-assessments/{aid}/sync-ledger")
        assert res.status_code == 200, res.text
        val = (await db_session.execute(
            text("SELECT assessment_result FROM hr.training_ledgers "
                 "WHERE employee_number='2001' AND training_subject='同步测试' AND is_deleted=false"),
        )).scalar()
        assert val == "95"


class TestTrainingLedgerScope:
    @pytest.mark.asyncio
    async def test_batch_scores_restricted_uses_roster_department(self, db_session: AsyncSession) -> None:
        """受限用户批量改成绩按档案体现部门做数据范围校验：本部门台账可改并落库。"""
        from app.modules.hr.api.training_ledgers import batch_update_scores
        from app.modules.hr.models import TrainingLedger, TrainingRosterProfile
        from app.modules.hr.schemas.training_ledgers import (
            BatchScoreRequest,
            BatchScoreUpdate,
        )

        no = f"E{uuid4().hex[:8]}"
        db_session.add(TrainingRosterProfile(
            employee_number=no, name="李四", department="甲部门",
            position="操作工", status="在职",
        ))
        ledger = TrainingLedger(
            employee_number=no, training_date=date(2026, 11, 11),
            training_subject="范围测试", assessment_result="70",
        )
        db_session.add(ledger)
        await db_session.flush()

        res = await batch_update_scores(
            BatchScoreRequest(records=[BatchScoreUpdate(id=str(ledger.id), assessment_result="88")]),
            session=db_session, hr_scope=_ctx("department", {"甲部门"}),
        )
        assert json.loads(bytes(res.body))["data"]["updated"] == 1
        await db_session.refresh(ledger)
        assert ledger.assessment_result == "88"

    def test_ledger_update_schema_rejects_extra(self) -> None:
        """台账更新模型不允许前端改 is_deleted 这类内部字段：传了就抛 ValidationError。"""
        from pydantic import ValidationError

        from app.modules.hr.schemas import TrainingLedgerUpdate

        with pytest.raises(ValidationError):
            TrainingLedgerUpdate.model_validate({"remarks": "ok", "is_deleted": True})


class TestPermissionResourceMapping:
    def test_sop_entry_get_maps_to_training_resource(self) -> None:
        """权限资源映射：二级表（sop-training-entries，含人员接口）的 GET 都归到 training 资源。"""
        from app.modules.hr.deps import _resources_for_path
        assert _resources_for_path("/api/v1/hr/sop-training-entries/personnel", "GET") == ("training",)
        assert _resources_for_path("/api/v1/hr/sop-training-entries", "GET") == ("training",)

    def test_training_roster_get_maps_to_training_resource(self) -> None:
        """权限资源映射：花名册培训视图（training-roster）的 GET 归到 training 资源。"""
        from app.modules.hr.deps import _resources_for_path
        assert _resources_for_path("/api/v1/hr/employee-sync/training-roster", "GET") == ("training",)


class TestRosterGuards:
    @pytest.mark.asyncio
    async def test_soft_delete_missing_aborts_on_empty_remote(self, db_session: AsyncSession) -> None:
        """远端名单为空时软删守卫中止（删 0 人）：防止整表误删，在职员工档案保持不动。"""
        from app.modules.hr.employee_sync.service import EmployeeSyncService
        from app.modules.hr.models import Employee

        number = f"E{uuid4().hex[:8]}"
        emp = Employee(
            name="待删", employee_number=number, department="甲部门",
            position="操作工", status="在职", hire_date=date(2020, 1, 1),
            feishu_record_id=f"rec_{number}",
        )
        db_session.add(emp)
        await db_session.flush()

        service = EmployeeSyncService(db_session)
        deleted = await service._soft_delete_missing(set(), set())
        assert deleted == 0
        await db_session.refresh(emp)
        assert emp.is_deleted is False

    @pytest.mark.asyncio
    async def test_roster_edit_allows_new_out_of_scope_department(self, db_session: AsyncSession) -> None:
        """测试目标：范围受限的培训管理员可以把授权范围内的人改到范围外的体现部门
        （2026-12-09 用户口径：培训管理员保留修改培训人员名单的功能，体现部门不用过滤）。
        数据范围只管「能改谁」——范围外的人仍然改不了。"""
        from app.modules.hr.employee_sync.service import EmployeeSyncService
        from app.modules.hr.models import TrainingRosterProfile

        number = f"E{uuid4().hex[:8]}"
        other = f"E{uuid4().hex[:8]}"
        db_session.add(TrainingRosterProfile(
            employee_number=number, name="王五", department="甲部门",
            position="操作工", status="在职",
        ))
        db_session.add(TrainingRosterProfile(
            employee_number=other, name="赵六", department="丙部门",
            position="操作工", status="在职",
        ))
        await db_session.flush()

        service = EmployeeSyncService(db_session)
        await service.update_roster_entry(
            number, {"department": "乙部门"}, scoped_departments={"甲部门"},
        )
        db_session.expire_all()
        rows, _total = await service.training_roster(keyword=number)
        assert rows[0]["department"] == "乙部门"

        # 范围外的人：改不了
        with pytest.raises(PermissionError):
            await service.update_roster_entry(
                other, {"department": "甲部门"}, scoped_departments={"甲部门"},
            )

    @pytest.mark.asyncio
    async def test_list_plans_empty_departments_is_fail_closed(self, db_session: AsyncSession) -> None:
        """数据范围部门集为空时年度计划列表 fail-closed：返回 0 条而不是放开全部。"""
        from app.modules.hr.models import AnnualTrainingPlan
        from app.modules.hr.repository import AnnualTrainingPlanRepository

        dept = f"部门{uuid4().hex[:6]}"
        plan = AnnualTrainingPlan(year=2026, department=dept, status="草稿")
        db_session.add(plan)
        await db_session.flush()

        plans, total = await AnnualTrainingPlanRepository(db_session).list_plans(departments=set())
        assert total == 0
        assert all(str(p.id) != str(plan.id) for p in plans)


class TestIdCardExpiry:
    def test_stays_string_for_varchar_column(self) -> None:
        """身份证有效期是 varchar 列：保持字符串原样（"2035-01-01"），不转成日期对象。"""
        from app.modules.hr.employee_sync.mapping import convert_source_fields
        data = convert_source_fields({"身份证有效期": "2035-01-01"}, reset_missing=False)
        assert data["id_card_expiry"] == "2035-01-01"


class TestImportFixes:
    @staticmethod
    def _xlsx(headers: list[str], rows: list[list[str]]) -> bytes:
        from io import BytesIO

        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        assert ws is not None
        ws.append(headers)
        for r in rows:
            ws.append(r)
        buf = BytesIO()
        wb.save(buf)
        return buf.getvalue()

    @pytest.mark.asyncio
    async def test_upload_trainers_keeps_existing_date_on_bad_cell(self, db_session: AsyncSession) -> None:
        """上传内训师表格的日期格是横杠（无效值）时不覆盖库里已有的认证日期。"""
        from app.modules.hr.models import HrTrainer
        from app.modules.hr.service import EmployeeService

        trainer = HrTrainer(
            name="内训师甲", department="甲部门",
            certification_date=date(2024, 1, 15),
        )
        db_session.add(trainer)
        await db_session.flush()

        content = self._xlsx(
            ["姓名", "部门", "认证日期"],
            [["内训师甲", "甲部门", "—"]],
        )
        result = await EmployeeService(db_session).upload_trainers(content)
        assert result["updated"] == 1
        await db_session.refresh(trainer)
        assert trainer.certification_date == date(2024, 1, 15)

    @pytest.mark.asyncio
    async def test_upload_sop_catalog_does_not_overwrite_other_department(self, db_session: AsyncSession) -> None:
        """SOP 目录上传的数据范围：越权部门（甲部门）的既有行不被覆盖，只导入授权部门行。"""
        from app.modules.hr.models import SopCatalog
        from app.modules.hr.service import EmployeeService

        db_session.add(SopCatalog(
            sop_number="SOP-X", file_name="文件X", department="甲部门",
        ))
        await db_session.flush()

        content = self._xlsx(
            ["SOP编号", "文件名称", "部门"],
            [["SOP-X", "文件X", "乙部门"], ["SOP-Y", "文件Y", "丙部门"]],
        )
        result = await EmployeeService(db_session).upload_sop_catalog(
            content, allowed_departments={"乙部门"},
        )
        assert result["created"] == 1
        rows = (await db_session.execute(
            text("SELECT department FROM hr.sop_catalog "
                 "WHERE file_name IN ('文件X','文件Y') AND is_deleted = false"),
        )).fetchall()
        assert {r[0] for r in rows} == {"甲部门", "乙部门"}

    @pytest.mark.asyncio
    async def test_upload_annual_plan_reupload_without_month_not_duplicated(self, db_session: AsyncSession) -> None:
        """年度计划重复上传（不带月份列）不重复建明细：第二次只更新原行，明细仍是 1 条。"""
        from app.modules.hr.service import EmployeeService

        dept = f"部门{uuid4().hex[:6]}"
        content = self._xlsx(
            ["年度", "部门", "培训内容"],
            [["2026", dept, "GMP培训"]],
        )
        svc = EmployeeService(db_session)
        first = await svc.upload_annual_plan(content)
        second = await svc.upload_annual_plan(content)
        assert first["created"] == 1
        assert second["created"] == 0 and second["updated"] == 1
        count = (await db_session.execute(
            text("SELECT count(*) FROM hr.annual_training_plan_items i "
                 "JOIN hr.annual_training_plans p ON i.plan_id = p.id "
                 "WHERE p.department = :d AND p.is_deleted = false AND i.is_deleted = false"),
            {"d": dept},
        )).scalar()
        assert count == 1


class TestLedgerCreateScope:
    @pytest.mark.asyncio
    async def test_restricted_user_cannot_create_other_department_ledger(self, db_session: AsyncSession) -> None:
        """受限用户给授权外部门（乙部门）的员工建培训台账时抛 ForbiddenException。"""
        from app.core.exceptions import ForbiddenException
        from app.modules.hr.api.training_ledgers import create_training_ledger
        from app.modules.hr.models import TrainingRosterProfile
        from app.modules.hr.schemas import TrainingLedgerCreate
        from app.modules.hr.service import TrainingLedgerService

        no = f"E{uuid4().hex[:8]}"
        db_session.add(TrainingRosterProfile(
            employee_number=no, name="赵六", department="乙部门",
            position="操作工", status="在职",
        ))
        await db_session.flush()
        payload = TrainingLedgerCreate(
            employee_number=no, training_date=date(2026, 11, 11),
            training_subject="越权测试",
        )
        with pytest.raises(ForbiddenException):
            await create_training_ledger(
                payload, service=TrainingLedgerService(db_session),
                session=db_session, hr_scope=_ctx("department", {"甲部门"}),
            )

    @pytest.mark.asyncio
    async def test_self_only_can_create_own_ledger(self, db_session: AsyncSession) -> None:
        """仅本人范围（self_only）的用户给自己（TEST001）建培训台账成功（201）。"""
        from app.modules.hr.api.training_ledgers import create_training_ledger
        from app.modules.hr.models import TrainingRosterProfile
        from app.modules.hr.schemas import TrainingLedgerCreate
        from app.modules.hr.service import TrainingLedgerService

        no = "TEST001"
        db_session.add(TrainingRosterProfile(
            employee_number=no, name="测试员", department="甲部门",
            position="操作工", status="在职",
        ))
        await db_session.flush()
        payload = TrainingLedgerCreate(
            employee_number=no, training_date=date(2026, 11, 11),
            training_subject="本人台账",
        )
        res = await create_training_ledger(
            payload, service=TrainingLedgerService(db_session),
            session=db_session, hr_scope=_ctx("self_only"),
        )
        assert res.status_code == 201


class TestLeaveCountScope:
    @pytest.mark.asyncio
    async def test_only_display_department_counted(self, db_session: AsyncSession) -> None:
        """部门口径只认体现部门：实际部门在本部门、体现部门在别处的人不算进来。

        请假与否看名单的「员工状态」（2026-12-11 起），不看人员状态。
        """
        from app.modules.hr.models import TrainingRosterProfile
        from app.modules.hr.service.training_attendees import (
            LeaveCounts,
            query_leave_counts,
        )

        dept, other = f"请假口径部{uuid4().hex[:6]}", f"请假他部{uuid4().hex[:6]}"
        db_session.add_all([
            TrainingRosterProfile(
                employee_number="5001", name="病假甲", department=dept,
                position="操作工", status="在职", work_status="病假",
            ),
            TrainingRosterProfile(
                employee_number="5002", name="产假甲", department=other,
                actual_department=dept, position="操作工", status="在职", work_status="产假",
            ),
        ])
        await db_session.flush()
        # 产假甲算在其体现部门名下，不算在实际部门
        assert await query_leave_counts(db_session, dept) == LeaveCounts(sick=1)
        assert await query_leave_counts(db_session, other) == LeaveCounts(maternity=1)

    @pytest.mark.asyncio
    async def test_factory_level_counts_whole_factory(self, db_session: AsyncSession) -> None:
        """「厂级」请假人数按全厂真实体现部门统计；「未分类」不是体现部门、不算。

        测试库连开发库（读有真实名单），先取基线再断言增量。
        """
        from app.modules.hr.models import TrainingRosterProfile
        from app.modules.hr.service.training_attendees import (
            LeaveCounts,
            query_leave_counts,
        )

        base = await query_leave_counts(db_session, "厂级")
        db_session.add_all([
            TrainingRosterProfile(
                employee_number=f"50{uuid4().hex[:4]}", name="厂病假甲", department=f"请假厂部{uuid4().hex[:6]}",
                position="操作工", status="在职", work_status="病假",
            ),
            TrainingRosterProfile(
                employee_number=f"50{uuid4().hex[:4]}", name="厂产假乙", department=f"请假他部{uuid4().hex[:6]}",
                position="操作工", status="在职", work_status="产假",
            ),
            TrainingRosterProfile(
                employee_number=f"50{uuid4().hex[:4]}", name="厂病假未分类", department="未分类",
                position="操作工", status="在职", work_status="病假",
            ),
        ])
        await db_session.flush()
        after = await query_leave_counts(db_session, "厂级")
        assert after == base + LeaveCounts(sick=1, maternity=1)


class TestScoreParsing:
    def test_text_grades_are_counted(self) -> None:
        """成绩解析认文字等级：优秀 90 / 合格 80 / 不合格 0，数字串转成数值。"""
        from app.modules.hr.service.training_ledgers import _parse_score
        assert _parse_score("优秀") == 90
        assert _parse_score("合格") == 80
        assert _parse_score("不合格") == 0
        assert _parse_score("85") == 85


class TestOffboardingRosterStatus:
    @pytest.mark.asyncio
    async def test_offboarding_and_restore_sync_roster_status(self, db_session: AsyncSession) -> None:
        """办理离职把培训花名册状态同步成离职；删除离职记录后恢复在职（状态双向同步）。"""
        from app.modules.hr.models import Employee, TrainingRosterProfile
        from app.modules.hr.schemas import OffboardingRecordCreate
        from app.modules.hr.service import OffboardingRecordService

        no = f"E{uuid4().hex[:8]}"
        emp = Employee(
            name="钱七", employee_number=no, department="甲部门",
            position="操作工", status="在职", hire_date=date(2020, 1, 1),
        )
        db_session.add(emp)
        await db_session.flush()
        profile = TrainingRosterProfile(
            employee_number=no, name="钱七", department="甲部门",
            position="操作工", status="在职",
        )
        db_session.add(profile)
        await db_session.flush()

        svc = OffboardingRecordService(db_session)
        rec = await svc.create_record(OffboardingRecordCreate(
            employee_id=emp.id, offboarding_date=date(2026, 11, 11),
        ))
        await db_session.refresh(profile)
        assert profile.status == "离职"

        await svc.delete_record(rec.id)
        await db_session.refresh(profile)
        assert profile.status == "在职"
