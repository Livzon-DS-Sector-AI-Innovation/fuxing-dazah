"""考试配置与考试场次（M3）：设置键登记与留痕、校验、问卷星核对、场次表约束。

外部行为（02 卡）：开关开着必须配全卷信息；保存卷配置时核对问卷星的满分与题量，
对不上 400 拒绝且什么都不写；问卷星不可达允许保存并留下「未核对」提示；补考次数
与冷却可配、负数被拒；场次表 (档案,级次,场次号) 与 token 都唯一。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety import repository
from app.modules.safety.models import ArchiveChangeLog, ModuleSetting
from app.modules.safety.service import exam_config
from app.modules.safety.wenjuanxing.client import WenjuanxingClient
from tests.modules.safety.conftest import log_window
from tests.modules.safety.fake_wenjuanxing import FakeWenjuanxing

VID = "402606389"
PAPER: dict[str, object] = {
    "vid": VID,
    "url": "https://www.wjx.cn/vm/wettNqL.aspx",
    "title": "M3_公司级安全考试_可删",
    "question_count": 3,
    "total_score": 100.0,
}


async def _no_sleep(_seconds: float) -> None:
    return None


def fake_client(fake: FakeWenjuanxing) -> WenjuanxingClient:
    """连着假问卷星的真客户端：传输层换掉，请求形状照旧被校验。"""
    return WenjuanxingClient(
        "test-key", http=httpx.AsyncClient(transport=fake.transport()), sleeper=_no_sleep
    )


@pytest.fixture
def patch_survey_client(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[FakeWenjuanxing]:
    """把设置接口里的问卷星核对客户端换成连着假件的，返回假件供断言。"""
    fake = FakeWenjuanxing()
    monkeypatch.setattr(exam_config, "open_wjx_client", lambda: fake_client(fake))
    yield fake


async def _clear_settings(db_session: AsyncSession) -> None:
    for row in (await db_session.execute(select(ModuleSetting))).scalars().all():
        await db_session.delete(row)
    await db_session.flush()


async def _stored(db_session: AsyncSession) -> dict[str, str]:
    rows = (await db_session.execute(select(ModuleSetting))).scalars().all()
    return {row.key: row.value or "" for row in rows}


async def _logs(db_session: AsyncSession) -> list[ArchiveChangeLog]:
    stmt = (
        select(ArchiveChangeLog)
        .where(
            ArchiveChangeLog.entity == "module_setting",
            ArchiveChangeLog.changed_at >= log_window.since,
        )
        .order_by(ArchiveChangeLog.created_at, ArchiveChangeLog.field_name)
    )
    return list((await db_session.execute(stmt)).scalars().all())


# ── 设置：读取与保存 ──


async def test_exam_settings_have_defaults(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _clear_settings(db_session)

    data = (await db_client.get("/api/v1/safety/settings")).json()["data"]["values"]

    assert data["exam_company_enabled"] is False
    assert data["exam_department_enabled"] is False
    assert data["exam_team_enabled"] is False
    assert data["exam_company_paper"] is None
    assert data["exam_retake_limit"] == 2
    assert data["exam_retake_cooldown_hours"] == 12
    assert data["exam_check_warning"] == ""


async def test_put_paper_and_enabled_stores_per_level_and_logs(
    db_client: AsyncClient, db_session: AsyncSession, patch_survey_client: FakeWenjuanxing
) -> None:
    await _clear_settings(db_session)
    patch_survey_client.add_survey(
        VID, title=str(PAPER["title"]), total_score=100.0, question_count=3
    )

    res = await db_client.put(
        "/api/v1/safety/settings",
        json={
            "exam_company_paper": PAPER,
            "exam_company_enabled": True,
            "exam_retake_limit": 3,
        },
    )

    assert res.status_code == 200, res.text
    values = res.json()["data"]["values"]
    assert values["exam_company_paper"] == PAPER
    assert values["exam_company_enabled"] is True
    assert values["exam_retake_limit"] == 3
    assert values["exam_check_warning"] == ""  # 核对通过，无告警

    stored = await _stored(db_session)
    assert json.loads(stored["exam.company_paper"]) == PAPER
    assert stored["exam.company_enabled"] == "true"
    assert stored["exam.retake_limit"] == "3"

    tuples = [(row.field_name, row.old_value, row.new_value) for row in await _logs(db_session)]
    assert ("exam.company_enabled", None, "true") in tuples
    assert ("exam.retake_limit", None, "3") in tuples
    assert ("exam.company_paper", None, json.dumps(PAPER, ensure_ascii=False)) in tuples


async def test_enabled_without_paper_is_rejected_and_nothing_saved(
    db_client: AsyncClient, db_session: AsyncSession
) -> None:
    await _clear_settings(db_session)

    res = await db_client.put("/api/v1/safety/settings", json={"exam_company_enabled": True})

    assert res.status_code == 400
    assert "配全" in res.json()["message"]
    assert (await _stored(db_session)).get("exam.company_enabled") is None


async def test_paper_mismatch_with_survey_is_rejected_and_keeps_old(
    db_client: AsyncClient,
    db_session: AsyncSession,
    patch_survey_client: FakeWenjuanxing,
) -> None:
    await _clear_settings(db_session)
    patch_survey_client.add_survey(
        VID, title=str(PAPER["title"]), total_score=100.0, question_count=3
    )
    first = await db_client.put(
        "/api/v1/safety/settings", json={"exam_company_paper": PAPER}
    )
    assert first.status_code == 200

    wrong = {**PAPER, "total_score": 90.0}
    res = await db_client.put("/api/v1/safety/settings", json={"exam_company_paper": wrong})

    assert res.status_code == 400
    assert "对不上" in res.json()["message"]
    values = (await db_client.get("/api/v1/safety/settings")).json()["data"]["values"]
    assert values["exam_company_paper"] == PAPER  # 拒绝后原配置原样保留


async def test_question_count_mismatch_is_rejected_too(
    db_client: AsyncClient, patch_survey_client: FakeWenjuanxing
) -> None:
    patch_survey_client.add_survey(
        VID, title=str(PAPER["title"]), total_score=100.0, question_count=5
    )

    res = await db_client.put("/api/v1/safety/settings", json={"exam_company_paper": PAPER})

    assert res.status_code == 400
    assert "对不上" in res.json()["message"]


async def test_survey_unreachable_saves_with_warning_then_clears(
    db_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _clear_settings(db_session)
    monkeypatch.setattr(exam_config, "open_wjx_client", lambda: None)  # 未配 ApiKey

    res = await db_client.put(
        "/api/v1/safety/settings",
        json={"exam_company_paper": PAPER, "exam_company_enabled": True},
    )

    assert res.status_code == 200, res.text
    values = res.json()["data"]["values"]
    assert values["exam_company_paper"] == PAPER
    assert "未核对" in values["exam_check_warning"]

    # 之后问卷星可用了：再保存一次（哪怕值没变也不会写——手动触发一次核对）
    fake = FakeWenjuanxing()
    fake.add_survey(VID, title=str(PAPER["title"]), total_score=100.0, question_count=3)
    monkeypatch.setattr(exam_config, "open_wjx_client", lambda: fake_client(fake))

    res2 = await db_client.put(
        "/api/v1/safety/settings", json={"exam_company_enabled": True}
    )

    assert res2.status_code == 200
    assert (
        res2.json()["data"]["values"]["exam_check_warning"] == ""
    )  # 核对通过清掉告警


async def test_survey_business_error_is_rejected(
    db_client: AsyncClient,
    db_session: AsyncSession,
    patch_survey_client: FakeWenjuanxing,
) -> None:
    """问卷星回业务错误（卷不存在、ApiKey 没权限）＝最常见的配错方式：拒绝保存（400）。"""
    await _clear_settings(db_session)
    patch_survey_client.error_queue = ["无权限"]

    res = await db_client.put("/api/v1/safety/settings", json={"exam_company_paper": PAPER})

    assert res.status_code == 400, res.text
    assert "核对失败" in res.json()["message"]
    values = (await db_client.get("/api/v1/safety/settings")).json()["data"]["values"]
    assert not values.get("exam_company_paper")  # 拒绝后没有落库


async def test_retake_settings_reject_negatives(
    db_client: AsyncClient,
) -> None:
    base = "/api/v1/safety/settings"
    assert (await db_client.put(base, json={"exam_retake_limit": -1})).status_code == 422
    assert (
        await db_client.put(base, json={"exam_retake_cooldown_hours": 0})
    ).status_code == 422

    res = await db_client.put(
        base, json={"exam_retake_limit": 1, "exam_retake_cooldown_hours": 6}
    )
    assert res.status_code == 200
    values = res.json()["data"]["values"]
    assert (values["exam_retake_limit"], values["exam_retake_cooldown_hours"]) == (1, 6)


async def test_load_settings_parses_exam_fields(
    db_session: AsyncSession,
) -> None:
    await repository.upsert_raw_settings(
        db_session,
        {
            "exam.company_enabled": "true",
            "exam.company_paper": json.dumps(PAPER, ensure_ascii=False),
            "exam.retake_limit": "1",
            "exam.retake_cooldown_hours": "6",
            "exam.check_warning": "问卷星未配置，未核对",
        },
    )

    from app.modules.safety.service.config import load_settings

    settings = await load_settings(db_session)

    assert settings.exam_enabled_for("company") is True
    assert settings.exam_department_enabled is False
    paper = settings.exam_company_paper
    assert paper is not None and paper.vid == VID and paper.question_count == 3
    assert (settings.exam_retake_limit, settings.exam_retake_cooldown_hours) == (1, 6)
    assert settings.exam_check_warning == "问卷星未配置，未核对"


async def test_load_settings_falls_back_on_bad_exam_values(
    db_session: AsyncSession,
) -> None:
    await repository.upsert_raw_settings(
        db_session,
        {
            "exam.company_paper": "{不是json",
            "exam.retake_limit": "99",  # 范围外回默认
            "exam.retake_cooldown_hours": "abc",
        },
    )

    from app.modules.safety.service.config import load_settings

    settings = await load_settings(db_session)

    assert settings.exam_company_paper is None
    assert settings.exam_retake_limit == 2
    assert settings.exam_retake_cooldown_hours == 12


# ── 场次表 ──


async def test_exam_session_token_is_unique(
    db_session: AsyncSession,
) -> None:
    archive_id = uuid.uuid4()
    first = await repository.add_exam_session(
        db_session,
        archive_id=archive_id,
        level_code="company",
        session_no=1,
        token="tok-1",
        bound_feishu_user_id="u1",
        pass_score=80,
        pass_score_version="2026-12-03",
        invited_at=None,
    )
    found = await repository.find_exam_session_by_token(db_session, "tok-1")
    assert found is not None and found.id == first.id

    async with db_session.begin_nested():
        with pytest.raises(IntegrityError):
            await repository.add_exam_session(
                db_session,
                archive_id=uuid.uuid4(),
                level_code="team",
                session_no=9,
                token="tok-1",
                bound_feishu_user_id=None,
                pass_score=80,
                pass_score_version="2026-12-03",
                invited_at=None,
            )


async def test_exam_session_no_is_unique_per_archive_level(
    db_session: AsyncSession,
) -> None:
    archive_id = uuid.uuid4()
    await repository.add_exam_session(
        db_session,
        archive_id=archive_id,
        level_code="company",
        session_no=1,
        token="tok-a",
        bound_feishu_user_id=None,
        pass_score=80,
        pass_score_version="2026-12-03",
        invited_at=None,
    )

    async with db_session.begin_nested():
        with pytest.raises(IntegrityError):
            await repository.add_exam_session(
                db_session,
                archive_id=archive_id,
                level_code="company",
                session_no=1,
                token="tok-b",
                bound_feishu_user_id=None,
                pass_score=80,
                pass_score_version="2026-12-03",
                invited_at=None,
            )


async def test_next_session_no_counts_attempts_and_lists_in_order(
    db_session: AsyncSession,
) -> None:
    archive_id = uuid.uuid4()
    assert await repository.next_exam_session_no(db_session, archive_id, "company") == 1

    await repository.add_exam_session(
        db_session,
        archive_id=archive_id,
        level_code="company",
        session_no=1,
        token="tok-a",
        bound_feishu_user_id=None,
        pass_score=80,
        pass_score_version="2026-12-03",
        invited_at=None,
    )
    assert await repository.next_exam_session_no(db_session, archive_id, "company") == 2
    assert await repository.next_exam_session_no(db_session, archive_id, "department") == 1

    await repository.add_exam_session(
        db_session,
        archive_id=archive_id,
        level_code="company",
        session_no=2,
        token="tok-b",
        bound_feishu_user_id=None,
        pass_score=80,
        pass_score_version="2026-12-03",
        invited_at=None,
    )
    sessions = await repository.list_exam_sessions(db_session, archive_id)
    assert [s.session_no for s in sessions] == [1, 2]
