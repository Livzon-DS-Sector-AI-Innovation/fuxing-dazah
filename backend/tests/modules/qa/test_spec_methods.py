"""QA COA 客户标准 ↔ 质量标准检验方法测试：对齐提案（先按名字对、其余交给模型）、保存与
读取、质量标准换版本后的提示、按编号段自动定位、手工指定优先、各类原因与权限。

质量标准台账与版本直接在会话里造 ORM 行（结构化数据是版本的 JSONB），客户标准
走真实接口建；模型打成桩（只记下收到的输入、返回预设的输出）。整条用例在一个最终
回滚的会话里完成，编号带随机段防共享库冲突。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app as fastapi_app
from app.modules.qa.models import (
    Document,
    DocumentType,
    DocumentVersion,
    RecordStatus,
    VersionStatus,
)
from app.modules.qa.service import specification_extract
from app.modules.qa.service.coa import spec_methods
from app.platform.identity.deps import get_current_user
from app.platform.identity.models import User
from tests.conftest import _test_session_factory

BASE = "/api/v1/qa"
PERMS = {"qa:all:read", "qa:coa:manage"}

pytestmark = pytest.mark.anyio


def _uniq(prefix: str) -> str:
    return f"{prefix}{uuid.uuid4().hex[:8].upper()}"


def _segment() -> str:
    """4 位数字段（1000–9999），客户标准码与质量标准编号靠它对应。

    避开开发库里已有台账用过的号段（3205），免得自动匹配多出一个候选。
    """
    while True:
        segment = str(1000 + uuid.uuid4().int % 9000)
        if segment not in _RESERVED_SEGMENTS:
            return segment


_RESERVED_SEGMENTS = {"3205", "3203", "3204", "3207", "3233", "3237", "3238", "3274"}


def _spec_item(name_cn: str, method: str, **extra: Any) -> dict[str, Any]:
    """一条质量标准项目行（AI 导入落库后的形态）。"""
    return {
        "row_no": extra.pop("row_no", None),
        "name_cn": name_cn,
        "name_en": extra.pop("name_en", None),
        "method_code": method,
        "method_source": extra.pop("method_source", "In-house"),
        **extra,
    }


async def _ensure_test_user(session: AsyncSession) -> User:
    stmt = select(User).where(User.is_deleted == False).limit(1)  # noqa: E712
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing:
        return existing
    user = User(name="qa-spec-methods测试用户", employee_no="QA-SPEC-METHODS-001")
    session.add(user)
    await session.flush()
    return user


@asynccontextmanager
async def _client(
    perms: set[str] | None = None,
) -> AsyncGenerator[tuple[AsyncClient, AsyncSession], None]:
    """接口客户端 + 同一个会话：接口里的读写都在这个最终回滚的会话里。"""
    granted = PERMS if perms is None else perms
    async with _test_session_factory() as session:
        user = await _ensure_test_user(session)

        async def _override_get_db() -> Any:
            yield session

        async def _override_user() -> Any:
            return user

        async def _perms(user_id: str, db: object) -> set[str]:
            return set(granted)

        fastapi_app.dependency_overrides[get_db] = _override_get_db
        fastapi_app.dependency_overrides[get_current_user] = _override_user
        try:
            with patch("app.platform.permission.deps.get_user_permissions", new=_perms):
                transport = ASGITransport(app=fastapi_app)
                async with AsyncClient(
                    transport=transport, base_url="http://test"
                ) as ac:
                    yield ac, session
        finally:
            fastapi_app.dependency_overrides.clear()
            await session.rollback()


def _body(resp: Any, *, expect: int = 200) -> Any:
    """断言状态码并返回响应体（成功与失败的响应体形状不同，由调用方各取所需）。"""
    assert resp.status_code == expect, (
        f"{resp.request.method} {resp.request.url.path} -> {resp.status_code} {resp.text[:300]}"
    )
    return resp.json()


def _data(resp: Any, *, expect: int = 200) -> Any:
    return _body(resp, expect=expect)["data"]


def _error(resp: Any, *, expect: int) -> dict[str, Any]:
    """失败响应的响应体（带 message）。"""
    return _body(resp, expect=expect)


# ───────────────────────── 模型替身 ─────────────────────────


@asynccontextmanager
async def _fake_client() -> AsyncGenerator[object, None]:
    yield object()


class _AiStub:
    """替身模型：按顺序返回预设的输出，并记下每次收到的输入（两份清单）。"""

    def __init__(self, outputs: list[Any]) -> None:
        self.outputs = outputs
        self.documents: list[dict[str, Any]] = []

    async def chat(self, *args: Any, **_kwargs: Any) -> dict[str, Any]:
        self.documents.append(json.loads(args[1]))
        output = self.outputs[min(len(self.documents) - 1, len(self.outputs) - 1)]
        if isinstance(output, Exception):
            raise output
        return output


def _stub_ai(monkeypatch: pytest.MonkeyPatch, *outputs: Any) -> _AiStub:
    """AI 配置打桩为已启用，模型换成替身。"""
    stub = _AiStub(list(outputs))
    monkeypatch.setattr(spec_methods.ai_parse, "ai_client", _fake_client)
    monkeypatch.setattr(spec_methods.ai_parse, "_chat_extract", stub.chat)
    monkeypatch.setattr(
        spec_methods,
        "get_settings",
        lambda: SimpleNamespace(QA_AI_ENABLED=True, QA_AI_API_KEY="stub"),
    )
    return stub


async def _spec_type(session: AsyncSession) -> DocumentType:
    """文件类型「质量标准」：库里已有就用，没有就造（迁移会预置，这里不依赖）。"""
    doc_type = (
        await session.execute(
            select(DocumentType).where(
                DocumentType.code == specification_extract.SPECIFICATION_TYPE_CODE,
                DocumentType.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    if doc_type is None:
        doc_type = DocumentType(code="SPECIFICATION", name="质量标准")
        session.add(doc_type)
        await session.flush()
    return doc_type


async def _make_document(
    session: AsyncSession,
    document_no: str,
    *,
    doc_type: DocumentType | None = None,
    status: str = RecordStatus.ACTIVE.value,
) -> Document:
    document = Document(
        document_no=document_no,
        title=f"质量标准 {document_no}",
        document_type_id=(doc_type or await _spec_type(session)).id,
        status=status,
    )
    session.add(document)
    await session.flush()
    return document


async def _make_spec(
    session: AsyncSession,
    document_no: str,
    items: list[dict[str, Any]] | None,
    *,
    doc_type: DocumentType | None = None,
    status: str = RecordStatus.ACTIVE.value,
) -> Document:
    """造一份质量标准台账：带一个现行版本，结构化数据里是 items（None = 还没导入）。"""
    document = await _make_document(
        session, document_no, doc_type=doc_type, status=status
    )
    structure = (
        None
        if items is None
        else {
            "kind": "specification",
            "schema_version": 1,
            "file": {"document_no": document_no},
            "product": {},
            "items": items,
        }
    )
    version = DocumentVersion(
        document_id=document.id,
        version_label="010",
        version_sequence=1,
        approved_declared=True,
        status=VersionStatus.CURRENT.value,
        structured_data=structure,
    )
    session.add(version)
    await session.flush()
    document.current_version_id = version.id
    await session.flush()
    return document


async def _mk_product(ac: AsyncClient) -> dict[str, Any]:
    resp = await ac.post(
        f"{BASE}/coa/products",
        json={"code": _uniq("HAF"), "name": _uniq("盐酸万古霉素 ")},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]


async def _mk_standard(
    ac: AsyncClient, product_id: str, *, code: str, items: list[dict[str, Any]]
) -> dict[str, Any]:
    resp = await ac.post(
        f"{BASE}/coa/standards",
        json={
            "product_id": product_id,
            "code": code,
            "name": _uniq("客户标准 "),
            "items": [
                {"value_type": "text", "spec_text": "符合标准", **item}
                for item in items
            ],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]


async def _methods(ac: AsyncClient, standard_id: str) -> dict[str, Any]:
    return _data(await ac.get(f"{BASE}/coa/standards/{standard_id}/spec-methods"))


async def _align(
    ac: AsyncClient, standard_id: str, *, expect: int = 200
) -> dict[str, Any]:
    body = _body(
        await ac.post(f"{BASE}/coa/standards/{standard_id}/spec-methods/align"),
        expect=expect,
    )
    # 失败时调用方要的是 message
    return body["data"] if expect == 200 else body


async def _save(
    ac: AsyncClient,
    standard_id: str,
    codes_by_item: dict[str, list[str]],
    *,
    spec_version_id: str | None,
    expect: int = 200,
) -> dict[str, Any]:
    return _data(
        await ac.put(
            f"{BASE}/coa/standards/{standard_id}/spec-methods",
            json={
                "spec_version_id": spec_version_id,
                "items": [
                    {"item_id": item_id, "method_codes": codes}
                    for item_id, codes in codes_by_item.items()
                ],
            },
        ),
        expect=expect,
    )


def _by_name(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["name_cn"]: row for row in result["rows"]}


# ───────────────────────── 对齐提案：按名字对得上的 ─────────────────────────


async def test_names_that_match_are_filled_without_calling_the_model() -> None:
    """项目名对得上的直接填，不花模型：星号、全角括号不影响；提案只是提案，不落库。"""
    monkeypatch = pytest.MonkeyPatch()

    async with _client() as (ac, session):
        segment = _segment()
        await _make_spec(
            session,
            f"SOP.02.{segment}",
            [
                _spec_item("溶解度*", "SOP.03.5277"),
                _spec_item("吸光度（450nm）", "SOP.03.5217"),
                _spec_item("pH", "SOP.03.5218"),
            ],
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac,
            product["id"],
            code=f"HAF-{segment}-001",
            items=[
                {"name_cn": "溶解度"},
                {"name_cn": "吸光度(450nm)"},
                {"name_cn": "pH"},
            ],
        )
        stub = _stub_ai(monkeypatch)
        proposal = await _align(ac, standard["id"])
        stored = await _methods(ac, standard["id"])

    monkeypatch.undo()
    assert stub.documents == []
    assert proposal["spec_document"]["matched_by"] == "auto"
    assert proposal["name_matched"] == 3 and proposal["ai_matched"] == 0
    rows = _by_name(proposal)
    assert rows["溶解度"]["method_codes"] == ["SOP.03.5277"]
    assert rows["吸光度(450nm)"]["method_codes"] == ["SOP.03.5217"]
    assert {rows[name]["source"] for name in rows} == {"name"}
    # 提案不改库：读取仍是未填
    assert all(row["method_codes"] is None for row in stored["rows"])


async def test_same_name_spec_rows_give_every_method() -> None:
    """质量标准里同名多行（外观两行两个方法）：对上的是这两行，两个方法编号都给。"""
    async with _client() as (ac, session):
        segment = _segment()
        await _make_spec(
            session,
            f"SOP.02.{segment}",
            [
                _spec_item("外观", "SOP.03.5214", row_no=1),
                _spec_item("外观", "SOP.03.8331", row_no=2),
            ],
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac, product["id"], code=f"HAF-{segment}-001", items=[{"name_cn": "外观"}]
        )
        proposal = await _align(ac, standard["id"])

    [row] = proposal["rows"]
    assert row["method_codes"] == ["SOP.03.5214", "SOP.03.8331"]
    assert row["source"] == "name"


async def test_annotated_spec_names_match_by_prefix_but_exact_wins() -> None:
    """质量标准项目名带后缀标注（杂质A (RRT≈ 0.82)）时按前缀对上；有精确同名时只取精确的。"""
    async with _client() as (ac, session):
        segment = _segment()
        await _make_spec(
            session,
            f"SOP.02.{segment}",
            [
                _spec_item("杂质A (RRT≈ 0.82)", "SOP.03.5231"),
                _spec_item("外观", "SOP.03.5214"),
                _spec_item("外观(可见异物)", "SOP.03.5216"),
            ],
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac,
            product["id"],
            code=f"HAF-{segment}-001",
            items=[{"name_cn": "杂质A"}, {"name_cn": "外观"}],
        )
        proposal = await _align(ac, standard["id"])

    rows = _by_name(proposal)
    assert rows["杂质A"]["method_codes"] == ["SOP.03.5231"]
    assert rows["外观"]["method_codes"] == ["SOP.03.5214"]
    assert rows["外观"]["spec_names"] == ["外观"]


async def test_name_fallback_only_matches_a_trailing_annotation() -> None:
    """名称兜底只容忍括号标注，不会把「含量」当成「含量均匀度」「含量测定」去用。"""
    monkeypatch = pytest.MonkeyPatch()

    async with _client() as (ac, session):
        segment = _segment()
        await _make_spec(
            session,
            f"SOP.02.{segment}",
            [
                _spec_item("含量均匀度", "SOP.03.5214"),
                _spec_item("含量测定", "SOP.03.5216"),
            ],
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac,
            product["id"],
            code=f"HAF-{segment}-001",
            items=[{"name_cn": "含量"}],
        )
        stub = _stub_ai(monkeypatch, {"items": []})
        proposal = await _align(ac, standard["id"])

    monkeypatch.undo()
    rows = _by_name(proposal)
    assert len(stub.documents) == 1
    assert rows["含量"]["method_codes"] is None
    assert rows["含量"]["source"] is None


async def test_english_name_is_the_fallback() -> None:
    """中文名对不上时用英文名对（客户标准与质量标准的中文译名可能不同）。"""
    async with _client() as (ac, session):
        segment = _segment()
        await _make_spec(
            session,
            f"SOP.02.{segment}",
            [_spec_item("澄清度", "SOP.03.5216", name_en="Clarity")],
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac,
            product["id"],
            code=f"HAF-{segment}-001",
            items=[{"name_cn": "溶液澄清度", "name_en": "Clarity"}],
        )
        proposal = await _align(ac, standard["id"])

    [row] = proposal["rows"]
    assert row["method_codes"] == ["SOP.03.5216"]
    assert row["source"] == "name"


# ───────────────────────── 对齐提案：名字对不上的交给模型 ─────────────────────────


async def test_model_fills_the_rows_names_cannot_reach() -> None:
    """名字对不上的交给模型：带大类的「微生物限度(需氧菌总数)」对到「需氧菌总数」。

    模型只收到对不上的项目和还没被认领的质量标准行；它给的行号不在清单里的不算数，
    对不上、编出来的行号都保持未填。
    """
    monkeypatch = pytest.MonkeyPatch()

    async with _client() as (ac, session):
        segment = _segment()
        await _make_spec(
            session,
            f"SOP.02.{segment}",
            [
                _spec_item("鉴别-紫外", "SOP.03.5268", row_no=1),
                _spec_item("需氧菌总数", "SOP.03.5225", row_no=4),
                _spec_item("硫酸灰分", "SOP.03.5222", row_no=5),
            ],
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac,
            product["id"],
            code=f"HAF-{segment}-004",
            items=[
                {"name_cn": "鉴别-紫外"},
                {"name_cn": "微生物限度(需氧菌总数)", "spec_text": "≤1000CFU/g"},
                {"name_cn": "炽灼残渣", "spec_text": "≤0.1%"},
            ],
        )
        # 第 1 项（带大类）对到 row 4；第 2 项给了一个清单里没有的行号
        stub = _stub_ai(
            monkeypatch, {"items": [{"i": 0, "rows": [4]}, {"i": 1, "rows": [999]}]}
        )
        proposal = await _align(ac, standard["id"])

    monkeypatch.undo()
    rows = _by_name(proposal)
    assert rows["鉴别-紫外"]["method_codes"] == ["SOP.03.5268"]
    assert rows["鉴别-紫外"]["source"] == "name"
    assert rows["微生物限度(需氧菌总数)"]["method_codes"] == ["SOP.03.5225"]
    assert rows["微生物限度(需氧菌总数)"]["source"] == "ai"
    # 页面能看出模型是按质量标准里的哪一行对的
    assert rows["微生物限度(需氧菌总数)"]["spec_names"] == ["需氧菌总数"]
    assert rows["炽灼残渣"]["method_codes"] is None
    assert rows["炽灼残渣"]["source"] is None
    assert (proposal["name_matched"], proposal["ai_matched"]) == (1, 1)
    # 模型只看到对不下的两项，和还没被「鉴别-紫外」认领的两行
    [document] = stub.documents
    assert [item["name_cn"] for item in document["coa_items"]] == [
        "微生物限度(需氧菌总数)",
        "炽灼残渣",
    ]
    assert [row["row"] for row in document["spec_items"]] == [4, 5]


async def test_one_coa_row_can_map_to_several_spec_rows() -> None:
    """COA 一行「鉴别」对质量标准三行：模型把三行都列出来，三个方法编号都给。"""
    monkeypatch = pytest.MonkeyPatch()

    async with _client() as (ac, session):
        segment = _segment()
        await _make_spec(
            session,
            f"SOP.02.{segment}",
            [
                _spec_item("鉴别-紫外", "SOP.03.5268", row_no=1),
                _spec_item("鉴别-红外", "SOP.03.5228", row_no=2),
                _spec_item("鉴别-氯化物", "SOP.03.5269", row_no=3),
            ],
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac, product["id"], code=f"HAF-{segment}-004", items=[{"name_cn": "鉴别"}]
        )
        _stub_ai(monkeypatch, {"items": [{"i": 0, "rows": [1, 2, 3]}]})
        proposal = await _align(ac, standard["id"])

    monkeypatch.undo()
    [row] = proposal["rows"]
    assert row["method_codes"] == ["SOP.03.5268", "SOP.03.5228", "SOP.03.5269"]
    assert row["spec_names"] == ["鉴别-紫外", "鉴别-红外", "鉴别-氯化物"]


async def test_alignment_fails_cleanly_when_the_model_errors() -> None:
    """模型出错、输出不是要的形状：给 502 让人重试，不写库、不报 500。"""
    monkeypatch = pytest.MonkeyPatch()

    async with _client() as (ac, session):
        segment = _segment()
        await _make_spec(
            session, f"SOP.02.{segment}", [_spec_item("需氧菌总数", "SOP.03.5225")]
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac,
            product["id"],
            code=f"HAF-{segment}-001",
            items=[{"name_cn": "微生物限度(需氧菌总数)"}],
        )
        _stub_ai(monkeypatch, RuntimeError("boom"), {"unexpected": []})
        failed = await _align(ac, standard["id"], expect=502)
        # 输出里没有 items 数组：同样按失败处理
        _stub_ai(monkeypatch, {"unexpected": []})
        await _align(ac, standard["id"], expect=502)
        stored = await _methods(ac, standard["id"])

    monkeypatch.undo()
    assert "AI 对齐失败" in failed["message"]
    assert stored["rows"][0]["method_codes"] is None


async def test_alignment_needs_ai_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AI 没配置：对齐返回 503（部署问题），按名字能对上的部分也不出提案。"""
    async with _client() as (ac, session):
        segment = _segment()
        await _make_spec(
            session, f"SOP.02.{segment}", [_spec_item("pH", "SOP.03.5218")]
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac, product["id"], code=f"HAF-{segment}-001", items=[{"name_cn": "pH"}]
        )
        monkeypatch.setattr(
            spec_methods,
            "get_settings",
            lambda: SimpleNamespace(QA_AI_ENABLED=False, QA_AI_API_KEY=None),
        )
        failed = await _align(ac, standard["id"], expect=503)

    assert "AI" in failed["message"]


