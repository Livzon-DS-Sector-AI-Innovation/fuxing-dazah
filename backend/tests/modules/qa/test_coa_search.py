"""QA COA 出具检索：按批号 / 流水号跨产品、跨模板查登记记录。

业务前提（本文件的断言都从这里来）：
- 一个批号（一份数据）可被多个模板登记出具 → 输入批号要得到该批次全部模板记录；
- 流水号唯一 → 输入流水号通常只得到一条；
- 精确没命中时给「包含关键词」的相似批号，别让人以为系统里没有这个批次；
- 作废（软删）的记录不出现在检索结果里。

沿用 test_coa_api 的 harness（整条用例共用一个最终回滚的会话）；批号/流水号
都带随机前缀，避免共享开发库里已有数据干扰断言。
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from tests.modules.qa.test_coa_api import (
    ISSUE,
    MANAGE,
    READ,
    _client,
    _mk_product,
    _mk_report,
    _mk_standard,
    _uniq,
)

pytestmark = pytest.mark.anyio

ISSUE_AND_MANAGE = MANAGE | ISSUE
SEARCH_URL = "/api/v1/qa/coa/reports/search"


async def _search(ac: AsyncClient, q: str, **params: Any) -> dict[str, Any]:
    """调检索接口，返回 data；状态码不是 200 时把响应带进断言信息。"""
    resp = await ac.get(SEARCH_URL, params={"q": q, **params})
    assert resp.status_code == 200, resp.text
    payload: dict[str, Any] = resp.json()["data"]
    return payload


class TestBatchLookup:
    async def test_batch_returns_every_template_record(self) -> None:
        """同一批号在两个模板下各登记一份：按批号检索得到两条模板记录。

        这是功能的核心口径——批号是数据身份，模板是出具口径，一份数据可以
        出多份不同客户模板的 COA。
        """
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            first = await _mk_standard(ac, product["id"])
            second = await _mk_standard(ac, product["id"], name=_uniq("第二模板 "))
            batch = _uniq("QRYB")
            await _mk_report(ac, product["id"], first, batch_no=batch)
            await _mk_report(ac, product["id"], second, batch_no=batch)
            # 另一个批号不该被带出来
            await _mk_report(ac, product["id"], first, batch_no=_uniq("OTHER"))

            data = await _search(ac, batch)
            assert data["mode"] == "batch"
            assert data["total"] == 2
            assert data["truncated"] is False
            assert {item["standard"]["code"] for item in data["items"]} == {
                first["code"],
                second["code"],
            }
            assert {item["batch_no"] for item in data["items"]} == {batch}

    async def test_batch_spans_products(self) -> None:
        """标准不一的产品用同一批号登记（不同产品同批号字符串）时都要查出来。

        检索是跨产品的：批号只按字面命中，产品归属写在结果里交给展示层分组。
        """
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            batch = _uniq("QRYX")
            product_a = await _mk_product(ac)
            product_b = await _mk_product(ac)
            standard_a = await _mk_standard(ac, product_a["id"])
            standard_b = await _mk_standard(ac, product_b["id"])
            await _mk_report(ac, product_a["id"], standard_a, batch_no=batch)
            await _mk_report(ac, product_b["id"], standard_b, batch_no=batch)

            data = await _search(ac, batch)
            assert data["mode"] == "batch"
            assert data["total"] == 2
            assert {item["product"]["code"] for item in data["items"]} == {
                product_a["code"],
                product_b["code"],
            }

    async def test_batch_is_case_insensitive_and_trimmed(self) -> None:
        """批号检索大小写不敏感，首尾空白忽略（扫码枪/复制粘贴常带空白）。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("qrylower").upper()
            await _mk_report(ac, product["id"], standard, batch_no=batch)

            for raw in (batch.lower(), f"  {batch}  "):
                data = await _search(ac, raw)
                assert data["mode"] == "batch", raw
                assert [item["batch_no"] for item in data["items"]] == [batch]

    async def test_batch_limit_does_not_truncate_exact_match(self) -> None:
        """limit 只约束相似匹配：一个批次的模板记录再少也要全部给出来。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            first = await _mk_standard(ac, product["id"])
            second = await _mk_standard(ac, product["id"], name=_uniq("第二模板 "))
            batch = _uniq("QRYL")
            await _mk_report(ac, product["id"], first, batch_no=batch)
            await _mk_report(ac, product["id"], second, batch_no=batch)

            data = await _search(ac, batch, limit=1)
            assert data["mode"] == "batch"
            assert data["total"] == 2
            assert data["truncated"] is False


class TestSerialLookup:
    async def test_serial_returns_single_record(self) -> None:
        """流水号唯一：按流水号检索只回一条，并带上产品与模板上下文。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("QRYS")
            serial = _uniq("SN")
            await _mk_report(ac, product["id"], standard, batch_no=batch, serial_no=serial)
            await _mk_report(ac, product["id"], standard, batch_no=_uniq("OTHER"))

            data = await _search(ac, serial)
            assert data["mode"] == "serial"
            assert data["total"] == 1
            item = data["items"][0]
            assert item["serial_no"] == serial
            assert item["batch_no"] == batch
            assert item["product"]["code"] == product["code"]
            assert item["standard"]["code"] == standard["code"]

    async def test_batch_interpretation_wins_when_batch_equals_serial(self) -> None:
        """输入字面同时是别人的流水号：按批号解释（主场景是查这个批次出了哪些模板）。

        批号优先保证「输入批号 → 看到该批次全部模板」不被同名的流水号抢走。
        """
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            clash = _uniq("QRYX2")
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            await _mk_report(ac, product["id"], standard, batch_no=clash)

            other_product = await _mk_product(ac)
            other_standard = await _mk_standard(ac, other_product["id"])
            await _mk_report(
                ac,
                other_product["id"],
                other_standard,
                batch_no=_uniq("OTHER"),
                serial_no=clash,
            )

            data = await _search(ac, clash)
            assert data["mode"] == "batch"
            assert data["total"] == 1
            assert data["items"][0]["batch_no"] == clash


