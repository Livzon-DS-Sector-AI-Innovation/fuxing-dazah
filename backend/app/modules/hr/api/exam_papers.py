"""试卷路由：保存、列表、下载。"""

from datetime import date
from typing import Any
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.service.training_template_store import render_training_document

router = APIRouter()


class SaveExamPaperRequest(BaseModel):
    subject: str
    department: str | None = None
    training_date: str | None = None
    training_method: str | None = None
    questions: dict[str, Any] | None = None
    full_score: int = 100
    pass_line: int = 80
    choice_count: int = 0
    true_false_count: int = 0
    multi_choice_count: int = 0
    fill_blank_count: int = 0


@router.post("/exam-papers", summary="保存试卷")
async def save_exam_paper(
    payload: SaveExamPaperRequest,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """保存 AI 生成或手工组卷的笔试试卷，供后续复用下载。"""
    from app.modules.hr.models import ExamPaper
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
    return success_response(data={"id": str(paper.id)}, message="试卷已保存", status_code=201)


@router.get("/exam-papers", summary="试卷列表")
async def list_exam_papers(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """列出已保存的笔试试卷。"""
    from app.modules.hr.models import ExamPaper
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
    return paginated_response(data=data, page=page, page_size=page_size, total=total)


@router.get("/exam-papers/{paper_id}/download", summary="下载试卷")
async def download_exam_paper(
    paper_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """根据已保存试卷的题目快照重新生成 Word 文档下载。"""
    from app.modules.hr.models import ExamPaper
    from app.modules.hr.service.exam_paper_generator import generate_exam_paper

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
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )
