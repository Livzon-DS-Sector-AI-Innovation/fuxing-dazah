"""飞书「月度平衡表」行 → 平衡表批次组。

平台不自己算平衡表，改为读飞书月度平衡表的数据。这些测试从业务场景出发锁定读取
规则：哪些行进表（按月份）、批次怎么归组、行怎么排、数量/日期怎么取、异常怎么提示。
"""

from __future__ import annotations

import itertools
from datetime import date, datetime
from typing import Any

from app.core.time import APP_TZ
from app.modules.warehouse.precursor.balance import Signoff, build_report
from app.modules.warehouse.precursor.balance_records import period_months, read_balance

MATERIALS = frozenset({"丙酮", "盐酸", "硫酸", "三氯甲烷"})
NOVEMBER = (date(2026, 11, 1), date(2026, 11, 30))
_ids = itertools.count(1)


def _seg(text: str) -> list[dict[str, str]]:
    """公式列在飞书接口里的形态：文本片段数组。"""
    return [{"text": text, "type": "text"}]


def _person(*names: str) -> list[dict[str, str]]:
    """人员列在飞书接口里的形态：选了的人。"""
    return [{"id": f"ou_{name}", "name": name} for name in names]


def _brought(*names: str) -> dict[str, list[dict[str, str]]]:
    """人员列是公式从出入库表带出来时，飞书接口里的形态：{"users": [...]}（键是驼峰）。"""
    return {"users": [{"id": f"ou_{name}", "name": name} for name in names]}


def _row(**overrides: Any) -> dict[str, Any]:
    """一条 2026-11 的飞书月度平衡表记录：沿用上月结存的丙酮批次，提炼工程六部出库一次。"""
    fields: dict[str, Any] = {
        "月份": "2026-11",
        "序": _seg("1020260920"),
        "组内序": _seg("99999|017|提炼工程六部"),
        "首行": 1,
        "本月入库": 0,
        "证号": _seg("G35260385808448"),
        "备案证号": "G35260385808448",
        "批号": _seg("H26092001"),
        "批次": _seg("G35260385808448|H26092001"),
        "物料名称": _seg("丙酮"),
        "品名": _seg("丙酮"),
        "级别": _seg("CP级"),
        "入库单位": _seg("吨"),
        "上月转存": _seg("6.08"),
        "入库数量": _seg("/"),
        "入库时间": _seg("/"),
        "领料部门": "提炼工程六部",
        "出库单位": _seg("吨"),
        "出库数量": _seg("6.08"),
        "出库时间": _seg("2026-11-03-2026-11-14"),
        "本月结余": _seg("0"),
    }
    fields.update(overrides)
    return {"record_id": f"rec{next(_ids)}", "fields": fields}


def _hcl_bought_and_used_rows() -> list[dict[str, Any]]:
    """2026-11 真实数据的缩样：工业级盐酸 10207-261103，11-06 入库 30.38 吨，当天二部、五部各领一部分。

    取自 2026-11 真实数据：五部那行手填了「行序」=1，表里按「组内序」排在二部前面。
    """
    common: dict[str, Any] = {
        "序": _seg("3020261106"),
        "本月入库": 1,
        "证号": _seg("G35260454655756"),
        "备案证号": "*G35260454655756",
        "批号": _seg("10207-261103"),
        "批次": _seg("G35260454655756|10207-261103"),
        "物料名称": _seg("盐酸"),
        "品名": _seg("盐酸"),
        "级别": _seg("工业级"),
        "入库单位": _seg("吨"),
        "上月转存": _seg("/"),
        "入库数量": _seg("30.38"),
        "入库时间": _seg("2026-11-06"),
        "出库单位": _seg("吨"),
        "出库时间": _seg("2026-11-06"),
    }
    return [
        _row(
            **common,
            首行=1,
            组内序=_seg("99999|009|提炼工程二部"),
            领料部门="提炼工程二部",
            出库数量=_seg("23.545"),
            本月结余=_seg("0"),
        ),
        _row(
            **common,
            首行=0,
            组内序=_seg("00001|025|提炼工程五部"),
            领料部门="提炼工程五部",
            出库数量=_seg("6.835"),
            本月结余=_seg("23.545"),
        ),
    ]


