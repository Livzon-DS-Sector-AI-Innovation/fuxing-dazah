"""AI exam API endpoints."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope, require_hr_basic
from app.modules.hr.schemas.ai_exam import ExamExportRequest
from app.modules.hr.service.ai_exam import (
    EXAM_QUESTION_KEYS,
    export_exam,
    generate_exam,
    generate_qa_via_ai,
    save_questions_to_bank,
)
from app.modules.hr.service.qa_docx_importer import parse_question_file

router = APIRouter(prefix="/exam", tags=["AI 出题"], dependencies=[Depends(require_hr_basic)])

logger = logging.getLogger(__name__)

# 一套题的题数上限：再多 AI 返回的 JSON 容易出错，问答实操记录表也放不下
_MAX_QUESTION_COUNT = 20


def _clamp_count(value: int) -> int:
    return max(0, min(int(value), _MAX_QUESTION_COUNT))


async def _read_upload(file: UploadFile | None) -> bytes | None:
    """上传了文件返回内容，没上传返回 None（按主题出题）。"""
    if file is None or not file.filename:
        return None
    return await file.read()


@router.post("/generate", summary="生成考试题目")
async def api_generate_exam(
    file: UploadFile | None = File(None),
    choice_count: int = Form(5),
    true_false_count: int = Form(5),
    multi_choice_count: int = Form(0),
    fill_blank_count: int = Form(0),
    subject: str = Form("", description="培训主题：不传材料时按它出题；也是题库里归类的主题"),
    save_to_bank: bool = Form(True, description="是否同步写入题库（选题弹窗自己决定存不存时传 false）"),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """上传培训材料（docx/txt），AI 自动识别内容并按指定题型/题量生成试卷；不上传材料时按培训主题出题。

    生成结果默认同步写入共享题库（source=AI生成），后续考核矩阵/题库选题可复用；
    save_to_bank=false 时只返回题目不入库。"""
    filename = file.filename if file is not None and file.filename else ""
    config = {
        "choice_count": _clamp_count(choice_count),
        "true_false_count": _clamp_count(true_false_count),
        "multi_choice_count": _clamp_count(multi_choice_count),
        "fill_blank_count": _clamp_count(fill_blank_count),
    }
    if not any(config.values()):
        raise HTTPException(400, "请至少指定一种题型的题数")
    subject = subject.strip()[:256]
    try:
        content = await _read_upload(file)
        result = await generate_exam(content, filename, config, subject=subject)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        logger.exception("AI 出题失败")
        raise HTTPException(500, f"AI 出题失败: {e}")
    questions: list[dict[str, Any]] = []
    for key in EXAM_QUESTION_KEYS:
        questions.extend(result.get(key, []))
    # 有材料按文件名当文件编号（AI 出题页的既有口径）；没材料不设编号，靠主题检索
    file_no = filename.rsplit(".", 1)[0] if filename else ""
    bank_inserted = 0
    if save_to_bank:
        # 写入共享题库（AI生成来源）；题库写入失败不连累出题结果
        try:
            bank_inserted = await save_questions_to_bank(session, questions, file_no, subject=subject)
        except Exception:
            logger.warning("题库写入失败，不影响出题结果", exc_info=True)
            await session.rollback()
            bank_inserted = 0
    degraded = bool(result.get("degraded"))
    if degraded:
        message = (
            "出题完成，但 AI 出题失败已降级为本地规则出题（题目质量有限）；"
            "请检查服务器 HR_AI_API_KEY 配置与 api.deepseek.com 网络连通性"
        )
    else:
        message = f"出题完成，{bank_inserted} 题已入题库" if save_to_bank else "出题完成"
    return success_response(data={**result, "bank_inserted": bank_inserted}, message=message)


@router.post("/generate-qa", summary="AI 问答考核出题（简短问答）")
async def api_generate_qa(
    file: UploadFile | None = File(None),
    subject: str = Form(""),
    question_count: int = Form(4),
) -> JSONResponse:
    """上传培训材料，AI 生成简短问答考核题（不落题库，由「同步到题库」按钮入库）；
    不上传材料时按培训主题出通用题（要人工核对）。"""
    filename = file.filename if file is not None and file.filename else ""
    if filename and not filename.lower().endswith((".docx", ".txt")):
        raise HTTPException(400, "培训材料仅支持 .docx / .txt 格式")
    subject = subject.strip()[:256]
    if not filename and not subject:
        raise HTTPException(400, "不上传培训材料时请填写培训主题")
    try:
        content = await _read_upload(file)
        result = await generate_qa_via_ai(
            content, filename, subject, max(1, min(int(question_count), _MAX_QUESTION_COUNT))
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        logger.warning("AI 问答出题失败", exc_info=True)
        raise HTTPException(500, f"AI 问答出题失败: {e}")
    return success_response(
        data=result, message=f"已生成 {len(result['questions'])} 道问答题"
    )


@router.post("/parse-questions", summary="解析上传的题目文件（不落库）")
async def api_parse_questions(
    file: UploadFile,
) -> JSONResponse:
    """把现成的题目文件解析成题目列表，供选题弹窗预览、修改后再用；支持 .docx / .xlsx / .txt。

    docx 认三种板式：培训记录表（表格）、「问：/答（要点）：」段落式问答题库、题目-答案两列表；
    xlsx 认带「题目/答案」表头的列（没有表头时按前两列是题目、答案）；txt 一行题一行答。"""
    if not file.filename:
        raise HTTPException(400, "请上传题目文件")
    try:
        content = await file.read()
        subject, questions = parse_question_file(content, file.filename)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        logger.warning("题目文件解析失败", exc_info=True)
        raise HTTPException(400, f"解析文档失败: {e}")
    if not questions:
        raise HTTPException(
            400,
            "没有从文件里识别出题目：支持培训记录表、「问：/答：」问答题库、"
            "「题目/答案」两列表（Word 或 Excel），也可以在弹窗里手工录入",
        )
    return success_response(data={"subject": subject, "questions": questions}, message=f"识别出 {len(questions)} 道题")


@router.post("/sync-qa-to-bank", summary="问答题目同步到题库大全")
async def api_sync_qa_to_bank(
    payload: dict[str, Any],
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """把出题结果同步进共享题库（去重：同 file_no + 同题干 + 同登记记录不重复入库）。

    选题弹窗带 plan_item_id（这场培训关联的年度计划明细）时一并记上，之后培训时按计划带出；
    带 sop_record_id（SOP 登记选题上下文）时绑定那条登记——同编号其它登记不串题，
    且登记须在当前用户的数据范围内（按发起部门判，与题库导入同一口径）。
    """
    questions = payload.get("questions") or []
    if not questions:
        raise HTTPException(400, "没有可同步的题目")
    # 没传 file_no 这个键时沿用老写法拿主题当编号（AI 出题页）；传了空串=不设编号，年度计划
    # 这类没有 SOP 编号的培训靠主题检索
    file_no = payload.get("file_no")
    if file_no is None:
        file_no = payload.get("subject") or "问答考核"
    # 选题弹窗把上传 / 手工录入的题也存进题库：来源照实记；没传来源是 AI 出题页的老写法
    source = payload.get("source")
    if source not in ("上传", "手工录入"):
        source = "AI生成"
    try:
        inserted = await save_questions_to_bank(
            session, questions, str(file_no),
            source=source,
            subject=str(payload.get("subject") or ""),
            plan_item_id=str(payload.get("plan_item_id") or "") or None,
            sop_record_id=str(payload.get("sop_record_id") or "") or None,
            hr_scope=hr_scope,
        )
    except HTTPException:
        # 业务 4xx 原样抛（失败时 get_db 的 teardown 统一 rollback——路由内显式
        # rollback 会把测试隔离抹掉）
        raise
    except Exception:
        logger.warning("问答题目同步题库失败", exc_info=True)
        raise HTTPException(500, "同步题库失败")
    return success_response(
        data={"inserted": inserted}, message=f"已同步 {inserted} 题到题库大全"
    )


@router.post("/export", summary="导出考试试卷")
async def api_export_exam(data: ExamExportRequest) -> StreamingResponse:
    """将试卷导出为 Word 文档。"""
    try:
        buffer = export_exam(data.model_dump())
    except Exception as e:
        raise HTTPException(500, f"导出失败: {e}")

    from urllib.parse import quote
    safe_name = quote(f"考试试卷_{data.title}.docx")
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{safe_name}"},
    )
