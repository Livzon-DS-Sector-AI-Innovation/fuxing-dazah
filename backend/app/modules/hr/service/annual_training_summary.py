"""年度培训总结一键生成 — 按部门 × 品枚切片组装数据并打包 zip。

统计口径（用户 2026-12-25 拍板，与生成器 docstring 一致）：
- 部门总结只算部门自行组织的培训：二级转训（factory_l2）+ SOP 登记（sop_training）
  + 部门自行登记（manual）；厂级一级、培训通知、岗前培训不进部门总结。
- SOP 培训只计入正文数字，不进附件明细表。
- 品种切分：每人按 person_varieties（variety + concurrent_variety，顿号拆多项）落切片——
  有真实品种的每个品种一份，一个人可进多个切片；无真实品种的人员归「部门通用」一份；
  部门没有任何品种人员时只有一份（不带后缀）。
- 台账按人员归口到名单的（体现部门, 品种）；名单外的工号 join 不到、不进任何部门总结。
- 人员可见性沿用 hr_scope 现成语义（visible_employee_numbers 品种限定 + 指定人员放行），
  与其它导出同一口径，不另立规则。
- 完成率 = 该部门该年年度计划明细（跨上传桶按主题去重）中 tracking_status=完成 的占比；
  没有部门计划时写「——」。平均时长在台账课时全有值时才计算，否则「——」（宁缺毋滥）。
- 与上年对比一览：两年（二级转训 + 自行登记）场次主题 ∪ 两年部门计划明细主题，
  按归一化主题配对成行；「是否调整/原因」只写在本年行，留「——」给手工补。
"""

import asyncio
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from types import SimpleNamespace
from typing import Any
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.docx_dates import format_doc_date
from app.modules.hr.employee_sync.variety_scope import person_varieties
from app.modules.hr.models import (
    AnnualTrainingPlan,
    AnnualTrainingPlanItem,
    FactoryTrainingBatch,
    FactoryTrainingDeptRecord,
    TrainingLedger,
    TrainingRosterProfile,
)
from app.modules.hr.service.annual_training_summary_generator import (
    generate_annual_summary_attachment_sync,
    generate_annual_summary_main_sync,
)
from app.modules.hr.service.training_department_order import sort_training_departments
from app.modules.hr.service.training_ledgers import QUALIFIED_SCORE, _parse_score
from app.modules.hr.service.training_template_store import load_training_template_bytes

#: 进部门总结的台账来源；厂级一级 / 通知 / 岗前培训一律不进
SUMMARY_SOURCE_TYPES = ("factory_l2", "sop_training", "manual")
#: 进附件明细表的来源（SOP 只计数字，见模块 docstring）
ATTACHMENT_SOURCE_TYPES = ("factory_l2", "manual")
#: 品种列的「无品种」写法
_NO_VARIETY_MARKS = frozenset({"", "——", None})
#: 等级优秀的分数线（与台账统计同口径）
EXCELLENT_SCORE = 90


@dataclass(frozen=True)
class SummarySlice:
    """一个生成单元：部门 × 品种（品种为 None 表示整部门 / 通用）。"""

    department: str
    variety: str | None  # None = 部门没有品种人员时整部门一份；"" 占位不用
    scope_name: str  # 文件与正文里的主体名，如「提炼工程一部（万古）」

    @property
    def file_scope(self) -> str:
        return self.scope_name


def _normalize_subject(subject: str | None) -> str:
    """主题归一化：去所有空白后 casefold，用于两年配对与计划明细匹配。"""
    return re.sub(r"\s+", "", subject or "").casefold()


def _match_key(subject: str | None) -> str:
    """主题的配对键：归一化后去掉「分类——」前缀——计划明细带分类前缀
    （「专业基础——药品法规」）、台账主题不带，剥前缀后两年才配得上；
    同名主题每年只出一行。"""
    normalized = _normalize_subject(subject)
    return normalized.split("——")[-1] if "——" in normalized else normalized


def _is_no_variety(variety: str | None) -> bool:
    return (variety or "").strip() in _NO_VARIETY_MARKS


