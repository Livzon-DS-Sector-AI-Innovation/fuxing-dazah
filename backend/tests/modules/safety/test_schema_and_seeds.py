"""safety 六张表的结构约束与迁移种子数据。

种子数据（培训内容清单 20 条、部门安全员 27 行）由 Alembic 迁移写入，
这些用例依赖本地库已升到 head——与「表存在」是同一个前提。
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.safety.models import (
    DeptSafetyOfficer,
    TrainingArchive,
    TrainingContentItem,
    TrainingLevelProgress,
)
from tests.modules.safety.conftest import unique_tag

SEED_VERSION = "2026-12-03"

COMPANY_ITEMS = (
    "公司安全生产情况及安全生产基本知识（包括消防和职业卫生等方面）",
    "公司安全管理制度和劳动纪律",
    "从业人员安全生产权利和义务",
    "事故应急救援、事故应急预案演练及防范措施",
    "事故案例",
    "其他需要培训的内容",
)
DEPARTMENT_ITEMS = (
    "工作环境及危险因素",
    "所从事工种可能遭受的职业伤害和伤亡事故",
    "所从事工种的安全职责、操作技能及强制性标准",
    "自救互救、急救方法、疏散和现场紧急情况的处理",
    "安全设备设施、个人防护用品的使用和维护",
    "本部门安全生产状况及部门规章制度",
    "预防事故和职业危害的措施及应注意的安全事项",
    "有关事故案例",
    "其他需要培训的内容",
)
TEAM_ITEMS = (
    "岗位安全操作规程",
    "班岗位之间工作衔接配合的安全与职业卫生事项",
    "有关事故案例",
    "泄漏管理培训",
    "其他需要培训的内容",
)


def _archive(number: str) -> TrainingArchive:
    return TrainingArchive(
        archive_no=f"2026-{number}",
        employee_number=number,
        name="M1TEST-员工",
        department="M1TEST-部门",
        position="萃取操作工",
        hire_date=date(2026, 12, 1),
        overall_status="待启动",
        current_level="company",
    )


# ── 种子：培训内容清单 ──


async def test_seed_has_all_twenty_items_with_design_text(db_session: AsyncSession) -> None:
    rows = (await db_session.execute(select(TrainingContentItem))).scalars().all()
    by_level: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
    for row in rows:
        by_level[row.level_code].append((row.item_no, row.text, row.version))

    assert by_level["company"] == [
        (no, text, SEED_VERSION) for no, text in enumerate(COMPANY_ITEMS, start=1)
    ]
    assert by_level["department"] == [
        (no, text, SEED_VERSION) for no, text in enumerate(DEPARTMENT_ITEMS, start=1)
    ]
    assert by_level["team"] == [
        (no, text, SEED_VERSION) for no, text in enumerate(TEAM_ITEMS, start=1)
    ]
    assert len(rows) == 20


# ── 种子：部门安全员 ──


async def test_seed_has_department_officer_config(db_session: AsyncSession) -> None:
    # 只看迁移种子的行；开发库里造数／真机验证加的配置不算（M1TEST-、M2TEST- 等测试前缀）
    rows = {
        row.department_name: row
        for row in (await db_session.execute(select(DeptSafetyOfficer))).scalars()
        if not re.match(r"M\d+TEST-", row.department_name)
    }

    assert len(rows) == 27
    assert rows["仓储部"].leader_name == "陈娇"
    assert rows["仓储部"].supervising_leader_name == "温军贤"
    assert rows["仓储部"].safety_officer_name == "武春霞"
    assert rows["提炼工程二部"].safety_officer_name == "李伟豪"
    assert rows["财务部"].leader_name == "吴丽文"
    assert rows["财务部"].supervising_leader_name == "雷春建"
    assert rows["财务部"].safety_officer_name is None


# ── 部分唯一索引：软删除不占唯一键 ──


async def test_archive_number_is_unique_among_not_deleted(db_session: AsyncSession) -> None:
    number = f"M1T-U1-{unique_tag()}"

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(_archive(number))
            await db_session.flush()
            db_session.add(_archive(number))  # 同一编号的第二个未删除档案
            await db_session.flush()

    async with db_session.begin_nested():
        first = _archive(number)
        db_session.add(first)
        await db_session.flush()
        first.is_deleted = True
        await db_session.flush()
        db_session.add(_archive(number))  # 软删除后同一编号可以再建
        await db_session.flush()


async def test_level_progress_is_unique_per_archive_and_level(
    db_session: AsyncSession,
) -> None:
    archive = _archive(f"M1T-U2-{unique_tag()}")
    db_session.add(archive)
    await db_session.flush()

    def _progress() -> TrainingLevelProgress:
        return TrainingLevelProgress(
            archive_id=archive.id,
            level_code="company",
            level_status="待启动",
            required_hours=8,
        )

    db_session.add(_progress())
    await db_session.flush()

    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(_progress())  # 同一档案同一级次的第二行
            await db_session.flush()
