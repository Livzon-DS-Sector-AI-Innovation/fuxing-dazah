"""旧版 Word（.doc，OLE 复合文档）正文表格读取。

入平台的数据文件统一用新格式（.docx / .xlsx）。这里只为 SOP 目录的 GMP 文件目录留一条
直读通道：QA 下发的目录清一色是 .doc，另存转档既费事也会走样（中英文间的换行、合并单元格）。
只读正文里的表格文本，不渲染、不改文件，服务器不需要装 Office / LibreOffice。

依据 [MS-DOC]：
- FIB（WordDocument 流开头）给出正文长度，以及 CLX（piece table）在 Table 流里的位置；
- piece table 把正文切成若干段，每段注明是 8 位压缩存储（cp1252）还是 UTF-16；
- 表格里每个单元格以 0x07 收尾，行尾再多一个 0x07，所以「0x07 0x07」是行界；
- 0x13…0x14 之间是域代码（如「= 2 \\* ROMAN \\* MERGEFORMAT」），0x14…0x15 是域结果。

用 QA 实际下发的 288 份目录逐行核对过（WPS 保存的、带域代码的、中英文同段的都在内）。
"""

from __future__ import annotations

import struct

import olefile

# olefile 运行时接受 str / list[str] 形式的流路径，类型桩只标了 bytes，调用处按 list-item 忽略

_WORD_MAGIC = 0xA5EC
_FLAG_ENCRYPTED = 0x0100
_FLAG_TABLE_1 = 0x0200


def is_legacy_word(content: bytes) -> bool:
    """字节流是不是旧版 Word 文档（OLE 容器 + WordDocument 流）。"""
    if not content.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return False
    try:
        ole = olefile.OleFileIO(content)
    except Exception:
        return False
    try:
        return bool(ole.exists(["WordDocument"]))  # type: ignore[list-item]
    finally:
        ole.close()


def _read_text(wd: bytes, table: bytes) -> str:
    """WordDocument 流 + Table 流 → 正文全文（已去掉域代码）。"""
    if len(wd) < 0x20 or struct.unpack_from("<H", wd, 0)[0] != _WORD_MAGIC:
        raise ValueError("不是有效的 Word 文档")
    flags = struct.unpack_from("<H", wd, 0x000A)[0]
    if flags & _FLAG_ENCRYPTED:
        raise ValueError("文档已加密，请解密后另存为 .docx 再上传")

    # FibBase(32) → csw → fibRgW → cslw → fibLgLw → cbRgFcLcb → FibRgFcLcb97。
    # 长度都从头部读，不写死偏移：不同 nFib 的 fibRgW / fibLgLw 长度不一样。
    pos = 32
    csw = struct.unpack_from("<H", wd, pos)[0]
    pos += 2 + csw * 2
    cslw = struct.unpack_from("<H", wd, pos)[0]
    lw_pos = pos + 2
    pos += 2 + cslw * 4
    pos += 2  # cbRgFcLcb
    # fibLw97 第 3 项是 ccpText（正文字符数）；FibRgFcLcb97 第 33 对是 fcClx / lcbClx
    ccp_text = struct.unpack_from("<i", wd, lw_pos + 3 * 4)[0]
    fc_clx, lcb_clx = struct.unpack_from("<II", wd, pos + 33 * 8)
    # 最少一段 piece：4×2 个字符位置 + 1 个 8 字节的 piece 描述
    if ccp_text <= 0 or lcb_clx < 16:
        raise ValueError("Word 文档结构异常（正文为空或 piece table 损坏）")

    clx = table[fc_clx : fc_clx + lcb_clx]
    if len(clx) != lcb_clx:
        raise ValueError("Word 文档结构异常（Table 流被截断）")
    cursor = 0
    # CLX 开头可以有若干 Prc（修订样式之类的属性，1 字节类型 + 2 字节长度 + 数据），跳过
    while cursor < len(clx) and clx[cursor] == 0x01:
        cursor += 3 + struct.unpack_from("<H", clx, cursor + 1)[0]
    if cursor >= len(clx) or clx[cursor] != 0x02:
        raise ValueError("Word 文档结构异常（找不到 piece table）")
    lcb = struct.unpack_from("<I", clx, cursor + 1)[0]
    plc = clx[cursor + 5 : cursor + 5 + lcb]
    # PlcPcd = (n+1) 个字符位置 + n 个 8 字节 piece 描述；WPS 写出的长度偶尔多出几个填充字节，
    # 所以按「装得下几段」算，不要求长度恰好是 12n+4
    pieces = (lcb - 4) // 12
    if pieces <= 0 or len(plc) < 12 * pieces + 4:
        raise ValueError("Word 文档结构异常（piece table 长度不符）")

    parts: list[str] = []
    cp_base = 4 * (pieces + 1)
    for i in range(pieces):
        cp_start, cp_end = struct.unpack_from("<II", plc, 4 * i)
        fc_raw = struct.unpack_from("<I", plc, cp_base + 8 * i + 2)[0]
        length = cp_end - cp_start
        if fc_raw & 0x40000000:  # fCompressed：8 位字符，偏移按字折半
            start = (fc_raw & 0x3FFFFFFF) // 2
            chunk = wd[start : start + length].decode("cp1252", errors="replace")
        else:
            start = fc_raw & 0x3FFFFFFF
            chunk = wd[start : start + 2 * length].decode("utf-16-le", errors="replace")
        parts.append(chunk)
    text = "".join(parts)[:ccp_text]
    return _drop_field_codes(text)


