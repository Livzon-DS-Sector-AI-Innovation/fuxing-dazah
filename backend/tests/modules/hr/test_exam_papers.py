"""笔试试卷（/exam-papers）：保存、列表（部门数据范围）、Word 下载。"""

from collections.abc import Awaitable, Callable
from typing import Any

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.main import app
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.modules.hr.models import ExamPaper
from app.platform.identity.models import User
from tests.modules.hr.conftest import _rand

_QUESTIONS = {
    "choice_questions": [
        {"question": "进入洁净区前应做什么？", "options": ["A. 洗手", "B. 更衣", "C. 二者都要"], "answer": "C", "score": 5},
    ],
    "true_false_questions": [
        {"question": "SOP 文件可以随意修改。", "answer": "错", "score": 5},
    ],
}


def _paper_payload(department: str) -> dict[str, Any]:
    return {
        "subject": _rand("试卷主题"),
        "department": department,
        "training_date": "2026-06-15",
        "training_method": "线下",
        "questions": _QUESTIONS,
        "full_score": 100,
        "pass_line": 80,
        "choice_count": 1,
        "true_false_count": 1,
    }


async def test_save_list_and_download(client: AsyncClient) -> None:
    """保存 → 列表可见（含题型计数）→ 下载为非空 docx；未知 ID 下载 404。"""
    dept = _rand("试卷部")
    saved = await client.post("/api/v1/hr/exam-papers", json=_paper_payload(dept))
    assert saved.status_code == 201, saved.text
    paper_id = saved.json()["data"]["id"]

    lst = await client.get("/api/v1/hr/exam-papers", params={"page_size": 200})
    assert lst.status_code == 200, lst.text
    mine = [p for p in lst.json()["data"] if p["id"] == paper_id]
    assert len(mine) == 1
    assert mine[0]["department"] == dept
    assert mine[0]["choice_count"] == 1
    assert mine[0]["true_false_count"] == 1
    assert mine[0]["training_date"] == "2026-06-15"

    dl = await client.get(f"/api/v1/hr/exam-papers/{paper_id}/download")
    assert dl.status_code == 200, dl.text
    assert "wordprocessingml" in dl.headers["content-type"]
    assert len(dl.content) > 5000  # 模板生成的完整试卷

    missing = await client.get(f"/api/v1/hr/exam-papers/{paper_id}x/download")
    assert missing.status_code in (404, 422)  # 非法 UUID 为 422


def _scoped(test_user: User, departments: frozenset[str]) -> Callable[[], Awaitable[HrAccessContext]]:
    async def _override() -> HrAccessContext:
        return HrAccessContext(
            user=test_user,
            data_scope="department",
            department=next(iter(departments)) if departments else None,
            employee_number=test_user.employee_no,
            scoped_departments=departments,
        )
    return _override


async def test_list_restricted_to_scoped_departments(
    db_session: AsyncSession, client: AsyncClient, test_user: User,
) -> None:
    """受限用户看「授权部门 + 厂级 + 无部门归属（公共卷）」的试卷，看不到其他部门；
    无授权部门（self_only）不再 403，仍能看到公共卷和厂级卷。"""
    dept_a, dept_b = _rand("授权部"), _rand("外部部")
    subject_a, subject_b = _rand("A卷"), _rand("B卷")
    subject_public, subject_factory = _rand("公共卷"), _rand("厂级卷")
    db_session.add_all([
        ExamPaper(subject=subject_a, department=dept_a, full_score=100, pass_line=80),
        ExamPaper(subject=subject_b, department=dept_b, full_score=100, pass_line=80),
        # AI 出题页保存的试卷没有部门（表单里没有部门输入），是公共卷
        ExamPaper(subject=subject_public, department=None, full_score=100, pass_line=80),
        ExamPaper(subject=subject_factory, department="厂级", full_score=100, pass_line=80),
    ])
    await db_session.flush()

    app.dependency_overrides[get_hr_scope] = _scoped(test_user, frozenset({dept_a}))
    try:
        res = await client.get("/api/v1/hr/exam-papers", params={"page_size": 200})
        assert res.status_code == 200, res.text
        subjects = {p["subject"] for p in res.json()["data"]}
        assert {subject_a, subject_public, subject_factory} <= subjects
        assert subject_b not in subjects
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)

    # self_only（无授权部门）：AI 出题页存的公共卷要能在「资料下载」找到，不再 403
    app.dependency_overrides[get_hr_scope] = _scoped(test_user, frozenset())
    try:
        res = await client.get("/api/v1/hr/exam-papers", params={"page_size": 200})
        assert res.status_code == 200, res.text
        subjects = {p["subject"] for p in res.json()["data"]}
        assert {subject_public, subject_factory} <= subjects
        assert subject_a not in subjects and subject_b not in subjects
    finally:
        app.dependency_overrides.pop(get_hr_scope, None)


async def test_download_unknown_paper_404(client: AsyncClient) -> None:
    """下载不存在的试卷 ID 返回 404，而不是抛 500。"""
    from uuid import uuid4

    res = await client.get(f"/api/v1/hr/exam-papers/{uuid4()}/download")
    assert res.status_code == 404
