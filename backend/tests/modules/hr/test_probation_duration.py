"""试用期到期日推算（Employee.computed_probation_end / computed_probation_days_left）— 业务规则测试。

转正流程不在平台上办，但名册、员工档案页、每日转正提醒都靠这两个派生值判断「还有多久到期」：
一般岗位 3 个月、重点岗位 6 个月，档案里显式登记的到期日优先。
"""

from datetime import date

from app.modules.hr.models import Employee
from tests.modules.hr.probation_fixtures import (
    fixed_duration_cache,  # noqa: F401 — 夹具随导入对本文件生效
)


def test_computed_probation_end_derived() -> None:
    """一般岗位的试用期到期日由入职日推导：入职 + 3 个月 - 1 天，剩余天数随之可算。"""
    hire = date(2026, 8, 15)
    employee = Employee(name="x", employee_number="x1", department="d", position="p",
                        hire_date=hire, status="试用期", status_category="试用期")
    assert employee.computed_probation_end == date(2026, 11, 14)
    assert employee.computed_probation_days_left is not None


def test_computed_probation_end_key_position_six_months() -> None:
    """重点岗位试用期更长：到期日按入职 + 6 个月 - 1 天推导。"""
    hire = date(2026, 5, 1)
    employee = Employee(name="x", employee_number="x1b", department="d", position="p",
                        hire_date=hire, status="试用期", status_category="试用期",
                        is_key_position=True)
    assert employee.computed_probation_end == date(2026, 10, 31)


def test_computed_probation_explicit_and_non_probation() -> None:
    """档案里显式登记的到期日优先于规则推导；非试用状态的员工没有到期日与剩余天数。"""
    hire = date(2026, 1, 1)
    employee = Employee(name="x", employee_number="x2", department="d", position="p",
                        hire_date=hire, status="试用期", status_category="实习转试用",
                        probation_end_date=date(2026, 12, 31))
    assert employee.computed_probation_end == date(2026, 12, 31)  # 显式值优先

    regular = Employee(name="y", employee_number="x3", department="d", position="p",
                       hire_date=hire, status="在职", status_category="正式")
    assert regular.computed_probation_end is None
    assert regular.computed_probation_days_left is None
