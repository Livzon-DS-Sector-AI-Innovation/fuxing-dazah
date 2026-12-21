"""内存版多维表格：站在 HTTP 边界上模拟飞书 Bitable 接口（配 httpx.MockTransport）。

只实现中转表与责任书用得到的路由，行为照 M0／M2 实测：新建 Base 自带一张「数据表」、
建表只带主字段、字段逐个加、文本字段 search 返回富文本数组而单条 GET 返回纯字符串、
人员/修改人字段 search 返回数组而单条 GET 返回单个对象、批量更新时空字符串与 null 清空字段、
开启高级权限时自动建默认角色「普通用户」（对所有数据表可编辑）、建角色的响应是 data.role、
列角色的 page_size 上限 30、列角色成员返回 member_id 列表、
加协作者时对方已有的权限更高会回 1063003、
在飞书界面上手动加的协作者在名单里按 open_id 登记（按 user_id 加的才是 userid）、
通讯录可以按 user_id 查到 open_id、
媒体上传（multipart）存下字节后可按 file_token 下载、
记录里附件字段的值写的是 [{file_token}] 而读回来带 name/size/type/url 元数据。
"""

from __future__ import annotations

import json
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import HTTP
from typing import Any

import httpx

TOKEN_PATH = "/open-apis/auth/v3/tenant_access_token/internal"
_BITABLE = "/open-apis/bitable/v1"
_V2_BASE = "/open-apis/base/v2"
#: 协作者接口（不在 bitable 下）的前缀：/open-apis/drive/v1/permissions/{app_token}/members
_DRIVE_PERMISSIONS = "/open-apis/drive/v1/permissions/"
#: 通讯录接口的前缀：/open-apis/contact/v3/users/{user_id}
_CONTACT_USERS = "/open-apis/contact/v3/users/"
#: 媒体上传接口（multipart/form-data）
_MEDIA_UPLOAD_ALL = "/open-apis/drive/v1/medias/upload_all"

#: 系统字段在接口里的界面类型（照 M0 实测返回）
_SYSTEM_UI_TYPES: dict[int, str] = {1002: "ModifiedTime", 1004: "ModifiedUser"}

#: 列自定义角色的 page_size 上限（官方文档）
ROLE_PAGE_SIZE_MAX = 30

#: 协作者权限从低到高
_PERM_RANK = {"view": 1, "edit": 2, "full_access": 3}

#: 按扩展名猜附件的 MIME 类型（官方返回值里有 type；模拟常用几类就够）
_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".pdf": "application/pdf",
}


def ok(data: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"code": 0, "msg": "ok", "data": data})


def failed(code: int, msg: str = "fake failure") -> httpx.Response:
    return httpx.Response(400, json={"code": code, "msg": msg})


def _guess_mime(file_name: str) -> str:
    lower = file_name.lower()
    return next(
        (mime for suffix, mime in _MIME_BY_SUFFIX.items() if lower.endswith(suffix)),
        "application/octet-stream",
    )


def _parse_multipart(request: httpx.Request) -> tuple[dict[str, str], str, bytes]:
    """解析 multipart/form-data 请求体：返回（表单字段, 文件名, 文件字节）。

    httpx 只负责按 multipart 编码请求，不提供解析；用标准库 email 解析器按
    HTTP 政策拆段（请求头里的 content-type 带着 boundary）。
    """
    parser = BytesParser(policy=HTTP)
    message = parser.parsebytes(
        b"Content-Type: "
        + request.headers.get("content-type", "").encode()
        + b"\r\n\r\n"
        + request.content
    )
    fields: dict[str, str] = {}
    file_name = ""
    file_data = b""
    if isinstance(message, EmailMessage):
        for part in message.iter_parts():
            payload = part.get_payload(decode=True)
            if not isinstance(payload, bytes):
                continue  # multipart 容器段没有字节载荷
            name = str(part.get_param("name", header="content-disposition") or "")
            filename = part.get_filename()
            if filename:
                file_name, file_data = str(filename), payload
            elif name:
                fields[name] = payload.decode("utf-8", "replace")
    return fields, file_name, file_data


