"""报表用职级：培训人员名单按「职级 + 岗位类别 + 职务」自动计算的分级口径。

规则（2026-11 与培训管理确认，含 M 序列两轮修正）：
参与分级的人员 = 职级为 M 序列（管理岗阶梯，M1 起步即经理级）或
岗位类别为「管理」，或 职级为 S 序列且 ≥ S13（含 S13）。
在此范围内按职务（duty）关键词分级：
- 职务等于「总经理」→ 总经理级及以上
- 职务含 副总经理 / 总监 → 总监级（总监关键词优先于经理，
  覆盖「生产总监兼六部经理」这类兼任职务）；「工程师」→ 总监级
  仅适用于 S13 及以上（M 序列工程师如 M1 高级工程师按序列保底）
- 职务含「经理」且不含「总经理」→ 经理级
- M 序列人员职务未命中以上关键词时保底「经理级」（M1 高级工程师等）；
  「副总经理」「总经理助理」因包含「总经理」不落入经理级档
其余（非管理序列、S13 以下、无职务且非 M 序列等）→ 其他人员。

原始「级别」字段仍在脱敏名单白名单之外（不外显），仅作为本公式的输入；
名单对外只输出计算结果 report_level。
"""

import re
from typing import Any

from sqlalchemy import (
    Case,
    ColumnElement,
    ColumnExpressionArgument,
    Function,
    Integer,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    not_,
    or_,
)

REPORT_LEVEL_FIELD = "report_level"
REPORT_LEVEL_LABEL = "报表用职级"

LEVEL_GM = "总经理级及以上"
LEVEL_DIRECTOR = "总监级"
LEVEL_MANAGER = "经理级"
LEVEL_OTHER = "其他人员"

# 管理岗位类别值（M 序列管理岗在名单中的岗位类别）
MANAGEMENT_CATEGORY = "管理"

# S 序列参与分级的门槛（S13 及以上，含 S13）
_S_LEVEL_THRESHOLD = 13

_S_LEVEL_RE = re.compile(r"^[Ss](\d+)$")
_M_LEVEL_RE = re.compile(r"^[Mm]\d+$")
# 取 M 序列数字用（带捕获组；数字限 ASCII，与 SQL 侧的 [0-9] 一致）
_M_LEVEL_NUM_RE = re.compile(r"^[Mm]([0-9]+)$")

# 总监级关键词（优先匹配）：副总经理放在「经理」之前生效，
# 使「副总经理」不会因包含「经理」被误判为经理级；「总工程师」是总监级
# 头衔（如 M6 总工程师）。普通「工程师/高级工程师」→ 总监级仅对
# S13 及以上生效，M 序列按序列保底经理级（见 compute_report_level）。
_DIRECTOR_KEYWORDS = ("副总经理", "总监", "总工程师")
_S_DIRECTOR_KEYWORDS = _DIRECTOR_KEYWORDS + ("工程师",)


def _s_track_number(level: str | None) -> int | None:
    """解析 S 序列职级数字（S13 → 13）；非纯 S 职级（M 序列/实习生等）返回 None。"""
    if not level:
        return None
    m = _S_LEVEL_RE.match(level.strip())
    return int(m.group(1)) if m else None


def _m_track_number(level: str | None) -> int | None:
    """解析 M 序列职级数字（M3 → 3）；非纯 M 职级（S 序列/实习生等）返回 None。"""
    if not level:
        return None
    m = _M_LEVEL_NUM_RE.match(level.strip())
    return int(m.group(1)) if m else None


