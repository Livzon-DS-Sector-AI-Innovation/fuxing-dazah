"""HR 模块测试 fixtures。

为所有 HR 测试提供：
- 权限 mock（绕过 require_hr_basic 的 403）
- 登录用户 mock（绕过 get_current_user）
- 随机值生成器（避免共享数据库唯一键冲突）
"""

import uuid
from collections.abc import AsyncIterator, Iterator
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.main import app
from app.modules.hr.deps import HrAccessContext, get_hr_scope
from app.platform.identity.deps import get_current_user
from app.platform.identity.models import User
from tests.conftest import (
    _test_session_factory as _test_session_factory,  # 显式再导出：各测试文件从本 conftest 取 session factory
)

# ── 全部 HR 权限码（测试用超管视角） ──
_ALL_HR_PERMS: set[str] = {
    "hr:department:read", "hr:department:create", "hr:department:update", "hr:department:delete",
    "hr:profile:read", "hr:profile:create", "hr:profile:update", "hr:profile:delete",
    "hr:recruitment:read", "hr:recruitment:create", "hr:recruitment:update", "hr:recruitment:delete",
    "hr:onboarding:read", "hr:onboarding:create", "hr:onboarding:update", "hr:onboarding:delete",
    "hr:departure:read", "hr:departure:create", "hr:departure:update", "hr:departure:delete",
    "hr:training:read", "hr:training:create", "hr:training:update", "hr:training:delete",
    "hr:dashboard:read", "hr:roster:read",
    "hr:employee:read", "hr:employee:create", "hr:employee:update", "hr:employee:delete",
    "hr:employee:export", "hr:employee:transfer",
    "hr:org:read", "hr:org:manage",
    "hr:position:read", "hr:position:manage",
    "hr:trainer:read", "hr:trainer:manage",
    "hr:settings:manage",
    "hr:onboarding:approve", "hr:onboarding:manage",
    "hr:departure:manage",
    "hr:training:plan", "hr:training:assessment", "hr:training:questionbank",
    "hr:training:exam", "hr:training:document", "hr:training:manage",
    "hr:training:factory",
    "hr:training:export", "hr:profile:export", "hr:profile:transfer",
    # 2026-12-29 起 SOP 目录文件侧写操作只认 SOP 文件管理员权限（培训管理已收回）
    "hr:training:sop_catalog:manage",
    "hr:recruitment:manage",
    "hr:performance:read", "hr:performance:manage",
    "hr:title:read", "hr:title:manage", "hr:title:scores:read", "hr:title:judge",
    "hr:incident:read", "hr:incident:manage",
    # 2026-11 新增模块的权限码（此前缺失，证件库接口的用例会被 403）。
    # hr:profile:sensitive 故意不加：导出类用例依赖「无敏感权限 → 身份证脱敏」的口径。
    "hr:certificate:read", "hr:certificate:manage", "hr:certificate:audit",
    "hr:contract:read", "hr:contract:manage",
}


# ── 辅助函数 ──

def _rand(prefix: str = "") -> str:
    """生成带随机后缀的唯一值，避免共享测试库唯一键冲突。"""
    suffix = uuid.uuid4().hex[:8].upper()
    return f"{prefix}{suffix}" if prefix else suffix


# ── 权限 mock（autouse，整个 HR 测试目录生效） ──

@pytest.fixture(autouse=True)
def _grant_hr_permissions() -> Iterator[None]:
    """给测试用户放行全部 HR 权限 + 全量数据范围。

    autouse，所有 HR 测试自动绕过权限检查。
    """
    async def _all_perms(user_id: str, db: object) -> set[str]:
        return _ALL_HR_PERMS

    with (
        patch(
            "app.platform.permission.deps.get_user_permissions",
            new=_all_perms,
        ),
        patch(
            "app.platform.permission.repository.PermissionRepository"
            ".get_effective_data_scope",
            new_callable=AsyncMock,
            return_value="all",
        ),
    ):
        yield


# ── 员工档案同步：测试内一律呈现「未启用」 ──


@pytest.fixture(autouse=True)
async def _employee_sync_disabled(db_session: AsyncSession) -> AsyncIterator[None]:
    """共享测试库可能残留 enabled=true（本地联调真开过同步），
    同步只读守卫会挡住所有走 create/update/delete 的用例。
    在测试事务内写 disabled，回滚后不影响库里的真实配置；
    需要同步就绪的用例（test_employee_sync）自行再写 _write_config。"""
    from app.modules.hr.employee_sync import config as sync_config

    await sync_config.save_config_values(
        db_session, {sync_config.KEY_ENABLED: "false"},
    )
    await db_session.flush()
    yield


# ── 数据库 session（复用根 conftest 的 NullPool engine） ──

@pytest.fixture
async def db_session() -> AsyncIterator[AsyncSession]:
    """提供回滚式 AsyncSession，每个测试结束后自动回滚。

    路由处理器会在请求内 commit（生产行为正确）；测试若不屏蔽，commit 会
    把测试数据永久写入共享库（历史泄漏来源：分类清单 258 条等）。此处把
    commit 替换为 flush：功能语义不变（数据在同一事务内可见），teardown
    rollback 统一清理。需要真实 commit 的测试自行用独立 session factory。
    """
    from unittest.mock import AsyncMock

    async with _test_session_factory() as session:
        original_commit = session.commit
        session.commit = AsyncMock(side_effect=session.flush)  # type: ignore[method-assign]
        try:
            yield session
        finally:
            session.commit = original_commit  # type: ignore[method-assign]
            await session.rollback()


# ── 测试用户（API 测试用） ──

@pytest.fixture
async def test_user(db_session: AsyncSession) -> AsyncIterator[User]:
    """在测试 DB 中创建一个临时用户，用于 API 鉴权。测试结束后物理删除。

    被测代码可能自行 commit，回滚救不回已提交的行（历史泄漏来源），
    因此 teardown 先回滚释放行锁，再用独立 session 物理删除。
    """
    user = User(
        name="HR测试员",
        employee_no=f"HR-TEST-{uuid.uuid4().hex[:8]}",
    )
    db_session.add(user)
    await db_session.flush()
    await db_session.refresh(user)
    try:
        yield user
    finally:
        user_id = user.id  # 在 rollback 前取出：rollback 会 expire 对象，之后访问触发懒加载
        await db_session.rollback()  # 先释放本事务对 user 行的锁
        async with _test_session_factory() as session:
            await session.execute(delete(User).where(User.id == user_id))
            await session.commit()


# ── API client（覆盖 DB session + 登录用户） ──

@pytest.fixture
async def client(db_session: AsyncSession, test_user: User) -> AsyncIterator[AsyncClient]:
    """HTTP 测试客户端，绕过真实鉴权直接以 test_user 身份调用 API。"""
    async def _override_get_db() -> AsyncIterator[AsyncSession]:
        try:
            yield db_session
        finally:
            pass

    async def _override_get_current_user() -> User:
        return test_user

    async def _override_get_hr_scope() -> HrAccessContext:
        # 与 get_effective_data_scope mock 的 "all" 保持一致：测试不限制数据范围
        return HrAccessContext(
            user=test_user,
            data_scope="all",
            department=None,
            employee_number=test_user.employee_no,
        )

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = _override_get_current_user
    app.dependency_overrides[get_hr_scope] = _override_get_hr_scope
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()
