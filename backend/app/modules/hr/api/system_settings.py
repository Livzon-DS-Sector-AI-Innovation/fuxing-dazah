"""系统设置接口"""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.response import success_response
from app.modules.hr.deps import HrAccessContext, require_hr_access
from app.modules.hr.schemas.system_settings import SystemSettingsUpdate
from app.modules.hr.service.system_settings import SystemSettingService

router = APIRouter(tags=["HR-系统设置"])


@router.get("/system-settings", summary="读取系统设置")
async def get_settings(session: AsyncSession = Depends(get_db), ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage"))) -> JSONResponse:
    result = await SystemSettingService(session).get_settings()
    return success_response(data=result)


@router.put("/system-settings", summary="保存系统设置")
async def save_settings(settings: SystemSettingsUpdate, session: AsyncSession = Depends(get_db), ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage"))) -> JSONResponse:
    await SystemSettingService(session).save_settings(settings)
    return success_response(message="已保存")


# ─── 数据管理 ───


@router.get("/data-management/tables", summary="可管理的数据表及行数")
async def list_data_tables(session: AsyncSession = Depends(get_db), ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage"))) -> JSONResponse:
    """自动扫描 hr schema 下所有表及行数（排除岗位相关表与系统设置；行数含已软删除的行）。"""
    result = await SystemSettingService(session).list_data_tables()
    return success_response(data=result)


@router.post("/data-management/clear", summary="清除指定表数据")
async def clear_data_tables(tables: list[str], session: AsyncSession = Depends(get_db), ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage"))) -> JSONResponse:
    """清空指定 HR 数据表（自动排除岗位相关表与系统设置）。

    清空是物理删除：各页面里软删除的行也一并清掉。

    清空职称评审活动表时先清申报表：否则硬删活动会留下孤儿申报
    占用审批实例编号（全局唯一索引），后续同步报「已绑定其他活动」
    且界面上永远无法删除。评委/评分/职级组/评价项的孤儿行无害，
    不级联（职级组/评价项会在新活动创建时自动重新生成）。
    """
    try:
        cleared = await SystemSettingService(session).clear_tables(tables)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return success_response(data={"cleared": cleared}, message=f"已清空 {len(cleared)} 张表")


# ─── 测试数据分类 ───


@router.get("/data-management/test-data", summary="测试数据分类汇总")
async def list_test_data(session: AsyncSession = Depends(get_db), ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage"))) -> JSONResponse:
    """测试过程中实际产生的数据收纳于此：按约定特征统计各表测试行数。"""
    result = await SystemSettingService(session).list_test_data()
    return success_response(data=result)


@router.post("/data-management/clear-test-data", summary="清空测试数据分类")
async def clear_test_data(session: AsyncSession = Depends(get_db), ctx: HrAccessContext = Depends(require_hr_access("hr:settings:manage"))) -> JSONResponse:
    """物理删除测试数据分类收纳的全部行（与数据管理整表清空语义一致）。"""
    cleared = await SystemSettingService(session).clear_test_data()
    return success_response(
        data={"cleared": cleared},
        message=f"已清空测试数据 {sum(c['count'] for c in cleared)} 条",
    )
