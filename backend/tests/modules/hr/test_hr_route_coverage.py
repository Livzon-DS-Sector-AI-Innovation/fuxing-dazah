"""HR 门禁路由覆盖 + 部门重名巡检。

1. 挂载的每个 HR 路由都必须能命中 _HR_PATH_PERMISSIONS 的某条映射，
   新增端点忘登记会直接 fail 本测试（防 fail-open 兜底被滥用）。
2. 部门名全局唯一是按名字匹配数据范围的前提（见 hr/deps.py 注释），
   出现重名时 WARN 不 fail——修复方式是数据侧改名消歧。
"""

import logging
import re

from fastapi.routing import APIRoute
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import _HR_PATH_PERMISSIONS
from app.modules.hr.models import HrDepartment

logger = logging.getLogger(__name__)


def _materialize(path: str) -> str:
    """把 /employees/{employee_id}/tags 具象化为 /employees/x1/tags。"""
    return re.sub(r"\{[^}]+\}", "x1", path)


def test_all_hr_routes_have_permission_mapping() -> None:
    hr_routes = [
        r for r in app.routes
        if isinstance(r, APIRoute) and r.path.startswith("/api/v1/hr")
    ]
    assert hr_routes, "HR 路由未挂载，测试环境异常"

    uncovered = []
    for route in hr_routes:
        path = _materialize(route.path)
        if not any(re.search(pat, path) for pat, _ in _HR_PATH_PERMISSIONS):
            methods = ",".join(sorted(route.methods - {"HEAD", "OPTIONS"}))
            uncovered.append(f"{methods:8s} {route.path}")

    assert not uncovered, (
        "以下 HR 路由未登记权限映射（require_hr_basic 只按任意 hr: 权限放行，"
        "请在 _HR_PATH_PERMISSIONS 补登记）:\n" + "\n".join(uncovered)
    )


def _first_match_permission(path: str, method: str):
    """复刻 require_hr_basic 的取码逻辑：首条命中的映射决定权限码（子串匹配、命中即止）。"""
    for pattern, val in _HR_PATH_PERMISSIONS:
        if re.search(pattern, path):
            if isinstance(val, dict):
                return val.get(method) or val.get("*")
            return val
    return None


