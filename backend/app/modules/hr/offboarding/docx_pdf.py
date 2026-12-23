"""docx → PDF（服务端 LibreOffice），离职证明用。

镜像里没有模板点名的中文字体（方正仿宋_GB2312 等是商业字体，不会装进镜像），除了随代码
打包的 Noto 之外一个中文字体都没有：不把 ``assets/fonts`` 交给 fontconfig，转出来的 PDF
中文会整段丢失。所以只给这一个转换进程挂一份 fontconfig——系统配置 + ``assets/fonts`` +
「模板里的字体 → 打包字体」的映射，不写进系统配置，别处的 HTML→PDF 不受影响。
qa COA 快速打印用的是同一套办法；那边是模块内部实现，不能跨模块引用，这里各写一份。
"""

import asyncio
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from app.core.exceptions import AppException

logger = logging.getLogger(__name__)

_CONVERT_TIMEOUT = 120

_SOFFICE_CANDIDATES = {
    "darwin": ("/Applications/LibreOffice.app/Contents/MacOS/soffice",),
    "linux": ("/usr/bin/soffice", "/usr/local/bin/soffice", "/opt/libreoffice/program/soffice"),
    "win32": (r"C:\Program Files\LibreOffice\program\soffice.exe",),
}

# 模板点名的字体服务器上没有 → 用打包字体兜底。只是兜底：哪天把真字体放进 assets/fonts，
# 真字体自动优先，不用改这里。仿宋、宋体一类归宋体，黑体一类归黑体。
_FONT_FALLBACKS = (
    ("方正仿宋_GB2312", "Noto Serif SC"),
    ("方正公文仿宋", "Noto Serif SC"),
    ("宋体", "Noto Serif SC"),
    ("仿宋", "Noto Serif SC"),
    ("FangSong", "Noto Serif SC"),
    ("楷体", "Noto Serif SC"),
    ("Times New Roman", "Noto Serif SC"),
    ("Cambria", "Noto Serif SC"),
    ("黑体", "Noto Sans SC"),
    ("SimHei", "Noto Sans SC"),
    ("微软雅黑", "Noto Sans SC"),
    ("Calibri", "Noto Sans SC"),
)
# 仓库 assets 根候选：parents[4] 即 backend 根，再兜底 cwd 与上级（与 hr template_utils 同口径）
_ASSET_ROOTS = (
    Path(__file__).resolve().parents[4] / "assets",
    Path("assets"),
    Path("../assets"),
)

# 同一时间只跑一个 LibreOffice：内存可控（峰值约 200MB）
_convert_lock = asyncio.Semaphore(1)


def bundled_fonts_dir() -> Path | None:
    """随代码打包的字体目录 ``assets/fonts``；找不到返回 None。"""
    for root in _ASSET_ROOTS:
        if (root / "fonts").is_dir():
            return root / "fonts"
    return None


def fontconfig_for_pdf() -> str:
    """只给转 PDF 的 LibreOffice 进程用的 fontconfig（环境变量 ``FONTCONFIG_FILE``）。"""
    lines = [
        '<?xml version="1.0"?>',
        '<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">',
        "<fontconfig>",
        '  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>',
    ]
    fonts_dir = bundled_fonts_dir()
    if fonts_dir is not None:
        lines.append(f"  <dir>{fonts_dir}</dir>")
    for missing, fallback in _FONT_FALLBACKS:
        lines.append(
            f'  <alias binding="same"><family>{missing}</family>'
            f"<prefer><family>{fallback}</family></prefer></alias>"
        )
    lines.append("</fontconfig>")
    return "\n".join(lines) + "\n"


def find_soffice() -> str | None:
    """LibreOffice 可执行文件；没装返回 None。"""
    for candidate in _SOFFICE_CANDIDATES.get(sys.platform, ()):
        if Path(candidate).is_file():
            return candidate
    return shutil.which("soffice") or shutil.which("libreoffice")


def _convert(docx: bytes, soffice: str) -> bytes:
    """阻塞转换。一次一个 soffice 进程、一个临时目录（配置目录 + 输入输出 + 字体配置），
    用完即删：多个进程共用配置目录会互相锁住。"""
    with tempfile.TemporaryDirectory(prefix="hr-docx-pdf-") as work:
        root = Path(work)
        (root / "profile").mkdir()
        (root / "out").mkdir()
        source = root / "document.docx"
        source.write_bytes(docx)
        fonts_conf = root / "fonts.conf"
        fonts_conf.write_text(fontconfig_for_pdf(), encoding="utf-8")
        proc = subprocess.run(  # noqa: S603 — 固定可执行文件与参数，无外部输入
            [
                soffice,
                "--headless",
                "--norestore",
                "--nolockcheck",
                f"-env:UserInstallation={(root / 'profile').as_uri()}",
                "--convert-to",
                "pdf:writer_pdf_Export",
                "--outdir",
                str(root / "out"),
                str(source),
            ],
            capture_output=True,
            timeout=_CONVERT_TIMEOUT,
            env={**os.environ, "FONTCONFIG_FILE": str(fonts_conf)},
        )
        produced = root / "out" / "document.pdf"
        pdf = produced.read_bytes() if produced.is_file() else b""
    if not pdf.startswith(b"%PDF-"):
        # javaldx 一类警告即使成功也会写到 stderr，所以只在失败时才看它
        logger.warning(
            "docx 转 PDF 失败：exit=%s stderr=%s",
            proc.returncode,
            proc.stderr.decode("utf-8", "replace")[-300:],
        )
        raise AppException(status_code=503, message="证明 PDF 转换失败，请稍后重试或联系管理员")
    return pdf


async def docx_to_pdf(docx: bytes) -> bytes:
    """docx 字节 → PDF 字节；转不出来抛 503（给 HR 看的话，技术原因只进日志）。"""
    soffice = find_soffice()
    if soffice is None:
        raise AppException(
            status_code=503,
            message="服务器没有安装 LibreOffice，不能生成证明 PDF，请联系管理员",
        )
    async with _convert_lock:
        try:
            return await asyncio.to_thread(_convert, docx, soffice)
        except subprocess.TimeoutExpired as exc:
            raise AppException(status_code=503, message="证明 PDF 转换超时，请稍后重试") from exc
