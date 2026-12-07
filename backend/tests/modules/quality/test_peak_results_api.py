"""峰结果汇总接口：解析预览与导出 Excel。

直接调端点函数（与 test_chromatogram 同一写法）：不连 MinerU、不写数据库；未登录 401 用回滚式 client。
表单参数怎么读、怎么校验（容差）用带上传权限的 client 走一遍真实请求。
"""

from __future__ import annotations

import io
import json
from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import HTTPException, UploadFile
from fastapi.routing import APIRoute
from httpx import AsyncClient
from openpyxl import Workbook, load_workbook

from app.main import app  # noqa: A001
from app.modules.quality.api import _peak_results as api
from app.modules.quality.api._common import router
from app.modules.quality.service.peak_results import CORNER, Sample, sample_from_table
from app.modules.quality.service.peak_results._extract import Fragment
from app.platform.identity.models import User
from tests.modules.quality.peak_results_fixtures import (
    build_pdf_without_pct_column,
    build_report_pdf,
)

FAKE_USER = cast("User", SimpleNamespace(id=uuid4()))  # 端点只用到当前用户的 id
TOLERANCE = 0.03  # 直接调端点函数时表单默认值不生效，显式传入
PARSE_URL = "/api/v1/quality/lc/peak-results/parse"
# 合成报告（两个样品）按 3 位小数、容差 0.03 汇总后的各行：(行名, 峰名, 两个样品格子里的 % 面积)。
# 两个样品各有一个未命名峰（0.108 / 0.120），相差不到容差，并成一行
SYNTHETIC_TABLE: list[tuple[str, str, list[float | None]]] = [
    ("RRT 0.114（0.108~0.120）", "", [0.32, 0.36]),
    ("RRT 0.670（杂质B）", "杂质B", [None, None]),
    ("RRT 0.760（杂质A）", "杂质A", [0.33, 1.52]),
    ("RRT 1.000（万古霉素B）", "万古霉素B", [98.98, 98.1]),
    ("RRT 2.044（杂质C）", "杂质C", [0.38, None]),
]


def upload(name: str, data: bytes) -> UploadFile:
    """按浏览器上传的样子造一个文件。"""
    return UploadFile(file=io.BytesIO(data), filename=name, size=len(data))


def _spelled(label: str, name: str) -> Sample:
    """造一个样品：一个叫 name 的峰（保留时间 6.4）加主峰万古霉素B（10.0），批号 = label。"""
    frag = Fragment(
        page=1, order=(1, 0.0), labels=["", "名称", "保留时间", "面积", "% 面积"],
        rows=[["1", name, "6.4", "90", "0.05"], ["2", "万古霉素B", "10.0", "49810", "99.75"]],
        context_id=1, pages=[1],
    )
    frag.label = label
    return sample_from_table(frag, f"{label}.pdf", "万古霉素B", 3)


def _data(res: Any) -> dict[str, Any]:
    """取出统一响应里的 data。"""
    data: dict[str, Any] = json.loads(res.body)["data"]
    return data


def form_defaults(endpoint: Callable[..., Any]) -> dict[str, Any]:
    """端点上各个表单字段声明的默认值。直接调端点函数拿到的是 Form 标记对象，真实生效的默认值登记在路由的依赖信息里。"""
    route = next(r for r in router.routes if isinstance(r, APIRoute) and r.endpoint is endpoint)
    return {field.name: field.default for field in route.dependant.body_params}


@pytest.fixture
async def upload_client(client: AsyncClient) -> AsyncIterator[AsyncClient]:
    """带上传权限的客户端：把峰结果汇总两个接口的权限依赖换成假用户，请求照常走表单解析和参数校验。"""
    guards = [
        cast("Callable[..., Any]", route.dependant.dependencies[0].call)
        for route in app.routes
        if isinstance(route, APIRoute) and route.endpoint in (api.parse_peak_results, api.export_peak_results)
    ]
    assert len(guards) == 2, "两个接口各有一个权限依赖"
    assert all(callable(guard) for guard in guards)
    for guard in guards:
        app.dependency_overrides[guard] = lambda: FAKE_USER
    yield client
    for guard in guards:
        app.dependency_overrides.pop(guard, None)


