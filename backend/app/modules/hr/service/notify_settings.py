"""通知开关与站内基础地址读取（存 hr.system_settings）。"""




def _get_base_url() -> str:
    """卡片按钮链接前缀：取 Settings.FRONTEND_URL（生产已配置项）。

    未配置时返回空串，调用方跳过按钮渲染——不再回退 localhost
    （收件人点开会打开自己的本机，纯属误导）。
    """
    from app.core.config import get_settings
    return (get_settings().FRONTEND_URL or "").strip().rstrip("/")


def _is_notify_enabled() -> bool:
    """是否启用绩效飞书通知（默认关闭，设置 HR_PERFORMANCE_NOTIFY=true 开启）"""
    from app.core.config import get_settings

    return get_settings().HR_PERFORMANCE_NOTIFY
