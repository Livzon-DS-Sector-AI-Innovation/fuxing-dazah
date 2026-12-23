"""Agent 运行参数注册表 — 运营可调参数的代码唯一事实源。

本文件是 migration 播种来源 + 运行时 fallback：
DB 缺行时 store 回退 ``env_var``（非空时）→ ``default``。

原则：只有运营需要运行时调优的参数才进注册表；防 LLM 上下文膨胀的护栏常量、
Redis 键语义、业务契约映射等保持代码常量（见设计稿 §5.2 不配置化清单）。
本模块零副作用导入，migration 可直接引用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

ValueType = Literal["int", "float", "str"]


@dataclass(frozen=True)
class RuntimeKeyInfo:
    """单个运行参数键（key 是稳定标识，DB 只能改值不能新增键）。"""

    key: str
    label: str
    group: str                          # 前端分组（确认与草稿 / Runner / 会话 / 识别 / 提醒 / 提示词）
    value_type: ValueType
    default: Any
    env_var: str                        # "" = 无 env 兜底
    min_value: float | None             # int/float 范围下界（含）
    max_value: float | None             # int/float 范围上界（含）
    max_length: int | None              # str 最大长度
    description: str


_RUNTIME_KEYS: tuple[RuntimeKeyInfo, ...] = (
    RuntimeKeyInfo(
        key="confirm_ttl_seconds",
        label="确认卡片有效期（秒）",
        group="确认与草稿",
        value_type="int",
        default=600,
        env_var="",
        min_value=60,
        max_value=86400,
        max_length=None,
        description="确认卡片与草稿的有效期；过期后点击卡片按钮提示已过期",
    ),
    RuntimeKeyInfo(
        key="draft_ttl_seconds",
        label="草稿有效期（秒）",
        group="确认与草稿",
        value_type="int",
        default=600,
        env_var="",
        min_value=60,
        max_value=86400,
        max_length=None,
        description="草稿独立有效期（与确认 TTL 解耦，可不同步调）",
    ),
    RuntimeKeyInfo(
        key="max_turns",
        label="Runner 轮次上限",
        group="Runner",
        value_type="int",
        default=10,
        env_var="",
        min_value=1,
        max_value=30,
        max_length=None,
        description="Runner tool-calling 循环轮次上限，超限返回兜底话术",
    ),
    RuntimeKeyInfo(
        key="session_rounds",
        label="会话历史注入轮数",
        group="Runner",
        value_type="int",
        default=12,
        env_var="",
        min_value=1,
        max_value=50,
        max_length=None,
        description="每次对话注入的历史消息轮数（每轮 user+assistant 两条）",
    ),
    RuntimeKeyInfo(
        key="history_max_messages",
        label="会话历史保留条数",
        group="会话",
        value_type="int",
        default=24,
        env_var="",
        min_value=4,
        max_value=200,
        max_length=None,
        description="会话 history 持久化上限（user+assistant 交替）",
    ),
    RuntimeKeyInfo(
        key="align_fuzzy_min_ratio",
        label="主数据模糊匹配阈值",
        group="识别",
        value_type="float",
        default=0.6,
        env_var="",
        min_value=0.0,
        max_value=1.0,
        max_length=None,
        description="送货单识别后主数据对齐的 difflib 模糊匹配下限；低于此值不命中",
    ),
    RuntimeKeyInfo(
        key="reminder_max_active_per_user",
        label="单用户活跃提醒上限",
        group="提醒",
        value_type="int",
        default=10,
        env_var="",
        min_value=1,
        max_value=100,
        max_length=None,
        description="单用户同时未触发的到点提醒数量上限（防滥用预留）",
    ),
    RuntimeKeyInfo(
        key="system_prompt_override",
        label="系统提示词追加段",
        group="提示词",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=8000,
        description="非空时作为追加段注入系统提示词职责段之后（追加而非替换）；调优不发版",
    ),
    RuntimeKeyInfo(
        key="bitable_writeback_enabled",
        label="多维表格回写开关（0/1）",
        group="多维表格",
        value_type="int",
        default=0,
        env_var="",
        min_value=0,
        max_value=1,
        max_length=None,
        description=(
            "V3.0 分期A 回写总开关：1=库存状态变更/效期冻结先写 Base"
            "（material_receipt.上一状态）、确认门确认后回写 Base；"
            "0=（默认）本地直写、确认门停用建单与确认。"
            "上线前置：与仓储部确认「上一状态」列无自动化占用后再置 1"
        ),
    ),
    RuntimeKeyInfo(
        key="qc_writeback_enabled",
        label="QC 链路回写开关（0/1）",
        group="多维表格",
        value_type="int",
        default=0,
        env_var="",
        min_value=0,
        max_value=1,
        max_length=None,
        description=(
            "V3.0 分期B QC 请验放行闭环开关：1=QA 放行确认门创建与确认回写"
            "（material_receipt.QA放行/QA放行人/放行提交时间）、"
            "出报不合格自动生成不合格记录；0=（默认）以上 Base 写入全部停用。"
            "与分期A总开关解耦，可独立置 1"
        ),
    ),
    RuntimeKeyInfo(
        key="qa_confirm_target",
        label="QA 放行确认门目标",
        group="多维表格",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=64,
        description=(
            "QA 放行确认卡投递目标（群 chat_id 或 ou_ 开头个人 open_id）；"
            "空=回落 env WAREHOUSE_TEST_CHAT_ID（测试群）。"
            "生产环境改为真实 QA 群/人，即时生效"
        ),
    ),
    RuntimeKeyInfo(
        key="bitable_env_mode",
        label="Bitable 坐标环境模式（test/prod）",
        group="多维表格",
        value_type="str",
        default="test",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=8,
        description=(
            "V3.0 分期D 生产版切换开关（§3.3）：test=使用测试版坐标（默认）；"
            "prod=表坐标解析优先取 bitable_env_connections 的 prod 行"
            "（其次沿用既有连接行/env/快照）。非法值 fail-safe 回 test。"
            "切 prod 前置：双跑比对零差异 + 零回写探针（.scratch 探针脚本）"
        ),
    ),
    RuntimeKeyInfo(
        key="sales_target_monthly",
        label="月度目标销量配置（JSON）",
        group="报表",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=8000,
        description=(
            "发货去向分析的预设销量对比数据源（二期 P1-2，总文档成品⑤）。"
            'JSON 格式：{"YYYY-MM": {"客户名称": 目标数量}}，客户名称须与'
            "成品出库台账销售客户列一致；配置后 shipment_analysis 月度卡对"
            "已配置客户展示 目标/达成率/差异。空=无目标（卡显示未配置提示）"
        ),
    ),
    RuntimeKeyInfo(
        key="agent_submit_enabled",
        label="Agent 单据写 Base 总闸（空=随环境）",
        group="多维表格",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=1,
        description=(
            "2026-11-04 生产版只读切换：五条提交链（入库/GMP出库/"
            "成品出库/领料/成品入库）create_record 前统一拦截。"
            "空=随 bitable_env_mode（prod 拒写 fail-safe / test 放行）；"
            "1=强制允许（含 prod）；0=强制禁止（含 test）"
        ),
    ),
    RuntimeKeyInfo(
        key="warehouse_direct_read_enabled",
        label="展示/分析类端点直读开关（1=直读 Base，0=回退镜像）",
        group="多维表格",
        value_type="str",
        default="1",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=8,
        description=(
            "2026-11-04 直读改造（用户拍板：前端真实展示走直读不走镜像）。"
            "1=概览/驾驶舱/库存/流水/物料/报表直读生产 Base+TTL 缓存"
            "（meta.mode=direct）；0=一键回退本地镜像原路径（形状不变）。"
            "盘点/计划单/库位/对账等业务流始终走本地，不受此开关影响"
        ),
    ),
    RuntimeKeyInfo(
        key="warehouse_direct_cache_ttl_seconds",
        label="直读缓存 TTL 秒（0=关）",
        group="多维表格",
        value_type="int",
        default=300,
        env_var="",
        min_value=0,
        max_value=86400,
        max_length=None,
        description=(
            "直读三域（库存/物料/流水）统一进程内 TTL，默认 300 秒；"
            "0=关闭缓存（每次直读）。改值下一次取数生效，无需重启"
        ),
    ),
    # ── 五金库三期（M8 列映射 / M9 放权双通道）──
    RuntimeKeyInfo(
        key="hardware_erp_column_mapping",
        label="五金库 ERP 导入列映射（JSON）",
        group="五金库",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=4000,
        description=(
            "ERP 入库导出文件列名映射（M8 A 档）。JSON："
            '{"doc_no": "单据号", "date": "日期", "supplier": "供应商",'
            ' "material_code": "物料编码", "name": "品名", "spec": "规格",'
            ' "quantity": "数量", "unit": "单位", "dept": "部门"}'
            "（键=系统字段，值=ERP 文件列头；列可缺省=该字段不解析）。"
            "空=内置默认映射；JSON 非法回落默认。ERP 样例文件到位后只调此处"
        ),
    ),
    RuntimeKeyInfo(
        key="hardware_ocr_auto_direct_enabled",
        label="direct 类高置信自动入账开关（0/1）",
        group="五金库",
        value_type="int",
        default=0,
        env_var="",
        min_value=0,
        max_value=1,
        max_length=None,
        description=(
            "M9 observe→auto 阶段1（默认 0=关，行为与现状一致）。"
            "1=入库草稿创建后即时评估：单内全部行为 direct 类∧全部行置信≥"
            "hardware_ocr_auto_direct_min_confidence∧无照片初筛异常标记"
            "→自动 accepted（审计快照落 auto_accept_snapshot）。"
            "stocked 类永不自动（红线）；关后存量自动单不受影响"
        ),
    ),
    RuntimeKeyInfo(
        key="hardware_ocr_auto_direct_min_confidence",
        label="direct 自动入账置信度阈值（0-1）",
        group="五金库",
        value_type="float",
        default=0.9,
        env_var="",
        min_value=0.0,
        max_value=1.0,
        max_length=None,
        description=(
            "M9 自动入账的行匹配置信度下限（与 match_score/100 比较，"
            "默认 0.9=90 分）。仅 direct 单生效，stocked 永不自动"
        ),
    ),
    # ── 五金审批（2026-11-26 由 env 迁入系统配置；env 仅兜底，页面改值即时生效）──
    RuntimeKeyInfo(
        key="hardware_approval_channel",
        label="领料审批通道（feishu/manual）",
        group="五金库",
        value_type="str",
        default="manual",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=10,
        description=(
            "「福兴电子领/退料单审批」通道总开关（领料/报废/退料共用）："
            "feishu=提交即代发起飞书审批实例；manual=系统内代录。"
            "需同时配好审批定义编码（hardware_approval_code）"
        ),
    ),
    RuntimeKeyInfo(
        key="hardware_approval_code",
        label="审批定义编码",
        group="五金库",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=100,
        description=(
            "飞书审批定义 code（「福兴电子领/退料单审批」，申领/报废/退料共用）。"
            "飞书审批管理后台 → 定义编辑页 URL 中的 definitionCode"
        ),
    ),
    RuntimeKeyInfo(
        key="hardware_approval_reconcile_enabled",
        label="审批实例对账任务开关（0/1）",
        group="五金库",
        value_type="int",
        default=1,
        env_var="",
        min_value=0,
        max_value=1,
        max_length=None,
        description=(
            "每小时拉近 2h 审批实例补摄取+状态对齐的兜底任务。"
            "0=关闭（本地联调防生产真实实例灌入本地库；轮询/WS 事件不受影响）"
        ),
    ),
    RuntimeKeyInfo(
        key="hardware_approval_node_id",
        label="「主管及以上审批」节点 ID 覆盖",
        group="五金库",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=100,
        description=(
            "发起人自选审批节点的 id；审批定义改版后节点 id 变化时覆盖。"
            "留空=使用代码内置默认值（当前定义的节点 id）"
        ),
    ),
    RuntimeKeyInfo(
        key="hardware_scrap_kind_value",
        label="报废分支分流键选项 value",
        group="五金库",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=100,
        description=(
            "「五金库报废出库」分支：飞书定义分流键「领/退料」的报废选项 value"
            "（写接口口径）。配齐本键+hardware_scrap_form_widgets 即启用报废"
            "飞书审批；留空=审批人在平台点通过"
        ),
    ),
    RuntimeKeyInfo(
        key="hardware_scrap_form_widgets",
        label="报废分支控件 ID（JSON）",
        group="五金库",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=4000,
        description=(
            '报废分支五控件 id JSON：{"dept":..,"starter":..,"reason":..,'
            '"items":..,"doc_no":..}（发起部门/发起人/报废条件及说明/报废明细/'
            "报废单号，显示条件=报废分支）。非法 JSON 按未配置处理"
        ),
    ),
    RuntimeKeyInfo(
        key="hardware_scrap_fill_kind_value",
        label="报废出库-填报分支选项 value",
        group="五金库",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=100,
        description=(
            "「五金库报废出库-填报」分支（员工在飞书自助填报废）：分流键的"
            "该选项 value。**该分支的明细是 fieldList，飞书 API 无法代发，"
            "只能员工手工填**；配置后平台才会摄取这类实例并建 WJK-BF 报废单。"
            "留空=该分支不启用（飞书自建报废单仍按原逻辑跳过）"
        ),
    ),
    RuntimeKeyInfo(
        key="hardware_return_kind_value",
        label="退料分支分流键选项 value",
        group="五金库",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=100,
        description=(
            "「五金库退料-平台」分支：分流键的退料平台选项 value。"
            "配齐本键+hardware_return_form_widgets 即启用退料飞书审批；"
            "留空=审批人在平台点通过"
        ),
    ),
    RuntimeKeyInfo(
        key="hardware_return_form_widgets",
        label="退料分支控件 ID（JSON）",
        group="五金库",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=4000,
        description=(
            '退料分支六控件 id JSON：{"dept":..,"starter":..,"source_req_no":..,'
            '"items":..,"return_no":..,"reason":..}（退料部门/退料人/原领料单号/'
            "退料明细/退库单号/退料说明，显示条件=退料-平台分支）。"
            "非法 JSON 按未配置处理"
        ),
    ),
    # ── 仓储运营配置（2026-11-30 从 env 迁入，运维可在页面改，60s 生效）──
    RuntimeKeyInfo(
        key="hardware_mirror_base_token",
        label="五金目录镜像 Base token",
        group="多维表格",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=64,
        description=(
            "五金物资目录镜像表所属 Base token（平台→Bitable 单向同步）。"
            "与 table_id 任一为空 = 同步自空转。⚠️ 平台物料未导入前请留空，"
            "否则定时对账会删除镜像表现有行"
        ),
    ),
    RuntimeKeyInfo(
        key="hardware_mirror_table_id",
        label="五金目录镜像 table_id",
        group="多维表格",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=64,
        description="五金物资目录镜像表 table_id（与 base_token 配对使用）",
    ),
    RuntimeKeyInfo(
        key="hardware_usage_table_id",
        label="月度用量管控 table_id",
        group="多维表格",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=64,
        description=(
            "Bitable「月度用量管控」表 table_id（Base 复用镜像 base_token）。"
            "空 = 每日 06:00 用量回填任务自空转"
        ),
    ),
    RuntimeKeyInfo(
        key="warehouse_alert_chat_id",
        label="系统告警群 chat_id",
        group="五金库",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=64,
        description=(
            "系统告警与晨报/周报/月报/呆滞清单等推送默认目标群。"
            "空 = 回落同名 env（再空则该类推送跳过）"
        ),
    ),
    RuntimeKeyInfo(
        key="warehouse_test_chat_id",
        label="测试/兜底群 chat_id",
        group="五金库",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=64,
        description=(
            "多数推送任务与 QA 确认门的默认目标群（测试群）。"
            "生产应逐任务在「推送任务」页配置真实群，此项作兜底"
        ),
    ),
    RuntimeKeyInfo(
        key="hardware_urgent_notify_targets",
        label="紧急领料加急卡目标",
        group="五金库",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=256,
        description=(
            "紧急领料加急卡接收人：逗号分隔的 open_id（ou_）/群 chat_id（oc_）。"
            "⚠️ open_id 必须是仓储应用作用域（用仓储凭证查 contact API 得到），"
            "否则跨应用发送报 99991672。空 = 回落同名 env"
        ),
    ),
    # ── 易制毒三表（入库表 / 出库表 / 月度平衡表）：生成时实时读飞书，不落库不同步 ──
    RuntimeKeyInfo(
        key="precursor_bitable_base_token",
        label="易制毒入库/出库表 Base token",
        group="易制毒",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=64,
        description=(
            "易制毒「入库表」「出库表」「月度平衡表」所在 Base 的 app_token"
            "（链接 /base/ 后面那一段）。三张表在同一 Base 时填这一个即可；"
            "分属不同 Base 时下面各项直接各填整条链接"
        ),
    ),
    RuntimeKeyInfo(
        key="precursor_inbound_table_id",
        label="易制毒入库表 table_id",
        group="易制毒",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=512,
        description=(
            "飞书「入库表」数据表的 table_id（tbl 开头），"
            "也可以直接粘贴该表的整条链接（自动解析出 Base 与 table）"
        ),
    ),
    RuntimeKeyInfo(
        key="precursor_outbound_table_id",
        label="易制毒出库表 table_id",
        group="易制毒",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=512,
        description=(
            "飞书「出库表」数据表的 table_id（tbl 开头），"
            "也可以直接粘贴该表的整条链接（自动解析出 Base 与 table）"
        ),
    ),
    RuntimeKeyInfo(
        key="precursor_balance_table_id",
        label="易制毒平衡表 table_id",
        group="易制毒",
        value_type="str",
        default="",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=512,
        description=(
            "飞书「月度平衡表」数据表的 table_id（tbl 开头），也可以直接粘贴该表的整条链接"
            "（自动解析出 Base 与 table）。平台不自己算平衡表：按「月份」列读取该表的数据"
        ),
    ),
    RuntimeKeyInfo(
        key="precursor_material_names",
        label="易制毒物料清单",
        group="易制毒",
        value_type="str",
        default="盐酸,硫酸,丙酮,三氯甲烷,甲苯,甲基乙基酮（丁酮）,乙醚,乙酸酐,高锰酸钾",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=1000,
        description=(
            "参与易制毒三表统计的物料名称（以飞书「物料名称」列为准），"
            "逗号/顿号/换行分隔。清单外的物料（如易制爆的硝酸、双氧水）不计入；"
            "留空 = 使用默认清单"
        ),
    ),
    RuntimeKeyInfo(
        key="precursor_inbound_notice_names",
        label="易制毒入库登记通知人",
        group="易制毒",
        value_type="str",
        default="季志勇,武春霞",
        env_var="",
        min_value=None,
        max_value=None,
        max_length=256,
        description=(
            "入库表的新记录七项（备案证号/物料名称/级别/数量/单位/入库日期/供应商）填全、"
            "连续 2 分钟没有改动后，仓储机器人私信这些人。填通讯录里的姓名或工号，"
            "逗号分隔；留空 = 不提醒"
        ),
    ),
)

RUNTIME_REGISTRY: dict[str, RuntimeKeyInfo] = {k.key: k for k in _RUNTIME_KEYS}
assert len(RUNTIME_REGISTRY) == len(_RUNTIME_KEYS), "运行参数注册表存在重复 key"
for _info in _RUNTIME_KEYS:
    if _info.value_type in ("int", "float"):
        assert _info.min_value is not None and _info.max_value is not None, (
            f"运行参数 {_info.key} 数值类型必须声明范围"
        )
    if _info.value_type == "str":
        assert _info.max_length is not None, f"运行参数 {_info.key} 字符串类型必须声明长度上限"


def get_runtime_key(key: str) -> RuntimeKeyInfo:
    """未知 key 抛 ValueError（消息以「未知参数」开头，404 语义）。"""
    info = RUNTIME_REGISTRY.get(key)
    if info is None:
        raise ValueError(f"未知参数: {key}")
    return info


def iter_runtime_keys() -> tuple[RuntimeKeyInfo, ...]:
    """遍历全部参数键，供 migration 播种 + 遍历视图。"""
    return _RUNTIME_KEYS
