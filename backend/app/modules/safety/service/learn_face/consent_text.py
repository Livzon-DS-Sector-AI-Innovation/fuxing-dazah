"""人脸核验的告知文本与授权书（L4-02）。

草稿版本 ``face-consent/v1``，方括号占位由用户上线前填；法务或安环科定稿后
新增 ``V2`` 常量并把 ``FACE_CONSENT_VERSION`` 指过去——**老版本文本留在历史
事件里，不改动**（授权按版本留痕）。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

FACE_CONSENT_VERSION = "face-consent/v1"

FACE_NOTICE_V1 = """为了确认在线安全培训是您本人在学习，我们需要采集您的人脸照片，包括注册时的一张自拍照（底照）和学习过程中随机拍摄的人脸核验照。
照片只用于本人身份核验。核验由腾讯云的人脸识别服务完成，照片会传输给腾讯云进行比对；除此之外不用于任何其他目的，不会公开展示。
只有获得授权的安环科管理人员可以在学习台账中查看核验记录和照片，每次查看系统都会留痕。
核验照片保存〔　〕天（到期自动删除，天数可在系统设置中调整）；核验结果记录（时间、是否通过）随培训档案保存。
您可以选择不授权。不授权时无法使用人脸核验，〔必做模式下〕也无法进行在线学习。您可以随时在学习记录中查看自己的核验记录。
采集和处理个人信息的主体是〔公司全称〕，如有疑问请联系安环科，电话〔　　〕。"""

FACE_CONSENT_V1 = """本人已阅读并理解上述告知，同意〔公司全称〕在在线安全培训中采集本人的人脸照片用于本人身份核验，并同意将这些照片提交腾讯云进行比对。
本人知悉：可以联系安环科撤回授权；撤回后本人将无法继续使用人脸核验，〔必做模式下〕也无法继续在线学习，已产生的核验记录依照公司制度保留。

员工确认（勾选「我已阅读并同意」）：＿＿＿＿　　日期：＿＿＿＿"""


@dataclass(frozen=True, slots=True)
class ConsentText:
    """一段授权文本＋版本号＋内容哈希（哈希随同意事件留痕）。"""

    version: str
    notice: str
    consent: str
    sha256: str


def consent_payload() -> ConsentText:
    """当前版本的授权文本（换版本时这里返回新版本，历史事件不受影响）。"""
    body = f"{FACE_CONSENT_VERSION}\n{FACE_NOTICE_V1}\n{FACE_CONSENT_V1}"
    return ConsentText(
        version=FACE_CONSENT_VERSION,
        notice=FACE_NOTICE_V1,
        consent=FACE_CONSENT_V1,
        sha256=hashlib.sha256(body.encode("utf-8")).hexdigest(),
    )
