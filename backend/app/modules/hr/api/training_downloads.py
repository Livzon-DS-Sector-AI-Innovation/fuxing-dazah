"""培训资料下载与待培训人员路由：花名册、个人培训登记表、待培训人员列表。"""

from urllib.parse import quote

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.api._deps import get_onboarding_service
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.service import training_downloads as svc
from app.modules.hr.service.records import OnboardingRecordService

router = APIRouter()

_DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@router.get("/roster", summary="下载花名册")
async def download_roster(
    department: str | None = Query(None),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """按部门下载员工花名册（Word）。

    数据源是培训人员名单（脱敏表）：人员与体现部门都取名单，部门口径与培训
    通知/签到表一致（只认体现部门）。名单里没有性别，按工号回查员工档案补上。
    只剔除离职的人；「备注」列写名单上的员工状态（在岗/产假/病假/事假），非在岗的人照常在册。
    """
    buffer, filename = await svc.download_roster(session, hr_scope, department)
    return StreamingResponse(
        iter([buffer.read()]),
        media_type=_DOCX_MIME,
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"}
    )


@router.get("/training-registration", summary="下载个人培训登记表")
async def download_training_registration(
    department: str | None = Query(None),
    employee_number: str | None = Query(None, description="传了就只下载这个人的一页"),
    session: AsyncSession = Depends(get_db),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> StreamingResponse:
    """下载个人培训登记表（Word）：按部门整包，或只下载某一个人。

    按部门：整个部门合并为一个 docx 文件，每人一页；不选部门下载全部。
    传 employee_number：只下载名单上这个人的那一页（与 department 互斥）。
    数据源是培训人员名单：人员、体现部门、体现岗位、职称、学历、毕业时间、入职日期都取名单
    （与花名册、培训通知同口径）；性别 / 毕业院校 / 专业名单里没有，按工号回查员工档案补上。
    """
    buffer, filename = await svc.download_training_registration(
        session, hr_scope, department, employee_number,
    )
    return StreamingResponse(
        iter([buffer.read()]),
        media_type=_DOCX_MIME,
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"}
    )


@router.get("/employees/training-candidates", summary="待培训人员列表")
async def training_candidates(
    keyword: str | None = Query(None, description="姓名或工号关键词"),
    year: int | None = Query(None, ge=1900, le=2999, description="入职年份，不传则不限年份"),
    include_completed: bool = Query(False, description="是否包含已完成入职培训的员工"),
    service: OnboardingRecordService = Depends(get_onboarding_service),
    hr_scope: HrAccessContext = Depends(get_hr_scope),
) -> JSONResponse:
    """入职培训下拉候选：培训人员名单上的非离职人员（数据源是名单，体现部门也取名单）。

    已完成入职培训（培训台账存在入职培训记录表导出写入的记录）的人员默认不返回。
    转岗/晋升等职位变动后需重新培训：异动人员只有异动生效日期之后的完成记录
    才算完成，否则自动重新进入待培训名单；year 命中入职年份或最近异动年份。
    transfers 按生效日期降序，[0] 即最近一次异动。
    毕业院校名单里没有，按工号回查员工档案补上。
    """
    data, meta = await svc.training_candidates(
        service, hr_scope, keyword, year, include_completed,
    )
    return success_response(data=data, meta=meta)
