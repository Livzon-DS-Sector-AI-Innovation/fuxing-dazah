"""易制毒三表异常（API 层映射为可读的 4xx/502）。"""

from __future__ import annotations


class PrecursorConfigError(Exception):
    """多维表坐标等运行参数缺失或无法识别（422 语义）。"""


class PrecursorFeishuError(Exception):
    """读取飞书多维表失败——网络、权限或业务码错误（502 语义）。"""
