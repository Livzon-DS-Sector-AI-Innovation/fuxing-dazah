"""职称评审 API 测试（v2）：活动/评审组 CRUD、状态流转、权限隔离。"""

from typing import Any
from unittest.mock import patch

from httpx import AsyncClient

from tests.modules.hr.conftest import _rand


def _activity_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"name": f"测试活动{_rand()}"}
    payload.update(overrides)
    return payload


class TestActivityApi:
    async def test_create_and_get(self, client: AsyncClient) -> None:
        """建活动默认是「配置中」，详情带制度预设的 10 档职级与 7 个评价维度。"""
        resp = await client.post("/api/v1/hr/title/activities", json=_activity_payload())
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["status"] == "draft"
        activity_id = data["id"]

        detail = await client.get(f"/api/v1/hr/title/activities/{activity_id}")
        assert detail.status_code == 200
        body = detail.json()["data"]
        assert len(body["levels"]) == 10  # 制度 10 档（技术5+技能5，技术助理已取消）
        assert len(body["dimensions"]) == 7

    async def test_list(self, client: AsyncClient) -> None:
        """活动列表能按名称搜索到自己刚建的那条：建、搜、命中同一条记录。"""
        created = await client.post("/api/v1/hr/title/activities", json=_activity_payload())
        assert created.status_code == 200, created.text
        activity_id = created.json()["data"]["id"]
        name = created.json()["data"]["name"]

        resp = await client.get("/api/v1/hr/title/activities", params={"keyword": name})
        assert resp.status_code == 200
        body = resp.json()
        assert body["meta"]["total"] >= 1
        assert activity_id in [row["id"] for row in body["data"]]

    async def test_open_requires_tables(self, client: AsyncClient) -> None:
        """没绑定飞书表格的活动不能发布（open）：400 并提示先绑定。"""
        resp = await client.post("/api/v1/hr/title/activities", json=_activity_payload())
        activity_id = resp.json()["data"]["id"]
        r = await client.post(f"/api/v1/hr/title/activities/{activity_id}/open")
        assert r.status_code == 400

    async def test_open_review_close_flow(self, client: AsyncClient) -> None:
        """活动状态机单向流转：发布 → 评审中 → 关闭，每一步的状态码与文案一致。"""
        resp = await client.post(
            "/api/v1/hr/title/activities",
            json=_activity_payload(
                feishu_app_token="app12345678901234567890", apply_table_id="tbl12345678901", vote_table_id="tbl12345678902"
            ),
        )
        activity_id = resp.json()["data"]["id"]
        r = await client.post(f"/api/v1/hr/title/activities/{activity_id}/open")
        assert r.status_code == 200
        assert r.json()["data"]["status"] == "open"
        r = await client.post(f"/api/v1/hr/title/activities/{activity_id}/review")
        assert r.status_code == 200
        assert r.json()["data"]["status"] == "reviewing"
        r = await client.post(f"/api/v1/hr/title/activities/{activity_id}/close")
        assert r.status_code == 200
        assert r.json()["data"]["status"] == "closed"

    async def test_delete_draft(self, client: AsyncClient) -> None:
        """配置中的活动可删除：删后再查详情 404。"""
        resp = await client.post("/api/v1/hr/title/activities", json=_activity_payload())
        activity_id = resp.json()["data"]["id"]
        assert (await client.delete(f"/api/v1/hr/title/activities/{activity_id}")).status_code == 200
        assert (await client.get(f"/api/v1/hr/title/activities/{activity_id}")).status_code == 404


class TestCommitteeApi:
    async def test_upsert_and_list(self, client: AsyncClient) -> None:
        """部门评审组保存后能在列表里查到（按本用例的随机唯一部门名断言）。"""
        payload = {
            "department": f"部门{_rand()}",
            "committee_members": [],
        }
        r = await client.post("/api/v1/hr/title/committees", json=payload)
        assert r.status_code == 200
        r = await client.get("/api/v1/hr/title/committees")
        assert r.status_code == 200
        departments = [c["department"] for c in r.json()["data"]]
        assert payload["department"] in departments


class TestPermission:
    async def test_permission_denied(self, client: AsyncClient) -> None:
        """没有 hr:title 权限的用户：活动列表与建活动都被 403 拦下。"""
        async def _limited_perms(user_id: str, db: object) -> set[str]:
            return {"hr:profile:read"}  # 无 hr:title 权限

        with patch(
            "app.platform.permission.deps.get_user_permissions",
            new=_limited_perms,
        ):
            resp = await client.get("/api/v1/hr/title/activities")
            assert resp.status_code == 403
            resp = await client.post("/api/v1/hr/title/activities", json=_activity_payload())
            assert resp.status_code == 403

    async def test_results_require_scores_read(self, client: AsyncClient) -> None:
        """查看评审结果需要 hr:title:scores:read 权限：只有读写权限没有成绩读权限时 403。"""
        resp = await client.post(
            "/api/v1/hr/title/activities",
            json=_activity_payload(
                feishu_app_token="app12345678901234567890", apply_table_id="tbl12345678901", vote_table_id="tbl12345678902"
            ),
        )
        activity_id = resp.json()["data"]["id"]

        async def _no_scores_perm(user_id: str, db: object) -> set[str]:
            return {"hr:title:read", "hr:title:manage"}  # 无 scores:read

        with patch(
            "app.platform.permission.deps.get_user_permissions",
            new=_no_scores_perm,
        ):
            resp = await client.get(f"/api/v1/hr/title/activities/{activity_id}/results")
            assert resp.status_code == 403
