"""输入签字判定（v8 §7.2：不得使用输入签字，判为输入签字的一律清除退回）。

以平均笔画宽度为主特征：签字图 alpha>128 二值化后做 chamfer (1, √2) 距离变换，
厚度＝2×距离，取墨迹像素的均值。阶段 A1（2026-12-08 九张样本＋M0b 四张）实测：

- 手写全域 3.9–5.1px；粗印刷体输入签字 5.9px——阈值（默认 5.8）之上判「输入签字」；
- 落在 [阈值-带宽, 阈值)（默认 [4.9, 5.8)）判不准——按手写放行并标「判定不确定」，
  详情页显示（v8 拍板②；M6 起无终审卡）；
- 飞书输入签字可选手写体字型与细印刷体（4.4–4.8px），与手写在各特征上都不可分，
  自动判定只是兜底网；把关靠签字人身份的字段级权限与取证盯行（M6 口径，
  原「终审人工复核」随归档自动化取消）。

本模块保持纯函数：Pillow＋numpy，不读设置、不碰数据库——阈值由调用方从设置传入。
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

import numpy as np
from PIL import Image

_SQRT2 = float(np.sqrt(2))
_BIG = 1e9

#: 判定特征快照里带的键（签字记录与退回记录都存它）
FEATURE_KEYS = ("stroke_width", "ink_area")

#: 签名图的硬上限：飞书签字字段固定出 800×450 的透明 PNG（实际几十 KB），
#: 留足余量挡损坏/被替换的大图与解压炸弹——超限按取证失败处理，不进 Pillow。
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 2_000_000


class SignatureImageError(ValueError):
    """签名图超出硬上限（字节数/像素数），不能用于判定。"""


@dataclass(frozen=True, slots=True)
class SignatureVerdict:
    """一次判定的结论：是否输入签字、是否判不准（按手写放行但标出来）、特征值。"""

    is_typed: bool
    uncertain: bool
    features: dict[str, float] = field(default_factory=dict)


def _chamfer_distance(mask: np.ndarray) -> np.ndarray:
    """chamfer (1, √2) 两遍距离变换（行内传播用前缀 min，避免逐像素循环）。"""
    height, width = mask.shape
    dist = np.where(mask, _BIG, 0.0)
    idx = np.arange(width, dtype=float)

    # 自上而下：上排三个邻居 ＋ 行内从左到右
    for y in range(1, height):
        up = dist[y - 1]
        cand = up + 1.0
        from_up_left = np.full(width, _BIG)
        from_up_left[1:] = up[:-1] + _SQRT2
        from_up_right = np.full(width, _BIG)
        from_up_right[:-1] = up[1:] + _SQRT2
        cand = np.minimum(cand, np.minimum(from_up_left, from_up_right))
        cand = np.minimum(cand, dist[y])
        # dist[y, x] = min_{k≤x}(cand[k] + x - k) = x + 前缀min(cand - k)
        dist[y] = idx + np.minimum.accumulate(cand - idx)

    # 自下而上：下排三个邻居 ＋ 行内从右到左
    for y in range(height - 2, -1, -1):
        down = dist[y + 1]
        cand = down + 1.0
        from_down_left = np.full(width, _BIG)
        from_down_left[1:] = down[:-1] + _SQRT2
        from_down_right = np.full(width, _BIG)
        from_down_right[:-1] = down[1:] + _SQRT2
        cand = np.minimum(cand, np.minimum(from_down_left, from_down_right))
        cand = np.minimum(cand, dist[y])
        # dist[y, x] = min_{k≥x}(cand[k] + k - x) = -x + 反向前缀min(cand + k)
        dist[y] = np.minimum.accumulate((cand + idx)[::-1])[::-1] - idx
    return dist


def analyze_signature(png_bytes: bytes) -> dict[str, float]:
    """签字图的判定特征：stroke_width（平均笔画宽度）与 ink_area（墨迹像素数）。

    解码前先过硬上限：超限抛 SignatureImageError，由调用方按取证失败处理。
    """
    if len(png_bytes) > MAX_IMAGE_BYTES:
        raise SignatureImageError(
            f"签名图超过字节上限（{len(png_bytes)} > {MAX_IMAGE_BYTES}）"
        )
    image = Image.open(io.BytesIO(png_bytes))
    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise SignatureImageError(
            f"签名图超过像素上限（{image.width}×{image.height} > {MAX_IMAGE_PIXELS}）"
        )
    alpha = np.array(image.convert("RGBA"))[:, :, 3]
    ink = alpha > 128
    total = int(ink.sum())
    if total == 0:
        return {"stroke_width": 0.0, "ink_area": 0}
    thickness = 2.0 * _chamfer_distance(ink)[ink]
    return {
        "stroke_width": round(float(thickness.mean()), 3),
        "ink_area": float(total),
    }


def judge_signature(
    png_bytes: bytes, *, threshold: float, uncertain_band: float
) -> SignatureVerdict:
    """三值判定：≥阈值判输入签字；[阈值-带宽, 阈值) 判不准按手写放行；其余放行。"""
    features = analyze_signature(png_bytes)
    stroke_width = features["stroke_width"]
    if stroke_width == 0.0:
        return SignatureVerdict(False, False, features)
    if stroke_width >= threshold:
        return SignatureVerdict(True, False, features)
    if stroke_width >= threshold - uncertain_band:
        return SignatureVerdict(False, True, features)
    return SignatureVerdict(False, False, features)
