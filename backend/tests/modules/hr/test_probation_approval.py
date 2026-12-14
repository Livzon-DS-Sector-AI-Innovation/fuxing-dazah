"""员工飞书原生发起转正申请 → 平台事件接入测试。

approval_instance / approval_task 事件处理、部门经理评估意见卡、自动生效、通知推送。
飞书 API 与通知全部 monkeypatch；DB 用回滚式 db_session（事件处理自建 session
factory 的地方按 _test_session_factory 真实 commit 并自行清理）。
"""

import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import probation_config
from app.modules.hr.models import Employee, HrDepartment, ProbationReview
from app.modules.hr.service import probation as probation_service
from app.modules.hr.service import probation_approval
from tests.conftest import _test_session_factory
from tests.modules.hr.test_probation import (
    _cleanup_case,
    _mk_department,
    _mk_probation_employee,
)

APPROVAL_CODE = "8662A64B-B940-493B-B8A3-89CB6E4A05EE"


@pytest.fixture(autouse=True)
def _approval_code_enabled() -> Iterator[None]:
    original = probation_config._approval_code_cache
    probation_config._approval_code_cache = APPROVAL_CODE
    yield
    probation_config._approval_code_cache = original


@pytest.fixture(autouse=True)
async def _cleanup_committed_departments(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    """记录本用例经 _mk_department 建的部门配置行，teardown 物理删除。

    回调类用例在独立 session 里真实 commit（回调内部自开 session，回滚式夹具收不回），
    单独 -k 跑时没有末尾清库用例兜底，必须每个用例自己收拾。按部门 code（随机唯一、
    构造时即落在对象上，不依赖 flush）删除：不会误伤共享库里同名的真实部门；
    只活在测试事务里的部门行随回滚消失，这条 delete 是安全的空操作。
    """
    codes: list[str] = []
    original = _mk_department

    def _recording(db: AsyncSession, name: str = "QC部") -> HrDepartment:
        dept = original(db, name=name)
        codes.append(dept.code)
        return dept

    monkeypatch.setattr(sys.modules[__name__], "_mk_department", _recording)
    yield
    if not codes:
        return
    async with _test_session_factory() as s:
        await s.execute(delete(HrDepartment).where(HrDepartment.code.in_(codes)))
        await s.commit()


def _instance_payload(status: str, open_id: str, instance_code: str) -> dict[str, Any]:
    return {
        "approval_code": APPROVAL_CODE,
        "instance_code": instance_code,
        "status": status,
        "open_id": open_id,
    }


# ═══════════════════════════════════════════════════════════════
# 识别发起 / 办结状态
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_instance_pending_creates_feishu_review(db_session: AsyncSession) -> None:
    """员工在飞书发起转正（PENDING 事件）：平台自动建一条飞书来源的评估记录；同一实例重复推送不重复建。"""
    _mk_department(db_session)
    employee = _mk_probation_employee(db_session)
    employee.feishu_open_id = "ou_employee"
    await db_session.flush()

    await probation_approval._handle_instance_event(
        db_session, _instance_payload("PENDING", "ou_employee", "INST-1"),
    )

    review = (await db_session.execute(
        select(ProbationReview).where(
            ProbationReview.employee_id == employee.id,
        )
    )).scalars().first()
    assert review is not None
    assert review.source == "feishu"
    assert review.feishu_instance_code == "INST-1"
    assert review.status == probation_service.STATUS_FEISHU_PENDING

    # 同一实例事件重复到达：幂等，不建第二条
    await probation_approval._handle_instance_event(
        db_session, _instance_payload("PENDING", "ou_employee", "INST-1"),
    )
    count = (await db_session.execute(
        select(ProbationReview).where(
            ProbationReview.employee_id == employee.id,
        )
    )).scalars().all()
    assert len(count) == 1


@pytest.mark.asyncio
async def test_instance_pending_without_open_id_match_is_ignored(db_session: AsyncSession) -> None:
    """事件与实例详情里的发起人都对不上员工档案：不建评估记录（只打告警日志）。"""
    with (
        patch("app.platform.integrations.feishu.approval.get_instance",
              new=AsyncMock(return_value={"open_id": "ou_unknown_hr_domain"})),
        patch("app.platform.integrations.feishu.approval.get_approval_detail",
              new=AsyncMock(return_value={"form": []})),
    ):
        await probation_approval._handle_instance_event(
            db_session, _instance_payload("PENDING", "ou_unknown", "INST-2"),
        )
    rows = (await db_session.execute(
        select(ProbationReview).where(
            ProbationReview.feishu_instance_code == "INST-2",
        )
    )).scalars().all()
    assert len(rows) == 0


@pytest.mark.asyncio
async def test_instance_matches_employee_via_instance_open_id(db_session: AsyncSession) -> None:
    """事件里的 open_id 对不上时，按实例详情里的发起人 open_id 再对一次。

    事件走主应用、实例接口走 HR 应用，两边 open_id 不同域：员工档案里存的是哪个域
    取决于「员工账号」列被谁读进来，所以两处都要试，否则一部分发起会被当成陌生人丢掉。
    """
    _mk_department(db_session)
    employee = _mk_probation_employee(db_session)
    employee.feishu_open_id = "ou_employee_hr_domain"
    await db_session.flush()

    with (
        patch("app.platform.integrations.feishu.approval.get_instance",
              new=AsyncMock(return_value={"open_id": "ou_employee_hr_domain"})),
        patch("app.platform.integrations.feishu.approval.get_approval_detail",
              new=AsyncMock(return_value={"form": []})),
    ):
        await probation_approval._handle_instance_event(
            db_session, _instance_payload("PENDING", "ou_employee_main_domain", "INST-2B"),
        )

    review = (await db_session.execute(
        select(ProbationReview).where(ProbationReview.employee_id == employee.id)
    )).scalars().first()
    assert review is not None
    assert review.source == "feishu"


@pytest.mark.asyncio
async def test_approved_effectuates_employee(db_session: AsyncSession) -> None:
    """APPROVED → 自动生效：员工转正式，评估记录 effective。"""
    from app.modules.hr.employee_sync.config import EmployeeSyncConfig

    _mk_department(db_session)
    employee = _mk_probation_employee(db_session)
    employee.feishu_open_id = "ou_employee"
    await db_session.flush()
    await probation_approval._handle_instance_event(
        db_session, _instance_payload("PENDING", "ou_employee", "INST-3"),
    )

    with (
        patch("app.modules.hr.employee_sync.config.load_config",
              new=AsyncMock(return_value=EmployeeSyncConfig(
                  enabled=True, app_token="app_x", source_table_id="tbl_y",
              ))),
        patch("app.platform.integrations.feishu.bitable.list_fields",
              new=AsyncMock(return_value=[{"field_name": "员工性质"}, {"field_name": "人员状态"}])),
        patch("app.platform.integrations.feishu.bitable.update_record", new=AsyncMock()),
    ):
        await probation_approval._handle_instance_event(
            db_session, _instance_payload("APPROVED", "ou_employee", "INST-3"),
        )
    await db_session.flush()

    review = (await db_session.execute(
        select(ProbationReview).where(
            ProbationReview.employee_id == employee.id,
        )
    )).scalars().first()
    assert review is not None
    assert review.status == probation_service.STATUS_EFFECTIVE
    assert review.conclusion == "通过"
    employee_after = (await db_session.execute(
        Employee.__table__.select().where(Employee.id == employee.id)
    )).first()
    assert employee_after is not None
    assert employee_after.status_category == "正式"
    assert employee_after.status == "在职"


@pytest.mark.asyncio
async def test_approved_with_extend_goes_to_hr(db_session: AsyncSession) -> None:
    """部门经理建议延长：审批通过后不自动转正，置 extend_pending 并通知 HR。"""
    _mk_department(db_session)
    employee = _mk_probation_employee(db_session)
    employee.feishu_open_id = "ou_employee"
    await db_session.flush()
    await probation_approval._handle_instance_event(
        db_session, _instance_payload("PENDING", "ou_employee", "INST-4"),
    )
    review = (await db_session.execute(
        select(ProbationReview).where(
            ProbationReview.employee_id == employee.id,
        )
    )).scalars().first()
    assert review is not None
    review.extend_requested = True
    review.extend_to = date.today() + timedelta(days=90)
    await db_session.flush()

    with patch.object(probation_approval, "_notify_hr", new=AsyncMock()) as notify:
        await probation_approval._handle_instance_event(
            db_session, _instance_payload("APPROVED", "ou_employee", "INST-4"),
        )
        notify.assert_awaited_once()

    review_after = (await db_session.execute(
        select(ProbationReview).where(
            ProbationReview.employee_id == employee.id,
        )
    )).scalars().first()
    assert review_after is not None
    assert review_after.status == probation_service.STATUS_EXTEND_PENDING
    employee_after = (await db_session.execute(
        Employee.__table__.select().where(Employee.id == employee.id)
    )).first()
    assert employee_after is not None
    assert employee_after.status_category == "试用期"  # 未自动转正


@pytest.mark.asyncio
async def test_rejected_marks_review(db_session: AsyncSession) -> None:
    """飞书转正审批被拒绝（REJECTED 事件）：评估记录标记为 rejected，员工档案不动。"""
    _mk_department(db_session)
    employee = _mk_probation_employee(db_session)
    employee.feishu_open_id = "ou_employee"
    await db_session.flush()
    await probation_approval._handle_instance_event(
        db_session, _instance_payload("PENDING", "ou_employee", "INST-5"),
    )
    await probation_approval._handle_instance_event(
        db_session, _instance_payload("REJECTED", "ou_employee", "INST-5"),
    )
    review = (await db_session.execute(
        select(ProbationReview).where(
            ProbationReview.employee_id == employee.id,
        )
    )).scalars().first()
    assert review is not None
    assert review.status == probation_service.STATUS_REJECTED


# ═══════════════════════════════════════════════════════════════
# 节点同步 / 延长卡片 / 表单回读 / 通知推送
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_task_event_syncs_current_node(db_session: AsyncSession) -> None:
    """审批节点任务事件：把当前审批节点名回写到评估记录（列表展示审批进展）。"""
    _mk_department(db_session)
    employee = _mk_probation_employee(db_session)
    employee.feishu_open_id = "ou_employee"
    await db_session.flush()
    await probation_approval._handle_instance_event(
        db_session, _instance_payload("PENDING", "ou_employee", "INST-6"),
    )
    with patch(
        "app.platform.integrations.feishu.notification.send_user_card", new=AsyncMock(return_value=True),
    ):
        await probation_approval._handle_task_event(db_session, {
            "approval_code": APPROVAL_CODE, "instance_code": "INST-6",
            "node_name": "直接上级（由HR转办）", "open_id": "ou_dm",
        })
    review = (await db_session.execute(
        select(ProbationReview).where(
            ProbationReview.employee_id == employee.id,
        )
    )).scalars().first()
    assert review is not None
    assert review.current_node == "直接上级（由HR转办）"


@pytest.mark.asyncio
async def test_task_event_dept_manager_sends_extend_card(db_session: AsyncSession) -> None:
    """「部门经理审批」节点开始 → 私发评估意见卡（一次）；其他节点不触发。"""
    _mk_department(db_session)
    employee = _mk_probation_employee(db_session)
    employee.feishu_open_id = "ou_employee"
    await db_session.flush()
    await probation_approval._handle_instance_event(
        db_session, _instance_payload("PENDING", "ou_employee", "INST-7"),
    )

    with patch(
        "app.platform.integrations.feishu.notification.send_user_card", new=AsyncMock(return_value=True),
    ) as send:
        await probation_approval._handle_task_event(db_session, {
            "approval_code": APPROVAL_CODE, "instance_code": "INST-7",
            "node_name": "分管领导", "open_id": "ou_leader",
        })
        send.assert_not_awaited()
        await probation_approval._handle_task_event(db_session, {
            "approval_code": APPROVAL_CODE, "instance_code": "INST-7",
            "node_name": "部门经理审批", "open_id": "ou_dm",
        })
        send.assert_awaited_once()
        # 重复事件不再重发
        await probation_approval._handle_task_event(db_session, {
            "approval_code": APPROVAL_CODE, "instance_code": "INST-7",
            "node_name": "部门经理审批", "open_id": "ou_dm",
        })
        send.assert_awaited_once()

    # 卡片是「结论 + 评估意见 + 建议延长至」的表单，结论用下拉单选
    assert send.await_args is not None
    card = send.await_args.kwargs["card"]
    names = [el["name"] for el in card["body"]["elements"][1]["elements"]]
    assert names == ["conclusion", "opinion", "extend_to", "submit"]
    assert card["body"]["elements"][1]["elements"][0]["tag"] == "select_static"


@pytest.mark.asyncio
async def test_task_event_opinion_card_falls_back_to_input_version(db_session: AsyncSession) -> None:
    """下拉版意见卡发不出去（客户端不认控件）时退回输入框版本，仍然只发一次成功。"""
    _mk_department(db_session)
    employee = _mk_probation_employee(db_session)
    employee.feishu_open_id = "ou_employee"
    await db_session.flush()
    await probation_approval._handle_instance_event(
        db_session, _instance_payload("PENDING", "ou_employee", "INST-8"),
    )
    calls: list[dict[str, Any]] = []

    async def _flaky_send(open_id: str, card: dict[str, Any]) -> bool:
        calls.append(card)
        if len(calls) == 1:
            raise RuntimeError("invalid card element")
        return True

    with patch(
        "app.platform.integrations.feishu.notification.send_user_card", new=_flaky_send,
    ):
        await probation_approval._handle_task_event(db_session, {
            "approval_code": APPROVAL_CODE, "instance_code": "INST-8",
            "node_name": "部门经理审批", "open_id": "ou_dm",
        })

    assert len(calls) == 2
    assert calls[0]["body"]["elements"][1]["elements"][0]["tag"] == "select_static"
    assert calls[1]["body"]["elements"][1]["elements"][0]["tag"] == "input"
    review = (await db_session.execute(
        select(ProbationReview).where(ProbationReview.employee_id == employee.id)
    )).scalars().first()
    assert review is not None
    assert review.extend_card_sent is True


def test_flatten_form_reads_nested_children() -> None:
    """实例表单：顶层控件按名取值；子控件行内以控件名作键时同样按名取到。"""
    detail = {"form": [
        {"name": "试用期员工个人总结", "type": "textarea", "value": "工作认真负责"},
        {"name": "员工栏", "type": "mutableGroup",
         "value": [{"安全考试情况": "已通过", "姓名": "张三"}]},
    ]}
    values = probation_approval._flatten_form(detail)
    assert values["试用期员工个人总结"] == "工作认真负责"
    assert values["安全考试情况"] == "已通过"


def test_flatten_form_handles_documented_detail_shapes() -> None:
    """明细/引用多维表格的子控件取值有多种形状，都要能按控件名取到。

    官方文档里明细类控件的 value 是二维数组（每行是子控件对象）；行内还可能以
    子控件 ID 作键——这种只有配合审批定义的 ID→名称表才能取到名字。
    """
    two_d = {"form": [{"name": "引用多维表格", "type": "mutableGroup", "value": [[
        {"id": "w-safety", "type": "radioV2", "value": "optPass"},
    ]]}]}
    names = {"w-safety": "安全考试情况"}
    assert probation_approval._flatten_form(two_d, names)["安全考试情况"] == "optPass"

    by_id = {"form": [{"name": "引用多维表格", "type": "mutableGroup",
                       "value": [{"w-safety": "optPass"}]}]}
    assert probation_approval._flatten_form(by_id, names)["安全考试情况"] == "optPass"
    # 拿不到定义时不会报错，仍可用 ID 取到
    assert probation_approval._flatten_form(by_id)["w-safety"] == "optPass"

    as_dict = {"form": [{"name": "引用多维表格", "type": "mutableGroup",
                         "value": {"安全考试情况": "已通过"}}]}
    assert probation_approval._flatten_form(as_dict)["安全考试情况"] == "已通过"


# ─── 评估意见卡回调（独立 factory 真实 commit + 自行清理） ───


async def _setup_feishu_review(status: str = "pending") -> tuple[uuid.UUID, uuid.UUID]:
    """独立 factory 造员工 + 飞书来源评估记录（回调内部自开 session，须真实可见）。"""
    async with _test_session_factory() as s:
        # 部门名带随机后缀：部门配置按名字查（scalar_one_or_none），同名部门建多了会撞多行
        dept = _mk_department(s, name=f"QC部{uuid.uuid4().hex[:4]}")
        e = _mk_probation_employee(s, department=dept.name)  # 部门经理「李经理」：评估人姓名回落到部门配置
        await s.flush()
        r = ProbationReview(
            id=uuid.uuid4(), employee_id=e.id, source="feishu", status=status,
            feishu_instance_code=f"INST-{uuid.uuid4().hex[:8]}", current_step=0,
            direct_manager_name="王直属",
        )
        s.add(r)
        await s.commit()
        return r.id, e.id


@contextmanager
def _manager_identity(mapping: dict[str, str] | None = None) -> Iterator[AsyncMock]:
    """把 姓名→open_id 解析打桩（默认 李经理→ou_dm）：评估意见卡按部门经理校验身份。

    生产实现走飞书通讯录；测试里 ou_dm 即部门经理本人（与 _extend_payload 的提交人一致）。
    """
    resolved = {"李经理": "ou_dm", "赵领导": "ou_leader"} if mapping is None else mapping

    async def _fake(name: str) -> str | None:
        return resolved.get(name)

    with patch.object(probation_service, "_resolve_open_id_by_name", new=_fake):
        yield _fake



def _extend_payload(rid: uuid.UUID, form: dict[str, Any]) -> dict[str, Any]:
    """平台卡片分发统一挂 _form_value / _open_id，与 event_handler 的口径一致。"""
    return {"action": probation_approval.CARD_ACTION_EXTEND, "review_id": str(rid),
            "_open_id": "ou_dm", "_form_value": form}


@pytest.mark.asyncio
async def test_opinion_submit_archives_and_flags_extend() -> None:
    """评估意见卡提交：结论与意见归档，建议延长置标记、记下日期并通知 HR。"""
    rid, eid = await _setup_feishu_review()
    try:
        new_end = (date.today() + timedelta(days=60)).isoformat()
        with (
            patch("app.core.database.async_session_factory", _test_session_factory),
            patch.object(probation_approval, "_notify_hr", new=AsyncMock()) as notify,
            _manager_identity(),
        ):
            r = await probation_approval.handle_extend_submit(_extend_payload(rid, {
                "conclusion": "extend", "opinion": "还需再观察", "extend_to": new_end,
            }), "u")
            assert r is not None
            assert r["toast"]["type"] == "success"
            notify.assert_awaited_once()
        async with _test_session_factory() as s:
            row = await s.get(ProbationReview, rid)
            assert row is not None
            assert row.manager_conclusion == "extend"
            assert row.manager_opinion == "还需再观察"
            assert row.extend_requested is True
            assert row.extend_to == date.fromisoformat(new_end)
            assert row.manager_open_id == "ou_dm"
            assert row.extend_by == "李经理"  # 提交人不是平台用户时回落部门配置的部门经理
    finally:
        await _cleanup_case(rid, eid)


@pytest.mark.asyncio
async def test_opinion_submit_agree_leaves_flow_untouched() -> None:
    """结论=同意转正：只归档意见，不置延长标记，也不打扰 HR。"""
    rid, eid = await _setup_feishu_review()
    try:
        with (
            patch("app.core.database.async_session_factory", _test_session_factory),
            patch.object(probation_approval, "_notify_hr", new=AsyncMock()) as notify,
            _manager_identity(),
        ):
            r = await probation_approval.handle_extend_submit(_extend_payload(rid, {
                "conclusion": "agree", "opinion": "表现良好",
            }), "u")
            assert r is not None
            assert r["toast"]["type"] == "success"
            notify.assert_not_awaited()
        async with _test_session_factory() as s:
            row = await s.get(ProbationReview, rid)
            assert row is not None
            assert row.manager_conclusion == "agree"
            assert row.extend_requested is False
            assert row.status == "pending"
    finally:
        await _cleanup_case(rid, eid)


@pytest.mark.asyncio
async def test_opinion_submit_rejects_extend_without_date() -> None:
    """建议延长但没填日期：拒绝提交，什么都不落库。"""
    rid, eid = await _setup_feishu_review()
    try:
        with (
            patch("app.core.database.async_session_factory", _test_session_factory),
            _manager_identity(),
        ):
            r = await probation_approval.handle_extend_submit(_extend_payload(rid, {
                "conclusion": "extend", "opinion": "再观察",
            }), "u")
            assert r is not None
            assert r["toast"]["type"] == "error"
            again = await probation_approval.handle_extend_submit(_extend_payload(rid, {
                "conclusion": "agree",  # 结论合法但没写意见
            }), "u")
            assert again is not None
            assert again["toast"]["type"] == "error"
        async with _test_session_factory() as s:
            row = await s.get(ProbationReview, rid)
            assert row is not None
            assert row.manager_opinion is None and row.extend_requested is False
    finally:
        await _cleanup_case(rid, eid)


@pytest.mark.asyncio
async def test_legacy_extend_card_still_records_suggestion() -> None:
    """升级前发出的旧「延长建议」卡（只有日期栏）被提交：仍记为建议延长，不报错。"""
    rid, eid = await _setup_feishu_review()
    try:
        new_end = (date.today() + timedelta(days=30)).isoformat()
        with (
            patch("app.core.database.async_session_factory", _test_session_factory),
            patch.object(probation_approval, "_notify_hr", new=AsyncMock()),
            _manager_identity(),
        ):
            r = await probation_approval.handle_extend_submit({
                "action": probation_approval.CARD_ACTION_EXTEND, "review_id": str(rid),
                "_open_id": "ou_dm", "_form_value": {"extend_to": new_end},
            }, "u")
            assert r is not None
            assert r["toast"]["type"] == "success"
        async with _test_session_factory() as s:
            row = await s.get(ProbationReview, rid)
            assert row is not None
            assert row.extend_requested is True and row.extend_to == date.fromisoformat(new_end)
    finally:
        await _cleanup_case(rid, eid)


@pytest.mark.asyncio
async def test_notify_start_requires_feishu_account(db_session: AsyncSession) -> None:
    """档案没登记 open_id 且各处都解析不到：返回失败原因，不发卡片。"""
    employee = _mk_probation_employee(db_session)
    employee.feishu_open_id = None
    await db_session.flush()
    with (
        patch("app.modules.hr.feishu_review_service._lookup_open_id", new=AsyncMock(return_value=None)),
        patch("app.platform.integrations.feishu.contact.get_all_users",
              new=AsyncMock(return_value=[])),
    ):
        # 清通讯录缓存，避免别的用例留下的目录影响
        probation_service._contact_dir_cache.update(at=0.0, by_no={}, by_name={})
        failure = await probation_approval.notify_start_regularization(db_session, employee)
    assert failure and "飞书账号" in failure

    employee.feishu_open_id = "ou_employee"
    await db_session.flush()
    with patch(
        "app.platform.integrations.feishu.notification.send_user_card", new=AsyncMock(return_value=True),
    ) as send:
        failure = await probation_approval.notify_start_regularization(db_session, employee)
        assert failure is None
        send.assert_awaited_once()


@pytest.mark.asyncio
async def test_notify_start_resolves_open_id_from_contact_directory(db_session: AsyncSession) -> None:
    """档案没登记 open_id 时按工号到主应用通讯录对号（入职即有飞书账号，只是「员工账号」列没填）。"""
    employee = _mk_probation_employee(db_session)
    employee.feishu_open_id = None
    await db_session.flush()
    directory = [
        {"open_id": "ou_other", "employee_no": "00000000", "name": "别人"},
        {"open_id": "ou_from_contact", "employee_no": employee.employee_number, "name": employee.name},
    ]
    with (
        patch("app.modules.hr.feishu_review_service._lookup_open_id", new=AsyncMock(return_value=None)),
        patch("app.platform.integrations.feishu.contact.get_all_users",
              new=AsyncMock(return_value=directory)),
        patch("app.platform.integrations.feishu.notification.send_user_card",
              new=AsyncMock(return_value=True)) as send,
    ):
        probation_service._contact_dir_cache.update(at=0.0, by_no={}, by_name={})
        failure = await probation_approval.notify_start_regularization(db_session, employee)

    assert failure is None
    assert send.await_args is not None
    assert send.await_args.args[0] == "ou_from_contact"
    probation_service._contact_dir_cache.update(at=0.0, by_no={}, by_name={})


def test_feishu_instance_url() -> None:
    """飞书审批实例的跳转链接：没有实例码返回 None，有实例码时链接里带实例码。"""
    assert probation_approval.feishu_instance_url(None) is None
    url = probation_approval.feishu_instance_url("INST-X")
    assert url is not None
    assert "INST-X" in url


@pytest.mark.asyncio
async def test_opinion_submit_rejects_forwarded_card_stranger() -> None:
    """评估意见卡被转发给他人后提交：身份对不上部门经理必须拒绝，什么都不落库。

    业务目标：此前 handle_extend_submit 完全不校验提交人，任何拿到卡片的人
    都能以部门经理名义归档「同意转正/建议延长」，进而影响 HR 的办结处理。
    """
    rid, eid = await _setup_feishu_review()
    try:
        with (
            patch("app.core.database.async_session_factory", _test_session_factory),
            patch.object(probation_approval, "_notify_hr", new=AsyncMock()) as notify,
            _manager_identity(),
        ):
            r = await probation_approval.handle_extend_submit({
                "action": probation_approval.CARD_ACTION_EXTEND, "review_id": str(rid),
                "_open_id": "ou_stranger", "_form_value": {
                    "conclusion": "agree", "opinion": "我是被转发的人",
                },
            }, "u")
            assert r is not None
            assert r["toast"]["type"] == "error"
            assert "部门经理" in r["toast"]["content"]
            notify.assert_not_awaited()
        async with _test_session_factory() as s:
            row = await s.get(ProbationReview, rid)
            assert row is not None
            assert row.manager_opinion is None and row.manager_conclusion is None
    finally:
        await _cleanup_case(rid, eid)