async def test_parse_returns_samples_summary_and_reports_bad_uploads() -> None:
    """合法 PDF 解析出样品和汇总表；混进来的非 PDF、空文件各自进失败列表，整批请求不报错；响应字段与页面约定一致。"""
    res = await api.parse_peak_results(
        files=[upload("合成报告.pdf", build_report_pdf()), upload("说明.txt", b"plain"), upload("空.pdf", b"")],
        main_name="万古霉素B", rrt_digits=3, rrt_tolerance=TOLERANCE, _user=FAKE_USER,
    )
    data = _data(res)
    assert (data["main_name"], data["rrt_digits"], data["rrt_tolerance"], data["pct_decimals"]) == ("万古霉素B", 3, 0.03, 2)
    assert [(s["label"], s["column"]) for s in data["samples"]] == [
        ("SYN-001 合成样品", "SYN-001 合成样品"), ("SYN-002", "SYN-002"),
    ]
    assert data["failures"] == [
        {"filename": "说明.txt", "reason": "仅支持 PDF 文件"},
        {"filename": "空.pdf", "reason": "文件内容为空"},
    ]
    first = data["samples"][0]
    assert (first["status"], first["peak_count"], first["pages"]) == ("OK", 5, [1, 2])
    assert first["collected_at"] == "2026-11-18T22:43:18"
    assert first["peaks"][1] == {
        "no": 2, "name": "杂质A", "category": "已命名峰", "rt": 13.109, "rrt": 0.761, "pct_area": 0.33, "area": 31804,
    }
    assert first["peaks"][2]["category"] == "主峰" and first["peaks"][2]["rrt"] == 1.0
    assert first["peaks"][3]["pct_area"] is None, "报告里留空的格子回给页面也是空"
    assert first["notes"] == [{"level": "info", "text": "这些峰在报告里 % 面积本来就是空的，已原样留空: 杂质B"}]
    assert data["summary"] == [
        {"label": label, "name": name, "cells": cells, "is_main": name == "万古霉素B", "aliases": []}
        for label, name, cells in SYNTHETIC_TABLE
    ], "汇总表按样品顺序排格子，主峰行带标记"


async def test_parse_follows_requested_main_peak_and_digits() -> None:
    """主峰名称前后的空格会被去掉，RRT 按请求的小数位输出，汇总表的行名跟着走。"""
    res = await api.parse_peak_results(
        files=[upload("合成报告.pdf", build_report_pdf())], main_name=" 万古霉素B ", rrt_digits=1, rrt_tolerance=TOLERANCE,
        _user=FAKE_USER,
    )
    data = _data(res)
    assert (data["main_name"], data["rrt_digits"]) == ("万古霉素B", 1)
    assert data["samples"][0]["peaks"][1]["rrt"] == 0.8
    assert [(r["label"], r["cells"]) for r in data["summary"]][:2] == [
        ("RRT 0.1", [0.32, 0.36]), ("RRT 0.7（杂质B）", [None, None]),
    ], "两个未命名峰 0.108 / 0.12 都取整成 0.1，并到同一行、各归各的样品"


async def test_parse_reports_the_other_spellings_merged_into_a_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """同一个峰在报告里写法不同（impurity L / Impurity L）：并成一行，行名用出现最多的写法，其它写法放进 aliases 给页面提示。"""
    spelled = [
        _spelled("批1", "impurity L"), _spelled("批2", "Impurity L"), _spelled("批3", "Impurity L"),
    ]
    monkeypatch.setattr(api, "summarize", lambda uploads, name, digits: (spelled, []))
    res = await api.parse_peak_results(
        files=[upload("甲.pdf", build_report_pdf())], main_name="万古霉素B", rrt_digits=3, rrt_tolerance=TOLERANCE,
        _user=FAKE_USER,
    )
    assert [(r["label"], r["name"], r["aliases"]) for r in _data(res)["summary"]] == [
        ("RRT 0.640（Impurity L）", "Impurity L", ["impurity L"]),
        ("RRT 1.000（万古霉素B）", "万古霉素B", []),
    ]


async def test_settings_default_to_both_main_peak_names_and_two_digits() -> None:
    """不传设置时：主峰名称默认中英文都认，RRT 默认保留 2 位、未命名峰容差默认 0.03——不用改设置就能用；
    导出和解析的默认值一致。"""
    defaults = form_defaults(api.parse_peak_results)
    assert (defaults["main_name"], defaults["rrt_digits"], defaults["rrt_tolerance"]) == ("万古霉素B, Vancomycin B", 2, 0.03)
    assert form_defaults(api.export_peak_results) == defaults
    res = await api.parse_peak_results(
        files=[upload("合成报告.pdf", build_report_pdf())],
        main_name=defaults["main_name"], rrt_digits=defaults["rrt_digits"], rrt_tolerance=defaults["rrt_tolerance"],
        _user=FAKE_USER,
    )
    data = _data(res)
    assert data["samples"][0]["main_name"] == "万古霉素B", "主峰名照报告里的写法带回去"
    # 2 位小数下两个未命名峰是 0.11 / 0.12，相差不到容差，并成一行
    assert [(r["label"], r["cells"]) for r in data["summary"]][:2] == [
        ("RRT 0.11（0.11~0.12）", [0.32, 0.36]), ("RRT 0.67（杂质B）", [None, None]),
    ]


