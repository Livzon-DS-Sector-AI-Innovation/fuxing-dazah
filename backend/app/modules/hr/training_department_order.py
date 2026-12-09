"""培训系统的部门顺序：培训管理里的部门下拉、页签、按部门的分组都用这一个顺序。

人事定的顺序（2026-12）：高管、QA、QC、菌种、发一、发二、提一、提二、提四、提五、提六、
精制、注册、生产、仓储、发酵工程、提炼半合成、提炼技术、安全、环保、设备、财务、采购、
人力、行政。

系统里存的是部门全名，且新旧组织架构并存（培训人员名单的体现部门还是「发酵工程一部 /
设备动力部」，员工档案已经是「发酵工程部 / 设备工程部 / 动力部」），所以按「关键字包含」
匹配，每个顺序位列出它名下的各种写法：

- 自上而下逐条匹配、命中即定序：「发酵工程一部 / 二部」先于「发酵工程」命中，不会被并进后者；
- 不在清单里的部门（新增部门、测试部门）排在清单之后，保持传入时的先后（接口里一般是名称序）；
- 「未分类」不是真实部门，固定垫底。

只管培训管理：部门管理、员工档案等页面的部门顺序不归这里管。
前端 lib/hr/departmentOrder.ts 是同一份规则的镜像（取自部门表、在页面里拼的下拉和页签
走它），改规则两边一起改。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy import Case, ColumnExpressionArgument, case, func, or_

UNCATEGORIZED_DEPARTMENT = "未分类"

# (顺序位的叫法, 命中它的关键字)，排列顺序即下拉顺序
TRAINING_DEPARTMENT_ORDER: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("高管", ("高管",)),
    ("QA", ("QA", "质量保证")),
    ("QC", ("QC", "质量控制")),
    ("菌种", ("菌种",)),
    ("发一", ("发酵工程一部", "发酵一部")),
    ("发二", ("发酵工程二部", "发酵二部")),
    ("提一", ("提炼工程一部", "提炼一部")),
    ("提二", ("提炼工程二部", "提炼二部")),
    ("提四", ("提炼工程四部", "提炼四部")),
    ("提五", ("提炼工程五部", "提炼五部")),
    ("提六", ("提炼工程六部", "提炼六部")),
    ("精制", ("精制",)),
    ("注册", ("注册",)),
    ("生产", ("生产",)),
    ("仓储", ("仓储",)),
    ("发酵工程", ("发酵工程",)),
    ("提炼半合成", ("提炼半合成",)),
    ("提炼技术", ("提炼技术",)),
    ("安全", ("安全",)),
    ("环保", ("环保",)),
    ("设备", ("设备", "动力")),
    ("财务", ("财务",)),
    ("采购", ("采购",)),
    ("人力", ("人力",)),
    ("行政", ("行政",)),
)

_UNLISTED_RANK = len(TRAINING_DEPARTMENT_ORDER)
UNCATEGORIZED_RANK = _UNLISTED_RANK + 1

def training_department_rank(department: str | None) -> int:
    """部门在培训顺序里的位置，越小越靠前。

    不在清单里的部门并列 _UNLISTED_RANK（排序时保持传入先后），「未分类」垫底。
    """
    name = (department or "").strip().lower()
    if name == UNCATEGORIZED_DEPARTMENT:
        return UNCATEGORIZED_RANK
    for index, (_label, keywords) in enumerate(TRAINING_DEPARTMENT_ORDER):
        if any(keyword.lower() in name for keyword in keywords):
            return index
    return _UNLISTED_RANK


def sort_training_departments(departments: Iterable[str | None]) -> list[str]:
    """部门名按培训顺序排（去重、去掉空值），并列的保持传入时的先后。"""
    return sorted(
        dict.fromkeys(d for d in departments if d and d.strip()),
        key=training_department_rank,
    )


def sort_by_training_department[T](items: Iterable[T], key: Callable[[T], str | None]) -> list[T]:
    """一组对象按各自的部门排成培训顺序，部门并列的保持原有先后。"""
    return sorted(items, key=lambda item: training_department_rank(key(item)))


def training_department_order_sql(
    department: ColumnExpressionArgument[str | None],
) -> Case[Any]:
    """同一套顺序的 SQL 表达式：给要靠数据库排序的分页列表当 order_by 的第一键。

    WHEN 按顺序位排列、取第一个命中的，与 training_department_rank 的逐条匹配一致；
    并列的由 order_by 后面的键决定。部门为空时落在「不在清单里」那一档。
    """
    lowered = func.lower(department)
    return case(
        *[
            (
                or_(*(lowered.like(f"%{keyword.lower()}%") for keyword in keywords)),
                index,
            )
            for index, (_label, keywords) in enumerate(TRAINING_DEPARTMENT_ORDER)
        ],
        (lowered == UNCATEGORIZED_DEPARTMENT, UNCATEGORIZED_RANK),
        else_=_UNLISTED_RANK,
    )
