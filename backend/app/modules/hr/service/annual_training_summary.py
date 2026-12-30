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
import json
import logging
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

logger = logging.getLogger(__name__)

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
    jobs: Sequence[tuple[SummarySlice, dict[str, Any], dict[str, Any], int, dict[str, list[str]]]],
) -> BytesIO:
    """同步打包：每切片正文 + 附件两份 docx 进一个 zip（放线程跑不卡事件循环）。"""
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for scope, main_data, attachment_data, job_year, narrative in jobs:
            base = f"{job_year}年度培训总结"
            archive.writestr(
                f"{base}-{scope.file_scope}.docx",
                generate_annual_summary_main_sync(
                    {**main_data, "narrative": narrative},
                    template_bytes=main_template,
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

    # ─── AI 叙述段占位：台账取回后在下方生成（失败静默回退固定文案） ───
    narrative_by_scope: dict[str, dict[str, list[str]]] = {}

    def _scope_key(s: SummarySlice) -> str:
        return f"{s.department}::{s.variety or ''}"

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

    # ─── AI 叙述段：一次汇总调用，按小节返回各切片的行文；失败静默回退固定文案 ───
    try:
        from app.modules.hr.ai_service import AiChatService
        from app.modules.hr.config import HR_AI_API_KEY, HR_AI_MODEL

        if HR_AI_API_KEY:
            # 收集全部切片的事实包：AI prompt 用的轻量事实，数字全部来自真实台账
            fact_payload: list[dict[str, Any]] = []
            for scope in scopes:
                dept_rows = [r for r in ledger_rows if _row_in_slice(r, scope)]
                year_rows_f = [r for r in dept_rows if r.training_date.year == year]
                year_sessions_f = _group_sessions(year_rows_f)
                fact_payload.append({
                    "scope": scope.scope_name,
                    "l2": sum(1 for s in year_sessions_f if s.first.source_type == "factory_l2"),
                    "sop": sum(1 for s in year_sessions_f if s.first.source_type == "sop_training"),
                    "manual": sum(1 for s in year_sessions_f if s.first.source_type == "manual"),
                    "people": len({r.employee_number for r in year_rows_f}),
                    "subjects": [s.subject for s in year_sessions_f if s.subject][:40],
                })
            summary_prompt = (
                "你是药厂培训管理助手，为公司撰写年度培训总结报告的正文叙述段。\n"
                f"以下是{year}年各部门/品种切片的真实培训统计（全部来自培训台账系统，"
                "是唯一允许使用的事实来源）：\n"
                f"{json.dumps(fact_payload, ensure_ascii=False, indent=1)}\n\n"
                "要求：\n"
                "1. 为每个切片生成四个小节的正文：overview（概述）、detail（培训详情及分析）、"
                "summary（培训总结）、improvement（改进提升回顾）。\n"
                "2. 行文风格参考公司正式总结报告：概述段引用《员工培训管理程序》（SOP.01.1102）"
                "和年度培训总计划（TEM.01.1107）及部门年度培训计划（TEM.01.1101.004）；"
                "详情段写总场数与各类培训场次占比并列举培训主题；总结段按 A培训时长、"
                "B.培训完成情况及效果 分条；改进提升回顾按条目列出。\n"
                "3. 严禁编造任何数字、培训主题、人名或事实。所有数字必须与给定统计一致；"
                "统计里没有的信息不要写。summary 小节只写 A、B 两条（C/D/E 留给人工）。\n"
                "4. 每段 2-4 句，正式书面语，不要出现 markdown 符号。\n"
                '5. 以 JSON 返回：{"sections": {"<scope名>": {"overview": ["段落"], '
                '"detail": ["段落"], "summary": ["段落"], "improvement": ["段落"]}}}'
            )
            ai_result = await AiChatService.call_json(
                summary_prompt,
                system_prompt=(
                    "你是培训管理助手。严格基于给定统计撰写总结，只输出合法 JSON，"
                    "禁止编造统计中没有的数字或培训主题。"
                ),
                model=HR_AI_MODEL or None,
            )
            sections = ai_result.get("sections") or {}
            if isinstance(sections, dict):
                # 校验：AI 文本里出现的数字必须都来自我们喂给它的统计（防编造），
                # 按切片允许的数字集合 = 场次/人数/年份本身
                allowed_by_scope: dict[str, set[str]] = {}
                for fact, scope in zip(fact_payload, scopes, strict=False):
                    nums = {str(year), str(fact["l2"]), str(fact["sop"]), str(fact["manual"]),
                            str(fact["people"])}
                    nums.discard("0")
                    allowed_by_scope[scope.scope_name] = nums
                for scope in scopes:
                    text_by_sec = sections.get(scope.scope_name)
                    if not isinstance(text_by_sec, dict):
                        continue
                    allowed = allowed_by_scope[scope.scope_name]
                    ok = True
                    for sec_key in ("overview", "detail", "summary", "improvement"):
                        paras = text_by_sec.get(sec_key)
                        if not isinstance(paras, list):
                            ok = False
                            break
                        for para in paras:
                            if not isinstance(para, str) or not para.strip():
                                ok = False
                                break
                            # 数字校验：段落里的独立数字都要在允许集里
                            for num in re.findall(r"\d+", para):
                                if num not in allowed:
                                    ok = False
                                    break
                            if not ok:
                                break
                        if not ok:
                            break
                    if ok:
                        merged = {
                            k: [str(p).strip() for p in text_by_sec[k] if isinstance(p, str) and p.strip()]
                            for k in ("overview", "detail", "summary", "improvement")
                            if isinstance(text_by_sec.get(k), list)
                        }
                        if merged:
                            narrative_by_scope[_scope_key(scope)] = merged
            logger.info(
                "年度总结 AI 叙述段：成功 %d/%d 切片",
                len(narrative_by_scope), len(scopes),
            )
        else:
            logger.info("年度总结 AI 叙述段：未配置 HR_AI_API_KEY，使用固定文案")
    except Exception as exc:  # noqa: BLE001 — AI 失败不阻断导出，回退固定文案
        logger.warning("年度总结 AI 叙述段生成失败，回退固定文案：%s", exc)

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

    def _narrative_for(scope: SummarySlice, main_data: dict[str, Any],
                       year_sessions: list[_SessionRows]) -> dict[str, list[str]]:
        """四个小节的叙述文本：数字与主题全部来自该切片的真实台账，不编内容。

        C/E 战略评价句、次年计划是当年经营层面的事，系统只给数据句和留白提示，
        不替人下结论——生成后在 Word 里补当年实际项目即可。
        """
        year = main_data["year"]
        scope_label = scope.scope_name
        subjects = "、".join(s.subject for s in year_sessions if s.subject) or "——"

        overview = [
            f"{scope_label}根据《员工培训管理程序》（SOP.01.1102）和（{year}年）公司年度培训"
            f"总计划（TEM.01.1107）及{year}年部门年度培训计划（TEM.01.1101.004），通过对{year}年"
            f"所进行的所有培训活动进行分析及回顾，从中总结经验及改进方向，以确保公司所进行的所有"
            f"培训活动能使员工本人明确自己的岗位任务、职责和目标，提高人员素质，改进工作质量，"
            f"保证产品质量，也为今后培训工作的持续改进提供数据支持。",
        ]

        detail: list[str] = [
            f"{year}年{scope_label}培训工作开展情况：截至总结编制时，共举办培训"
            f"{main_data['total_sessions']}场（其中二级转训{main_data['l2_sessions']}场、"
            f"SOP培训{main_data['sop_sessions']}场、部门自行组织{main_data['dept_sessions']}场），"
            f"参训{main_data['attendee_rows']}人次。主要培训内容包括：{subjects}。",
        ]
        if main_data["completion_rate"] != "——":
            detail.append(
                f"部门年度培训计划共{main_data['plan_total']}项，已完成{main_data['plan_done']}项，"
                f"完成率{main_data['completion_rate']}。"
            )
        else:
            detail.append("本年度无部门年度培训计划，完成率以「——」计。")

        avg_hours = main_data["avg_hours"]
        summary_lines = [
            f"A培训时长方面：{year}年{scope_label}单人平均培训时长"
            + (
                f"达到了 {avg_hours} 小时"
                if avg_hours != "——"
                else "因台账课时未录全暂不统计"
            )
            + "（自学类培训按培训内容多少，每次培训按8-24小时计算时长），通过合理安排各类型培训"
            "课程的时长及频次，使得不同岗位、不同层级的员工都能在规定时间内系统地接受培训。",
            f"B.培训完成情况及效果：{year}年部门年度培训计划完成率{main_data['completion_rate']}，"
            f"参训员工考核合格率{main_data['qualified_rate']}。因事假、病假、产假等原因未参训人员"
            f"于返岗后由部门培训师补训，保障培训覆盖与效果。",
            f"C.培训内容调整与战略适配性：（请结合当年实际填写，如与上年相比新增或调整的培训及原因；"
            f"系统按台账口径统计，本年度{main_data['l2_sessions']}场二级转训、"
            f"{main_data['dept_sessions']}场部门自行组织培训的主题与上年对比见附件表2。）",
            "D.适应行业及员工个人发展：（请结合当年实际填写，如组织员工参加的外部培训、"
            "新技能类培训项目及对员工知识面与技能范畴的拓展。）",
            "E.培训时间灵活调整：公司重视培训内容的及时更新，根据各部门工作安排调整培训时间"
            "以确保员工能够全员参与，并取得良好的培训效果。",
        ]

        improvement = [
            f"{year}年度改进回顾：（请结合当年实际填写，如基于法规政策更新、贴合企业战略需求、"
            f"关注员工发展需求、教学方法探索、引入外部资源等方面的改进；本年度培训明细见附件。）",
        ]

        return {
            "overview": overview,
            "detail": detail,
            "summary": summary_lines,
            "improvement": improvement,
        }

    # 逐切片组装
    jobs: list[tuple[SummarySlice, dict[str, Any], dict[str, Any], int, dict[str, list[str]]]] = []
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

        # 计划完成数（去重口径与 _completion_rate_text 一致）：叙述段引用
        plan_unique: dict[str, bool] = {}
        for item in plan_for_year:
            key = _match_key(item.content_and_textbook)
            done = (item.tracking_status or "").strip() == "完成"
            plan_unique[key] = plan_unique.get(key, False) or done
        plan_total = len(plan_unique)
        plan_done = sum(1 for done in plan_unique.values() if done)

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
            "plan_total": plan_total,
            "plan_done": plan_done,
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
        jobs.append((
            scope, main_data, attachment_data, year,
            narrative_by_scope.get(_scope_key(scope))
            or _narrative_for(scope, main_data, year_sessions),
        ))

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