class TestSimilarLookup:
    async def test_partial_keyword_returns_similar_batches(self) -> None:
        """精确没命中时退回包含匹配：只输入批号的一段也要能定位，并说明是相似。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            prefix = _uniq("QRYF")
            for suffix in ("001", "002"):
                await _mk_report(
                    ac, product["id"], standard, batch_no=f"{prefix}{suffix}"
                )

            data = await _search(ac, prefix)
            assert data["mode"] == "fuzzy"
            assert data["total"] == 2
            assert {item["batch_no"] for item in data["items"]} == {
                f"{prefix}001",
                f"{prefix}002",
            }

    async def test_similar_lookup_reports_truncation(self) -> None:
        """相似匹配超过 limit 时只回 limit 条并标记 truncated，让界面说「还有更多」。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            prefix = _uniq("QRYT")
            for suffix in ("001", "002", "003"):
                await _mk_report(
                    ac, product["id"], standard, batch_no=f"{prefix}{suffix}"
                )

            data = await _search(ac, prefix, limit=2)
            assert data["mode"] == "fuzzy"
            assert data["total"] == 2
            assert data["truncated"] is True

    async def test_query_ignores_zero_width_characters(self) -> None:
        """从 PDF/Excel 复制来的批号常带零宽字符：检索要按登记同一条规则洗干净。

        写入路径会剥掉不可见字符，检索路径不剥就会「查无此批号」。
        """
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("QRYZ")
            await _mk_report(ac, product["id"], standard, batch_no=batch)

            data = await _search(ac, f"{batch}\u200b")
            assert data["mode"] == "batch"
            assert [item["batch_no"] for item in data["items"]] == [batch]

    async def test_unknown_keyword_returns_empty(self) -> None:
        """查不到时明确回 mode=none / 0 条，而不是报错或回全表。"""
        async with _client(READ) as (ac, _):
            data = await _search(ac, _uniq("NOTEXIST"))
            assert data["mode"] == "none"
            assert data["total"] == 0
            assert data["items"] == []

    async def test_wildcards_are_literal(self) -> None:
        """关键词里的 % / _ 按字面匹配：只命中真的写了这个字符的批号。

        不在共享开发库上断言「0 条」——别人登记一个带下划线的批号就会让
        用例变红，而代码其实是对的；这里改断言不变式，并造一条带该字符的
        记录证明它确实能被查出来。
        """
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            percent_marker = f"{_uniq('QRYW')}%X"
            underscore_marker = f"{_uniq('QRYW')}_X"
            await _mk_report(ac, product["id"], standard, batch_no=percent_marker)
            await _mk_report(ac, product["id"], standard, batch_no=underscore_marker)

            for char, marker in (("%", percent_marker), ("_", underscore_marker)):
                data = await _search(ac, char)
                batches = [item["batch_no"] for item in data["items"]]
                # 命中的每一条都必须字面写着这个字符（当成通配符就会捞出全表）
                assert all(
                    char in item["batch_no"] or char in (item["serial_no"] or "")
                    for item in data["items"]
                ), char
                assert marker in batches, char


