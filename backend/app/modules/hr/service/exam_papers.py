"""试卷业务逻辑：保存、列表查询、下载取卷。

从 api/exam_papers.py 下沉的路由逻辑：HTTP 层（响应构造、Word 流下载头）留在 api。
"""

from datetime import date
from io import BytesIO
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import ExamPaper
from app.modules.hr.schemas.exam_papers import SaveExamPaperRequest
from app.modules.hr.service.exam_paper_generator import generate_exam_paper
from app.modules.hr.service.training_template_store import render_training_document


async def save_exam_paper(session: AsyncSession, payload: SaveExamPaperRequest) -> dict[str, str]:
    """保存 AI 生成或手工组卷的笔试试卷，供后续复用下载。"""
    paper = ExamPaper(
        subject=payload.subject,
        department=payload.department,
        training_date=date.fromisoformat(payload.training_date) if payload.training_date else None,
        training_method=payload.training_method,
        questions=payload.questions,
        full_score=payload.full_score,
        pass_line=payload.pass_line,
        choice_count=payload.choice_count,
        true_false_count=payload.true_false_count,
        multi_choice_count=payload.multi_choice_count,
        fill_blank_count=payload.fill_blank_count,
    )
    session.add(paper)
    await session.commit()
    return {"id": str(paper.id)}


async def list_exam_papers(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    page: int,
    page_size: int,
) -> tuple[list[dict[str, Any]], int]:
    """列出已保存的笔试试卷。"""
    q = select(ExamPaper).where(ExamPaper.is_deleted == False).order_by(ExamPaper.created_at.desc())  # noqa: E712
    total_q = select(func.count()).select_from(ExamPaper).where(ExamPaper.is_deleted == False)  # noqa: E712
    if not hr_scope.is_unrestricted:
        # 数据范围受限角色看授权部门 + 「厂级」的试卷（同年度计划口径）；
        # 无部门归属的试卷（AI 出题页保存，表单里没有部门）视为公共卷，所有人可见。
        # NULL 必须显式列出——SQL 里 NULL IN (...) 不命中，漏掉它 AI 出题页存的
        # 试卷在受限账号的「资料下载」里永远找不到（2026-12-10）。
        visible_depts = set(hr_scope.scoped_departments) | {"厂级"}
        visible = or_(ExamPaper.department.is_(None), ExamPaper.department.in_(visible_depts))
        q = q.where(visible)
        total_q = total_q.where(visible)
    total = (await session.execute(total_q)).scalar() or 0
    papers = (await session.execute(q.offset((page - 1) * page_size).limit(page_size))).scalars().all()
    data = [{
        "id": str(p.id),
        "subject": p.subject,
        "department": p.department,
        "training_date": str(p.training_date) if p.training_date else None,
        "training_method": p.training_method,
        "full_score": p.full_score,
        "pass_line": p.pass_line,
        "choice_count": p.choice_count,
        "true_false_count": p.true_false_count,
        "multi_choice_count": p.multi_choice_count,
        "fill_blank_count": p.fill_blank_count,
        "source": p.source,
        "created_at": str(p.created_at) if p.created_at else None,
    } for p in papers]
    return data, total


async def download_exam_paper(session: AsyncSession, paper_id: UUID) -> tuple[BytesIO, str]:
    """根据已保存试卷的题目快照重新生成 Word 文档，返回 (文档流, 下载文件名)。"""
    q = select(ExamPaper).where(ExamPaper.id == paper_id, ExamPaper.is_deleted == False)  # noqa: E712
    r = await session.execute(q)
    paper = r.scalar_one_or_none()
    if not paper:
        raise HTTPException(404, "试卷不存在")

    buffer = await render_training_document(
        session, "exam_paper",
        lambda tb: generate_exam_paper(paper, template_bytes=tb),
    )
    filename = f"笔试试卷_{paper.subject}.docx"
    return buffer, filename
