"""试用期转正评估测试：computed 倒计时 / 三级审批链 / 卡片回调 / 兜底生效 / 取消 / 提醒扫描。

回调（handle_review_submit）走独立 session factory，按根 conftest 约定
用 _test_session_factory 真实 commit 并自行清理。
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

# dateutil 无类型存根（typeshed 无 types-python-dateutil）
from dateutil.relativedelta import relativedelta  # type: ignore[import-untyped]
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import probation_config
from app.modules.hr.employee_sync.config import EmployeeSyncConfig
from app.modules.hr.models import Employee, HrDepartment, ProbationReview
from app.modules.hr.service.probation import (
    CARD_ACTION_SUBMIT,
    cancel_review,
    create_review,
    finalize_review,
    handle_review_start,
    handle_review_submit,
    list_reviews,
)
from app.platform.identity.models import User
from tests.conftest import _test_session_factory
from tests.modules.hr.conftest import _rand


@pytest.fixture(autouse=True)
def _fixed_duration_cache() -> Iterator[None]:
    """锁定时长缓存（一般3/重点6），隔离 system_settings 里的运行值。"""
    original = dict(probation_config._cache)
    probation_config._cache = {"standard": 3, "key_position": 6}
    yield
    probation_config._cache = original


def _mk_probation_employee(db: AsyncSession, *, hire_date: date | None = None,
                           probation_end: date | None = None,
                           is_key_position: bool | None = None,
                           department: str = "QC部") -> Employee:
    e = Employee(
        name=_rand("试用期员工"), employee_number=_rand("PB"),
        department=department, position="QC工程师",
        hire_date=hire_date or date.today() - timedelta(days=83),  # 3月期剩约7天
        status="试用期", status_category="试用期",
        probation_end_date=probation_end,
        is_key_position=is_key_position,
        direct_manager_name="王直属",
        feishu_record_id="rec_pb_1",
    )
    db.add(e)
    return e


def _mk_department(db: AsyncSession, name: str = "QC部") -> HrDepartment:
    d = HrDepartment(
        name=name, code=_rand("DEPT"),
        department_manager_name="李经理", supervising_leader_name="赵领导",
    )
    db.add(d)
    return d


def _ready_config() -> EmployeeSyncConfig:
    return EmployeeSyncConfig(enabled=True, app_token="app_x", source_table_id="tbl_y")


# ─── computed 派生 ───


def test_computed_probation_end_derived() -> None:
    """一般岗位的试用期到期日由入职日推导：入职 + 3 个月 - 1 天，剩余天数随之可算。"""
    hire = date(2026, 8, 15)
    e = Employee(name="x", employee_number="x1", department="d", position="p",
                 hire_date=hire, status="试用期", status_category="试用期")
    # 一般岗位：入职+3月-1天
    assert e.computed_probation_end == date(2026, 11, 14)
    assert e.computed_probation_days_left is not None


def test_computed_probation_end_key_position_six_months() -> None:
    """重点岗位试用期更长：到期日按入职 + 6 个月 - 1 天推导。"""
    hire = date(2026, 5, 1)
    e = Employee(name="x", employee_number="x1b", department="d", position="p",
                 hire_date=hire, status="试用期", status_category="试用期",
                 is_key_position=True)
    # 重点岗位：入职+6月-1天
    assert e.computed_probation_end == date(2026, 10, 31)


def test_computed_probation_explicit_and_non_probation() -> None:
    """档案里显式登记的到期日优先于规则推导；非试用状态的员工没有到期日与剩余天数。"""
    hire = date(2026, 1, 1)
    e = Employee(name="x", employee_number="x2", department="d", position="p",
                 hire_date=hire, status="试用期", status_category="实习转试用",
                 probation_end_date=date(2026, 12, 31))
    assert e.computed_probation_end == date(2026, 12, 31)  # 显式值优先

    e2 = Employee(name="y", employee_number="x3", department="d", position="p",
                  hire_date=hire, status="在职", status_category="正式")
    assert e2.computed_probation_end is None
    assert e2.computed_probation_days_left is None


# ─── 发起 ───


@contextmanager
def _patch_approvers() -> Iterator[None]:
    """姓名→open_id 解析：三个审批人各有独立 open_id。"""
    async def _fake_lookup(name: str) -> str | None:
        return {"王直属": "ou_dm", "李经理": "ou_dept", "赵领导": "ou_leader"}.get(name)

    with patch("app.modules.hr.feishu_review_service._lookup_open_id", new=_fake_lookup):
        yield


async def test_create_review_resolves_three_approvers(db_session: AsyncSession) -> None:
    """发起三级评估：直属上级、部门负责人、分管领导的 open_id 逐一解析落库，第一步卡片发给直属上级。"""
    e = _mk_probation_employee(db_session)
    _mk_department(db_session)
    await db_session.flush()
    with (
        _patch_approvers(),
        patch("app.modules.hr.service.probation._send_card", new=AsyncMock(return_value=True)) as mock_send,
    ):
        review = await create_review(db_session, e.id, operator="HR")

    assert review.status == "pending_step1"
    assert review.direct_manager_open_id == "ou_dm"
    assert review.dept_manager_open_id == "ou_dept"
    assert review.leader_open_id == "ou_leader"
    assert mock_send.await_args is not None
    card = mock_send.await_args.args[1]
    assert card["header"]["title"]["content"] == "试用期转正评估"
    form = next(el for el in card["body"]["elements"] if el.get("tag") == "form")
    btn = next(el for el in form["elements"] if el.get("action_type") == "form_submit")
    assert btn["value"]["action"] == CARD_ACTION_SUBMIT
    assert btn["value"]["step"] == 1


async def test_create_review_requires_direct_manager(db_session: AsyncSession) -> None:
    """档案没登记直属上级：发起评估直接拒绝（第一级评审无人可发）。"""
    e = _mk_probation_employee(db_session)
    e.direct_manager_name = None
    _mk_department(db_session)
    await db_session.flush()
    with pytest.raises(ValueError, match="直属上级"):
        await create_review(db_session, e.id, operator="HR")


async def test_create_review_requires_department_approvers(db_session: AsyncSession) -> None:
    """员工所在部门没配置部门负责人/分管领导：发起评估直接拒绝。"""
    e = _mk_probation_employee(db_session)
    # 造一个没配审批人的部门
    db_session.add(HrDepartment(name="无配置部", code=_rand("DEPT")))
    e.department = "无配置部"
    await db_session.flush()
    with pytest.raises(ValueError, match="未配置部门负责人"):
        await create_review(db_session, e.id, operator="HR")


async def test_create_review_rejects_non_probation(db_session: AsyncSession) -> None:
    """只有试用期员工能发起转正评估：在职正式员工发起直接拒绝。"""
    e = Employee(name=_rand("在职"), employee_number=_rand("E"), department="d", position="p",
                 hire_date=date.today(), status="在职", status_category="正式")
    db_session.add(e)
    await db_session.flush()

    with pytest.raises(ValueError, match="仅试用期员工"):
        await create_review(db_session, e.id, operator="HR")


async def test_create_review_rejects_key_position_without_exam(db_session: AsyncSession) -> None:
    """重点岗位必须先通过安全考试才能发起转正评估；补录合格记录后放行。"""
    from app.modules.hr.models import ProbationSafetyExam

    e = _mk_probation_employee(db_session, is_key_position=True)
    _mk_department(db_session)
    await db_session.flush()
    with pytest.raises(ValueError, match="安全考试"):
        await create_review(db_session, e.id, operator="HR")

    # 补一条合格记录后可发起
    db_session.add(ProbationSafetyExam(
        employee_id=e.id, exam_date=date.today(), passed=True,
    ))
    await db_session.flush()
    with (
        _patch_approvers(),
        patch("app.modules.hr.service.probation._send_card", new=AsyncMock(return_value=True)),
    ):
        review = await create_review(db_session, e.id, operator="HR")
    assert review.status == "pending_step1"


async def test_create_review_rejects_duplicate(db_session: AsyncSession) -> None:
    """同一员工已有进行中的评估：不允许重复发起。"""
    e = _mk_probation_employee(db_session)
    _mk_department(db_session)
    await db_session.flush()
    db_session.add(ProbationReview(
        employee_id=e.id, current_step=1,
        direct_manager_name="王直属", direct_manager_open_id="ou_dm",
    ))
    await db_session.flush()

    with (
        _patch_approvers(),
        patch("app.modules.hr.service.probation._send_card", new=AsyncMock(return_value=True)),
    ):
        with pytest.raises(ValueError, match="进行中"):
            await create_review(db_session, e.id, operator="HR")


# ─── 三级卡片提交回调（独立 factory 真实 commit + 自行清理） ───


async def _setup_callback_case(*, key_position: bool | None = None) -> tuple[uuid.UUID, uuid.UUID]:
    """独立 factory 造员工+三级评估记录（回调内部自开 session，须真实可见）。"""
    async with _test_session_factory() as s:
        e = _mk_probation_employee(s, is_key_position=key_position)
        await s.flush()
        r = ProbationReview(
            id=uuid.uuid4(), employee_id=e.id, current_step=1,
            direct_manager_name="王直属", direct_manager_open_id="ou_dm",
            dept_manager_name="李经理", dept_manager_open_id="ou_dept",
            leader_name="赵领导", leader_open_id="ou_leader",
        )
        s.add(r)
        await s.commit()
        return r.id, e.id


async def _cleanup_case(review_id: uuid.UUID, employee_id: uuid.UUID) -> None:
    async with _test_session_factory() as s:
        r = await s.get(ProbationReview, review_id)
        if r is not None:
            await s.delete(r)
            await s.flush()
        e = await s.get(Employee, employee_id)
        if e is not None:
            await s.delete(e)
        await s.commit()


def _payload(rid: uuid.UUID, form: dict[str, Any], open_id: str = "ou_dm", step: int = 1) -> dict[str, Any]:
    return {"action": CARD_ACTION_SUBMIT, "review_id": str(rid),
            "step": step, "_open_id": open_id, "_form_value": form}


@contextmanager
def _patch_source_write(ok: bool = True) -> Iterator[AsyncMock]:
    """mock 源表回写链路；ok=False 时 update_record 抛错模拟回写失败。"""
    fields = [{"field_name": n} for n in ("员工性质", "人员状态")]

    async def _maybe_update(*args: Any, **kwargs: Any) -> None:
        if not ok:
            raise RuntimeError("feishu down")

    update_mock = AsyncMock(side_effect=_maybe_update)
    with (
        patch("app.modules.hr.employee_sync.config.load_config",
              new=AsyncMock(return_value=_ready_config())),
        patch("app.platform.integrations.feishu.bitable.list_fields",
              new=AsyncMock(return_value=fields)),
        patch("app.platform.integrations.feishu.bitable.update_record", new=update_mock),
    ):
        yield update_mock


async def test_three_step_approval_flow_auto_effectuates() -> None:
    """三级依次同意 → 自动生效（源表回写 + 本地状态更新）。"""
    rid, eid = await _setup_callback_case()
    try:
        with patch("app.core.database.async_session_factory", _test_session_factory), \
                patch("app.modules.hr.service.probation._send_card", new=AsyncMock(return_value=True)), \
                _patch_source_write() as mock_update:
            r1 = await handle_review_submit(_payload(rid, {
                "conclusion": "通过", "comment": "表现良好",
            }), "u1")
            assert r1 is not None
            assert r1["toast"]["type"] == "success"
            r2 = await handle_review_submit(_payload(rid, {
                "decision": "同意", "comment": "同意",
            }, open_id="ou_dept", step=2), "u2")
            assert r2 is not None
            assert r2["toast"]["type"] == "success"
            r3 = await handle_review_submit(_payload(rid, {
                "decision": "同意", "comment": "同意",
            }, open_id="ou_leader", step=3), "u3")
            assert r3 is not None
            assert "自动转正生效" in r3["toast"]["content"]
            # 源表写「员工性质」=正式
            assert mock_update.await_args is not None
            payload = mock_update.await_args.kwargs.get("fields") or mock_update.await_args.args[3]
            assert payload == {"员工性质": "正式"}

        async with _test_session_factory() as s:
            r = await s.get(ProbationReview, rid)
            e = await s.get(Employee, eid)
            assert r is not None
            assert e is not None
            assert r.status == "effective" and r.current_step == 3
            assert r.dept_manager_decision == "同意" and r.leader_decision == "同意"
            assert e.status == "在职" and e.status_category == "正式"
    finally:
        await _cleanup_case(rid, eid)


async def test_step3_source_write_failure_keeps_pending_step3() -> None:
    """第三级同意但源表回写失败 → 决策已落库、停留 pending_step3（HR 兜底入口）。"""
    rid, eid = await _setup_callback_case()
    try:
        with patch("app.core.database.async_session_factory", _test_session_factory), \
                patch("app.modules.hr.service.probation._send_card", new=AsyncMock(return_value=True)):
            await handle_review_submit(_payload(rid, {
                "conclusion": "通过", "comment": "ok",
            }), "u1")
            await handle_review_submit(_payload(rid, {
                "decision": "同意", "comment": "ok",
            }, open_id="ou_dept", step=2), "u2")

            with _patch_source_write(ok=False):
                r3 = await handle_review_submit(_payload(rid, {
                    "decision": "同意", "comment": "ok",
                }, open_id="ou_leader", step=3), "u3")
            assert r3 is not None
            assert r3["toast"]["type"] == "error"
            assert "确认生效" in r3["toast"]["content"]

        async with _test_session_factory() as s:
            r = await s.get(ProbationReview, rid)
            e = await s.get(Employee, eid)
            # 决策保留、未生效
            assert r is not None
            assert e is not None
            assert r.status == "pending_step3"
            assert r.leader_decision == "同意"
            assert e.status == "试用期"
    finally:
        await _cleanup_case(rid, eid)


async def test_step1_fail_short_circuits_to_rejected() -> None:
    """直属上级第一步就给「不通过」：整单直接作废（rejected），不再走后续两级。"""
    rid, eid = await _setup_callback_case()
    try:
        with patch("app.core.database.async_session_factory", _test_session_factory):
            result = await handle_review_submit(_payload(rid, {
                "conclusion": "不通过", "comment": "不胜任",
            }), "u1")
        assert result is not None
        assert "不通过" in result["toast"]["content"]
        async with _test_session_factory() as s:
            r = await s.get(ProbationReview, rid)
            assert r is not None
            assert r.status == "rejected"
    finally:
        await _cleanup_case(rid, eid)


async def test_step2_return_rejects() -> None:
    """部门经理第二步选「退回」：整单作废，退回意见留在评估记录里。"""
    rid, eid = await _setup_callback_case()
    try:
        with patch("app.core.database.async_session_factory", _test_session_factory), \
                patch("app.modules.hr.service.probation._send_card", new=AsyncMock(return_value=True)):
            await handle_review_submit(_payload(rid, {
                "conclusion": "通过", "comment": "ok",
            }), "u1")
            result = await handle_review_submit(_payload(rid, {
                "decision": "退回", "comment": "材料不足",
            }, open_id="ou_dept", step=2), "u2")
        assert result is not None
        assert result["toast"]["type"] == "success"
        async with _test_session_factory() as s:
            r = await s.get(ProbationReview, rid)
            assert r is not None
            assert r.status == "rejected" and r.dept_manager_decision == "退回"
    finally:
        await _cleanup_case(rid, eid)


async def test_review_submit_rejects_wrong_open_id() -> None:
    """防代填：step1 必须直属上级本人 open_id。"""
    rid, eid = await _setup_callback_case()
    try:
        with patch("app.core.database.async_session_factory", _test_session_factory):
            result = await handle_review_submit(_payload(rid, {
                "conclusion": "通过", "comment": "x",
            }, open_id="ou_dept"), "u2")  # 部门经理代填 → 拒绝
        assert result is not None
        assert result["toast"]["type"] == "error"
        async with _test_session_factory() as s:
            r = await s.get(ProbationReview, rid)
            assert r is not None
            assert r.status == "pending_step1"  # 未被篡改
    finally:
        await _cleanup_case(rid, eid)


async def test_review_submit_rejects_bad_conclusion() -> None:
    """第一步结论只认「通过 / 延长 / 不通过」，填了别的值回调拒绝、不落库。"""
    rid, eid = await _setup_callback_case()
    try:
        with patch("app.core.database.async_session_factory", _test_session_factory):
            result = await handle_review_submit(_payload(rid, {
                "conclusion": "优秀", "comment": "x",
            }), "u3")
        assert result is not None
        assert "通过 / 延长 / 不通过" in result["toast"]["content"]
    finally:
        await _cleanup_case(rid, eid)


async def test_review_submit_extension_requires_later_date() -> None:
    """选「延长」必须给一个晚于当前到期日的新日期：没给或给早了都拒绝，合法日期才流转到第二步。"""
    rid, eid = await _setup_callback_case()
    try:
        with patch("app.core.database.async_session_factory", _test_session_factory):
            # 无新日期 → error
            r1 = await handle_review_submit(_payload(rid, {
                "conclusion": "延长", "comment": "再观察",
            }), "u4")
            assert r1 is not None
            assert r1["toast"]["type"] == "error"
            # 新日期早于当前到期日 → error
            r2 = await handle_review_submit(_payload(rid, {
                "conclusion": "延长", "comment": "再观察", "proposed_probation_end": "2020-01-01",
            }), "u4")
            assert r2 is not None
            assert r2["toast"]["type"] == "error"
            # 合法新日期 → success（流转 step2）
            new_end = (date.today() + timedelta(days=60)).isoformat()
            r3 = await handle_review_submit(_payload(rid, {
                "conclusion": "延长", "comment": "再观察", "proposed_probation_end": new_end,
            }), "u4")
            assert r3 is not None
            assert r3["toast"]["type"] == "success"
        async with _test_session_factory() as s:
            r = await s.get(ProbationReview, rid)
            assert r is not None
            assert r.proposed_probation_end == date.fromisoformat(new_end)
            assert r.status == "pending_step2"
    finally:
        await _cleanup_case(rid, eid)


# ─── HR 兜底生效 ───


async def _mk_step3_review(db: AsyncSession, conclusion: str,
                           proposed: date | None = None) -> tuple[ProbationReview, Employee]:
    e = _mk_probation_employee(db)
    await db.flush()
    r = ProbationReview(
        employee_id=e.id, current_step=3,
        direct_manager_name="王直属", direct_manager_open_id="ou_dm",
        dept_manager_name="李经理", dept_manager_open_id="ou_dept",
        leader_name="赵领导", leader_open_id="ou_leader",
    )
    r.status = "pending_step3"
    r.conclusion = conclusion
    r.comment = "评语"
    r.proposed_probation_end = proposed
    db.add(r)
    await db.flush()
    return r, e


async def test_finalize_pass_writes_source_and_local(db_session: AsyncSession) -> None:
    """HR 兜底生效（通过）：飞书源表写「员工性质=正式」，本地档案转正、到期日定格。"""
    r, e = await _mk_step3_review(db_session, "通过")
    fields = [{"field_name": n} for n in ("员工性质", "人员状态")]
    with (
        patch("app.modules.hr.employee_sync.config.load_config",
              new=AsyncMock(return_value=_ready_config())),
        patch("app.platform.integrations.feishu.bitable.list_fields",
              new=AsyncMock(return_value=fields)),
        patch("app.platform.integrations.feishu.bitable.update_record", new=AsyncMock()) as mock_update,
        patch("app.modules.hr.service.probation._send_card", new=AsyncMock(return_value=True)),
    ):
        result = await finalize_review(db_session, r.id, hr_note=None, reviewer="HR张")

    assert result["conclusion"] == "通过"
    # 源表写「员工性质」=正式
    assert mock_update.await_args is not None
    payload = mock_update.await_args.kwargs.get("fields") or mock_update.await_args.args[3]
    assert payload == {"员工性质": "正式"}
    assert mock_update.await_args.args[2] == "rec_pb_1"
    # 本地三字段同值预更新 + 到期日定格（= 入职+3月-1天；转正后 computed 返回 None 属预期）
    assert e.status_category == "正式"
    assert e.status == "在职"
    # 转正到期日 = 入职 + 3 个月 - 1 天
    assert e.probation_end_date == e.hire_date + relativedelta(months=3, days=-1)
    assert r.status == "effective"


async def test_finalize_extension_updates_end_date_only(db_session: AsyncSession) -> None:
    """HR 兜底生效（延长）：只改转正到期日，员工保持试用期，评估记录办结。"""
    new_end = date.today() + timedelta(days=60)
    r, e = await _mk_step3_review(db_session, "延长", proposed=new_end)
    with patch("app.modules.hr.service.probation._send_card", new=AsyncMock(return_value=True)):
        result = await finalize_review(db_session, r.id, hr_note=None, reviewer="HR张")

    assert result["extended_to"] == new_end.isoformat()
    assert e.probation_end_date == new_end
    assert e.status == "试用期"  # 状态不变，到期重走一轮
    assert r.status == "effective"


async def test_finalize_requires_active_and_conclusion(db_session: AsyncSession) -> None:
    """HR 兜底生效的前置条件：已完结的评估不能再生效；第一步还没提交结论的也不可生效。"""
    r, e = await _mk_step3_review(db_session, "通过")
    r.status = "cancelled"  # 已完结
    await db_session.flush()
    with pytest.raises(ValueError, match="进行中"):
        await finalize_review(db_session, r.id, hr_note=None, reviewer="HR张")

    # step1 未提交结论也不可生效
    e2 = _mk_probation_employee(db_session, department="QC二部")
    await db_session.flush()
    r2 = ProbationReview(
        employee_id=e2.id, current_step=1,
        direct_manager_name="王直属", direct_manager_open_id="ou_dm",
    )
    db_session.add(r2)
    await db_session.flush()
    with pytest.raises(ValueError, match="尚未提交"):
        await finalize_review(db_session, r2.id, hr_note=None, reviewer="HR张")


async def test_cancel_review(db_session: AsyncSession) -> None:
    """进行中的平台三级评估可以撤回作废；已作废的不能再撤。"""
    e = _mk_probation_employee(db_session)
    await db_session.flush()
    r = ProbationReview(
        employee_id=e.id, current_step=1,
        direct_manager_name="王直属", direct_manager_open_id="ou_dm",
    )
    db_session.add(r)
    await db_session.flush()
    await cancel_review(db_session, r.id, operator="HR张")
    assert r.status == "cancelled"
    with pytest.raises(ValueError, match="进行中"):
        await cancel_review(db_session, r.id, operator="HR张")


# ─── 「建议延长待HR处理」的办结（飞书审批通过 + 部门经理建议延长） ───


async def _mk_extend_pending(db: AsyncSession) -> tuple[ProbationReview, Employee]:
    """飞书审批通过、部门经理建议延长、待人事处理的评估记录。"""
    e = _mk_probation_employee(db)
    await db.flush()
    r = ProbationReview(
        employee_id=e.id, source="feishu", status="extend_pending", current_step=0,
        feishu_instance_code=f"INST-{uuid.uuid4().hex[:8]}",
        extend_requested=True, extend_to=date.today() + timedelta(days=60),
        manager_conclusion="extend", manager_opinion="还需再观察", extend_by="李经理",
    )
    db.add(r)
    await db.flush()
    return r, e


async def test_resolve_extend_pending_by_extend_writes_new_end_date(db_session: AsyncSession) -> None:
    """人事选「按建议延长」：写入新的转正到期日，员工继续试用期，本轮的提醒标记清掉。"""
    from app.modules.hr.models import ProbationRemindLog

    r, e = await _mk_extend_pending(db_session)
    db_session.add(ProbationRemindLog(
        employee_id=e.id, remind_type=ProbationRemindLog.TYPE_PROBATION_30D,
        reminded_at=datetime.now(UTC),
    ))
    await db_session.flush()
    with patch("app.modules.hr.service.probation._send_card", new=AsyncMock(return_value=True)):
        result = await finalize_review(db_session, r.id, None, "HR张", action="extend")
    assert result["conclusion"] == "延长"
    assert e.probation_end_date == r.extend_to
    assert e.status == "试用期"
    assert r.status == "effective"
    log = (await db_session.execute(
        select(ProbationRemindLog).where(ProbationRemindLog.employee_id == e.id)
    )).scalars().first()
    assert log is not None
    assert log.is_deleted is True


async def test_resolve_extend_pending_by_approve_converts(db_session: AsyncSession) -> None:
    """人事选「按通过生效」：不采纳延长建议，员工转正式，操作人注明未采纳。"""
    r, e = await _mk_extend_pending(db_session)
    with (
        patch("app.modules.hr.employee_sync.config.load_config",
              new=AsyncMock(return_value=_ready_config())),
        patch("app.platform.integrations.feishu.bitable.list_fields",
              new=AsyncMock(return_value=[{"field_name": "员工性质"}])),
        patch("app.platform.integrations.feishu.bitable.update_record", new=AsyncMock()),
        patch("app.modules.hr.service.probation._send_card", new=AsyncMock(return_value=True)),
    ):
        result = await finalize_review(db_session, r.id, None, "HR张", action="approve")
    assert result["conclusion"] == "通过"
    assert e.status_category == "正式" and e.status == "在职"
    assert r.status == "effective" and "未采纳" in (r.reviewed_by or "")

async def test_resolve_extend_pending_requires_action(db_session: AsyncSession) -> None:
    """办结延长待处理必须选处理方式；没有有效延长日期不能按建议延长；飞书审批中的不能人工生效。"""
    r, e = await _mk_extend_pending(db_session)
    with pytest.raises(ValueError, match="处理方式"):
        await finalize_review(db_session, r.id, None, "HR张")

    r.extend_to = None
    await db_session.flush()
    with pytest.raises(ValueError, match="延长至"):
        await finalize_review(db_session, r.id, None, "HR张", action="extend")

    e2 = _mk_probation_employee(db_session, department="QC二部")
    await db_session.flush()
    r2 = ProbationReview(
        employee_id=e2.id, source="feishu", status="pending", current_step=0,
        feishu_instance_code=f"INST-{uuid.uuid4().hex[:8]}",
    )
    db_session.add(r2)
    await db_session.flush()
    with pytest.raises(ValueError, match="飞书审批进行中"):
        await finalize_review(db_session, r2.id, None, "HR张")


async def test_cancel_extend_pending(db_session: AsyncSession) -> None:
    """「建议延长待人事处理」可以撤回（员工离职等场景）；撤回后不能再撤。"""
    r, e = await _mk_extend_pending(db_session)
    await cancel_review(db_session, r.id, operator="HR张")
    assert r.status == "cancelled"
    with pytest.raises(ValueError, match="进行中"):
        await cancel_review(db_session, r.id, operator="HR张")


# ─── 两套流程并存时的边界 ───


async def test_create_review_blocked_when_feishu_approval_in_flight(db_session: AsyncSession) -> None:
    """员工已在飞书发起转正（审批中）时，不能再从平台发起三级卡片流程。"""
    _mk_department(db_session)
    e = _mk_probation_employee(db_session)
    await db_session.flush()
    db_session.add(ProbationReview(
        employee_id=e.id, source="feishu", status="pending", current_step=0,
        feishu_instance_code=f"INST-{uuid.uuid4().hex[:8]}",
    ))
    await db_session.flush()
    with _patch_approvers():
        with pytest.raises(ValueError, match="飞书发起"):
            await create_review(db_session, e.id, operator="HR")


async def test_old_start_card_button_only_returns_guidance() -> None:
    """旧的 30 天提醒卡「发起转正评估」按钮：只回操作指引，不再发起平台三级流程。"""
    r = await handle_review_start(
        {"employee_id": str(uuid.uuid4()), "_open_id": "ou_x"}, "u",
    )
    assert r is not None
    assert r["toast"]["type"] == "info"
    assert "飞书发起" in r["toast"]["content"]


async def test_list_reviews_applies_data_scope(db_session: AsyncSession) -> None:
    """转正评估列表按数据范围收敛：部门负责人只看到本部门员工的评估记录。"""
    from app.modules.hr.deps import HrAccessContext

    in_scope = _mk_probation_employee(db_session)  # QC部
    out_of_scope = _mk_probation_employee(db_session, department="QC三部")
    await db_session.flush()
    db_session.add_all([
        ProbationReview(employee_id=in_scope.id, source="feishu", status="pending",
                        current_step=0, feishu_instance_code=f"INST-{uuid.uuid4().hex[:8]}"),
        ProbationReview(employee_id=out_of_scope.id, source="feishu", status="pending",
                        current_step=0, feishu_instance_code=f"INST-{uuid.uuid4().hex[:8]}"),
    ])
    await db_session.flush()

    # 被测路径只用数据范围字段：构造一个未落库的用户实例满足类型要求
    ctx = HrAccessContext(
        user=User(name="部门负责人", employee_no=_rand("HR-SCOPE")),
        data_scope="department", department="QC部", employee_number=None,
        scoped_departments=frozenset({"QC部"}),
    )
    rows = await list_reviews(db_session, ctx=ctx)
    assert {row["employee_id"] for row in rows} == {str(in_scope.id)}
    assert rows[0]["manager_conclusion"] is None  # 新字段随列表返回，前端据此展示评估意见


# ─── 转正前 30 天：名单推 HR + 部门负责人知悉 ───


async def test_remind_30d_pushes_hr_list_and_leader_notice(db_session: AsyncSession) -> None:
    """转正前 30 天：名单推给 HR、部门负责人收到知悉卡；卡片不再带「代为发起」按钮；每员工只提醒一次。"""
    from app.modules.hr import probation_scheduled
    from app.modules.hr.models import ProbationRemindLog

    _mk_department(db_session)
    # 入职 62 天、一般岗位 3 个月：约 27 天后到期，落在 30 天窗口内
    e = _mk_probation_employee(db_session, hire_date=date.today() - timedelta(days=62))
    await db_session.flush()
    sent: list[tuple[str, dict[str, Any]]] = []

    async def _capture(open_id: str, card: dict[str, Any]) -> bool:
        sent.append((open_id, card))
        return True

    # 只扫这一个员工：开发库里的真实试用期人员不参与，避免给他们写提醒标记
    only_this = select(Employee).where(Employee.id == e.id)
    with (
        patch.object(probation_scheduled, "_probation_employees_query", new=lambda: only_this),
        patch.object(probation_scheduled, "_send_user_card", new=_capture),
        patch("app.modules.hr.feishu_review_service._lookup_open_id", new=AsyncMock(return_value="ou_dept")),
    ):
        await probation_scheduled._remind_30d(db_session, ["ou_hr"])
        targets = [open_id for open_id, _ in sent]
        assert "ou_hr" in targets and "ou_dept" in targets
        for _, card in sent:
            assert all(el.get("tag") != "action" for el in card["body"]["elements"])
        hr_card = next(card for open_id, card in sent if open_id == "ou_hr")
        assert e.name in hr_card["body"]["elements"][0]["content"]
        logs = (await db_session.execute(
            select(ProbationRemindLog).where(ProbationRemindLog.employee_id == e.id)
        )).scalars().all()
        assert [log.remind_type for log in logs] == [ProbationRemindLog.TYPE_PROBATION_30D]

        # 再跑一轮：已提醒过，不重发
        sent.clear()
        await probation_scheduled._remind_30d(db_session, ["ou_hr"])
        assert sent == []


async def test_remind_30d_skips_employee_with_feishu_approval_in_flight(db_session: AsyncSession) -> None:
    """员工已在飞书发起转正（审批中）：不再给 HR 和部门负责人发 30 天提醒。"""
    from app.modules.hr import probation_scheduled

    _mk_department(db_session)
    e = _mk_probation_employee(db_session, hire_date=date.today() - timedelta(days=62))
    await db_session.flush()
    r = ProbationReview(
        employee_id=e.id, source="feishu", status="pending", current_step=0,
        feishu_instance_code=f"INST-{uuid.uuid4().hex[:8]}",
    )
    db_session.add(r)
    await db_session.flush()
    only_this = select(Employee).where(Employee.id == e.id)
    with (
        patch.object(probation_scheduled, "_probation_employees_query", new=lambda: only_this),
        patch.object(probation_scheduled, "_send_user_card", new=AsyncMock(return_value=True)) as send,
    ):
        await probation_scheduled._remind_30d(db_session, ["ou_hr"])
    send.assert_not_awaited()


# ─── 提醒扫描（run_probation_reminder 的断言覆盖见 test_probation_scheduled.py） ───


# ─── API ───


async def test_api_create_and_list(client: AsyncClient, db_session: AsyncSession) -> None:
    """接口发起评估后，列表按状态筛出这条记录并带审批人、状态文案与到期日。"""
    e = _mk_probation_employee(db_session)
    _mk_department(db_session)
    await db_session.flush()
    with (
        _patch_approvers(),
        patch("app.modules.hr.service.probation._send_card", new=AsyncMock(return_value=True)),
    ):
        res = await client.post("/api/v1/hr/probation-reviews", json={
            "employee_id": str(e.id),
        })
    assert res.status_code == 200, res.text

    lst = await client.get("/api/v1/hr/probation-reviews?status=pending_step1")
    rows = lst.json()["data"]
    mine = [x for x in rows if x["employee_name"] == e.name]
    assert mine and mine[0]["direct_manager_name"] == "王直属"
    assert mine[0]["status_label"] == "直属上级待评"
    assert mine[0]["probation_end"]  # 列表含到期日


async def test_review_submit_rejects_missing_approver_open_id() -> None:
    """本环节审批人未绑定飞书（open_id 为空）时提交必须拒绝（fail-closed）。

    业务目标：此前 expected_open_id 为空会整个跳过身份校验，被转发的卡片
    任何人都能以审批人名义写入结论；无 open_id 时本就不该有人持卡，HR 面板兜底。
    """
    rid, eid = await _setup_callback_case()
    try:
        async with _test_session_factory() as s:
            r = await s.get(ProbationReview, rid)
            assert r is not None
            r.direct_manager_open_id = None  # 第一级审批人未绑定飞书
            await s.commit()
        with patch("app.core.database.async_session_factory", _test_session_factory):
            result = await handle_review_submit(_payload(rid, {
                "conclusion": "通过", "comment": "x",
            }, open_id="ou_anyone"), "u9")
        assert result is not None
        assert result["toast"]["type"] == "error"
        assert "未绑定飞书" in result["toast"]["content"]
        async with _test_session_factory() as s:
            r = await s.get(ProbationReview, rid)
            assert r is not None
            assert r.status == "pending_step1"  # 未被篡改
    finally:
        await _cleanup_case(rid, eid)
