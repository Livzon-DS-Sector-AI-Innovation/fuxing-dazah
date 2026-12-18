"""共享题库路由：加题、检索、按文件编号计数、docx 导入、培训时带出关联题库。

导入分两步：parse 只解析不入库（给上传者预览），上传者完善基础信息（主题、SOP号）后
再走 import-docx 入库。"""

from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.schemas.question_bank import AddQuestionItems
from app.modules.hr.service import question_bank as svc

router = APIRouter()


async def _read_docx(file: UploadFile) -> bytes:
    """校验上传的是 .docx 并读出内容（解析预览与导入共用）。"""
    if not file.filename or not file.filename.endswith(".docx"):
        raise HTTPException(400, "仅支持 .docx 格式")
    try:
        return await file.read()
    except Exception:
        raise HTTPException(400, "读取文件失败")


@router.post("/question-bank", summary="添加题目")
async def add_question_bank_items(
    payload: AddQuestionItems,
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """手动添加题目到题库。关联的计划明细须在当前用户的可见范围内（越权 403）。"""
    inserted = await svc.add_question_bank_items(session, payload, hr_scope)
    return success_response(data={"inserted": inserted}, message=f"已添加 {inserted} 题")


@router.get("/question-bank", summary="题库检索")
async def qbank_search(
    file_no: str | None = Query(None),
    keyword: str | None = Query(None),
    subject: str | None = Query(None, description="主题（精确匹配）"),
    plan_item_id: str | None = Query(None, description="关联的年度计划明细 ID（精确匹配）"),
    scope: str | None = Query(
        None, description="归属板块：sop=SOP培训、factory=厂级计划、annual=年度计划、other=手输主题",
    ),
    sop_record_id: str | None = Query(
        None, description="SOP 培训登记表记录 ID（精确筛选，登记选题用）：该登记绑定的题 + 没挂登记的存量题",
    ),
    page: int = Query(1, ge=1),
    page_size: int = Query(200, ge=1, le=500),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    data, total = await svc.qbank_search(
        session, file_no, keyword, page, page_size, subject, plan_item_id, scope, sop_record_id,
    )
    return success_response(
        data=data,
        meta={"total": total, "page": page, "page_size": page_size},
    )


@router.get("/question-bank/counts", summary="按文件编号批量统计题库题数")
async def qbank_counts(
    file_nos: str = Query("", description="逗号分隔的文件编号（精确匹配，同材料打包口径）"),
    record_ids: str = Query("", description="逗号分隔的 SOP 培训登记表记录 ID（选填）：挂这些登记的题一并计入"),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """SOP 培训总表/登记表单展示「题库已有几题」用；编号无题也返回 0，不跳过。"""
    counts = await svc.qbank_counts(session, file_nos, record_ids)
    return success_response(data={"counts": counts})


@router.get("/question-bank/plan-topics", summary="题库主题的可选项（厂级 / 年度培训计划的培训内容）")
async def qbank_plan_topics(
    year: int | None = Query(None, description="年度筛选，不传=全部年度"),
    keyword: str | None = Query(None, description="培训内容关键词"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """题库上传时选主题用：「厂级」那份年度计划的明细就是厂级培训计划，其余是年度培训计划。"""
    data = await svc.qbank_plan_topics(session, hr_scope, year, keyword)
    return success_response(data=data)


@router.get("/question-bank/linked", summary="和一场培训关联的题库（培训时自动带出）")
async def qbank_linked(
    plan_item_id: str | None = Query(None, description="这场培训关联的年度计划明细 ID"),
    subject: str | None = Query(None, description="这场培训的主题"),
    sop_record_id: str | None = Query(
        None, description="SOP 登记选题上下文：只带该登记绑定的题 + 未绑定的兜底题",
    ),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """关联到同一条计划明细、或主题与这场培训一致的题库题；两个条件都没传返回空。

    传了 sop_record_id 时严格绑定：其它登记绑定的题不进这份关联题库（同编号重新登记不串题）。
    """
    data = await svc.qbank_linked(session, plan_item_id, subject, sop_record_id)
    return success_response(data=data)


@router.delete("/question-bank/{item_id}", summary="删除题目")
async def delete_question_bank_item(
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    await svc.delete_question_bank_item(session, item_id)
    return success_response(message="已删除")


@router.post("/question-bank/parse", summary="解析题库文档（不入库）")
async def qbank_parse(file: UploadFile) -> JSONResponse:
    """上传 .docx（培训记录表或段落式问答题库），只解析出题目和文档里认到的主题 / 文件编号，
    给上传者完善题库基础信息前预览；不入库。"""
    data = svc.parse_bank_docx(await _read_docx(file), file.filename or "")
    return success_response(data=data, message=f"解析出 {data['total']} 题，请完善题库信息")


@router.post("/question-bank/import-docx", summary="从培训记录/问答题库 docx 导入题库")
async def qbank_import_docx(
    file: UploadFile,
    subject: str = Form("", description="题库主题（必填）：从厂级 / 年度培训计划的培训内容里选，或手输"),
    file_no: str = Form("", description="SOP号（选填）：填了写进这份题库的每一道题"),
    plan_item_id: str | None = Form(None, description="主题选自计划时，那条年度计划明细的 ID"),
    sop_record_id: str | None = Form(None, description="主题选自 SOP 培训登记表时，那条登记记录的 ID（严格绑定）"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """基础信息完善后入库：整份题库共用主题 / SOP号 / 关联计划 / 登记的 SOP 培训登记记录。

    SOP号超长按库里的列宽截断；关联的计划明细须在当前用户的可见范围内（越权 403）；
    关联的登记记录不存在是 400。
    """
    content = await _read_docx(file)
    result = await svc.qbank_import_docx(
        session, content, file.filename or "",
        subject=subject, file_no=file_no, plan_item_id=plan_item_id,
        sop_record_id=sop_record_id, hr_scope=hr_scope,
    )
    return success_response(
        data=result,
        message=f"导入完成：新增 {result['imported']} 题，跳过 {result['skipped']} 题（重复）",
        status_code=201,
    )
