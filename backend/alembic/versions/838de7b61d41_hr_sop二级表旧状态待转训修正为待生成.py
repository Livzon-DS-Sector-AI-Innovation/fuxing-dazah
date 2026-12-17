"""hr SOP 二级表：补转旧状态「待转训」为「待生成」

Revision ID: 838de7b61d41
Revises: a042797c923d
Create Date: 2026-12-15 18:10:16.464472
"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '838de7b61d41'
down_revision: str | None = 'a042797c923d'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # a3f7c1d9e5b2 把二级表口径从「转培训」改成「生成材料」时只转换了「已转训→已生成」，
    # 漏了「待转训→待生成」；代码里已没有地方认「待转训」，这些行按「待生成」筛选看不到、
    # 分场次保存与删除都会被拒。本迁移只做这一句状态值换名，不动其它数据
    # （与 a3f7c1d9e5b2 同性质的状态换名；12-15 用户确认走迁移）。
    # 仓库规范禁止在迁移脚本里直接写业务数据，这一句是经用户确认的例外（PR #77 描述里有记录）：
    # 它是旧枚举值的换名、不是业务数据，放在迁移里才能保证部署那一刻数据与代码口径一致。
    op.execute("UPDATE hr.sop_training_entries SET status = '待生成' WHERE status = '待转训'")


# 「待生成」这个说法出现的时刻：a3f7c1d9e5b2 的建稿时间。此前建的条目才可能是被本迁移换过名的
_VOCABULARY_CHANGED_AT = "TIMESTAMPTZ '2026-11-26 18:40:00+08:00'"


def downgrade() -> None:
    # 只把这次升级换名过的行换回去：它们都建在「待生成」这个说法出现之前。全表换回会把升级之后
    # 正常产生的「待生成」行也打成代码已经不认的「待转训」
    op.execute(
        "UPDATE hr.sop_training_entries SET status = '待转训' "
        f"WHERE status = '待生成' AND created_at <= {_VOCABULARY_CHANGED_AT}"
    )