# ───────────────────────── 保存与读取 ─────────────────────────


async def test_save_stores_codes_and_reads_them_back_without_the_model() -> None:
    """保存后各项目带上方法编号，读取不再调模型；编号规整（转大写、去重、去空串），只动载荷里的项目。"""
    monkeypatch = pytest.MonkeyPatch()

    async with _client() as (ac, session):
        segment = _segment()
        spec = await _make_spec(
            session,
            f"SOP.02.{segment}",
            [_spec_item("外观", "SOP.03.5214"), _spec_item("水分", "SOP.03.5219")],
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac,
            product["id"],
            code=f"HAF-{segment}-001",
            items=[{"name_cn": "外观"}, {"name_cn": "水分"}],
        )
        outer, water = standard["items"]
        _stub_ai(monkeypatch)
        saved = await _save(
            ac,
            standard["id"],
            {outer["id"]: ["sop.03.5214", "SOP.03.5214", ""]},
            spec_version_id=str(spec.current_version_id),
        )
        read_back = await _methods(ac, standard["id"])
        detail = _data(await ac.get(f"{BASE}/coa/standards/{standard['id']}"))

    monkeypatch.undo()
    rows = _by_name(read_back)
    assert rows["外观"]["method_codes"] == ["SOP.03.5214"]
    assert rows["水分"]["method_codes"] is None
    assert read_back["method_spec_version_id"] == str(spec.current_version_id)
    assert read_back["method_spec_version_label"] == "010"
    assert read_back["stale"] is False
    # 质量标准现行版本里出现过的编号一并列出，手工填写时当候选
    assert read_back["method_codes"] == ["SOP.03.5214", "SOP.03.5219"]
    assert saved["rows"] == read_back["rows"]
    assert detail["items"][0]["method_codes"] == ["SOP.03.5214"]


