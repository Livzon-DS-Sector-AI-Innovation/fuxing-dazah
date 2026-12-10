"""面试服务（含飞书日历联动）。"""

import logging
from datetime import date, time
from typing import Any
from uuid import UUID

from fastapi import BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.modules.hr.models.recruitment import (
    CandidateAnalysisReport,
    Interview,
    InterviewFeedback,
    InterviewStatusLog,
)
from app.modules.hr.repository.recruitment import (
    CandidateRepository,
    InterviewRepository,
)
from app.modules.hr.schemas.recruitment import (
    InterviewCreate,
    InterviewOverviewItem,
    InterviewResponse,
    InterviewUpdate,
)
from app.modules.hr.service.recruitment import CandidateService

logger = logging.getLogger(__name__)


class InterviewService:
    def __init__(self, session: AsyncSession) -> None:
        self.repo = InterviewRepository(session)

    # 面试状态机白名单（镜像 _CANDIDATE_TRANSITIONS 模式）：
    # 待安排→已安排/已完成（无日历的面试实际发生了可直接完成）/已取消；
    # 已安排→已完成/已取消/待安排（改期回退）；已完成/已取消为终态
    _TRANSITIONS: dict[str, set[str]] = {
        "待安排": {"已安排", "已完成", "已取消"},
        "已安排": {"已完成", "已取消", "待安排"},
        "已完成": set(),
        "已取消": set(),
    }

    @classmethod
    def _validate_transition(cls, current: str, target: str) -> None:
        allowed = cls._TRANSITIONS.get(current, set())
        if target not in allowed:
            raise AppException(
                status_code=400,
                message=f"不允许将面试状态从「{current}」变更为「{target}」",
            )

    def _log_status(
        self, interview_id: UUID, from_status: str | None, to_status: str,
        operator: str | None, remark: str | None = None,
    ) -> None:
        self.repo.session.add(InterviewStatusLog(
            interview_id=interview_id, from_status=from_status, to_status=to_status,
            operator=operator, remark=remark,
        ))

    async def list_by_candidate(self, candidate_id: UUID) -> list[Interview]:
        return await self.repo.list_by_candidate(candidate_id)

    async def list_overview(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        candidate_name: str | None = None,
        status: str | None = None,
        candidate_id: UUID | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[tuple[Interview, str | None, str | None, InterviewFeedback | None, CandidateAnalysisReport | None]], int]:
        """跨候选人面试总览（按日期倒序分页，含候选人姓名/岗位/人工评价/AI 报告）。"""
        return await self.repo.search_overview(
            date_from=date_from, date_to=date_to, candidate_name=candidate_name,
            status=status, candidate_id=candidate_id, page=page, page_size=page_size,
        )

    async def build_overview_items(
        self,
        rows: list[tuple[Interview, str | None, str | None, InterviewFeedback | None, CandidateAnalysisReport | None]],
    ) -> list[dict[str, Any]]:
        """把总览查询行拼装成响应 dict：面试字段 + 候选人姓名/岗位 + 人工评价均分 + AI 报告摘要。"""
        items: list[dict[str, Any]] = []
        for iv, name, position, fb, report in rows:
            d = InterviewResponse.model_validate(iv).model_dump(mode="json")
            d["candidate_name"] = name
            d["candidate_position"] = position
            # 人工评价：结论 + 四维度均分（有评分的维度才参与）
            if fb is not None:
                d["feedback_result"] = fb.result
                scores = [
                    score for dim in (fb.dimensions or [])
                    if isinstance(dim, dict) and (score := dim.get("score"))
                ]
                if scores:
                    d["feedback_score"] = round(sum(scores) / len(scores), 1)
            # AI 胜任度报告：综合分 + 推荐等级
            if report is not None:
                d["ai_total_score"] = report.total_score
                d["ai_recommend_level"] = report.recommend_level
            items.append(InterviewOverviewItem.model_validate(d).model_dump(mode="json"))
        return items

    @staticmethod
    def analysis_content_changed(payload: InterviewUpdate, old_transcript: str, old_notes: str) -> bool:
        """逐字稿/备注实际变化时才需重生成 AI 报告（仅改状态不应触发 LLM 调用）。"""
        fields = payload.model_dump(exclude_unset=True)
        return any(
            (fields.get(f) or "").strip() != old_value
            for f, old_value in (("transcript_text", old_transcript), ("notes", old_notes))
            if f in fields
        )

    async def get(self, interview_id: UUID) -> Interview:
        iv = await self.repo.get_by_id(interview_id)
        if not iv:
            raise NotFoundException("面试记录", str(interview_id))
        return iv

    async def create(
        self, data: InterviewCreate,
        operator: UUID | None = None, operator_name: str | None = None,
    ) -> Interview:
        self._validate_time_range(data.start_time, data.end_time)
        await self._ensure_no_conflict(
            interviewer=data.interviewer,
            interview_date=data.interview_date,
            start_time=data.start_time, end_time=data.end_time,
            exclude_id=None, force=data.force_conflict,
        )

        create_calendar = data.create_calendar_event
        iv = Interview(**data.model_dump(exclude={"create_calendar_event", "force_conflict"}))
        iv.created_by = operator
        result = await self.repo.create(iv)

        if create_calendar and data.interview_date:
            try:
                candidate_repo = CandidateRepository(self.repo.session)
                candidate = await candidate_repo.get_by_id(data.candidate_id)
                candidate_name = candidate.name if candidate else "候选人"
                # 候选人未填岗位时以空串兜底（日历接口要求非空字符串）
                position = (candidate.position or "") if candidate else ""

                from app.modules.hr.feishu_calendar import FeishuCalendarService
                calendar = FeishuCalendarService()
                event_id = await calendar.create_interview_event(
                    interview_id=result.id,
                    candidate_name=candidate_name,
                    position=position,
                    interview_date_val=data.interview_date,
                    interviewer_name=data.interviewer or "未指定",
                    location=data.location or "未指定",
                    interview_type=data.interview_type,
                    start_time_val=data.start_time,
                    end_time_val=data.end_time,
                )
                result.calendar_event_id = event_id
                # 日历建成功 = 面试确定进入日程，状态从「待安排」推进到「已安排」
                if result.status == "待安排":
                    result.status = "已安排"
                result = await self.repo.update(result)
            except Exception as e:
                logger.warning("创建日历事件失败（面试已保存）: %s", e)
                # 面试已保存成功，日程失败不回滚——记录原因随响应返回供前端提示
                result.calendar_sync_error = f"飞书日程创建失败：{e}"

        self._log_status(
            result.id, None, result.status,
            operator=operator_name, remark="创建面试",
        )
        await self.repo.session.flush()
        return result

    @staticmethod
    def _validate_time_range(start_time: time | None, end_time: time | None) -> None:
        if start_time and end_time and end_time <= start_time:
            raise AppException(status_code=400, message="面试结束时间必须晚于开始时间")

    async def _ensure_no_conflict(
        self,
        *,
        interviewer: str | None,
        interview_date: date | None,
        start_time: time | None,
        end_time: time | None,
        exclude_id: UUID | None,
        force: bool,
    ) -> None:
        """同面试官同日时段重叠校验；信息不全（无日期/起止/面试官）时跳过。"""
        if force or not (interviewer and interview_date and start_time and end_time):
            return
        conflicts = await self.repo.find_time_conflicts(
            interviewer, interview_date, start_time, end_time, exclude_id=exclude_id,
        )
        if conflicts:
            c = conflicts[0]
            # 查询条件已保证起止时间非空，窄化类型供 mypy
            assert c.start_time is not None and c.end_time is not None
            detail = (
                f"{c.interviewer} 在 {c.interview_date} "
                f"{c.start_time.strftime('%H:%M')}-{c.end_time.strftime('%H:%M')} "
                f"已有一场「{c.interview_type}」（{c.status}）"
            )
            raise AppException(
                status_code=409,
                message=f"面试官时段冲突：{detail}",
                detail={"conflict": detail},
            )

    async def update(
        self, interview_id: UUID, data: InterviewUpdate,
        operator: UUID | None = None, operator_name: str | None = None,
    ) -> Interview:
        iv = await self.get(interview_id)
        old_date = iv.interview_date
        old_location = iv.location
        old_interviewer = iv.interviewer
        old_start = iv.start_time
        old_end = iv.end_time
        old_status = iv.status

        fields = data.model_dump(exclude={"create_calendar_event", "force_conflict"}, exclude_unset=True)
        # 冲突校验用「合并后的生效值」：未传的字段沿用旧值
        eff_date = fields.get("interview_date", old_date)
        eff_start = fields.get("start_time", iv.start_time)
        eff_end = fields.get("end_time", iv.end_time)
        self._validate_time_range(eff_start, eff_end)
        if data.status != "已取消":  # 取消操作无需查冲突
            await self._ensure_no_conflict(
                interviewer=fields.get("interviewer", old_interviewer),
                interview_date=eff_date,
                start_time=eff_start, end_time=eff_end,
                exclude_id=interview_id, force=data.force_conflict,
            )

        # 状态流转校验（白名单）+ 落状态日志
        if "status" in fields and fields["status"] != old_status:
            self._validate_transition(old_status, fields["status"])

        for k, v in fields.items():
            setattr(iv, k, v)
        iv.updated_by = operator
        result = await self.repo.update(iv)

        if old_status != result.status:
            self._log_status(
                interview_id, old_status, result.status,
                operator=operator_name, remark="更新面试",
            )
            await self.repo.session.flush()

        # 状态联动：标记完成的瞬间，若候选人处于「面试中」且无剩余未完成轮次，
        # 自动推进到「已面试」（走候选人状态机白名单，失败不影响面试保存）
        if old_status != "已完成" and result.status == "已完成":
            try:
                await self._maybe_complete_candidate(result, operator_name)
            except Exception as e:
                logger.warning("面试完成后自动推进候选人状态失败: %s", e)

        # 状态流转为「已取消」时同步删除日历事件——与 DELETE 取消行为保持一致
        if old_status != "已取消" and result.status == "已取消" and result.calendar_event_id:
            await self._delete_calendar_event_quietly(result)

        # 此前创建日历失败的记录（calendar_event_id 为空）：更新时显式
        # 勾选 create_calendar_event 补建，否则一次失败后永远没有日程
        if (
            data.create_calendar_event
            and not result.calendar_event_id
            and result.interview_date
            and result.status != "已取消"
        ):
            try:
                event_id = await self._create_calendar_event(result)
                if event_id:
                    result.calendar_event_id = event_id
                    result = await self.repo.update(result)
            except Exception as e:
                logger.warning("补建日历事件失败（面试已更新）: %s", e)
                result.calendar_sync_error = f"飞书日程补建失败：{e}"

        if result.calendar_event_id and result.status != "已取消" and (
            old_date != result.interview_date
            or old_location != result.location
            or old_interviewer != result.interviewer
            or old_start != result.start_time
            or old_end != result.end_time
        ):
            try:
                from app.modules.hr.feishu_calendar import FeishuCalendarService
                calendar = FeishuCalendarService()
                await calendar.update_interview_event(
                    result.calendar_event_id,
                    interview_date_val=result.interview_date,
                    location=result.location,
                    interviewer_name=result.interviewer,
                    start_time_val=result.start_time,
                    end_time_val=result.end_time,
                )
            except Exception as e:
                logger.warning("同步日历事件失败（面试已更新）: %s", e)
                result.calendar_sync_error = f"飞书日程同步失败：{e}"

        return result

    async def _maybe_complete_candidate(self, interview: Interview, operator_name: str | None) -> None:
        """面试全部轮次完成时，把「面试中」的候选人自动推进到「已面试」。"""
        candidate_repo = CandidateRepository(self.repo.session)
        candidate = await candidate_repo.get_by_id(interview.candidate_id)
        if not candidate or candidate.status != "面试中":
            return
        all_ivs = await self.repo.list_by_candidate(interview.candidate_id)
        # 已取消（软删的历史数据同理）与已完成之外的轮次都算「还有安排」
        pending = [
            x for x in all_ivs
            if x.status not in ("已完成", "已取消") and x.id != interview.id
        ]
        if pending:
            return
        candidate_service = CandidateService(self.repo.session)
        await candidate_service.transition_status(
            interview.candidate_id, "已面试",
            remark=f"全部面试轮次已完成（{interview.interview_type} 完成时自动推进）",
            operator=operator_name,
        )

    async def _create_calendar_event(self, interview: Interview) -> str | None:
        """为面试记录创建飞书日历日程，返回 event_id（失败抛异常由调用方降级）。"""
        candidate_repo = CandidateRepository(self.repo.session)
        candidate = await candidate_repo.get_by_id(interview.candidate_id)
        candidate_name = candidate.name if candidate else "候选人"
        # 候选人未填岗位时以空串兜底（日历接口要求非空字符串）
        position = (candidate.position or "") if candidate else ""

        # 调用方已保证有面试日期才补建日程（无日期的面试没有可安排的时间）
        assert interview.interview_date is not None

        from app.modules.hr.feishu_calendar import FeishuCalendarService
        calendar = FeishuCalendarService()
        return await calendar.create_interview_event(
            interview_id=interview.id,
            candidate_name=candidate_name,
            position=position,
            interview_date_val=interview.interview_date,
            interviewer_name=interview.interviewer or "未指定",
            location=interview.location or "未指定",
            interview_type=interview.interview_type,
            start_time_val=interview.start_time,
            end_time_val=interview.end_time,
        )

    async def delete(
        self, interview_id: UUID,
        operator: UUID | None = None, operator_name: str | None = None,
    ) -> None:
        """取消面试：状态流转为「已取消」+ 删除日历事件。

        不做软删除——已取消的记录保留在面试列表中（前端已渲染红色 Tag），
        与 PUT 改状态为「已取消」的行为保持一致。终态（已完成/已取消）不可再取消。
        """
        iv = await self.get(interview_id)
        if iv.status != "已取消":
            self._validate_transition(iv.status, "已取消")
            old_status = iv.status
            iv.status = "已取消"
            iv.updated_by = operator
            await self.repo.update(iv)
            self._log_status(
                interview_id, old_status, "已取消",
                operator=operator_name, remark="取消面试",
            )
            await self.repo.session.flush()
        if iv.calendar_event_id:
            await self._delete_calendar_event_quietly(iv)

    async def _delete_calendar_event_quietly(self, interview: Interview) -> None:
        """删除飞书日程并清空 calendar_event_id（失败仅记录日志，取消不应被日历故障阻塞）。"""
        if not interview.calendar_event_id:
            return
        try:
            from app.modules.hr.feishu_calendar import FeishuCalendarService
            calendar = FeishuCalendarService()
            await calendar.delete_interview_event(interview.calendar_event_id)
        except Exception as e:
            logger.warning("删除日历事件失败: %s", e)
        interview.calendar_event_id = None
        await self.repo.update(interview)


# ─── AI 报告后台生成（路由层只负责挂后台任务，规则与执行都在 service） ───


def _schedule_analysis(background_tasks: BackgroundTasks, interview: Interview) -> None:
    """面试记录含逐字稿/备注时，后台任务生成胜任度报告（响应不等待 LLM，最长 90s）。"""
    if not ((interview.transcript_text or "").strip() or (interview.notes or "").strip()):
        return
    background_tasks.add_task(_generate_analysis_background, interview.candidate_id, interview.id)


async def _generate_analysis_background(candidate_id: UUID, interview_id: UUID) -> None:
    """后台生成胜任度报告：独立会话（请求会话已随响应关闭），失败仅记日志。"""
    from app.core.database import async_session_factory
    from app.modules.hr.service.candidate_analysis import CandidateAnalysisService

    try:
        async with async_session_factory() as session:
            analysis = CandidateAnalysisService(session)
            await analysis.generate(candidate_id, interview_id)
            await session.commit()
    except Exception:
        logger.warning("面试 %s 后台生成胜任度报告失败", interview_id, exc_info=True)
