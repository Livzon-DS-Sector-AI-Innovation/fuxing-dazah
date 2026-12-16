"""对话式指令处理（fill_service.py 拆分）。"""

import json
import logging
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import APP_TZ
from app.core.time import today as _app_today
from app.modules.quality import storage as quality_storage
from app.modules.quality.feishu import event_client
from app.modules.quality.feishu.fill_service._common import (
    _ARCHIVE_MODE,
    _ARCHIVE_MODE_TS,
    _BATCH_RE,
    _LAST_BATCH,
    _LAST_IMAGE,
    _LAST_IMAGE_TS,
    _PAIR_RE,
    _PENDING_DOC_SELECT,
    _doc_to_card_dict,
    _download_image,
    _extract_command,
    _frontend_task_link,
    _known_codes,
    _limit_text,
    _norm_sop,
    _prune_stale_state,
    _resolve_docs_by_batch,
    _resolve_task_by_batch,
    _task_doc_file_nos,
    _today_str,
    _unfilled_groups,
)
from app.modules.quality.feishu.message import send_chat_text
from app.modules.quality.models import QualityTestTask, ReportRecord
from app.modules.quality.repository import (
    list_test_results,
    update_test_results_fill,
)
from app.modules.quality.service import TestTaskService, spawn_background

logger = logging.getLogger(__name__)


async def _sender_identity(open_id: str | None) -> tuple["object | None", set[str]]:
    """消息发送人 open_id → (平台用户, 权限码集合)；未绑定返回 (None, 空集)。

    机器人指令与网页端同权限体系：先认人（identity.users.feishu_open_id），
    再按指令分支校验与网页路由相同的权限码，填报结果要落 filled_by 留痕。
    """
    from sqlalchemy import select

    from app.core.database import async_session_factory
    from app.platform.identity.models import User
    from app.platform.permission.deps import get_user_permissions

    if not open_id:
        return None, set[str]()
    async with async_session_factory() as db:
        user = (await db.execute(
            select(User).where(
                User.feishu_open_id == open_id,
                User.is_deleted.is_(False),
            )
        )).scalar_one_or_none()
        if user is None:
            return None, set[str]()
        perms = set(await get_user_permissions(str(user.id), db))
    return user, perms


async def _deny_without_perm(chat_id: str, perms: set[str], code: str, action: str) -> bool:
    """指令分支权限门：缺权限时回执提示并返回 True（调用方直接 return）。"""
    if code in perms:
        return False
    await send_chat_text(chat_id, f"当前账号缺少{action}权限（{code}），请联系管理员分配")
    return True


async def _reply_existing_task(chat_id: str, batch: str, task: QualityTestTask) -> None:
    """批号已有任务时的回执：不允许重复创建，带状态进度；填报中的任务另发填报卡片。"""
    from app.core.database import async_session_factory
    from app.modules.quality.feishu.message import send_chat_text, send_fill_card

    async with async_session_factory() as db:
        rows = await list_test_results(db, task.id)
    status_label = {
        "in_progress": "填报中",
        "pending_review": "待复核",
        "completed": "已完成",
        "void": "已作废",
    }.get(task.status, task.status)
    await send_chat_text(
        chat_id,
        f"批号 {batch} 已存在检验任务（{status_label}，"
        f"已判定 {sum(1 for r in rows if r.is_pass is not None)}/{len(rows)} 项），不允许重复创建",
    )
    if task.status == "in_progress":
        bio_rows, chem_rows = _unfilled_groups(rows)
        filled = sum(1 for r in rows if r.is_pass is not None)
        await send_fill_card(
            chat_id, batch, [("生物组", bio_rows), ("理化组", chem_rows)],
            progress=f"已填 {filled}/{len(rows)}",
        )

async def _reply_today_report(chat_id: str) -> None:
    """一句话查询「今天出报」：今日出报任务清单 + 待复核数。"""
    from app.core.database import async_session_factory
    from app.modules.quality.repository import (
        list_test_results,
        list_test_tasks,
        list_test_tasks_by_report_date,
    )

    today = _today_str()
    async with async_session_factory() as db:
        tasks = await list_test_tasks_by_report_date(db, today)
        review_items, _ = await list_test_tasks(
            db, product_name=None, status="pending_review", page=1, page_size=200
        )
        lines: list[str] = []
        for t in tasks:
            rows = await list_test_results(db, t.id)
            filled = sum(1 for r in rows if r.is_pass is not None)
            status_label = {
                "in_progress": "填报中",
                "pending_review": "待复核",
                "completed": "已完成",
            }.get(t.status, t.status)
            file_nos = await _task_doc_file_nos(db, t)
            sop_suffix = f"｜标准文件：{'、'.join(file_nos)}" if file_nos else ""
            lines.append(
                f"- {t.product_name} 批号 {t.batch_number}｜{status_label} {filled}/{len(rows)}{sop_suffix}"
            )
    text = f"今日出报任务（{today}）：\n" + ("\n".join(lines) if lines else "无")
    if review_items:
        text += f"\n\n待复核：{len(review_items)} 项（可发「待复核」查看清单）"
    await send_chat_text(chat_id, text)


