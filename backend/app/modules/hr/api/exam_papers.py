"""试卷路由：保存、列表、下载。"""

from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import paginated_response, success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.exam_papers import SaveExamPaperRequest
from app.modules.hr.service import exam_papers as svc

router = APIRouter()


@router.post("/exam-papers", summary="保存试卷")
async def save_exam_paper(
    payload: SaveExamPaperRequest,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """保存 AI 生成或手工组卷的笔试试卷，供后续复用下载。"""
    data = await svc.save_exam_paper(session, payload)
    return success_response(data=data, message="试卷已保存", status_code=201)


@router.get("/exam-papers", summary="试卷列表")
async def list_exam_papers(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """列出已保存的笔试试卷。"""
    data, total = await svc.list_exam_papers(session, hr_scope, page, page_size)
    return paginated_response(data=data, page=page, page_size=page_size, total=total)


@router.get("/exam-papers/{paper_id}/download", summary="下载试卷")
async def download_exam_paper(
    paper_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """根据已保存试卷的题目快照重新生成 Word 文档下载。"""
    buffer, filename = await svc.download_exam_paper(session, paper_id)
    return StreamingResponse(
        iter([buffer.read()]),
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )
