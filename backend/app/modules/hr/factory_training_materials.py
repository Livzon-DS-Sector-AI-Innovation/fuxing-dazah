"""厂级二级转训材料：按部门生成 培训通知 + 培训签到表 + 培训效果评估表。

口径（12-04 用户拍板）：
- 先登记再生成——转训日期和参训名单都填了的部门才出材料，材料上的日期与名单以登记为准；
- 培训对象写培训群体：「X部门」转训参训人员（N人），与一级的「厂级」一级培训参训人员同一写法；
- 主办/落款=转训部门，培训方式=转训（与台账一致），授课人=转训人；没有起止时间，课时空；
- 考核方式沿用年度计划明细的考核方式（只取主方式）；病产假附注按该部门培训名单统计。
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.hr.evaluation_document_generator import (
    TrainingEvaluationInput,
    generate_training_evaluation,
)
from app.modules.hr.models import (
    AnnualTrainingPlanItem,
    FactoryTrainingBatch,
    FactoryTrainingDeptRecord,
    TrainingRosterProfile,
)
from app.modules.hr.notification_document_generator import (
    TrainingNotificationInput,
    generate_training_notification,
)
from app.modules.hr.schemas import TrainingSignInSheetInput
from app.modules.hr.signin_document_generator import generate_training_sign_in_sheet
from app.modules.hr.training_template_store import render_training_document

LEVEL2_TRAINING_METHOD = "转训"
LEVEL2_TRAINEE_GROUP = "转训参训人员"

# 生成器的培训主题字段上限；批次主题列更宽（256），超长时给出明确提示而不是 500
_SUBJECT_MAX_LEN = 128
# 生成器考核方式字段上限（计划明细的列宽 64，实际值可能带「，自学时间：…」等备注）
_ASSESSMENT_MAX_LEN = 32


def is_registered(record: FactoryTrainingDeptRecord) -> bool:
    """二级转训是否已登记：转训日期和参训名单都填了才能出材料。"""
    return bool(record.training_date) and bool(record.trainees or [])


def clean_assessment_method(raw: str | None) -> str | None:
    """计划明细的考核方式只取主方式（第一个逗号/括号前的一段）；占位符「——」视为没填。"""
    text = (raw or "").strip()
    if not text.strip("—-"):
        return None
    for sep in ("，", ",", "（", "("):
        text = text.split(sep)[0].strip()
    return text[:_ASSESSMENT_MAX_LEN] or None


async def load_plan_assessment_method(
    session: AsyncSession, plan_item_id: str | None
) -> str | None:
    """批次关联的计划明细的考核方式；批次没关联计划明细或计划没填时为 None。"""
    if not plan_item_id:
        return None
    raw = (
        await session.execute(
            select(AnnualTrainingPlanItem.assessment_method).where(
                AnnualTrainingPlanItem.id == plan_item_id,
                AnnualTrainingPlanItem.is_deleted == False,  # noqa: E712
            )
        )
    ).scalar_one_or_none()
    return clean_assessment_method(raw)


async def count_leave_by_department(
    session: AsyncSession, department: str
) -> tuple[int, int]:
    """部门病假/产假人数（培训人员名单口径，只认体现部门）。"""
    rows = (
        await session.execute(
            select(TrainingRosterProfile.status, func.count())
            .where(
                TrainingRosterProfile.is_deleted == False,  # noqa: E712
                TrainingRosterProfile.department == department,
                TrainingRosterProfile.status.in_(("病假", "产假")),
            )
            .group_by(TrainingRosterProfile.status)
        )
    ).all()
    counts = {row[0]: row[1] for row in rows}
    return counts.get("病假", 0), counts.get("产假", 0)


async def build_level2_documents(
    session: AsyncSession,
    batch: FactoryTrainingBatch,
    record: FactoryTrainingDeptRecord,
    assessment_method: str | None,
) -> list[tuple[str, bytes]]:
    """一个部门的二级转训材料：返回 [(zip 内文件名, docx 字节)]，顺序为 通知/签到表/评估表。

    调用方须先确认 is_registered(record)；模板走用户自维护的导出模板（自定义优先）。
    """
    if len(batch.subject or "") > _SUBJECT_MAX_LEN:
        raise AppException(
            status_code=422,
            message=f"培训主题超过 {_SUBJECT_MAX_LEN} 字，培训通知放不下，请先缩短主题再生成材料",
        )
    names = [str(t.get("name") or "").strip() for t in record.trainees or []]
    names = [name for name in names if name]
    training_date = record.training_date
    assert training_date is not None and names  # is_registered 已保证
    date_text = training_date.isoformat()
    sick, maternity = await count_leave_by_department(session, record.department)
    # 只写日期：二级转训不登记起止时间，课时空
    time_slots = [{"date": date_text, "start": "", "end": ""}]
    departments = {name: record.department for name in names}

    notification = await render_training_document(
        session,
        "training_notification",
        lambda tb: generate_training_notification(
            TrainingNotificationInput(
                department=record.department,
                training_date=training_date,
                subject=batch.subject,
                time_slots=time_slots,
                trainer=record.trainer_name,
                training_method=LEVEL2_TRAINING_METHOD,
                assessment_method=assessment_method,
                trainee_names=names,
                trainee_group=LEVEL2_TRAINEE_GROUP,
                issuer_department=record.department,
                issue_date=training_date,
                sick_count=sick,
                maternity_count=maternity,
            ),
            template_bytes=tb,
        ),
    )
    sign_in = await render_training_document(
        session,
        "training_signin_sheet",
        lambda tb: generate_training_sign_in_sheet(
            TrainingSignInSheetInput(
                training_date=training_date,
                time_slots=time_slots,
                department=record.department,
                # training_subject 只作元数据、不参与渲染，超长截断即可
                training_subject=(batch.subject or "")[:128],
                topic=batch.subject,
                instructor=record.trainer_name,
                training_method=LEVEL2_TRAINING_METHOD,
                assessment_method=assessment_method,
                employee_names=names,
                employee_departments=departments,
                trainee_group=LEVEL2_TRAINEE_GROUP,
                sick_count=sick,
                maternity_count=maternity,
            ),
            template_bytes=tb,
        ),
    )
    evaluation = await render_training_document(
        session,
        "training_evaluation",
        lambda tb: generate_training_evaluation(
            TrainingEvaluationInput(
                subject=batch.subject,
                training_date=training_date,
                training_method=LEVEL2_TRAINING_METHOD,
                trainer=record.trainer_name,
                assessment_method=assessment_method,
                trainee_names=names,
                # 部门总人数=本次转训应到人数；病产假另列（与 SOP 全套材料同口径）
                expected_count=len(names),
                sick_leave=sick,
                maternity_leave=maternity,
                department=record.department,
                trainee_group=LEVEL2_TRAINEE_GROUP,
            ),
            template_bytes=tb,
        ),
    )
    return [
        ("培训通知.docx", notification.getvalue()),
        ("培训签到表.docx", sign_in.getvalue()),
        ("培训效果评估表.docx", evaluation.getvalue()),
    ]