def _person_visible(hr_scope: HrAccessContext, employee_number: str | None) -> bool:
    """人员可见性：品种限定集不含即不可见；指定人员恒可见（hr_scope 现成语义）。"""
    if not employee_number:
        return False
    if hr_scope.is_named_person(employee_number):
        return True
    visible = hr_scope.visible_employee_numbers
    return visible is None or employee_number in visible


def _format_date_range(dates: Iterable[date]) -> str:
    """场次日期区间：单日全格式；两日同年缩写（2026.08.03-08.15）；其余顿号枚举。"""
    unique = sorted(set(dates))
    if not unique:
        return "——"
    if len(unique) == 1:
        return format_doc_date(unique[0])
    if len(unique) == 2 and unique[0].year == unique[1].year:
        return f"{format_doc_date(unique[0])}-{unique[1].month:02d}.{unique[1].day:02d}"
    return "、".join(format_doc_date(d) for d in unique)


def _effect_text(results: Iterable[str | None]) -> str:
    """考核成绩折算成「X人优秀，Y人合格，Z人不合格」；没人有成绩写「——」。"""
    parsed = [_parse_score(value) for value in results if (value or "").strip()]
    if not parsed:
        return "——"
    excellent = sum(1 for score in parsed if score >= EXCELLENT_SCORE)
    qualified = sum(1 for score in parsed if QUALIFIED_SCORE <= score < EXCELLENT_SCORE)
    failed = sum(1 for score in parsed if score < QUALIFIED_SCORE)
    return f"{excellent}人优秀，{qualified}人合格，{failed}人不合格"


def _qualified_rate_text(rows: Iterable[Any]) -> str:
    """考核合格率：有成绩记录中 ≥80 分占比；一条成绩都没有写「——」。"""
    parsed = [
        _parse_score(row.assessment_result)
        for row in rows
        if (row.assessment_result or "").strip()
    ]
    if not parsed:
        return "——"
    qualified = sum(1 for score in parsed if score >= QUALIFIED_SCORE)
    return f"{qualified / len(parsed) * 100:.0f}%"


@dataclass
class _SessionRows:
    """同一场培训的台账行（按 source 或 主题+日期 分组）。"""

    subject: str
    rows: list[Any]

    @property
    def first(self) -> Any:
        return self.rows[0]


def _group_sessions(rows: list[Any]) -> list[_SessionRows]:
    """台账行按场次分组：有 source_id 按 (来源, id)，否则按 (主题, 年月)——
    手动登记没有场次概念，同主题同月算一场（对齐样例「新员工上岗前培训
    每月1场」的口径）。排序按场内最早日期，日期并列按主题。
    """
    buckets: dict[tuple[Any, ...], list[Any]] = {}
    key: tuple[Any, ...]
    for row in rows:
        if row.source_id:
            key = (row.source_type, row.source_id)
        else:
            key = (
                "adhoc",
                _normalize_subject(row.training_subject),
                row.training_date.year,
                row.training_date.month,
            )
        buckets.setdefault(key, []).append(row)
    sessions = [
        _SessionRows(subject=rows_list[0].training_subject, rows=rows_list)
        for rows_list in buckets.values()
    ]
    sessions.sort(key=lambda s: (min(r.training_date for r in s.rows), s.subject))
    return sessions


