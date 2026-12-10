"""员工证件资料库：缺件清单导出（按员工汇总为一行）。"""

from datetime import date as _date
from io import BytesIO
from uuid import uuid4

import pytest
from httpx import AsyncClient
from openpyxl import load_workbook
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.mark.asyncio
async def test_missing_certificates_export_one_row_per_employee(db_session: AsyncSession, client: AsyncClient) -> None:
    """缺件清单导出：同一员工的多条缺件合并成一行（缺件数 + 明细），供 HR 线下催收。

    service 层按「员工 × 类别」逐行输出；页面上之前也是一人多行（约 2600 行）。
    """
    from app.modules.hr.models import (
        CertificateRequirement,
        Employee,
        EmployeeCertificate,
    )

    tag = uuid4().hex[:6].upper()
    # 应交配置的唯一索引按 (category, applies_to)：事务内先软删存量，再放两条测试配置
    await db_session.execute(update(CertificateRequirement).values(is_deleted=True))
    db_session.add_all([
        CertificateRequirement(
            category=EmployeeCertificate.CATEGORY_OTHER,
            applies_to=CertificateRequirement.APPLIES_ALL,
        ),
        CertificateRequirement(
            category=EmployeeCertificate.CATEGORY_HEALTH,
            applies_to=CertificateRequirement.APPLIES_ALL,
        ),
        Employee(
            employee_number=f"CE{tag}1", name=f"缺件导出测试{tag}", department="人力资源部",
            position="HR", status="在职", hire_date=_date.today(),
        ),
    ])
    await db_session.flush()

    res = await client.get("/api/v1/hr/certificates/missing/export")
    assert res.status_code == 200, res.text

    ws = load_workbook(BytesIO(res.content)).active
    assert ws is not None  # 导出的工作簿必有活动表
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0] == ("姓名", "工号", "部门", "重点岗位", "缺件数", "缺件明细")

    mine = [r for r in rows[1:] if r[1] == f"CE{tag}1"]
    assert len(mine) == 1, "同一员工的多条缺件应合并为一行"
    assert mine[0][4] == 2
    assert set(str(mine[0][5]).split("、")) == {"健康证", "其他"}


@pytest.mark.asyncio
async def test_access_logs_carry_operator_name(db_session: AsyncSession) -> None:
    """调阅记录带操作人姓名：审计日志只存用户 ID，列表要能看出是谁调阅的。

    user_id 为空的记录来自飞书机器人通道（员工本人查自己的证件），没有操作人可查。
    """
    from app.modules.hr.deps import HrAccessContext
    from app.modules.hr.models import Employee
    from app.modules.hr.service import employee_certificate as cert_service
    from app.platform.audit.models import AuditLog
    from app.platform.identity.models import User

    tag = uuid4().hex[:6].upper()
    operator = User(name=f"调阅人{tag}")
    employee = Employee(
        employee_number=f"AL{tag}", name=f"调阅测试{tag}", department="人力资源部",
        position="HR", status="在职", hire_date=_date.today(),
    )
    db_session.add_all([operator, employee])
    await db_session.flush()
    db_session.add_all([
        AuditLog(
            user_id=operator.id, action="certificate_view",
            resource_type=cert_service.RESOURCE_TYPE, resource_id=uuid4(),
            extra={"employee_id": str(employee.id)},
        ),
        AuditLog(
            user_id=None, action="certificate_view_self",
            resource_type=cert_service.RESOURCE_TYPE, resource_id=uuid4(),
            extra={"employee_id": str(employee.id)},
        ),
    ])
    await db_session.flush()

    ctx = HrAccessContext(user=operator, data_scope="all", department=None, employee_number=None)
    items, _total = await cert_service.list_access_logs(db_session, ctx, employee_id=employee.id)

    by_action = {item["action"]: item for item in items}
    assert by_action["certificate_view"]["user_name"] == f"调阅人{tag}"
    assert by_action["certificate_view_self"]["user_name"] is None
    assert by_action["certificate_view_self"]["user_id"] is None
