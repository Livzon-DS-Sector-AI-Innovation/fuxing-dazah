"""邮件通知记录路由（GET /api/v1/hr/notification-logs）。

通知记录页是 offer / 离职证明邮件的发送结果台账，HR 据此确认谁收到了、
哪封没发出去及原因。服务端不做类型/关键字筛选（前端拿到全量分页后自行过滤），
因此这里覆盖：记录可见性（成功与失败行）、分页（窗口与越界页）、
数据范围（offer 行无员工归属对受限用户隐藏，离职证明行按员工部门收敛）。
"""

from datetime import date
from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.models import EmailLog, Employee
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand
from tests.modules.hr.support import use_scope


def _log(**kw: Any) -> EmailLog:
    values = dict(
        email_type=kw.pop("email_type", "offer"),
        employee_name=kw.pop("employee_name", _rand("通知收件人")),
        recipient=kw.pop("recipient", "someone@example.com"),
        subject=kw.pop("subject", "通知邮件"),
        status=kw.pop("status", "sent"),
    )
    values.update(kw)
    return EmailLog(**values)


async def test_success_and_failure_rows_visible_with_error_message(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """成功行与失败行都在台账里；失败行必须带出错误原因，成功行无错误信息。"""
    marker = _rand("通知标记")
    db_session.add_all([
        _log(email_type="offer", employee_name=f"{marker}录用", recipient="offer@example.com",
             subject="入职 Offer"),
        _log(email_type="departure_cert", employee_name=f"{marker}离职",
             recipient="left@example.com", status="failed",
             error_message="收件地址不存在"),
    ])
    await db_session.flush()

    rows = (await client.get("/api/v1/hr/notification-logs", params={"page_size": 100})).json()["data"]
    by_name = {r["employee_name"]: r for r in rows if r["employee_name"].startswith(marker)}

    sent = by_name[f"{marker}录用"]
    assert sent["email_type"] == "offer" and sent["status"] == "sent"
    assert sent["error_message"] is None
    assert sent["recipient"] == "offer@example.com"

    failed = by_name[f"{marker}离职"]
    assert failed["email_type"] == "departure_cert" and failed["status"] == "failed"
    assert failed["error_message"] == "收件地址不存在"


async def test_pagination_window_and_out_of_range_page(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """分页：page_size 生效、meta 回显参数且 total 覆盖新插行；越界页返回空列表而非报错。"""
    marker = _rand("分页标记")
    db_session.add_all([
        _log(employee_name=f"{marker}一"),
        _log(employee_name=f"{marker}二"),
        _log(employee_name=f"{marker}三"),
    ])
    await db_session.flush()

    res = await client.get("/api/v1/hr/notification-logs", params={"page": 1, "page_size": 2})
    body = res.json()
    assert len(body["data"]) == 2  # 窗口大小生效
    assert body["meta"] == {"page": 1, "page_size": 2, "total": body["meta"]["total"]}
    assert body["meta"]["total"] >= 3

    # 三条新插行都能通过翻页取到（共享库还有其他记录，逐页收集）
    names: list[str] = []
    page = 1
    while True:
        body = (await client.get(
            "/api/v1/hr/notification-logs", params={"page": page, "page_size": 20},
        )).json()
        if not body["data"]:
            break
        names.extend(r["employee_name"] for r in body["data"])
        page += 1
        assert page < 500  # 防死循环
    for suffix in ("一", "二", "三"):
        assert f"{marker}{suffix}" in names

    # 越界页：空数据、200、total 仍在
    far = await client.get(
        "/api/v1/hr/notification-logs", params={"page": 99999, "page_size": 20},
    )
    assert far.status_code == 200
    assert far.json()["data"] == []
    assert far.json()["meta"]["total"] >= 3


async def test_scope_hides_ownerless_offer_rows_and_filters_departure_rows(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """数据范围：offer 行无员工归属 → 受限用户不可见（离职证明才归部门管）；
    离职证明行按员工体现部门收敛，授权部门可见、其他部门不可见。"""
    dept_a, dept_b = _rand("通知授权部"), _rand("通知他部")
    mine = Employee(
        employee_number=_rand("NTF"), name=f"通知员工{_rand()}",
        department=dept_a, position="操作工", status="在职", hire_date=date.today(),
    )
    others = Employee(
        employee_number=_rand("NTF"), name=f"通知员工{_rand()}",
        department=dept_b, position="操作工", status="在职", hire_date=date.today(),
    )
    db_session.add_all([mine, others])
    await db_session.flush()  # 先落员工行拿到 ID，才能挂到邮件日志的 employee_id 上
    marker = _rand("范围通知")
    db_session.add_all([
        # offer：无员工归属
        _log(email_type="offer", employee_name=f"{marker}offer行"),
        # 离职证明：归属授权部门员工
        _log(email_type="departure_cert", employee_id=mine.id,
             employee_name=mine.name, subject="离职证明"),
        # 离职证明：归属其他部门员工
        _log(email_type="departure_cert", employee_id=others.id,
             employee_name=others.name, subject="离职证明"),
    ])
    await db_session.flush()

    use_scope(app, test_user, departments=frozenset({dept_a}))
    rows = (await client.get("/api/v1/hr/notification-logs", params={"page_size": 100})).json()["data"]
    names = {r["employee_name"] for r in rows}
    assert f"{marker}offer行" not in names      # 无归属行对受限用户隐藏
    assert mine.name in names                   # 授权部门的离职证明可见
    assert others.name not in names             # 其他部门不可见

    # 全量范围用户：offer 行照常可见（通知记录页是 HR 自己的工具）
    async def _full_scope() -> HrAccessContext:
        return HrAccessContext(
            user=test_user, data_scope="all", department=None,
            employee_number=test_user.employee_no,
        )

    app.dependency_overrides[get_hr_scope] = _full_scope
    rows_all = (await client.get("/api/v1/hr/notification-logs", params={"page_size": 100})).json()["data"]
    assert f"{marker}offer行" in {r["employee_name"] for r in rows_all}