def _resolve_scopes(
    hr_scope: HrAccessContext,
    department: str | None,
    profiles: Iterable[Any],
) -> list[SummarySlice]:
    """按可见名单人员的品种枚举切片。

    profiles 是（工号, 部门, 品种）行；受限范围先过可见性，品种限定账号自然
    只剩限定品种的人员，不产生被屏蔽品种的切片。
    """
    by_dept_variety: dict[str, dict[str, int]] = {}
    for profile in profiles:
        if not _person_visible(hr_scope, profile.employee_number):
            continue
        # review 4：品种集合用 person_varieties（variety + concurrent_variety，顿号拆多项）——
        # 一个人可以落进多个品种切片，兼任品种 / 多值品种不再被漏算或并成「甲、乙」一个切片
        buckets = {
            v for v in person_varieties(
                getattr(profile, "variety", None),
                getattr(profile, "concurrent_variety", None),
            ) if not _is_no_variety(v)
        }
        varieties = by_dept_variety.setdefault(profile.department, {})
        for key in buckets or {"通用"}:
            varieties[key] = varieties.get(key, 0) + 1

    scopes: list[SummarySlice] = []
    for dept in sort_training_departments(by_dept_variety):
        if department and dept != department:
            continue
        varieties = by_dept_variety[dept]
        has_named_variety = any(key != "通用" for key in varieties)
        if not has_named_variety:
            scopes.append(SummarySlice(dept, None, dept))
            continue
        for variety in sorted(key for key in varieties if key != "通用"):
            # 部门名可能自带括号（如「质量控制部（QC部）」），品种后缀用「·」避免双层括号
            scopes.append(SummarySlice(dept, variety, f"{dept}·{variety}"))
        if "通用" in varieties:
            scopes.append(SummarySlice(dept, "通用", f"{dept}·通用"))
    return scopes


def _row_in_slice(row: Any, slice_: SummarySlice) -> bool:
    """台账行是否落在切片内：部门相等，品种桶匹配（通用 = 无真实品种）。
    review 4：一个人多品种（顿号多值 / 兼任）时行同时落在多个品种切片。"""
    if row.department != slice_.department:
        return False
    if slice_.variety is None:
        return True
    real = {
        v for v in person_varieties(
            getattr(row, "variety", None),
            getattr(row, "concurrent_variety", None),
        ) if not _is_no_variety(v)
    }
    if slice_.variety == "通用":
        return not real
    return slice_.variety in real


def _attribute_named_profiles(
    profiles: Sequence[Any], named_map: dict[str, list[str]],
    departments_pool: list[str] | None,
) -> list[Any]:
    """名单行归口到授权部门（review 5）：本部门行归体现部门；指定人员行再补归到点名
    TA 的授权部门——一个人可能进多个部门的切片（与 _department_roster 同一语义）。"""
    out: list[Any] = []
    for p in profiles:
        depts: list[str] = (
            [p.department]
            if departments_pool is None or p.department in departments_pool else []
        )
        depts.extend(d for d in named_map.get(p.employee_number, []) if d not in depts)
        for dept in depts:
            out.append(SimpleNamespace(
                employee_number=p.employee_number,
                department=dept,
                variety=p.variety,
                concurrent_variety=p.concurrent_variety,
            ))
    return out


def _ledger_ns(row: Any, department: str) -> Any:
    """台账行转轻量对象并归口部门（review 5：指定人员行补归到点名 TA 的授权部门）。"""
    return SimpleNamespace(
        employee_number=row.employee_number,
        training_date=row.training_date,
        training_subject=row.training_subject,
        training_method=row.training_method,
        duration_hours=row.duration_hours,
        assessment_result=row.assessment_result,
        source_type=row.source_type,
        source_id=row.source_id,
        department=department,
        variety=row.variety,
        concurrent_variety=row.concurrent_variety,
    )


def _attribute_named_ledger_rows(
    rows: Sequence[Any], named_map: dict[str, list[str]], target_departments: list[str],
) -> list[Any]:
    """台账行按授权部门归口：体现部门在目标池的归体现部门；指定人员行再补归到
    点名 TA 的部门——与名单枚举同一份归口，切片分组才不漏行。"""
    out: list[Any] = []
    for r in rows:
        if r.department in target_departments:
            out.append(_ledger_ns(r, r.department))
        for dept in named_map.get(r.employee_number, []):
            if dept in target_departments and dept != r.department:
                out.append(_ledger_ns(r, dept))
    return out


def _completion_rate_text(items: list[AnnualTrainingPlanItem]) -> str:
    """部门年度计划完成率：明细跨桶按主题去重（任一桶标完成即算完成——完成优先），
    完成数 / 总数；没有部门计划写「——」。"""
    unique: dict[str, bool] = {}
    for item in items:
        # review 18：去重键用 _match_key（剥「分类——」前缀）——同一主题以「专业基础——药品法规」
        # 和「药品法规」出现在两个上传桶时只算一条，完成率才对得上对比表
        key = _match_key(item.content_and_textbook)
        done = (item.tracking_status or "").strip() == "完成"
        unique[key] = unique.get(key, False) or done
    if not unique:
        return "——"
    completed = sum(1 for done in unique.values() if done)
    return f"{completed / len(unique) * 100:.0f}%"


