"""人事模块组合式访问依赖。

将权限检查 + 数据范围解析打包为 HrAccessContext，供 API 端点统一使用。

数据范围语义（HR 的"体现部门"无层级概念，department_and_children 等同 department）：
- all: 不过滤
- department / department_and_children: 只能访问登录人所在体现部门的数据
- self_only: 只能访问本人（按工号匹配员工档案）的数据

登录人部门的判定方式：用飞书账号上的工号反查 hr.employees 的体现部门，
保证与 HR 台账口径一致，避免飞书组织架构部门名与体现部门对不上的问题。
"""

import logging
import re
import uuid
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastapi import Depends, Request
from sqlalchemy import ColumnElement, Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import ForbiddenException
from app.modules.hr.grant_scopes import grant_covers_scopes, grant_scope_for_path
from app.platform.identity.models import User
from app.platform.permission.deps import require_permission, require_user
from app.platform.permission.repository import PermissionRepository, widest_data_scope

if TYPE_CHECKING:
    # 仅类型标注用：避免模块加载期引入 HR 模型
    from app.modules.hr.models import Employee, TrainingRosterProfile

_perm_repo = PermissionRepository()
_logger = logging.getLogger(__name__)


async def _resolve_own_department(db: AsyncSession, user: User) -> str | None:
    """解析登录人的体现部门：飞书部门为主（取叶子部门名），无飞书部门时
    按工号反查员工档案兜底（与 HR 台账口径一致）。解析失败返回 None。

    前提：部门名全局唯一（hr.departments 平面表无层级、name 无重名，
    飞书侧叶子部门名也无跨路径撞名，2026-11 巡检确认）。数据范围按部门名
    字符串匹配依赖此前提——若将来出现同名部门，会产生跨部门越权，
    test_hr_deps 里的部门重名巡检测试会 WARN 提示。
    """
    if user.department:
        return user.department.rsplit("/", 1)[-1] if "/" in user.department else user.department
    if user.employee_no:
        from app.modules.hr.repository import EmployeeRepository
        emp = await EmployeeRepository(db).get_by_employee_number(user.employee_no)
        if emp:
            return emp.department
    return None


async def _resolve_scoped_departments(
    db: AsyncSession, user: User, department: str | None,
    scope_key: str | None = None,
) -> tuple[frozenset[str], dict[str, frozenset[str]], dict[str, frozenset[str]]]:
    """多部门数据范围：本人部门 + user_department_access 授权部门合并。

    scope_key 是当前请求所属的功能（grant_scope_for_path）：授权记录选了「可管理内容」时，
    这个部门只在勾选的功能上生效；没选（全部内容）照常生效。本人部门不受约束：本人部门
    上的授权不分功能一律算进来，它上面的品种限定 / 指定人员才不会只在一部分页面上生效。

    同时返回两条按人的授权口径：
    - 品种限定映射（部门 → 限定品种集）：授权选了「品种限定」时，这个部门里只能看到/操作
      这些品种关联的人员（匹配口径见 variety_scope）；映射里没有的部门不受品种限定。
      落在本人部门上同样生效（2026-12-16 用户口径）——「本部门只管某几个品种」只能靠这条
      授权配出来，豁免的话设置页填了也不收窄。每用户每部门仅一条授权（部分唯一索引），
      没有合并歧义。
    - 指定人员映射（授权部门 → 工号集）：授权选了「指定人员」= 这位管理员能管理这几个人
      （2026-12-16 用户口径）——他们不受品种限定、也不受自己的体现部门限制；按部门取人时
      算这条授权部门的成员（见 HrAccessContext.named_people_of）。它只放行不收窄，所以本人
      部门上的授权照常算进来。
    """
    from app.modules.hr.models import HrUserDepartmentAccess

    dept_set: set[str] = set()
    variety_map: dict[str, frozenset[str]] = {}
    named_by_department: dict[str, frozenset[str]] = {}
    if department:
        dept_set.add(department)
    grants = (await db.execute(
        select(
            HrUserDepartmentAccess.department,
            HrUserDepartmentAccess.scopes,
            HrUserDepartmentAccess.varieties,
            HrUserDepartmentAccess.employee_numbers,
        ).where(
            HrUserDepartmentAccess.user_id == user.id,
            HrUserDepartmentAccess.is_deleted == False,  # noqa: E712
        )
    )).all()
    for dept, scopes, varieties, employee_numbers in grants:
        # 本部门不走「可管理内容」这道门（它只约束别的部门）
        if dept != department and not grant_covers_scopes(scopes, scope_key):
            continue
        dept_set.add(dept)
        if varieties:
            variety_map[dept] = frozenset(varieties)
        if employee_numbers:
            named_by_department[dept] = frozenset(employee_numbers)
    return frozenset(dept_set), variety_map, named_by_department


def _all_named_people(named_by_department: Mapping[str, frozenset[str]]) -> frozenset[str]:
    """各授权部门指定人员的全集（不分部门的取人用它放行）。"""
    return frozenset().union(*named_by_department.values()) if named_by_department else frozenset()


async def _resolve_visible_numbers(
    db: AsyncSession,
    scoped_departments: frozenset[str],
    scoped_varieties: dict[str, frozenset[str]],
    named_numbers: frozenset[str] = frozenset(),
) -> frozenset[str] | None:
    """品种限定下的可见工号集：没有任何品种限定时返回 None（零开销快路径）。

    指定人员并进可见集：授权同时选了品种限定和指定人员时，指定的人不能被品种规则挡住。
    只有指定人员、没有品种限定时仍返回 None——可见集的语义是「只留这些人」，而指定人员
    是在部门规则之外「额外放行」，由各部门条件上的 named_person_condition 放行。

    仅品种限定的用户多一次名单行小查询；规则与行级判定共用 variety_scope。
    """
    if not scoped_varieties:
        return None
    from app.modules.hr.employee_sync.variety_scope import visible_employee_numbers

    visible = await visible_employee_numbers(db, scoped_departments, scoped_varieties)
    if visible is None:
        return None
    return visible | named_numbers if named_numbers else visible


async def resolve_roster_visible_numbers(
    db: AsyncSession,
    scoped_departments: frozenset[str],
    scoped_varieties: dict[str, frozenset[str]],
    named_numbers: frozenset[str] = frozenset(),
) -> frozenset[str] | None:
    """培训人员名单页专用的可见工号集（2026-12-21 用户口径）。

    授权品种限定里选了「——」（= 没填品种的行）时，返回把这类行也算进来的可见集——
    名单页上管理员要看见并修改这类人（改品种 / 改体现部门）。授权没有品种限定、或
    限定里没有「——」时返回 None：调用方回退严格口径（hr_scope.visible_employee_numbers /
    不按品种过滤），SOP、厂级、花名册等其他场景的品种取人规则不受影响。
    """
    if not scoped_varieties:
        return None
    from app.modules.hr.employee_sync.variety_scope import (
        NO_VARIETY_MARK,
        visible_employee_numbers,
    )

    if not any(NO_VARIETY_MARK in allowed for allowed in scoped_varieties.values()):
        return None
    visible = await visible_employee_numbers(
        db, scoped_departments, scoped_varieties, dash_matches_none=True,
    )
    if visible is None:
        return None
    return visible | named_numbers if named_numbers else visible


