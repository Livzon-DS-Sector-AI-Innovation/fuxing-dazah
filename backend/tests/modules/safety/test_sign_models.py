"""签字记录与退回记录（M4，01 卡）：表约束与默认值。

外部行为：状态默认「待建行」、退回次数与不确定标记有默认；(档案,级次,签字角色)
的活行唯一（软删安全的部分唯一索引）——同键第二条活行写不进去，软删后可以再建；
退回记录整行落库（被清除图的存储键、校验值、判定特征值），读回一致。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import now
from app.modules.safety.constants import SIGN_ROLE_EDUCATEE, SIGN_ROW_PENDING
from app.modules.safety.models import SignatureReturn, SignRecord

ARCHIVE = uuid.uuid4()


async def test_defaults_and_roundtrip(db_session: AsyncSession) -> None:
    record = SignRecord(
        archive_id=ARCHIVE,
        level_code="company",
        sign_role=SIGN_ROLE_EDUCATEE,
        signee_name="张三",
        signee_feishu_user_id="user-zhang",
    )
    db_session.add(record)
    await db_session.flush()
    assert record.id is not None
    assert record.status == SIGN_ROW_PENDING
    assert record.return_count == 0
    assert record.attempts == 0
    assert record.uncertain is False


async def test_unique_live_record_per_sign_point(db_session: AsyncSession) -> None:
    first = SignRecord(
        archive_id=ARCHIVE, level_code="company", sign_role=SIGN_ROLE_EDUCATEE
    )
    db_session.add(first)
    await db_session.flush()

    duplicate = SignRecord(
        archive_id=ARCHIVE, level_code="company", sign_role=SIGN_ROLE_EDUCATEE
    )
    db_session.add(duplicate)
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()

    # 软删之后同键可以再建（更正重建签字点的路径）
    first.is_deleted = True
    await db_session.flush()
    again = SignRecord(
        archive_id=ARCHIVE, level_code="company", sign_role=SIGN_ROLE_EDUCATEE
    )
    db_session.add(again)
    await db_session.flush()
    assert again.id != first.id


async def test_signature_return_roundtrip(db_session: AsyncSession) -> None:
    record = SignRecord(
        archive_id=ARCHIVE, level_code="company", sign_role="educator"
    )
    db_session.add(record)
    await db_session.flush()
    entry = SignatureReturn(
        sign_record_id=record.id,
        returned_at=now(),
        reason="判定为输入签字，清除后要求本人手写重签",
        removed_storage_key="safety/signatures/removed/abc.png",
        removed_sha256="a" * 64,
        features={"stroke_width": 6.2, "softness": 0.31, "levels": 250},
    )
    db_session.add(entry)
    await db_session.flush()

    read_back = (
        await db_session.execute(select(SignatureReturn).where(SignatureReturn.sign_record_id == record.id))
    ).scalar_one()
    assert read_back.reason.startswith("判定为输入签字")
    assert read_back.removed_sha256 == "a" * 64
    assert read_back.features is not None
    assert read_back.features["stroke_width"] == pytest.approx(6.2)
