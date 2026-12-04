"""内存版多维表格：站在 HTTP 边界上模拟飞书 Bitable 接口（配 httpx.MockTransport）。

只实现中转表用得到的路由，行为照 M0 实测：新建 Base 自带一张「数据表」、
建表只带主字段、字段逐个加、search 的 page_size 在查询参数、文本字段 search 返回
富文本数组而单条 GET 返回纯字符串、人员/修改人字段 search 返回数组而单条 GET 返回单个对象。
"""

from __future__ import annotations

import json
from typing import Any

import httpx

TOKEN_PATH = "/open-apis/auth/v3/tenant_access_token/internal"
_BITABLE = "/open-apis/bitable/v1"

#: 系统字段在接口里的界面类型（照 M0 实测返回）
_SYSTEM_UI_TYPES: dict[int, str] = {1002: "ModifiedTime", 1004: "ModifiedUser"}


def ok(data: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"code": 0, "msg": "ok", "data": data})


def failed(code: int, msg: str = "fake failure") -> httpx.Response:
    return httpx.Response(400, json={"code": code, "msg": msg})


class FakeBitable:
    """有状态的假飞书：记下每个请求与各类写操作的次数，可按路由注入失败。"""

    def __init__(self) -> None:
        #: app_token → {"name": str, "table_ids": list[str]}
        self.bases: dict[str, dict[str, Any]] = {}
        #: table_id → {"app_token", "name", "fields": list[dict], "records": dict[record_id, fields]}
        self.tables: dict[str, dict[str, Any]] = {}
        self.requests: list[httpx.Request] = []
        self.counters: dict[str, int] = {}
        self.tokens_issued = 0
        #: 路由名 → 接下来几次调用的失败码队列（0 表示这次调用正常）
        self.failures: dict[str, list[int]] = {}
        #: 路由名 → 接下来要抛连接异常的次数
        self.transport_failures: dict[str, int] = {}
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
            self.bases[app_token] = {"name": self._body(request)["name"], "table_ids": [default_id]}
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

        # POST .../records/batch_create —— 批量新建记录
        if parts[4:] == ["records", "batch_create"] and request.method == "POST":
            self._count("batch_create")
            if response := self._maybe_fail("batch_create"):
                return response
            created = []
            for entry in self._body(request)["records"]:
                record_id = self._new_id("rec")
                table["records"][record_id] = dict(entry["fields"])
                created.append({"record_id": record_id, "fields": dict(entry["fields"])})
            return ok({"records": created})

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

        return httpx.Response(404, json={"code": 404, "msg": f"no route {path}"})

    # ── 内部 ──

    def _read(self, fields: dict[str, Any], table: dict[str, Any], shape: str) -> dict[str, Any]:
        """按字段类型把存的值读成接口返回的形状（search / get 两种）。"""
        out: dict[str, Any] = {}
        for definition in table["fields"]:
            name, kind = definition["field_name"], definition["type"]
            if kind == 1004:
                out[name] = [{"id": "cli_bot", "name": "中转机器人"}]
                continue
            if kind == 1002:
                out[name] = self._now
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
