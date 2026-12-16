"""候选人 AI 分析报告服务。"""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundException
from app.modules.hr.models.recruitment import CandidateAnalysisReport
from app.modules.hr.repository.recruitment import (
    CandidateAnalysisReportRepository,
    CandidateRepository,
    InterviewRepository,
    JobRequirementRepository,
)

_ANALYSIS_SYSTEM_PROMPT = """你是企业人力资源部的资深招聘评估专家。基于候选人简历、岗位JD和面试记录，输出结构化的胜任度多维分析报告。评估必须客观、具体，引用事实依据，评分严格（不及格就直说不及格，合格就直说合格）。"""


_ANALYSIS_PROMPT_TEMPLATE = """请对候选人进行多维度胜任度分析，参照以下报告结构输出 JSON：

{{
  "basic_info": [{{"label": "信息项", "value": "内容"}}],
  "dimensions": [
    {{"name": "维度名", "score": 0-100, "star": 1-5, "assessment": "岗位要求 vs 候选人情况 vs 评价"}}
  ],
  "strengths": ["核心优势1", "核心优势2"],
  "risks": ["潜在风险1", "潜在风险2"],
  "total_score": 0-100,
  "recommend_level": "强烈推荐/推荐/待定/不推荐 之一",
  "interview_suggestions": ["面试考察重点建议1", "建议2"],
  "training_suggestions": ["录用后培养建议1", "建议2"],
  "summary": "总体结论一段话"
}}

内容要求（重要）：
1. basic_info：从简历正文与面试记录提取 6-10 项关键信息（如姓名、学历/专业、
   英语等级、工作年限、籍贯/现居地、到岗时间、目前求职状态、证书亮点等），
   简历正文与面试记录中都没有的项不要编造
2. 评估维度从【岗位JD】的任职要求中提取 4-6 个核心维度（如学历专业、
   工作经验、专业技能、沟通协作等）——JD 明确要求的才纳入；
   例如 JD 有英语要求才设「英语能力」维度，未提及的能力不要强行评估
3. 另外补充两项通用评估：稳定性（跳槽频率/职业规划）与薪资期望匹配度
   （与 JD 预算或市场水平比较），信息不足时如实写明「信息不足」
4. 每个维度的 assessment 按「岗位要求 → 候选人情况 → 评价结论」结构撰写
5. strengths/risks 每条都要引用简历正文或面试记录中的具体事实作为依据展开论述
   （如「通话全程表述卡顿、逻辑零散」），不要写无依据的空话；短板要写透，
   评分严格（不及格就直说不及格），结论直接明确（建议推进 / 建议婉拒）

【候选人简历元数据】
{resume_text}

【候选人简历正文】
{resume_full_text}

【岗位JD】
{jd_text}

【面试记录】
{interview_text}
"""


# 候选人档案 match_report 中面试摘要段的定位标题头（初筛段有自己的
# 【候选人匹配度报告】头；两条链路拼接互不覆盖，screen_candidate 同步使用）
INTERVIEW_SUMMARY_HEADER = "【面试胜任度摘要】"


