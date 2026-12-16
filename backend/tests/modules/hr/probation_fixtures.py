"""试用期（转正提醒 / 转正通知 / 到期日推算）测试共用的夹具。

转正申请与审批都在飞书里办，平台上只剩通知与提醒；这些夹具服务
test_probation_duration.py、test_probation_notify.py、test_probation_scheduled.py。
"""

from collections.abc import Iterator
from datetime import date, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import probation_config
from app.modules.hr.models import Employee, HrDepartment, SystemSetting
from tests.modules.hr.conftest import _rand

# 「7 天到期提醒最近一次运行日期」的 KV 键（键名由 reminder.config.last_run_on / mark_ran 约定）
DUE_SOON_LAST_RUN_KEY = "hr_reminder.probation_due_soon.last_run_on"


@pytest.fixture(autouse=True)
def fixed_duration_cache() -> Iterator[None]:
    """锁定时长缓存（一般3/重点6），隔离 system_settings 里的运行值。"""
    original = dict(probation_config._cache)
    probation_config._cache = {"standard": 3, "key_position": 6}
    yield
    probation_config._cache = original


async def set_due_soon_last_run(db: AsyncSession, value: date) -> None:
    """把「7 天到期提醒最近一次运行日期」写成 value：已有行就改（软删的行复活），没有就建。"""
    row = (await db.execute(
        select(SystemSetting).where(SystemSetting.key == DUE_SOON_LAST_RUN_KEY)
    )).scalar_one_or_none()
    if row is None:
        db.add(SystemSetting(key=DUE_SOON_LAST_RUN_KEY, value=value.isoformat()))
    else:
        row.value = value.isoformat()
        row.is_deleted = False
    await db.flush()


@pytest.fixture(autouse=True)
async def due_soon_marker_cleared(db_session: AsyncSession) -> None:
    """把「7 天到期提醒今天已跑」标记拨回昨天。

    开发库的后端常驻，当天可能已经跑过真实提醒并落了今天的日期；不拨回去的话，
    用例里调用的那一轮会被当日守卫直接跳过，断言全空。改动在测试事务里，结束回滚。
    """
    await set_due_soon_last_run(db_session, date.today() - timedelta(days=1))


def probation_employee(
    db: AsyncSession, *, hire_date: date | None = None,
    probation_end: date | None = None, is_key_position: bool | None = None,
    department: str = "QC部", feishu_open_id: str | None = None,
) -> Employee:
    """造一名试用期员工。不给到期日时按入职日推算（缺省入职 83 天：3 月期约剩 7 天）。"""
    employee = Employee(
        name=_rand("试用期员工"), employee_number=_rand("PB"),
        department=department, position="QC工程师",
        hire_date=hire_date or date.today() - timedelta(days=83),
        status="试用期", status_category="试用期",
        probation_end_date=probation_end,
        is_key_position=is_key_position,
        feishu_open_id=feishu_open_id,
        feishu_record_id="rec_pb_1",
    )
    db.add(employee)
    return employee


def department(db: AsyncSession, name: str = "QC部") -> HrDepartment:
    """造一个部门配置：负责人「李经理」。"""
    row = HrDepartment(name=name, code=_rand("DEPT"), department_manager_name="李经理")
    db.add(row)
    return row