def compute_report_level(
    level: str | None, duty: str | None, job_category: str | None = None,
) -> str:
    """按 职级 + 岗位类别 + 职务 计算报表用职级（纯函数，名单行内即时计算）。"""
    lvl = (level or "").strip()
    s_num = _s_track_number(lvl)
    is_m_track = bool(_M_LEVEL_RE.match(lvl))
    is_mgmt_category = (job_category or "").strip() == MANAGEMENT_CATEGORY

    is_senior_s = s_num is not None and s_num >= _S_LEVEL_THRESHOLD
    if not is_senior_s and not is_m_track and not is_mgmt_category:
        return LEVEL_OTHER

    d = (duty or "").strip()
    if not d:
        # M 序列无职务也保底经理级；S13+/管理类无职务 → 其他人员
        return LEVEL_MANAGER if is_m_track else LEVEL_OTHER
    if d == "总经理":
        return LEVEL_GM
    director_keywords = _S_DIRECTOR_KEYWORDS if is_senior_s else _DIRECTOR_KEYWORDS
    if any(k in d for k in director_keywords):
        return LEVEL_DIRECTOR
    if "经理" in d and "总经理" not in d:
        return LEVEL_MANAGER
    # M 序列职务未命中关键词（高级工程师/总经理助理等）保底经理级
    return LEVEL_MANAGER if is_m_track else LEVEL_OTHER


# SQL 侧的正则：与上面两个同义，但数字写 [0-9]（PostgreSQL 的 \d 不保证只匹配 ASCII 数字）
_S_LEVEL_SQL_PATTERN = r"^[Ss][0-9]+$"
_M_LEVEL_SQL_PATTERN = r"^[Mm][0-9]+$"
_GM_DUTY = "总经理"
# str.strip() 会去掉的首尾空白里，真实数据会出现的那几种：半角 / 全角空格、制表、换行、不换行空格。
# 中文数据首尾带全角空格很常见，SQL 侧不去掉的话同一行筛选时会被判成另一个分级
_STRIP_CHARS = " \t\n\r\v\f\u00a0\u3000"


def _sql_strip(value: ColumnExpressionArgument[str | None]) -> Function[Any]:
    return func.btrim(func.coalesce(value, ""), _STRIP_CHARS)


def report_level_sql(
    level: ColumnExpressionArgument[str | None],
    duty: ColumnExpressionArgument[str | None],
    job_category: ColumnExpressionArgument[str | None],
) -> Case[Any]:
    """同一套分级规则的 SQL 表达式：名单按「报表用职级」筛选时在数据库侧判定。

    名单行上的分级是 compute_report_level 在 Python 里即时算的；名单分页在数据库，
    筛选只能在 SQL 里按同一规则判，否则「筛出来的人」和「行上显示的分级」对不上。
    改分级规则时两处一起改（tests 用一组输入逐个比对两边的判定）。
    """
    lvl = _sql_strip(level)
    d = _sql_strip(duty)
    # 取数字前先判是不是 S 职级：CASE 保证只在命中时才做整数转换（「实习转试用S7」转整数会报错）
    is_senior_s = case(
        (
            lvl.regexp_match(_S_LEVEL_SQL_PATTERN),
            cast(func.substr(lvl, 2), Integer) >= _S_LEVEL_THRESHOLD,
        ),
        else_=false(),
    )
    is_m_track = lvl.regexp_match(_M_LEVEL_SQL_PATTERN)
    in_scope = or_(
        is_senior_s, is_m_track,
        _sql_strip(job_category) == MANAGEMENT_CATEGORY,
    )
    # 「工程师 → 总监级」只对 S13 及以上生效，其余总监关键词不分序列（见 _S_DIRECTOR_KEYWORDS）
    has_director_keyword = or_(*(
        and_(
            d.contains(keyword),
            is_senior_s if keyword not in _DIRECTOR_KEYWORDS else literal(True),
        )
        for keyword in _S_DIRECTOR_KEYWORDS
    ))
    # M 序列保底经理级，其余保底其他人员
    manager_floor = case((is_m_track, literal(LEVEL_MANAGER)), else_=literal(LEVEL_OTHER))
    return case(
        (not_(in_scope), literal(LEVEL_OTHER)),
        (d == "", manager_floor),
        (d == _GM_DUTY, literal(LEVEL_GM)),
        (has_director_keyword, literal(LEVEL_DIRECTOR)),
        (and_(d.contains("经理"), not_(d.contains(_GM_DUTY))), literal(LEVEL_MANAGER)),
        else_=manager_floor,
    )


# ── 排序位：名单「按职位由高到低」排（见 service/training_roster_order）──
# 报表用职级由高到低；同一级里 M 序列排在所有 S 序列之前（管理序列再低也是管理层），
# 同序列数字大的在前；实习生 / 空值 / 认不出的写法为 0，排在最后
REPORT_LEVEL_RANK = {
    LEVEL_GM: 4, LEVEL_DIRECTOR: 3, LEVEL_MANAGER: 2, LEVEL_OTHER: 1,
}
_MANAGEMENT_TRACK_BONUS = 100


