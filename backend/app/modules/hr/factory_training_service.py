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

名单口径与培训通知一致：只认体现部门、剔除离职/待审批/病假/产假，
「未分类」不是体现部门、不参与。
"""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.modules.hr.models import (
    AnnualTrainingPlanItem,
    DeptTrainingPersonnel,
    FactoryTrainingBatch,
    FactoryTrainingDeptRecord,
    HrTrainer,
    TrainingLedger,
    TrainingRosterProfile,
)
from app.modules.hr.training_department_order import (
    sort_by_training_department,
    sort_training_departments,
)

logger = logging.getLogger(__name__)

ROLE_HEAD = "部门负责人"
ROLE_SAFETY = "安全员"
ROLE_TRAINER = "一级培训师"
# 参加一级培训后回部门转训的角色；二级培训师默认值按这个顺序排
CASCADE_ROLE_ORDER = (ROLE_TRAINER, ROLE_HEAD, ROLE_SAFETY)
# 授课人在一级名单快照里的标记：不是学员，出材料/展示名单时剔除
ROLE_LECTURER = "授课人"

# 与培训通知前端 pickTrainees 口径一致：这些状态不出席培训
NOT_ATTENDEE_STATUSES = {"离职", "待审批", "病假", "产假"}
# HrTrainer.is_level1 的历史存量取值兼容（与 sop_training_routes 归一化口径一致）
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
    session: AsyncSession, plan_item_id: str | None
) -> AnnualTrainingPlanItem | None:
    """批次关联的年度计划明细；没关联或明细已删除时为 None。"""
    if not plan_item_id:
        return None
    return (
        await session.execute(
            select(AnnualTrainingPlanItem).where(
                AnnualTrainingPlanItem.id == plan_item_id,
                AnnualTrainingPlanItem.is_deleted == False,  # noqa: E712
            )
        )
    ).scalar_one_or_none()


async def resolve_trainer_text(
    session: AsyncSession, batch: FactoryTrainingBatch
) -> str | None:
    """批次的培训师文本：发起执行时填过就用它（填空串=明确没有授课人）；
    旧批次没有这一列，回落到年度计划明细的「培训师」列。"""
    if batch.trainer_text is not None:
        return clean_trainer_text(batch.trainer_text)
    plan_item = await load_plan_item(session, batch.plan_item_id)
    return clean_trainer_text(plan_item.position_and_count if plan_item else None)


async def batch_lecturers(
    session: AsyncSession, batch: FactoryTrainingBatch
) -> list[dict[str, str]]:
    """批次的授课人名单：合成快照时记在 level1_meta 里；没记过的旧批次按培训师文本现算（不落库）。"""
    meta = batch.level1_meta or {}
    if "lecturers" in meta:
        return normalize_trainers(meta.get("lecturers"))
    lecturers, _ = await resolve_lecturers(session, await resolve_trainer_text(session, batch))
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
    """在职名单档案：只认体现部门（排除空/未分类），病假产假等不可出席状态不入名单。"""
    rows = (
        await session.execute(
            select(TrainingRosterProfile).where(
                TrainingRosterProfile.is_deleted == False,  # noqa: E712
                TrainingRosterProfile.status.notin_(NOT_ATTENDEE_STATUSES),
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
    session: AsyncSession, batch: FactoryTrainingBatch
) -> list[dict[str, Any]]:
    """一级名单里的学员（授课人除外）：签到表、通知、评估表和页面名单都用它。

    新快照的授课人带「授课人」标记；加这一列之前发起的旧批次没有标记，
    按培训师文本现算后剔除（见 batch_lecturers）。
    """
    excluded = {item["employee_number"] for item in await batch_lecturers(session, batch)}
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

    新记录的二级培训师 = 该部门参加一级培训的角色人；已有记录按最新一级名单重算
    默认培训师，人工改过的不动（previous_roster 是重算前的名单快照，用来判断改没改过）。
    只删除「未认领」的记录（无附件、无名单、仍待转训），已登记过的记录保留。
    撤掉过的部门后来又要开展二级时，把软删的那条记录复活：表上 (批次, 部门) 是唯一约束，
    软删的行也占着位，再插一条会撞约束。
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
    by_dept = {r.department: r for r in existing}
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
        record = by_dept.get(dept)
        if record is None:
            if archived is None:
                archived_rows = (
                    await session.execute(
                        select(FactoryTrainingDeptRecord).where(
                            FactoryTrainingDeptRecord.batch_id == str(batch.id),
                            FactoryTrainingDeptRecord.is_deleted == True,  # noqa: E712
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
                session.add(
                    FactoryTrainingDeptRecord(
                        batch_id=str(batch.id),
                        department=dept,
                        trainers=default_trainers,
                        trainer_employee_number=(
                            default_trainers[0]["employee_number"] if default_trainers else None
                        ),
                        trainer_name=default_trainers[0]["name"] if default_trainers else None,
                        status="待转训",
                    )
                )
            created.append(dept)
            continue
        _refresh_trainers(
            record, default_trainers, cascade_trainers_for(previous_roster or [], dept)
        )

    for dept, record in by_dept.items():
        if dept in level2_depts:
            continue
        untouched = (
            not record.attachment_key
            and not (record.trainees or [])
            and record.status == "待转训"
        )
        if untouched:
            record.is_deleted = True
            removed.append(dept)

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


async def compute_coverage(session: AsyncSession, batch: FactoryTrainingBatch) -> dict[str, Any]:
    """全厂覆盖核查：在职名单（除未分类）对比 一级名单∪授课人∪各部门二级名单，找出漏训的人。

    授课人讲过这门课，不算漏训。手动移出的人是 HR 明确说这场培训不需要的，也不算漏训，
    单独列在 excluded 里（没被二级转训覆盖到的才算，在二级学了的就是已覆盖）。
    """
    profiles = await load_active_profiles(session)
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


async def write_ledgers_for_record(
    session: AsyncSession,
    batch: FactoryTrainingBatch,
    record: FactoryTrainingDeptRecord,
    *,
    operator_id: Any,
) -> dict[str, int]:
    """二级转训名单写入培训台账（一人一条，方式取年度计划明细的培训方式——与二级/一级材料
    同一写法、不再写「转训」（12-10 用户），讲师=该部门二级培训师），同工号+同日期+同主题查重跳过。"""
    if not record.training_date:
        raise AppException(status_code=422, message="请先填写二级转训日期，再写入培训台账")
    if not (record.trainees or []):
        raise AppException(status_code=422, message="该部门还没有二级参训名单，请先勾选参训人员")
    trainer = "、".join(trainer_names_of(record)) or None
    plan_item = await load_plan_item(session, batch.plan_item_id)
    training_method = clean_trainer_text(plan_item.training_method if plan_item else None)
    written = skipped = 0
    for trainee in record.trainees or []:
        number = str(trainee.get("employee_number") or "").strip()
        if not number:
            continue
        dup = (
            await session.execute(
                select(TrainingLedger).where(
                    TrainingLedger.employee_number == number,
                    TrainingLedger.training_date == record.training_date,
                    TrainingLedger.training_subject == batch.subject,
                    TrainingLedger.is_deleted == False,  # noqa: E712
                )
            )
        ).scalar_one_or_none()
        if dup:
            skipped += 1
            continue
        session.add(
            TrainingLedger(
                employee_number=number,
                training_date=record.training_date,
                training_subject=batch.subject,
                training_method=training_method,
                trainer=trainer,
                source_type="factory_l2",
                source_id=str(record.id),  # record 全局唯一，且 source_id 列只有 64 宽
                created_by=operator_id,
            )
        )
        written += 1
    record.ledgers_written_at = datetime.now(UTC)
    await session.flush()
    return {"written": written, "skipped": skipped}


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
