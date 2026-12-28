"""五金库送货单 OCR 识别器（M2 主通道，设计 §四 4.1/§六）。

复用原辅料 receipt_recognition 管线骨架（recognizer.py 公有件）：
``build_vision_message``/``parse_receipt_payload`` + 缩略图/方向提示词；场景
开关/模型选路/审计经 scenario=hardware_receipt_recognition 全继承
（audited_client 熔断/审计/备用降级照旧），resource 用
hardware_receipt_parse / hardware_rotate_detect 区分。

与原辅料管线的差别：五金读图走**关思考**客户端（见 ``_vision_client``）——
读打印体送货单是纯感知任务，模型开思考时 reasoning token 实测 3k~8k+，
一张 31 行的送货单要等上分钟。

输出 ``HardwareRecognizedReceipt``：供应商/送货单号/到货日期/多行
品名+规格+数量（打印体，识别准确率高）。识别结果只产草稿，人确认入账。
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, Field

from app.modules.warehouse.agent.llm_client import WarehouseLLMClient, WarehouseLLMError
from app.modules.warehouse.agent.pipeline.recognizer import (
    ROTATION_PROMPT,
    _make_thumbnail,
    build_vision_message,
    parse_receipt_payload,
)
from app.modules.warehouse.ai_audit.context import set_audit_resource

logger = logging.getLogger(__name__)

HARDWARE_SCENARIO = "hardware_receipt_recognition"

# 必提字段（全部为空才触发重试/报错——打印体单据至少有品名与数量）
HARDWARE_REQUIRED_FIELDS = ("rows",)

HARDWARE_RECEIPT_PROMPT = """你是一名五金仓库的仓管助理。图片是一张打印体五金送货单（供应商随货单据）。
请提取以下信息，严格输出 JSON（不要输出任何其他文字、不要 markdown 代码块包裹）：

{
  "supplier": "供应商名称（抬头/公章/落款处的公司名，识别不到为 null）",
  "delivery_note_no": "送货单号（单据编号，识别不到为 null）",
  "arrived_date": "到货/送货日期 YYYY-MM-DD（识别不到为 null）",
  "remark": "备注（含申购部门/领用车间等线索时原样提取，识别不到为 null）",
  "rows": [
    {
      "code": "物料编码（单上有编码才填，没有为 null）",
      "name": "品名（物资名称，必填）",
      "spec": "规格型号（如 DN25、φ108*4、304，识别不到为 null）",
      "quantity": 数量（数字，必填）,
      "unit": "单位（个/台/米/片/套/副，识别不到为 null）"
    }
  ]
}