def report_level_rank(report_level: str | None) -> int:
    """报表用职级的高低（越大越靠前）；认不出的取值按「其他人员」。"""
    return REPORT_LEVEL_RANK.get(
        (report_level or "").strip(), REPORT_LEVEL_RANK[LEVEL_OTHER],
    )


def level_rank(level: str | None) -> int:
    """职级的高低（越大越靠前），规则见 REPORT_LEVEL_RANK 上方那段说明。"""
    m_number = _m_track_number(level)
    if m_number is not None:
        return _MANAGEMENT_TRACK_BONUS + m_number
    return _s_track_number(level) or 0


def level_rank_sql(level: ColumnExpressionArgument[str | None]) -> Case[Any]:
    """同一套职级高低的 SQL 表达式：名单分页在数据库侧排序。

    同 report_level_sql：先判序列再做整数转换，认不出的写法不会拿去转整数。
    """
    lvl = _sql_strip(level)
    number = cast(func.substr(lvl, 2), Integer)
    return case(
        (lvl.regexp_match(_M_LEVEL_SQL_PATTERN), number + literal(_MANAGEMENT_TRACK_BONUS)),
        (lvl.regexp_match(_S_LEVEL_SQL_PATTERN), number),
        else_=literal(0),
    )


def report_level_rank_sql(report_level: ColumnExpressionArgument[str | None]) -> Case[Any]:
    """报表用职级 → 排序位；入参是 report_level_sql(...) 的分级表达式。"""
    stripped = _sql_strip(report_level)
    return case(
        *[(stripped == literal(name), literal(rank)) for name, rank in REPORT_LEVEL_RANK.items()],
        else_=literal(REPORT_LEVEL_RANK[LEVEL_OTHER]),
    )


# 报表用职级 + 职级合成一个排序位：报表用职级在高位（一级压过所有职级），职级在低位。
# 名单按小组排时用它比较「组里职位最高的人」（见 service/training_roster_order）
_POSITION_RANK_SCALE = 1_000_000


def position_rank(report_level: str | None, level: str | None) -> int:
    """「报表用职级 + 职级」合成的一个排序位（越大越靠前）：先比报表用职级，同级再比职级。"""
    return report_level_rank(report_level) * _POSITION_RANK_SCALE + level_rank(level)


def position_rank_sql(
    report_rank: ColumnExpressionArgument[Any], level_rank_expr: ColumnExpressionArgument[Any],
) -> ColumnElement[Any]:
    """同一套合成排序位的 SQL 表达式；入参是 report_level_rank_sql(...) 与 level_rank_sql(...) 的结果。"""
    return report_rank * literal(_POSITION_RANK_SCALE) + level_rank_expr


# 小组负责人（名单「职务」列）：QC / 仓储 / 注册等叫「组长」，生产班组叫「班长」，副职带「副」
_GROUP_LEADER_TITLES = ("组长", "班长")
_DEPUTY_MARK = "副"


def group_leader_rank(duty: str | None) -> int:
    """小组负责人排在本组最前：组长 / 班长 0，副组长 / 副班长（含「仪表副班长」这类带前缀的）1，其余 2。"""
    d = (duty or "").strip()
    if not d.endswith(_GROUP_LEADER_TITLES):
        return 2
    return 1 if d[-3:].startswith(_DEPUTY_MARK) else 0


def group_leader_rank_sql(duty: ColumnExpressionArgument[str | None]) -> Case[Any]:
    """同一套「小组负责人在前」的 SQL 表达式：名单分页在数据库侧排序。"""
    d = _sql_strip(duty)
    is_leader = or_(*(d.endswith(title) for title in _GROUP_LEADER_TITLES))
    # 紧挨着「组长 / 班长」的那个字是「副」→ 副职
    is_deputy = and_(is_leader, func.left(func.right(d, 3), 1) == literal(_DEPUTY_MARK))
    return case((is_deputy, literal(1)), (is_leader, literal(0)), else_=literal(2))
