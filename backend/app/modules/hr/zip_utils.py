"""HR 模块 ZIP 导入公共工具。

证件批量导入（certificate_batch_import.py）与合同扫描件批量挂接
（labor_contract/archive_batch_import.py）共用。
"""

import zipfile


def member_name(info: zipfile.ZipInfo) -> str:
    """ZIP 成员名（按真实编码还原，而不是 zipfile 给的 cp437 乱码）。

    打了 UTF-8 标记（通用位标志 bit 11）的包，zipfile 已按 UTF-8 解好，直接用。
    主流工具打中文名时都不打这个标记，zipfile 会一律按 cp437 解成乱码，
    需转回原始字节再判断真实编码：
    - macOS 访达「压缩」、Linux zip：存的是 UTF-8 字节
    - Windows 简体中文资源管理器：存的是 GBK 字节
    UTF-8 字节串常常也能碰巧按 GBK 解开（解出来是另一种乱码），所以必须先严格按
    UTF-8 试，解不开再按 GBK。都解不开（繁中 Big5、日文等）保留原样——用户仍可
    在确认页人工处理，不能因此抛错让整包导入失败。
    """
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return name
