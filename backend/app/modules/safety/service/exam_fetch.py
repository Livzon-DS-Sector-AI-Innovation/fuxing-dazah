"""取分（M3，04 卡）：按卷增量拉答卷、按 token 对号落分；合格放行、不合格停补考。

拉取口径（M0 实测）：
- 以拉取为主——问卷星推不到后端；每张启用的卷记「已处理到的最大 index」水位
  （min_index 语义严格大于），水位只前进；运行状态，直写设置表专用键、不留痕。
- 匹配只能靠「拉回来比对 source_detail」；`source` 不是「自定义链接」（字面量
  「直接访问」或空串）或 token 对不上场次的答卷一律忽略，水位照常越过。
- 同一份答卷（同 jid）不能二次推进：场次已取过分（wjx_jid 非空）就跳过。
- 一致性校验与重试：返回空但 total_count>0（分页丢了数据）→ 原参数重试一次；仍异常
  本轮放弃，水位不动（下轮重拉）。注意 total_count 是过滤后集合的大小，与水位无关。
- 邀请卡取到分后原地更新成「已作答」；更新不了只记日志，不阻断落分。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ, now
from app.modules.safety import repository
from app.modules.safety.constants import (
    AUDIENCE_EMPLOYEE,
    CARD_EXAM_RESULT,
    EXAM_ISSUE_FIELD_PREFIX,
    EXAM_RESULT_FAIL,
    EXAM_RESULT_PASS,
    EXAM_SCORED,
    LEVEL_COMPLETED,
    LEVEL_PENDING_RETAKE,
    Issue,
    Level,
    exam_issue_field,
)
from app.modules.safety.feishu.card_client import CardClient, open_card_client
from app.modules.safety.models import (
    ExamSession,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service.card_builder import exam_invite_answered_card_for
from app.modules.safety.service.change_log import (
    ENTITY_ARCHIVE,
    ENTITY_EXAM_SESSION,
    ENTITY_LEVEL_PROGRESS,
    Operator,
    record_change,
)
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.exam_flow import retakes_remaining
from app.modules.safety.service.outbox import (
    enqueue_card,
    exam_invite_key,
    exam_result_key,
)
from app.modules.safety.service.person_resolution import refresh_issue
from app.modules.safety.service.progress import refresh_overall_status, touch_transit
from app.modules.safety.service.task_card_actions import release_next_level
from app.modules.safety.service.transit_sync import SessionFactory
from app.modules.safety.wenjuanxing.client import WenjuanxingClient, WjxAnswer

logger = logging.getLogger(__name__)

Clock = Callable[[], datetime]

SCORED_REASON = "问卷星取到成绩"
PASS_REASON = "考试合格，本级完成"
FAIL_REASON = "考试不合格，等补考"
#: 一致性重试次数（M0 坑：出现过 total_count=1 而 answers 为空，重试即正常）
CONSISTENCY_RETRIES = 1

_SUBMIT_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


@dataclass(slots=True)
class FetchStats:
    """一轮取分的统计。"""

    papers_pulled: int = 0
    answers_seen: int = 0
    ignored: int = 0
    scored: int = 0
    passed: int = 0
    failed: int = 0
    retries: int = 0
    errors: int = 0
    skipped_reason: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            "papers_pulled": self.papers_pulled,
            "answers_seen": self.answers_seen,
            "ignored": self.ignored,
            "scored": self.scored,
            "passed": self.passed,
            "failed": self.failed,
            "retries": self.retries,
            "errors": self.errors,
            "skipped_reason": self.skipped_reason,
        }


def _parse_submit_time(raw: str) -> datetime | None:
    """问卷星的提交时间是北京时间的 naive 文本；看不懂存 None。"""
    if not raw:
        return None
    try:
        return datetime.strptime(raw, _SUBMIT_TIME_FORMAT).replace(tzinfo=APP_TZ)
    except ValueError:
        return None


def _paper_title(settings: SafetySettings, level_code: str) -> str:
    paper = settings.paper_for(level_code)
    return paper.title if paper is not None else ""


class ScoreFetcher:
    """一轮取分；dispatcher 与测试都可构造。"""

    def __init__(
        self,
        sessions: SessionFactory,
        *,
        client: WenjuanxingClient | None,
        cards: CardClient | None = None,
        clock: Clock = now,
    ) -> None:
        self._sessions = sessions
        self._client = client
        self._cards = cards  # 缺省在更新邀请卡时按 Settings 凭证现建（失败只记日志）
        self._clock = clock

    async def run(self) -> FetchStats:
        stats = FetchStats()
        if self._client is None or not self._client.available:
            stats.skipped_reason = "问卷星未配置 ApiKey，跳过取分"
            return stats
        async with self._sessions() as db:
            settings = await load_settings(db)
        for level in Level:
            if not settings.exam_enabled_for(level.value):
                continue
            paper = settings.paper_for(level.value)
            if paper is None:
                continue
            try:
                await self._pull_paper(
                    vid=paper.vid, level=level, settings=settings, stats=stats
                )
            except Exception:  # noqa: BLE001 — 一张卷出错不能拖垮本轮取分
                logger.exception("safety 取分出错：vid=%s", paper.vid)
                stats.errors += 1
        return stats

    # ── 拉一张卷 ──

    async def _pull_paper(
        self,
        *,
        vid: str,
        level: Level,
        settings: SafetySettings,
        stats: FetchStats,
    ) -> None:
        assert self._client is not None
        async with self._sessions() as db:
            watermark = await repository.load_pull_watermark(db, vid)
        page = await self._pull_with_consistency_check(vid, watermark, stats)
        if page is None:
            stats.errors += 1
            return  # 水位不动，下轮重拉
        stats.papers_pulled += 1
        for answer in page.answers:
            stats.answers_seen += 1
            await self._process_answer(
                vid=vid, level=level, settings=settings, answer=answer, stats=stats
            )
        new_watermark = max([watermark, *(answer.index for answer in page.answers)])
        if new_watermark > watermark:
            async with self._sessions() as db:
                await repository.save_pull_watermark(db, vid, new_watermark)
                await db.commit()

    async def _pull_with_consistency_check(
        self, vid: str, watermark: int, stats: FetchStats
    ) -> Any:
        """拉一页答卷；「返回空但水位没到头」或「总数小于水位」时原参数重试一次。"""
        assert self._client is not None

        def suspicious(page: Any) -> bool:
            # 阶段 B 实测：total_count 是「min_index 过滤后集合的大小」，不是全卷有效数
            # （min_index=3 且卷里只有 index=4 时返回 total_count=1）。所以「没有新答卷」
            # 的正常形态是 answers 空、total_count=0；空但 total_count>0 才是分页丢了数据。
            return bool(not page.answers and page.total_count > 0)

        page: Any = await self._client.list_answers(vid, min_index=watermark, nocache=True)
        for _ in range(CONSISTENCY_RETRIES):
            if not suspicious(page):
                return page
            stats.retries += 1
            logger.warning(
                "safety 取分返回可疑（vid=%s total_count=%s answers=%d 水位=%d），重试",
                vid,
                page.total_count,
                len(page.answers),
                watermark,
            )
            page = await self._client.list_answers(vid, min_index=watermark, nocache=True)
        if suspicious(page):
            logger.error(
                "safety 取分重试后仍可疑（vid=%s total_count=%s answers=%d 水位=%d），本轮放弃",
                vid,
                page.total_count,
                len(page.answers),
                watermark,
            )
            return None
        return page

    # ── 处理一份答卷 ──

    async def _process_answer(
        self,
        *,
        vid: str,
        level: Level,
        settings: SafetySettings,
        answer: WjxAnswer,
        stats: FetchStats,
    ) -> None:
        token = answer.source_detail.strip()
        if answer.source != "自定义链接" or not token:
            stats.ignored += 1  # 非平台发起的考试（直接访问/空串）
            return
        async with self._sessions() as db:
            session = await repository.find_exam_session_by_token(db, token)
            if session is None:
                stats.ignored += 1  # 对不上场次的 token
                return
            if session.wjx_jid is not None:
                return  # 已取过分：同一份答卷不二次推进
            if answer.score is None:
                logger.warning(
                    "safety 答卷没有分数（jid=%s token 前缀=%s），跳过",
                    answer.jid,
                    token[:8],
                )
                stats.errors += 1
                return
            await self._score_session(
                db,
                session=session,
                level=level,
                settings=settings,
                score=Decimal(str(answer.score)),
                answer=answer,
                stats=stats,
            )
            await db.commit()

    async def _score_session(
        self,
        db: AsyncSession,
        *,
        session: ExamSession,
        level: Level,
        settings: SafetySettings,
        score: Decimal,
        answer: WjxAnswer,
        stats: FetchStats,
    ) -> None:
        """落分并推进：场次记成绩，级次按合格与否走，成绩卡入队，邀请卡原地更新。"""
        archive = await repository.get_archive(db, session.archive_id)
        if archive is None:
            return
        moment = self._clock()
        result_text = EXAM_RESULT_PASS if score >= session.pass_score else EXAM_RESULT_FAIL
        session.score = score
        session.result = result_text
        session.wjx_jid = answer.jid
        session.wjx_index = answer.index
        session.submitted_at = _parse_submit_time(answer.submit_time)
        session.fetched_at = moment
        session.status = EXAM_SCORED
        await record_change(
            db,
            archive_id=archive.id,
            entity=ENTITY_EXAM_SESSION,
            entity_id=str(session.id),
            field_name="score",
            old_value=None,
            new_value={
                "score": float(score),
                "result": result_text,
                "jid": answer.jid,
                "index": answer.index,
                "submitted_at": answer.submit_time,
            },
            operator=Operator.system(),
            reason=SCORED_REASON,
        )
        stats.scored += 1

        levels = await repository.list_level_progress(db, archive.id)
        row = next((item for item in levels if item.level_code == session.level_code), None)
        remaining = retakes_remaining(settings, session.session_no)

        if result_text == EXAM_RESULT_PASS:
            next_line = await self._pass_level(
                db, archive=archive, row=row, levels=levels, at=moment, stats=stats
            )
        else:
            next_line = await self._hold_for_retake(
                db, archive=archive, row=row, at=moment, remaining=remaining, stats=stats
            )

        await enqueue_card(
            db,
            archive_id=archive.id,
            card_type=CARD_EXAM_RESULT,
            audience=AUDIENCE_EMPLOYEE,
            dedupe_key=exam_result_key(archive.id, session.id),
            level_code=session.level_code,
            payload={
                "session_id": str(session.id),
                "session_no": session.session_no,
                "score": float(score),
                "result": result_text,
                "paper_title": _paper_title(settings, session.level_code),
                "next_line": next_line,
            },
        )
        touch_transit(archive, moment)
        await self._mark_invite_answered(db, archive, session, score, result_text, moment)

    async def _pass_level(
        self,
        db: AsyncSession,
        *,
        archive: TrainingArchive,
        row: TrainingLevelProgress | None,
        levels: list[TrainingLevelProgress],
        at: datetime,
        stats: FetchStats,
    ) -> str:
        """合格：级次完成（完成日记合格日）、复用放行逻辑排下一张卡。"""
        stats.passed += 1
        if row is None:
            return "考试合格。"
        if row.level_status != LEVEL_COMPLETED:
            old_status = row.level_status
            old_completed = row.level_completed_date
            row.level_status = LEVEL_COMPLETED
            # 完成日改记合格日；培训完成时刻由 trainer_confirmed_at 承载
            row.level_completed_date = at.date()
            await record_change(
                db,
                archive_id=archive.id,
                entity=ENTITY_LEVEL_PROGRESS,
                entity_id=str(row.id),
                field_name="level_status",
                old_value=old_status,
                new_value=LEVEL_COMPLETED,
                operator=Operator.system(),
                reason=PASS_REASON,
            )
            await record_change(
                db,
                archive_id=archive.id,
                entity=ENTITY_LEVEL_PROGRESS,
                entity_id=str(row.id),
                field_name="level_completed_date",
                old_value=old_completed,
                new_value=at.date(),
                operator=Operator.system(),
                reason=PASS_REASON,
            )
        what_next = await release_next_level(db, archive, row, operator=Operator.system())
        await refresh_overall_status(
            db, archive, levels, at=at, reason=PASS_REASON
        )
        return what_next

    async def _hold_for_retake(
        self,
        db: AsyncSession,
        *,
        archive: TrainingArchive,
        row: TrainingLevelProgress | None,
        at: datetime,
        remaining: int,
        stats: FetchStats,
    ) -> str:
        """不合格：级次停「待补考」（05 卡处理冷却补考与用完异常）。"""
        stats.failed += 1
        if row is not None and row.level_status != LEVEL_COMPLETED:
            old = row.level_status
            row.level_status = LEVEL_PENDING_RETAKE
            await record_change(
                db,
                archive_id=archive.id,
                entity=ENTITY_LEVEL_PROGRESS,
                entity_id=str(row.id),
                field_name="level_status",
                old_value=old,
                new_value=LEVEL_PENDING_RETAKE,
                operator=Operator.system(),
                reason=FAIL_REASON,
            )
        if remaining > 0:
            return f"这次不合格，冷却后会自动安排补考，还剩 {remaining} 次机会。"
        # 次数用完：标异常（留痕），待补正卡由「排待补正卡」步骤发出，转线下重新培训
        issues = refresh_issue(
            [dict(issue) for issue in archive.issues or []],
            (Issue.EXAM_RETAKE_EXHAUSTED,),
            Issue.EXAM_RETAKE_EXHAUSTED,
            field=exam_issue_field(row.level_code) if row is not None else EXAM_ISSUE_FIELD_PREFIX,
        )
        if issues != (archive.issues or []):
            old_issues = archive.issues
            archive.issues = issues or None
            await record_change(
                db,
                archive_id=archive.id,
                entity=ENTITY_ARCHIVE,
                entity_id=str(archive.id),
                field_name="issues",
                old_value=old_issues,
                new_value=archive.issues,
                operator=Operator.system(),
                reason=FAIL_REASON,
            )
        return "补考机会已用完，请等安环科安排线下重新培训。"

    async def _mark_invite_answered(
        self,
        db: AsyncSession,
        archive: TrainingArchive,
        session: ExamSession,
        score: Decimal,
        result_text: str,
        moment: datetime,
    ) -> None:
        """把邀请卡原地更新成「已作答」；改不动（过期、网络）只记日志，不阻断。"""

        delivery = await repository.find_card_delivery_by_dedupe_key(
            db, exam_invite_key(archive.id, session.level_code, session.session_no)
        )
        if delivery is None or not delivery.message_id:
            return
        try:
            cards = self._cards or open_card_client()
        except Exception:  # noqa: BLE001 — 没配凭证等：邀请卡就不更新了
            logger.info("safety 邀请卡已作答更新跳过：拿不到卡片客户端")
            return
        try:
            await cards.update_card(
                delivery.message_id,
                exam_invite_answered_card_for(delivery, archive, score, result_text, moment),
            )
        except Exception:  # noqa: BLE001 — 更新失败不影响落分
            logger.info("safety 邀请卡已作答更新失败：delivery_id=%s", delivery.id)
