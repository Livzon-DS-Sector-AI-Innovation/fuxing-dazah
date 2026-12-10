"""工伤/劳动纠纷台账服务。"""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.models import HrIncidentRecord
from app.modules.hr.repository.incidents import IncidentRepository
from app.modules.hr.schemas.incidents import IncidentCreate, IncidentUpdate


class IncidentService:
    """工伤/劳动纠纷台账服务：类型白名单校验与部门写入范围校验。"""

    def __init__(self, session: AsyncSession) -> None:
        self.repo = IncidentRepository(session)

    async def list_records(
        self,
        *,
        incident_type: str | None,
        year: int | None,
        hr_scope: HrAccessContext,
    ) -> list[HrIncidentRecord]:
        """列表 / 导出共用的查询（类型、年份筛选与部门数据范围同口径）。"""
        scoped: frozenset[str] | None = None
        if not hr_scope.is_unrestricted and hr_scope.data_scope != "self_only":
            scoped = hr_scope.scoped_departments
        return await self.repo.list_records(
            incident_type=incident_type, year=year, scoped_departments=scoped,
        )

    async def create_incident(
        self, payload: IncidentCreate, hr_scope: HrAccessContext,
    ) -> HrIncidentRecord:
        """新增台账记录。incident_type 白名单校验；填了部门则校验写入范围。"""
        if payload.incident_type not in ("work_injury", "labor_dispute"):
            raise HTTPException(400, "incident_type 仅支持 work_injury / labor_dispute")
        if payload.department:
            hr_scope.ensure_dept_writable([payload.department])
        rec = HrIncidentRecord(**payload.model_dump())
        return await self.repo.create(rec)

    async def update_incident(
        self, incident_id: UUID, payload: IncidentUpdate, hr_scope: HrAccessContext,
    ) -> None:
        """按传入字段部分更新（None 字段跳过）；填了部门则校验写入范围。"""
        rec = await self.repo.get_active(incident_id)
        if not rec:
            raise HTTPException(404, "记录不存在")
        data = payload.model_dump(exclude_none=True)
        if data.get("department"):
            hr_scope.ensure_dept_writable([data["department"]])
        for key, value in data.items():
            setattr(rec, key, value)
        await self.repo.flush()

    async def delete_incident(self, incident_id: UUID) -> None:
        """软删除台账记录。"""
        rec = await self.repo.get_active(incident_id)
        if not rec:
            raise HTTPException(404, "记录不存在")
        rec.is_deleted = True
        await self.repo.flush()
