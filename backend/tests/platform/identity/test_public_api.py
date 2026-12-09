"""身份平台 public_api 契约测试：部门摘要、按工号取飞书身份。"""

import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.identity.public_api import (
    get_department_briefs,
    get_feishu_profiles_by_employee_numbers,
)


class _ScalarResult:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def scalars(self) -> Iterator[object]:
        return iter(self._rows)


class _Db:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    async def execute(self, _statement: Any) -> _ScalarResult:
        return _ScalarResult(self.rows)


async def test_department_briefs_accept_local_and_feishu_ids() -> None:
    """部门公共接口同时支持本地 UUID 和飞书部门 ID 查询。"""
    local_id = uuid.uuid4()
    external_id = "oc_dept_quality"
    db = _Db(
        [
            SimpleNamespace(
                id=local_id,
                feishu_department_id=external_id,
                name="质量部",
                parent_feishu_department_id=None,
                path='[{"name":"质量部"}]',
                status_is_deleted=False,
                is_deleted=False,
            )
        ]
    )

    result = await get_department_briefs(cast(AsyncSession, db), [external_id, local_id])

    assert len(result) == 1
    assert result[0].id == local_id
    assert result[0].department_id == local_id
    assert result[0].code == external_id
    assert result[0].is_active is True


async def test_empty_department_selectors_do_not_query_database() -> None:
    """没有部门选择器时直接返回空结果，不访问数据库。"""
    class _FailingDb:
        async def execute(self, _statement: Any) -> Any:
            raise AssertionError("empty selector must return before querying")

    assert await get_department_briefs(cast(AsyncSession, _FailingDb())) == []


async def test_feishu_profiles_keyed_by_employee_number() -> None:
    """按工号批量取飞书身份：结果以工号为键，业务模块拿去对齐通讯录；空的 open_id / 头像归一为 None。"""
    db = _Db([
        SimpleNamespace(
            employee_no="111000001", name="张三", feishu_open_id="ou_a", avatar_url="",
        ),
        SimpleNamespace(
            employee_no="111000002", name="李四", feishu_open_id=None,
            avatar_url="https://s1-imfile.feishucdn.com/b.png",
        ),
    ])

    result = await get_feishu_profiles_by_employee_numbers(
        cast(AsyncSession, db), ["111000002", "111000001"],
    )

    assert set(result) == {"111000001", "111000002"}
    assert result["111000001"].name == "张三"
    assert result["111000001"].feishu_open_id == "ou_a"
    assert result["111000001"].avatar_url is None
    assert result["111000002"].feishu_open_id is None
    assert result["111000002"].avatar_url == "https://s1-imfile.feishucdn.com/b.png"


async def test_blank_employee_numbers_do_not_query_database() -> None:
    """没有有效工号（空列表，或全是 None / 空串）时不访问数据库，直接返回空结果。"""
    class _FailingDb:
        async def execute(self, _statement: Any) -> Any:
            raise AssertionError("blank employee numbers must return before querying")

    db = cast(AsyncSession, _FailingDb())
    assert await get_feishu_profiles_by_employee_numbers(db, []) == {}
    assert await get_feishu_profiles_by_employee_numbers(db, [None, ""]) == {}
