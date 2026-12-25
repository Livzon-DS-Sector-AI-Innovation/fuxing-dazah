"""部门数据权限（用户多部门访问授权）的「可管理内容」。

一条授权 = 某人 + 某部门 + 可管理内容。可管理内容为空 = 全部内容（存量授权都是这样），
非空 = 这个部门只在所列内容里生效。登录人自己的部门不受这里约束，始终全部生效。

培训人员名单是基础项：授权了部门，名单就能看能改。资料下载、培训台账、培训通知、厂级培训
这些页面选人都走名单接口，名单不恒生效的话「勾了培训台账却选不到人」。

- GRANT_SCOPES：可勾选的内容目录，前后端共用（前端下拉从授权列表接口的 meta 取）
- grant_scope_for_path：当前请求属于哪项功能
- grant_covers_scopes：一条授权在某项功能上是否生效
"""

import re
from dataclasses import dataclass

# 基础项：不在目录里、不能勾选，任何授权都生效
ROSTER_SCOPE = "training_roster"


@dataclass(frozen=True)
class GrantScope:
    """一项可管理内容：key 入库，label / description 给设置页展示。"""

    key: str
    label: str
    description: str


GRANT_SCOPES: tuple[GrantScope, ...] = (
    GrantScope("annual_plan", "年度培训计划", "部门级年度计划的上传、增删改、明细与导出"),
    GrantScope("factory_training", "厂级培训", "二级转训登记、批次里的部门记录"),
    GrantScope("training_ledger", "培训台账", "台账的查看、登记、查重、导入与导出"),
    GrantScope("sop_training", "SOP 培训", "SOP 培训登记表、二级表、生成材料"),
    GrantScope("sop_catalog", "SOP 目录·文件板块", "SOP 文件的上传与增删、板块维护、过时文件库"),
    GrantScope("sop_position", "岗位目录", "岗位的新建、删除与挂载板块"),
    GrantScope("training_document", "培训通知与培训文档", "个人培训记录、上岗证、岗前计划等文档生成"),
    GrantScope("assessment", "问答实操考核与试卷", "考核场次、成绩、导出与笔试试卷"),
    GrantScope("trainers", "内训师台账", "内训师的增删改查"),
    GrantScope("employee_profile", "员工档案", "员工档案、证件资料库、员工异动、转正通知与转正资料"),
)

_GRANT_SCOPE_KEYS = frozenset(s.key for s in GRANT_SCOPES)

# 请求路径 → 功能。与 deps._HR_PATH_PERMISSIONS 一样是子串匹配、首条命中即止，
# 具体路径必须排在泛化路径之前（挂在 /employees 下的个人培训文档排在 /employees 之前）。
# 没归类的路径（入职、离职、合同、招聘、职称、编制、绩效、系统设置……）返回 None：
# 选了内容的授权在这些功能上一律不生效，只有「全部内容」的授权照常生效。
_PATH_SCOPES: tuple[tuple[str, str], ...] = (
    # 培训人员名单（基础项）：名单页、部门培训人员表、待培训人员下拉、
    # 资料下载的花名册与个人培训登记表
    (r"/employee-sync/training-roster", ROSTER_SCOPE),
    (r"/dept-training-personnel", ROSTER_SCOPE),
    (r"/employees/training-candidates", ROSTER_SCOPE),
    (r"/roster$", ROSTER_SCOPE),
    (r"/training-registration", ROSTER_SCOPE),
    # 培训台账（含台账 Excel 导入；个人台账页的表头随台账；年度总结按台账切分、
    # 入口也在台账页，与台账同一项可管理内容）
    (r"/training-ledgers", "training_ledger"),
    (r"/training-annual-summary", "training_ledger"),
    (r"/ledger-import/training/", "training_ledger"),
    # 年度培训计划（部门级）
    (r"/annual-training-plan", "annual_plan"),
    (r"/annual-plan-items", "annual_plan"),
    (r"/factory-training", "factory_training"),
    (r"/sop-training-records", "sop_training"),
    (r"/sop-training-entries", "sop_training"),
    # 岗位目录与文件板块拆成两项可管理内容（2026-12-22 用户口径：赋权只需「编辑岗位」即可）
    (r"/sop-catalog/directory", "sop_position"),
    (r"/sop-catalog", "sop_catalog"),
    (r"/position-trainings", "sop_position"),
    # 培训通知与培训文档（个人文档挂在员工路径下）
    (r"/employees/.*/onboarding-training-record", "training_document"),
    (r"/employees/.*/training-record", "training_document"),
    (r"/employees/.*/work-permit", "training_document"),
    (r"/employees/.*/prejob-training-plan", "training_document"),
    (r"/training-notification", "training_document"),
    (r"/training-sign-in-sheet", "training_document"),
    (r"/training-evaluation", "training_document"),
    (r"/training-assessment-scores", "training_document"),
    # 问答实操考核与试卷
    (r"/qa-assessments", "assessment"),
    (r"/exam-papers", "assessment"),
    (r"/exam", "assessment"),
    (r"/question-bank", "assessment"),
    # 内训师台账
    (r"/trainers", "trainers"),
    # 员工档案（含证件资料库、员工异动、转正通知与转正资料、员工分类与标签、人事看板、通知记录）
    (r"/employees", "employee_profile"),
    (r"/employee-info-collections", "employee_profile"),
    (r"/employee-tags", "employee_profile"),
    (r"/employee-classifications", "employee_profile"),
    (r"/transfers", "employee_profile"),
    (r"/certificates", "employee_profile"),
    (r"/dashboard/stats", "employee_profile"),
    (r"/notification-logs", "employee_profile"),
    (r"/turnover-analysis", "employee_profile"),
)


