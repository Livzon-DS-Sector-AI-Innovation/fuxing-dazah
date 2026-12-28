"""年度培训总结路由：按部门 × 品种一键生成年度总结（正文 + 附件）zip。"""

from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.service import annual_training_summary as svc

router = APIRouter()

_ZIP_MIME = "application/zip"


@router.get("/training-annual-summary/export", summary="一键生成年度培训总结")
async def export_annual_training_summary(
    year: int = Query(..., ge=1900, le=2100, description="总结年度，如 2026"),
    department: str | None = Query(
        None, description="只生成该部门（仍按品种切分）；不传按账号授权范围"
    ),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """按当前账号授权范围生成年度培训总结：每个部门 × 品种一份（正文 + 附件两份
    docx），全部打包 zip。统计口径见 service 模块 docstring（部门自行组织的培训，
    SOP 只计数字不进附件）。"""
    buffer, filename = await svc.export_annual_training_summaries(
        session, hr_scope, year, department
    )
    return StreamingResponse(
        iter([buffer.read()]),
        media_type=_ZIP_MIME,
        headers={
            "Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"
        },
    )
