#!/usr/bin/env python3
"""把人事「岗位管理」里的职位复制进 SOP 目录「岗位目录」，每个环境跑一次。

培训人员名单编辑弹窗的「职位」下拉改读岗位目录（不再读人事的职位表），存量职位靠这个脚本带过来。
可重复执行：岗位目录里已有的（部门 + 名称）跳过，只补缺的；人事的职位表本身不动。

用法（backend 目录下，线上在后端容器里）：
    uv run python scripts/sync_sop_positions.py --dry-run   # 只看会新建多少，不写库
    uv run python scripts/sync_sop_positions.py             # 写库
"""

import asyncio
import logging
import sys

sys.path.insert(0, ".")

from app.core.database import async_session_factory
from app.modules.hr.service.sop_directory import import_positions_from_organization

# 开发环境回显 SQL 不看日志级别（引擎 echo=True），直接关掉这个记录器，
# 免得几百个岗位的 INSERT 把结果那一行淹没
logging.getLogger("sqlalchemy.engine.Engine").disabled = True


async def main() -> None:
    dry_run = "--dry-run" in sys.argv
    async with async_session_factory() as session:
        result = await import_positions_from_organization(session)
        if dry_run:
            await session.rollback()
        else:
            await session.commit()
    prefix = "[试运行，未写库] " if dry_run else ""
    print(
        f"{prefix}新建岗位 {result['created']} 个，已有 / 重复跳过 {result['skipped']} 个"
    )


if __name__ == "__main__":
    asyncio.run(main())