async def test_save_can_be_purely_manual_without_a_spec_version() -> None:
    """没有质量标准也能手工填：不传质量标准版本，照样存下来。"""
    async with _client() as (ac, session):
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac, product["id"], code="HAF-ALKEM-002", items=[{"name_cn": "pH"}]
        )
        saved = await _save(
            ac,
            standard["id"],
            {standard["items"][0]["id"]: ["SOP.03.5218"]},
            spec_version_id=None,
        )

    assert saved["rows"][0]["method_codes"] == ["SOP.03.5218"]
    assert saved["method_spec_version_label"] is None and saved["stale"] is False


async def test_save_rejects_foreign_items_and_unknown_versions() -> None:
    """保存只认本标准里的项目、存在的质量标准版本；被拒时什么都不写。"""
    async with _client() as (ac, session):
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac, product["id"], code="HAF-ALKEM-002", items=[{"name_cn": "pH"}]
        )
        _error(
            await ac.put(
                f"{BASE}/coa/standards/{standard['id']}/spec-methods",
                json={
                    "spec_version_id": str(uuid.uuid4()),
                    "items": [
                        {
                            "item_id": standard["items"][0]["id"],
                            "method_codes": ["SOP.03.5218"],
                        }
                    ],
                },
            ),
            expect=422,
        )
        _error(
            await ac.put(
                f"{BASE}/coa/standards/{standard['id']}/spec-methods",
                json={
                    "spec_version_id": None,
                    "items": [
                        {"item_id": str(uuid.uuid4()), "method_codes": ["SOP.03.5218"]}
                    ],
                },
            ),
            expect=422,
        )
        stored = await _methods(ac, standard["id"])

    assert stored["rows"][0]["method_codes"] is None