class TestWhichRowsAreRead:
    def test_whole_month_reads_only_that_month(self) -> None:
        """整月时间段只取「月份」等于该月的行，其它月份的行不进表。"""
        items = [_row(), _row(月份="2026-10"), _row(月份="2026-12")]
        result = read_balance(items, *NOVEMBER, MATERIALS)
        assert result.months == ("2026-11",)
        assert [group.month for group in result.groups] == ["2026-11"]

    def test_partial_month_still_reads_the_whole_month(self) -> None:
        """时间段不是整月（如本月 1 日到今天）：平衡表按月维护，仍读该月整月的行。"""
        result = read_balance([_row()], date(2026, 11, 10), date(2026, 11, 20), MATERIALS)
        assert result.months == ("2026-11",)
        assert len(result.groups) == 1

    def test_period_across_months_reads_each_month_in_order(self) -> None:
        """跨月时间段：两个月都读，上个月的批次排在下个月前面。"""
        december = _row(
            月份="2026-12",
            序=_seg("1020261120"),
            批次=_seg("G35260503738660|H26112004"),
        )
        result = read_balance(
            [december, _row()], date(2026, 11, 15), date(2026, 12, 15), MATERIALS
        )
        assert result.months == ("2026-11", "2026-12")
        assert [group.month for group in result.groups] == ["2026-11", "2026-12"]

    def test_material_outside_list_is_skipped(self) -> None:
        """易制毒物料清单以外的物料不读。"""
        items = [_row(物料名称=_seg("硝酸"), 品名=_seg("硝酸"))]
        assert read_balance(items, *NOVEMBER, MATERIALS).groups == ()

    def test_period_months_lists_calendar_months(self) -> None:
        """时间段覆盖的自然月：整月一个；跨年也按先后列出。"""
        assert period_months(*NOVEMBER) == ("2026-11",)
        assert period_months(date(2026, 12, 20), date(2027, 1, 5)) == ("2026-12", "2027-01")


class TestGroupsAndOrder:
    def test_same_batch_rows_in_a_month_form_one_group(self) -> None:
        """同批次同月份的多行归为一个批次组，期末节余取最后一行。"""
        (group,) = read_balance(_hcl_bought_and_used_rows(), *NOVEMBER, MATERIALS).groups
        assert [(line.dept, line.qty, line.balance) for line in group.lines] == [
            ("提炼工程五部", "6.835", "23.545"),
            ("提炼工程二部", "23.545", "0"),
        ]
        assert group.closing == "0"

    def test_head_row_carries_inbound_and_cert(self) -> None:
        """入库数量/时间取「首行」那行；本月有入库时上月转存是「/」，证号按表里原样（带 *）。"""
        (group,) = read_balance(_hcl_bought_and_used_rows(), *NOVEMBER, MATERIALS).groups
        assert (group.has_inbound, group.inbound_qty, group.inbound_date) == (
            True,
            "30.38",
            "2026-11-06",
        )
        assert group.opening is None
        assert (group.cert_display, group.cert, group.batch) == (
            "*G35260454655756",
            "G35260454655756",
            "10207-261103",
        )

    def test_same_batch_in_two_months_are_two_groups(self) -> None:
        """同一批次在两个月各有一行时是两个批次组，各归各的月份。"""
        items = [_row(), _row(月份="2026-12", 上月转存=_seg("0"), 出库数量=_seg("/"))]
        result = read_balance(items, date(2026, 11, 1), date(2026, 12, 31), MATERIALS)
        assert [(group.month, group.opening) for group in result.groups] == [
            ("2026-11", "6.08"),
            ("2026-12", "0"),
        ]

    def test_manual_row_order_is_respected(self) -> None:
        """组内按「组内序」排：手填了行序的提炼工程五部排在二部前面，节余跟着行走。"""
        # 接口返回顺序故意与「组内序」相反，不能按返回顺序出表
        items = list(reversed(_hcl_bought_and_used_rows()))
        (group,) = read_balance(items, *NOVEMBER, MATERIALS).groups
        assert [(line.dept, line.balance) for line in group.lines] == [
            ("提炼工程五部", "23.545"),
            ("提炼工程二部", "0"),
        ]

    def test_groups_follow_the_sequence_column(self) -> None:
        """批次组按「序」排（品名顺序 + 首次入库日期），不按接口返回的先后。"""
        items = [*_hcl_bought_and_used_rows(), _row()]  # 盐酸(30…) 在前，丙酮(10…) 在后
        groups = read_balance(items, *NOVEMBER, MATERIALS).groups
        assert [group.name for group in groups] == ["丙酮", "盐酸"]

    def test_equal_sequence_keeps_table_order(self) -> None:
        """「序」相同的两个批次保持表里的先后，不另行重排。"""
        later_batch_first = _row(批号=_seg("H2611020"), 批次=_seg("G35260385808448|H2611020"))
        earlier_batch_second = _row(批号=_seg("H2611010"), 批次=_seg("G35260385808448|H2611010"))
        groups = read_balance([later_batch_first, earlier_batch_second], *NOVEMBER, MATERIALS).groups
        assert [group.batch for group in groups] == ["H2611020", "H2611010"]


