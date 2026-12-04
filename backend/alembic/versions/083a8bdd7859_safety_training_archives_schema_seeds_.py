"""safety: 新员工三级培训档案——表结构、种子数据，并清掉旧安全模块遗留表。

本迁移做三件事：
1. 在 safety schema 下建 6 张表：档案主表、级次进度、培训内容清单、
   部门→分管安全员、变更记录、模块设置；
2. 种入培训内容清单 20 条（版本 2026-12-03）与部门安全员配置 27 行。
   种子写在迁移里而不是启动时补种：服务器上没有本地文件，迁移保证各环境一致，
   也不需要启动 I/O；
3. 删除基线迁移（consolidated_baseline_v2）遗留的 20 张旧安全模块表
   （2026-12-03 决定）。这些表的定义只存在于基线里，downgrade 不重建它们。

手工清理说明：autogenerate 混入了其他模块（quality/hr/qa 等）的无关 DDL，
本文件只保留 safety 的部分；表与索引定义取自 autogenerate 结果。

Revision ID: 083a8bdd7859
Revises: 3ead528832f8
Create Date: 2026-12-03 14:48:51.780448
"""

from collections.abc import Sequence
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import sqlalchemy as sa

from alembic import op

revision: str = "083a8bdd7859"
down_revision: str | None = "3ead528832f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "safety"

# 旧安全模块的表（代码已移除），显式清单、存在才删。
# 顺序是「子表先删」：旧表之间有外键（如 regulation_revisions → operation_regulations），
# 子表不先删，父表的 DROP 会被拒绝。这里故意不用 CASCADE——若某个环境里有本清单之外
# 的对象依赖这些表，迁移应当明确报错，而不是静默删掉别人的约束。
_LEGACY_TABLES: tuple[str, ...] = (
    # 子表（引用了下面的父表）
    "contractor_work_records",
    "daily_risk_reports",
    "ehs_changes",
    "hazard_reports",
    "knowledge_graph_edges",
    "regulation_revisions",
    "special_operation_reports",
    "special_operation_permits",
    "training_records",
    # 父表与无被引用的表
    "accidents",
    "contractors",
    "hazard_identifications",
    "knowledge_articles",
    "knowledge_graph_nodes",
    "oh_hazard_monitors",
    "oh_health_exams",
    "operation_regulations",
    "safety_checks",
    "safety_trainings",
    "special_operation_personnel",
)

_NEW_TABLES: tuple[str, ...] = (
    "training_level_progress",
    "training_archives",
    "training_content_items",
    "dept_safety_officers",
    "archive_change_logs",
    "module_settings",
)

TRAINING_CONTENT_VERSION = "2026-12-03"

# 级次 → 清单条目（安环科 2026-12-03 提供的清单原文）
_TRAINING_CONTENT: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "company",
        (
            "公司安全生产情况及安全生产基本知识（包括消防和职业卫生等方面）",
            "公司安全管理制度和劳动纪律",
            "从业人员安全生产权利和义务",
            "事故应急救援、事故应急预案演练及防范措施",
            "事故案例",
            "其他需要培训的内容",
        ),
    ),
    (
        "department",
        (
            "工作环境及危险因素",
            "所从事工种可能遭受的职业伤害和伤亡事故",
            "所从事工种的安全职责、操作技能及强制性标准",
            "自救互救、急救方法、疏散和现场紧急情况的处理",
            "安全设备设施、个人防护用品的使用和维护",
            "本部门安全生产状况及部门规章制度",
            "预防事故和职业危害的措施及应注意的安全事项",
            "有关事故案例",
            "其他需要培训的内容",
        ),
    ),
    (
        "team",
        (
            "岗位安全操作规程",
            "班岗位之间工作衔接配合的安全与职业卫生事项",
            "有关事故案例",
            "泄漏管理培训",
            "其他需要培训的内容",
        ),
    ),
)

