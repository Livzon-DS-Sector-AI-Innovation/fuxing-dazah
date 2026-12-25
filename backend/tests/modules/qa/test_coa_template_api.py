"""COA 模板标注与回填的 API 链路：上传模板 → AI 标注提案（打桩）→ 人工确认保存
→ 预检 → 生成 docx。

沿用 test_coa_api 的 harness（权限打桩、每个 ``_client`` 块独占一个最终回滚的
会话——同一条用例里建的数据要在同一个块里用完）；模板用
_coa_template_builder 现搭；AI 调用整体打桩（``template_bind.annotate._chat_json``），
文件存储换成内存字典，不往开发环境上传目录里落测试文件。
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from collections.abc import Sequence
from typing import Any
from urllib.parse import unquote
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select

from app.core import time as app_time
from app.modules.qa import file_service
from app.modules.qa.models import CoaRenderRecord
from app.modules.qa.service.coa import template_bind
from app.modules.qa.service.coa.template_address import TemplateDoc, flat_text
from app.modules.qa.service.coa.template_bind import annotate as template_annotate
from tests.modules.qa._coa_template_builder import build_template
from tests.modules.qa.test_coa_api import (
    ISSUE,
    MANAGE,
    READ,
    _client,
    _mk_product,
    _mk_standard,
    _uniq,
)

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
AUDIT = {"qa:audit:read"}  # 读操作日志要审计读权限
ITEMS = [
    {"name_cn": "水分", "name_en": "Water", "value_type": "number", "unit": "%", "spec_text": "≤5.0%", "spec_max": 5.0},
    {"name_cn": "杂质A-RRT约0.76", "name_en": "Impurity A (RRT 0.76)", "value_type": "number", "unit": "%", "spec_text": "≤3.0%", "spec_max": 3.0},
    {"name_cn": "杂质C-RRT约1.86", "name_en": "Impurity C (RRT 1.86)", "value_type": "number", "unit": "%", "spec_text": "≤1.0%", "spec_max": 1.0},
]
BATCH_FIELDS = [
    {"key": "mfg_date", "label_cn": "生产日期", "label_en": "Mfg. Date", "field_type": "date"},
    {"key": "exp_date", "label_cn": "有效期", "label_en": "Exp. Date", "field_type": "date"},
    {"key": "packaging", "label_cn": "包装规格", "label_en": "Packaging", "field_type": "text"},
]
# 仿真模板结论行里写的那一句，和人工填的「不符合」用语
CONCLUSION_SENTENCE = "本品符合企业内控标准。"
CONCLUSION_NEGATIVE = "本品不符合企业内控标准。"



@pytest.fixture
def memory_storage(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """模板文件存进内存字典：存储、读取、清理三个入口一起换掉。"""
    store: dict[str, bytes] = {}

    def _store(filename: str | None, content_type: str | None, data: bytes) -> file_service.StoredFile:
        safe_name, extension, mime = file_service.validate_file(filename, content_type, data)
        key = f"documents/{uuid4().hex}.{extension}"
        store[key] = data
        return file_service.StoredFile(
            key=key,
            original_filename=safe_name,
            extension=extension,
            mime_type=mime,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
        )

    def _read(key: str) -> tuple[bytes, str] | None:
        return (store[key], DOCX_MIME) if key in store else None

    def _cleanup(stored: Any) -> None:
        store.pop(stored if isinstance(stored, str) else stored.key, None)

    monkeypatch.setattr(file_service, "store_file", _store)
    monkeypatch.setattr(file_service, "read_file", _read)
    monkeypatch.setattr(file_service, "cleanup_stored_file", _cleanup)
    return store


@pytest.fixture
def stub_annotation(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """AI 标注打桩：返回「模型标对了」的结果，并记下发给模型的提示词。"""
    prompts: list[str] = []

    async def _fake(prompt: str) -> dict[str, Any]:
        prompts.append(prompt)
        return {"bindings": [dict(b) for b in _STUB_BINDINGS], "unmapped": []}

    monkeypatch.setattr(template_annotate, "_chat_json", _fake)
    return prompts


def _conclusion_stub(lines: Sequence[str]) -> Any:
    """AI 标注打桩（模板带结论行）：标准结果之外，把结论位绑到结论句格的第一段。
    模板要用 ``build_template(conclusion=lines)`` 传。"""

    async def _fake(prompt: str) -> dict[str, Any]:
        return {
            "bindings": [
                *[dict(b) for b in _STUB_BINDINGS],
                {
                    "field": "batch:conclusion",
                    "slots": [{"id": "T1.R5.G2.p0", "sample": lines[0] if lines else ""}],
                },
            ],
            "unmapped": [],
        }

    return _fake


@pytest.fixture
def stub_conclusion_annotation(monkeypatch: pytest.MonkeyPatch) -> None:
    """AI 标注打桩（模板带一句结论）：标准结果之外，把结论位绑到结论句格的第一段。"""
    monkeypatch.setattr(template_annotate, "_chat_json", _conclusion_stub([CONCLUSION_SENTENCE]))


async def _bound_standard_with_conclusion(
    ac: AsyncClient, *, negative: str = CONCLUSION_NEGATIVE
) -> dict[str, Any]:
    """建标准 → 传带结论行的模板 → 标注（含结论位）→ 填好两句用语后确认保存。"""
    standard = await _standard_matching_template(ac)
    assert (await _upload(ac, standard["id"], conclusion=[CONCLUSION_SENTENCE])).status_code == 200
    proposal = await _annotate(ac, standard["id"])
    assert _conclusion_row(proposal)["bound"] is True
    saved = await _save_binding(ac, standard["id"], proposal, wordings=(CONCLUSION_SENTENCE, negative))
    assert saved.status_code == 200, saved.text
    return _check(await ac.get(f"/api/v1/qa/coa/standards/{standard['id']}"))


def _report_values(standard: dict[str, Any], water: float | str) -> list[dict[str, Any]]:
    """三个项目的登记值：水分按参数给（数值或带比较符的文字），其余两项在限度内。"""
    by_name = {i["name_cn"]: i["id"] for i in standard["items"]}
    water_value: dict[str, Any] = (
        {"item_id": by_name["水分"], "value_num": water, "value_text": str(water)}
        if isinstance(water, float)
        else {"item_id": by_name["水分"], "value_num": None, "value_text": water}
    )
    return [
        water_value,
        {"item_id": by_name["杂质A-RRT约0.76"], "value_num": 0.2, "value_text": "0.2"},
        {"item_id": by_name["杂质C-RRT约1.86"], "value_num": 0.06, "value_text": "0.06"},
    ]


def _conclusion_lines(docx: bytes) -> list[str]:
    return [p.text for p in TemplateDoc(docx).cell_paragraphs("T1.R5.G2.p0")]


def _reason(blocking: dict[str, Any]) -> Any:
    """拦截项的结论原因；别的拦截项原样返回类型，方便一眼看出多了别的东西。"""
    return blocking["reason"] if blocking["kind"] == "conclusion" else blocking["kind"]


async def _standard_matching_template(ac: AsyncClient) -> dict[str, Any]:
    """产品默认批次字段带上生产日期/有效期/包装规格，标准的三个项目对应模板的三行。

    另放一个键叫 storage_conditions、标签「储存条件」的字段：真实产品里就是这样配的，
    它按设计不回填，不该出现在可标注的字段里。
    """
    product = await _mk_product(ac)
    resp = await ac.put(
        f"/api/v1/qa/coa/products/{product['id']}/fields",
        json={
            "fields": [
                *BATCH_FIELDS,
                {"key": "storage_conditions", "label_cn": "储存条件", "label_en": "Storage", "field_type": "text"},
            ]
        },
    )
    assert resp.status_code == 200, resp.text
    return await _mk_standard(ac, product["id"], items=ITEMS)


async def _upload(ac: AsyncClient, standard_id: str | UUID, **options: Any) -> Response:
    return await ac.put(
        f"/api/v1/qa/coa/standards/{standard_id}/template",
        files={"file": ("coa-template.docx", build_template(**options), DOCX_MIME)},
    )


async def _annotate(ac: AsyncClient, standard_id: str) -> dict[str, Any]:
    resp = await ac.post(f"/api/v1/qa/coa/standards/{standard_id}/template/annotate")
    assert resp.status_code == 200, resp.text
    return _check(resp)


def _binding_payload(
    proposal: dict[str, Any],
    *,
    static: list[str] | None = None,
    wordings: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """前端「确认标注并保存」时提交的内容：地址与格式规则（原位替换的带上原文）。

    wordings=（符合用语, 不符合用语）覆盖提案里的两句结论用语。
    """
    positive = proposal.get("conclusion_positive", "")
    negative = proposal.get("conclusion_negative", "")
    if wordings is not None:
        positive, negative = wordings
    return {
        "fields": [
            {
                "field": row["field"],
                "required": row["required"],
                "slots": [
                    {"sid": s["sid"], "fmt": s["fmt"], **({"sample": s["sample"]} if s["mode"] == "inplace" else {})}
                    for s in row["slots"]
                ],
            }
            for row in proposal["fields"]
            if row["slots"]
        ],
        "static_slots": sorted({*proposal.get("static_slots", []), *(r["sid"] for r in proposal["residue"])})
        if static is None
        else static,
        "verdicts": proposal["verdicts"],
        "conclusion_positive": positive,
        "conclusion_negative": negative,
    }


async def _save_binding(
    ac: AsyncClient, standard_id: str, proposal: dict[str, Any], **options: Any
) -> Response:
    return await ac.put(
        f"/api/v1/qa/coa/standards/{standard_id}/template/binding",
        json=_binding_payload(proposal, **options),
    )


async def _bound_standard(ac: AsyncClient) -> dict[str, Any]:
    """建标准 → 传模板 → 标注 → 确认保存。返回标准详情。"""
    standard = await _standard_matching_template(ac)
    assert (await _upload(ac, standard["id"])).status_code == 200
    saved = await _save_binding(ac, standard["id"], await _annotate(ac, standard["id"]))
    assert saved.status_code == 200, saved.text
    return _check(await ac.get(f"/api/v1/qa/coa/standards/{standard['id']}"))


async def _get_template(ac: AsyncClient, standard_id: str) -> dict[str, Any]:
    return _check(await ac.get(f"/api/v1/qa/coa/standards/{standard_id}/template"))


async def _report(
    ac: AsyncClient,
    standard: dict[str, Any],
    *,
    include: tuple[str, ...] = ("水分", "杂质A-RRT约0.76", "杂质C-RRT约1.86"),
    **overrides: Any,
) -> dict[str, Any]:
    """登记一份报告：三个项目各给值，可按名去掉；批次头字段默认齐全。"""
    by_name = {i["name_cn"]: i for i in standard["items"]}
    results = {"水分": 1.5, "杂质A-RRT约0.76": 0.2, "杂质C-RRT约1.86": 0.06}
    payload: dict[str, Any] = {
        "product_id": standard["product_id"],
        "standard_id": standard["id"],
        "batch_no": _uniq("HAF2607"),
        "serial_no": _uniq("26"),
        "mfg_date": "2026-07-30",
        "exp_date": "2028-07-29",
        "packaging": "6kg/Tin",
        "values": [
            {"item_id": by_name[name]["id"], "value_num": value, "value_text": str(value)}
            for name, value in results.items()
            if name in include
        ],
    }
    payload.update(overrides)
    resp = await ac.post("/api/v1/qa/coa/reports", json=payload)
    assert resp.status_code == 201, resp.text
    return _check(resp)


def _check(response: Response) -> dict[str, Any]:
    data: dict[str, Any] = response.json()["data"]
    return data


async def _serial_base(ac: AsyncClient) -> int:
    """今天全产品已用到的最大序号；共享开发库可能已有占号，写死 01 的断言会挂。"""
    current = _check(await ac.get("/api/v1/qa/coa/serial/current"))["current"]
    return int(current[6:]) if current else 0


# 「模型标对了」的绑定：每个字段落在它该在的位置
_STUB_BINDINGS: list[dict[str, Any]] = [
    {"field": "batch:serial_no", "slots": [{"id": "P1", "sample": "26081215"}]},
    {"field": "batch:batch_no", "slots": [{"id": "T0.R0.G1.p0", "sample": "HAF2607001A"}]},
    {"field": "batch:mfg_date", "slots": [{"id": "T0.R0.G3.p0", "sample": "2026.07.29"}]},
    {"field": "batch:packaging", "slots": [{"id": "T0.R1.G1.p0", "sample": "5kg/Tin"}]},
    {"field": "batch:exp_date", "slots": [{"id": "T0.R1.G3.p0", "sample": "2028.07.28"}]},
    {"field": "item:1", "slots": [{"id": "T1.R2.G3.p0", "sample": "0.63%"}]},
    {"field": "item:2", "slots": [{"id": "T1.R3.G3.p0", "sample": "0.23%"}]},
    {"field": "item:3", "slots": [{"id": "T1.R4.G3.p0", "sample": "0.05%"}]},
]


def _conclusion_row(view: dict[str, Any]) -> dict[str, Any]:
    return next(f for f in view["fields"] if f["field"] == "batch:conclusion")


class TestTemplateUpload:
    async def test_upload_requires_manage(self, memory_storage: dict[str, bytes]) -> None:
        async with _client(READ) as (ac, _):
            assert (await _upload(ac, uuid4())).status_code == 403
            assert memory_storage == {}

    async def test_only_docx_is_accepted(self, memory_storage: dict[str, bytes]) -> None:
        async with _client(MANAGE) as (ac, _):
            standard = await _standard_matching_template(ac)
            url = f"/api/v1/qa/coa/standards/{standard['id']}/template"
            legacy = await ac.put(url, files={"file": ("old.doc", b"\xd0\xcf\x11\xe0", "application/msword")})
            assert legacy.status_code == 400 and ".docx" in legacy.json()["message"]
            # 是 zip 但不是 docx（加密文档另存后常见）：魔数校验放行，解析时才拦下
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as archive:
                archive.writestr("hello.txt", "not a word document")
            broken = await ac.put(url, files={"file": ("encrypted.docx", buf.getvalue(), DOCX_MIME)})
            assert broken.status_code == 400 and "损坏" in broken.json()["message"]
            assert memory_storage == {}  # 校验没过就不落文件

    async def test_uploaded_template_is_addressable_but_unbound(self, memory_storage: dict[str, bytes]) -> None:
        async with _client(MANAGE) as (ac, _):
            standard = await _standard_matching_template(ac)
            assert standard["template_status"] == "none"
            data = _check(await _upload(ac, standard["id"]))
            assert data["template"]["status"] == "unbound"
            assert data["template"]["filename"] == "coa-template.docx"
            assert data["binding"] is None
            tables = [b for section in data["grid"] for b in section["blocks"] if b["type"] == "table"]
            assert [t["sid"] for t in tables] == ["T0", "T1"]
            assert data["result_columns"] == {"T1": 3}  # 结果列：表头写「结果」的那一列
            # 品名、储存条件不回填，不在字段清单里；结论位每份标准都带，排在最后
            assert [f["field"] for f in data["fields"] if f["kind"] == "batch"] == [
                "batch:batch_no", "batch:serial_no", "batch:mfg_date", "batch:exp_date", "batch:packaging",
                "batch:conclusion",
            ]
            listed = (await ac.get("/api/v1/qa/coa/standards", params={"product_id": standard["product_id"]})).json()["data"]
            assert next(s for s in listed if s["id"] == standard["id"])["template_status"] == "unbound"

    async def test_uploaded_template_downloads_unchanged(
        self, memory_storage: dict[str, bytes]
    ) -> None:
        """下载模板原件：拿到的是上传的那份文件（字节一致、docx 类型、原文件名）；只读权限就能下；
        没传过模板的标准下不了。"""
        data = build_template()
        async with _client(READ) as (ac, _):
            # 只读权限过得了权限门，才会走到业务层的「标准不存在」（权限不够是 403）
            resp = await ac.get(f"/api/v1/qa/coa/standards/{uuid4()}/template/file")
            assert resp.status_code == 404
        async with _client(MANAGE) as (ac, _):
            standard = await _standard_matching_template(ac)
            base = f"/api/v1/qa/coa/standards/{standard['id']}/template"
            missing = await ac.get(f"{base}/file")
            assert missing.status_code == 400 and "尚未上传" in missing.json()["message"]
            uploaded = await ac.put(base, files={"file": ("3205客户标准.docx", data, DOCX_MIME)})
            assert uploaded.status_code == 200, uploaded.text

            resp = await ac.get(f"{base}/file")
            assert resp.status_code == 200
            assert resp.content == data
            assert resp.headers["content-type"].startswith(DOCX_MIME)
            # 中文文件名走 filename*，存下来还是上传时的名字
            assert resp.headers["content-disposition"].startswith("attachment;")
            encoded = resp.headers["content-disposition"].split("filename*=UTF-8''", 1)[1]
            assert unquote(encoded) == "3205客户标准.docx"


class TestAnnotate:
    async def test_annotate_is_a_proposal_and_is_not_saved(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        async with _client(MANAGE) as (ac, _):
            standard = await _standard_matching_template(ac)
            await _upload(ac, standard["id"])
            proposal = await _annotate(ac, standard["id"])
            assert proposal["needs_review"] == 0 and proposal["problems"] == []
            assert [r["sid"] for r in proposal["residue"]] == ["T1.R1.G3.p0"]  # 写死的「符合规定Conform」
            water = next(f for f in proposal["fields"] if f["label_cn"] == "水分")
            assert water["slots"][0]["fmt"] == {"kind": "number", "decimals": 2, "suffix": "%"}
            # 发给模型的是带地址的模板 + 字段清单（项目按序号）
            assert "[T0.R0.G1.p0]HAF2607001A" in stub_annotation[0]
            assert "- item:1：检测项目「水分」，英文 Water，标准 ≤5.0%，单位 %" in stub_annotation[0]
            # 提案不落库：人工确认之前状态不变
            assert proposal["template"]["status"] == "unbound"
            current = await _get_template(ac, standard["id"])
            assert current["template"]["status"] == "unbound" and current["binding"] is None

    async def test_annotate_needs_manage_and_a_template(self, stub_annotation: list[str]) -> None:
        async with _client(READ) as (ac, _):
            resp = await ac.post(f"/api/v1/qa/coa/standards/{uuid4()}/template/annotate")
            assert resp.status_code == 403
        async with _client(MANAGE) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            resp = await ac.post(f"/api/v1/qa/coa/standards/{standard['id']}/template/annotate")
            assert resp.status_code == 400 and "尚未上传" in resp.json()["message"]

    async def test_model_errors_are_caught_before_a_human_looks(
        self, memory_storage: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """实测里出现过的两个模型错误：标题行流水号归给批号、值标到标准列。"""
        async with _client(MANAGE) as (ac, _):
            standard = await _standard_matching_template(ac)
            await _upload(ac, standard["id"])

            async def _wrong(prompt: str) -> dict[str, Any]:
                return {
                    "bindings": [
                        {"field": "batch:batch_no", "slots": [
                            {"id": "T0.R0.G1.p0", "sample": "HAF2607001A"}, {"id": "P1", "sample": "26081215"},
                        ]},
                        {"field": "item:1", "slots": [{"id": "T1.R2.G2.p0", "sample": ""}]},
                    ],
                    "unmapped": ["batch:serial_no"],
                }

            monkeypatch.setattr(template_annotate, "_chat_json", _wrong)
            proposal = await _annotate(ac, standard["id"])
            batch_no = next(f for f in proposal["fields"] if f["field"] == "batch:batch_no")
            assert batch_no["flags"] == ["inconsistent_values", "body_paragraph"]
            assert next(f for f in proposal["fields"] if f["field"] == "batch:serial_no")["flags"] == [
                "batch_unbound"
            ]
            water = next(f for f in proposal["fields"] if f["label_cn"] == "水分")
            assert water["slots"] == []
            assert any("不是空格" in problem for problem in proposal["problems"])


class TestSaveBinding:
    async def test_confirmed_binding_marks_standard_bound(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        async with _client(MANAGE) as (ac, _):
            standard = await _bound_standard(ac)
            assert standard["template_status"] == "bound"
            current = await _get_template(ac, standard["id"])
            assert current["template"]["status"] == "bound" and current["template"]["bound_at"]
            serial = next(f for f in current["binding"]["fields"] if f["field"] == "batch:serial_no")
            # 值夹在固定文字中间：保存的是要被替换的那段原文
            assert (serial["slots"][0]["mode"], serial["slots"][0]["sample"]) == ("inplace", "26081215")
            assert current["binding"]["static_slots"] == ["T1.R1.G3.p0"]

    async def test_unhandled_result_cells_block_saving(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        async with _client(MANAGE) as (ac, _):
            standard = await _standard_matching_template(ac)
            await _upload(ac, standard["id"])
            proposal = await _annotate(ac, standard["id"])
            resp = await _save_binding(ac, standard["id"], proposal, static=[])
            assert resp.status_code == 400
            assert "未处理的非空格子" in resp.json()["message"]
            assert [r["sid"] for r in resp.json()["detail"]] == ["T1.R1.G3.p0"]
            detail = (await ac.get(f"/api/v1/qa/coa/standards/{standard['id']}")).json()["data"]
            assert detail["template_status"] == "unbound"  # 没保存成功

    async def test_invalid_bindings_are_rejected(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        async with _client(MANAGE) as (ac, _):
            standard = await _standard_matching_template(ac)
            await _upload(ac, standard["id"])
            good = _binding_payload(await _annotate(ac, standard["id"]))
            url = f"/api/v1/qa/coa/standards/{standard['id']}/template/binding"
            percent = {"kind": "number", "decimals": 2, "suffix": "%"}
            cases = {
                "字段不在标准里": {**good, "fields": good["fields"] + [
                    {"field": f"item:{uuid4()}", "slots": [{"sid": "P2", "fmt": percent}]},
                ]},
                "地址不存在": {**good, "fields": [
                    {"field": "batch:batch_no", "slots": [{"sid": "T9.R9.G9.p0", "fmt": percent}]},
                ]},
                "同一格绑给两个字段": {**good, "fields": [
                    {"field": "batch:batch_no", "slots": [{"sid": "T0.R0.G1.p0", "fmt": percent}]},
                    {"field": "batch:serial_no", "slots": [{"sid": "T0.R0.G1.p0", "fmt": percent}]},
                ]},
                "同一格的多个段落": {**good, "fields": [
                    {"field": "batch:batch_no", "slots": [
                        {"sid": "T0.R0.G0.p0", "fmt": percent}, {"sid": "T0.R0.G0.p1", "fmt": percent},
                    ]},
                ]},
                "给的原文不在格子里": {**good, "fields": [
                    {"field": "batch:batch_no", "slots": [
                        {"sid": "T0.R0.G1.p0", "sample": "别的批号", "fmt": percent},
                    ]},
                ]},
            }
            for label, payload in cases.items():
                resp = await ac.put(url, json=payload)
                assert resp.status_code == 400, (label, resp.text)
            # 非法日期格式在入参校验层就拦下（422），到不了服务层
            resp = await ac.put(url, json={**good, "fields": [
                {"field": "batch:mfg_date", "slots": [
                    {"sid": "T0.R0.G3.p0", "fmt": {"kind": "date", "pattern": "%Y年%Q"}},
                ]},
            ]})
            assert resp.status_code == 422 and "日期格式只支持年月日" in resp.json()["detail"]

    async def test_deleting_the_standard_removes_the_template_file(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        async with _client(MANAGE) as (ac, _):
            standard = await _bound_standard(ac)
            assert len(memory_storage) == 1
            resp = await ac.delete(f"/api/v1/qa/coa/standards/{standard['id']}")
            assert resp.status_code == 200, resp.text
            assert memory_storage == {}  # 标准是软删行，模板文件不能留成孤儿

    async def test_replacing_the_template_invalidates_the_binding(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        async with _client(MANAGE) as (ac, _):
            standard = await _bound_standard(ac)
            assert len(memory_storage) == 1
            data = _check(await _upload(ac, standard["id"]))
            assert data["template"]["status"] == "unbound" and data["binding"] is None
            assert len(memory_storage) == 1  # 旧模板文件被清掉


class TestRender:
    async def test_render_requires_issue_permission(self, stub_annotation: list[str]) -> None:
        async with _client(READ) as (ac, _):
            resp = await ac.post(f"/api/v1/qa/coa/reports/{uuid4()}/render", params={"dry_run": "true"})
            assert resp.status_code == 403

    async def test_render_needs_an_uploaded_and_confirmed_template(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _standard_matching_template(ac)
            report = await _report(ac, standard)
            render = f"/api/v1/qa/coa/reports/{report['id']}/render"
            resp = await ac.post(render, params={"dry_run": "true"})
            assert resp.status_code == 400 and "尚未上传" in resp.json()["message"]

            await _upload(ac, standard["id"])  # 传了模板但还没确认标注
            resp = await ac.post(render, params={"dry_run": "true"})
            assert resp.status_code == 409 and "确认标注" in resp.json()["message"]

    async def test_dry_run_lists_missing_values_and_render_is_blocked(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(
                ac, standard, include=("水分",), mfg_date=None, exp_date=None, packaging=None
            )
            check = _check(await ac.post(f"/api/v1/qa/coa/reports/{report['id']}/render", params={"dry_run": "true"}))
            assert check["ok"] is False
            assert {(b["field"], b["label"]) for b in check["blocking"]} == {
                ("batch:mfg_date", "生产日期"),
                ("batch:packaging", "包装规格"),
                ("batch:exp_date", "有效期"),
                (f"item:{standard['items'][1]['id']}", "杂质A-RRT约0.76"),
                (f"item:{standard['items'][2]['id']}", "杂质C-RRT约1.86"),
            }
            assert check["filename"] == f"{report['batch_no']}_{standard['code']}_COA.docx"
            blocked = await ac.post(f"/api/v1/qa/coa/reports/{report['id']}/render")
            assert blocked.status_code == 422 and "没有登记值" in blocked.json()["message"]

    async def test_report_without_serial_is_blocked_until_one_is_generated(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """流水号登记时可以不填，但出具前要先生成：没有号的记录预检被拦、直接出具也不发号；
        生成后写回报告，再出具才出文件，文件上印的就是这个号。"""
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard, serial_no=None)
            base = f"/api/v1/qa/coa/reports/{report['id']}"
            serial_base = await _serial_base(ac)
            expected = f"{app_time.today():%y%m%d}{serial_base + 1:02d}"

            check = _check(await ac.post(f"{base}/render", params={"dry_run": "true"}))
            assert check["ok"] is False
            assert check["serial_no"] is None
            assert [(b["kind"], b["field"]) for b in check["blocking"]] == [
                ("missing", "batch:serial_no")
            ]
            # 出具本身不发号：直接出具被拦，报告上仍然是空的
            blocked = await ac.post(f"{base}/render")
            assert blocked.status_code == 422 and "没有登记值" in blocked.json()["message"]
            assert _check(await ac.get(base))["serial_no"] is None

            generated = _check(await ac.post(f"{base}/serial"))
            assert generated == {"serial_no": expected}
            assert _check(await ac.get(base))["serial_no"] == expected

            check = _check(await ac.post(f"{base}/render", params={"dry_run": "true"}))
            assert (check["ok"], check["serial_no"]) == (True, expected)
            resp = await ac.post(f"{base}/render")
            assert resp.status_code == 200, resp.text[:200]
            assert TemplateDoc(resp.content).by_id["P1"].text == (
                f"CERTIFICATE OF ANALYSIS   {expected}"
            )

    async def test_render_downloads_the_filled_docx(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard)
            preflight = await ac.post(f"/api/v1/qa/coa/reports/{report['id']}/render", params={"dry_run": "true"})
            assert _check(preflight)["ok"] is True

            resp = await ac.post(f"/api/v1/qa/coa/reports/{report['id']}/render")
            assert resp.status_code == 200, resp.text[:200]
            assert resp.headers["content-type"].startswith(DOCX_MIME)
            assert f"{report['batch_no']}_{standard['code']}_COA.docx" in resp.headers["content-disposition"]
            out = TemplateDoc(resp.content).by_id
            assert out["P1"].text == f"CERTIFICATE OF ANALYSIS   {report['serial_no']}"
            assert flat_text(out["T0.R0.G1.p0"].element) == report["batch_no"]
            assert flat_text(out["T0.R0.G3.p0"].element) == "2026.07.30"  # 日期按模板写法
            assert flat_text(out["T0.R1.G1.p0"].element) == "6kg/Tin"
            assert flat_text(out["T1.R2.G3.p0"].element) == "1.50%"  # 模板位数 + 四舍五入
            assert flat_text(out["T1.R3.G3.p0"].element).strip() == "0.20%"  # 值两侧的排版空白保留
            # 没标注到的固定文字原样保留
            assert out["T1.R1.G3.p0"].text == "符合规定Conform"
            assert out["P2"].text == "No.:COA-HAF-3205-006"

    async def test_field_marked_optional_is_blanked_when_empty(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """人工核对时去掉「必填」：没值不拦，但模板里的旧值要清掉。"""
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard(ac)
            impurity_c = f"item:{standard['items'][2]['id']}"
            current = await _get_template(ac, standard["id"])
            payload = _binding_payload(current["binding"])
            next(f for f in payload["fields"] if f["field"] == impurity_c)["required"] = False
            assert (await ac.put(f"/api/v1/qa/coa/standards/{standard['id']}/template/binding", json=payload)).status_code == 200

            report = await _report(ac, standard, include=("水分", "杂质A-RRT约0.76"))
            resp = await ac.post(f"/api/v1/qa/coa/reports/{report['id']}/render")
            assert resp.status_code == 200, resp.text[:200]
            assert flat_text(TemplateDoc(resp.content).by_id["T1.R4.G3.p0"].element) == ""

    async def test_old_batch_value_left_in_output_blocks_the_download(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """模板里有一处批号没标注到：回填后旧批号还在，必须拦下来。"""
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _standard_matching_template(ac)
            resp = await ac.put(
                f"/api/v1/qa/coa/standards/{standard['id']}/template",
                files={"file": ("leaky.docx", build_template(leak=True), DOCX_MIME)},
            )
            assert resp.status_code == 200, resp.text
            assert (await _save_binding(ac, standard["id"], await _annotate(ac, standard["id"]))).status_code == 200
            report = await _report(ac, standard)
            check = _check(await ac.post(f"/api/v1/qa/coa/reports/{report['id']}/render", params={"dry_run": "true"}))
            assert check["ok"] is False
            assert check["blocking"] == [{"kind": "stale", "sample": "HAF2607001A", "found_in": ["P4"]}]
            blocked = await ac.post(f"/api/v1/qa/coa/reports/{report['id']}/render")
            assert blocked.status_code == 422 and "旧批号" in blocked.json()["message"]

    async def test_standard_items_replaced_after_binding_is_rejected(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard)
            # 标准项目被整体替换（旧项目软删）：标注引用的字段不在了
            resp = await ac.put(
                f"/api/v1/qa/coa/standards/{standard['id']}/items",
                json={"items": [{"name_cn": "水分", "value_type": "number", "unit": "%", "spec_text": "≤5.0%"}]},
            )
            assert resp.status_code == 200, resp.text
            blocked = await ac.post(f"/api/v1/qa/coa/reports/{report['id']}/render", params={"dry_run": "true"})
            assert blocked.status_code == 409 and "重新核对模板标注" in blocked.json()["message"]

    async def test_removed_item_is_named_in_the_drift(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """移除的项目在偏差里叫得出名字；它原来占的结果格成了待处理格子，要人处理后再保存。"""
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard(ac)
            impurity_a = standard["items"][1]
            items = _items_payload(standard["items"])
            resp = await ac.put(
                f"/api/v1/qa/coa/standards/{standard['id']}/items",
                json={"items": [items[0], items[2]]},
            )
            assert resp.status_code == 200, resp.text
            state = await _get_template(ac, standard["id"])
            assert state["drift"]["removed"] == [
                {"field": f"item:{impurity_a['id']}", "label_cn": "杂质A-RRT约0.76"}
            ]
            assert [r["sid"] for r in state["binding"]["residue"]] == ["T1.R3.G3.p0"]


def _items_payload(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """标准详情里的项目 → 项目全量替换的入参（带 id=保留更新）。"""
    keys = (
        "id", "group_name", "name_cn", "name_en", "value_type", "unit",
        "spec_text", "spec_min", "spec_max", "sort_order", "default_value", "remark",
    )
    return [{key: item[key] for key in keys} for item in items]


class TestBindingDrift:
    """标注确认之后字段配置变了：状态变「需重新核对」、生成被拦；重新确认保存后恢复。"""

    @staticmethod
    async def _statuses(ac: AsyncClient, standard: dict[str, Any]) -> dict[str, str]:
        """这份标准在三处的模板状态：标准详情 / 标准列表 / 出具页矩阵。"""
        product_id = standard["product_id"]
        detail = _check(await ac.get(f"/api/v1/qa/coa/standards/{standard['id']}"))
        listed = _check(
            await ac.get("/api/v1/qa/coa/standards", params={"product_id": product_id})
        )
        matrix = _check(
            await ac.get("/api/v1/qa/coa/reports/matrix", params={"product_id": product_id})
        )
        return {
            "detail": detail["template_status"],
            "list": next(s for s in listed if s["id"] == standard["id"])["template_status"],
            "matrix": next(
                s for s in matrix["standards"] if s["id"] == standard["id"]
            )["template_status"],
        }

    @classmethod
    async def _assert_status(cls, ac: AsyncClient, standard: dict[str, Any], expected: str) -> None:
        statuses = await cls._statuses(ac, standard)
        assert set(statuses.values()) == {expected}, statuses

    @staticmethod
    async def _dry_run(ac: AsyncClient, report: dict[str, Any]) -> Response:
        return await ac.post(
            f"/api/v1/qa/coa/reports/{report['id']}/render", params={"dry_run": "true"}
        )

    async def test_batch_field_added_after_confirmation_needs_review(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard(ac)
            await self._assert_status(ac, standard, "bound")

            # 产品默认字段里新增「批量」：这份标准用的是产品默认，它的标注没跟着变
            resp = await ac.put(
                f"/api/v1/qa/coa/products/{standard['product_id']}/fields",
                json={
                    "fields": [
                        *BATCH_FIELDS,
                        {"key": "batch_size", "label_cn": "批量", "label_en": "Batch Size", "field_type": "text"},
                    ]
                },
            )
            assert resp.status_code == 200, resp.text
            report = await _report(ac, standard, batch_data={"batch_size": "41kg"})

            await self._assert_status(ac, standard, "stale")
            state = await _get_template(ac, standard["id"])
            assert state["template"]["status"] == "stale"
            added = [{"field": "batch:batch_size", "label_cn": "批量", "kind": "batch"}]
            assert state["drift"] == {
                "removed": [],
                "added": added,
                "changed": [],
                "lines": ["新增的「批量」还没有标注位置"],
            }

            # 新字段有登记值，不能悄悄不出现在 COA 上：生成被拦
            blocked = await self._dry_run(ac, report)
            assert blocked.status_code == 409 and "重新核对模板标注" in blocked.json()["message"]
            # 报错里直接说是哪一处（生成弹窗原样显示后端的文字）
            assert blocked.json()["detail"] == ["新增的「批量」还没有标注位置"]

            # 回到抽屉重新确认保存（新字段不写入模板，是这次核对认可的）：状态恢复
            assert (await _save_binding(ac, standard["id"], state["binding"])).status_code == 200
            await self._assert_status(ac, standard, "bound")
            assert (await _get_template(ac, standard["id"]))["drift"] is None
            check = _check(await self._dry_run(ac, report))
            assert check["ok"] is True
            # 放行，但出报告的人要知道这一项不会出现在 COA 上
            assert {"kind": "unbound_batch", "count": 1, "labels": ["批量"]} in check["warnings"]

    async def test_item_unit_changed_after_confirmation_needs_review(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """项目改了单位：已确认的格式规则（后缀 %）不能原样拿去出报告。"""
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard)
            water = standard["items"][0]
            water_field = f"item:{water['id']}"

            items = _items_payload(standard["items"])
            items[0]["unit"] = "ppm"
            resp = await ac.put(
                f"/api/v1/qa/coa/standards/{standard['id']}/items", json={"items": items}
            )
            assert resp.status_code == 200, resp.text

            await self._assert_status(ac, standard, "stale")
            state = await _get_template(ac, standard["id"])
            assert state["drift"] == {
                "removed": [],
                "added": [],
                "changed": [{"field": water_field, "label_cn": "水分", "changes": ["单位：% → ppm"]}],
                "lines": ["「水分」的单位：% → ppm，格式要重新确认"],
            }
            # 核对清单里这一条带标记，格式规则还是确认时的样子，改不改由人决定
            row = next(f for f in state["binding"]["fields"] if f["field"] == water_field)
            assert row["flags"] == ["config_changed"]
            assert row["slots"][0]["fmt"]["suffix"] == "%"
            assert (await self._dry_run(ac, report)).status_code == 409

            payload = _binding_payload(state["binding"])
            slot = next(f for f in payload["fields"] if f["field"] == water_field)["slots"][0]
            slot["fmt"]["suffix"] = "ppm"
            resp = await ac.put(
                f"/api/v1/qa/coa/standards/{standard['id']}/template/binding", json=payload
            )
            assert resp.status_code == 200, resp.text
            await self._assert_status(ac, standard, "bound")
            resp = await ac.post(f"/api/v1/qa/coa/reports/{report['id']}/render")
            assert resp.status_code == 200, resp.text[:200]
            assert flat_text(TemplateDoc(resp.content).by_id["T1.R2.G3.p0"].element) == "1.50ppm"

    async def test_batch_field_type_changed_after_confirmation_needs_review(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """批次字段从文字改成日期：日期怎么写得重新确认，不能原样把 ISO 日期写上去。"""
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard)
            fields = [dict(f) for f in BATCH_FIELDS]
            fields[2]["field_type"] = "date"  # 包装规格
            resp = await ac.put(
                f"/api/v1/qa/coa/products/{standard['product_id']}/fields",
                json={"fields": fields},
            )
            assert resp.status_code == 200, resp.text
            await self._assert_status(ac, standard, "stale")
            state = await _get_template(ac, standard["id"])
            assert state["drift"] == {
                "removed": [],
                "added": [],
                "changed": [
                    {"field": "batch:packaging", "label_cn": "包装规格", "changes": ["类型：文字 → 日期"]}
                ],
                "lines": ["「包装规格」的类型：文字 → 日期，格式要重新确认"],
            }
            # 抽屉里这一条带标记，格式规则还是确认时的「文字」。字段成了日期型、位置上却是
            # 「5kg/Tin」，原有的校验标记（位置上不是日期）也一并带出来
            row = next(f for f in state["binding"]["fields"] if f["field"] == "batch:packaging")
            assert "config_changed" in row["flags"] and "sample_not_date" in row["flags"]
            assert row["slots"][0]["fmt"]["kind"] == "text"
            assert (await self._dry_run(ac, report)).status_code == 409


class TestConclusionBinding:
    async def test_bound_conclusion_cannot_be_saved_without_both_wordings(
        self, memory_storage: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """绑定了结论位就必须把两句用语都填好：结论格留空的模板、人还没填「符合」用语时不许保存，
        免得生成时把结论格写成空白。"""
        monkeypatch.setattr(template_annotate, "_chat_json", _conclusion_stub([]))
        async with _client(MANAGE) as (ac, _):
            standard = await _standard_matching_template(ac)
            assert (await _upload(ac, standard["id"], conclusion=[])).status_code == 200
            proposal = await _annotate(ac, standard["id"])
            assert _conclusion_row(proposal)["bound"] is True
            assert (proposal["conclusion_positive"], proposal["conclusion_negative"]) == ("", "")
            rejected = await _save_binding(
                ac, standard["id"], proposal, wordings=("本品符合企业内控标准。", "")
            )
            assert rejected.status_code == 400, rejected.text
            assert "结论用语" in rejected.json()["message"]
            saved = await _save_binding(
                ac,
                standard["id"],
                proposal,
                wordings=("本品符合企业内控标准。", "本品不符合企业内控标准。"),
            )
            assert saved.status_code == 200, saved.text
            binding = (await _get_template(ac, standard["id"]))["binding"]
            assert (binding["conclusion_positive"], binding["conclusion_negative"]) == (
                "本品符合企业内控标准。",
                "本品不符合企业内控标准。",
            )
            assert _conclusion_row(binding)["slots"][0]["sid"] == "T1.R5.G2.p0"
            assert (await ac.get(f"/api/v1/qa/coa/standards/{standard['id']}")).json()["data"][
                "template_status"
            ] == "bound"

    async def test_standard_without_conclusion_slot_reports_it(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """已确认但没绑结论位的标注（结论位出现之前的存量模板）：标准和标准列表都标出
        ``conclusion_bound=False``。这种模板在页面上和普通已确认模板长得一模一样，
        而有超限数据的批次要等结论位标好才出得了 COA。"""
        async with _client(MANAGE) as (ac, _):
            standard = await _bound_standard(ac)
            assert standard["template_status"] == "bound"
            assert standard["conclusion_bound"] is False
            listed = _check(
                await ac.get(
                    "/api/v1/qa/coa/standards", params={"product_id": standard["product_id"]}
                )
            )
            assert [s["conclusion_bound"] for s in listed if s["id"] == standard["id"]] == [
                False
            ]

    async def test_standard_with_conclusion_slot_reports_it(
        self, memory_storage: dict[str, bytes], stub_conclusion_annotation: None
    ) -> None:
        """绑了结论位的已确认标注：``conclusion_bound=True``，标准页不再提示「结论位未标注」。"""
        async with _client(MANAGE) as (ac, _):
            standard = await _bound_standard_with_conclusion(ac)
            assert standard["conclusion_bound"] is True

    async def test_conclusion_and_another_field_cannot_share_a_cell(
        self, memory_storage: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """结论位按整格写回，不能和别的字段共用一格：同一格的 p1 绑了水分时保存要被拒绝，
        否则生成会把水分结果覆盖成结论句。"""
        lines = ["本品符合企业内控标准。", "The product complies with In-house Specifications."]
        monkeypatch.setattr(template_annotate, "_chat_json", _conclusion_stub(lines))
        async with _client(MANAGE) as (ac, _):
            standard = await _standard_matching_template(ac)
            assert (await _upload(ac, standard["id"], conclusion=lines)).status_code == 200
            proposal = await _annotate(ac, standard["id"])
            water = next(f for f in proposal["fields"] if f["label_cn"] == "水分")
            water["slots"].append(
                {
                    "sid": "T1.R5.G2.p1",
                    "mode": "replace",
                    "sample": lines[1],
                    "fmt": {"kind": "text"},
                }
            )
            saved = await _save_binding(
                ac, standard["id"], proposal, wordings=(lines[0], "本品不符合企业内控标准。")
            )
            assert saved.status_code == 400, saved.text
            assert "同一格" in saved.json()["message"]


class TestConclusionRender:
    """出具时的结论：按登记结果自动判定、写用语、给超标数值加 @；判不符合不许按「符合」出。"""

    async def test_conforming_report_is_issued_with_the_positive_wording(
        self, memory_storage: dict[str, bytes], stub_conclusion_annotation: None
    ) -> None:
        """限度内的记录不带参数出具：结论位写入「符合」用语，结果不带标记。"""
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard_with_conclusion(ac)
            report = await _report(ac, standard)
            base = f"/api/v1/qa/coa/reports/{report['id']}"
            check = _check(await ac.post(f"{base}/render", params={"dry_run": "true"}))
            assert check["conclusion"]["judged"] == "conform"
            assert check["conclusion"]["selected"] == "positive"
            resp = await ac.post(f"{base}/render")
            assert resp.status_code == 200, resp.text[:200]
            doc = TemplateDoc(resp.content)
            assert _conclusion_lines(resp.content) == [CONCLUSION_SENTENCE]
            assert flat_text(doc.by_id["T1.R2.G3.p0"].element) == "1.50%"

    async def test_out_of_limit_report_is_issued_as_nonconforming_with_marked_values(
        self, memory_storage: dict[str, bytes], stub_conclusion_annotation: None
    ) -> None:
        """超出限度的记录不带参数出具：结论写入「不符合」用语，超标数值前加 @；
        留档同时记下系统判定与实际出具，登记值原样留在快照里。"""
        async with _client(MANAGE | ISSUE | AUDIT) as (ac, session):
            standard = await _bound_standard_with_conclusion(ac)
            report = await _report(ac, standard, values=_report_values(standard, 5.63))
            base = f"/api/v1/qa/coa/reports/{report['id']}"
            check = _check(await ac.post(f"{base}/render", params={"dry_run": "true"}))
            assert check["conclusion"]["judged"] == "nonconform"
            assert check["conclusion"]["selected"] == "negative"
            assert check["conclusion"]["reasons"] == [
                {
                    "item_id": next(i["id"] for i in standard["items"] if i["name_cn"] == "水分"),
                    "item": "水分",
                    "kind": "limit",
                    "result": "5.63%",
                    "detail": "高于上限 5.0%（标准 ≤5.0%）",
                }
            ]
            resp = await ac.post(f"{base}/render")
            assert resp.status_code == 200, resp.text[:200]
            doc = TemplateDoc(resp.content)
            assert _conclusion_lines(resp.content) == [CONCLUSION_NEGATIVE]
            assert flat_text(doc.by_id["T1.R2.G3.p0"].element) == "@5.63%"
            assert flat_text(doc.by_id["T1.R3.G3.p0"].element).strip() == "0.20%"  # 限度内：不带 @
            record = (
                await session.execute(
                    select(CoaRenderRecord).where(CoaRenderRecord.report_id == UUID(report["id"]))
                )
            ).scalar_one()
            assert record.values_snapshot["conclusion"] == {"judged": "nonconform", "selected": "negative"}
            water = next(f for f in record.values_snapshot["fields"] if f["label"] == "水分")
            assert (water["raw"], water["slots"][0]["text"]) == ("5.63", "@5.63%")
            # 操作日志里这次出具也能看出结论：不用去翻快照
            logs = (
                await ac.get(
                    "/api/v1/qa/operation-logs",
                    params={"resource_type": "qa.coa_report", "report_id": report["id"]},
                )
            ).json()["data"]
            rendered = next(log for log in logs if log["action"] == "report_rendered")
            assert rendered["new_value"]["结论"] == {"值": "不符合", "备注": "系统判定：不符合"}

    async def test_out_of_limit_report_cannot_be_issued_as_conforming(
        self, memory_storage: dict[str, bytes], stub_conclusion_annotation: None
    ) -> None:
        """系统判不符合的记录：人工指定「符合」，预检和出文件都被拦下。"""
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard_with_conclusion(ac)
            report = await _report(ac, standard, values=_report_values(standard, 5.63))
            base = f"/api/v1/qa/coa/reports/{report['id']}"
            preflight = _check(
                await ac.post(f"{base}/render", params={"dry_run": "true", "conclusion": "positive"})
            )
            assert preflight["ok"] is False
            assert preflight["conclusion"]["selected"] is None
            assert [_reason(b) for b in preflight["blocking"]] == ["nonconform_forced"]
            blocked = await ac.post(f"{base}/render", params={"conclusion": "positive"})
            assert blocked.status_code == 422, blocked.text[:200]
            assert [_reason(b) for b in blocked.json()["detail"]["blocking"]] == ["nonconform_forced"]

    async def test_out_of_limit_report_on_a_template_without_conclusion_slot_is_blocked(
        self, memory_storage: dict[str, bytes], stub_annotation: list[str]
    ) -> None:
        """存量模板（还没绑结论位）上的超限记录：出不了，提示先去标注结论位置——
        以前是无声地印模板原句，现在拦下来。"""
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard(ac)
            report = await _report(ac, standard, values=_report_values(standard, 5.63))
            base = f"/api/v1/qa/coa/reports/{report['id']}"
            preflight = _check(await ac.post(f"{base}/render", params={"dry_run": "true"}))
            assert preflight["ok"] is False
            assert [_reason(b) for b in preflight["blocking"]] == ["no_slot"]
            assert "结论位置" in preflight["blocking"][0]["message"]
            blocked = await ac.post(f"{base}/render")
            assert blocked.status_code == 422, blocked.text[:200]
            assert "结论位置" in blocked.json()["message"]

    async def test_conforming_report_can_be_issued_as_nonconforming_by_choice(
        self, memory_storage: dict[str, bytes], stub_conclusion_annotation: None
    ) -> None:
        """系统判符合的记录，人工选「不符合」：照出「不符合」用语。"""
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard_with_conclusion(ac)
            report = await _report(ac, standard)
            resp = await ac.post(
                f"/api/v1/qa/coa/reports/{report['id']}/render", params={"conclusion": "negative"}
            )
            assert resp.status_code == 200, resp.text[:200]
            assert _conclusion_lines(resp.content) == [CONCLUSION_NEGATIVE]

    async def test_comparator_result_counts_as_conforming(
        self, memory_storage: dict[str, bytes], stub_conclusion_annotation: None
    ) -> None:
        """「＜5.5」这种带比较符的结果按符合：即使比较符后面的数越过了上限，也不判不符合、不加 @。"""
        async with _client(MANAGE | ISSUE) as (ac, _):
            standard = await _bound_standard_with_conclusion(ac)
            report = await _report(ac, standard, values=_report_values(standard, "<5.5"))
            check = _check(
                await ac.post(f"/api/v1/qa/coa/reports/{report['id']}/render", params={"dry_run": "true"})
            )
            assert check["conclusion"]["judged"] == "conform"
            assert check["conclusion"]["selected"] == "positive"

    async def test_prompt_tells_the_model_how_to_bind_the_conclusion(
        self, memory_storage: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """提示词：结论不再被列为「固定文字」，字段清单里有 batch:conclusion，并有专门一条
        规则说明绑到结论句那一格；提示词版本随之升到 v2。"""
        prompts: list[str] = []

        async def _fake(prompt: str) -> dict[str, Any]:
            prompts.append(prompt)
            return {"bindings": [], "unmapped": []}

        monkeypatch.setattr(template_annotate, "_chat_json", _fake)
        async with _client(MANAGE) as (ac, _):
            standard = await _standard_matching_template(ac)
            assert (await _upload(ac, standard["id"])).status_code == 200
            assert (await ac.post(f"/api/v1/qa/coa/standards/{standard['id']}/template/annotate")).status_code == 200
        prompt = prompts[0]
        assert "- batch:conclusion：批次信息「结论 / Conclusion」（文字）" in prompt
        rules = prompt.split("标注规则", 1)[1]
        assert "结论等是模板里的固定文字" not in rules
        assert "batch:conclusion" in rules
        assert template_bind.BIND_PROMPT_VERSION == "coa-template-bind-v2"