class FakeBitable:
    """有状态的假飞书：记下每个请求与各类写操作的次数，可按路由注入失败。"""

    def __init__(self) -> None:
        #: app_token → {"name", "table_ids", "is_advanced", "roles", "role_members", "collaborators"}
        self.bases: dict[str, dict[str, Any]] = {}
        #: table_id → {"app_token", "name", "fields": list[dict], "records": dict[record_id, fields]}
        self.tables: dict[str, dict[str, Any]] = {}
        self.requests: list[httpx.Request] = []
        self.counters: dict[str, int] = {}
        self.medias = {}
        self.tokens_issued = 0
        #: 路由名 → 接下来几次调用的失败码队列（0 表示这次调用正常）
        self.failures: dict[str, list[int]] = {}
        #: 路由名 → 接下来要抛连接异常的次数
        self.transport_failures: dict[str, int] = {}
        #: user_id → open_id（通讯录里查得到的；查不到的人不在这里）
        self.open_ids: dict[str, str] = {}
        self._seq = 0
        self._now = 1_764_700_000_000

    # ── 测试侧操作 ──

    def fail_next(self, route: str, code: int, *, times: int = 1, skip: int = 0) -> None:
        """让某路由接下来第 skip+1 次起的 times 次调用返回 code。"""
        self.failures.setdefault(route, []).extend([0] * skip + [code] * times)

    def fail_transport(self, route: str, *, times: int = 3) -> None:
        """让某路由接下来的调用抛连接异常（默认 3 次＝客户端的尝试上限）。"""
        self.transport_failures[route] = self.transport_failures.get(route, 0) + times

    def drop_field(self, table_id: str, field_name: str) -> None:
        table = self.tables[table_id]
        table["fields"] = [f for f in table["fields"] if f["field_name"] != field_name]

    def calls(self, route: str) -> int:
        return self.counters.get(route, 0)

    def field(self, table_id: str, field_name: str) -> dict[str, Any]:
        return next(f for f in self.tables[table_id]["fields"] if f["field_name"] == field_name)

    def role(self, app_token: str, name: str) -> dict[str, Any] | None:
        """Base 里某个名字的自定义角色。"""
        return next((r for r in self.bases[app_token]["roles"] if r["role_name"] == name), None)

    def role_members(self, app_token: str, role_id: str) -> list[str]:
        return list(self.bases[app_token]["role_members"].get(role_id, []))

    def attach_media(self, file_token: str, data: bytes, name: str) -> str:
        """存一份附件字节，返回可以放进签字字段值的 file_token。"""
        self.medias[file_token] = (data, name)
        return file_token

    def sign_record(
        self,
        app_token: str,
        table_id: str,
        record_id: str,
        *,
        png: bytes,
        field_name: str = "签字",
        signer_id: str = "ou_fake",
        signer_name: str = "签字人",
        updated_at_ms: int | None = None,
    ) -> None:
        """模拟当事人在这行上签了字：写字段值＋修改人＋最后更新时间。"""
        token = self._new_id("fil")
        name = f"签字_模拟_{token[-4:]}.png"
        self.attach_media(token, png, name)
        table = self.tables[table_id]
        fields = table["records"][record_id]
        fields[field_name] = [
            {
                "file_token": token,
                "name": name,
                "size": len(png),
                "type": "image/png",
                "url": f"https://open.feishu.cn/open-apis/drive/v1/medias/{token}/download",
                "tmp_url": "",
            }
        ]
        fields["修改人"] = [{"id": signer_id, "name": signer_name, "type": "user"}]
        fields["最后更新时间"] = updated_at_ms if updated_at_ms is not None else 1796717912000

    def _handle_media(self, path: str) -> httpx.Response:
        """GET /drive/v1/medias/{token}/download —— 回存好的字节。"""
        token = path.rstrip("/").rsplit("/", 2)[-2]
        media = self.medias.get(token)
        if media is None:
            return failed(99991661, "file not found")
        return httpx.Response(
            200,
            content=media[0],
            headers={"Content-Type": _guess_mime(media[1])},
        )

    def _handle_media_upload(self, request: httpx.Request) -> httpx.Response:
        """POST /drive/v1/medias/upload_all —— multipart 上传，存下字节返回 file_token。"""
        self._count("upload_media")
        if response := self._maybe_fail("upload_media"):
            return response
        fields, file_name, file_data = _parse_multipart(request)
        if not file_name or not file_data:
            return failed(99992402, "multipart body must carry a file part")
        for required in ("file_name", "parent_type", "parent_node", "size"):
            if not fields.get(required):
                return failed(99992402, f"missing form field {required}")
        if fields["parent_type"] != "bitable_file":
            return failed(99992402, "parent_type must be bitable_file")
        token = self._new_id("fil")
        self.medias[token] = (file_data, file_name)
        # 真实响应是 data 顶层 file_token（2026-12-21 真机实测；此前误仿成 file.file_token）
        return ok({"file_token": token})

    def _official_attachments(
        self, table: dict[str, Any], fields: dict[str, Any]
    ) -> dict[str, Any]:
        """把附件字段值展开成官方返回的形态。

        建行／更新传的是 [{"file_token": …}]（官方入参）；接口读回来的值带
        name/size/type/url 元数据（按 file_token 查 medias 补齐）。fake.sign_record
        模拟签字时写的就是完整形态，原样保留。token 不在 medias 里时原样透传。
        """
        attachment_fields = {
            definition["field_name"]
            for definition in table["fields"]
            if definition["type"] == 17
        }
        out = dict(fields)
        for name in attachment_fields & out.keys():
            value = out[name]
            if not isinstance(value, list):
                continue
            expanded: list[Any] = []
            for entry in value:
                if not isinstance(entry, dict) or not entry.get("file_token"):
                    expanded.append(entry)
                    continue
                token = str(entry["file_token"])
                media = self.medias.get(token)
                if media is None:
                    expanded.append(entry)
                    continue
                data, stored_name = media
                expanded.append(
                    {
                        "file_token": token,
                        "name": entry.get("name") or stored_name,
                        "size": entry.get("size") if entry.get("size") is not None else len(data),
                        "type": entry.get("type") or _guess_mime(stored_name),
                        "url": entry.get("url")
                        or f"https://open.feishu.cn/open-apis/drive/v1/medias/{token}/download",
                        "tmp_url": entry.get("tmp_url") or "",
                    }
                )
            out[name] = expanded
        return out

    def collaborators(self, app_token: str) -> dict[str, str]:
        """Base 的协作者：member_id → 权限。"""
        return {key: item["perm"] for key, item in self.bases[app_token]["collaborators"].items()}

    def add_collaborator(
        self, app_token: str, member_id: str, perm: str = "full_access", *, member_type: str = "userid"
    ) -> None:
        """直接往 Base 里放一个协作者（模拟事先手工加过）。

        member_type 缺省 userid（接口按 user_id 加的）；在飞书界面上手动加的人是 openid。
        """
        self.bases[app_token]["collaborators"][member_id] = {
            "member_type": member_type,
            "member_id": member_id,
            "perm": perm,
            "type": "user",
        }

    # ── 处理器 ──

    async def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == TOKEN_PATH:
            self.tokens_issued += 1
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "msg": "ok",
                    "tenant_access_token": f"tok{self.tokens_issued}",
                    "expire": 7200,
                },
            )
        if request.headers.get("Authorization") != f"Bearer tok{self.tokens_issued}":
            return failed(99991663, "tenant access token invalid")
        if path == _MEDIA_UPLOAD_ALL:
            return self._handle_media_upload(request)
        if path.startswith("/open-apis/drive/v1/medias/"):
            return self._handle_media(path)
        if path.startswith(_DRIVE_PERMISSIONS):
            return await self._handle_drive(request, path)
        if path.startswith(_CONTACT_USERS):
            return self._handle_contact(path)
        if path.startswith(_V2_BASE):
            # v2 角色接口（/base/v2/apps/{app}/roles…）与本假件的 v1 存储同构：
            # 路径改写成 v1 形态走同一套路由，body（field_perm 等）原样存取
            path = _BITABLE + path[len(_V2_BASE) :]
        if not path.startswith(_BITABLE):
            return httpx.Response(404, json={"code": 404, "msg": f"no route {path}"})
        rest = path[len(_BITABLE) :].strip("/")

        # POST /apps —— 新建 Base
        if rest == "apps" and request.method == "POST":
            self._count("create_base")
            if response := self._maybe_fail("create_base"):
                return response
            app_token = self._new_id("bas")
            default_id = self._new_id("tbl")
            self.bases[app_token] = self._new_base(self._body(request)["name"], [default_id])
            self.tables[default_id] = self._empty_table(app_token, "数据表")
            self.tables[default_id]["fields"] = [self._field_def("文本", 1, primary=True)]
            return ok(
                {
                    "app": {
                        "app_token": app_token,
                        "name": self.bases[app_token]["name"],
                        "default_table_id": default_id,
                        "revision": 1,
                    }
                }
            )

        # /apps/{app_token}[/...]
        parts = rest.split("/")
        if len(parts) < 2 or parts[0] != "apps":
            return httpx.Response(404, json={"code": 404, "msg": f"no route {path}"})
        app_token = parts[1]
        base = self.bases.get(app_token)
        if base is None:
            return failed(1254045, "app token not found")

        # GET /apps/{app_token} —— Base 元数据
        if parts[2:] == [] and request.method == "GET":
            self._count("app_meta")
            if response := self._maybe_fail("app_meta"):
                return response
            return ok({"app": self._app_meta(app_token)})

        # PUT /apps/{app_token} —— 开关高级权限
        if parts[2:] == [] and request.method == "PUT":
            self._count("set_advanced")
            if response := self._maybe_fail("set_advanced"):
                return response
            enabled = bool(self._body(request).get("is_advanced"))
            if enabled and not base["is_advanced"]:
                # 开启时飞书自动建一个默认角色「普通用户」，对所有数据表可编辑（2026-12-07 真机实测）
                base["roles"].append(self._role(base, "普通用户", table_perm=2))
            base["is_advanced"] = enabled
            return ok({})

        # GET /apps/{app_token}/roles —— 列出自定义角色（含默认角色）
        if parts[2:] == ["roles"] and request.method == "GET":
            self._count("list_roles")
            if response := self._maybe_fail("list_roles"):
                return response
            if int(request.url.params.get("page_size") or 0) > ROLE_PAGE_SIZE_MAX:
                return failed(99992402, "page_size must be <= 30")  # 真机上限 30
            return ok(self._page(request, list(base["roles"])))

        # POST /apps/{app_token}/roles —— 新建自定义角色
        if parts[2:] == ["roles"] and request.method == "POST":
            self._count("create_role")
            if response := self._maybe_fail("create_role"):
                return response
            body = self._body(request)
            new_role = self._role(base, body["role_name"], table_roles=body.get("table_roles"))
            base["roles"].append(new_role)
            return ok({"role": new_role})  # 响应形如 {"code":0,"data":{"role":{"role_id":…}}}

        role = self._role_of(base, parts[3]) if len(parts) > 3 and parts[2] == "roles" else None
        if role is not None:
            # PUT /apps/{app}/roles/{role_id} —— 改角色（名字与各表权限）
            if parts[4:] == [] and request.method == "PUT":
                self._count("update_role")
                if response := self._maybe_fail("update_role"):
                    return response
                body = self._body(request)
                role["role_name"] = body["role_name"]
                role["table_roles"] = body.get("table_roles") or []
                return ok({})

            # GET /apps/{app}/roles/{role_id}/members —— 列出角色成员（自动翻页）
            if parts[4:] == ["members"] and request.method == "GET":
                self._count("list_role_members")
                if response := self._maybe_fail("list_role_members"):
                    return response
                members = base["role_members"].get(role["role_id"], [])
                listing = [
                    {"member_type": "userid", "member_id": member} for member in members
                ]
                return ok(self._page(request, listing))

            # POST /apps/{app}/roles/{role_id}/members —— 加成员（?member_id_type=user_id）
            if parts[4:] == ["members"] and request.method == "POST":
                self._count("add_role_member")
                if response := self._maybe_fail("add_role_member"):
                    return response
                if request.url.params.get("member_id_type") != "user_id":
                    return failed(99992402, "member_id_type must be user_id")
                member = str(self._body(request)["member_id"])
                members = base["role_members"].setdefault(role["role_id"], [])
                if member not in members:
                    members.append(member)
                return ok({})

            # DELETE /apps/{app}/roles/{role_id}/members/{member_id} —— 移出成员
            if len(parts) == 6 and parts[4] == "members" and request.method == "DELETE":
                self._count("remove_role_member")
                if response := self._maybe_fail("remove_role_member"):
                    return response
                members = base["role_members"].get(role["role_id"], [])
                if parts[5] not in members:
                    return failed(1254145, "member not in role")
                members.remove(parts[5])
                return ok({})
        elif len(parts) > 3 and parts[2] == "roles":
            return failed(1254143, "role not found")

        # GET /apps/{app_token}/tables —— 列表（自动翻页）
        if parts[2:] == ["tables"] and request.method == "GET":
            self._count("list_tables")
            if response := self._maybe_fail("list_tables"):
                return response
            table_ids = base["table_ids"]
            start = int(request.url.params.get("page_token") or 0)
            size = int(request.url.params.get("page_size") or 20)
            page = table_ids[start : start + size]
            has_more = start + size < len(table_ids)
            data: dict[str, Any] = {
                "has_more": has_more,
                "items": [
                    {"table_id": tid, "name": self.tables[tid]["name"], "revision": 1}
                    for tid in page
                ],
            }
            if has_more:
                data["page_token"] = str(start + size)
            return ok(data)

        # POST /apps/{app_token}/tables —— 建表（只带主字段）
        if parts[2:] == ["tables"] and request.method == "POST":
            self._count("create_table")
            if response := self._maybe_fail("create_table"):
                return response
            table = self._body(request)["table"]
            table_id = self._new_id("tbl")
            self.tables[table_id] = self._empty_table(app_token, table["name"])
            for spec in table["fields"]:
                self.tables[table_id]["fields"].append(
                    self._field_def(spec["field_name"], spec["type"], primary=True)
                )
            base["table_ids"].append(table_id)
            return ok({"table_id": table_id, "default_view_id": self._new_id("vew"), "revision": 1})

        table = self.tables.get(parts[3]) if len(parts) > 3 else None
        if table is None or table["app_token"] != app_token:
            return failed(1254045, "table not found")
        table_id = parts[3]

        # GET /apps/{app}/tables/{tid}/fields —— 列字段（自动翻页）
        if parts[4:] == ["fields"] and request.method == "GET":
            self._count("list_fields")
            if response := self._maybe_fail("list_fields"):
                return response
            return ok(self._page(request, table["fields"]))

        # POST /apps/{app}/tables/{tid}/fields —— 加字段
        if parts[4:] == ["fields"] and request.method == "POST":
            self._count("create_field")
            if response := self._maybe_fail("create_field"):
                return response
            body = self._body(request)
            definition = self._field_def(body["field_name"], body["type"])
            definition.update(
                ui_type=body.get("ui_type") or definition["ui_type"],
                property=body.get("property"),
            )
            table["fields"].append(definition)
            return ok({"field": definition})

        # POST .../records?user_id_type=… —— 单条新建
        if parts[4:] == ["records"] and request.method == "POST":
            self._count("create_record")
            if response := self._maybe_fail("create_record"):
                return response
            record_id = self._new_id("rec")
            fields = self._official_attachments(table, self._body(request)["fields"])
            table["records"][record_id] = dict(fields)
            return ok({"record": {"record_id": record_id, "fields": dict(fields)}})

        # PUT .../records/{rid} —— 只改传入的字段（清签名用它）
        if len(parts) == 6 and parts[4] == "records" and request.method == "PUT":
            self._count("update_record")
            if response := self._maybe_fail("update_record"):
                return response
            fields = table["records"].get(parts[5])
            if fields is None:
                return failed(1254040, "record not found")
            body_fields = self._official_attachments(table, self._body(request)["fields"])
            for key, value in body_fields.items():
                if value is None:
                    fields.pop(key, None)
                else:
                    fields[key] = value
            return ok({"record": {"record_id": parts[5], "fields": fields}})

        # POST .../records/batch_create —— 批量新建记录
        if parts[4:] == ["records", "batch_create"] and request.method == "POST":
            self._count("batch_create")
            if response := self._maybe_fail("batch_create"):
                return response
            created = []
            for entry in self._body(request)["records"]:
                record_id = self._new_id("rec")
                fields = self._official_attachments(table, entry["fields"])
                table["records"][record_id] = dict(fields)
                created.append({"record_id": record_id, "fields": dict(fields)})
            return ok({"records": created})

        # POST .../records/batch_update —— 批量更新已有记录
        # （2026-12-07 真机验过：空字符串与 null 都能清空字段）
        if parts[4:] == ["records", "batch_update"] and request.method == "POST":
            self._count("batch_update")
            if response := self._maybe_fail("batch_update"):
                return response
            updated = []
            for entry in self._body(request)["records"]:
                record_id = entry["record_id"]
                fields = table["records"].get(record_id)
                if fields is None:
                    return failed(1254043, "record not found")
                for name, value in self._official_attachments(
                    table, entry.get("fields") or {}
                ).items():
                    if value is None or value == "":
                        fields.pop(name, None)
                    else:
                        fields[name] = value
                updated.append({"record_id": record_id, "fields": dict(fields)})
            return ok({"records": updated})

        # POST .../records/search —— 查询（page_size 在查询参数）
        if parts[4:] == ["records", "search"] and request.method == "POST":
            self._count("search")
            if response := self._maybe_fail("search"):
                return response
            condition = self._body(request).get("filter") or {}
            wanted = {
                c["field_name"]: c["value"] for c in condition.get("conditions", [])
            }
            hits = [
                {"record_id": rid, "fields": self._read(fields, table, "search")}
                for rid, fields in table["records"].items()
                if all(fields.get(name) in values for name, values in wanted.items())
            ]
            return ok(self._page(request, hits) | {"total": len(hits)})

        # GET .../records/{rid} —— 单条
        if len(parts) == 6 and parts[4] == "records" and request.method == "GET":
            self._count("get_record")
            if response := self._maybe_fail("get_record"):
                return response
            fields = table["records"].get(parts[5])
            if fields is None:
                return failed(1254045, "record not found")
            return ok(
                {"record": {"record_id": parts[5], "fields": self._read(fields, table, "get")}}
            )

        # DELETE .../records/{rid} —— 删除记录
        if len(parts) == 6 and parts[4] == "records" and request.method == "DELETE":
            self._count("delete_record")
            if response := self._maybe_fail("delete_record"):
                return response
            if parts[5] not in table["records"]:
                return failed(1254043, "record not found")
            del table["records"][parts[5]]
            return ok({})

        return httpx.Response(404, json={"code": 404, "msg": f"no route {path}"})

    # ── 内部 ──

    async def _handle_drive(self, request: httpx.Request, path: str) -> httpx.Response:
        """协作者接口：GET 列协作者（?type=bitable）、POST 加协作者。"""
        base = self.bases.get(path.strip("/").split("/")[4])
        if request.method == "GET":
            self._count("list_collaborators")
            if response := self._maybe_fail("list_collaborators"):
                return response
            if base is None or request.url.params.get("type") != "bitable":
                return failed(99992402, "only listing bitable collaborators is supported")
            return ok({"items": list(base["collaborators"].values())})
        self._count("add_collaborator")
        if response := self._maybe_fail("add_collaborator"):
            return response
        if request.url.params.get("type") != "bitable":
            return failed(99992402, "only adding bitable collaborators is supported")
        if base is None:
            return failed(1254045, "app token not found")
        body = self._body(request)
        if body.get("member_type") != "userid":
            return failed(99992402, "member_type must be userid")
        member_id, perm = str(body["member_id"]), str(body.get("perm") or "")
        # 同一个人可能在名单里按 open_id 登记（界面上手动加的）：两种标识都算他
        known = [key for key in (member_id, self.open_ids.get(member_id)) if key]
        current = next(
            (base["collaborators"][key] for key in known if key in base["collaborators"]),
            None,
        )
        # 官方错误码说明：协作者已有的权限高于这次请求的权限时回 1063003
        if current is not None and _PERM_RANK[current["perm"]] > _PERM_RANK.get(perm, 0):
            return failed(1063003, "collaborator already has a higher permission")
        base["collaborators"][member_id] = {
            "member_type": "userid",
            "member_id": member_id,
            "perm": perm,
            "type": "user",
        }
        return ok({"member": body})

    def _handle_contact(self, path: str) -> httpx.Response:
        """通讯录：按 user_id 取一个人（授权时用它把 user_id 换成 open_id）。"""
        self._count("lookup_open_id")
        if response := self._maybe_fail("lookup_open_id"):
            return response
        user_id = path[len(_CONTACT_USERS) :].strip("/")
        open_id = self.open_ids.get(user_id)
        if open_id is None:
            return failed(1061004, "user not found in contact scope")
        return ok(
            {"user": {"name": user_id, "open_id": open_id, "user_id": user_id}}
        )

    def _new_base(self, name: str, table_ids: list[str]) -> dict[str, Any]:
        return {
            "name": name,
            "table_ids": table_ids,
            "is_advanced": False,
            "roles": [],
            "role_members": {},
            "collaborators": {},
        }

    def _app_meta(self, app_token: str) -> dict[str, Any]:
        base = self.bases[app_token]
        return {
            "app_token": app_token,
            "name": base["name"],
            "is_advanced": base["is_advanced"],
            "revision": 1,
        }

    def _role(
        self,
        base: dict[str, Any],
        name: str,
        *,
        table_perm: int = 2,
        table_roles: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """一个自定义角色；不给 table_roles 就是对所有数据表同一个权限。"""
        return {
            "role_id": self._new_id("rol"),
            "role_name": name,
            "table_roles": (
                [dict(item) for item in table_roles]
                if table_roles is not None
                else [{"table_id": tid, "table_perm": table_perm} for tid in base["table_ids"]]
            ),
        }

    @staticmethod
    def _role_of(base: dict[str, Any], role_id: str) -> dict[str, Any] | None:
        return next((r for r in base["roles"] if r["role_id"] == role_id), None)

    def _read(self, fields: dict[str, Any], table: dict[str, Any], shape: str) -> dict[str, Any]:
        """按字段类型把存的值读成接口返回的形状（search / get 两种）。"""
        out: dict[str, Any] = {}
        for definition in table["fields"]:
            name, kind = definition["field_name"], definition["type"]
            if kind == 1004:
                # 模拟「平台写完修改人是机器人」：有存储值（当事人签过字）则按存储值
                stored_user = fields.get(name)
                if isinstance(stored_user, list) and stored_user:
                    out[name] = stored_user[0] if shape == "get" else stored_user
                else:
                    out[name] = [{"id": "cli_bot", "name": "中转机器人"}]
                continue
            if kind == 1002:
                stored_time = fields.get(name)
                out[name] = stored_time if stored_time is not None else self._now
                continue
            if name not in fields:
                continue
            value = fields[name]
            if kind == 1 and shape == "search":
                out[name] = [{"text": value, "type": "text"}]
            elif kind in (11, 1004) and shape == "get" and isinstance(value, list) and value:
                out[name] = value[0]
            else:
                out[name] = value
        return out

    def _page(self, request: httpx.Request, items: list[Any]) -> dict[str, Any]:
        start = int(request.url.params.get("page_token") or 0)
        size = int(request.url.params.get("page_size") or 20)
        data: dict[str, Any] = {"has_more": start + size < len(items), "items": items[start : start + size]}
        if data["has_more"]:
            data["page_token"] = str(start + size)
        return data

    def _empty_table(self, app_token: str, name: str) -> dict[str, Any]:
        return {"app_token": app_token, "name": name, "fields": [], "records": {}}

    def _field_def(self, name: str, kind: int, *, primary: bool = False) -> dict[str, Any]:
        return {
            "field_id": self._new_id("fld"),
            "field_name": name,
            "type": kind,
            "ui_type": _SYSTEM_UI_TYPES.get(kind),
            "property": None,
            "is_primary": primary,
        }

    def _new_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}{self._seq}"

    #: file_token → (字节, 文件名)；模拟签字附件
    medias: dict[str, tuple[bytes, str]]

    def _count(self, route: str) -> None:
        self.counters[route] = self.counters.get(route, 0) + 1

    def _maybe_fail(self, route: str) -> httpx.Response | None:
        """按注入返回失败响应；连接异常直接抛出。None 表示这次调用正常。"""
        left = self.transport_failures.get(route, 0)
        if left:
            self.transport_failures[route] = left - 1
            raise httpx.ConnectError("simulated network error")
        queue = self.failures.get(route)
        code = queue.pop(0) if queue else 0
        return failed(code) if code else None

    @staticmethod
    def _body(request: httpx.Request) -> dict[str, Any]:
        body: dict[str, Any] = json.loads(request.content or b"{}")
        return body

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)
