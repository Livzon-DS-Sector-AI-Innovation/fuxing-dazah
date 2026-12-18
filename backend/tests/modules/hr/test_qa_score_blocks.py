"""培训通知页直接导出问答实操记录表的成绩定稿（12-15 用户：与厂级同口径）。

通知页直接导出没有可挂的记录（厂级存批次/场次、SOP 存登记记录/条目），成绩块按
「题目 + 名单 + 培训日期」的内容指纹存 hr.qa_score_blocks：同一场培训重导拿到同一份
分数；换了培训日期就是另一场，各定各的稿。
"""

import io
import json
from datetime import date
from typing import Any
from uuid import uuid4

import pytest
from docx import Document
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import QaScoreBlock
from app.modules.hr.service import training_assessment_exports as svc
from app.modules.hr.service.qa_auto_scores import (
    ensure_stored_score_rows,
    score_block_key,
)

URL = "/api/v1/hr/training-notification/export-qa-record"
TRAINING_DATE = date(2026, 12, 15)
# 5 题 × 10 分 = 满分 50
QUESTIONS = [{"file_no": "SOP-1", "question": f"定稿考点{i}", "answer": "是", "score": 10} for i in range(1, 6)]


def _names() -> list[str]:
    tag = uuid4().hex[:6]
    return [f"学员{tag}{i}" for i in range(1, 5)]


def _paper_scores(doc_bytes: bytes, names: list[str]) -> dict[str, str]:
    """取记录表上「姓名 → 总分」（受训人行压掉合并格子的重复后是 4 列：姓名/得分情况/考核日期/总分）。

    记录表是「考题表 + 得分表」两张表，受训人行在第二张——两张表的行都要找。
    """
    scores: dict[str, str] = {}
    for table in Document(io.BytesIO(doc_bytes)).tables:
        for row in table.rows:
            cells = [c.text for c in row.cells]
            parts = [c for i, c in enumerate(cells) if i == 0 or c != cells[i - 1]]
            if parts[0].strip() in names:
                assert len(parts) == 4, f"受训人行应是 4 列：{parts}"
                scores[parts[0].strip()] = parts[3].strip()
    assert set(scores) == set(names), f"记录表上应每人一行：{scores}"
    return scores


async def _export(
    client: AsyncClient,
    names: list[str],
    *,
    training_date: date = TRAINING_DATE,
    questions: list[dict[str, Any]] | None = None,
) -> bytes:
    """从通知页导出一份问答记录表，返回 docx 字节。"""
    res = await client.post(URL, data={
        "training_content": "定稿培训", "training_date": training_date.isoformat(),
        "training_method": "问答", "training_department": "质量保证部",
        "questions_json": json.dumps(QUESTIONS if questions is None else questions),
        "trainee_names_json": json.dumps(names),
    })
    assert res.status_code == 200, res.text
    return res.content


async def _blocks(db_session: AsyncSession, key: str) -> list[QaScoreBlock]:
    return list((await db_session.execute(
        select(QaScoreBlock).where(QaScoreBlock.block_key == key)
    )).scalars().all())


class TestNotificationQaRecordFinalization:
    @pytest.mark.asyncio
    async def test_same_training_reexports_same_scores(
        self, db_session: AsyncSession, client: AsyncClient, test_user: Any,
    ) -> None:
        """同一场培训（同题、同名单、同培训日期）重导：第二次拿到第一次定稿的分数。

        定稿块存进 qa_score_blocks，带导出人；记录表纸面上的分数就是块里那份。
        """
        names = _names()
        first = _paper_scores(await _export(client, names), names)
        second = _paper_scores(await _export(client, names), names)
        assert first == second, "同一场培训重导应是同一份分数"
        assert all(s.isdigit() for s in first.values()), first

        key = score_block_key(QUESTIONS, names, TRAINING_DATE)
        blocks = await _blocks(db_session, key)
        assert len(blocks) == 1
        assert blocks[0].created_by == test_user.id
        assert {r["name"]: str(r["total_score"]) for r in blocks[0].score_rows["rows"]} == first

    @pytest.mark.asyncio
    async def test_another_training_date_finalizes_its_own_block(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """换了培训日期就是另一场培训：另存一块、各定各的稿，先导出的那场不受影响。"""
        names = _names()
        first = _paper_scores(await _export(client, names), names)
        other_date = date(2026, 12, 16)
        _paper_scores(await _export(client, names, training_date=other_date), names)

        first_blocks = await _blocks(db_session, score_block_key(QUESTIONS, names, TRAINING_DATE))
        other_blocks = await _blocks(db_session, score_block_key(QUESTIONS, names, other_date))
        assert len(first_blocks) == 1 and len(other_blocks) == 1
        assert {r["name"]: str(r["total_score"]) for r in first_blocks[0].score_rows["rows"]} == first
        # 先导出的那场再导一次，仍是它自己的分数
        assert _paper_scores(await _export(client, names), names) == first

    @pytest.mark.asyncio
    async def test_no_questions_stores_no_block(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """没有题目时记录表的得分留空手写，也不存成绩块（凭空给分没有依据）。"""
        names = _names()
        content = await _export(client, names, questions=[])
        doc = Document(io.BytesIO(content))
        # 受训人行在得分表（第二张表）——两张表的行一起查
        scored = [
            row for table in doc.tables for row in table.rows
            if row.cells[0].text.strip() in names and row.cells[-1].text.strip()
        ]
        assert not scored, "没题目时总分不应有值"
        assert await _blocks(db_session, score_block_key([], names, TRAINING_DATE)) == []

    @pytest.mark.asyncio
    async def test_concurrent_first_export_keeps_first_block(
        self, db_session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """两人同时首次导出同一场培训：撞唯一索引的一方沿用先存的那份，不多存、不报错。"""
        names = _names()
        key = score_block_key(QUESTIONS, names, TRAINING_DATE)
        # 对方刚存下的块；让本次导出的第一次查找看不到它，模拟「查的时候还没有、存的时候已经有了」
        rival = ensure_stored_score_rows(None, QUESTIONS, names, TRAINING_DATE, seed=3)
        assert rival is not None
        db_session.add(QaScoreBlock(
            block_key=key, score_rows=rival, training_content="对方导的", training_department="质量保证部",
        ))
        await db_session.flush()
        real_load = svc._load_score_block
        seen = {"count": 0}

        async def _blind_first(session: AsyncSession, block_key: str) -> dict[str, Any] | None:
            seen["count"] += 1
            if seen["count"] == 1:
                return None
            return await real_load(session, block_key)

        monkeypatch.setattr(svc, "_load_score_block", _blind_first)

        paper = _paper_scores(await _export(client, names), names)
        expected = {r["name"]: str(r["total_score"]) for r in rival["rows"]}
        assert paper == expected
        total = (await db_session.execute(
            select(func.count()).select_from(QaScoreBlock).where(QaScoreBlock.block_key == key)
        )).scalar_one()
        assert total == 1