async def test_stale_is_flagged_when_the_spec_gets_a_new_current_version() -> None:
    """对齐之后质量标准换了现行版本：读取时标出来，存下的编号是按旧版本填的。"""
    async with _client() as (ac, session):
        segment = _segment()
        spec = await _make_spec(
            session, f"SOP.02.{segment}", [_spec_item("pH", "SOP.03.5218")]
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac, product["id"], code=f"HAF-{segment}-001", items=[{"name_cn": "pH"}]
        )
        await _save(
            ac,
            standard["id"],
            {standard["items"][0]["id"]: ["SOP.03.5218"]},
            spec_version_id=str(spec.current_version_id),
        )
        before = await _methods(ac, standard["id"])

        # 一份台账只能有一个现行版本：旧的先退成历史版本
        previous = await session.get(DocumentVersion, spec.current_version_id)
        previous.status = VersionStatus.HISTORY.value
        await session.flush()
        newer = DocumentVersion(
            document_id=spec.id,
            version_label="011",
            version_sequence=2,
            approved_declared=True,
            status=VersionStatus.CURRENT.value,
            structured_data={
                "kind": "specification",
                "schema_version": 1,
                "file": {},
                "product": {},
                "items": [_spec_item("pH", "SOP.03.5299")],
            },
        )
        session.add(newer)
        await session.flush()
        spec.current_version_id = newer.id
        await session.flush()
        after = await _methods(ac, standard["id"])

    assert before["stale"] is False
    assert after["stale"] is True
    # 存下的值不动，页面上同时能看到新版本里现在是哪个编号
    assert after["rows"][0]["method_codes"] == ["SOP.03.5218"]
    assert after["method_spec_version_label"] == "010"
    assert after["spec_document"]["version_label"] == "011"
    assert after["method_codes"] == ["SOP.03.5299"]


