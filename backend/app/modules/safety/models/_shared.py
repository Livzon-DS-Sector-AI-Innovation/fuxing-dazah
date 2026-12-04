"""模型共用常量。"""

from sqlalchemy import text

# 软删除的行不占唯一键：重复添加→删除→添加时不会误触唯一约束
NOT_DELETED = text("is_deleted = false")
