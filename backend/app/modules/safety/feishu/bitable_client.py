"""多维表格（Bitable）客户端子集：只覆盖中转表用得到的接口。

建 Base／列数据表／建表（只带主字段）／列字段／加字段／批量新建记录／单条与条件查询。
请求形状照 M0 实测：search 的 page_size 与 page_token 在查询参数（不在请求体）；
查询带 user_id_type=user_id 才返回租户级 user_id。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import status

from app.core.config import get_settings
from app.core.exceptions import AppException
from app.modules.safety.feishu.client import (
    FeishuClient,
    FeishuError,
    get_feishu_client,
)

BITABLE = "/bitable/v1"
#: 列表类接口单页上限
LIST_PAGE_SIZE = 100
#: 查询记录单页上限
SEARCH_PAGE_SIZE_MAX = 500


@dataclass(frozen=True, slots=True)
class Person:
    """人员字段里的一个人（查询带 user_id_type=user_id 时 id 是租户级 user_id）。"""

    id: str
    name: str


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """一个要建的字段：签字字段是 type 17 ＋ ui_type Signature，系统字段 1002/1004。"""

    field_name: str
    type: int
    ui_type: str | None = None
    field_property: dict[str, Any] | None = None

    def payload(self) -> dict[str, Any]:
        body: dict[str, Any] = {"field_name": self.field_name, "type": self.type}
        if self.ui_type:
            body["ui_type"] = self.ui_type
        if self.field_property is not None:
            body["property"] = self.field_property
        return body


def read_text(value: Any) -> str | None:
    """文本字段：search 返回富文本数组 [{"text":..,"type":..}]，单条 GET 返回纯字符串。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value or None
    if isinstance(value, list):
        text = "".join(
            str(part.get("text", "")) for part in value if isinstance(part, dict)
        )
        return text or None
    return str(value)


def read_users(value: Any) -> list[Person]:
    """人员/修改人字段：search 返回数组，单条 GET 返回单个对象；统一成列表。"""
    if value is None:
        return []
    entries = [value] if isinstance(value, dict) else value
    return [
        Person(id=str(entry.get("id", "")), name=str(entry.get("name", "")))
        for entry in entries
        if isinstance(entry, dict)
    ]


