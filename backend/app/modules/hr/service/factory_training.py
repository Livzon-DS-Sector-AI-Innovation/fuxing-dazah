"""厂级培训两级化领域逻辑：一级名单合成、批次与二级转训记录、覆盖核查。

一级培训 = 发起部门在职全员 + HR 勾选的「全员参加一级」部门在职全员
+ 全部一级培训师/部门负责人/安全员（部门培训人员配置表，培训师兜底内训师台账
is_level1），按工号去重——一人身兼数职只保留一条，roles/reasons 合并。
二级培训 = 未全员参加一级的部门由其参加一级培训的角色人转训，参训人员从培训
人员名单直接勾选，服务端按工号去重并剔除已在一级名单的人，确保全厂
一人有且仅一条参训记录。

两类人不当学员：
- 授课人（年度计划「培训师」列里的名单员工）是来讲课的，一级、二级名单都不进，
  覆盖核查也不算漏训；
- 二级培训师默认 = 该部门参加一级培训的角色人，二级名单同样不带出他们。

名单口径与培训通知一致：只认体现部门、剔除离职/待审批，且名单上的「员工状态」须为在岗
（病假/产假/事假等非在岗的人不出席，见 training_attendees），「未分类」不是体现部门、不参与。
"""
from __future__ import annotations

import logging
import re
import zipfile
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime
from io import BytesIO
from typing import Any

from fastapi import HTTPException
from sqlalchemy import ColumnElement, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.core.exceptions import AppException, ForbiddenException, NotFoundException
from app.modules.hr.deps import HrAccessContext
from app.modules.hr.employee_sync.variety_scope import (
    mask_person_rows,
    preserve_invisible_rows,
)
from app.modules.hr.models import (
    AnnualTrainingPlanItem,
    DeptTrainingPersonnel,
    FactoryTrainingBatch,
    FactoryTrainingDeptRecord,
    HrTrainer,
    TrainingLedger,
    TrainingRosterProfile,
)
from app.modules.hr.schemas.factory_training import (
    BatchMaterialsBody,
    BatchQuestionsBody,
    DeptSessionRow,
    DeptSessionsSyncBody,
    EvaluationStatsBody,
    FactoryBatchCreateBody,
    FactoryBatchUpdateBody,
    FactoryRecordUpdateBody,
    FullScoreNamesBody,
    Level1ExclusionsBody,
    Level1ExtrasBody,
    Level1RosterPreviewBody,
    RecordMaterialsBody,
    RecordQuestionsBody,
)
from app.modules.hr.service.assessment_questions import (
    format_score,
    normalize_question,
    normalize_questions,
    question_text,
)
from app.modules.hr.service.classification_people import personnel_by_classifications
from app.modules.hr.service.qa_auto_scores import (
    ensure_stored_score_rows,
    lock_score_row,
    narrowed_score_rows_for,
)
from app.modules.hr.service.training_attendees import (
    attendee_conditions,
    on_duty_trainees,
)
from app.modules.hr.service.training_department_order import (
    sort_by_training_department,
    sort_training_departments,
)
from app.modules.hr.service.training_ledgers import existing_ledger_numbers
from app.modules.hr.service.training_time_text import (
    TrainingTimeValueError,
    clean_time_of_day,
    normalize_self_study_dates,
    validate_time_pair,
)
from app.modules.hr.session_claims import (
    claim_new_session,
    record_claim_visible,
    records_claim_visible,
)

logger = logging.getLogger(__name__)

ROLE_HEAD = "部门负责人"
ROLE_SAFETY = "安全员"
ROLE_TRAINER = "一级培训师"
# 参加一级培训后回部门转训的角色；二级培训师默认值按这个顺序排
CASCADE_ROLE_ORDER = (ROLE_TRAINER, ROLE_HEAD, ROLE_SAFETY)
# 授课人在一级名单快照里的标记：不是学员，出材料/展示名单时剔除
ROLE_LECTURER = "授课人"

# HrTrainer.is_level1 的历史存量取值兼容（与 sop_training 归一化口径一致）
_LEVEL1_TRAINER_VALUES = ["一级培训师", "是", "1", "true", "True"]
# 年度计划「培训师」列的分隔符：人名之间常用顿号/逗号/斜杠/空格
_TRAINER_SEPARATORS = re.compile(r"[、，,；;／/\s]+")


def split_role_names(raw: str | None) -> list[str]:
    """角色列（可能逗号/顿号分隔多人）拆成有序去重的姓名列表。"""
    if not raw:
        return []
    names: list[str] = []
    for part in raw.replace("，", ",").replace("、", ",").replace("；", ";").replace(";", ",").split(","):
        name = part.strip()
        if name and name not in names:
            names.append(name)
    return names


def split_trainer_names(raw: str | None) -> list[str]:
    """年度计划「培训师」列拆成有序去重的词（人名之间用顿号/逗号/斜杠/空格分隔）。

    这一列也常写「外部机构」「视频教学」这类非人名的描述，这里原样当词返回，
    是不是名单里的员工交给 resolve_lecturers 判断；纯横杠的占位符不算。
    """
    if not raw:
        return []
    tokens: list[str] = []
    for part in _TRAINER_SEPARATORS.split(raw):
        token = part.strip()
        if token and token.strip("-—－") and token not in tokens:
            tokens.append(token)
    return tokens


def clean_trainer_text(raw: str | None) -> str | None:
    """培训师文本规整：压掉多余空白；没填或只写了横杠当没填。材料上的「授课人」用它。"""
    if not raw:
        return None
    text = re.sub(r"\s+", " ", raw).strip()
    return text if text.strip("-—－") else None


# 材料上「培训对象」里角色的叫法与出场顺序：只写勾选的角色，按这个顺序排
TRAINEE_TARGET_ROLE_LABELS: tuple[tuple[str, str], ...] = (
    (ROLE_HEAD, "负责人"),
    (ROLE_TRAINER, "培训师"),
    (ROLE_SAFETY, "安全员"),
)


def level1_trainee_target(
    all_departments: Sequence[str | None], include_roles: list[str] | None
) -> str:
    """一级培训材料上的「培训对象」（12-08 用户定）：
    「发起部门、勾选部门…全体员工，及其余部门负责人/培训师/安全员」。

    all_departments：全员参加一级的部门，发起部门在首位，按顺序去重（空值跳过）；
    include_roles：带出的角色分类（None = 全部三类），只写勾选的——只勾了培训师就写
    「及其余部门培训师」，一类都没勾时不写「及其余部门…」。一个部门都没有时返回空串。
    培训通知页的页面预览是同一写法（TrainingNotificationClient.factoryTraineeText），改这里要同步改。
    """
    departments: list[str] = []
    for department in all_departments or []:
        name = (department or "").strip()
        if name and name not in departments:
            departments.append(name)
    if not departments:
        return ""
    included = (
        set(include_roles)
        if include_roles is not None
        else {ROLE_HEAD, ROLE_SAFETY, ROLE_TRAINER}
    )
    roles = [label for role, label in TRAINEE_TARGET_ROLE_LABELS if role in included]
    target = f"{'、'.join(departments)}全体员工"
    if roles:
        target += f"，及其余部门{'/'.join(roles)}"
    return target


async def resolve_lecturers(
    session: AsyncSession, trainer_text: str | None
) -> tuple[list[dict[str, str]], list[str]]:
    """培训师文本 → 名单里的员工（这场培训的授课人）。

    每个词按姓名在在职名单里找：唯一命中就是授课人；同名多条时判断不了是哪一位，
    不剔除并给出提示（宁可在签到表上多一个人，也不把同名同事漏掉培训）；
    找不到的词是「外部机构」这类非名单人员，不算授课人。
    返回 ([{employee_number,name}], warnings)。
    """
    tokens = split_trainer_names(trainer_text)
    if not tokens:
        return [], []
    profiles = await load_active_profiles(session)
    lecturers: dict[str, dict[str, str]] = {}
    warnings: list[str] = []
    for token in tokens:
        matched = [p for p in profiles if p.name == token]
        if len(matched) == 1:
            lecturers[matched[0].employee_number] = {
                "employee_number": matched[0].employee_number,
                "name": matched[0].name,
            }
        elif len(matched) > 1:
            warnings.append(
                f"培训师「{token}」在培训名单中有 {len(matched)} 条同名档案，"
                f"判断不了是哪一位，没有从名单中剔除，请核对签到表"
            )
    return list(lecturers.values()), warnings


async def load_plan_item(
    session: AsyncSession, plan_item_id: str | None, plan_items: PlanItemCache | None = None,
) -> AnnualTrainingPlanItem | None:
    """批次关联的年度计划明细；没关联时为 None。

    不筛 is_deleted：批量编辑计划会软删旧明细并新建（新 UUID），已开批次
    引用的旧行虽被软删仍要可读——批次保持开班时点的计划值（培训师/方式等）。
    plan_items 传了缓存就从缓存取（列表页一次查好，N 个批次共用），没传照旧单查。
    """
    if plan_items is not None:
        return await plan_items.get(plan_item_id)
    if not plan_item_id:
        return None
    return (
        await session.execute(
            select(AnnualTrainingPlanItem).where(
                AnnualTrainingPlanItem.id == plan_item_id,
            )
        )
    ).scalar_one_or_none()


class PlanItemCache:
    """年度计划明细的请求内缓存：列表页一个批次的响应要读关联明细四次（考核方式两处、
    授课人回落、快照），N 个批次就是 4N 次查询。一次 IN 查询装进来，其余调用方不建缓存、照旧单查。

    缓存里「没有这个 ID」和「查过、确实没有」要分开：后者记成 None，不再反复查。
    """

    def __init__(self, session: AsyncSession, items: Sequence[AnnualTrainingPlanItem] = ()):
        self._session = session
        self._items: dict[str, AnnualTrainingPlanItem | None] = {
            str(item.id): item for item in items
        }

    @classmethod
    async def load(
        cls, session: AsyncSession, plan_item_ids: Iterable[str | None],
    ) -> PlanItemCache:
        """按一批批次关联的明细 ID 一次 IN 查询建缓存（不筛 is_deleted，口径同 load_plan_item）。"""
        wanted = [i for i in dict.fromkeys(plan_item_ids or []) if i]
        if not wanted:
            return cls(session)
        rows = (await session.execute(
            select(AnnualTrainingPlanItem).where(AnnualTrainingPlanItem.id.in_(wanted))
        )).scalars().all()
        cache = cls(session, rows)
        for plan_item_id in wanted:
            cache._items.setdefault(plan_item_id, None)
        return cache

    async def get(self, plan_item_id: str | None) -> AnnualTrainingPlanItem | None:
        """取明细：缓存里有（含查过确实没有的）直接回，没有才查一次并记下。"""
        if not plan_item_id:
            return None
        if plan_item_id not in self._items:
            self._items[plan_item_id] = await load_plan_item(self._session, plan_item_id)
        return self._items[plan_item_id]


async def resolve_trainer_text(
    session: AsyncSession, batch: FactoryTrainingBatch, plan_items: PlanItemCache | None = None,
) -> str | None:
    """批次的培训师文本：发起执行时填过就用它（填空串=明确没有授课人）；
    旧批次没有这一列，回落到年度计划明细的「培训师」列。"""
    if batch.trainer_text is not None:
        return clean_trainer_text(batch.trainer_text)
    plan_item = await load_plan_item(session, batch.plan_item_id, plan_items)
    return clean_trainer_text(plan_item.position_and_count if plan_item else None)


async def batch_lecturers(
    session: AsyncSession, batch: FactoryTrainingBatch, plan_items: PlanItemCache | None = None,
) -> list[dict[str, str]]:
    """批次的授课人名单：合成快照时记在 level1_meta 里；没记过的旧批次按培训师文本现算（不落库）。

    plan_items：列表页一次查好的年度计划明细缓存（旧批次授课人要回落到计划明细，见 resolve_trainer_text）。
    """
    meta = batch.level1_meta or {}
    if "lecturers" in meta:
        return normalize_trainers(meta.get("lecturers"))
    lecturers, _ = await resolve_lecturers(
        session, await resolve_trainer_text(session, batch, plan_items),
    )
    return lecturers


async def load_role_config(session: AsyncSession) -> dict[str, dict[str, list[str]]]:
    """部门培训人员配置 → {体现部门: {角色: [姓名]}}，同部门多品种行合并去重。"""
    rows = (
        await session.execute(
            select(DeptTrainingPersonnel).where(DeptTrainingPersonnel.is_deleted == False)  # noqa: E712
        )
    ).scalars().all()
    config: dict[str, dict[str, list[str]]] = {}
    for row in rows:
        dept_roles = config.setdefault(row.display_department, {})
        for role, value in (
            (ROLE_HEAD, row.department_head),
            (ROLE_SAFETY, row.safety_officer),
            (ROLE_TRAINER, row.level1_trainer),
        ):
            for name in split_role_names(value):
                bucket = dept_roles.setdefault(role, [])
                if name not in bucket:
                    bucket.append(name)
    return config


async def load_training_admins(session: AsyncSession) -> dict[str, list[str]]:
    """部门培训人员配置 → {体现部门: [培训管理员姓名]}，同部门多品种行合并去重。"""
    rows = (
        await session.execute(
            select(DeptTrainingPersonnel).where(DeptTrainingPersonnel.is_deleted == False)  # noqa: E712
        )
    ).scalars().all()
    admins: dict[str, list[str]] = {}
    for row in rows:
        bucket = admins.setdefault(row.display_department, [])
        for name in split_role_names(row.training_admin):
            if name not in bucket:
                bucket.append(name)
    return admins


async def _fallback_trainers(session: AsyncSession) -> dict[str, list[str]]:
    """内训师台账 is_level1 兜底：配置表没给某部门一级培训师时用（与 SOP 查找链同口径）。"""
    rows = (
        await session.execute(
            select(HrTrainer).where(
                HrTrainer.is_deleted == False,  # noqa: E712
                HrTrainer.is_level1.in_(_LEVEL1_TRAINER_VALUES),
            ).order_by(HrTrainer.created_at.asc())
        )
    ).scalars().all()
    by_dept: dict[str, list[str]] = {}
    for row in rows:
        if not row.department or not row.name:
            continue
        bucket = by_dept.setdefault(row.department, [])
        if row.name not in bucket:
            bucket.append(row.name)
    return by_dept


async def load_active_profiles(session: AsyncSession) -> list[TrainingRosterProfile]:
    """能出席培训的名单档案：只认体现部门（排除空/未分类），非离职/待审批且员工状态在岗
    （口径见 training_attendees；病假/产假/事假等非在岗的人不入名单）。"""
    rows = (
        await session.execute(
            select(TrainingRosterProfile).where(
                TrainingRosterProfile.is_deleted == False,  # noqa: E712
                *attendee_conditions(),
                TrainingRosterProfile.department.isnot(None),
                TrainingRosterProfile.department != "",
                TrainingRosterProfile.department != "未分类",
            )
        )
    ).scalars().all()
    return list(rows)


def _resolve_person(
    name: str,
    department: str,
    role: str,
    by_name: dict[str, list[TrainingRosterProfile]],
) -> tuple[TrainingRosterProfile | None, str | None]:
    """角色姓名 → 名单档案。优先限定该部门；歧义/查不到时返回警告不自动带入。"""
    candidates = by_name.get(name, [])
    same_dept = [p for p in candidates if p.department == department]
    pool = same_dept or candidates
    if len(pool) == 1:
        if same_dept:
            return pool[0], None
        return pool[0], (
            f"{role}「{name}」（{department}）在本部门名单中无档案，"
            f"按体现部门「{pool[0].department}」带入"
        )
    if len(pool) > 1:
        scope = f"部门「{department}」" if same_dept else "全厂"
        return None, (
            f"{role}「{name}」（{department}）在{scope}存在 {len(pool)} 条同名档案，"
            f"未自动带入，请在名单中手动补充"
        )
    return None, f"{role}「{name}」（{department}）在培训名单中没有在职档案"


