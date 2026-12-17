"""易制毒物品三表（入库表 / 出库表 / 月度平衡表）按需生成。

读飞书多维表格的入库、出库记录，按时间段列出入库表/出库表并汇总各物品月末现存量；
月度平衡表不在平台计算，直接读飞书「月度平衡表」对应月份的数据。可导出 Excel。
不做在线同步、不落库、不写回飞书——每次「生成」实时读表。
"""

from app.modules.warehouse.precursor.errors import (
    PrecursorConfigError,
    PrecursorFeishuError,
)

__all__ = ["PrecursorConfigError", "PrecursorFeishuError"]