def _avg_hours_text(rows: list[Any], people_count: int) -> str:
    """单人平均时长：台账课时全有值才计算（宁缺毋滥，避免口径失真）。"""
    if not rows or not people_count:
        return "——"
    if any(row.duration_hours is None for row in rows):
        return "——"
    total = sum(row.duration_hours or 0 for row in rows)
    return f"{total / people_count:.0f}"


async def _assessment_methods_for_l2(
    session: AsyncSession, rows: list[Any]
) -> dict[str, str]:
    """二级转训场次的考核方式：台账 source_id（二级记录 id）→ 批次 assessment_method。"""
    record_ids = {
        row.source_id
        for row in rows
        if row.source_type == "factory_l2" and row.source_id
    }
    if not record_ids:
        return {}
    records = (
        await session.execute(
            select(
                FactoryTrainingDeptRecord.id, FactoryTrainingDeptRecord.batch_id
            ).where(
                FactoryTrainingDeptRecord.id.in_(_to_uuids(record_ids)),
                FactoryTrainingDeptRecord.is_deleted.is_(False),
            )
        )
    ).all()
    batch_ids = _to_uuids({record.batch_id for record in records if record.batch_id})
    methods: dict[str, str] = {}
    if batch_ids:
        batches = (
            await session.execute(
                select(
                    FactoryTrainingBatch.id, FactoryTrainingBatch.assessment_method
                ).where(
                    FactoryTrainingBatch.id.in_(batch_ids),
                    FactoryTrainingBatch.is_deleted.is_(False),
                )
            )
        ).all()
        # 批次 id 与二级记录 batch_id 一个 UUID 一个字符串，映射两侧统一按 str 取
        by_batch = {str(batch.id): batch.assessment_method for batch in batches}
        for record in records:
            if record.batch_id:
                method = by_batch.get(record.batch_id)
                if method:
                    methods[str(record.id)] = method
    return methods


def _to_uuids(values: Iterable[str]) -> list[UUID]:
    """字符串 id 转 UUID；转换失败的跳过（脏数据不阻断整包导出）。"""
    result = []
    for value in values:
        try:
            result.append(UUID(value))
        except (ValueError, AttributeError, TypeError):
            continue
    return result


def _attachment_session_rows(
    sessions: list[_SessionRows],
    assessment_methods: dict[str, str],
) -> list[dict[str, str]]:
    """附件表1 行：只列二级转训与部门自行登记场次，键与模板单元格标记同名。"""
    result = []
    for group in sessions:
        first = group.first
        if first.source_type not in ATTACHMENT_SOURCE_TYPES:
            continue
        assessment = (
            assessment_methods.get(first.source_id or "")
            if first.source_type == "factory_l2"
            else None
        )
        result.append(
            {
                "培训名称": group.subject or "——",
                "计划完成": f"{min(r.training_date for r in group.rows).month}月",
                "完成时间": _format_date_range(r.training_date for r in group.rows),
                "培训对象": f"{len({r.employee_number for r in group.rows})}人",
                "培训方式": first.training_method or "——",
                "考核方式": assessment or "——",
                "培训效果": _effect_text(r.assessment_result for r in group.rows),
                "缺席复训": "——",  # 系统无缺席历史留痕，留手工补
            }
        )
    return result


