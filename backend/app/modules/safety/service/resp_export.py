"""责任书任务数据的按需导出（safety-resp，设计文档 §5.8）：同步构建 ZIP。

内容＝该任务全部已固化归档件 PDF（文件名 {编号}.pdf）＋台账 xlsx（姓名/工号/
部门/编号/状态/签署时间/模板版本/归档哈希；openpyxl 写法与 learn_xlsx 一致）。
纯内存（zipfile + BytesIO），不改任何数据；归档件超过上限时拒绝（同步导出
不该一口气打几千份，拟定值 400，真要全量走台账筛选分批导）。
"""

from __future__ import annotations

import logging
import zipfile
from datetime import datetime
from io import BytesIO
from urllib.parse import quote
from uuid import UUID

from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.file_storage import read_object
from app.core.time import APP_TZ
from app.modules.safety.constants import RESP_STATUS_FROZEN
from app.modules.safety.models import RespSignature, RespTemplate
from app.modules.safety.service import resp_tasks
from app.modules.safety.service.learn_xlsx import write_sheet

logger = logging.getLogger(__name__)

#: 同步导出最多打包多少份归档件（超出 400 拒绝，拟定值）
RESP_EXPORT_MAX_ARCHIVES = 400

LEDGER_HEADERS = ["姓名", "工号", "部门", "编号", "状态", "签署时间", "模板版本", "归档哈希"]


async def build_task_export(db: AsyncSession, task_id: UUID) -> tuple[bytes, str]:
    """构建一个任务的导出 ZIP，返回（字节, 建议文件名）。

    台账列全部记录（含未签，状态列见状态机）；归档件只装已固化的，存储里读不到
    的记日志跳过（xlsx 里的哈希照实反映，缺件可对照发现）。只读，不写库。
    """
    task = await resp_tasks.get_task_or_404(db, task_id)
    records = list(
        (
            await db.scalars(
                select(RespSignature)
                .where(
                    RespSignature.task_id == task.id,
                    RespSignature.is_deleted.is_(False),
                )
                .order_by(RespSignature.resp_no)
            )
        ).all()
    )
    frozen = [r for r in records if r.status == RESP_STATUS_FROZEN and r.frozen_pdf_key]
    if len(frozen) > RESP_EXPORT_MAX_ARCHIVES:
        raise AppException(
            400,
            f"已固化归档件 {len(frozen)} 份，超过同步导出上限（{RESP_EXPORT_MAX_ARCHIVES}）；"
            "请按部门/状态分批导出",
        )
    template = await db.get(RespTemplate, task.template_id)
    template_label = (
        f"{template.name} v{task.template_version}"
        if template is not None and not template.is_deleted
        else f"v{task.template_version}"
    )

    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for record in frozen:
            stored = read_object("safety", record.frozen_pdf_key or "")
            if stored is None:
                logger.warning(
                    "safety 导出：归档件读不到（%s，%s），已跳过",
                    record.resp_no,
                    record.frozen_pdf_key,
                )
                continue
            archive.writestr(f"{record.resp_no}.pdf", stored[0])
        archive.writestr("台账.xlsx", _ledger_xlsx(records, template_label))
    return buf.getvalue(), f"{task.title}.zip"


def _ledger_xlsx(records: list[RespSignature], template_label: str) -> bytes:
    """台账工作表：每条签署记录一行（签署时间为空＝还没签）。"""
    from openpyxl import Workbook  # noqa: PLC0415

    rows = [
        [
            record.employee_name,
            record.employee_no,
            record.department,
            record.resp_no,
            record.status,
            _time_text(record.signed_at),
            template_label,
            record.frozen_sha256 or "",
        ]
        for record in records
    ]
    wb = Workbook()
    write_sheet(wb.active, LEDGER_HEADERS, rows)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _time_text(value: datetime | None) -> str:
    """签署时间（库内 UTC aware）→ 本地时区的 YYYY-MM-DD HH:MM；空记录留空。"""
    if value is None:
        return ""
    return value.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M")


def zip_response(content: bytes, filename: str) -> Response:
    """ZIP 下载响应（文件名中文化写法与 learn_xlsx.xlsx_response 一致）。"""
    ascii_fallback = filename.encode("ascii", "ignore").decode() or "resp_export.zip"
    return Response(
        content=content,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_fallback}"; filename*=utf-8\'\'{quote(filename)}'
            )
        },
    )