def grant_scope_for_path(path: str) -> str | None:
    """当前请求属于哪项功能：培训人员名单返回 ROSTER_SCOPE，没归类的返回 None。"""
    for pattern, scope_key in _PATH_SCOPES:
        if re.search(pattern, path):
            return scope_key
    return None


def grant_covers_scopes(scopes: list[str] | None, scope_key: str | None) -> bool:
    """一条授权在某项功能上是否生效。

    - 没选内容（全部）：任何功能都生效
    - 选了内容：培训人员名单恒生效，其余只在勾选的功能上生效；没归类的功能不生效
    - 岗位目录（sop_position）在 2026-12-22 从「SOP 目录」拆出来：存量勾了 sop_catalog 的
      全量授权继续覆盖岗位目录，新授权可以只勾「岗位目录」
    """
    if not scopes:
        return True
    if scope_key == ROSTER_SCOPE:
        return True
    if scope_key is None:
        return False
    if scope_key == "sop_position" and "sop_catalog" in scopes:
        return True
    return scope_key in scopes


def normalize_scopes(values: list[str] | None) -> list[str] | None:
    """把接口传入的可管理内容收敛成入库形态：去重保序，空归一成 None（全部内容）。

    不在目录里的取值抛 ValueError，由接口层转成 400。
    """
    if not values:
        return None
    normalized: list[str] = []
    for value in values:
        if value not in _GRANT_SCOPE_KEYS:
            raise ValueError(f"未知的可管理内容: {value}")
        if value not in normalized:
            normalized.append(value)
    return normalized or None


def normalize_grant_varieties(values: list[str] | None) -> list[str] | None:
    """把接口传入的品种限定收敛成入库形态：去空白、去重保序，空归一成 None（不限定）。

    不校验取值是否在名单现有品种里——品种选项从名单数据长出来，与名单品种编辑同一口径
    （见 employee_sync/roster_varieties）。「——」= 没填品种的行（2026-12-21 用户口径）：
    允许作为限定值，仅在培训人员名单页的管理口径生效（见 variety_scope 的
    dash_matches_none），SOP/厂级/花名册等场景的品种取人规则不变。与 NO_VARIETY_MARK
    （variety_scope）同一写法，这里不 import 是为了保持本模块零模型依赖（deps 在模块
    加载期引入本文件）。
    """
    if not values:
        return None
    normalized: list[str] = []
    for value in values:
        item = value.strip()
        if not item or item in normalized:
            continue
        normalized.append(item)
    return normalized or None


def normalize_grant_employee_numbers(values: list[str] | None) -> list[str] | None:
    """把接口传入的指定人员收敛成入库形态：去空白、去重保序，空归一成 None（没有指定人员）。

    这里不查名单——本模块零模型依赖（deps 在模块加载期引入本文件）；工号是否在培训人员
    名单上由 service 校验（不在名单上的工号作为指定人员没有意义，静默收下会让人以为生效了）。
    """
    if not values:
        return None
    normalized: list[str] = []
    for value in values:
        item = value.strip()
        if not item or item in normalized:
            continue
        normalized.append(item)
    return normalized or None


def grant_scope_catalog() -> list[dict[str, str]]:
    """给设置页的目录（授权列表接口的 meta.grant_scopes）。"""
    return [
        {"key": s.key, "label": s.label, "description": s.description}
        for s in GRANT_SCOPES
    ]
