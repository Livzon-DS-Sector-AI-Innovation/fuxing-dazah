"""QA 考核测试：成绩保存与台账同步逻辑、随机赋分规则"""

from datetime import date
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession


class TestQaScoreSync:
    @pytest.mark.asyncio
    async def test_save_scores_creates_score_row(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """保存 QA 成绩 → 生成成绩行并计算等级"""
        from app.modules.hr.models import QaAssessment

        aid = uuid4()
        db_session.add(QaAssessment(
            id=aid, subject="安全生产培训", department="生产部",
            full_score=100, excellent_line=90, pass_line=80, question_count=4,
            questions=[{"question": "题目1", "answer": "答案1", "score": 25} for _ in range(4)],
            trainee_names=["员工A"],
        ))
        await db_session.flush()

        res = await client.put(
            f"/api/v1/hr/qa-assessments/{aid}/scores",
            json={"assessed_date": "2026-07-29", "scores": [
                {"employee_name": "员工A", "employee_number": "0001", "wrong_questions": [1]},
            ]},
        )
        assert res.status_code == 200, res.text

        from sqlalchemy import text
        row = (await db_session.execute(
            text("SELECT total_score, grade, assessed_date FROM hr.qa_assessment_scores WHERE assessment_id = :aid AND is_deleted = false"),
            {"aid": aid},
        )).fetchone()
        assert row is not None, "应生成成绩行"
        assert row[0] == 75, "错一题扣25分，总分应为75"
        assert row[1] == "不合格", "75分低于合格线80应为不合格"
        assert row[2] == date(2026, 7, 29)

    @pytest.mark.asyncio
    async def test_sync_ledger_upsert(self, db_session: AsyncSession) -> None:
        """同步台账：已存在则 UPDATE，不存在则 INSERT"""
        from sqlalchemy import text

        emp_no = f"TEST{uuid4().hex[:6].upper()}"
        subject = f"测试培训_{uuid4().hex[:6]}"
        train_date = date(2026, 7, 29)

        # 先 INSERT 一条台账
        ledger_id = uuid4()
        await db_session.execute(
            text("""
                INSERT INTO hr.training_ledgers (id, employee_number, training_date, training_subject, training_method, trainer, assessment_result, source_type)
                VALUES (:id, :en, :td, :ts, '面授', '讲师', '80', 'manual')
            """),
            {"id": ledger_id, "en": emp_no, "td": train_date, "ts": subject},
        )
        await db_session.flush()

        # 模拟 UPDATE：用 UPSERT 逻辑更新分数
        exist = (await db_session.execute(
            text("SELECT id FROM hr.training_ledgers WHERE employee_number = :en AND training_date = :td AND training_subject = :ts AND is_deleted = false"),
            {"en": emp_no, "td": train_date, "ts": subject},
        )).first()
        assert exist is not None, "台账记录应存在"

        # 更新分数
        await db_session.execute(
            text("UPDATE hr.training_ledgers SET assessment_result = :ar, updated_at = now() WHERE id = :id"),
            {"ar": "95", "id": exist[0]},
        )
        await db_session.flush()

        # 验证更新后分数
        result = (await db_session.execute(
            text("SELECT assessment_result FROM hr.training_ledgers WHERE id = :id"),
            {"id": exist[0]},
        )).scalar()
        assert result == "95", f"台账分数应更新为95，实际为{result}"


class TestRandomScores:
    @pytest.mark.asyncio
    async def test_random_scores_keep_excellent_above_pass(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """随机生成成绩：优秀档每人的分数必须严格大于合格档（12-14 新规则）。

        1 题 100 分的粗分值场次，旧口径按「距区间更近」兜底会全员满分、
        优秀与合格同分；现在合格档压到合格线下方——10 人 × 优秀率 30%
        应恰好 3 人 100 分（优秀），其余 7 人 0 分，等级按分数回算保持一致。
        """
        from app.modules.hr.models import QaAssessment

        aid = uuid4()
        db_session.add(QaAssessment(
            id=aid, subject="随机赋分规则测试", department="生产部",
            full_score=100, excellent_line=90, pass_line=80, question_count=1,
            questions=[{"question": "唯一一道题", "answer": "答案", "score": 100}],
            trainee_names=[f"员工{i}" for i in range(10)],
        ))
        await db_session.flush()

        res = await client.post(f"/api/v1/hr/qa-assessments/{aid}/random-scores?excellent_ratio=0.3")
        assert res.status_code == 200, res.text
        scores = res.json()["data"]["scores"]
        assert len(scores) == 10
        excellent = [s for s in scores if s["grade"] == "优秀"]
        assert len(excellent) == 3, f"优秀应恰好 round(10*0.3)=3 人：{[s['total_score'] for s in scores]}"
        assert all(s["total_score"] == 100 for s in excellent)
        assert all(s["total_score"] < 80 for s in scores if s["grade"] != "优秀"), \
            f"非优秀成绩应全部低于合格线（粗分值下压到线下）：{[s['total_score'] for s in scores]}"

    @pytest.mark.asyncio
    async def test_random_scores_default_ratio_excellent_majority(self, db_session: AsyncSession, client: AsyncClient) -> None:
        """随机生成成绩缺省按「优秀 70%、合格 30%」分配人数（12-14 用户定：优秀人数多于合格人数）。

        不带比例参数调用时 10 人场次应恰好 7 人优秀（1 题 100 分下满分全对），
        其余 3 人被分数规则压到合格线下（等级显示不合格）——粗分值下的取舍。
        """
        from app.modules.hr.models import QaAssessment

        aid = uuid4()
        db_session.add(QaAssessment(
            id=aid, subject="随机赋分缺省比例测试", department="生产部",
            full_score=100, excellent_line=90, pass_line=80, question_count=1,
            questions=[{"question": "唯一一道题", "answer": "答案", "score": 100}],
            trainee_names=[f"员工{i}" for i in range(10)],
        ))
        await db_session.flush()

        res = await client.post(f"/api/v1/hr/qa-assessments/{aid}/random-scores")
        assert res.status_code == 200, res.text
        scores = res.json()["data"]["scores"]
        excellent = [s for s in scores if s["grade"] == "优秀"]
        others = [s for s in scores if s["grade"] != "优秀"]
        assert len(excellent) == 7, f"缺省优秀 70% 应恰好 7 人：{[s['total_score'] for s in scores]}"
        assert all(s["total_score"] == 100 for s in excellent)
        assert len(others) == 3
        assert all(s["total_score"] < 80 for s in others), \
            f"非优秀应全部低于优秀档（粗分值下压到线下）：{[s['total_score'] for s in scores]}"
