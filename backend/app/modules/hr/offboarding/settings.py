"""离职管理的系统设置：hr.system_settings KV，键前缀 hr_offboarding.。

只剩一项——签字确认文案（离职证明签署页上请员工确认的话）。缺省值兜底，库里没配也能跑，
不新增环境变量。读写走通用的 /hr/system-settings KV 接口（系统配置 →「离职办理」页签）。
"""

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.models import SystemSetting

logger = logging.getLogger(__name__)

KEY_SIGN_STATEMENT = "hr_offboarding.sign_statement"
#: 文案里可用的占位符（设置页照这个提示 HR）
STATEMENT_PLACEHOLDERS = ("{姓名}", "{工号}", "{离职日期}")
DEFAULT_SIGN_STATEMENT = (
    "本人{姓名}（工号 {工号}）已收到公司出具的《解除劳动关系证明》"
    "（离职日期 {离职日期}），特此签字确认。"
)


async def load_sign_statement(db: AsyncSession) -> str:
    """签字确认文案；没配或配成空白用缺省文案。"""
    row = (await db.execute(
        select(SystemSetting).where(
            SystemSetting.key == KEY_SIGN_STATEMENT,
            SystemSetting.is_deleted.is_(False),
        )
    )).scalars().first()
    return (row.value or "").strip() if row else ""


def statement_text(
    template: str, *, name: str, employee_number: str | None, leave_date: str,
) -> str:
    """把文案里的 {姓名} {工号} {离职日期} 换成实际值。

    逐个占位符替换而不是 str.format：HR 在文案里写了别的花括号（或漏了占位符）照样能发，
    不会因为一个键对不上整次发起失败。空文案用缺省文案。
    """
    text = (template or "").strip() or DEFAULT_SIGN_STATEMENT
    for placeholder, value in zip(
        STATEMENT_PLACEHOLDERS, (name, employee_number or "—", leave_date), strict=True,
    ):
        text = text.replace(placeholder, value)
    return text
