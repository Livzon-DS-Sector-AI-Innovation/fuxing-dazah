"""易制毒入库登记提醒：入库表的新记录七项填全、连续 2 分钟没有改动后，仓储机器人私信通知人。

这些测试从业务场景出发锁定规则：什么时候算「填完并稳定」、每条记录只提醒一次、
上线前的旧记录不提醒、批量时不刷屏、通知人怎么找、卡片上有什么。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest

from app.core.time import APP_TZ
from app.modules.warehouse.precursor import inbound_notify
from app.modules.warehouse.precursor.errors import PrecursorConfigError
from app.modules.warehouse.precursor.feishu_reader import BitableCoordinates, TableRef
from app.modules.warehouse.precursor.inbound_notify import (
    REQUIRED_FIELDS,
    STATUS_EXPIRED,
    STATUS_PENDING,
    STATUS_SENT,
    STATUS_SKIPPED_HISTORY,
    Watch,
    build_payload,
    fingerprint,
    is_complete,
    lookup_notice_targets,
    plan_tick,
    push_inbound_entry,
    resolve_notice_targets,
    split_names,
    tracked_names,
)
from app.modules.warehouse.push_center import events as push_events
from app.modules.warehouse.push_center.engine import STATUS_EXECUTED, PushRunResult
from app.modules.warehouse.push_center.store import push_store

# 2026-11-06（北京时间）的毫秒时间戳，飞书日期列的形态
_NOV_6 = int(datetime(2026, 11, 6, tzinfo=APP_TZ).timestamp() * 1000)
_REF = TableRef(app_token="baseAppToken", table_id="tblInbound")
_COORDS = BitableCoordinates(
    inbound=_REF, outbound=TableRef("baseAppToken", "tblOut"), balance=TableRef("baseAppToken", "tblBal")
)

# 入库表的字段定义（按正式版入库表的实际列）：手工列在前；贮存位置/证号/月份/批号/批次/纸面证号
# 是公式列，「仓管员签字（两人签名）」是附件列，「记录ID」是工作流写进去的别的表的行 id
FIELD_META: list[dict[str, Any]] = [
    {"field_name": "物料批号", "type": 1},
    {"field_name": "备案证号", "type": 1},
    {"field_name": "物料名称", "type": 3},
    {"field_name": "级别", "type": 3},
    {"field_name": "数量", "type": 2},
    {"field_name": "单位", "type": 1},
    {"field_name": "入库日期", "type": 5},
    {"field_name": "供应商", "type": 1},
    {"field_name": "仓管员签字（两人签名）", "type": 17},
    {"field_name": "记录ID", "type": 1},
    {"field_name": "贮存位置", "type": 20},
    {"field_name": "化玻试剂位置", "type": 1},
    {"field_name": "购货单据号", "type": 1},
    {"field_name": "仓管员人员", "type": 11},
    {"field_name": "存放仓库", "type": 3},
    {"field_name": "状态", "type": 3},
    {"field_name": "证号", "type": 20},
    {"field_name": "月份", "type": 20},
    {"field_name": "批号", "type": 20},
    {"field_name": "批次", "type": 20},
    {"field_name": "纸面证号", "type": 20},
]
TRACKED = tracked_names(FIELD_META)


def _at(clock: str) -> datetime:
    """2026-12-23 这天的某个时刻（北京时间）。"""
    return datetime.strptime(f"2026-12-23 {clock}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=APP_TZ)


def _complete(**overrides: Any) -> dict[str, Any]:
    """一条七项都填了的入库记录内容（盐酸 30.38 吨）。"""
    fields: dict[str, Any] = {
        "备案证号": "*G35260454655756",
        "物料名称": "盐酸",
        "级别": "工业级",
        "数量": 30.38,
        "单位": "吨",
        "入库日期": _NOV_6,
        "供应商": "福州八方联众科学仪器有限公司",
    }
    fields.update(overrides)
    return fields


def _item(record_id: str, **overrides: Any) -> dict[str, Any]:
    """飞书读回来的一条记录。"""
    return {"record_id": record_id, "fields": _complete(**overrides)}


def _with(
    items: Iterable[dict[str, Any]], record_id: str, **overrides: Any
) -> list[dict[str, Any]]:
    """在已有记录的基础上多一条（或替换掉同 id 的那条）。"""
    rest = [item for item in items if item["record_id"] != record_id]
    return [*rest, _item(record_id, **overrides)]


def _merge(state: dict[str, Watch], plan: Any) -> None:
    """把一轮比对的结论并进状态（相当于写回状态表）。"""
    for watch in plan.changed:
        state[watch.record_id] = watch


class TestSevenFieldsComplete:
    """什么算「填完了」：备案证号、物料名称、级别、数量、单位、入库日期、供应商都有值。"""

    def test_all_seven_filled_means_complete(self) -> None:
        """七项都有值就是一条完整的入库记录。"""
        assert is_complete(_complete()) is True

    @pytest.mark.parametrize("missing", REQUIRED_FIELDS)
    def test_any_of_the_seven_missing_means_not_complete(self, missing: str) -> None:
        """七项里缺任何一项（还没填）都不算填完，不能提醒。"""
        assert is_complete(_complete(**{missing: None})) is False

    def test_blank_text_counts_as_missing_but_zero_quantity_counts_as_filled(self) -> None:
        """填了空格等于没填；数量填 0 是填了的。"""
        assert is_complete(_complete(供应商="  ")) is False
        assert is_complete(_complete(数量=0)) is True


class TestStableTiming:
    """「连续 2 分钟没有改动」：有人改就重新计时，每条只提醒一次。"""

    def test_new_record_is_reminded_only_after_two_quiet_minutes(self) -> None:
        """新记录出现后先等着，满 2 分钟没人动它才提醒。"""
        seen = _at("09:59:00")
        state: dict[str, Watch] = {}
        _merge(state, plan_tick([_item("old")], {}, TRACKED, seen))  # 上线那一刻的旧记录
        _merge(state, plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:00:00")))
        assert state["rec1"].status == STATUS_PENDING

        at_90s = plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:01:30"))
        assert at_90s.ready == []

        at_120s = plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:02:00"))
        assert [watch.record_id for watch, _ in at_120s.ready] == ["rec1"]

    def test_edit_inside_two_minutes_restarts_the_clock(self) -> None:
        """记录出现后 1 分 40 秒又改了一个数：2 分钟从这次改动重新算。"""
        state: dict[str, Watch] = {}
        _merge(state, plan_tick([_item("old")], {}, TRACKED, _at("09:59:00")))
        _merge(state, plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:00:00")))
        edited = _with([_item("old")], "rec1", 数量=31.2)

        after_edit = plan_tick(edited, state, TRACKED, _at("10:01:40"))
        assert after_edit.ready == []
        assert state["rec1"].stable_since == _at("10:01:40")

        assert plan_tick(edited, state, TRACKED, _at("10:02:00")).ready == []  # 距第一次填完已 2 分钟
        ready = plan_tick(edited, state, TRACKED, _at("10:03:40")).ready
        assert [watch.record_id for watch, _ in ready] == ["rec1"]

    def test_completing_the_last_field_counts_as_an_edit(self) -> None:
        """先填了六项放了一小时，最后才补供应商：从补的那一刻起再等 2 分钟。"""
        state: dict[str, Watch] = {}
        _merge(state, plan_tick([_item("old")], {}, TRACKED, _at("08:00:00")))
        _merge(
            state,
            plan_tick(
                _with([_item("old")], "rec1", 供应商=None), state, TRACKED, _at("09:00:00")
            ),
        )
        # 六项放了一个小时：没填完，不提醒
        assert plan_tick(_with([_item("old")], "rec1", 供应商=None), state, TRACKED, _at("10:00:00")).ready == []

        _merge(state, plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:00:20")))
        assert plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:02:00")).ready == []
        assert len(plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:02:20")).ready) == 1

    def test_a_record_is_reminded_only_once(self) -> None:
        """提醒过之后再改这条记录，也不重复提醒。"""
        state: dict[str, Watch] = {}
        _merge(state, plan_tick([_item("old")], {}, TRACKED, _at("09:59:00")))
        _merge(state, plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:00:00")))
        state["rec1"].status = STATUS_SENT  # 10:02 已经提醒过

        later = plan_tick(_with([_item("old")], "rec1", 数量=99), state, TRACKED, _at("11:00:00"))
        assert later.ready == []
        assert later.changed == []
        assert state["rec1"].status == STATUS_SENT

    def test_records_already_there_at_go_live_are_never_reminded(self) -> None:
        """服务上线那一刻表里已有的几百条记录不提醒，之后它们被改了也不提醒。"""
        items = [_item("old1"), _item("old2", 物料名称="丙酮")]
        first = plan_tick(items, {}, TRACKED, _at("09:00:00"))
        assert [watch.status for watch in first.changed] == [STATUS_SKIPPED_HISTORY] * 2
        assert first.ready == []

        state = {watch.record_id: watch for watch in first.changed}
        later = plan_tick(_with(items, "old2", 数量=5), state, TRACKED, _at("10:00:00"))
        assert later.ready == []
        assert all(watch.status == STATUS_SKIPPED_HISTORY for watch in state.values())

    def test_record_that_got_stale_over_night_is_not_reminded(self) -> None:
        """停机一天后才轮到提醒的记录不再提醒（不补发旧消息）。"""
        state: dict[str, Watch] = {}
        _merge(state, plan_tick([_item("old")], {}, TRACKED, _at("09:59:00")))
        _merge(state, plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:00:00")))

        next_day = plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:00:00") + timedelta(hours=25))
        assert next_day.ready == []
        assert state["rec1"].status == STATUS_EXPIRED

    def test_cert_number_filled_in_days_later_is_still_reminded(self) -> None:
        """当天新增的记录没填备案证号，隔了两天才补上：补上之后照样提醒，不因为过了 24 小时就作废。"""
        state: dict[str, Watch] = {}
        _merge(state, plan_tick([_item("old")], {}, TRACKED, _at("09:59:00")))
        items = _with([_item("old")], "rec1", 备案证号=None)
        _merge(state, plan_tick(items, state, TRACKED, _at("10:00:00")))  # 周一新增，缺备案证号
        for day in (1, 2):
            _merge(state, plan_tick(items, state, TRACKED, _at("10:00:00") + timedelta(days=day)))
        assert state["rec1"].status == STATUS_PENDING

        filled = _with([_item("old")], "rec1")  # 周三下午补上备案证号
        assert plan_tick(filled, state, TRACKED, _at("15:00:00") + timedelta(days=2)).ready == []
        ready = plan_tick(filled, state, TRACKED, _at("15:02:30") + timedelta(days=2)).ready
        assert [watch.record_id for watch, _ in ready] == ["rec1"]

    def test_incomplete_record_waits_however_long_it_takes(self) -> None:
        """没填全的记录等多久都不作废：一个月后七项仍不齐，就还在等，也不提醒。"""
        state: dict[str, Watch] = {}
        _merge(state, plan_tick([_item("old")], {}, TRACKED, _at("09:59:00")))
        items = _with([_item("old")], "rec1", 级别=None)
        _merge(state, plan_tick(items, state, TRACKED, _at("10:00:00")))

        later = plan_tick(items, state, TRACKED, _at("10:00:00") + timedelta(days=30))
        assert (later.ready, later.changed) == ([], [])
        assert state["rec1"].status == STATUS_PENDING

    def test_expired_records_that_are_incomplete_go_back_to_waiting(self) -> None:
        """按旧规则已经被作废的缺证号记录：回到等待，之后补上备案证号照样提醒。"""
        state: dict[str, Watch] = {}
        _merge(state, plan_tick([_item("old")], {}, TRACKED, _at("09:59:00")))
        items = _with([_item("old")], "rec1", 备案证号=None)
        _merge(state, plan_tick(items, state, TRACKED, _at("10:00:00")))
        state["rec1"].status = STATUS_EXPIRED  # 旧规则：没填全放满 24 小时就作废了

        revived = plan_tick(items, state, TRACKED, _at("09:00:00") + timedelta(days=3))
        assert [watch.record_id for watch in revived.changed] == ["rec1"]
        assert revived.ready == []  # 还缺备案证号：只是回到等待，不发
        assert state["rec1"].status == STATUS_PENDING

        filled = _with([_item("old")], "rec1")
        assert plan_tick(filled, state, TRACKED, _at("16:00:00") + timedelta(days=3)).ready == []
        ready = plan_tick(filled, state, TRACKED, _at("16:02:30") + timedelta(days=3)).ready
        assert [watch.record_id for watch, _ in ready] == ["rec1"]

    def test_expired_complete_records_are_not_dredged_up(self) -> None:
        """作废的时候七项已经填全的旧记录（停机时错过的那些）：不翻旧账、不补发。"""
        state: dict[str, Watch] = {}
        _merge(state, plan_tick([_item("old")], {}, TRACKED, _at("09:59:00")))
        _merge(state, plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:00:00")))
        state["rec1"].status = STATUS_EXPIRED

        later = plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:02:00") + timedelta(days=1))
        assert (later.ready, later.changed) == ([], [])
        assert state["rec1"].status == STATUS_EXPIRED

    def test_reminded_record_does_not_wait_again_when_a_field_is_cleared(self) -> None:
        """已经提醒过的记录，事后把备案证号清掉再重填：不重复提醒。"""
        state: dict[str, Watch] = {}
        _merge(state, plan_tick([_item("old")], {}, TRACKED, _at("09:59:00")))
        _merge(state, plan_tick(_with([_item("old")], "rec1"), state, TRACKED, _at("10:00:00")))
        state["rec1"].status = STATUS_SENT

        cleared = _with([_item("old")], "rec1", 备案证号=None)
        assert plan_tick(cleared, state, TRACKED, _at("11:00:00")).changed == []
        refilled = _with([_item("old")], "rec1")
        plan_tick(refilled, state, TRACKED, _at("11:01:00"))
        assert plan_tick(refilled, state, TRACKED, _at("11:03:00")).ready == []
        assert state["rec1"].status == STATUS_SENT

    def test_records_first_seen_in_an_empty_table_are_also_history(self) -> None:
        """上线时表里一条都没有：之后第一次读到的那些记录仍按上线前的处理，再往后新增的才提醒。"""
        state: dict[str, Watch] = {}
        _merge(state, plan_tick([], {}, TRACKED, _at("09:00:00")))  # 空表，什么都不记
        _merge(state, plan_tick([_item("first")], state, TRACKED, _at("09:01:00")))
        assert state["first"].status == STATUS_SKIPPED_HISTORY

        _merge(state, plan_tick(_with([_item("first")], "rec1"), state, TRACKED, _at("09:02:00")))
        assert state["rec1"].status == STATUS_PENDING

    def test_several_records_ready_at_once_form_one_batch_in_order(self) -> None:
        """同一轮里几条都到点了：按先稳定的先后排成一批，一起发。"""
        state: dict[str, Watch] = {}
        _merge(state, plan_tick([_item("old")], {}, TRACKED, _at("09:00:00")))
        items = _with(_with([_item("old")], "recB"), "recA")
        _merge(state, plan_tick(items, state, TRACKED, _at("10:00:00")))
        state["recB"].stable_since = _at("09:59:30")  # B 比 A 早稳定半分钟

        plan = plan_tick(items, state, TRACKED, _at("10:02:00"))
        assert [watch.record_id for watch, _ in plan.ready] == ["recB", "recA"]

    def test_changes_in_formula_or_attachment_columns_do_not_restart_the_clock(self) -> None:
        """公式列（证号、贮存位置随别的列变）和签名附件变了，不算有人改了这条记录，2 分钟照算。"""
        formula_or_attachment = {
            "证号": [{"text": "G3526", "type": "text"}],
            "贮存位置": [{"text": "危化品库 A-1", "type": "text"}],
            "仓管员签字（两人签名）": [{"name": "签.png", "url": "https://example/1", "tmp_url": "https://dl/abc"}],
        }
        before = fingerprint(_complete(**formula_or_attachment), TRACKED)
        reuploaded = fingerprint(
            _complete(
                **{
                    **formula_or_attachment,
                    "仓管员签字（两人签名）": [{"name": "签.png", "tmp_url": "https://dl/xyz"}],
                }
            ),
            TRACKED,
        )
        assert reuploaded == before
        assert fingerprint(_complete(数量=31), TRACKED) != before
        assert fingerprint(_complete(状态="已登记"), TRACKED) != before  # 选了「状态」算改动

    def test_tracked_names_leave_out_formula_attachment_and_system_columns(self) -> None:
        """参与比对的只有手工列：公式、附件、创建人/时间/自动编号都不算。"""
        meta = [*FIELD_META, {"field_name": "创建人", "type": 1001}, {"field_name": "修改时间", "type": 1004}]
        assert tracked_names(meta) == (
            "物料批号", "备案证号", "物料名称", "级别", "数量", "单位", "入库日期", "供应商",
            "记录ID", "化玻试剂位置", "购货单据号", "仓管员人员", "存放仓库", "状态",
        )


class _FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> list[Any]:
        return list(self._rows)


class _FakeDb:
    """够用的假 AsyncSession：只记状态表里已有的行和这一轮新加的行。"""

    def __init__(self) -> None:
        self.rows: list[Any] = []

    async def execute(self, statement: Any) -> _FakeResult:
        return _FakeResult(self.rows)

    def add(self, obj: Any) -> None:
        self.rows.append(obj)


class _FakePush:
    """记下每一轮要发的内容；``ok`` 控制发没发出去。"""

    def __init__(self, ok: bool = True) -> None:
        self.ok = ok
        self.calls: list[tuple[dict[str, Any], tuple[str, ...]]] = []

    async def __call__(
        self, db: Any, payload: dict[str, Any], targets: tuple[str, ...], now: datetime
    ) -> bool:
        self.calls.append((payload, targets))
        return self.ok


async def _static(value: Any) -> Any:
    return value


async def _tick(
    db: _FakeDb,
    items: list[dict[str, Any]],
    now: datetime,
    push: _FakePush,
    targets: tuple[str, ...] = ("ou_ji", "ou_wu"),
) -> int:
    """跑一轮扫描：入库表内容、当前时间、发送件都可指定。"""
    return await inbound_notify.run_inbound_notice_tick(
        db,
        now=now,
        fetch_items=lambda ref: _static([dict(item) for item in items]),
        fetch_field_meta=lambda ref: _static(FIELD_META),
        resolve_targets=lambda session: _static(targets),
        push=push,
    )


@pytest.fixture(autouse=True)
def _base_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    """入库表坐标已配置（不读运行参数、不连飞书）。"""
    monkeypatch.setattr(inbound_notify, "resolve_coordinates", lambda: _COORDS)


class TestTick:
    """一轮扫描从头到尾：读表、记状态、发卡片。"""

    async def test_first_tick_only_registers_what_is_already_there(self) -> None:
        """刚上线：把表里已有的记录登记成「历史」，一条也不发。"""
        db, push = _FakeDb(), _FakePush()
        sent = await _tick(db, [_item("old1"), _item("old2")], _at("09:00:00"), push)

        assert sent == 0
        assert push.calls == []
        assert {row.record_id: row.status for row in db.rows} == {
            "old1": STATUS_SKIPPED_HISTORY,
            "old2": STATUS_SKIPPED_HISTORY,
        }

    async def test_new_record_is_sent_once_its_two_minutes_are_up(self) -> None:
        """新记录填全后过了 2 分钟：发出去一次，之后不再发。"""
        db, push = _FakeDb(), _FakePush()
        await _tick(db, [_item("old")], _at("10:00:00"), push)  # 上线

        items = _with([_item("old")], "rec1", 物料批号="10207-261103")
        await _tick(db, items, _at("10:00:30"), push)
        assert len(push.calls) == 0

        sent = await _tick(db, items, _at("10:03:00"), push)
        assert sent == 1
        (payload, targets), = push.calls
        assert targets == ("ou_ji", "ou_wu")
        assert payload["records"][0]["name"] == "盐酸"
        assert payload["records"][0]["batch_no"] == "10207-261103"
        row = next(row for row in db.rows if row.record_id == "rec1")
        assert (row.status, row.notified_at, row.attempts) == (STATUS_SENT, _at("10:03:00"), 1)

        await _tick(db, _with(items, "rec1", 数量=1), _at("10:10:00"), push)
        assert len(push.calls) == 1  # 改了也不重复提醒

    async def test_cert_number_filled_in_days_later_goes_out(self) -> None:
        """周一新增的记录没填备案证号，周三补上：补上 2 分钟后发出去，卡片上带着备案证号。"""
        db, push = _FakeDb(), _FakePush()
        await _tick(db, [_item("old")], _at("10:00:00"), push)  # 上线
        items = _with([_item("old")], "rec1", 备案证号=None)
        await _tick(db, items, _at("10:00:30"), push)
        await _tick(db, items, _at("10:00:30") + timedelta(days=2), push)  # 放了两天
        assert push.calls == []

        items = _with([_item("old")], "rec1")
        assert await _tick(db, items, _at("14:00:00") + timedelta(days=2), push) == 0
        assert await _tick(db, items, _at("14:02:30") + timedelta(days=2), push) == 1
        (payload, _), = push.calls
        assert payload["records"][0]["cert"] == "*G35260454655756"
        row = next(row for row in db.rows if row.record_id == "rec1")
        assert (row.status, row.notified_at) == (STATUS_SENT, _at("14:02:30") + timedelta(days=2))

    async def test_many_records_ready_at_once_go_out_as_one_card(self) -> None:
        """一口气录了好几条：合并成一张卡片，一个人只收到一条。"""
        db, push = _FakeDb(), _FakePush()
        await _tick(db, [_item("old")], _at("10:00:00"), push)  # 上线
        items = [_item("old"), _item("rec1"), _item("rec2", 物料名称="丙酮"), _item("rec3", 物料名称="硫酸")]
        await _tick(db, items, _at("10:00:30"), push)

        sent = await _tick(db, items, _at("10:02:30"), push)
        assert sent == 3
        assert len(push.calls) == 1
        assert [record["name"] for record in push.calls[0][0]["records"]] == ["盐酸", "丙酮", "硫酸"]
        assert {row.status for row in db.rows if row.record_id != "old"} == {STATUS_SENT}

    async def test_failed_delivery_leaves_the_record_waiting_for_the_next_round(self) -> None:
        """这一轮没发出去：记录还在等，下一轮到点再发。"""
        db = _FakeDb()
        await _tick(db, [_item("old")], _at("10:00:00"), _FakePush())
        items = _with([_item("old")], "rec1")
        await _tick(db, items, _at("10:00:30"), _FakePush())

        push = _FakePush(ok=False)
        assert await _tick(db, items, _at("10:03:00"), push) == 0
        row = next(row for row in db.rows if row.record_id == "rec1")
        assert (row.status, row.attempts, row.notified_at) == (STATUS_PENDING, 1, None)
        assert row.last_error

        assert await _tick(db, items, _at("10:03:30"), _FakePush()) == 1

    async def test_reading_the_table_fails_changes_nothing(self) -> None:
        """读飞书失败：这一轮什么都不记，下一轮照常。"""
        db, push = _FakeDb(), _FakePush()

        async def _boom(ref: Any) -> list[dict[str, Any]]:
            raise RuntimeError("网络抖动")

        with pytest.raises(RuntimeError):
            await inbound_notify.run_inbound_notice_tick(
                db, now=_at("10:00:00"), fetch_items=_boom,
                fetch_field_meta=lambda ref: _static(FIELD_META),
                resolve_targets=lambda session: _static(("ou_ji",)), push=push,
            )
        assert db.rows == []

        await _tick(db, [_item("old")], _at("10:00:30"), push)
        assert [row.record_id for row in db.rows] == ["old"]

    async def test_unconfigured_table_is_skipped_quietly(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """运行参数里没填入库表坐标：静默跳过，不读表也不报错。"""

        def _unconfigured() -> BitableCoordinates:
            raise PrecursorConfigError("易制毒入库表/出库表/平衡表的多维表坐标未配置")

        monkeypatch.setattr(inbound_notify, "resolve_coordinates", _unconfigured)
        db, push = _FakeDb(), _FakePush()
        assert await _tick(db, [_item("rec1")], _at("10:02:00"), push) == 0
        assert (db.rows, push.calls) == ([], [])


class TestNoticePeople:
    """通知人：运行参数里的姓名/工号 → 仓储机器人能私聊的 open_id。"""

    @pytest.fixture
    def directory(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
        """平台通讯录的缩样：姓名/工号 → 飞书 user_id。"""
        people = {"季志勇": ["u_ji"], "武春霞": ["u_wu"], "10086": ["u_ji"], "张伟": ["u_a", "u_b"]}
        async def _user_ids(db: Any, token: str) -> list[str]:
            return people.get(token, [])
        monkeypatch.setattr(inbound_notify, "_user_ids_of", _user_ids)
        return people

    async def test_names_become_open_ids_in_order_without_duplicates(self, directory: None) -> None:
        """「季志勇,武春霞」各自换成自己的 open_id，保持先后，同一个人只留一次。"""

        async def _to_open_id(db: Any, user_id: str) -> str:
            return f"ou_{user_id}"

        targets = await lookup_notice_targets(None, "季志勇，武春霞 季志勇", to_open_id=_to_open_id)
        assert targets == ("ou_u_ji", "ou_u_wu")

    async def test_employee_number_and_open_id_are_accepted_too(self, directory: None) -> None:
        """填工号或直接填 open_id 也能用。"""
        seen: list[str] = []

        async def _to_open_id(db: Any, value: str) -> str:
            seen.append(value)
            return f"ou_{value}"

        assert await lookup_notice_targets(None, "10086,ou_raw", to_open_id=_to_open_id) == ("ou_u_ji", "ou_ou_raw")
        assert seen == ["u_ji", "ou_raw"]

    async def test_unknown_or_ambiguous_names_are_skipped_but_others_still_get_it(
        self, directory: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """通讯录里找不到的人、重名的人不发（留一条日志说明原因），其余人照发。"""
        warnings: list[str] = []
        monkeypatch.setattr(
            inbound_notify.logger, "warning", lambda message, *args: warnings.append(message % args)
        )

        async def _to_open_id(db: Any, user_id: str) -> str:
            return f"ou_{user_id}"

        targets = await lookup_notice_targets(None, "季志勇,张伟,查无此人,武春霞", to_open_id=_to_open_id)
        assert targets == ("ou_u_ji", "ou_u_wu")
        assert "「张伟」在通讯录里重名" in warnings[0] and "「查无此人」在通讯录里找不到" in warnings[1]
        assert len(warnings) == 2  # 每个人只提示一次

    async def test_person_without_a_resolvable_open_id_is_dropped(self, directory: None) -> None:
        """通讯录里有这个人，但换不出仓储机器人的 open_id（离职、没进应用可见范围）：跳过。"""

        async def _to_open_id(db: Any, user_id: str) -> str:
            return "" if user_id == "u_wu" else f"ou_{user_id}"

        assert await lookup_notice_targets(None, "季志勇,武春霞", to_open_id=_to_open_id) == ("ou_u_ji",)

    async def test_empty_setting_means_nobody_to_notify(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """运行参数留空 = 不提醒任何人。"""
        monkeypatch.setattr(inbound_notify.runtime_store, "get_value", lambda key: "")
        assert await resolve_notice_targets(None) == ()

    async def test_setting_is_resolved_once_and_reused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """同一个设置 10 分钟内只解析一次，不用每条提醒都去查通讯录。"""
        calls: list[str] = []
        monkeypatch.setattr(inbound_notify.runtime_store, "get_value", lambda key: "季志勇,武春霞")

        async def _lookup(db: Any, raw: str, **kwargs: Any) -> tuple[str, ...]:
            calls.append(raw)
            return ("ou_ji", "ou_wu")

        monkeypatch.setattr(inbound_notify, "lookup_notice_targets", _lookup)
        inbound_notify._targets_cache.clear()
        assert await resolve_notice_targets(None) == ("ou_ji", "ou_wu")
        assert await resolve_notice_targets(None) == ("ou_ji", "ou_wu")
        assert calls == ["季志勇,武春霞"]
        inbound_notify._targets_cache.clear()

    def test_names_split_on_chinese_and_english_separators(self) -> None:
        """中英文逗号、顿号、分号、空格都算分隔。"""
        assert split_names("季志勇，武春霞、李四;王五 赵六") == ("季志勇", "武春霞", "李四", "王五", "赵六")


class TestPushThroughPushCenter:
    """经推送中心发出：沿用它的日志/失败告警；推送任务页里配的目标优先，任务停用则不发。"""

    @pytest.fixture(autouse=True)
    def _fresh_push_store(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """推送任务页里这个任务还没配过（不连库）；「没发出」的原因日志不被上一条压掉。"""
        push_store.invalidate()
        monkeypatch.setattr(push_store, "_fetch_row", lambda task_name: None)
        inbound_notify._skip_note.clear()

    async def test_goes_out_to_the_notice_people(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """推送任务页没配目标：发给运行参数里的通知人。"""
        seen: list[Any] = []

        async def _execute(db: Any, view: Any, payload: Any, now: Any, *, dry_run: Any = None) -> PushRunResult:
            seen.append((view.task_name, view.targets, payload))
            return PushRunResult(view.task_name, view.scene, STATUS_EXECUTED, None, 2)

        monkeypatch.setattr(push_events, "_execute_event", _execute)
        assert await push_inbound_entry(None, {"records": [{}]}, ("ou_ji", "ou_wu"), _at("10:00:00")) is True
        (task, targets, _), = seen
        assert (task, targets) == ("precursor_inbound_entry", ("ou_ji", "ou_wu"))

    async def test_targets_set_on_the_push_task_win(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """运维在推送任务页给这个任务配了目标：以那里为准。"""
        view = replace(push_store.get_task_view("precursor_inbound_entry"), targets=("ou_from_page",))
        monkeypatch.setattr(push_store, "get_task_view", lambda task_name: view)
        seen: list[Any] = []

        async def _execute(db: Any, view: Any, payload: Any, now: Any, *, dry_run: Any = None) -> PushRunResult:
            seen.append(view.targets)
            return PushRunResult(view.task_name, view.scene, STATUS_EXECUTED, None, 1)

        monkeypatch.setattr(push_events, "_execute_event", _execute)
        assert await push_inbound_entry(None, {"records": [{}]}, ("ou_ji",), _at("10:00:00")) is True
        assert seen == [("ou_from_page",)]

    async def test_disabled_task_or_nobody_to_send_to_sends_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """任务在推送任务页被停用，或者一个人都解析不出来：不发、不报错，留一条日志说明原因。"""
        warnings: list[str] = []
        monkeypatch.setattr(
            inbound_notify.logger, "warning", lambda message, *args: warnings.append(message % args)
        )

        async def _unexpected(*args: Any, **kwargs: Any) -> PushRunResult:
            raise AssertionError("不应该走到发送")

        monkeypatch.setattr(push_events, "_execute_event", _unexpected)
        base = push_store.get_task_view("precursor_inbound_entry")
        monkeypatch.setattr(push_store, "get_task_view", lambda task_name: replace(base, enabled=False))
        assert await push_inbound_entry(None, {"records": [{}]}, ("ou_ji",), _at("10:00:00")) is False
        monkeypatch.setattr(push_store, "get_task_view", lambda task_name: base)
        assert await push_inbound_entry(None, {"records": [{}]}, (), _at("10:00:00")) is False
        assert [warning for warning in warnings] == [
            "易制毒入库登记提醒没有发出：推送任务「易制毒入库登记提醒」已停用",
            "易制毒入库登记提醒没有发出：没有可用的通知人（运行参数「易制毒入库登记通知人」为空或解析不到）",
        ]


class TestCard:
    """卡片上有什么：七项内容、批号/记录号、点开直达这条记录。"""

    def test_payload_carries_the_seven_fields_and_a_link_to_the_record(self) -> None:
        """要发的数据就是这条记录的七项和批号，数量去掉多余的小数，日期成年月日，链接直达这一行。"""
        watch = Watch("recAbc", "fp", _at("10:00:00"))
        (record,) = build_payload([(watch, _complete(物料批号="10207-261103"))], _REF)["records"]
        assert (record["name"], record["cert"], record["grade"]) == ("盐酸", "*G35260454655756", "工业级")
        assert (record["qty"], record["unit"], record["date"]) == ("30.38", "吨", "2026-11-06")
        assert record["batch_no"] == "10207-261103"
        assert record["url"].endswith("/base/baseAppToken?table=tblInbound&record=recAbc")

    def test_quantity_is_shown_the_easy_to_read_way(self) -> None:
        """数量 1500 不显示成 1500.000，0.5 不显示成 0.5000；填的不是数字就原样显示。"""
        watch = Watch("recAbc", "fp", _at("10:00:00"))
        ready = [(watch, _complete(数量=value)) for value in (1500, 0.5, "2.5", "1箱")]
        assert [record["qty"] for record in build_payload(ready, _REF)["records"]] == [
            "1500", "0.5", "2.5", "1箱",
        ]

    def test_single_record_card_lists_everything(self) -> None:
        """一条记录的卡片：七项和批号都在，「记录ID」不列（那是别的表的行 id），末尾是打开这条记录的链接。"""
        watch = Watch("recAbc", "fp", _at("10:00:00"))
        card = push_events.get_event_renderer("precursor_inbound_entry")(
            build_payload([(watch, _complete(物料批号="10207-261103", 记录ID="recOtherTableRow"))], _REF)
        )
        text = card["body"]["elements"][0]["content"]
        for expected in ("盐酸（工业级）", "*G35260454655756", "30.38 吨", "2026-11-06", "物料批号** 10207-261103", "&record=recAbc"):
            assert expected in text
        assert "recOtherTableRow" not in text
        assert card["header"]["title"]["content"] == "📝 易制毒入库登记"

    def test_many_records_come_as_one_capped_list(self) -> None:
        """一批 25 条：一张清单卡，只列前 20 条，其余报个数，末尾是整表的链接。"""
        ready = [(Watch(f"rec{i}", "fp", _at("10:00:00")), _complete(物料名称=f"物料{i}")) for i in range(25)]
        card = push_events.get_event_renderer("precursor_inbound_entry")(build_payload(ready, _REF))
        text = card["body"]["elements"][0]["content"]
        assert card["header"]["title"]["content"] == "📝 易制毒入库登记（25 条）"
        assert "入库表有 **25** 条新记录已填全" in text
        assert "20. 物料19" in text and "21." not in text
        assert "另有 5 条" in text
        assert "table=tblInbound" in text
