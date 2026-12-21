"""多维表格（Bitable）客户端子集：只覆盖中转表用得到的接口。

建 Base／列数据表／建表（只带主字段）／列字段／加字段／批量新建记录／批量更新记录／
删除记录／单条与条件查询，以及高级权限（开关、角色、角色成员、协作者）。
请求形状照 M0／M2 实测：search 的 page_size 与 page_token 在查询参数（不在请求体）；
查询带 user_id_type=user_id 才返回租户级 user_id；建角色的响应是 data.role。
"""

from __future__ import annotations

import logging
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

logger = logging.getLogger(__name__)

BITABLE = "/bitable/v1"
V2_BASE = "/base/v2"  # 高级权限 2.0 的角色接口前缀
#: 列表类接口单页上限
LIST_PAGE_SIZE = 100
#: 列自定义角色的单页上限（官方文档：最大 30）
ROLE_PAGE_SIZE = 30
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
        self,
        app_token: str,
        table_id: str,
        records: list[dict[str, Any]],
        *,
        user_id_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """批量新建记录（每项是 fields 字典），返回带 record_id 的记录列表。

        写人员字段时传 user_id_type="user_id"，人员按 user_id 写（同 batch_update_records）。
        """
        params = {"user_id_type": user_id_type} if user_id_type else None
        data = _unwrap(
            await self._feishu.request(
                "POST",
                f"{BITABLE}/apps/{app_token}/tables/{table_id}/records/batch_create",
                action="批量新建记录",
                params=params,
                json_body={"records": [{"fields": fields} for fields in records]},
            )
        )
        return list(data.get("records") or [])

    async def batch_update_records(
        self,
        app_token: str,
        table_id: str,
        records: list[dict[str, Any]],
        *,
        user_id_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """批量更新已有记录（每项是 {"record_id", "fields"}），返回接口回的记录列表。

        没带的字段不动；文本字段写空字符串就清空（2026-12-07 真机验过）。
        写人员字段时传 user_id_type="user_id"，人员按 user_id 写。
        """
        params = {"user_id_type": user_id_type} if user_id_type else None
        data = _unwrap(
            await self._feishu.request(
                "POST",
                f"{BITABLE}/apps/{app_token}/tables/{table_id}/records/batch_update",
                action="批量更新记录",
                params=params,
                json_body={
                    "records": [
                        {"record_id": record["record_id"], "fields": record["fields"]}
                        for record in records
                    ]
                },
            )
        )
        return list(data.get("records") or [])

    async def delete_record(self, app_token: str, table_id: str, record_id: str) -> None:
        await self._feishu.request(
            "DELETE",
            f"{BITABLE}/apps/{app_token}/tables/{table_id}/records/{record_id}",
            action="删除记录",
        )

    # ── 高级权限（请求形状 2026-12-07 真机验过） ──

    async def get_app(self, app_token: str) -> dict[str, Any]:
        """Base 元数据：name、is_advanced 等。"""
        data = _unwrap(
            await self._feishu.request("GET", f"{BITABLE}/apps/{app_token}", action="读 Base 元数据")
        )
        return dict(data.get("app") or {})

    async def set_advanced_permissions(self, app_token: str, enabled: bool) -> None:
        """开关高级权限。开启时飞书会自动建一个默认角色「普通用户」。"""
        await self._feishu.request(
            "PUT",
            f"{BITABLE}/apps/{app_token}",
            action="开启高级权限" if enabled else "关闭高级权限",
            json_body={"is_advanced": enabled},
        )

    async def list_roles(self, app_token: str) -> list[dict[str, Any]]:
        """列出全部自定义角色（含默认角色），每项含 role_id、role_name、table_roles。"""
        return await self._all_pages(
            f"{BITABLE}/apps/{app_token}/roles",
            action="列出自定义角色",
            page_size=ROLE_PAGE_SIZE,
        )

    async def create_role(
        self, app_token: str, *, role_name: str, table_roles: list[dict[str, Any]]
    ) -> str:
        """新建自定义角色，返回 role_id（响应形如 data.role.role_id）。"""
        data = _unwrap(
            await self._feishu.request(
                "POST",
                f"{BITABLE}/apps/{app_token}/roles",
                action=f"新建自定义角色「{role_name}」",
                json_body={"role_name": role_name, "table_roles": table_roles},
            )
        )
        role_id = (data.get("role") or {}).get("role_id")
        if not role_id:
            raise FeishuError(f"新建自定义角色「{role_name}」", None, "响应里没有 role_id")
        return str(role_id)

    async def update_role(
        self, app_token: str, role_id: str, *, role_name: str, table_roles: list[dict[str, Any]]
    ) -> None:
        """改一个角色的名字与各数据表权限。"""
        await self._feishu.request(
            "PUT",
            f"{BITABLE}/apps/{app_token}/roles/{role_id}",
            action=f"更新自定义角色「{role_name}」",
            json_body={"role_name": role_name, "table_roles": table_roles},
        )

    # ── v2 角色接口（高级权限 2.0：field_perm 取值 1 可阅读/2 可添加/3 可编辑，
    #    且支持 allow_add_record／allow_delete_record／other_perm——「签字人」角色要用）──

    async def list_roles_v2(self, app_token: str) -> list[dict[str, Any]]:
        """列出角色（v2 接口，返回 field_perm、allow_add_record 等完整权限点位）。"""
        return await self._all_pages(
            f"{V2_BASE}/apps/{app_token}/roles",
            action="列出自定义角色（v2）",
            page_size=ROLE_PAGE_SIZE,
        )

    async def create_role_v2(
        self, app_token: str, *, role_name: str, table_roles: list[dict[str, Any]]
    ) -> str:
        """新建自定义角色（v2），返回 role_id（响应形如 data.role.role_id）。"""
        data = _unwrap(
            await self._feishu.request(
                "POST",
                f"{V2_BASE}/apps/{app_token}/roles",
                action=f"新建自定义角色「{role_name}」（v2）",
                json_body={"role_name": role_name, "table_roles": table_roles},
            )
        )
        role_id = (data.get("role") or {}).get("role_id")
        if not role_id:
            raise FeishuError(f"新建自定义角色「{role_name}」", None, "响应里没有 role_id")
        return str(role_id)

    async def update_role_v2(
        self, app_token: str, role_id: str, *, role_name: str, table_roles: list[dict[str, Any]]
    ) -> None:
        """改角色（v2，整表权限整体覆盖：field_perm、增删记录开关等按传入值更新）。"""
        await self._feishu.request(
            "PUT",
            f"{V2_BASE}/apps/{app_token}/roles/{role_id}",
            action=f"更新自定义角色「{role_name}」（v2）",
            json_body={"role_name": role_name, "table_roles": table_roles},
        )

    async def add_role_member(self, app_token: str, role_id: str, member_id: str) -> None:
        """把一个人加进自定义角色（按 user_id）。"""
        await self._feishu.request(
            "POST",
            f"{BITABLE}/apps/{app_token}/roles/{role_id}/members",
            action="给自定义角色加成员",
            params={"member_id_type": "user_id"},
            json_body={"member_id": member_id},
        )

    async def remove_role_member(self, app_token: str, role_id: str, member_id: str) -> None:
        """把一个人移出自定义角色（按 user_id）。"""
        await self._feishu.request(
            "DELETE",
            f"{BITABLE}/apps/{app_token}/roles/{role_id}/members/{member_id}",
            action="把成员移出自定义角色",
            params={"member_id_type": "user_id"},
        )

    async def list_role_members(
        self, app_token: str, role_id: str, *, page_size: int = LIST_PAGE_SIZE
    ) -> list[str]:
        """列出自定义角色的成员 id（自动翻页）。

        应用按 user_id 加的成员登记的是 user_id；在飞书界面上加的可能是别的标识，
        所以这里只做「在不在名单」的判断时，应以加成员时用的同一类 id 来对。
        """
        items = await self._all_pages(
            f"{BITABLE}/apps/{app_token}/roles/{role_id}/members",
            action="列出角色成员",
            page_size=page_size,
        )
        return [
            str(item["member_id"])
            for item in items
            if isinstance(item, dict) and item.get("member_id")
        ]

    async def add_view_collaborator(self, app_token: str, user_id: str) -> None:
        """把一个人加成这个 Base 的协作者（可阅读）。

        高级权限下协作者还得有角色才看得到内容；没有角色的按默认角色「普通用户」访问。
        对方已有的权限更高时飞书回 1063003（官方错误码说明），调用方按需核对协作者名单。
        """
        await self._feishu.request(
            "POST",
            f"/drive/v1/permissions/{app_token}/members",
            action="加协作者（可阅读）",
            params={"type": "bitable"},
            json_body={
                "member_type": "userid",
                "member_id": user_id,
                "perm": "view",
                "type": "user",
            },
        )

    async def list_collaborators(self, app_token: str) -> list[dict[str, Any]]:
        """列出 Base 的协作者（单页，官方不分页），每项含 member_type、member_id、perm。

        member_type 取决于当初是怎么加的：接口按 user_id 加的是 userid，在飞书界面上
        手动加的是 openid（2026-12-07 在在用 Base 上实测）。
        """
        data = _unwrap(
            await self._feishu.request(
                "GET",
                f"/drive/v1/permissions/{app_token}/members",
                action="列出协作者",
                params={"type": "bitable"},
            )
        )
        return list(data.get("items") or [])

    async def open_id_of(self, user_id: str) -> str | None:
        """一个人的 open_id（按 user_id 查通讯录）；查不到或没权限返回 None。

        核对协作者名单时用：名单里按 open_id 登记的人，只有换成 open_id 才对得上。
        """
        try:
            data = _unwrap(
                await self._feishu.request(
                    "GET",
                    f"/contact/v3/users/{user_id}",
                    action="按 user_id 查通讯录",
                    params={"user_id_type": "user_id"},
                )
            )
        except FeishuError as exc:
            logger.info("safety 按 user_id 查不到 open_id，按 user_id 核对协作者名单：%s", exc)
            return None
        return str((data.get("user") or {}).get("open_id") or "") or None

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


    # ── 签字取证（M4）──

    async def create_record(
        self,
        app_token: str,
        table_id: str,
        fields: dict[str, Any],
        *,
        user_id_type: str | None = None,
        action: str = "签字表建行",
    ) -> str:
        """单条建行，返回 record_id；写人员字段时传 user_id_type="user_id"。"""
        params = {"user_id_type": user_id_type} if user_id_type else None
        data = _unwrap(
            await self._feishu.request(
                "POST",
                f"{BITABLE}/apps/{app_token}/tables/{table_id}/records",
                action=action,
                params=params,
                json_body={"fields": fields},
            )
        )
        record_id = ((data.get("record") or {}).get("record_id")) or ""
        if not record_id:
            raise FeishuError(action, None, "响应里没有 record_id")
        return str(record_id)

    async def update_record_fields(
        self,
        app_token: str,
        table_id: str,
        record_id: str,
        fields: dict[str, Any],
        *,
        action: str = "更新记录字段",
    ) -> None:
        """只改传入的字段（清签名＝{"签字": null}；改完修改人会变成应用，签字表禁用）。"""
        await self._feishu.request(
            "PUT",
            f"{BITABLE}/apps/{app_token}/tables/{table_id}/records/{record_id}",
            action=action,
            json_body={"fields": fields},
        )

    # ── 媒体（附件）──

    async def upload_media(self, app_token: str, *, file_name: str, data: bytes) -> str:
        """上传一个附件（drive 媒体上传，multipart/form-data），返回 file_token。

        责任书建行用它把模板 PDF 传进 Base，再以附件字段值 [{"file_token": …}] 建行。
        parent_type 用 bitable_file（多维表格附件），parent_node 是 Base 的 app_token。
        """
        body = _unwrap(
            await self._feishu.request(
                "POST",
                "/drive/v1/medias/upload_all",
                action="上传附件",
                data={
                    "file_name": file_name,
                    "parent_type": "bitable_file",
                    "parent_node": app_token,
                    "size": str(len(data)),
                },
                files={"file": (file_name, data)},
            )
        )
        file_token = body.get("file_token")  # 2026-12-21 真机实测：data 顶层，不是 file.file_token
        if not file_token:
            raise FeishuError("上传附件", None, "响应里没有 file_token")
        return str(file_token)

    async def download_media(
        self, app_token: str, file_token: str, *, record_url: str | None = None
    ) -> bytes:
        """下载附件原字节。

        高级权限 Base 的附件必须按记录里返回的 url 原样下载（url 自带 extra 参数）；
        用 medias 路由自己拼 extra 会被二次编码拒掉（2026-12-09 真机实测 400）。
        没有记录 url 时退回 medias 路由（未开高级权限的 Base 够用）。
        """
        if record_url:
            return await self._feishu.download_url(record_url, action="下载签字附件")
        return await self._feishu.download(
            f"/drive/v1/medias/{file_token}/download",
            action="下载签字附件",
        )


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
