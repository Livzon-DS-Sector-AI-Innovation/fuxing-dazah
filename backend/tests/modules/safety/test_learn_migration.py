"""L1-01：learn 三张表的迁移升降级往返（直接跑 alembic，针对开发库）。

迁移文件接在 ``1e331fbd5ecf``（M6）之后。用例顺序：upgrade 到 head → 三张表在；
降回三张表之前 → 三张表没了；再 upgrade 回 head → 三张表回来。跑完开发库停在
head、learn 三张表为空——与迁移刚 applied 的状态一致。
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote_plus, urlparse

from alembic.config import Config
from sqlalchemy import create_engine, inspect

from alembic import command
from app.core.config import get_settings

BACKEND_DIR = Path(__file__).resolve().parents[3]
#: 内容三张（L1）＋学习五张（L2）＋照片库（L4b）——都在「1e331fbd5ecf 之后的 learn 迁移」里建
LEARN_TABLES = (
    "learn_courses",
    "learn_lessons",
    "learn_media",
    "learn_assignments",
    "learn_lesson_progress",
    "learn_sessions",
    "learn_events",
    "learn_study_records",
    "learn_face_library",
)


def _alembic_config() -> Config:
    """不带 ini 文件：config_file_name 为 None 时 env.py 跳过 fileConfig——
    否则它会重置全局 logging，把 pytest 的日志捕获器也一并清掉，
    后面用例的 caplog 就全空了（test_ws_client 的正向对照因此失败过）。"""
    config = Config()
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return config


def _safety_tables() -> set[str]:
    """开发库 safety schema 的表名集合（pg8000 同步引擎，与 alembic env.py 同构）。"""
    settings = get_settings()
    db_url = settings.DATABASE_URL.replace("postgresql+asyncpg://", "")
    parsed = urlparse(f"postgresql://{db_url}")
    creds = ""
    if parsed.username or parsed.password:
        creds = f"{quote_plus(parsed.username or '')}:{quote_plus(parsed.password or '')}@"
    url = f"postgresql+pg8000://{creds}{parsed.hostname}:{parsed.port or 5432}{parsed.path}"
    engine = create_engine(url)
    try:
        return set(inspect(engine).get_table_names(schema="safety"))
    finally:
        engine.dispose()


def test_learn_tables_upgrade_downgrade_roundtrip() -> None:
    config = _alembic_config()
    command.upgrade(config, "head")
    tables = _safety_tables()
    for table in LEARN_TABLES:
        assert table in tables, f"upgrade head 后缺表 {table}"

    # 固定降回 learn 表之前的版本（1e331fbd5ecf＝M6）：后续里程碑的迁移
    # （L1 整改的清理标记列等）都接在三张表之后，降一步（-1）只会撤掉
    # 最后一个迁移，三张表不会消失——固定目标才有「表没了/表回来」的断言意义。
    command.downgrade(config, "1e331fbd5ecf")
    tables = _safety_tables()
    for table in LEARN_TABLES:
        assert table not in tables, f"downgrade 后表还在：{table}"

    command.upgrade(config, "head")
    tables = _safety_tables()
    for table in LEARN_TABLES:
        assert table in tables, f"再次 upgrade 后缺表 {table}"
