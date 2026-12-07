"""物料质量标准列表：标准库页签刷新后应能看到已有标准。

此前前端只认「新建成功」的回填，后端也没有列表接口，页面一刷新标准库就为空。
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.quality.repository import (
    create_material,
    create_material_standard,
    list_material_standards,
)


def _rand_code() -> str:
    return f"MS{uuid.uuid4().hex[:8].upper()}"


async def _create_material(db_session: AsyncSession, code: str) -> str:
    material = await create_material(
        db_session, {"code": code, "name": "标准列表测试物料", "vendor_name": "测试供应商"}
    )
    return material.name


async def _create_standard(db_session: AsyncSession, code: str, name: str, vendor: str | None) -> None:
    await create_material_standard(db_session, {
        "material_code": code, "material_name": name, "vendor_code": vendor,
    })


async def test_list_material_standards_returns_created_rows(db_session: AsyncSession) -> None:
    """测试目标：新建的物料标准能被列表查到，同一物料的不同供应商各算一条。"""
    code = _rand_code()
    name = await _create_material(db_session, code)
    await _create_standard(db_session, code, name, "SUP-A")
    await _create_standard(db_session, code, name, "SUP-B")

    rows = await list_material_standards(db_session, q=code)

    assert {r.vendor_code for r in rows} == {"SUP-A", "SUP-B"}
    assert all(r.material_code == code for r in rows)


async def test_list_material_standards_filters_by_keyword(db_session: AsyncSession) -> None:
    """测试目标：q 模糊匹配物料代码，不相关的标准不混入结果。"""
    code = _rand_code()
    other = _rand_code()
    name = await _create_material(db_session, code)
    other_name = await _create_material(db_session, other)
    await _create_standard(db_session, code, name, None)
    await _create_standard(db_session, other, other_name, None)

    rows = await list_material_standards(db_session, q=code)

    assert [r.material_code for r in rows] == [code]
