"""厂级二级转训材料：按部门生成 培训通知 + 培训签到表 + 培训效果评估表。

口径（12-04 用户拍板；12-10 用户改口径）：
- 先登记再生成——转训日期和参训名单都填了的部门才出材料，材料上的日期与名单以登记为准；
- 培训对象写「X部门全体员工」（跟一级材料的写法一致，见 level2_trainee_target）；
  按标签/单独点人选过人就写「X部门 标签、指定人员」（2026-12-22，与 SOP 二级同口径）；
- 主办/落款=转训部门，培训方式跟一级材料一样取年度计划明细（自学就写自学，不再写「转训」，
  见 resolve_training_method，台账同口径），授课人=转训人；没有起止时间，课时空；
- 考核方式沿用年度计划明细的考核方式（只取主方式）；病假/产假/事假人数按该部门培训名单的
  「员工状态」统计（training_attendees）、写进评估表统计区（培训对象给了全文，通知/签到表
  不再附病产假附注，与一级材料一致）；
- 考核材料按这场培训的考核方式加（12-10 用户：二级跟一级一样，问答要可选题目）：
  问答 → 问答实操记录表；笔试 → 试卷 + 参考答案（没题不出试卷）；其他 → 不出。
  题目按部门存（records/{id}/questions）：这个部门自己选过用自己的，没选过用批次（一级）那套；
- 效果评估表默认预填统计（12-04 用户：「名单人员默认全都到」+ 要优秀/合格人数）：全员实到、
  全员参加考核，优秀占 20%~60% 随机、其余合格、不合格恒 0——口径同 SOP 全套材料；
  调用方可传入改过的统计，或指定留空。

一级培训材料（12-08 用户：「一级培训的一套材料仿照二级直接一键生成」）：
- 同样是 培训通知 + 培训签到表 + 培训效果评估表，名单取批次的一级名单快照（授课人不在其中）；
- 培训对象写「发起部门、勾选部门全体员工，及其余部门负责人/培训师/安全员」（只列勾选的角色，
  三份材料同一句，见 factory_training.level1_trainee_target）；培训方式/考核方式/地点/课时取年度计划明细；
- 面授时段从 08:00 起按计划课时算（计划没写课时按 08:00—12:00，与培训通知页默认一致）。
- 考核材料按考核方式加（12-08 用户：复用 SOP 全套材料的做法，见 build_level1_assessment_documents）：
  问答 → 现场问答/实操记录表；笔试 → 试卷（学员卷）+ 单独一份参考答案；其他/没填 → 不出。
  考核方式默认取年度计划明细，批次上改过（这场实际怎么考）用改的。
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.employee_sync.variety_scope import mask_person_rows
from app.modules.hr.models import (
    AnnualTrainingPlanItem,
    FactoryTrainingBatch,
    FactoryTrainingDeptRecord,
)
from app.modules.hr.schemas import TrainingSignInSheetInput
from app.modules.hr.service.assessment_questions import (
    normalize_questions,
    to_record_rows,
    total_score,
    unscored_questions,
)
from app.modules.hr.service.evaluation_document_generator import (
    TrainingEvaluationInput,
    generate_training_evaluation,
)
from app.modules.hr.service.exam_paper_generator import (
    generate_exam_answer_key_docx,
    generate_exam_paper_docx,
)
from app.modules.hr.service.factory_training import (
    PlanItemCache,
    batch_trainees,
    clean_trainer_text,
    level1_trainee_target,
    load_plan_item,
    resolve_trainer_text,
    trainer_names_of,
)
from app.modules.hr.service.notification_document_generator import (
    TrainingNotificationInput,
    generate_training_notification,
)
from app.modules.hr.service.qa_auto_scores import (
    ensure_stored_score_rows,
    lock_score_row,
    narrowed_score_rows_for,
)
from app.modules.hr.service.qa_record_generator import generate_qa_record
from app.modules.hr.service.signin_document_generator import (
    generate_training_sign_in_sheet,
)
from app.modules.hr.service.training_attendees import (
    on_duty_trainees,
    query_scoped_leave_counts,
)
from app.modules.hr.service.training_template_store import render_training_document

LEVEL1_DEPARTMENT = "厂级"
# 年度计划里双模式（面授 + 自学）的两种写法
_DUAL_TRAINING_METHODS = ("面授+自学", "自学+面授")
# 一级培训面授时段：起点与默认课时同培训通知页的默认时段（计划只有日期，没有开始时间）
_FACE_START = "08:00"
_DEFAULT_FACE_HOURS = 4.0
_MAX_FACE_HOURS = 12.0

# 生成器的培训主题字段上限；批次主题列更宽（256），超长时给出明确提示而不是 500
_SUBJECT_MAX_LEN = 128
# 生成器考核方式字段上限（计划明细的列宽 64，实际值可能带「，自学时间：…」等备注）
_ASSESSMENT_MAX_LEN = 32


def is_registered(record: FactoryTrainingDeptRecord) -> bool:
    """二级转训是否已登记：转训日期和参训名单都填了才能出材料。"""
    return bool(record.training_date) and bool(record.trainees or [])


def default_evaluation_stats(expected: int) -> dict[str, int]:
    """评估表默认统计：名单人员全部实到并参加考核，优秀按 20%~60% 随机（至少 1 人），其余合格。"""
    excellent = (
        min(max(1, round(expected * random.uniform(0.2, 0.6))), expected) if expected > 0 else 0
    )
    return {
        "actual_count": expected,
        "exam_count": expected,
        "excellent_count": excellent,
        "qualified_count": expected - excellent,
    }


def evaluation_stats_kwargs(
    stats: dict[str, Any] | None, expected: int, on_personal_leave: int = 0,
) -> dict[str, Any]:
    """评估表统计 → TrainingEvaluationInput 字段；不预填（stats 为空）或名单为空时返回 {}。

    校验同 SOP 全套材料：不合格恒 0（优秀+合格=参加考核），实到≤应到、考核≤实到。
    病假/产假/事假的人不在本次名单里（另行统计），事假栏 = 名单上标了事假的人数
    （on_personal_leave）+ 应到 − 实到；参与率 = 实到/应到，合格率恒 100%。
    """
    if not stats or expected <= 0:
        return {}
    try:
        actual = int(stats.get("actual_count") or 0)
        exam = int(stats.get("exam_count") or 0)
        excellent = int(stats.get("excellent_count") or 0)
        qualified = int(stats.get("qualified_count") or 0)
    except (TypeError, ValueError) as e:
        raise AppException(status_code=422, message="评估表统计不是有效数字") from e
    if min(actual, exam, excellent, qualified) < 0:
        raise AppException(status_code=422, message="评估表统计不能为负数")
    if excellent + qualified != exam:
        raise AppException(
            status_code=422, message="优秀人数 + 合格人数 必须等于 参加考核人数（不合格恒为 0）"
        )
    if actual > expected:
        raise AppException(status_code=422, message=f"实到人数（{actual}）不能超过应到人数（{expected}）")
    if exam > actual:
        raise AppException(
            status_code=422, message=f"参加考核人数（{exam}）不能超过实到人数（{actual}）"
        )
    return {
        "actual_count": actual,
        "exam_count": exam,
        "excellent_count": excellent,
        "qualified_count": qualified,
        "unqualified_count": 0,
        "personal_leave": on_personal_leave + max(expected - actual, 0),
        "participation_rate": f"{round(actual / expected * 100)}%",
        "pass_rate": "100%" if exam else None,
    }


def clean_assessment_method(raw: str | None) -> str | None:
    """计划明细的考核方式只取主方式（第一个逗号/括号前的一段）；占位符「——」视为没填。"""
    text = (raw or "").strip()
    if not text.strip("—-"):
        return None
    for sep in ("，", ",", "（", "("):
        text = text.split(sep)[0].strip()
    return text[:_ASSESSMENT_MAX_LEN] or None


async def load_plan_assessment_method(
    session: AsyncSession, plan_item_id: str | None, plan_items: PlanItemCache | None = None,
) -> str | None:
    """批次关联的计划明细的考核方式；批次没关联计划明细或计划没填时为 None。"""
    plan_item = await load_plan_item(session, plan_item_id, plan_items)
    return clean_assessment_method(plan_item.assessment_method if plan_item else None)


async def resolve_assessment_method(
    session: AsyncSession, batch: FactoryTrainingBatch, plan_items: PlanItemCache | None = None,
) -> tuple[str | None, str]:
    """材料上写的考核方式及其来源：批次上改过用改的（空串=留空、不出考核材料），
    没改过跟随年度计划明细。年度计划明细的考核方式在页面上改不了，而这场培训实际
    怎么考以执行时为准，所以记在批次上。返回 (考核方式, 'batch' | 'plan')。"""
    if batch.assessment_method is not None:
        return batch.assessment_method or None, "batch"
    return (
        await load_plan_assessment_method(session, batch.plan_item_id, plan_items),
        "plan",
    )


async def resolve_training_method(
    session: AsyncSession, batch: FactoryTrainingBatch
) -> str | None:
    """材料上写的培训方式：取年度计划明细，与一级材料同一来源、同一写法（12-10 用户：
    二级转训的培训方式跟一级一样，自学就写自学，不再写「转训」）；批次没关联计划明细
    或计划没填时为 None（模板空值写「—」）。二级写台账用同一取值。"""
    plan_item = await load_plan_item(session, batch.plan_item_id)
    return clean_trainer_text(plan_item.training_method if plan_item else None)


def level2_trainee_target(record: FactoryTrainingDeptRecord) -> str:
    """二级材料的培训对象：默认「X部门全体员工」（12-10 用户：跟一级材料「…全体员工」同一写法，
    不再写「部门」转训参训人员（N人））；按标签/单独点人选过人就写「X部门 标签、指定人员」
    （2026-12-22：与 SOP 二级同口径，点选与标签可混合）。通知/签到表/评估表/考核材料同一句。"""
    groups = list(dict.fromkeys(
        str(t or "").strip()
        for t in record.classification_tags or []
        if str(t or "").strip()
    ))
    if isinstance(record.manual_personnel, list) and record.manual_personnel:
        groups.append("指定人员")
    if not groups:
        return f"{record.department}全体员工"
    return f"{record.department} {'、'.join(groups)}"


def batch_questions(batch: FactoryTrainingBatch) -> list[dict[str, Any]]:
    """这场培训的考核题目（统一形态）：一级材料的考核材料与考核矩阵共用。"""
    return normalize_questions(batch.assessment_questions)


def record_questions(
    record: FactoryTrainingDeptRecord, batch: FactoryTrainingBatch
) -> list[dict[str, Any]]:
    """一个部门二级转训用的考核题目：这个部门自己选过（含明确清空的空列表）用自己的，
    没选过（null）用批次（一级）那套——二级转训考的是同一场培训的内容，默认同一套题。"""
    if record.assessment_questions is not None:
        return normalize_questions(record.assessment_questions)
    return batch_questions(batch)


async def build_level2_documents(
    session: AsyncSession,
    batch: FactoryTrainingBatch,
    record: FactoryTrainingDeptRecord,
    assessment_method: str | None,
    training_method: str | None,
    evaluation_stats: dict[str, Any] | None = None,
    hr_scope: HrAccessContext | None = None,
) -> list[tuple[str, bytes]]:
    """一个部门的二级转训材料：返回 [(zip 内文件名, docx 字节)]，顺序为 通知/签到表/评估表/考核材料。

    调用方须先确认 is_registered(record)；模板走用户自维护的导出模板（自定义优先）。
    training_method：培训方式，取年度计划明细（resolve_training_method），与一级材料同一写法；
    evaluation_stats：评估表统计 {actual_count, exam_count, excellent_count, qualified_count}；
    缺省（None）按默认口径预填（全员实到），传 {} 表示统计区留空。
    hr_scope：请假人数统计带上这条授权（这个部门）里指定的人员，口径同名单取人。
    培训对象写「部门全体员工」或按标签/点选的群体词，与同套材料同一句（level2_trainee_target）。
    考核材料按这场培训的考核方式出（12-10 用户：二级跟一级一样，问答要可选题目，
    题目只能从一级培训生成的题库里选——批次那套 + 题库里按培训主题关联的题）：
    问答 → 问答实操记录表（题目这个部门自己选过用自己那套，没选过用批次那套）；
    笔试 → 试卷 + 参考答案（没题不出试卷）；其他 → 不出考核材料。
    """
    if len(batch.subject or "") > _SUBJECT_MAX_LEN:
        raise AppException(
            status_code=422,
            message=f"培训主题超过 {_SUBJECT_MAX_LEN} 字，培训通知放不下，请先缩短主题再生成材料",
        )
    # 生成时按当前员工状态把请假的人从名单里剔掉（与 SOP 二级同口径，2026-12-18）：
    # 保存后转病产假的人不进通知/签到名单，且正是按快照统计出的病产假人数，名单与缺席原因同一份归口
    visible = hr_scope.visible_employee_numbers if hr_scope else None
    if visible is not None and record.trainees and not mask_person_rows(record.trainees, visible):
        raise AppException(
            status_code=422,
            message="该场次名单上的人不在您的授权品种范围内，没有可生成材料的人员",
        )
    on_duty = await on_duty_trainees(
        session,
        [{
            "employee_number": str(t.get("employee_number") or "").strip(),
            "name": str(t.get("name") or "").strip(),
        } for t in mask_person_rows(record.trainees, visible)],
    )
    names = [str(p.get("name") or "").strip() for p in on_duty]
    names = [name for name in names if name]
    # 授课人 = 该部门全部二级培训师（多位用顿号连写）
    trainer = "、".join(trainer_names_of(record))[:64] or None
    training_date = record.training_date
    assert training_date is not None  # is_registered 已保证
    if not names:
        raise AppException(
            status_code=422,
            message="该场次名单上的人当前都不在岗（病假/产假/事假），没有可出席人员，无法生成材料",
        )
    # 评估表统计：None=默认全员实到；{}=留空；有值=按传入的（校验不合格恒 0）
    stats = (
        default_evaluation_stats(len(names)) if evaluation_stats is None else evaluation_stats
    )
    # 病假/产假/事假的人不在参训名单里，人数写进评估表「缺席原因」（2026-12-18 用户口径：
    # 按拉取的人员归口）——标签选人时按场次快照工号统计（保存后转病产假的人算缺席，
    # 保存时就请着假的本就不在快照里）；全量人员维持按部门统计
    leave = await query_scoped_leave_counts(
        session, record.department, hr_scope=hr_scope,
        scoped_numbers=(
            [str(t.get("employee_number") or "").strip() for t in record.trainees or []]
            if record.classification_tags or record.manual_personnel else None
        ),
    )
    stats_fields = evaluation_stats_kwargs(stats, len(names), on_personal_leave=leave.personal)
    date_text = training_date.isoformat()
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
                trainer=trainer,
                training_method=training_method,
                assessment_method=assessment_method,
                trainee_names=names,
                trainee_target=level2_trainee_target(record),
                issuer_department=record.department,
                sick_count=leave.sick,
                maternity_count=leave.maternity,
                training_purpose=batch.training_purpose,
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
                instructor=trainer,
                training_method=training_method,
                assessment_method=assessment_method,
                employee_names=names,
                employee_departments=departments,
                trainee_target=level2_trainee_target(record),
                sick_count=leave.sick,
                maternity_count=leave.maternity,
                training_purpose=batch.training_purpose,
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
                training_method=training_method,
                trainer=trainer,
                assessment_method=assessment_method,
                trainee_names=names,
                # 部门总人数=本次转训应到人数；病产假另列（与 SOP 全套材料同口径）
                expected_count=len(names),
                sick_leave=leave.sick,
                maternity_leave=leave.maternity,
                **stats_fields,
                department=record.department,
                trainee_target=level2_trainee_target(record),
                training_purpose=batch.training_purpose,
            ),
            template_bytes=tb,
        ),
    )
    documents = [
        ("培训通知.docx", notification.getvalue()),
        ("培训签到表.docx", sign_in.getvalue()),
        ("培训效果评估表.docx", evaluation.getvalue()),
    ]
    # 问答的得分情况用这场次上的定稿成绩（没有就现定稿并存回场次），与写台账同一份；
    # 题目/名单/满分设置变了重新定稿，没题目返回 None（纸面留空手写）。
    # 先锁住场次行、按库里的现值判：两人同时首次导出，后到的等先到的提交后沿用同一份
    score_rows = None
    if assessment_method == "问答":
        # 选题赋分闸门（12-17）：没赋分的题直接 422，不再默认 10 分
        missing = unscored_questions(record_questions(record, batch))
        if missing:
            raise HTTPException(422, f"题目「{missing[0]}」还没有分值：请先在选题弹窗给每道题赋分")
        if visible is not None:
            # 品种收窄（2026-12-21 用户「不可改动别人的信息」）：只给我的人出分，
            # 不锁行、不写回场次定稿块——别人的行保持原样
            rows = narrowed_score_rows_for(
                record.score_rows, record_questions(record, batch), names, training_date,
                full_score_names=[n for n in record.full_score_names or [] if n in names],
            )
            score_rows = {"rows": rows} if rows else None
        else:
            stored = await lock_score_row(
                session, FactoryTrainingDeptRecord.id == record.id, FactoryTrainingDeptRecord.score_rows,
            )
            score_rows = ensure_stored_score_rows(
                stored, record_questions(record, batch), names, training_date,
                full_score_names=record.full_score_names,
            )
            record.score_rows = score_rows
    documents += await build_assessment_documents(
        session,
        assessment_method=assessment_method,
        training_method=training_method,
        training_department=record.department,
        subject=batch.subject,
        training_date=training_date,
        questions=record_questions(record, batch),
        trainee_names=names,
        trainer=trainer,
        # 培训对象写「部门全体员工」，与同套的通知/签到表/评估表同一句
        trainee_target=level2_trainee_target(record),
        score_rows=score_rows,
        training_purpose=batch.training_purpose,
    )
    return documents


def face_to_face_range(duration_hours: float | None) -> tuple[str, str]:
    """一级培训的面授时段：计划写了课时就从 08:00 起按课时算；没写或不合理按 08:00—12:00。

    年度计划只有实施日期、没有开始时间，起点与默认课时都沿用培训通知页的默认时段。
    """
    hours = (
        duration_hours
        if duration_hours and 0 < duration_hours <= _MAX_FACE_HOURS
        else _DEFAULT_FACE_HOURS
    )
    end = (datetime.strptime(_FACE_START, "%H:%M") + timedelta(hours=hours)).strftime("%H:%M")
    return _FACE_START, end


def level1_time_fields(
    batch: FactoryTrainingBatch, plan_item: AnnualTrainingPlanItem | None
) -> tuple[dict[str, Any], str | None, str | None]:
    """一级培训材料的时间字段，按计划的培训方式写；返回 (时间字段, 面授开始, 面授结束)。

    面授：一个带起止时间的时段；双模式（面授+自学）：面授带时段、自学只写日期——计划里
    只有一个实施日期，两种方式都按它写；纯自学：只写日期不写时间（自学不记培训时间）。
    """
    training_date = batch.level1_date
    assert training_date is not None  # 调用方已校验一级培训日期
    method = (getattr(plan_item, "training_method", None) if plan_item else None) or ""
    start, end = face_to_face_range(
        getattr(plan_item, "duration_hours", None) if plan_item else None
    )
    if "面授" not in method:
        return {"time_slots": [{"date": training_date.isoformat(), "start": "", "end": ""}]}, None, None
    if method in _DUAL_TRAINING_METHODS:
        return (
            {
                "face_date": training_date,
                "face_to_face_time_start": start,
                "face_to_face_time_end": end,
                "self_study_date": training_date,
            },
            start,
            end,
        )
    return {"time_slots": [{"date": training_date.isoformat(), "start": start, "end": end}]}, start, end


async def build_level1_documents(
    session: AsyncSession,
    batch: FactoryTrainingBatch,
    evaluation_stats: dict[str, Any] | None = None,
    visible: frozenset[str] | None = None,
) -> list[tuple[str, bytes]]:
    """一级培训的一套材料：返回 [(zip 内文件名, docx 字节)]，顺序为 通知/签到表/评估表/考核材料。

    名单取批次的一级名单快照里的学员（授课人不进签到表，旧批次没打标记的也会剔除）。
    培训方式/地点/课时取年度计划明细，授课人取批次的培训师文本；考核方式见
    resolve_assessment_method，考核材料按它出（build_level1_assessment_documents）。
    须先填一级培训日期且一级名单非空。
    evaluation_stats 口径同二级材料：缺省按默认全员实到预填，传 {} 表示留空。
    品种限定下（2026-12-21 口径）名单按可见工号屏蔽，成绩只给我的人出、不写回批次定稿块。
    """
    if len(batch.subject or "") > _SUBJECT_MAX_LEN:
        raise AppException(
            status_code=422,
            message=f"培训主题超过 {_SUBJECT_MAX_LEN} 字，培训通知放不下，请先缩短主题再生成材料",
        )
    if not batch.level1_date:
        raise AppException(status_code=422, message="请先填写一级培训日期，再生成一级培训材料")
    level1_date = batch.level1_date
    rows = mask_person_rows(await batch_trainees(session, batch), visible)
    names = [str(row.get("name") or "").strip() for row in rows]
    names = [name for name in names if name]
    if not names:
        raise AppException(
            status_code=422,
            message=(
                "一级培训名单里没有您授权品种范围内的人员"
                if visible is not None else "一级培训名单是空的，请先刷新或手动补人"
            ),
        )
    stats = (
        default_evaluation_stats(len(names)) if evaluation_stats is None else evaluation_stats
    )
    stats_fields = evaluation_stats_kwargs(stats, len(names))
    trainer = clean_trainer_text(await resolve_trainer_text(session, batch))
    plan_item = await load_plan_item(session, batch.plan_item_id)
    training_method = clean_trainer_text(
        getattr(plan_item, "training_method", None) if plan_item else None
    )
    assessment_method, _ = await resolve_assessment_method(session, batch)
    location = ((plan_item.location or "")[:128] if plan_item else "") or None
    time_fields, face_start, face_end = level1_time_fields(batch, plan_item)
    departments = {str(row.get("name")): str(row.get("department") or "") for row in rows}
    # 培训对象三份材料同一句：发起部门、勾选部门全体员工，及其余部门带出的角色（只列勾选的）
    trainee_target = level1_trainee_target(
        [batch.initiator_department, *(batch.level1_all_departments or [])],
        batch.level1_include_roles,
    )

    notification = await render_training_document(
        session,
        "training_notification",
        lambda tb: generate_training_notification(
            TrainingNotificationInput(
                department=LEVEL1_DEPARTMENT,
                training_date=level1_date,
                subject=batch.subject,
                trainer=(trainer or "")[:64] or None,
                training_method=(training_method or "")[:32] or None,
                assessment_method=assessment_method,
                location=location,
                trainee_names=names,
                trainee_target=trainee_target,
                issuer_department=LEVEL1_DEPARTMENT,
                # 一级合成名单本身不含病假/产假
                sick_count=0,
                maternity_count=0,
                training_purpose=batch.training_purpose,
                **time_fields,
            ),
            template_bytes=tb,
        ),
    )
    sign_in = await render_training_document(
        session,
        "training_signin_sheet",
        lambda tb: generate_training_sign_in_sheet(
            TrainingSignInSheetInput(
                training_date=level1_date,
                department=LEVEL1_DEPARTMENT,
                training_subject=(batch.subject or "")[:128],
                topic=batch.subject,
                instructor=(trainer or "")[:64] or None,
                training_method=(training_method or "")[:32] or None,
                assessment_method=assessment_method,
                employee_names=names,
                employee_numbers=[str(row.get("employee_number") or "") for row in rows],
                employee_departments=departments,
                trainee_target=trainee_target,
                sick_count=0,
                maternity_count=0,
                training_purpose=batch.training_purpose,
                **time_fields,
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
                    training_date=batch.level1_date,
                    training_time_start=face_start,
                    training_time_end=face_end,
                    training_method=(training_method or "")[:32] or None,
                    trainer=(trainer or "")[:64] or None,
                    assessment_method=assessment_method,
                    trainee_names=names,
                    expected_count=len(names),
                    sick_leave=0,
                    maternity_leave=0,
                    **stats_fields,
                    department=LEVEL1_DEPARTMENT,
                    trainee_target=trainee_target,
                    training_purpose=batch.training_purpose,
                ),
                template_bytes=tb,
            ),
        )
    documents = [
        ("培训通知.docx", notification.getvalue()),
        ("培训签到表.docx", sign_in.getvalue()),
        ("培训效果评估表.docx", evaluation.getvalue()),
    ]
    documents += await build_level1_assessment_documents(
        session,
        batch,
        assessment_method=assessment_method,
        training_method=training_method,
        trainer=trainer,
        trainee_target=trainee_target,
        trainee_names=names,
        visible=visible,
    )
    return documents


async def build_level1_assessment_documents(
    session: AsyncSession,
    batch: FactoryTrainingBatch,
    *,
    assessment_method: str | None,
    training_method: str | None,
    trainer: str | None,
    trainee_target: str,
    trainee_names: list[str],
    visible: frozenset[str] | None = None,
) -> list[tuple[str, bytes]]:
    """一级培训的考核材料，按考核方式出（口径同 SOP 全套材料）；不出的情况返回空列表。

    问答的得分情况用批次上的定稿成绩（没有就现定稿并存回批次），与写台账同一份；
    「满分设置」选中的人恒满分（12-16 用户），名单存批次上。
    品种限定下（2026-12-21 口径）：只给我的人出分，不锁行、不写回批次定稿块。
    """
    score_rows = None
    if assessment_method == "问答":
        # 选题赋分闸门（12-17）：没赋分的题直接 422，不再默认 10 分
        missing = unscored_questions(batch_questions(batch))
        if missing:
            raise HTTPException(422, f"题目「{missing[0]}」还没有分值：请先在选题弹窗给每道题赋分")
        if visible is not None:
            rows = narrowed_score_rows_for(
                batch.level1_score_rows, batch_questions(batch), trainee_names,
                batch.level1_date,
                full_score_names=[
                    n for n in batch.level1_full_score_names or [] if n in trainee_names
                ],
            )
            score_rows = {"rows": rows} if rows else None
        else:
            # 定稿成绩存批次上：题目/名单/满分设置没变就一直沿用（重导不变），变了重新定稿；
            # 没题目时 ensure_stored_score_rows 返回 None，纸面留空手写。
            # 先锁住批次行、按库里的现值判：两人同时首次导出，后到的等先到的提交后沿用同一份
            stored = await lock_score_row(
                session, FactoryTrainingBatch.id == batch.id, FactoryTrainingBatch.level1_score_rows,
            )
            score_rows = ensure_stored_score_rows(
                stored, batch_questions(batch), trainee_names, batch.level1_date,
                full_score_names=batch.level1_full_score_names,
            )
            batch.level1_score_rows = score_rows
    return await build_assessment_documents(
        session,
        assessment_method=assessment_method,
        training_method=training_method,
        training_department=LEVEL1_DEPARTMENT,
        subject=batch.subject,
        training_date=batch.level1_date,
        questions=batch_questions(batch),
        trainee_names=trainee_names,
        trainer=trainer,
        trainee_target=trainee_target,
        score_rows=score_rows,
        training_purpose=batch.training_purpose,
    )


async def build_assessment_documents(
    session: AsyncSession,
    *,
    assessment_method: str | None,
    training_method: str | None,
    training_department: str,
    subject: str,
    training_date: date | None,
    questions: list[dict[str, Any]],
    trainee_names: list[str],
    trainer: str | None,
    trainee_target: str | None = None,
    score_rows: dict[str, Any] | None = None,
    training_purpose: str | None = None,
) -> list[tuple[str, bytes]]:
    """一级/二级通用的考核材料，按考核方式出（口径同 SOP 全套材料）；不出的情况返回空列表。

    问答和笔试在纸面上的用法不一样，所以出的东西也不同：
    - 问答：一份现场问答/实操记录表——考题印在上面，得分情况按考核矩阵随机赋分的口径
      生成（12-10 用户拍板），传定稿 score_rows 渲染同一份（12-15 用户：重导、写台账都要
      同一批分数；厂级一级/二级两个调用方都传）；
      受训人一人一行；没有题目时考题区留空白行手写、得分跟着留空；
    - 笔试：试卷是学员卷，人手一份，不能带答案；参考答案单独一份给阅卷的人。
      没有题目时不出试卷（没法印空白卷），页面上会提示先设置题目；
    - 其他考核方式、或计划没填也没在批次上改：不出考核材料。
    培训对象写 trainee_target 全文（一级的统一句、二级的「部门全体员工」）。
    """
    if assessment_method not in ("问答", "笔试"):
        return []
    if assessment_method == "问答":
        stored = (score_rows or {}).get("rows") or []
        record = await render_training_document(
            session,
            "qa_record",
            lambda tb: generate_qa_record(
                training_content=subject,
                training_date=training_date,
                training_method=(training_method or "")[:32],
                training_department=training_department,
                questions=to_record_rows(questions),
                trainee_names=trainee_names,
                scores=stored or None,
                auto_fill_scores=not stored,
                trainer_name=(trainer or "")[:64],
                trainee_target=trainee_target,
                training_purpose=training_purpose or "",
                template_bytes=tb,
            ),
        )
        return [("问答实操记录表.docx", record.getvalue())]
    if not questions:
        return []
    paper = await render_training_document(
        session,
        "exam_paper",
        lambda tb: generate_exam_paper_docx(
            subject=subject,
            department=training_department,
            training_date=training_date,
            training_method=(training_method or "")[:32],
            questions=questions,
            full_score=total_score(questions),
            template_bytes=tb,
        ),
    )
    # 参考答案和学员卷用同一份试卷模板（页眉、纸张一致），只留标题
    answer_key = await render_training_document(
        session,
        "exam_paper",
        lambda tb: generate_exam_answer_key_docx(
            subject=subject, questions=questions, template_bytes=tb,
        ),
    )
    return [
        ("培训试卷.docx", paper.getvalue()),
        ("试卷参考答案.docx", answer_key.getvalue()),
    ]
