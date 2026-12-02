"""员工飞书原生发起转正申请 → 平台事件接入测试。

approval_instance / approval_task 事件处理、延长卡片、自动生效、通知推送。
飞书 API 与通知全部 monkeypatch；DB 用回滚式 db_session（事件处理自建 session
factory 的地方按 _test_session_factory 真实 commit 并自行清理）。
"""

from datetime import date, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr import probation_approval, probation_config
from app.modules.hr.models import Employee, ProbationReview
from tests.modules.hr.test_probation import (
    _mk_department,
    _mk_probation_employee,
)

APPROVAL_CODE = "8662A64B-B940-493B-B8A3-89CB6E4A05EE"


@pytest.fixture(autouse=True)
def _approval_code_enabled():
    original = probation_config._approval_code_cache
    probation_config._approval_code_cache = APPROVAL_CODE
    yield
    probation_config._approval_code_cache = original


def _instance_payload(status: str, open_id: str, instance_code: str) -> dict:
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
async def test_instance_pending_creates_feishu_review(db_session: AsyncSession):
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
    assert review.status == probation_approval.STATUS_FEISHU_PENDING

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
async def test_instance_pending_without_open_id_match_is_ignored(db_session: AsyncSession):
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
async def test_approved_effectuates_employee(db_session: AsyncSession):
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
    assert review.status == probation_approval.STATUS_EFFECTIVE
    assert review.conclusion == "通过"
    employee_after = (await db_session.execute(
        Employee.__table__.select().where(Employee.id == employee.id)
    )).first()
    assert employee_after.status_category == "正式"
    assert employee_after.status == "在职"


@pytest.mark.asyncio
async def test_approved_with_extend_goes_to_hr(db_session: AsyncSession):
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
    assert review_after.status == probation_approval.STATUS_EXTEND_PENDING
    employee_after = (await db_session.execute(
        Employee.__table__.select().where(Employee.id == employee.id)
    )).first()
    assert employee_after.status_category == "试用期"  # 未自动转正


@pytest.mark.asyncio
async def test_rejected_marks_review(db_session: AsyncSession):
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
    assert review.status == probation_approval.STATUS_REJECTED


# ═══════════════════════════════════════════════════════════════
# 节点同步 / 延长卡片 / 表单回读 / 通知推送
# ═══════════════════════════════════════════════════════════════

@pytest.mark.asyncio
async def test_task_event_syncs_current_node(db_session: AsyncSession):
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
    assert review.current_node == "直接上级（由HR转办）"


@pytest.mark.asyncio
async def test_task_event_dept_manager_sends_extend_card(db_session: AsyncSession):
    """「部门经理审批」节点开始 → 私发延长建议卡片（一次）；其他节点不触发。"""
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


def test_flatten_form_reads_nested_children():
    detail = {"form": [
        {"name": "试用期员工个人总结", "type": "textarea", "value": "工作认真负责"},
        {"name": "员工栏", "type": "mutableGroup",
         "value": [{"安全考试情况": "已通过", "姓名": "张三"}]},
    ]}
    values = probation_approval._flatten_form(detail)
    assert values["试用期员工个人总结"] == "工作认真负责"
    assert values["安全考试情况"] == "已通过"


@pytest.mark.asyncio
async def test_notify_start_requires_feishu_account(db_session: AsyncSession):
    employee = _mk_probation_employee(db_session)
    employee.feishu_open_id = None
    await db_session.flush()
    failure = await probation_approval.notify_start_regularization(db_session, employee)
    assert failure and "未登记飞书账号" in failure

    employee.feishu_open_id = "ou_employee"
    await db_session.flush()
    with patch(
        "app.platform.integrations.feishu.notification.send_user_card", new=AsyncMock(return_value=True),
    ) as send:
        failure = await probation_approval.notify_start_regularization(db_session, employee)
        assert failure is None
        send.assert_awaited_once()


def test_feishu_instance_url():
    assert probation_approval.feishu_instance_url(None) is None
    assert "INST-X" in probation_approval.feishu_instance_url("INST-X")
