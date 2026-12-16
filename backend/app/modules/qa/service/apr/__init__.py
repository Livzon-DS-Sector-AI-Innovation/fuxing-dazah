"""QA 年度产品回顾（PQR）业务编排：模板配置 / 批次录入 / 趋势 / 汇总 / 年度锁定。

按域拆成子模块（common/template/entry/analysis/export/excel_import/report/
lock/snapshot），对外整包 re-export——api 层仍以 ``service.apr.X`` 方式调用，
导入面由 test_package_surface 兜底。

领域口径（全模块一致）：
- 统计量（均值/极值/±3σ）一律本层查询时计算；数值列允许录入文字结果
  （未检出等），原始记录保留文字，统计口径由列定义 nd_policy 决定。
- 值保存为全量替换（硬删+插入）；Excel 导入另有 merge（非空覆盖）模式。
- 锁定口径：产品×年度 locked 后拦截批次与值的全部写操作；锁定瞬间保存
  模板配置快照，历年回顾/导出/报告按快照渲染，之后模板怎么调整都不改写
  历史（多值字段的取值名也随快照冻结）。
"""

from app.modules.qa.service.apr.analysis import (
    MIN_STATS_SAMPLES,
    align_series,
    build_series_payload,
    build_trend_points,
    classify_point,
    compute_column_stats,
    get_cpk_level,
    resolve_trend_limits,
    summary,
    trend,
)
from app.modules.qa.service.apr.common import (
    APR_LOG_ACTION_BATCH_DELETED,
    APR_LOG_ACTION_IMPORTED,
    APR_LOG_ACTION_SAVED,
    APR_LOG_ACTIONS,
)
from app.modules.qa.service.apr.entry import (
    batch_values,
    create_batch,
    delete_batch,
    list_batches,
    save_batch_values,
    update_batch,
)
from app.modules.qa.service.apr.excel_import import (
    build_import_template,
    import_section_values,
)
from app.modules.qa.service.apr.export import (
    build_export_workbook,
    build_section_export,
)
from app.modules.qa.service.apr.lock import (
    list_annual_reviews,
    set_annual_review_lock,
)
from app.modules.qa.service.apr.report import (
    build_report_rows,
    build_section_report,
    chart_limit_specs,
)
from app.modules.qa.service.apr.snapshot import (
    build_config_snapshot,
    find_snapshot_series,
    load_config,
    load_section_config,
    snapshot_of,
)
from app.modules.qa.service.apr.template import (
    copy_section,
    copy_template,
    create_item,
    create_product,
    create_section,
    delete_item,
    delete_product,
    delete_section,
    list_products,
    list_sections,
    reorder_items,
    update_item,
    update_product,
    update_section,
)

__all__ = [
    "APR_LOG_ACTIONS",
    "APR_LOG_ACTION_BATCH_DELETED",
    "APR_LOG_ACTION_IMPORTED",
    "APR_LOG_ACTION_SAVED",
    "MIN_STATS_SAMPLES",
    "align_series",
    "batch_values",
    "build_config_snapshot",
    "build_export_workbook",
    "build_import_template",
    "build_report_rows",
    "build_section_export",
    "build_section_report",
    "build_series_payload",
    "build_trend_points",
    "chart_limit_specs",
    "classify_point",
    "compute_column_stats",
    "copy_template",
    "copy_section",
    "create_batch",
    "create_item",
    "create_product",
    "create_section",
    "delete_batch",
    "delete_item",
    "delete_product",
    "delete_section",
    "find_snapshot_series",
    "get_cpk_level",
    "import_section_values",
    "list_annual_reviews",
    "list_batches",
    "list_products",
    "list_sections",
    "load_config",
    "load_section_config",
    "reorder_items",
    "resolve_trend_limits",
    "save_batch_values",
    "set_annual_review_lock",
    "snapshot_of",
    "summary",
    "trend",
    "update_batch",
    "update_item",
    "update_product",
    "update_section",
]
