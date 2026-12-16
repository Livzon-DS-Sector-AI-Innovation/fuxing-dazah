"""存量劳动合同批量导入：逐份上传 PDF → 识别对人 → 核对 → 推算签订次数 → 落库挂扫描件。

AI 识别一律打桩（按文件名返回预设的识别结果），不触达 DeepSeek；测试跑在共享本地库的
事务里，暂存与归档的文件在 finally 里物理清理。
"""

from collections.abc import Callable, Coroutine
from datetime import date
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.file_storage import read_object
from app.modules.hr.labor_contract import (
    archive_batch_import,
    archive_service,
    contract_recognize,
    import_review,
)
from app.modules.hr.labor_contract import repository as repo
from app.modules.hr.labor_contract.contract_recognize import (
    Recognition,
    RecognitionError,
)
from app.modules.hr.labor_contract.models import ContractArchiveVersion, LaborContract
from app.modules.hr.models import DepartureRecord
from app.platform.identity.models import User
from tests.modules.hr import labor_contract_fixtures as fx

API = fx.API
IMPORT = f"{API}/labor-contracts/batch-import"
HIRE = date(2015, 3, 1)
# 一份 5 页的扫描件（封面 + 条款 + 落款），形态同真实的合同扫描件
# （按文件名对人的用例要用纯中文姓名：夹具默认的随机名含字母数字，会被文件名解析剔掉）
SCAN = fx.make_scan(pages=5)
NO_SUCH_NAME = "档案里没有这个名字"


