"""厂级培训两级管理的请求体模型：批次创建/更新、一级名单（预览/补充/移出）、
考核题目（批次/部门二级）、二级转训记录更新、材料生成选项（评估表统计）。

与 api/factory_training.py 同名配套：api 只做 HTTP 层，请求体契约集中在这里，
类定义与拆包前保持逐字一致（前端契约不变）。
"""
from datetime import date as date_type
from datetime import datetime as dt_datetime
from typing import Any

from pydantic import BaseModel, Field


class Level1RosterPreviewBody(BaseModel):
    """通知页合成一级名单（不落库）：受训部门选「厂级」时调用。"""

    initiator_department: str = Field(..., description="发起（主办）部门")
    level1_all_departments: list[str] = Field(default_factory=list, description="全员参加一级的部门")
    include_roles: list[str] | None = Field(None, description="带出的角色分类（部门负责人/安全员/一级培训师）；null=全部三类")
    extras: list[dict[str, str]] | None = Field(
        None,
        description="手动补充的一级人员 [{employee_number,name}]；通知页关联培训执行批次后改勾选重算时带上",
    )
    exclusions: list[dict[str, Any]] | None = Field(
        None,
        description="手动移出的一级人员 [{employee_number,name,roles,reasons}]；通知页关联培训执行批次后改勾选重算时带上",
    )
    trainer_text: str | None = Field(None, max_length=256, description="授课人（培训师文本）；名单里的授课人不进一级名单")


class FactoryBatchCreateBody(BaseModel):
    year: int = Field(..., ge=2000, le=2100)
    plan_item_id: str | None = Field(None, max_length=36, description="关联的年度计划明细 ID（厂级计划明细发起执行时必带）")
    include_roles: list[str] | None = Field(None, description="一级名单带出的角色分类；null=全部三类")
    subject: str = Field(..., max_length=256)
    trainer_text: str | None = Field(
        None,
        max_length=256,
        description="培训师（授课人）：缺省取年度计划明细的「培训师」列，传空串表示这场没有授课人",
    )
    initiator_department: str = Field(..., max_length=128)
    level1_date: date_type | None = None
    level1_time_start: str | None = Field(
        None, max_length=16,
        description="一级面授开始时间 HH:mm（2026-12-23：计划培训方式含面授时可选；空=材料按默认 08:00 推算）",
    )
    level1_time_end: str | None = Field(
        None, max_length=16,
        description="一级面授结束时间 HH:mm（选了开始时间时按计划课时自动算出，可手动微调；空=生成时按课时推）",
    )
    level1_self_study_dates: list[date_type] | None = Field(
        None,
        description="双模式（面授+自学）的一级自学时间 [开始,结束] ISO 日期（2026-12-23）：不触发场次功能，只写进材料",
    )
    level1_all_departments: list[str] = Field(default_factory=list)
    remark: str | None = Field(None, max_length=512)


class FactoryBatchUpdateBody(BaseModel):
    year: int | None = Field(None, ge=2000, le=2100)
    include_roles: list[str] | None = None
    subject: str | None = Field(None, max_length=256)
    trainer_text: str | None = Field(
        None, max_length=256, description="培训师（授课人）；变化后重算名单快照"
    )
    initiator_department: str | None = Field(None, max_length=128)
    level1_date: date_type | None = None
    level1_time_start: str | None = Field(
        None, max_length=16, description="一级面授开始时间 HH:mm；传空串=清除（材料回落默认 08:00 推算）",
    )
    level1_time_end: str | None = Field(
        None, max_length=16, description="一级面授结束时间 HH:mm；传空串=清除（生成时按课时推）",
    )
    level1_self_study_dates: list[date_type] | None = Field(
        None, description="双模式的一级自学时间 [开始,结束] ISO 日期；传空列表=清除",
    )
    level1_all_departments: list[str] | None = None
    status: str | None = Field(None, max_length=16)
    remark: str | None = Field(None, max_length=512)
    assessment_method: str | None = Field(
        None,
        max_length=16,
        description="这场培训实际的考核方式：问答 / 笔试 / 空串（不出考核材料）；传 null = 回到跟随年度计划",
    )
    training_purpose: str | None = Field(
        None, max_length=2000, description="培训目的（厂级一级输入，各部门二级复用；写入问答实操/评估材料——通知/签到表模板本身没有这个项目）",
    )


class Level1ExtrasBody(BaseModel):
    extras: list[dict[str, str]] = Field(default_factory=list, description="[{employee_number,name}]")


class Level1ExclusionsBody(BaseModel):
    # 一行就是名单里那一行：roles / reasons 是列表，留着给「已移出」列表展示
    exclusions: list[dict[str, Any]] = Field(
        default_factory=list,
        description="手动移出的一级人员 [{employee_number,name,department,roles,reasons}]，传全量名单",
    )


class BatchQuestionsBody(BaseModel):
    """批次的考核题目（一级材料与考核矩阵共用的一套题）。"""

    questions: list[dict[str, Any]] = Field(
        default_factory=list,
        description="[{type,question,options,answer,score,source}]；题干为空的行丢弃，传空列表=清除",
    )