async def _reply_reported_tasks(chat_id: str, date_str: str) -> None:
    """「X.XX 已出报任务」：按出报日期查已完成任务清单（含标准文件与链接）。"""
    from app.core.database import async_session_factory
    from app.modules.quality.repository import list_test_tasks_by_report_date

    async with async_session_factory() as db:
        tasks = await list_test_tasks_by_report_date(db, date_str)
        lines: list[str] = []
        for t in tasks:
            if t.status != "completed":
                continue
            file_nos = await _task_doc_file_nos(db, t)
            sop_suffix = f"｜标准文件：{'、'.join(file_nos)}" if file_nos else ""
            lines.append(
                f"- {t.product_name} 批号 {t.batch_number}（{t.specification or '-'}）{sop_suffix}\n"
                f"  {_frontend_task_link(str(t.id))}"
            )
    await send_chat_text(
        chat_id,
        f"{date_str} 已出报任务：" + ("\n" + "\n".join(lines) if lines else " 无"),
    )


async def _reply_pending_review(chat_id: str) -> None:
    """一句话查询「待复核」：待复核任务清单。"""
    from app.core.database import async_session_factory
    from app.modules.quality.repository import list_test_tasks

    async with async_session_factory() as db:
        items, _ = await list_test_tasks(
            db, product_name=None, status="pending_review", page=1, page_size=200
        )
        lines = [
            f"- {t.product_name} 批号 {t.batch_number}" + (
                f"（出报日期 {t.report_date}）" if t.report_date else ""
            )
            for t in items
        ]
    await send_chat_text(
        chat_id,
        "待复核任务：" + ("\n" + "\n".join(lines) if lines else " 无"),
    )


async def _build_progress_text(
    db: AsyncSession, batch: str, task: QualityTestTask
) -> str:
    """进度查询文本：填报中（列已填/待填项目）/ 待分配（未到出报日）/ 已出报（出报时间）/ 已作废。"""
    from app.modules.quality.repository import get_latest_report_record_by_task

    rows = await list_test_results(db, task.id)
    filled_rows = [r for r in rows if r.is_pass is not None]
    filled_names = [
        f"{r.item_name}={r.result_value if r.result_value is not None else r.result_text}"
        for r in filled_rows
    ]
    filled_show = "、".join(filled_names)
    lines = [f"批号 {batch}：{task.product_name}"]
    if task.status == "void":
        lines.append("状态：已作废")
        return "\n".join(lines)
    if task.status == "completed":
        latest = await get_latest_report_record_by_task(db, task.id)
        if latest and latest.created_at:
            report_time = latest.created_at.strftime("%Y-%m-%d %H:%M")
        else:
            report_time = task.report_date or "-"
        lines.append(f"状态：已出报（出报时间：{report_time}）")
        lines.append(f"进度：已判定 {len(filled_rows)}/{len(rows)} 项")
        if filled_rows:
            lines.append(f"项目结果：{filled_show}")
        return "\n".join(lines)
    if task.status == "pending_review":
        lines.append("状态：待复核（已全部填报，等待专员审核）")
        lines.append(f"进度：已判定 {len(filled_rows)}/{len(rows)} 项")
        if filled_rows:
            lines.append(f"项目结果：{filled_show}")
        return "\n".join(lines)
    # in_progress
    if task.report_date and task.report_date > _today_str():
        lines.append(f"状态：待分配（出报日期 {task.report_date}，还没到出报日期）")
    elif task.report_date:
        lines.append(f"状态：填报中（出报日期 {task.report_date}）")
    else:
        lines.append("状态：填报中（未填出报日期）")
    lines.append(f"进度：已判定 {len(filled_rows)}/{len(rows)} 项")
    if filled_rows:
        lines.append(f"已填项目：{filled_show}")
    unfilled = [r.item_name for r in rows if r.is_pass is None]
    if unfilled:
        lines.append(f"待填项目：{'、'.join(unfilled)}")
    return "\n".join(lines)


