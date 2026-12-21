"""签署任务的发起与查询：HR 在职清单 → 签署记录（含飞书账号解析与编号）。

人员信息与模板版本在发起时快照进任务与记录，此后不随源数据漂移。
没有飞书账号的人发起不失败：跳过并计数（进任务 scope_payload），
管理员从响应里能看到 skipped_unresolved。
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.time import now
from app.modules.hr import public_api as hr
from app.modules.hr.public_api import HrEmployeeBrief
from app.modules.safety import repository
from app.modules.safety.constants import (
    RESP_NO_PREFIX,
    RESP_STATUS_PENDING_SIGN,
    RESP_STATUS_ROW_PENDING,
    RESP_STATUS_VOIDED,
    RESP_TASK_CLOSED,
    RESP_TASK_IN_PROGRESS,
    RESP_TASK_KIND_ANNUAL,
    RESP_TASK_KIND_ONBOARDING,
    RESP_TEMPLATE_ACTIVE,
)
from app.modules.safety.models import RespSignature, RespTask, RespTemplate
from app.modules.safety.service.identity import IdentityResolver


async def initiate_task(
    db: AsyncSession,
    *,
    title: str,
    year: int,
    template_id: uuid.UUID,
    scope_kind: str,
    departments: list[str] | None = None,
    operator_id: uuid.UUID | None,
    force: bool = False,
    kind: str = RESP_TASK_KIND_ANNUAL,
) -> tuple[RespTask, int]:
    """发起一个签署任务，返回（任务, 因无飞书账号被跳过的人数）。

    - 模板必须处于启用态；
    - 同年度同类型「进行中」的任务默认 409（force=True 重建）；
    - 按部门发起时部门名做归一后匹配（与 HR 侧口径一致）。
    """
    template = await get_template_or_404(db, template_id)
    if template.status != RESP_TEMPLATE_ACTIVE:
        raise AppException(400, "模板已停用，不能发起任务；请先启用或换用新版本")

    existing = await db.scalar(
        select(RespTask.id).where(
            RespTask.year == year,
            RespTask.kind == kind,
            RespTask.status == RESP_TASK_IN_PROGRESS,
            RespTask.is_deleted.is_(False),
        )
    )
    if existing is not None and not force:
        raise AppException(409, "同年度已有进行中的任务；确认要重建请带 force")
    if existing is not None and force:
        # force 重建＝旧任务先关闭（未签记录作废，飞书行由调度轮清理），再建新任务——
        # 不然同一批人会在两个进行中任务里各挂一条活记录、收到两张卡。
        await close_task(db, existing, operator_id=operator_id)

    wanted_departments = {
        hr.normalize_department(name) for name in (departments or ()) if name.strip()
    }

    employees = list(await hr.list_employees(db, statuses=hr.ACTIVE_STATUSES))
    if scope_kind == "departments":
        employees = [
            e for e in employees if hr.normalize_department(e.department) in wanted_departments
        ]

    resolver = IdentityResolver(await repository.load_identity_rows(db))
    created: list[RespSignature] = []
    skipped = 0
    next_seq = await _next_seq_for_year(db, year)
    for employee in employees:
        feishu_user_id = resolver.resolve(
            name=employee.name,
            department=employee.department,
            employee_numbers=[employee.employee_number],
        ).feishu_user_id
        if not feishu_user_id:
            skipped += 1
            continue
        created.append(
            RespSignature(
                task_id=None,  # 任务落库拿到 id 后回填（见下方 flush 顺序）
                employee_no=employee.employee_number,
                employee_name=employee.name,
                department=employee.department,
                feishu_user_id=feishu_user_id,
                resp_no=f"{RESP_NO_PREFIX}-{year}-{next_seq:06d}",
                attachment_sha256=template.sha256,
                status=RESP_STATUS_ROW_PENDING,
            )
        )
        next_seq += 1

    task = RespTask(
        title=title.strip(),
        year=year,
        template_id=template.id,
        template_version=template.version,
        template_sha256=template.sha256,
        scope_kind=scope_kind,
        scope_payload={
            "departments": sorted(wanted_departments),
            "skipped_unresolved": skipped,
        },
        kind=kind,
        status=RESP_TASK_IN_PROGRESS,
        total_count=len(created),
        created_by=operator_id,
        updated_by=operator_id,
    )
    db.add(task)
    await db.flush()
    for record in created:
        record.task_id = task.id
        db.add(record)
    await db.flush()
    return task, skipped


async def _next_seq_for_year(db: AsyncSession, year: int) -> int:
    """该年度已用到的最大编号序号 +1（编号全局按年连续；并发发起会串号，R1 只允许单管理员操作）。"""
    prefix = f"{RESP_NO_PREFIX}-{year}-"
    last = await db.scalar(
        select(RespSignature.resp_no)
        .where(RespSignature.resp_no.startswith(prefix))
        .order_by(RespSignature.resp_no.desc())
        .limit(1)
    )
    if not last:
        return 1
    return int(last.rsplit("-", 1)[1]) + 1


async def enroll_employee(
    db: AsyncSession,
    *,
    task: RespTask,
    employee_brief: HrEmployeeBrief,
    operator_id: uuid.UUID | None,
) -> bool:
    """给一名员工在任务里单独加一条签署记录（入职补签钩子用），返回是否加了。

    - 飞书账号解析不到 → False（发起不失败的原则同 initiate_task；调用方留日志）；
    - 该员工在这条任务里已有活记录（唯一索引口径：未删且未作废）→ False，不重复加；
    - 编号续该年度的全局序列；模板快照取任务上的（与批量发起的记录同构）。
    不提交事务，由调用方随建档一起 commit。
    """
    existing = await db.scalar(
        select(RespSignature.id).where(
            RespSignature.task_id == task.id,
            RespSignature.employee_no == employee_brief.employee_number,
            RespSignature.is_deleted.is_(False),
            RespSignature.status != RESP_STATUS_VOIDED,
        )
    )
    if existing is not None:
        return False
    resolver = IdentityResolver(await repository.load_identity_rows(db))
    feishu_user_id = resolver.resolve(
        name=employee_brief.name,
        department=employee_brief.department,
        employee_numbers=[employee_brief.employee_number],
    ).feishu_user_id
    if not feishu_user_id:
        return False
    next_seq = await _next_seq_for_year(db, task.year)
    db.add(
        RespSignature(
            task_id=task.id,
            employee_no=employee_brief.employee_number,
            employee_name=employee_brief.name,
            department=employee_brief.department,
            feishu_user_id=feishu_user_id,
            resp_no=f"{RESP_NO_PREFIX}-{task.year}-{next_seq:06d}",
            attachment_sha256=task.template_sha256,
            status=RESP_STATUS_ROW_PENDING,
            created_by=operator_id,
            updated_by=operator_id,
        )
    )
    task.total_count += 1
    await db.flush()
    return True


async def get_or_create_onboarding_task(
    db: AsyncSession,
    *,
    year: int,
    template: RespTemplate,
    operator_id: uuid.UUID | None,
) -> RespTask:
    """该年度的入职补签任务：有进行中的直接用（长期滚动），没有就建一条（total_count=0 起步）。"""
    task = await db.scalar(
        select(RespTask)
        .where(
            RespTask.year == year,
            RespTask.kind == RESP_TASK_KIND_ONBOARDING,
            RespTask.status == RESP_TASK_IN_PROGRESS,
            RespTask.is_deleted.is_(False),
        )
        .order_by(RespTask.created_at.desc())
        .limit(1)
    )
    if task is not None:
        return task
    task = RespTask(
        title=f"{year} 入职责任书补签",
        year=year,
        template_id=template.id,
        template_version=template.version,
        template_sha256=template.sha256,
        scope_kind="all",
        scope_payload={"note": "入职自动补签：员工建档后逐人加入"},
        kind=RESP_TASK_KIND_ONBOARDING,
        status=RESP_TASK_IN_PROGRESS,
        total_count=0,
        created_by=operator_id,
        updated_by=operator_id,
    )
    db.add(task)
    await db.flush()
    return task


async def get_template_or_404(db: AsyncSession, template_id: uuid.UUID) -> RespTemplate:
    from app.modules.safety.service import resp_templates

    return await resp_templates.get_template(db, template_id)


async def list_tasks(db: AsyncSession) -> list[RespTask]:
    """全部任务，新的在前。"""
    return list(
        (
            await db.scalars(
                select(RespTask)
                .where(RespTask.is_deleted.is_(False))
                .order_by(RespTask.created_at.desc())
            )
        ).all()
    )


async def get_task_or_404(db: AsyncSession, task_id: uuid.UUID) -> RespTask:
    task = await db.get(RespTask, task_id)
    if task is None or task.is_deleted:
        raise AppException(404, "任务不存在")
    return task


async def task_detail(
    db: AsyncSession, task_id: uuid.UUID
) -> tuple[RespTask, list[RespSignature]]:
    """任务＋全部签署记录（按编号排序）。"""
    task = await get_task_or_404(db, task_id)
    records = list(
        (
            await db.scalars(
                select(RespSignature)
                .where(
                    RespSignature.task_id == task.id,
                    RespSignature.is_deleted.is_(False),
                )
                .order_by(RespSignature.resp_no)
            )
        ).all()
    )
    return task, records


async def close_task(db: AsyncSession, task_id: uuid.UUID, *, operator_id: uuid.UUID | None) -> RespTask:
    """关闭任务：未签（待建行/待签）记录标「已作废」，已签/已固化的保留。

    作废记录的飞书行由调度轮的清理步删除（工人旧卡深链落空自然失效）；
    已取证与已固化的证据不动。重复关闭幂等（已关闭直接返回）。
    """
    task = await get_task_or_404(db, task_id)
    if task.status == RESP_TASK_CLOSED:
        return task
    now_ts = now()
    task.status = RESP_TASK_CLOSED
    task.closed_at = now_ts
    task.updated_by = operator_id
    unsigned = list(
        (
            await db.scalars(
                select(RespSignature).where(
                    RespSignature.task_id == task.id,
                    RespSignature.status.in_(
                        (RESP_STATUS_ROW_PENDING, RESP_STATUS_PENDING_SIGN)
                    ),
                    RespSignature.is_deleted.is_(False),
                )
            )
        ).all()
    )
    for record in unsigned:
        record.status = RESP_STATUS_VOIDED
        record.error = "任务关闭作废"
        record.updated_by = operator_id
    await db.flush()
    return task


async def void_signature(db: AsyncSession, signature_id: uuid.UUID, *, operator_id: uuid.UUID | None) -> RespSignature:
    """作废单条未签记录（发错范围/发错模板时删行重建用）。

    已取证/已固化/已不一致/已作废的记录一律 400——证据不动，走线下处置。
    飞书行由调度轮的清理步删除。
    """
    signature = await db.get(RespSignature, signature_id)
    if signature is None or signature.is_deleted:
        raise AppException(404, "签署记录不存在")
    if signature.status not in (RESP_STATUS_ROW_PENDING, RESP_STATUS_PENDING_SIGN):
        raise AppException(400, "已签字的记录不能作废；如需处置请联系管理员线下处理")
    signature.status = RESP_STATUS_VOIDED
    signature.error = "管理端作废"
    signature.updated_by = operator_id
    await db.flush()
    return signature
