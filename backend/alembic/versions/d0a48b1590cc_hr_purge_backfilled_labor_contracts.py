"""hr 劳动合同：清掉宽表回填的存量合同行

背景：31877707aa99 原先把员工档案 / 入职台账宽表里的合同起止回填成逐份合同行，
生产库执行的是带回填的版本。这批合同起止是过时数据，回填已从该迁移里去掉（空表
建库不再产生），本迁移把已写入的存量行清掉，让生产库与空表建库的结果一致。

范围：
- 合同行：只删回填写入的行（origin 为空）。上线后产生的合同不动——手工录入 /
  Excel 导入 / 续签的行 origin 各有取值；离职合同台账建档写的也是 'migration'
  而不是空，所以不能把 'migration' 一并算进来。
- 通知留痕、调阅记录：随合同行硬删。
- 扫描件版本：同系统内删除扫描件的做法，只置软删（is_deleted / is_current）。
  行里存着存储文件的唯一指向，迁移删不了文件，留行以备找回；存储文件本身不动。

不可逆：删掉的行没有副本，downgrade 不做恢复；要找回只能用执行前的数据库备份。
可重复执行。

注意：不要在模块顶层 import 业务包——空库环境没有 .env，导入链会让迁移图加载失败。

Revision ID: d0a48b1590cc
Revises: ad6695052982
Create Date: 2026-12-09 10:01:33.000000
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'd0a48b1590cc'
down_revision: str | None = 'ad6695052982'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = 'hr'


def upgrade() -> None:
    # 子表先处理：合同行删掉后就找不到它们的归属了
    op.execute(sa.text("""
        DELETE FROM hr.contract_access_logs
        WHERE contract_id IN (
            SELECT id FROM hr.labor_contracts WHERE origin IS NULL)
    """))
    op.execute(sa.text("""
        DELETE FROM hr.contract_notice_logs
        WHERE contract_id IN (
            SELECT id FROM hr.labor_contracts WHERE origin IS NULL)
    """))
    op.execute(sa.text("""
        UPDATE hr.contract_archive_versions
        SET is_deleted = true, is_current = false, updated_at = now()
        WHERE is_deleted = false
          AND contract_id IN (
              SELECT id FROM hr.labor_contracts WHERE origin IS NULL)
    """))
    op.execute(sa.text("""
        DELETE FROM hr.labor_contracts WHERE origin IS NULL
    """))


def downgrade() -> None:
    # 删掉的行没有副本，不做逆操作；要找回只能用执行前的数据库备份。
    pass
