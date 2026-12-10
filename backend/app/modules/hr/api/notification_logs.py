"""邮件通知记录路由（offer / 离职证明发送日志）。"""

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.modules.hr.deps import HrAccessContext, get_hr_scope

router = APIRouter()


@router.get("/notification-logs", summary="邮件通知记录（offer / 离职证明发送日志）")
async def list_notification_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """通知记录页：email_logs 里 offer 与离职证明的发送结果（含失败原因）。"""
    from app.core.response import paginated_response
    from app.modules.hr.repository import EmailLogRepository

    total, rows = await EmailLogRepository.list_logs(session, page, page_size, hr_scope)
    return paginated_response(
        data=[{
            "id": str(r.id),
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "employee_name": r.employee_name,
            "recipient": r.recipient,
            "email_type": r.email_type,
            "subject": r.subject,
            "status": r.status,
            "error_message": r.error_message,
        } for r in rows],
        page=page, page_size=page_size, total=total,
    )
