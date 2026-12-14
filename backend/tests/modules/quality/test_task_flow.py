"""建任务与填报保存流程测试（回滚式 db_session，随机 file_no/批号避免唯一索引冲突）。

此前 create_task/update_results 零覆盖——它们是网页与机器人两条填报链路的主干。
"""

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.quality.models import QualityStandardDocument
from app.modules.quality.repository import (
    create_standard_item,
    create_test_results,
    get_test_task,
    list_test_results,
)
from app.modules.quality.schemas import (
    TestResultFill,
    TestResultsUpdate,
    TestTaskCreate,
)
from app.modules.quality.service import TestTaskService


def _rand_file_no() -> str:
    return f"SOP.02.{uuid.uuid4().hex[:4].upper()}.{uuid.uuid4().hex[:3].upper()}"


def _rand_batch(code: str) -> str:
    return f"{code}{uuid.uuid4().hex[:8].upper()}"


async def _make_doc(db: AsyncSession, code: str, valid_years: str = "3年") -> QualityStandardDocument:
    doc = QualityStandardDocument(
        file_no=_rand_file_no(),
        product_name=f"测试产品{uuid.uuid4().hex[:6]}",
        product_code=code,
        valid_years=valid_years,
    )
    db.add(doc)
    await db.flush()
    return doc


async def _make_task_with_rows(db: AsyncSession, doc: QualityStandardDocument) -> object:
    """直接建一个 in_progress 任务 + 一条 auto 行 + 一条 manual 行。"""
    from app.modules.quality.repository import create_test_task

    task = await create_test_task(
        db,
        product_name=doc.product_name,
        batch_number=_rand_batch(doc.product_code or "HAF"),
        production_date="2026-09-01",
        expiry_date="2028-08-31",
        specification=None,
        form_id=None,
        standard_document_id=doc.id,
    )
    task.status = "in_progress"
    await db.flush()
    rows = await create_test_results(db, task.id, [
        {"item_name": "水分", "sop_no": "SOP.03.1111", "standard_text": "≤3.0%",
         "operator": "≤", "limit_max": 3.0, "judge_mode": "auto", "source": "manual"},
        {"item_name": "外观", "sop_no": "SOP.03.2222", "standard_text": "应为白色粉末",
         "operator": None, "limit_max": None, "judge_mode": "manual", "source": "manual"},
    ])
    return task, rows


# ── create_task：批号收敛 + 快照 + 重复拦截 ──


async def test_create_task_snapshots_items_and_computes_expiry(db_session: AsyncSession) -> None:
    doc = await _make_doc(db_session, "HAF", valid_years="3年")
    await create_standard_item(db_session, doc.id, {
        "seq": 1, "item_name": "水分", "sop_no": "SOP.03.1111",
        "standard_text": "≤3.0%", "operator": "≤", "limit_max": 3.0,
    })
    payload = TestTaskCreate(
        product_name=doc.product_name,
        batch_number=_rand_batch("HAF"),
        production_date="2026.09.01",  # 日期分隔符归一化
        standard_document_id=doc.id,
    )
    detail = await TestTaskService.create_task(db_session, payload)
    assert detail.id is not None
    assert detail.status == "in_progress"
    assert len(detail.results) == 1
    assert detail.results[0].item_name == "水分"
    assert detail.results[0].judge_mode == "auto"
    # 效期 = 生产日期 + 3 年 - 1 天
    assert detail.expiry_date == "2029-08-31"


async def test_create_task_rejects_batch_without_known_code(db_session: AsyncSession) -> None:
    doc = await _make_doc(db_session, "HAF")
    payload = TestTaskCreate(
        product_name=doc.product_name,
        batch_number="UNKNOWN123",  # 开头不含任何标准库代号
    )
    with pytest.raises(AppException) as exc_info:
        await TestTaskService.create_task(db_session, payload)
    assert exc_info.value.status_code == 400
    assert "产品代号" in exc_info.value.detail


