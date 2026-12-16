"""共享题库路由：加题、检索、按文件编号计数、docx 导入。"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.schemas.question_bank import AddQuestionItems
from app.modules.hr.service import question_bank as svc

router = APIRouter()


@router.post("/question-bank", summary="添加题目")
async def add_question_bank_items(
    payload: AddQuestionItems,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """手动添加题目到题库。"""
    inserted = await svc.add_question_bank_items(session, payload)
    return success_response(data={"inserted": inserted}, message=f"已添加 {inserted} 题")


@router.get("/question-bank", summary="题库检索")
async def qbank_search(file_no: str | None = Query(None), keyword: str | None = Query(None), page: int = Query(1, ge=1), page_size: int = Query(200, ge=1, le=500), session: AsyncSession = Depends(get_db)) -> JSONResponse:
    data, total = await svc.qbank_search(session, file_no, keyword, page, page_size)
    return success_response(
        data=data,
        meta={"total": total, "page": page, "page_size": page_size},
    )


@router.get("/question-bank/counts", summary="按文件编号批量统计题库题数")
async def qbank_counts(
    file_nos: str = Query("", description="逗号分隔的文件编号（精确匹配，同材料打包口径）"),
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """SOP 培训总表/登记表单展示「题库已有几题」用；编号无题也返回 0，不跳过。"""
    counts = await svc.qbank_counts(session, file_nos)
    return success_response(data={"counts": counts})


@router.delete("/question-bank/{item_id}", summary="删除题目")
async def delete_question_bank_item(
    item_id: UUID,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    await svc.delete_question_bank_item(session, item_id)
    return success_response(message="已删除")


@router.post("/question-bank/import-docx", summary="从培训记录/问答题库 docx 导入题库")
async def qbank_import_docx(
    file: UploadFile,
    session: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """上传 .docx（培训记录表或段落式问答题库），自动提取问答题目并导入题库。"""
    if not file.filename or not file.filename.endswith(".docx"):
        raise HTTPException(400, "仅支持 .docx 格式")
    try:
        content = await file.read()
    except Exception:
        raise HTTPException(400, "读取文件失败")

    subject, questions, imported = await svc.qbank_import_docx(session, content, file.filename or "")

    return success_response(
        data={"subject": subject, "total": len(questions), "imported": imported, "skipped": len(questions) - imported},
        message=f"导入完成：新增 {imported} 题，跳过 {len(questions) - imported} 题（重复）",
        status_code=201,
    )
