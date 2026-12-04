"""班组级培训师候选算法与岗位族（service/trainers.py）。

纯函数接缝：只喂 HR 员工摘要，不连库。规则见任务书与 v8 §3.2。
"""

from __future__ import annotations

from datetime import date

from app.modules.hr.public_api import HrEmployeeBrief
from app.modules.safety.service.trainers import (
    SOURCE_DIRECT_MANAGER,
    SOURCE_LEADER,
    find_team_trainer_candidates,
    position_family,
)


def _emp(
    number: str,
    name: str,
    position: str,
    *,
    department: str = "一车间",
    status: str = "在职",
    manager: str | None = None,
) -> HrEmployeeBrief:
    return HrEmployeeBrief(
        employee_number=number,
        name=name,
        department=department,
        position=position,
        status=status,
        hire_date=date(2026, 11, 1),
        direct_manager_name=manager,
    )


# ── 岗位族 ──


def test_position_family_strips_the_longest_matching_suffix() -> None:
    assert position_family("达托结晶操作工") == "达托结晶"
    assert position_family("达托结晶主操") == "达托结晶"
    assert position_family("达托结晶班长") == "达托结晶"
    assert position_family("包装工") == "包装"
    assert position_family("维修工") == "维修"


def test_position_family_is_the_position_itself_when_nothing_is_left() -> None:
    # 整个职位名就是后缀：岗位族即自身（之后去找「工艺员班长」，通常没有）
    assert position_family("工艺员") == "工艺员"
    assert position_family("技术员") == "技术员"
    assert position_family("工") == "工"
    assert position_family("职员") == "职员"


# ── 候选六种情形 ──


def test_case_1_single_leader_is_the_only_candidate() -> None:
    newcomer = _emp("N1", "新人甲", "萃取操作工", manager="萃取班长")
    leader = _emp("L1", "萃取班长", "萃取班长")
    unrelated = _emp("X1", "结晶班长", "结晶班长")

    suggestion = find_team_trainer_candidates(newcomer, [newcomer, leader, unrelated])

    assert [(c.name, c.position, c.source_rule) for c in suggestion.candidates] == [
        ("萃取班长", "萃取班长", SOURCE_LEADER)
    ]
    assert suggestion.candidates[0].employee_number == "L1"
    assert suggestion.manager_ambiguous is False


def test_case_2_multiple_leaders_are_all_candidates() -> None:
    newcomer = _emp("N1", "新人甲", "结晶操作工")
    first = _emp("L2", "结晶班长乙", "结晶班长")
    second = _emp("L1", "结晶班长甲", "结晶班长")

    suggestion = find_team_trainer_candidates(newcomer, [newcomer, first, second])

    # 按工号排序，结果稳定
    assert [c.employee_number for c in suggestion.candidates] == ["L1", "L2"]
    assert {c.source_rule for c in suggestion.candidates} == {SOURCE_LEADER}


def test_case_3_no_leader_falls_back_to_direct_manager() -> None:
    newcomer = _emp("N1", "新人甲", "包装工", manager="车间主任丙")
    manager = _emp("M1", "车间主任丙", "车间主任")

    suggestion = find_team_trainer_candidates(newcomer, [newcomer, manager])

    assert [(c.name, c.employee_number, c.position, c.source_rule) for c in suggestion.candidates] == [
        ("车间主任丙", "M1", "车间主任", SOURCE_DIRECT_MANAGER)
    ]


def test_case_4_no_leader_and_no_direct_manager_means_no_candidate() -> None:
    newcomer = _emp("N1", "新人甲", "职员", manager=None)

    suggestion = find_team_trainer_candidates(newcomer, [newcomer])

    assert suggestion.candidates == []


def test_case_5_newcomer_who_is_a_leader_gets_other_leaders_of_same_process() -> None:
    newcomer = _emp("N1", "新人乙", "萃取班长", manager="车间主任丙")
    other = _emp("L1", "老班长", "萃取班长")

    suggestion = find_team_trainer_candidates(newcomer, [newcomer, other])

    assert [c.employee_number for c in suggestion.candidates] == ["L1"]  # 不含自己


def test_case_5b_newcomer_who_is_the_only_leader_falls_back_to_manager() -> None:
    newcomer = _emp("N1", "新人乙", "萃取班长", manager="车间主任丙")
    manager = _emp("M1", "车间主任丙", "车间主任")

    suggestion = find_team_trainer_candidates(newcomer, [newcomer, manager])

    assert [(c.name, c.source_rule) for c in suggestion.candidates] == [
        ("车间主任丙", SOURCE_DIRECT_MANAGER)
    ]


def test_case_6_leader_on_probation_counts_as_candidate() -> None:
    newcomer = _emp("N1", "新人甲", "萃取操作工")
    probation_leader = _emp("L1", "试用期班长", "萃取班长", status="试用期")

    suggestion = find_team_trainer_candidates(newcomer, [newcomer, probation_leader])

    assert [c.employee_number for c in suggestion.candidates] == ["L1"]


def test_leaders_outside_department_or_not_active_are_ignored() -> None:
    newcomer = _emp("N1", "新人甲", "萃取操作工", department="一车间")
    other_dept = _emp("L2", "二车间萃取班长", "萃取班长", department="二车间")
    left = _emp("L3", "离职萃取班长", "萃取班长", status="离职")

    suggestion = find_team_trainer_candidates(newcomer, [newcomer, other_dept, left])

    assert suggestion.candidates == []


def test_direct_manager_ambiguity_keeps_name_only() -> None:
    newcomer = _emp("N1", "新人甲", "包装工", manager="王五")
    first = _emp("W1", "王五", "包装工")
    second = _emp("W2", "王五", "包装工")

    suggestion = find_team_trainer_candidates(newcomer, [newcomer, first, second])

    assert len(suggestion.candidates) == 1
    assert suggestion.candidates[0].name == "王五"
    assert suggestion.candidates[0].employee_number is None
    assert suggestion.candidates[0].position is None
    assert suggestion.manager_ambiguous is True


def test_direct_manager_in_another_department_is_still_enriched() -> None:
    newcomer = _emp("N1", "新人甲", "包装工", department="包装车间", manager="生产经理")
    manager = _emp("M9", "生产经理", "经理", department="生产管理部")

    suggestion = find_team_trainer_candidates(newcomer, [newcomer, manager])

    assert suggestion.candidates[0].employee_number == "M9"
    assert suggestion.candidates[0].position == "经理"
    assert suggestion.manager_ambiguous is False