def test_nested_routes_get_their_own_permission() -> None:
    """挂在通用路径下的子路由必须先于通用规则命中。

    上面的覆盖测试只检查「有没有规则命中」，查不出命中了错的规则：
    /employees/{id}/notify-probation-start 曾被通用 /employees 规则当成「新增员工」，
    要求 hr:profile:create，而前端按钮按 hr:profile:update 显示，有编辑权限的人点了就 403。
    """
    cases = [
        ("POST", "/api/v1/hr/employees/x1/notify-probation-start", "hr:profile:update"),
        ("GET", "/api/v1/hr/employees/x1/certificates", "hr:certificate:read"),
        ("POST", "/api/v1/hr/employees/x1/certificates", "hr:certificate:manage"),
        ("GET", "/api/v1/hr/certificates/missing/export", "hr:certificate:read"),
        ("GET", "/api/v1/hr/certificates/access-logs", "hr:certificate:audit"),
        ("POST", "/api/v1/hr/certificates/batch-import/commit", "hr:certificate:manage"),
        ("GET", "/api/v1/hr/probation-reviews", "hr:profile:read"),
        ("POST", "/api/v1/hr/probation-safety-exams", "hr:probation:exam:manage"),
        # 培训台账表头：读权限，不能被 /training-ledgers/{record_id} 当成记录详情
        ("GET", "/api/v1/hr/training-ledgers/person", "hr:training:read"),
        # 厂级培训：不能被 /roster$ 之外更宽的 /roster 子串规则遮住；
        # 2026-12-09 起与 SOP 培训同一套口径（查看 / 生成材料 / 其余操作），单独的厂级培训权限仍有效
        ("POST", "/api/v1/hr/factory-training/batches/x1/roster/refresh", ("hr:training:manage", "hr:training:factory")),
        ("PUT", "/api/v1/hr/factory-training/batches/x1/roster/extras", ("hr:training:manage", "hr:training:factory")),
        ("GET", "/api/v1/hr/factory-training/batches", ("hr:training:read", "hr:training:factory")),
        # 只读的两条是 POST / 以 GET 之外的方法挂在通配条目能匹配到的路径上，必须先命中只读条目
        ("POST", "/api/v1/hr/factory-training/level1-roster", ("hr:training:read", "hr:training:factory")),
        ("GET", "/api/v1/hr/factory-training/suggest-level1-departments", ("hr:training:read", "hr:training:factory")),
        ("GET", "/api/v1/hr/factory-training/batches/x1/coverage", ("hr:training:read", "hr:training:factory")),
        ("POST", "/api/v1/hr/factory-training/batches/x1/level1-materials", ("hr:training:document", "hr:training:factory")),
        ("POST", "/api/v1/hr/factory-training/plans/x1/cascade-notify", ("hr:training:manage", "hr:training:factory")),
        # 资料下载（花名册/个人培训登记表）：2026-12-08 起随培训域
        ("GET", "/api/v1/hr/roster", "hr:training:read"),
        ("GET", "/api/v1/hr/training-registration", "hr:training:read"),
        # 通知记录：查看是档案读权限，删除要系统设置管理权限
        ("GET", "/api/v1/hr/notification-logs", "hr:profile:read"),
        ("DELETE", "/api/v1/hr/notification-logs/x1", "hr:settings:manage"),
        ("POST", "/api/v1/hr/notification-logs/batch-delete", "hr:settings:manage"),
        # 各模块自己的「部门下拉」路径都以 /departments 结尾，不能被组织架构的规则截走
        # （2026-12-09 线上：纯培训角色没有 hr:org:read，下拉接口 403、页面显示「暂无数据」）
        # 名单部门下拉不设权限码（与名单页一致），只要任意 hr: 权限
        ("GET", "/api/v1/hr/employee-sync/training-roster/departments", None),
        ("GET", "/api/v1/hr/sop-catalog/departments", "hr:training:read"),
        ("GET", "/api/v1/hr/training-ledgers/admin/departments", "hr:training:read"),
        ("GET", "/api/v1/hr/position-trainings/departments", "hr:training:read"),
        ("GET", "/api/v1/hr/positions/departments", "hr:position:read"),
        ("GET", "/api/v1/hr/title/departments", "hr:title:read"),
        # 组织架构自己的部门接口不受影响
        ("GET", "/api/v1/hr/departments", "hr:org:read"),
        ("PUT", "/api/v1/hr/departments/x1", "hr:org:manage"),
        # 劳动合同：列表条目锚定 $ 后，带子路径的编辑/删除才轮到通配条目取管理权限
        ("GET", "/api/v1/hr/labor-contracts", "hr:contract:read"),
        ("PUT", "/api/v1/hr/labor-contracts/x1", "hr:contract:manage"),
        ("DELETE", "/api/v1/hr/labor-contracts/x1", "hr:contract:manage"),
        ("POST", "/api/v1/hr/labor-contracts/batch-import/commit", "hr:contract:manage"),
    ]
    wrong = [
        f"{method} {path} → {_first_match_permission(path, method)!r}（应为 {expected!r}）"
        for method, path, expected in cases
        if _first_match_permission(path, method) != expected
    ]
    assert not wrong, "以下路由首条命中的权限码不对：\n" + "\n".join(wrong)


async def test_no_duplicate_department_names(db_session: AsyncSession) -> None:
    """部门重名巡检：数据范围按部门名匹配的前提。"""
    result = await db_session.execute(
        select(HrDepartment.name, func.count())
        .where(HrDepartment.is_deleted == False)  # noqa: E712
        .group_by(HrDepartment.name)
        .having(func.count() > 1)
    )
    duplicates = result.all()
    if duplicates:
        # WARN 不 fail：重名属数据问题，修复走数据侧改名消歧
        logger.warning(
            "hr.departments 存在重名部门（数据范围按名字匹配会产生跨部门越权）: %s",
            [name for name, _ in duplicates],
        )
