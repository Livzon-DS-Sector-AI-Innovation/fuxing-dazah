"""厂级培训两级化领域逻辑：一级名单合成、批次与二级转训记录、覆盖核查。

一级培训 = 发起部门在职全员 + HR 勾选的「全员参加一级」部门在职全员
+ 全部一级培训师/部门负责人/安全员（部门培训人员配置表，培训师兜底内训师台账
is_level1），按工号去重——一人身兼数职只保留一条，roles/reasons 合并。
二级培训 = 未全员参加一级的部门由其一级培训师转训，名单附件上传后按工号
去重并剔除已在一级名单的人，确保全厂一人有且仅一条参训记录。

名单口径与培训通知一致：只认体现部门、剔除离职/待审批/病假/产假，
「未分类」不是体现部门、不参与。
"""
from __future__ import annotations

import logging
from datetime import date, datetime, UTC
from io import BytesIO
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException, NotFoundException
from app.modules.hr.models import (
    DeptTrainingPersonnel,
    FactoryTrainingBatch,
    FactoryTrainingDeptRecord,
    HrTrainer,
    TrainingLedger,
    TrainingRosterProfile,
)

logger = logging.getLogger(__name__)

ROLE_HEAD = "部门负责人"
ROLE_SAFETY = "安全员"
ROLE_TRAINER = "一级培训师"

# 与培训通知前端 pickTrainees 口径一致：这些状态不出席培训
NOT_ATTENDEE_STATUSES = {"离职", "待审批", "病假", "产假"}
# HrTrainer.is_level1 的历史存量取值兼容（与 sop_training_routes 归一化口径一致）
_LEVEL1_TRAINER_VALUES = ["一级培训师", "是", "1", "true", "True"]

# 名单附件上传允许的类型：.xlsx 可解析生成参训名单；其余仅存档（扫描件/照片）。
# 旧版 .doc/.xls/.xlsm 按平台口径一律拒收（提示另存为 .xlsx）
_ATTACHMENT_ALLOWED = {
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
}
_ATTACHMENT_MAX_SIZE = 20 * 1024 * 1024

# validate_upload 返回的扩展名不带点（如 "xlsx"）
_XLSX_EXTENSIONS = {"xlsx"}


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
) -> dict[str, Any]:
    """合成一级培训名单（不落库），同时给出部门两级归属与建议勾选部门。

    返回 {
      rows: [{employee_number,name,department,roles,reasons}]（按部门+工号排序、已去重）,
      dept_plan: {部门: {mode: level1_all|level2|none, trainers: [已解析姓名], member_count}},
      warnings: [角色解析/数据问题提示],
      suggested_departments: [无在职一级培训师的部门]（前端预勾建议）
    }
    """
    profiles = await load_active_profiles(session)
    by_name: dict[str, list[TrainingRosterProfile]] = {}
    for p in profiles:
        by_name.setdefault(p.name, []).append(p)
    roster_depts = sorted({p.department for p in profiles})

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
        if not members and dept != initiator_department:
            warnings.append(f"勾选部门「{dept}」在培训名单中没有在职人员（部门名是否与名单一致？）")

    # 3) 三类角色（跨部门带人：负责人/安全员/培训师按配置部门解析）
    trainer_by_dept: dict[str, list[str]] = {}
    for dept in sorted(set(role_config) | set(fallback)):
        dept_roles = role_config.get(dept, {})
        trainers = list(dept_roles.get(ROLE_TRAINER, [])) or list(fallback.get(dept, []))
        trainer_by_dept[dept] = trainers
        role_specs = [
            (ROLE_TRAINER, trainers),
            (ROLE_HEAD, dept_roles.get(ROLE_HEAD, [])),
            (ROLE_SAFETY, dept_roles.get(ROLE_SAFETY, [])),
        ]
        for role, names in role_specs:
            for name in names:
                profile, warning = _resolve_person(name, dept, role, by_name)
                if warning:
                    warnings.append(warning)
                if profile:
                    add(profile, role, f"{role}（{dept}）")

    # 部门两级归属：全员进一级 / 走二级转训 / 两者皆非（覆盖核查会点名）
    dept_plan: dict[str, dict[str, Any]] = {}
    for dept in roster_depts:
        members = [p for p in profiles if p.department == dept]
        trainers = trainer_by_dept.get(dept, [])
        if dept in level1_all:
            mode = "level1_all"
        elif trainers:
            mode = "level2"
        else:
            mode = "none"
        dept_plan[dept] = {
            "mode": mode,
            "trainers": trainers,
            "member_count": len(members),
        }

    suggested = [dept for dept, plan in dept_plan.items() if plan["mode"] == "none"]
    ordered_rows = sorted(rows.values(), key=lambda r: (r["department"], r["employee_number"]))
    return {
        "rows": ordered_rows,
        "dept_plan": dept_plan,
        "warnings": warnings,
        "suggested_departments": suggested,
    }


