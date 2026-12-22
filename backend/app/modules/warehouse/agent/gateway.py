"""仓储 Agent gateway — 事件入口与组装层（S1 ticket 02 / S2 ticket 05）。

职责（spec Implementation Decisions 4/8）：
- 事件去重（Redis SETNX，仿 platform/integrations/feishu/event_handler）
- 机器人自身消息排除（sender_type=app / 机器人 open_id）
- 群聊仅 @提及响应；私聊全响应
- 会话定位（chat_id + open_id → warehouse_agent_sessions upsert）
- 消息类型路由：文本 → Runner（占位/结果卡片两段式发送）；图片 → 识别
  Pipeline（占位卡片 + create_task 后台：下载 im 原图 → vision 识别 →
  主数据对齐 → 确认卡片，失败降级话术含失败阶段 + audit）；post 富文本
  （文图混合，2026-09-23）→ 有图走识别管线（多图逐张各起任务，用户手打
  文字注入识别提示词）、纯文字走对话链路；其余类型（文件/音频/合并转发
  等）回「暂不支持」提示卡 + ignored 审计（不再静默丢弃）
- 卡片按钮回调路由（card.action.trigger → ConfirmService，按 scene 分发留扩展）
- 异常兜底：任何处理异常 → 降级话术卡片 + audit 记 error

发送通道只消费票01 的公共接口（warehouse/feishu/notification.py 的
send_card / send_card_to_user），测试经模块级 dry_run 或 _db_session 注入口隔离。
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.warehouse import confirm_request
from app.modules.warehouse.agent import (  # noqa: F401 — pipeline 导入即注册 scene=receipt 确认回调（票03 桩，票04 换 submit_receipt）；卡片回调路由依赖此注册
    confirm,
    pipeline,
)
from app.modules.warehouse.agent import repository as agent_repository
from app.modules.warehouse.agent.cards import (
    build_card,
    render_reply_card,
    render_text_card,
)
from app.modules.warehouse.agent.pipeline import (
    FINISHED_RECEIPT_SCENE,
    align_finished_receipt,
    align_receipt,
    create_receipt_draft,
    mark_aligned,
    mark_finished_aligned,
    recognize_finished_receipt,
    recognize_receipt,
    send_confirm_card,
)
from app.modules.warehouse.agent.pipeline.recognizer import (
    DOC_TYPE_FINISHED,
    classify_document,
    detect_rotation,
)
from app.modules.warehouse.agent.runner import get_runner
from app.modules.warehouse.ai_audit.context import warehouse_audit_scope
from app.modules.warehouse.ai_config.exceptions import ScenarioDisabledError
from app.modules.warehouse.feishu import media, notification
from app.modules.warehouse.feishu.event_client import on_event
from app.modules.warehouse.models import WarehouseAgentSession
from app.modules.warehouse.ops_config.runtime_store import runtime_store

logger = logging.getLogger(__name__)

# 仓库管理机器人 open_id（spec：去重时排除机器人自身消息）。
# 部署身份走 env（WAREHOUSE_FEISHU_BOT_OPEN_ID），未配置回退默认值。
_DEFAULT_BOT_OPEN_ID = "ou_260db4ff7c9b361b9374c9516d3766ab"


def bot_open_id() -> str:
    from app.core.config import get_settings

    return get_settings().WAREHOUSE_FEISHU_BOT_OPEN_ID or _DEFAULT_BOT_OPEN_ID

# Redis 去重（仿 platform event_handler：feishu:msg:{message_id} SETNX EX 120）
DEDUP_KEY_PREFIX = "feishu:msg:"
DEDUP_TTL_SECONDS = 120


# ── 数据库会话注入口 ──
# 生产：应用全局工厂，ctx 退出统一 commit（gateway 不在各步骤散落 commit）。
# 测试：monkeypatch gateway._db_session 为包装测试 session 的无 commit 上下文，
#       随 conftest db_session fixture 的 rollback 一并回滚，保证用例间隔离。


@asynccontextmanager
async def _production_db() -> AsyncIterator[AsyncSession]:
    from app.core.database import async_session_factory

    async with async_session_factory() as session:
        yield session
        await session.commit()


_db_session: Callable[[], AbstractAsyncContextManager[AsyncSession]] = _production_db


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


# ── 事件解析 helper（纯函数）──


def _sender_open_id(event: dict[str, Any]) -> str:
    sender = event.get("sender") or {}
    sender_id = sender.get("sender_id") or {}
    if isinstance(sender_id, dict):
        return str(sender_id.get("open_id") or "")
    return ""


def _mentioned_bot(mentions: list[dict[str, Any]] | None) -> bool:
    """群聊 @提及检测：mentions 中任一 id.open_id 为机器人即命中。"""
    for mention in mentions or []:
        mention_id = mention.get("id") or {}
        if isinstance(mention_id, dict) and mention_id.get("open_id") == bot_open_id():
            return True
    return False


def _parse_content_dict(message: dict[str, Any]) -> dict[str, Any]:
    """消息 content（JSON 字符串或 dict）→ dict；解析失败返回空 dict。"""
    content = message.get("content")
    try:
        data = json.loads(content) if isinstance(content, str) else (content or {})
    except json.JSONDecodeError:
        logger.warning("仓库网关消息 content 解析失败: %s", str(content)[:100])
        return {}
    return data if isinstance(data, dict) else {}


def _extract_text(message: dict[str, Any]) -> str:
    """解析消息 content JSON 的 text 字段，并把 @占位符替换为可读名称。"""
    data = _parse_content_dict(message)
    text = str(data.get("text") or "")
    for mention in message.get("mentions") or []:
        key = str(mention.get("key") or "")
        if key:
            text = text.replace(key, f"@{mention.get('name') or ''}".strip())
    return text.strip()


def _extract_image_key(message: dict[str, Any]) -> str:
    """图片消息 content 中的图片 key（im.message.receive_v1 实测为
    ``{"image_key": "img_v3_…"}``；download_im_image 的 file_key 参数）。"""
    data = _parse_content_dict(message)
    return str(data.get("image_key") or data.get("file_key") or "")


def _post_body(message: dict[str, Any]) -> dict[str, Any]:
    """post 富文本 content 的 body（新格式顶层 / 老格式 locale 键内层）。

    新格式 ``{"title": …, "content": [[…]]}``；老格式 ``{"zh_cn": {"title":
    …, "content": [[…]]}}``（取第一个含 content 列表的 locale）。两者都
    不匹配返回空 dict（调用方按空 post 处理）。
    """
    data = _parse_content_dict(message)
    if isinstance(data.get("content"), list):
        return data
    for value in data.values():
        if isinstance(value, dict) and isinstance(value.get("content"), list):
            return value
    return {}


def _extract_post_parts(message: dict[str, Any]) -> tuple[str, list[str]]:
    """解析 post 富文本消息 → (拼接文字, image_key 列表)。

    背景（2026-09-23 群聊未回复事故）：文图混合消息是 post 类型，此前
    被类型路由静默丢弃。text/a 段拼入文字；at 段跳过机器人自身、其余
    替换为 @名字；img 段收集 image_key（与纯图消息同源，download_im_image
    按 message_id+image_key 下载）；emotion/media 等段忽略。段落间以换行
    拼接。解析失败返回 ("", [])。
    """
    body = _post_body(message)
    lines: list[str] = []
    image_keys: list[str] = []
    title = str(body.get("title") or "").strip()
    if title:
        lines.append(title)
    for paragraph in body.get("content") or []:
        if not isinstance(paragraph, list):
            continue
        parts: list[str] = []
        for element in paragraph:
            if not isinstance(element, dict):
                continue
            tag = str(element.get("tag") or "")
            if tag == "text":
                parts.append(str(element.get("text") or ""))
            elif tag == "a":
                parts.append(str(element.get("text") or element.get("href") or ""))
            elif tag == "at":
                if str(element.get("user_id") or "") == bot_open_id():
                    continue  # @机器人自身是路由噪音，不进文字
                parts.append(f"@{element.get('user_name') or ''}".strip())
            elif tag == "img":
                key = str(element.get("image_key") or "").strip()
                if key:
                    image_keys.append(key)
        line = "".join(parts).strip()
        if line:
            lines.append(line)
    return "\n".join(lines).strip(), image_keys


async def _try_acquire_dedup(message_id: str) -> bool:
    """Redis SETNX 去重；Redis 异常时降级放行（不因缓存故障丢消息）。"""
    from app.core.redis import redis_client

    try:
        acquired = await redis_client.set(
            f"{DEDUP_KEY_PREFIX}{message_id}", "1", ex=DEDUP_TTL_SECONDS, nx=True
        )
        return bool(acquired)
    except Exception:
        logger.exception("仓库网关去重 Redis 异常，降级放行")
        return True


# ── 卡片构建（飞书卡片 JSON 2.0，根结构复用 cards.build_card）──


def _build_card(
    *, title: str, template: str, markdown: str
) -> dict[str, Any]:
    return build_card(
        title=title,
        template=template,
        elements=[{"tag": "markdown", "content": markdown}],
    )


def _build_image_processing_card(image_count: int = 1) -> dict[str, Any]:
    """图片消息占位卡片（票05：识别 Pipeline 后台异步，完成后另发确认卡片）。

    post 多图时逐张各起一个识别任务（2026-09-23 决策），文案提示会分别
    发送确认卡片。
    """
    if image_count > 1:
        markdown = (
            f"已收到 {image_count} 张图片，正在逐张识别，"
            "每张完成后会分别发送确认卡片。"
        )
    else:
        markdown = "已收到图片，正在识别解析图片信息，完成后会发送确认卡片。"
    return _build_card(
        title="🖼 正在识别，请稍候…",
        template="blue",
        markdown=markdown,
    )


def _build_unsupported_type_card(msg_type: str) -> dict[str, Any]:
    """不支持的消息类型提示卡（文件/音频/表情包/合并转发/空 post 等）。

    2026-09-23 前这些类型在类型路由处静默 return——无回复、无审计，
    是排查盲区（群聊文图混合未回复事故的连带治理）；现在回提示卡+审计。
    """
    return _build_card(
        title="🤔 暂不支持该消息类型",
        template="orange",
        markdown=(
            f"已收到你的「{msg_type}」类型消息，但暂不支持处理。\n"
            "我目前支持：**文字**、**图片**（送货单 / 成品入库单识别）、"
            "以及文字+图片混合消息。\n请改用文字描述，或直接发送图片。"
        ),
    )


def _build_image_unsupported_card() -> dict[str, Any]:
    """图片格式不支持降级卡片（手机拍照 HEIC 等格式嗅探命中）。"""
    return _build_card(
        title="📷 图片格式暂不支持",
        template="orange",
        markdown=(
            "目前仅支持 JPG / PNG 格式的送货单图片。\n"
            "请用手机相机重新拍摄后发送，或将图片转换为 JPG / PNG 再试。"
        ),
    )


def _build_receipt_failed_card(stage: str) -> dict[str, Any]:
    """图片识别失败降级卡片（含失败阶段，spec 决策 8）。"""
    return _build_card(
        title="⚠️ 图片识别失败",
        template="red",
        markdown=(
            f"图片处理在「{stage}」阶段失败，已记录并排查。\n"
            "请稍后重试；也可直接用文字描述入库信息。"
        ),
    )


def _build_error_card() -> dict[str, Any]:
    return _build_card(
        title="⚠️ 处理失败",
        template="red",
        markdown=(
            "抱歉，刚才的处理出了点问题，已记录并在排查。\n"
            "请稍后重试，或换个问法再试试。"
        ),
    )


def _build_disabled_card(feature: str) -> dict[str, Any]:
    return _build_card(
        title="⏸️ 功能临时停用",
        template="yellow",
        markdown=(
            f"{feature}已临时停用（管理员熔断）。\n"
            "如需恢复请联系系统管理员。"
        ),
    )


# ── 图片识别后台任务（票05：占位卡片即回，Pipeline 异步执行）──
# 持强引用防 create_task 结果被 GC（asyncio 官方推荐模式）；完成自动移除。
# 测试经 await asyncio.wait(gateway._background_tasks) 等待后台任务收尾。

_background_tasks: set[asyncio.Task[None]] = set()


async def _arm_hardware_inbound(chat_id: str) -> None:
    """武装会话级五金入库意图（10 分钟）：期间裸发照片也走五金图片链。

    2026-11-19 真机：用户说「五金入库」后紧接着裸发送货单照片，按消息级
    关键词路由进了原辅料链（GMP 必提信息卡）。意图随会话延续才符合自然
    交互；原辅料用户不说五金入库，不受影响。best-effort，Redis 故障静默。
    """
    try:
        from app.core.redis import redis_client

        await redis_client.set(f"wh:hw_inbound:{chat_id}", "1", ex=600)
    except Exception:  # noqa: BLE001 — 标志失败回落消息级关键词路由
        pass


async def _hardware_inbound_armed(chat_id: str) -> bool:
    """会话是否在五金入库意图窗口内（10 分钟）。"""
    try:
        from app.core.redis import redis_client

        return bool(await redis_client.get(f"wh:hw_inbound:{chat_id}"))
    except Exception:  # noqa: BLE001
        return False


def _spawn_receipt_task(coro: Coroutine[Any, Any, None]) -> None:
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def _process_hardware_excel_task(
    *, chat_id: str, chat_type: str, open_id: str, message_id: str,
    file_key: str, file_name: str, started: float,
) -> Coroutine[Any, Any, None]:
    """五金 Excel 入库任务（gateway_excel.process_hardware_excel 薄包装）。"""
    from app.modules.warehouse.hardware.gateway_excel import process_hardware_excel

    return process_hardware_excel(
        chat_id=chat_id, chat_type=chat_type, open_id=open_id,
        message_id=message_id, file_key=file_key, file_name=file_name,
        started=started,
    )


async def _send_card_to(
    *, chat_id: str, chat_type: str, open_id: str, card: dict[str, Any]
) -> None:
    """按会话形态选择发送通道：群聊 send_card / 私聊 send_card_to_user。

    发送失败（notification 返回失败语义）只记日志不抛异常——不能因发送
    通道抖动中断后续处理。
    """
    if chat_type == "group":
        message_id = await notification.send_card(chat_id, card)
        if message_id is None:
            logger.warning("仓库网关群卡片发送失败: chat_id=%s", chat_id)
    else:
        sent = await notification.send_card_to_user(open_id, card)
        if not sent:
            logger.warning("仓库网关私聊卡片发送失败: open_id=%s", open_id)


async def _record_gateway_audit(
    *,
    started: float,
    tool_name: str,
    args_summary: dict[str, Any],
    result_status: str,
    session_id: uuid.UUID | None = None,
    error_code: str | None = None,
) -> None:
    """独立事务写审计；写失败只记日志（审计不阻断主流程）。"""
    try:
        async with _db_session() as db:
            await agent_repository.insert_agent_audit(
                db,
                tool_name=tool_name,
                args_summary=args_summary,
                result_status=result_status,
                error_code=error_code,
                duration_ms=_elapsed_ms(started),
                session_id=session_id,
            )
    except Exception:
        logger.exception("仓库网关审计写入失败")


async def _degrade_missing_image(
    *,
    started: float,
    chat_type: str,
    msg_type: str,
    chat_id: str,
    open_id: str,
) -> None:
    """图片事件缺定位信息（message_id/image_key）的降级：失败卡 + 审计。"""
    try:
        await _send_card_to(
            chat_id=chat_id, chat_type=chat_type, open_id=open_id,
            card=_build_receipt_failed_card("读取图片信息"),
        )
    except Exception:
        logger.exception("仓库网关图片降级卡片发送失败")
    await _record_gateway_audit(
        started=started,
        tool_name="gateway",
        args_summary={"chat_type": chat_type, "message_type": msg_type},
        result_status="error",
        error_code="missing_image_key",
    )


# ── im.message.receive_v1 处理器 ──


def _scene_hint(text: str) -> str | None:
    """登记意图的场景预判（确定性路由提示，注入本轮上下文）。

    背景：同会话第二段登记易被第一段的历史/草稿带偏（live 实测），静态
    系统提示词约束不足——按关键词把场景提示作为近因消息注入，遵循度高。
    """
    t = text.lower().replace(" ", "").replace("　", "")
    # 通知签字人排在报表前面判：「提醒易制毒平衡表的签字人签字」里也带着「易制毒」「平衡表」
    if "签字" in t and ("通知" in t or "提醒" in t) and ("平衡表" in t or "易制毒" in t):
        return (
            "【场景提示】用户要通知 / 提醒易制毒平衡表的签字人去签字：调用 "
            "remind_precursor_signers，month 传 YYYY-MM（没说月份就按刚才发的那份表）；"
            "这是提醒签字，不要再发平衡表文件。"
        )
    if "易制毒" in t and (
        "平衡表" in t or "报表" in t or "月报" in t or "三表" in t
    ):
        return (
            "【场景提示】本次消息涉及易制毒平衡表/报表：用户要某个月的表（生成/"
            "导出/发我）时调用 export_precursor_balance_sheet，month 传 YYYY-MM"
            "（「本月/上月」换算成具体月份，没说月份先问清），Excel 会自动发到"
            "本会话，不要用文字拼表格数据代替；只是询问流程或签字方法时直接作答、"
            "不发文件。禁止调用登记类工具。"
        )
    if "登记" in t and ("gmp" in t or "gmp" in text.lower()):
        return (
            "【场景提示】本次任务为 GMP 物料出库登记：必须调用 create_gmp_draft "
            "收集字段，禁止调用其他登记工具。"
        )
    if "登记" in t and "成品出库" in t:
        return (
            "【场景提示】本次任务为成品出库登记：必须调用 create_finished_outbound_draft "
            "收集字段，禁止调用其他登记工具。"
        )
    if "成品入库" in t and "登记" in t:
        return (
            "【场景提示】本次任务为成品入库登记：必须调用 create_finished_receipt_draft "
            "收集字段，禁止调用其他登记工具。"
        )
    if "领料" in t or "领用" in t:
        return (
            "【场景提示】本次任务为领料登记（先进先出批次匹配）：必须调用 "
            "create_picking_draft 收集字段，禁止调用其他登记工具。"
        )
    if "准入" in t and "供应商" in t:
        return (
            "【场景提示】本次任务为供应商准入申请：必须调用 "
            "create_supplier_admission 收集字段，禁止调用其他登记工具。"
        )
    return None

@on_event("im.message.receive_v1")
async def handle_im_message(event: dict[str, Any]) -> None:
    """飞书消息事件入口（event_client._dispatch 分发的 event dict）。"""
    started = time.monotonic()
    message = event.get("message") or {}
    message_id = str(message.get("message_id") or "")
    chat_id = str(message.get("chat_id") or "")
    chat_type = str(message.get("chat_type") or "")
    msg_type = str(message.get("message_type") or "")
    open_id = _sender_open_id(event)
    mentions = message.get("mentions")
    logger.info(
        "仓库网关收到消息: type=%s chat_type=%s sender=%s message_id=%s",
        msg_type, chat_type, open_id[:20], message_id,
    )

    # 1. 机器人自身消息排除（事件标记 sender_type=app 或机器人 open_id）
    sender_type = str((event.get("sender") or {}).get("sender_type") or "")
    if sender_type == "app" or open_id == bot_open_id():
        return

    # 2. Redis 去重（同 message_id 二次投递只处理一次）
    if message_id and not await _try_acquire_dedup(message_id):
        logger.info("仓库网关重复消息忽略: message_id=%s", message_id)
        return

    # 3. 群聊仅响应 @提及；私聊全响应
    if chat_type == "group" and not _mentioned_bot(mentions):
        return

    # 3.5 收到确认：回复 OK 表情（add_reaction 内部吞错，不阻断主流程）
    if message_id:
        await notification.add_reaction(message_id, "OK")

    # 4. 消息类型路由：image / post（文图混合，2026-09-23 支持）→ 图片
    #    识别管线（多图逐张各起任务，用户手打文字注入识别提示词）；post
    #    纯文字 → 对话链路；text → Runner；其余类型回提示卡 + 审计
    user_text = ""
    image_keys: list[str] = []
    if msg_type == "image":
        key = _extract_image_key(message)
        image_keys = [key] if key else []
    elif msg_type == "post":
        user_text, image_keys = _extract_post_parts(message)

    if image_keys:
        if not message_id:
            # 事件缺 message_id：无法下载图片，直接降级
            logger.warning(
                "仓库网关图片事件缺 message_id: chat_id=%s image_keys=%d",
                chat_id, len(image_keys),
            )
            await _degrade_missing_image(
                started=started, chat_type=chat_type, msg_type=msg_type,
                chat_id=chat_id, open_id=open_id,
            )
            return
        # 五金库意图路由（M2）：文本含「五金」→ 五金送货单入库链
        # （hardware_receipt_recognition 场景 + hardware_receipts 草稿）
        from app.modules.warehouse.hardware.gateway_inbound import (
            has_hardware_intent,
            process_hardware_image,
        )

        if has_hardware_intent(user_text) or await _hardware_inbound_armed(chat_id):
            await _arm_hardware_inbound(chat_id)  # 续期：连续多张照片都走五金链
            try:
                await _send_card_to(
                    chat_id=chat_id, chat_type=chat_type, open_id=open_id,
                    card=_build_image_processing_card(len(image_keys)),
                )
            except Exception:
                logger.exception("仓库网关五金图片占位卡片发送失败")
            for image_key in image_keys:
                _spawn_receipt_task(
                    process_hardware_image(
                        chat_id=chat_id,
                        chat_type=chat_type,
                        open_id=open_id,
                        message_id=message_id,
                        image_key=image_key,
                        user_text=user_text,
                        msg_type=msg_type,
                        started=started,
                    )
                )
            return
        # 占位卡片先回（识别为分钟级耗时，Pipeline 后台异步跑）
        try:
            await _send_card_to(
                chat_id=chat_id, chat_type=chat_type, open_id=open_id,
                card=_build_image_processing_card(len(image_keys)),
            )
        except Exception:
            logger.exception("仓库网关图片占位卡片发送失败")
        for image_key in image_keys:
            _spawn_receipt_task(
                _process_receipt_image(
                    chat_id=chat_id,
                    chat_type=chat_type,
                    open_id=open_id,
                    message_id=message_id,
                    image_key=image_key,
                    user_text=user_text,
                    msg_type=msg_type,
                    started=started,
                )
            )
        return

    if msg_type == "image":
        # content 缺 image_key：无法下载，直接降级
        logger.warning(
            "仓库网关图片事件缺少定位信息: message_id=%s image_key=%r",
            message_id, "",
        )
        await _degrade_missing_image(
            started=started, chat_type=chat_type, msg_type=msg_type,
            chat_id=chat_id, open_id=open_id,
        )
        return

    if msg_type == "post" and user_text:
        # 纯文字 post（富文本无图）：作为普通文字进对话链路
        await _handle_text_message(
            chat_id=chat_id, chat_type=chat_type, open_id=open_id,
            text=user_text, started=started,
        )
        return

    if msg_type == "file":
        # 五金库 Excel 入库（2026-11-13）：发 xlsx → 解析草稿确认卡。
        # 群聊需 @提及（上方已统一拦截）；私聊按扩展名试探。
        import json as _json

        try:
            file_content = _json.loads(message.get("content") or "{}")
        except _json.JSONDecodeError:
            file_content = {}
        file_name = str(file_content.get("file_name") or "")
        file_key = str(file_content.get("file_key") or "")
        from app.modules.warehouse.hardware.gateway_excel import sniff_excel_filename

        if file_key and message_id and sniff_excel_filename(file_name):
            _spawn_receipt_task(
                _process_hardware_excel_task(
                    chat_id=chat_id, chat_type=chat_type, open_id=open_id,
                    message_id=message_id, file_key=file_key, file_name=file_name,
                    started=started,
                )
            )
            return
        # 非 Excel 文件：维持提示卡 + 审计口径
        try:
            await _send_card_to(
                chat_id=chat_id, chat_type=chat_type, open_id=open_id,
                card=_build_unsupported_type_card(msg_type),
            )
        except Exception:
            logger.exception("仓库网关不支持类型提示卡发送失败")
        await _record_gateway_audit(
            started=started,
            tool_name="gateway",
            args_summary={"chat_type": chat_type, "message_type": msg_type,
                          "file_name": file_name[:60]},
            result_status="ignored",
            error_code="unsupported_message_type",
        )
        return

    if msg_type != "text":
        # 其余类型（文件/音频/表情包/合并转发、无有效内容的 post）：
        # 回提示卡 + 审计。2026-09-23 前此处静默 return——无回复、无审计，
        # 是群聊文图混合未回复事故的排查盲区。
        try:
            await _send_card_to(
                chat_id=chat_id, chat_type=chat_type, open_id=open_id,
                card=_build_unsupported_type_card(msg_type),
            )
        except Exception:
            logger.exception("仓库网关不支持类型提示卡发送失败")
        await _record_gateway_audit(
            started=started,
            tool_name="gateway",
            args_summary={"chat_type": chat_type, "message_type": msg_type},
            result_status="ignored",
            error_code="unsupported_message_type",
        )
        return

    text = _extract_text(message)
    if not text:
        return
    await _handle_text_message(
        chat_id=chat_id, chat_type=chat_type, open_id=open_id, text=text, started=started
    )


async def _patch_confirm_card(draft: Any, state: str) -> None:
    """PATCH 更新原确认卡片状态（登记中/已登记/失败），message_id 取 Redis。"""

    from app.core.redis import redis_client
    from app.modules.warehouse.agent import cards
    from app.modules.warehouse.feishu import notification

    try:
        raw = await redis_client.get(f"wh:draft:card:{draft.id}")
        if not raw:
            return
        message_id = raw.decode() if isinstance(raw, bytes) else str(raw)
        if state == "processing":
            card = cards.render_confirm_status_card(
                draft, state="processing", title="⏳ 登记中"
            )
        elif getattr(draft, "scene", "") == "hardware_receipt":
            card = cards.render_confirm_status_card(
                draft, state="done", title="✅ 入库成功",
                done_text="✅ **入库成功**（物资已入账，批次与流水已生成）",
            )
        else:
            card = cards.render_confirm_status_card(
                draft, state="done", title="✅ 登记完成"
            )
        await notification.update_card(message_id, card)
    except Exception:  # noqa: BLE001 — 卡片状态更新失败不阻断主流程
        logger.warning("确认卡片状态更新失败: draft_no=%s state=%s", draft.draft_no, state)


async def _run_submit_background(
    draft_id: uuid.UUID, *, after: asyncio.Task[None] | None = None
) -> None:
    """后台执行登记提交（submit 类场景确认后）：回调 → 回执按原渠道发送。

    独立 DB 会话（确认门事务已提交 confirmed 状态）；异常置 failed + 失败
    回执，不静默。回执渠道：draft.chat_id（群/私聊原渠道）优先，缺失回落
    发起人私聊。
    after：确认时甩出的「登记中」PATCH task——终态 PATCH 前必须 await 它，
    防止 submit 秒完成时 done/failed 先落、processing 后到把终态盖住
    （2026-11-19 真机实锤：卡片停「登记中」而 DB 已入账）。
    """
    from app.modules.warehouse.agent.pipeline.draft_flow import (
        SCENE_CONFIG,
        DraftFlowError,
    )

    try:
        async with _db_session() as db:
            draft = await agent_repository.get_agent_draft(db, draft_id)
            if draft is None or draft.status != "confirmed":
                return  # 幂等：状态已被处理/作废
            if after is not None:
                try:
                    await after
                except Exception:  # noqa: BLE001 — 先序 task 异常不阻断提交
                    pass
            cfg = SCENE_CONFIG.get(draft.scene)
            submit_fn = cfg.submit if cfg else None
            if submit_fn is None:
                return
            try:
                await submit_fn(db, draft)
                await _patch_confirm_card(draft, "done")
            except DraftFlowError as exc:
                logger.error("后台登记执行失败: draft_no=%s err=%s", draft.draft_no, exc)
                await agent_repository.set_agent_draft_status(db, draft, "failed")
                await _send_failure_reply(draft, str(exc))
                await _patch_confirm_card(draft, "failed")
    except Exception:  # noqa: BLE001 — 后台任务顶层兜底
        logger.exception("后台登记任务异常: draft_id=%s", draft_id)
        try:
            async with _db_session() as db:
                draft = await agent_repository.get_agent_draft(db, draft_id)
                if draft is not None and draft.status == "confirmed":
                    await agent_repository.set_agent_draft_status(db, draft, "failed")
                    await _send_failure_reply(draft, "登记执行异常，请重新发起识别或登记")
        except Exception:  # noqa: BLE001
            logger.exception("后台登记失败回执发送异常: draft_id=%s", draft_id)


async def _send_failure_reply(draft: Any, reason: str) -> None:
    """登记失败回执：按发起渠道发送（chat_id 优先，回落私聊）。"""
    from app.modules.warehouse.feishu import notification

    card = build_card(
        title="⚠️ 登记未完成",
        template="red",
        elements=[
            {
                "tag": "markdown",
                "content": "**草稿**："
                + draft.draft_no
                + "\n**原因**："
                + reason
                + "\n请重新发起。",
            }
        ],
    )
    chat_id = (draft.chat_id or "").strip()
    try:
        if chat_id:
            await notification.send_card(chat_id, card)
        else:
            open_id = (draft.created_by_open_id or "").strip()
            if open_id:
                await notification.send_card_to_user(open_id, card)
    except Exception:  # noqa: BLE001
        logger.exception("失败回执发送异常: draft_no=%s", draft.draft_no)


async def _process_receipt_image(
    *,
    chat_id: str,
    chat_type: str,
    open_id: str,
    message_id: str,
    image_key: str,
    started: float,
    user_text: str = "",
    msg_type: str = "image",
) -> None:
    """图片识别 Pipeline 后台任务（票05，spec 决策 8）。

    审计作用域（scenario=receipt_recognition）覆盖整条管线，管线内两次
    LLM 调用经 set_audit_resource 区分（rotate_detect / receipt_parse）。
    ``user_text``：post 文图混合消息的用户手打文字，注入识别提示词
    （冲突时优先采信）；``msg_type`` 透传原始消息类型（post 多图逐张
    任务共用本函数，审计口径需要区分来源）。
    """
    with warehouse_audit_scope(
        "receipt_recognition",
        trace_id=str(uuid.uuid4()),
        chat_id=chat_id,
        user_open_id=open_id,
        channel="feishu",
    ):
        # 场景熔断前置检查：停用时直接回停用卡，不进入识别管线（不下载图片）
        from app.modules.warehouse.ai_config.scenario_store import scenario_store

        if not scenario_store.is_enabled("receipt_recognition"):
            logger.warning("送货单识别场景已熔断: chat_id=%s", chat_id)
            try:
                await _send_card_to(
                    chat_id=chat_id, chat_type=chat_type, open_id=open_id,
                    card=_build_disabled_card("送货单识别"),
                )
            except Exception:
                logger.exception("仓库网关熔断卡片发送失败")
            await _record_gateway_audit(
                started=started,
                tool_name="gateway",
                args_summary={
                    "chat_type": chat_type,
                    "message_type": msg_type,
                    "user_text": user_text[:100],
                },
                result_status="denied",
                error_code="scenario_disabled",
            )
            return
        await _process_receipt_image_inner(
            chat_id=chat_id,
            chat_type=chat_type,
            open_id=open_id,
            message_id=message_id,
            image_key=image_key,
            started=started,
            user_text=user_text,
            msg_type=msg_type,
        )


async def _process_receipt_image_inner(
    *,
    chat_id: str,
    chat_type: str,
    open_id: str,
    message_id: str,
    image_key: str,
    started: float,
    user_text: str = "",
    msg_type: str = "image",
) -> None:
    """图片识别 Pipeline 主体（docstring 见外层包装函数）。"""

    stage = "下载图片"
    try:
        content = await media.download_im_image(message_id, image_key)
        fmt = media.sniff_image_format(content)
        if fmt not in media.SUPPORTED_IMAGE_FORMATS:
            logger.warning(
                "仓库网关图片格式不支持: message_id=%s fmt=%s", message_id, fmt
            )
            await _send_card_to(
                chat_id=chat_id, chat_type=chat_type, open_id=open_id,
                card=_build_image_unsupported_card(),
            )
            await _record_gateway_audit(
                started=started,
                tool_name="gateway",
                args_summary={
                    "chat_type": chat_type,
                    "message_type": msg_type,
                    "stage": stage,
                    "format": fmt,
                },
                result_status="error",
                error_code="unsupported_image_format",
            )
            return

        # 原图挂到 Base（submit 写附件列的 source_image）；失败仅降级为无附件
        image_file_token: str | None = None
        try:
            image_file_token = await media.upload_image(
                content, f"{message_id}.{'png' if fmt == 'png' else 'jpg'}"
            )
        except Exception:  # noqa: BLE001 — 附件上传失败不阻塞识别主链路
            logger.exception("仓库网关原图上传失败（识别继续，无附件）: message_id=%s", message_id)

        stage = "图片识别"
        content_type = "image/png" if fmt == "png" else "image/jpeg"
        image_b64 = base64.b64encode(content).decode()
        # 方向预判+矫正（手机横拍无 EXIF 时像素本身旋转，模型识别大量幻觉）
        rotation = await detect_rotation(image_b64, content_type)
        if rotation:
            from io import BytesIO

            from PIL import Image

            img: Image.Image = Image.open(BytesIO(content))
            img = img.rotate(rotation, expand=True)
            buf = BytesIO()
            img.save(buf, format="JPEG", quality=90)
            content = buf.getvalue()
            image_b64 = base64.b64encode(content).decode()
            content_type = "image/jpeg"
            logger.info("仓库网关图片方向矫正: rotation=%s", rotation)

        # 单据分类预判（V3.0 §4.6）：成品入库单走成品识别分支（独立熔断+
        # 审计作用域）；分类失败/原辅料单回落既有链路（零回归）。
        # classify_document/DOC_TYPE_FINISHED 模块顶部导入（测试打桩点）
        doc_type = await classify_document(image_b64, content_type)

        if doc_type == DOC_TYPE_FINISHED:
            from app.modules.warehouse.ai_audit.context import warehouse_audit_scope
            from app.modules.warehouse.ai_config.scenario_store import scenario_store

            if not scenario_store.is_enabled("finished_receipt_recognition"):
                logger.warning("成品入库识别场景已熔断: chat_id=%s", chat_id)
                try:
                    await _send_card_to(
                        chat_id=chat_id, chat_type=chat_type, open_id=open_id,
                        card=_build_disabled_card("成品入库单识别"),
                    )
                except Exception:
                    logger.exception("仓库网关熔断卡片发送失败")
                await _record_gateway_audit(
                    started=started,
                    tool_name="gateway",
                    args_summary={
                        "chat_type": chat_type,
                        "message_type": msg_type,
                    },
                    result_status="denied",
                    error_code="finished_receipt_scenario_disabled",
                )
                return
            # 独立审计作用域（嵌套安全：contextvars set/reset；成品分支的
            # LLM 调用/失败归 finished_receipt_recognition 而非原辅料链路）
            with warehouse_audit_scope(
                "finished_receipt_recognition",
                trace_id=str(uuid.uuid4()),
                chat_id=chat_id,
                user_open_id=open_id,
                channel="feishu",
            ):
                recognized_finished = await recognize_finished_receipt(
                    image_b64, content_type, user_text=user_text or None
                )
                stage = "对齐与草稿"
                draft_no = ""
                async with _db_session() as db:
                    draft = await create_receipt_draft(
                        db,
                        recognized=recognized_finished,
                        image_file_token=image_file_token,
                        open_id=open_id,
                        chat_id=chat_id,
                        scene=FINISHED_RECEIPT_SCENE,
                    )
                    # 成品名录对齐+字段校验（2026-09-28 A 项，替代裸
                    # mark_direct_aligned）：标准名/对名行集/警示落 aligned；
                    # 对齐器拉取失败内部降级 no-op，链路不阻断
                    aligned_finished = await align_finished_receipt(recognized_finished)
                    await mark_finished_aligned(db, draft, aligned_finished)
                    await send_confirm_card(
                        db,
                        draft,
                        chat_id=chat_id,
                        open_id=open_id if not chat_id else None,
                    )
                    draft_no = draft.draft_no
            logger.info(
                "仓库网关成品入库识别完成: message_id=%s draft_no=%s",
                message_id, draft_no,
            )
            await _record_gateway_audit(
                started=started,
                tool_name="gateway",
                args_summary={
                    "chat_type": chat_type,
                    "message_type": msg_type,
                    "draft_no": draft_no,
                    "doc_type": doc_type,
                    "user_text": user_text[:100],
                },
                result_status="ok",
            )
            return

        recognized = await recognize_receipt(
            image_b64, content_type, user_text=user_text or None
        )

        stage = "对齐与草稿"
        draft_no = ""
        match_confidence = ""
        async with _db_session() as db:
            draft = await create_receipt_draft(
                db,
                recognized=recognized,
                image_file_token=image_file_token,
                open_id=open_id,
                chat_id=chat_id,
            )
            aligned = await align_receipt(recognized)
            await mark_aligned(db, draft, aligned)
            # 群聊发群卡片、私聊发发起人（与 _send_card_to 通道选择同口径）
            # chat_id 统一传（p2p 会话也有 chat_id，确认后 PATCH/回执
            # 按原渠道回复；open_id 作为无 chat_id 时的回落）
            await send_confirm_card(
                db,
                draft,
                chat_id=chat_id,
                open_id=open_id if not chat_id else None,
            )
            draft_no = draft.draft_no
            match_confidence = aligned.match_confidence
    except Exception as exc:
        logger.exception(
            "仓库网关图片识别处理失败: stage=%s message_id=%s", stage, message_id
        )
        try:
            await _send_card_to(
                chat_id=chat_id, chat_type=chat_type, open_id=open_id,
                card=_build_receipt_failed_card(stage),
            )
        except Exception:
            logger.exception("仓库网关图片失败降级卡片发送失败")
        error_code = str(getattr(exc, "code", "") or type(exc).__name__)[:30]
        await _record_gateway_audit(
            started=started,
            tool_name="gateway",
            args_summary={
                "chat_type": chat_type,
                "message_type": msg_type,
                "stage": stage,
            },
            result_status="error",
            error_code=error_code,
        )
        return

    logger.info(
        "仓库网关图片识别完成: message_id=%s draft_no=%s match=%s",
        message_id, draft_no, match_confidence,
    )
    await _record_gateway_audit(
        started=started,
        tool_name="gateway",
        args_summary={
            "chat_type": chat_type,
            "message_type": msg_type,
            "draft_no": draft_no,
            "match": match_confidence,
            "user_text": user_text[:100],
        },
        result_status="ok",
    )


def _is_hardware_inbound_intent(text: str) -> bool:
    """五金 Excel 入库意图（确定性直答，不进 Runner）。

    命中口径：文本含「五金」且含 入库/模板/登记 之一。纯查库存
    （「五金库存」「五金 DN25 有多少」）不含这三个词，仍走 Runner 工具。
    """
    t = (text or "").lower().replace(" ", "")
    return "五金" in t and any(kw in t for kw in ("入库", "模板", "登记"))


async def _answer_sign_reminder_offer(
    *,
    chat_id: str,
    chat_type: str,
    open_id: str,
    text: str,
    started: float,
    session: WarehouseAgentSession,
) -> bool:
    """刚发完易制毒平衡表、机器人问过「要不要通知签字人」之后的回答（需要 / 不需要）。

    发表时工具记下过这次追问（tools/precursor），这里取走并直接执行：不经过模型——
    答「需要」就通知签字人，答「不需要」就收尾。别的回答交给模型正常处理。追问只对
    这个人紧接着的下一条消息有效（取走即作废），之后别处冒出来的「需要」不会被误当
    成回答。返回 True 表示这条消息已经处理完。
    """
    from app.modules.warehouse.agent.tools import precursor as precursor_tools

    month = precursor_tools.take_sign_reminder_offer(chat_id, open_id)
    if month is None:
        return False
    answer = precursor_tools.parse_sign_reminder_answer(text)
    if answer is None:
        return False
    status = "ok"
    if not answer:
        reply = "好的，这次不通知签字人签字。"
    else:
        result = await precursor_tools.remind_precursor_signers(
            month,
            _ctx={"chat_id": chat_id, "open_id": open_id, "session_id": str(session.id)},
        )
        reply = str(result.get("note") or result.get("error") or "")
        status = "error" if "error" in result else "ok"
    await _send_card_to(
        chat_id=chat_id, chat_type=chat_type, open_id=open_id, card=render_text_card(reply)
    )
    # 这一轮也进会话历史：模型之后知道提醒发过没有（附带动作，失败不影响已发出的回复）
    try:
        async with _db_session() as db:
            history = dict(session.history or {})
            messages = list(history.get("messages") or [])
            messages.append({"role": "user", "content": text})
            messages.append({"role": "assistant", "content": reply})
            history["messages"] = messages[-int(runtime_store.get_value("history_max_messages")) :]
            await agent_repository.update_session_history(db, session.id, history)
    except Exception:  # noqa: BLE001
        logger.exception("签字提醒回答写入会话历史失败: chat_id=%s", chat_id)
    await _record_gateway_audit(
        started=started,
        tool_name="precursor_sign_reminder_answer",
        args_summary={"chat_type": chat_type, "month": month, "answer": bool(answer)},
        result_status=status,
        session_id=session.id,
    )
    return True


async def _handle_text_message(
    *, chat_id: str, chat_type: str, open_id: str, text: str, started: float
) -> None:
    """文本消息主链路：五金意图直答 → 会话定位 → Runner → 结果卡片 → 历史+审计。"""
    # 五金入库/模板意图直答（2026-11-19 改版：ERP 导出直传指引，无模板文件）
    # 不进 Runner（对话模型无文件收发能力；入库 Excel 链是确定性流程，直答更稳）
    if _is_hardware_inbound_intent(text):
        from app.modules.warehouse.hardware.gateway_excel import send_inbound_guide

        await _arm_hardware_inbound(chat_id)
        ok = await send_inbound_guide(chat_id)
        await _record_gateway_audit(
            started=started,
            tool_name="gateway",
            args_summary={"chat_type": chat_type, "intent": "hardware_excel_inbound",
                          "guide_sent": ok},
            result_status="ok",
        )
        return

    session_id: uuid.UUID | None = None
    located: WarehouseAgentSession | None = None
    try:
        # 会话定位（upsert）
        async with _db_session() as db:
            located = await agent_repository.get_or_create_session(
                db, chat_id=chat_id, user_open_id=open_id
            )
            session_id = located.id
        runner_session = located
        if runner_session is None:  # 理论不可达（get_or_create_session 必返回或抛异常）
            raise RuntimeError("仓库网关会话定位失败")
        # 刚发完平衡表、问过「要不要通知签字人」：这一句「需要 / 不需要」直接执行，不进模型
        if await _answer_sign_reminder_offer(
            chat_id=chat_id, chat_type=chat_type, open_id=open_id, text=text,
            started=started, session=located,
        ):
            return
        # 收到确认由 OK 表情承担（add_reaction）；不再发「正在处理」占位卡片
        # （用户反馈：与表情功能重复，2026-09-08）
        try:
            with warehouse_audit_scope(
                "agent_chat",
                trace_id=str(uuid.uuid4()),
                resource="chat",
                session_id=str(session_id) if session_id else None,
                chat_id=chat_id,
                user_open_id=open_id,
                channel="feishu",
            ):
                reply = await get_runner().run(
                    runner_session, text, scene_hint=_scene_hint(text)
                )
        except ScenarioDisabledError:
            logger.warning("仓库助手场景已熔断，回兜底卡片: chat_id=%s", chat_id)
            try:
                await _send_card_to(
                    chat_id=chat_id, chat_type=chat_type, open_id=open_id,
                    card=_build_disabled_card("仓库助手"),
                )
            except Exception:
                logger.exception("仓库网关熔断卡片发送失败")
            await _record_gateway_audit(
                started=started,
                tool_name="gateway",
                args_summary={"chat_type": chat_type, "text": text[:100]},
                result_status="denied",
                session_id=session_id,
                error_code="scenario_disabled",
            )
            return
    except Exception as exc:
        # 堆栈只留在容器日志里（采集只上报 msg）：错误类型和原因要写进 msg，
        # 否则线上只能看到一句「处理失败」，查不出是模型密钥被拒还是别的问题
        logger.exception(
            "仓库网关文本处理失败: message=%r error=%s: %s",
            text[:50], type(exc).__name__, str(exc)[:300],
        )
        try:
            await _send_card_to(
                chat_id=chat_id, chat_type=chat_type, open_id=open_id,
                card=_build_error_card(),
            )
        except Exception:
            logger.exception("仓库网关降级卡片发送失败")
        await _record_gateway_audit(
            started=started,
            tool_name="gateway",
            args_summary={"chat_type": chat_type, "text": text[:100]},
            result_status="error",
            session_id=session_id,
            error_code=type(exc).__name__[:30],
        )
        return

    # 结果卡片（Reply.data 命中查询工具 → 专用卡片；登记类工具 → 简短引导
    # 卡片替代 LLM 复述（用户反馈：字段核对以登记卡片为准，不重复展示）；
    # 否则兜底文本卡片，ticket 04）
    data = reply.data if isinstance(reply.data, dict) else {}
    tool_name = str(data.get("tool") or "")
    result_raw = data.get("result")
    result = result_raw if isinstance(result_raw, dict) else {}
    draft_no = str(result.get("draft_no") or "")
    if (
        tool_name.startswith("create_")
        and tool_name.endswith("_draft")
        and draft_no
    ):
        # 草稿真正创建才替换为简短引导卡；missing/追问场景保留 LLM 文本
        card = build_card(
            title="📝 等待你确认",
            template="blue",
            elements=[
                {
                    "tag": "markdown",
                    "content": (
                        f"**草稿 {draft_no or '已创建'}** 已生成，确认卡片在上方消息中。\n"
                        "请核对字段后点「确认登记」；要修改直接回复消息（如「数量改成 30」）。"
                    ),
                }
            ],
        )
    else:
        card = render_reply_card(reply)
    await _send_card_to(
        chat_id=chat_id, chat_type=chat_type, open_id=open_id,
        card=card,
    )
    # 会话历史追加 + 审计（ok）
    duration_ms = _elapsed_ms(started)
    async with _db_session() as db:
        history = dict(located.history or {}) if located is not None else {}
        messages = list(history.get("messages") or [])
        messages.append({"role": "user", "content": text})
        messages.append({"role": "assistant", "content": reply.text})
        history["messages"] = messages[-int(runtime_store.get_value("history_max_messages")) :]
        if session_id is not None:
            await agent_repository.update_session_history(db, session_id, history)
        await agent_repository.insert_agent_audit(
            db,
            tool_name="gateway",
            args_summary={"chat_type": chat_type, "text": text[:100]},
            result_status="ok",
            duration_ms=duration_ms,
            session_id=session_id,
        )


# ── card.action.trigger 处理器 ──


def _message_id_of(event: dict[str, Any]) -> str:
    """回调事件中的原卡 message_id（2.0 事件在 context；v1 平铺在顶层）。"""
    context = event.get("context") or {}
    return str(context.get("open_message_id") or event.get("open_message_id") or "")


def _result_card(ok: bool, message: str) -> dict[str, Any]:
    """确认操作结果卡（PATCH 原卡用；2.0 完整结构，按钮区移除）。"""
    return build_card(
        title="✅ 已处理" if ok else "⚠️ 未处理",
        template="green" if ok else "red",
        elements=[{"tag": "markdown", "content": message}],
    )


async def _patch_action_result(message_id: str, ok: bool, message: str) -> None:
    """PATCH 原确认卡为操作结果（按钮移除）；失败只记日志不阻断。"""
    from app.modules.warehouse.feishu import notification

    await notification.update_card(message_id, _result_card(ok, message))


async def _ack_with_patch(
    message_id: str, ok: bool, message: str
) -> dict[str, Any] | None:
    """确认结果落卡：PATCH 原卡（实测可靠）+ 返回纯 ACK。

    WS 回调响应里带卡片更新实测不生效（lark_oapi SDK 对 CARD 帧不处理，
    2026-09-14 点击实测再次确认），故统一改走 PATCH——与 submit 场景
    既有模式一致。无 message_id（极老事件形态）时退回响应信封兜底。
    """
    if message_id:
        asyncio.create_task(_patch_action_result(message_id, ok, message))
        return None  # 纯 ACK（event_client 回 {"code": 200}，卡片更新走 PATCH）
    return _callback_update(ok, message)


def _callback_update(ok: bool, message: str) -> dict[str, Any]:
    """回调响应的卡片更新信封（仅无 message_id 时的兜底路径）。

    2.0 协议要求 ``{"card": {"type": "raw", "data": 完整2.0卡片}}``
    （错误码 200830：禁止更新为 1.0 结构/片段）；原卡标题取不到，重建。
    """
    card = _result_card(ok, message)
    return {"card": {"type": "raw", "data": card}}


# ── 业务确认门（V3.0 分期A）：scene=biz_confirm ──


async def _patch_confirm_request_card(
    request: Any, state: str
) -> None:
    """PATCH 原确认卡状态（回写中/已确认/失败）；失败不阻断主流程。"""
    from app.modules.warehouse import confirm_request

    try:
        await confirm_request.patch_request_card(request, state=state)
    except Exception:  # noqa: BLE001
        logger.warning("业务确认卡状态更新失败: state=%s", state)


async def _send_biz_confirm_receipt(request: Any, result: dict[str, Any]) -> None:
    """回写结果回执卡（成功/失败）→ 确认卡目标。"""
    ok = not result.get("failed")
    lines = [
        f"**确认单**：{request.request_no}",
        f"**回写**：成功 {result.get('ok', 0)} 条"
        + (f" / 失败 {len(result.get('failed') or [])} 条" if not ok else ""),
    ]
    failed = result.get("failed") or []
    if failed:
        lines.append("**失败明细**：" + "；".join(
            f"{f.get('record_id', '?')[:12]}… {f.get('error', '')[:60]}" for f in failed[:3]
        ))
    card = build_card(
        title="✅ 确认回执" if ok else "⚠️ 确认回写失败",
        template="green" if ok else "red",
        elements=[{"tag": "markdown", "content": "\n".join(lines)}],
    )
    try:
        await notification.send_card_to_target(request.target, card)
    except Exception:  # noqa: BLE001 — 回执失败不阻断状态机
        logger.exception("业务确认回执发送异常: request_no=%s", request.request_no)


async def _run_biz_confirm_writeback(request_id: uuid.UUID) -> None:
    """后台执行业务确认回写（独立会话；幂等校验 confirmed，模式同 submit）。"""
    from app.modules.warehouse import confirm_request

    try:
        async with _db_session() as db:
            request = await confirm_request.get_request(db, request_id)
            if request is None or request.status != "confirmed":
                return  # 幂等：已被处理/作废
            result = await confirm_request.execute_writeback(db, request)
        await _patch_confirm_request_card(request, "done" if not result["failed"] else "failed")
        await _send_biz_confirm_receipt(request, result)
    except Exception:  # noqa: BLE001 — 后台任务顶层兜底
        logger.exception("业务确认回写后台任务异常: request_id=%s", request_id)
        try:
            async with _db_session() as db:
                request = await confirm_request.get_request(db, request_id)
                if request is not None and request.status == "confirmed":
                    request.status = "failed"
                    await db.flush()
            if request is not None:
                await _send_biz_confirm_receipt(
                    request, {"ok": 0, "failed": [{"record_id": "-", "error": "后台任务异常"}]}
                )
        except Exception:  # noqa: BLE001
            logger.exception("业务确认失败回执发送异常: request_id=%s", request_id)


async def _handle_biz_confirm_action(
    event: dict[str, Any], value: dict[str, Any]
) -> dict[str, Any] | None:
    """业务确认门卡片回调：confirm 后台回写（Base 写入可能超 ACK 窗口），cancel 同步。"""
    from app.modules.warehouse import confirm_request

    operator = event.get("operator") or {}
    operator_open_id = str(operator.get("open_id") or "")
    message_id = _message_id_of(event)
    action = str(value.get("action") or "")

    if action == "confirm":
        try:
            async with _db_session() as db:
                outcome = await asyncio.shield(
                    confirm_request.handle_action(
                        db, value=value, operator_open_id=operator_open_id, execute=False
                    )
                )
                request = outcome.request
        except Exception:  # noqa: BLE001
            logger.exception("业务确认门处理异常")
            return await _ack_with_patch(message_id, False, "⚠️ 处理失败，请稍后重试")
        if outcome.ok and request is not None:
            asyncio.create_task(_patch_confirm_request_card(request, "processing"))
            _spawn_receipt_task(_run_biz_confirm_writeback(request.id))
            return {"code": 200}  # 纯 ACK；卡片更新走 PATCH（模式同 submit 场景）
        return await _ack_with_patch(message_id, False, f"⚠️ {outcome.message}")

    # cancel / 未知动作：同步路径（无 Base 写入）
    try:
        async with _db_session() as db:
            outcome = await asyncio.shield(
                confirm_request.handle_action(
                    db, value=value, operator_open_id=operator_open_id
                )
            )
            request = outcome.request
    except Exception:  # noqa: BLE001
        logger.exception("业务确认门取消处理异常")
        return await _ack_with_patch(message_id, False, "⚠️ 处理失败，请稍后重试")
    if outcome.ok and outcome.status == "cancelled" and request is not None:
        asyncio.create_task(_patch_confirm_request_card(request, "cancelled"))
    return await _ack_with_patch(message_id, outcome.ok, outcome.message)


@on_event("card.action.trigger")
async def handle_card_action_trigger(event: dict[str, Any]) -> dict[str, Any] | None:
    """卡片按钮回调入口：解析 value 按 scene 分发。

    确认结果经 PATCH 落到原卡（``_ack_with_patch``），本处理器返回 None
    （event_client 回纯 ACK 信封）；无 message_id 的兜底才经响应信封返回。
    非本服务的 scene 返回 None（ACK 通用信封，S2 其他场景扩展位）。
    """
    action = event.get("action") or {}
    value = action.get("value")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            logger.warning("仓库网关卡片回调 value 解析失败: %s", value[:100])
            return None
    if not isinstance(value, dict):
        value = {}

    scene = str(value.get("scene") or "")

    # 业务确认门（V3.0 分期A）：确认 → 置 confirmed + PATCH 回写中 + 后台回写；
    # 取消 → 同步置 cancelled。确认人 = 卡片目标范围内任何人（1C 加速器定位）。
    if scene == confirm_request.CONFIRM_GATE_SCENE:
        return await _handle_biz_confirm_action(event, value)

    # 票07：除通用确认场景外，已注册执行回调的场景（如 office 的 send_card）
    # 也进入确认门处理；未注册场景返回 None（ACK 通用信封，S2 识别确认等扩展位）
    if scene != confirm.CONFIRM_SCENE and not confirm.is_registered_scene(scene):
        return None

    operator = event.get("operator") or {}
    operator_open_id = str(operator.get("open_id") or "")
    message_id = _message_id_of(event)
    logger.info(
        "仓库网关卡片操作: scene=%s action=%s operator=%s message_id=%s",
        scene, value.get("action"), operator_open_id[:20], message_id[:20],
    )

    # submit 类场景（SceneConfig.submit 已注册）：确认门只置状态，ACK 更新
    # 卡片为「登记中」，submit 移后台执行，回执按发起渠道（draft.chat_id）
    # 发送——执行含 Base 写入+读回核对，可能超过 2.9s ACK 窗口
    from app.modules.warehouse.agent.pipeline.draft_flow import SCENE_CONFIG

    scene_cfg = SCENE_CONFIG.get(scene)
    submit_scene = scene_cfg is not None and scene_cfg.submit is not None
    if submit_scene and str(value.get("action") or "") == "confirm":
        try:
            async with _db_session() as db:
                outcome = await asyncio.shield(
                    confirm.handle_action(
                        db, value=value, operator_open_id=operator_open_id, execute=False
                    )
                )
                draft = outcome.draft
        except Exception:
            logger.exception("仓库网关登记确认处理异常")
            return await _ack_with_patch(message_id, False, "⚠️ 处理失败，请稍后重试")
        if outcome.ok and draft is not None:
            # PATCH 原确认卡片为「登记中」（按钮移除）——不依赖卡片回调 ACK
            # 协议（WS 回调响应更新实测不生效）；task 句柄传给后台提交，
            # 终态 PATCH 前 await 它防乱序盖卡
            proc_task = asyncio.create_task(_patch_confirm_card(draft, "processing"))
            _spawn_receipt_task(_run_submit_background(draft.id, after=proc_task))
            return {"code": 200}  # ACK 通用信封（卡片更新走 PATCH）
        return await _ack_with_patch(message_id, False, f"⚠️ {outcome.message}")

    # 非submit场景（send_card 等）：原同步路径
    try:
        async with _db_session() as db:
            # shield：event_client 2.9s ACK 超时取消外层等待时，内部处理继续跑完，
            # 避免 confirmed 状态随事务回滚到 pending 导致重复发送
            outcome = await asyncio.shield(
                confirm.handle_action(db, value=value, operator_open_id=operator_open_id)
            )
    except asyncio.CancelledError:
        logger.warning("仓库网关卡片回调 ACK 超时，后台继续执行")
        raise
    except Exception:
        logger.exception("仓库网关卡片回调处理异常")
        outcome = confirm.ConfirmOutcome(
            ok=False, status="error", message="处理失败，请稍后重试"
        )

    return await _ack_with_patch(
        message_id, outcome.ok, f"{'✅' if outcome.ok else '⚠️'} {outcome.message}"
    )