def _comparison_rows(
    year: int,
    prev_year: int,
    sessions_by_year: dict[int, list[_SessionRows]],
    plan_items_by_year: dict[int, list[AnnualTrainingPlanItem]],
) -> list[dict[str, str]]:
    """附件表2 行：两年（二级转训 + 自行登记）场次主题 ∪ 两年部门计划明细主题，
    按 _match_key 配对成组（一个主题每年只出一行）；「是否调整 / 原因」只写在
    本年行：两年都有且内容一致写「——」，新增或内容变化写「是」，原因一律
    留「——」手工补。
    """

    def year_entries(y: int) -> dict[str, tuple[str | None, AnnualTrainingPlanItem | None]]:
        """{配对键: (场次主题, 计划明细)}：同键多来源合并成一条目，避免重复行。"""
        entries: dict[str, tuple[str | None, AnnualTrainingPlanItem | None]] = {}
        for group in sessions_by_year.get(y, []):
            if group.first.source_type not in ATTACHMENT_SOURCE_TYPES:
                continue
            key = _match_key(group.subject)
            subject, item = entries.get(key, (None, None))
            entries[key] = (subject or group.subject, item)
        for item in plan_items_by_year.get(y, []):
            key = _match_key(item.content_and_textbook)
            subject, existing = entries.get(key, (None, None))
            entries[key] = (subject, item if existing is None else existing)
        return entries

    def _content(item: AnnualTrainingPlanItem | None, subject: str | None) -> str:
        """培训内容：计划明细优先（含教材），场次主题兜底，都没有写「——」。"""
        if item and item.content_and_textbook:
            return item.content_and_textbook
        return subject or "——"

    def _audience(item: AnnualTrainingPlanItem | None) -> str:
        if item and item.target_audience:
            return str(item.target_audience)
        return "——"

    def _display_name(
        item: AnnualTrainingPlanItem | None, subject: str | None
    ) -> str:
        if subject:
            return subject
        if item and item.content_and_textbook:
            return str(item.content_and_textbook)
        return "——"

    prev_entries = year_entries(prev_year)
    cur_entries = year_entries(year)
    rows: list[dict[str, str]] = []
    for key in sorted(set(prev_entries) | set(cur_entries)):
        prev_subject, prev_item = prev_entries.get(key, (None, None))
        cur_subject, cur_item = cur_entries.get(key, (None, None))

        if prev_subject is not None or prev_item is not None:
            rows.append(
                {
                    "对比培训名称": _display_name(prev_item, prev_subject),
                    "年度": str(prev_year),
                    "培训内容": _content(prev_item, prev_subject),
                    "对比培训对象": _audience(prev_item),
                    "是否调整": "——",
                    "调整原因": "——",
                }
            )
        if cur_subject is not None or cur_item is not None:
            if prev_subject is None and prev_item is None:
                adjusted = "是"  # 本年新增
            else:
                adjusted = (
                    "是"
                    if _content(prev_item, prev_subject)
                    != _content(cur_item, cur_subject)
                    else "——"
                )
            rows.append(
                {
                    "对比培训名称": _display_name(cur_item, cur_subject),
                    "年度": str(year),
                    "培训内容": _content(cur_item, cur_subject),
                    "对比培训对象": _audience(cur_item),
                    "是否调整": adjusted,
                    "调整原因": "——",
                }
            )
    return rows


def _zip_summaries(
    main_template: bytes,
    attachment_template: bytes,
    jobs: Sequence[tuple[SummarySlice, dict[str, Any], dict[str, Any], int]],
) -> BytesIO:
    """同步打包：每切片正文 + 附件两份 docx 进一个 zip（放线程跑不卡事件循环）。"""
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for scope, main_data, attachment_data, job_year in jobs:
            base = f"{job_year}年度培训总结"
            archive.writestr(
                f"{base}-{scope.file_scope}.docx",
                generate_annual_summary_main_sync(
                    main_data, template_bytes=main_template
                ).read(),
            )
            archive.writestr(
                f"{base}附件-{scope.file_scope}.docx",
                generate_annual_summary_attachment_sync(
                    attachment_data, template_bytes=attachment_template
                ).read(),
            )
    buffer.seek(0)
    return buffer