async def test_create_task_duplicate_batch_409(db_session: AsyncSession) -> None:
    doc = await _make_doc(db_session, "HAF")
    await create_standard_item(db_session, doc.id, {
        "seq": 1, "item_name": "水分", "sop_no": "SOP.03.1111",
        "standard_text": "≤3.0%", "operator": "≤", "limit_max": 3.0,
    })
    batch = _rand_batch("HAF")
    payload = TestTaskCreate(product_name=doc.product_name, batch_number=batch,
                             standard_document_id=doc.id)
    await TestTaskService.create_task(db_session, payload)
    with pytest.raises(AppException) as exc_info:
        await TestTaskService.create_task(db_session, payload)
    assert exc_info.value.status_code == 409


async def test_create_task_selected_item_subset(db_session: AsyncSession) -> None:
    doc = await _make_doc(db_session, "HAF")
    item_a = await create_standard_item(db_session, doc.id, {
        "seq": 1, "item_name": "水分", "sop_no": "SOP.03.1111",
        "standard_text": "≤3.0%", "operator": "≤", "limit_max": 3.0,
    })
    await create_standard_item(db_session, doc.id, {
        "seq": 2, "item_name": "炽灼残渣", "sop_no": "SOP.03.3333",
        "standard_text": "≤0.1%", "operator": "≤", "limit_max": 0.1,
    })
    payload = TestTaskCreate(
        product_name=doc.product_name,
        batch_number=_rand_batch("HAF"),
        standard_document_id=doc.id,
        standard_item_ids=[item_a.id],
    )
    detail = await TestTaskService.create_task(db_session, payload)
    assert [r.item_name for r in detail.results] == ["水分"]


# ── update_results：auto/manual 分支 + 错误场景 + 自动流转 ──


async def test_update_auto_row_judges_and_records_filler(db_session: AsyncSession) -> None:
    doc = await _make_doc(db_session, "HAF")
    task, rows = await _make_task_with_rows(db_session, doc)
    auto_row = next(r for r in rows if r.judge_mode == "auto")
    filler = uuid.uuid4()
    payload = TestResultsUpdate(results=[
        TestResultFill(result_id=auto_row.id, result_value=3.5)  # 超限 → 不合格
    ])
    detail = await TestTaskService.update_results(db_session, task.id, payload, filled_by=filler)
    saved = next(r for r in detail.results if r.id == auto_row.id)
    assert saved.is_pass is False
    # GMP 可追溯：填报人/时间落库（响应 schema 未暴露 filled_by，直接查模型）
    db_row = next(r for r in await list_test_results(db_session, task.id) if r.id == auto_row.id)
    assert db_row.filled_by == filler
    assert db_row.filled_at is not None


async def test_update_manual_row_requires_is_pass(db_session: AsyncSession) -> None:
    doc = await _make_doc(db_session, "HAF")
    task, rows = await _make_task_with_rows(db_session, doc)
    manual_row = next(r for r in rows if r.judge_mode == "manual")
    payload = TestResultsUpdate(results=[
        TestResultFill(result_id=manual_row.id, result_text="白色粉末")  # 无 is_pass
    ])
    with pytest.raises(AppException) as exc_info:
        await TestTaskService.update_results(db_session, task.id, payload)
    assert exc_info.value.status_code == 400
    assert "人工判定" in exc_info.value.detail


async def test_update_unknown_result_id_400(db_session: AsyncSession) -> None:
    doc = await _make_doc(db_session, "HAF")
    task, _rows = await _make_task_with_rows(db_session, doc)
    payload = TestResultsUpdate(results=[
        TestResultFill(result_id=uuid.uuid4(), result_value=1.0)
    ])
    with pytest.raises(AppException) as exc_info:
        await TestTaskService.update_results(db_session, task.id, payload)
    assert exc_info.value.status_code == 400


async def test_update_auto_row_missing_limit_requires_manual_verdict(db_session: AsyncSession) -> None:
    doc = await _make_doc(db_session, "HAF")
    task, rows = await _make_task_with_rows(db_session, doc)
    auto_row = next(r for r in rows if r.judge_mode == "auto")
    auto_row.operator = None  # 限度结构破坏 → 无法自动判定
    await db_session.flush()
    payload = TestResultsUpdate(results=[
        TestResultFill(result_id=auto_row.id, result_value=1.0)  # 无 is_pass
    ])
    with pytest.raises(AppException) as exc_info:
        await TestTaskService.update_results(db_session, task.id, payload)
    assert "人工判定" in exc_info.value.detail


