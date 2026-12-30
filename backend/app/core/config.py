import os
from functools import lru_cache
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent  # dazah-backend/


def _get_env_file() -> str:
    """根据 APP_ENV 选择对应的 .env 文件，默认为 development。"""
    app_env = os.getenv("APP_ENV", "development")
    env_file = str(_PROJECT_ROOT / f".env.{app_env}")
    print(f"Loading environment variables from: {env_file}")
    return env_file


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_get_env_file(),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # App
    APP_NAME: str = "dazah-backend"
    APP_ENV: str = "development"
    DEBUG: bool = False
    SECRET_KEY: str = "change-me-in-production"

    # Database
    DATABASE_URL: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/dazah"

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"

    # Audit
    AUDIT_RETENTION_DAYS: int = 7

    # Feishu SSO — 全部从 .env 读取，不设默认值，避免部署时漏配
    FEISHU_APP_ID: str = ""
    FEISHU_APP_SECRET: str = ""
    FEISHU_REDIRECT_URI: str = ""
    FRONTEND_URL: str = ""
    # 移动端网关的公网入口地址（如 https://apps.xxx.cn/apps/<slug>）。经网关进来的飞书登录
    # 用它拼回调地址和回跳地址；留空时这些请求仍用上面两个内网地址
    PUBLIC_BASE_URL: str = ""

    # Feishu 设备部
    FEISHU_EQUIPMENT_DEPT_ID: str = ""
    FEISHU_EQUIPMENT_CHAT_ID: str = "oc_ba1a54a70a0d611315f29581621c50b5"

    # Feishu 组织架构同步
    FEISHU_SYNC_ROOT_DEPT_ID: str = ""  # 部门同步的根部门 ID（API 触发）
    FEISHU_SYNC_MEMBER_DEPT_ID: str = ""  # 成员同步的目标部门 ID（每日 00:00）

    # Feishu WebSocket 长连接（接收消息/事件推送）
    FEISHU_WS_ENABLED: bool = True

    # HR 专属飞书应用凭证：员工档案 bitable 同步与职称评审审批同步共用
    # 同一应用时只需配这一对，下面两对专用变量留空自动回填本值。
    HR_FEISHU_APP_ID: str = ""
    HR_FEISHU_APP_SECRET: str = ""

    # 职称评审：独立飞书应用凭证（审批同步用：approval:approval:readonly / approval:definition；
    # 缺省回落 HR_FEISHU_* → 全局应用）。多维表格读写与通知卡片始终使用全局应用。
    HR_TITLE_REVIEW_FEISHU_APP_ID: str = ""
    HR_TITLE_REVIEW_FEISHU_APP_SECRET: str = ""
    HR_TITLE_REVIEW_FEISHU_WS_ENABLED: bool = False

    # 员工档案多维表格同步：独立应用凭证（bitable 读写；缺省回落 HR_FEISHU_* → 全局应用）。
    # 多环境共用一个应用时可让本地与服务器共用同一份 Base 授权。
    HR_EMPLOYEE_SYNC_FEISHU_APP_ID: str = ""
    HR_EMPLOYEE_SYNC_FEISHU_APP_SECRET: str = ""

    # 职称评审定时对账开关（默认开启；关闭后仅保留手动「同步」按钮）
    HR_TITLE_REVIEW_SYNC_ENABLED: bool = True

    # HR AI（DeepSeek）：出题/人事问答/面试评价/胜任度分析统一使用一个 key
    HR_AI_API_KEY: str = ""
    HR_AI_MODEL: str = "deepseek-chat"

    # 绩效飞书通知开关（自评/领导评分提交后通知，默认关闭）
    HR_PERFORMANCE_NOTIFY: bool = False

    @model_validator(mode="after")
    def _hr_feishu_creds_fallback(self) -> "Settings":
        """HR 专属凭证统一配置：专用变量留空时回填 HR_FEISHU_*。

        职称评审与员工档案同步通常共用同一个 HR 飞书应用，.env 里
        重复写两遍同一对值容易漏改一处处；旧环境（如服务器
        .env.production）直接配专用变量的继续生效，不受影响。
        """
        if self.HR_FEISHU_APP_ID:
            if not self.HR_TITLE_REVIEW_FEISHU_APP_ID:
                self.HR_TITLE_REVIEW_FEISHU_APP_ID = self.HR_FEISHU_APP_ID
                self.HR_TITLE_REVIEW_FEISHU_APP_SECRET = self.HR_FEISHU_APP_SECRET
            if not self.HR_EMPLOYEE_SYNC_FEISHU_APP_ID:
                self.HR_EMPLOYEE_SYNC_FEISHU_APP_ID = self.HR_FEISHU_APP_ID
                self.HR_EMPLOYEE_SYNC_FEISHU_APP_SECRET = self.HR_FEISHU_APP_SECRET
        return self

    # Upload
    UPLOAD_DIR: str = "./uploads"
    MAX_UPLOAD_SIZE_MB: int = 10

    # MinIO / S3-compatible object storage
    MINIO_ENABLED: bool = False
    MINIO_ENDPOINT: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = "minioadmin"
    MINIO_BUCKET_PREFIX: str = "dazah"
    MINIO_SECURE: bool = False

    # Energy
    ENERGY_AUTO_COLLECT_ENABLED: bool = False
    ENERGY_WORKSHOP_ALERT_ENABLED: bool = False
    ENERGY_DAILY_PUSH_ENABLED: bool = False
    ENERGY_NITROGEN_PUSH_ENABLED: bool = False

    # Maintenance Plan — 自动生成工单
    MAINTENANCE_PLAN_AUTO_ENABLED: bool = True

    # Meter — 检定到期飞书自动提醒
    METER_CALIBRATION_AUTO_NOTIFY_ENABLED: bool = False

    # Meter AI — DeepSeek 视觉识别报告字段（校准报告 PDF 内容识别）
    METER_AI_BASE_URL: str = ""
    METER_AI_API_KEY: str = ""
    METER_AI_MODEL: str = "deepseek-v4-flash-vision-exp"

    # QA AI 文档实体分析（OpenAI-compatible；关闭或无 key 时只保留解析/人工流程）
    QA_AI_ENABLED: bool = False
    QA_AI_API_KEY: str = ""
    QA_AI_BASE_URL: str = "https://api.openai.com/v1"
    QA_AI_MODEL: str = "gpt-4o-mini"
    QA_AI_TIMEOUT_SECONDS: int = 120
    QA_AI_MAX_TOKENS: int = 4096
    QA_AI_MAX_RETRIES: int = 2
    QA_AI_PROMPT_VERSION: str = "qa-entity-v1"
    QA_AI_SCHEMA_VERSION: str = "qa-entity-schema-v1"

    # QA 新上传/重提取统一使用 MinerU v4 异步 API；旧运行记录仍可保留
    # native provider 值用于历史兼容。API token 只从部署环境注入。
    QA_MD_EXTRACT_PROVIDER: str = "mineru"
    QA_MD_EXTRACT_API_TOKEN: str = ""

    # 液相加密计算表服务端兜底密码：前端未填密码且文件加密时使用。
    # 密码只放部署环境，不出现在前端代码（git 历史泄露过一次，待轮换）。
    QUALITY_LC_EXCEL_PASSWORD: str = ""

    # ── Warehouse 仓储模块 ──
    # 分两类：
    # 1) 真密钥 / 启动开关 —— 只能 env（下方 A 段）；
    # 2) 运营可调参数 —— **运行参数页为准**（runtime_configs，60s 生效 + 审计）。
    #    B 段字段仅为 runtime_store 的 env 兜底层（DB 空值时读 env），
    #    新部署请全部在「仓储 → 系统 → 运行参数」页面配置，不要写 env。

    # ── A. 密钥 / 启动开关（只能 env）──
    # 仓储专属飞书应用（仓库管理机器人）：与全局 FEISHU_APP 隔离
    WAREHOUSE_FEISHU_APP_ID: str = ""
    WAREHOUSE_FEISHU_APP_SECRET: str = ""
    # 仓储机器人事件 WS 长连接开关（lifecycle 门控；启动期读取，改后需重启）
    WAREHOUSE_FEISHU_WS_ENABLED: bool = False
    # 仓库机器人自身 open_id（gateway 去重排除自身消息；空=回退代码常量）
    WAREHOUSE_FEISHU_BOT_OPEN_ID: str = ""
    # Agent 单模型位（视觉 + function calling，DeepSeek 兼容网关）
    WAREHOUSE_AGENT_BASE_URL: str = ""
    WAREHOUSE_AGENT_API_KEY: str = ""
    WAREHOUSE_AGENT_MODEL: str = ""
    # Agent 备用模型（主模型 401/429/5xx/超时自动降级；三项齐备才启用）
    WAREHOUSE_AGENT_BACKUP_API_KEY: str = ""
    WAREHOUSE_AGENT_BACKUP_BASE_URL: str = ""
    WAREHOUSE_AGENT_BACKUP_MODEL: str = ""
    # 通知静默总闸（true=全部飞书发送只落日志；启动期读取，改后需重启）
    WAREHOUSE_NOTIFY_DRY_RUN: bool = False
    # 五金催办群（superagent 催办专用；其余推送走运行参数页）
    WAREHOUSE_HARDWARE_ALERT_CHAT_ID: str = ""

    # ── B. 仍有独立配置页/兜底用途的少数项 ──
    # V1.0 数据面 4 个 Base token（bitable_config 的 DB 环境行/DB 行亦优先）
    WAREHOUSE_FEISHU_BITABLE_MATERIAL_APP_TOKEN: str = ""
    WAREHOUSE_FEISHU_BITABLE_GMP_APP_TOKEN: str = ""
    WAREHOUSE_FEISHU_BITABLE_PROD_APP_TOKEN: str = ""
    WAREHOUSE_FEISHU_BITABLE_SALES_APP_TOKEN: str = ""
    # 模型调用超时秒数（ai_config registry 的 env_map 兜底）
    WAREHOUSE_AGENT_TIMEOUT: int = 120
    # 审批卡片里的 Base 记录链接域名
    FEISHU_BASE_URL: str = "https://livzon.feishu.cn"
    # 注：审批通道/编码、镜像坐标、用量表、推送群、加急目标、OCR 阈值、
    # Agent 轮次/提示词等运营参数**已全部收口到运行参数页**
    # （「仓储 → 系统 → 运行参数」，runtime_configs 表，60s 生效 + 审计）。
    # 本文件不再声明这些字段；未在页面配置时走 registry 默认值。

    # 在线签字服务（独立部署；业务关联与签署证据由 app/platform/signature 承担）
    # 留空 = 未配置，调用签字接口时报错，不影响启动
    SIGNATURE_SERVICE_BASE_URL: str = ""
    SIGNATURE_SERVICE_API_KEY: str = ""
    # 本系统后端对签字服务可达的地址（协议 + 主机 + 端口）：签完 / 撤销后签字服务向它回调。
    # 留空 = 未配置，发起签字时报错（没有回调地址的记录等不到状态变化）
    SIGNATURE_CALLBACK_BASE_URL: str = ""

    # JWT
    JWT_EXPIRE_SECONDS: int = 86400  # 24 hours

    # Permission System
    ADMIN_EMPLOYEE_NOS: list[str] = []

    # MCP — AI Agent 认证
    MCP_AGENT_API_KEYS: str = ""

    # API
    API_V1_PREFIX: str = "/api/v1"

    # Logging
    LOG_LEVEL: str = "INFO"
    LOG_ENABLED_MODULES: str = ""  # 逗号分隔，如 "safety,equipment"，空 = 全部启用
    LOG_DISABLED_MODULES: str = ""  # 逗号分隔，如 "energy,hr"，空 = 不禁用任何模块
    LOG_THIRD_PARTY_LEVEL: str = "WARNING"  # 三方库统一日志级别
    LOG_THIRD_PARTY_HANDLER_LEVEL: str = "WARNING"  # 三方库 handler 级过滤阈值
    LOG_ROOT_LEVEL: str = "WARNING"  # root logger 兜底级别
    LOG_DIR: str = "logs"  # 生产环境日志文件目录

    @property
    def is_production(self) -> bool:
        return self.APP_ENV == "production"

    def check(self) -> None:
        """启动时校验关键配置，避免漏配导致运行时异常。"""
        missing: list[str] = []
        if not self.SECRET_KEY:
            missing.append("SECRET_KEY")
        if not self.FEISHU_APP_ID:
            missing.append("FEISHU_APP_ID")
        if not self.FEISHU_APP_SECRET:
            missing.append("FEISHU_APP_SECRET")
        if not self.FEISHU_REDIRECT_URI:
            missing.append("FEISHU_REDIRECT_URI")
        if not self.FRONTEND_URL:
            missing.append("FRONTEND_URL")
        if missing:
            raise RuntimeError(
                "以下 .env 配置项缺失或无效，请检查:\n  " + "\n  ".join(missing),
            )


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.check()
    return settings