@dataclass
class HrAccessContext:
    """人事模块访问上下文——用户信息 + 数据范围。"""

    user: User
    data_scope: str  # "all" | "department" | "department_and_children" | "self_only"
    department: str | None  # 登录人在员工档案中的体现部门（数据范围受限时解析）
    employee_number: str | None
    scoped_departments: frozenset[str] = frozenset()  # 多部门数据范围（含本部门 + hr.user_department_access）
    # 部门 → 品种限定（授权上的 varieties，空 dict = 没有任何品种限定）。本人部门上也可以有
    scoped_varieties: dict[str, frozenset[str]] = field(default_factory=dict)
    # 品种限定下的可见工号集（None = 不按品种过滤，未限定用户零开销）。
    # 由 deps 解析后算好；手工构造上下文的测试可以不填，走行级判定（ensure_person_visible）
    visible_employee_numbers: frozenset[str] | None = None
    # 授权「指定人员」的工号全集（空 = 没有）：指定 = 这位管理员能管理这几个人，不分部门的
    # 取人里恒可见——部门条件和品种规则都要让路。各处用 named_person_condition / is_named_person 放行，别各写一套
    named_employee_numbers: frozenset[str] = frozenset()
    # 同一批指定人员按授权部门归档（授权部门 → 工号集）：按部门取人时，他们算这条授权部门的
    # 成员（部门页签、按部门导出、部门的培训材料都带上），口径见 named_people_of
    named_by_department: Mapping[str, frozenset[str]] = field(default_factory=dict)

    @property
    def is_unrestricted(self) -> bool:
        return self.data_scope == "all"

    def is_named_person(self, employee_number: str | None) -> bool:
        """这个工号是不是授权里「指定人员」的人（指定的意思是恒可见，各道按人的校验都放行）。"""
        return bool(employee_number) and employee_number in self.named_employee_numbers

    def named_person_condition(
        self, number_column: InstrumentedAttribute[str] | ColumnElement[str],
    ) -> ColumnElement[bool] | None:
        """「在指定人员里」的 SQL 条件；没有指定人员时返回 None（调用方不必再 OR）。

        用法：把它 OR 到自己的部门条件上——(部门命中 ∧ 品种规则) ∨ 指定人员。
        """
        if not self.named_employee_numbers:
            return None
        return number_column.in_(self.named_employee_numbers)

    def named_people_of(self, department: str | None) -> frozenset[str]:
        """这条授权部门里「指定人员」的工号集。

        指定的人是兼任人员：体现部门在别处，但这边的培训管理员要能在自己部门的名册、
        材料里带上他（2026-12-16 用户口径）。全量范围的人没有授权，按部门取人只认体现部门。
        """
        if self.is_unrestricted or not department:
            return frozenset()
        return self.named_by_department.get(department, frozenset())

    def department_member_condition(
        self,
        department: str,
        *,
        department_column: InstrumentedAttribute[str] | ColumnElement[str],
        number_column: InstrumentedAttribute[str] | ColumnElement[str],
    ) -> ColumnElement[bool]:
        """「这个部门的名单成员」的 SQL 条件（ORM / Core 查询用）。

        体现部门是它的人 ∪ 这条授权（这个部门）里指定的人员；没有指定人员时就是普通的
        部门相等条件。凡是「取某个部门的人」的查询都用它，别再手写 部门 == X。
        """
        cond: ColumnElement[bool] = department_column == department
        named = self.named_people_of(department)
        return cond if not named else or_(cond, number_column.in_(named))

    def department_member_sql(
        self, department: str, *, alias: str = "", param: str = "dept",
    ) -> tuple[str, dict[str, Any]]:
        """同 department_member_condition，给 text() 手写查询用：返回 (SQL 片段, 绑定参数)。

        片段形如 `p.department = :dept` 或 `(p.department = :dept OR p.employee_number = ANY(:dept_named))`，
        自带括号，调用方用 AND 接在 WHERE 后；参数字典原并进 execute 的参数里。
        alias 是表别名（如 "p"），param 是部门参数名（一条查询里有两个部门参数时错开）。
        """
        prefix = f"{alias}." if alias else ""
        named = self.named_people_of(department)
        sql = f"{prefix}department = :{param}"
        params: dict[str, Any] = {param: department}
        if named:
            sql = f"({sql} OR {prefix}employee_number = ANY(:{param}_named))"
            params[f"{param}_named"] = sorted(named)
        return sql, params

    @property
    def scoped_department(self) -> str | None:
        """需要按部门过滤时返回部门名，否则 None。
        多部门时返回第一个部门（向后兼容），仍建议新代码使用 scoped_departments。"""
        if self.data_scope in ("department", "department_and_children"):
            if self.scoped_departments:
                return next(iter(self.scoped_departments))
            return self.department
        return None

    def ensure_can_access_employee(self, employee: "Employee") -> None:
        """校验单条员工记录是否在数据范围内，越界抛 403。

        授权里「指定人员」的人恒在范围内（他们的档案部门可以在授权部门之外）。
        """
        if self.is_unrestricted or self.is_named_person(employee.employee_number):
            return
        if self.data_scope == "self_only":
            if employee.employee_number != self.employee_number:
                raise ForbiddenException("数据范围限制：仅可访问本人记录")
        elif self.scoped_departments:
            if employee.department not in self.scoped_departments:
                raise ForbiddenException("数据范围限制：仅可访问授权部门员工")
        elif employee.department != self.department:
            raise ForbiddenException("数据范围限制：仅可访问本部门员工")

    def ensure_can_access_department(self, department: str | None) -> None:
        """校验单条按部门归属的记录是否在数据范围内（入职台账等无员工行的表），越界抛 403。"""
        if self.is_unrestricted:
            return
        if self.data_scope == "self_only":
            raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
        dept = department or ""
        if self.scoped_departments:
            if dept not in self.scoped_departments:
                raise ForbiddenException(f"数据范围限制：仅可操作授权部门记录（{dept}）")
        elif dept != self.department:
            raise ForbiddenException("数据范围限制：仅可操作本部门记录")

    def apply_list_scope(
        self,
        stmt: Select[Any],
        employee: "type[Employee] | type[TrainingRosterProfile]",
    ) -> Select[Any]:
        """对关联了员工表的列表查询施加数据范围过滤。

        - all：原样返回（调用方可继续使用前端传入的 department 筛选参数）
        - self_only：按工号过滤到本人
        - department / department_and_children：按体现部门过滤（支持多部门）；
          培训名单等带「实际部门」列的表按 体现部门 OR 实际部门 放行——与
          _ensure_ledger_employee_in_scope 等写入口径一致，否则受限用户刚
          写入的台账行在自己的列表里永远不可见
        - 授权带品种限定时，人员列表再按可见工号集收窄（名单行直接按工号；限定的部门里
          只见匹配品种的人。员工档案对「不在名单上的人」按档案部门判——不受限的范围
          部门里照常可见）
        - 授权带「指定人员」时，这些人不管部门直接放行（OR 在部门条件上）
        """
        if self.is_unrestricted:
            return stmt
        if self.data_scope == "self_only":
            return stmt.where(employee.employee_number == self.employee_number)
        actual = getattr(employee, "actual_department", None)
        if self.scoped_departments:
            if actual is not None:
                scope_cond: ColumnElement[bool] = or_(
                    employee.department.in_(self.scoped_departments),
                    actual.in_(self.scoped_departments),
                )
            else:
                scope_cond = employee.department.in_(self.scoped_departments)
        elif actual is not None:
            scope_cond = or_(
                employee.department == self.department,
                actual == self.department,
            )
        else:
            scope_cond = employee.department == self.department
        named_cond = self.named_person_condition(employee.employee_number)
        if named_cond is not None:
            scope_cond = or_(scope_cond, named_cond)
        stmt = stmt.where(scope_cond)
        if self.visible_employee_numbers is not None:
            from app.modules.hr.employee_sync.variety_scope import (
                number_visible_condition,
                roster_visible_condition,
            )
            from app.modules.hr.models import TrainingRosterProfile as _RosterProfile

            if employee is _RosterProfile:
                stmt = stmt.where(roster_visible_condition(self.visible_employee_numbers))
            else:
                stmt = stmt.where(number_visible_condition(
                    employee.employee_number, self.visible_employee_numbers,
                    department_column=employee.department,
                    restricted_departments=frozenset(self.scoped_varieties),
                ))
        return stmt

    async def ensure_person_visible(
        self, session: AsyncSession, employee_number: str | None,
    ) -> None:
        """品种限定下的单人可见性校验，越界抛 403。

        在名单上按行可见规则判定（与列表查询的可见集同一规则，见 variety_scope.row_visible）；
        名单上没有这个工号的人按档案部门判——落在不受品种限定的范围部门里才可见；
        没填工号的人无从判定，放行。授权里「指定人员」的人不受品种限定，恒可见。
        """
        if (
            self.is_unrestricted
            or not self.scoped_varieties
            or self.is_named_person(employee_number)
        ):
            return
        from app.modules.hr.employee_sync.variety_scope import person_visible

        if not await person_visible(
            session, employee_number, self.scoped_departments, self.scoped_varieties,
        ):
            raise ForbiddenException("数据范围限制：仅可访问授权品种关联的人员")

    def ensure_dept_writable(self, departments: Sequence[str | None]) -> None:
        """校验写入的部门是否在数据范围内，越界抛 403。

        - all：放行
        - department / department_and_children：部门必须都在 scoped_departments 内
        - self_only：无部门数据可写，直接拒绝
        """
        if self.is_unrestricted:
            return
        scoped = self.scoped_departments
        if not scoped:
            raise ForbiddenException("数据范围限制：仅可操作本人相关数据")
        for d in departments:
            # 空部门不放行：falsy 跳过会让 department=NULL/'' 的记录对受限用户
            # 完全绕过写守卫（SOP 条目删除、岗位需求创建等路径）
            if not d:
                raise ForbiddenException("数据范围限制：记录未归属部门，无法操作")
            if d not in scoped:
                raise ForbiddenException(f"数据范围限制：您无权操作部门 '{d}' 的数据")

    def resolve_export_department(self, requested: str | None) -> str | None:
        """文档导出时按数据范围收敛部门参数。"""
        if self.is_unrestricted:
            return requested
        if not self.scoped_departments:
            raise ForbiddenException("数据范围限制：无法确定您的部门，请联系管理员")
        if requested and requested not in self.scoped_departments:
            raise ForbiddenException(f"数据范围限制：您无权访问部门 '{requested}'")
        return requested or (next(iter(self.scoped_departments)) if len(self.scoped_departments) == 1 else None)


