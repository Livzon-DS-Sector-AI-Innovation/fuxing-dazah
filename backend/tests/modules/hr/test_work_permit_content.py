"""上岗证的培训内容口径 —— 三门必修课在前，岗位 SOP 板块内容在后。

业务背景（2026-12-18 用户口径）：新员工入职培训不管什么岗位都必然有三门必修课
（企业文化与制度 / 安全培训教育 / GMP基础知识，授课人固定为刘欣文 / 段荣梅 /
徐媛）。上岗证的「培训内容」= 必修课 + 培训计划表里按岗位带出的 SOP 板块内容；
「培训指导人员」= 必修课授课人 + 计划表各行选的培训师。必修课由后端在上岗证
生成时固定注入（页面计划表不显示，岗前培训计划 / 培训记录导出不受影响）。
"""

import io
from datetime import date

from docx import Document

from app.modules.hr.service.training_person import TrainingPerson
from app.modules.hr.service.work_permit_generator import generate_work_permit


def _person() -> TrainingPerson:
    """一名培训人员名单人员（不连库，直接构造）。"""
    return TrainingPerson(
        employee_number="WP001", name="张三", department="甲部门", position="检验员",
        job_category=None, status="在职", hire_date=date(2026, 12, 8),
        education="本科", graduation_date=date(2024, 6, 30),
    )


def _labeled_cell(content: bytes, label: str) -> str:
    """取上岗证里以 label 开头的那一格（培训内容 / 培训指导人员两行）替换后的完整文字。"""
    doc = Document(io.BytesIO(content))
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell.text.strip().startswith(label):
                    return cell.text
    raise AssertionError(f"上岗证模板里没找到「{label}」行")


class TestWorkPermitRequiredCourses:
    def test_required_courses_precede_position_content(self) -> None:
        """上岗证培训内容=必修课在前、岗位 SOP 板块内容在后，培训指导人员带上页面选的培训师。

        业务目标：HR 按岗位填完计划表导出上岗证，证上的培训内容对得上
        「公司统一必修课 + 该岗位 SOP 板块」的口径，不缺必修课、不漏培训师。
        """
        buf = generate_work_permit(_person(), training_items=[
            {"content": "产品标准", "trainer": "王五", "plan_date": "2026-12-01"},
            {"content": "检验操作规程", "trainer": "赵六", "plan_date": "2026-12-20"},
        ])
        content = _labeled_cell(buf.getvalue(), "培训内容")
        assert "企业文化与制度、安全培训教育、GMP基础知识、产品标准、检验操作规程" in content
        trainer = _labeled_cell(buf.getvalue(), "培训指导人员")
        assert "刘欣文、段荣梅、徐媛、王五、赵六" in trainer

    def test_permit_without_items_still_lists_required_courses(self) -> None:
        """没选岗位 / 没带培训项时，上岗证也必然有这三门必修课和固定授课人。

        业务目标：必修课「不管什么岗位都必然有」——即使页面计划表是空的，
        导出的上岗证培训内容也不留空、授课人不缺。
        """
        buf = generate_work_permit(_person(), training_items=None)
        content = _labeled_cell(buf.getvalue(), "培训内容")
        assert "企业文化与制度、安全培训教育、GMP基础知识" in content
        trainer = _labeled_cell(buf.getvalue(), "培训指导人员")
        assert "刘欣文、段荣梅、徐媛" in trainer

    def test_page_rows_named_like_required_courses_are_deduped(self) -> None:
        """页面里手工补了与必修课同名的行 / 选了同名授课人时，上岗证上不重复。

        业务目标：HR 在计划表里补了「安全培训教育」、培训师恰好也选了刘欣文，
        导出的上岗证上这门课、这个人都只出现一次，按必修课的固定口径写。
        """
        buf = generate_work_permit(_person(), training_items=[
            {"content": "安全培训教育", "trainer": "刘欣文", "plan_date": "2026-12-05"},
            {"content": "产品标准", "trainer": "刘欣文"},
        ])
        content = _labeled_cell(buf.getvalue(), "培训内容")
        assert content.count("安全培训教育") == 1
        assert "企业文化与制度、安全培训教育、GMP基础知识、产品标准" in content
        trainer = _labeled_cell(buf.getvalue(), "培训指导人员")
        assert trainer.count("刘欣文") == 1

    def test_required_courses_do_not_affect_date_range(self) -> None:
        """培训起止日期只按计划表各行的完成期限算，必修课不占起止日期。

        业务目标：必修课没有计划日期，起止日期仍写岗位 SOP 板块各行最早~最晚
        一天（点分写法），不因为注入必修课而变成空或错位。
        """
        buf = generate_work_permit(_person(), training_items=[
            {"content": "产品标准", "trainer": "王五", "plan_date": "2026-12-20"},
            {"content": "检验操作规程", "trainer": "赵六", "plan_date": "2026-12-01"},
        ])
        content = _labeled_cell(buf.getvalue(), "培训起止日期")
        assert "2026.12.01 ~ 2026.12.20" in content