@event_client.on_event("im.message.receive_v1")
async def handle_fill_command(event: dict[str, Any]) -> None:
    """对话式填报入口。"""
    chat_id, sender, text, chat_type = _extract_command(event)
    logger.info("质量飞书消息: chat=%s chat_type=%s sender=%s text=%r", chat_id, chat_type, sender, text)

    # 身份门：指令写入必须可归因到平台用户（未绑定/无质量权限一律拒收），
    # 写入类分支再按 _deny_without_perm 校验与网页路由相同的权限码
    user, perms = await _sender_identity(sender)
    if user is None:
        if chat_id:
            await send_chat_text(
                chat_id,
                "当前飞书账号未绑定系统用户，无法使用质量机器人指令（请联系管理员绑定）",
            )
        return
    if not any(p.startswith("quality:") for p in perms):
        if chat_id:
            await send_chat_text(chat_id, "当前账号没有质量管理权限，无法使用质量机器人指令")
        return

    # 图片消息：归档模式连拍自动归档；否则暂存并提示「附件 批号 XXX」
    msg_raw = event.get("event", {}).get("message", {})
    if msg_raw.get("message_type") == "image":
        try:
            image_key = json.loads(msg_raw.get("content", "{}")).get("image_key", "")
        except Exception:
            image_key = ""
        if not chat_id or not image_key:
            return
        _prune_stale_state()
        task_id = _ARCHIVE_MODE.get(chat_id)
        if task_id:
            image_data = await _download_image(msg_raw.get("message_id", ""), image_key)
            if image_data is None:
                await send_chat_text(chat_id, "图片下载失败，请重发")
                return
            from app.core.database import async_session_factory
            from app.modules.quality.repository import create_task_attachment

            async with async_session_factory() as db:
                filename = f"机器人上传_{image_key[:12]}.jpg"
                object_key = f"{task_id}/{uuid.uuid4().hex[:12]}_{filename}"
                quality_storage.upload_attachment(object_key, image_data, "image/jpeg")
                await create_task_attachment(db, {
                    "task_id": uuid.UUID(task_id), "filename": filename, "content_type": "image/jpeg",
                    "object_key": object_key, "size": len(image_data),
                    "uploaded_by": user.id,
                    "source": "manual", "remark": "归档模式连拍自动归档",
                })
                await db.commit()
            await send_chat_text(chat_id, "已归档（归档模式中，继续发图；发「结束」退出）")
        else:
            _LAST_IMAGE[chat_id] = {"message_id": msg_raw.get("message_id", ""), "file_key": image_key}
            _LAST_IMAGE_TS[chat_id] = time.monotonic()
            await send_chat_text(
                chat_id,
                "已收到图片。请回复「附件 批号 XXX」归档任务证据；微生物菌落可发「菌落 批号 XXX 计数 N」登记（可带「限 A B」设警戒线/标准限）",
            )
        return
    if not chat_id or not text:
        return
    batch_m = _BATCH_RE.search(text)
    # 省略批号沿用上次（帮助文案宣传的能力）：填报/进度/附件类指令自动套用本会话最近批号
    if not batch_m:
        kw_first = text.strip()
        last_batch = _LAST_BATCH.get(chat_id)
        if last_batch and ("填报" in kw_first or "填写" in kw_first or "进度" in kw_first or "附件" in kw_first):
            batch_m = _BATCH_RE.search(f"批号 {last_batch}")
    if not batch_m:
        kw = text.strip()
        from app.modules.quality.feishu.message import (
            send_batch_form_card,
            send_help_card,
            send_menu_card,
        )

        # 物料库存查询：物料 万古 / 物料 VAN（回库存状态与临效/采购建议）
        material_m = re.match(r"^物料\s*(.+)", kw)
        if material_m:
            from app.core.database import async_session_factory
            from app.modules.quality.repository import material_stock_summary

            query = material_m.group(1).strip()
            async with async_session_factory() as db:
                material_summary = await material_stock_summary(db)
            material_hits = [
                x for x in material_summary
                if query.lower() in x["material_code"].lower()
                or query in x["material_name"]
            ]
            if not material_hits:
                await send_chat_text(chat_id, f"未找到物料「{query}」，请确认物料代码/名称（可在物料字典查看）")
            else:
                lines = []
                for x in material_hits:
                    status_parts = [
                        f"可用 {x['available']}",
                        f"待验 {x['in_warehouse']}",
                        f"合格 {x['qualified']}",
                        f"已领出 {x['issued']}",
                        f"已赋码 {x['labeled']}",
                    ]
                    lines.append(
                        f"- {x['material_name']}（{x['material_code']}）：{'，'.join(status_parts)}"
                        + (f"｜临效期 {x['near_expiry']} 瓶" if x["near_expiry"] else "")
                        + (f"｜已过期 {x['expired']} 瓶" if x["expired"] else "")
                        + (f"｜低于安全库存（阈值 {x['min_stock']}）" if x["below_stock"] else "")
                    )
                await send_chat_text(chat_id, "物料库存：\n" + "\n".join(lines))
            return

        # 「留样到期」：30 天内销毁到期清单（无批号查询，像「待复核」一样随时可查）
        if "留样" in kw and "到期" in kw:
            from app.modules.quality.repository import retained_destroy_alerts

            async with async_session_factory() as ldb:
                due_alerts = await retained_destroy_alerts(ldb)
            if not due_alerts:
                await send_chat_text(chat_id, "留样销毁到期：无（30 天内无到期留样）")
                return
            due_lines = []
            for a in due_alerts:
                tail = "（已到期未销毁）" if a["expired"] else "（30 天内）"
                due_lines.append(
                    f"- {a['sample_name']} 批号 {a['batch_no']}：销毁到期 {a['destroy_due_date']}{tail}"
                    + (f"｜位置 {a['location']}" if a["location"] else "")
                )
            await send_chat_text(
                chat_id,
                f"留样销毁到期（{len(due_alerts)} 条，销毁后请到留样台账双人确认登记）：\n" + "\n".join(due_lines),
            )
            return

        # 「环境 点位 X 值 N [日期 YYYY-MM-DD]」：洁净区环境监测填报（手机主路径），
        # 按点位警戒限/行动限双限三态判定，超行动限自动群预警
        env_m = re.match(r"^环境\s*(.*)", kw)
        if env_m:
            if await _deny_without_perm(chat_id, perms, "quality:env:manage", "环境监测填报"):
                return
            from app.modules.quality.api._env import (
                MONITOR_TYPE_LABELS,
                _env_judge,
                _notify_env_action,
            )
            from app.modules.quality.repository import (
                create_env_record,
                list_env_points,
            )

            body = env_m.group(1)
            point_m = re.search(r"点位\s*(\S+)", body)
            value_m = re.search(r"值\s*(\d+(?:\.\d+)?)", body)
            date_m = re.search(r"日期\s*(\d{4})[-./](\d{1,2})[-./](\d{1,2})", body)
            if not point_m:
                await send_chat_text(chat_id, "格式：环境 点位 P001 值 5（可带「日期 2026-10-21」，不填默认今天）")
                return
            from app.core.database import async_session_factory

            async with async_session_factory() as edb:
                env_points = [
                    p for p in await list_env_points(edb, keyword=point_m.group(1))
                    if p.point_no == point_m.group(1)
                ]
                if not env_points:
                    await send_chat_text(chat_id, f"未找到点位 {point_m.group(1)}，请到「环境监测」页确认点位编号")
                    return
                if len(env_points) > 1:
                    rooms = "、".join(sorted({p.room for p in env_points}))
                    await send_chat_text(chat_id, f"点位 {point_m.group(1)} 在多个房间存在（{rooms}），请到网页环境监测页填报")
                    return
                env_point = env_points[0]
                if env_point.status != "active":
                    await send_chat_text(chat_id, f"点位 {env_point.point_no} 已停用，请先到网页启用")
                    return
                env_value = float(value_m.group(1)) if value_m else None
                env_judge_result = _env_judge(env_value, env_point.alert_limit, env_point.action_limit)
                env_rec = await create_env_record(edb, {
                    "point_id": env_point.id,
                    "record_date": (
                        f"{date_m.group(1)}-{int(date_m.group(2)):02d}-{int(date_m.group(3)):02d}"
                        if date_m else _today_str()
                    ),
                    "result_value": env_value,
                    "alert_limit": env_point.alert_limit,
                    "action_limit": env_point.action_limit,
                    "judge": env_judge_result,
                    "remark": None,
                })
                await edb.commit()
            if env_judge_result == "action" and env_value is not None and env_point.action_limit is not None:
                spawn_background(_notify_env_action(
                    env_point.room, env_point.point_no, env_point.monitor_type,
                    env_rec.record_date, env_value, env_point.action_limit,
                ))
            type_label = MONITOR_TYPE_LABELS.get(env_point.monitor_type, env_point.monitor_type)
            env_judge_label = {"pass": "合格", "alert": "超警戒", "action": "超行动"}
            await send_chat_text(
                chat_id,
                f"环境监测（{env_point.room} {env_point.point_no}｜{type_label}｜{env_rec.record_date}）："
                f"结果 {env_value if env_value is not None else '待填'}，"
                f"判定：{env_judge_label.get(env_judge_result or '', env_judge_result or '未判定')}"
                f"（警戒限 {env_point.alert_limit if env_point.alert_limit is not None else '-'} "
                f"/ 行动限 {env_point.action_limit if env_point.action_limit is not None else '-'}）",
            )
            return

        # 一句话查询：今日出报单（流水号+产品+批号）
        if "出报单" in kw or ("报告单" in kw and ("今天" in kw or "今日" in kw)):
            from app.core.database import async_session_factory
            from app.modules.quality.repository import list_report_records_by_date

            async with async_session_factory() as rdb:
                items = await list_report_records_by_date(rdb, _today_str())
            lines = [f"- {it.serial_no or '-'}｜{it.product_name}｜批号 {it.batch_number}" for it in items]
            await send_chat_text(
                chat_id,
                "今日报告单（流水号｜产品｜批号）：" + ("\n" + "\n".join(lines) if lines else " 暂无"),
            )
            return

        # 一句话查询：本月流水（月度汇总，按出报日分组）
        if "本月流水" in kw or ("流水" in kw and ("月" in kw or "汇总" in kw)):
            from app.core.database import async_session_factory
            from app.modules.quality.repository import list_report_records_between

            today_d = _app_today()
            m_start = datetime(today_d.year, today_d.month, 1, tzinfo=APP_TZ)
            if today_d.month == 12:
                m_end = datetime(today_d.year + 1, 1, 1, tzinfo=APP_TZ)
            else:
                m_end = datetime(today_d.year, today_d.month + 1, 1, tzinfo=APP_TZ)
            async with async_session_factory() as rdb:
                items = await list_report_records_between(rdb, m_start, m_end)
            if not items:
                await send_chat_text(chat_id, f"本月（{today_d:%Y-%m}）暂无报告单流水")
                return
            by_day: dict[str, list[ReportRecord]] = {}
            for it in items:
                by_day.setdefault(it.created_at.astimezone(APP_TZ).strftime("%m-%d"), []).append(it)
            lines = []
            for d, lst in sorted(by_day.items()):
                serials = sorted(s.serial_no for s in lst if s.serial_no)
                rng = (f"（{serials[0]}~{serials[-1]}）" if len(serials) > 1
                       else f"（{serials[0]}）" if serials else "")
                lines.append(f"- {d}: {len(lst)} 份{rng}")
            await send_chat_text(
                chat_id,
                f"本月流水（{today_d:%Y-%m}）共 {len(items)} 份、{len(by_day)} 个出报日：\n" + "\n".join(lines),
            )
            return

        # 一句话查询：X.XX 已出报任务 / 今天出报 / 待复核（无批号）
        _reported_m = re.search(r"(\d{4})[-.](\d{1,2})[-.](\d{1,2})", kw) or re.search(
            r"(?<!\d)(\d{1,2})\.(\d{1,2})(?!\d)", kw
        )
        if "已出报" in kw and _reported_m:
            if len(_reported_m.groups()) == 3:
                _year, _mo, _day = (int(g) for g in _reported_m.groups())
            else:
                _year = _app_today().year
                _mo, _day = int(_reported_m.group(1)), int(_reported_m.group(2))
            await _reply_reported_tasks(chat_id, f"{_year:04d}-{_mo:02d}-{_day:02d}")
            return
        if "出报" in kw and ("今天" in kw or "今日" in kw):
            await _reply_today_report(chat_id)
            return
        if "待复核" in kw or "待审核" in kw:
            await _reply_pending_review(chat_id)
            return

        # 机器人自定义菜单指令：无批号裸关键词 对应批号输入卡片
        if "建任务" in kw or kw == "新建任务":
            await send_batch_form_card(chat_id, "create_task")
            return
        if kw and ("填报" in kw or "填写" in kw):
            await send_batch_form_card(chat_id, "fill")
            return
        if "进度" in kw:
            await send_batch_form_card(chat_id, "progress")
            return
        if kw in ("结束", "结束归档"):
            _ARCHIVE_MODE.pop(chat_id, None)
            _ARCHIVE_MODE_TS.pop(chat_id, None)
            await send_chat_text(chat_id, "归档模式已退出")
            return

        # 批号片段模糊查询：报候选批号
        if ("进度" in kw or "填报" in kw or "建任务" in kw):
            frag = re.search(r"([A-Za-z0-9-]{3,})", kw)
            if frag:
                from app.core.database import async_session_factory
                from app.modules.quality.repository import (
                    list_test_tasks_by_batch_fuzzy,
                )

                async with async_session_factory() as fdb:
                    hits = await list_test_tasks_by_batch_fuzzy(fdb, frag.group(1))
                if hits:
                    hit_lines = "\n".join(
                        f"- {t.product_name} 批号 {t.batch_number}（{t.status}）" for t in hits
                    )
                    await send_chat_text(
                        chat_id,
                        f"批号「{frag.group(1)}」匹配：\n{hit_lines}\n请用完整批号继续",
                    )
                else:
                    await send_chat_text(chat_id, f"未找到包含「{frag.group(1)}」的批号")
                return

        if "帮助" in kw or kw in ("指令", "命令"):
            await send_help_card(chat_id)
            return
        if "菜单" in kw or "开始" in kw or kw.lower() in ("hi", "hello", "你好"):
            await send_menu_card(chat_id)
            return
        if chat_type == "p2p":
            await send_menu_card(chat_id)
            return
        await send_chat_text(chat_id, "未识别批号。格式：批号 XXX 项目 数值 …（如：批号 HAF2608001B 水分 4.5），或直接发「填报 批号 XXX」打开表单")
        return
    batch = batch_m.group(1)
    pairs = _PAIR_RE.findall(text)

    from app.core.database import async_session_factory

    async with async_session_factory() as db:
        # 「归档模式 批号 XXX」：连拍多张自动归档
        # 「菌落 批号 XXX [计数 N] [限 A B]」：微生物登记 + 照片归档 + 判定回执
        # 「交接 批号 X」：开报人员交接汇总（含未完成项提示）
        if "交接" in text and not pairs:
            from app.modules.quality.service import test_task_service

            task = await _resolve_task_by_batch(db, batch)
            if not task:
                await send_chat_text(chat_id, f"批号 {batch} 未找到任务")
                return
            summary = await test_task_service.handover_summary(db, task.id)
            status_label = {"in_progress": "填报中", "pending_review": "待复核", "completed": "已完成"}.get(summary["status"], summary["status"])
            lines = [
                f"- {summary['product_name']} 批号 {summary['batch_number']}（{status_label}）",
                f"  已完成 {summary['filled']}/{summary['total']} 项",
            ]
            for it in summary["items"]:
                lines.append(f"  {it['name']}：{it['value']}（{it['verdict']}）")
            if summary["unfilled"]:
                lines.append("未完成：" + "、".join(summary["unfilled"]))
            if summary["reports"]:
                lines.append("报告单：" + "、".join(r["serial_no"] or "无流水号" for r in summary["reports"]))
            await send_chat_text(chat_id, "交接汇总：\n" + "\n".join(lines))
            return

        # 「留样 批号 X [量 N] [柜 A] [名称 XX] [到期 YYYY-MM-DD]」：留样登记（手机拍照式登记）；
        # 只带批号则查询该批留样台账
        if "留样" in text and not pairs:
            if await _deny_without_perm(chat_id, perms, "quality:material:manage", "留样登记"):
                return
            from app.modules.quality.repository import (
                create_retained_sample,
                list_retained_samples,
            )

            retained_existing = [r for r in await list_retained_samples(db, batch_no=batch) if r.batch_no == batch]
            due_m = re.search(r"到期\s*(\d{4})[-./](\d{1,2})[-./](\d{1,2})", text)
            qty_m = re.search(r"量\s*([^\s，,]+)", text)
            loc_m = re.search(r"柜\s*([^\s，,]+)", text)
            name_m = re.search(r"名称\s*([^\s，,]+)", text)
            if not due_m and not qty_m and not loc_m and not name_m:
                # 纯查询：列出该批留样台账
                if not retained_existing:
                    await send_chat_text(
                        chat_id,
                        f"批号 {batch} 暂无留样登记。可发「留样 批号 {batch} 量 2瓶 柜 A 到期 2028-10-20」登记",
                    )
                    return
                lines = []
                for r in retained_existing:
                    state = "已销毁" if r.status == "destroyed" else "在留"
                    lines.append(
                        f"- {r.sample_name} 批号 {r.batch_no}：{state}｜留样量 {r.qty or '-'}"
                        f"｜位置 {r.location or '-'}｜留样日期 {r.retained_at or '-'}"
                        f"｜销毁到期 {r.destroy_due_date or '-'}"
                    )
                await send_chat_text(chat_id, f"批号 {batch} 留样台账：\n" + "\n".join(lines))
                return
            if retained_existing:
                await send_chat_text(chat_id, f"批号 {batch} 已有留样登记，请在网页留样台账中编辑（飞书只登记新增）")
                return
            task = await _resolve_task_by_batch(db, batch)
            sample_name = name_m.group(1) if name_m else (task.product_name if task else "")
            if not sample_name:
                await send_chat_text(chat_id, f"批号 {batch} 未找到检验任务，请补名称：留样 批号 {batch} 名称 XX 量 N 柜 A 到期 YYYY-MM-DD")
                return
            retained_rec = await create_retained_sample(db, {
                "source_type": "material" if "物料" in text else "product",
                "batch_no": batch,
                "sample_name": sample_name,
                "qty": qty_m.group(1) if qty_m else None,
                "location": loc_m.group(1) if loc_m else None,
                "retained_at": _today_str(),
                "destroy_due_date": f"{due_m.group(1)}-{int(due_m.group(2)):02d}-{int(due_m.group(3)):02d}" if due_m else None,
            })
            await db.commit()
            _LAST_BATCH[chat_id] = batch
            await send_chat_text(
                chat_id,
                f"留样已登记：{retained_rec.sample_name} 批号 {batch}｜量 {retained_rec.qty or '-'}｜位置 {retained_rec.location or '-'}"
                f"｜留样日期 {retained_rec.retained_at}｜销毁到期 {retained_rec.destroy_due_date or '-'}\n"
                "到期前系统会每天在群里提醒销毁，销毁后请到网页台账双人确认登记",
            )
            return

        if "菌落" in text:
            if await _deny_without_perm(chat_id, perms, "quality:material:manage", "微生物登记"):
                return
            import uuid as _uuid

            from app.modules.quality.api._materials import _micro_judge
            from app.modules.quality.repository import (
                create_micro_record,
                list_micro_records,
                update_micro_record,
            )

            cnt_m = re.search(r"计数\s*(\d+)", text)
            limit_m = re.search(r"限(?:度)?\s*(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)", text)
            # 找/建当日该批号的登记（同一批号复用一条，多次补录）
            # 按批号缩小查询范围（此前全表拉回再在内存里过滤，登记量只增不减）
            micro_existing = [
                r for r in await list_micro_records(db, batch_no=batch)
                if r.batch_number == batch
            ]
            rec = micro_existing[0] if micro_existing else await create_micro_record(db, {
                "sample_name": batch,
                "batch_number": batch,
                "sample_date": _today_str(),
                "colony_count": None,
                "alert_limit": None,
                "action_limit": None,
                "judge": None,
            })
            # 暂存图片归档
            pending = _LAST_IMAGE.pop(chat_id, None)
            if pending:
                image_data = await _download_image(pending["message_id"], pending["file_key"])
                if image_data:
                    key = f"micro/{rec.id}/{_uuid.uuid4().hex[:12]}_bot.jpg"
                    quality_storage.upload_attachment(key, image_data, "image/jpeg")
                    keys = list(rec.photo_keys or []) + [key]
                    await update_micro_record(db, rec.id, {"photo_keys": keys})
                    photo_msg = "照片已归档。"
                else:
                    photo_msg = "图片下载失败，可重发。"
            else:
                photo_msg = "未收到照片，可直接回复「菌落 批号 %s 计数 N」。"
            rec_data: dict[str, Any] = {}
            if cnt_m:
                rec_data["colony_count"] = int(cnt_m.group(1))
            if limit_m:
                rec_data["alert_limit"] = float(limit_m.group(1))
                rec_data["action_limit"] = float(limit_m.group(2))
            if rec_data:
                rec_data["judge"] = _micro_judge(
                    rec_data.get("colony_count", rec.colony_count),
                    rec_data.get("alert_limit", rec.alert_limit),
                    rec_data.get("action_limit", rec.action_limit),
                )
                updated_rec = await update_micro_record(db, rec.id, rec_data)
                if updated_rec is not None:
                    rec = updated_rec
            await db.commit()
            judge_label = {"pass": "合格", "alert": "超警戒线", "action": "超标准限"}.get(rec.judge or "", rec.judge or "未判定")
            await send_chat_text(
                chat_id,
                f"{photo_msg}\n微生物登记（批号 {batch}）：菌落 {rec.colony_count if rec.colony_count is not None else '待填'}，"
                f"判定：{judge_label}（警戒线 {rec.alert_limit if rec.alert_limit is not None else '-'} / 标准限 {rec.action_limit if rec.action_limit is not None else '-'}）",
            )
            return
        if not pairs and "归档模式" in text:
            if await _deny_without_perm(chat_id, perms, "quality:task:fill", "附件归档"):
                return
            async with async_session_factory() as db:
                task = await _resolve_task_by_batch(db, batch)
                if not task:
                    await send_chat_text(chat_id, f"批号 {batch} 未找到任务")
                    return
                _ARCHIVE_MODE[chat_id] = str(task.id)
                _ARCHIVE_MODE_TS[chat_id] = time.monotonic()
            _LAST_BATCH[chat_id] = batch
            await send_chat_text(
                chat_id,
                f"归档模式已开启（批号 {batch}）。连发图片将自动归档为原始证据，发「结束」退出",
            )
            return

        # 「附件 批号 XXX」：把最近一张图片归档为任务原始证据附件
        if not pairs and "附件" in text:
            if await _deny_without_perm(chat_id, perms, "quality:task:fill", "附件归档"):
                return
            _prune_stale_state()
            info = _LAST_IMAGE.get(chat_id)
            if not info:
                await send_chat_text(chat_id, "尚未收到图片，请先发送图片，再回复「附件 批号 XXX」")
                return
            async with async_session_factory() as db:
                task = await _resolve_task_by_batch(db, batch)
                if not task:
                    await send_chat_text(chat_id, f"批号 {batch} 未找到任务，无法归档")
                    return
                image_data = await _download_image(info["message_id"], info["file_key"])
                if image_data is None:
                    await send_chat_text(chat_id, "图片下载失败，请重发图片")
                    return
                filename = f"机器人上传_{info['file_key'][:12]}.jpg"
                object_key = f"{task.id}/{uuid.uuid4().hex[:12]}_{filename}"
                quality_storage.upload_attachment(object_key, image_data, "image/jpeg")
                from app.modules.quality.repository import create_task_attachment

                await create_task_attachment(db, {
                    "task_id": task.id, "filename": filename, "content_type": "image/jpeg",
                    "object_key": object_key, "size": len(image_data),
                    "uploaded_by": user.id,
                    "source": "manual", "remark": "机器人图片消息自动归档",
                })
                await db.commit()
            _LAST_IMAGE.pop(chat_id, None)
            _LAST_IMAGE_TS.pop(chat_id, None)
            await send_chat_text(chat_id, f"图片已归档为批号 {batch} 的原始证据附件，可在任务详情中查看")
            return

        # 「建任务 批号 XXX」：批号自动识别代号 标准文件（可多选）建任务卡片
        if not pairs and "建任务" in text:
            if await _deny_without_perm(chat_id, perms, "quality:task:create", "建任务"):
                return
            from app.modules.quality.feishu.message import (
                send_create_task_card,
                send_pick_doc_card,
            )

            # 已存在任务：不允许重复创建/编辑，回执状态并下发填报卡片
            existing = await _resolve_task_by_batch(db, batch)
            if existing:
                await _reply_existing_task(chat_id, batch, existing)
                return
            matched = await _resolve_docs_by_batch(db, batch)
            if not matched:
                known = await _known_codes(db)
                await send_chat_text(
                    chat_id,
                    f"批号 {batch} 开头未匹配产品代号（标准库代号：{'、'.join(known) or '未配置'}），无法建任务",
                )
                return
            doc_dicts = [_doc_to_card_dict(d) for d in matched]
            if len(matched) == 1:
                await send_create_task_card(chat_id, batch, doc_dicts)
            else:
                _PENDING_DOC_SELECT.pop(batch, None)
                await send_pick_doc_card(chat_id, batch, doc_dicts, set())
            return

        # 「修正 批号 X 项目 值」：覆盖已填结果重新判定（复核人/检验员改错）
        if pairs and "修正" in text:
            if await _deny_without_perm(chat_id, perms, "quality:task:fill", "修正"):
                return
            async with async_session_factory() as db:
                task = await _resolve_task_by_batch(db, batch)
                if not task:
                    await send_chat_text(chat_id, f"批号 {batch} 未找到任务")
                    return
                if task.status not in ("in_progress", "pending_review"):
                    await send_chat_text(chat_id, f"批号 {batch} 状态为 {task.status}，不可修正")
                    return
                rows = await list_test_results(db, task.id)
                norm_rows = {TestTaskService._norm_name(r.item_name): r for r in rows}
                fix_updates = []
                done: list[str] = []
                for name, value_str in pairs:
                    value = float(value_str)
                    row = norm_rows.get(TestTaskService._norm_name(name))
                    if row is None or row.judge_mode != "auto":
                        continue
                    verdict = TestTaskService._judge_value(
                        row.operator, row.limit_min, row.limit_max, value
                    )
                    if verdict is None:
                        continue
                    unit = TestTaskService._unit_of(row.standard_text)
                    if verdict is False:
                        # 不合格不落库：仅发提醒
                        from app.modules.quality.feishu.fill_service import (
                            notify_unqualified,
                        )
                        spawn_background(notify_unqualified(
                            task.product_name, task.batch_number, row.item_name,
                            f"{value}{unit}", _limit_text(row, unit), origin_chat_id=chat_id,
                        ))
                        done.append(f"{row.item_name}={value}{unit}（不合格，未落库）")
                        continue
                    fix_updates.append({
                        "result_id": row.id, "result_text": str(value), "result_value": value,
                        "is_pass": True, "source": "manual", "inspection_record_id": None,
                        "filled_by": user.id, "filled_at": datetime.now(UTC),
                    })
                    done.append(f"{row.item_name}={value}{unit}（合格，已修正）")
                if fix_updates:
                    await update_test_results_fill(db, fix_updates)
                    if task.status == "pending_review":
                        # 待复核期间修正：已通过的复核对新值不再成立——清空重新计数
                        # （与网页填报同口径，此前漏清会出现「复核通过的是旧值」）
                        from app.modules.quality.repository import (
                            soft_delete_task_reviews,
                        )

                        await soft_delete_task_reviews(db, task.id)
                await db.commit()
            _LAST_BATCH[chat_id] = batch
            await send_chat_text(chat_id, f"批号 {batch} 修正：\n" + ("\n".join(done) if done else "未识别到可修正的项目"))
            return

        # 「进度 批号 XXX」/「批号 X 还差什么」：进度查询（五态：未创建/待分配/填报中/待复核/已出报）
        if not pairs and ("进度" in text or "还差" in text or "待填" in text or "差什么" in text):
            t = await _resolve_task_by_batch(db, batch)
            if not t:
                await send_chat_text(
                    chat_id,
                    f"批号 {batch} 未创建任务（可发送「建任务 批号 {batch}」创建）",
                )
                return
            _LAST_BATCH[chat_id] = batch
            await send_chat_text(chat_id, await _build_progress_text(db, batch, t))
            return

        task = await _resolve_task_by_batch(db, batch)
        if not task:
            await send_chat_text(chat_id, f"未找到批号 {batch} 的检验任务，请先在系统建任务")
            return
        if task.status != "in_progress":
            hint = {
                "pending_review": "待复核中，请专员审核",
                "completed": "已完成（已出报）",
                "void": "已作废",
            }.get(task.status, task.status)
            await send_chat_text(chat_id, f"批号 {batch} 的任务状态为 {hint}，不可填报")
            return

        # 只发「填报 批号 XXX」无数值 发表单卡片
        if not pairs and ("填报" in text or "填写" in text):
            from app.modules.quality.feishu.message import send_fill_card

            rows = await list_test_results(db, task.id)
            bio_rows, chem_rows = _unfilled_groups(rows)
            if not bio_rows and not chem_rows:
                await send_chat_text(
                    chat_id,
                    f"批号 {batch} 的数值型项目已全部填写，或剩余项目均由液相计算表解析覆盖（请上传计算表自动填入）",
                )
                return
            filled_count = sum(1 for r in rows if r.is_pass is not None)
            await send_fill_card(
                chat_id, batch, [("生物组", bio_rows), ("理化组", chem_rows)],
                progress=f"已填 {filled_count}/{len(rows)}",
            )
            return

        if await _deny_without_perm(chat_id, perms, "quality:task:fill", "结果填报"):
            return
        rows = await list_test_results(db, task.id)
        norm_rows = {TestTaskService._norm_name(r.item_name): r for r in rows}
        updates: list[dict[str, Any]] = []
        filled: list[str] = []
        problems: list[str] = []
        unmatched_names: list[str] = []
        alerts: list[str] = []  # 不合格明细（不落库，仅发提醒）
        for name, value_str in pairs:
            value = float(value_str)
            row = norm_rows.get(TestTaskService._norm_name(name))
            if row is None:
                unmatched_names.append(name)
                continue
            # 相同 SOP 号自动匹配：填一次，同 SOP 的未填行按各自限度判定落库
            sop = _norm_sop(row.sop_no)
            targets = (
                [r for r in rows if _norm_sop(r.sop_no) == sop and r.is_pass is None] if sop else [row]
            )
            for target in targets:
                if target.judge_mode == "manual":
                    problems.append(f"{target.item_name} 为文字型项目，请用「文字项一键合格」或人工判定")
                    continue
                verdict = TestTaskService._judge_value(
                    target.operator, target.limit_min, target.limit_max, value
                )
                if verdict is None:
                    problems.append(f"{target.item_name} 限度缺失，无法自动判定")
                    continue
                unit = TestTaskService._unit_of(target.standard_text)
                if verdict is False:
                    # 不合格不落库：仅发提醒，由人工处理
                    try:
                        from app.modules.quality.feishu.fill_service import (
                            notify_unqualified,
                        )
                        spawn_background(notify_unqualified(
                            task.product_name, task.batch_number, target.item_name,
                            f"{value}{unit}", _limit_text(target, unit), origin_chat_id=chat_id,
                        ))
                    except Exception:
                        logger.exception("不合格提醒推送失败")
                    alerts.append(
                        f"{target.item_name}={value}{unit}（限度 {_limit_text(target, unit)}）"
                    )
                    continue
                updates.append({
                    "result_id": target.id,
                    "result_text": str(value),
                    "result_value": value,
                    "is_pass": verdict,
                    "source": "manual",
                    "inspection_record_id": None,
                    "filled_by": user.id,
                    "filled_at": datetime.now(UTC),
                })
                filled.append(f"{target.item_name}={value}{unit}（合格）")
        if updates:
            await update_test_results_fill(db, updates)
        advanced = await TestTaskService.auto_advance_pending_review(db, task.id)
        await db.commit()

    lines = [f"批号 {batch} 已落库 {len(filled)} 项："]
    if filled:
        lines.append("，".join(filled))
    if advanced:
        lines.append("已全部填报完成，进入待复核，请专员审核")
    if unmatched_names:
        lines.append("未匹配项目：" + "、".join(unmatched_names) + "（请核对标准库项目名）")
    if problems:
        lines.append("" + "；".join(problems))
    if alerts:
        lines.append("不合格未落库：")
        lines.extend(f"- {a}" for a in alerts)
        lines.append("请人工处理")
    await send_chat_text(chat_id, "\n".join(lines))
