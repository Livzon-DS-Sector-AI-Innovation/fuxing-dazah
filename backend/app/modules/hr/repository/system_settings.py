"""系统设置与数据管理的数据访问：KV 读写、表清单、行数统计与清空。"""

from sqlalchemy import CursorResult, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import SystemSetting


class SystemSettingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ── KV 设置 ──

    async def list_active(self) -> list[SystemSetting]:
        """全部未删除的设置行。"""
        r = await self.session.execute(
            select(SystemSetting).where(SystemSetting.is_deleted == False)  # noqa: E712
        )
        return list(r.scalars().all())

    async def get_by_key(self, key: str) -> SystemSetting | None:
        """按键取设置行（含已删除，保存时据此更新或新增）。"""
        r = await self.session.execute(select(SystemSetting).where(SystemSetting.key == key))
        return r.scalar_one_or_none()

    def add(self, setting: SystemSetting) -> None:
        self.session.add(setting)

    # ── 数据管理 ──

    async def list_hr_tables(self, skip: list[str] | None = None) -> list[str]:
        """hr schema 下所有表名；传 skip 时按数组排除（参数绑定，无拼接）。"""
        if skip is None:
            r = await self.session.execute(
                text("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'hr'")
            )
        else:
            r = await self.session.execute(
                text("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = 'hr' AND tablename != ALL(:skip)"),
                {"skip": skip},
            )
        return [row[0] for row in r.all()]

    async def count_table_rows(self, table: str) -> int:
        """整表行数（表名来自 pg_tables 清单，非用户输入）。"""
        cnt = (await self.session.execute(text(f"SELECT COUNT(*) FROM hr.{table}"))).scalar() or 0
        return cnt

    async def clear_table(self, table: str) -> None:
        await self.session.execute(text(f"DELETE FROM hr.{table}"))

    async def count_test_rows(self, table: str, where: str) -> int:
        """按测试数据规则统计行数（where 为代码内常量，无注入风险）。"""
        cnt = (await self.session.execute(
            text(f"SELECT COUNT(*) FROM hr.{table} WHERE {where} AND is_deleted = false")
        )).scalar() or 0
        return cnt

    async def clear_test_rows(self, table: str, where: str) -> int:
        """按测试数据规则物理删除，返回删除行数（where 为代码内常量）。"""
        result = await self.session.execute(text(f"DELETE FROM hr.{table} WHERE {where}"))
        if isinstance(result, CursorResult):
            return result.rowcount or 0
        return 0
