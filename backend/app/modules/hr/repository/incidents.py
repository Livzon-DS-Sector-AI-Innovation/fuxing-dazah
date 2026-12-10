"""工伤/劳动纠纷台账数据访问。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import HrIncidentRecord


class IncidentRepository:
    """工伤/劳动纠纷台账（hr.hr_incident_records）的查询与写入。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_records(
        self,
        *,
        incident_type: str | None,
        year: int | None,
        scoped_departments: frozenset[str] | None,
    ) -> list[HrIncidentRecord]:
        """列表 / 导出共用的查询：类型与年份筛选、部门数据范围，按发生日期倒序。

        scoped_departments 为 None 表示不限部门；只要是集合（包括空集合）就加过滤——
        受限范围但解析不到授权部门时空集合 IN 查不到任何记录（fail-closed），不能放开成全量。
        """
        q = select(HrIncidentRecord).where(HrIncidentRecord.is_deleted == False)  # noqa: E712
        if incident_type:
            q = q.where(HrIncidentRecord.incident_type == incident_type)
        if year:
            q = q.where(HrIncidentRecord.occurred_date.like(f"{year}%"))
        if scoped_departments is not None:
            q = q.where(HrIncidentRecord.department.in_(scoped_departments))
        rows = (await self.session.execute(q.order_by(HrIncidentRecord.occurred_date.desc()))).scalars().all()
        return list(rows)

    async def get_active(self, incident_id: UUID) -> HrIncidentRecord | None:
        """按 ID 查询未删除的台账记录。"""
        return (await self.session.execute(
            select(HrIncidentRecord).where(
                HrIncidentRecord.id == incident_id, HrIncidentRecord.is_deleted == False  # noqa: E712
            )
        )).scalar_one_or_none()

    async def create(self, record: HrIncidentRecord) -> HrIncidentRecord:
        self.session.add(record)
        await self.session.flush()
        return record

    async def flush(self) -> None:
        await self.session.flush()
