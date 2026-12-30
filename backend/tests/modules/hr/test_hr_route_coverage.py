"""HR 门禁路由覆盖 + 部门重名检测。

1. 挂载的每个 HR 路由都必须能命中 _HR_PATH_PERMISSIONS 的某条映射，
   新增端点忘登记会直接 fail 本测试（防 fail-open 兜底被滥用）。
2. 部门名全局唯一是按名字匹配数据范围的前提（见 hr/deps.py 注释）。
   这里验证检测查询本身有效；生产环境对存量数据只 WARN 不 fail——
   重名属数据问题，修复方式是数据侧改名消歧，不阻塞测试与部署。
"""

import re

from fastapi.routing import APIRoute
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import _HR_PATH_PERMISSIONS
from app.modules.hr.models import HrDepartment
from tests.modules.hr.conftest import _rand


def _materialize(path: str) -> str:
    """把 /employees/{employee_id}/tags 具象化为 /employees/x1/tags。"""
    return re.sub(r"\{[^}]+\}", "x1", path)


def test_all_hr_routes_have_permission_mapping() -> None:
    """挂载的每个 HR 路由都登记了权限映射：未登记的路由会被 fail-open 放行。"""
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


def _first_match_permission(path: str, method: str) -> str | tuple[str, ...] | None:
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
        # 证件批量导入：上传 / 识别 / 移除暂存都是写操作；只有补选员工是读
        ("POST", "/api/v1/hr/certificates/batch-import/files", "hr:certificate:manage"),
        ("POST", "/api/v1/hr/certificates/batch-import/files/discard", "hr:certificate:manage"),
        ("POST", "/api/v1/hr/certificates/batch-import/recognize", "hr:certificate:manage"),
        # 转正资料挂在员工档案路径下：查看是档案读权限，上传 / 删除是档案编辑权限，
        # 不能被通用 /employees 规则当成「新增 / 删除员工」
        ("GET", "/api/v1/hr/employees/x1/regularization-files", "hr:profile:read"),
        ("GET", "/api/v1/hr/employees/x1/regularization-files/x2/content", "hr:profile:read"),
        ("POST", "/api/v1/hr/employees/x1/regularization-files", "hr:profile:update"),
        ("DELETE", "/api/v1/hr/employees/x1/regularization-files/x2", "hr:profile:update"),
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
        # 内训师名录导出：与内训师台账列表同一个查看权限，能看列表就能导出
        ("GET", "/api/v1/hr/trainers/export", "hr:trainer:read"),
        # 通知记录：查看是档案读权限，删除要系统设置管理权限
        ("GET", "/api/v1/hr/notification-logs", "hr:profile:read"),
        ("DELETE", "/api/v1/hr/notification-logs/x1", "hr:settings:manage"),
        ("POST", "/api/v1/hr/notification-logs/batch-delete", "hr:settings:manage"),
        # 各模块自己的「部门下拉」路径都以 /departments 结尾，不能被组织架构的规则截走
        # （2026-12-09 线上：纯培训角色没有 hr:org:read，下拉接口 403、页面显示「暂无数据」）
        # 名单部门下拉不设权限码（与名单页一致），只要任意 hr: 权限
        ("GET", "/api/v1/hr/employee-sync/training-roster/departments", None),
        ("GET", "/api/v1/hr/sop-catalog/departments", ("hr:training:read", "hr:training:sop_catalog:manage")),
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
        # SOP 目录（重制）：都挂在 /sop-catalog 下，读 = 培训读 或 SOP 文件权限
        # （纯 SOP 文件管理员不勾培训查看也能打开页面）。
        # 2026-12-29 口径：文件侧三块（板块 / 上传导入 / 过时文件库）只认 SOP 文件权限，
        # 培训管理员整体收回（连本部门也不能改）；岗位目录仍 = 培训管理 或 独立岗位目录权限。
        # 岗位路径刻意不叫 positions，免得撞组织架构规则
        ("GET", "/api/v1/hr/sop-catalog/directory/departments", ("hr:training:read", "hr:training:sop_catalog:manage")),
        ("GET", "/api/v1/hr/sop-catalog/directory", ("hr:training:read", "hr:training:sop_catalog:manage")),
        ("POST", "/api/v1/hr/sop-catalog/directory", ("hr:training:manage", "hr:training:position:manage")),
        ("GET", "/api/v1/hr/sop-catalog/directory/x1", ("hr:training:read", "hr:training:sop_catalog:manage")),
        ("PUT", "/api/v1/hr/sop-catalog/directory/x1", ("hr:training:manage", "hr:training:position:manage")),
        ("DELETE", "/api/v1/hr/sop-catalog/directory/x1", ("hr:training:manage", "hr:training:position:manage")),
        # 岗位目录清单：看 / 导出 / 批量导出是目录读权限，保存走岗位目录的写权限
        ("GET", "/api/v1/hr/sop-catalog/directory/catalog-list/batch-export", ("hr:training:read", "hr:training:sop_catalog:manage")),
        ("GET", "/api/v1/hr/sop-catalog/directory/catalog-list/training-categories", ("hr:training:read", "hr:training:sop_catalog:manage")),
        ("GET", "/api/v1/hr/sop-catalog/directory/x1/catalog-list", ("hr:training:read", "hr:training:sop_catalog:manage")),
        ("GET", "/api/v1/hr/sop-catalog/directory/x1/catalog-list/draft", ("hr:training:read", "hr:training:sop_catalog:manage")),
        ("PUT", "/api/v1/hr/sop-catalog/directory/x1/catalog-list", ("hr:training:manage", "hr:training:position:manage")),
        ("GET", "/api/v1/hr/sop-catalog/directory/x1/catalog-list/export", ("hr:training:read", "hr:training:sop_catalog:manage")),
        # 2026-12-29：板块写接口只认 SOP 文件管理员权限（培训管理员收回，岗位目录权限照旧不能编辑板块）
        ("GET", "/api/v1/hr/sop-catalog/sections", ("hr:training:read", "hr:training:sop_catalog:manage")),
        ("POST", "/api/v1/hr/sop-catalog/sections", "hr:training:sop_catalog:manage"),
        ("GET", "/api/v1/hr/sop-catalog/sections/x1", ("hr:training:read", "hr:training:sop_catalog:manage")),
        ("PUT", "/api/v1/hr/sop-catalog/sections/x1", "hr:training:sop_catalog:manage"),
        ("DELETE", "/api/v1/hr/sop-catalog/sections/x1", "hr:training:sop_catalog:manage"),
        ("POST", "/api/v1/hr/sop-catalog/sections/x1/items", "hr:training:sop_catalog:manage"),
        ("DELETE", "/api/v1/hr/sop-catalog/sections/x1/items/x2", "hr:training:sop_catalog:manage"),
        ("GET", "/api/v1/hr/sop-catalog/documents", ("hr:training:read", "hr:training:sop_catalog:manage")),
        ("POST", "/api/v1/hr/sop-catalog/import", "hr:training:sop_catalog:manage"),
        ("GET", "/api/v1/hr/sop-catalog/obsolete", ("hr:training:read", "hr:training:sop_catalog:manage")),
        ("POST", "/api/v1/hr/sop-catalog/obsolete", "hr:training:sop_catalog:manage"),
        ("POST", "/api/v1/hr/sop-catalog/obsolete/remove", "hr:training:sop_catalog:manage"),
        # SOP 二级表：写台账 / 评估表统计基数预览是培训管理——通用 /sop-training-entries
        # 规则里的 POST 随整条新增接口删除后，这两个存活的写子路径各立一条规则，
        # 不能落到「任意 hr: 权限」兜底上
        ("POST", "/api/v1/hr/sop-training-entries/x1/write-ledger", "hr:training:manage"),
        ("POST", "/api/v1/hr/sop-training-entries/materials-preview", "hr:training:manage"),
        # 条目/登记表的考核题目设置（12-17 生成材料选题赋分）
        ("PUT", "/api/v1/hr/sop-training-entries/x1/questions", "hr:training:manage"),
        ("PUT", "/api/v1/hr/sop-training-records/x1/questions", "hr:training:manage"),
    ]
    wrong = [
        f"{method} {path} → {_first_match_permission(path, method)!r}（应为 {expected!r}）"
        for method, path, expected in cases
        if _first_match_permission(path, method) != expected
    ]
    assert not wrong, "以下路由首条命中的权限码不对：\n" + "\n".join(wrong)


