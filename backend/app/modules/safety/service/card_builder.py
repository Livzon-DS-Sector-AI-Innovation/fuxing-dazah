"""档案 → 卡片：发送和处理按钮时按档案当下的状态生成卡片内容。纯映射，不连库不连网。"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from app.core.time import APP_TZ
from app.modules.safety.constants import (
    AUDIENCE_ACCOUNT_FIELDS,
    CARD_CERT_RESULT,
    CARD_CORRECTION,
    CARD_EXAM_INVITE,
    CARD_EXAM_RESULT,
    CARD_FINAL,
    CARD_NAMES,
    CARD_NOTICE,
    CARD_RESULT,
    CARD_SIGN,
    CARD_TASK,
    CARD_TEAM_CONFIRM,
    CARD_TRAINER_NOTICE,
    CARD_WELCOME,
    CARD_WORK_CERT,
    LEVEL_NAMES,
    LEVEL_REQUIRED_HOURS,
    SIGN_LEVEL_WORK_CERT,
    SIGN_ROLE_NAMES,
    Level,
)
from app.modules.safety.feishu.cards import (
    cert_result_card,
    correction_card,
    exam_invite_card,
    exam_result_card,
    final_review_card,
    notice_card,
    record_deep_link,
    result_card,
    sign_card,
    sign_card_captured,
    task_card,
    team_confirm_card,
    team_confirmed_card,
    trainer_notice_card,
    welcome_card,
    work_cert_card,
    work_cert_card_captured,
)
from app.modules.safety.feishu.client import FeishuError
from app.modules.safety.models import (
    CardDelivery,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service.config import SafetySettings
from app.modules.safety.service.exam_flow import exam_link
from app.modules.safety.service.progress import (
    content_items,
    employee_can_open_archive,
    level_row,
    trainer_name,
)

SEND_ACTION = "发卡片消息"


def resolve_recipient(delivery: CardDelivery, archive: TrainingArchive) -> str | None:
    """这张卡发给谁。

    结果卡在入队时就定好了收件人（写在卡片参数里）；其余的按档案当下的账号解析，
    解析不到返回 None（无法触达）。
    """
    recipient = (delivery.payload or {}).get("recipient")
    if recipient:
        return str(recipient)
    field = AUDIENCE_ACCOUNT_FIELDS.get(delivery.audience)
    if field is None:
        raise FeishuError(SEND_ACTION, None, f"不认识的受众：{delivery.audience}")
    return getattr(archive, field) or None


def progress_row_link(archive: TrainingArchive, settings: SafetySettings) -> str | None:
    """进度总表那一行的链接（给看得见整张表的人用：安环科、培训师）。"""
    record_id = archive.transit_progress_record_id
    if not record_id or not settings.transit_ready:
        return None
    return record_deep_link(
        settings.bitable_app_token, settings.bitable_table_ids["progress"], record_id
    )


def archive_link(archive: TrainingArchive, settings: SafetySettings) -> str | None:
    """员工本人用的「查看我的档案」：那一行已经存在，且本人打得开它
    （做过权限初始化的，要已经给他授过权——没授权时点了也打不开）。"""
    if not employee_can_open_archive(archive, settings):
        return None
    return progress_row_link(archive, settings)


def welcome_card_for(archive: TrainingArchive, settings: SafetySettings) -> dict[str, Any]:
    return welcome_card(
        name=archive.name,
        required_hours=LEVEL_REQUIRED_HOURS,
        trainers={
            Level.COMPANY: archive.company_trainer_name,
            Level.DEPARTMENT: archive.department_trainer_name,
            Level.TEAM: archive.team_trainer_name,
        },
        archive_url=archive_link(archive, settings),
    )


def task_card_for(
    delivery: CardDelivery,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    *,
    notice: str | None = None,
) -> dict[str, Any]:
    return task_card(
        level_status=row.level_status,
        employee=archive.name,
        department=archive.department,
        position=archive.position,
        level=Level(row.level_code),
        items=content_items(row),
        required_hours=row.required_hours,
        token=str(delivery.id),
        start_date=row.training_start_date,
        end_date=row.training_end_date,
        actual_hours=row.actual_hours,
        notice=notice,
    )


def notice_card_for(
    delivery: CardDelivery,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    *,
    acknowledged_at: datetime | None = None,
) -> dict[str, Any]:
    if row.training_start_date is None:
        raise FeishuError(
            SEND_ACTION, None, f"「{row.level_code}」还没约课，发不出上课通知"
        )
    return notice_card(
        name=archive.name,
        level=Level(row.level_code),
        items=content_items(row),
        required_hours=row.required_hours,
        start_date=row.training_start_date,
        end_date=row.training_end_date,
        token=str(delivery.id),
        acknowledged_at=acknowledged_at,
    )


def result_card_for(delivery: CardDelivery) -> dict[str, Any]:
    payload = delivery.payload or {}
    lines = [str(line) for line in payload.get("lines") or []]
    return result_card(str(payload.get("title") or "处理结果"), lines)


def _invite_snapshot(
    delivery: CardDelivery,
) -> tuple[Level, dict[str, Any], int, int, str | None]:
    """从卡片参数解出邀请卡的公共快照：(级次, 卷信息, 合格线, 剩余次数, last_line)。"""
    if not delivery.level_code:
        raise FeishuError(SEND_ACTION, None, "考试邀请卡没有级次")
    payload = delivery.payload or {}
    paper = payload.get("paper")
    if not isinstance(paper, dict):
        raise FeishuError(SEND_ACTION, None, "考试邀请卡缺少场次参数")
    level = Level(delivery.level_code)
    pass_score = int(payload.get("pass_score") or 0)
    remaining = int(payload.get("remaining") or payload.get("retake_limit") or 0)
    last_line = str(payload["last_line"]) if payload.get("last_line") else None
    return level, paper, pass_score, remaining, last_line


def exam_invite_card_for(delivery: CardDelivery, archive: TrainingArchive) -> dict[str, Any]:
    """考试邀请卡：参数在发起考试时快照进卡片参数（token、卷信息、合格线、剩余次数）。"""
    level, paper, pass_score, remaining, last_line = _invite_snapshot(delivery)
    token = str((delivery.payload or {}).get("token") or "")
    if not token or not paper.get("url"):
        raise FeishuError(SEND_ACTION, None, "考试邀请卡缺少场次参数，发不出去")
    return exam_invite_card(
        name=archive.name,
        level=level,
        paper_title=str(paper.get("title") or ""),
        question_count=int(paper.get("question_count") or 0),
        total_score=float(paper.get("total_score") or 0.0),
        pass_score=pass_score,
        retake_limit=remaining,
        exam_url=exam_link(str(paper["url"]), token),
        last_line=last_line,
    )


def exam_invite_answered_card_for(
    delivery: CardDelivery,
    archive: TrainingArchive,
    score: Decimal,
    result_text: str,
    answered_at: datetime,
) -> dict[str, Any]:
    """邀请卡的「已作答」形态：同一张卡原地更新，按钮换成作答结果。"""
    level, paper, pass_score, remaining, _last_line = _invite_snapshot(delivery)
    answered_at_text = answered_at.astimezone(APP_TZ).strftime("%H:%M")
    return exam_invite_card(
        name=archive.name,
        level=level,
        paper_title=str(paper.get("title") or ""),
        question_count=int(paper.get("question_count") or 0),
        total_score=float(paper.get("total_score") or 0.0),
        pass_score=pass_score,
        retake_limit=remaining,
        exam_url="",
        answered_line=f"已作答（{answered_at_text}）：{score:g} 分，{result_text}。成绩卡另行发到手机。",
    )


def exam_result_card_for(delivery: CardDelivery, archive: TrainingArchive) -> dict[str, Any]:
    """成绩卡：分数、结果与下一步都在取分时写进了卡片参数。"""
    if not delivery.level_code:
        raise FeishuError(SEND_ACTION, None, "成绩卡没有级次")
    payload = delivery.payload or {}
    return exam_result_card(
        name=archive.name,
        level=Level(delivery.level_code),
        paper_title=str(payload.get("paper_title") or ""),
        score=float(payload.get("score") or 0.0),
        result_text=str(payload.get("result") or ""),
        next_line=str(payload.get("next_line") or ""),
    )


def correction_card_for(
    delivery: CardDelivery, archive: TrainingArchive, settings: SafetySettings
) -> dict[str, Any]:
    """待补正卡：标题与说明在入队时就写进了卡片参数，发送时补上进度总表那一行的链接。"""
    payload = delivery.payload or {}
    lines = [str(line) for line in payload.get("lines") or []]
    title = str(payload.get("title") or CARD_NAMES[CARD_CORRECTION])
    return correction_card(title, lines, progress_row_link(archive, settings))


def team_confirm_card_for(
    delivery: CardDelivery,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    *,
    notice: str | None = None,
) -> dict[str, Any]:
    if archive.team_trainer_name:  # 已经确认过：只显示结果
        return team_confirmed_card(
            employee=archive.name,
            department=archive.department,
            trainer=archive.team_trainer_name,
            account_missing=not archive.team_trainer_feishu_user_id,
        )
    return team_confirm_card(
        employee=archive.name,
        department=archive.department,
        team=archive.team,
        position=archive.position,
        candidates=row.trainer_candidates or [],
        token=str(delivery.id),
        notice=notice,
    )


#: 跟着某一级状态走的卡：都要有那一级的进度行
LEVEL_CARDS = (CARD_TASK, CARD_NOTICE, CARD_TEAM_CONFIRM)


def card_for_row(
    delivery: CardDelivery,
    archive: TrainingArchive,
    row: TrainingLevelProgress,
    *,
    notice: str | None = None,
    acknowledged_at: datetime | None = None,
) -> dict[str, Any]:
    """任务卡、上课通知卡、班组级确认卡：按这一级当下的状态生成（发卡与按钮点过之后共用）。"""
    if delivery.card_type == CARD_TASK:
        return task_card_for(delivery, archive, row, notice=notice)
    if delivery.card_type == CARD_TEAM_CONFIRM:
        return team_confirm_card_for(delivery, archive, row, notice=notice)
    return notice_card_for(
        delivery, archive, row, acknowledged_at=acknowledged_at
    )


def build_card(
    delivery: CardDelivery,
    archive: TrainingArchive,
    levels: list[TrainingLevelProgress],
    settings: SafetySettings,
) -> dict[str, Any]:
    """按出口行与档案当下的状态生成卡片；生成不了抛 FeishuError（不外呼，记一次失败）。"""
    if delivery.card_type == CARD_WELCOME:
        return welcome_card_for(archive, settings)
    if delivery.card_type in LEVEL_CARDS:
        row = level_row(levels, delivery.level_code)
        if row is None:
            raise FeishuError(SEND_ACTION, None, f"档案没有「{delivery.level_code}」级的进度行")
        payload = delivery.payload or {}
        notice = str(payload.get("notice") or "") or None  # 催办重发的「已等待」行
        return card_for_row(delivery, archive, row, notice=notice)
    if delivery.card_type == CARD_EXAM_INVITE:
        return exam_invite_card_for(delivery, archive)
    if delivery.card_type == CARD_EXAM_RESULT:
        return exam_result_card_for(delivery, archive)
    if delivery.card_type == CARD_RESULT:
        return result_card_for(delivery)
    if delivery.card_type == CARD_CORRECTION:
        return correction_card_for(delivery, archive, settings)
    if delivery.card_type == CARD_SIGN:
        return sign_card_for(delivery, archive, settings)
    if delivery.card_type == CARD_WORK_CERT:
        return work_cert_card_for(delivery, archive, settings, levels)
    if delivery.card_type == CARD_FINAL:
        return final_card_for(delivery, archive)
    if delivery.card_type == CARD_CERT_RESULT:
        return cert_result_card_for(delivery, archive, settings)
    if delivery.card_type == CARD_TRAINER_NOTICE:
        return trainer_notice_card_for(delivery, archive)
    raise FeishuError(SEND_ACTION, None, f"不认识的卡片类型：{delivery.card_type}")


# ── 签字卡（M4）──


def _sign_link(settings: SafetySettings, payload: dict[str, Any]) -> str:
    """签字表那一行的深链；行没建出来时这张卡发不出去（不该发生，建行成功才排卡）。"""
    record_id = str(payload.get("record_id") or "")
    sign_table = settings.bitable_table_ids.get("sign") or ""
    if not record_id or not sign_table:
        raise FeishuError(SEND_ACTION, None, "签字卡缺少签字表行，发不出去")
    return record_deep_link(settings.bitable_app_token, sign_table, record_id)


def _sign_labels(level_code: str, sign_role: str) -> tuple[str, str]:
    """（级次显示名, 签字栏显示名）；上岗证点的级次显示「上岗证」。"""
    level_label = (
        "上岗证"
        if level_code == SIGN_LEVEL_WORK_CERT
        else LEVEL_NAMES[Level(level_code)]
    )
    return level_label, SIGN_ROLE_NAMES.get(sign_role, sign_role)


def sign_card_for(
    delivery: CardDelivery, archive: TrainingArchive, settings: SafetySettings
) -> dict[str, Any]:
    """签字卡／退回卡：参数在排卡时快照（签字点、被退回的原因）。"""
    payload = delivery.payload or {}
    level_code = str(payload.get("level_code") or delivery.level_code or "")
    sign_role = str(payload.get("sign_role") or "")
    if not sign_role:
        raise FeishuError(SEND_ACTION, None, "签字卡缺少签字点参数")
    level_label, role_label = _sign_labels(level_code, sign_role)
    reason = str(payload.get("reason") or "") or None
    notice = str(payload.get("notice") or "") or None  # 催办重发的「已等待」行
    return sign_card(
        employee=archive.name,
        level_label=level_label,
        role_label=role_label,
        link=_sign_link(settings, payload),
        reason=reason,
        notice=notice,
    )


def sign_card_captured_for(
    delivery: CardDelivery, archive: TrainingArchive, *, signed_at_text: str
) -> dict[str, Any]:
    """签字卡·已取证（原地更新）：绿卡、无按钮（验收第 3 条，M5 补做）。"""
    payload = delivery.payload or {}
    level_code = str(payload.get("level_code") or delivery.level_code or "")
    sign_role = str(payload.get("sign_role") or "")
    level_label, role_label = _sign_labels(level_code, sign_role)
    return sign_card_captured(
        employee=archive.name,
        level_label=level_label,
        role_label=role_label,
        signed_at=signed_at_text,
    )


def work_cert_card_for(
    delivery: CardDelivery,
    archive: TrainingArchive,
    settings: SafetySettings,
    levels: list[TrainingLevelProgress],
) -> dict[str, Any]:
    """上岗证卡（部门经理）：培训师、起止日期、三级考核结果在排卡时快照进参数。"""
    payload = delivery.payload or {}
    trainers_line = str(payload.get("trainers_line") or "")
    period_line = str(payload.get("period_line") or "")
    results_line = str(payload.get("results_line") or "")
    notice = str(payload.get("notice") or "") or None  # 催办重发的「已等待」行
    if not trainers_line:
        # 兜底从档案现取（正常不会走到：排卡时已快照）
        names = [
            trainer_name(archive, row)
            for row in sorted(levels, key=lambda item: item.level_code)
        ]
        trainers_line = "、".join(name for name in names if name)
    return work_cert_card(
        employee=archive.name,
        department=archive.department,
        position=archive.position,
        trainers_line=trainers_line,
        period_line=period_line,
        results_line=results_line,
        link=_sign_link(settings, payload),
        notice=notice,
    )


def work_cert_card_captured_for(
    delivery: CardDelivery, archive: TrainingArchive, *, signed_at_text: str
) -> dict[str, Any]:
    """上岗证卡·已取证（原地更新）：绿卡、无按钮（M5 顺手修 4）。"""
    return work_cert_card_captured(employee=archive.name, signed_at=signed_at_text)


def final_card_for(delivery: CardDelivery, archive: TrainingArchive) -> dict[str, Any]:
    """终审卡：三级进度、签字存证汇总与在册异常在排卡时快照；带「确认归档」按钮。"""
    payload = delivery.payload or {}
    return final_review_card(
        employee=archive.name,
        archive_no=archive.archive_no,
        levels_line=str(payload.get("levels_line") or ""),
        signs_line=str(payload.get("signs_line") or ""),
        issues_lines=list(payload.get("issues_lines") or []),
        token=str(delivery.id),
    )


def cert_result_card_for(
    delivery: CardDelivery, archive: TrainingArchive, settings: SafetySettings
) -> dict[str, Any]:
    """员工结果卡：批准上岗日期与进度总表那一行的链接在排卡时快照。"""
    payload = delivery.payload or {}
    approved_date = str(payload.get("approved_date") or "")
    record_id = str(archive.transit_progress_record_id or "")
    progress_table = settings.bitable_table_ids.get("progress") or ""
    view_link = (
        record_deep_link(settings.bitable_app_token, progress_table, record_id)
        if record_id and progress_table
        else ""
    )
    return cert_result_card(
        employee=archive.name, approved_date=approved_date, view_link=view_link
    )


def trainer_notice_card_for(delivery: CardDelivery, archive: TrainingArchive) -> dict[str, Any]:
    """归档通知（培训师）：负责的级次在排卡时快照。"""
    payload = delivery.payload or {}
    return trainer_notice_card(
        employee=archive.name, levels_line=str(payload.get("levels_line") or "")
    )
