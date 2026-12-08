"""变更记录对三种操作人的落库：平台用户、系统、在卡片上点按钮的飞书用户。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import ArchiveChangeLog
from app.modules.safety.service.change_log import Operator, record_change


async def logs_of(db: AsyncSession, entity_id: str) -> list[ArchiveChangeLog]:
    result = await db.execute(
        select(ArchiveChangeLog).where(ArchiveChangeLog.entity_id == entity_id)
    )
    return list(result.scalars().all())


async def test_feishu_operator_records_the_role_name_and_the_feishu_account(
    db_session: AsyncSession,
) -> None:
    operator = Operator.from_feishu("王培训师", "u_wang")

    await record_change(
        db_session,
        archive_id=None,
        entity="level_progress",
        entity_id="m2-feishu-operator",
        field_name="status",
        old_value="待约课",
        new_value="培训中",
        operator=operator,
        reason="在卡片上点「约课」",
    )

    (row,) = await logs_of(db_session, "m2-feishu-operator")
    assert row.operator_type == "feishu"
    assert row.operator_name == "王培训师"
    assert row.operator_user_id is None
    assert row.operator_feishu_user_id == "u_wang"
    assert (row.old_value, row.new_value) == ("待约课", "培训中")


async def test_feishu_operator_without_an_account_is_still_recorded(
    db_session: AsyncSession,
) -> None:
    """旧格式回调可能只带 open_id、没有 user_id：留痕不因此失败。"""

    await record_change(
        db_session,
        archive_id=None,
        entity="level_progress",
        entity_id="m2-feishu-operator-no-id",
        field_name="status",
        old_value=None,
        new_value="培训中",
        operator=Operator.from_feishu("王培训师", None),
    )

    (row,) = await logs_of(db_session, "m2-feishu-operator-no-id")
    assert row.operator_type == "feishu"
    assert row.operator_feishu_user_id is None