# 部门名 → (负责人, 分管领导, 分管安全员)；取自旧安全模块的部门配置表
_DEPARTMENT_OFFICERS: tuple[tuple[str, str | None, str | None, str | None], ...] = (
    ("合规监察部", "郭继龙", "刘畅", None),
    ("生产管理部", "佘祥辉", "温军贤", None),
    ("仓储部", "陈娇", "温军贤", "武春霞"),
    ("菌种中心", "黄凤珠", "温军贤", "翁日生"),
    ("设备工程部", "杨银杉", "何远树", "林恒"),
    ("动力部", "刘柳兵", "何远树", "胡永晟"),
    ("发酵工程部", "陈坚超", "暨火兴", "邓宇"),
    ("提炼工程一部", "林礼枫", "吴志华", "郑雅杰"),
    ("提炼工程三部", "林礼枫", "吴志华", "郑雅杰"),
    ("提炼工程二部", "蔡万进", "刘文锋", "李伟豪"),
    ("精制工程一部", "汪功剑", "刘文锋", "陈宇辉"),
    ("提炼工程四部", "洪川林", "刘文锋", "杨昆"),
    ("提炼工程五部", "林东态", "刘文锋", "蔡嘉旺"),
    ("提炼工程六部", "王涛", "刘文锋", "陈美丽"),
    ("提炼技术精进中心", "刘小刚", "刘文锋", "李帅"),
    ("质量控制部（QC部）", "陈雅芬", "吴钰彬", "翁日生"),
    ("质量保证部（QA部）", "廖庆云", "吴钰彬", "翁日生"),
    ("法规注册部（RA部）", "蔡榕斌", "吴钰彬", None),
    ("环保工程中心", "杨剑", "温军贤", "罗建华"),
    ("安全工程中心", "宁宇晗", "刘畅", "王海霞"),
    ("AI创新部", "许康福", "许康福", "许康福"),
    ("发酵工程中心", "罗仲鸿", "王健", None),
    ("提炼半合成工程中心", "陈鑫耀", "王健", "黄惠龄"),
    ("人力资源部", "陈小娟", "刘畅", None),
    ("行政后勤部", "林小白", "刘畅", "何海师"),
    ("采购部", "周亮亮", "刘畅", None),
    ("财务部", "吴丽文", "雷春建", None),
)


def _common_columns() -> list[sa.Column[Any]]:
    """各表继承自 BaseModel 的公共列。"""
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), server_default="false", nullable=False),
    ]


def _common_constraints() -> list[sa.Constraint]:
    return [
        sa.ForeignKeyConstraint(["created_by"], ["identity.users.id"]),
        sa.ForeignKeyConstraint(["updated_by"], ["identity.users.id"]),
        sa.PrimaryKeyConstraint("id"),
    ]