def _drop_field_codes(text: str) -> str:
    """去掉域代码：0x13~0x14 是指令（丢弃），0x14~0x15 是域结果（保留）。域可以嵌套。"""
    kept: list[str] = []
    stack: list[bool] = []  # 每层域是否已走到结果段
    for ch in text:
        if ch == "\x13":
            stack.append(False)
        elif ch == "\x14":
            if stack:
                stack[-1] = True
        elif ch == "\x15":
            if stack:
                stack.pop()
        elif all(stack):
            kept.append(ch)
    return "".join(kept)


def read_legacy_word_rows(content: bytes) -> list[list[list[str]]]:
    """旧版 Word 正文里的表格 → 行 → 单元格 → 段落。

    一行是正文里「0x07 0x07」之间的一段，一个单元格是「0x07」之间的一段；单元格内的软回车
    和段落标记都算段落分隔。空行（只有段落标记、没有单元格的行间段落）不返回。
    """
    if not is_legacy_word(content):
        raise ValueError("不是有效的 Word 文档")
    ole = olefile.OleFileIO(content)
    try:
        wd = ole.openstream(["WordDocument"]).read()  # type: ignore[list-item]
        table_name = (
            "1Table"
            if (
                len(wd) > 0x000C
                and struct.unpack_from("<H", wd, 0x000A)[0] & _FLAG_TABLE_1
            )
            else "0Table"
        )
        if not ole.exists([table_name]):  # type: ignore[list-item]
            raise ValueError("Word 文档结构异常（缺少 Table 流）")
        table = ole.openstream([table_name]).read()  # type: ignore[list-item]
    finally:
        ole.close()
    text = _read_text(wd, table)

    rows: list[list[list[str]]] = []
    for raw_row in text.split("\x07\x07"):
        # 嵌套表会让行尾多出 0x07；本页面的目录没有嵌套表，多出来的先剥掉再按单元格切
        raw_row = raw_row.lstrip("\x07")
        cells = [_cell_paragraphs(raw_cell) for raw_cell in raw_row.split("\x07")]
        # 表格之间的空段落（没有单元格）和整行空白都不返回
        if any(cell for cell in cells):
            rows.append(cells)
    return rows


def _cell_paragraphs(raw_cell: str) -> list[str]:
    """一个单元格的原始文本 → 非空段落。软回车（0x0B）和段落标记都算分段；其余控制字符丢弃。"""
    paras: list[str] = []
    for raw in raw_cell.replace("\x0b", "\r").split("\r"):
        para = "".join(ch for ch in raw if ch == "\t" or ord(ch) >= 0x20).strip()
        if para:
            paras.append(para)
    return paras
