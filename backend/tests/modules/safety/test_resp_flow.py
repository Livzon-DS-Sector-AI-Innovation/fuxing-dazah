"""责任书建行调度（service/resp_flow.py）：传附件 → 建行 → 授权 → 排签署卡。

顺序不可倒、幂等可重入；授权失败不排卡；模板/上传等失败记 error 不炸轮。
飞书用内存假件站在 HTTP 边界上模拟（FakeBitable，含媒体上传与附件字段值）。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.file_storage import store_object
from app.core.time import APP_TZ
from app.modules.safety.constants import (
    CARD_RESP_SIGN,
    RESP_FIELD_ATTACHMENT,
    RESP_FIELD_DEPARTMENT,
    RESP_FIELD_NAME,
    RESP_FIELD_RESP_NO,
    RESP_FIELD_SIGNER,
    RESP_FIELD_TEMPLATE_VERSION,
    RESP_FIELD_YEAR,
    RESP_STATUS_PENDING_SIGN,
    RESP_STATUS_ROW_PENDING,
    RESP_STATUS_VOIDED,
    RESP_TASK_IN_PROGRESS,
    RESP_TASK_KIND_ANNUAL,
)
from app.modules.safety.feishu.bitable_client import BitableClient
from app.modules.safety.feishu.card_client import CardClient
from app.modules.safety.feishu.cards import record_deep_link
from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.models import (
    CardDelivery,
    RespSignature,
    RespTask,
    RespTemplate,
)
from app.modules.safety.repository import (
    find_card_delivery_by_dedupe_key,
    upsert_raw_settings,
)
from app.modules.safety.service import resp_flow, resp_templates
from app.modules.safety.service.card_sender import CardSender
from app.modules.safety.service.config import SafetySettings, load_settings
from app.modules.safety.service.outbox import resp_sign_card_key
from app.platform.identity.models import User
from tests.modules.safety.conftest import SessionFactory, unique_tag
from tests.modules.safety.fake_bitable import FakeBitable
from tests.modules.safety.fake_feishu import FakeFeishu
from tests.modules.safety.test_resp_access import scheme_ready

#: 周一 14:00，不在静默时段内
AT = datetime(2026, 12, 7, 14, 0, tzinfo=APP_TZ)

#: 模板 PDF 的假字节（upload_template 只校验 %PDF 头）
TEMPLATE_PDF = b"%PDF-1.4 fake responsibility agreement bytes"


async def _no_sleep(_seconds: float) -> None:
    return None


async def enable_resp(db: AsyncSession) -> None:
    await upsert_raw_settings(db, {"resp.enabled": "true"})


async def make_template(
    db: AsyncSession, operator: User, *, name: str | None = None
) -> RespTemplate:
    """用模板管理入口上传一个模板（走真实上传路径：存储＋SHA＋版本号）。"""
    return await resp_templates.upload_template(
        db,
        name=name or f"安全生产责任书{unique_tag()}",
        data=TEMPLATE_PDF,
        operator_id=operator.id,
    )


async def make_task_with_signatures(
    db: AsyncSession,
    template: RespTemplate,
    operator: User,
    *,
    users: tuple[str, ...] = ("u_emp1", "u_emp2"),
) -> tuple[RespTask, list[RespSignature]]:
    """直接构造一条任务＋若干 pending_row 签署记录（不走发起 API）。"""
    tag = unique_tag()
    task = RespTask(
        title=f"2027 年度责任书签订（{tag}）",
        year=2027,
        template_id=template.id,
        template_version=template.version,
        template_sha256=template.sha256,
        scope_kind="all",
        kind=RESP_TASK_KIND_ANNUAL,
        status=RESP_TASK_IN_PROGRESS,
        total_count=len(users),
        created_by=operator.id,
    )
    db.add(task)
    await db.flush()
    signatures: list[RespSignature] = []
    for index, user in enumerate(users):
        signature = RespSignature(
            task_id=task.id,
            employee_no=f"RSP-{tag}-{index:02d}",
            employee_name=f"张{index}",
            department="一车间",
            feishu_user_id=user,
            resp_no=f"RZS-2027-{tag}{index:02d}",
            attachment_sha256=template.sha256,
            status=RESP_STATUS_ROW_PENDING,
        )
        db.add(signature)
        signatures.append(signature)
    await db.flush()
    return task, signatures


async def make_ghost_template(db: AsyncSession, operator: User) -> RespTemplate:
    """一个存储里没有文件的模板（读模板失败路径的造数）。"""
    template = RespTemplate(
        name=f"幽灵模板{unique_tag()}",
        version=1,
        storage_key=f"resp_templates/{uuid.uuid4()}/1.pdf",
        sha256=hashlib.sha256(TEMPLATE_PDF).hexdigest(),
        created_by=operator.id,
    )
    db.add(template)
    await db.flush()
    return template


async def signature_row(db: AsyncSession, signature_id: uuid.UUID) -> RespSignature:
    row = await db.get(RespSignature, signature_id)
    assert row is not None
    return row


async def resp_card_deliveries(db: AsyncSession) -> list[CardDelivery]:
    stmt = (
        select(CardDelivery)
        .where(
            CardDelivery.card_type == CARD_RESP_SIGN,
            CardDelivery.is_deleted.is_(False),
        )
        .order_by(CardDelivery.created_at)
    )
    return list((await db.execute(stmt)).scalars().all())


def rows_by_resp_no(fake: FakeBitable, table_id: str) -> dict[str, dict[str, Any]]:
    """签字表里「责任书编号 → 行字段」的索引。"""
    return {
        str(fields[RESP_FIELD_RESP_NO]): fields
        for fields in fake.tables[table_id]["records"].values()
    }


async def run_build(
    sessions: SessionFactory,
    client: BitableClient,
    settings: SafetySettings,
) -> resp_flow.RespBuildStats:
    return await resp_flow.build_resp_rows(
        sessions, client, settings, clock=lambda: AT, sleeper=_no_sleep
    )


# ── 主链路：建行、授权、排卡、送卡 ──


async def test_builds_rows_grants_signers_and_queues_sign_cards(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: User,
) -> None:
    fake = FakeBitable()
    client, _ = await scheme_ready(db_session, fake)
    await enable_resp(db_session)
    settings = await load_settings(db_session)
    template = await make_template(db_session, operator)
    task, signatures = await make_task_with_signatures(db_session, template, operator)
    app_token, table_id = settings.resp_base_app_token, settings.resp_table_id
    role_id = settings.resp_signer_role_id
    start_upload = fake.calls("upload_media")

    stats = await run_build(shared_session_factory, client, settings)

    assert (stats.rows_built, stats.cards_queued, stats.failed, stats.exhausted) == (2, 2, 0, 0)
    assert stats.breaker_tripped is False
    # ②传附件：每条记录各传一次，字节就是模板 PDF 原文
    assert fake.calls("upload_media") == start_upload + 2
    # ③建行：写全部平台侧字段（附件字段是 [{file_token}]）
    rows = rows_by_resp_no(fake, table_id)
    assert set(rows) == {signature.resp_no for signature in signatures}
    for signature in signatures:
        fields = rows[signature.resp_no]
        assert fields[RESP_FIELD_SIGNER] == [{"id": signature.feishu_user_id}]
        assert fields[RESP_FIELD_NAME] == signature.employee_name
        assert fields[RESP_FIELD_DEPARTMENT] == signature.department
        assert fields[RESP_FIELD_YEAR] == str(task.year)
        assert fields[RESP_FIELD_TEMPLATE_VERSION] == f"{template.name} v{template.version}"
        [attachment] = fields[RESP_FIELD_ATTACHMENT]
        assert fake.medias[attachment["file_token"]] == (
            TEMPLATE_PDF,
            f"{template.name}-v{template.version}.pdf",
        )
        # 回填与状态推进：pending_row → 待签
        await db_session.refresh(signature)
        record_id = next(
            rid
            for rid, row_fields in fake.tables[table_id]["records"].items()
            if row_fields[RESP_FIELD_RESP_NO] == signature.resp_no
        )
        assert signature.bitable_record_id == record_id
        assert signature.attachment_file_token == attachment["file_token"]
        assert signature.status == RESP_STATUS_PENDING_SIGN
        assert (signature.attempts, signature.error) == (0, None)
        assert signature.card_edition == 1
    # ④授权：协作者（可阅读）＋「责任书签字人」角色成员都有这两个人
    assert fake.collaborators(app_token) == {"u_emp1": "view", "u_emp2": "view"}
    assert sorted(fake.role_members(app_token, role_id)) == ["u_emp1", "u_emp2"]
    # 排卡：去重键 resp_sign:{记录id}:1，参数快照齐全、收件人在入队时就定好
    deliveries = await resp_card_deliveries(db_session)
    assert len(deliveries) == 2
    by_key = {delivery.dedupe_key: delivery for delivery in deliveries}
    for signature in signatures:
        delivery = by_key[resp_sign_card_key(signature.id, 1)]
        payload = delivery.payload or {}
        assert payload["signature_id"] == str(signature.id)
        assert payload["record_id"] == signature.bitable_record_id
        assert payload["task_title"] == task.title
        assert payload["employee"] == signature.employee_name
        assert payload["department"] == signature.department
        assert payload["resp_no"] == signature.resp_no
        assert payload["template_label"] == f"{template.name} v{template.version}"
        assert delivery.recipient_feishu_user_id == signature.feishu_user_id
        assert delivery.archive_id is None  # 签署卡与三级档案无关

    # 发卡：签署卡经 FakeFeishu 送达本人，深链直达自己那行，文案带升级提示
    await upsert_raw_settings(db_session, {"push.enabled": "true"})
    im = FakeFeishu()
    feishu = FeishuClient(
        app_id="cli_test", app_secret="s", http=httpx.AsyncClient(transport=im.transport())
    )
    sent_stats = await CardSender(
        shared_session_factory, cards=CardClient(feishu), clock=lambda: AT
    ).run()
    assert sent_stats.sent == 2
    for signature in signatures:
        [card] = im.sent_cards(signature.feishu_user_id)
        text = json.dumps(card, ensure_ascii=False)
        link = record_deep_link(app_token, table_id, signature.bitable_record_id or "")
        assert link in text
        assert "去签署" in text
        assert signature.resp_no in text
        assert f"{template.name} v{template.version}" in text
        assert "如页面提示不支持，请先升级飞书" in text


# ── 幂等 ──


async def test_a_second_round_builds_nothing_and_queues_nothing(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: User,
) -> None:
    fake = FakeBitable()
    client, _ = await scheme_ready(db_session, fake)
    await enable_resp(db_session)
    template = await make_template(db_session, operator)
    await make_task_with_signatures(db_session, template, operator)
    assert (await run_build(shared_session_factory, client, await load_settings(db_session))).cards_queued == 2
    before_upload = fake.calls("upload_media")
    before_create = fake.calls("batch_create")
    before_members = fake.calls("add_role_member")

    stats = await run_build(shared_session_factory, client, await load_settings(db_session))

    assert (stats.rows_built, stats.cards_queued, stats.failed) == (0, 0, 0)
    assert fake.calls("upload_media") == before_upload  # 不重复传附件
    assert fake.calls("batch_create") == before_create  # 不重复建行
    assert fake.calls("add_role_member") == before_members  # 不重复授权
    assert len(await resp_card_deliveries(db_session)) == 2  # 不重复排卡


# ── 顺序约束：授权失败不排卡 ──


async def test_a_failed_grant_leaves_the_record_without_a_card(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: User,
) -> None:
    fake = FakeBitable()
    client, _ = await scheme_ready(db_session, fake)
    await enable_resp(db_session)
    template = await make_template(db_session, operator)
    _task, signatures = await make_task_with_signatures(db_session, template, operator, users=("u_emp",))
    # 授权连续失败（行建好了也没用：顺序不可倒，没授权就不排卡）
    fake.fail_next("add_role_member", 1254048, times=2)

    stats = await run_build(shared_session_factory, client, await load_settings(db_session))

    # 行建了、授权失败：没有卡；重试计数记在记录上
    assert stats.rows_built == 1
    assert stats.cards_queued == 0
    assert stats.failed == 2
    signature = await signature_row(db_session, signatures[0].id)
    assert signature.status == RESP_STATUS_PENDING_SIGN
    assert signature.attempts == 2
    assert "1254048" in (signature.error or "")
    assert (
        await find_card_delivery_by_dedupe_key(db_session, resp_sign_card_key(signature.id, 1))
        is None
    )

    # 下一轮重试：授权成功才排卡
    stats = await run_build(shared_session_factory, client, await load_settings(db_session))
    assert (stats.rows_built, stats.cards_queued, stats.failed) == (0, 1, 0)
    assert (
        await find_card_delivery_by_dedupe_key(db_session, resp_sign_card_key(signature.id, 1))
        is not None
    )


async def test_a_transport_failure_is_a_breaker_without_burning_an_attempt(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: User,
) -> None:
    fake = FakeBitable()
    client, settings = await scheme_ready(db_session, fake)
    await enable_resp(db_session)
    template = await make_template(db_session, operator)
    _task, signatures = await make_task_with_signatures(db_session, template, operator, users=("u_emp",))
    fake.fail_transport("upload_media", times=3)  # 客户端试满三次后放弃

    stats = await run_build(shared_session_factory, client, await load_settings(db_session))

    assert stats.breaker_tripped is True
    assert stats.rows_built == 0
    signature = await signature_row(db_session, signatures[0].id)
    assert signature.status == RESP_STATUS_ROW_PENDING  # 状态不推进
    assert signature.attempts == 0  # 传输类失败不烧次数
    assert "网络异常" in (signature.error or "")
    assert fake.tables[settings.resp_table_id]["records"] == {}  # 没建出行

    # 网络恢复后下一轮走完全程
    stats = await run_build(shared_session_factory, client, await load_settings(db_session))
    assert (stats.rows_built, stats.cards_queued) == (1, 1)


# ── 边界：模板读取失败／哈希不符，记 error 不炸轮 ──


async def test_a_missing_template_file_records_an_error_and_stays_pending(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: User,
) -> None:
    fake = FakeBitable()
    client, _ = await scheme_ready(db_session, fake)
    await enable_resp(db_session)
    template = await make_ghost_template(db_session, operator)
    _task, signatures = await make_task_with_signatures(db_session, template, operator, users=("u_emp",))

    stats = await run_build(shared_session_factory, client, await load_settings(db_session))

    assert (stats.rows_built, stats.failed) == (0, 1)
    assert fake.calls("upload_media") == 0  # 没外呼
    signature = await signature_row(db_session, signatures[0].id)
    assert signature.status == RESP_STATUS_ROW_PENDING
    assert signature.attempts == 1
    assert "模板文件读取失败" in (signature.error or "")


async def test_a_template_hash_mismatch_records_an_error(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: User,
) -> None:
    fake = FakeBitable()
    client, _ = await scheme_ready(db_session, fake)
    await enable_resp(db_session)
    template = await make_template(db_session, operator)
    _task, signatures = await make_task_with_signatures(db_session, template, operator, users=("u_emp",))
    # 存储里的模板文件被人动过：字节与登记的哈希对不上
    store_object("safety", template.storage_key, b"%PDF-1.4 tampered", "application/pdf")

    stats = await run_build(shared_session_factory, client, await load_settings(db_session))

    assert (stats.rows_built, stats.failed) == (0, 1)
    signature = await signature_row(db_session, signatures[0].id)
    assert signature.status == RESP_STATUS_ROW_PENDING
    assert "不一致" in (signature.error or "")
    assert fake.calls("upload_media") == 0


# ── 重试用尽 ──


async def test_build_failures_exhaust_and_stop_retrying(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: User,
) -> None:
    fake = FakeBitable()
    client, _ = await scheme_ready(db_session, fake)
    await enable_resp(db_session)
    template = await make_ghost_template(db_session, operator)
    _task, signatures = await make_task_with_signatures(db_session, template, operator, users=("u_emp",))

    for _ in range(resp_flow.RESP_MAX_ATTEMPTS):
        stats = await run_build(shared_session_factory, client, await load_settings(db_session))
        assert stats.failed + stats.exhausted == 1  # 一直在原状态带 error 重试

    signature = await signature_row(db_session, signatures[0].id)
    assert signature.attempts == resp_flow.RESP_MAX_ATTEMPTS
    stats = await run_build(shared_session_factory, client, await load_settings(db_session))
    assert (stats.failed, stats.exhausted) == (0, 0)  # 用尽后不进批次、不再计数


# ── 总开关 ──


async def test_switch_off_skips_the_whole_step(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: User,
) -> None:
    fake = FakeBitable()
    client, _ = await scheme_ready(db_session, fake)
    template = await make_template(db_session, operator)
    await make_task_with_signatures(db_session, template, operator)
    start = len(fake.requests)

    stats = await resp_flow.build_resp_rows(
        shared_session_factory, client, await load_settings(db_session), sleeper=_no_sleep
    )

    assert stats.as_dict() == {
        "rows_built": 0,
        "cards_queued": 0,
        "failed": 0,
        "exhausted": 0,
        "void_rows_deleted": 0,
        "breaker_tripped": False,
        "skipped_reason": "责任书签发开关未打开",
    }
    assert len(fake.requests) == start  # 空转：一个请求都不发


async def test_without_bootstrap_skips_the_step(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: User,
) -> None:
    await enable_resp(db_session)
    settings = await load_settings(db_session)

    stats = await resp_flow.build_resp_rows(
        shared_session_factory, None, settings, sleeper=_no_sleep
    )

    assert stats.skipped_reason == "责任书签字表未初始化"


async def test_voided_record_row_gets_deleted_by_dispatch(
    db_session: AsyncSession,
    shared_session_factory: SessionFactory,
    operator: User,
) -> None:
    """作废记录的飞书行由建行轮顺带清理：删行、清 record_id，存活记录不受影响。"""
    fake = FakeBitable()
    client, _ = await scheme_ready(db_session, fake)
    await enable_resp(db_session)
    settings = await load_settings(db_session)
    template = await make_template(db_session, operator)
    task, signatures = await make_task_with_signatures(db_session, template, operator)
    await run_build(shared_session_factory, client, settings)
    victim = await signature_row(db_session, signatures[0].id)
    assert victim.bitable_record_id
    victim.status = RESP_STATUS_VOIDED
    victim.error = "管理端作废"
    await db_session.flush()
    start_deletes = fake.calls("delete_record")

    stats = await run_build(shared_session_factory, client, settings)

    assert stats.void_rows_deleted == 1
    assert fake.calls("delete_record") == start_deletes + 1
    refreshed = await signature_row(db_session, signatures[0].id)
    assert refreshed.bitable_record_id is None
    other = await signature_row(db_session, signatures[1].id)
    assert other.status == RESP_STATUS_PENDING_SIGN
    assert other.bitable_record_id is not None