def _unwrap(data: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = data.get("data") or {}
    return body


class BitableClient:
    def __init__(self, feishu: FeishuClient) -> None:
        self._feishu = feishu

    # ── Base 与数据表 ──

    async def create_base(self, name: str) -> str:
        """新建一个多维表格文件（应用自己就是所有者），返回 app_token。"""
        data = _unwrap(
            await self._feishu.request(
                "POST", f"{BITABLE}/apps", action="新建多维表格", json_body={"name": name}
            )
        )
        app_token = (data.get("app") or {}).get("app_token")
        if not app_token:
            raise FeishuError("新建多维表格", None, "响应里没有 app_token")
        return str(app_token)

    async def list_tables(
        self, app_token: str, *, page_size: int = LIST_PAGE_SIZE
    ) -> list[dict[str, Any]]:
        """列出 Base 下全部数据表（自动翻页），每项含 table_id、name。"""
        return await self._all_pages(
            f"{BITABLE}/apps/{app_token}/tables", action="列数据表", page_size=page_size
        )

    async def create_table(self, app_token: str, name: str, *, primary_field: str) -> str:
        """建一张只带主字段的表（其余字段逐个 create_field），返回 table_id。"""
        data = _unwrap(
            await self._feishu.request(
                "POST",
                f"{BITABLE}/apps/{app_token}/tables",
                action="新建数据表",
                json_body={
                    "table": {
                        "name": name,
                        "default_view_name": "表格",
                        "fields": [{"field_name": primary_field, "type": 1}],
                    }
                },
            )
        )
        table_id = data.get("table_id")
        if not table_id:
            raise FeishuError("新建数据表", None, "响应里没有 table_id")
        return str(table_id)

    # ── 字段 ──

    async def list_fields(
        self, app_token: str, table_id: str, *, page_size: int = LIST_PAGE_SIZE
    ) -> list[dict[str, Any]]:
        """列出表的全部字段（自动翻页），每项含 field_id、field_name、type、ui_type。"""
        return await self._all_pages(
            f"{BITABLE}/apps/{app_token}/tables/{table_id}/fields",
            action="列字段",
            page_size=page_size,
        )

    async def create_field(
        self, app_token: str, table_id: str, spec: FieldSpec
    ) -> dict[str, Any]:
        """加一个字段，返回接口给出的字段定义（含 field_id）。"""
        data = _unwrap(
            await self._feishu.request(
                "POST",
                f"{BITABLE}/apps/{app_token}/tables/{table_id}/fields",
                action=f"加字段 {spec.field_name}",
                json_body=spec.payload(),
            )
        )
        return data.get("field") or {}

    # ── 记录 ──

    async def batch_create_records(
        self, app_token: str, table_id: str, records: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """批量新建记录（每项是 fields 字典），返回带 record_id 的记录列表。"""
        data = _unwrap(
            await self._feishu.request(
                "POST",
                f"{BITABLE}/apps/{app_token}/tables/{table_id}/records/batch_create",
                action="批量新建记录",
                json_body={"records": [{"fields": fields} for fields in records]},
            )
        )
        return list(data.get("records") or [])

    async def get_record(
        self, app_token: str, table_id: str, record_id: str
    ) -> dict[str, Any]:
        """按 record_id 取单条记录：{"record_id", "fields"}（人员字段是单个对象）。"""
        data = _unwrap(
            await self._feishu.request(
                "GET",
                f"{BITABLE}/apps/{app_token}/tables/{table_id}/records/{record_id}",
                action="取单条记录",
                params={"user_id_type": "user_id"},
            )
        )
        return data.get("record") or {}

    async def search_records(
        self,
        app_token: str,
        table_id: str,
        *,
        filter_info: dict[str, Any] | None = None,
        page_size: int = LIST_PAGE_SIZE,
        page_token: str | None = None,
    ) -> dict[str, Any]:
        """按条件查一页记录：{"items", "has_more", "page_token", "total"}。

        filter_info 形如 {"conjunction": "and", "conditions": [{"field_name", "operator", "value"}]}；
        空值类条件（isEmpty/isNotEmpty）的 value 要写成 []。
        """
        if page_size > SEARCH_PAGE_SIZE_MAX:
            raise ValueError(f"page_size 不能超过 {SEARCH_PAGE_SIZE_MAX}")
        params: dict[str, Any] = {"page_size": page_size, "user_id_type": "user_id"}
        if page_token:
            params["page_token"] = page_token
        json_body: dict[str, Any] = {}
        if filter_info is not None:
            json_body["filter"] = filter_info
        data = _unwrap(
            await self._feishu.request(
                "POST",
                f"{BITABLE}/apps/{app_token}/tables/{table_id}/records/search",
                action="查询记录",
                params=params,
                json_body=json_body,
            )
        )
        return {
            "items": list(data.get("items") or []),
            "has_more": bool(data.get("has_more")),
            "page_token": data.get("page_token"),
            "total": data.get("total"),
        }

    # ── 内部 ──

    async def _all_pages(self, path: str, *, action: str, page_size: int) -> list[dict[str, Any]]:
        """把分页列表接口翻完，汇总 items。"""
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            params: dict[str, Any] = {"page_size": page_size}
            if page_token:
                params["page_token"] = page_token
            data = _unwrap(
                await self._feishu.request("GET", path, action=action, params=params)
            )
            items.extend(data.get("items") or [])
            next_token = data.get("page_token")
            if not data.get("has_more") or not next_token:
                return items
            page_token = str(next_token)


def open_bitable() -> BitableClient:
    """按 Settings 里的安全模块凭证取共享客户端；凭证缺失抛 400，不外呼。"""
    settings = get_settings()
    app_id = settings.SAFETY_FEISHU_APP_ID
    app_secret = settings.SAFETY_FEISHU_APP_SECRET
    if not app_id or not app_secret:
        raise AppException(
            status.HTTP_400_BAD_REQUEST,
            "未配置安全模块飞书应用凭证：请设置环境变量 SAFETY_FEISHU_APP_ID 与 SAFETY_FEISHU_APP_SECRET",
        )
    client = get_feishu_client(app_id=app_id, app_secret=app_secret)
    return BitableClient(client)
