"""SOP 二级转训日期下限（2026-12-25 对齐厂级二级）：场次日期只能选一级培训日期
（登记表课时/完成时间日期，回落登记表「培训日期」）之后（含当天）。

登记表两处日期都没填时，安排带日期的场次被拦下，先补一级日期。
"""

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.modules.hr.conftest import _rand

RECORDS = "/api/v1/hr/sop-training-records"


async def _create_record(
    client: AsyncClient, *, training_date: str | None = None, complete_time: str | None = None,
    method: str = "T",
) -> str:
    dept = f"部{_rand()}"
    res = await client.post(RECORDS, json={
        "year": "2026",
        "training_date": training_date,
        "file_name": f"文件{_rand()}",
        "file_no": f"SOP.99.{_rand()}.001",
        "method": method,
        "complete_time": complete_time,
        "involved_departments": [dept],
        "initiator_department": "QA",
    })
    assert res.status_code == 201, res.text
    return res.json()["data"]["id"], dept


async def _sync_sessions(
    client: AsyncClient, record_id: str, dept: str, sessions: list[dict],
) -> tuple[int, str]:
    res = await client.put(
        f"{RECORDS}/{record_id}/entry-sessions",
        json={"department": dept, "sessions": sessions},
    )
    return res.status_code, res.text


class TestEntrySessionDateFloor:
    async def test_entry_date_cannot_be_before_level1_date(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """一级日期取课时/完成时间里的日期（2026.01.05）：早于它的场次日期 400，当天与之后放行。"""
        record_id, dept = await _create_record(
            client, training_date="2026-01-05", complete_time="2026.01.05(14:00-15:00)",
        )
        status, text = await _sync_sessions(client, record_id, dept, [
            {"training_date": "2026-01-01"},
        ])
        assert status == 400
        assert "不能早于一级培训日期" in text and "2026-01-05" in text
        # 当天（一级培训当天转训）放行
        status, text = await _sync_sessions(client, record_id, dept, [
            {"training_date": "2026-01-05"},
        ])
        assert status == 200, text
        # 之后放行
        status, text = await _sync_sessions(client, record_id, dept, [
            {"training_date": "2026-02-01"},
        ])
        assert status == 200, text

    async def test_level1_date_falls_back_to_record_training_date(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """没填课时/完成时间时，一级日期回落登记表「培训日期」。"""
        record_id, dept = await _create_record(client, training_date="2026-03-10")
        status, text = await _sync_sessions(client, record_id, dept, [
            {"training_date": "2026-03-09"},
        ])
        assert status == 400
        assert "不能早于一级培训日期" in text and "2026-03-10" in text
        status, _text = await _sync_sessions(client, record_id, dept, [
            {"training_date": "2026-03-10"},
        ])
        assert status == 200

    async def test_no_level1_date_blocks_dated_sessions(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """登记表培训日期与课时/完成时间都没填：带日期的场次被拦下（先补一级日期）。"""
        record_id, dept = await _create_record(client)
        status, text = await _sync_sessions(client, record_id, dept, [
            {"training_date": "2026-04-01"},
        ])
        assert status == 400
        assert "登记表还没填培训日期/完成时间" in text

    async def test_undated_sessions_still_allowed_without_level1_date(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """没填一级日期时，不填日期的场次仍可保存（保持旧行为：没填按当天兜底）。"""
        record_id, dept = await _create_record(client)
        status, text = await _sync_sessions(client, record_id, dept, [{}])
        assert status == 200, text