async def compute_level1_roster(
    session: AsyncSession,
    *,
    initiator_department: str,
    level1_all_departments: list[str],
    include_roles: list[str] | None = None,
    lecturer_numbers: set[str] | None = None,
) -> dict[str, Any]:
    """合成一级培训名单（不落库），同时给出部门两级归属与建议勾选部门。

    include_roles：要带出的角色分类（ROLE_HEAD/ROLE_SAFETY/ROLE_TRAINER 子集），
    None = 全部三类。它决定哪些角色人进一级名单，也就决定了哪些部门能开展二级——
    参加一级培训的角色人就是该部门的二级培训师。
    lecturer_numbers：授课人的工号——讲课的人不是学员，留在名单里打「授课人」标记
    （出材料、展示名单时按标记剔除，见 batch_trainees）。

    返回 {
      rows: [{employee_number,name,department,roles,reasons}]（按部门+工号排序、已去重，
             含打了「授课人」标记的授课人）,
      dept_plan: {部门: {mode: level1_all|level2|none, trainers: [已解析姓名], member_count}},
      warnings: [角色解析/数据问题提示],
      suggested_departments: [没有角色人参加一级、开展不了二级转训的部门]（前端预勾建议）,
      level1_full_departments: [全员参加一级的部门]（发起部门在首位，已去重）
    }
    这是按规则合成的名单；手动移出/补充后的最终名单见 apply_manual_adjustments。
    """
    profiles = await load_active_profiles(session)
    by_name: dict[str, list[TrainingRosterProfile]] = {}
    for p in profiles:
        by_name.setdefault(p.name, []).append(p)

    role_config = await load_role_config(session)
    fallback = await _fallback_trainers(session)

    warnings: list[str] = []
    rows: dict[str, dict[str, Any]] = {}

    def add(profile: TrainingRosterProfile, role: str | None, reason: str) -> None:
        row = rows.setdefault(
            profile.employee_number,
            {
                "employee_number": profile.employee_number,
                "name": profile.name,
                "department": profile.department,
                "roles": [],
                "reasons": [],
            },
        )
        if role and role not in row["roles"]:
            row["roles"].append(role)
        if reason and reason not in row["reasons"]:
            row["reasons"].append(reason)

    # 1) 发起部门全员 + 2) 勾选「全员参加一级」的部门全员
    level1_all: list[str] = []
    for dept in [initiator_department, *level1_all_departments]:
        if not dept or dept in level1_all:
            continue
        level1_all.append(dept)
        members = [p for p in profiles if p.department == dept]
        reason = (
            "发起部门全员" if dept == initiator_department else "勾选部门全员"
        )
        for p in members:
            add(p, None, reason)
        if not members:
            # 发起部门同样点名：选了名单里没有的部门名时，发起部门全员会静默落空
            kind = "发起部门" if dept == initiator_department else "勾选部门"
            warnings.append(f"{kind}「{dept}」在培训名单中没有在职人员（部门名是否与名单一致？）")

    # 3) 角色人（跨部门带人：负责人/安全员/培训师按配置部门解析）；
    #    分类可勾选（include_roles），未勾的分类不带入名单
    included = set(include_roles) if include_roles is not None else {ROLE_HEAD, ROLE_SAFETY, ROLE_TRAINER}
    for dept in sorted(set(role_config) | set(fallback)):
        dept_roles = role_config.get(dept, {})
        trainers = list(dept_roles.get(ROLE_TRAINER, [])) or list(fallback.get(dept, []))
        role_specs = [
            (ROLE_TRAINER, trainers if ROLE_TRAINER in included else []),
            (ROLE_HEAD, dept_roles.get(ROLE_HEAD, []) if ROLE_HEAD in included else []),
            (ROLE_SAFETY, dept_roles.get(ROLE_SAFETY, []) if ROLE_SAFETY in included else []),
        ]
        for role, names in role_specs:
            for name in names:
                profile, warning = _resolve_person(name, dept, role, by_name)
                if warning:
                    warnings.append(warning)
                if profile:
                    add(profile, role, f"{role}（{dept}）")

    # 4) 授课人：讲课的人不是学员，不出现在签到表上。留在名单里打「授课人」标记——
    #    出材料、展示名单时按标记剔除；二级名单不带出他，覆盖核查不算漏训；
    #    他同时是本部门角色人时，照常算该部门的二级培训师
    by_number = {p.employee_number: p for p in profiles}
    for number in lecturer_numbers or ():
        profile = by_number.get(number)
        if profile:
            add(profile, ROLE_LECTURER, ROLE_LECTURER)

    # 部门两级归属按这份规则名单算（部门按培训系统的部门顺序，同一部门内按工号）
    ordered_rows = sort_by_training_department(
        sorted(rows.values(), key=lambda r: r["employee_number"]),
        key=lambda r: r["department"],
    )
    dept_plan = build_dept_plan(profiles, ordered_rows, level1_all)
    suggested = [dept for dept, plan in dept_plan.items() if plan["mode"] == "none"]
    return {
        "rows": ordered_rows,
        "dept_plan": dept_plan,
        "warnings": warnings,
        "suggested_departments": suggested,
        # 全员参加一级的部门（发起部门在首位，已去重）：手动移出后重算部门归属要用
        "level1_full_departments": level1_all,
    }