# ───────────────────────── 定位质量标准 ─────────────────────────


async def test_auto_match_needs_exactly_one_ledger_in_the_segment() -> None:
    """按标准码的 4 位数字段自动定位质量标准：命中两份就不猜，列出候选交人选。"""
    async with _client() as (ac, session):
        segment = _segment()
        await _make_spec(
            session, f"SOP.02.{segment}", [_spec_item("pH", "SOP.03.5218")]
        )
        await _make_spec(
            session, f"SOP.02.{segment}-EU", [_spec_item("pH", "SOP.03.5218")]
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac, product["id"], code=f"HAF-{segment}-001", items=[{"name_cn": "pH"}]
        )
        ambiguous = await _methods(ac, standard["id"])
        rejected = await ac.post(
            f"{BASE}/coa/standards/{standard['id']}/spec-methods/align"
        )

        other = await _mk_standard(
            ac, product["id"], code="HAF-ALKEM-002", items=[{"name_cn": "pH"}]
        )
        no_segment = await _methods(ac, other["id"])

    assert ambiguous["reason"] == "no_match"
    assert ambiguous["spec_document"] is None
    assert sorted(c["document_no"] for c in ambiguous["candidates"]) == sorted(
        [f"SOP.02.{segment}", f"SOP.02.{segment}-EU"]
    )
    assert ambiguous["rows"][0]["method_codes"] is None
    # 没定到质量标准就不能对齐
    assert rejected.status_code == 422

    # 标准码里没有 4 位数字段：候选是全部可选的质量标准
    assert no_segment["reason"] == "no_match"
    assert f"SOP.02.{segment}" in {c["document_no"] for c in no_segment["candidates"]}