async def test_update_all_judged_auto_advances_to_review(db_session: AsyncSession) -> None:
    doc = await _make_doc(db_session, "HAF")
    task, rows = await _make_task_with_rows(db_session, doc)
    payload = TestResultsUpdate(results=[
        TestResultFill(result_id=rows[0].id, result_value=1.5),  # 合格
        TestResultFill(result_id=rows[1].id, is_pass=True, result_text="白色粉末"),
    ])
    await TestTaskService.update_results(db_session, task.id, payload)
    refreshed = await get_test_task(db_session, task.id)
    assert refreshed.status == "pending_review"
    all_rows = await list_test_results(db_session, task.id)
    assert all(r.is_pass is not None for r in all_rows)


async def test_update_rejects_non_in_progress_task(db_session: AsyncSession) -> None:
    doc = await _make_doc(db_session, "HAF")
    task, rows = await _make_task_with_rows(db_session, doc)
    task.status = "completed"
    await db_session.flush()
    payload = TestResultsUpdate(results=[
        TestResultFill(result_id=rows[0].id, result_value=1.5)
    ])
    with pytest.raises(AppException) as exc_info:
        await TestTaskService.update_results(db_session, task.id, payload)
    assert exc_info.value.status_code == 400


async def test_item_update_keeps_doc_mapping_for_history_tasks(db_session: AsyncSession) -> None:
    """覆盖导入复用旧行 ID 的不变量：历史任务 standard_item_id → 文档映射不因更新行内容断裂。"""
    from app.modules.quality.repository import (
        get_standard_item_doc_map,
        update_standard_item,
    )

    doc = await _make_doc(db_session, "HAF")
    item = await create_standard_item(db_session, doc.id, {
        "seq": 1, "item_name": "水分", "sop_no": "SOP.03.1111",
        "standard_text": "≤3.0%", "operator": "≤", "limit_max": 3.0,
    })
    task = await TestTaskService.create_task(db_session, TestTaskCreate(
        product_name=doc.product_name,
        batch_number=_rand_batch("HAF"),
        standard_document_id=doc.id,
    ))
    # 覆盖导入路径：同 (sop_no, item_name) 复用行 ID，仅更新内容
    await update_standard_item(db_session, item.id, limit_max=5.0, standard_text="≤5.0%")
    # 历史任务行的归属映射必须仍然有效
    task_rows = await list_test_results(db_session, task.id)
    item_ids = {r.standard_item_id for r in task_rows if r.standard_item_id}
    mapping = await get_standard_item_doc_map(db_session, item_ids)
    assert mapping == {item.id: doc.id}


async def test_default_rule_only_applies_to_manual_rows(db_session: AsyncSession) -> None:
    """口径：细菌内毒素/EDTA 恒为文字项——默认规则只对 manual 行套用；
    若标准写成数值限度（auto），必须走数值判定，不能被默认规则绕过判合格。"""
    from app.modules.quality.repository import get_test_task

    doc = await _make_doc(db_session, "HAF")
    # 细菌内毒素带数值限度 → auto 行
    await create_standard_item(db_session, doc.id, {
        "seq": 1, "item_name": "细菌内毒素", "sop_no": "SOP.03.9001",
        "standard_text": "不得过0.25EU/mg", "operator": "≤", "limit_max": 0.25,
    })
    task = await TestTaskService.create_task(db_session, TestTaskCreate(
        product_name=doc.product_name,
        batch_number=_rand_batch("HAF"),
        standard_document_id=doc.id,
    ))
    rows = await list_test_results(db_session, task.id)
    assert len(rows) == 1
    # auto 行不被默认规则填「符合规定」——保持未填，走正常数值判定
    assert rows[0].judge_mode == "auto"
    assert rows[0].is_pass is None
    assert rows[0].result_text is None
    # 任务也未因此自动进待复核
    fresh = await get_test_task(db_session, task.id)
    assert fresh.status == "in_progress"


