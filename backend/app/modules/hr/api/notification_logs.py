"""邮件通知记录路由（offer / 离职证明发送日志）。"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope, require_hr_access
from app.modules.hr.schemas.system_settings import NotificationLogBatchDelete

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


@router.delete("/notification-logs/{log_id}", summary="删除一条邮件通知记录")
async def delete_notification_log(
    log_id: UUID,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    """通知记录页行内删除：软删除，列表不再显示（与数据管理同口径，需系统设置管理权限）。"""
    from app.modules.hr.repository import EmailLogRepository
    from app.platform.audit.service import record_audit_log

    deleted = await EmailLogRepository.soft_delete(session, [log_id], hr_scope)
    if not deleted:
        raise HTTPException(404, "通知记录不存在或已删除")
    await record_audit_log(
        session, action="hr.notification_log.delete", user=hr_scope.user,
        resource_type="hr_notification_log", resource_id=log_id,
        old_value=deleted[0],
    )
    return success_response(message="已删除")


@router.post("/notification-logs/batch-delete", summary="批量删除邮件通知记录")
async def batch_delete_notification_logs(
    payload: NotificationLogBatchDelete,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(require_hr_access("hr:settings:manage")),
) -> JSONResponse:
    """通知记录页勾选删除：已删 / 不在数据范围内的 id 跳过，返回实际删除条数。"""
    from app.modules.hr.repository import EmailLogRepository
    from app.platform.audit.service import record_audit_log

    deleted = await EmailLogRepository.soft_delete(session, payload.ids, hr_scope)
    if deleted:
        await record_audit_log(
            session, action="hr.notification_log.delete", user=hr_scope.user,
            resource_type="hr_notification_log", old_value={"records": deleted},
        )
    return success_response(
        data={"deleted": len(deleted)},
        message=f"已删除 {len(deleted)} 条通知记录" if deleted else "所选记录已被删除，无需重复操作",
    )
