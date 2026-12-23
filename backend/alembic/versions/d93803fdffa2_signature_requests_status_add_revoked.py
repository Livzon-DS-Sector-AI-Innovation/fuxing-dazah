"""signature_requests 签署状态增加 revoked（发起方撤销）

外部签字服务新增了撤销签署：撤销后记录状态是 revoked、链接立即失效。
状态列上的 CHECK 约束是封闭值集，这里重建约束把 revoked 放进去。
手写（不走 autogenerate）：autogenerate 不比较 CHECK 约束，还会夹带其他模块的历史漂移。
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by alembic.
revision: str = 'd93803fdffa2'
down_revision: str | None = '13c0652c79f2'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONSTRAINT = 'ck_signature_signature_requests_status'
_TABLE = 'signature_requests'


def upgrade() -> None:
    op.drop_constraint(_CONSTRAINT, _TABLE, schema='signature', type_='check')
    op.create_check_constraint(
        _CONSTRAINT, _TABLE,
        "status IN ('pending', 'signed', 'expired', 'revoked')",
        schema='signature',
    )


def downgrade() -> None:
    op.drop_constraint(_CONSTRAINT, _TABLE, schema='signature', type_='check')
    # 迁移不写业务数据：库里已有 revoked 行时旧约束会拒绝重建，需先人工处理这些行
    op.create_check_constraint(
        _CONSTRAINT, _TABLE,
        "status IN ('pending', 'signed', 'expired')",
        schema='signature',
    )
