"""人脸核验可用性与降级（L4-01）。

两条降级线（硬约束 4：核验不能把工人锁死）：
- **凭证缺失**：``SAFETY_FACE_SECRET_ID/KEY`` 任一为空 → 人脸核验整体退为
  点按验证（``learn.face_mode=required`` 也降级——不能出现既学不了又没提示的状态）；
- **服务异常**：滑动窗口内连续失败达到上限（默认 10 分钟 5 次）→ 同样退点按。

原因写进只读设置 ``learn.face_warning``（系统写入、接口只读），恢复后清空；
设置页顶部状态带显示它。降级状态是**进程内存**（后端单进程部署，约定不变），
重启即清零——重启后第一次失败重新累计，不会误升。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.safety import repository
from app.modules.safety.service.config import KEY_LEARN_FACE_WARNING, SafetySettings

#: 服务连续失败多少次触发降级
FAILURE_LIMIT = 5
#: 失计窗口（在这段时间内的失败才算连续）
FAILURE_WINDOW = timedelta(minutes=10)


class FaceAvailability:
    """进程内存的失败滑动窗口；凭证缺失不进窗口（每次都直接判降级）。"""

    def __init__(
        self,
        *,
        now_fn: Callable[[], datetime] | None = None,
        failure_limit: int = FAILURE_LIMIT,
        window: timedelta = FAILURE_WINDOW,
    ) -> None:
        self._now_fn = now_fn
        self._failure_times: list[datetime] = []
        self._failure_limit = failure_limit
        self._window = window

    def _now(self) -> datetime:
        from app.core.time import now  # noqa: PLC0415

        return self._now_fn() if self._now_fn is not None else now()

    def credentials_configured(self, settings: SafetySettings) -> bool:
        """环境变量里两个凭证都非空（设置对象不携带它们，读应用配置）。"""
        app_settings = get_settings()
        return bool(app_settings.SAFETY_FACE_SECRET_ID and app_settings.SAFETY_FACE_SECRET_KEY)

    def reason_if_degraded(self, settings: SafetySettings) -> str | None:
        """降级原因（写进 learn.face_warning 的文案）；可用时 None。

        生产路径：凭证缺失直接降级；凭证在则看失败窗口。
        """
        if not self.credentials_configured(settings):
            return "腾讯云人脸核验凭证未配置，已自动降级为点按验证"
        return self.failure_reason()

    def failure_reason(self) -> str | None:
        """只看失败窗口的降级原因（注入假实现时用它，凭证检查跳过）。"""
        self._prune()
        if len(self._failure_times) >= self._failure_limit:
            return "人脸核验服务连续失败，已自动降级为点按验证；恢复后自动切回"
        return None

    def record_failure(self) -> None:
        self._failure_times.append(self._now())

    def record_success(self) -> None:
        self._failure_times.clear()

    def reset(self) -> None:
        self._failure_times.clear()

    def _prune(self) -> None:
        cutoff = self._now() - self._window
        self._failure_times = [moment for moment in self._failure_times if moment > cutoff]


#: 单进程：全应用共享一个窗口（会话引擎/注册服务都从工厂拿同一个实例）
availability = FaceAvailability()


async def sync_face_warning(db: AsyncSession, settings: SafetySettings, reason: str | None) -> None:
    """把降级原因同步进只读设置 ``learn.face_warning``（只在变化时写；恢复＝清空）。

    现值从库里读（传入的 settings 可能是写警告之前加载的旧快照）；
    不提交事务——调用方在同一事务里有其它写入，独立入口自己 commit。
    """
    raw = await repository.load_raw_settings(db)
    current = raw.get(KEY_LEARN_FACE_WARNING, "")
    if (reason or "") == current:
        return
    await repository.upsert_raw_settings(db, {KEY_LEARN_FACE_WARNING: reason or ""})