async def test_manual_link_wins_and_null_clears_it() -> None:
    """手工指定的质量标准优先于编号段自动匹配；传 null 清除后回到自动匹配。"""
    async with _client() as (ac, session):
        segment = _segment()
        await _make_spec(
            session, f"SOP.02.{segment}", [_spec_item("pH", "SOP.03.5218")]
        )
        manual = await _make_spec(
            session, "SOP.02.MANUAL", [_spec_item("pH", "SOP.03.9999")]
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac, product["id"], code=f"HAF-{segment}-001", items=[{"name_cn": "pH"}]
        )
        automatic = await _align(ac, standard["id"])

        linked = _data(
            await ac.patch(
                f"{BASE}/coa/standards/{standard['id']}",
                json={"spec_document_id": str(manual.id)},
            )
        )
        overridden = await _align(ac, standard["id"])

        _data(
            await ac.patch(
                f"{BASE}/coa/standards/{standard['id']}",
                json={"spec_document_id": None},
            )
        )
        restored = await _methods(ac, standard["id"])

    assert automatic["spec_document"]["document_no"] == f"SOP.02.{segment}"
    assert linked["spec_document_id"] == str(manual.id)
    assert overridden["spec_document"]["matched_by"] == "manual"
    assert overridden["rows"][0]["method_codes"] == ["SOP.03.9999"]
    assert restored["spec_document_id"] is None
    assert restored["spec_document"]["document_no"] == f"SOP.02.{segment}"


