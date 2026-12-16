"""员工与台账 Excel 导出共用的列定义、格式化工具与员工档案导出服务。"""

from datetime import date
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.hr.deps import HrAccessContext
from app.modules.hr.repository.employee import EmployeeRepository
from app.modules.hr.schemas.employee import _mask_id_card

if TYPE_CHECKING:
    from openpyxl import Workbook


def _build_export_columns() -> list[tuple[str, str]]:
    """按导入模板 _UPLOAD_COLUMN_MAP 的列头顺序构建导出列定义（去重取首个中文名）。

    每项为 (表头, 数据库字段名)。
    """
    from app.modules.hr.service import EmployeeService

    col_map = EmployeeService._UPLOAD_COLUMN_MAP
    seen: set[str] = set()
    columns: list[tuple[str, str]] = []

    # 去重：同一 DB 字段有多个中文别名时，取第一个；
    # feishu_open_id 是同步元数据（「员工账号」列），不进导出
    for header, field in col_map.items():
        if field in seen or field == "feishu_open_id":
            continue
        seen.add(field)
        columns.append((header, field))

    return columns


def _fmt_date(val: date | None) -> str:
    """日期 → YYYY-MM-DD 字符串，None → ""。"""
    if val is None:
        return ""
    if hasattr(val, "isoformat"):
        return val.isoformat()
    return str(val)


def _fmt_list(val: list[Any] | None) -> str:
    """list / JSON 数组 → 逗号拼接字符串。"""
    if val is None:
        return ""
    if isinstance(val, list):
        return ",".join(str(v) for v in val)
    return str(val)


class EmployeeExportService:
    """员工档案 Excel 导出服务：数据范围收敛复用员工列表口径，查询与工作簿组装。"""

    def __init__(self, session: AsyncSession) -> None:
        self.repo = EmployeeRepository(session)

    async def export_employee_archive(
        self,
        hr_scope: HrAccessContext,
        *,
        department: str | None,
        status: str | None,
        keyword: str | None,
        uncategorized_only: bool,
        filters: dict[str, Any] | None,
    ) -> tuple["Workbook", str]:
        """导出员工档案为 Excel 工作簿（按数据范围限制），列头与导入模板一致（身份证已脱敏）。

        支持与员工列表相同的筛选参数：不传参数时导出全量（历史行为），
        传筛选参数时导出内容与列表当前筛选结果一致。
        返回 (工作簿, 下载文件名)。
        """
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font

        from app.modules.hr.service.employee import EmployeeService

        # 复用列表查询的筛选实现（员工表数百行量级，一次取全即可）
        employees, _total = await EmployeeService(self.repo.session).list_employees_in_scope(
            hr_scope,
            department=department,
            status=status,
            keyword=keyword,
            uncategorized_only=uncategorized_only,
            page=1,
            page_size=100_000,
            filters=filters,
        )

        export_cols = _build_export_columns()

        wb = Workbook()
        ws = wb.active
        assert ws is not None  # openpyxl 新建工作簿必有活动工作表
        ws.title = "员工档案"

        # 写表头
        for col_idx, (header, _) in enumerate(export_cols, 1):
            cell = ws.cell(row=1, column=col_idx, value=header)
            cell.font = Font(bold=True)
            cell.alignment = Alignment(horizontal="center")

        # 写数据行
        for row_idx, emp in enumerate(employees, 2):
            for col_idx, (_, field_name) in enumerate(export_cols, 1):
                val = getattr(emp, field_name, None)

                # 特殊格式化
                if field_name == "id_card":
                    val = _mask_id_card(val)
                elif field_name == "_birth_date":
                    # 出生年月：用 birth_year/birth_month/birth_day 拼装
                    year = getattr(emp, "birth_year", None)
                    month = getattr(emp, "birth_month", None)
                    day = getattr(emp, "birth_day", None)
                    if year and month and day:
                        val = f"{year}-{month:02d}-{day:02d}"
                    elif year and month:
                        val = f"{year}-{month:02d}"
                    elif year:
                        val = str(year)
                    else:
                        val = ""
                elif isinstance(val, date):
                    val = _fmt_date(val)
                elif isinstance(val, list):
                    val = _fmt_list(val)

                cell_val = str(val) if val is not None else ""
                ws.cell(row=row_idx, column=col_idx, value=cell_val)

        filename = f"employee_export_{date.today().isoformat()}.xlsx"
        return wb, filename
