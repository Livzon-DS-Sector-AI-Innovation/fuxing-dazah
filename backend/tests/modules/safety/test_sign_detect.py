"""输入签字判定器（M4，02 卡）：程序合成的粗/细笔画夹具，不外呼、不用真实签名。

外部行为：粗笔画（输入签字侧）与细笔画（手写侧）的笔画宽度分得开；
判定三值——达到阈值判「输入签字」（要清除退回）、落在阈值下方带宽内判
「判定不确定」（按手写放行）、更细的直接放行；空图（没有墨迹）按手写放行。
"""

from __future__ import annotations

import io

import pytest
from PIL import Image, ImageDraw

from app.modules.safety.service.sign_detect import (
    MAX_IMAGE_BYTES,
    MAX_IMAGE_PIXELS,
    SignatureImageError,
    analyze_signature,
    judge_signature,
)


def _signature_png(stroke_width: int) -> bytes:
    """合成一张签名图：一横两竖，透明底 LA 模式，笔画等宽。"""
    img = Image.new("LA", (240, 120), (0, 0))
    draw = ImageDraw.Draw(img)
    draw.line([(20, 60), (220, 60)], fill=(255, 255), width=stroke_width)
    draw.line([(60, 20), (60, 100)], fill=(255, 255), width=stroke_width)
    draw.line([(160, 20), (160, 100)], fill=(255, 255), width=stroke_width)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _empty_png() -> bytes:
    buf = io.BytesIO()
    Image.new("LA", (240, 120), (0, 0)).save(buf, "PNG")
    return buf.getvalue()


def test_stroke_width_separates_thick_and_thin() -> None:
    thin = analyze_signature(_signature_png(3))["stroke_width"]
    mid = analyze_signature(_signature_png(7))["stroke_width"]
    thick = analyze_signature(_signature_png(12))["stroke_width"]

    assert thin < mid < thick, (thin, mid, thick)
    assert thick - thin >= 3.0, (thin, thick)


def test_judge_three_way() -> None:
    thin = _signature_png(3)
    mid = _signature_png(7)
    thick = _signature_png(12)
    mid_w = analyze_signature(mid)["stroke_width"]
    thick_w = analyze_signature(thick)["stroke_width"]

    # 阈值取 mid 与 thick 的中点；带宽回拉到 mid —— 三张各落一区
    threshold = (mid_w + thick_w) / 2
    band = threshold - mid_w

    thick_verdict = judge_signature(
        thick, threshold=threshold, uncertain_band=band
    )
    assert thick_verdict.is_typed is True
    assert thick_verdict.uncertain is False

    mid_verdict = judge_signature(mid, threshold=threshold, uncertain_band=band)
    assert mid_verdict.is_typed is False
    assert mid_verdict.uncertain is True

    thin_verdict = judge_signature(thin, threshold=threshold, uncertain_band=band)
    assert thin_verdict.is_typed is False
    assert thin_verdict.uncertain is False


def test_empty_image_passes_as_handwritten() -> None:
    verdict = judge_signature(
        _empty_png(), threshold=5.8, uncertain_band=0.9
    )
    assert verdict.is_typed is False
    assert verdict.uncertain is False
    assert verdict.features["stroke_width"] == 0.0


def test_oversized_image_bytes_are_rejected() -> None:
    """超过字节上限的图直接拒分析（按取证失败处理，不进 Pillow）。"""
    with pytest.raises(SignatureImageError):
        analyze_signature(b"x" * (MAX_IMAGE_BYTES + 1))


def test_oversized_image_pixels_are_rejected() -> None:
    """像素数超上限（字节数没超）也拒：飞书签名图固定 800×450，这是防解压炸弹。"""
    assert MAX_IMAGE_PIXELS < 2400 * 1200  # 夹具尺寸必须真超限
    buf = io.BytesIO()
    Image.new("LA", (2400, 1200), (0, 0)).save(buf, "PNG")  # 288 万像素
    data = buf.getvalue()
    assert len(data) <= MAX_IMAGE_BYTES  # 确保走的是像素上限这条路
    with pytest.raises(SignatureImageError):
        analyze_signature(data)
