"""卡片按钮操作的汇总入口：主题模块一导入，按钮就登记上了。

别处一律从这里取 process_card_action——直接从主题模块或登记处取，可能漏登记。
"""

from app.modules.safety.service import (
    archive_actions,
    notice_actions,
    task_card_actions,
    team_confirm_actions,
)
from app.modules.safety.service.action_registry import (
    ACTION_HANDLERS,
    ActionHandler,
    action,
    process_card_action,
)

__all__ = [
    "ACTION_HANDLERS",
    "ActionHandler",
    "action",
    "archive_actions",
    "notice_actions",
    "process_card_action",
    "task_card_actions",
    "team_confirm_actions",
]
