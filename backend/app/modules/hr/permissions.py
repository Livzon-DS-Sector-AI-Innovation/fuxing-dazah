"""人事模块权限声明。"""

from app.platform.permission.registry import PermissionDef

PERMISSIONS: list[PermissionDef] = [
    # ── 部门管理 ──
    PermissionDef("hr:department:read", "查看部门", "hr", "department", "read"),
    PermissionDef("hr:department:create", "新增部门", "hr", "department", "create"),
    PermissionDef("hr:department:update", "编辑部门", "hr", "department", "update"),
    PermissionDef("hr:department:delete", "删除部门", "hr", "department", "delete"),
    # ── 员工档案 ──
    PermissionDef("hr:profile:read", "查看员工档案", "hr", "profile", "read"),
    PermissionDef("hr:profile:create", "新增员工", "hr", "profile", "create"),
    PermissionDef("hr:profile:update", "编辑员工", "hr", "profile", "update"),
    PermissionDef("hr:profile:delete", "删除员工", "hr", "profile", "delete"),
    PermissionDef("hr:profile:export", "导出员工数据", "hr", "profile", "export"),
    PermissionDef("hr:profile:transfer", "管理员工异动", "hr", "profile", "transfer"),
    # ── 员工证件资料库 ──
    PermissionDef("hr:certificate:read", "查看员工证件资料库", "hr", "certificate", "read"),
    PermissionDef("hr:certificate:manage", "管理员工证件（上传/换证/应交配置）", "hr", "certificate", "manage"),
    PermissionDef("hr:certificate:audit", "查看证件调阅记录", "hr", "certificate", "audit"),
    # ── 招聘管理 ──
    PermissionDef("hr:recruitment:read", "查看招聘", "hr", "recruitment", "read"),
    PermissionDef("hr:recruitment:manage", "管理招聘", "hr", "recruitment", "manage"),
    # ── 入职管理 ──
    PermissionDef("hr:onboarding:read", "查看入职台账", "hr", "onboarding", "read"),
    PermissionDef("hr:onboarding:manage", "管理入职记录", "hr", "onboarding", "manage"),
    PermissionDef("hr:onboarding:approve", "审批入职申请", "hr", "onboarding", "approve"),
    # ── 离职台账 ──
    PermissionDef("hr:departure:read", "查看离职台账", "hr", "departure", "read"),
    PermissionDef("hr:departure:manage", "管理离职记录", "hr", "departure", "manage"),
    # ── 劳动合同 ──
    PermissionDef("hr:contract:read", "查看劳动合同档案", "hr", "contract", "read"),
    PermissionDef("hr:contract:manage", "管理劳动合同（录入/编辑/删除/扫描件归档/批量导入）", "hr", "contract", "manage"),
    # ── 培训管理 ──
    PermissionDef("hr:training:read", "查看培训", "hr", "training", "read"),
    PermissionDef("hr:training:manage", "管理培训（新增/编辑/删除）", "hr", "training", "manage"),
    PermissionDef("hr:training:export", "导出培训文档", "hr", "training", "export"),
    PermissionDef("hr:training:document", "生成培训文档", "hr", "training", "document"),
    PermissionDef("hr:training:assessment", "问答实操考核", "hr", "training", "assessment"),
    PermissionDef("hr:training:questionbank", "管理共享题库", "hr", "training", "questionbank"),
    PermissionDef("hr:training:exam", "管理笔试试卷", "hr", "training", "exam"),
    PermissionDef("hr:training:plan", "管理年度培训计划", "hr", "training", "plan"),
    PermissionDef("hr:training:template", "维护培训导出模板", "hr", "training", "template"),
    PermissionDef("hr:training:factory", "管理厂级培训（批次/一级名单/二级转训）", "hr", "training", "factory"),
    # 岗位管理目录（SOP目录）：培训管理员只放开自己部门的岗位增删改与 SOP 关联，
    # SOP 目录主数据本身没有删除接口（只能引用），上传导入与过时文件库归 SOP 文件管理员（下一条）
    PermissionDef(
        "hr:training:position:manage",
        "管理岗位目录（增删改本部门岗位并关联SOP）",
        "hr", "training", "position_manage",
    ),
    # SOP 文件管理员（2026-12-29 口径）：专职上传更新 SOP 目录的人员只放开文件侧——
    # 上传目录文件、文件板块维护、过时文件库登记/移出；不含岗位目录（仍归培训管理员，
    # 见 hr:training:position:manage 与 hr:training:manage）。培训管理员不再能改文件板块
    PermissionDef(
        "hr:training:sop_catalog:manage",
        "管理SOP文件目录（上传目录文件/板块维护/过时文件库）",
        "hr", "training", "sop_catalog_manage",
        description="专职 SOP 文件管理员：上传 QA 目录文件、维护文件板块、登记/移出过时编号。"
        "不含岗位目录；培训管理员不能改文件板块（2026-12-29 起收回）",
    ),
    # 品种字典：名单「品种/兼任品种」与授权「品种限定」的选项来源（新品种在此增删改、改名停用）
    PermissionDef(
        "hr:training:variety:manage",
        "管理培训品种字典",
        "hr", "training", "variety_manage",
    ),
    # ── 花名册 ──
    PermissionDef("hr:roster:read", "查看员工花名册", "hr", "roster", "read"),
    # ── 组织架构 ──
    PermissionDef("hr:org:read", "查看组织架构", "hr", "org", "read"),
    PermissionDef("hr:org:manage", "管理组织架构", "hr", "org", "manage"),
    # ── 系统设置 ──
    PermissionDef("hr:settings:read", "查看系统设置", "hr", "settings", "read"),
    PermissionDef("hr:settings:manage", "管理系统设置", "hr", "settings", "manage"),
    # ── 岗位管理 ──
    PermissionDef("hr:position:read", "查看岗位管理", "hr", "position", "read"),
    PermissionDef("hr:incident:read", "查看工伤/纠纷台账", "hr", "incident", "read"),
    PermissionDef("hr:incident:manage", "维护工伤/纠纷台账", "hr", "incident", "manage"),
    PermissionDef("hr:position:manage", "管理岗位", "hr", "position", "manage"),
    # ── 内训师管理 ──
    PermissionDef("hr:trainer:read", "查看内训师", "hr", "trainer", "read"),
    PermissionDef("hr:trainer:manage", "管理内训师", "hr", "trainer", "manage"),
    # ── 绩效考核 ──
    PermissionDef("hr:performance:read", "查看绩效考核", "hr", "performance", "read"),
    PermissionDef("hr:performance:manage", "管理绩效考核", "hr", "performance", "manage"),
    # ── 敏感信息 ──
    PermissionDef("hr:profile:sensitive", "查看员工敏感信息（身份证等）", "hr", "profile", "sensitive"),
    # ── 职称评审 ──
    PermissionDef("hr:title:read", "查看职称评审", "hr", "title", "read"),
    PermissionDef("hr:title:manage", "管理职称评审（批次配置/评委指定）", "hr", "title", "manage"),
    PermissionDef("hr:title:scores:read", "查看职称评审分数（保密：各评委原始分）", "hr", "title", "scores:read"),
    PermissionDef("hr:title:judge", "职称评审评委投票", "hr", "title", "judge"),
]
