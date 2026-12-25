"""PR #77 评审：问答成绩「定稿」在 写台账 / 出纸面 两条路上的一致性。

业务背景（12-15 用户口径）：写台账要带出与问答实操记录表纸面一致的成绩，成绩首次生成后定稿
存住，题目和名单没变就一直沿用。评审指出三处会让台账和纸面不是一份：

- 重写台账即使全部查重跳过，也会先把成绩块重新定稿——纸面换成新分数、台账行还是旧的；
- SOP 二级表出纸会剔除非在岗的人，写台账却用完整名单，名单对不上就整份重新随机；
- 多条不同 SOP 的条目合并出纸，纸面题目是并集，单独写台账只按本条的题目比，永远对不上；
- 改了培训日期再重导，表头是新日期，受训人「考核日期」还停在第一次出纸那天。

各用例都从业务上走完整链路：登记 → 出材料 → 写台账 → 再写 / 重导，比对纸面、定稿块、台账行。
"""

import copy
import json
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import (
    FactoryTrainingBatch,
    FactoryTrainingDeptRecord,
    SopTrainingEntry,
    TrainingLedger,
)
from tests.modules.hr.test_factory_training import (
    _add_profile,
    _batch_record,
    _full_score_batch,
    _unique_dept,
)
from tests.modules.hr.test_sop_training import (
    TestSopQaScoreFinalization,
    _ledger_scores,
    _paper_scores,
    _set_entry_questions,
)

_FACTORY = "/api/v1/hr/factory-training/batches"
_ENTRIES = "/api/v1/hr/sop-training-entries"


def _paper_cells(zip_bytes: bytes, name: str) -> list[str]:
    """问答实操记录表上某位受训人那一行（压掉合并格子的重复后是 4 列：姓名/得分情况/考核日期/总分）。

    记录表是「考题表 + 得分表」两张表，受训人行在第二张——两张表的行都要找。
    """
    import io
    import zipfile

    from docx import Document

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        doc = Document(io.BytesIO(zf.read("问答实操记录表.docx")))
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text for c in row.cells]
            parts = [c for i, c in enumerate(cells) if i == 0 or c != cells[i - 1]]
            if len(parts) == 4 and parts[0].strip() == name:
                return [p.strip() for p in parts]
    raise AssertionError(f"记录表上没有 {name} 这一行")


async def _ledger_results(
    db_session: AsyncSession, *, source_id: str, numbers: list[str],
) -> dict[str, str | None]:
    """某个来源（场次 / 条目）写出的台账行：「工号 → 考核成绩」。"""
    rows = (await db_session.execute(
        select(TrainingLedger).where(TrainingLedger.source_id == source_id)
    )).scalars().all()
    by_number = {r.employee_number: r.assessment_result for r in rows}
    return {n: by_number.get(n) for n in numbers}


