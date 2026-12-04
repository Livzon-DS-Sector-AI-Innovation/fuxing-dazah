"""培训内容清单接口：按级次分组、只读、鉴权。"""

from __future__ import annotations

from collections.abc import Iterator

from httpx import AsyncClient

from tests.modules.safety.test_schema_and_seeds import (
    COMPANY_ITEMS,
    DEPARTMENT_ITEMS,
    SEED_VERSION,
    TEAM_ITEMS,
)

URL = "/api/v1/safety/training-contents"


def _level(code: str, name: str, hours: int, items: tuple[str, ...]) -> dict[str, object]:
    return {
        "level_code": code,
        "level_name": name,
        "required_hours": hours,
        "version": SEED_VERSION,
        "items": [{"item_no": no, "text": text} for no, text in enumerate(items, start=1)],
    }


async def test_contents_are_grouped_by_level(db_client: AsyncClient) -> None:
    res = await db_client.get(URL)

    assert res.status_code == 200, res.text
    assert res.json()["data"] == [
        _level("company", "公司级", 8, COMPANY_ITEMS),
        _level("department", "部门级", 16, DEPARTMENT_ITEMS),
        _level("team", "班组级", 48, TEAM_ITEMS),
    ]


async def test_contents_are_read_only(db_client: AsyncClient) -> None:
    """清单是预置即固定的受控数据：没有写接口。"""
    for method in ("post", "put", "patch", "delete"):
        res = await getattr(db_client, method)(URL)
        assert res.status_code == 405, method


async def test_contents_need_config_read_permission(
    db_client: AsyncClient, no_safety_permissions: Iterator[None]
) -> None:
    assert (await db_client.get(URL)).status_code == 403