class TestResultContent:
    async def test_result_carries_progress_and_context(self) -> None:
        """每条结果带结果填写进度与产品/模板上下文，供展示层直接渲染。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("QRYP")
            await _mk_report(ac, product["id"], standard, batch_no=batch)

            data = await _search(ac, batch)
            item = data["items"][0]
            assert item["item_count"] == len(standard["items"]) == 3
            # _mk_report 填了 pH / 水分 两格
            assert item["value_count"] == 2
            assert item["standard"]["template_status"] in {
                "none",
                "unbound",
                "bound",
                "stale",
            }

    async def test_progress_ignores_values_of_removed_items(self) -> None:
        """项目从模板移除后历史值还在库里：进度分子只数当前项目上的值。

        否则会出现「已填 3 / 共 2 项」这种超过满分的进度，看的人会以为数据坏了。
        """
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("QRYM")
            await _mk_report(ac, product["id"], standard, batch_no=batch)

            # 只留前两个项目，第三个（炽灼残渣）软删；它的值行仍在
            kept = [
                {"id": item["id"], "name_cn": item["name_cn"], "value_type": item["value_type"]}
                for item in standard["items"][:2]
            ]
            resp = await ac.put(
                f"/api/v1/qa/coa/standards/{standard['id']}/items", json={"items": kept}
            )
            assert resp.status_code == 200, resp.text

            data = await _search(ac, batch)
            item = data["items"][0]
            assert item["item_count"] == 2
            assert item["value_count"] == 2

    async def test_voided_report_not_returned(self) -> None:
        """作废的报告（软删）不再出现在检索结果里：界面查到的就是有效的登记。"""
        async with _client(ISSUE_AND_MANAGE) as (ac, _):
            product = await _mk_product(ac)
            standard = await _mk_standard(ac, product["id"])
            batch = _uniq("QRYV")
            report = await _mk_report(ac, product["id"], standard, batch_no=batch)

            resp = await ac.delete(f"/api/v1/qa/coa/reports/{report['id']}")
            assert resp.status_code == 200, resp.text

            data = await _search(ac, batch)
            assert data["mode"] == "none"
            assert data["total"] == 0


class TestGuards:
    async def test_requires_login(self) -> None:
        """未登录直接 401。"""
        async with _client(None) as (ac, _):
            resp = await ac.get(SEARCH_URL, params={"q": "ANY"})
            assert resp.status_code == 401

    async def test_requires_coa_read(self) -> None:
        """没有 COA 读权限时 403。"""
        async with _client(set()) as (ac, _):
            resp = await ac.get(SEARCH_URL, params={"q": "ANY"})
            assert resp.status_code == 403

    async def test_blank_keyword_rejected(self) -> None:
        """空串被参数校验拦住（422）；纯空白在服务层按空处理（400）。"""
        async with _client(READ) as (ac, _):
            resp = await ac.get(SEARCH_URL, params={"q": ""})
            assert resp.status_code == 422

            resp = await ac.get(SEARCH_URL, params={"q": "   "})
            assert resp.status_code == 400
            assert resp.json()["message"]