class TestValues:
    def test_inbound_only_batch_has_no_outbound_values(self) -> None:
        """只入库没出库的批次：出库数量/出库时间无值（页面与导出显示「/」），节余 = 入库量。"""
        row = _row(
            本月入库=1,
            上月转存=_seg("/"),
            备案证号="*G35260463179323",
            证号=_seg("G35260463179323"),
            批号=_seg("10405-261101"),
            批次=_seg("G35260463179323|10405-261101"),
            组内序=_seg("99999|999|"),
            入库数量=_seg("9.44"),
            入库时间=_seg("2026-11-19"),
            领料部门=None,
            出库数量=_seg("/"),
            出库单位=_seg("/"),
            出库时间=_seg("/"),
            本月结余=_seg("9.44"),
        )
        group = read_balance([row], *NOVEMBER, MATERIALS).groups[0]
        (line,) = group.lines
        assert (line.qty, line.date_from, line.date_to, line.dept) == (None, None, None, "")
        assert (group.opening, group.inbound_qty, group.inbound_date, group.closing) == (
            None,
            "9.44",
            "2026-11-19",
            "9.44",
        )

    def test_quantities_are_normalized_to_three_decimals(self) -> None:
        """数量按 3 位小数规范化展示：8.000 → 8，30.380000 → 30.38；数值型单元格同样能读。"""
        row = _row(出库数量=_seg("8.000"), 本月结余=30.38)
        group = read_balance([row], *NOVEMBER, MATERIALS).groups[0]
        assert (group.lines[0].qty, group.lines[0].balance) == ("8", "30.38")

    def test_date_range_and_single_day(self) -> None:
        """出库时间是区间时拆成起止两天，单日时起止相同；date_text 与表里写法一致。"""
        ranged = read_balance([_row()], *NOVEMBER, MATERIALS).groups[0].lines[0]
        assert (ranged.date_from, ranged.date_to, ranged.date_text) == (
            "2026-11-03",
            "2026-11-14",
            "2026-11-03-2026-11-14",
        )
        single = read_balance([_row(出库时间=_seg("2026-11-26"))], *NOVEMBER, MATERIALS)
        line = single.groups[0].lines[0]
        assert (line.date_from, line.date_to, line.date_text) == ("2026-11-26",) * 3

    def test_units_are_normalized(self) -> None:
        """单位统一成半角：`升`、全角 `Ｌ` 都写成 `L`。"""
        row = _row(入库单位=_seg("升"), 出库单位=_seg("Ｌ"))
        assert read_balance([row], *NOVEMBER, MATERIALS).groups[0].unit == "L"

    def test_display_name_is_the_sheet_column(self) -> None:
        """品名取表里的「品名」列（含「品名手工」指定的写法），平台不再自己拼后缀。"""
        row = _row(物料名称=_seg("硫酸"), 品名=_seg("硫酸(试剂)"))
        group = read_balance([row], *NOVEMBER, MATERIALS).groups[0]
        assert (group.name, group.display_name) == ("硫酸", "硫酸(试剂)")

    def test_negative_balance_is_flagged(self) -> None:
        """上月转存或节余为负的批次打上 negative 标记，页面标红提示。"""
        row = _row(上月转存=_seg("-30.22"), 出库数量=_seg("6.835"), 本月结余=_seg("-37.055"))
        group = read_balance([row], *NOVEMBER, MATERIALS).groups[0]
        assert group.negative is True
        assert (group.opening, group.closing) == ("-30.22", "-37.055")

    def test_row_without_month_or_batch_is_dropped(self) -> None:
        """缺「月份」或「批次」的行归不进任何批次组，丢弃。"""
        items = [_row(月份=""), _row(批次=_seg(""))]
        assert read_balance(items, *NOVEMBER, MATERIALS).groups == ()