class CandidateAnalysisService:
    """候选人胜任度多维分析报告：面试记录提交后自动生成。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repo = CandidateAnalysisReportRepository(session)

    @staticmethod
    def _load_resume_full_text(resume_url: str | None) -> str:
        """读取候选人简历正文（PDF 全文）；任何失败都降级为空串，不阻断报告生成。"""
        if not resume_url:
            return ""
        try:
            if resume_url.startswith("minio://"):
                from app.core.storage import get_object, parse_minio_uri
                parsed = parse_minio_uri(resume_url)
                if parsed is None:
                    return ""
                obj = get_object(parsed[0], parsed[1])
                if obj is None:
                    return ""
                file_bytes, _ = obj
            else:
                import os
                path = os.path.normpath(resume_url)
                if not path.startswith("uploads/resumes/") or not os.path.exists(path):
                    return ""
                with open(path, "rb") as f:
                    file_bytes = f.read()
            from app.modules.hr.service.resume_screening import (
                _RESUME_TEXT_LIMIT,
                extract_pdf_full_text,
            )
            return extract_pdf_full_text(file_bytes)[:_RESUME_TEXT_LIMIT]
        except Exception:  # noqa: BLE001 — 简历解析失败不阻断报告生成，降级为仅元数据评估
            return ""

    async def list_by_candidate(self, candidate_id: UUID) -> list[CandidateAnalysisReport]:
        return await self.repo.list_by_candidate(candidate_id)

    async def get_by_interview(self, interview_id: UUID) -> CandidateAnalysisReport | None:
        return await self.repo.get_by_interview(interview_id)

    async def generate(
        self, candidate_id: UUID, interview_id: UUID
    ) -> CandidateAnalysisReport:
        """基于简历+JD+面试记录生成报告；面试建议联动写入面试备注。"""
        from datetime import datetime as _dt

        interview = await InterviewRepository(self.session).get_by_id(interview_id)
        if not interview:
            raise NotFoundException("面试记录", str(interview_id))
        interview_text = (interview.transcript_text or "").strip() or (interview.notes or "").strip()
        if not interview_text:
            raise ValueError("请先填写面试记录（逐字稿或备注）")

        candidate = await CandidateRepository(self.session).get_by_id(candidate_id)
        if not candidate:
            raise NotFoundException("候选人", str(candidate_id))

        jd_text = ""
        if interview.job_requirement_id:
            jd = await JobRequirementRepository(self.session).get_by_id(interview.job_requirement_id)
            if jd:
                jd_parts = []
                if jd.duties:
                    jd_parts.append(f"岗位职责：{jd.duties}")
                if jd.requirements:
                    jd_parts.append(f"任职要求：{jd.requirements}")
                jd_text = "\n".join(jd_parts)

        resume_parts = [
            f"姓名：{candidate.name}",
            f"学历：{candidate.education or '未知'}",
            f"学校：{candidate.school or '未知'}",
            f"专业：{candidate.major or '未知'}",
        ]
        if candidate.current_company:
            resume_parts.append(f"当前公司：{candidate.current_company}")
        if candidate.work_years is not None:
            resume_parts.append(f"工作年限：{candidate.work_years}年")
        if candidate.resume_url:
            resume_parts.append(f"简历文件：{candidate.resume_url}")
        resume_text = "\n".join(resume_parts)

        from app.modules.hr.ai_service import AiChatService
        from app.modules.hr.config import HR_AI_MODEL

        resume_full_text = CandidateAnalysisService._load_resume_full_text(candidate.resume_url)

        prompt = _ANALYSIS_PROMPT_TEMPLATE.format(
            resume_text=resume_text,
            resume_full_text=resume_full_text or "（简历正文不可用，仅按上方元数据与面试记录评估）",
            jd_text=jd_text or "（无岗位JD）",
            # 30 分钟对话逐字稿约 6000-9000 字：6000 会截掉后半场，DeepSeek
            # 64K 上下文窗口下 15000 字（≈2 万 token）输入毫无压力
            interview_text=interview_text[:15000],
        )
        result = await AiChatService.call_json(prompt, system_prompt=_ANALYSIS_SYSTEM_PROMPT)
        if not isinstance(result, dict) or not result.get("dimensions"):
            raise ValueError("AI 返回结构异常，请重试")

        # 同面试记录旧报告软删
        existing = await self.repo.get_by_interview(interview_id)
        if existing:
            existing.is_deleted = True
            await self.repo.session.flush()

        report = await self.repo.create(
            CandidateAnalysisReport(
                candidate_id=candidate_id,
                job_requirement_id=interview.job_requirement_id,
                interview_id=interview_id,
                basic_info=result.get("basic_info"),
                jd_review=jd_text or None,
                dimensions=result.get("dimensions"),
                strengths=result.get("strengths"),
                risks=result.get("risks"),
                total_score=result.get("total_score"),
                recommend_level=result.get("recommend_level"),
                interview_suggestions=result.get("interview_suggestions"),
                training_suggestions=result.get("training_suggestions"),
                raw_text=str(result.get("summary") or ""),
                model_version=HR_AI_MODEL,
                generated_at=_dt.now().astimezone(),
            )
        )

        # 联动：面试建议写入面试备注，HR 面试流程中直接可见
        suggestions = result.get("interview_suggestions") or []
        if suggestions:
            prefix = "【AI面试建议】"
            notes = interview.notes or ""
            if prefix not in notes:
                joined = "；".join(str(s) for s in suggestions)
                interview.notes = f"{notes}\n{prefix} {joined}".strip()
                await InterviewRepository(self.session).update(interview)

        # 回写候选人匹配报告：面试摘要追加在初筛匹配报告之后（不覆盖——两条评估
        # 链路各有价值，档案上拼接展示）；重复生成时先移除旧摘要段避免多轮叠加
        if result.get("summary"):
            c = await CandidateRepository(self.session).get_by_id(candidate_id)
            if c:
                base = (c.match_report or "").split(INTERVIEW_SUMMARY_HEADER)[0].rstrip()
                c.match_report = (
                    (f"{base}\n\n" if base else "")
                    + f"{INTERVIEW_SUMMARY_HEADER}\n{result['summary']}"
                )
                await CandidateRepository(self.session).update(c)

        return report
