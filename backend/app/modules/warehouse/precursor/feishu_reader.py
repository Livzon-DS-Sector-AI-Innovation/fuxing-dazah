"""易制毒三表的飞书多维表读取与坐标解析。

坐标来自运行参数（系统配置 → 运行参数 → 易制毒）：
- ``precursor_bitable_base_token``：三张表所在 Base 的 app_token；
- ``precursor_inbound_table_id`` / ``precursor_outbound_table_id`` /
  ``precursor_balance_table_id``：table_id，可直接粘贴整条多维表链接
  （自动解析出 Base 与 table）。

入库表、出库表读回后归一化成流水；月度平衡表不在平台计算，原样读回该表的行，
交给 :mod:`balance_records` 整理。传输复用 ``platform/integrations/feishu/bitable.py``
的 ``list_all_records``（分页、token 缓存、重试），凭证同 ``WarehouseBitableAdapter``
（仓储专属飞书应用，未配置时回退全局应用）。本模块只读，不写飞书。
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.core.config import get_settings
from app.modules.warehouse.ops_config import runtime_registry
from app.modules.warehouse.ops_config.runtime_store import runtime_store
from app.modules.warehouse.precursor.errors import (
    PrecursorConfigError,
    PrecursorFeishuError,
)
from app.modules.warehouse.precursor.records import MovementRecord, parse_record
from app.platform.integrations.feishu.bitable import list_all_records, list_fields
from app.platform.integrations.feishu.http import FeishuAPIError

# 运行参数键（注册见 ops_config/runtime_registry.py 的「易制毒」分组）
KEY_BASE_TOKEN = "precursor_bitable_base_token"
KEY_INBOUND_TABLE = "precursor_inbound_table_id"
KEY_OUTBOUND_TABLE = "precursor_outbound_table_id"
KEY_BALANCE_TABLE = "precursor_balance_table_id"
KEY_MATERIAL_NAMES = "precursor_material_names"
KEY_NOTICE_NAMES = "precursor_inbound_notice_names"

_PAGE_SIZE = 500
_URL_APP_TOKEN = re.compile(r"/base/([A-Za-z0-9]+)")
_URL_TABLE_ID = re.compile(r"[?&]table=([A-Za-z0-9]+)")
_TABLE_ID = re.compile(r"^tbl[A-Za-z0-9]+$")
_APP_TOKEN = re.compile(r"^[A-Za-z0-9]+$")
_MATERIAL_SEPARATORS = re.compile(r"[,，、;；\n]+")

FetchAll = Callable[..., Awaitable[list[dict[str, Any]]]]
FetchFields = FetchAll


@dataclass(frozen=True)
class TableRef:
    """一张数据表的坐标。"""

    app_token: str
    table_id: str


@dataclass(frozen=True)
class BitableCoordinates:
    """入库表、出库表与月度平衡表的坐标。"""

    inbound: TableRef
    outbound: TableRef
    balance: TableRef


@dataclass(frozen=True)
class ConfigView:
    """配置状态（供页面提示；app_token 脱敏）。"""

    configured: bool
    missing: tuple[str, ...]
    base_token_masked: str | None
    inbound: TableRef | None
    outbound: TableRef | None
    balance: TableRef | None
    material_names: tuple[str, ...]


def parse_table_ref(value: str) -> tuple[str | None, str | None]:
    """解析「多维表链接或 table_id」→ ``(app_token | None, table_id | None)``。

    链接形如 ``https://xxx.feishu.cn/base/<app_token>?table=<table_id>&view=…``；
    单独的 ``tbl…`` 只能解析出 table_id，app_token 需由 Base token 参数补齐。
    """
    text = value.strip()
    if not text:
        return None, None
    if "/base/" in text or "table=" in text:
        app_token = _URL_APP_TOKEN.search(text)
        table_id = _URL_TABLE_ID.search(text)
        return (
            app_token.group(1) if app_token else None,
            table_id.group(1) if table_id else None,
        )
    if _TABLE_ID.fullmatch(text):
        return None, text
    raise PrecursorConfigError(f"无法识别的多维表坐标：{text[:40]}")


def load_material_names() -> frozenset[str]:
    """易制毒物料清单（运行参数，逗号/顿号/换行分隔；未配置用注册表默认清单）。"""
    raw = str(runtime_store.get_value(KEY_MATERIAL_NAMES) or "").strip()
    if not raw:
        raw = str(runtime_registry.get_runtime_key(KEY_MATERIAL_NAMES).default)
    return frozenset(name.strip() for name in _MATERIAL_SEPARATORS.split(raw) if name.strip())


def _param(key: str) -> str:
    return str(runtime_store.get_value(key) or "").strip()


def _mask_token(token: str) -> str:
    return f"****{token[-4:]}" if len(token) > 8 else "****"


def resolve_config() -> ConfigView:
    """读取并解析运行参数；缺项/无法识别不抛错，由 ``missing`` 与 ``configured`` 表达。"""
    missing: list[str] = []
    base_token = _param(KEY_BASE_TOKEN)
    if base_token and not _APP_TOKEN.fullmatch(base_token):
        missing.append("Base token 无法识别")
        base_token = ""
    refs: dict[str, TableRef | None] = {}
    tables = (
        ("入库表", KEY_INBOUND_TABLE),
        ("出库表", KEY_OUTBOUND_TABLE),
        ("平衡表", KEY_BALANCE_TABLE),
    )
    for label, key in tables:
        try:
            app_token, table_id = parse_table_ref(_param(key))
        except PrecursorConfigError:
            missing.append(f"{label}坐标无法识别")
            continue
        token = base_token or app_token
        if not table_id:
            missing.append(f"{label} table_id")
        elif not token:
            missing.append("Base token")
        else:
            refs[key] = TableRef(app_token=str(token), table_id=str(table_id))
    return ConfigView(
        configured=not missing,
        missing=tuple(dict.fromkeys(missing)),
        base_token_masked=_mask_token(base_token) if base_token else None,
        inbound=refs.get(KEY_INBOUND_TABLE),
        outbound=refs.get(KEY_OUTBOUND_TABLE),
        balance=refs.get(KEY_BALANCE_TABLE),
        material_names=tuple(load_material_names()),
    )


def resolve_coordinates() -> BitableCoordinates:
    """生成/导出用：坐标不全时抛 :class:`PrecursorConfigError`（422 语义）。"""
    view = resolve_config()
    if view.inbound is None or view.outbound is None or view.balance is None:
        detail = "、".join(view.missing) if view.missing else "未知"
        raise PrecursorConfigError(
            f"易制毒入库表/出库表/平衡表的多维表坐标未配置（缺：{detail}），"
            "请到「系统配置 → 运行参数 → 易制毒」填写"
        )
    return BitableCoordinates(inbound=view.inbound, outbound=view.outbound, balance=view.balance)


class PrecursorFeishuReader:
    """读取入库表、出库表全部记录并归一化。

    构造参数 ``app_id``/``app_secret``/``fetch_all``/``fetch_fields`` 为测试接缝；生产不传时
    凭证取 Settings 的 WAREHOUSE_FEISHU_APP_ID/SECRET（缺省回退全局 FEISHU_*），传输走
    platform ``list_all_records`` / ``list_fields``。
    """

    def __init__(
        self,
        *,
        app_id: str | None = None,
        app_secret: str | None = None,
        fetch_all: FetchAll | None = None,
        fetch_fields: FetchFields | None = None,
    ) -> None:
        if app_id is None and app_secret is None:
            settings = get_settings()
            if settings.WAREHOUSE_FEISHU_APP_ID and settings.WAREHOUSE_FEISHU_APP_SECRET:
                app_id = settings.WAREHOUSE_FEISHU_APP_ID
                app_secret = settings.WAREHOUSE_FEISHU_APP_SECRET
        self._app_id = app_id
        self._app_secret = app_secret
        self._fetch_all: FetchAll = fetch_all or list_all_records
        self._fetch_fields: FetchFields = fetch_fields or list_fields

    async def fetch_items(self, ref: TableRef) -> list[dict[str, Any]]:
        """分页拉取一张表的全部记录，网络/业务码失败统一转 :class:`PrecursorFeishuError`。"""
        try:
            items = await self._fetch_all(
                ref.app_token,
                ref.table_id,
                page_size=_PAGE_SIZE,
                app_id=self._app_id,
                app_secret=self._app_secret,
            )
        except FeishuAPIError as exc:
            raise PrecursorFeishuError(f"读取飞书多维表失败：{exc}"[:400]) from exc
        return [item for item in items if isinstance(item, dict)]

    async def fetch_field_meta(self, ref: TableRef) -> list[dict[str, Any]]:
        """一张表的字段定义（``field_name`` / ``type`` 等），用来分清哪些列是手工填的。"""
        try:
            return [
                item
                for item in await self._fetch_fields(
                    ref.app_token,
                    ref.table_id,
                    app_id=self._app_id,
                    app_secret=self._app_secret,
                )
                if isinstance(item, dict)
            ]
        except FeishuAPIError as exc:
            raise PrecursorFeishuError(f"读取飞书多维表字段失败：{exc}"[:400]) from exc

    async def fetch_records(
        self, coordinates: BitableCoordinates
    ) -> tuple[list[MovementRecord], list[MovementRecord]]:
        """读两张表并归一化，返回 ``(入库记录, 出库记录)``。

        两张表并发读取：出库表有一千多条记录、分页串行要十几秒，入库表与之并行可省掉一段等待。
        """
        raw_inbound, raw_outbound = await asyncio.gather(
            self.fetch_items(coordinates.inbound),
            self.fetch_items(coordinates.outbound),
        )
        inbound = [parse_record(item, "inbound") for item in raw_inbound]
        outbound = [parse_record(item, "outbound") for item in raw_outbound]
        return inbound, outbound

    async def fetch_balance_rows(self, coordinates: BitableCoordinates) -> list[dict[str, Any]]:
        """分页拉取月度平衡表的全部原始记录（各月份都在，由上层按「月份」挑）。"""
        return await self.fetch_items(coordinates.balance)