class TestFlagsAndWarnings:
    def test_feishu_flags_are_collected_without_changing_rows(self) -> None:
        """表里自带「缺行 / 重复」标记的行照常读入，并逐条记下供页面提示。"""
        row = _row(缺行=_seg("有出库记录没建行"), 重复=_seg("重复"))
        result = read_balance([row], *NOVEMBER, MATERIALS)
        assert len(result.groups) == 1
        assert result.flagged == (
            "2026-11 丙酮 G35260385808448|H26092001 提炼工程六部：重复",
            "2026-11 丙酮 G35260385808448|H26092001 提炼工程六部：有出库记录没建行",
        )

    def test_report_carries_groups_and_warns_for_negative(self) -> None:
        """读到的批次组装进报表；结存为负进数据提示，平衡表月份记在报表上。"""
        row = _row(上月转存=_seg("-30.22"), 出库数量=_seg("6.835"), 本月结余=_seg("-37.055"))
        balance = read_balance([row], *NOVEMBER, MATERIALS)
        report = build_report([], [], *NOVEMBER, MATERIALS, balance)
        assert report.balance_groups == balance.groups
        assert report.balance_months == ("2026-11",)
        (warning,) = report.warnings
        assert warning.code == "negative_balance"
        assert warning.samples == ("2026-11 丙酮 G35260385808448/H26092001：-37.055 吨",)

    def test_report_warns_for_feishu_flags(self) -> None:
        """表里自带的数据标记进报表的数据提示，每条各计一次。"""
        balance = read_balance([_row(缺行=_seg("有出库记录没建行"))], *NOVEMBER, MATERIALS)
        (warning,) = build_report([], [], *NOVEMBER, MATERIALS, balance).warnings
        assert (warning.code, warning.count) == ("balance_flag", 1)

    def test_clean_month_has_no_warnings(self) -> None:
        """数据正常的月份没有任何提示。"""
        balance = read_balance(_hcl_bought_and_used_rows(), *NOVEMBER, MATERIALS)
        assert build_report([], [], *NOVEMBER, MATERIALS, balance).warnings == ()