@pytest.fixture
def fake_ai(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """把 AI 客户端换成空壳（测试环境没有 key 也能跑）；识别函数由各用例按文件名打桩。"""
    monkeypatch.setattr(import_review, "ai_client", fx.fake_ai_client)
    return monkeypatch


def recognize_by_filename(
    mapping: dict[str, Recognition | Exception],
) -> Callable[..., Coroutine[Any, Any, Recognition]]:
    """按文件名子串返回预设识别结果的假识别函数。"""
    async def fake(client: AsyncClient, *, filename: str, data: bytes) -> Recognition:
        for marker, outcome in mapping.items():
            if marker in filename:
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
        raise AssertionError(f"没有为 {filename} 准备识别结果")

    return fake


def recognized(**overrides: Any) -> Recognition:
    """一份识别正常的固定期限合同；用例按需覆盖姓名、身份证号、起止日期。"""
    fields: dict[str, Any] = {
        "name": NO_SUCH_NAME, "id_card": None, "id_card_valid": False,
        "term_kind": "fixed", "start_date": date(2015, 3, 1), "end_date": date(2018, 2, 28),
        "sources": {"person": "region", "term": "region"},
        "regions": {
            "person": {"page": 1, "rect": list(contract_recognize.PERSON_REGION)},
            "term": {"page": 2, "rect": list(contract_recognize.TERM_REGION)},
        },
    }
    fields.update(overrides)
    return Recognition(**fields)


def codes(flags: list[dict[str, str]]) -> list[str]:
    return [flag["code"] for flag in flags]


async def upload(client: AsyncClient, filename: str, data: bytes = SCAN) -> dict[str, Any]:
    """上传一份扫描件，返回核对页用的这一行。"""
    res = await client.post(f"{IMPORT}/files", files={"file": (filename, data, "application/pdf")})
    assert res.status_code == 200, res.text
    row: dict[str, Any] = res.json()["data"]
    return row


async def upload_all(client: AsyncClient, files: dict[str, bytes]) -> dict[str, dict[str, Any]]:
    """上传多份，返回 {文件名: 行}。"""
    return {filename: await upload(client, filename, data) for filename, data in files.items()}


def staged_keys(rows: dict[str, dict[str, Any]]) -> list[str]:
    return [row["storage_key"] for row in rows.values()]


def confirmed(rows: dict[str, dict[str, Any]], **edits: dict[str, Any]) -> list[dict[str, Any]]:
    """核对页确认后送推算的行：用对上的员工和确认的起止日期（前端就是这么拼的）。"""
    payload = []
    for filename, row in rows.items():
        if row["employee"] is None or row["recognized"] is None:
            continue
        found = row["recognized"]
        payload.append({
            "key": row["key"], "employee_number": row["employee"]["employee_number"],
            "start_date": found["start_date"], "end_date": found["end_date"], "seq_no": None,
        } | edits.get(filename, {}))
    return payload


async def sequence(client: AsyncClient, payload: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    res = await client.post(f"{IMPORT}/sequence", json={"rows": payload})
    assert res.status_code == 200, res.text
    return {item["key"]: item for item in res.json()["data"]}


def commit_rows(rows: dict[str, dict[str, Any]], seq: dict[str, dict[str, Any]], *filenames: str) -> list[dict[str, Any]]:
    """核对页勾选提交的行。"""
    return [
        {
            "key": row["key"], "storage_key": row["storage_key"], "filename": row["filename"],
            "employee_number": row["employee"]["employee_number"],
            "start_date": row["recognized"]["start_date"],
            "end_date": row["recognized"]["end_date"],
            "seq_no": seq[row["key"]]["seq_no"],
            "existing_contract_id": (
                seq[row["key"]]["existing_contract"]["id"]
                if seq[row["key"]]["existing_contract"] else None
            ),
        }
        for filename, row in rows.items()
        if (not filenames or filename in filenames) and seq[row["key"]]["seq_no"] is not None
    ]


# ─── 文件名线索 ───


def test_filename_hints_name_and_employee_number() -> None:
    """文件名里写了姓名或工号的拿来对人：合同字样、次数字样、序号都不算姓名；日期段不当工号。"""
    known = {"111003118", "111003255"}
    hints = archive_batch_import.filename_hints("12李慕白劳动合同.pdf", known)
    assert (hints.name, hints.employee_number) == ("李慕白", None)
    hints = archive_batch_import.filename_hints("令狐冲-第二次续签合同.pdf", known)
    assert (hints.name, hints.employee_number) == ("令狐冲", None)
    hints = archive_batch_import.filename_hints("张三-111003118.pdf", known)
    assert (hints.name, hints.employee_number) == ("张三", "111003118")
    hints = archive_batch_import.filename_hints("20250701合同.pdf", known)
    assert (hints.name, hints.employee_number) == (None, None)
    hints = archive_batch_import.filename_hints("扫描件_0001.pdf", known)
    assert (hints.name, hints.employee_number) == (None, None)


# ─── 上传与预览 ───


@pytest.mark.asyncio
async def test_upload_rejects_files_that_cannot_be_previewed(client: AsyncClient, db_session: AsyncSession) -> None:
    """只收能打开、没设密码、页数合理的 PDF：图片、Word、加密的、超厚的一律拒收并说明原因。"""
    cases = [
        ("假的.pdf", fx.PNG, "不匹配"),
        ("合同.docx", b"PK\x03\x04word", "仅支持 PDF 扫描件"),
        ("合同.png", fx.PNG, "仅支持 PDF 扫描件"),
        ("加密.pdf", fx.encrypted_scan(), "打开密码"),
        ("空.pdf", b"", "不能为空"),
        ("太厚.pdf", fx.make_scan(pages=61), "不能超过"),
    ]
    for filename, data, expected in cases:
        res = await client.post(f"{IMPORT}/files", files={"file": (filename, data, "application/pdf")})
        assert res.status_code == 422, (filename, res.text)
        assert expected in res.json()["message"]


@pytest.mark.asyncio
async def test_preview_returns_each_page_as_an_image(client: AsyncClient, db_session: AsyncSession, fake_ai: pytest.MonkeyPatch) -> None:
    """核对页按页取扫描件的图来看，也能放大某一块区域（识别时读的是哪一块就放大哪一块）；
    页码、区域、暂存键不合法的报 422。"""
    fake_ai.setattr(import_review, "recognize_file", recognize_by_filename({"": recognized()}))
    [row] = (await upload_all(client, {"合同.pdf": SCAN})).values()
    try:
        res = await client.get(
            f"{IMPORT}/page", params={"storage_key": row["storage_key"], "page": 2, "dpi": 150},
        )
        assert res.status_code == 200, res.text
        assert res.headers["content-type"] == "image/jpeg"
        assert res.content.startswith(b"\xff\xd8")
        page = res.content

        res = await client.get(f"{IMPORT}/page", params={"storage_key": row["storage_key"], "page": 6})
        assert res.status_code == 422 and "页码" in res.json()["message"]
        res = await client.get(f"{IMPORT}/page", params={"storage_key": "contracts/x.pdf", "page": 1})
        assert res.status_code == 422 and "不合法" in res.json()["message"]
        res = await client.get(f"{IMPORT}/page", params={"storage_key": row["storage_key"], "page": 1, "dpi": 999})
        assert res.status_code == 422

        qs = {"storage_key": row["storage_key"], "page": 1, "rect": "0.06,0.56,0.96,0.79"}
        res = await client.get(f"{IMPORT}/crop", params=qs)
        assert res.status_code == 200, res.text
        assert res.headers["content-type"] == "image/jpeg" and res.content.startswith(b"\xff\xd8")
        assert len(res.content) < len(page)  # 只是页面上的一块，比整页图小
        res = await client.get(f"{IMPORT}/crop", params=qs | {"rect": "0.9,0.1,0.2,0.5"})
        assert res.status_code == 422 and "区域" in res.json()["message"]
        res = await client.get(f"{IMPORT}/crop", params=qs | {"page": 9})
        assert res.status_code == 422 and "页码" in res.json()["message"]
    finally:
        await fx.cleanup(db_session, keys=[row["storage_key"]])


@pytest.mark.asyncio
async def test_import_options_only_list_employees_in_service(client: AsyncClient, db_session: AsyncSession) -> None:
    """核对页补选只搜得到在职员工。"""
    active = await fx.employee(db_session, name=f"补选在{uuid4().hex[:4]}")
    left = await fx.employee(db_session, name=f"补选离{uuid4().hex[:4]}", status="离职")
    res = await client.get(f"{IMPORT}/options", params={"keyword": "补选"})
    numbers = [o["employee_number"] for o in res.json()["data"]]
    assert active.employee_number in numbers and left.employee_number not in numbers


# ─── 识别 + 对人 + 推算 + 提交 ───


@pytest.mark.asyncio
async def test_batch_import_end_to_end(client: AsyncClient, db_session: AsyncSession, fake_ai: pytest.MonkeyPatch) -> None:
    """三份扫描一次导入：身份证号对上人，按时间线推出第 2、3 次，建合同并挂上扫描件。"""
    veteran = await fx.employee(db_session, hire_date=HIRE, id_card=fx.fake_id_card(1))
    newbie = await fx.employee(db_session, hire_date=date(2020, 6, 1), name="糜初桓")
    fake_ai.setattr(import_review, "recognize_file", recognize_by_filename({
        "第二份": recognized(name="手写辨认", id_card=veteran.id_card, id_card_valid=True,
                             start_date=date(2018, 3, 1), end_date=date(2024, 2, 29)),
        "第三份": recognized(name="手写辨认", id_card=veteran.id_card, id_card_valid=True,
                             term_kind="open", start_date=date(2024, 3, 1), end_date=None),
        newbie.name: recognized(name=newbie.name, start_date=date(2020, 6, 1), end_date=date(2023, 5, 31)),
    }))
    rows = await upload_all(client, {
        "第二份.pdf": SCAN, "第三份.pdf": SCAN, f"{newbie.name}合同.pdf": SCAN,
    })
    created_ids: list[UUID] = []
    try:
        second = rows["第二份.pdf"]
        assert (second["page_count"], second["size"], second["status"]) == (5, len(SCAN), "recognized")
        # 身份证号精确对上员工：没有任何要人处理的地方
        assert second["employee"]["employee_number"] == veteran.employee_number
        assert second["flags"] == []
        found = second["recognized"]
        assert (found["id_card"], found["id_card_valid"]) == (veteran.id_card, True)  # 给全值供逐位确认
        assert (found["term_kind"], found["start_date"], found["end_date"]) == ("fixed", "2018-03-01", "2024-02-29")
        # 实际读的那块页面带回核对页放大显示
        assert found["regions"]["person"] == {"page": 1, "rect": list(contract_recognize.PERSON_REGION)}
        assert found["sources"] == {"person": "region", "term": "region"}

        # 合同上的身份证号没读出来：按文件名里的姓名对上，提示确认是本人
        newbie_row = rows[f"{newbie.name}合同.pdf"]
        assert newbie_row["employee"]["employee_number"] == newbie.employee_number
        assert codes(newbie_row["flags"]) == ["id_missing", "matched_by_filename"]

        seq = await sequence(client, confirmed(rows))
        assert seq[second["key"]]["seq_no"] == 2
        assert codes(seq[second["key"]]["flags"]) == ["not_from_hire"]
        assert seq[rows["第三份.pdf"]["key"]]["seq_no"] == 3
        assert seq[newbie_row["key"]]["seq_no"] == 1

        res = await client.post(f"{IMPORT}/commit", json={"rows": commit_rows(rows, seq)})
        assert res.status_code == 200, res.text
        assert res.json()["data"]["summary"] == {"imported": 3, "failed": 0}

        contracts = await fx.rows_of(db_session, veteran.employee_number)
        created_ids = [c.id for c in contracts] + await _ids_of(db_session, newbie.employee_number)
        assert [(c.seq_no, c.term_type, c.origin) for c in contracts] == [
            (2, LaborContract.TERM_FIXED_6Y, LaborContract.ORIGIN_IMPORT),
            (3, LaborContract.TERM_OPEN, LaborContract.ORIGIN_IMPORT),
        ]
        assert contracts[0].name == veteran.name and contracts[0].sign_date is None
        versions = await repo.list_versions(db_session, contracts[0].id)
        assert len(versions) == 1 and versions[0].source == ContractArchiveVersion.SOURCE_BATCH
        assert contracts[0].archive_status == LaborContract.ARCHIVE_ARCHIVED
        # 暂存文件搬进正式归档后清掉
        assert all(read_object(archive_service.MODULE, key) is None for key in staged_keys(rows))
    finally:
        ids = created_ids or (
            [c.id for c in await fx.rows_of(db_session, veteran.employee_number)]
            + await _ids_of(db_session, newbie.employee_number)
        )
        await fx.cleanup(db_session, ids, keys=staged_keys(rows))


async def _ids_of(db: AsyncSession, employee_number: str) -> list[UUID]:
    return [c.id for c in await fx.rows_of(db, employee_number)]


@pytest.mark.asyncio
async def test_batch_import_attaches_scan_to_existing_contract(client: AsyncClient, db_session: AsyncSession, fake_ai: pytest.MonkeyPatch) -> None:
    """系统里已有同一份合同（同工号、同起始日）：不再建合同，只挂扫描件。"""
    owner = await fx.employee(db_session, hire_date=HIRE, id_card=fx.fake_id_card(2))
    existing = await fx.contract(
        db_session, owner, seq_no=2, start_date=date(2018, 3, 1), end_date=date(2024, 2, 29),
    )
    fake_ai.setattr(import_review, "recognize_file", recognize_by_filename({
        "合同": recognized(id_card=owner.id_card, id_card_valid=True,
                           start_date=date(2018, 3, 1), end_date=date(2024, 2, 29)),
    }))
    [row] = (await upload_all(client, {"合同.pdf": SCAN})).values()
    try:
        seq = await sequence(client, confirmed({"合同.pdf": row}))
        [item] = list(seq.values())
        assert item["existing_contract"] == {
            "id": str(existing.id), "seq_no": 2, "archive_status": "unarchived",
        }

        res = await client.post(f"{IMPORT}/commit", json={"rows": commit_rows({"合同.pdf": row}, seq)})
        assert res.status_code == 200, res.text
        assert res.json()["data"]["summary"] == {"imported": 1, "failed": 0}
        # 没有重复建合同，扫描件挂到了已有那份上
        rows_after = await fx.rows_of(db_session, owner.employee_number)
        assert [c.id for c in rows_after] == [existing.id]
        assert len(await repo.list_versions(db_session, existing.id)) == 1
    finally:
        await fx.cleanup(db_session, [existing.id], keys=[row["storage_key"]])


@pytest.mark.asyncio
async def test_batch_import_replaces_scan_of_archived_contract(client: AsyncClient, db_session: AsyncSession, fake_ai: pytest.MonkeyPatch, test_user: User) -> None:
    """已有扫描件的合同：导入即替换当前件（按换传规则留下原因），旧件保留为历史归档。

    核对页对这类行明写「替换现有扫描件」，所以后端不能因为缺换传原因把这一行拒掉。
    """
    owner = await fx.employee(db_session, hire_date=HIRE, id_card=fx.fake_id_card(9))
    existing = await fx.contract(
        db_session, owner, seq_no=2, start_date=date(2018, 3, 1), end_date=date(2024, 2, 29),
    )
    old_version = await archive_service.create_archive_version(
        db_session, contract=existing, file_bytes=fx.PNG, filename="旧扫描件.png", user=test_user,
    )
    fake_ai.setattr(import_review, "recognize_file", recognize_by_filename({
        "合同": recognized(id_card=owner.id_card, id_card_valid=True,
                           start_date=date(2018, 3, 1), end_date=date(2024, 2, 29)),
    }))
    [row] = (await upload_all(client, {"合同.pdf": SCAN})).values()
    try:
        seq = await sequence(client, confirmed({"合同.pdf": row}))
        [item] = list(seq.values())
        assert item["existing_contract"]["archive_status"] == "archived"

        res = await client.post(f"{IMPORT}/commit", json={"rows": commit_rows({"合同.pdf": row}, seq)})
        assert res.status_code == 200, res.text
        assert res.json()["data"]["summary"] == {"imported": 1, "failed": 0}

        # 没有重复建合同；新件成为当前版，旧件降为历史版并保留文件
        assert [c.id for c in await fx.rows_of(db_session, owner.employee_number)] == [existing.id]
        versions = await repo.list_versions(db_session, existing.id)
        assert [(v.version_no, v.is_current) for v in versions] == [(2, True), (1, False)]
        assert "批量导入替换" in (versions[0].reason or "")  # 换传原因的规则也照走
        assert read_object(archive_service.MODULE, old_version.storage_key) is not None
    finally:
        await fx.cleanup(db_session, [existing.id], keys=[row["storage_key"]])


@pytest.mark.asyncio
async def test_review_flags_situations_needing_a_person(client: AsyncClient, db_session: AsyncSession, fake_ai: pytest.MonkeyPatch) -> None:
    """对不上人、同名多人、已离职、文件名与身份证对上的不是同一人、身份证读错或档案没登记的都要人确认；
    年限与起止日期对不上、版式偏移、任务期限的提示核对；识别失败的行标出来可以重试。"""
    same_name = "同名人"
    await fx.employee(db_session, name=same_name, id_card=fx.fake_id_card(3))
    await fx.employee(db_session, name=same_name)
    await fx.employee(db_session, name=same_name)
    unique = await fx.employee(db_session, name="宓昀喆")
    departed = await fx.employee(db_session, id_card=fx.fake_id_card(4))
    db_session.add(DepartureRecord(
        name=departed.name, employee_number=departed.employee_number, department=departed.department,
        position="专员", offboarding_type="个人原因", offboarding_date=date.today(),
    ))
    await db_session.flush()
    await fx.employee(db_session, name="张三")
    id_owner = await fx.employee(db_session, id_card=fx.fake_id_card(5))
    other = await fx.employee(db_session)
    unregistered = await fx.employee(db_session, name="戎昀晞")
    by_id = {"id_card": id_owner.id_card, "id_card_valid": True}

    fake_ai.setattr(import_review, "recognize_file", recognize_by_filename({
        "查无此人": recognized(name=NO_SUCH_NAME),
        "同名": recognized(name=same_name),
        "离职": recognized(id_card=departed.id_card, id_card_valid=True),
        "张三合同": recognized(name="手写辨认", **by_id),  # 文件名里写的是档案里另一个人
        f"合同_{other.employee_number}": recognized(**by_id),
        "校验位不对": recognized(id_card="990101199001000000"),
        unregistered.name: recognized(name="手写辨认", id_card=fx.fake_id_card(50), id_card_valid=True),
        "手写姓名": recognized(name=unique.name),
        "期限对不上": recognized(name=unique.name, start_date=date(2024, 1, 1),
                                 end_date=date(2025, 1, 1), years_text="叁"),
        "版式偏移": recognized(name=unique.name, sources={"person": "located", "term": "page"}),
        "任务期限": recognized(name=unique.name, term_kind="task"),
        "缺起始日": recognized(name=unique.name, start_date=None),
        "无固定期限": recognized(name=unique.name, term_kind="open", end_date=None),
        "识别失败": RecognitionError("识别失败（HTTP 500）"),
    }))
    rows = await upload_all(client, {
        "查无此人.pdf": SCAN, "同名.pdf": SCAN, "离职.pdf": SCAN, "张三合同.pdf": SCAN,
        f"合同_{other.employee_number}.pdf": SCAN, "校验位不对.pdf": SCAN,
        f"{unregistered.name}合同.pdf": SCAN, "手写姓名.pdf": SCAN, "期限对不上.pdf": SCAN,
        "版式偏移.pdf": SCAN, "任务期限.pdf": SCAN, "缺起始日.pdf": SCAN,
        "无固定期限.pdf": SCAN, "识别失败.pdf": SCAN,
    })
    try:
        unknown = rows["查无此人.pdf"]
        assert unknown["employee"] is None and codes(unknown["flags"]) == ["id_missing", "unmatched"]

        ambiguous = rows["同名.pdf"]
        assert ambiguous["employee"] is None
        assert len(ambiguous["candidates"]) == 3  # 三位同名的在职员工都列出来供选择
        assert codes(ambiguous["flags"]) == ["id_missing", "ambiguous"]

        left = rows["离职.pdf"]
        assert left["employee"]["employee_number"] == departed.employee_number
        assert codes(left["flags"]) == ["departed"]

        # 身份证对上了，但文件名里写的是别人的名字 / 别人的工号
        conflict = rows["张三合同.pdf"]
        assert conflict["employee"]["employee_number"] == id_owner.employee_number
        assert codes(conflict["flags"]) == ["name_conflict"]
        numbered = rows[f"合同_{other.employee_number}.pdf"]
        assert codes(numbered["flags"]) == ["number_conflict"]

        # 身份证号读错一位（校验位不对）、读对了但档案里没登记：都按不了身份证对人
        bad_id = rows["校验位不对.pdf"]
        assert bad_id["employee"] is None
        assert codes(bad_id["flags"]) == ["id_card_invalid", "unmatched"]
        not_registered = rows[f"{unregistered.name}合同.pdf"]
        assert not_registered["employee"]["employee_number"] == unregistered.employee_number
        assert codes(not_registered["flags"]) == ["id_not_in_roster", "matched_by_filename"]

        assert codes(rows["手写姓名.pdf"]["flags"]) == ["id_missing", "matched_by_handwriting"]
        assert "term_inconsistent" in codes(rows["期限对不上.pdf"]["flags"])
        assert "layout_shifted" in codes(rows["版式偏移.pdf"]["flags"])
        assert "task_term" in codes(rows["任务期限.pdf"]["flags"])
        assert "start_missing" in codes(rows["缺起始日.pdf"]["flags"])
        assert "end_missing" not in codes(rows["无固定期限.pdf"]["flags"])

        failed = rows["识别失败.pdf"]
        assert failed["status"] == "failed" and failed["error"] == "识别失败（HTTP 500）"
        assert failed["recognized"] is None and failed["employee"] is None
    finally:
        await fx.cleanup(db_session, keys=staged_keys(rows))


@pytest.mark.asyncio
async def test_sequence_blocks_duplicates_and_bad_numbers(client: AsyncClient, db_session: AsyncSession, fake_ai: pytest.MonkeyPatch) -> None:
    """同一份合同传了两个文件只让第一行导入；到期日不晚于起始日、人工填的次数撞车都被拦下来。"""
    owner = await fx.employee(db_session, hire_date=HIRE, id_card=fx.fake_id_card(6))
    by_id = {"id_card": owner.id_card, "id_card_valid": True}
    fake_ai.setattr(import_review, "recognize_file", recognize_by_filename({
        "第一份": recognized(**by_id, start_date=HIRE, end_date=date(2018, 2, 28)),
        "第一份重复": recognized(**by_id, start_date=HIRE, end_date=date(2018, 2, 28)),
        "第二份": recognized(**by_id, start_date=date(2018, 3, 1), end_date=date(2024, 2, 29)),
    }))
    rows = await upload_all(client, {"第一份.pdf": SCAN, "第一份重复.pdf": SCAN, "第二份.pdf": SCAN})
    try:
        edits: dict[str, dict[str, Any]] = {
            "第一份重复.pdf": {"seq_no": 1}, "第二份.pdf": {"end_date": "2018-03-01"},
        }
        payload = confirmed(rows, **edits)
        seq = await sequence(client, payload)
        assert seq[rows["第一份.pdf"]["key"]]["seq_no"] == 1
        duplicate = seq[rows["第一份重复.pdf"]["key"]]
        assert duplicate["seq_no"] is None and codes(duplicate["flags"]) == ["duplicate_in_batch"]
        assert seq[rows["第二份.pdf"]["key"]]["seq_no"] is None
        assert codes(seq[rows["第二份.pdf"]["key"]]["flags"]) == ["period_invalid"]

        # 改正后重推：第二份顺下来是第 2 次
        seq = await sequence(client, confirmed(rows, **{"第一份重复.pdf": {"seq_no": 1}}))
        assert seq[rows["第二份.pdf"]["key"]]["seq_no"] == 2
    finally:
        await fx.cleanup(db_session, keys=staged_keys(rows))


@pytest.mark.asyncio
async def test_commit_failure_isolates_the_row(client: AsyncClient, db_session: AsyncSession, fake_ai: pytest.MonkeyPatch) -> None:
    """一行失败（暂存文件失效）只回滚这一行，不留「建了合同却没挂上扫描件」的半截行；其它行照常导入。"""
    owner = await fx.employee(db_session, hire_date=HIRE, id_card=fx.fake_id_card(7))
    fake_ai.setattr(import_review, "recognize_file", recognize_by_filename({
        "好": recognized(id_card=owner.id_card, id_card_valid=True,
                         start_date=HIRE, end_date=date(2018, 2, 28)),
    }))
    [good_row] = (await upload_all(client, {"好的.pdf": SCAN})).values()
    created_ids: list[UUID] = []
    try:
        seq = await sequence(client, confirmed({"好的.pdf": good_row}))
        [good] = commit_rows({"好的.pdf": good_row}, seq)
        res = await client.post(f"{IMPORT}/commit", json={"rows": [
            good,
            {**good, "key": "broken", "storage_key": f"{archive_batch_import.STAGING_PREFIX}x/y.pdf",
             "filename": "坏的.pdf", "seq_no": 2, "end_date": None, "start_date": "2024-03-01"},
        ]})
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["summary"] == {"imported": 1, "failed": 1}
        assert "失效" in data["results"][1]["error"]

        contracts = await fx.rows_of(db_session, owner.employee_number)
        created_ids = [c.id for c in contracts]
        assert [c.seq_no for c in contracts] == [1]  # 第 2 次那行没有留下半截合同
    finally:
        ids = created_ids or [c.id for c in await fx.rows_of(db_session, owner.employee_number)]
        await fx.cleanup(db_session, ids, keys=staged_keys({"好的.pdf": good_row}))


# ─── AI 不可用 / 移除暂存 / 重新识别 ───


@pytest.mark.asyncio
async def test_upload_without_ai_keeps_the_file_for_manual_entry(client: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    """AI 没配置：文件照常入暂存、预览可用，这一行标成识别失败并提示手工填写。"""
    monkeypatch.setattr(contract_recognize, "HR_AI_API_KEY", "")
    row = await upload(client, "合同.pdf")
    try:
        assert row["status"] == "failed" and "AI 服务未配置" in row["error"]
        assert row["recognized"] is None
        stored = read_object(archive_service.MODULE, row["storage_key"])
        assert stored is not None
        assert stored[0] == SCAN
        res = await client.get(f"{IMPORT}/page", params={"storage_key": row["storage_key"], "page": 1})
        assert res.status_code == 200 and res.content.startswith(b"\xff\xd8")
    finally:
        await fx.cleanup(db_session, keys=[row["storage_key"]])


@pytest.mark.asyncio
async def test_discard_removes_staged_files_and_recognition_can_be_retried(client: AsyncClient, db_session: AsyncSession, fake_ai: pytest.MonkeyPatch) -> None:
    """识别失败的文件可以重试；核对页里移除的文件从暂存区删掉，暂存区以外的键不动。"""
    owner = await fx.employee(db_session, id_card=fx.fake_id_card(8))
    fake_ai.setattr(import_review, "recognize_file", recognize_by_filename({
        "合同": RecognitionError("识别请求失败：ConnectTimeout"),
    }))
    row = await upload(client, "合同.pdf")
    try:
        assert row["status"] == "failed" and "识别请求失败" in row["error"]

        fake_ai.setattr(import_review, "recognize_file", recognize_by_filename({
            "合同": recognized(id_card=owner.id_card, id_card_valid=True),
        }))
        res = await client.post(f"{IMPORT}/recognize", json={"rows": [
            {"key": row["key"], "storage_key": row["storage_key"], "filename": row["filename"]},
        ]})
        assert res.status_code == 200, res.text
        [retried] = res.json()["data"]
        assert retried["status"] == "recognized"
        assert retried["employee"]["employee_number"] == owner.employee_number

        res = await client.post(f"{IMPORT}/files/discard", json={
            "storage_keys": [row["storage_key"], "contracts/../secret.pdf", "hr/other.pdf"],
        })
        assert res.status_code == 200 and res.json()["data"]["removed"] == 1
        assert read_object(archive_service.MODULE, row["storage_key"]) is None
    finally:
        await fx.cleanup(db_session, keys=[row["storage_key"]])
