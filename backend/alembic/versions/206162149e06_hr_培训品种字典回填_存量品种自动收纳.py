"""hr 培训品种字典回填：存量品种自动收纳

一次性数据回填：把名单「品种 / 兼任品种」（顿号拆项）与授权「品种限定」里已经出现的
品种值收进 hr.training_varieties（启用状态）。此后品种字典就是全部品种的唯一维护入口，
停用/改名对存量值同样生效。「——」（没有品种的保留写法）与空白不收纳。

幂等：按 name 部分唯一索引 ON CONFLICT DO NOTHING，重复执行不产生重复行。
不回滚：删除字典行没有可靠的逆向映射（会误伤用户已改名/停用的行），与
4cb39e7a28c0 同约定。

Revision ID: 206162149e06
Revises: 48c518f200b9
Create Date: 2026-12-21 00:00:00.000000
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "206162149e06"
down_revision: str | None = "48c518f200b9"
branch_labels: str | None = None
depends_on: str | None = None

_NO_VARIETY_MARK = "——"


def upgrade() -> None:
    op.execute(
        f"""
        INSERT INTO hr.training_varieties (id, created_at, updated_at, is_deleted, name, is_active)
        SELECT gen_random_uuid(), now(), now(), false, v, true
        FROM (
            SELECT DISTINCT trim(v) AS v
            FROM hr.training_roster_profiles p,
                 unnest(string_to_array(COALESCE(p.variety, ''), '、')) AS v
            WHERE p.is_deleted = false
              AND trim(v) <> '' AND trim(v) <> '{_NO_VARIETY_MARK}'
            UNION
            SELECT DISTINCT trim(v)
            FROM hr.training_roster_profiles p,
                 unnest(string_to_array(COALESCE(p.concurrent_variety, ''), '、')) AS v
            WHERE p.is_deleted = false
              AND trim(v) <> '' AND trim(v) <> '{_NO_VARIETY_MARK}'
            UNION
            SELECT DISTINCT trim(v)
            FROM hr.user_department_access a,
                 jsonb_array_elements_text(COALESCE(a.varieties::jsonb, '[]'::jsonb)) AS v
            WHERE a.is_deleted = false
              AND trim(v) <> '' AND trim(v) <> '{_NO_VARIETY_MARK}'
        ) t
        ON CONFLICT DO NOTHING
        """
    )


def downgrade() -> None:
    # 数据回填不回滚：删除字典行没有可靠的逆向映射（会误伤用户已改名/停用的行）
    pass
