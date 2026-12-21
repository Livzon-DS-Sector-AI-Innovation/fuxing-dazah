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
    ACTION_CONFIRM_SCHEDULE,
    ACTION_CONFIRM_TEAM,
    LEVEL_COMPLETED,
    LEVEL_DAY_COUNTS,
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


def learn_task_card(
    *, title: str, lines: Sequence[str], button_text: str, url: str
) -> dict[str, Any]:
    """学习任务卡（L2）：纯链接卡——点按钮打开学习页；没有回调动作。

    与档案无关：标题、级次/截止等说明行都在指派时快照进卡片参数。
    """
    elements: list[dict[str, Any]] = [markdown("\n".join(lines))] if lines else []
    elements.append(url_button(button_text, url))
    return envelope(title, elements, template="blue")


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
    name: str, *, placeholder: str, required: bool = False, default: str = ""
) -> dict[str, Any]:
    """日期选择器。回传形如 "2026-12-07 +0800"。必填项手机端会拦，不发回调。
    default 是预填的日期（ISO 文本），给确定培训时间卡用。"""
    payload: dict[str, Any] = {
        "tag": "date_picker",
        "name": name,
        "required": required,
        "width": "fill",
        "placeholder": plain_text(placeholder),
    }
    if default:
        payload["default_value"] = default
    return payload


def date_set_text(dates: Sequence[date]) -> str:
    """选中的培训日集合 → 「2026-12-11、2026-12-14」这样的列表文本（升序输入）。"""
    return "、".join(day.isoformat() for day in dates)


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


