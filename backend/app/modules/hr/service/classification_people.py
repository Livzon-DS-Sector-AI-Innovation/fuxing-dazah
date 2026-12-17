"""员工分类标签 → 人员目录：分类选项与按分类拉人（SOP 二级表与厂级二级转训共用）。

口径（2026-12-14 从 sop_training 抽出共享，两边行为一致）：
- 只认本人创建的分类清单与本人打的标签（按创建人隔离，看不到别人的分类/测试数据）；
- 分类人员跨部门联动：不按二级表/转训记录的部门过滤；
- 人员口径 = 培训人员名单（脱敏独立数据集），排除离职/待审批与非在岗（病/产/事假）；
- 数据范围：受限用户只统计/返回授权部门内的人员（员工标签/姓名/工号属于 PII）；
  授权带品种限定时再按可见工号集收窄（与培训名单同一规则）。
"""

from typing import Any

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.service.training_attendees import attendee_sql


async def classification_options(
    session: AsyncSession, hr_scope: HrAccessContext,
) -> list[dict[str, Any]]:
    """分类选项 = 当前用户在员工档案里的分类（清单 + 打过的标签）。

    员工档案「分类管理」建的清单即使尚未打标签（0 人）也展示；
    直接在员工行上打的标签（如「分类1/分类2」）同样出现——都是本人创建的
    分类，按创建人过滤，看不到别人的分类/测试数据。
    人数按标签全量统计（分类人员跨部门联动，不按使用它的记录部门过滤）；
    受限用户只统计授权部门内的人员（授权里「指定人员」的人不受部门限制）。
    """
    creator = hr_scope.user.name or hr_scope.user.employee_no or ""
    # 数据范围：受限用户只能看授权部门内的人员（员工标签/分类属于员工 PII）；
    # 授权带品种限定时再按可见工号集收窄（与名单同一规则）；授权「指定人员」不受部门限制
    dept_filter = ""
    variety_filter = ""
    tag_params: dict[str, Any] = {"creator": creator}
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            raise HTTPException(403, "数据范围限制：仅可访问本人相关数据")
        dept_filter = "AND (p.department = ANY(:scoped) OR p.employee_number = ANY(:named))"
        tag_params["scoped"] = sorted(hr_scope.scoped_departments)
        tag_params["named"] = sorted(hr_scope.named_employee_numbers)
        if hr_scope.visible_employee_numbers is not None:
            variety_filter = "AND p.employee_number = ANY(:visible)"
            tag_params["visible"] = sorted(hr_scope.visible_employee_numbers)
    # ① 本人的分类清单（员工档案「分类管理」）
    catalog = (await session.execute(
        text(
            "SELECT name FROM hr.employee_classifications "
            "WHERE is_deleted = false AND created_by = :creator ORDER BY created_at"
        ),
        {"creator": creator},
    )).fetchall()
    # ② 本人打过的标签计数（直接打标签没建清单的分类也在这里）
    # 人员口径 = 培训人员名单（脱敏独立数据集），不再读员工总表
    tag_rows = (await session.execute(
        text(f"""
            SELECT t.tag_name, count(DISTINCT t.employee_number)
            FROM hr.employee_tags t
            JOIN hr.training_roster_profiles p ON p.employee_number = t.employee_number
            WHERE t.is_deleted = false AND p.is_deleted = false
              AND t.created_by = :creator
              AND {attendee_sql('p')}
              {dept_filter}
              {variety_filter}
            GROUP BY t.tag_name
        """),
        tag_params,
    )).fetchall()
    counts = {r[0]: r[1] for r in tag_rows}
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in catalog:
        name = r[0]
        if name in seen:
            continue
        seen.add(name)
        result.append({"tag_name": name, "count": counts.get(name, 0)})
    for name, cnt in sorted(counts.items()):
        if name in seen:
            continue
        seen.add(name)
        result.append({"tag_name": name, "count": cnt})
    return result


async def personnel_by_classifications(
    session: AsyncSession, hr_scope: HrAccessContext, classification: list[str],
) -> list[dict[str, Any]]:
    """按自定义分类拉取人员（可传多个分类取并集；标签可多打，人员可重复分类）。

    分类人员跨部门联动：只认本人打的标签，不按二级表/转训记录的部门过滤；
    受限用户只返回授权部门内的人员（授权里「指定人员」的人不受部门限制）；
    授权带品种限定时再按可见工号集收窄。
    排除离职/待审批和员工状态非在岗（病假/产假/事假）的人。
    """
    # 数据范围：受限用户只能查授权部门（员工姓名/工号/岗位/状态属于 PII）；
    # 授权「指定人员」不受部门限制
    creator = hr_scope.user.name or hr_scope.user.employee_no or ""
    dept_filter = ""
    variety_filter = ""
    params: dict[str, Any] = {"tags": [c for c in classification if c.strip()], "creator": creator}
    if not params["tags"]:
        raise HTTPException(400, "请至少选择一个分类")
    if not hr_scope.is_unrestricted:
        if not hr_scope.scoped_departments:
            raise HTTPException(403, "数据范围限制：仅可访问本人相关数据")
        dept_filter = "AND (p.department = ANY(:scoped) OR p.employee_number = ANY(:named))"
        params["scoped"] = sorted(hr_scope.scoped_departments)
        params["named"] = sorted(hr_scope.named_employee_numbers)
        if hr_scope.visible_employee_numbers is not None:
            variety_filter = "AND p.employee_number = ANY(:visible)"
            params["visible"] = sorted(hr_scope.visible_employee_numbers)
    # 人员口径 = 培训人员名单（脱敏独立数据集，状态由培训管理独立维护）；
    # 与分类选项一致，只看本人打的标签，避免同名分类串到别人的测试数据
    rows = (await session.execute(
        text(f"""
            SELECT DISTINCT p.employee_number, p.name, p.position, p.status
            FROM hr.training_roster_profiles p
            JOIN hr.employee_tags t ON t.employee_number = p.employee_number
            WHERE t.is_deleted = false AND p.is_deleted = false
              AND t.tag_name = ANY(:tags) AND t.created_by = :creator
              AND {attendee_sql('p')}
              {dept_filter}
              {variety_filter}
            ORDER BY p.employee_number
        """),
        params,
    )).fetchall()
    return [
        {"employee_number": r[0], "name": r[1], "position": r[2], "status": r[3]}
        for r in rows
    ]
