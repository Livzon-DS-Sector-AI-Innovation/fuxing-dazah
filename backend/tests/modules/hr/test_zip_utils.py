"""ZIP 成员名还原（zip_utils.member_name）：证件批量导入与合同扫描件批量挂接共用。

主流工具打中文名时都不打 UTF-8 标记：访达「压缩」/Linux zip 存 UTF-8 字节，Windows
简体中文资源管理器存 GBK 字节。zipfile 对没标记的名字一律按 cp437 读成乱码，须按真实编码还原。
夹具收的是文件名的原始字节：str.encode() 默认 UTF-8，`.encode("gbk")` 即 Windows 资源管理器存的字节。
"""

import io
import zipfile

from app.modules.hr.zip_utils import member_name
from tests.modules.hr.zip_fixtures import make_zip_unflagged


def _names(zip_bytes: bytes) -> list[str]:
    """按导入流程的方式读一遍 ZIP，返回还原后的成员名。"""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        return [member_name(info) for info in zf.infolist()]


def test_mac_archive_names_are_utf8_without_flag() -> None:
    """访达「压缩」打的包：文件名是不带标记的 UTF-8 字节，须还原成中文。
    「王伟芳」的 UTF-8 字节碰巧能按 GBK 解开（解出来是另一种乱码），所以不能先按 GBK 试。"""
    zip_bytes = make_zip_unflagged({
        "张伟身份证毕业证书.pdf".encode(): b"%PDF-1.4",
        "王伟芳身份证毕业证书.pdf".encode(): b"%PDF-1.4",
        "__MACOSX/._张伟身份证毕业证书.pdf".encode(): b"\x00\x05\x16\x07",
    })
    assert _names(zip_bytes) == [
        "张伟身份证毕业证书.pdf",
        "王伟芳身份证毕业证书.pdf",
        "__MACOSX/._张伟身份证毕业证书.pdf",
    ]


def test_windows_archive_names_are_gbk_without_flag() -> None:
    """Windows 简体中文资源管理器打的包：文件名是不带标记的 GBK 字节（不是合法 UTF-8），须还原成中文。"""
    zip_bytes = make_zip_unflagged({"张三_身份证.png".encode("gbk"): b"\x89PNG\r\n\x1a\n"})
    assert _names(zip_bytes) == ["张三_身份证.png"]


def test_flagged_utf8_names_are_not_redecoded() -> None:
    """打了 UTF-8 标记的包（7-Zip、Python zipfile 等按规范输出的工具）zipfile 已解对，不能二次转码。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("李四-健康证.pdf", b"%PDF-1.4")
        zf.writestr("plain.txt", b"x")
    assert _names(buf.getvalue()) == ["李四-健康证.pdf", "plain.txt"]


def test_unknown_encoding_keeps_name_instead_of_failing() -> None:
    """既不是 UTF-8 也不是 GBK 的文件名（繁中 Big5、日文等）：不抛错让整包失败，原样返回交人工处理。"""
    zip_bytes = make_zip_unflagged({b"\xff\x81_abc.png": b"\x89PNG\r\n\x1a\n"})
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        info = zf.infolist()[0]
        assert info.flag_bits & 0x800 == 0
        assert member_name(info) == info.filename