async def test_pending_review_edit_allowed_and_clears_reviews(db_session: AsyncSession) -> None:
    """方案 A：待复核时专员可改结果，改后已通过复核清空重新计数。"""
    from app.modules.quality.repository import (
        create_task_review,
        list_task_reviews,
    )

    doc = await _make_doc(db_session, "HAF")
    task, rows = await _make_task_with_rows(db_session, doc)
    # 全判定 → 自动待复核
    await TestTaskService.update_results(db_session, task.id, TestResultsUpdate(results=[
        TestResultFill(result_id=rows[0].id, result_value=1.5),
        TestResultFill(result_id=rows[1].id, is_pass=True, result_text="白色粉末"),
    ]))
    await create_task_review(db_session, task.id, uuid.uuid4(), "先通过")
    assert len(await list_task_reviews(db_session, task.id)) == 1

    # 待复核下修改结果：应成功且复核清空
    payload = TestResultsUpdate(results=[
        TestResultFill(result_id=rows[0].id, result_value=2.0),
    ])
    await TestTaskService.update_results(db_session, task.id, payload)
    fresh = await get_test_task(db_session, task.id)
    assert fresh.status == "pending_review"  # 仍待复核（重新计数）
    assert len(await list_task_reviews(db_session, task.id)) == 0  # 复核已清空


async def test_void_task_can_be_rebuilt(db_session: AsyncSession) -> None:
    """作废任务不占批号：同批号可重建新任务。"""
    doc = await _make_doc(db_session, "HAF")
    await create_standard_item(db_session, doc.id, {
        "seq": 1, "item_name": "水分", "sop_no": "SOP.03.1111",
        "standard_text": "≤3.0%", "operator": "≤", "limit_max": 3.0,
    })
    batch = _rand_batch("HAF")
    first = await TestTaskService.create_task(db_session, TestTaskCreate(
        product_name=doc.product_name, batch_number=batch,
        standard_document_id=doc.id,
    ))
    # 作废第一个
    first_task = await get_test_task(db_session, first.id)
    first_task.status = "void"
    await db_session.flush()

    # 同批号重建应成功（此前被唯一索引挡死）
    second = await TestTaskService.create_task(db_session, TestTaskCreate(
        product_name=doc.product_name, batch_number=batch,
        standard_document_id=doc.id,
    ))
    assert second.id != first.id


async def test_list_tasks_file_no_filter(db_session: AsyncSession) -> None:
    """任务列表按标准文件号（SOP.02.xxx）模糊过滤。"""
    import uuid

    from app.modules.quality.repository import create_standard_document, list_test_tasks

    doc = await create_standard_document(db_session, {
        "file_no": f"SOP.02.{uuid.uuid4().hex[:4].upper()}.010",
        "product_name": "文件号筛选测试",
        "product_code": "HAF",
    })
    await db_session.flush()
    from app.modules.quality.repository import create_test_task

    task = await create_test_task(
        db_session, product_name="文件号筛选测试", batch_number=f"HAF{uuid.uuid4().hex[:6].upper()}",
        production_date="2026-10-15", expiry_date=None, specification=None,
        form_id=None, standard_document_id=doc.id,
    )
    await db_session.flush()
    # 命中：文件号片段
    items, _total = await list_test_tasks(db_session, file_no=doc.file_no[:12])
    assert any(t.id == task.id for t in items)
    # 未命中：乱码文件号
    items2, _total2 = await list_test_tasks(db_session, file_no="SOP.99.不存在")
    assert not any(t.id == task.id for t in items2)


# ── 在线计算表填报 ──