def _seed_id(kind: str, key: str) -> str:
    """确定性的种子行 id：同一份种子在各环境得到相同的 id。"""
    return str(uuid5(NAMESPACE_URL, f"dazah:safety:{kind}:{key}"))


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS safety")

    for table in _LEGACY_TABLES:
        op.execute(f'DROP TABLE IF EXISTS {SCHEMA}."{table}"')

    op.create_table(
        "training_archives",
        sa.Column("archive_no", sa.String(length=48), nullable=False, comment="档案编号（入职年份-工号）"),
        sa.Column("employee_number", sa.String(length=32), nullable=False, comment="工号"),
        sa.Column("name", sa.String(length=64), nullable=False, comment="姓名"),
        sa.Column("department", sa.String(length=64), nullable=False, comment="部门（归一后）"),
        sa.Column("team", sa.String(length=64), nullable=True, comment="班组"),
        sa.Column("position", sa.String(length=64), nullable=False, comment="岗位"),
        sa.Column("employment_type", sa.String(length=32), nullable=True, comment="用工性质"),
        sa.Column("hire_date", sa.Date(), nullable=False, comment="入职日期"),
        sa.Column("feishu_user_id", sa.String(length=128), nullable=True, comment="员工飞书 user_id（未解析为空）"),
        sa.Column("company_trainer_name", sa.String(length=64), nullable=True, comment="公司级培训师姓名"),
        sa.Column("company_trainer_feishu_user_id", sa.String(length=128), nullable=True, comment="公司级培训师飞书 user_id"),
        sa.Column("department_trainer_name", sa.String(length=64), nullable=True, comment="部门级培训师（分管安全员）姓名"),
        sa.Column("department_trainer_feishu_user_id", sa.String(length=128), nullable=True, comment="部门级培训师飞书 user_id"),
        sa.Column("team_trainer_name", sa.String(length=64), nullable=True, comment="班组级培训负责人姓名（分管安全员确认后写入）"),
        sa.Column("team_trainer_feishu_user_id", sa.String(length=128), nullable=True, comment="班组级培训负责人飞书 user_id"),
        sa.Column("department_manager_name", sa.String(length=64), nullable=True, comment="部门经理姓名（取 HR 部门负责人）"),
        sa.Column("department_manager_feishu_user_id", sa.String(length=128), nullable=True, comment="部门经理飞书 user_id"),
        sa.Column("current_level", sa.String(length=16), nullable=True, comment="当前级次（company/department/team）"),
        sa.Column("overall_status", sa.String(length=16), nullable=False, comment="总状态"),
        sa.Column("approved_work_date", sa.Date(), nullable=True, comment="批准上岗日期"),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True, comment="归档时间"),
        sa.Column("remark", sa.Text(), nullable=True, comment="备注"),
        sa.Column("issues", sa.JSON(), nullable=True, comment="建档/更正时的异常标记 [{code, message, field}]"),
        sa.Column("transit_progress_record_id", sa.String(length=64), nullable=True, comment="中转表进度总表 record_id"),
        sa.Column("transit_level_record_ids", sa.JSON(), nullable=True, comment="中转表进度级次表 record_id {级次: record_id}"),
        sa.Column("transit_synced_at", sa.DateTime(timezone=True), nullable=True, comment="中转表同步完成时间"),
        sa.Column("transit_sync_error", sa.Text(), nullable=True, comment="中转表同步出错信息"),
        *_common_columns(),
        *_common_constraints(),
        schema=SCHEMA,
    )
    op.create_index(
        "uq_safety_training_archives_archive_no",
        "training_archives",
        ["archive_no"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )
    op.create_index(
        "uq_safety_training_archives_employee_number",
        "training_archives",
        ["employee_number"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )
    op.create_index("ix_safety_training_archives_department", "training_archives", ["department"], unique=False, schema=SCHEMA)
    op.create_index("ix_safety_training_archives_overall_status", "training_archives", ["overall_status"], unique=False, schema=SCHEMA)

    op.create_table(
        "training_level_progress",
        sa.Column("archive_id", sa.Uuid(), nullable=False, comment="档案 id（training_archives.id，不建外键）"),
        sa.Column("level_code", sa.String(length=16), nullable=False, comment="级次（company/department/team）"),
        sa.Column("level_status", sa.String(length=16), nullable=False, comment="级次状态"),
        sa.Column("required_hours", sa.Integer(), nullable=False, comment="应修学时"),
        sa.Column("actual_hours", sa.Numeric(precision=5, scale=1), nullable=True, comment="实际学时（培训师确认后写入）"),
        sa.Column("training_start_date", sa.Date(), nullable=True, comment="培训开始日期"),
        sa.Column("training_end_date", sa.Date(), nullable=True, comment="培训结束日期（单日为空）"),
        sa.Column("level_started_date", sa.Date(), nullable=True, comment="本级开始日"),
        sa.Column("level_completed_date", sa.Date(), nullable=True, comment="本级完成日"),
        sa.Column("training_content_version", sa.String(length=32), nullable=True, comment="培训内容清单版本"),
        sa.Column("training_content_snapshot", sa.JSON(), nullable=True, comment="培训内容快照 [{item_no, text}]（建档时预置）"),
        sa.Column("trainer_confirmed_name", sa.String(length=64), nullable=True, comment="确认培训完成的培训师姓名"),
        sa.Column("trainer_confirmed_feishu_user_id", sa.String(length=128), nullable=True, comment="确认培训完成的培训师飞书 user_id"),
        sa.Column("trainer_confirmed_at", sa.DateTime(timezone=True), nullable=True, comment="培训师确认时间"),
        sa.Column("exam_session_no", sa.String(length=32), nullable=True, comment="考试场次号"),
        sa.Column("exam_token", sa.String(length=128), nullable=True, comment="一次性考试 token（绑定员工与场次）"),
        sa.Column("exam_bound_feishu_user_id", sa.String(length=128), nullable=True, comment="考试 token 绑定的员工飞书 user_id"),
        sa.Column("exam_score", sa.Numeric(precision=5, scale=1), nullable=True, comment="卷面得分"),
        sa.Column("exam_result", sa.String(length=16), nullable=True, comment="考核结果（合格/不合格）"),
        sa.Column("pass_score_version", sa.String(length=32), nullable=True, comment="合格线版本"),
        sa.Column("trainer_candidates", sa.JSON(), nullable=True, comment="班组级培训师候选 [{employee_number, name, position, source_rule}]"),
        *_common_columns(),
        *_common_constraints(),
        schema=SCHEMA,
    )
    op.create_index(
        "uq_safety_training_level_progress_archive_level",
        "training_level_progress",
        ["archive_id", "level_code"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )
    op.create_index(
        "uq_safety_training_level_progress_exam_token",
        "training_level_progress",
        ["exam_token"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("exam_token IS NOT NULL AND is_deleted = false"),
    )

    op.create_table(
        "training_content_items",
        sa.Column("level_code", sa.String(length=16), nullable=False, comment="级次"),
        sa.Column("item_no", sa.Integer(), nullable=False, comment="条目序号"),
        sa.Column("text", sa.Text(), nullable=False, comment="条目文字（清单原文）"),
        sa.Column("version", sa.String(length=32), nullable=False, comment="清单版本"),
        *_common_columns(),
        *_common_constraints(),
        schema=SCHEMA,
    )
    op.create_index(
        "uq_safety_training_content_items_level_item_version",
        "training_content_items",
        ["level_code", "item_no", "version"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )

    op.create_table(
        "dept_safety_officers",
        sa.Column("department_name", sa.String(length=64), nullable=False, comment="部门名（归一后）"),
        sa.Column("leader_name", sa.String(length=64), nullable=True, comment="部门负责人"),
        sa.Column("supervising_leader_name", sa.String(length=64), nullable=True, comment="分管领导"),
        sa.Column("safety_officer_name", sa.String(length=64), nullable=True, comment="分管安全员（空＝未配置，需补正）"),
        *_common_columns(),
        *_common_constraints(),
        schema=SCHEMA,
    )
    op.create_index(
        "uq_safety_dept_safety_officers_department",
        "dept_safety_officers",
        ["department_name"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )

    op.create_table(
        "archive_change_logs",
        sa.Column("archive_id", sa.Uuid(), nullable=True, comment="档案 id（配置类变更为空）"),
        sa.Column("entity", sa.String(length=32), nullable=False, comment="实体：archive/level_progress/dept_safety_officer/module_setting"),
        sa.Column("entity_id", sa.String(length=64), nullable=False, comment="实体 id：档案/进度行 id、部门名或设置键"),
        sa.Column("field_name", sa.String(length=64), nullable=False, comment="被修改的字段"),
        sa.Column("old_value", sa.Text(), nullable=True, comment="原值"),
        sa.Column("new_value", sa.Text(), nullable=True, comment="新值"),
        sa.Column("operator_type", sa.String(length=16), nullable=False, comment="操作人类型：user/system"),
        sa.Column("operator_name", sa.String(length=64), nullable=False, comment="操作人姓名（系统任务记「系统」）"),
        sa.Column("operator_user_id", sa.Uuid(), nullable=True, comment="操作人平台用户 id"),
        sa.Column("reason", sa.String(length=256), nullable=True, comment="修改原因"),
        sa.Column("changed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False, comment="变更时间"),
        *_common_columns(),
        *_common_constraints(),
        schema=SCHEMA,
    )
    op.create_index("ix_safety_archive_change_logs_archive_id", "archive_change_logs", ["archive_id"], unique=False, schema=SCHEMA)

    op.create_table(
        "module_settings",
        sa.Column("key", sa.String(length=64), nullable=False, comment="设置键"),
        sa.Column("value", sa.Text(), server_default="", nullable=False, comment="设置值（标量或 JSON 文本）"),
        sa.Column("description", sa.String(length=256), nullable=True, comment="说明"),
        *_common_columns(),
        *_common_constraints(),
        schema=SCHEMA,
    )
    op.create_index(
        "uq_safety_module_settings_key",
        "module_settings",
        ["key"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("is_deleted = false"),
    )

    _seed_training_content()
    _seed_department_officers()


def _seed_training_content() -> None:
    items = sa.table(
        "training_content_items",
        sa.column("id", sa.Uuid()),
        sa.column("level_code"),
        sa.column("item_no", sa.Integer()),
        sa.column("text"),
        sa.column("version"),
        schema=SCHEMA,
    )
    op.bulk_insert(
        items,
        [
            {
                "id": _seed_id("content", f"{level}:{item_no}:{TRAINING_CONTENT_VERSION}"),
                "level_code": level,
                "item_no": item_no,
                "text": text,
                "version": TRAINING_CONTENT_VERSION,
            }
            for level, texts in _TRAINING_CONTENT
            for item_no, text in enumerate(texts, start=1)
        ],
    )


def _seed_department_officers() -> None:
    officers = sa.table(
        "dept_safety_officers",
        sa.column("id", sa.Uuid()),
        sa.column("department_name"),
        sa.column("leader_name"),
        sa.column("supervising_leader_name"),
        sa.column("safety_officer_name"),
        schema=SCHEMA,
    )
    op.bulk_insert(
        officers,
        [
            {
                "id": _seed_id("dept_officer", department),
                "department_name": department,
                "leader_name": leader,
                "supervising_leader_name": supervisor,
                "safety_officer_name": safety_officer,
            }
            for department, leader, supervisor, safety_officer in _DEPARTMENT_OFFICERS
        ],
    )


def downgrade() -> None:
    # 旧安全模块的 20 张表不会重建：它们的定义只在基线迁移里，删除不可逆。
    for table in _NEW_TABLES:
        op.drop_table(table, schema=SCHEMA)