def _hours_text(hours: Decimal | int | float | None) -> str:
    """学时的文字：整数不带小数点。

    从库里读出来是 Decimal，但确认培训日时在内存里写的是 int（``天数×8``）——
    同一个会话里先确认再渲染卡片就会拿到 int，一律归一成 Decimal 再格式化。
    """
    if hours is None:
        return "—"
    value = hours if isinstance(hours, Decimal) else Decimal(str(hours))
    return f"{value.normalize():f}" if value == value.to_integral() else f"{value:f}"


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
    scheduled_dates: Sequence[date] | None = None,
    notice: str | None = None,
    learn_progress: str | None = None,
) -> dict[str, Any]:
    """确定培训时间卡（M6 取代任务卡）：培训师在这张卡上确定时间、点「培训已完成」。

    - 待启动／待确认时间（含存量「待约课」）：确定培训时间的表单——每级一个日期
      控件×本级天数，预选值预填，改完提交即确认（学时＝天数×8 自动算）；
    - 培训中：显示选中的培训日，点「培训已完成」（带二次确认，防误触）；
    - 已完成／考试在途／等签字：只显示结果。
    token 是这张卡的投递标识，写在按钮里；处理回调时以消息 id 找到的投递为准，它只做一致性校验。
    notice 是给培训师的提示（比如填错了），显示在表单上方。
    learn_progress 是「线上必修课」进度行（L3-07，开关开着且该级有必修课才有值）。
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
        if learn_progress:
            # 线上必修课进度行（L3-07，开关开着才有数据传入）
            head.append(f"**线上必修课**：{learn_progress}")
        tail = "。" if level is Level.TEAM else "，并放行下一级。"
        form = _form(
            "complete_form",
            [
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

    # 确定培训时间（M6：预选的日期直接在卡上改，提交即确认）
    days = LEVEL_DAY_COUNTS[level.value]
    prefilled = list(scheduled_dates or [])
    rows = [
        form_row(
            f"第 {index} 天" + (" *" if index == 1 else ""),
            date_picker(
                f"day{index}",
                placeholder="选择培训日期",
                required=index == 1,
                default=prefilled[index - 1].isoformat() if index <= len(prefilled) else "",
            ),
        )
        for index in range(1, days + 1)
    ]
    rows.append(
        submit_button(
            "确定培训时间",
            name="confirm_schedule",
            value={"a": ACTION_CONFIRM_SCHEDULE, "d": token},
            confirm=("确定培训时间？", "确认后员工会收到上课通知，后续级次自动顺延。"),
        ),
    )
    form = _form("confirm_schedule_form", rows)
    return envelope(
        f"请确定{level_name}培训时间",
        [
            markdown("\n".join(head)),
            divider(),
            *notice_block,
            form,
            markdown("预选日期可以直接改；确认后学时按天数×8 自动算，后续级次从最后一天次日起顺延。"),
        ],
        template="blue",
    )


def notice_card(
    *,
    name: str,
    level: Level,
    items: Sequence[str],
    required_hours: int,
    dates: Sequence[date],
    token: str,
    acknowledged_at: datetime | None = None,
) -> dict[str, Any]:
    """上课通知卡：选中的培训日、本级清单、「收到」按钮。

    点了「收到」之后按钮换成已收到的时间（acknowledged_at）。「收到」是普通按钮：
    回调里没有按钮名，按 value 里的动作名路由。
    """
    level_name = LEVEL_NAMES[level]
    lines = [
        f"**{name}**，你的{level_name}安全培训时间已经确定，请按时参加：",
        "",
        f"**培训日期**：{date_set_text(dates)}　**应修学时**：{required_hours} 学时",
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


# ── 责任书签署（safety-resp）──


def resp_sign_card(
    *,
    task_title: str,
    employee: str,
    department: str,
    resp_no: str,
    template_label: str,
    link: str,
) -> dict[str, Any]:
    """责任书签署卡（应签人本人）：深链直达责任书签字表里自己那一行。

    行内已带责任书 PDF 附件，先读条款再在「签字」列手写签名；
    文案末尾提示升级飞书（v8 口径：旧客户端签不了签字字段）。
    """
    head = [
        f"**任务**：{task_title}",
        f"**姓名**：{employee}　**部门**：{department}",
        f"**责任书编号**：{resp_no}",
        f"**模板版本**：{template_label}",
        "",
        "请点「去签署」打开你的责任书，先阅读附件全文，再在「签字」列**本人手写签名**。",
        "如页面提示不支持，请先升级飞书。",
    ]
    return envelope(
        f"请签署：{employee}的安全生产责任书",
        [markdown("\n".join(head)), divider(), url_button("去签署", link)],
        template="blue",
    )


def resp_sign_card_captured(
    *, task_title: str, employee: str, resp_no: str, signed_at: str
) -> dict[str, Any]:
    """责任书签署卡·已取证（原地更新）：绿卡、无按钮，防止误点重签。"""
    text = "\n".join(
        [
            f"**任务**：{task_title}",
            f"**责任书编号**：{resp_no}",
            f"**姓名**：{employee}",
            f"签字时间：{signed_at or '（以平台存证为准）'}",
            "平台已取证归档，本卡无需操作。",
        ]
    )
    return envelope(
        f"已签署：{employee}的安全生产责任书",
        [markdown(text)],
        template="green",
    )


def resp_returned_card(
    *,
    task_title: str,
    employee: str,
    department: str,
    resp_no: str,
    template_label: str,
    link: str,
    reason: str,
) -> dict[str, Any]:
    """责任书退回卡：判定为输入签字已清除退回，请本人手写重签。

    深链还是直达那一行（行没动，只清了签字列）；文案末尾带升级提示（v8 口径）。
    """
    head = [
        f"**任务**：{task_title}",
        f"**姓名**：{employee}　**部门**：{department}",
        f"**责任书编号**：{resp_no}",
        f"**模板版本**：{template_label}",
        "",
        f"**退回原因**：{reason}",
        "上一次签名已被平台清除，请点「去重签」打开你的责任书，在「签字」列**本人手写签名**。",
        "如页面提示不支持，请先升级飞书。",
    ]
    return envelope(
        f"请重签：{employee}的安全生产责任书",
        [markdown("\n".join(head)), divider(), url_button("去重签", link)],
        template="orange",
    )


def resp_notice_card(*, title: str, lines: Sequence[str]) -> dict[str, Any]:
    """责任书通知卡（安环科收件人）：标题加几行说明，无按钮。

    年度任务自动发起这类「系统做了件事，管理员该知道」的通知；标题与说明行
    都在入队时写进卡片参数。与档案无关，收件人在入队时就定好。
    """
    body = "\n".join(lines)
    return envelope(
        title,
        [markdown(body)] if body else [],
        template="blue",
    )