def build_dept_plan(
    profiles: Sequence[TrainingRosterProfile],
    roster_rows: list[dict[str, Any]],
    level1_full_departments: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """部门两级归属：全员进一级 / 走二级转训 / 两者皆非（覆盖核查会点名）。

    能不能开展二级，看这个部门有没有角色人进了一级名单——那个人就是二级培训师。
    按传进来的名单算：手动移出角色人后，他所在的部门可能就开展不了二级了。
    """
    dept_plan: dict[str, dict[str, Any]] = {}
    for dept in sort_training_departments({p.department for p in profiles}):
        members = [p for p in profiles if p.department == dept]
        cascade = cascade_trainers_for(roster_rows, dept)
        if dept in level1_full_departments:
            mode = "level1_all"
        elif cascade:
            mode = "level2"
        else:
            mode = "none"
        dept_plan[dept] = {
            "mode": mode,
            "trainers": [t["name"] for t in cascade],
            "member_count": len(members),
        }
    return dept_plan


async def apply_manual_adjustments(
    session: AsyncSession,
    roster_result: dict[str, Any],
    *,
    exclusions: list[dict[str, Any]] | None = None,
    extras: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """规则名单经手动调整后的最终名单（不落库）：并入手动补充、剔除手动移出，
    部门两级归属按调整后的名单重算。

    批次快照和通知页预览都走这里，两边口径才一致：手动补的人不在规则名单内，重算时
    不带上会从通知名单里悄悄消失；被移出的人不在一级名单里，也不再是所在部门的
    二级培训师——那个部门可能就开展不了二级了。同一个人既补又移时按移出算
    （两个接口各自保证互斥，这里只是兜底）。
    """
    if not exclusions and not extras:
        return roster_result
    profiles = await load_active_profiles(session)
    rows, extra_warnings = apply_extras(
        roster_result["rows"], extras or [], {p.employee_number: p for p in profiles}
    )
    rows = apply_exclusions(rows, exclusions)
    dept_plan = build_dept_plan(profiles, rows, roster_result.get("level1_full_departments") or [])
    return {
        **roster_result,
        "rows": rows,
        "dept_plan": dept_plan,
        "suggested_departments": [d for d, p in dept_plan.items() if p["mode"] == "none"],
        "warnings": [*roster_result["warnings"], *extra_warnings],
    }


def apply_exclusions(
    roster_rows: list[dict[str, Any]],
    exclusions: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """把手动移出的人从名单里剔除（按工号）。

    名单里本来就没有的工号不算错：人已经不在规则名单里（离职、角色配置变了），
    移出记录留着也无妨——哪天规则又把他带回来，仍然移出。
    """
    numbers = exclusion_numbers(exclusions)
    if not numbers:
        return list(roster_rows)
    return [
        row for row in roster_rows
        if str(row.get("employee_number") or "").strip() not in numbers
    ]


def exclusion_numbers(exclusions: list[dict[str, Any]] | None) -> set[str]:
    """移出名单里的工号集合（去空）。"""
    return {
        str(item.get("employee_number") or "").strip() for item in exclusions or []
    } - {""}


def normalize_exclusions(items: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """手动移出名单规整：按工号去重、去空；姓名/部门/身份/缘由留着给「已移出」列表展示。

    was_extra 标记「这个人原本是手动补进来的」：规则名单里没有他，恢复时得把他补回手动补充，
    否则点了恢复名单里也不会有他。标记由保存移出名单的接口按当时的手动补充名单判定。
    """
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items or []:
        number = str(item.get("employee_number") or "").strip()
        if not number or number in seen:
            continue
        seen.add(number)
        result.append({
            "employee_number": number,
            "name": str(item.get("name") or "").strip(),
            "department": str(item.get("department") or "").strip(),
            "roles": [str(r) for r in item.get("roles") or []],
            "reasons": [str(r) for r in item.get("reasons") or []],
            "was_extra": bool(item.get("was_extra")),
        })
    return result


def _number_of(item: dict[str, Any]) -> str:
    return str(item.get("employee_number") or "").strip()


def apply_exclusions_to_batch(
    batch: FactoryTrainingBatch, exclusions: list[dict[str, Any]]
) -> None:
    """把一份全量移出名单记到批次上，并同步手动补充名单（两个名单互斥）。

    - 刚移出的人还在手动补充里的，从补充名单拿掉，记上 was_extra；
    - 之前移出、这次不在名单里的 = 恢复：原来是手动补的补回手动补充，规则带得回来的等重算。
    """
    incoming = {_number_of(x): x for x in exclusions}
    previous = {_number_of(x): x for x in batch.level1_exclusions or []}
    extras = batch.level1_extras or []
    for number, item in incoming.items():
        was_extra = (
            any(_number_of(e) == number for e in extras)
            or (number in previous and bool(previous[number].get("was_extra")))
        )
        item["was_extra"] = was_extra

    kept_extras = [e for e in extras if _number_of(e) not in incoming]
    kept_numbers = {_number_of(e) for e in kept_extras}
    restored = [
        {"employee_number": number, "name": str(item.get("name") or "")}
        for number, item in previous.items()
        if item.get("was_extra") and number not in incoming and number not in kept_numbers
    ]
    batch.level1_extras = kept_extras + restored
    batch.level1_exclusions = exclusions


def effective_level1_numbers(batch: FactoryTrainingBatch) -> set[str]:
    """一级名单快照里的全部工号（学员 + 授课人，已含手动补充）。

    这个集合表示「已经和一级培训打过交道、不能再当二级学员」的人；
    当学员用的是 batch_trainees。
    """
    numbers: set[str] = set()
    for row in batch.level1_roster or []:
        number = str(row.get("employee_number") or "").strip()
        if number:
            numbers.add(number)
    return numbers


def is_lecturer_row(row: dict[str, Any]) -> bool:
    """名单里的一行是不是打了「授课人」标记的授课人。"""
    return ROLE_LECTURER in (row.get("roles") or [])


async def batch_trainees(
    session: AsyncSession, batch: FactoryTrainingBatch, plan_items: PlanItemCache | None = None,
) -> list[dict[str, Any]]:
    """一级名单里的学员（授课人除外）：签到表、通知、评估表和页面名单都用它。

    新快照的授课人带「授课人」标记；加这一列之前发起的旧批次没有标记，
    按培训师文本现算后剔除（见 batch_lecturers）。
    """
    excluded = {
        item["employee_number"] for item in await batch_lecturers(session, batch, plan_items)
    }
    return [
        row
        for row in batch.level1_roster or []
        if not is_lecturer_row(row)
        and str(row.get("employee_number") or "") not in excluded
    ]


async def non_trainee_numbers(session: AsyncSession, batch: FactoryTrainingBatch) -> set[str]:
    """不当二级学员带出的人 = 一级名单 ∪ 授课人（一人只当一次学员，讲课的人根本不当学员）。"""
    numbers = effective_level1_numbers(batch)
    numbers.update(item["employee_number"] for item in await batch_lecturers(session, batch))
    return numbers


def cascade_trainers_for(roster_rows: list[dict[str, Any]], department: str) -> list[dict[str, str]]:
    """部门的二级培训师默认值：一级名单里该部门参加一级培训的角色人。

    一级培训师/部门负责人/安全员参加一级培训的目的就是回部门转训，所以都自动成为
    该部门的二级培训师；按 CASCADE_ROLE_ORDER 排。角色按配置部门认（名单 reasons 里
    记着「角色（部门）」），人被按别的体现部门带进名单时也对得上。
    授课人同时是本部门角色人的（如安全员讲安全课）照常算——课就是他讲的。
    """
    found: dict[str, dict[str, str]] = {}
    for role in CASCADE_ROLE_ORDER:
        reason = f"{role}（{department}）"
        for row in roster_rows:
            if reason in (row.get("reasons") or []):
                number = str(row.get("employee_number") or "").strip()
                if number:
                    found.setdefault(number, {
                        "employee_number": number,
                        "name": str(row.get("name") or ""),
                        "role": role,
                    })
    return list(found.values())


def normalize_trainers(value: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """二级培训师/授课人列表规整为 [{employee_number,name,role}]：去空、按工号去重、保持顺序。"""
    seen: set[str] = set()
    result: list[dict[str, str]] = []
    for item in value or []:
        number = str(item.get("employee_number") or "").strip()
        if not number or number in seen:
            continue
        seen.add(number)
        result.append({
            "employee_number": number,
            "name": str(item.get("name") or "").strip(),
            "role": str(item.get("role") or ""),
        })
    return result


def trainer_names_of(record: FactoryTrainingDeptRecord) -> list[str]:
    """二级培训师姓名（有序去重）；没有 trainers 的旧数据回落到单人的转训人。"""
    trainers = normalize_trainers(record.trainers)
    if trainers:
        return [t["name"] for t in trainers if t["name"]]
    return [record.trainer_name] if record.trainer_name else []


def sync_primary_trainer(record: FactoryTrainingDeptRecord) -> None:
    """首位二级培训师同步到单人的转训人两列（旧数据展示、台账讲师都读它）。"""
    trainers = normalize_trainers(record.trainers)
    record.trainer_employee_number = trainers[0]["employee_number"] if trainers else None
    record.trainer_name = trainers[0]["name"] if trainers else None


def _refresh_trainers(
    record: FactoryTrainingDeptRecord,
    new_default: list[dict[str, str]],
    old_default: list[dict[str, str]],
) -> None:
    """按最新一级名单重算默认二级培训师；人工改过的（含改成空）保留不动。

    没改过的判断：当前培训师仍是上一版名单算出的默认值。从未设置过 trainers 的
    旧数据一律按默认值刷新。
    """
    current = normalize_trainers(record.trainers)
    if record.trainers is not None and current != old_default:
        return
    record.trainers = new_default
    sync_primary_trainer(record)


async def sync_dept_records(
    session: AsyncSession,
    batch: FactoryTrainingBatch,
    roster_result: dict[str, Any],
    previous_roster: list[dict[str, Any]] | None = None,
) -> dict[str, list[str]]:
    """按最新 dept_plan 同步二级转训记录：新增走二级的部门，删除未被认领的已取消部门记录。

    同部门支持多场（分批次转训）：每场一条记录。同步只保证「走二级的部门至少有一条记录」，
    手动加的场次是同部门的额外记录，只要部门还在二级计划里就不会被这里动到。
    新记录（或复活的那条）的二级培训师 = 该部门参加一级培训的角色人；已有记录按最新一级名单
    重算默认培训师，人工改过的不动（previous_roster 是重算前的名单快照，用来判断改没改过）。
    只删除「未认领」的记录（无附件、无名单、仍待转训、created_by 为空），已登记/已被
    管理员认领过的记录保留。
    撤掉过的部门后来又要开展二级时，把软删的那条记录（最新一条）复活：软删行占着历史数据，
    复活比新插干净。
    返回 {created: [部门], removed: [部门]}。
    """
    existing = (
        await session.execute(
            select(FactoryTrainingDeptRecord).where(
                FactoryTrainingDeptRecord.is_deleted == False,  # noqa: E712
                FactoryTrainingDeptRecord.batch_id == str(batch.id),
            )
        )
    ).scalars().all()
    records_by_dept: dict[str, list[FactoryTrainingDeptRecord]] = {}
    for r in existing:
        records_by_dept.setdefault(r.department, []).append(r)
    # 这个批次下已撤掉（软删）的记录，用到才查
    archived: dict[str, FactoryTrainingDeptRecord] | None = None

    created: list[str] = []
    removed: list[str] = []
    level2_depts = {
        dept
        for dept, plan in (roster_result.get("dept_plan") or {}).items()
        if plan.get("mode") == "level2"
    }

    for dept in sorted(level2_depts):
        default_trainers = cascade_trainers_for(roster_result["rows"], dept)
        dept_records = records_by_dept.get(dept) or []
        if not dept_records:
            if archived is None:
                archived_rows = (
                    await session.execute(
                        select(FactoryTrainingDeptRecord).where(
                            FactoryTrainingDeptRecord.batch_id == str(batch.id),
                            FactoryTrainingDeptRecord.is_deleted.is_(True),
                        )
                    )
                ).scalars().all()
                archived = {r.department: r for r in archived_rows}
            record = archived.get(dept)
            if record is not None:
                # 撤掉时它还没登记过（无附件、无名单）：培训师换成最新默认值，状态回到待转训
                record.is_deleted = False
                record.status = "待转训"
                record.trainers = default_trainers
                sync_primary_trainer(record)
            else:
                record = FactoryTrainingDeptRecord(
                    batch_id=str(batch.id),
                    department=dept,
                    trainers=default_trainers,
                    trainer_employee_number=(
                        default_trainers[0]["employee_number"] if default_trainers else None
                    ),
                    trainer_name=default_trainers[0]["name"] if default_trainers else None,
                    status="待转训",
                )
                session.add(record)
            created.append(dept)
            continue
        old_default = cascade_trainers_for(previous_roster or [], dept)
        for record in dept_records:
            _refresh_trainers(record, default_trainers, old_default)

    for record in existing:
        if record.department in level2_depts:
            continue
        # 「未认领」= 无附件、无名单、仍待转训、也没人登记认领过（2026-12-24：受限管理员
        # 排了日期/钟点还没排人的场次是别人的登记，名单刷新不能顺手清掉）
        untouched = (
            not record.attachment_key
            and not (record.trainees or [])
            and record.status == "待转训"
            and record.created_by is None
        )
        if untouched:
            record.is_deleted = True
            if record.department not in removed:
                removed.append(record.department)

    await session.flush()
    return {"created": created, "removed": removed}


async def get_batch_or_404(session: AsyncSession, batch_id: str) -> FactoryTrainingBatch:
    batch = (
        await session.execute(
            select(FactoryTrainingBatch).where(
                FactoryTrainingBatch.id == batch_id,
                FactoryTrainingBatch.is_deleted == False,  # noqa: E712
            )
        )
    ).scalar_one_or_none()
    if not batch:
        raise NotFoundException("厂级培训批次", str(batch_id))
    return batch


async def get_record_or_404(
    session: AsyncSession, batch_id: str, record_id: str
) -> FactoryTrainingDeptRecord:
    record = (
        await session.execute(
            select(FactoryTrainingDeptRecord).where(
                FactoryTrainingDeptRecord.id == record_id,
                FactoryTrainingDeptRecord.batch_id == batch_id,
                FactoryTrainingDeptRecord.is_deleted == False,  # noqa: E712
            )
        )
    ).scalar_one_or_none()
    if not record:
        raise NotFoundException("二级转训记录", str(record_id))
    return record


async def compute_coverage(
    session: AsyncSession, batch: FactoryTrainingBatch,
    visible: frozenset[str] | None = None,
) -> dict[str, Any]:
    """全厂覆盖核查：在职名单（除未分类）对比 一级名单∪授课人∪各部门二级名单，找出漏训的人。

    授课人讲过这门课，不算漏训。手动移出的人是 HR 明确说这场培训不需要的，也不算漏训，
    单独列在 excluded 里（没被二级转训覆盖到的才算，在二级学了的就是已覆盖）。
    品种限定下（2026-12-22）：核查计算保持全厂口径（我的品种的人是否被覆盖由全部场次快照定），
    展示只出可见工号的人，各项计数随之按可见子集算。
    """
    profiles = await load_active_profiles(session)
    if visible is not None:
        profiles = [p for p in profiles if p.employee_number in visible]
    covered = await non_trainee_numbers(session, batch)
    records = (
        await session.execute(
            select(FactoryTrainingDeptRecord).where(
                FactoryTrainingDeptRecord.is_deleted == False,  # noqa: E712
                FactoryTrainingDeptRecord.batch_id == str(batch.id),
            )
        )
    ).scalars().all()
    for record in records:
        for trainee in record.trainees or []:
            number = str(trainee.get("employee_number") or "").strip()
            if number:
                covered.add(number)

    excluded_numbers = exclusion_numbers(batch.level1_exclusions)
    not_covered = [p for p in profiles if p.employee_number not in covered]
    # 名单顺序：部门按培训系统的部门顺序，同一部门内按工号
    def _sorted(profiles_left: list[TrainingRosterProfile]) -> list[dict[str, str]]:
        rows = sorted(
            (
                {"employee_number": p.employee_number, "name": p.name, "department": p.department}
                for p in profiles_left
            ),
            key=lambda r: r["employee_number"],
        )
        return sort_by_training_department(rows, key=lambda r: r["department"])

    excluded = _sorted([p for p in not_covered if p.employee_number in excluded_numbers])
    uncovered = _sorted([p for p in not_covered if p.employee_number not in excluded_numbers])
    return {
        "total_active": len(profiles),
        "covered_count": len(profiles) - len(uncovered) - len(excluded),
        "uncovered": uncovered,
        "excluded": excluded,
        "excluded_count": len(excluded),
    }


async def _qa_scores_for_write(
    session: AsyncSession,
    batch: FactoryTrainingBatch,
    where: ColumnElement[bool],
    score_column: InstrumentedAttribute[Any],
    questions: list[dict[str, Any]],
    names: list[str],
    training_date: date | None,
    full_score_names: list[str] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, int]]:
    """写台账要带的问答成绩：返回（应存回的定稿块, 按姓名映射的总分）。

    问答考核才有：取场次/批次上的定稿成绩——与问答实操记录表纸面同一份，
    没有就现定稿（调用方把返回的块存回），题目/名单/满分设置变了重新定稿。
    定稿前先锁住这一行（where / score_column 指到批次或场次的成绩列）、按库里的现值判：
    两人同时首次写台账 / 导出，后到的等先到的提交后沿用同一份（口径见 qa_auto_scores.lock_score_row）。
    笔试/不出考核材料的返回 (None, {})（既有定稿不动，台账考核成绩留空人工登记）。
    """
    # factory_training_materials 顶部反向 import 本模块，保持函数内延迟导入（同其他调用点）
    from app.modules.hr.service.factory_training_materials import (
        resolve_assessment_method,
    )

    method, _ = await resolve_assessment_method(session, batch)
    if method != "问答":
        return None, {}
    stored = await lock_score_row(session, where, score_column)
    rows = ensure_stored_score_rows(
        stored, questions, names, training_date, full_score_names=full_score_names,
    )
    return rows, {r["name"]: r["total_score"] for r in (rows or {}).get("rows", [])}


async def write_ledgers_for_record(
    session: AsyncSession,
    batch: FactoryTrainingBatch,
    record: FactoryTrainingDeptRecord,
    *,
    operator_id: Any,
    visible: frozenset[str] | None = None,
) -> dict[str, int]:
    """二级转训名单写入培训台账（一人一条，方式取年度计划明细的培训方式——与二级/一级材料
    同一写法、不再写「转训」（12-10 用户），讲师=该部门二级培训师）。
    重写台账=全量覆盖（2026-12-25 用户「做错可纠」，同 SOP 二级口径）：先软删本场
    上一次写的台账行再按当前名单/日期重写——改了日期或名单后旧行不留成「对不上场次」的
    脏数据；其他来源（手动/通知/其他场次）同工号+同日期+同主题的行仍查重跳过，防真重复。
    问答考核带出与问答实操记录表纸面一致的定稿成绩（12-15 用户）。

    品种限定下（2026-12-21 用户「不可改动别人的信息」）：只写/只清可见工号的台账行，
    成绩沿用定稿块（盖不住就只给我的人现随机一份），不锁行、不写回 score_rows。"""
    if not record.training_date:
        raise AppException(status_code=422, message="请先填写二级转训日期，再写入培训台账")
    if not record.trainees:
        raise AppException(status_code=422, message="该部门还没有二级参训名单，请先勾选参训人员")
    raw_trainees = mask_person_rows(record.trainees, visible)
    if not raw_trainees:
        raise AppException(
            status_code=422,
            message="该场次名单上的人不在您的授权品种范围内，没有可写台账的人员",
        )
    # 与二级材料同一批人：生成时已按当前员工状态剔除请假的人，台账同样剔除（2026-12-18，
    # 名单与缺席原因同一份归口）——保存后转病产假的人既不在纸面上、也不写台账
    trainees = await on_duty_trainees(
        session,
        [{
            "employee_number": str(t.get("employee_number") or "").strip(),
            "name": str(t.get("name") or "").strip(),
        } for t in raw_trainees],
    )
    if not trainees:
        raise AppException(
            status_code=422,
            message="该场次名单上的人当前都不在岗（病假/产假/事假），没有可写台账的人员",
        )
    trainer = "、".join(trainer_names_of(record)) or None
    plan_item = await load_plan_item(session, batch.plan_item_id)
    training_method = clean_trainer_text(plan_item.training_method if plan_item else None)
    # factory_training_materials 顶部反向 import 本模块，保持函数内延迟导入（同其他调用点）
    from app.modules.hr.service.factory_training_materials import record_questions

    # 先清后写（全量覆盖，2026-12-25）：本场上一次写的行软删掉再重写；品种收窄只清可见工号的行。
    # review 1：在岗过滤掉的请假人（保存时在名单、当前病假/产假）的原台账行保留——重写不该
    # 把人家已写过的培训记录静默删掉；名单上确实移除的人旧行照删（日期/主题变了重写）
    keep_numbers = {
        str(t.get("employee_number") or "").strip() for t in raw_trainees
        if str(t.get("employee_number") or "").strip()
    } - {
        str(t.get("employee_number") or "").strip() for t in trainees
    }
    clear_conditions = [
        TrainingLedger.source_type == "factory_l2",
        TrainingLedger.source_id == str(record.id),
        TrainingLedger.is_deleted == False,  # noqa: E712
    ]
    if visible:
        clear_conditions.append(TrainingLedger.employee_number.in_(visible))
    if keep_numbers:
        clear_conditions.append(TrainingLedger.employee_number.notin_(keep_numbers))
    await session.execute(
        update(TrainingLedger).where(*clear_conditions).values(is_deleted=True)
    )
    numbers = [str(t.get("employee_number") or "").strip() for t in trainees]
    existing_numbers = await existing_ledger_numbers(
        session, record.training_date, batch.subject, numbers,
    )
    new_trainees = [t for t, n in zip(trainees, numbers) if n and n not in existing_numbers]
    score_by_name: dict[str, int] = {}
    if new_trainees:
        # 只有确实要新写台账时才定稿；成绩按整套参训名单定（与纸面同一份名单）
        if visible is not None:
            narrowed_rows = narrowed_score_rows_for(
                record.score_rows, record_questions(record, batch),
                [str(t.get("name") or "").strip() for t in trainees],
                record.training_date, full_score_names=record.full_score_names,
            )
            score_by_name = {r["name"]: r["total_score"] for r in narrowed_rows or []}
        else:
            stored, score_by_name = await _qa_scores_for_write(
                session, batch,
                FactoryTrainingDeptRecord.id == record.id, FactoryTrainingDeptRecord.score_rows,
                record_questions(record, batch), [str(t.get("name") or "").strip() for t in trainees],
                record.training_date, full_score_names=record.full_score_names,
            )
            if stored is not None:
                record.score_rows = stored
    for trainee in new_trainees:
        name = str(trainee.get("name") or "").strip()
        session.add(
            TrainingLedger(
                employee_number=str(trainee.get("employee_number") or "").strip(),
                training_date=record.training_date,
                training_subject=batch.subject,
                training_method=training_method,
                trainer=trainer,
                assessment_result=(
                    format_score(score_by_name[name]) if name in score_by_name else None
                ),
                source_type="factory_l2",
                source_id=str(record.id),  # record 全局唯一，且 source_id 列只有 64 宽
                created_by=operator_id,
            )
        )
    record.ledgers_written_at = datetime.now(UTC)
    await session.flush()
    return {"written": len(new_trainees), "skipped": sum(1 for n in numbers if n) - len(new_trainees)}


async def write_level1_ledgers(
    session: AsyncSession,
    batch: FactoryTrainingBatch,
    *,
    operator_id: Any,
    visible: frozenset[str] | None = None,
) -> dict[str, int]:
    """一级名单写入培训台账（一人一条，方式取年度计划明细的培训方式，讲师=授课人），
    同工号+同日期+同主题查重跳过。名单=一级学员快照（授课人剔除）+手动补充人员
    （按工号兜底去重，正常情况下 extras 已在刷新名单时并入快照）；授课人不进名单、不写台账。
    问答考核带出与问答实操记录表纸面一致的定稿成绩（12-15 用户）；查重跳过的行不回改成绩。

    品种限定下（2026-12-21 用户「不可改动别人的信息」）：只写可见工号的台账行，成绩沿用
    定稿块（盖不住就只给我的人现随机一份），不锁行、不写回 score_rows。"""
    if not batch.level1_date:
        raise HTTPException(422, "请先填写一级培训日期，再写入培训台账")
    trainees: dict[str, dict[str, Any]] = {}
    # review 3：学员取 batch_trainees（剔除带「授课人」标记的行；旧批次无标记的按培训师文本现算剔除），
    # 再并上手动补充人员——此前直接并 level1_roster 快照，授课人会被写成学员
    # 快照学员行留存一份给定稿成绩用：导出纸面的名单就是它（extras 已在刷新时并入快照，
    # 这里不并 extras 定稿，避免与已打印的纸面对不上）
    level1_rows = mask_person_rows(await batch_trainees(session, batch), visible)
    for row in level1_rows:
        number = str(row.get("employee_number") or "").strip()
        if number:
            trainees.setdefault(number, row)
    for row in mask_person_rows(batch.level1_extras, visible):
        number = str(row.get("employee_number") or "").strip()
        if number:
            trainees.setdefault(number, row)
    if not trainees:
        raise HTTPException(
            422,
            "该批次一级名单里没有您授权品种范围内的人员" if visible is not None
            else "该批次还没有一级名单，请先发起执行生成名单",
        )
    plan_item = await load_plan_item(session, batch.plan_item_id)
    training_method = clean_trainer_text(plan_item.training_method if plan_item else None)
    # factory_training_materials 顶部反向 import 本模块，保持函数内延迟导入（同其他调用点）
    from app.modules.hr.service.factory_training_materials import batch_questions

    # 先查重定下这次要新写的人（一次 IN 查回全部已存在工号，review 17：省几十次往返、
    # 缩短唯一性并发窗口），再定稿成绩：全部已存在时定稿块原样保留，不出「纸面换了成绩、
    # 台账还是旧的」；成绩按整套学员名单定（与纸面同一份名单，不是只给新写的人定）
    existing_numbers = await existing_ledger_numbers(
        session, batch.level1_date, batch.subject, list(trainees),
    )
    new_numbers = [n for n in trainees if n not in existing_numbers]
    score_by_name: dict[str, int] = {}
    if new_numbers:
        if visible is not None:
            narrowed_rows = narrowed_score_rows_for(
                batch.level1_score_rows, batch_questions(batch),
                [str(r.get("name") or "").strip() for r in level1_rows], batch.level1_date,
                full_score_names=batch.level1_full_score_names,
            )
            score_by_name = {r["name"]: r["total_score"] for r in narrowed_rows or []}
        else:
            stored, score_by_name = await _qa_scores_for_write(
                session, batch,
                FactoryTrainingBatch.id == batch.id, FactoryTrainingBatch.level1_score_rows,
                batch_questions(batch),
                [str(r.get("name") or "").strip() for r in level1_rows], batch.level1_date,
                full_score_names=batch.level1_full_score_names,
            )
            if stored is not None:
                batch.level1_score_rows = stored
    for number in new_numbers:
        name = str(trainees[number].get("name") or "").strip()
        session.add(
            TrainingLedger(
                employee_number=number,
                training_date=batch.level1_date,
                training_subject=batch.subject,
                training_method=training_method,
                trainer=clean_trainer_text(batch.trainer_text),
                assessment_result=(
                    format_score(score_by_name[name]) if name in score_by_name else None
                ),
                source_type="factory_l1",
                source_id=str(batch.id),  # batch 全局唯一，且 source_id 列只有 64 宽
                created_by=operator_id,
            )
        )
    batch.level1_ledgers_written_at = datetime.now(UTC)
    await session.flush()
    return {"written": len(new_numbers), "skipped": len(trainees) - len(new_numbers)}


def apply_extras(
    roster_rows: list[dict[str, Any]],
    extras: list[dict[str, str]],
    profiles_by_number: dict[str, TrainingRosterProfile],
) -> tuple[list[dict[str, Any]], list[str]]:
    """把手动补充的一级人员并入名单：按工号对齐档案，重复/查不到的给提示。"""
    warnings: list[str] = []
    merged: dict[str, dict[str, Any]] = {
        str(row.get("employee_number") or ""): row for row in roster_rows
    }
    for extra in extras:
        number = str(extra.get("employee_number") or "").strip()
        name = str(extra.get("name") or "").strip()
        if not number:
            continue
        if number in merged:
            warnings.append(f"手动补充的「{name or number}」已在一级名单中，忽略")
            continue
        profile = profiles_by_number.get(number)
        merged[number] = {
            "employee_number": number,
            "name": profile.name if profile else name,
            "department": profile.department if profile else "",
            "roles": ["手动补充"],
            "reasons": ["手动补充"],
        }
    # 手动补充的人并入后整体重排：部门按培训系统的部门顺序，同一部门内按工号
    ordered = sort_by_training_department(
        sorted(merged.values(), key=lambda r: r["employee_number"]),
        key=lambda r: r.get("department") or "",
    )
    return ordered, warnings


def today() -> date:
    return datetime.now(UTC).date()


# ─── 路由下沉：api/factory_training.py 瘦身迁入的业务逻辑 ───


# ─── 工具 ───


_KNOWN_ROLES = {ROLE_HEAD, ROLE_SAFETY, ROLE_TRAINER}


def _normalize_include_roles(roles: list[str] | None) -> list[str] | None:
    """角色分类取值收敛到已知三类；None 原样返回（=默认全部）。未知值忽略。"""
    if roles is None:
        return None
    return [r for r in roles if r in _KNOWN_ROLES]


def _ensure_batch_manage_scope(hr_scope: HrAccessContext, *, factory_wide: bool = False) -> None:
    """厂级培训的批次级操作谁能做。

    厂级培训对培训管理员开放（2026-12-10 用户口径：培训管理员要能发起厂级培训、调整一级名单）：
    受限范围只要解析得出部门就能做——本部门始终算，授权部门要这条授权勾了「厂级培训」才算；
    仅本人范围的账号没有可归属的部门，做不了。
    factory_wide=True 的是会波及全厂的动作（删除场次、通知各部门培训管理员转训），仍只开放给全量数据权限。
    """
    if hr_scope.is_unrestricted:
        return
    if factory_wide:
        raise ForbiddenException("这一步会影响全厂，仅全量数据权限可操作")
    if not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")


def _ensure_record_in_scope(hr_scope: HrAccessContext, record: FactoryTrainingDeptRecord) -> None:
    """二级转训记录按部门归属校验数据范围，越界抛 403。"""
    if hr_scope.is_unrestricted:
        return
    if not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    if record.department not in hr_scope.scoped_departments:
        raise ForbiddenException(f"数据范围限制：仅可操作授权部门记录（{record.department}）")


async def _batch_response(
    session: AsyncSession, batch: FactoryTrainingBatch, plan_items: PlanItemCache | None = None,
    visible: frozenset[str] | None = None,
) -> dict[str, Any]:
    # factory_training_materials 顶部反向 import 本模块，顶层导入会循环失败，保持函数内延迟导入
    from app.modules.hr.service.factory_training_materials import (
        load_plan_assessment_method,
        resolve_assessment_method,
    )

    # 材料上写的考核方式：批次上改过用改的（空串=不出考核材料），没改过跟随年度计划明细
    method, method_source = await resolve_assessment_method(session, batch, plan_items)
    # 关联计划明细（只读带出培训方式与课时）：弹窗据此决定是否显示钟点/自学时间、按课时自动算结束
    plan_item = await load_plan_item(session, batch.plan_item_id, plan_items)
    return {
        "id": str(batch.id),
        "year": batch.year,
        "plan_item_id": batch.plan_item_id,
        # 关联的年度计划明细现在的值：页面据此提示培训主题 / 一级培训日期 / 授课人与年度计划不一致
        "plan_item": plan_item_snapshot(plan_item),
        "subject": batch.subject,
        "trainer_text": await resolve_trainer_text(session, batch, plan_items),
        "initiator_department": batch.initiator_department,
        "level1_date": batch.level1_date.isoformat() if batch.level1_date else None,
        # 2026-12-23 培训时间规则：一级面授钟点 + 双模式一级自学时间（前端弹窗按培训方式条件渲染）
        "level1_time_start": batch.level1_time_start,
        "level1_time_end": batch.level1_time_end,
        "level1_self_study_dates": batch.level1_self_study_dates or [],
        "plan_training_method": clean_trainer_text(
            plan_item.training_method if plan_item else None
        ),
        "plan_duration_hours": plan_item.duration_hours if plan_item else None,
        "level1_all_departments": batch.level1_all_departments or [],
        "level1_include_roles": batch.level1_include_roles or [ROLE_HEAD, ROLE_SAFETY, ROLE_TRAINER],
        # 对外的名单只有学员；授课人单独给（不是学员，二级名单也不带出他）。
        # 品种限定下按可见工号集屏蔽（2026-12-21 口径）：记录可见，只屏蔽「对方」的人
        "level1_roster": mask_person_rows(await batch_trainees(session, batch, plan_items), visible),
        "level1_meta": batch.level1_meta or {},
        # 品种限定下屏蔽「对方」的人（2026-12-21 口径）；保存侧对应合并保留，不会丢数据
        "level1_extras": mask_person_rows(batch.level1_extras, visible),
        # 手动移出的人：不在一级名单里，刷新名单也不会回来，可恢复
        "level1_exclusions": mask_person_rows(batch.level1_exclusions, visible),
        "lecturers": await batch_lecturers(session, batch, plan_items),
        "assessment_method_override": batch.assessment_method,
        "plan_assessment_method": await load_plan_assessment_method(
            session, batch.plan_item_id, plan_items,
        ),
        "assessment_method": method,
        "assessment_method_source": method_source,
        "assessment_questions": batch.assessment_questions or [],
        # 培训目的：保存成功后重开弹窗要能看到（review 10：批次响应里漏了它，前端一直显示没填）
        "training_purpose": batch.training_purpose,
        # 「满分设置」：一级问答记录表上恒满分的人
        "level1_full_score_names": batch.level1_full_score_names or [],
        "status": batch.status,
        "remark": batch.remark,
        "level1_ledgers_written_at": (
            batch.level1_ledgers_written_at.isoformat() if batch.level1_ledgers_written_at else None
        ),
        "created_at": batch.created_at.isoformat() if batch.created_at else None,
        "updated_at": batch.updated_at.isoformat() if batch.updated_at else None,
    }


def _record_response(
    record: FactoryTrainingDeptRecord, visible: frozenset[str] | None = None,
) -> dict[str, Any]:
    trainers = normalize_trainers(record.trainers)
    if not trainers and record.trainer_employee_number:
        # 旧数据只有单人的转训人两列
        trainers = [{
            "employee_number": record.trainer_employee_number,
            "name": record.trainer_name or "",
            "role": "",
        }]
    return {
        "id": str(record.id),
        "batch_id": str(record.batch_id),
        "department": record.department,
        "session_name": record.session_name,
        "trainer_employee_number": record.trainer_employee_number,
        "trainer_name": record.trainer_name,
        "trainers": trainers,
        "training_date": record.training_date.isoformat() if record.training_date else None,
        # 2026-12-23 培训时间规则：该场面授钟点 + 部门级自学时间（登记弹窗回显/材料用）
        "time_start": record.time_start,
        "time_end": record.time_end,
        "self_study_dates": record.self_study_dates or [],
        # 品种限定下屏蔽「对方」的人（2026-12-21 口径）；培训师不屏蔽
        "trainees": mask_person_rows(record.trainees, visible),
        "classification_tags": record.classification_tags,
        "manual_personnel": mask_person_rows(record.manual_personnel, visible),
        "status": record.status,
        # 这个部门自己选的考核题目（null=用批次那套，空列表=明确清空）；二级材料生成时定
        "assessment_questions": record.assessment_questions,
        # 「满分设置」：这场二级转训的问答记录表上恒满分的人
        "full_score_names": record.full_score_names or [],
        "ledgers_written_at": (
            record.ledgers_written_at.isoformat() if record.ledgers_written_at else None
        ),
        "updated_at": record.updated_at.isoformat() if record.updated_at else None,
    }


async def _list_records(session: AsyncSession, batch_id: str) -> list[FactoryTrainingDeptRecord]:
    records = list(
        (
            await session.execute(
                select(FactoryTrainingDeptRecord).where(
                    FactoryTrainingDeptRecord.is_deleted == False,  # noqa: E712
                    FactoryTrainingDeptRecord.batch_id == str(batch_id),
                )
            )
        ).scalars().all()
    )
    # 各部门二级记录按培训系统的部门顺序排；同部门多场再按日期（没日期的在前）、
    # 默认场次（session_name 空）在具名场次前、创建顺序稳定排序
    records.sort(key=lambda r: (r.training_date is not None, r.training_date or date.min,
                                bool(r.session_name), r.session_name or "", r.id))
    return sort_by_training_department(records, key=lambda r: r.department)


async def _recompute_snapshot(session: AsyncSession, batch: FactoryTrainingBatch) -> dict[str, Any]:
    """按当前名单/角色配置重算一级名单快照（并入手动补充、剔除手动移出，授课人打标记），同步二级记录。"""
    trainer_text = await resolve_trainer_text(session, batch)
    lecturers, lecturer_warnings = await resolve_lecturers(session, trainer_text)
    previous_roster = batch.level1_roster or []
    roster_result = await compute_level1_roster(
        session,
        initiator_department=batch.initiator_department,
        level1_all_departments=batch.level1_all_departments or [],
        include_roles=batch.level1_include_roles,
        lecturer_numbers={item["employee_number"] for item in lecturers},
    )
    # 手动调整：并入手动补充、剔除手动移出；部门两级归属按调整后的名单重算
    roster_result = await apply_manual_adjustments(
        session,
        roster_result,
        exclusions=batch.level1_exclusions or [],
        extras=batch.level1_extras or [],
    )
    warnings = [*roster_result["warnings"], *lecturer_warnings]
    if batch.trainer_text is None and trainer_text:
        batch.trainer_text = trainer_text  # 加这一列之前发起的批次：回填，之后不再依赖计划明细
    batch.level1_roster = roster_result["rows"]
    batch.level1_meta = {
        "warnings": warnings,
        "dept_plan": roster_result["dept_plan"],
        "lecturers": lecturers,
    }
    sync_result = await sync_dept_records(
        session, batch, roster_result, previous_roster=previous_roster
    )
    return {
        "warnings": warnings,
        "level2_created": sync_result["created"],
        "level2_removed": sync_result["removed"],
    }


# ─── 只读计算接口（通知页复用） ───


async def suggest_level1_departments(session: AsyncSession) -> dict[str, Any]:
    """建议全员参加一级培训的部门：没有角色人参加一级、开展不了二级转训的部门作预勾建议。"""
    result = await compute_level1_roster(
        session, initiator_department="", level1_all_departments=[]
    )
    return {
        "departments": sort_training_departments(result["dept_plan"]),
        "suggested_departments": result["suggested_departments"],
        "warnings": result["warnings"],
    }


async def preview_level1_roster(
    session: AsyncSession, payload: Level1RosterPreviewBody
) -> dict[str, Any]:
    """合成厂级一级培训名单（预览，不落库）：口径与培训执行批次快照一致，授课人单独给出。"""
    lecturers, lecturer_warnings = await resolve_lecturers(session, payload.trainer_text)
    result = await compute_level1_roster(
        session,
        initiator_department=payload.initiator_department,
        level1_all_departments=payload.level1_all_departments,
        include_roles=_normalize_include_roles(payload.include_roles),
        lecturer_numbers={item["employee_number"] for item in lecturers},
    )
    # 手动调整在含授课人的完整名单上做：授课人同时是本部门角色人时，照常算该部门的二级培训师
    result = await apply_manual_adjustments(
        session, result, exclusions=payload.exclusions, extras=payload.extras
    )
    result["warnings"] = [*result["warnings"], *lecturer_warnings]
    # 对外只给学员名单，授课人单独给（口径同培训执行批次）
    result["rows"] = [row for row in result["rows"] if not is_lecturer_row(row)]
    result["lecturers"] = lecturers
    return result


# ─── 批次 ───


async def list_batches(
    session: AsyncSession, year: int | None, plan_item_id: str | None,
    hr_scope: HrAccessContext,
) -> list[dict[str, Any]]:
    """厂级培训批次列表：每个批次带一级名单统计与各部门二级完成数。

    品种限定下名单与人数按可见工号集屏蔽（2026-12-21 口径，同批次详情）。
    """
    query = select(FactoryTrainingBatch).where(FactoryTrainingBatch.is_deleted == False)  # noqa: E712
    if year:
        query = query.where(FactoryTrainingBatch.year == year)
    if plan_item_id:
        query = query.where(FactoryTrainingBatch.plan_item_id == plan_item_id)
    batches = (
        await session.execute(
            query.order_by(FactoryTrainingBatch.year.desc(), FactoryTrainingBatch.created_at.desc())
        )
    ).scalars().all()
    # 各批次关联的年度计划明细一次 IN 查询取齐（响应里每个批次要读它四次），不在循环里逐批查
    plan_items = await PlanItemCache.load(session, [b.plan_item_id for b in batches])
    items = []
    for batch in batches:
        item = await _batch_response(
            session, batch, plan_items, visible=hr_scope.visible_employee_numbers,
        )
        # 场次计数只数看得见的场次（2026-12-24 认领口径）：其他受限管理员认领的场次
        # 不进列表页的「二级 3/5」统计，与详情 records 同口径
        records = await _records_visible_to(
            session, hr_scope, await _list_records(session, str(batch.id)),
        )
        item["level2_total"] = len(records)
        item["level2_done"] = sum(1 for r in records if r.status == "已完成")
        item["level1_count"] = len(item["level1_roster"])  # 学员数，不含授课人
        items.append(item)
    return items


def _clean_level1_time_fields(
    time_start: Any, time_end: Any, self_study_dates: Any,
) -> tuple[str | None, str | None, list[str] | None]:
    """一级面授钟点与双模式自学时间入参规整（2026-12-23 培训时间规则）→ (开始, 结束, 自学日期ISO列表)。

    空串/空列表视为清除（None）；HH:mm 不合法、结束早于开始、日期不合法直接 422。
    自学日期入库存升序 ISO 文本（1~2 个：单日或起止区间）。
    """
    try:
        start = clean_time_of_day(time_start, "一级面授开始时间")
        end = clean_time_of_day(time_end, "一级面授结束时间")
        validate_time_pair(start, end, "一级面授")
        dates = normalize_self_study_dates(self_study_dates)
    except TrainingTimeValueError as e:
        raise HTTPException(422, str(e)) from e
    return start, end, [d.isoformat() for d in dates] if dates else None


async def create_batch(
    session: AsyncSession, hr_scope: HrAccessContext, payload: FactoryBatchCreateBody
) -> dict[str, Any]:
    """创建批次并合成一级名单快照；走二级转训的部门自动生成待转训记录。"""
    _ensure_batch_manage_scope(hr_scope)
    if payload.plan_item_id:
        item = (
            await session.execute(
                select(AnnualTrainingPlanItem).where(
                    AnnualTrainingPlanItem.id == payload.plan_item_id,
                    AnnualTrainingPlanItem.is_deleted == False,  # noqa: E712
                )
            )
        ).scalar_one_or_none()
        if not item:
            raise HTTPException(404, "关联的年度计划明细不存在")
        dup = (
            await session.execute(
                select(FactoryTrainingBatch).where(
                    FactoryTrainingBatch.plan_item_id == payload.plan_item_id,
                    FactoryTrainingBatch.is_deleted == False,  # noqa: E712
                )
            )
        ).scalar_one_or_none()
        if dup:
            raise HTTPException(422, "该计划明细已发起过执行（一个条目对应一个批次）")
    # 2026-12-23 培训时间规则：一级面授钟点 + 双模式一级自学时间（入参规整/校验后入库）
    level1_time_start, level1_time_end, level1_self_study_dates = _clean_level1_time_fields(
        payload.level1_time_start, payload.level1_time_end, payload.level1_self_study_dates
    )
    batch = FactoryTrainingBatch(
        year=payload.year,
        plan_item_id=payload.plan_item_id,
        level1_include_roles=_normalize_include_roles(payload.include_roles),
        subject=payload.subject,
        # 原样存（空串=明确没有授课人，不能再回落到计划明细）
        trainer_text=payload.trainer_text,
        initiator_department=payload.initiator_department,
        level1_date=payload.level1_date,
        # 2026-12-23 培训时间规则：一级面授钟点（可自选开始、结束按课时自动算）+ 双模式一级自学时间
        level1_time_start=level1_time_start,
        level1_time_end=level1_time_end,
        level1_self_study_dates=level1_self_study_dates,
        level1_all_departments=payload.level1_all_departments,
        level1_roster=[],
        level1_extras=[],
        remark=payload.remark,
        created_by=hr_scope.user.id,
    )
    session.add(batch)
    await session.flush()
    result = await _recompute_snapshot(session, batch)
    # 服务端默认列（created_at/updated_at）在 INSERT 后被标记过期，
    # 异步会话下响应前必须显式 refresh，否则同步访问触发 MissingGreenlet
    await session.refresh(batch)
    await session.commit()
    data = await _batch_response(session, batch, visible=hr_scope.visible_employee_numbers)
    data.update(result)
    return data


def _records_in_scope(
    hr_scope: HrAccessContext, records: list[FactoryTrainingDeptRecord],
) -> list[FactoryTrainingDeptRecord]:
    """二级记录按部门范围过滤（记录里带参训名单）：受限用户只拿得到授权部门的，全量范围原样返回。"""
    if hr_scope.is_unrestricted:
        return records
    return [r for r in records if r.department in hr_scope.scoped_departments]


def _record_is_placeholder(record: FactoryTrainingDeptRecord) -> bool:
    """场次是不是还没登记过的空壳（2026-12-24 认领口径）：没排人、没排日期/钟点、
    没起场次名、状态还是待转训。空壳对所有人公共可见，谁先排上内容就归谁（认领）。"""
    return not (
        record.trainees
        or record.manual_personnel
        or record.training_date
        or _clean_session_name(record.session_name)
        or record.time_start
        or record.time_end
        or record.status != "待转训"
    )


async def _records_visible_to(
    session: AsyncSession, hr_scope: HrAccessContext,
    records: list[FactoryTrainingDeptRecord],
) -> list[FactoryTrainingDeptRecord]:
    """二级记录按登记认领归属过滤（2026-12-24 口径，取代 12-22 的品种场次屏蔽）：
    受限管理员看得到公共场次（空壳/全量登记的/存量无归属的）和自己认领的，
    其他受限管理员认领的整行不可见；认领人账号已软删的视为公共。全量范围原样返回。"""
    return await records_claim_visible(session, hr_scope, records)


async def _ensure_record_session_visible(
    session: AsyncSession, hr_scope: HrAccessContext, record: FactoryTrainingDeptRecord,
) -> None:
    """直达接口（单场编辑/题目/满分/写台账/材料）的场次可见性守卫：其他受限管理员
    认领的场次 403。

    与 _ensure_record_in_scope 部门守卫配套——部门过了但场次是别的管理员登记的同样碰不得。"""
    if not await record_claim_visible(session, hr_scope, record):
        raise ForbiddenException("该场次由其他培训管理员登记，不在您的可见范围内")


async def _batch_detail_response(
    session: AsyncSession, batch: FactoryTrainingBatch, hr_scope: HrAccessContext,
) -> dict[str, Any]:
    """批次 + 当前用户看得到的各部门二级记录，和详情接口同一个形状。

    「改批次 / 刷新名单 / 补人 / 移出 / 存题目」这些写接口都返回它：前端拿到返回会直接替换页面上的批次，
    不带 records 的话「二级转训登记」页签会空到重新进入为止。批次级操作 2026-12-10 起对培训管理员开放，
    记录与详情接口同一口径按部门过滤——否则刷新一下名单，页签里就带出别的部门的参训名单。
    """
    data = await _batch_response(
        session, batch, visible=hr_scope.visible_employee_numbers,
    )
    records = await _records_visible_to(
        session, hr_scope,
        _records_in_scope(hr_scope, await _list_records(session, str(batch.id))),
    )
    data["records"] = [
        _record_response(r, visible=hr_scope.visible_employee_numbers) for r in records
    ]
    return data


async def get_batch(
    session: AsyncSession, hr_scope: HrAccessContext, batch_id: str
) -> dict[str, Any]:
    """厂级培训批次详情：批次 + 按部门范围过滤后的各部门二级记录。"""
    batch = await get_batch_or_404(session, batch_id)
    records = await _list_records(session, batch_id)
    if not hr_scope.is_unrestricted and not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    data = await _batch_response(
        session, batch, visible=hr_scope.visible_employee_numbers,
    )
    records = await _records_visible_to(
        session, hr_scope, _records_in_scope(hr_scope, records),
    )
    data["records"] = [
        _record_response(r, visible=hr_scope.visible_employee_numbers) for r in records
    ]
    return data


async def update_batch(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    batch_id: str,
    payload: FactoryBatchUpdateBody,
) -> dict[str, Any]:
    """更新批次；勾选的「全员部门」/发起部门/授课人变化后重算名单快照并同步二级记录。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    updates = payload.model_dump(exclude_unset=True)
    if payload.status and payload.status not in ("进行中", "已完成"):
        raise HTTPException(422, "状态仅支持 进行中/已完成")
    if "assessment_method" in updates and updates["assessment_method"] not in (None, "", "问答", "笔试"):
        raise HTTPException(422, "考核方式仅支持 问答 / 笔试 / 不出考核材料")
    if "include_roles" in updates:
        # 请求字段叫 include_roles，列名是 level1_include_roles：直接 setattr 会写到
        # 一个不存在的属性上，勾选的角色类别一直改不动
        updates["level1_include_roles"] = _normalize_include_roles(updates.pop("include_roles"))
    # 2026-12-23 培训时间规则：一级面授钟点/双模式自学时间——只覆盖提交了的键（exclude_unset
    # 语义），起止配对校验按「提交值或库里现值」的生效对判，空串/空列表=清除
    if any(
        k in updates for k in
        ("level1_time_start", "level1_time_end", "level1_self_study_dates")
    ):
        try:
            eff_start = clean_time_of_day(
                updates.get("level1_time_start", batch.level1_time_start),
                "一级面授开始时间",
            )
            eff_end = clean_time_of_day(
                updates.get("level1_time_end", batch.level1_time_end), "一级面授结束时间",
            )
            validate_time_pair(eff_start, eff_end, "一级面授")
            eff_dates = normalize_self_study_dates(
                updates.get("level1_self_study_dates", batch.level1_self_study_dates)
            )
        except TrainingTimeValueError as e:
            raise HTTPException(422, str(e)) from e
        if "level1_time_start" in updates:
            updates["level1_time_start"] = eff_start
        if "level1_time_end" in updates:
            updates["level1_time_end"] = eff_end
        if "level1_self_study_dates" in updates:
            updates["level1_self_study_dates"] = (
                [d.isoformat() for d in eff_dates] if eff_dates else None
            )
    resync = (
        "level1_all_departments" in updates
        or "initiator_department" in updates
        or "level1_include_roles" in updates
        or "trainer_text" in updates
    )
    # review 14：一级日期改晚时，已有二级场次的日期不得早于新一级日期——登记/整批保存只挡
    # 「当时那一刻」，改完一级日期后违反规则的场次会原样留库、甚至直接写台账
    if "level1_date" in updates and updates["level1_date"] != batch.level1_date:
        new_level1 = updates["level1_date"]
        late_records = await _level2_sessions_before(session, batch, new_level1)
        if late_records:
            names = "、".join(
                f"「{r.department}·{r.session_name or '默认场次'}」" for r in late_records
            )
            raise HTTPException(
                422,
                f"以下场次的转训日期早于新的一级培训日期（{new_level1.isoformat()}）："
                f"{names}；请先调整这些场次的日期或改回一级日期",
            )
    for field, value in updates.items():
        setattr(batch, field, value)
    await session.flush()
    result = await _recompute_snapshot(session, batch) if resync else {
        "warnings": [], "level2_created": [], "level2_removed": [],
    }
    await session.refresh(batch)  # updated_at 带 onupdate，UPDATE 后过期，响应前显式刷新
    await session.commit()
    data = await _batch_detail_response(session, batch, hr_scope)
    data.update(result)
    return data


# ─── 年度计划明细 → 执行批次：培训主题 / 一级培训日期 / 授课人 ───

# 发起执行时从年度计划明细带到批次上的三项（一条明细=一场培训）：计划字段、批次字段、页面上的叫法
PLAN_BATCH_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("content_and_textbook", "subject", "培训主题"),
    ("confirm_date", "level1_date", "一级培训日期"),
    ("position_and_count", "trainer_text", "授课人"),
)


def plan_item_snapshot(item: AnnualTrainingPlanItem | None) -> dict[str, Any] | None:
    """批次关联的年度计划明细现在的值，随批次接口回给前端：页面据此提示「与年度计划不一致」。

    不筛 is_deleted（同 load_plan_item），但带上 is_deleted 让前端知道这条明细还在不在。
    """
    if item is None:
        return None
    return {
        "is_deleted": bool(item.is_deleted),
        "content_and_textbook": item.content_and_textbook,
        "confirm_date": item.confirm_date.isoformat() if item.confirm_date else None,
        "position_and_count": clean_trainer_text(item.position_and_count),
    }


def _plan_value_for_batch(plan_field: str, value: Any) -> Any:
    """计划明细的值换成批次上的写法：培训内容去首尾空白（发起弹窗存的也是 trim 过的）、
    培训师规整空白且没填=空（与发起执行时一样回落到明细）、日期原样。"""
    if plan_field == "content_and_textbook":
        return (value or "").strip()
    if plan_field == "position_and_count":
        return clean_trainer_text(value)
    return value


def _same_sync_value(plan_field: str, left: Any, right: Any) -> bool:
    """两个值算不算同一个：文本按去首尾空白后比（批次上没存按空串），日期直接比。"""
    if plan_field == "confirm_date":
        return bool(left == right)
    return bool((left or "").strip() == (right or "").strip())


def _sync_skip_reason(plan_field: str, value: Any, current: Any) -> str | None:
    """计划明细的这项能不能带到批次上；带不了返回原因（批次上原来的值保留）。"""
    if plan_field == "content_and_textbook":
        text = str(value)
        if not text:
            return "年度计划没填培训内容"
        if len(text) > 256:
            return "培训内容超过 256 字，作不了培训主题"
    if plan_field == "confirm_date" and value is None and current is not None:
        return "年度计划没填实施日期"
    if plan_field == "position_and_count" and value is None and current:
        return "年度计划没填培训师"
    return None


async def _level2_sessions_before(
    session: AsyncSession, batch: FactoryTrainingBatch, level1_date: date | None
) -> list[FactoryTrainingDeptRecord]:
    """批次下转训日期早于给定一级培训日期的二级场次（二级转训不得早于一级培训）；没给日期=没有。"""
    if level1_date is None:
        return []
    return list((await session.execute(
        select(FactoryTrainingDeptRecord).where(
            FactoryTrainingDeptRecord.is_deleted.is_(False),
            FactoryTrainingDeptRecord.batch_id == str(batch.id),
            FactoryTrainingDeptRecord.training_date.is_not(None),
            FactoryTrainingDeptRecord.training_date < level1_date,
        )
    )).scalars().all())


async def can_sync_linked_batches(session: AsyncSession, hr_scope: HrAccessContext) -> bool:
    """年度计划明细保存后，能不能顺手把已发起的执行批次同步过来。

    与执行页「同步年度计划」接口同一口径：权限码 培训管理 / 厂级培训 任一（那里的
    require_hr_access）+ 批次级操作的数据范围（_ensure_batch_manage_scope：全量，或解析得出部门）。
    只有年度计划权限的人改得了计划、改不了执行批次——计划明细照常保存，批次留给有权限的人同步。
    """
    from app.modules.hr.deps import has_any_permission

    if not (hr_scope.is_unrestricted or hr_scope.scoped_departments):
        return False
    return await has_any_permission(
        session, hr_scope.user, "hr:training:manage", "hr:training:factory",
    )


async def _sync_batch_with_plan_item(
    session: AsyncSession, batch: FactoryTrainingBatch, item: AnnualTrainingPlanItem,
    *, apply: bool = True,
) -> dict[str, Any]:
    """把年度计划明细的 培训内容 / 实施日期 / 培训师 带到批次上（培训主题 / 一级培训日期 / 授课人）。

    批次上这三项是发起执行那一刻从明细带过来的（发起弹窗里可以改），之前两处各存各的：明细改了，
    进入执行看到的还是发起时的值（2026-12-16 用户报「编辑页修改了厂级计划，进入执行以后信息匹配不上」）。
    口径（用户「两边不能同步吗」）：年度计划是源头，明细一保存（编辑弹窗 / 重传 Excel）这三项一律按
    明细现在的值——发起时在弹窗里另设的值同样被覆盖；执行页的「同步年度计划」是同一个动作，用来对齐存量。

    明细这一项空着的，不动批次上原来的值。带不过去的记进 skipped 并写明原因：明细这一项是空的、
    培训内容超过主题列的长度、新日期晚于已登记的二级场次（二级转训不得早于一级培训日期）——
    只跳过这一项、不报错，计划明细照常保存。返回 {"synced": [叫法…], "skipped": [{"field", "label", "reason"}]}。
    apply=False 只算不改（没有执行批次管理权限的人保存计划时，用来告诉页面哪些项没同步）。
    """
    synced: list[str] = []
    skipped: list[dict[str, str]] = []
    changes: dict[str, Any] = {}
    for plan_field, batch_field, label in PLAN_BATCH_FIELDS:
        new_value = _plan_value_for_batch(plan_field, getattr(item, plan_field))
        current = getattr(batch, batch_field)
        if batch_field == "trainer_text" and current is None:
            # 加这一列之前发起的批次没存授课人，页面回落显示计划明细的值——本来就是跟着计划走的；
            # 只比回落值的话永远判成「没变」：计划换了培训师，快照里的授课人标记 / 各部门二级培训师
            # 却还是发起时按旧培训师算的。明细有授课人就把它落到批次上、重算名单快照
            # （页面上看不出来变了什么，不报「已同步」）
            current = new_value
            if new_value:
                changes[batch_field] = new_value
        if _same_sync_value(plan_field, new_value, current):
            continue
        reason = _sync_skip_reason(plan_field, new_value, current)
        if reason is None and plan_field == "confirm_date":
            late_records = await _level2_sessions_before(session, batch, new_value)
            if late_records:
                names = "、".join(
                    f"「{r.department}·{r.session_name or '默认场次'}」" for r in late_records[:3]
                )
                more = f" 等 {len(late_records)} 个场次" if len(late_records) > 3 else ""
                reason = (
                    f"二级场次 {names}{more}的转训日期早于 {new_value.isoformat()}，"
                    "先把它们的转训日期改到这一天或之后"
                )
        if reason is not None:
            skipped.append({"field": batch_field, "label": label, "reason": reason})
            continue
        changes[batch_field] = new_value
        synced.append(label)
    if changes and apply:
        for field, value in changes.items():
            setattr(batch, field, value)
        if "trainer_text" in changes:
            # 授课人变了要重算名单快照：名单里的授课人标记、各部门的二级培训师跟着变
            await _recompute_snapshot(session, batch)
        await session.flush()
        # updated_at 带 onupdate，UPDATE 后过期，响应前显式刷新（同 update_batch）
        await session.refresh(batch)
    return {"synced": synced, "skipped": skipped}


# 没有执行批次管理权限的人保存年度计划时，本该同步的项报成「未同步」的原因
_NO_BATCH_SYNC_PERMISSION = "没有培训执行批次的管理权限，这次没有同步到培训执行；请有权限的人在培训执行页点「同步年度计划」"


async def sync_linked_batch_from_plan_item(
    session: AsyncSession, item: AnnualTrainingPlanItem, hr_scope: HrAccessContext,
) -> dict[str, Any] | None:
    """年度计划明细保存后（编辑弹窗 / 重传 Excel），把 培训主题 / 一级培训日期 / 授课人 按明细带到已发起的执行批次。

    一条明细只有一个批次，按 plan_item_id 找未删除的那个；没发起过执行返回 None。
    改执行批次要批次管理权限（口径同执行页「同步年度计划」，见 can_sync_linked_batches）：
    只有年度计划权限的人保存时批次一行不动，本来会同步的项放进 skipped 并写明原因。
    """
    batch = (await session.execute(
        select(FactoryTrainingBatch).where(
            FactoryTrainingBatch.plan_item_id == str(item.id),
            FactoryTrainingBatch.is_deleted == False,  # noqa: E712
        )
    )).scalar_one_or_none()
    if batch is None:
        return None
    if await can_sync_linked_batches(session, hr_scope):
        return await _sync_batch_with_plan_item(session, batch, item)
    would = await _sync_batch_with_plan_item(session, batch, item, apply=False)
    field_of = {label: batch_field for _, batch_field, label in PLAN_BATCH_FIELDS}
    return {
        "synced": [],
        "skipped": [
            *would["skipped"],
            *(
                {"field": field_of[label], "label": label, "reason": _NO_BATCH_SYNC_PERMISSION}
                for label in would["synced"]
            ),
        ],
    }


async def sync_batch_with_plan_item(
    session: AsyncSession, hr_scope: HrAccessContext, batch_id: str
) -> dict[str, Any]:
    """执行页「同步年度计划」：培训主题 / 一级培训日期 / 授课人 全部按关联明细现在的值覆盖。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    item = await load_plan_item(session, batch.plan_item_id)
    if item is None or item.is_deleted:
        raise HTTPException(422, "这场培训没有可同步的年度计划明细（发起时没带，或明细已删除）")
    result = await _sync_batch_with_plan_item(session, batch, item)
    await session.commit()
    data = await _batch_detail_response(session, batch, hr_scope)
    data["plan_sync"] = result
    return data


async def delete_batch(session: AsyncSession, hr_scope: HrAccessContext, batch_id: str) -> None:
    """删除厂级培训批次（软删），各部门二级记录一并软删；全厂性质动作。"""
    _ensure_batch_manage_scope(hr_scope, factory_wide=True)
    batch = await get_batch_or_404(session, batch_id)
    batch.is_deleted = True
    records = await _list_records(session, batch_id)
    for record in records:
        record.is_deleted = True
    await session.commit()


async def refresh_batch_roster(
    session: AsyncSession, hr_scope: HrAccessContext, batch_id: str
) -> dict[str, Any]:
    """按当前名单/角色配置重新合成一级名单（保留手动补充），并同步二级记录。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    result = await _recompute_snapshot(session, batch)
    await session.refresh(batch)  # updated_at 过期列显式刷新（同 update_batch）
    await session.commit()
    data = await _batch_detail_response(session, batch, hr_scope)
    data.update(result)
    return data


def _ensure_new_numbers_visible(
    hr_scope: HrAccessContext,
    new_numbers: set[str], existing_numbers: set[str], action: str,
) -> None:
    """品种限定下按人操作的前置校验：这次操作「新带进来」的人必须都在可见工号集里。

    按增量校验而不是全量：名单快照是部门级产物（HR 可能早已移出/补充过品种限定
    用户不可见的人），全量校验会让别人此前的操作卡死本次保存。只拦新增。
    """
    visible = hr_scope.visible_employee_numbers
    if visible is None:
        return
    blocked = sorted({n for n in new_numbers if n and n not in existing_numbers} - visible)
    if blocked:
        raise HTTPException(
            403, f"数据范围限制：本次{action}的人员中有 {len(blocked)} 人不在授权品种关联范围内"
        )


async def set_batch_extras(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    batch_id: str,
    payload: Level1ExtrasBody,
) -> dict[str, Any]:
    """规则名单之外手动补人（如勾选遗漏部门的关键人员）；保存后并入快照。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    _ensure_new_numbers_visible(
        hr_scope,
        {str(e.get("employee_number") or "").strip() for e in payload.extras},
        {str(e.get("employee_number") or "").strip() for e in batch.level1_extras or []},
        "补充进一级名单",
    )
    # 品种限定下的保存不能覆盖对方品种补进来的人（2026-12-21 口径）：编辑器不可见、
    # 本次提交里没有的存量补充原样保留（补充名单是跨部门的，不做部门池校验）
    batch.level1_extras = [
        *(payload.extras or []),
        *preserve_invisible_rows(
            batch.level1_extras,
            {str(e.get("employee_number") or "").strip() for e in payload.extras},
            hr_scope.visible_employee_numbers,
        ),
    ]
    # 补进来 = 这个人要参加：之前移出过的不再算移出（两个名单互斥，以最后一次操作为准）
    added = {str(e.get("employee_number") or "").strip() for e in payload.extras} - {""}
    if added:
        batch.level1_exclusions = [
            x for x in batch.level1_exclusions or []
            if str(x.get("employee_number") or "") not in added
        ]
    await session.flush()
    result = await _recompute_snapshot(session, batch)
    await session.refresh(batch)  # updated_at 过期列显式刷新（同 update_batch）
    await session.commit()
    data = await _batch_detail_response(session, batch, hr_scope)
    data["warnings"] = result["warnings"]
    return data


async def set_batch_exclusions(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    batch_id: str,
    payload: Level1ExclusionsBody,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把这场培训不需要的人移出一级名单；保存后二级记录跟着重算，返回 (批次详情, 移出名单)。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    exclusions = normalize_exclusions(payload.exclusions)
    _ensure_new_numbers_visible(
        hr_scope,
        {x["employee_number"] for x in exclusions},
        {str(x.get("employee_number") or "").strip() for x in batch.level1_exclusions or []},
        "移出一级名单",
    )
    # 品种限定下的保存不能覆盖对方品种移出的人（2026-12-21 口径）：编辑器不可见的存量
    # 移出原样保留，否则保存会把对方移出的人「恢复」回名单（改动了别人的信息）
    exclusions = [
        *exclusions,
        *preserve_invisible_rows(
            batch.level1_exclusions,
            {x["employee_number"] for x in exclusions},
            hr_scope.visible_employee_numbers,
        ),
    ]
    missing = [x for x in exclusions if not x["name"]]
    if missing:
        profiles = {p.employee_number: p for p in await load_active_profiles(session)}
        for item in exclusions:
            profile = profiles.get(item["employee_number"])
            if not item["name"] and profile:
                item["name"] = profile.name
    apply_exclusions_to_batch(batch, exclusions)
    await session.flush()
    result = await _recompute_snapshot(session, batch)
    await session.refresh(batch)
    await session.commit()
    data = await _batch_detail_response(session, batch, hr_scope)
    data["warnings"] = result["warnings"]
    return data, exclusions


async def set_batch_questions(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    batch_id: str,
    payload: BatchQuestionsBody,
) -> dict[str, Any]:
    """保存考核题目（一级材料的考核材料与考核矩阵共用这套题）；传全量题目，空列表=清除。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    batch.assessment_questions = normalize_questions(payload.questions)
    await session.flush()
    await session.refresh(batch)
    await session.commit()
    return await _batch_detail_response(session, batch, hr_scope)


def _clean_full_score_names(names: list[Any] | None, allowed: set[str]) -> list[str]:
    """满分名单规整：去首尾空格、去空、去重，只留本场名单里的人。

    清空存空列表 []——JSON 列直接赋 None 会存成 JSON null（不是 SQL NULL），读起来多一层判断。
    """
    return [
        n for n in dict.fromkeys(str(name or "").strip() for name in names or [])
        if n and n in allowed
    ]


async def set_batch_full_scores(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    batch_id: str,
    payload: FullScoreNamesBody,
) -> dict[str, Any]:
    """保存一级问答记录表的满分名单（12-16 用户「满分设置」）：传全量名单，空列表=清除。

    只留一级名单（学员）里的人——记录表上只有他们。保存时不立即重新定稿：下一次生成
    一级材料或写台账时按新名单重新定稿（qa_auto_scores.ensure_stored_score_rows 认指纹），
    已印出去的旧记录表不受影响。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    allowed = {str(row.get("name") or "").strip() for row in await batch_trainees(session, batch)}
    names = _clean_full_score_names(payload.names, allowed)
    # 品种限定下的保存不能覆盖对方品种的满分名单（2026-12-21 口径）：一级名单里仍存在、
    # 但编辑器不可见的人的名字原样保留
    visible_names = {
        str(row.get("name") or "").strip()
        for row in mask_person_rows(await batch_trainees(session, batch), hr_scope.visible_employee_numbers)
    }
    batch.level1_full_score_names = [
        *names,
        *[n for n in batch.level1_full_score_names or [] if n in allowed and n not in visible_names],
    ]
    await session.commit()
    # UPDATE 后 re-fetch（异步铁律）：updated_at 是 onupdate 列，重新 select 才带回新值
    batch = await get_batch_or_404(session, batch_id)
    return await _batch_detail_response(session, batch, hr_scope)


async def get_batch_question_pool(session: AsyncSession, batch_id: str) -> dict[str, Any]:
    """二级转训选题的题目池：批次上存的那套题 + 和这场培训关联的题库题，批次那套优先。

    关联题库 = 关联到这场培训的年度计划明细的题库，或主题与这场培训一致的题库
    （口径见 question_bank.linked_conditions）——上传题库时主题选的是这条计划，二级就能看到。
    """
    batch = await get_batch_or_404(session, batch_id)
    # factory_training_materials 顶部反向 import 本模块，顶层导入会循环失败，保持函数内延迟导入
    from app.modules.hr.service.factory_training_materials import batch_questions
    from app.modules.hr.service.question_bank import linked_bank_rows

    pool: dict[str, dict[str, Any]] = {}
    for q in batch_questions(batch):
        pool.setdefault(question_text(q), q)
    rows = await linked_bank_rows(session, batch.plan_item_id, batch.subject)
    for row in rows:
        bank_question = normalize_question({
            "question": row.question,
            "answer": row.answer or "",
            "source": row.source or "题库",
            "file_no": row.file_no,
        })
        if bank_question:
            # 题库题带上所属题库的主题：二级弹窗按它标出哪些是和计划关联的题库里的题
            bank_question["subject"] = row.subject
            pool.setdefault(question_text(bank_question), bank_question)
    return {
        "subject": batch.subject,
        "questions": list(pool.values()),
    }


async def get_batch_coverage(
    session: AsyncSession, batch_id: str, visible: frozenset[str] | None = None,
) -> dict[str, Any]:
    """全厂覆盖核查：在职名单对比 一级名单∪各部门二级名单，返回未覆盖人员（漏训点名）。

    品种限定下展示只出可见工号的人（计算仍全厂口径），visible 由 API 层传当前用户的可见集。"""
    batch = await get_batch_or_404(session, batch_id)
    coverage = await compute_coverage(session, batch, visible=visible)
    return coverage


# ─── 二级转训记录 ───


def _ensure_department_in_scope(hr_scope: HrAccessContext, department: str) -> None:
    """按部门归属校验数据范围（建场次前还没有记录对象），越界抛 403。"""
    if hr_scope.is_unrestricted:
        return
    if not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    if department not in hr_scope.scoped_departments:
        raise ForbiddenException(f"数据范围限制：仅可操作授权部门记录（{department}）")


def _clean_session_name(value: str | None) -> str | None:
    """场次名称规整：去首尾空格，空串归一成 None（=默认场次）。"""
    cleaned = (value or "").strip()
    return cleaned[:64] or None


async def _ensure_session_name_available(
    session: AsyncSession,
    batch_id: str,
    department: str,
    session_name: str | None,
    exclude_record_id: Any = None,
) -> str | None:
    """同部门场次名唯一性：至多一条空场次名（默认场次），具名场次不重名。返回规整后的名称。"""
    name = _clean_session_name(session_name)
    siblings = (
        await session.execute(
            select(FactoryTrainingDeptRecord).where(
                FactoryTrainingDeptRecord.is_deleted == False,  # noqa: E712
                FactoryTrainingDeptRecord.batch_id == str(batch_id),
                FactoryTrainingDeptRecord.department == department,
            )
        )
    ).scalars().all()
    for other in siblings:
        if exclude_record_id is not None and str(other.id) == str(exclude_record_id):
            continue
        if other.session_name == name:
            label = name or "默认场次（空场次名）"
            raise HTTPException(422, f"「{department}」已有{label}，换一个场次名称")
    return name


_BATCH_NUMERALS = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十",
                   "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十"]


def _auto_session_names(rows: Sequence[Any], taken: set[str] | None = None) -> None:
    """多场时自动补场次名：最多留第一条空场次名（默认场次），其余空名按「第一批/第二批…」
    顺延补名（跳过已被占用的名字）。「不同日期自动对应不同场次」——弹窗不填场次名，
    名字只用于材料 zip 的场次文件夹与表格展示。taken：已被占用的名字（2026-12-22：含
    看不见的对方品种存活场次——互相看不见但同部门场次名不让共存，自动编号要让位）。"""
    if len(rows) <= 1:
        return
    used = {n for n in (_clean_session_name(getattr(r, "session_name", None)) for r in rows) if n}
    used |= {n for n in (taken or ()) if n}
    first_empty_kept = False
    auto_i = 0
    for row in rows:
        if _clean_session_name(row.session_name):
            continue
        if not first_empty_kept:
            first_empty_kept = True  # 第一条空名保持默认场次（存量记录就是这个形态）
            continue
        while auto_i < len(_BATCH_NUMERALS) and f"第{_BATCH_NUMERALS[auto_i]}批" in used:
            auto_i += 1
        if auto_i >= len(_BATCH_NUMERALS):
            raise HTTPException(422, "场次太多啦（超过 20 场），请手动给场次命名")
        name = f"第{_BATCH_NUMERALS[auto_i]}批"
        auto_i += 1
        used.add(name)
        row.session_name = name


async def _department_roster_rows(
    session: AsyncSession, hr_scope: HrAccessContext, department: str,
) -> list[dict[str, str]]:
    """部门「全量人员」池（不按品种过滤）：培训名单该部门在册在岗人员，
    这条授权里指定的人员算这个部门的成员一并带上。

    review 4：不加 status == "在职"——模块统一出席口径 attendee_conditions
    是「非离职、非待审批，且员工状态在岗」，试用期/产假复岗等非「在职」状态的
    在岗人员也必须进全量名单，否则二级转训系统性漏人。
    """
    rows = (
        await session.execute(
            select(TrainingRosterProfile.employee_number, TrainingRosterProfile.name).where(
                TrainingRosterProfile.is_deleted == False,  # noqa: E712
                hr_scope.department_member_condition(
                    department,
                    department_column=TrainingRosterProfile.department,
                    number_column=TrainingRosterProfile.employee_number,
                ),
                *attendee_conditions(),
            )
        )
    ).all()
    out: list[dict[str, str]] = []
    for number, name in rows:
        number = str(number or "").strip()
        if not number:
            continue
        out.append({"employee_number": number, "name": str(name or "").strip()})
    return out


async def _department_all_trainees(
    session: AsyncSession, hr_scope: HrAccessContext, department: str,
) -> list[dict[str, str]]:
    """部门「全量人员」（品种限定下只取可见工号）：取人环节的收窄口径，见 _department_roster_rows。"""
    visible = hr_scope.visible_employee_numbers
    return [
        row for row in await _department_roster_rows(session, hr_scope, department)
        if visible is None or row["employee_number"] in visible
    ]


async def sync_dept_sessions(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    batch_id: str,
    payload: DeptSessionsSyncBody,
) -> dict[str, Any]:
    """登记弹窗的培训场次整批保存：一个部门的全部场次按「日期 + 标签/单独点人/全量」行式一次落库（增/改/删）。

    每行一个场次（日期不同即不同场次，场次名留空由服务端自动命名）：带 record_id=改已有场，
    不带=新建（默认培训师同 create_record）；提交列表里没有的已有场次按「待转训 + 没写台账 +
    无附件」口径软删，删不动的 422 报出场次名。人员三选一（2026-12-22 起标签与单独点人可混合，
    取并集）：行有标签 = personnel_by_classifications 取人；行有 manual_employee_numbers = 从
    该部门全量人员（在册在职在岗，品种限定取可见工号）里点选的人，名单外的工号直接剔除并
    计数回报（trainees_missing；已参加一级/授课人同样不可点选）；两者都有 = 并集去重；两者都空 =
    部门全量人员——都按二级学员口径清洗（剔一级∪授课人、去重）后快照进 trainees，同保存时快照
    口径，名单后续变化不影响已保存的场次；标签存进 classification_tags、点选快照存进
    manual_personnel 供回显。日期沿用登记口径：一级日期没填不让填、不得早于一级。返回批次详情
    + trainees_dropped（被剔除人数）+ trainees_missing（点选无效人数）。
    """
    batch = await get_batch_or_404(session, batch_id)
    _ensure_department_in_scope(hr_scope, payload.department)
    dept_plan = (batch.level1_meta or {}).get("dept_plan") or {}
    plan = dept_plan.get(payload.department)
    if not plan or plan.get("mode") != "level2":
        raise HTTPException(422, f"「{payload.department}」不在这一批的二级转训部门里，不能安排场次")

    existing = list(
        (
            await session.execute(
                select(FactoryTrainingDeptRecord).where(
                    FactoryTrainingDeptRecord.is_deleted == False,  # noqa: E712
                    FactoryTrainingDeptRecord.batch_id == str(batch.id),
                    FactoryTrainingDeptRecord.department == payload.department,
                )
            )
        ).scalars().all()
    )
    by_id = {str(r.id): r for r in existing}
    # 登记认领分桶（2026-12-24 口径，取代 12-22 的品种场次屏蔽）：其他受限管理员认领的
    # 场次在本接口里看不见也碰不得——提交不能带它们、乐观锁不比对它们、删除跳过它们、
    # 场次名要给它们让位；公共场次（空壳/全量登记的/存量无归属的）照常可操作
    visible_ids = {
        str(r.id)
        for r in await records_claim_visible(session, hr_scope, existing)
    }
    submitted: dict[str, DeptSessionRow] = {}
    for row in payload.sessions:
        if row.record_id:
            rid = str(row.record_id)
            if rid not in by_id:
                raise HTTPException(404, f"场次记录不存在或不属于「{payload.department}」")
            if rid not in visible_ids:
                raise ForbiddenException("该场次由其他培训管理员登记，不能在分场次安排里提交它")
            if rid in submitted:
                raise HTTPException(422, "同一条场次记录在列表里出现了两次")
            submitted[rid] = row
        if row.status and row.status not in ("待转训", "已完成"):
            raise HTTPException(422, "状态仅支持 待转训/已完成")
        if row.training_date is not None:
            if not batch.level1_date:
                raise HTTPException(422, "一级培训日期还没填：先在批次上填一级培训日期，才能安排场次日期")
            if row.training_date < batch.level1_date:
                raise HTTPException(
                    422, f"二级转训日期不能早于一级培训日期（{batch.level1_date.isoformat()}）"
                )
        # 面授钟点（2026-12-23 培训时间规则）：HH:mm 校验、结束不早于开始；纯自学传了也照存
        # （材料按培训方式决定用不用，见 build_level2_documents）
        try:
            clean_time_of_day(row.time_start, f"「{payload.department}」场次的面授开始时间")
            clean_time_of_day(row.time_end, f"「{payload.department}」场次的面授结束时间")
            validate_time_pair(
                clean_time_of_day(row.time_start, ""), clean_time_of_day(row.time_end, ""),
                f"「{payload.department}」场次的面授",
            )
        except TrainingTimeValueError as e:
            raise HTTPException(422, str(e)) from e

    # 双模式部门级自学时间（2026-12-23）：套用到操作人可见的全部场次行——各管理员可见的
    # 场次互不重叠（自己的+公共的），各存各的、互不覆盖（12-23 用户口径「按操作人归口」）；
    # 只写进材料，不触发任何场次功能
    try:
        dept_self_study = normalize_self_study_dates(payload.self_study_dates)
    except TrainingTimeValueError as e:
        raise HTTPException(422, str(e)) from e
    dept_self_study_json = [d.isoformat() for d in dept_self_study] if dept_self_study else None

    # 删除：不在提交列表里的场次（2026-12-23 用户：培训师登记错了要能整场删掉，连带已写入的
    # 二级台账、定稿成绩一并清除——软删留痕；附件字段已无写入路径，不再当删除门槛）。
    # 整批替换的「列表外即删」只作用于自己看得见的场次——其他管理员的场次看不见也删不得，
    # 原样保留（2026-12-22 起的机制，12-24 起判定源换成登记认领：一次保存绝不能把别人的登记清掉）
    deletable: list[FactoryTrainingDeptRecord] = []
    for r in existing:
        if str(r.id) in submitted or str(r.id) not in visible_ids:
            continue
        deletable.append(r)
    deleted_ids = {str(r.id) for r in deletable}

    # 场次名同部门内唯一（DB 部分唯一索引）：新建/改名行不能撞上存活的兄弟场次——含其他
    # 管理员的存活场次（互相看不见但同名不让共存）；本次要删的会被清掉、不构成冲突
    survivor_names: dict[str, str | None] = {
        str(r.id): _clean_session_name(r.session_name)
        for r in existing
        if str(r.id) not in deleted_ids
    }

    # 自动命名（多场时给空名行补「第一批…」），再做提交列表内的场次名唯一性校验。
    # 自动编号要让位给看不见的存活场次的名字——两个管理员各自补「第一批」会撞唯一索引
    _auto_session_names(payload.sessions, taken={
        name for rid, name in survivor_names.items() if rid not in submitted and name
    })
    seen_names: dict[str | None, str] = {}
    for row in payload.sessions:
        name = _clean_session_name(row.session_name)
        label = name or "默认场次（空场次名）"
        if name in seen_names:
            raise HTTPException(422, f"「{payload.department}」的场次名称「{label}」在列表里重复了，换一个")
        seen_names[name] = label

    # 撞上存活场次的占名给明确提示，而不是落进唯一索引 IntegrityError（撞的多半是其他
    # 管理员的场次——看不见但名字不让共存，提示里带语境）。占名按提交后的视图算：
    # 改名行会释放旧名，同批的新增行可以复用
    names_after: dict[str, str | None] = {
        rid: name for rid, name in survivor_names.items() if rid not in submitted
    }
    for row in payload.sessions:
        if row.record_id:
            names_after[str(row.record_id)] = _clean_session_name(row.session_name)
    for row in payload.sessions:
        name = _clean_session_name(row.session_name)
        own_id = str(row.record_id) if row.record_id else None
        for rid, other_name in names_after.items():
            if rid == own_id or other_name != name:
                continue
            label = name or "默认场次（空场次名）"
            if rid in visible_ids:
                raise HTTPException(422, f"「{payload.department}」已有{label}，换一个场次名称")
            raise HTTPException(
                422,
                f"「{payload.department}」已有{label}——可能是其他培训管理员登记的同名场次"
                "（登记记录互相独立），请给您的场次换个名称",
            )

    # 乐观锁（review 5）：弹窗打开后该部门场次被改过（含别人新加的一场）就拒绝，避免静默覆盖/误删。
    # 只比对看得见的场次：前端 opened_at 基线只从可见场次算，其他管理员的保存
    # 不该把自己误判成「他处变更」
    if payload.opened_at is not None:
        for r in existing:
            if str(r.id) not in visible_ids:
                continue
            if r.updated_at is not None and r.updated_at > payload.opened_at:
                raise HTTPException(
                    422, "分场次安排已在他处变更（有场次被新增或修改），请关闭弹窗重新打开后再保存"
                )

    trainees_dropped = 0
    trainees_missing = 0
    excluded = await non_trainee_numbers(session, batch)
    # 部门全量人员池（全量行、手动点选的解析都要用它）：第一次用到时取一次
    dept_pool: list[dict[str, str]] | None = None

    async def _pool() -> list[dict[str, str]]:
        nonlocal dept_pool
        if dept_pool is None:
            dept_pool = await _department_all_trainees(session, hr_scope, payload.department)
        return dept_pool
    default_trainers = cascade_trainers_for(batch.level1_roster or [], payload.department)
    # 二级培训师是部门级字段（弹窗里改一次套用到该部门全部场次）：校验口径同 update_record
    dept_trainers = default_trainers
    if payload.trainers is not None:
        trainers = normalize_trainers(payload.trainers)
        level1_numbers = effective_level1_numbers(batch)
        roster_names = {
            str(r.get("employee_number") or ""): str(r.get("name") or "")
            for r in batch.level1_roster or []
        }
        if any(t["employee_number"] not in level1_numbers for t in trainers):
            raise HTTPException(
                422, "二级培训师须已参加一级培训（不在一级名单中，可先在批次详情手动补充）"
            )
        for trainer in trainers:
            trainer["name"] = trainer["name"] or roster_names.get(trainer["employee_number"], "")
        dept_trainers = trainers
    for row in payload.sessions:
        name = _clean_session_name(row.session_name)
        tags = [str(t or "").strip() for t in row.classification_tags or []]
        tags = [t for t in tags if t]
        record = by_id[str(row.record_id)] if row.record_id else None
        # 认领判定基线（2026-12-24）：已有行是不是还没登记过的空壳——必须在套用本次改动前取
        was_placeholder = (
            record is not None
            and record.created_by is None
            and _record_is_placeholder(record)
        )
        # 2026-12-25 用户「做错可纠」：已完成/已写台账的场次也开放修改（场次名/日期/钟点/名单），
        # 重写台账时旧台账行按场次全量覆盖（write_ledgers_for_record 先清后写）。
        # 带附件的场次名单保留原快照不重算（附件是上传的名单证据，重算会与附件对不上）。
        keep_roster = record is not None and bool(record.attachment_key)
        if record is None:
            record = FactoryTrainingDeptRecord(
                batch_id=str(batch.id),
                department=payload.department,
                session_name=name,
                trainers=dept_trainers,
                trainer_employee_number=(
                    dept_trainers[0]["employee_number"] if dept_trainers else None
                ),
                trainer_name=dept_trainers[0]["name"] if dept_trainers else None,
                status="待转训",
                # 弹窗里新增的场次是操作人主动发起的（2026-12-24 认领口径）：受限管理员
                # 登记的归自己、其他管理员不可见；全量账号登记的恒公共（claim_new_session）
                created_by=claim_new_session(hr_scope),
            )
            session.add(record)
        else:
            record.session_name = name
            record.trainers = dept_trainers
            record.trainer_employee_number = (
                dept_trainers[0]["employee_number"] if dept_trainers else None
            )
            record.trainer_name = dept_trainers[0]["name"] if dept_trainers else None
        record.training_date = row.training_date
        # 面授钟点（2026-12-23）：空串=清除；部门级自学时间同培训师套用到该部门全部可见场次
        record.time_start = row.time_start or None
        record.time_end = row.time_end or None
        record.self_study_dates = dept_self_study_json
        if row.status:
            record.status = row.status
        if keep_roster:
            # 带名单附件的场次保留名单/分类标签原快照（附件是上传的名单证据，重算会与附件对不上）
            continue
        stored_tags = [str(t or "").strip() for t in record.classification_tags or []]
        stored_tags = [t for t in stored_tags if t]
        current_creator = hr_scope.user.name or hr_scope.user.employee_no or ""
        if stored_tags and tags != stored_tags:
            # 跨账号改标签拦截（2026-12-22）：原标签不是当前账号创建的不能改（含取消勾选落全量）
            # （分类按创建人隔离；存量行没记 creator 时按「原标签在当前账号拉不到人」兜底判）
            foreign = (
                record.classification_creator is not None
                and record.classification_creator != current_creator
            )
            if not foreign and record.classification_creator is None:
                resolved_stored = await personnel_by_classifications(
                    session, hr_scope, stored_tags
                )
                foreign = not resolved_stored
            if foreign:
                raise HTTPException(
                    422,
                    f"该场次原标签「{'、'.join(stored_tags)}」由其他账号创建（分类按创建人隔离），"
                    "当前账号不能修改：请用创建该标签的账号操作，或新增场次重新安排",
                )
        if tags:
            if stored_tags:
                # 标签未改动（2026-12-22）：保留原标签快照不重新解析——跨账号同名标签
                # 不会悄悄把名单替换成当前账号标签的人；单独点选仍按本次提交重算
                stored_manual = (
                    record.manual_personnel if isinstance(record.manual_personnel, list) else []
                )
                manual_stored_numbers = {
                    str(p.get("employee_number") or "").strip() for p in stored_manual
                }
                tag_people = [
                    p for p in (record.trainees or [])
                    if isinstance(p, dict)
                    and str(p.get("employee_number") or "").strip() not in manual_stored_numbers
                ]
                people = list(tag_people)
                record.classification_tags = tags  # 与存储值相同
            else:
                # 新行：按标签正常解析并记下解析账号
                people = await personnel_by_classifications(session, hr_scope, tags)
                # 品种限定兜底：标签带出来的人也必须在可见工号集里（接口本身已过滤，双保险）
                _ensure_new_numbers_visible(
                    hr_scope,
                    {str(p.get("employee_number") or "").strip() for p in people},
                    {str(t.get("employee_number") or "").strip() for t in record.trainees or []},
                    "按分类带入二级学员",
                )
                record.classification_tags = tags
                record.classification_creator = current_creator
        else:
            people = []
            record.classification_tags = None
            record.classification_creator = None
        # 单独点选（2026-12-22）：从该部门全量人员池里解析姓名；一级∪授课人不可当二级学员，
        # 解析时一并剔除（池里没有的工号——离职/调走/不在本部门/已参加一级——计数回报）
        manual_numbers = [str(n or "").strip() for n in row.manual_employee_numbers or []]
        manual_numbers = [n for n in manual_numbers if n]
        manual_people: list[dict[str, Any]] = []
        if manual_numbers:
            by_number = {
                p["employee_number"]: p["name"]
                for p in await _pool()
                if p["employee_number"] not in excluded
            }
            for number in manual_numbers:
                name = by_number.get(number)
                if name:
                    manual_people.append({"employee_number": number, "name": name})
                else:
                    trainees_missing += 1
        if tags or manual_numbers:
            people = [*people, *manual_people]
            if not people:
                raise HTTPException(
                    422,
                    f"该场次点选的 {len(manual_numbers)} 个工号都不在部门在岗人员池里"
                    "（已离职/调走/不在本部门/已参加一级），未保存任何人员",
                )
        else:
            # 标签和单独点选都没有 = 全量人员：该部门在册在职在岗（品种限定下只取可见工号）
            people = await _pool()
        seen: set[str] = set()
        cleaned: list[dict[str, Any]] = []
        for p in people:
            number = str(p.get("employee_number") or "").strip()
            if not number or number in excluded or number in seen:
                trainees_dropped += 1
                continue
            seen.add(number)
            cleaned.append({
                "employee_number": number,
                "name": str(p.get("name") or "").strip(),
            })
        # 编辑器不可见且仍在部门有效池里的人原样保留（离职/调走的不受限保存本来也会剔除）；
        # 点选快照与最终名单同一口径（2026-12-22）
        if hr_scope.visible_employee_numbers is not None:
            existing_manual = (
                record.manual_personnel if isinstance(record.manual_personnel, list) else []
            )
            if existing_manual or record.trainees:
                pool = await _department_roster_rows(session, hr_scope, payload.department)
                manual_people = [
                    *manual_people,
                    *preserve_invisible_rows(
                        existing_manual,
                        {p["employee_number"] for p in manual_people},
                        hr_scope.visible_employee_numbers,
                        valid_numbers={r["employee_number"] for r in pool},
                    ),
                ]
                cleaned = [
                    *cleaned,
                    *preserve_invisible_rows(
                        record.trainees,
                        {r["employee_number"] for r in cleaned},
                        hr_scope.visible_employee_numbers,
                        valid_numbers={r["employee_number"] for r in pool},
                    ),
                ]
        # JSON 列直接存列表（SQLAlchemy 自动序列化），与 trainees/classification_tags 同口径
        record.manual_personnel = manual_people or None
        record.trainees = cleaned
        # 空壳 → 有内容的首次保存即认领（2026-12-24 口径）：这场从公共变成自己名下的
        # 登记，其他受限管理员从此看不见它。全量账号登记的不认领（claim_new_session
        # 返回 None，场次恒公共）；编辑公共已登记场次不夺归属（was_placeholder 只对空壳为真）
        if was_placeholder and not _record_is_placeholder(record):
            record.created_by = claim_new_session(hr_scope)
    # 连带删除（2026-12-23 用户）：场次软删时把它写过的二级台账一并软删（定稿成绩在行上，
    # 随行软删留痕；台账行 source_id 记的是 record.id 文本，等值匹配即可）
    deleted_ledgers = 0
    for r in deletable:
        r.is_deleted = True
        if r.ledgers_written_at:
            result = await session.execute(
                update(TrainingLedger)
                .where(
                    TrainingLedger.source_type == "factory_l2",
                    TrainingLedger.source_id == str(r.id),
                    TrainingLedger.is_deleted == False,  # noqa: E712
                )
                .values(is_deleted=True)
            )
            deleted_ledgers += result.rowcount if isinstance(result, CursorResult) else 0
    try:
        await session.commit()
    except IntegrityError:
        # review 11 的部分唯一索引：并发保存撞「同部门场次名唯一」时转 422，不吐 500
        await session.rollback()
        raise HTTPException(422, "保存冲突：同部门出现了重名场次（可能与他人同时保存），请刷新后重试")
    data = await _batch_detail_response(session, batch, hr_scope)
    data["trainees_dropped"] = trainees_dropped
    data["trainees_missing"] = trainees_missing
    data["deleted"] = {"sessions": len(deletable), "ledgers": deleted_ledgers}
    return data


async def update_record(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    batch_id: str,
    record_id: str,
    payload: FactoryRecordUpdateBody,
) -> dict[str, Any]:
    """改二级培训师/转训日期/名单/状态/场次名。二级培训师须已参加一级培训；名单按工号去重并剔一级人员；
    转训日期不得早于一级培训日期（一级日期没填的不让登记）；场次名同部门内唯一、空串=默认场次。"""
    batch = await get_batch_or_404(session, batch_id)
    record = await get_record_or_404(session, batch_id, record_id)
    _ensure_record_in_scope(hr_scope, record)
    await _ensure_record_session_visible(session, hr_scope, record)
    # 认领判定基线（2026-12-24）：单场编辑同样在「空壳 → 有内容」的首次保存时认领
    was_placeholder = record.created_by is None and _record_is_placeholder(record)
    updates = payload.model_dump(exclude_unset=True)
    if payload.status and payload.status not in ("待转训", "已完成"):
        raise HTTPException(422, "状态仅支持 待转训/已完成")
    # 二级转训日期不得早于一级培训日期；一级日期还没填的不让登记（先填一级日期）
    if payload.training_date is not None:
        if not batch.level1_date:
            raise HTTPException(422, "一级培训日期还没填：先在批次上填一级培训日期，才能登记二级转训日期")
        if payload.training_date < batch.level1_date:
            raise HTTPException(
                422, f"二级转训日期不能早于一级培训日期（{batch.level1_date.isoformat()}）"
            )
    # 场次改名：空串=改回默认场次；同部门内默认/具名各自唯一
    if "session_name" in updates:
        updates["session_name"] = await _ensure_session_name_available(
            session, batch_id, record.department, updates.get("session_name"),
            exclude_record_id=record.id,
        )
    level1_numbers = effective_level1_numbers(batch)
    roster_names = {
        str(row.get("employee_number") or ""): str(row.get("name") or "")
        for row in batch.level1_roster or []
    }
    if payload.trainers is not None:
        trainers = normalize_trainers(payload.trainers)
        if any(t["employee_number"] not in level1_numbers for t in trainers):
            raise HTTPException(
                422, "二级培训师须已参加一级培训（不在一级名单中，可先在批次详情手动补充）"
            )
        for trainer in trainers:
            trainer["name"] = trainer["name"] or roster_names.get(trainer["employee_number"], "")
        updates["trainers"] = trainers
        updates["trainer_employee_number"] = trainers[0]["employee_number"] if trainers else None
        updates["trainer_name"] = trainers[0]["name"] if trainers else None
    elif updates.get("trainer_employee_number"):
        if updates["trainer_employee_number"] not in level1_numbers:
            raise HTTPException(
                422, "转训人须已参加一级培训（不在一级名单中，可先在批次详情手动补充）"
            )
        updates["trainers"] = [{
            "employee_number": updates["trainer_employee_number"],
            "name": roster_names.get(updates["trainer_employee_number"], ""),
            "role": "",
        }]
        updates["trainer_name"] = updates["trainers"][0]["name"] or updates.get("trainer_name")
    trainees_dropped = 0
    if updates.get("trainees") is not None:
        # 品种限定：这次新勾进来的学员必须都在可见工号集里（已有的学员是别人/此前选的，按增量拦）
        _ensure_new_numbers_visible(
            hr_scope,
            {str(t.get("employee_number") or "").strip() for t in updates["trainees"] or []},
            {str(t.get("employee_number") or "").strip() for t in record.trainees or []},
            "选择为二级学员",
        )
        # 手动勾选的名单同样保证一人有且仅一次：剔一级成员与授课人、按工号去重（前端预过滤后的兜底）
        excluded = await non_trainee_numbers(session, batch)
        seen: set[str] = set()
        cleaned: list[dict[str, Any]] = []
        for t in updates["trainees"] or []:
            number = str(t.get("employee_number") or "").strip()
            if not number or number in excluded or number in seen:
                trainees_dropped += 1
                continue
            seen.add(number)
            cleaned.append({"employee_number": number, "name": str(t.get("name") or "").strip()})
        # 品种限定下的保存不能覆盖对方品种的人（2026-12-21 口径，与分场次整批保存同口径）
        if hr_scope.visible_employee_numbers is not None and (record.trainees or []):
            pool = await _department_roster_rows(session, hr_scope, record.department)
            cleaned = [
                *cleaned,
                *preserve_invisible_rows(
                    record.trainees,
                    {t["employee_number"] for t in cleaned},
                    hr_scope.visible_employee_numbers,
                    valid_numbers={r["employee_number"] for r in pool},
                ),
            ]
        updates["trainees"] = cleaned
    for field, value in updates.items():
        setattr(record, field, value)
    # 空壳 → 有内容的首次保存即认领（2026-12-24 口径，与分场次整批保存同一写法）：
    # 受限管理员登记的归自己；全量账号登记的恒公共；编辑公共已登记场次不夺归属
    if was_placeholder and not _record_is_placeholder(record):
        record.created_by = claim_new_session(hr_scope)
    await session.commit()
    # UPDATE 后 re-fetch（异步铁律）：updated_at 是 onupdate 列，commit 后过期，
    # 直接读会懒加载触发 MissingGreenlet（review 5 新增 updated_at 出参后暴露）
    record = await get_record_or_404(session, batch_id, str(record.id))
    data = _record_response(record, visible=hr_scope.visible_employee_numbers)
    data["trainees_dropped"] = trainees_dropped
    return data


async def set_record_questions(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    batch_id: str,
    record_id: str,
    payload: RecordQuestionsBody,
) -> dict[str, Any]:
    """二级转训的考核题目按部门存：null=回到用批次那套，列表=存这套（空列表=明确清空）。"""
    batch = await get_batch_or_404(session, batch_id)
    record = await get_record_or_404(session, batch_id, record_id)
    _ensure_record_in_scope(hr_scope, record)
    await _ensure_record_session_visible(session, hr_scope, record)
    record.assessment_questions = (
        None if payload.questions is None else normalize_questions(payload.questions)
    )
    await session.flush()
    await session.refresh(record)  # updated_at 过期列显式刷新（同 update_record 流程）
    await session.commit()
    return await _batch_detail_response(session, batch, hr_scope)


async def set_record_full_scores(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    batch_id: str,
    record_id: str,
    payload: FullScoreNamesBody,
) -> dict[str, Any]:
    """保存这场二级转训的问答记录表满分名单（12-16 用户「满分设置」）：传全量名单，空列表=清除。

    只留这场参训名单里的人；下一次生成这个部门的材料或写台账时按新名单重新定稿。
    权限与二级登记同一口径：按部门范围校验，越界 403。"""
    batch = await get_batch_or_404(session, batch_id)
    record = await get_record_or_404(session, batch_id, record_id)
    _ensure_record_in_scope(hr_scope, record)
    await _ensure_record_session_visible(session, hr_scope, record)
    allowed = {str(t.get("name") or "").strip() for t in record.trainees or []}
    names = _clean_full_score_names(payload.names, allowed)
    # 品种限定下的保存不能覆盖对方品种的满分名单（2026-12-21 口径）：参训名单里仍存在、
    # 但编辑器不可见的人的名字原样保留
    visible_names = {
        str(t.get("name") or "").strip()
        for t in mask_person_rows(record.trainees, hr_scope.visible_employee_numbers)
    }
    record.full_score_names = [
        *names,
        *[n for n in record.full_score_names or [] if n in allowed and n not in visible_names],
    ]
    await session.commit()
    # UPDATE 后 re-fetch（异步铁律）：详情里各部门记录由 _batch_detail_response 重新查回
    return await _batch_detail_response(session, batch, hr_scope)


async def write_record_ledgers(
    session: AsyncSession, hr_scope: HrAccessContext, batch_id: str, record_id: str
) -> tuple[dict[str, Any], dict[str, int]]:
    """二级名单写入培训台账（与二级材料同口径、同工号+同日期+同主题查重跳过），返回 (记录详情, 写入结果)。"""
    batch = await get_batch_or_404(session, batch_id)
    record = await get_record_or_404(session, batch_id, record_id)
    _ensure_record_in_scope(hr_scope, record)
    await _ensure_record_session_visible(session, hr_scope, record)
    result = await write_ledgers_for_record(
        session, batch, record, operator_id=hr_scope.user.id,
        visible=hr_scope.visible_employee_numbers,
    )
    await session.commit()
    # UPDATE 后 re-fetch（异步铁律，同上）
    record = await get_record_or_404(session, batch_id, record_id)
    return {
        **_record_response(record, visible=hr_scope.visible_employee_numbers),
        **result,
    }, result


async def write_batch_level1_ledgers(
    session: AsyncSession, hr_scope: HrAccessContext, batch_id: str
) -> dict[str, Any]:
    """一级名单写入培训台账（批次级动作，权限口径同编辑批次），返回写入结果与最近写入时间。"""
    _ensure_batch_manage_scope(hr_scope)
    batch = await get_batch_or_404(session, batch_id)
    result = await write_level1_ledgers(
        session, batch, operator_id=hr_scope.user.id,
        visible=hr_scope.visible_employee_numbers,
    )
    await session.commit()
    return {
        "batch_id": str(batch.id),
        "level1_ledgers_written_at": (
            str(batch.level1_ledgers_written_at) if batch.level1_ledgers_written_at else None
        ),
        **result,
    }


# ─── 二级转训材料 ───


def _resolve_stats(blank: bool, provided: EvaluationStatsBody | None) -> dict[str, Any] | None:
    """评估表统计取值：留空 → {}；调用方给了统计 → 字典；否则 None（按默认口径全员实到预填）。"""
    if blank:
        return {}
    return provided.model_dump() if provided is not None else None


async def export_batch_materials(
    session: AsyncSession, batch_id: str, payload: BatchMaterialsBody | None,
    hr_scope: HrAccessContext | None = None,
) -> tuple[BytesIO, str]:
    """已登记的部门各出一套二级转训材料，按部门分文件夹打包 zip，返回 (zip缓冲, 批次主题)。

    hr_scope 只用来统计评估表里的请假人数（带上这条授权里指定的人员），出材料本身不卡范围。
    """
    # factory_training_materials 顶部反向 import 本模块，顶层导入会循环失败，保持函数内延迟导入
    from app.modules.hr.service.factory_training_materials import (
        build_level2_documents,
        build_level2_self_study_documents,
        is_registered,
        resolve_assessment_method,
        resolve_training_method,
    )
    from app.modules.hr.service.notification_document_generator import (
        is_self_study_only,
    )

    batch = await get_batch_or_404(session, batch_id)
    all_records = [r for r in await _list_records(session, batch_id) if is_registered(r)]
    # 认领口径下只出看得见的场次（2026-12-24）：其他受限管理员认领的场次整场跳过，
    # 不再让它们的「屏蔽后名单为空」把整包 422 掉
    records = (
        await _records_visible_to(session, hr_scope, all_records)
        if hr_scope is not None else list(all_records)
    )
    if not records:
        if all_records:
            raise AppException(
                status_code=422,
                message="没有您可打包的二级转训材料：该批次已登记的场次都由其他培训管理员登记",
            )
        raise AppException(
            status_code=422,
            message="没有已登记的二级转训记录：请先在各部门「登记」里填写转训日期并勾选参训名单",
        )
    # 考核方式：批次上改过（这场实际怎么考）用改的，没改过取年度计划明细——与一级材料同一口径
    # 培训方式：直接取年度计划明细，与一级材料同一写法（12-10 用户：自学就写自学，不再写「转训」）
    assessment_method, _ = await resolve_assessment_method(session, batch)
    training_method = await resolve_training_method(session, batch)
    stats_by_dept = (payload.evaluation_stats if payload else None) or {}
    # 纯自学（2026-12-23 培训时间规则）：通知/评估/考核材料按「部门 × 操作人可见场次」合并成
    # 一套（用户口径「按操作人权限归口」），签到表每场一份，培训时间写各场日期的最早～最晚
    if is_self_study_only(training_method):
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            by_dept: dict[str, list[FactoryTrainingDeptRecord]] = {}
            for record in records:
                by_dept.setdefault(record.department, []).append(record)
            for department, dept_records in by_dept.items():
                documents = await build_level2_self_study_documents(
                    session, batch, dept_records, assessment_method, training_method,
                    _resolve_stats(
                        bool(payload and payload.blank), stats_by_dept.get(department)
                    ),
                    hr_scope,
                )
                for filename, data in documents:
                    zf.writestr(f"{department}/{filename}", data)
        return buf, batch.subject
    # 同部门多场（分批次转训）时 zip 里加场次子文件夹区分；单场部门保持原目录层级不变
    registered_by_dept: dict[str, int] = {}
    for record in records:
        registered_by_dept[record.department] = registered_by_dept.get(record.department, 0) + 1
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for record in records:
            documents = await build_level2_documents(
                session,
                batch,
                record,
                assessment_method,
                training_method,
                _resolve_stats(bool(payload and payload.blank), stats_by_dept.get(record.department)),
                hr_scope,
            )
            multi = registered_by_dept.get(record.department, 0) > 1
            folder = record.department
            if multi:
                folder = f"{record.department}/{record.session_name or '默认场次'}"
            for filename, data in documents:
                zf.writestr(f"{folder}/{filename}", data)
    return buf, batch.subject


async def export_record_materials(
    session: AsyncSession, batch_id: str, record_id: str, payload: RecordMaterialsBody | None,
    hr_scope: HrAccessContext | None = None,
) -> tuple[BytesIO, str, date | None, str | None]:
    """单场二级转训材料打包成 zip（根目录平铺），返回 (zip缓冲, 部门名, 转训日期, 场次名)。

    hr_scope 只用来统计评估表里的请假人数（带上这条授权里指定的人员），出材料本身不卡范围。
    """
    # factory_training_materials 顶部反向 import 本模块，顶层导入会循环失败，保持函数内延迟导入
    from app.modules.hr.service.factory_training_materials import (
        build_level2_documents,
        build_level2_self_study_documents,
        is_registered,
        resolve_assessment_method,
        resolve_training_method,
    )
    from app.modules.hr.service.notification_document_generator import (
        is_self_study_only,
    )

    batch = await get_batch_or_404(session, batch_id)
    record = await get_record_or_404(session, batch_id, record_id)
    if hr_scope is not None:
        # 其他受限管理员认领的场次不给出材料（2026-12-24 认领口径）；全量与公共场次照旧
        if not await record_claim_visible(session, hr_scope, record):
            raise AppException(422, "该场次由其他培训管理员登记，不在您的可见范围内")
    if not is_registered(record):
        raise AppException(
            status_code=422,
            message=f"「{record.department}」还没有登记二级转训：请先填写转训日期并勾选参训名单",
        )
    # 考核方式：批次上改过（这场实际怎么考）用改的，没改过取年度计划明细——与一级材料同一口径
    # 培训方式：直接取年度计划明细，与一级材料同一写法（12-10 用户：自学就写自学，不再写「转训」）
    assessment_method, _ = await resolve_assessment_method(session, batch)
    training_method = await resolve_training_method(session, batch)
    # 纯自学（2026-12-23 培训时间规则）：行内「生成材料」也出该部门整套——通知/评估/考核合并
    # 一份（该部门操作人可见的全部已登记场次）、签到表每场一份，时间区间同打包口径
    if is_self_study_only(training_method):
        dept_records = [
            r for r in await _list_records(session, batch_id)
            if r.department == record.department and is_registered(r)
        ]
        if hr_scope is not None:
            dept_records = await _records_visible_to(session, hr_scope, dept_records)
        if not dept_records:
            raise AppException(
                status_code=422,
                message="该部门没有您可生成的已登记二级转训场次：已登记场次都由其他培训管理员登记",
            )
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for filename, data in await build_level2_self_study_documents(
                session, batch, dept_records, assessment_method, training_method,
                _resolve_stats(
                    bool(payload and payload.blank), payload.evaluation_stats if payload else None
                ),
                hr_scope,
            ):
                zf.writestr(filename, data)
        return buf, record.department, record.training_date, record.session_name
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for filename, data in await build_level2_documents(
            session,
            batch,
            record,
            assessment_method,
            training_method,
            _resolve_stats(
                bool(payload and payload.blank), payload.evaluation_stats if payload else None
            ),
            hr_scope,
        ):
            zf.writestr(filename, data)
    return buf, record.department, record.training_date, record.session_name


# ─── 一级培训材料 ───


async def export_level1_materials(
    session: AsyncSession, batch_id: str, payload: RecordMaterialsBody | None,
    hr_scope: HrAccessContext | None = None,
) -> tuple[BytesIO, str, date | None]:
    """一级培训的一套材料打包成 zip（根目录平铺），返回 (zip缓冲, 批次主题, 一级培训日期)。"""
    # factory_training_materials 顶部反向 import 本模块，顶层导入会循环失败，保持函数内延迟导入
    from app.modules.hr.service.factory_training_materials import build_level1_documents

    batch = await get_batch_or_404(session, batch_id)
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for filename, data in await build_level1_documents(
            session,
            batch,
            _resolve_stats(
                bool(payload and payload.blank), payload.evaluation_stats if payload else None
            ),
            visible=hr_scope.visible_employee_numbers if hr_scope else None,
        ):
            zf.writestr(filename, data)
    return buf, batch.subject, batch.level1_date


# ─── 转训通知（飞书通知各部门培训管理员） ───


async def get_cascade_notify_preview(
    session: AsyncSession, hr_scope: HrAccessContext, plan_id: str
) -> dict[str, Any]:
    """这份年度计划下各部门的待转训内容与培训管理员（发送前确认清单）；全厂性质动作。"""
    # factory_training_notify 顶部反向 import 本模块，顶层导入会循环失败，保持函数内延迟导入
    from app.modules.hr.service.factory_training_notify import preview_cascade_notify

    _ensure_batch_manage_scope(hr_scope, factory_wide=True)
    return await preview_cascade_notify(session, plan_id)


async def send_cascade_notification(
    session: AsyncSession, hr_scope: HrAccessContext, plan_id: str
) -> dict[str, Any]:
    """把各部门的待转训内容用飞书卡片发给该部门培训管理员；全厂性质动作。"""
    # factory_training_notify 顶部反向 import 本模块，顶层导入会循环失败，保持函数内延迟导入
    from app.modules.hr.service.factory_training_notify import send_cascade_notify

    _ensure_batch_manage_scope(hr_scope, factory_wide=True)
    result = await send_cascade_notify(session, plan_id)
    return result
