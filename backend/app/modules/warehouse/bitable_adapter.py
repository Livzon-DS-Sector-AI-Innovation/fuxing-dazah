"""warehouse 凭证下的飞书多维表格读写封装（S0 ticket 04）。

复用 ``platform/integrations/feishu/bitable.py`` 的 ``_request`` 传输层，
传入仓储专属飞书应用凭证（WAREHOUSE_FEISHU_APP_ID/SECRET，token 缓存按
凭证隔离）——platform 文件零改动。单条 create/get/delete 与 records/search
platform 未封装，本模块经同一 ``_request`` 拼装 OpenAPI 路径。

写契约见 ``bitable_schema.py`` 模块注释（V1.0-5，实测）：
- 写入前先本地校验（``validate_write_fields``）：只读字段拒写、
  单选必须为选项集内的**纯字符串**（读取返回数组，读写不对称）；
- 错误统一包装为 :class:`WarehouseBitableError`，保留飞书业务码分类
  （91403 权限 / 1254045 字段名 / 1254062 选项值 / 1254291 并发）——
  platform 的 FeishuAPIError 仅把 code 放在 message 文本中，此处解析保留。
"""

from __future__ import annotations

import re
from typing import Any

from app.core.config import get_settings
from app.modules.warehouse.bitable_schema import (
    TABLES as _TABLES,
)
from app.modules.warehouse.bitable_schema import (
    FieldMeta,
    TableMeta,
    WarehouseBitableError,
    apply_runtime_fields,
    validate_write_fields,
)
from app.platform.integrations.feishu.bitable import (
    BITABLE_BASE,
    BitableAPIError,
    _request,
    list_fields,
)

# 飞书业务码（写入失败分类，V1.0-5 契约表）
CODE_NO_PERMISSION = 91403  # 应用无该 Base 权限
CODE_FIELD_NOT_FOUND = 1254045  # 字段名不存在（含误用 field_id）
CODE_INVALID_OPTION = 1254062  # 单选选项值非法 / 数组写单选
CODE_CONCURRENT_CONFLICT = 1254291  # 同表并发写冲突

_CODE_RE = re.compile(r"code=(-?\d+)")


def _parse_code(exc: BaseException) -> int | None:
    """从 platform 异常 message（`... code=<n> msg=...`）解析业务码。

    网络层异常的 message 无 code 段，返回 None。
    """
    match = _CODE_RE.search(str(exc))
    return int(match.group(1)) if match else None