class TestFactoryLedgerRewriteKeepsFinalizedBlock:
    """重写台账：全部查重跳过时不重新定稿，纸面块与台账行保持同一份成绩。"""

    @pytest.mark.asyncio
    async def test_level1_rewrite_with_everyone_existing_keeps_block(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """一级：台账写完之后改了满分设置，再点「写入培训台账」——一个人都没新写，定稿块不能变。

        业务场景：HR 给这场培训的某个人设了满分，又点了一次写台账。此前成绩块已经按新设置
        重新定稿（那个人变成满分），可台账里他那一行早已存在、成绩还是旧的——之后重导材料
        看到满分、台账里不是，两边对不上。现在全部跳过时定稿块原样保留，之后要改就重导再写。
        """
        batch_id, trainer, _subject, _ = await _full_score_batch(db_session, client)
        first = await client.post(f"{_FACTORY}/{batch_id}/write-level1-ledger")
        assert first.status_code == 200, first.text
        written = first.json()["data"]["written"]
        assert written >= 1

        batch = await db_session.get(FactoryTrainingBatch, UUID(batch_id))
        assert batch is not None and batch.level1_score_rows
        block_before = copy.deepcopy(batch.level1_score_rows)
        ledger_before = await _ledger_results(
            db_session, source_id=batch_id, numbers=[trainer.employee_number],
        )

        # 改满分设置 → 指纹变了，下一次定稿会换一份成绩
        set_res = await client.put(
            f"{_FACTORY}/{batch_id}/level1-full-scores", json={"names": [trainer.name]},
        )
        assert set_res.status_code == 200, set_res.text

        again = await client.post(f"{_FACTORY}/{batch_id}/write-level1-ledger")
        assert again.status_code == 200, again.text
        data = again.json()["data"]
        assert (data["written"], data["skipped"]) == (0, written)
        assert batch.level1_score_rows == block_before
        assert await _ledger_results(
            db_session, source_id=batch_id, numbers=[trainer.employee_number],
        ) == ledger_before

    @pytest.mark.asyncio
    async def test_level2_rewrite_with_everyone_existing_keeps_block(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """二级：同一场转训再点「写入培训台账」（2026-12-25 全量覆盖口径，名单没动=重写同一批人）：
        题、人、满分名单都没变时场次上的定稿块原样保留——不重新随机。"""
        batch_id, _trainer, _subject, d_train = await _full_score_batch(db_session, client)
        member = await _add_profile(db_session, name=f"复核员{_unique_dept('')}", department=d_train)
        record_id = (await _batch_record(client, batch_id, d_train))["id"]
        register = await client.put(
            f"{_FACTORY}/{batch_id}/records/{record_id}",
            json={
                "training_date": "2026-12-10",
                "trainees": [{"employee_number": member.employee_number, "name": member.name}],
            },
        )
        assert register.status_code == 200, register.text
        first = await client.post(f"{_FACTORY}/{batch_id}/records/{record_id}/write-ledger")
        assert first.status_code == 200 and first.json()["data"]["written"] == 1, first.text

        record = await db_session.get(FactoryTrainingDeptRecord, UUID(record_id))
        assert record is not None and record.score_rows
        block_before = copy.deepcopy(record.score_rows)

        # 什么都没改再写一次：全量覆盖重写同一批人，定稿块原样保留、不重新随机
        again = await client.post(f"{_FACTORY}/{batch_id}/records/{record_id}/write-ledger")
        assert again.status_code == 200, again.text
        assert again.json()["data"]["written"] == 1
        assert record.score_rows == block_before


class TestPaperDateFollowsTrainingDate:
    """改了培训日期再出材料：受训人「考核日期」跟着变，分数仍是定稿的那一份。"""

    @pytest.mark.asyncio
    async def test_level1_paper_refreshes_assessed_date_without_rerolling(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """一级培训改期（年度计划同步或手改一级日期）后重导：表头和受训人考核日期都是新日期，总分不变。

        业务场景：原定 12-01 的培训改到 12-21。此前只有表头换了日期，问答记录表上每人的
        「考核日期」还印着 12-01——一张表上两个日期。
        """
        batch_id, trainer, _subject, _ = await _full_score_batch(db_session, client)
        first = await client.post(f"{_FACTORY}/{batch_id}/level1-materials")
        assert first.status_code == 200, first.text
        before = _paper_cells(first.content, trainer.name)
        assert before[2] == "2026.12.01"

        move = await client.put(f"{_FACTORY}/{batch_id}", json={"level1_date": "2026-12-21"})
        assert move.status_code == 200, move.text
        second = await client.post(f"{_FACTORY}/{batch_id}/level1-materials")
        assert second.status_code == 200, second.text
        after = _paper_cells(second.content, trainer.name)
        assert after[2] == "2026.12.21"
        assert after[1:] != before[1:] and after[3] == before[3] and after[0] == before[0]
        assert after[1] == before[1]  # 得分情况（错题描述）也不变
        # 定稿块里存的日期同步刷新：写台账、再重导都按新日期
        batch = await db_session.get(FactoryTrainingBatch, UUID(batch_id))
        assert batch is not None and batch.level1_score_rows
        assert {r["assessed_date"] for r in batch.level1_score_rows["rows"]} == {"2026-12-21"}


class TestSopLedgerUsesTheSameRosterAsPaper:
    """SOP 二级表：写台账和出纸用同一份名单、认纸面的题目，带出的成绩就是纸面那一份。"""

    @pytest.mark.asyncio
    async def test_person_on_leave_is_on_neither_paper_nor_ledger(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """条目人员里有人请病假：出材料时不在纸上，写台账也不给他建行，在岗的人成绩照纸带出。

        业务场景：分类人员快照存的是选人那一刻的名单，之后有人请了病假。材料上没有他，
        台账里也不该出现「参加了培训、还有成绩」的一行；此前写台账用的是完整名单，
        和纸面对不上就整份重新随机，在岗同事的台账成绩就和纸上不一样了。
        """
        dept = _unique_dept("在岗部")
        on_duty = await _add_profile(db_session, name=f"在岗员{_unique_dept('')}", department=dept)
        on_leave = await _add_profile(
            db_session, name=f"病假员{_unique_dept('')}", department=dept, work_status="病假",
        )
        helper = TestSopQaScoreFinalization()
        rec = await helper._qa_record(db_session, departments=[dept])
        people = [
            {"employee_number": on_duty.employee_number, "name": on_duty.name},
            {"employee_number": on_leave.employee_number, "name": on_leave.name},
        ]
        entry = SopTrainingEntry(record_id=str(rec.id), department=dept, personnel=json.dumps(people))
        db_session.add(entry)
        await db_session.flush()
        await _set_entry_questions(client, str(entry.id), count=5, stem="定稿考点")

        paper = await client.post(f"{_ENTRIES}/batch-materials", json={"ids": [str(entry.id)]})
        assert paper.status_code == 200, paper.text
        scores = _paper_scores(paper.content, [on_duty.name])  # 纸上只有在岗的人那一行
        block_before = copy.deepcopy(entry.score_rows)

        write = await client.post(
            f"{_ENTRIES}/{entry.id}/write-ledger", json={"training_date": "2026-12-14"},
        )
        assert write.status_code == 200, write.text
        assert write.json()["data"] == {"written": 1, "skipped": 0}
        assert await _ledger_results(
            db_session, source_id=str(entry.id),
            numbers=[on_duty.employee_number, on_leave.employee_number],
        ) == {on_duty.employee_number: scores[on_duty.name], on_leave.employee_number: None}
        # 名单和纸面一致 → 直接沿用纸上的定稿，没有重新随机
        assert entry.score_rows == block_before

    @pytest.mark.asyncio
    async def test_single_entry_ledger_follows_paper_merged_from_different_sops(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """两条不同 SOP 的条目合并出过一套材料：单独给其中一条写台账，带出的就是纸面上的分数。

        业务场景：SOP-A、SOP-B 两条登记的二级表条目同一场转训、合并生成一套材料，问答记录表
        上是两份 SOP 题目的并集。之后给 SOP-A 那条单独写台账——它只查得到自己那几道题，
        此前按逐题相等来比永远对不上，会被整份重新随机，台账和纸面就不是一份了。
        """
        names_a, names_b = TestSopQaScoreFinalization._names("甲员", 2), (
            TestSopQaScoreFinalization._names("乙员", 2)
        )
        helper = TestSopQaScoreFinalization()
        rec_a = await helper._qa_record(db_session, departments=["甲部"])
        rec_b = await helper._qa_record(db_session, departments=["乙部"])
        entry_a, people_a = await helper._entry(db_session, rec_a, "甲部", names_a)
        entry_b, people_b = await helper._entry(db_session, rec_b, "乙部", names_b)
        await _set_entry_questions(client, str(entry_a.id), count=5, stem="定稿考点")
        await _set_entry_questions(client, str(entry_b.id), count=5, stem="定稿考点")
        assert rec_a.file_no != rec_b.file_no

        merged = await client.post(
            f"{_ENTRIES}/batch-materials", json={"ids": [str(entry_a.id), str(entry_b.id)]},
        )
        assert merged.status_code == 200, merged.text
        paper = _paper_scores(merged.content, names_a + names_b)
        block_before = copy.deepcopy(entry_a.score_rows)

        assert await _ledger_scores(db_session, client, entry_a, people_a) == {
            n: paper[n] for n in names_a
        }
        assert entry_a.score_rows == block_before, "沿用纸面分数，不应重新定稿"

    @pytest.mark.asyncio
    async def test_rewriting_ledger_with_everyone_existing_keeps_block(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """二级表条目再点「写入台账」（2026-12-25 全量覆盖口径：名单没动=重写同一批人）：
        题、人、满分名单都没变时定稿块原样保留——不重新随机，重写带出的成绩仍是定稿那份。"""
        names = TestSopQaScoreFinalization._names("学员", 3)
        helper = TestSopQaScoreFinalization()
        rec = await helper._qa_record(db_session, departments=["复核部"])
        entry, people = await helper._entry(db_session, rec, "复核部", names)
        await _set_entry_questions(client, str(entry.id), count=5, stem="定稿考点")
        assert await _ledger_scores(db_session, client, entry, people)
        block_before = copy.deepcopy(entry.score_rows)

        # 什么都没改再写一次：全量覆盖重写同一批人，定稿块（含 sig）原样保留、不重新随机
        again = await client.post(
            f"{_ENTRIES}/{entry.id}/write-ledger", json={"training_date": "2026-12-14"},
        )
        assert again.status_code == 200, again.text
        assert again.json()["data"]["written"] == len(people)
        assert again.json()["data"]["skipped"] == 0
        assert entry.score_rows == block_before

        # 改满分名单：指纹变了，重写时按新设置重新定稿（台账跟新设置走的既有口径）
        set_res = await client.put(f"{_ENTRIES}/full-scores", json={"ids": [str(entry.id)], "names": names[:1]})
        assert set_res.status_code == 200, set_res.text
        third = await client.post(
            f"{_ENTRIES}/{entry.id}/write-ledger", json={"training_date": "2026-12-14"},
        )
        assert third.status_code == 200, third.text
        assert third.json()["data"]["written"] == len(people)
        assert entry.score_rows != block_before


class TestBatchListLoadsPlanItemsOnce:
    """厂级培训批次列表：各批次关联的年度计划明细一次查齐，不在循环里逐批查。"""

    @pytest.mark.asyncio
    async def test_list_batches_reads_plan_items_in_one_query(
        self, db_session: AsyncSession, client: AsyncClient,
    ) -> None:
        """列表页有多个批次时，关联的年度计划明细只查一次。

        业务场景：批次列表每页几十场培训，此前每个批次的响应要读它关联的计划明细四次
        （考核方式两处、授课人回落、快照）——批次越多越慢。这里造两场以上，数 SQL。
        """
        await _full_score_batch(db_session, client)
        await _full_score_batch(db_session, client)
        statements: list[str] = []

        def _record(conn: object, cursor: object, statement: str, *args: object) -> None:
            statements.append(statement)

        engine = db_session.bind
        assert engine is not None
        event.listen(engine.sync_engine, "before_cursor_execute", _record)  # type: ignore[attr-defined]
        try:
            res = await client.get(_FACTORY)
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _record)  # type: ignore[attr-defined]
        assert res.status_code == 200, res.text
        assert len(res.json()["data"]) >= 2
        plan_item_reads = [
            s for s in statements if "FROM hr.annual_training_plan_items" in s and "FOR UPDATE" not in s
        ]
        assert len(plan_item_reads) == 1, plan_item_reads
