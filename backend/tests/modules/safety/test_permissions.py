"""safety 权限码约定：固定三段 safety:<resource>:<action>，不使用 * 资源段。"""

from __future__ import annotations

from app.modules.safety.permissions import PERMISSIONS

M1_REQUIRED_CODES: frozenset[str] = frozenset(
    {
        "safety:archive:read",
        "safety:archive:manage",
        "safety:config:read",
        "safety:config:manage",
    }
)


def test_safety_permission_codes_follow_three_segment_convention() -> None:
    codes = [p.code for p in PERMISSIONS]
    assert len(codes) == len(set(codes)), "safety 权限码重复"
    for p in PERMISSIONS:
        assert "*" not in p.code, f"safety 权限码不使用通配资源: {p.code}"
        module, resource, action = p.code.split(":")
        assert module == "safety"
        assert p.module == "safety"
        assert p.resource == resource, f"resource 字段与码不一致: {p.code}"
        assert p.action == action, f"action 字段与码不一致: {p.code}"


def test_m1_required_permissions_are_declared() -> None:
    assert M1_REQUIRED_CODES <= {p.code for p in PERMISSIONS}
