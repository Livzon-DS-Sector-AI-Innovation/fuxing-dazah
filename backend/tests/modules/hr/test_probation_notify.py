"""试用期转正通知（给员工推送「请发起转正申请」卡片）— 业务规则测试。

转正申请与审批都在飞书里办，平台只负责发这张提醒卡。覆盖：员工飞书账号的解析
（档案登记值 → 同名平台用户 → 主应用通讯录按工号对号）、发不出去时给出原因、
HTTP 接口对不存在员工的处理。飞书接口全部打桩，绝不外呼。
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.service import probation_notify
from tests.modules.hr import labor_contract_fixtures as fx
from tests.modules.hr.probation_fixtures import (
    fixed_duration_cache,  # noqa: F401 — 夹具随导入对本文件生效
    probation_employee,
)


def _clear_contact_cache() -> None:
    """清通讯录缓存，避免别的用例留下的目录影响。"""
    probation_notify._contact_dir_cache.update(at=0.0, by_no={}, by_name={})


async def test_notify_start_requires_feishu_account(db_session: AsyncSession) -> None:
    """档案没登记 open_id 且各处都解析不到：返回失败原因，不发卡片。"""
    employee = probation_employee(db_session)
    await db_session.flush()
    with (
        patch("app.modules.hr.feishu_review_service._lookup_open_id", new=AsyncMock(return_value=None)),
        patch("app.platform.integrations.feishu.contact.get_all_users",
              new=AsyncMock(return_value=[])),
    ):
        _clear_contact_cache()
        failure = await probation_notify.notify_start_regularization(employee)
    assert failure and "飞书账号" in failure

    employee.feishu_open_id = "ou_employee"
    await db_session.flush()
    with patch(
        "app.platform.integrations.feishu.notification.send_user_card", new=AsyncMock(return_value=True),
    ) as send:
        failure = await probation_notify.notify_start_regularization(employee)
        assert failure is None
        send.assert_awaited_once()


async def test_notify_start_resolves_open_id_from_contact_directory(db_session: AsyncSession) -> None:
    """档案没登记 open_id 时按工号到主应用通讯录对号（入职即有飞书账号，只是「员工账号」列没填）。"""
    employee = probation_employee(db_session)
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
        _clear_contact_cache()
        failure = await probation_notify.notify_start_regularization(employee)

    assert failure is None
    assert send.await_args is not None
    assert send.await_args.args[0] == "ou_from_contact"
    _clear_contact_cache()


async def test_notify_endpoint_pushes_card_to_employee(client: AsyncClient, db_session: AsyncSession) -> None:
    """接口口径：HR 对试用期员工点「通知发起转正」→ 卡片私发给员工本人，内容指向飞书里的那个审批；
    平台已不看审批进度，卡片不再让人来人事系统查。员工不存在返回 404。"""
    employee = probation_employee(db_session, feishu_open_id="ou_employee")
    await db_session.flush()
    with patch(
        "app.platform.integrations.feishu.notification.send_user_card", new=AsyncMock(return_value=True),
    ) as send:
        res = await client.post(f"{fx.API}/employees/{employee.id}/notify-probation-start")
    assert res.status_code == 200, res.text
    assert employee.name in res.json()["message"]
    send.assert_awaited_once()
    assert send.await_args is not None
    assert send.await_args.args[0] == "ou_employee"
    text = send.await_args.kwargs["card"]["body"]["elements"][0]["content"]
    assert "试用期员工转正申请" in text
    assert "人事系统" not in text

    res = await client.post(f"{fx.API}/employees/{uuid4()}/notify-probation-start")
    assert res.status_code == 404
