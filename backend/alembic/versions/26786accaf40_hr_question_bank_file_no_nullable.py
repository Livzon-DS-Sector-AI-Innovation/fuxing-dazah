"""hr_question_bank_file_no_nullable

Revision ID: 26786accaf40
Revises: 29a1f0c5b95e
Create Date: 2026-11-30 17:47:50.022426

对齐 hr.question_bank.file_no 与 ORM（nullable=True）：部分环境手工建表带
NOT NULL 约束，导致无文件编号的题目（段落式问答题库导入、手工录入）插入失败。
"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '26786accaf40'
down_revision: Union[str, None] = '29a1f0c5b95e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE hr.question_bank ALTER COLUMN file_no DROP NOT NULL")


def downgrade() -> None:
    op.execute("ALTER TABLE hr.question_bank ALTER COLUMN file_no SET NOT NULL")
