"""培训人员名单的「品种 / 兼任品种」选项：名单上已有的取值收敛成一份。

名单编辑弹窗里这两列都是下拉，选项是同一份——名单上出现过的值（两列合并去重），
不另建品种字典：名单的品种在员工档案没有来源，没有别的维护入口，名单上有的就是全部选项。

- 「——」也是一项（2026-12-10 用户口径：保留「——」的选项）：名单上「没有品种」写的就是它，
  和空白一样常见，选它和留空是同一个意思，所以原样进选项、编辑时原样带出和存回；
- 空白不成选项；
- 一个单元格里写了多个（「A、B」）按顿号拆成单项，与培训通知的品种关键词筛选同一口径。
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import TrainingRosterProfile


def split_varieties(*cells: object) -> list[str]:
    """把若干个单元格里的品种拆成单项：去空白、去重，保持出现顺序。"""
    items: list[str] = []
    for cell in cells:
        for raw in str(cell or "").split("、"):
            item = raw.strip()
            if item and item not in items:
                items.append(item)
    return items


async def roster_variety_options(session: AsyncSession) -> list[str]:
    """品种选项 = 未删除的名单行上出现过的值（品种 ∪ 兼任品种），按名称排序。

    不分在职离职：品种是厂里的事实，不因为唯一持有人离职就该从下拉里消失。
    也不按数据范围收敛——数据范围只管培训管理员「能改谁」，不管「能改成什么」。
    """
    rows = (await session.execute(
        select(TrainingRosterProfile.variety, TrainingRosterProfile.concurrent_variety)
        .where(TrainingRosterProfile.is_deleted.is_(False))
    )).all()
    varieties: set[str] = set()
    for row in rows:
        varieties.update(split_varieties(*row))
    return sorted(varieties)
