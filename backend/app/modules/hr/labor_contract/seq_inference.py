"""签订次数推算：把一位员工的全部合同（系统里已有的 + 待录入 / 导入的）按起始日排成
时间线编号。手工录入的缺省次数和批量导入的核对页共用这一套规则，两处编号一致。

存量合同的电子档常常不全（早期只有纸质件），所以不能只数个数：
- 第一份：起始日在入职日附近的算第 1 次；否则按「入职日期 + 期限规则」补位
  （距入职满 3 年至少第 2 次、满 9 年至少第 3 次），并提示入职时的合同没录入；
- 后续：前一份到期后紧接着签的顺延一号；中间断档的说明有合同没录入，从断档处起
  改按入职日期补位（取「上一份 + 1」与入职推算的较大者）；
- 系统里已有的合同是锚点，次数不动；新合同推出来的次数和锚点撞了就顺延并标出来，
  绝不悄悄改已有合同的次数。

推不准的不硬算：每条提示都带原文，回到核对页 / 录入表单由人确认或改写。
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta

from app.modules.hr.labor_contract.models import LaborContract

LEVEL_ERROR = "error"  # 不处理不能导入
LEVEL_HINT = "hint"  # 可以导入，建议核对

# 起始日离入职日超过这么久，视为入职时签的那份合同没有录入
FIRST_CONTRACT_TOLERANCE = timedelta(days=92)
# 前一份到期到后一份起始，间隔超过这么久算断档
GAP_TOLERANCE = timedelta(days=62)
# 前一份还没到期这么久就签了下一份，提示时间重叠
OVERLAP_TOLERANCE = timedelta(days=92)
# 公司期限规则：第 1 次 3 年、第 2 次 6 年、第 3 次起无固定期限
_RULE_YEARS = {1: 3, 2: 6}


@dataclass(frozen=True, slots=True)
class Flag:
    """一条推算提示：level 决定核对页上是红色「需处理」还是黄色「请核对」。"""

    level: str
    code: str
    text: str

    def as_dict(self) -> dict[str, str]:
        return {"level": self.level, "code": self.code, "text": self.text}


@dataclass(frozen=True, slots=True)
class SeqItem:
    """时间线上的一份合同。existing_seq 非空 = 系统里已有的合同（锚点）；override_seq
    非空 = 人已经明确了次数，不再推算、只做校验。"""

    key: str
    start_date: date
    end_date: date | None
    existing_seq: int | None = None
    override_seq: int | None = None


@dataclass(slots=True)
class SeqAssigned:
    key: str
    seq_no: int
    flags: list[Flag] = field(default_factory=list)


def _shift_years(d: date, years: int) -> date:
    """按整年平移日期（闰日 2/29 落到 2/28）。"""
    try:
        return d.replace(year=d.year + years)
    except ValueError:
        return d.replace(year=d.year + years, month=2, day=28)


def hire_date_usable(hire_date: date | None) -> bool:
    """入职日期缺失或是明显占位（年份早于 1950）时不能拿来推算。"""
    return hire_date is not None and hire_date.year >= 1950


def infer_seq_from_hire(hire_date: date | None, start_date: date) -> int:
    """按入职日期 + 期限规则给出签订次数的下限。

    第 1 次 3 年、第 2 次 6 年（累计满 9 年）、第 3 次起无固定期限，自每份合同
    起始日起算：距入职不足 3 年 → 1；满 3 年不足 9 年 → 2；满 9 年 → 3。
    入职日期不可用或合同起始日早于入职日 → 1。
    """
    if hire_date is None or hire_date.year < 1950 or start_date < hire_date:
        return 1
    if start_date >= _shift_years(hire_date, 9):
        return 3
    if start_date >= _shift_years(hire_date, 3):
        return 2
    return 1


def _relation(prev_end: date | None, start: date) -> tuple[str, str]:
    """后一份相对前一份到期日的位置，返回 (位置, 前一份到期日的写法)。

    位置：contiguous 接着签 / gap 断档 / overlap 重叠 / after_open 前一份无固定期限。
    """
    if prev_end is None:
        return "after_open", "（无固定期限）"
    gap = start - prev_end
    if gap > GAP_TOLERANCE:
        return "gap", prev_end.isoformat()
    if gap < -OVERLAP_TOLERANCE:
        return "overlap", prev_end.isoformat()
    return "contiguous", prev_end.isoformat()


def _next_free(seq: int, used: set[int]) -> int:
    while seq in used:
        seq += 1
    return seq


def term_rule_flag(seq_no: int, start: date, end: date | None) -> Flag | None:
    """期限和公司期限规则对不上时提示核对（历史上有非标准期限，所以只是提示）。"""
    if seq_no >= 3:
        if end is not None:
            return Flag(
                LEVEL_HINT, "term_rule",
                f"第 3 次起按公司规则应为无固定期限，这份合同到 {end.isoformat()} 到期",
            )
        return None
    expected = _RULE_YEARS.get(seq_no)
    if expected is None:
        return None
    if end is None:
        return Flag(
            LEVEL_HINT, "term_rule",
            f"第 {seq_no} 次按公司规则为 {expected} 年期，这份是无固定期限",
        )
    actual = (end - start).days / 365.25
    if abs(actual - expected) >= 1:
        return Flag(
            LEVEL_HINT, "term_rule",
            f"第 {seq_no} 次按公司规则为 {expected} 年期，这份约 {actual:.1f} 年",
        )
    return None


def assign_sequence(
    items: Sequence[SeqItem], hire_date: date | None,
) -> dict[str, SeqAssigned]:
    """给一位员工的合同时间线编号，返回 {key: 次数与提示}（顺序与 items 无关）。

    调用方保证 items 是同一位员工的合同、起始日有效。已有合同（existing_seq）
    的次数原样保留；起始日相同的两份，已有合同排前面，后到的那份会被提示可能重复。
    """
    if not items:
        return {}
    hire = hire_date if hire_date_usable(hire_date) else None
    # 已有合同占掉的次数（多份已有合同之间本来就不会重号）
    used: set[int] = {item.existing_seq for item in items if item.existing_seq is not None}
    result: dict[str, SeqAssigned] = {}
    prev_seq = 0
    prev_start: date | None = None
    prev_end: date | None = None
    # 从入职时起的合同是否连续齐全；一旦断档，后面改按入职日期补位
    complete = True

    ordered = sorted(items, key=lambda it: (it.start_date, it.existing_seq is None))
    for item in ordered:
        flags: list[Flag] = []
        is_anchor = item.existing_seq is not None

        if item.override_seq is not None:
            seq_no = item.override_seq
            if seq_no < 1:
                flags.append(Flag(LEVEL_ERROR, "seq_invalid", "签订次数必须是从 1 开始的整数"))
            elif seq_no in used:
                flags.append(Flag(
                    LEVEL_ERROR, "seq_taken", f"这位员工已经有第 {seq_no} 次的合同了",
                ))
            elif seq_no <= prev_seq:
                flags.append(Flag(
                    LEVEL_ERROR, "seq_out_of_order",
                    f"这份合同签在上一份（第 {prev_seq} 次）之后，次数不能比它小",
                ))
        elif item.existing_seq is not None:
            seq_no = item.existing_seq
        else:
            if prev_seq == 0:
                at_hire = (
                    hire is not None
                    and (item.start_date - hire) <= FIRST_CONTRACT_TOLERANCE
                )
                complete = at_hire
                if at_hire:
                    seq_no = 1
                else:
                    seq_no = infer_seq_from_hire(hire, item.start_date)
                    if hire is not None:
                        flags.append(Flag(
                            LEVEL_HINT, "not_from_hire",
                            f"入职（{hire.isoformat()}）时签的那份合同还没有录入，"
                            f"按入职年限推为第 {seq_no} 次",
                        ))
            else:
                relation, prev_end_text = _relation(prev_end, item.start_date)
                if relation == "gap":
                    if complete:
                        complete = False
                    flags.append(Flag(
                        LEVEL_HINT, "gap",
                        f"上一份合同 {prev_end_text} 到期，这一份 {item.start_date.isoformat()} "
                        "才起始，中间可能还有合同没有录入",
                    ))
                elif relation == "overlap":
                    flags.append(Flag(
                        LEVEL_HINT, "overlap",
                        f"上一份合同 {prev_end_text} 才到期，与这一份时间重叠",
                    ))
                elif relation == "after_open":
                    flags.append(Flag(
                        LEVEL_HINT, "after_open", "上一份是无固定期限合同，之后又签了这一份",
                    ))
                if complete and relation == "contiguous":
                    seq_no = prev_seq + 1
                else:
                    seq_no = max(prev_seq + 1, infer_seq_from_hire(hire, item.start_date))
                if item.start_date == prev_start:
                    flags.append(Flag(
                        LEVEL_HINT, "same_start",
                        "与上一份合同起始日相同，可能是同一份合同传了两个文件",
                    ))
            # 推出来的次数被已有合同占着（时间线上排在后面的已有合同也算）：
            # 不改已有合同，这份顺延并标红，等人核对
            if seq_no in used:
                flags.append(Flag(
                    LEVEL_ERROR, "seq_taken",
                    f"按时间顺序应为第 {seq_no} 次，但这位员工已经有第 {seq_no} 次的合同；"
                    f"请先核对已有合同的次数，或在这里明确填写这份的次数",
                ))
                seq_no = _next_free(seq_no, used)

        # 次数本身已经标红（填错、撞号）时，不再按这个次数叠加期限提示
        if not is_anchor and not any(flag.level == LEVEL_ERROR for flag in flags):
            rule_flag = term_rule_flag(seq_no, item.start_date, item.end_date)
            if rule_flag is not None:
                flags.append(rule_flag)

        result[item.key] = SeqAssigned(key=item.key, seq_no=seq_no, flags=flags)
        used.add(seq_no)
        prev_seq = seq_no
        prev_start = item.start_date
        prev_end = item.end_date
    return result


def default_seq_no(
    existing: Iterable[LaborContract], *, start_date: date, end_date: date | None,
    hire_date: date | None,
) -> int:
    """新录一份合同的缺省次数：放进这位员工已有的合同时间线里按同一套规则推。

    已有合同原样作为锚点；新合同排在时间线上对应的位置，所以补录早年合同的
    次数不会被「已有份数 + 1」顶到最后。
    """
    items = [
        SeqItem(
            key=f"existing-{index}", start_date=c.start_date, end_date=c.end_date,
            existing_seq=c.seq_no,
        )
        for index, c in enumerate(existing)
    ]
    items.append(SeqItem(key="new", start_date=start_date, end_date=end_date))
    return assign_sequence(items, hire_date)["new"].seq_no