async def _duplicate_department_names(db_session: AsyncSession) -> set[str]:
    """重名检测查询：返回存在多条未删记录的部门名集合（巡检与测试同一口径）。"""
    result = await db_session.execute(
        select(HrDepartment.name, func.count())
        .where(HrDepartment.is_deleted == False)  # noqa: E712
        .group_by(HrDepartment.name)
        .having(func.count() > 1)
    )
    return {name for name, _count in result.all()}


async def test_duplicate_department_detection_finds_seeded_duplicates(
    db_session: AsyncSession,
) -> None:
    """重名检测查询真的能查出同名部门（数据范围按部门名匹配的前提）。

    原用例只对共享库跑巡检、查到重名也只 WARN 不 assert——永远不可能失败，
    等于没测。现改为在回滚事务里种两个同名部门，断言检测查询能查到它们。
    生产环境「巡检不 fail」的意图保留：存量重名只告警、由数据侧改名消歧，
    不作为测试/部署的阻塞项，因此不断言共享库本身无重名。
    """
    name = _rand("重名部门")
    db_session.add_all([
        HrDepartment(name=name, code=_rand("CODE")),
        HrDepartment(name=name, code=_rand("CODE")),
    ])
    await db_session.flush()

    duplicates = await _duplicate_department_names(db_session)
    assert name in duplicates
