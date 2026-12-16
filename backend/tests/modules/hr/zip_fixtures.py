"""测试夹具：造「中文文件名没打 UTF-8 标记」的 ZIP。

访达「压缩」（文件名存 UTF-8 字节）和 Windows 简体中文资源管理器（存 GBK 字节）
打的包都是这样。zipfile 的公开 API 写不了——成员名一含非 ASCII 字符它就自动打标记，
所以先用等长的 ASCII 占位名正常写入，再把两处文件名原地换成目标字节。
"""

import io
import struct
import zipfile

_UTF8_FLAG = 0x800


def make_zip_unflagged(files: dict[bytes, bytes]) -> bytes:
    """按给定原始字节写成员名、不打 UTF-8 标记。files：{成员名原始字节: 文件内容}。

    文件名做等长替换，不影响各结构的偏移量与校验；本地文件头和中央目录各有一份文件名，都要换。
    """
    raw_by_placeholder = {
        f"{'x' * (len(raw) - 6)}{i:06d}".encode("ascii"): raw
        for i, raw in enumerate(files)
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for placeholder, raw in raw_by_placeholder.items():
            zf.writestr(placeholder.decode("ascii"), files[raw])
    data = bytearray(buf.getvalue())

    eocd = data.rfind(b"PK\x05\x06")
    cd_size, cd_offset = struct.unpack_from("<II", data, eocd + 12)
    pos = cd_offset
    while pos < cd_offset + cd_size:
        assert data[pos:pos + 4] == b"PK\x01\x02", "中央目录损坏"
        flags = struct.unpack_from("<H", data, pos + 8)[0]
        struct.pack_into("<H", data, pos + 8, flags & ~_UTF8_FLAG)
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", data, pos + 28)
        local_offset = struct.unpack_from("<I", data, pos + 42)[0]
        _replace_name(data, pos + 46, name_len, raw_by_placeholder)
        _patch_local_header(data, local_offset, raw_by_placeholder)
        pos += 46 + name_len + extra_len + comment_len
    return bytes(data)


def _patch_local_header(
    data: bytearray, offset: int, raw_by_placeholder: dict[bytes, bytes],
) -> None:
    assert data[offset:offset + 4] == b"PK\x03\x04", "本地文件头损坏"
    flags = struct.unpack_from("<H", data, offset + 6)[0]
    struct.pack_into("<H", data, offset + 6, flags & ~_UTF8_FLAG)
    name_len = struct.unpack_from("<H", data, offset + 26)[0]
    _replace_name(data, offset + 30, name_len, raw_by_placeholder)


def _replace_name(
    data: bytearray, at: int, name_len: int, raw_by_placeholder: dict[bytes, bytes],
) -> None:
    data[at:at + name_len] = raw_by_placeholder[bytes(data[at:at + name_len])]
