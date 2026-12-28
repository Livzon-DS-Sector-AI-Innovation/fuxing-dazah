"""年度培训计划 Word 模板（.doc / .docx）直传解析。

人事实际在用的两类 Word 表单（QA 模板）：
- TEM.01.1101.004「年度培训计划（_______年）」：部门级。抬头（标题 + 文件号 / 制定部门 /
  版本号 / 制定日期）+ 一张 8 列明细表：培训时间 / 培训内容 / 授课单位及授课人 / 培训对象 /
  课时 / 培训方式 / 实施日期 / 备注（变更情况及其他）。
- TEM.01.1107.003「年厂级培训计划/实施表」：厂级。类别 / 课程名称 / 授课单位及培训师 /
  培训对象 / 情况确认（每门课「计划 / 实施」成对两行）+ 月份 1~12 的矩阵格子 + 实施确认列。

两种模板都摊平成 Excel 上传管线（EmployeeService.upload_annual_plan）认得的
「标题行 + 部门行 + 表头行 + 数据行」矩阵，管线的表头识别、年度/部门标题兜底、越权预检、
厂级归类、去重、行级 SAVEPOINT 全部原样复用：
- 标题行写「{年度} 年培训计划」、部门行写「部门：{制定部门}」——管线的年度/部门标题正则
  原样生效；厂级实施表整份是厂级计划，部门行写「部门：厂级」。
- 表头行用 _PLAN_COLUMN_MAP 里已有的列名，数据行按表头位置对齐。
- 厂级矩阵先摊平：一门课 × 一个勾了「计划」的月份 = 一行；没勾月份的课出一行不带月份；
  「实施」行只反映执行情况，年度计划导入不取，表内落款行（审核人/日期）同样不取。

表格读法用 python-docx 的 row.cells（按格子网格对齐：横向合并的格在跨到的每个网格位上
重复出现、纵向合并的续格带出起始格文字）。注意 Word 表格各行的合并结构可以不同——厂级表
表头「类别」跨两格而数据行一格——列位不能写死，从表头行 / 月份序号行动态解析。

.doc 先经 LibreOffice 转成 .docx 再解析：表格的行列与合并信息只在 OOXML 里是显式的，
.doc 二进制正文流里空单元格与行界不可分（连续空格也会产生 0x07 0x07），纯文本流重建不出
可靠的行结构。服务器镜像已带 libreoffice-writer-nogui（离职证明 PDF 同一依赖）；本地
开发机走 PATH 里的 zcode-soffice。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any

_CONVERT_TIMEOUT = 120
# 同一时间只跑一个 LibreOffice：多个进程共用配置目录会互相锁住（同 offboarding 的口径）
_CONVERT_LOCK = threading.Lock()
# LibreOffice 用户配置模板（可选）：服务器发行版 soffice 能自建全新配置目录，用不上；
# 本地开发机的定制版 LibreOffice（zcode-soffice）自建不了（"User installation could not
# be completed"），测试时把它指到现成模板目录再跑 .doc 用例。生产代码不设置，恒为 None。
_PROFILE_SEED: Path | None = None

_SOFFICE_CANDIDATES: dict[str, tuple[str, ...]] = {
    "darwin": (
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        "/usr/local/bin/soffice",
    ),
    "linux": (
        "/usr/bin/soffice",
        "/usr/local/bin/soffice",
        "/opt/libreoffice/program/soffice",
    ),
    "win32": (r"C:\Program Files\LibreOffice\program\soffice.exe",),
}

# 部门模板 8 列 → _PLAN_COLUMN_MAP 里已有的列名（培训时间→month、实施日期→confirm_date…）
_DEPT_HEADERS: tuple[tuple[str, str], ...] = (
    ("培训时间", "培训时间"),
    ("培训内容", "培训内容"),
    ("授课单位", "授课单位及授课人"),
    ("培训对象", "培训对象"),
    ("课时", "课时"),
    ("培训方式", "培训方式"),
    ("实施日期", "实施日期"),
    ("备注", "备注"),
)


@dataclass(frozen=True)
class ParsedWordPlan:
    """解析后的年度计划 Word 文档：模板类型 + 摊平后的行矩阵 + 抬头元数据。

    kind: "department"（部门计划）| "factory"（厂级计划/实施表，整份归厂级）
    rows: 标题行 + 部门行 + 表头行 + 数据行（与 Excel 上传同构，直接喂 upload_annual_plan）
    plan_dept: 部门模板抬头「制定部门」；厂级模板固定「厂级」
    plan_year: 从标题段/文件名解析出的年度（都取不到时按当前年兜底）
    """

    kind: str
    rows: list[list[Any]]
    plan_dept: str | None
    plan_year: int | None


def parse_annual_plan_word(content: bytes, filename: str) -> ParsedWordPlan:
    """年度培训计划 Word 文档（.doc / .docx）→ 上传管线可吃的行矩阵。

    认不出是这两类模板时抛 ValueError（路由转 400，把支持的表单说清楚）。
    .doc 走 LibreOffice 转换（同步阻塞，调用方放线程池里跑）。
    """
    from app.modules.hr.legacy_word import is_legacy_word

    if is_legacy_word(content):
        try:
            content = _doc_to_docx(content)
        except Exception as exc:
            # review 13：损坏的 .doc 转换失败应回 400，而不是 500
            raise ValueError(
                "Word 文档转换失败（文件可能已损坏），请用 Word 另存为 .docx 后上传"
            ) from exc
    if not _is_docx(content):
        raise ValueError(
            "仅支持年度培训计划的 Word 文档（.doc / .docx）："
            "TEM.01.1101.004「年度培训计划（年）」或 TEM.01.1107.003「年厂级培训计划/实施表」"
        )
    paragraphs, tables = _read_document(content)
    if _is_department_template(tables):
        return _parse_department(tables, paragraphs, filename)
    if _is_factory_template(tables):
        return _parse_factory(tables, paragraphs, filename)
    raise ValueError(
        "未识别出年度培训计划的表格：支持「年度培训计划（年）」（TEM.01.1101.004）与"
        "「年厂级培训计划/实施表」（TEM.01.1107.003）两类 Word 表单，请使用模板填写后上传"
    )


# ═══════════════════════════════════════════════════════════════
# 文档读取
# ═══════════════════════════════════════════════════════════════


def _doc_to_docx(content: bytes) -> bytes:
    """旧版 .doc → .docx（LibreOffice 无头转换，单进程 + 独立临时配置目录，用完即删）。

    转不出来（没装 / 超时 / 文件坏）都抛 ValueError，让上传的人收到可操作的提示：
    用 Word/WPS 另存为 .docx 再传即可，不卡在「服务器内部错误」。
    """
    soffice = _find_soffice()
    if soffice is None:
        raise ValueError(
            "服务器没有安装 LibreOffice，无法读取 .doc 文件，请用 Word/WPS 另存为 .docx 后重新上传"
        )
    with _CONVERT_LOCK, tempfile.TemporaryDirectory(prefix="hr-plan-doc-") as work:
        root = Path(work)
        profile = root / "profile"
        (root / "out").mkdir()
        if _PROFILE_SEED is not None and Path(_PROFILE_SEED).is_dir():
            shutil.copytree(_PROFILE_SEED, profile)
        else:
            profile.mkdir()
        source = root / "plan.doc"
        source.write_bytes(content)
        try:
            proc = subprocess.run(  # noqa: S603 — 固定可执行文件与参数，无外部输入
                [
                    soffice,
                    "--headless",
                    "--norestore",
                    "--nolockcheck",
                    f"-env:UserInstallation={profile.as_uri()}",
                    "--convert-to",
                    "docx",
                    "--outdir",
                    str(root / "out"),
                    str(source),
                ],
                capture_output=True,
                timeout=_CONVERT_TIMEOUT,
            )
        except subprocess.TimeoutExpired as e:
            raise ValueError(
                "文档转换超时，请用 Word/WPS 另存为 .docx 后重新上传"
            ) from e
        produced = root / "out" / "plan.docx"
        if proc.returncode != 0 or not produced.is_file():
            raise ValueError(".doc 文档读取失败，请用 Word/WPS 另存为 .docx 后重新上传")
        return produced.read_bytes()


def _find_soffice() -> str | None:
    """LibreOffice 可执行文件；没装返回 None（服务器镜像 / 本机应用 / PATH 三处找）。"""
    for candidate in _SOFFICE_CANDIDATES.get(sys.platform, ()):
        if Path(candidate).is_file():
            return candidate
    # 本地开发机的 soffice 入口（ZCode 捆绑的 LibreOffice 走 zcode-soffice 这个 shim）
    return (
        shutil.which("soffice")
        or shutil.which("libreoffice")
        or shutil.which("zcode-soffice")
    )


def _is_docx(content: bytes) -> bool:
    """字节流是不是 .docx（zip 容器 + 主文档 XML）。"""
    if not content.startswith(b"PK\x03\x04"):
        return False
    try:
        with zipfile.ZipFile(BytesIO(content)) as zf:
            return "word/document.xml" in zf.namelist()
    except zipfile.BadZipFile:
        return False


def _read_document(content: bytes) -> tuple[list[str], list[list[list[str]]]]:
    """docx → (正文段落列表, 表格列表：表 → 行 → 格子文本)。

    python-docx 的 row.cells 按格子网格对齐：横向合并（gridSpan）的格在跨到的每个网格位上
    重复出现、纵向合并（vMerge）的续格带出起始格文字——厂级表里成对行的类别/课程名称靠它带
    下来。空格是空串（None 由 _cell_value 归一，与 Excel 上传的行矩阵口径一致）。
    """
    from docx import Document

    try:
        doc = Document(BytesIO(content))
    except Exception as exc:
        # review 13：损坏的 .docx（zip 坏 / XML 坏 / 缺部件）解析抛 KeyError / XMLSyntaxError 等，
        # 包成 ValueError 让路由回 400，不落 500
        raise ValueError(
            "Word 文档无法解析（文件可能已损坏），请重新导出后上传"
        ) from exc
    paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    tables = [
        [[cell.text.strip() for cell in row.cells] for row in table.rows]
        for table in doc.tables
    ]
    return paragraphs, tables


def _row_key(row: list[str]) -> str:
    """一行所有格子拼起来、去掉空白，做模板表头的签名匹配（「月 份」这类带空格的表头也认得）。"""
    return re.sub(r"\s+", "", "".join(row))


def _cell_value(text: str) -> str | None:
    """格子文本 → 入库值（空串归 None，与 Excel 行矩阵一致）。"""
    return text if text.strip() else None


# ═══════════════════════════════════════════════════════════════
# 模板识别与抬头解析
# ═══════════════════════════════════════════════════════════════


def _is_department_template(tables: list[list[list[str]]]) -> bool:
    """是不是部门计划模板：某一行表头同时认出「培训时间」和「培训内容」。"""
    return any(
        "培训时间" in _row_key(row) and "培训内容" in _row_key(row)
        for rows in tables
        for row in rows
    )


def _is_factory_template(tables: list[list[list[str]]]) -> bool:
    """是不是厂级计划/实施表模板：某一行表头同时认出「类别」和「月份」。"""
    return any(
        "类别" in _row_key(row) and "月份" in _row_key(row)
        for rows in tables
        for row in rows
    )


def _plan_year(paragraphs: list[str], filename: str) -> int:
    """年度：先标题段（「年度培训计划（2027年）」——制定日期常是上一年 12 月，不作数），
    再文件名（…-2026.12.31.doc），都取不到按当前年兜底（与 Excel 管线一致）。"""
    for para in paragraphs:
        if "培训计划" in para:
            m = re.search(r"(\d{4})\s*年", para)
            if m:
                return int(m.group(1))
    # 文件名里的「像年份」数字（20xx/19xx）：TEM.01.1101.004 这类文件编号不会被误认
    m = re.search(r"((?:19|20)\d{2})", filename)
    if m:
        return int(m.group(1))
    return date.today().year


def _header_department(paragraphs: list[str]) -> str:
    """抬头「制定部门：××」——部门计划归属的唯一来源（模板明细表没有部门列）。

    以「版本号 / 制定日期」或行尾收口的非贪婪捕获（部门名里带空格也能整段拿到）；
    空模板的常见形态「制定部门：     版本号：…」会捕获到收口标签，按没填处理报错，
    不能把「版本号」误当部门名收进来。
    """
    for para in paragraphs:
        m = re.search(r"制定部门[：:]\s*(.+?)(?=\s*版本号|\s*制定日期|\s*$)", para)
        if m:
            value = m.group(1).strip().rstrip("：:")
            if value and value not in ("版本号", "制定日期"):
                return value
    raise ValueError(
        "文档抬头未找到「制定部门：××」——请在模板抬头填写制定部门后重新上传，"
        "或改用 Excel 上传（表头含「部门」列）"
    )


def _title_rows(year: int, dept: str) -> list[list[Any]]:
    """合成标题行 + 部门行：管线的年度/部门标题正则直接吃这两行。"""
    return [[f"{year} 年培训计划"], [f"部门：{dept}"]]


# ═══════════════════════════════════════════════════════════════
# 部门计划模板（TEM.01.1101.004）
# ═══════════════════════════════════════════════════════════════


def _parse_department(
    tables: list[list[list[str]]],
    paragraphs: list[str],
    filename: str,
) -> ParsedWordPlan:
    """部门计划模板：抬头取制定部门/年度，明细表按表头位置摊平成数据行。"""
    dept = _header_department(paragraphs)
    year = _plan_year(paragraphs, filename)
    header, data_rows = _dept_table(tables)
    return ParsedWordPlan(
        kind="department",
        rows=[*_title_rows(year, dept), header, *data_rows],
        plan_dept=dept,
        plan_year=year,
    )


def _dept_table(tables: list[list[list[str]]]) -> tuple[list[Any], list[list[Any]]]:
    """找到部门模板的表头行与数据行：表头行按列名关键词认列（≥4 列命中才算），
    数据行取同一张表里表头之后的行，按表头位置对齐（多出的格子丢弃）。"""
    for rows in tables:
        for r_idx, row in enumerate(rows):
            header: list[Any] = []
            for cell in row:
                text = re.sub(r"\s+", "", cell)
                header.append(
                    next(
                        (canon for key, canon in _DEPT_HEADERS if key in text),
                        "",
                    )
                )
            if sum(1 for h in header if h) < 4:
                continue
            data: list[list[Any]] = []
            for src in rows[r_idx + 1 :]:
                values = [_cell_value(c) for c in src[: len(header)]]
                values += [None] * (len(header) - len(values))
                if all(v is None for v in values):
                    continue
                data.append(values)
            return header, data
    raise ValueError(
        "部门计划模板里没找到明细表（培训时间 / 培训内容 … 表头），请使用模板填写后上传"
    )


# ═══════════════════════════════════════════════════════════════
# 厂级计划/实施表模板（TEM.01.1107.003）
# ═══════════════════════════════════════════════════════════════


def _parse_factory(
    tables: list[list[list[str]]],
    paragraphs: list[str],
    filename: str,
) -> ParsedWordPlan:
    """厂级计划/实施表模板：整份归厂级，矩阵摊平成「一门课 × 一个计划月份 = 一行」。"""
    year = _plan_year(paragraphs, filename)
    header = [
        "培训时间",
        "培训内容",
        "授课单位及授课人",
        "培训对象",
        "课时",
        "培训方式",
        "实施日期",
        "备注",
    ]
    data_rows = _factory_rows(tables)
    return ParsedWordPlan(
        kind="factory",
        rows=[*_title_rows(year, "厂级"), header, *data_rows],
        plan_dept="厂级",
        plan_year=year,
    )


def _factory_rows(tables: list[list[list[str]]]) -> list[list[Any]]:
    """厂级矩阵 → 行矩阵。

    列位动态解析（各行合并结构可以不同，写死下标会错位）：
    - 「情况确认」列：表头行里认出「情况确认」的格子下标——表头与全部数据行在这一点对齐；
    - 月份格：表头后几行里找 ≥6 个纯数字格（月份序号行），格子下标 → 月份序号；
    - 情况确认以左（类别 / 课程名称 / 授课单位 / 培训对象）：横向合并的格会在网格位上
      重复出现，先按连续去重折叠再按序取值——「类别」跨两格的行与不跨的行都能读对。
    课程行按「情况确认」列分派：「计划」行的月份格各出一行（没勾出一行不带月份）；「实施」
    行只反映执行情况，不导入；其它有字的行（如「新员工培训 / 根据新进人员入职时间统筹安排」）
    出一行、说明文字进备注；表内落款行（审核人/日期）不取。类别与课程名称都非空且不同时
    拼「类别-课程名称」当培训内容。
    """
    for rows in tables:
        header_idx = next(
            (
                i
                for i, row in enumerate(rows)
                if "类别" in _row_key(row) and "月份" in _row_key(row)
            ),
            None,
        )
        if header_idx is None:
            continue
        header_row = rows[header_idx]
        confirm_pos = next(
            (
                i
                for i, cell in enumerate(header_row)
                if "情况确认" in re.sub(r"\s+", "", cell)
            ),
            None,
        )
        # 月份序号行：表头后几行里找 ≥6 个纯数字格
        month_cols: dict[int, int] = {}
        month_row_idx = header_idx
        for r_idx, probe in enumerate(
            rows[header_idx + 1 : header_idx + 4], start=header_idx + 1
        ):
            cols = {
                idx: int(cell)
                for idx, cell in enumerate(probe)
                if cell.isdigit() and 1 <= int(cell) <= 12
            }
            if len(cols) >= 6:
                month_cols = cols
                month_row_idx = r_idx
                break
        if confirm_pos is None or not month_cols:
            raise ValueError(
                "厂级实施表里没找到明细表结构（情况确认 / 月份序号行），请使用模板填写后上传"
            )

        data: list[list[Any]] = []
        for row in rows[month_row_idx + 1 :]:
            if not any(row):
                continue
            confirm = row[confirm_pos] if confirm_pos < len(row) else ""
            # 情况确认以左取 类别 / 课程名称 / 授课单位 / 培训对象。两种格子形态（各行合并
            # 结构可以不同）：「类别」跨两格的行（LibreOffice 把横向合并的格在网格位上重复，
            # row[0]==row[1]）里课程名称落在第 2 位；不跨的行落在第 1 位。
            if row[0] and confirm_pos >= 2 and row[1] == row[0]:
                category, course = row[0], (row[2] if confirm_pos > 2 else "")
                unit = row[3] if confirm_pos > 3 else ""
                audience = row[4] if confirm_pos > 4 else ""
            else:
                category = row[0] if row else ""
                course = row[1] if confirm_pos > 1 else ""
                unit = row[2] if confirm_pos > 2 else ""
                audience = row[3] if confirm_pos > 3 else ""
            if not (category or course):
                continue  # 纵向合并的续行、表内落款行
            if "审核" in confirm:
                continue  # 表内落款行
            if category and course and category != course:
                content = f"{category}-{course}"
            else:
                content = category or course
            if "计划" in confirm:
                months: list[Any] = [
                    f"{month}月"
                    for col, month in sorted(month_cols.items())
                    if col < len(row) and row[col]
                ]
                for month in months or [None]:
                    data.append(
                        [
                            month,
                            content,
                            unit or None,
                            audience or None,
                            None,
                            None,
                            None,
                            None,
                        ]
                    )
            elif "实施" in confirm:
                continue  # 执行情况行不导入
            else:
                # 特殊说明行：整行合并格的说明文字（新员工培训「根据新进人员入职时间统筹安排」）
                data.append(
                    [
                        None,
                        content,
                        unit or None,
                        audience or None,
                        None,
                        None,
                        None,
                        confirm or None,
                    ]
                )
        return data
    raise ValueError(
        "厂级实施表里没找到明细表（类别 / 月份 … 表头），请使用模板填写后上传"
    )