async def test_calc_form_fill_and_merge(db_session: AsyncSession) -> None:
    from app.modules.quality.repository import (
        create_lc_template_config,
        create_test_results,
        create_test_task,
        get_inspection_by_batch,
        list_test_results,
    )

    # 建任务：杂质B1/B2 与合并项 杂质B(B1+B2) 共 3 行
    doc = await _make_doc(db_session, "HAF")
    task = await create_test_task(db_session,
        product_name=doc.product_name, batch_number=_rand_batch("HAF"),
        production_date="2026-09-01", expiry_date="2029-08-31",
        specification=None, form_id=None, standard_document_id=doc.id)
    task.status = "in_progress"
    await db_session.flush()
    await create_test_results(db_session, task.id, [
        {"item_name": "杂质B1", "sop_no": "SOP.03.3333", "standard_text": "≤0.5%",
         "operator": "≤", "limit_max": 0.5, "judge_mode": "auto", "source": "manual"},
        {"item_name": "杂质B2", "sop_no": "SOP.03.4444", "standard_text": "≤0.5%",
         "operator": "≤", "limit_max": 0.5, "judge_mode": "auto", "source": "manual"},
        {"item_name": "杂质B(B1+B2)", "sop_no": "SOP.03.5555", "standard_text": "≤1.0%",
         "operator": "≤", "limit_max": 1.0, "judge_mode": "auto", "source": "manual"},
    ])
    # 表号配置：合并规则 B1+B2 → B(B1+B2)
    table_no = f"EX-HA-{_rand_batch('9')[:4]}-001"
    await create_lc_template_config(db_session, table_no, doc.product_name, None, None,
        {"merge": [{"op": "sum", "from": ["杂质B1", "杂质B2"], "into": "杂质B(B1+B2)"}], "blocks": [], "batch_label": "批号"})

    from app.modules.quality.service import TestTaskService
    filled, unmatched = await TestTaskService.submit_calc_form(
        db_session, task, table_no, "2026-09-05",
        [("杂质B1", 0.2), ("杂质B2", 0.3)],
    )
    assert set(filled) == {"杂质B1", "杂质B2", "杂质B(B1+B2)"}
    assert unmatched == []
    rows = await list_test_results(db_session, task.id)
    by_name = {r.item_name: r for r in rows}
    assert by_name["杂质B1"].is_pass is True and by_name["杂质B1"].source == "parse"
    assert by_name["杂质B(B1+B2)"].result_value == 0.5
    # 检验记录留痕：表单快照存 raw_data
    rec = await get_inspection_by_batch(db_session, task.product_name, task.batch_number)
    assert rec is not None and rec.raw_data["source"] == "calc_form"


async def test_calc_form_unmatched_and_status_guard(db_session: AsyncSession) -> None:
    from app.modules.quality.service import TestTaskService

    doc = await _make_doc(db_session, "HAF")
    task, _rows = await _make_task_with_rows(db_session, doc)
    # manual 行不参与自动判定 → 未匹配
    filled, unmatched = await TestTaskService.submit_calc_form(
        db_session, task, None, None, [("外观", 0.5)],
    )
    assert filled == [] and unmatched == ["外观"]
    # 非填报中任务拦截
    task.status = "pending_review"
    await db_session.flush()
    with pytest.raises(AppException):
        await TestTaskService.submit_calc_form(db_session, task, None, None, [("水分", 1.0)])


async def test_calc_form_verdict_flips_record_all_pass(db_session: AsyncSession) -> None:
    """在线计算表提交后，检验记录 all_pass 必须按任务行判定回写。

    业务目标：汇总合格率与批次详情「总体判定」以 InspectionRecord.all_pass 为准；
    此前 calc-fill 与旧解析创建记录恒 True，超限批次被统计成合格。
    """
    from app.modules.quality.repository import get_inspection_by_batch
    from app.modules.quality.service import TestTaskService

    doc = await _make_doc(db_session, "HAF")
    task, _rows = await _make_task_with_rows(db_session, doc)  # 水分 ≤3.0% auto 行
    await TestTaskService.submit_calc_form(db_session, task, None, None, [("水分", 3.5)])
    rec = await get_inspection_by_batch(db_session, task.product_name, task.batch_number)
    assert rec is not None and rec.all_pass is False

    # 合格值（另建任务）保持 True；manual 行无判定不参与口径
    doc2 = await _make_doc(db_session, "HAF")
    task2, _rows2 = await _make_task_with_rows(db_session, doc2)
    await TestTaskService.submit_calc_form(db_session, task2, None, None, [("水分", 2.0)])
    rec2 = await get_inspection_by_batch(db_session, task2.product_name, task2.batch_number)
    assert rec2 is not None and rec2.all_pass is True