class WarehouseBitableAdapter:
    """仓储 Agent 专用 Base 读写适配器（10 张核心表，测试版坐标）。

    凭证默认读 Settings 的 WAREHOUSE_FEISHU_APP_ID/SECRET 与
    WAREHOUSE_FEISHU_BITABLE_*_APP_TOKEN；构造参数 ``app_id``/``app_secret``/
    ``base_tokens``（{base_key: app_token}）可注入覆盖，便于测试。
    """

    def __init__(
        self,
        *,
        app_id: str | None = None,
        app_secret: str | None = None,
        base_tokens: dict[str, str] | None = None,
    ) -> None:
        settings = get_settings()
        self._app_id = app_id or settings.WAREHOUSE_FEISHU_APP_ID
        self._app_secret = app_secret or settings.WAREHOUSE_FEISHU_APP_SECRET
        self._base_tokens = dict(base_tokens) if base_tokens else {}
        if not self._app_id or not self._app_secret:
            raise WarehouseBitableError(
                "缺少仓储飞书应用凭证（WAREHOUSE_FEISHU_APP_ID/SECRET），"
                "请在 env 配置或构造参数注入",
                code="missing_credentials",
            )

    # ── 内部工具 ──

    # ── 内部工具 ──

    def table_ready(self, table_key: str) -> bool:
        """该表是否具备读取条件（凭证 + Base token + 未被停用）。

        供**定时任务**做前置判定：缺配置时应静默跳过而不是每轮抛异常刷
        traceback（实测 on-prem 无 Base token 的环境里 qc_scan /
        analysis_report / direct_cache_warmup 每 5~60 分钟各报一次错）。
        """
        try:
            self._base_token(table_key)
        except WarehouseBitableError:
            return False
        return True

    def _table(self, table_key: str) -> TableMeta:
        meta = _TABLES.get(table_key)
        if meta is None:
            raise WarehouseBitableError(
                f"未知的表坐标: {table_key!r}（可选: {sorted(_TABLES)}）",
                code="unknown_table",
            )
        return meta

    def _base_token(self, table_key: str) -> str:
        meta = self._table(table_key)
        # 连接配置链：DB 活行覆盖 → 注入参数/env（Settings）→ 缺失报错
        from app.modules.warehouse.bitable_config.store import bitable_store

        resolved = bitable_store.resolve(table_key)
        if not resolved.enabled:
            raise WarehouseBitableError(
                f"表 {table_key!r} 已在连接配置中停用",
                code="table_disabled",
            )
        token = resolved.base_token or self._base_tokens.get(meta.base_key, "")
        if not token:
            raise WarehouseBitableError(
                f"缺少 {meta.base_key} Base 的 app_token"
                f"（连接配置与 Settings.{meta.base_token_setting} 均为空）",
                code="missing_credentials",
            )
        return token

    def _table_id(self, table_key: str) -> str:
        """表 ID：DB 活行覆盖 → 代码快照（bitable_schema.TABLES）。"""
        self._table(table_key)  # 未知表校验
        from app.modules.warehouse.bitable_config.store import bitable_store

        return bitable_store.resolve(table_key).table_id

    def _wrap(self, exc: BitableAPIError) -> WarehouseBitableError:
        return WarehouseBitableError(str(exc), code=_parse_code(exc))

    async def _call(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        """统一经 platform `_request` 发请求并包装错误（保留 code 分类）。"""
        try:
            return await _request(
                method,
                url,
                app_id=self._app_id,
                app_secret=self._app_secret,
                **kwargs,
            )
        except BitableAPIError as exc:
            raise self._wrap(exc) from exc

    # ── 读 ──

    async def query_records(
        self,
        table_key: str,
        filter_json: dict[str, Any] | None = None,
        field_names: list[str] | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """查询记录，返回 [{"record_id": str, "fields": {字段名: 值}}]。

        走 POST ``records/search``（支持结构化 filter_json，如
        ``{"conjunction": "and", "conditions": [{"field_name": "客户",
        "operator": "contains", "value": ["X"]}]}``，value 须为数组）；
        field_names 为返回字段名白名单；limit 即 page_size（≤500）。
        该接口必须携带 JSON body（无过滤条件时传空对象，实测缺 body 返
        9499 Invalid request parameters）。
        """
        self._table(table_key)  # 未知表快速失败
        body: dict[str, Any] = {}
        if field_names:
            body["field_names"] = list(field_names)
        if filter_json:
            body["filter"] = filter_json
        data = await self._call(
            "POST",
            f"{BITABLE_BASE}/apps/{self._base_token(table_key)}"
            f"/tables/{self._table_id(table_key)}/records/search",
            json_body=body,
            params={"page_size": max(1, min(int(limit), 500))},
        )
        items = data.get("items") or []  # 无匹配时飞书返回 items: null
        return [
            {
                "record_id": str(item.get("record_id", "")),
                "fields": dict(item.get("fields") or {}),
            }
            for item in items
        ]

    async def search_records_page(
        self,
        table_key: str,
        filter_json: dict[str, Any] | None = None,
        field_names: list[str] | None = None,
        limit: int = 20,
        page_token: str | None = None,
        sort: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """``query_records`` 的分页版（S1 ticket 03 查询工具用）。

        走同一 records/search 接口，但保留响应的 total 与 page_token：
        返回 {"records": [...], "total": int | None, "page_token": str | None}。
        total 为服务端 filter 命中的总条数（无 filter 时即全表条数）；
        page_token 非空表示还有后续页。

        实测限制（V1.0 测试版 Base）：datetime 字段的比较过滤（is/isGreater/
        isLess 等）一律 1254018 InvalidFilter（select 过滤正常），日期范围
        过滤需调用方拉取后本地做——本适配器支持 ``sort``（如
        ``[{"field_name": "入库日期", "desc": True}]``）配合分页拉最近数据。
        """
        self._table(table_key)  # 未知表快速失败
        body: dict[str, Any] = {}
        if field_names:
            body["field_names"] = list(field_names)
        if filter_json:
            body["filter"] = filter_json
        if sort:
            body["sort"] = list(sort)
        params: dict[str, Any] = {"page_size": max(1, min(int(limit), 500))}
        if page_token:
            params["page_token"] = page_token
        data = await self._call(
            "POST",
            f"{BITABLE_BASE}/apps/{self._base_token(table_key)}"
            f"/tables/{self._table_id(table_key)}/records/search",
            json_body=body,
            params=params,
        )
        items = data.get("items") or []
        return {
            "records": [
                {
                    "record_id": str(item.get("record_id", "")),
                    "fields": dict(item.get("fields") or {}),
                }
                for item in items
            ],
            "total": data.get("total") if isinstance(data.get("total"), int) else None,
            "page_token": str(data.get("page_token")) if data.get("page_token") else None,
        }

    async def get_record(self, table_key: str, record_id: str) -> dict[str, Any]:
        """按 record_id 取单条记录，返回 {"record_id": str, "fields": {...}}。

        记录不存在抛 WarehouseBitableError（飞书业务码 1254040）。
        """
        self._table(table_key)
        data = await self._call(
            "GET",
            f"{BITABLE_BASE}/apps/{self._base_token(table_key)}"
            f"/tables/{self._table_id(table_key)}/records/{record_id}",
        )
        record = data.get("record") or {}
        return {
            "record_id": str(record.get("record_id", record_id)),
            "fields": dict(record.get("fields") or {}),
        }

    # ── 写（先本地契约校验，再发请求） ──

    async def create_record(
        self, table_key: str, fields: dict[str, Any]
    ) -> dict[str, Any]:
        """新建记录：先 ``validate_write_fields``（本地快速失败），再写入。

        单选字段传纯字符串（读写不对称，禁止数组）；字段键用字段名。
        返回 {"record_id": str, "fields": {回读字段: 值}}。
        """
        self._table(table_key)  # 未知表快速失败
        validate_write_fields(table_key, fields)
        data = await self._call(
            "POST",
            f"{BITABLE_BASE}/apps/{self._base_token(table_key)}"
            f"/tables/{self._table_id(table_key)}/records",
            json_body={"fields": fields},
        )
        record = data.get("record") or {}
        return {
            "record_id": str(record.get("record_id", "")),
            "fields": dict(record.get("fields") or {}),
        }

    async def delete_record(self, table_key: str, record_id: str) -> None:
        """删除单条记录（测试数据清理用）。"""
        self._table(table_key)  # 未知表快速失败
        await self._call(
            "DELETE",
            f"{BITABLE_BASE}/apps/{self._base_token(table_key)}"
            f"/tables/{self._table_id(table_key)}/records/{record_id}",
        )

    async def update_record(
        self, table_key: str, record_id: str, fields: dict[str, Any]
    ) -> dict[str, Any]:
        """更新单条记录：先 ``validate_write_fields``（本地快速失败），再 PUT。

        契约同 create_record（单选传纯字符串、字段键用字段名）；
        返回 {"record_id": str, "fields": {回读字段: 值}}。
        """
        self._table(table_key)  # 未知表快速失败
        validate_write_fields(table_key, fields)
        data = await self._call(
            "PUT",
            f"{BITABLE_BASE}/apps/{self._base_token(table_key)}"
            f"/tables/{self._table_id(table_key)}/records/{record_id}",
            json_body={"fields": fields},
        )
        record = data.get("record") or {}
        return {
            "record_id": str(record.get("record_id", record_id)),
            "fields": dict(record.get("fields") or {}),
        }

    # ── 字段定义刷新（选项集缓存） ──

    async def refresh_table_fields(self, table_key: str) -> dict[str, Any]:
        """拉最新字段定义并刷新进程内选项集缓存（TTL 300s）。

        写前校验优先读该缓存，用于消化 Base 侧字段/选项变更，
        避免静态快照滞后。返回 {"table_key", "table_id", "field_count",
        "fields": {字段名: {"type": 类型码, "options": [选项]}}}。
        """
        self._table(table_key)  # 未知表快速失败
        raw = await list_fields(
            self._base_token(table_key),
            self._table_id(table_key),
            app_id=self._app_id,
            app_secret=self._app_secret,
        )
        parsed: dict[str, FieldMeta] = apply_runtime_fields(table_key, raw)
        return {
            "table_key": table_key,
            "table_id": self._table_id(table_key),
            "field_count": len(parsed),
            "fields": {
                name: {"type": fm.type, "options": list(fm.options)}
                for name, fm in parsed.items()
            },
        }


def bitable_table_ready(table_key: str) -> bool:
    """该表当前是否可读（凭证齐全 + Base token 有值 + 未被停用）。

    不抛异常：任何缺失都返回 False。定时任务用它在开跑前做前置判定，
    避免在未配置 Base 的环境里每轮刷一条 traceback。

    用法::

        if not bitable_table_ready("material_receipt"):
            logger.info("xxx 跳过：未配置 Base 坐标")
            return
    """
    try:
        adapter = WarehouseBitableAdapter()
    except WarehouseBitableError:
        return False
    return adapter.table_ready(table_key)