要求：
- rows 逐行对应单据上的物料行，宁多勿漏，不改写品名（保留原文）；
- 数量必须是纯数字（去千分位）；
- 全部字段无法识别时填 null，rows 至少返回 []。"""

_HARDWARE_JSON_RETRY_PROMPT = (
    "上次输出不合规：{reason}。请重新严格按 JSON schema 输出，"
    "不要任何解释文字或代码块标记。"
)

# ── 五金读图专用客户端：关闭模型思考 ──
#
# 读送货单是纯感知任务，不需要模型推理。开思考时 reasoning token 实测 3k~8k+
# （一张 31 行的送货单要等上分钟）；QA 模块用同一模型读图关掉思考后实测 2~4 秒
# （qa/service/coa/ai_parse.chat_vision）。只给五金识别的两个调用加
# thinking=disabled：审计/熔断/备用降级仍走 WarehouseAuditedLLMClient（经其
# inner_factory 注入口只换内层传输客户端），原辅料识别、Agent 对话不受影响。
NO_THINKING = {"thinking": {"type": "disabled"}}


class _NoThinkingLLMClient(WarehouseLLMClient):
    """内层传输客户端：请求体追加 thinking=disabled。

    网关不认该参数（400/422）时去掉重试一次，并在类上记住——审计客户端每次
    调用新建内层实例，记在实例上没用。鉴权/限流/服务端错误原样上抛，不白重试。
    """

    thinking_supported = True

    async def _post_chat(self, body: dict[str, Any]) -> dict[str, Any]:
        if not self.thinking_supported:
            return await super()._post_chat(body)
        try:
            return await super()._post_chat({**body, **NO_THINKING})
        except WarehouseLLMError as exc:
            if exc.status_code not in (400, 422):
                raise
            logger.warning("LLM 网关不接受 thinking 参数，去掉后重试: %s", exc)
            data = await super()._post_chat(body)
            _NoThinkingLLMClient.thinking_supported = False
            return data


def _no_thinking_inner_factory(profile_name: str, config: dict[str, Any]) -> Any:
    """与默认内层工厂同款配置映射，只换成关思考的传输客户端。"""
    return _NoThinkingLLMClient(
        base_url=config.get("base_url") or None,
        api_key=config.get("api_key") or None,
        model=config.get("model") or None,
        timeout=float(config.get("timeout") or 120),
    )


def _vision_client() -> Any:
    """五金读图客户端：审计/熔断/备用降级照旧，只是内层关思考。"""
    from app.modules.warehouse.ai_audit.audited_client import WarehouseAuditedLLMClient

    return WarehouseAuditedLLMClient(inner_factory=_no_thinking_inner_factory)


class RecognizedRow(BaseModel):
    """识别出的单行物料。"""

    code: str | None = None
    name: str = ""
    spec: str | None = None
    quantity: float | None = None
    unit: str | None = None


class HardwareRecognizedReceipt(BaseModel):
    """五金送货单结构化提取结果（ocr_result JSON 留痕的形状）。"""

    supplier: str | None = None
    delivery_note_no: str | None = None
    arrived_date: str | None = None
    remark: str | None = None
    rows: list[RecognizedRow] = Field(default_factory=list)
    raw: dict[str, Any] = Field(default_factory=dict)


def _to_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _to_quantity(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    try:
        return float(text)
    except ValueError:
        return None


def build_hardware_receipt(payload: dict[str, Any]) -> HardwareRecognizedReceipt:
    """LLM payload → 结构化模型（容错：行缺必填字段丢弃）。"""
    rows: list[RecognizedRow] = []
    for raw_row in payload.get("rows") or []:
        if not isinstance(raw_row, dict):
            continue
        name = _to_str(raw_row.get("name"))
        qty = _to_quantity(raw_row.get("quantity"))
        if not name or qty is None or qty <= 0:
            continue
        rows.append(
            RecognizedRow(
                code=_to_str(raw_row.get("code")),
                name=name,
                spec=_to_str(raw_row.get("spec")),
                quantity=qty,
                unit=_to_str(raw_row.get("unit")),
            )
        )
    return HardwareRecognizedReceipt(
        supplier=_to_str(payload.get("supplier")),
        delivery_note_no=_to_str(payload.get("delivery_note_no")),
        arrived_date=_to_str(payload.get("arrived_date")),
        remark=_to_str(payload.get("remark")),
        rows=rows,
        raw=payload,
    )


async def recognize_hardware_receipt(
    image_b64: str, content_type: str = "image/jpeg"
) -> HardwareRecognizedReceipt:
    """五金送货单识别（重试框架复用原辅料管线；走关思考客户端，见 _vision_client）。"""
    from app.modules.warehouse.agent.pipeline.recognizer import required_all_missing_for

    set_audit_resource("hardware_receipt_parse")
    async with _vision_client() as client:
        messages = [build_vision_message(image_b64, content_type, prompt=HARDWARE_RECEIPT_PROMPT)]
        content = await client.chat_with_tools(
            messages, tools=None, temperature=0.1, max_tokens=16384
        )
        text = _assistant_text(content)
        payload = _parse_or_none(text)

        if payload is None or required_all_missing_for(payload, HARDWARE_REQUIRED_FIELDS):
            reason = "输出不是合法 JSON" if payload is None else "物料行为空"
            logger.warning("五金送货单识别输出不合规，重试 1 次: %s", reason)
            retry_messages = [
                *messages,
                {"role": "assistant", "content": text or "（空输出）"},
                {"role": "user", "content": _HARDWARE_JSON_RETRY_PROMPT.format(reason=reason)},
            ]
            content = await client.chat_with_tools(
                retry_messages, tools=None, temperature=0.1, max_tokens=16384
            )
            payload = _parse_or_none(_assistant_text(content))
            if payload is None:
                raise WarehouseLLMError("五金送货单识别 JSON 解析失败（重试后仍失败）")
        return build_hardware_receipt(payload)


def _assistant_text(message: Any) -> str | None:
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [p.get("text", "") for p in content if isinstance(p, dict)]
        return "\n".join(p for p in parts if p) or None
    return None


def _parse_or_none(text: str | None) -> dict[str, Any] | None:
    if not text:
        return None
    try:
        return parse_receipt_payload(text)
    except ValueError:
        return None


async def rotate_image_if_needed(image_b64: str, content_type: str = "image/jpeg") -> tuple[str, str]:
    """方向预判+旋正（五金版预判走关思考客户端；旋正逻辑与原辅料一致）。"""
    set_audit_resource("hardware_rotate_detect")
    rotation = await _detect_rotation(image_b64, content_type)
    if not rotation:
        return image_b64, content_type
    import base64
    import io

    from PIL import Image

    img = Image.open(io.BytesIO(base64.b64decode(image_b64)))
    img = img.rotate(rotation, expand=True)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return base64.b64encode(buf.getvalue()).decode(), "image/jpeg"


async def _detect_rotation(image_b64: str, content_type: str = "image/jpeg") -> int:
    """识别前方向预判：返回需要顺时针旋转的角度（0/90/180/270）。

    与原辅料 detect_rotation 同款（长边 768px 缩略图 + 同一提示词，小
    max_tokens），区别只在走关思考客户端——原辅料那份是共享件，不动。
    背景：手机横持拍照且无 EXIF 方向标记时像素本身是旋转的，视觉模型对
    旋转单据会大量幻觉。预判失败/超时默认 0（不旋转），不阻断识别。
    """
    thumb_b64, thumb_type = _make_thumbnail(image_b64, content_type)
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": ROTATION_PROMPT},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{thumb_type};base64,{thumb_b64}"},
                },
            ],
        }
    ]
    try:
        async with _vision_client() as client:
            msg = await client.chat_with_tools(
                messages, tools=None, temperature=0.0, max_tokens=2000
            )
        data = parse_receipt_payload(msg.content or "")
        rotation = int(data.get("rotation") or 0)
        return rotation if rotation in (0, 90, 180, 270) else 0
    except Exception:  # noqa: BLE001 — 方向判断失败不阻断识别
        logger.warning("五金送货单方向预判失败，按 0° 处理", exc_info=True)
        return 0
