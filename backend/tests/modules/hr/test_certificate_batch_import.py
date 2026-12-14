"""证件批量导入：归属口径（身份证号优先、姓名兜底、矛盾转人工）、按类别拆行，
以及「逐份上传入暂存 → 识别对人 → 确认提交」的完整流程。AI 接口用 httpx.MockTransport 模拟。

测试跑在共享开发库的事务里（结束回滚）；落到本地对象存储的暂存件 / 正式件不随事务回滚，
用例在 finally 里物理清理。
"""

from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import file_storage
from app.core import storage as object_storage
from app.core.file_storage import cleanup_object, read_object, store_object
from app.modules.hr.models import EmployeeCertificate
from app.modules.hr.service import certificate_batch_import as batch
from app.modules.hr.service import certificate_scan as scan
from app.modules.hr.service import employee_certificate as cert_service
from tests.modules.hr import certificate_fixtures as cf
from tests.modules.hr import labor_contract_fixtures as fx

API = "/api/v1/hr/certificates/batch-import"
ID = cf.id_card_with_birth(15)
OTHER_ID = cf.id_card_with_birth(20)
NO_HINTS = batch.FilenameHints(name=None, number=None)


def _page(*reads: dict[str, Any]) -> list[list[list[dict[str, Any]]]]:
    """一页的读数：每个参数是一遍读到的证件对象。"""
    return [[[read] for read in reads]]


def _recognized(*page_groups: list[list[list[dict[str, Any]]]], ocr: list[str] | None = None) -> scan.ScanRecognition:
    """把若干 _page(...) 的结果拼成一份多页扫描件的识别结论。"""
    pages = [page for group in page_groups for page in group]
    return scan.assemble(pages, ocr or [""] * len(pages))


def _staged(key: str = "k", filename: str = "扫描件.pdf") -> batch.StagedFile:
    return batch.StagedFile(
        key=key, storage_key=f"{batch.STAGING_PREFIX}{date.today():%Y%m%d}/{key}.pdf",
        filename=filename, size=10, page_count=len(key), content_type="application/pdf",
    )


