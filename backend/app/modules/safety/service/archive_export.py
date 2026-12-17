"""按需导出（M5，11 卡）：一份档案一个可打印 PDF，模板只作字段依据（v8 附录 A）。

页序＝三级教育卡 → 公司级/部门级/班组级签到表 → 上岗证 → 档案册记录卡（试卷不导）。
签名图按透明通道合成白底印进格子、旁边印签字时间；个人信息（性别/学历/联系电话/
文化程度）按工号实时读 HR，只用于生成文件，不落库不写日志。每页页脚＝档案编号、
导出时间、导出人；未归档的每页页眉标「未归档·预览」。纯 Python（fpdf2）生成，
中文字体用仓库自带的 NotoSansSC（backend/assets/fonts，随代码打包）；产物只进内存。
导出是只读操作，不改档案任何数据。
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from fpdf import FPDF
from PIL import Image

from app.core import file_storage
from app.core.time import APP_TZ
from app.modules.hr import public_api as hr
from app.modules.safety import repository
from app.modules.safety.constants import (
    LESSON_DOC,
    LEVEL_NAMES,
    SIGN_CAPTURED,
    SIGN_LEVEL_WORK_CERT,
    SIGN_ROLE_EDUCATEE,
    SIGN_ROLE_EDUCATOR,
    SIGN_ROLE_MANAGER,
    STATUS_ARCHIVED,
    Level,
)
from app.modules.safety.models import (
    SignRecord,
    TrainingArchive,
    TrainingLevelProgress,
)
from app.modules.safety.service import learn_archive_records
from app.modules.safety.service.progress import content_items

logger = logging.getLogger(__name__)

#: 中文字体（仓库自带，随代码打包；常规与粗体共用同一 TTF）
FONT_FILE = "NotoSansSC.ttf"
_PAGE_WIDTH = 210  # A4 mm
_MARGIN = 14


def find_font(filename: str = FONT_FILE) -> Path:
    """在 backend/assets/fonts 里找字体（照 hr/template_utils 的口径）。"""
    here = Path(__file__).resolve()
    candidates = (
        here.parents[4] / "assets" / "fonts" / filename,
        Path.cwd() / "assets" / "fonts" / filename,
        Path.cwd() / "backend" / "assets" / "fonts" / filename,
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"找不到中文字体 {filename}（candidates: {candidates}）")


@dataclass(slots=True)
class SignatureExhibit:
    """一个签字点的导出素材：白底合成后的 PNG 与签字时间。"""

    image: bytes | None = None
    signed_at_text: str = ""


@dataclass(slots=True)
class OnlineExhibitEntry:
    """一个线上学习条目的导出素材（L3-05；日期已是 APP_TZ 自然日文本）。"""

    date: str
    course_title: str
    lesson_title: str
    type_label: str  # 视频 / 教材
    minutes: int
    completed: bool


@dataclass(slots=True)
class FreezeEvidenceEntry:
    """固化取证页的一行：一个签字点的观测摘要。"""

    point_label: str  # 如「公司级·受教育人」
    signer: str
    signed_at_text: str
    image_sha256: str
    event_hash: str  # 签字观测事件的链上 row_hash


@dataclass(slots=True)
class FreezeEvidence:
    """固化取证页的素材：冻结说明与各签字点的观测哈希。"""

    frozen_at_text: str
    entries: list[FreezeEvidenceEntry]
    chain_note: str


@dataclass(slots=True)
class LevelExhibit:
    """一级的导出素材：培训与签字字段全部取自平台库。

    online_entries 非空时出勤页加「线上培训明细」块；为空时导出与 L3 之前逐字节一致。
    """

    level: Level
    status: str = ""
    content_summary: str = ""
    actual_hours: str = ""
    required_hours: str = ""
    trainer: str = ""
    completed_date: str = ""
    exam_result: str = ""
    online_entries: list[OnlineExhibitEntry] = field(default_factory=list)
    online_total_seconds: float = 0.0
    educatee: SignatureExhibit = field(default_factory=SignatureExhibit)
    educator: SignatureExhibit = field(default_factory=SignatureExhibit)


@dataclass(slots=True)
class ExportInput:
    """渲染输入：全部来自平台库；个人信息用完即弃。"""

    archive: TrainingArchive
    levels: list[LevelExhibit]
    work_cert: SignatureExhibit
    approved_work_date: str
    archived_line: str
    personal: dict[str, hr.HrEmployeePersonalInfo]
    exported_by: str
    exported_at: datetime
    preview: bool

    @property
    def archive_no(self) -> str:
        return self.archive.archive_no

    @property
    def personal_of_employee(self) -> hr.HrEmployeePersonalInfo | None:
        return self.personal.get(self.archive.employee_number)


async def collect_export_input(
    db: Any,
    archive_id: Any,
    *,
    exported_by: str,
    exported_at: datetime,
) -> ExportInput | None:
    """从平台库装配渲染输入（只读）；档案不存在或已软删返回 None。"""
    archive = await repository.get_archive(db, archive_id)
    if archive is None:
        return None
    levels = await repository.list_level_progress(db, archive.id)
    sign_records = await repository.list_sign_records(db, archive.id)
    summaries = await repository.latest_exam_summaries(db, archive.id)
    personal = await hr.get_employee_personal_info(db, [archive.employee_number])
    by_point = {(r.level_code, r.sign_role): r for r in sign_records}
    online_by_level = await learn_archive_records.online_entries_by_level(db, archive)
    exhibits: list[LevelExhibit] = []
    for level in Level:
        row = next((item for item in levels if item.level_code == level.value), None)
        summary = summaries.get(level.value, "")
        online_entries = online_by_level.get(level.value, [])
        exhibit = LevelExhibit(
            level=level,
            status=row.level_status if row is not None else "",
            content_summary=_content_text(row),
            actual_hours=_hours_text(row),
            required_hours=f"{row.required_hours:g} 学时" if row is not None else "",
            trainer=_trainer_of(archive, row),
            completed_date=_date_text(row.level_completed_date if row is not None else None),
            exam_result=summary,
            online_entries=[
                OnlineExhibitEntry(
                    date=entry.date.isoformat(),
                    course_title=entry.course_title,
                    lesson_title=entry.lesson_title,
                    type_label="教材" if entry.record_type == LESSON_DOC else "视频",
                    minutes=int(entry.studied_seconds / 60 + 0.5) if entry.studied_seconds > 0 else 0,
                    completed=entry.course_completed,
                )
                for entry in online_entries
            ],
            online_total_seconds=sum(entry.studied_seconds for entry in online_entries),
            educatee=_signature_exhibit(by_point.get((level.value, SIGN_ROLE_EDUCATEE))),
            educator=_signature_exhibit(by_point.get((level.value, SIGN_ROLE_EDUCATOR))),
        )
        exhibits.append(exhibit)
    approved = archive.approved_work_date
    archived_line = (
        f"归档时间：{archive.archived_at.astimezone(APP_TZ).strftime('%Y-%m-%d %H:%M')}"
        f"　归档人：{archive.archived_by_name or ''}"
        if archive.archived_at is not None
        else ""
    )
    return ExportInput(
        archive=archive,
        levels=exhibits,
        work_cert=_signature_exhibit(by_point.get((SIGN_LEVEL_WORK_CERT, SIGN_ROLE_MANAGER))),
        approved_work_date=_date_text(approved),
        archived_line=archived_line,
        personal=personal,
        exported_by=exported_by,
        exported_at=exported_at,
        preview=archive.overall_status != STATUS_ARCHIVED,
    )


async def export_archive_pdf(
    db: Any, archive_id: Any, *, exported_by: str, exported_at: datetime
) -> bytes | None:
    """装配＋渲染；档案不存在返回 None。只读，不改档案。"""
    data = await collect_export_input(
        db, archive_id, exported_by=exported_by, exported_at=exported_at
    )
    if data is None:
        return None
    return render_archive_pdf(data)


# ── 素材的小工具 ──


def _content_text(row: TrainingLevelProgress | None) -> str:
    if row is None:
        return ""
    items = content_items(row)
    return "、".join(item for item in items if item)


def _hours_text(row: TrainingLevelProgress | None) -> str:
    if row is None or row.actual_hours is None:
        return ""
    hours = row.actual_hours
    value = float(hours) if isinstance(hours, Decimal) else hours
    return f"{value:g} 学时"


def _trainer_of(archive: TrainingArchive, row: TrainingLevelProgress | None) -> str:
    from app.modules.safety.service.progress import trainer_name

    if row is None:
        return ""
    return trainer_name(archive, row) or ""


def _date_text(value: date | None) -> str:
    return value.isoformat() if value is not None else ""


def _signature_exhibit(record: SignRecord | None) -> SignatureExhibit:
    """签字点的素材：白底合成的签名图与签字时间；没取证的就留空格子。"""
    if record is None or record.status != SIGN_CAPTURED or not record.storage_key:
        return SignatureExhibit(signed_at_text="")
    stored = file_storage.read_object("safety", record.storage_key)
    if stored is None:
        logger.warning("safety 导出：签名图读不到（%s）", record.storage_key)
        return SignatureExhibit(signed_at_text="")
    signed_at = record.signed_at.astimezone(APP_TZ).strftime("%Y-%m-%d") if record.signed_at else ""
    try:
        return SignatureExhibit(image=_white_background_png(stored[0]), signed_at_text=signed_at)
    except Exception as exc:  # noqa: BLE001 — 坏图降级留空格子，不挡整份导出
        logger.warning("safety 导出：签名图合成失败（%s）：%s", record.storage_key, exc)
        return SignatureExhibit(signed_at_text=signed_at)


def _white_background_png(png: bytes) -> bytes:
    """透明底签名 → 白底（打印件上可见；与输入签字判定同一 alpha 思路）。"""
    image = Image.open(io.BytesIO(png)).convert("RGBA")
    background = Image.new("RGBA", image.size, (255, 255, 255, 255))
    composited = Image.alpha_composite(background, image).convert("RGB")
    buf = io.BytesIO()
    composited.save(buf, "PNG")
    return buf.getvalue()


# ── 渲染 ──


class _ArchivePDF(FPDF):
    """页眉（未归档预览标记）与页脚（档案编号、导出时间、导出人）。"""

    def __init__(self, data: ExportInput) -> None:
        super().__init__(format="A4", unit="mm")
        self._data = data
        font = str(find_font())
        self.add_font("NotoSans", "", font)
        self.add_font("NotoSans", "B", font)
        self.set_auto_page_break(auto=False)
        self.set_margins(_MARGIN, _MARGIN, _MARGIN)

    def header(self) -> None:
        if self._data.preview:
            self.set_font("NotoSans", "B", 14)
            self.set_text_color(200, 60, 60)
            self.cell(0, 8, "未归档·预览", align="C", new_x="LMARGIN", new_y="NEXT")
            self.set_text_color(0, 0, 0)
            self.ln(2)

    def footer(self) -> None:
        self.set_y(-18)
        self.set_font("NotoSans", "", 8)
        self.set_text_color(90, 90, 90)
        exported = self._data.exported_at.astimezone(APP_TZ).strftime("%Y-%m-%d %H:%M")
        self.cell(0, 4, f"档案编号：{self._data.archive_no}", align="L", new_x="LMARGIN", new_y="NEXT")
        self.cell(
            0,
            4,
            f"导出时间：{exported}　导出人：{self._data.exported_by}",
            align="L",
        )
        self.set_text_color(0, 0, 0)


def render_archive_pdf(data: ExportInput, evidence: FreezeEvidence | None = None) -> bytes:
    """纯渲染：装配好的输入 → PDF bytes。

    evidence 非空时在末尾追加「固化取证页」（归档固化专用）；默认 None，
    输出与不带取证页时逐字节一致。
    """
    pdf = _ArchivePDF(data)
    _education_card_page(pdf, data)
    for exhibit in data.levels:
        _attendance_page(pdf, data, exhibit)
    _work_cert_page(pdf, data)
    _record_card_page(pdf, data)
    if evidence is not None:
        _evidence_page(pdf, data, evidence)
    return bytes(pdf.output())


def _evidence_page(pdf: _ArchivePDF, data: ExportInput, evidence: FreezeEvidence) -> None:
    """固化取证页：签字观测摘要与固化说明（归档固化追加在档案册末尾）。"""
    _page_title(pdf, "固化取证页")
    pdf.set_font("NotoSans", "", 10)
    _row(pdf, [("档案编号", data.archive_no), ("固化时间", evidence.frozen_at_text)], [60, 122])
    pdf.ln(2)
    _section(pdf, "签字观测")
    for entry in evidence.entries:
        pdf.set_font("NotoSans", "", 9)
        pdf.cell(50, 6, f"签字点：{entry.point_label}", border=1)
        pdf.cell(60, 6, f"签字人：{entry.signer[:14]}", border=1)
        pdf.cell(72, 6, f"签字时间：{entry.signed_at_text}", border=1, new_x="LMARGIN", new_y="NEXT")
        pdf.multi_cell(
            0,
            6,
            f"签名图 SHA-256：{entry.image_sha256}",
            border=1,
            new_x="LMARGIN",
            new_y="NEXT",
        )
        pdf.multi_cell(
            0,
            6,
            f"观测事件行哈希：{entry.event_hash}",
            border=1,
            new_x="LMARGIN",
            new_y="NEXT",
        )
    pdf.ln(3)
    pdf.set_font("NotoSans", "", 9)
    pdf.multi_cell(0, 5, evidence.chain_note, border=0, new_x="LMARGIN", new_y="NEXT")


def _page_title(pdf: _ArchivePDF, title: str) -> None:
    pdf.add_page()
    pdf.set_font("NotoSans", "B", 16)
    pdf.cell(0, 10, title, align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)


def _section(pdf: _ArchivePDF, title: str) -> None:
    pdf.set_font("NotoSans", "B", 11)
    pdf.set_fill_color(235, 235, 235)
    pdf.cell(0, 7, title, fill=True, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(1)


def _row(pdf: _ArchivePDF, cells: list[tuple[str, str]], widths: list[float]) -> None:
    """一行「标签：值」的格子（宽度按 mm；值留空就空着）。"""
    pdf.set_font("NotoSans", "", 10)
    for (label, value), width in zip(cells, widths, strict=True):
        pdf.cell(width, 7, f"{label}：{value}", border=1)
    pdf.ln()


def _personal_line(data: ExportInput) -> str:
    info = data.personal_of_employee
    gender = info.gender if info else None
    education = info.education if info else None
    phone = info.phone if info else None
    return f"性别：{gender or ''}　学历：{education or ''}　联系电话：{phone or ''}"


def _signature_into(pdf: _ArchivePDF, exhibit: SignatureExhibit, x: float, y: float, w: float, h: float) -> None:
    """把白底签名图放进格子，下方一行签字时间；没签名留空格子。"""
    pdf.set_draw_color(120, 120, 120)
    pdf.rect(x, y, w, h)
    if exhibit.image is not None:
        try:
            pdf.image(io.BytesIO(exhibit.image), x=x, y=y, w=w, h=h)
        except Exception as exc:  # noqa: BLE001 — 贴图失败降级为占位文字
            logger.warning("safety 导出：签名贴图失败：%s", exc)
            pdf.set_font("NotoSans", "", 8)
            pdf.set_xy(x, y + h / 2 - 2)
            pdf.cell(w, 4, "（签名图无法显示）", align="C")
    if exhibit.signed_at_text:
        pdf.set_font("NotoSans", "", 8)
        pdf.set_xy(x, y + h + 1)
        pdf.cell(w, 4, f"签字时间：{exhibit.signed_at_text}", align="C")


def _education_card_page(pdf: _ArchivePDF, data: ExportInput) -> None:
    archive = data.archive
    _page_title(pdf, "新员工三级安全教育卡")
    pdf.set_font("NotoSans", "", 10)
    _row(
        pdf,
        [
            ("姓名", archive.name),
            ("工号", archive.employee_number),
            ("部门", archive.department),
            ("岗位", archive.position),
        ],
        [45, 45, 46, 46],
    )
    _row(pdf, [("入职日期", _date_text(archive.hire_date)), ("个人", _personal_line(data))], [45, 137])
    for exhibit in data.levels:
        name = LEVEL_NAMES[exhibit.level]
        _section(pdf, f"{name}教育（{exhibit.status or '未启动'}）")
        pdf.set_font("NotoSans", "", 10)
        pdf.multi_cell(
            0,
            5,
            f"培训内容：{exhibit.content_summary or '（按清单预置）'}",
            border=1,
            new_x="LMARGIN",
            new_y="NEXT",
        )
        _row(
            pdf,
            [
                ("应修学时", exhibit.required_hours),
                ("实际学时", exhibit.actual_hours),
                ("考核结果", exhibit.exam_result or ""),
                ("填写日期", exhibit.completed_date),
            ],
            [38, 38, 60, 46],
        )
        _row(pdf, [("授课人（教育人）", exhibit.trainer), ("授课方式", "线下集中培训")], [91, 91])
        pdf.ln(1)
        pdf.set_font("NotoSans", "", 10)
        pdf.cell(91, 6, "受教育人签字：", border=1)
        pdf.cell(91, 6, "教育人签字：", border=1, new_x="LMARGIN", new_y="NEXT")
        y = pdf.get_y()
        _signature_into(pdf, exhibit.educatee, _MARGIN, y, 91, 22)
        _signature_into(pdf, exhibit.educator, _MARGIN + 91, y, 91, 22)
        pdf.set_y(y + 26)
    if data.archived_line:
        pdf.set_font("NotoSans", "", 9)
        pdf.cell(0, 6, data.archived_line, new_x="LMARGIN", new_y="NEXT")


def _attendance_page(pdf: _ArchivePDF, data: ExportInput, exhibit: LevelExhibit) -> None:
    name = LEVEL_NAMES[exhibit.level]
    archive = data.archive
    _page_title(pdf, f"{name}培训签到表")
    pdf.set_font("NotoSans", "", 10)
    _row(
        pdf,
        [
            ("部门", archive.department),
            ("培训对象", archive.name),
            ("日期", exhibit.completed_date or ""),
        ],
        [60, 60, 62],
    )
    pdf.multi_cell(
        0,
        5,
        f"培训课程（内容清单）：{exhibit.content_summary or '（按清单预置）'}",
        border=1,
        new_x="LMARGIN",
        new_y="NEXT",
    )
    _row(
        pdf,
        [
            ("培训方式", "线下集中培训"),
            ("考核方式", "问卷星在线考试" if exhibit.exam_result else "培训确认"),
            ("实际学时", exhibit.actual_hours or exhibit.required_hours),
        ],
        [60, 60, 62],
    )
    pdf.ln(4)
    pdf.set_font("NotoSans", "", 10)
    pdf.cell(91, 6, "培训师签名：", border=1)
    pdf.cell(91, 6, "员工签名：", border=1, new_x="LMARGIN", new_y="NEXT")
    y = pdf.get_y()
    _signature_into(pdf, exhibit.educator, _MARGIN, y, 91, 26)
    _signature_into(pdf, exhibit.educatee, _MARGIN + 91, y, 91, 26)
    pdf.set_y(y + 30)
    if exhibit.exam_result:
        pdf.ln(4)  # 签字格与考核情况行之间留出和其它行一样的间距（验收 P3-10）
        pdf.set_font("NotoSans", "", 10)
        pdf.cell(0, 7, f"考核情况：{exhibit.exam_result}", border=1, new_x="LMARGIN", new_y="NEXT")
    _online_detail_block(pdf, exhibit)


def _online_detail_block(pdf: _ArchivePDF, exhibit: LevelExhibit) -> None:
    """出勤页的「线上培训明细」块（L3-05）：只在有线上条目时出现。

    放不下另起一页紧接着出勤页；不挤签字格（签字格画完才画这块）。行多到
    跨页时逐行检查页脚区（A4 高 297，页脚占 279 起），换页后重复表头。
    """
    if not exhibit.online_entries:
        return

    def _header() -> None:
        # 列宽合计＝正文宽 182mm（L3 验收 P2-1：原 202mm 画出页边，打印被裁）
        pdf.set_font("NotoSans", "", 9)
        pdf.cell(20, 6, "日期", border=1)
        pdf.cell(56, 6, "课程", border=1)
        pdf.cell(56, 6, "小节", border=1)
        pdf.cell(12, 6, "类型", border=1)
        pdf.cell(20, 6, "时长(分钟)", border=1)
        pdf.cell(18, 6, "完成", border=1, new_x="LMARGIN", new_y="NEXT")

    if pdf.get_y() + 7 + 6 + 4 > 270:  # 至少放下小节标题＋表头一行才在本页开始
        pdf.add_page()
    pdf.ln(4)
    _section(pdf, "线上培训明细")
    _header()
    for entry in exhibit.online_entries:
        if pdf.get_y() > 270:  # 页脚区前换页（换页后重复表头）
            pdf.add_page()
            _header()
        pdf.cell(20, 6, entry.date, border=1)
        pdf.cell(56, 6, entry.course_title[:18], border=1)
        pdf.cell(56, 6, entry.lesson_title[:18], border=1)
        pdf.cell(12, 6, entry.type_label, border=1)
        pdf.cell(20, 6, str(entry.minutes), border=1)
        pdf.cell(18, 6, "已完成" if entry.completed else "未完成", border=1, new_x="LMARGIN", new_y="NEXT")
    if pdf.get_y() > 270:
        pdf.add_page()
        _header()
    total_minutes = int(exhibit.online_total_seconds / 60 + 0.5) if exhibit.online_total_seconds > 0 else 0
    pdf.set_font("NotoSans", "", 9)
    pdf.cell(0, 6, f"累计：{total_minutes} 分钟", border=1, new_x="LMARGIN", new_y="NEXT")


def _work_cert_page(pdf: _ArchivePDF, data: ExportInput) -> None:
    archive = data.archive
    info = data.personal_of_employee
    _page_title(pdf, "上岗证")
    pdf.set_font("NotoSans", "", 11)
    _row(pdf, [("姓名", archive.name), ("文化程度", (info.education if info else None) or "")], [91, 91])
    _row(pdf, [("工作部门", archive.department), ("岗位", archive.position)], [91, 91])
    trainers = "、".join(item.trainer for item in data.levels if item.trainer)
    period = _training_period(data.levels)
    pdf.multi_cell(0, 7, f"培训指导人员：{trainers}", border=1, new_x="LMARGIN", new_y="NEXT")
    pdf.multi_cell(0, 7, f"培训起止日期：{period}", border=1, new_x="LMARGIN", new_y="NEXT")
    results = "；".join(
        f"{LEVEL_NAMES[item.level]} {item.exam_result}" if item.exam_result else f"{LEVEL_NAMES[item.level]}已完成"
        for item in data.levels
    )
    pdf.multi_cell(0, 7, f"考核结果：{results}", border=1, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.set_font("NotoSans", "", 10)
    pdf.cell(91, 6, "部门经理签字：", border=1)
    pdf.cell(91, 6, "批准上岗日期：", border=1, new_x="LMARGIN", new_y="NEXT")
    y = pdf.get_y()
    _signature_into(pdf, data.work_cert, _MARGIN, y, 91, 26)
    pdf.set_font("NotoSans", "", 11)
    pdf.set_xy(_MARGIN + 91, y + 10)
    pdf.cell(91, 8, data.approved_work_date, align="C")
    pdf.set_y(y + 30)
    if data.archived_line:
        pdf.set_font("NotoSans", "", 9)
        pdf.cell(0, 6, data.archived_line, new_x="LMARGIN", new_y="NEXT")


def _record_card_page(pdf: _ArchivePDF, data: ExportInput) -> None:
    archive = data.archive
    _page_title(pdf, "三级培训档案册记录卡")
    pdf.set_font("NotoSans", "", 10)
    _row(pdf, [("姓名", archive.name), ("工号", archive.employee_number), ("部门", archive.department)], [60, 60, 62])
    pdf.ln(2)
    #: 记录卡表格：项目 / 日期 / 教育内容 / 授课人 / 课时 / 考核情况 / 登记人
    headers = ("项目", "日期", "教育内容", "授课人", "课时", "考核情况", "登记人")
    widths = (20, 22, 56, 24, 16, 28, 16)  # 合计 182＝版心宽度（210−2×14）
    pdf.set_font("NotoSans", "B", 10)
    pdf.set_fill_color(235, 235, 235)
    for header, width in zip(headers, widths, strict=True):
        pdf.cell(width, 7, header, border=1, fill=True, align="C")
    pdf.ln()
    pdf.set_font("NotoSans", "", 9)
    for exhibit in data.levels:
        content = exhibit.content_summary
        if len(content) > 60:
            content = content[:57] + "…"
        cells = (
            f"{LEVEL_NAMES[exhibit.level]}教育",
            exhibit.completed_date,
            content or "（按清单预置）",
            exhibit.trainer,
            exhibit.actual_hours.replace(" 学时", "") or "",
            exhibit.exam_result or ("已完成" if exhibit.status == "已完成" else ""),
            exhibit.trainer,
        )
        for cell, width in zip(cells, widths, strict=True):
            pdf.cell(width, 12, cell, border=1)
        pdf.ln()
    for _extra in range(3):
        for width in widths:
            pdf.cell(width, 12, "", border=1)
        pdf.ln()


def _training_period(levels: list[LevelExhibit]) -> str:
    """培训起止日期＝公司级首次课至班组级末次课（v8 §5.3）。"""
    starts = [item for item in levels if item.level is Level.COMPANY]
    ends = [item for item in levels if item.level is Level.TEAM]
    return f"{starts[0].completed_date or ''} ~ {ends[0].completed_date or ''}" if starts and ends else ""
