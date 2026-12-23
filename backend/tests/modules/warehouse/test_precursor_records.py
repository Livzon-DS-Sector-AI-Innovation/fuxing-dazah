"""易制毒三表：飞书记录归一化。

飞书多维表的字段值形态不固定（公式列是文本片段数组、数值列可能是字符串、
日期是毫秒时间戳、手填证号带 ``*`` 和尾点）。这些测试锁定「各种脏形态都能
归一成可用于计算的记录」这一契约。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from app.core.time import APP_TZ
from app.modules.warehouse.precursor.records import (
    ISSUE_INVALID_CERT,
    ISSUE_INVALID_QTY,
    ISSUE_MISSING_CERT,
    ISSUE_MISSING_DATE,
    ISSUE_MULTI_CERT,
    Person,
    names_of,
    normalize_cert,
    normalize_unit,
    parse_record,
    persons_of,
    text_of,
    to_date,
    to_datetime,
    to_decimal,
)

BEIJING = APP_TZ


def ms(year: int, month: int, day: int) -> int:
    """北京时间某天 0 点对应的毫秒时间戳（飞书日期列的存储形态）。"""
    return int(datetime(year, month, day, tzinfo=BEIJING).timestamp() * 1000)


class TestTextExtraction:
    def test_text_of_joins_formula_segments(self) -> None:
        """公式列返回文本片段数组，应拼接成完整文本（证号/批号都走这条路）。"""
        assert text_of([{"text": "G3526", "type": "text"}, {"text": "0463179323", "type": "text"}]) == (
            "G35260463179323"
        )

    def test_text_of_handles_plain_and_empty(self) -> None:
        """普通字符串去空白；空值/空数组都得到空串，不能抛错。"""
        assert text_of("  丙酮 ") == "丙酮"
        assert text_of(None) == ""
        assert text_of([]) == ""
        assert text_of({"name": "张三"}) == "张三"

    def test_to_decimal_accepts_string_number(self) -> None:
        """飞书数值列常回字符串（"29.8"），须能转成精确 Decimal。"""
        assert to_decimal("29.8") == Decimal("29.8")
        assert to_decimal(30) == Decimal(30)

    def test_to_decimal_rejects_garbage(self) -> None:
        """非数值、空值得到 None，由上层记为「数量非法」而不是崩溃。"""
        assert to_decimal("约两吨") is None
        assert to_decimal("") is None
        assert to_decimal(None) is None

    def test_to_date_uses_beijing_midnight(self) -> None:
        """飞书日期是毫秒时间戳，按北京时间取日期（ UTC 16:00 = 次日 0 点）。"""
        assert to_date(1761926400000) == date(2025, 11, 1)
        assert to_date("1761926400000") == date(2025, 11, 1)

    def test_to_date_seconds_timestamp_and_invalid(self) -> None:
        """秒级时间戳也能识别；非法值返回 None。"""
        assert to_date(1761926400) == date(2025, 11, 1)
        assert to_date("昨天") is None
        assert to_date(0) is None


class TestSignerNames:
    def test_person_column_yields_names_in_order(self) -> None:
        """人员列选了两个人：按表里的先后取出姓名，这就是签名处要显示的名单。"""
        value = [{"id": "ou_1", "name": "张三"}, {"id": "ou_2", "name": "李四", "en_name": "Lisi"}]
        assert names_of(value) == ("张三", "李四")

    def test_same_person_selected_twice_is_listed_once(self) -> None:
        """同一个人被选了两次只算一个签名人，不在签名处重复显示。"""
        assert names_of([{"id": "ou_1", "name": "张三"}, {"id": "ou_1", "name": "张三"}]) == ("张三",)

    def test_person_without_chinese_name_falls_back(self) -> None:
        """人员对象没有 name 时退用 en_name，再没有就用 id，不能把签名人弄丢。"""
        assert names_of([{"id": "ou_1", "en_name": "John"}, {"id": "ou_2"}]) == ("John", "ou_2")

    def test_empty_person_column_means_unsigned(self) -> None:
        """没人选（空值 / 空数组）：名单为空，表示这一处还没签。"""
        assert names_of(None) == ()
        assert names_of([]) == ()

    def test_hand_typed_text_column_is_one_name(self) -> None:
        """人员列换成手填的文本列时，整段文本当作一个名字照常显示。"""
        assert names_of("张三") == ("张三",)

    def test_persons_brought_in_by_a_formula_are_read_the_same_way(self) -> None:
        """平衡表的人员列改成公式、跟着出入库表带人以后，飞书接口给的是 {"users": [...]}（键是驼峰）：
        名单要和人员字段选的一样读出来。"""
        value = {"users": [{"id": "ou_1", "name": "张三", "enName": "Zhang San"}, {"id": "ou_2", "name": "李四"}]}
        assert names_of(value) == ("张三", "李四")

    def test_formula_person_without_chinese_name_falls_back(self) -> None:
        """公式带出来的人没有 name 时退用 enName，再没有就用 id，签名人不能弄丢。"""
        assert names_of({"users": [{"id": "ou_1", "enName": "John"}, {"id": "ou_2"}]}) == ("John", "ou_2")

    def test_formula_bringing_nobody_means_unsigned(self) -> None:
        """公式没带出任何人（出入库里还没人选）：名单为空，表示这一处还没人签。"""
        assert names_of({"users": []}) == ()
        assert names_of({}) == ()


class TestSignerOpenIds:
    """人员列里的 open_id：提醒签字时机器人按它私聊，必须和姓名一起带出来。"""

    def test_open_id_travels_with_the_name(self) -> None:
        """选了两个人：各自带着自己的 open_id，顺序与姓名一致。"""
        value = [{"id": "ou_1", "name": "张三"}, {"id": "ou_2", "name": "李四"}]
        assert persons_of(value) == (Person("ou_1", "张三"), Person("ou_2", "李四"))

    def test_same_open_id_is_one_person(self) -> None:
        """同一个人重复出现只算一个（按 open_id 认）。"""
        value = [{"id": "ou_1", "name": "张三"}, {"id": "ou_1", "name": "张三"}]
        assert persons_of(value) == (Person("ou_1", "张三"),)

    def test_same_name_different_ids_are_two_people(self) -> None:
        """同名的两个人（open_id 不同）各算各的，提醒时谁都不能漏。"""
        value = [{"id": "ou_1", "name": "张三"}, {"id": "ou_2", "name": "张三"}]
        assert persons_of(value) == (Person("ou_1", "张三"), Person("ou_2", "张三"))

    def test_text_column_has_no_open_id(self) -> None:
        """手填文本列的人没有 open_id：机器人发不到，要靠 unreachable 提示出来。"""
        assert persons_of("张三") == (Person("", "张三"),)
        assert persons_of([{"name": "张三"}]) == (Person("", "张三"),)

    def test_person_without_chinese_name_still_has_open_id(self) -> None:
        """人员对象没有 name：姓名退用 en_name，open_id 照带，提醒发得出去。"""
        assert persons_of([{"id": "ou_1", "en_name": "John"}]) == (Person("ou_1", "John"),)

    def test_formula_persons_carry_their_open_ids(self) -> None:
        """平衡表的人员是公式从出入库表带出来的：每个人的 open_id 照样带出来，机器人才能私聊到人；
        同一个人出现在两条出库记录上只算一个。"""
        value = {"users": [{"id": "ou_1", "name": "张三"}, {"id": "ou_1", "name": "张三"}, {"id": "ou_2", "name": "李四"}]}
        assert persons_of(value) == (Person("ou_1", "张三"), Person("ou_2", "李四"))


class TestDatetime:
    def test_to_datetime_keeps_time_and_zone(self) -> None:
        """to_datetime 保留时刻并换成北京时间；to_date 仍只取日期。"""
        stamp = int(datetime(2026, 11, 6, 23, 45, tzinfo=BEIJING).timestamp() * 1000)
        assert to_datetime(stamp) == datetime(2026, 11, 6, 23, 45, tzinfo=BEIJING)
        assert to_date(stamp) == date(2026, 11, 6)

    def test_naive_datetime_is_treated_as_beijing(self) -> None:
        """不带时区的时间按北京时间理解。"""
        assert to_datetime("2026-11-06 09:12") == datetime(2026, 11, 6, 9, 12, tzinfo=BEIJING)
        assert to_datetime(date(2026, 11, 6)) == datetime(2026, 11, 6, tzinfo=BEIJING)


class TestCertNormalization:
    def test_strips_star_and_trailing_dot(self) -> None:
        """手填证号常见「*G…」或「G….」，清洗后应是纯证号。"""
        assert normalize_cert("*G35260463179323") == ("G35260463179323", None)
        assert normalize_cert("G35260510008946.") == ("G35260510008946", None)
        assert normalize_cert(" g3526 0463 179323 ") == ("G35260463179323", None)

    def test_multi_cert_is_flagged(self) -> None:
        """一个批号对应多个证号（如 "G…,易制爆"）时不能随便挑一个，要标记为多证号。"""
        assert normalize_cert("G35260495229598,易制爆") == ("", ISSUE_MULTI_CERT)
        assert normalize_cert("G35260495229598，G35260442724564") == ("", ISSUE_MULTI_CERT)

    def test_missing_and_invalid_cert(self) -> None:
        """空证号与形态不符的证号分别标记，供页面提示条数。"""
        assert normalize_cert("") == ("", ISSUE_MISSING_CERT)
        assert normalize_cert("易制爆") == ("", ISSUE_INVALID_CERT)

    def test_unit_normalization(self) -> None:
        """单位里的全角字母转半角，「升」统一成 L，避免同一物品被拆成两行。"""
        assert normalize_unit("Ｌ") == "L"
        assert normalize_unit("ｇ") == "g"
        assert normalize_unit("升") == "L"
        assert normalize_unit(" 吨 ") == "吨"


class TestParseRecord:
    def test_inbound_record_prefers_formula_cert(self) -> None:
        """入库记录：公式列「证号」合法时优先采用，批号取公式列「批号」。"""
        record = parse_record(
            {
                "record_id": "rec_in_1",
                "fields": {
                    "备案证号": "*G35260463179323",
                    "证号": [{"text": "G35260463179323", "type": "text"}],
                    "物料名称": "丙酮",
                    "级别": "CP级",
                    "数量": "9.44",
                    "单位": "吨",
                    "入库日期": ms(2026, 11, 19),
                    "供应商": "福州八方联众科学仪器有限公司",
                    "物料批号": "10405-261101",
                    "批号": [{"text": "10405-261101", "type": "text"}],
                },
            },
            "inbound",
        )
        assert record.issues == ()
        assert record.cert == "G35260463179323"
        assert record.batch == "10405-261101"
        assert record.qty == Decimal("9.44")
        assert record.day == date(2026, 11, 19)
        assert record.supplier == "福州八方联众科学仪器有限公司"

    def test_outbound_record_falls_back_to_manual_cert(self) -> None:
        """出库记录公式证号为空时回退手填备案证号并清洗（去 *、去尾点）。"""
        record = parse_record(
            {
                "record_id": "rec_out_1",
                "fields": {
                    "备案证号": "*G35260510008946.",
                    "物料名称": "盐酸",
                    "数量": 29.96,
                    "单位": "Ｌ",
                    "出库日期": ms(2026, 11, 28),
                    "领料部门": "提炼工程二部",
                },
            },
            "outbound",
        )
        assert record.issues == ()
        assert record.cert == "G35260510008946"
        assert record.unit == "L"
        assert record.dept == "提炼工程二部"

    def test_record_without_cert_cannot_be_attributed(self) -> None:
        """易制毒物料但没填证号（如部分 AR 级试剂）：标为缺证号，不进三表。"""
        record = parse_record(
            {
                "record_id": "rec_out_2",
                "fields": {
                    "物料名称": "盐酸",
                    "数量": "60",
                    "单位": "L",
                    "出库日期": ms(2025, 11, 1),
                    "领料部门": "精制工程一部",
                },
            },
            "outbound",
        )
        assert record.issues == (ISSUE_MISSING_CERT,)
        assert record.cert == ""

    def test_record_with_multiple_problems(self) -> None:
        """缺日期且数量非法的记录一次性列出全部问题。"""
        record = parse_record(
            {"record_id": "rec_3", "fields": {"备案证号": "G35260463179323", "物料名称": "丙酮"}},
            "inbound",
        )
        assert set(record.issues) == {ISSUE_MISSING_DATE, ISSUE_INVALID_QTY}
