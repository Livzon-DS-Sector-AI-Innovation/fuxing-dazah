"""safety 模块的平台接线：注册表、main 的扩展清单、模块信息接口、独立凭证字段。"""

from __future__ import annotations

from pathlib import Path

from httpx import AsyncClient

from app.core.config import Settings
from app.main import MODULE_EXTENSIONS
from app.shared.module_registry import BUSINESS_SCHEMAS, MODULES_BY_CODE

_ENV_EXAMPLE = Path(__file__).resolve().parents[3] / ".env.example"


def test_module_registry_declares_safety() -> None:
    module = MODULES_BY_CODE["safety"]

    assert module.name == "安全管理"
    assert module.path == "/safety"
    assert module.db_schema == "safety"
    assert "safety" in BUSINESS_SCHEMAS


def test_main_registers_safety_extension_once() -> None:
    codes = [extension.code for extension in MODULE_EXTENSIONS]

    assert codes.count("safety") == 1


async def test_module_info_endpoint_returns_registry_entry(client: AsyncClient) -> None:
    res = await client.get("/api/v1/safety/")

    assert res.status_code == 200, res.text
    assert res.json()["data"] == MODULES_BY_CODE["safety"].as_dict()


def test_settings_declare_empty_safety_feishu_credentials_by_default() -> None:
    for name in ("SAFETY_FEISHU_APP_ID", "SAFETY_FEISHU_APP_SECRET"):
        assert Settings.model_fields[name].default == ""


def test_env_example_documents_safety_feishu_credentials() -> None:
    text = _ENV_EXAMPLE.read_text(encoding="utf-8")

    assert "SAFETY_FEISHU_APP_ID=" in text
    assert "SAFETY_FEISHU_APP_SECRET=" in text


def test_env_example_documents_face_library_api_key() -> None:
    """员工照片库开放上传接口的密钥占位（留空＝接口未启用）。"""
    text = _ENV_EXAMPLE.read_text(encoding="utf-8")

    assert "SAFETY_FACE_LIBRARY_API_KEY=" in text


def test_settings_declare_empty_face_library_api_key_by_default() -> None:
    assert Settings.model_fields["SAFETY_FACE_LIBRARY_API_KEY"].default == ""
