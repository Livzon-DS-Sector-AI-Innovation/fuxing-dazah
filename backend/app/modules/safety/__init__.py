"""安全管理模块：新员工三级安全培训档案。

本里程碑（M1）只做模块基础与自动建档；发卡、考试、签字归档、跟进导出
由后续里程碑实现。跨模块取人事数据只经 ``app.modules.hr.public_api``。
"""

from app.modules.safety.router import router

__all__ = ["router"]