def _commit_row(row: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    """识别行 → 提交行（补选员工 / 改类别走 overrides）。"""
    payload = {
        "storage_key": row["storage_key"],
        "filename": row["filename"],
        "employee_id": (row["employee"] or {}).get("id"),
        "category": row["category"],
        "certificate_name": row["certificate_name"],
        "certificate_no": row["certificate_no"],
        "issue_date": row["issue_date"],
        "expiry_date": row["expiry_date"],
        "is_permanent": row["is_permanent"],
        "remark": row["remark"],
        "pages": row["pages"],
    }
    payload.update(overrides)
    return payload


async def _current_certs(db: AsyncSession, employee_ids: list[Any]) -> list[EmployeeCertificate]:
    return list((await db.execute(
        select(EmployeeCertificate).where(
            EmployeeCertificate.employee_id.in_(employee_ids),
            EmployeeCertificate.is_deleted.is_(False),
        )
    )).scalars().all())


def _cleanup(*keys: Any) -> None:
    """物理删除测试写进本地对象存储的文件（DB 行随事务回滚，文件不会）。"""
    for key in keys:
        if isinstance(key, str):
            cleanup_object(cert_service.MODULE, key)


def _use_ai(monkeypatch: pytest.MonkeyPatch, script: dict[str, httpx.Response]) -> None:
    """把 AI 客户端换成假的：视觉 / OCR 各按脚本里的响应回，测试中途可以换脚本来演接口恢复。"""
    monkeypatch.setattr(
        scan, "ai_client",
        lambda: cf.scripted_ai(lambda: script["vision"], lambda: script["ocr"]),
    )


# ─── 归属 ───


def test_attribution_prefers_id_card_even_when_name_is_misread() -> None:
    """身份证号在档案里精确命中 → 自动归属；带生僻字的姓名被读成别的字只提示，不打回人工。"""
    entry = cf.roster_entry("陈甲霖", id_card=ID)
    recognition = _recognized(
        _page(cf.id_card_doc(name="陈垦霖", number=ID)), _page(cf.diploma_doc(name="陈垦霖")),
    )
    result = batch.attribute(recognition=recognition, roster=cf.roster(entry), hints=NO_HINTS)
    assert result.status == batch.STATUS_OK
    assert result.match_kind == batch.MATCH_ID_CARD and result.employee is not None
    assert result.employee.id == entry.id and result.error is None
    assert any("生僻字" in note for note in result.notes)


def test_id_card_not_in_roster_falls_back_to_name_only_when_it_is_safe() -> None:
    """身份证号在档案里没有时：姓名对上的人档案里没登记身份证号 → 按姓名自动归属并标明；
    姓名对上的人档案里是另一个身份证号 → 不自动归属（可能是同名的别人），把人带上供确认；
    连姓名也对不上 → 等人工选人。"""
    recognition = _recognized(_page(cf.id_card_doc(name="张三", number=ID)))

    entry = cf.roster_entry("张三")
    result = batch.attribute(recognition=recognition, roster=cf.roster(entry), hints=NO_HINTS)
    assert result.status == batch.STATUS_OK and result.match_kind == batch.MATCH_NAME
    assert result.employee is not None and result.employee.id == entry.id
    assert "没有登记" in result.notes[0]

    entry = cf.roster_entry("张三", id_card=OTHER_ID)
    result = batch.attribute(recognition=recognition, roster=cf.roster(entry), hints=NO_HINTS)
    assert result.status == batch.STATUS_CONFLICT and result.match_kind is None
    assert result.employee is not None and result.employee.id == entry.id
    assert "身份证号" in (result.error or "") and "不一样" in (result.error or "")

    result = batch.attribute(
        recognition=recognition, roster=cf.roster(cf.roster_entry("李四", id_card=OTHER_ID)),
        hints=batch.FilenameHints(name=None, number=None),
    )
    assert result.status == batch.STATUS_UNMATCHED and result.employee is None
    assert "花名册" in (result.error or "")


def test_document_without_id_card_is_matched_by_name() -> None:
    """单独的健康证没有身份证号：证件上姓名唯一对上 → 自动归属并说明是按姓名对的；
    重名 → 待选并给出候选；姓名对不上 → 等人工选人。"""
    roster = cf.roster(cf.roster_entry("张三"), cf.roster_entry("王五"), cf.roster_entry("王五"))

    result = batch.attribute(
        recognition=_recognized(_page(cf.other_doc(name="张三"), cf.other_doc(name="张三"))),
        roster=roster, hints=NO_HINTS,
    )
    assert result.status == batch.STATUS_OK and result.match_kind == batch.MATCH_NAME
    assert "没有身份证号" in result.notes[0]

    result = batch.attribute(
        recognition=_recognized(_page(cf.other_doc(name="王五"))), roster=roster, hints=NO_HINTS,
    )
    assert result.status == batch.STATUS_AMBIGUOUS and len(result.candidates) == 2
    assert "2 位" in (result.error or "")

    result = batch.attribute(
        recognition=_recognized(_page(cf.other_doc(name="赵六"))), roster=roster, hints=NO_HINTS,
    )
    assert result.status == batch.STATUS_UNMATCHED and result.candidates == []


def test_unreliable_id_number_is_not_used_for_matching() -> None:
    """身份证号没读准（校验位不过）：不拿它对人，退到姓名；提示里说明身份证号没读准、是按姓名对的。"""
    misread = ID[:10] + ("0" if ID[10] != "0" else "1") + ID[11:]
    entry = cf.roster_entry("张三", id_card=OTHER_ID)
    recognition = _recognized(_page(cf.id_card_doc(name="张三", number=misread), cf.id_card_doc(name="张三", number=misread)))
    assert recognition.id_card is not None and recognition.id_card.number is None

    result = batch.attribute(recognition=recognition, roster=cf.roster(entry), hints=NO_HINTS)
    assert result.status == batch.STATUS_OK and result.match_kind == batch.MATCH_NAME
    assert "没有读准" in result.notes[0]


def test_file_with_two_peoples_certificates_needs_confirmation() -> None:
    """身份证号对上了人，但同一文件里毕业证上的出生日期和身份证号里的不一样（疑似混装两个人的证件）：
    不自动归属，带上对上的人等人确认。"""
    entry = cf.roster_entry("张三", id_card=ID)
    recognition = _recognized(
        _page(cf.id_card_doc(name="张三", number=ID)), _page(cf.diploma_doc(birth="1991-02-02")),
    )
    result = batch.attribute(recognition=recognition, roster=cf.roster(entry), hints=NO_HINTS)
    assert result.status == batch.STATUS_CONFLICT and result.match_kind == batch.MATCH_ID_CARD
    assert result.employee is not None and result.employee.id == entry.id
    assert "出生日期" in (result.error or "")


def test_another_employees_certificate_in_the_same_file_needs_confirmation() -> None:
    """身份证号对上了张三，但同一份文件里还读到李四的姓名（毕业证上没读出出生日期，光靠日期发现不了）：
    不能整份归给张三，转人工确认；文件名里写了别人只是标签，不据此打回人工。"""
    zhang, li = cf.roster_entry("张三", id_card=ID), cf.roster_entry("李四")
    recognition = _recognized(
        _page(cf.id_card_doc(name="张三", number=ID)), _page(cf.diploma_doc(name="李四", birth=None)),
    )
    result = batch.attribute(recognition=recognition, roster=cf.roster(zhang, li), hints=NO_HINTS)
    assert result.status == batch.STATUS_CONFLICT and result.match_kind == batch.MATCH_ID_CARD
    assert result.employee is not None and result.employee.id == zhang.id
    assert "李四" in (result.error or "") and "另一位员工" in (result.error or "")

    # 文件名写错（「李四-身份证.pdf」里其实是张三的身份证）：仍按身份证号自动归属
    result = batch.attribute(
        recognition=_recognized(_page(cf.id_card_doc(name="张三", number=ID))),
        roster=cf.roster(zhang, li),
        hints=batch.FilenameHints(name="李四", number=None),
    )
    assert result.status == batch.STATUS_OK and result.match_kind == batch.MATCH_ID_CARD
    assert result.employee is not None and result.employee.id == zhang.id


def test_filename_employee_number_is_the_last_clue() -> None:
    """证件上没读出姓名、也没有身份证号时：文件名里写了已知工号的还能对上人，并说明是按文件名对的。"""
    entry = cf.roster_entry("张三", employee_number="111000002")
    recognition = _recognized(_page(cf.other_doc(name=None)))
    hints = batch.filename_hints("111000002_健康证.jpg", {"111000002"})
    result = batch.attribute(recognition=recognition, roster=cf.roster(entry), hints=hints)
    assert result.status == batch.STATUS_OK and result.match_kind == batch.MATCH_FILENAME
    assert "工号" in result.notes[0]


def test_filename_hints_extract_name_and_known_number() -> None:
    """文件名线索：摘掉类别字样后 2~4 个汉字当姓名（姓名直连类别的也认），数字段命中已知工号才算工号；
    纯日期、整段是类别字样的不当姓名。"""
    known = {"111000002"}
    assert batch.filename_hints("张三_身份证.jpg", known) == batch.FilenameHints("张三", None)
    assert batch.filename_hints("王伟芳身份证毕业证书.pdf", set()).name == "王伟芳"
    assert batch.filename_hints("111000002_身份证毕业证.pdf", known) == batch.FilenameHints(None, "111000002")
    assert batch.filename_hints("IMG_20240101_123456.jpg", known) == batch.FilenameHints(None, None)
    assert batch.filename_hints("普通高等学校毕业证书.jpg", known).name is None


# ─── 确认页的行 ───


def test_rows_are_split_per_category_and_diplomas_are_merged() -> None:
    """一份「身份证 + 毕业证 + 学位证」的文件拆成身份证、学历证两行：身份证行带号码和有效期限；
    学历证一行合并毕业证和学位证——名称两个都写、编号记毕业证的、学位和学位证编号写进备注。"""
    entry = cf.roster_entry("张三", id_card=ID)
    recognition = _recognized(
        _page(cf.id_card_doc(name="张三", number=ID)),
        _page(cf.diploma_doc(name="张三")), _page(cf.diploma_doc(scan.DOC_DEGREE, name="张三")),
    )
    rows = batch.build_rows(
        _staged(), recognition, batch.attribute(recognition=recognition, roster=cf.roster(entry), hints=NO_HINTS),
    )

    assert [row["category"] for row in rows] == ["id_card", "graduation"]
    assert len({row["row_id"] for row in rows}) == 2
    assert all(row["status"] == batch.STATUS_OK and row["employee"]["id"] == str(entry.id) for row in rows)
    assert all(row["match_kind"] == batch.MATCH_ID_CARD for row in rows)

    id_row, education_row = rows
    assert id_row["certificate_name"] == "居民身份证" and id_row["certificate_no"] == ID
    assert (id_row["issue_date"], id_row["expiry_date"], id_row["is_permanent"]) == (
        "2020-01-01", "2040-01-01", False,
    )
    assert id_row["pending"] == []

    assert education_row["certificate_name"] == "毕业证书、学位证书"
    assert education_row["certificate_no"] == cf.DIPLOMA_NO
    assert education_row["issue_date"] == "2025-06-02"
    assert education_row["is_permanent"] is True and education_row["expiry_date"] is None  # 学历证不会过期
    assert "学校：测试学院" in education_row["remark"]
    assert f"学位：理学学士；学位证编号：{cf.DEGREE_NO}" in education_row["remark"]


def test_unread_fields_are_left_blank_and_flagged() -> None:
    """没读准的字段留空并在「待补」里列出来，不猜一个值填进去。"""
    entry = cf.roster_entry("张三", id_card=ID)
    recognition = _recognized(
        _page(cf.id_card_doc(name="张三", number=ID, validity=None)),
        _page(cf.diploma_doc(number="990101202505000001"), cf.diploma_doc(number="990101202505000002")),
    )
    rows = batch.build_rows(
        _staged(), recognition, batch.attribute(recognition=recognition, roster=cf.roster(entry), hints=NO_HINTS),
    )
    assert rows[0]["pending"] == ["有效期限"] and rows[0]["expiry_date"] is None
    assert rows[1]["certificate_no"] is None and "证书编号" in rows[1]["pending"]


def _pages_of(*pages: list[list[list[dict[str, Any]]]]) -> dict[str, list[int]]:
    """各页读数 → 每个类别的记录该存的页码（{类别: 页码}）。"""
    return {row["category"]: row["pages"] for row in batch.build_rows(
        _staged(), _recognized(*pages),
        batch.attribute(recognition=_recognized(*pages), roster=cf.roster(), hints=NO_HINTS),
    )}


def test_each_row_remembers_its_own_pages() -> None:
    """身份证在第 1 页、毕业证在第 2 页、学位证在第 3 页：身份证记录存第 1 页，
    学历证记录存第 2、3 页——各存自己那几页，不再每个类别都存一份整个文件。"""
    assert _pages_of(
        _page(cf.id_card_doc(name="张三", number=ID)),
        _page(cf.diploma_doc(name="张三")), _page(cf.diploma_doc(scan.DOC_DEGREE, name="张三")),
    ) == {"id_card": [1], "graduation": [2, 3]}


def test_unclaimed_pages_stay_with_the_nearest_document() -> None:
    """没被任何证件认领的页不丢：证件前面的空白页归第一张，夹在中间和落在末尾的归前一张证件。"""
    assert _pages_of(
        [[[], []]],  # 第 1 页空白
        _page(cf.id_card_doc(name="张三", number=ID)),  # 第 2 页
        [[[], []]],  # 第 3 页空白
        _page(cf.diploma_doc(name="张三")),  # 第 4 页
        [[[], []]],  # 第 5 页空白
    ) == {"id_card": [1, 2, 3], "graduation": [4, 5]}


def test_page_shared_by_id_card_and_diploma_is_stored_in_both() -> None:
    """同一页上既有身份证又有毕业证（拆不开）：这一页两个类别的记录都存。"""
    page = [[cf.id_card_doc(name="张三", number=ID), cf.diploma_doc(name="张三")]] * 2
    assert _pages_of([page]) == {"id_card": [1], "graduation": [1]}


def test_nothing_recognized_becomes_one_unreliable_row() -> None:
    """整份文件什么证件都没识别出来：只出一行「其他」类别，标明识别不可靠，等人手工选员工和类别。"""
    rows = batch.build_rows(
        _staged(), _recognized([[], []]),
        batch.attribute(recognition=_recognized([[], []]), roster=cf.roster(), hints=NO_HINTS),
    )
    assert len(rows) == 1
    assert rows[0]["category"] == "other" and rows[0]["status"] == batch.STATUS_UNRELIABLE
    assert rows[0]["employee"] is None and "没有识别出" in (rows[0]["error"] or "")
    assert rows[0]["storage_key"] == _staged().storage_key
    assert rows[0]["pages"] == [1, 2]  # 什么都没认出来：整份文件都存进这一行


# ─── 上传 → 识别 → 提交 ───


@pytest.mark.asyncio
async def test_upload_stages_one_scan_and_reports_unsupported_files(client: AsyncClient) -> None:
    """传一个扫描件：校验通过就入暂存并数好页数，不识别；类型不支持的文件（含没解压的 ZIP 包）
    不入暂存、按文件名报原因，不整包拒绝。"""
    staged_keys: list[str] = []
    try:
        res = await client.post(
            f"{API}/files", files={"file": ("李四.pdf", fx.make_scan(pages=2), "application/pdf")},
        )
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        staged_keys.extend(item["storage_key"] for item in data["staged"])
        assert [item["filename"] for item in data["staged"]] == ["李四.pdf"]
        assert data["staged"][0]["page_count"] == 2
        assert staged_keys[0].startswith(batch.STAGING_PREFIX)
        assert data["invalid"] == []

        for name, payload, mime in (
            ("说明.txt", b"abc", "text/plain"), ("证件.zip", b"PK\x03\x04", "application/zip"),
        ):
            res = await client.post(f"{API}/files", files={"file": (name, payload, mime)})
            assert res.status_code == 200, res.text
            data = res.json()["data"]
            assert data["staged"] == []
            assert [(item["filename"], item["error"]) for item in data["invalid"]] == [
                (name, "仅支持 图片/PDF 扫描件 附件"),
            ]
    finally:
        _cleanup(*staged_keys)


@pytest.mark.asyncio
async def test_upload_recognize_commit_flow(
    db_session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """完整流程：两份扫描件上传入暂存 → 逐份识别并对上员工（一份按身份证号、一份按证件上的姓名）→
    确认行提交后各按类别归档、识别出的要素落库、暂存件清掉。"""
    name_a, name_b = fx.person_name(), fx.person_name()
    emp_a = await fx.employee(db_session, name=name_a, id_card=ID)
    emp_b = await fx.employee(db_session, name=name_b)
    script = {"vision": cf.chat_response([]), "ocr": cf.ocr_response("")}
    _use_ai(monkeypatch, script)
    keys: list[str] = []

    async def stage(filename: str) -> dict[str, Any]:
        res = await client.post(f"{API}/files", files={"file": (filename, fx.PNG, "image/png")})
        assert res.status_code == 200, res.text
        staged: dict[str, Any] = res.json()["data"]["staged"][0]
        keys.append(staged["storage_key"])
        return staged

    try:
        staged_a = await stage("甲身份证.png")
        staged_b = await stage("乙健康证.png")

        script["vision"] = cf.chat_response([cf.id_card_doc(name=name_a, number=ID)])
        res = await client.post(f"{API}/recognize", json=staged_a)
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["status"] == "recognized" and data["error"] is None
        row_a = data["rows"][0]
        assert row_a["category"] == "id_card" and row_a["status"] == batch.STATUS_OK
        assert row_a["match_kind"] == batch.MATCH_ID_CARD and row_a["employee"]["id"] == str(emp_a.id)
        assert row_a["certificate_no"] == ID and row_a["issue_date"] == "2020-01-01"

        script["vision"] = cf.chat_response([cf.other_doc(name=name_b)])
        res = await client.post(f"{API}/recognize", json=staged_b)
        row_b = res.json()["data"]["rows"][0]
        assert row_b["category"] == "health" and row_b["status"] == batch.STATUS_OK
        assert row_b["match_kind"] == batch.MATCH_NAME and row_b["employee"]["id"] == str(emp_b.id)

        res = await client.post(f"{API}/commit", json={"rows": [_commit_row(row_a), _commit_row(row_b)]})
        assert res.status_code == 200, res.text
        assert res.json()["data"]["summary"] == {"imported": 2, "failed": 0}

        certs = {c.employee_id: c for c in await _current_certs(db_session, [emp_a.id, emp_b.id])}
        assert certs[emp_a.id].category == "id_card" and certs[emp_a.id].certificate_no == ID
        expiry = certs[emp_a.id].expiry_date
        assert expiry is not None and expiry.isoformat() == "2040-01-01"
        assert certs[emp_b.id].category == "health" and certs[emp_b.id].certificate_no == "JK20250001"
        assert certs[emp_a.id].version_no == 1 and certs[emp_b.id].version_no == 1

        # 导入成功的暂存件已经清掉
        for key in keys:
            with pytest.raises(ValueError, match="失效"):
                await batch.read_staged(key)
        keys = [certs[emp_a.id].storage_key, certs[emp_b.id].storage_key]
    finally:
        _cleanup(*keys)


@pytest.mark.asyncio
async def test_commit_stores_only_each_rows_own_pages(
    db_session: AsyncSession, client: AsyncClient,
) -> None:
    """提交入库：身份证记录只存扫描件的第 1 页，学历证记录只存第 2、3 页，两条记录加起来就是原文件、
    不重复；提交行不带页码时存整个文件。"""
    name = fx.person_name()
    employee = await fx.employee(db_session, name=name, id_card=ID)
    pdf = cf.two_page_pdf()
    res = await client.post(f"{API}/files", files={"file": ("张三身份证毕业证.pdf", pdf, "application/pdf")})
    staged: dict[str, Any] = res.json()["data"]["staged"][0]
    stored: list[str] = []
    try:
        def commit_row(category: str, pages: list[int] | None) -> dict[str, Any]:
            row: dict[str, Any] = {
                "storage_key": staged["storage_key"], "filename": staged["filename"],
                "employee_id": str(employee.id), "category": category,
            }
            if pages is not None:
                row["pages"] = pages
            return row

        res = await client.post(f"{API}/commit", json={"rows": [
            commit_row("id_card", [1]), commit_row("graduation", [2]),
        ]})
        assert res.status_code == 200, res.text
        assert res.json()["data"]["summary"] == {"imported": 2, "failed": 0}

        certs = {c.category: c for c in await _current_certs(db_session, [employee.id])}
        stored = [certs["id_card"].storage_key, certs["graduation"].storage_key]
        id_object = read_object(cert_service.MODULE, certs["id_card"].storage_key)
        diploma_object = read_object(cert_service.MODULE, certs["graduation"].storage_key)
        assert id_object is not None and diploma_object is not None
        id_bytes, diploma_bytes = id_object[0], diploma_object[0]
        assert scan.scan_page_count(id_bytes, "pdf") == 1 and scan.scan_page_count(diploma_bytes, "pdf") == 1
        assert cf.render_page(id_bytes, 1) == cf.render_page(pdf, 1)  # 第 1 页（没有黑块）
        assert cf.render_page(diploma_bytes, 1) == cf.render_page(pdf, 2)  # 第 2 页（带黑块）
        assert certs["id_card"].size + certs["graduation"].size <= len(pdf) + 4096  # 加起来约等于原文件

        # 不带页码：存整个文件
        res = await client.post(f"{API}/files", files={"file": ("b.pdf", pdf, "application/pdf")})
        whole_staged = res.json()["data"]["staged"][0]
        try:
            res = await client.post(f"{API}/commit", json={"rows": [{
                "storage_key": whole_staged["storage_key"], "filename": whole_staged["filename"],
                "employee_id": str(employee.id), "category": "health",
            }]})
            assert res.status_code == 200, res.text
            certs = {c.category: c for c in await _current_certs(db_session, [employee.id])}
            assert certs["health"].size == len(pdf)
            stored.append(certs["health"].storage_key)
        finally:
            _cleanup(whole_staged["storage_key"])
    finally:
        _cleanup(staged["storage_key"], *stored)


@pytest.mark.asyncio
async def test_recognition_failure_keeps_the_staged_file_for_retry(
    db_session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """识别接口出错：这一份标失败并给出原因，暂存件留着；接口恢复后重试能正常识别对人。"""
    name = fx.person_name()
    employee = await fx.employee(db_session, name=name, id_card=ID)
    script = {"vision": httpx.Response(500, text="boom"), "ocr": cf.ocr_response("")}
    _use_ai(monkeypatch, script)
    res = await client.post(f"{API}/files", files={"file": ("a.png", fx.PNG, "image/png")})
    staged = res.json()["data"]["staged"][0]
    try:
        res = await client.post(f"{API}/recognize", json=staged)
        assert res.status_code == 200, res.text
        assert res.json()["data"]["status"] == "failed"
        assert "HTTP 500" in res.json()["data"]["error"]
        assert await batch.read_staged(staged["storage_key"]) == fx.PNG  # 文件还在

        script["vision"] = cf.chat_response([cf.id_card_doc(name=name, number=ID)])
        res = await client.post(f"{API}/recognize", json=staged)
        rows = res.json()["data"]["rows"]
        assert rows[0]["status"] == batch.STATUS_OK and rows[0]["employee"]["id"] == str(employee.id)
    finally:
        _cleanup(staged["storage_key"])


@pytest.mark.asyncio
async def test_commit_rejects_second_file_for_same_employee_and_category(
    db_session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一员工同一类别一次只能导入一个文件：后提交的那行被拒并说明原因，其它行照常入库；
    被拒的行重试时还要用暂存件，所以它的暂存件不删，只删导入成功的。"""
    name = fx.person_name()
    employee = await fx.employee(db_session, name=name, id_card=ID)
    _use_ai(monkeypatch, {"vision": cf.chat_response([cf.id_card_doc(name=name, number=ID)]), "ocr": cf.ocr_response("")})
    rows: list[dict[str, Any]] = []
    stored: list[str] = []
    try:
        for filename in ("正反面.png", "正面.png"):
            res = await client.post(f"{API}/files", files={"file": (filename, fx.PNG, "image/png")})
            staged = res.json()["data"]["staged"][0]
            res = await client.post(f"{API}/recognize", json=staged)
            rows.append(res.json()["data"]["rows"][0])

        res = await client.post(f"{API}/commit", json={"rows": [_commit_row(row) for row in rows]})
        assert res.status_code == 200, res.text
        result = res.json()["data"]
        assert result["summary"] == {"imported": 1, "failed": 1}
        assert "同员工同类别" in result["results"][1]["error"]

        with pytest.raises(ValueError, match="失效"):
            await batch.read_staged(rows[0]["storage_key"])  # 成功的那份已清
        assert await batch.read_staged(rows[1]["storage_key"]) == fx.PNG  # 被拒的那份还在

        certs = await _current_certs(db_session, [employee.id])
        assert [(c.category, c.version_no) for c in certs] == [("id_card", 1)]
        stored = [certs[0].storage_key]
    finally:
        _cleanup(*(row["storage_key"] for row in rows), *stored)


@pytest.mark.asyncio
async def test_unexpected_error_in_one_row_does_not_fail_the_whole_batch(
    db_session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """提交时某一行出了意外（不是业务校验错误，例如唯一约束冲突、读暂存文件失败）：
    只这一行失败并在结果里说明原因，其余行照常入库——不整批回滚，接口也不报 500。"""
    emp_a = await fx.employee(db_session, name=fx.person_name())
    emp_b = await fx.employee(db_session, name=fx.person_name())
    res = await client.post(f"{API}/files", files={"file": ("扫描件.png", fx.PNG, "image/png")})
    staged = res.json()["data"]["staged"][0]
    keys = [staged["storage_key"]]
    real = cert_service.create_certificate_version

    async def flaky(session: AsyncSession, **kwargs: Any) -> EmployeeCertificate:
        if kwargs["category"] == "health":
            raise RuntimeError("模拟唯一约束冲突")
        return await real(session, **kwargs)

    monkeypatch.setattr(cert_service, "create_certificate_version", flaky)
    try:
        res = await client.post(f"{API}/commit", json={"rows": [
            {"storage_key": staged["storage_key"], "filename": staged["filename"],
             "employee_id": str(emp_a.id), "category": "id_card"},
            {"storage_key": staged["storage_key"], "filename": staged["filename"],
             "employee_id": str(emp_b.id), "category": "health"},
        ]})
        assert res.status_code == 200, res.text
        data = res.json()["data"]
        assert data["summary"] == {"imported": 1, "failed": 1}
        failed = [item for item in data["results"] if not item["ok"]]
        assert failed[0]["category_label"] == "健康证"
        assert "单独上传" in failed[0]["error"]

        certs = await _current_certs(db_session, [emp_a.id, emp_b.id])
        assert [(c.employee_id, c.category) for c in certs] == [(emp_a.id, "id_card")]
        keys.extend(cert.storage_key for cert in certs)
    finally:
        _cleanup(*keys)


@pytest.mark.asyncio
async def test_existing_current_certificate_is_flagged_as_replaced(
    db_session: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """员工该类别已有当前版本：识别后的行带出「替换 v1」，确认页据此提醒旧版本会转为历史版本。"""
    name = fx.person_name()
    employee = await fx.employee(db_session, name=name, id_card=ID)
    existing = await cert_service.create_certificate_version(
        db_session, employee=employee, category="id_card", file_bytes=fx.PNG,
        filename="旧证.png", certificate_no=ID,
    )
    _use_ai(monkeypatch, {"vision": cf.chat_response([cf.id_card_doc(name=name, number=ID)]), "ocr": cf.ocr_response("")})
    res = await client.post(f"{API}/files", files={"file": ("a.png", fx.PNG, "image/png")})
    staged = res.json()["data"]["staged"][0]
    try:
        res = await client.post(f"{API}/recognize", json=staged)
        row = res.json()["data"]["rows"][0]
        assert row["replaces"] == {"version_no": 1, "expiry_date": None, "is_permanent": False}
        assert existing.version_no == 1
    finally:
        _cleanup(staged["storage_key"], existing.storage_key)


@pytest.mark.asyncio
async def test_discard_removes_only_staged_files(client: AsyncClient) -> None:
    """确认页里移除文件：只删批量导入暂存区里的文件，乱传的键不删也不报错。"""
    res = await client.post(f"{API}/files", files={"file": ("a.png", fx.PNG, "image/png")})
    key = res.json()["data"]["staged"][0]["storage_key"]
    assert await batch.read_staged(key) == fx.PNG
    try:
        res = await client.post(
            f"{API}/files/discard", json={"storage_keys": [key, "../etc/passwd", "certificates/other/x.png"]},
        )
        assert res.status_code == 200, res.text
        assert res.json()["data"]["removed"] == 1
        with pytest.raises(ValueError, match="失效"):
            await batch.read_staged(key)
    finally:
        _cleanup(key)


def test_cleanup_stale_staging_removes_only_expired_date_segments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """暂存文件按日期段清理：超过 7 天没提交的删掉、空日期目录一并移除，当天的留着——
    关掉确认页放弃的上传不会永久占存储。在临时目录里跑，不碰真实 uploads / MinIO。"""
    # 开发环境默认连着 MinIO：这里强制走本地目录回退
    monkeypatch.setattr(object_storage, "is_enabled", lambda: False)
    monkeypatch.setattr(
        file_storage, "get_settings", lambda: SimpleNamespace(UPLOAD_DIR=str(tmp_path)),
    )
    today = date.today()
    old_day = f"{today - timedelta(days=batch.STAGING_MAX_AGE_DAYS + 1):%Y%m%d}"
    stale = f"{batch.STAGING_PREFIX}{old_day}/{uuid4().hex}.pdf"
    fresh = f"{batch.STAGING_PREFIX}{today:%Y%m%d}/{uuid4().hex}.pdf"
    for key in (stale, fresh):
        store_object(cert_service.MODULE, key, b"%PDF-1.4 test", "application/pdf")

    assert batch.cleanup_stale_staging(today=today) == 1
    assert read_object(cert_service.MODULE, stale) is None
    assert read_object(cert_service.MODULE, fresh) is not None
    assert not (tmp_path / "hr" / batch.STAGING_PREFIX / old_day).exists()  # 空日期目录一并移除
    assert batch.cleanup_stale_staging(today=today) == 0  # 幂等
