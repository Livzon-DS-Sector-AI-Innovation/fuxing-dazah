"""飞书卡片 JSON 2.0 的构建函数：纯函数，不连库不连网。

全部卡片开启多次更新（update_multi），之后才能用更新接口原地改卡片。
回调按钮的 value 与 behaviors 双写同值：新卡片读 behaviors，事件回传的是旧式 value。

表单写法是 2026-12-07 真机验证过的：控件放进 form 容器，按钮 form_action_type=submit；
普通按钮的回调不回传 name，只能按 value 里的动作名路由；表单不放「重置」按钮
（它不能带回调）；二次确认弹窗只对提交按钮生效。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.core.time import APP_TZ
from app.modules.safety.constants import (
    ACTION_ACK,
    ACTION_ASSIGN_TEAM,
    ACTION_COMPLETE,
    ACTION_CONFIRM_ARCHIVE,
    ACTION_CONFIRM_TEAM,
    ACTION_SCHEDULE,
    LEVEL_COMPLETED,
    LEVEL_NAMES,
    LEVEL_ORDER,
    LEVEL_PENDING_EXAM,
    LEVEL_PENDING_RESULT,
    LEVEL_PENDING_RETAKE,
    LEVEL_PENDING_SIGN,
    LEVEL_TRAINING,
    Level,
)

#: 中转表所在的飞书租户域名（开发与正式应用同租户）
FEISHU_BASE_DOMAIN = "j0eukrlohu.feishu.cn"
_RECORD_URL = f"https://{FEISHU_BASE_DOMAIN}/base/{{app_token}}?table={{table_id}}&record={{record_id}}"

CARD_SCHEMA = "2.0"


def record_deep_link(app_token: str, table_id: str, record_id: str) -> str:
    """多维表格某一行记录的深链（手机端可直达）。"""
    return _RECORD_URL.format(app_token=app_token, table_id=table_id, record_id=record_id)


def plain_text(content: str) -> dict[str, Any]:
    return {"tag": "plain_text", "content": content}


def markdown(content: str) -> dict[str, Any]:
    return {"tag": "markdown", "content": content}


def divider() -> dict[str, Any]:
    return {"tag": "hr"}


def envelope(
    title: str, elements: Sequence[dict[str, Any]], *, template: str = "blue"
) -> dict[str, Any]:
    """卡片 2.0 根结构：开启多次更新，带标题色。"""
    return {
        "schema": CARD_SCHEMA,
        "config": {"update_multi": True, "width_mode": "fill"},
        "header": {
            "title": plain_text(title),
            "template": template,
        },
        "body": {"elements": list(elements)},
    }


def callback_button(
    text: str, *, value: Mapping[str, str], button_type: str = "default"
) -> dict[str, Any]:
    """点击后产生卡片回调的按钮。value 只放字符串，回传时用于路由。"""
    payload = dict(value)
    return {
        "tag": "button",
        "text": plain_text(text),
        "type": button_type,
        "value": payload,
        "behaviors": [{"type": "callback", "value": payload}],
    }


def url_button(text: str, url: str) -> dict[str, Any]:
    """点击后打开链接的按钮。"""
    return {
        "tag": "button",
        "text": plain_text(text),
        "type": "default",
        "behaviors": [{"type": "open_url", "default_url": url}],
    }


def exam_invite_card(
    *,
    name: str,
    level: Level,
    paper_title: str,
    question_count: int,
    total_score: float,
    pass_score: int,
    retake_limit: int,
    exam_url: str,
    answered_line: str | None = None,
    last_line: str | None = None,
) -> dict[str, Any]:
    """考试邀请卡（员工）：卷名、题量、满分、合格线、补考机会与「开始考试」跳转按钮。

    链接只带一次性 token（发起时已拼好），提示仅限本人作答。`last_line` 非空是补考卡
    （带上次成绩）；`answered_line` 非空是「已作答」形态：按钮换成作答结果，不能再点。
    `retake_limit` 实际传「还剩几次」。
    """
    level_name = LEVEL_NAMES[level]
    head = [
        f"**{name}**，{level_name}培训已完成，现在进行**{level_name}安全考试**。",
        "",
        f"**试卷**：{paper_title}",
        f"**题量**：{question_count} 题　**满分**：{total_score:g} 分　**合格线**：{pass_score} 分",
    ]
    if last_line:
        head.append(f"**上次成绩**：{last_line}")
    head.append(f"**补考机会**：还剩 {retake_limit} 次补考机会（不合格时冷却后自动安排）")
    tail = "「开始考试」打开一次性考试链接，仅限本人作答；作答时不需要填写任何个人信息。"
    elements: list[dict[str, Any]]
    if answered_line is not None:
        elements = [markdown("\n".join(head)), divider(), markdown(f"**{answered_line}**")]
        template = "green"
    else:
        elements = [
            markdown("\n".join(head)),
            divider(),
            markdown(tail),
            url_button("开始考试", exam_url),
        ]
        template = "blue"
    return envelope(f"{level_name}考试邀请", elements, template=template)


def exam_result_card(
    *,
    name: str,
    level: Level,
    paper_title: str,
    score: float,
    result_text: str,
    next_line: str,
) -> dict[str, Any]:
    """成绩卡（员工）：分数与合格与否，写明下一步。"""
    level_name = LEVEL_NAMES[level]
    passed = result_text == "合格"
    head = [
        f"**{name}**，你的{level_name}安全考试成绩出来了。",
        "",
        f"**试卷**：{paper_title}",
        f"**得分**：{score:g} 分　**结果**：**{result_text}**",
        "",
        next_line,
    ]
    return envelope(
        f"{level_name}考试成绩：{result_text}",
        [markdown("\n".join(head))],
        template="green" if passed else "red",
    )


def welcome_card(
    *,
    name: str,
    required_hours: Mapping[Level, int],
    trainers: Mapping[Level, str | None],
    archive_url: str | None,
) -> dict[str, Any]:
    """欢迎卡：三级概览、学时、三位培训师；有档案链接才带「查看我的档案」。"""
    total = sum(required_hours[level] for level in LEVEL_ORDER)
    lines = [
        f"**{name}**，欢迎加入！入职后你需要完成**三级安全培训**，共 {total} 学时。",
        "",
        "**三级概览**",
    ]
    lines += [f"- {LEVEL_NAMES[level]}：{required_hours[level]} 学时" for level in LEVEL_ORDER]
    lines += ["", "**你的培训师**"]
    for level in LEVEL_ORDER:
        trainer = trainers.get(level)
        if trainer:
            lines.append(f"- {LEVEL_NAMES[level]}：{trainer}")
        elif level is Level.TEAM:
            lines.append(f"- {LEVEL_NAMES[level]}：待定（由分管安全员确认）")
        else:
            lines.append(f"- {LEVEL_NAMES[level]}：待定")
    lines += ["", "每一级开始前，培训师会和你约课，请按通知参加。"]

    elements: list[dict[str, Any]] = [markdown("\n".join(lines))]
    if archive_url:
        elements += [divider(), url_button("查看我的档案", archive_url)]
    return envelope("欢迎加入 · 三级安全培训", elements, template="green")


def result_card(title: str, lines: Sequence[str]) -> dict[str, Any]:
    """结果卡：标题加几行说明。原地更新不了原卡时，用它把结果告诉操作人。"""
    body = "\n".join(lines)
    return envelope(title, [markdown(body)] if body else [], template="green")


def correction_card(
    title: str, lines: Sequence[str], archive_url: str | None
) -> dict[str, Any]:
    """待补正卡：标题说是哪份档案、什么事，几行说明讲缺什么、该去哪补；
    进度总表那一行已经建好的话带一个链接。"""
    elements: list[dict[str, Any]] = [markdown("\n".join(lines))] if lines else []
    if archive_url:
        elements += [divider(), url_button("查看进度总表中的这一行", archive_url)]
    return envelope(title, elements, template="orange")


# ── 表单（2026-12-07 真机验证过的写法） ──


def form_row(label: str, component: dict[str, Any]) -> dict[str, Any]:
    """一行表单：左边标签、右边控件。"""
    return {
        "tag": "column_set",
        "horizontal_spacing": "8px",
        "horizontal_align": "left",
        "columns": [
            {
                "tag": "column",
                "width": "weighted",
                "weight": 1,
                "vertical_align": "top",
                "padding": "4px 0px 4px 0px",
                "elements": [markdown(f"**{label}**")],
            },
            {
                "tag": "column",
                "width": "weighted",
                "weight": 3,
                "vertical_align": "top",
                "padding": "4px 0px 4px 0px",
                "elements": [component],
            },
        ],
    }


def date_picker(
    name: str, *, placeholder: str, required: bool = False
) -> dict[str, Any]:
    """日期选择器。回传形如 "2026-12-07 +0800"。必填项手机端会拦，不发回调。"""
    return {
        "tag": "date_picker",
        "name": name,
        "required": required,
        "width": "fill",
        "placeholder": plain_text(placeholder),
    }


def text_input(
    name: str, *, placeholder: str, default: str = "", max_length: int = 100
) -> dict[str, Any]:
    """单行文本输入框（飞书卡片没有数字键盘，数字也在这里填，由服务端校验）。"""
    return {
        "tag": "input",
        "name": name,
        "width": "fill",
        "max_length": max_length,
        "default_value": default,
        "placeholder": plain_text(placeholder),
    }


def submit_button(
    text: str,
    *,
    name: str,
    value: Mapping[str, str],
    confirm: tuple[str, str] | None = None,
    button_type: str = "primary",
) -> dict[str, Any]:
    """表单的提交按钮。confirm 是二次确认弹窗的（标题，正文）——只对提交按钮生效。"""
    payload = dict(value)
    button: dict[str, Any] = {
        "tag": "button",
        "text": plain_text(text),
        "type": button_type,
        "name": name,
        "form_action_type": "submit",
        "value": payload,
        "behaviors": [{"type": "callback", "value": payload}],
    }
    if confirm is not None:
        button["confirm"] = {"title": plain_text(confirm[0]), "text": plain_text(confirm[1])}
    return button


def _form(name: str, elements: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {"tag": "form", "name": name, "elements": list(elements)}


def _hours_text(hours: Decimal | None) -> str:
    if hours is None:
        return "—"
    return f"{hours.normalize():f}" if hours == hours.to_integral() else f"{hours:f}"


def date_range_text(start: date | None, end: date | None) -> str:
    """培训日期的文字：单日只写一天，没写显示「—」。"""
    if start is None:
        return "—"
    if end is None or end == start:
        return start.isoformat()
    return f"{start.isoformat()} ～ {end.isoformat()}"


def task_card(
    *,
    level_status: str,
    employee: str,
    department: str,
    position: str,
    level: Level,
    items: Sequence[str],
    required_hours: int,
    token: str,
    start_date: date | None = None,
    end_date: date | None = None,
    actual_hours: Decimal | None = None,
    notice: str | None = None,
) -> dict[str, Any]:
    """任务卡：培训师在这张卡上约课、点「培训已完成」。形态按级次状态定。

    - 待启动／待约课：填培训日期的表单（开始日期必填，可以早于今天）；
    - 培训中：显示日期，填实际学时并点「培训已完成」（带二次确认，防误触）；
    - 已完成：只显示结果。
    token 是这张卡的投递标识，写在按钮里；处理回调时以消息 id 找到的投递为准，它只做一致性校验。
    notice 是给培训师的提示（比如填错了），显示在表单上方。
    """
    level_name = LEVEL_NAMES[level]
    head = [
        f"**员工**：{employee}（{department} · {position}）",
        f"**级次**：{level_name}安全培训　**应修学时**：{required_hours} 学时",
        "",
        "**培训内容**",
    ]
    head += [f"{number}. {text}" for number, text in enumerate(items, 1)]
    notice_block = [markdown(f"**{notice}**")] if notice else []

    if level_status == LEVEL_COMPLETED:
        head += [
            "",
            f"**培训日期**：{date_range_text(start_date, end_date)}",
            f"**实际学时**：{_hours_text(actual_hours)} 学时",
        ]
        return envelope(
            f"{level_name}培训已完成",
            [markdown("\n".join(head)), *notice_block],
            template="green",
        )

    #: 启用考试的级次：培训完成后考试在途（待考试／待成绩回流／待补考），任务卡变成只读结果
    exam_line = {
        LEVEL_PENDING_EXAM: "考试邀请已发给员工，等本人作答。",
        LEVEL_PENDING_RESULT: "等待员工作答考试，平台自动取分。",
        LEVEL_PENDING_RETAKE: "员工在补考流程中。",
    }.get(level_status)
    if exam_line is not None:
        head += [
            "",
            f"**培训日期**：{date_range_text(start_date, end_date)}",
            f"**实际学时**：{_hours_text(actual_hours)} 学时",
            f"**考试**：{exam_line}",
        ]
        return envelope(
            f"{level_name}培训已完成（考试进行中）",
            [markdown("\n".join(head)), *notice_block],
            template="green",
        )

    # M4 签字闸门：培训完成停在「待签字」，任务卡变成只读的等签字形态
    if level_status == LEVEL_PENDING_SIGN:
        head += [
            "",
            f"**培训日期**：{date_range_text(start_date, end_date)}",
            f"**实际学时**：{_hours_text(actual_hours)} 学时",
            "**签字**：等本人与培训师在签字表签字，签齐后自动放行下一级。",
        ]
        return envelope(
            f"{level_name}培训已完成（等签字）",
            [markdown("\n".join(head)), *notice_block],
            template="green",
        )

    if level_status == LEVEL_TRAINING:
        head += ["", f"**培训日期**：{date_range_text(start_date, end_date)}"]
        tail = "。" if level is Level.TEAM else "，并放行下一级。"
        form = _form(
            "complete_form",
            [
                form_row(
                    "实际学时 *",
                    text_input(
                        "hours",
                        placeholder="填实际学时",
                        default=str(required_hours),
                        max_length=6,
                    ),
                ),
                submit_button(
                    "培训已完成",
                    name="complete",
                    value={"a": ACTION_COMPLETE, "d": token},
                    confirm=("确认培训已完成？", f"确认后{level_name}培训完成{tail}"),
                ),
            ],
        )
        return envelope(
            f"请确认{level_name}培训已完成",
            [markdown("\n".join(head)), divider(), *notice_block, form],
            template="blue",
        )

    form = _form(
        "schedule_form",
        [
            form_row("开始日期 *", date_picker("start_date", placeholder="选择开始日期", required=True)),
            form_row("结束日期", date_picker("end_date", placeholder="选填，单日培训不用填")),
            submit_button(
                "确认约课",
                name="schedule",
                value={"a": ACTION_SCHEDULE, "d": token},
                confirm=("确认约课？", "确认后员工会收到上课通知。"),
            ),
        ],
    )
    return envelope(
        f"请安排{level_name}培训",
        [
            markdown("\n".join(head)),
            divider(),
            *notice_block,
            form,
            markdown("培训日期可以早于今天；结束日期不早于开始日期。"),
        ],
        template="blue",
    )


def notice_card(
    *,
    name: str,
    level: Level,
    items: Sequence[str],
    required_hours: int,
    start_date: date,
    end_date: date | None,
    token: str,
    acknowledged_at: datetime | None = None,
) -> dict[str, Any]:
    """上课通知卡：培训日期、本级清单、「收到」按钮。

    点了「收到」之后按钮换成已收到的时间（acknowledged_at）。「收到」是普通按钮：
    回调里没有按钮名，按 value 里的动作名路由。
    """
    level_name = LEVEL_NAMES[level]
    lines = [
        f"**{name}**，你的{level_name}安全培训已经约好，请按时参加：",
        "",
        f"**培训日期**：{date_range_text(start_date, end_date)}　**应修学时**：{required_hours} 学时",
        "",
        "**培训内容**",
    ]
    lines += [f"{number}. {text}" for number, text in enumerate(items, 1)]
    elements: list[dict[str, Any]] = [markdown("\n".join(lines))]
    if acknowledged_at is None:
        elements += [divider(), callback_button("收到", value={"a": ACTION_ACK, "d": token})]
    else:
        local = acknowledged_at.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M")
        elements += [divider(), markdown(f"已收到　{local}")]
    return envelope(f"{level_name}培训上课通知", elements, template="orange")


# ── 班组级培训负责人确认卡 ──


def candidate_key(candidate: Mapping[str, str | None]) -> str:
    """候选人在按钮与下拉里的标识：有工号用工号，没有（直属上级重名或不在员工表）用姓名。"""
    return str(candidate.get("employee_number") or candidate.get("name") or "")


def _candidate_label(candidate: Mapping[str, str | None]) -> str:
    detail = "，".join(str(part) for part in (candidate.get("position"), candidate.get("source_rule")) if part)
    return f"{candidate.get('name')}{f'（{detail}）' if detail else ''}"


def select_dropdown(
    name: str, *, placeholder: str, options: Sequence[tuple[str, str]], required: bool = False
) -> dict[str, Any]:
    """下拉单选。回传的是所选选项的 value。"""
    return {
        "tag": "select_static",
        "name": name,
        "required": required,
        "width": "fill",
        "placeholder": plain_text(placeholder),
        "options": [
            {"text": plain_text(label), "value": value} for label, value in options
        ],
    }


def button_row(buttons: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """把几个按钮并排放一行。"""
    return {
        "tag": "column_set",
        "horizontal_spacing": "8px",
        "horizontal_align": "left",
        "columns": [
            {"tag": "column", "width": "auto", "elements": [button]} for button in buttons
        ],
    }


def team_confirm_card(
    *,
    employee: str,
    department: str,
    team: str | None,
    position: str,
    candidates: Sequence[Mapping[str, str | None]],
    token: str,
    notice: str | None = None,
) -> dict[str, Any]:
    """班组级培训负责人确认卡（发给部门级培训师）。系统给候选、人来定人。

    - 多个候选：下拉选一个；
    - 只有一个候选：卡上写明建议，直接点「确认」；
    - 没有候选：填一位在岗员工的姓名。
    哪种情景下都可以「指定他人」（填姓名）。按钮都是表单的提交按钮（带二次确认）。
    notice 是给操作人的提示（比如填的名字找不到），显示在表单上方。
    """
    where = f"{department} · {team}" if team else department
    head = [
        f"**员工**：{employee}（{where}）",
        f"**岗位**：{position}",
        "",
        "这位员工的三级安全培训已走到班组级。班组级培训由谁负责？",
    ]
    form_elements: list[dict[str, Any]] = []
    if len(candidates) >= 2:
        form_elements.append(
            form_row(
                "候选人 *",
                select_dropdown(
                    "trainer",
                    placeholder="选择负责人",
                    options=[(_candidate_label(item), candidate_key(item)) for item in candidates],
                    required=True,
                ),
            )
        )
    elif candidates:
        form_elements.append(markdown(f"**建议负责人**：{_candidate_label(candidates[0])}"))
    else:
        form_elements.append(markdown("没有找到同工序的班长，请指定一位负责人。"))
    form_elements.append(
        form_row("指定他人", text_input("other_name", placeholder="填在岗员工的姓名", max_length=64))
    )
    if candidates:
        confirm_label = (
            f"确认由{candidates[0].get('name')}负责" if len(candidates) == 1 else "确认"
        )
        form_elements.append(
            button_row(
                [
                    submit_button(
                        confirm_label,
                        name=ACTION_CONFIRM_TEAM,
                        value={"a": ACTION_CONFIRM_TEAM, "d": token},
                        confirm=("确认负责人？", "确认后这位负责人会收到班组级任务卡。"),
                    ),
                    submit_button(
                        "指定他人",
                        name=ACTION_ASSIGN_TEAM,
                        value={"a": ACTION_ASSIGN_TEAM, "d": token},
                        button_type="default",
                    ),
                ]
            )
        )
    else:
        form_elements.append(
            submit_button(
                "确认",
                name=ACTION_ASSIGN_TEAM,
                value={"a": ACTION_ASSIGN_TEAM, "d": token},
                confirm=("确认负责人？", "确认后这位负责人会收到班组级任务卡。"),
            )
        )
    return envelope(
        "请确认班组级培训负责人",
        [
            markdown("\n".join(head)),
            divider(),
            *([markdown(f"**{notice}**")] if notice else []),
            _form("team_form", form_elements),
        ],
        template="orange",
    )


def team_confirmed_card(
    *, employee: str, department: str, trainer: str, account_missing: bool
) -> dict[str, Any]:
    """确认之后的确认卡：只显示结果。负责人没有飞书账号时说明任务卡在排队。"""
    lines = [
        f"**员工**：{employee}（{department}）",
        "",
        f"**班组级培训负责人**：{trainer}",
    ]
    if account_missing:
        lines += ["", "这位负责人还没有飞书账号，任务卡已排队，账号补上后自动发出。"]
    return envelope(
        "班组级培训负责人已确认", [markdown("\n".join(lines))], template="green"
    )


# ── 签字（M4）──


def sign_card(
    *,
    employee: str,
    level_label: str,
    role_label: str,
    link: str,
    reason: str | None = None,
    notice: str | None = None,
) -> dict[str, Any]:
    """签字卡（员工／培训师）：深链直达本人那一行，手写签名。

    退回卡用同一形态加一行原因（输入签字被清除，要求手写重签）；
    催办重发加一行「已等待 N 天/小时」。
    """
    head = [
        f"**员工**：{employee}",
        f"**签字栏**：{level_label} · {role_label}",
        "",
        "请**本人手写签名**，不要用输入签字；",
        "若提示「不支持该类型字段」，请先把飞书升级到新版本。",
    ]
    if reason:
        head += ["", f"**退回原因**：{reason}（上次签名已清除，请重新手写）"]
    if notice:
        head += ["", f"**{notice}**"]
    return envelope(
        f"请签字：{employee}的{level_label}（{role_label}）",
        [markdown("\n".join(head)), divider(), url_button("去签字", link)],
        template="blue",
    )


def sign_card_captured(
    *,
    employee: str,
    level_label: str,
    role_label: str,
    signed_at: str,
) -> dict[str, Any]:
    """签字卡·已取证（原地更新）：绿卡、无按钮，防止误点重签（验收第 3 条）。"""
    text = "\n".join(
        [
            f"**{level_label} · {role_label}** 已签字。",
            f"签字时间：{signed_at or '（以平台存证为准）'}",
            "平台已取证，本卡无需操作。",
        ]
    )
    return envelope(
        f"已签字：{employee}的{level_label}（{role_label}）",
        [markdown(text)],
        template="green",
    )


def work_cert_card(
    *,
    employee: str,
    department: str,
    position: str,
    trainers_line: str,
    period_line: str,
    results_line: str,
    link: str,
    notice: str | None = None,
) -> dict[str, Any]:
    """上岗证卡（部门经理）：三级情况汇总，签字并在同一行填批准上岗日期。

    催办重发加一行「已等待 N 天/小时」。
    """
    head = [
        "**新员工三级安全培训已完成，请签署上岗证。**",
        "",
        f"**员工**：{employee}（{department} · {position}）",
        f"**培训指导人员**：{trainers_line}",
        f"**培训起止日期**：{period_line}",
        f"**考核结果**：{results_line}",
        "",
        "请手写签名，并在同一行的「批准上岗日期」格里填日期（不填以签字当天为准）。",
        "若提示「不支持该类型字段」，请先把飞书升级到新版本。",
    ]
    if notice:
        head += ["", f"**{notice}**"]
    return envelope(
        f"上岗证待签：{employee}",
        [markdown("\n".join(head)), divider(), url_button("去签字", link)],
        template="blue",
    )


def work_cert_card_captured(*, employee: str, signed_at: str) -> dict[str, Any]:
    """上岗证卡·已取证（原地更新）：绿卡、无按钮，防止误点重签（M5 顺手修 4）。"""
    text = "\n".join(
        [
            "**上岗证已签字。**",
            f"签字时间：{signed_at or '（以平台存证为准）'}",
            "平台已取证，本卡无需操作。",
        ]
    )
    return envelope(
        f"已签字：{employee}的上岗证",
        [markdown(text)],
        template="green",
    )


def final_review_card(
    *,
    employee: str,
    archive_no: str,
    levels_line: str,
    signs_line: str,
    issues_lines: list[str],
    token: str | None = None,
    archived: bool = False,
    changed: bool = False,
) -> dict[str, Any]:
    """终审卡（安环科）：三级情况、七个签字点状态与在册异常；确认归档（二次确认）。

    archived＝已归档的回执形态；changed＝档案在终审在途时被更正过，提示处理完会重发。
    token 是这张卡的投递标识：给了才渲染「确认归档」按钮（回执与暂缓形态没有按钮）。
    """
    head = [
        f"**员工**：{employee}　**档案编号**：{archive_no}",
        f"**三级进度**：{levels_line}",
        f"**签字存证**：{signs_line}",
    ]
    if issues_lines:
        head += ["", "**在册异常**（不阻断归档，确认时一并留痕）"]
        head += [f"- {line}" for line in issues_lines]
    if archived:
        return envelope(
            f"已归档：{employee}",
            [markdown("\n".join(head))],
            template="green",
        )
    elements = [markdown("\n".join(head))]
    if changed:
        elements += [
            divider(),
            markdown("**档案有变更**：更正已落到档案，处理完会重新发卡确认。"),
        ]
        return envelope(f"终审暂缓：{employee}", elements, template="orange")
    elements += [
        divider(),
        markdown("确认归档后档案固定，修改与重发接口一律拒绝。"),
    ]
    if token:
        form = _form(
            "archive_form",
            [
                submit_button(
                    "确认归档",
                    name="confirm_archive",
                    value={"a": ACTION_CONFIRM_ARCHIVE, "d": token},
                    confirm=(
                        "确认归档？",
                        "归档后档案固定，修改与重发接口一律拒绝，一期没有撤销归档。",
                    ),
                ),
            ],
        )
        elements += [divider(), form]
    return envelope(f"请终审归档：{employee}", elements, template="blue")


def cert_result_card(
    *, employee: str, approved_date: str, view_link: str
) -> dict[str, Any]:
    """员工结果卡：已批准上岗，可去进度总表看自己的档案。"""
    head = [
        f"**{employee}**，你的三级安全培训档案已归档。",
        "",
        f"**批准上岗日期**：{approved_date}",
        "感谢配合完成三级安全培训，上岗后注意安全。",
    ]
    return envelope(
        f"已批准上岗：{employee}",
        [markdown("\n".join(head)), divider(), url_button("查看我的档案", view_link)],
        template="green",
    )


def trainer_notice_card(*, employee: str, levels_line: str) -> dict[str, Any]:
    """归档通知（三位培训师）：告知档案已归档，无按钮。"""
    head = [
        f"你培训的员工 **{employee}** 三级安全培训档案已归档。",
        "",
        f"**你负责的级次**：{levels_line}",
    ]
    return envelope(
        f"已归档：{employee}",
        [markdown("\n".join(head))],
        template="green",
    )