async def test_same_batch_name_twice_gets_its_own_column() -> None:
    """两份报告里的样品名相同时，汇总表里是两列（第二列的批号带 (2)），不会并成一列。"""
    res = await api.parse_peak_results(
        files=[upload("甲.pdf", build_report_pdf()), upload("乙.pdf", build_report_pdf())],
        main_name="万古霉素B", rrt_digits=3, rrt_tolerance=TOLERANCE, _user=FAKE_USER,
    )
    data = _data(res)
    assert [s["column"] for s in data["samples"]] == ["SYN-001 合成样品", "SYN-002", "SYN-001 合成样品(2)", "SYN-002(2)"]
    assert data["summary"][2]["cells"] == [0.33, 1.52, 0.33, 1.52], "每列的值各归各的样品"


async def test_one_bad_report_does_not_hide_the_others() -> None:
    """一批里有一份缺列的报告：其余照常解析，失败项点名是哪份、哪个样品、缺哪一列。"""
    res = await api.parse_peak_results(
        files=[upload("合成报告.pdf", build_report_pdf()), upload("缺列.pdf", build_pdf_without_pct_column())],
        main_name="万古霉素B", rrt_digits=3, rrt_tolerance=TOLERANCE, _user=FAKE_USER,
    )
    data = _data(res)
    assert len(data["samples"]) == 2
    assert [f["filename"] for f in data["failures"]] == ["缺列.pdf"]
    assert "SYN-003" in data["failures"][0]["reason"] and "%面积" in data["failures"][0]["reason"]


async def test_main_peak_setting_without_any_name_is_rejected() -> None:
    """主峰名称只有空格或只剩分隔符时是 422，不会拿一个空名单去匹配。"""
    for setting in ("   ", "，, "):
        with pytest.raises(HTTPException) as exc:
            await api.parse_peak_results(
                files=[upload("合成报告.pdf", build_report_pdf())], main_name=setting, rrt_digits=3, rrt_tolerance=TOLERANCE, _user=FAKE_USER,
            )
        assert exc.value.status_code == 422, setting


async def test_file_count_limits_are_enforced() -> None:
    """一个文件都没传是 422；超过一次能处理的份数是 413。两样都不进解析。"""
    with pytest.raises(HTTPException) as exc:
        await api.parse_peak_results(files=[], main_name="万古霉素B", rrt_digits=3, rrt_tolerance=TOLERANCE, _user=FAKE_USER)
    assert exc.value.status_code == 422
    too_many = [upload(f"{i}.pdf", b"x") for i in range(api.MAX_FILES + 1)]
    with pytest.raises(HTTPException) as exc:
        await api.parse_peak_results(files=too_many, main_name="万古霉素B", rrt_digits=3, rrt_tolerance=TOLERANCE, _user=FAKE_USER)
    assert exc.value.status_code == 413


async def test_oversized_file_is_reported_without_stopping_the_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    """超过大小上限的那份进失败列表并说明原因；同一批里排在它后面的文件照常解析。"""
    small = build_pdf_without_pct_column()
    monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", len(small))  # 上限刚好卡在「小报告能过、大报告过不了」
    res = await api.parse_peak_results(
        files=[upload("大文件.pdf", build_report_pdf()), upload("缺列.pdf", small)],
        main_name="万古霉素B", rrt_digits=3, rrt_tolerance=TOLERANCE, _user=FAKE_USER,
    )
    data = _data(res)
    assert data["samples"] == []
    assert data["summary"] == [], "没有样品就没有汇总表"
    assert [f["filename"] for f in data["failures"]] == ["大文件.pdf", "缺列.pdf"]
    assert "文件超过" in data["failures"][0]["reason"]
    assert "%面积" in data["failures"][1]["reason"], "超限文件之后的那份照样进了解析"


async def _xlsx(res: Any) -> Workbook:
    """把导出接口的文件流读完、打开成工作簿。"""
    chunks = cast("AsyncIterator[bytes]", res.body_iterator)
    return load_workbook(io.BytesIO(b"".join([chunk async for chunk in chunks])))