def effective_level1_numbers(batch: FactoryTrainingBatch) -> set[str]:
    """一级名单有效工号集合 = 快照 rows（已含手动补充）。"""
    numbers: set[str] = set()
    for row in batch.level1_roster or []:
        number = str(row.get("employee_number") or "").strip()
        if number:
            numbers.add(number)
    return numbers


async def sync_dept_records(
    session: AsyncSession,
    batch: FactoryTrainingBatch,
    roster_result: dict[str, Any],
) -> dict[str, list[str]]:
    """按最新 dept_plan 同步二级转训记录：新增走二级的部门，删除未被认领的已取消部门记录。

    只删除「未认领」的记录（无附件、无名单、仍待转训），已登记过的记录保留。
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

    created: list[str] = []
    removed: list[str] = []
    level2_depts = {
        dept
        for dept, plan in (roster_result.get("dept_plan") or {}).items()
        if plan.get("mode") == "level2"
    }

    profiles_by_name_dept: dict[tuple[str, str], TrainingRosterProfile] = {}
    for p in await load_active_profiles(session):
        profiles_by_name_dept[(p.name, p.department)] = p

    for dept in sorted(level2_depts):
        if dept in by_dept:
            continue
        trainers = roster_result["dept_plan"][dept].get("trainers") or []
        trainer_name = trainers[0] if trainers else None
        trainer_profile = (
            profiles_by_name_dept.get((trainer_name, dept)) if trainer_name else None
        )
        record = FactoryTrainingDeptRecord(
            batch_id=str(batch.id),
            department=dept,
            trainer_name=trainer_name,
            trainer_employee_number=trainer_profile.employee_number if trainer_profile else None,
            status="待转训",
        )
        session.add(record)
        created.append(dept)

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
    """全厂覆盖核查：在职名单（除未分类）对比 一级名单∪各部门二级名单，找出漏训的人。"""
    profiles = await load_active_profiles(session)
    covered = effective_level1_numbers(batch)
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

    uncovered = sorted(
        (
            {
                "employee_number": p.employee_number,
                "name": p.name,
                "department": p.department,
            }
            for p in profiles
            if p.employee_number not in covered
        ),
        key=lambda r: (r["department"], r["employee_number"]),
    )
    return {
        "total_active": len(profiles),
        "covered_count": len(profiles) - len(uncovered),
        "uncovered": uncovered,
    }


def parse_roster_xlsx(content: bytes) -> dict[str, Any]:
    """解析二级转训名单附件（.xlsx）：识别「姓名/工号」列，尽力提取人员。

    无表头时按首列姓名兜底；返回 {entries: [{name, employee_number}], errors: []}。
    """
    from app.modules.hr.xlsx_utils import read_first_sheet_rows

    rows = read_first_sheet_rows(content)
    if not rows:
        return {"entries": [], "errors": ["文件没有数据"]}

    header = rows[0]
    name_idx = number_idx = None
    for idx, cell in enumerate(header or ()):
        text_value = str(cell).strip() if cell is not None else ""
        if text_value == "姓名" or text_value.endswith("姓名"):
            name_idx = name_idx if name_idx is not None else idx
        elif "工号" in text_value or text_value in ("员工编号", "员工号"):
            number_idx = number_idx if number_idx is not None else idx
    data_rows = rows[1:] if name_idx is not None or number_idx is not None else rows
    if name_idx is None:
        name_idx = 0  # 无表头：首列按姓名兜底

    entries: list[dict[str, str]] = []
    errors: list[str] = []
    for row_idx, row in enumerate(data_rows, start=2):
        name = ""
        if len(row) > name_idx and row[name_idx] is not None:
            name = str(row[name_idx]).strip()
        number = ""
        if number_idx is not None and len(row) > number_idx and row[number_idx] is not None:
            number = str(row[number_idx]).strip().split(".")[0]  # Excel 数字列可能读成 123.0
        if not name:
            row_has_content = any(
                str(cell).strip() for cell in row if cell is not None
            )
            if not row_has_content:
                continue  # 整行空白静默跳过
            errors.append(f"第{row_idx}行缺少姓名，已跳过")
            continue
        entries.append({"name": name, "employee_number": number})
    return {"entries": entries, "errors": errors}


async def match_trainees(
    session: AsyncSession,
    *,
    department: str,
    entries: list[dict[str, str]],
    level1_numbers: set[str],
) -> dict[str, Any]:
    """把附件解析出的人员对齐到培训名单并去重：
    工号优先（姓名不符仍以工号为准并提示）、姓名按部门优先全厂兜底；
    剔除已参加一级培训的人、名单内部按工号去重。"""
    profiles = await load_active_profiles(session)
    by_number = {p.employee_number: p for p in profiles}
    by_name: dict[str, list[TrainingRosterProfile]] = {}
    for p in profiles:
        by_name.setdefault(p.name, []).append(p)

    trainees: dict[str, dict[str, str]] = {}
    excluded: list[dict[str, str]] = []
    unmatched: list[str] = []

    for entry in entries:
        name = entry.get("name", "").strip()
        number = entry.get("employee_number", "").strip()
        profile: TrainingRosterProfile | None = None
        warning: str | None = None
        if number:
            profile = by_number.get(number)
            if profile is None:
                unmatched.append(f"{name}（工号 {number}）")
                continue
            if name and name != profile.name:
                warning = f"工号 {number} 档案姓名为「{profile.name}」，与附件「{name}」不一致，以工号为准"
        else:
            profile, warning = _resolve_person(name, department, "名单人员", by_name)
            if profile is None:
                unmatched.append(name)
                continue
        number = profile.employee_number
        if number in level1_numbers:
            excluded.append({"name": profile.name, "employee_number": number, "reason": "已参加一级培训"})
            continue
        if number in trainees:
            excluded.append({"name": profile.name, "employee_number": number, "reason": "名单内重复"})
            continue
        trainees[number] = {"employee_number": number, "name": profile.name}
        if warning:
            excluded.append({"name": profile.name, "employee_number": number, "reason": warning})

    ordered = sorted(trainees.values(), key=lambda t: t["employee_number"])
    return {"trainees": ordered, "excluded": excluded, "unmatched": unmatched}


async def write_ledgers_for_record(
    session: AsyncSession,
    batch: FactoryTrainingBatch,
    record: FactoryTrainingDeptRecord,
    *,
    operator_id: Any,
) -> dict[str, int]:
    """二级转训名单写入培训台账（一人一条，方式=转训），同工号+同日期+同主题查重跳过。"""
    if not record.training_date:
        raise AppException(status_code=422, message="请先填写二级转训日期，再写入培训台账")
    if not (record.trainees or []):
        raise AppException(status_code=422, message="该部门还没有二级参训名单，先上传名单附件或手动勾选")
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
                training_method="转训",
                trainer=record.trainer_name,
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
    ordered = sorted(merged.values(), key=lambda r: (r.get("department") or "", r["employee_number"]))
    return ordered, warnings


def today() -> date:
    return datetime.now(UTC).date()