class TestSignatures:
    """平台上的三处签名：仓管员签名（入库侧，整批一处）、使用人签名、领料员签名（出库侧，逐行）。"""

    def test_unsigned_rows_stay_unsigned(self) -> None:
        """表里还没人签（现状数据就是这样）：三处签名都是空的，页面显示未签。"""
        (group,) = read_balance(_hcl_bought_and_used_rows(), *NOVEMBER, MATERIALS).groups
        assert group.keeper_sign == Signoff()
        assert all(line.user_sign == Signoff() and line.picker_sign == Signoff() for line in group.lines)

    def test_user_and_picker_sign_on_each_outbound_line(self) -> None:
        """使用人签名、领料员签名逐行取各自的「人员」列：同一批次的两行可以是不同的人。"""
        rows = _hcl_bought_and_used_rows()
        # rows[1] 是提炼工程五部（组内排前），rows[0] 是提炼工程二部
        rows[1]["fields"].update(使用人人员=_person("王五"), 领料人人员=_person("赵六"))
        rows[0]["fields"].update(使用人人员=_person("钱七"))
        (group,) = read_balance(rows, *NOVEMBER, MATERIALS).groups
        assert [(line.dept, line.user_sign, line.picker_sign) for line in group.lines] == [
            ("提炼工程五部", Signoff(("王五",), ("ou_王五",)), Signoff(("赵六",), ("ou_赵六",))),
            ("提炼工程二部", Signoff(("钱七",), ("ou_钱七",)), Signoff()),
        ]

    def test_keepers_on_every_row_are_merged_into_one_signature(self) -> None:
        """仓管员签名是整批入库签一次：组内两行各选过仓管员 → 合并去重成一份名单。"""
        rows = _hcl_bought_and_used_rows()
        rows[0]["fields"]["仓管员人员"] = _person("张三")
        rows[1]["fields"]["仓管员人员"] = _person("张三", "李四")
        group = read_balance(rows, *NOVEMBER, MATERIALS).groups[0]
        assert group.keeper_sign == Signoff(("张三", "李四"), ("ou_张三", "ou_李四"))

    def test_signing_time_columns_are_not_read(self) -> None:
        """表里的「…签字时间」列（修改时间类型，接口给毫秒时间戳）平台不读：签名处只有签的人。"""
        stamp = int(datetime(2026, 11, 6, 14, 5, tzinfo=APP_TZ).timestamp() * 1000)
        row = _row(
            本月入库=1,
            仓管员人员=_person("张三"),
            仓管员签字时间=stamp,
            使用人人员=_person("王五"),
            使用人签字时间=stamp,
            领料人人员=_person("赵六"),
            领用人签字时间=stamp,
        )
        group = read_balance([row], *NOVEMBER, MATERIALS).groups[0]
        (line,) = group.lines
        assert group.keeper_sign == Signoff(("张三",), ("ou_张三",))
        assert line.user_sign == Signoff(("王五",), ("ou_王五",))
        assert line.picker_sign == Signoff(("赵六",), ("ou_赵六",))

    def test_signing_time_alone_is_not_a_signature(self) -> None:
        """只有签字时间、人员列没人选：不算签过（签名处只认人员列）。"""
        stamp = int(datetime(2026, 11, 6, 14, 20, tzinfo=APP_TZ).timestamp() * 1000)
        row = _row(本月入库=1, 仓管员签字时间=stamp, 使用人签字时间=stamp)
        group = read_balance([row], *NOVEMBER, MATERIALS).groups[0]
        assert group.keeper_sign == Signoff()
        assert group.lines[0].user_sign == Signoff()

    def test_signature_reaches_the_report(self) -> None:
        """签名跟着批次组装进报表（页面据此显示），不影响行序与数量。"""
        rows = _hcl_bought_and_used_rows()
        rows[0]["fields"]["仓管员人员"] = _person("张三")
        balance = read_balance(rows, *NOVEMBER, MATERIALS)
        (group,) = build_report([], [], *NOVEMBER, MATERIALS, balance).balance_groups
        assert group.keeper_sign == Signoff(("张三",), ("ou_张三",))
        assert [(line.dept, line.qty) for line in group.lines] == [
            ("提炼工程五部", "6.835"),
            ("提炼工程二部", "23.545"),
        ]

    def test_signature_image_in_the_sign_column_is_noticed(self) -> None:
        """签字列里已经有签名图片：这一处记成已签过（提醒签字时跳过），人员名单照常显示。"""
        row = _row(
            本月入库=1,
            仓管员人员=_person("张三"),
            入库仓管员签名=[{"name": "签字_rec123_20261106_0850_AB12.png", "type": "image/png"}],
            使用人人员=_person("王五"),
            使用人签字=None,
        )
        group = read_balance([row], *NOVEMBER, MATERIALS).groups[0]
        assert group.keeper_sign == Signoff(("张三",), ("ou_张三",), True)
        assert group.lines[0].user_sign == Signoff(("王五",), ("ou_王五",), False)

    def test_keeper_is_signed_when_the_image_is_on_any_row_of_the_batch(self) -> None:
        """仓管员签名是整批一处：组内只要有一行签了名图片，这位仓管员就算签过，不再提醒。"""
        rows = _hcl_bought_and_used_rows()
        for row in rows:
            row["fields"]["仓管员人员"] = _person("张三")
        rows[1]["fields"]["入库仓管员签名"] = [{"name": "签字_x.png", "type": "image/png"}]
        group = read_balance(rows, *NOVEMBER, MATERIALS).groups[0]
        assert group.keeper_sign == Signoff(("张三",), ("ou_张三",), True)

    def test_each_signature_remembers_the_row_to_sign(self) -> None:
        """使用人、领料员签名逐行：每处签名记下自己所在行的 record_id，提醒卡片据此直达那一行。"""
        rows = _hcl_bought_and_used_rows()
        # rows[0] 是提炼工程二部，rows[1] 是提炼工程五部（组内排前）
        rows[0]["fields"].update(使用人人员=_person("王五"), 领料人人员=_person("赵六"))
        rows[1]["fields"].update(使用人人员=_person("钱七"))
        (group,) = read_balance(rows, *NOVEMBER, MATERIALS).groups
        by_dept = {line.dept: line for line in group.lines}
        assert by_dept["提炼工程二部"].user_sign.record_ids == (rows[0]["record_id"],)
        assert by_dept["提炼工程二部"].picker_sign.record_ids == (rows[0]["record_id"],)
        assert by_dept["提炼工程五部"].user_sign.record_ids == (rows[1]["record_id"],)

    def test_keeper_is_pointed_at_the_head_row_of_the_batch(self) -> None:
        """仓管员整批签一次，可能被选在组内好几行：记的是首行（带入库信息、仓管员该签的那行），
        哪怕另一行按「组内序」排在前面。"""
        rows = _hcl_bought_and_used_rows()
        for row in rows:
            row["fields"]["仓管员人员"] = _person("张三")
        head = next(row for row in rows if row["fields"]["首行"] == 1)
        group = read_balance(rows, *NOVEMBER, MATERIALS).groups[0]
        assert group.keeper_sign.record_ids == (head["record_id"],)

    def test_each_keeper_keeps_the_row_they_were_chosen_on(self) -> None:
        """两位仓管员选在不同行：各记各的行；首行没选到的那位指向自己被选中的那一行。"""
        rows = _hcl_bought_and_used_rows()
        rows[0]["fields"]["仓管员人员"] = _person("张三")
        rows[1]["fields"]["仓管员人员"] = _person("李四")
        group = read_balance(rows, *NOVEMBER, MATERIALS).groups[0]
        assert group.keeper_sign.names == ("张三", "李四")
        assert group.keeper_sign.record_ids == (rows[0]["record_id"], rows[1]["record_id"])

    def test_row_without_a_record_id_leaves_the_target_blank(self) -> None:
        """飞书没返回 record_id 的行照常读入：签名处记的行是空串（卡片上这一处只列文字，不出坏链接）。"""
        row = _row(本月入库=1, 仓管员人员=_person("张三"), 使用人人员=_person("王五"))
        del row["record_id"]
        group = read_balance([row], *NOVEMBER, MATERIALS).groups[0]
        assert group.keeper_sign.record_ids == ("",)
        assert group.lines[0].user_sign.record_ids == ("",)

    def test_persons_brought_in_by_a_formula_are_read_like_selected_ones(self) -> None:
        """平衡表的人员列改成公式跟着出入库表走（仓管员取自入库表、使用人/领料员取自出库表）：
        读出的签名人、open_id 和要签的那一行，要和手工在平衡表里选的完全一样。"""
        rows = _hcl_bought_and_used_rows()
        # rows[0] 是提炼工程二部，rows[1] 是提炼工程五部；王五在两条出库记录上都领过料
        rows[0]["fields"].update(
            仓管员人员=_brought("张三"), 使用人人员=_brought("王五", "王五"), 领料人人员=_brought("赵六")
        )
        rows[1]["fields"]["使用人人员"] = _brought("钱七")
        group = read_balance(rows, *NOVEMBER, MATERIALS).groups[0]
        assert group.keeper_sign == Signoff(("张三",), ("ou_张三",))
        by_dept = {line.dept: line for line in group.lines}
        assert by_dept["提炼工程二部"].user_sign == Signoff(("王五",), ("ou_王五",))
        assert by_dept["提炼工程二部"].picker_sign == Signoff(("赵六",), ("ou_赵六",))
        assert by_dept["提炼工程五部"].user_sign == Signoff(("钱七",), ("ou_钱七",))
        assert group.keeper_sign.record_ids == (rows[0]["record_id"],)
        assert by_dept["提炼工程二部"].user_sign.record_ids == (rows[0]["record_id"],)
