"""safety 模块测试 fixtures。

- 权限 mock：API 测试默认放行全部 safety 权限码（鉴权行为在用例里单独收窄）
- client：以内存里的测试用户身份调 HTTP（不落库）
- db_session / shared_session_factory：真实库＋回滚事务；service 每次「开新会话」
  拿到的都是同一个测试会话，因此测试里造的数据对被测代码可见
- app_logs：能捕获应用日志的 caplog（断言日志内容时必须用它）
- 造数函数：HR 员工/部门/培训名单、身份账号、模块设置（随机前缀，互不干扰）
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.time import APP_TZ, now
from app.main import app as fastapi_app
from app.modules.hr.models import Employee, HrDepartment, TrainingRosterProfile
from app.modules.safety.feishu.card_client import CardClient
from app.modules.safety.feishu.client import FeishuClient
from app.modules.safety.models import (
    CardDelivery,
    CardEventLog,
    DeptSafetyOfficer,
    ExamSession,
    FollowupLog,
    LearnAssignment,
    LearnCourse,
    LearnEvent,
    LearnFaceLibrary,
    LearnLesson,
    LearnLessonProgress,
    LearnMedia,
    LearnSession,
    LearnStudyRecord,
    RespReturn,
    RespSignature,
    RespTask,
    RespTemplate,
    SignatureReturn,
    SignRecord,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.permissions import PERMISSIONS
from app.modules.safety.repository import upsert_raw_settings
from app.modules.safety.service import action_support, settings_admin
from app.platform.identity.deps import get_current_user
from app.platform.identity.models import User
from tests.conftest import _test_session_factory
from tests.modules.safety.fake_feishu import FakeFeishu

_ALL_SAFETY_PERMS: frozenset[str] = frozenset(p.code for p in PERMISSIONS)

# service 开会话用的工厂签名；生产是 app.core.database.async_session_factory
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


# ── 日志 ──


@pytest.fixture
def app_logs(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> Iterator[pytest.LogCaptureFixture]:
    """让 caplog 看得到应用日志，返回这个 caplog。

    应用的「app」日志器不向根传播，pytest 的捕获器挂在根上：不打开传播的话，
    「日志里不能出现某某」这类断言会因为什么都没捕获到而空过。
    """
    monkeypatch.setattr(logging.getLogger("app"), "propagate", True)
    yield caplog


# ── 权限 ──


@pytest.fixture(autouse=True)
def _grant_safety_permissions() -> Iterator[None]:
    """给测试用户放行全部 safety 权限，绕过 API 层的 require_permission 403。"""

    async def _all_perms(user_id: str, db: object) -> set[str]:
        return set(_ALL_SAFETY_PERMS)

    with patch(
        "app.platform.permission.deps.get_user_permissions",
        new=_all_perms,
    ):
        yield


@pytest.fixture
def no_safety_permissions() -> Iterator[None]:
    """收窄为无任何权限：用于断言 403。"""

    async def _no_perms(user_id: str, db: object) -> set[str]:
        return set()

    with patch(
        "app.platform.permission.deps.get_user_permissions",
        new=_no_perms,
    ):
        yield


@pytest.fixture
def read_only_permissions() -> Iterator[None]:
    """只给两个读权限：用于断言写接口 403。"""

    async def _read_perms(user_id: str, db: object) -> set[str]:
        return {"safety:archive:read", "safety:config:read"}

    with patch(
        "app.platform.permission.deps.get_user_permissions",
        new=_read_perms,
    ):
        yield


@pytest.fixture(autouse=True)
def _no_real_feishu() -> Iterator[None]:
    """用例永不外呼飞书。

    开发库里真跑留下的中转表配置、环境里的凭证都可能存在；这里把凭证一律按「未配置」
    处理，open_bitable 会直接抛 400 而不是发请求。需要客户端的用例自己注入假件。
    """

    class _BlankSettings:
        SAFETY_FEISHU_APP_ID = ""
        SAFETY_FEISHU_APP_SECRET = ""
        SAFETY_WJX_API_KEY = ""

    with (
        patch(
            "app.modules.safety.feishu.bitable_client.get_settings",
            return_value=_BlankSettings(),
        ),
        patch(
            "app.modules.safety.feishu.credentials.get_settings",
            return_value=_BlankSettings(),
        ),
        patch(
            "app.modules.safety.wenjuanxing.credentials.get_settings",
            return_value=_BlankSettings(),
        ),
    ):
        yield


# ── 卡片按钮 ──


@pytest.fixture
def patch_cards(monkeypatch: pytest.MonkeyPatch) -> Callable[[FakeFeishu], CardClient]:
    """处理卡片按钮时更新卡片用的客户端：换成连着给定假飞书的。

    不换的话会按 Settings 取真凭证（用例里凭证已置空），卡片原地更新不了。
    """

    def _install(fake: FakeFeishu) -> CardClient:
        feishu = FeishuClient(
            app_id="cli_test",
            app_secret="s",
            http=httpx.AsyncClient(transport=fake.transport()),
        )
        client = CardClient(feishu)
        monkeypatch.setattr(action_support, "open_card_client", lambda: client)
        return client

    return _install


# ── 会话 ──


class _LogWindow:
    """当前用例开始的时间。断言变更记录时只看这之后写的：开发库里真跑留下的记录不算。"""

    since: datetime = datetime(2000, 1, 1, tzinfo=APP_TZ)


log_window = _LogWindow()


@pytest.fixture(autouse=True)
def _start_log_window() -> Iterator[None]:
    log_window.since = now()
    yield


@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    """回滚式 AsyncSession；被测代码里的 commit 替换为 flush，teardown 统一回滚。"""
    async with _test_session_factory() as session:
        original_commit = session.commit
        session.commit = AsyncMock(side_effect=session.flush)  # type: ignore[method-assign]
        try:
            # 模块设置从空开始：开发库里真跑留下的配置（启用日、灰度、中转表 id…）不能影响用例
            blank = settings_admin.FIELD_KEYS | settings_admin.READ_ONLY_FIELDS
            await upsert_raw_settings(session, {key: "" for key in blank.values()})
            # 回调收件箱也从空开始：真机验证留下的回调行，不能被整表读收件箱的用例数进去，
            # 也不能被「重试失败回调」的用例顺手重试。只软删用例开始前就在的行，事务回滚后恢复。
            existing = (await session.execute(select(CardEventLog.id))).scalars().all()
            if existing:
                await session.execute(
                    update(CardEventLog)
                    .where(CardEventLog.id.in_(existing))
                    .values(is_deleted=True)
                )
            # 发卡出口表同理（M3 教训复现）：真机验证留在表里的「待发」行会把发送轮的
            # 限额吃满（到期查询按 next_attempt_at 排序、空值排最后），测试自己入队的卡
            # 挤不进窗口，表现为 message_id 全是 None。考试场次表一并隔离；M4 的签字
            # 记录与退回记录同样整表软删（建行/取证批次按表扫描，遗留行会占满批次）。
            # L2 的学习五表也整表软删（任务/进度/会话/事件/学习记录的查询都是按状态
            # 或按人整表扫，遗留行会混进计数与列表）。
            for model in (
                CardDelivery,
                ExamSession,
                FollowupLog,
                LearnAssignment,
                LearnCourse,
                LearnEvent,
                LearnFaceLibrary,
                LearnLesson,
                LearnLessonProgress,
                LearnMedia,
                LearnSession,
                LearnStudyRecord,
                RespReturn,
                RespSignature,
                RespTask,
                RespTemplate,
                SignRecord,
                SignatureReturn,
            ):
                existing_ids = (await session.execute(select(model.id))).scalars().all()
                if existing_ids:
                    await session.execute(
                        update(model)
                        .where(model.id.in_(existing_ids))
                        .values(is_deleted=True)
                    )
            # 遗留档案的「中转表待同步」状态也清掉（M3 阶段 B 教训）：真机验证留下的
            # 欠同步档案会混进中转同步的批次——假表上用真 Base 的 record_id 更新 → 整批
            # 失败；未配置中转表时也会多出一份 failed。统一标成「已同步、不欠更新」，
            # 只动运行状态，档案与其余字段不动，事务回滚后恢复。
            await session.execute(
                update(TrainingArchive).values(
                    transit_dirty_at=None, transit_synced_at=now()
                )
            )
            yield session
        finally:
            session.commit = original_commit  # type: ignore[method-assign]
            await session.rollback()


class _SharedSession:
    """把同一个测试会话当作 session factory 用：每次开会话都拿到它，且不关闭。"""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def __call__(self) -> _SharedSession:
        return self

    async def __aenter__(self) -> AsyncSession:
        return self._session

    async def __aexit__(self, *exc_info: object) -> None:
        return None


@pytest.fixture
def shared_session_factory(db_session: AsyncSession) -> SessionFactory:
    return _SharedSession(db_session)


# ── HTTP ──


def make_test_user() -> User:
    """不落库的测试用户：只用于 get_current_user 覆盖。"""
    return User(
        id=uuid.uuid4(),
        name="safety测试用户",
        employee_no="SAFETY-TEST-001",
    )


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """HTTP 测试客户端：真实 app、登录用户替换为内存测试用户、不开数据库会话。"""
    test_user = make_test_user()

    async def _override_get_current_user() -> User:
        return test_user

    fastapi_app.dependency_overrides[get_current_user] = _override_get_current_user
    transport = ASGITransport(app=fastapi_app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    fastapi_app.dependency_overrides.clear()


@pytest.fixture
async def db_client(db_session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """带数据库会话的 HTTP 客户端：请求与测试共用同一个回滚事务。"""
    test_user = make_test_user()
    db_session.add(test_user)  # 落库：平台审计表的 user_id 外键要它（回滚后恢复）
    await db_session.flush()

    async def _override_get_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    async def _override_get_current_user() -> User:
        return test_user

    fastapi_app.dependency_overrides[get_db] = _override_get_db
    fastapi_app.dependency_overrides[get_current_user] = _override_get_current_user
    transport = ASGITransport(app=fastapi_app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    fastapi_app.dependency_overrides.clear()


@pytest.fixture
async def worker_user(db_session: AsyncSession) -> User:
    """合法的工人端身份：HR 在职员工＋同一工号的 identity 账号（带飞书账号）。

    与 make_test_user 的差别是它真的有工号且能在 HR 里对上人——工人端
    接口（require_worker）按这个链路放行。
    """
    employee_no = await add_hr_employee(
        db_session,
        department="L2TEST-车间",
        number=f"L2T-{unique_tag()}",
        name=f"L2TEST-工人{unique_tag()}",
    )
    user = User(
        id=uuid.uuid4(),
        name=f"L2TEST-账号{unique_tag()}",
        employee_no=employee_no,
        department="L2TEST-车间",
        feishu_user_id=f"l2u{unique_tag().lower()}",
    )
    db_session.add(user)
    await db_session.flush()
    return user


@pytest.fixture
async def worker_client(
    db_session: AsyncSession, worker_user: User
) -> AsyncIterator[AsyncClient]:
    """工人端 HTTP 客户端：登录用户是 worker_user（有工号、HR 在职）。"""

    async def _override_get_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    async def _override_get_current_user() -> User:
        return worker_user

    fastapi_app.dependency_overrides[get_db] = _override_get_db
    fastapi_app.dependency_overrides[get_current_user] = _override_get_current_user
    transport = ASGITransport(app=fastapi_app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    fastapi_app.dependency_overrides.clear()


# ── 造数 ──


def unique_tag() -> str:
    """每次调用唯一的短标记，拼进工号/部门名，避免共享测试库唯一键冲突。"""
    return uuid.uuid4().hex[:8].upper()


async def add_hr_employee(
    db: AsyncSession,
    *,
    department: str,
    position: str = "萃取操作工",
    status: str = "在职",
    hire_date: date = date(2026, 12, 1),
    manager: str | None = None,
    number: str | None = None,
    name: str | None = None,
) -> str:
    """造一名 HR 员工，返回工号；姓名缺省为 M1TEST-加工号。"""
    employee_number = number or f"M1T-{unique_tag()}"
    db.add(
        Employee(
            employee_number=employee_number,
            name=name or f"M1TEST-{employee_number}",
            department=department,
            position=position,
            status=status,
            hire_date=hire_date,
            direct_manager_name=manager,
        )
    )
    await db.flush()
    return employee_number


async def add_dept_officer(
    db: AsyncSession,
    department: str,
    *,
    safety_officer: str | None = None,
    leader: str | None = None,
    supervisor: str | None = None,
) -> None:
    """造一条部门安全员配置。"""
    db.add(
        DeptSafetyOfficer(
            department_name=department,
            safety_officer_name=safety_officer,
            leader_name=leader,
            supervising_leader_name=supervisor,
        )
    )
    await db.flush()


async def enable_auto_archive(
    db: AsyncSession,
    *,
    gray_departments: Sequence[str],
    enabled_date: date = date(2026, 12, 1),
) -> None:
    """打开自动建档：启用日期＋灰度部门名单。"""
    await upsert_raw_settings(
        db,
        {
            "archive.enabled_date": enabled_date.isoformat(),
            "archive.gray_departments": json.dumps(
                list(gray_departments), ensure_ascii=False
            ),
        },
    )


async def add_hr_department(
    db: AsyncSession,
    *,
    name: str,
    manager: str | None,
    supervisor: str | None = None,
) -> str:
    """造一个 HR 部门，返回部门名。"""
    db.add(
        HrDepartment(
            name=name,
            code=f"M1T-{unique_tag()}",
            department_manager_name=manager,
            supervising_leader_name=supervisor,
        )
    )
    await db.flush()
    return name


async def add_roster_profile(
    db: AsyncSession,
    employee_number: str,
    *,
    team: str | None = None,
    status_category: str | None = None,
) -> None:
    """给员工补一条培训名单（班组、用工性质在这里）。"""
    db.add(
        TrainingRosterProfile(
            employee_number=employee_number,
            name=f"M1TEST-{employee_number}",
            department="M1TEST-部门",
            position="萃取操作工",
            team=team,
            status_category=status_category,
        )
    )
    await db.flush()


async def add_identity_user(
    db: AsyncSession,
    *,
    name: str,
    feishu_user_id: str | None = None,
    employee_no: str | None = None,
    department: str | None = None,
) -> str:
    """造一个身份账号（identity.users），返回飞书 user_id。"""
    user_id = feishu_user_id if feishu_user_id is not None else f"m1u{unique_tag().lower()}"
    db.add(
        User(
            name=name,
            employee_no=employee_no,
            department=department,
            feishu_user_id=user_id,
        )
    )
    await db.flush()
    return user_id


@pytest.fixture
async def operator(db_session: AsyncSession) -> User:
    """一个落库的管理员账号：责任书模板/任务的 created_by 外键要它。"""
    user = User(name="safety 测试管理员", employee_no=f"SAFETY-ADM-{unique_tag()}")
    db_session.add(user)
    await db_session.flush()
    return user


# ── 档案造数 ──


type ArchiveFactory = Callable[..., Awaitable[TrainingArchive]]


@pytest.fixture
def archive_factory(db_session: AsyncSession) -> ArchiveFactory:
    """直接插一份档案（含三行级次进度），返回档案对象。"""

    async def _make(
        *,
        tag: str,
        suffix: str,
        name: str | None = None,
        status: str = "待启动",
        level: str = "company",
        hire_date: date = date(2026, 12, 5),
        issues: list[dict[str, Any]] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> TrainingArchive:
        archive = TrainingArchive(
            archive_no=f"{hire_date.year}-M1T-{tag}-{suffix}",
            employee_number=f"M1T-{tag}-{suffix}",
            name=name or f"M1TEST-{tag}-{suffix}",
            department=f"M1TEST-{tag}-部门",
            position="萃取操作工",
            hire_date=hire_date,
            overall_status=status,
            current_level=level,
            issues=issues,
            **(extra or {}),
        )
        db_session.add(archive)
        await db_session.flush()
        for code, hours, candidates in (
            ("company", 8, None),
            ("department", 16, None),
            (
                "team",
                48,
                [
                    {
                        "employee_number": "L1",
                        "name": "M1TEST-班长",
                        "position": "萃取班长",
                        "source_rule": "同工序班长",
                    }
                ],
            ),
        ):
            db_session.add(
                TrainingLevelProgress(
                    archive_id=archive.id,
                    level_code=code,
                    level_status="待启动",
                    required_hours=hours,
                    training_content_version="2026-12-03",
                    training_content_snapshot=[{"item_no": 1, "text": "条目"}],
                    trainer_candidates=candidates,
                )
            )
        await db_session.flush()
        return archive

    return _make

async def set_level_schedule(
    db: AsyncSession,
    archive: TrainingArchive,
    level_code: str,
    *,
    dates: list[date],
) -> TrainingLevelProgress:
    """把某一级摆到「待确认时间」并写预选日期（M6 建档后的状态；测试场景用）。"""
    from app.modules.safety import repository as safety_repository

    row = next(
        r
        for r in await safety_repository.list_level_progress(db, archive.id)
        if r.level_code == level_code
    )
    row.level_status = "待确认时间"
    row.scheduled_dates = [day.isoformat() for day in dates]
    await db.flush()
    return row


def confirm_form(dates: Sequence[date]) -> dict[str, str]:
    """确定培训时间卡的表单回传：day1…dayN（与卡上日期控件的 name 一致）。"""
    return {f"day{index}": f"{day.isoformat()} +0800" for index, day in enumerate(dates, 1)}


# ── 文件存储 ──


@pytest.fixture(autouse=True)
def storage_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """文件存储的本地根目录指到 tmp_path，不污染工作目录。

    对本目录所有用例自动生效（L4 验收 P2-4）：以前要显式请求才生效，没请求的用例
    会把假视频、假抓拍写进真实的 ``backend/uploads/safety/learn/``——每跑一次全量就
    留一个媒体目录和几个抓拍文件。显式请求仍然可以（拿返回的根路径）。
    """
    from pathlib import Path as _Path

    from app.core import file_storage as _fs

    root = tmp_path / "uploads"

    def _local_root(module: str) -> _Path:
        path = root / module
        path.mkdir(parents=True, exist_ok=True)
        return path

    monkeypatch.setattr(_fs, "local_root", _local_root)
    return root