async def test_manual_link_must_be_an_active_specification_ledger() -> None:
    """手工指定只接受启用的「质量标准」类型台账：其他类型、已停用、不存在的都 422，且不改原值。"""
    async with _client() as (ac, session):
        segment = _segment()
        automatic = await _make_spec(
            session, f"SOP.02.{segment}", [_spec_item("pH", "SOP.03.5218")]
        )
        other_type = DocumentType(code=_uniq("AI-OTHER-"), name="其他类型")
        session.add(other_type)
        await session.flush()
        other_doc = await _make_document(session, "SOP.99.OTHER", doc_type=other_type)
        inactive = await _make_spec(
            session,
            "SOP.99.INACTIVE",
            [_spec_item("pH", "SOP.03.5218")],
            status="inactive",
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac, product["id"], code=f"HAF-{segment}-001", items=[{"name_cn": "pH"}]
        )
        responses = []
        for bad_id in (str(other_doc.id), str(inactive.id), str(uuid.uuid4())):
            responses.append(
                await ac.patch(
                    f"{BASE}/coa/standards/{standard['id']}",
                    json={"spec_document_id": bad_id},
                )
            )
        detail = _data(await ac.get(f"{BASE}/coa/standards/{standard['id']}"))

    assert [resp.status_code for resp in responses] == [422, 422, 422]
    assert "质量标准" in responses[0].json()["message"]
    assert detail["spec_document_id"] is None  # 被拒的几次都没写进去
    assert automatic.current_version_id is not None


async def test_inactive_manual_spec_is_not_used_after_link() -> None:
    """手工指定的质量标准事后被停用时，不能再拿它对齐；页面要回到 manual_missing。"""
    async with _client() as (ac, session):
        segment = _segment()
        spec = await _make_spec(
            session, f"SOP.02.{segment}", [_spec_item("pH", "SOP.03.5218")]
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac, product["id"], code=f"HAF-{segment}-001", items=[{"name_cn": "pH"}]
        )
        _data(
            await ac.patch(
                f"{BASE}/coa/standards/{standard['id']}",
                json={"spec_document_id": str(spec.id)},
            )
        )
        spec.status = "inactive"
        await session.flush()

        methods = await _methods(ac, standard["id"])
        rejected = await ac.post(
            f"{BASE}/coa/standards/{standard['id']}/spec-methods/align"
        )

    assert methods["reason"] == "manual_missing"
    assert methods["spec_document"] is None
    assert rejected.status_code == 422