async def test_export_streams_the_single_summary_sheet() -> None:
    """导出接口回的是 xlsx 文件流（中文文件名按 RFC 5987 编码）：只有一页「汇总」，格子和解析预览一致，坏文件写在表下面。"""
    files = [upload("合成报告.pdf", build_report_pdf()), upload("坏文件.pdf", b"not a pdf")]
    res = await api.export_peak_results(files=files, main_name="万古霉素B", rrt_digits=3, rrt_tolerance=TOLERANCE, _user=FAKE_USER)
    assert res.media_type == api.XLSX_MEDIA_TYPE
    assert "filename*=UTF-8''" in res.headers["content-disposition"]
    wb = await _xlsx(res)
    assert wb.sheetnames == ["汇总"]
    ws = wb["汇总"]
    assert (ws["B4"].value, ws["C4"].value, ws["D4"].value) == (CORNER, "SYN-001 合成样品", "SYN-002")
    assert [ws.cell(row=r, column=3).value for r in range(5, 10)] == [0.32, "/", 0.33, 98.98, 0.38]
    assert [ws.cell(row=r, column=4).value for r in range(5, 10)] == [0.36, "/", 1.52, 98.1, "/"]
    assert str(ws.cell(row=11, column=2).value).startswith("坏文件.pdf 解析失败，没有进表: ")


async def test_export_follows_the_requested_tolerance() -> None:
    """导出和解析用同一个容差：容差填 0 时导出的表里两个未命名峰各占一行（0.108 / 0.120），说明也换回「RRT 相同才同行」。"""
    res = await api.export_peak_results(
        files=[upload("合成报告.pdf", build_report_pdf())], main_name="万古霉素B", rrt_digits=3, rrt_tolerance=0, _user=FAKE_USER,
    )
    ws = (await _xlsx(res))["汇总"]
    assert [ws.cell(row=r, column=2).value for r in (5, 6)] == ["RRT 0.108", "RRT 0.120"]
    assert (ws["C5"].value, ws["D6"].value) == (0.32, 0.36), "各归各的样品"
    assert "RRT 相同才落在同一行" in str(ws["B3"].value)


async def test_tolerance_is_read_from_the_form_and_validated(upload_client: AsyncClient) -> None:
    """走真实的表单提交：容差从表单字符串读成数（填 0 时两个未命名峰分成两行，不填按默认值并成一行）；
    填负数、超过上限或不是数时是 422，不会带着没意义的容差去算表。"""
    files = [("files", ("合成报告.pdf", build_report_pdf(), "application/pdf"))]
    settings = {"main_name": "万古霉素B", "rrt_digits": "3"}
    exact = await upload_client.post(PARSE_URL, files=files, data={**settings, "rrt_tolerance": "0"})
    assert exact.status_code == 200, exact.text
    data = exact.json()["data"]
    assert (data["rrt_tolerance"], [r["label"] for r in data["summary"]][:2]) == (0.0, ["RRT 0.108", "RRT 0.120"])
    merged = await upload_client.post(PARSE_URL, files=files, data=settings)
    assert merged.status_code == 200, merged.text
    data = merged.json()["data"]
    assert (data["rrt_tolerance"], [r["label"] for r in data["summary"]][:1]) == (0.03, ["RRT 0.114（0.108~0.120）"])
    for bad in ("-0.01", "0.6", "abc"):
        res = await upload_client.post(PARSE_URL, files=files, data={**settings, "rrt_tolerance": bad})
        assert res.status_code == 422, (bad, res.text)


async def test_export_without_any_parsed_sample_is_rejected() -> None:
    """一份样品都没解析出来时导出是 422，并把原因带回页面，不出一个空表。"""
    with pytest.raises(HTTPException) as exc:
        await api.export_peak_results(
            files=[upload("缺列.pdf", build_pdf_without_pct_column())], main_name="万古霉素B", rrt_digits=3, rrt_tolerance=TOLERANCE, _user=FAKE_USER,
        )
    assert exc.value.status_code == 422
    assert "%面积" in str(exc.value.detail)


async def test_parse_and_export_require_login(client: AsyncClient) -> None:
    """未登录时两个接口都是 401：解析和导出都要有「上传液相计算表」权限。"""
    files = [("files", ("合成报告.pdf", build_report_pdf(), "application/pdf"))]
    res = await client.post("/api/v1/quality/lc/peak-results/parse", files=files)
    assert res.status_code == 401
    res = await client.post("/api/v1/quality/lc/peak-results/export", files=files)
    assert res.status_code == 401
