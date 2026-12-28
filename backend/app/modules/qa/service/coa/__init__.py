"""QA COA 域业务编排：客户标准配置 / docx 导入 / 出具登记 / 矩阵透视 / 模板回填。

子模块：ai_parse（DeepSeek 文档解析+提取，版式无关）/ docx_parse（域模型
与确定性文本工具）/ common（序列化与 404）/ standards（产品与标准 CRUD）/
import_standard（docx→标准草稿）/ issuance（报告登记、导入匹配、矩阵）/
copy（复制到其它模板：同批号登记到另一模板，记每格来源；更新版本时按同一
条路把旧版本的未出报登记迁过来）/
method_entry（检验员按批号 + 检验方法录入结果，写进该批次所有含该项目的记录）/
report_log（出具登记操作日志：逐格前后快照）/ template_address（模板编址与
写入）/ template_bind（AI 标注+确定性校验+人工确认）/ template_render（按
标注回填登记数据）/ template_pdf（回填结果转 PDF 供快速打印，带缓存）/
render_archive（生成留档与验证）/ spec_limit（结果越界判定，口径同前端）/
spec_methods（客户标准 ↔ 质量标准：逐项目的检验方法编号）/
scan_parse（扫描件识别：OCR + 多模态看签字栏）/ scan_rules（扫描件校验规则）/
scan_verify（校验报告：扫描件对照客户标准，不落库）。
对外整包 re-export——api 层以 ``service.coa.X`` 调用。
"""

from app.modules.qa.service.coa.ai_parse import (
    COA_AI_PROMPT_VERSION_STRUCTURE,
    COA_AI_PROMPT_VERSION_VALUES,
    parse_docx_ai,
)
from app.modules.qa.service.coa.common import resolve_standard_fields
from app.modules.qa.service.coa.copy import copy_report, migrate_predecessor_reports
from app.modules.qa.service.coa.docx_parse import (
    CoaDocxParse,
    CoaParsedField,
    CoaParsedItem,
    item_code,
    normalize,
    parse_date_text,
    parse_number,
    parse_spec,
    sop_code_of,
    split_bilingual,
)
from app.modules.qa.service.coa.import_standard import import_standard_preview
from app.modules.qa.service.coa.issuance import (
    create_report,
    delete_report,
    get_report_detail,
    import_report_preview,
    list_reports,
    matrix,
    update_report,
)
from app.modules.qa.service.coa.method_entry import (
    method_items,
    submit_method_values,
)
from app.modules.qa.service.coa.render_archive import (
    get_render_record_or_404,
    list_renders,
    read_render_file,
    verify_docx,
)
from app.modules.qa.service.coa.report_log import list_report_changes
from app.modules.qa.service.coa.scan_verify import verify_scans
from app.modules.qa.service.coa.search import search_reports
from app.modules.qa.service.coa.spec_methods import (
    align_spec_methods,
    get_spec_methods,
    list_spec_documents,
    save_spec_methods,
)
from app.modules.qa.service.coa.standards import (
    create_product,
    create_standard,
    delete_standard,
    get_standard_detail,
    list_product_fields,
    list_products,
    list_standards,
    replace_items,
    replace_product_fields,
    replace_standard_fields,
    restore_standard_fields,
    update_product,
    update_standard,
)
from app.modules.qa.service.coa.template_bind import (
    annotate_template,
    download_template,
    get_template,
    save_template_binding,
    upload_template,
)
from app.modules.qa.service.coa.template_pdf import (
    COA_PDF_MIME,
    print_failure_lines,
    render_report_pdf,
)
from app.modules.qa.service.coa.template_render import (
    COA_DOCX_MIME,
    build_report_docx,
    check_report_render,
    current_serial_status,
    generate_report_serial,
    render_report_docx,
    set_current_serial,
)

__all__ = [
    "COA_AI_PROMPT_VERSION_STRUCTURE",
    "COA_AI_PROMPT_VERSION_VALUES",
    "CoaDocxParse",
    "CoaParsedField",
    "CoaParsedItem",
    "item_code",
    "normalize",
    "parse_date_text",
    "parse_docx_ai",
    "parse_number",
    "parse_spec",
    "sop_code_of",
    "split_bilingual",
    "import_standard_preview",
    "create_report",
    "copy_report",
    "delete_report",
    "get_render_record_or_404",
    "get_report_detail",
    "import_report_preview",
    "list_report_changes",
    "list_renders",
    "list_reports",
    "matrix",
    "migrate_predecessor_reports",
    "method_items",
    "submit_method_values",
    "read_render_file",
    "search_reports",
    "update_report",
    "verify_docx",
    "verify_scans",
    "list_spec_documents",
    "get_spec_methods",
    "align_spec_methods",
    "save_spec_methods",
    "create_product",
    "create_standard",
    "delete_standard",
    "get_standard_detail",
    "list_product_fields",
    "list_products",
    "list_standards",
    "replace_items",
    "replace_product_fields",
    "replace_standard_fields",
    "resolve_standard_fields",
    "restore_standard_fields",
    "update_product",
    "update_standard",
    # 模板回填
    "COA_DOCX_MIME",
    "COA_PDF_MIME",
    "annotate_template",
    "build_report_docx",
    "check_report_render",
    "current_serial_status",
    "download_template",
    "generate_report_serial",
    "get_template",
    "print_failure_lines",
    "render_report_docx",
    "render_report_pdf",
    "save_template_binding",
    "set_current_serial",
    "upload_template",
]