async def test_reasons_explain_why_methods_are_missing() -> None:
    """没有检验方法可对时说明原因：手工指定的台账已删 / 没有当前版本 / 当前版本没导入结构；对齐一律 422。"""
    async with _client() as (ac, session):
        segment = _segment()
        product = await _mk_product(ac)

        deleted = await _make_spec(
            session, f"SOP.02.{segment}D", [_spec_item("pH", "SOP.03.5218")]
        )
        no_current = await _make_spec(
            session, f"SOP.02.{segment}N", [_spec_item("pH", "SOP.03.5218")]
        )
        no_data = await _make_spec(session, f"SOP.02.{segment}E", None)

        standard = await _mk_standard(
            ac, product["id"], code=f"HAF-{segment}-001", items=[{"name_cn": "pH"}]
        )
        results = {}
        rejections = {}
        for label, document in (
            ("deleted", deleted),
            ("no_current", no_current),
            ("no_data", no_data),
        ):
            # 先指定得上去（指定时不要求已有当前版本或结构），再让台账出问题
            _data(
                await ac.patch(
                    f"{BASE}/coa/standards/{standard['id']}",
                    json={"spec_document_id": str(document.id)},
                )
            )
            if label == "deleted":
                document.is_deleted = True
            elif label == "no_current":
                document.current_version_id = None
            await session.flush()
            results[label] = await _methods(ac, standard["id"])
            rejections[label] = _error(
                await ac.post(
                    f"{BASE}/coa/standards/{standard['id']}/spec-methods/align"
                ),
                expect=422,
            )

    assert results["deleted"]["reason"] == "manual_missing"
    assert results["deleted"]["spec_document"] is None
    assert results["no_current"]["reason"] == "no_current_version"
    assert results["no_current"]["spec_document"]["version_label"] is None
    assert results["no_data"]["reason"] == "no_structured_data"
    assert results["no_data"]["spec_document"]["version_label"] == "010"
    assert all(result["rows"][0]["method_codes"] is None for result in results.values())
    assert "已不存在" in rejections["deleted"]["message"]
    assert "现行版本" in rejections["no_current"]["message"]
    assert "导入检验项目" in rejections["no_data"]["message"]


async def test_spec_documents_lists_ledgers_ready_for_linking() -> None:
    """可选清单只列启用且已设当前版本的质量标准，并标出当前版本有没有结构化数据。"""
    async with _client() as (ac, session):
        segment = _segment()
        await _make_spec(
            session, f"SOP.02.{segment}A", [_spec_item("pH", "SOP.03.5218")]
        )
        await _make_spec(session, f"SOP.02.{segment}B", None)
        no_current = await _make_spec(
            session, f"SOP.02.{segment}C", [_spec_item("pH", "SOP.03.5218")]
        )
        no_current.current_version_id = None
        await _make_spec(
            session,
            f"SOP.02.{segment}I",
            [_spec_item("pH", "SOP.03.5218")],
            status="inactive",
        )
        listing = _data(await ac.get(f"{BASE}/coa/spec-documents"))

    by_no = {row["document_no"]: row for row in listing}
    assert f"SOP.02.{segment}A" in by_no and f"SOP.02.{segment}B" in by_no
    assert f"SOP.02.{segment}C" not in by_no and f"SOP.02.{segment}I" not in by_no
    assert by_no[f"SOP.02.{segment}A"]["has_structured_data"] is True
    assert by_no[f"SOP.02.{segment}A"]["current_version_label"] == "010"
    assert by_no[f"SOP.02.{segment}B"]["has_structured_data"] is False


# ───────────────────────── 权限 ─────────────────────────


async def test_reading_needs_coa_read_and_writing_needs_coa_manage() -> None:
    """查询走 COA 读权限；对齐和保存要 COA 配置权限——只有读权限、或只有别的域的权限都 403。"""
    granted = {"qa:coa:read", "qa:coa:manage"}
    async with _client(perms=granted) as (ac, session):
        segment = _segment()
        await _make_spec(
            session, f"SOP.02.{segment}", [_spec_item("pH", "SOP.03.5218")]
        )
        product = await _mk_product(ac)
        standard = await _mk_standard(
            ac, product["id"], code=f"HAF-{segment}-001", items=[{"name_cn": "pH"}]
        )
        # 数据建好后收走配置权限，只剩读权限
        granted.clear()
        granted.add("qa:coa:read")
        listing = await ac.get(f"{BASE}/coa/spec-documents")
        methods = await ac.get(f"{BASE}/coa/standards/{standard['id']}/spec-methods")
        align = await ac.post(
            f"{BASE}/coa/standards/{standard['id']}/spec-methods/align"
        )
        save = await ac.put(
            f"{BASE}/coa/standards/{standard['id']}/spec-methods",
            json={
                "spec_version_id": None,
                "items": [{"item_id": standard["items"][0]["id"], "method_codes": []}],
            },
        )

    async with _client(perms={"qa:deviation:read"}) as (ac, _session):
        other_domain = await ac.get(f"{BASE}/coa/standards/{uuid.uuid4()}/spec-methods")

    assert listing.status_code == 200 and methods.status_code == 200
    assert align.status_code == 403 and save.status_code == 403
    assert other_domain.status_code == 403
