"""安全管理模块权限声明。

本文件由权限系统启动时自动发现并同步到数据库。权限码固定三段式
``safety:<resource>:<action>``，不使用通配资源段。
"""

from app.platform.permission.registry import PermissionDef

PERMISSIONS: list[PermissionDef] = [
    PermissionDef(
        "safety:archive:read",
        "查看培训档案",
        "safety",
        "archive",
        "read",
        "查看新员工三级安全培训档案（列表、详情、变更记录）",
    ),
    PermissionDef(
        "safety:archive:manage",
        "管理培训档案",
        "safety",
        "archive",
        "manage",
        "手动触发建档扫描、更正档案",
    ),
    PermissionDef(
        "safety:config:read",
        "查看安全模块配置",
        "safety",
        "config",
        "read",
        "查看模块设置、部门安全员配置、培训内容清单",
    ),
    PermissionDef(
        "safety:config:manage",
        "维护安全模块配置",
        "safety",
        "config",
        "manage",
        "维护模块设置与部门安全员配置，初始化飞书中转表",
    ),
]