class RecordQuestionsBody(BaseModel):
    """一个部门二级转训的考核题目（按部门存）。

    questions 传列表 = 存这个部门自己的那套（空列表 = 明确清空，考题区空白手写/不出试卷）；
    不传（null）= 回到用批次（一级）那套。生成二级材料时没自选的部门用批次那套题。
    """

    questions: list[dict[str, Any]] | None = Field(
        None,
        description="null=回到跟随批次那套；列表=存这套（题干为空的行丢弃，空列表=明确清空）",
    )


class FullScoreNamesBody(BaseModel):
    """问答实操记录表的满分名单（12-16 用户「满分设置」：选中的人恒满分、算进优秀人数、不参与随机）。"""

    names: list[str] = Field(
        default_factory=list,
        description="恒满分的人员姓名，传全量名单；不在本场参训名单里的人丢弃，传空列表=清除",
    )


class FactoryRecordUpdateBody(BaseModel):
    trainers: list[dict[str, str]] | None = Field(
        None,
        description="二级培训师 [{employee_number,name,role}]，须已参加一级培训；传空列表=清除",
    )
    # 兼容旧前端的单人写法：只传工号时同步进培训师列表
    trainer_employee_number: str | None = Field(None, max_length=32)
    trainer_name: str | None = Field(None, max_length=64)
    training_date: date_type | None = None
    trainees: list[dict[str, str]] | None = None
    status: str | None = Field(None, max_length=16)
    session_name: str | None = Field(
        None, max_length=64, description="场次名称（改名用）；空串=改回默认场次"
    )


class DeptSessionRow(BaseModel):
    """登记弹窗「培训场次」的一行：一个场次（带 record_id=改已有场，不带=新建）。

    参训人员来源（2026-12-22 起标签与单独点人可混合，取并集）：classification_tags 非空 =
    按标签快照该场名单；manual_employee_numbers 非空 = 从该部门名单点选的人；两者都空 = 全量
    （该部门培训名单在册在职在岗人员，剔一级∪授课人）。
    """

    record_id: str | None = Field(None, max_length=36, description="已有记录 ID；空=新建场次")
    session_name: str | None = Field(
        None, max_length=64, description="场次名称；空=默认场次（多场时由服务端自动命名「第一批」…）"
    )
    training_date: date_type | None = Field(None, description="该场转训日期；不得早于一级培训日期")
    time_start: str | None = Field(
        None, max_length=16,
        description="该场面授开始时间 HH:mm（2026-12-23：培训方式含面授时可选；纯自学不用；传空串=清除）",
    )
    time_end: str | None = Field(
        None, max_length=16,
        description="该场面授结束时间 HH:mm（选了开始时间时按计划课时自动算出，可手动微调；传空串=清除）",
    )
    classification_tags: list[str] | None = Field(
        None, description="按分类拉人的标签名列表；非空=按标签快照名单，空=全量人员"
    )
    manual_employee_numbers: list[str] | None = Field(
        None, description="单独点选的工号列表（与 classification_tags 取并集；两者都空=全量人员）"
    )
    status: str | None = Field(None, max_length=16, description="待转训/已完成；空=保持原值（新建=待转训）")


class DeptSessionsSyncBody(BaseModel):
    """一个部门的全部场次一次性保存（增/改/删都在这份列表里表达）。"""

    department: str = Field(..., min_length=1, max_length=128, description="转训部门")
    trainers: list[dict[str, str]] | None = Field(
        None,
        description="二级培训师 [{employee_number,name,role}]（部门级，套用到提交的全部场次）；须已参加一级培训",
    )
    self_study_dates: list[date_type] | None = Field(
        None,
        description="双模式部门级自学时间 [开始,结束] ISO 日期（2026-12-23）：套用到操作人可见的全部场次；"
                    "只写进材料、不触发任何功能；传空列表=清除",
    )
    sessions: list[DeptSessionRow] = Field(
        default_factory=list, description="该部门提交后的全量场次列表；列表外已有的场次会被删除"
    )
    opened_at: dt_datetime | None = Field(
        None,
        description="弹窗打开时该部门场次的最新 updated_at（乐观锁）：保存时发现场次在此之后被改过则 422",
    )


class EvaluationStatsBody(BaseModel):
    """效果评估表统计（口径同 SOP 全套材料）：不合格恒 0，优秀+合格=参加考核。"""

    actual_count: int = Field(0, ge=0, description="实到人数")
    exam_count: int = Field(0, ge=0, description="参加考核人数")
    excellent_count: int = Field(0, ge=0, description="优秀人数")
    qualified_count: int = Field(0, ge=0, description="合格人数")


class RecordMaterialsBody(BaseModel):
    """单部门生成材料的可选项；不带请求体 = 评估表按默认口径预填（全员实到）。"""

    blank: bool = Field(False, description="True=效果评估表统计区留空（不预填）")
    evaluation_stats: EvaluationStatsBody | None = Field(
        None, description="评估表统计；缺省按默认口径预填"
    )


class BatchMaterialsBody(BaseModel):
    """整批打包的可选项；不带请求体 = 各部门评估表按默认口径预填。"""

    blank: bool = Field(False, description="True=所有部门的效果评估表统计区留空")
    evaluation_stats: dict[str, EvaluationStatsBody] | None = Field(
        None, description="按部门名给统计；没给的部门按默认口径预填"
    )
