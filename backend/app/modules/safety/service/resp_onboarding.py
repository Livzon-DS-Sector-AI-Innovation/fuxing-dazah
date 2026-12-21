"""入职自动补签（safety-resp，设计文档 §5.10）：三级培训档案建档完成后挂的钩子。

新员工建档成功 → 找当年 kind=onboarding 的任务（没有就用当前启用模板建一条，
scope 是全员口径但只给该员工逐人加记录）→ 加一条签署记录。建行、授权、排卡
由既有的建行轮自动接手（记录落在「待建行」，下一轮调度就推）。

钩子只做平台库写入，不外呼；任何失败只留日志、不影响建档本身（本函数不抛）。
开关 resp_auto_enroll_new（默认开）关着时零动作。
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import public_api as hr
from app.modules.safety.models import TrainingArchive
from app.modules.safety.service import resp_tasks, resp_templates
from app.modules.safety.service.config import load_settings

logger = logging.getLogger(__name__)


async def enroll_after_archive(db: AsyncSession, archive: TrainingArchive) -> bool:
    """建档完成 → 给这名新员工补签责任书。返回是否生成了签署记录。

    与建档同一事务（调用方 commit 时一起落库）；内部异常吞掉只留日志——
    责任书补签搭不上不该拖垮建档。
    """
    try:
        return await _enroll(db, archive)
    except Exception:  # noqa: BLE001 — 钩子失败不影响建档
        logger.exception(
            "safety 入职自动补签失败：工号 %s（建档不受影响）", archive.employee_number
        )
        return False


async def _enroll(db: AsyncSession, archive: TrainingArchive) -> bool:
    settings = await load_settings(db)
    if not settings.resp_auto_enroll_new:
        return False
    employee = await hr.get_active_employee(db, archive.employee_number)
    if employee is None:
        logger.warning(
            "safety 入职自动补签：工号 %s 不是在职员工，跳过", archive.employee_number
        )
        return False
    template = await resp_templates.latest_active_template(db)
    if template is None:
        logger.warning("safety 入职自动补签：没有启用中的责任书模板，跳过")
        return False
    task = await resp_tasks.get_or_create_onboarding_task(
        db, year=archive.hire_date.year, template=template, operator_id=None
    )
    enrolled = await resp_tasks.enroll_employee(
        db, task=task, employee_brief=employee, operator_id=None
    )
    if not enrolled:
        logger.info(
            "safety 入职自动补签：工号 %s 已在任务「%s」里或解析不到飞书账号，未加记录",
            archive.employee_number,
            task.title,
        )
    return enrolled
