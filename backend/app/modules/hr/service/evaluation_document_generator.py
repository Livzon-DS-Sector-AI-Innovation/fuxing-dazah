"""培训效果评估表 Word 文档生成器 — 基于 {标记} 模板（模板可由用户自维护）。

模板标记清单见 training_template_registry（键 training_evaluation）。
培训信息栏（内容/日期/课时/方式/培训师/对象/考核方式）没填的项写「—」，与培训通知、签到表同口径；
培训方式是纯自学时培训师格同样写「—」（授课人是面授才有的，判定与通知共用一处）。
统计类标记未提供数据时写空（培训后手填）；参与率与合格率都为空时整句评价隐藏。
"""

from datetime import date, datetime
from io import BytesIO

from docx import Document
from pydantic import BaseModel, Field

from app.modules.hr.docx_dates import format_doc_date
from app.modules.hr.docx_markers import clear_unused_markers, replace_markers
from app.modules.hr.service.notification_document_generator import trainer_cell_text
from app.modules.hr.template_utils import find_hr_template_bytes


class TrainingEvaluationInput(BaseModel):
    subject: str = Field(..., max_length=256, description="培训主题")
    training_date: date | None = Field(default=None)
    # 培训时间全文（2026-12-23 培训时间规则：自学区间/面授钟点/双模式两段）：设置时
    # 「实施日期」原样写入、与通知/签到表同一份文本；缺省回落只写培训日期（旧口径）
    date_text: str | None = Field(default=None, max_length=256)
    training_time_start: str | None = Field(default=None, max_length=32)
    training_time_end: str | None = Field(default=None, max_length=32)
    duration_hours: float | None = Field(default=None)
    training_method: str | None = Field(default=None, max_length=32)
    trainer: str | None = Field(default=None, max_length=64)
    trainee_names: list[str] = Field(default_factory=list)
    assessment_method: str | None = Field(default=None, max_length=32)
    department: str | None = Field(default=None, max_length=64, description="培训部门（培训对象以「x部门 + 群体词」展示）")
    trainee_group: str | None = Field(default=None, max_length=512, description="培训对象群体词（缺省「全体成员」；SOP 总表材料传「全体员工及「参训部门」培训师」拼接文案，可超百字）")
    # 培训对象全文：提供时原样写入，不再按「部门 + 群体词」拼、不附人数
    # （厂级一级培训：发起部门、勾选部门全体员工，及其余部门带出的角色）
    trainee_target: str | None = Field(default=None, max_length=512)
    training_purpose: str | None = Field(default=None, max_length=2000, description="培训目的（写入材料；登记表/厂级一级输入，二级复用）")
    # Post-training fields
    expected_count: int | None = Field(default=None, description="应到人数（模板标记 {部门总人数}）")
    actual_count: int | None = Field(default=None, description="实到人数（模板标记 {参与人数}）")
    absent_count: int | None = Field(default=None)
    sick_leave: int | None = Field(default=None)
    personal_leave: int | None = Field(default=None)
    maternity_leave: int | None = Field(default=None)
    exam_count: int | None = Field(default=None, description="参加考核人数（模板标记 {参加考核人数}）")
    excellent_count: int | None = Field(default=None)
    qualified_count: int | None = Field(default=None)
    unqualified_count: int | None = Field(default=None)
    participation_rate: str | None = Field(default=None, max_length=16)
    pass_rate: str | None = Field(default=None, max_length=16)
    conclusion: str | None = Field(default=None, max_length=1024)
    organizer: str | None = Field(default=None, max_length=64)
    organizer_date: date | None = Field(default=None)


# 模板 row15 的评价句原文（参与率与合格率都缺时整句替换为空）
_RATE_SENTENCE = (
    "参训人员参与率{#考核统计}{答题参与率}{/考核统计}，"
    "合格率{#考核统计}{答题及格率}{/考核统计}，达到培训效果。"
)


def _compute_hours(start: str | None, end: str | None) -> str:
    if not start or not end:
        return ""
    try:
        s = datetime.strptime(start, "%H:%M")
        e = datetime.strptime(end, "%H:%M")
        diff = (e - s).total_seconds() / 3600
        if diff <= 0:
            return ""
        rounded = round(diff * 2) / 2
        return f"{int(rounded)}h" if rounded == int(rounded) else f"{rounded}h"
    except ValueError:
        return ""


def _dash(text: str | None) -> str:
    """培训信息栏没填的项写横杠，导出的评估表不留空白格（与培训通知/签到表同口径）.

    只用于培训信息栏；统计区（应到/实到/考核结果等）没数据时仍留空，培训后手填。
    """
    return text if text and text.strip() else "—"


def _num(value: int | None) -> str:
    return "" if value is None else str(value)


def generate_training_evaluation(
    data: TrainingEvaluationInput,
    template_bytes: bytes | None = None,
) -> BytesIO:
    """Generate evaluation form from template (marker-based)."""
    raw = template_bytes or find_hr_template_bytes("training_evaluation")
    doc = Document(BytesIO(raw))

    # 实施日期：调用方给了培训时间全文（2026-12-23：自学区间/面授钟点/双模式两段）就原样写，
    # 与通知/签到表同一份文本；缺省回落只写培训日期（旧口径）
    date_str = (getattr(data, "date_text", None) or "").strip() or format_doc_date(data.training_date)
    hours_str = _compute_hours(data.training_time_start, data.training_time_end)
    if not hours_str and data.duration_hours:
        h = data.duration_hours
        hours_str = f"{int(h)}h" if h == int(h) else f"{h}h"

    # 培训对象：调用方给了全文就原样写；否则「x部门 + 群体词」（缺省群体词=全体成员）
    target = (getattr(data, "trainee_target", None) or "").strip()
    group = (getattr(data, "trainee_group", None) or "").strip() or "全体成员"
    if target:
        people = target
    elif data.department:
        people = f"「{data.department}」{group}"
        if data.trainee_names:
            people += f"（{len(data.trainee_names)}人）"
    else:
        people = "、".join(data.trainee_names) if data.trainee_names else ""

    mapping = {
        "{培训内容}": _dash(data.subject),
        "{培训目的}": _dash(data.training_purpose),
        "{实施日期}": _dash(date_str),
        "{课时}": _dash(hours_str),
        "{培训方式}": _dash(data.training_method),
        "{授课单位_培训师}": trainer_cell_text(data.training_method, data.trainer),
        "{培训对象}": _dash(people),
        "{考核方式}": _dash(data.assessment_method),
        # 统计区：没数据写空（培训后手填），不划线
        "{部门总人数}": _num(data.expected_count),
        "{参与人数}": _num(data.actual_count),
        "{事假}": _num(data.personal_leave),
        "{病假}": _num(data.sick_leave),
        "{产假}": _num(data.maternity_leave),
        "{参加考核人数}": _num(data.exam_count),
        "{优秀人数}": _num(data.excellent_count),
        "{合格人数}": _num(data.qualified_count),
        "{不合格人数}": _num(data.unqualified_count),
    }
    if data.participation_rate or data.pass_rate:
        mapping["{答题参与率}"] = data.participation_rate or ""
        mapping["{答题及格率}"] = data.pass_rate or ""
    else:
        # 两个比率都没有：整句评价隐藏（模板措辞被用户改过时句子键失配，
        # 退化为标记清空后的原句残留，可接受）
        mapping[_RATE_SENTENCE] = ""
    # 长标记优先（句子键包含比率标记，必须先替换）
    mapping = dict(sorted(mapping.items(), key=lambda kv: -len(kv[0])))
    replace_markers(doc, mapping)
    clear_unused_markers(doc)

    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
