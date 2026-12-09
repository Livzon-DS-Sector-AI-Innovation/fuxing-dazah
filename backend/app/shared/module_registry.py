from dataclasses import dataclass


@dataclass(frozen=True)
class ModuleDefinition:
    code: str
    name: str
    path: str
    db_schema: str | None  # 无数据库表的模块（如 toolbox）为 None
    owner_hint: str
    description: str

    def as_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "name": self.name,
            "path": self.path,
            # 无数据库模块（如 toolbox）以空串表示，保持返回值全为 str，
            # 避免 platform/system、shared/module_api 等消费方的 dict[str, str] 类型不兼容
            "db_schema": self.db_schema or "",
            "owner_hint": self.owner_hint,
            "description": self.description,
        }


BUSINESS_MODULES: tuple[ModuleDefinition, ...] = (
    ModuleDefinition(
        code="production",
        name="生产管理",
        path="/production",
        db_schema="production",
        owner_hint="生产技术/车间工艺负责人",
        description="批次、工序、产量、生产过程记录等生产侧数据入口。",
    ),
    ModuleDefinition(
        code="equipment",
        name="设备管理",
        path="/equipment",
        db_schema="equipment",
        owner_hint="设备工程/维修负责人",
        description="设备台账、保养、维修、巡检和备件关联数据入口。",
    ),
    ModuleDefinition(
        code="environment",
        name="环保管理",
        path="/environment",
        db_schema="environment",
        owner_hint="环保管理负责人",
        description="三废、监测、排放、环保设施运行和台账数据入口。",
    ),
    ModuleDefinition(
        code="energy",
        name="能源管理",
        path="/energy",
        db_schema="energy",
        owner_hint="能源/动力负责人",
        description="水、电、汽、冷量、能耗统计和能源指标数据入口。",
    ),
    ModuleDefinition(
        code="warehouse",
        name="仓储管理",
        path="/warehouse",
        db_schema="warehouse",
        owner_hint="仓储/物流负责人",
        description="原辅料、包材、中间体、成品库存和出入库数据入口。",
    ),
    ModuleDefinition(
        code="toolbox",
        name="工具箱",
        path="/toolbox",
        db_schema="toolbox",
        owner_hint="全员",
        description="独立小工具集合（文档提取、打卡核对等），按工具配置使用/配置权限。",
    ),
    ModuleDefinition(
        code="procurement",
        name="采购管理",
        path="/procurement",
        db_schema="procurement",
        owner_hint="采购负责人",
        description="采购需求、供应商、询价、订单和到货协同数据入口。",
    ),
    ModuleDefinition(
        code="administration",
        name="行政管理",
        path="/administration",
        db_schema="administration",
        owner_hint="行政负责人",
        description="行政事务、资产、后勤和公共服务事项数据入口。",
    ),
    ModuleDefinition(
        code="hr",
        name="人事管理",
        path="/hr",
        db_schema="hr",
        owner_hint="人事负责人",
        description="人员、岗位、培训、考勤等人事业务数据入口。",
    ),
    ModuleDefinition(
        code="research",
        name="研发管理",
        path="/research",
        db_schema="research",
        owner_hint="研发负责人",
        description="研发项目、试验批、处方工艺和研发记录数据入口。",
    ),
    ModuleDefinition(
        code="registration",
        name="注册管理",
        path="/registration",
        db_schema="registration",
        owner_hint="注册事务负责人",
        description="注册资料、申报进度、变更事项和法规跟踪数据入口。",
    ),
    ModuleDefinition(
        code="quality",
        name="质量管理",
        path="/quality",
        db_schema="quality",
        owner_hint="QA/QC 负责人",
        description="偏差、CAPA、检验、放行、变更和质量体系数据入口。",
    ),
    ModuleDefinition(
        code="qa",
        name="QA",
        path="/qa",
        db_schema="qa",
        owner_hint="QA负责人",
        description="已批准质量文件、质量主数据及其可追溯关联的集中知识库。",
    ),
    ModuleDefinition(
        code="meter",
        name="仪表管理",
        path="/meter",
        db_schema="meter",
        owner_hint="仪表/计量负责人",
        description="计量器具台账、有毒有害可燃探测器、检测报告和检定到期提醒。",
    ),
    ModuleDefinition(
        code="safety",
        name="安全管理",
        path="/safety",
        db_schema="safety",
        owner_hint="安环科负责人",
        description="新员工三级安全培训档案的自动建档、培训进度与签字取证入口。",
    ),
)

MODULES_BY_CODE = {module.code: module for module in BUSINESS_MODULES}
BUSINESS_SCHEMAS = tuple(
    module.db_schema for module in BUSINESS_MODULES if module.db_schema is not None
)

# 上传目录中只能经带权限的代理接口读取、公共静态挂载必须拒绝的前缀。
# 各模块的敏感附件目录在此登记（此前寄居在 main.py，模块加私有目录要改全局）：
# qa：质量原件（走 QA 代理接口）；feedback：用户反馈截图（本人或管理员才可读）；
# safety：安全培训签名图（走 safety 签名图读取接口，需要 safety:archive:read）。
PRIVATE_UPLOAD_PREFIXES: tuple[str, ...] = ("qa", "feedback", "safety")
