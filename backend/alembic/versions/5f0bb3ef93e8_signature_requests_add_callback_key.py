"""signature_requests 增加 callback_key（签字服务回调的路由键）

外部签字服务新增了回调：发起时带上 callbackUrl，签完 / 撤销后服务主动 POST 过来。
回调请求体里没有 token，地址里也不放 token（token 能打开签署页内容，会进访问日志），
所以每条记录生成一个随机 key 放进回调地址，收到回调后按 key 找到记录再凭 token 查询。
上线前已发起的行没有 key，为空，只能靠手动查看刷新。
手写（不走 autogenerate）：autogenerate 会夹带其他模块的历史漂移。
"""

from collections.abc import Sequence

from sqlalchemy import Column, String

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5f0bb3ef93e8"
down_revision: str | None = "dff562f247f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "signature_requests"
_INDEX = "uq_signature_signature_requests_callback_key"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        Column("callback_key", String(64), nullable=True),
        schema="signature",
    )
    op.create_index(_INDEX, _TABLE, ["callback_key"], unique=True, schema="signature")


def downgrade() -> None:
    op.drop_index(_INDEX, table_name=_TABLE, schema="signature")
    op.drop_column(_TABLE, "callback_key", schema="signature")