async def export_annual_training_summaries(
    session: AsyncSession,
    hr_scope: HrAccessContext,
    year: int,
    department: str | None = None,
) -> tuple[BytesIO, str]:
    """按当前账号授权范围生成年度培训总结 zip，返回 (zip 流, 文件名)。

    每个部门 × 品种切片两份文件（正文 + 附件）；受限账号只出授权部门、
    品种限定账号只出限定品种的切片。department 指定时只出该部门（仍按品种切）。
    """
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            raise HTTPException(400, "当前账号没有授权部门，无法生成年度培训总结")
        if department and department not in hr_scope.scoped_departments:
            raise HTTPException(
                403, f"没有「{department}」的授权，无法生成该部门的年度培训总结"
            )

    departments_pool: list[str] | None = None
    if not hr_scope.is_unrestricted:
        departments_pool = sorted(hr_scope.scoped_departments)
    if department:
        departments_pool = (
            [department]
            if departments_pool is None or department in departments_pool
            else None
        )
    # review 5：授权里的「指定人员」（体现部门在别处、这条授权把 TA 算进该部门）——
    # 名单与台账查询按授权部门归口并入，否则只有指定人员的部门总结会缺人
    named_map: dict[str, list[str]] = {}
    if departments_pool is not None:
        for dept, numbers in (hr_scope.named_by_department or {}).items():
            if dept in departments_pool:
                for number in numbers:
                    named_map.setdefault(str(number), []).append(dept)

    # 名单人员（切片枚举用）：部门在目标池内的全部名单行 + 点名到目标池部门的指定人员
    profile_conditions: list[Any] = [
        TrainingRosterProfile.is_deleted.is_(False),
        TrainingRosterProfile.employee_number.isnot(None),
    ]
    if departments_pool is not None:
        profile_conditions.append(or_(
            TrainingRosterProfile.department.in_(departments_pool),
            TrainingRosterProfile.employee_number.in_(named_map),
        ))
    profiles = (
        await session.execute(
            select(
                TrainingRosterProfile.employee_number,
                TrainingRosterProfile.department,
                TrainingRosterProfile.variety,
                TrainingRosterProfile.concurrent_variety,
            ).where(*profile_conditions)
        )
    ).all()
    if not profiles:
        raise HTTPException(400, "培训人员名单上没有目标部门的人员，未生成")
    profiles = _attribute_named_profiles(profiles, named_map, departments_pool)

    scopes = _resolve_scopes(hr_scope, department, profiles)
    if not scopes:
        raise HTTPException(400, "目标范围内没有可生成的人员，未生成")

    target_departments = sort_training_departments({s.department for s in scopes})
    prev_year = year - 1
    # review 5：台账行也把点名到目标部门的指定人员并进来（体现部门 join 不到目标部门）
    named_for_target = {
        number
        for number, depts in named_map.items()
        if any(d in target_departments for d in depts)
    }

    # 两年台账（部门归口）：一次取回，Python 侧按切片分组
    ledger_conditions = [
        TrainingLedger.is_deleted.is_(False),
        TrainingRosterProfile.is_deleted.is_(False),
        TrainingLedger.source_type.in_(SUMMARY_SOURCE_TYPES),
        TrainingLedger.training_date >= date(prev_year, 1, 1),
        TrainingLedger.training_date <= date(year, 12, 31),
        or_(
            TrainingRosterProfile.department.in_(target_departments),
            TrainingLedger.employee_number.in_(named_for_target),
        ),
    ]
    ledger_rows = (
        await session.execute(
            select(
                TrainingLedger.employee_number,
                TrainingLedger.training_date,
                TrainingLedger.training_subject,
                TrainingLedger.training_method,
                TrainingLedger.duration_hours,
                TrainingLedger.assessment_result,
                TrainingLedger.source_type,
                TrainingLedger.source_id,
                TrainingRosterProfile.department,
                TrainingRosterProfile.variety,
                TrainingRosterProfile.concurrent_variety,
            )
            .join(
                TrainingRosterProfile,
                TrainingRosterProfile.employee_number == TrainingLedger.employee_number,
            )
            .where(*ledger_conditions)
        )
    ).all()
    # 归口到授权部门后过可见性（品种限定 / 指定人员），与切片枚举同一套判定
    ledger_rows = _attribute_named_ledger_rows(ledger_rows, named_map, target_departments)
    ledger_rows = [
        r for r in ledger_rows if _person_visible(hr_scope, r.employee_number)
    ]

    # 两年部门年度计划明细（完成率 + 对比表内容列用）：明细对象上没有年份和部门，
    # 单独查 plan 映射后归档到 (部门, 年)
    plan_items = (
        (
            await session.execute(
                select(AnnualTrainingPlanItem)
                .join(
                    AnnualTrainingPlan,
                    AnnualTrainingPlan.id == AnnualTrainingPlanItem.plan_id,
                )
                .where(
                    AnnualTrainingPlan.is_deleted.is_(False),
                    AnnualTrainingPlanItem.is_deleted.is_(False),
                    AnnualTrainingPlan.department.in_(target_departments),
                    AnnualTrainingPlan.year.in_((prev_year, year)),
                )
            )
        )
        .scalars()
        .all()
    )
    plans = (
        await session.execute(
            select(
                AnnualTrainingPlan.id,
                AnnualTrainingPlan.year,
                AnnualTrainingPlan.department,
            ).where(
                AnnualTrainingPlan.is_deleted.is_(False),
                AnnualTrainingPlan.department.in_(target_departments),
                AnnualTrainingPlan.year.in_((prev_year, year)),
            )
        )
    ).all()
    plan_meta = {row.id: (row.department, row.year) for row in plans}
    items_by_dept_year: dict[tuple[str, int], list[AnnualTrainingPlanItem]] = {}
    for item in plan_items:
        meta = plan_meta.get(item.plan_id)
        if not meta:
            continue
        items_by_dept_year.setdefault(meta, []).append(item)

    # 二级转训场次的考核方式（批次 assessment_method）
    assessment_methods = await _assessment_methods_for_l2(session, ledger_rows)

    # 逐切片组装
    jobs: list[tuple[SummarySlice, dict[str, Any], dict[str, Any], int]] = []
    for scope in scopes:
        dept_rows = [r for r in ledger_rows if _row_in_slice(r, scope)]
        year_rows = [r for r in dept_rows if r.training_date.year == year]
        prev_rows = [r for r in dept_rows if r.training_date.year == prev_year]

        year_sessions = _group_sessions(year_rows)
        prev_sessions = _group_sessions(prev_rows)
        l2_count = sum(1 for s in year_sessions if s.first.source_type == "factory_l2")
        sop_count = sum(
            1 for s in year_sessions if s.first.source_type == "sop_training"
        )
        manual_count = sum(1 for s in year_sessions if s.first.source_type == "manual")
        people_count = len({r.employee_number for r in year_rows})

        plan_for_year = items_by_dept_year.get((scope.department, year), [])
        plan_items_by_year = {
            y: items_by_dept_year.get((scope.department, y), [])
            for y in (prev_year, year)
        }

        main_data = {
            "year": year,
            "prev_year": prev_year,
            "next_year": year + 1,
            "scope_name": scope.scope_name,
            "total_sessions": l2_count + sop_count + manual_count,
            "l2_sessions": l2_count,
            "sop_sessions": sop_count,
            "dept_sessions": manual_count,
            "attendee_rows": len(year_rows),
            "avg_hours": _avg_hours_text(year_rows, people_count),
            "completion_rate": _completion_rate_text(plan_for_year),
            "qualified_rate": _qualified_rate_text(year_rows),
        }
        attachment_data = {
            "year": year,
            "prev_year": prev_year,
            "sessions": _attachment_session_rows(year_sessions, assessment_methods),
            "comparisons": _comparison_rows(
                year,
                prev_year,
                {year: year_sessions, prev_year: prev_sessions},
                plan_items_by_year,
            ),
        }
        jobs.append((scope, main_data, attachment_data, year))

    main_template, _ = await load_training_template_bytes(
        session, "annual_training_summary"
    )
    attachment_template, _ = await load_training_template_bytes(
        session, "annual_training_summary_attachment"
    )
    buffer = await asyncio.to_thread(
        _zip_summaries, main_template, attachment_template, jobs
    )

    today = date.today().strftime("%Y%m%d")
    scope_label = department or (
        "全部授权部门" if not hr_scope.is_unrestricted else "全厂"
    )
    filename = f"{year}年度培训总结_{scope_label}_{today}.zip"
    return buffer, filename