async def check_sensitive_permission(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> bool:
    """检查当前用户是否有敏感信息查看权限"""
    from app.core.config import get_settings as _gs
    from app.platform.identity.deps import get_current_user
    from app.platform.permission.deps import get_user_permissions
    user = await get_current_user(request, db=db, settings=_gs())
    if user is None:
        return False
    perms = await get_user_permissions(str(user.id), db)
    return "hr:profile:sensitive" in perms


async def has_any_permission(db: AsyncSession, user: User, *codes: str) -> bool:
    """不抛 403 的权限判断：服务层里「有这个权限才顺带做某件事」的分支用。

    口径同 require_permission——持有任一权限码即为真；执行页的接口靠它做门禁时，
    服务层的自动联动（如保存年度计划后同步执行批次）用这个判断决定做不做，两边不会走偏。
    """
    from app.platform.permission.deps import get_user_permissions

    perms = await get_user_permissions(str(user.id), db)
    return bool(set(codes) & perms)


def require_hr_access(*codes: str) -> Callable[..., Coroutine[Any, Any, HrAccessContext]]:
    """组合依赖工厂：权限检查 + 数据范围解析。

    用法:
        ctx: HrAccessContext = Depends(require_hr_access("hr:profile:read"))

    从权限码解析 resource（如 "hr:profile:read" → "profile"），传给数据范围计算，
    确保只有拥有该 resource 权限的角色参与范围合并。元组（任一满足）横跨资源时
    按用户实际持有的资源分别解析再取最宽（员工标签的写 = 档案 或 培训）。
    """
    perm_dep = require_permission(*codes)
    _resources = tuple(
        dict.fromkeys(c.split(":")[1] for c in codes if c and ":" in c)
    )

    async def _dependency(
        request: Request,
        user: User = Depends(perm_dep),
        db: AsyncSession = Depends(get_db),
    ) -> HrAccessContext:
        scope = await _effective_data_scope(db, user.id, _resources)
        # 写接口不做 fail-closed：部门解析不出时交给 ensure_dept_writable 拒绝
        department = (
            await _resolve_own_department(db, user) if scope != "all" else None
        )
        scoped_departments, scoped_varieties, named_by_department = (
            await _resolve_scoped_departments(
                db, user, department, grant_scope_for_path(request.url.path),
            )
            if scope in ("department", "department_and_children")
            else (frozenset(), {}, {})
        )
        named_numbers = _all_named_people(named_by_department)
        visible_numbers = await _resolve_visible_numbers(
            db, scoped_departments, scoped_varieties, named_numbers,
        )

        return HrAccessContext(
            user=user,
            data_scope=scope,
            department=department,
            employee_number=user.employee_no,
            scoped_departments=scoped_departments,
            scoped_varieties=scoped_varieties,
            visible_employee_numbers=visible_numbers,
            named_employee_numbers=named_numbers,
            named_by_department=named_by_department,
        )

    return _dependency


def _resources_for_path(path: str, method: str) -> tuple[str, ...]:
    """按路径+方法在 _HR_PATH_PERMISSIONS 中取匹配规则的 resource 段集合。

    与 _HR_PATH_PERMISSIONS 一样子串匹配、首条命中即止。「任一满足」的权限元组
    可能横跨资源（员工标签的写 = 档案 或 培训），数据范围要按用户实际持有的资源
    分别解析再取最宽，所以返回集合而不是单个 resource；规则显式给 {"resource": ...}
    时以它为准。没登记的路径返回空元组（调用方按 resource=None 全角色合并，原口径）。
    """
    for pattern, val in _HR_PATH_PERMISSIONS:
        if re.search(pattern, path):
            if isinstance(val, dict):
                code = val.get(method) or val.get("*")
                codes: list[str] = []
                if isinstance(code, (tuple, list)):
                    codes = list(code)
                elif isinstance(code, str) and ":" in code:
                    codes = [code]
                resources = [c.split(":")[1] for c in codes if c and ":" in c]
                explicit = val.get("resource")
                if explicit:
                    resources.append(str(explicit))
            elif isinstance(val, (tuple, list)):
                resources = [c.split(":")[1] for c in val if c and ":" in c]
            elif isinstance(val, str) and ":" in val:
                resources = [val.split(":")[1]]
            else:
                resources = []
            ordered: list[str] = []
            for r in resources:
                if r not in ordered:
                    ordered.append(r)
            return tuple(ordered)
    return ()


async def _effective_data_scope(
    db: AsyncSession, user_id: uuid.UUID, resources: tuple[str, ...],
) -> str:
    """数据范围按资源集合解析：逐资源取各自最宽，再合并取总最宽。

    权限门禁按「元组任一满足」放行，数据范围就得跟用户实际持有的资源走——
    只按第一个码的资源算，凭培训权限过门禁的培训管理员会被解析成「仅本人」
    （培训角色没有档案权限），打标签这类操作全被 403（2026-12-10）。
    """
    if not resources:
        return await _perm_repo.get_effective_data_scope(db, user_id, "hr")
    scopes = [
        await _perm_repo.get_effective_data_scope(db, user_id, "hr", resource=resource)
        for resource in resources
    ]
    return widest_data_scope(scopes)


async def get_hr_scope(
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HrAccessContext:
    """列表/导出接口的数据范围依赖（权限码校验由 router 级 require_hr_basic 把守，此处不重复）。

    fail-closed 语义：
    - 未登录 → 403（HR 所有端点都在 require_hr_basic 门禁之后，匿名访问本身就是异常）
    - department / department_and_children 但部门无法解析（员工档案无此工号且飞书部门为空）→ 403
    - self_only → 不解 department，由 apply_list_scope / ensure_can_access_employee 按工号过滤
    """
    from app.platform.identity.deps import get_current_user
    user = await get_current_user(request, db=db, settings=settings)
    if user is None:
        raise ForbiddenException("请先登录")
    resources = _resources_for_path(request.url.path, request.method)
    scope = await _effective_data_scope(db, user.id, resources)
    # DEBUG 级：每个 HR 请求都会走到这里，INFO 会刷屏且把用户名写进日志
    _logger.debug(
        "get_hr_scope: user=%s path=%s method=%s resources=%s scope=%s",
        user.name, request.url.path, request.method, resources, scope,
    )
    department: str | None = None
    scoped_departments: frozenset[str] = frozenset()
    scoped_varieties: dict[str, frozenset[str]] = {}
    named_by_department: dict[str, frozenset[str]] = {}
    if scope in ("department", "department_and_children"):
        department = await _resolve_own_department(db, user)
        # 列表/导出口径 fail-closed：部门无法解析时 403，而不是放开成全公司数据
        if not department:
            raise ForbiddenException("数据范围限制：无法确定您的部门，请联系管理员")
        scoped_departments, scoped_varieties, named_by_department = await _resolve_scoped_departments(
            db, user, department, grant_scope_for_path(request.url.path),
        )
    named_numbers = _all_named_people(named_by_department)
    visible_numbers = await _resolve_visible_numbers(
        db, scoped_departments, scoped_varieties, named_numbers,
    )

    return HrAccessContext(
        user=user,
        data_scope=scope,
        department=department,
        employee_number=user.employee_no,
        scoped_departments=scoped_departments,
        scoped_varieties=scoped_varieties,
        visible_employee_numbers=visible_numbers,
        named_employee_numbers=named_numbers,
        named_by_department=named_by_department,
    )


# ── 路径 → 权限码映射（用于自动权限校验） ──
# 规则：key 是正则，匹配 URL 路径；value 形态：
#   权限码字符串 / method→权限码字典（值可为多授权码元组，任一命中即可）/
#   多授权码元组 / None（不设权限码，仅参与 resource 推导）
_HrPermRule = str | dict[str, str | tuple[str, ...]] | tuple[str, ...]

# 厂级培训的权限口径（元组 = 任一满足）：查看 / 生成材料 / 其余操作分别跟培训查看 / 培训文档 / 培训管理，
# 单独的厂级培训权限对全部接口照常有效。路由内的 require_hr_access 与这里保持一致。
_FACTORY_TRAINING_READ = ("hr:training:read", "hr:training:factory")
_FACTORY_TRAINING_DOCUMENT = ("hr:training:document", "hr:training:factory")
_FACTORY_TRAINING_MANAGE = ("hr:training:manage", "hr:training:factory")
_HR_PATH_PERMISSIONS: list[tuple[str, _HrPermRule | None]] = [
    # 员工档案
    (r"/employee-info-collections", {"GET": "hr:profile:read", "POST": "hr:profile:update"}),
    (r"/employee-info-collections/.*", "hr:profile:update"),
    # 劳动合同档案：查看 / 管理（录入、编辑、删除、扫描件归档、批量导入）
    # 路径是子串匹配、首条命中即止：列表条目加 $ 锚定，带子路径的才轮到下一条
    # （否则 /labor-contracts/{id} 也会先命中列表条目，PUT/DELETE 的权限码永远取不到）
    (r"/labor-contracts$", {"GET": "hr:contract:read", "POST": "hr:contract:manage"}),
    (r"/labor-contracts/.*", {"GET": "hr:contract:read", "POST": "hr:contract:manage",
                              "PUT": "hr:contract:manage", "DELETE": "hr:contract:manage"}),
    # 补开离职证明在 /departure-records/{id}/certificate… 下，权限沿用下面 /departure-records
    # 的登记（GET = 查看、POST = 管理），不单独登记
    # 员工证件资料库（具体子路径在通用条目之前）
    (r"/certificates/access-logs", "hr:certificate:audit"),
    (r"/certificates/requirements", {"GET": "hr:certificate:read",
                                     "POST": "hr:certificate:manage",
                                     "DELETE": "hr:certificate:manage"}),
    (r"/certificates/batch-import/employee-options", "hr:certificate:read"),
    (r"/certificates/batch-import", "hr:certificate:manage"),
    (r"/certificates/.*/file", "hr:certificate:read"),
    (r"/certificates", {"GET": "hr:certificate:read", "POST": "hr:certificate:manage",
                        "PUT": "hr:certificate:manage", "DELETE": "hr:certificate:manage"}),
    # 员工证件视图/上传（挂在员工档案路径下，须在通用 /employees 之前）
    (r"/employees/.*/certificates", {"GET": "hr:certificate:read", "POST": "hr:certificate:manage"}),
    # 推送「请发起转正申请」通知：档案编辑权限即可。子串匹配、首条命中即止，
    # 必须排在通用 /employees 之前——否则 POST 被当成「新增员工」要求 hr:profile:create
    (r"/employees/.*/notify-probation-start", "hr:profile:update"),
    # 转正资料（员工档案页签）：查看随档案读权限，上传 / 删除随档案编辑权限；
    # 与上一条同理，必须排在通用 /employees 之前
    (r"/employees/.*/regularization-files", {"GET": "hr:profile:read", "POST": "hr:profile:update",
                                              "DELETE": "hr:profile:update"}),
    (r"/employees/export", "hr:profile:export"),
    (r"/employees/by-number", "hr:profile:read"),
    (r"/employees/.*/onboarding-training-record", "hr:training:document"),
    (r"/employees/.*/prejob-training-plan", "hr:training:document"),
    (r"/employees/.*/training-registration", "hr:profile:export"),
    # 待培训人员属培训域：不设权限码（任意 hr: 权限可过门禁，纯培训管理员可用），
    # 但数据范围按 training resource 计算（None 会让全模块角色最宽范围合并 → 越权看全公司）
    (r"/employees/training-candidates", {"resource": "training"}),
    (r"/employees/.*/training-record", "hr:training:document"),
    (r"/employees/.*/work-permit", "hr:training:document"),
    (r"/employees", {"GET": "hr:profile:read", "POST": "hr:profile:create",
                     "PUT": "hr:profile:update", "DELETE": "hr:profile:delete"}),
    # 花名册（2026-12-08 资料下载挪入培训管理，权限随培训域：数据源是培训人员名单，
    # 与名单页同权限；数据范围按 training 资源计算，部门受限的培训角色只导出授权部门）。
    # 结尾锚定 $：避免子串匹配遮住 /factory-training/batches/{id}/roster/*（其门禁在 handler 内校验培训管理权限）
    (r"/roster$", "hr:training:read"),
    # 培训导出模板管理（用户自维护 docx 模板）
    (r"/training-export-templates.*", "hr:training:template"),
    # 培训品种字典（名单「品种/兼任品种」与授权「品种限定」的选项维护入口）
    (r"/training-variet", {
        "GET": ("hr:training:read", "hr:training:variety:manage"),
        "POST": ("hr:training:manage", "hr:training:variety:manage"),
        "PUT": ("hr:training:manage", "hr:training:variety:manage"),
        "DELETE": ("hr:training:manage", "hr:training:variety:manage"),
    }),
    # 厂级培训两级管理（批次/一级名单/二级转训）。2026-12-09 起与 SOP 培训同一套口径：
    # 查看 = 培训查看、生成材料 = 培训文档、其余操作 = 培训管理；单独的厂级培训权限对全部接口照常有效
    # （_FACTORY_TRAINING_* 均为任一满足）。此前所有接口只认 hr:training:factory，而这个权限码
    # 默认只有超管有，其他人打开厂级培训页面直接 403。
    # 子串匹配、首条命中即止：只读的和生成材料的条目要排在通配条目之前
    # （元组 = 任一权限满足即可）
    (r"/factory-training/suggest-level1-departments", _FACTORY_TRAINING_READ),
    (r"/factory-training/level1-roster", _FACTORY_TRAINING_READ),
    (r"/factory-training/batches/.*/coverage", _FACTORY_TRAINING_READ),
    (r"/factory-training/plans/.*/cascade-notify-preview", _FACTORY_TRAINING_READ),
    (r"/factory-training/.*materials", _FACTORY_TRAINING_DOCUMENT),
    (r"/factory-training.*", {"GET": _FACTORY_TRAINING_READ, "POST": _FACTORY_TRAINING_MANAGE,
                              "PUT": _FACTORY_TRAINING_MANAGE, "DELETE": _FACTORY_TRAINING_MANAGE}),
    # 组织架构。必须锚定到 /hr/departments：规则是子串匹配、首条命中即止，
    # 不锚定的话其它模块里以 /departments 结尾的接口（名单 / SOP 目录 / 培训台账 / 岗位培训内容的
    # 部门下拉、职称部门）都会被它截走，被要求组织架构读权限——纯培训角色没有，下拉接口 403、
    # 页面显示「暂无数据」（2026-12-09 线上）。锚定后这些接口各自命中本模块的规则。
    (r"/hr/departments/", {"GET": "hr:org:read", "POST": "hr:org:manage",
                           "PUT": "hr:org:manage", "DELETE": "hr:org:manage"}),
    (r"/hr/departments$", {"GET": "hr:org:read", "POST": "hr:org:manage",
                           "PUT": "hr:org:manage", "DELETE": "hr:org:manage"}),
    # 班组（组织架构）& 职位 & 内训师 & SOP/岗位培训（培训内容）
    (r"/positions", {"GET": "hr:position:read", "POST": "hr:position:manage",
                     "PUT": "hr:position:manage", "DELETE": "hr:position:manage"}),
    (r"/position-trainings", {"GET": "hr:training:read", "POST": "hr:training:manage",
                              "PUT": "hr:training:manage", "DELETE": "hr:training:manage"}),
    (r"/trainers", {"GET": "hr:trainer:read", "POST": "hr:trainer:manage",
                    "PUT": "hr:trainer:manage", "DELETE": "hr:trainer:manage"}),
    # 绩效考核
    (r"/performance-categories", {"GET": "hr:performance:read",
                                  "POST": "hr:performance:manage",
                                  "PUT": "hr:performance:manage",
                                  "DELETE": "hr:performance:manage"}),
    # 评分保存不设路由级权限码：负责人由 handler 内按项目负责人校验，
    # 评分人只需任意 hr: 权限即可（否则非管理员的负责人无法评分）
    (r"/performance-evaluations/.*/category-scores", None),
    # 自评/领导评分提交同理：由 handler 内按部门负责人/分管领导校验
    (r"/performance-evaluations/.*/submit-self", None),
    (r"/performance-evaluations/.*/submit-leader", None),
    (r"/performance-reports", {"GET": "hr:performance:read"}),
    (r"/performance-evaluations", {"GET": "hr:performance:read",
                                   "POST": "hr:performance:manage",
                                   "PUT": "hr:performance:manage",
                                   "DELETE": "hr:performance:manage"}),
    # 员工标签 / 员工自定义分类（写操作：档案管理 或 培训管理 任一即可，
    # 分类是培训流程（二级表联动）的载体，培训管理员应有管理权限）
    (r"/employee-tags", {"GET": "hr:profile:read",
                         "POST": ("hr:profile:update", "hr:training:manage"),
                         "DELETE": ("hr:profile:update", "hr:training:manage")}),
    # 分类清单的读也放开给培训查看：清单挂在培训人员名单页上（胶囊配色 / 可勾选项 / 分类人员），
    # 与上面的写操作同一口径——以前写得进去却读不出来，只能靠勾档案读权限绕。清单按创建人隔离，
    # 数据范围在这里用不上
    (r"/employee-classifications", {"GET": ("hr:profile:read", "hr:training:read"),
                                    "POST": ("hr:profile:update", "hr:training:manage"),
                                    "PUT": ("hr:profile:update", "hr:training:manage"),
                                    "DELETE": ("hr:profile:update", "hr:training:manage")}),
    # SOP 目录（重制）。子串匹配首条命中即止，具体路径必须排在通用规则前面。
    # 2026-12-29 口径：文件侧三块（文件板块、上传导入、过时文件库）只认独立的 SOP 文件管理员
    # 权限——培训管理员从此不能改文件板块（连本部门也不能，权限整体收回），专职人员用
    # 「SOP文件管理员」角色（只勾 hr:training:sop_catalog:manage）上传更新目录；
    # 岗位目录仍归培训管理员（培训管理 或 独立的岗位目录权限，只管自己部门，
    # 2026-12-22 用户口径：岗位目录权限 = 岗位的新建/删除/挂载板块，不含板块编辑）。
    # 读放两个码：只有 SOP 文件权限的角色不勾培训查看也能打开页面；SOP 主数据（documents）没有删除接口
    (r"/sop-catalog/directory", {
        "GET": ("hr:training:read", "hr:training:sop_catalog:manage"),
        "POST": ("hr:training:manage", "hr:training:position:manage"),
        "PUT": ("hr:training:manage", "hr:training:position:manage"),
        "DELETE": ("hr:training:manage", "hr:training:position:manage"),
    }),
    (r"/sop-catalog/sections", {
        "GET": ("hr:training:read", "hr:training:sop_catalog:manage"),
        "POST": "hr:training:sop_catalog:manage",
        "PUT": "hr:training:sop_catalog:manage",
        "DELETE": "hr:training:sop_catalog:manage",
    }),
    (r"/sop-catalog/import", {"GET": ("hr:training:read", "hr:training:sop_catalog:manage"),
                              "POST": "hr:training:sop_catalog:manage"}),
    (r"/sop-catalog/obsolete", {"GET": ("hr:training:read", "hr:training:sop_catalog:manage"),
                               "POST": "hr:training:sop_catalog:manage"}),
    (r"/sop-catalog", {"GET": ("hr:training:read", "hr:training:sop_catalog:manage"),
                       "POST": "hr:training:sop_catalog:manage",
                       "PUT": "hr:training:sop_catalog:manage",
                       "DELETE": "hr:training:sop_catalog:manage"}),
    # SOP培训文件登记表（查看/编辑对所有人开放）
    # SOP培训二级表（查看开放；编辑需培训管理权限；生成材料需培训文档权限）
    # 写台账 / 评估表统计基数预览两个 POST 子路径先于通用规则命中：
    # 通用规则里的 POST 原是整条新增接口的，接口删除后不再保留，避免这两个写操作
    # 落到「任意 hr: 权限」兜底上
    (r"/sop-training-entries/batch-materials", {"POST": "hr:training:document"}),
    (r"/sop-training-entries/materials-preview", {"POST": "hr:training:manage"}),
    (r"/sop-training-entries/.*/write-ledger", {"POST": "hr:training:manage"}),
    (r"/sop-training-entries/.*/questions", {"PUT": "hr:training:manage"}),
    (r"/sop-training-records/.*/questions", {"PUT": "hr:training:manage"}),
    (r"/sop-training-records/.*/materials", {"POST": "hr:training:document"}),
    (r"/sop-training-records/.*/write-ledgers", {"POST": "hr:training:manage"}),
    # GET 不设权限码，但数据范围必须按 training resource 计算：
    # 否则会合并用户其他资源角色的最宽范围，越权看全公司
    (r"/sop-training-entries", {"PUT": "hr:training:manage", "DELETE": "hr:training:manage",
                                 "resource": "training"}),
    (r"/employee-sync/training-roster", {"resource": "training"}),
    (r"/dept-training-personnel", {"GET": "hr:training:read", "POST": "hr:training:manage",
                                    "PUT": "hr:training:manage", "DELETE": "hr:training:manage"}),
    # 入职管理
    (r"/onboarding-applications/.*/approve", "hr:onboarding:approve"),
    (r"/onboarding-applications", {"GET": "hr:onboarding:read", "POST": "hr:onboarding:manage",
                                   "PUT": "hr:onboarding:manage", "DELETE": "hr:onboarding:manage"}),
    (r"/offboarding-applications/.*/approve", "hr:onboarding:approve"),
    (r"/offboarding-applications", {"GET": "hr:onboarding:read", "POST": "hr:onboarding:manage",
                                    "PUT": "hr:onboarding:manage", "DELETE": "hr:onboarding:manage"}),
    (r"/onboarding-records", {"GET": "hr:onboarding:read", "POST": "hr:onboarding:manage",
                              "PUT": "hr:onboarding:manage", "DELETE": "hr:onboarding:manage"}),
    # 离职管理
    (r"/departure-records", {"GET": "hr:departure:read", "POST": "hr:departure:manage",
                             "PUT": "hr:departure:manage", "DELETE": "hr:departure:manage"}),
    # 离职台账增强：筛选查询 / 勾选导出 / 保存视图走读权限，导出记录仅管理权限可见。
    # 同样是子串匹配、首个命中即止，越具体的路径越靠前
    # （/export 会命中 /export-logs，/saved-views 会命中 /saved-views/<id>）
    (r"/departure-ledger/export-logs", "hr:departure:manage"),
    (r"/departure-ledger/export", {"POST": "hr:departure:read"}),
    (r"/departure-ledger/saved-views/", {"GET": "hr:departure:read", "POST": "hr:departure:read",
                                         "PUT": "hr:departure:read", "DELETE": "hr:departure:read"}),
    (r"/departure-ledger/saved-views", {"GET": "hr:departure:read", "POST": "hr:departure:read"}),
    (r"/departure-ledger", "hr:departure:read"),
    # 离职合同台账（劳动合同管理 P3；handler 内另限全量数据范围，部门范围不可见离职人员合同）
    (r"/departure-contracts", {"GET": "hr:departure:read"}),
    (r"/offboarding-records", {"GET": "hr:departure:read", "POST": "hr:departure:manage",
                               "PUT": "hr:departure:manage", "DELETE": "hr:departure:manage"}),
    # 培训台账
    (r"/training-ledgers/admin/stats", "hr:training:read"),
    (r"/training-ledgers/admin/departments", "hr:training:read"),
    (r"/training-ledgers/admin/subjects", "hr:training:read"),
    (r"/training-ledgers/admin", "hr:training:read"),
    (r"/training-ledgers/batch-scores", "hr:training:manage"),
    (r"/training-ledgers/batch-delete", "hr:training:manage"),
    (r"/training-ledgers/export", "hr:training:read"),
    # 年度培训总结一键生成（部门×品种 docx 打包）：文档生成导出，同效果评估表导出权限
    (r"/training-annual-summary/export", "hr:training:export"),
    # 个人培训台账页的表头：与导出同一份数据，同一读权限
    (r"/training-ledgers/person", "hr:training:read"),
    (r"/training-ledgers/pages", {"GET": "hr:training:read", "POST": "hr:training:manage"}),
    (r"/training-ledgers", {"GET": "hr:training:read", "POST": "hr:training:manage",
                            "PUT": "hr:training:manage", "DELETE": "hr:training:manage"}),
    # 培训年度计划
    (r"/annual-training-plan", "hr:training:plan"),
    (r"/annual-plan-items", "hr:training:plan"),
    # 问答考核
    (r"/qa-assessments/.*/sync-ledger", "hr:training:manage"),
    (r"/qa-assessments/.*/export-", "hr:training:export"),
    (r"/qa-assessments/.*/random-scores", "hr:training:manage"),
    (r"/qa-assessments/.*/scores", "hr:training:manage"),
    (r"/qa-assessments", {"GET": "hr:training:assessment",
                           "POST": "hr:training:manage",
                           "PUT": "hr:training:manage",
                           "DELETE": "hr:training:manage"}),
    # 共享题库
    (r"/question-bank", {"GET": "hr:training:questionbank",
                          "POST": "hr:training:manage",
                          "DELETE": "hr:training:manage"}),
    # 笔试试卷
    (r"/exam-papers", "hr:training:exam"),
    (r"/exam", {"POST": "hr:training:exam"}),
    # 培训文档生成 & AI 出题
    (r"/training-sign-in-sheet", "hr:training:document"),
    (r"/training-notification/generate-assessment", "hr:training:manage"),
    (r"/training-notification/export-", "hr:training:export"),
    (r"/training-notification", "hr:training:document"),
    (r"/training-evaluations/export-admin", "hr:training:export"),
    (r"/training-evaluations", "hr:training:document"),
    (r"/training-evaluation", "hr:training:document"),
    (r"/training-assessment-scores/export", "hr:training:export"),
    # 邮件通知记录（offer / 离职证明发送日志）：查看走档案读权限；
    # 删除（行内 / 勾选批量）与数据管理同口径，需系统设置管理权限
    (r"/notification-logs", {"GET": "hr:profile:read", "DELETE": "hr:settings:manage",
                             "POST": "hr:settings:manage"}),
    # 培训登记表（资料下载，同上随培训域）
    (r"/training-registration", "hr:training:read"),
    # 员工异动
    (r"/transfers", "hr:profile:transfer"),
    # 人事看板
    (r"/dashboard/stats", "hr:profile:read"),
    # 编制数（部门定编）：在编按部门实时统计，与员工档案同读权限
    (r"/headcount/plans", "hr:profile:read"),
    # 招聘管理 — 注意：具体路径必须在通用路径之前（re.search 首匹配即 break）
    (r"/candidates/pending-review", "hr:recruitment:read"),
    (r"/candidates/.*/push-review", "hr:recruitment:manage"),
    (r"/candidates/.*/decide-review", "hr:recruitment:manage"),
    (r"/candidates/.*/onboard", "hr:recruitment:manage"),
    # 招聘统计/漏斗含全公司数据：数据分析是 HR 专属工具，收紧为管理权限
    # （用人部门仅见"待我审核"，列表类接口另按数据范围收敛）
    # 招聘岗位信息（岗位库上的岗位职责/任职要求）：招聘域权限，数据范围与岗位需求一致
    (r"/recruitment/position-infos", {"GET": "hr:recruitment:read", "PUT": "hr:recruitment:manage"}),
    (r"/recruitment/stats", "hr:recruitment:manage"),
    (r"/recruitment", {"GET": "hr:recruitment:read", "POST": "hr:recruitment:manage",
                       "PUT": "hr:recruitment:manage", "DELETE": "hr:recruitment:manage"}),
    (r"/candidates", {"GET": "hr:recruitment:read", "POST": "hr:recruitment:manage",
                      "PUT": "hr:recruitment:manage", "DELETE": "hr:recruitment:manage"}),
    (r"/interviews", {"GET": "hr:recruitment:read", "POST": "hr:recruitment:manage",
                      "PUT": "hr:recruitment:manage", "DELETE": "hr:recruitment:manage"}),
    (r"/job-requirements/.*/candidates/comparison", "hr:recruitment:read"),
    (r"/job-requirements", {"GET": "hr:recruitment:read", "POST": "hr:recruitment:manage",
                            "PUT": "hr:recruitment:manage", "DELETE": "hr:recruitment:manage"}),
    # 系统设置
    (r"/system-settings", {"GET": "hr:settings:manage", "PUT": "hr:settings:manage", "POST": "hr:settings:manage"}),
    (r"/user-department-access", {"GET": "hr:settings:manage", "POST": "hr:settings:manage",
                                   "PUT": "hr:settings:manage", "DELETE": "hr:settings:manage"}),
    (r"/data-management", {"GET": "hr:settings:manage", "POST": "hr:settings:manage"}),
    # 员工同步配置/触发（系统设置域）
    (r"/employee-sync/config", {"GET": "hr:settings:manage", "PUT": "hr:settings:manage"}),
    (r"/employee-sync/sync", "hr:settings:manage"),
    # 模块根信息端点：有意不设权限码（任意 hr: 权限即可）
    (r"/hr/$", None),
    # AI 简历筛选（招聘域）——HR 专属工具，读写均需管理权限
    (r"/resume-screening/candidate/", "hr:recruitment:manage"),
    (r"/resume-screening/.*/convert", "hr:recruitment:manage"),
    (r"/resume-screening", "hr:recruitment:manage"),
    # 流失分析 / 员工异动种类（档案域报表与字典）
    (r"/turnover-analysis", "hr:profile:read"),
    # 培训通知的品种筛选：读的是培训人员名单，培训查看即可——纯培训角色不必为了这一个接口
    # 去勾「查看员工档案」（勾了侧边栏就会亮出整个「人员管理」）。数据范围按首个权限码的资源算，
    # 这个接口本身不按部门收敛，范围用不上
    (r"/employee-varieties", {"GET": ("hr:profile:read", "hr:training:read")}),
    # 培训管理员查询（培训域辅助接口）
    (r"/training-admins", "hr:training:read"),
    # SOP 培训记录（培训域；具体子路径在通用条目之前）
    (r"/sop-training-records/years", "hr:training:read"),
    (r"/sop-training-records/dept-trainers", "hr:training:read"),
    (r"/sop-training-records/export", "hr:training:export"),
    (r"/sop-training-records/.*/submit", "hr:training:manage"),
    (r"/sop-training-records/.*/training-admins", "hr:training:read"),
    # 转训通知（2026-12-24，对照厂级 cascade-notify）：预览随查看、发送随管理；
    # 创建人门禁在 handler 内（_ensure_record_manageable）
    (r"/sop-training-records/.*/transfer-notify-preview", "hr:training:read"),
    (r"/sop-training-records/.*/transfer-notify", "hr:training:manage"),
    (r"/sop-training-records", {"GET": "hr:training:read", "POST": "hr:training:manage",
                                "PUT": "hr:training:manage", "DELETE": "hr:training:manage"}),
    # 工伤/纠纷台账
    (r"/incidents", {"GET": "hr:incident:read", "POST": "hr:incident:manage",
                     "PUT": "hr:incident:manage", "DELETE": "hr:incident:manage"}),
    # 台账 Excel 导入（四个台账共用一组带 {ledger} 的路由）：模板下载=任一台账读权限，
    # 预检/提交=任一台账写权限。此前未登记，只按「任意 hr 权限」放行（仅培训权限也能调离职台账导入）。
    # 路径里的台账类型静态映射区分不了，逐台账的精确校验需在 handler 内按 ledger 再判。
    (r"/ledger-import/.*/template",
     ("hr:onboarding:read", "hr:departure:read", "hr:training:read", "hr:incident:read")),
    (r"/ledger-import/",
     ("hr:onboarding:manage", "hr:departure:manage", "hr:training:manage", "hr:incident:manage")),
    # 人事提醒：测试发送（真实发飞书卡片），仅系统配置权限可用
    (r"/reminder-settings", "hr:settings:manage"),
    # 职称评审（具体子路径在通用条目之前）
    # 部门下拉（评审组配置用）：与处理器内的 hr:title:read 一致，不要求组织架构读权限
    (r"/title/departments", "hr:title:read"),
    (r"/title/activities/.*/bind-tables", "hr:title:manage"),
    (r"/title/activities/.*/open", "hr:title:manage"),
    (r"/title/activities/.*/review", "hr:title:manage"),
    (r"/title/activities/.*/close", "hr:title:manage"),
    (r"/title/activities/.*/reconcile", "hr:title:manage"),
    (r"/title/activities/.*/results", "hr:title:scores:read"),
    (r"/title/activities/.*/summary", "hr:title:read"),
    # results/export/roster-export 的 handler 均要求 scores:read（成绩保密口径）；
    # 映射与 handler 取交集，若此处仍写 read/manage，只有成绩查看权限的人会被门禁挡住
    (r"/title/activities/.*/export", "hr:title:scores:read"),
    (r"/title/activities/.*/roster-export", "hr:title:scores:read"),
    (r"/title/activities/.*/applications", "hr:title:read"),
    (r"/title/activities", {"GET": "hr:title:read", "POST": "hr:title:manage",
                            "PUT": "hr:title:manage", "DELETE": "hr:title:manage"}),
    (r"/title/committees", {"GET": "hr:title:read", "POST": "hr:title:manage",
                            "DELETE": "hr:title:manage"}),
    # 评审收尾 / 评委指定：管理动作
    (r"/title/applications/.*/finalize", "hr:title:manage"),
    (r"/title/applications/.*/default-judges", "hr:title:manage"),
    (r"/title/applications/.*/judges", "hr:title:manage"),
    (r"/title/applications/", "hr:title:read"),
    # 评委本人任务/投票：授权实质是"被指定为评委"（handler 内校验），
    # 门禁仅需 title:read，否则非管理员的评委无法履职
    (r"/title/my-judge-tasks", "hr:title:read"),
    (r"/title/judge-tasks/.*/vote", "hr:title:read"),
]


async def require_hr_basic(
    request: Request,
    user: User = Depends(require_user),
    db: AsyncSession = Depends(get_db),
) -> User:
    """HR 模块智能门禁：根据请求路径+方法自动匹配权限码并校验。

    挂在 router 级别，自动对所有 HR 端点生效。
    """
    from app.platform.permission.deps import get_user_permissions

    perms = await get_user_permissions(str(user.id), db)

    path = request.url.path
    method = request.method

    # 在映射表中查找匹配的权限码
    required_perm: str | tuple[str, ...] | None = None
    matched = False
    for pattern, val in _HR_PATH_PERMISSIONS:
        if re.search(pattern, path):
            if isinstance(val, dict):
                required_perm = val.get(method) or val.get("*")
            else:
                required_perm = val
            matched = True
            break

    if required_perm:
        allowed = (required_perm,) if isinstance(required_perm, str) else required_perm
        if not any(c in perms for c in allowed):
            raise ForbiddenException(f"缺少权限: {required_perm}")

    # 未登记映射的路径只要求任意 hr: 权限（fail-open 兜底）。
    # 打 WARNING 暴露漏登记：新端点必须补 _HR_PATH_PERMISSIONS（有路由覆盖测试把关）。
    if not matched:
        _logger.warning(
            "HR 路径未登记权限映射，仅按任意 hr: 权限放行: %s %s "
            "（请在 _HR_PATH_PERMISSIONS 补登记）", method, path,
        )

    if not any(p.startswith("hr:") for p in perms):
        raise ForbiddenException("无HR模块访问权限，请联系管理员分配角色")
    return user


async def _ensure_ledger_employee_in_scope(
    session: AsyncSession, hr_scope: HrAccessContext, employee_number: str,
) -> None:
    """按工号校验培训名单行的数据范围（self_only 按本人工号），越界抛 403。

    人员口径 = 培训人员名单（体现/实际部门任一在授权范围内即可）；
    授权带品种限定时再按行可见规则判定（与列表查询同一规则）；
    授权里「指定人员」的人恒放行。
    """
    if hr_scope.is_unrestricted or hr_scope.is_named_person(employee_number):
        return
    if hr_scope.data_scope == "self_only":
        if employee_number != hr_scope.employee_number:
            raise ForbiddenException("数据范围限制：仅可访问本人记录")
        return
    if not hr_scope.scoped_departments:
        raise ForbiddenException("数据范围限制：仅可访问本人相关数据")
    from sqlalchemy import text as _text
    row = (await session.execute(
        _text(
            "SELECT department, actual_department, variety, concurrent_variety "
            "FROM hr.training_roster_profiles "
            "WHERE employee_number = :no AND is_deleted = false LIMIT 1"
        ),
        {"no": employee_number},
    )).fetchone()
    if row is None:
        raise ForbiddenException("数据范围限制：无法确认该记录所属人员（不在培训名单中）")
    if not any(d and d in hr_scope.scoped_departments for d in (row[0], row[1])):
        raise ForbiddenException(f"数据范围限制：仅可操作授权部门记录（{row[0]}）")
    if hr_scope.scoped_varieties:
        from app.modules.hr.employee_sync.variety_scope import row_visible

        if not row_visible(
            department=row[0],
            actual_department=row[1],
            variety=row[2],
            concurrent_variety=row[3],
            scoped_departments=hr_scope.scoped_departments,
            restrictions=hr_scope.scoped_varieties,
        ):
            raise ForbiddenException("数据范围限制：仅可操作授权品种关联的人员")
