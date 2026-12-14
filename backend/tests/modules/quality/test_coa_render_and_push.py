"""COA 渲染链路与推送幂等测试（此前 _render_cao_file/_mark_pushed 零覆盖）。"""

from pathlib import Path

import pytest


def _setup_template_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """自建最小模板目录（不依赖本机 报告模板/ 真实文件），返回模板绝对路径。

    _common 与 storage 两处模块级 REPORT_TEMPLATE_DIR 都要换，否则
    ensure_template_local 仍按原目录解析。
    """
    from docx import Document

    import app.modules.quality.api._common as common
    import app.modules.quality.storage as storage

    template = tmp_path / "3205.docx"
    doc = Document()
    doc.add_paragraph("批号 {{批号}} 流水号 {{流水号}} 水分 {{水分}}")
    doc.save(str(template))
    monkeypatch.setattr(common, "REPORT_TEMPLATE_DIR", tmp_path)
    monkeypatch.setattr(storage, "REPORT_TEMPLATE_DIR", tmp_path)
    return template


# ── _render_cao_file：模板填充落盘 ──


def test_render_coa_file_fills_placeholders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from app.modules.quality.api._common import _render_cao_file

    template = _setup_template_dir(monkeypatch, tmp_path)
    fill_data = {
        "批号": "HAFTEST001",
        "产品名称": "测试产品",
        "流水号": "26092301",
        "水分": 2.5,
        "水分_判定": "合格",
    }
    output_path, output_filename, content = _render_cao_file(
        template,
        fill_data,
        "测试产品",
        "HAFTEST001",
    )
    try:
        assert output_path.exists()
        assert output_filename.startswith("COA-测试产品-HAFTEST001")
        assert output_path.parent == tmp_path / "_generated"  # 必须落在 _generated 内
        assert content  # 文件非空
        # 流水号应已填充进文档（docx 内部是 zip，直接读段落验证）
        from docx import Document

        doc = Document(str(output_path))
        texts = "\n".join(p.text for p in doc.paragraphs)
        assert "26092301" in texts
    finally:
        output_path.unlink(missing_ok=True)


def test_render_coa_file_sanitizes_product_name_in_filename(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """产品名里的路径分隔符必须消毒：输出只能落在 _generated 目录内。

    业务目标：产品名来自用户填写的报告数据，带 ../ 时此前会写到
    _generated 之外（批号/流水号早已消毒，产品名漏了）。
    """
    from app.modules.quality.api._common import _render_cao_file

    template = _setup_template_dir(monkeypatch, tmp_path)
    output_path, output_filename, _ = _render_cao_file(
        template,
        {"批号": "HAFTEST003", "流水号": "26092304"},
        "../逃逸产品",
        "HAFTEST003",
    )
    try:
        assert "/" not in output_filename
        assert output_path.parent == tmp_path / "_generated"
    finally:
        output_path.unlink(missing_ok=True)


def test_render_coa_file_unique_filename_with_serial(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from app.modules.quality.api._common import _render_cao_file

    template = _setup_template_dir(monkeypatch, tmp_path)
    p1, f1, _ = _render_cao_file(
        template,
        {"批号": "HAFTEST002", "流水号": "26092302"},
        "测试产品", "HAFTEST002",
    )
    p2, f2, _ = _render_cao_file(
        template,
        {"批号": "HAFTEST002", "流水号": "26092303"},
        "测试产品", "HAFTEST002",
    )
    try:
        # 同批号不同流水号 → 文件名不同（防同名覆盖错单）
        assert f1 != f2
    finally:
        p1.unlink(missing_ok=True)
        p2.unlink(missing_ok=True)


# ── 推送幂等标记 ──


@pytest.mark.anyio
async def test_mark_pushed_blocks_second_call() -> None:
    from app.modules.quality.feishu.daily_push import _mark_pushed

    key = "test:mark_pushed"
    try:
        from redis.exceptions import RedisError
    except ImportError:
        pytest.skip("redis 未安装")
    try:
        from app.core.redis import cache_delete

        # acquire_lock 的键带 "lock:" 前缀，清理时也要带
        await cache_delete(f"lock:quality:push:{key}")
        assert await _mark_pushed(key) is True
        assert await _mark_pushed(key) is False  # 第二次调用跳过（幂等）
    except RedisError:
        pytest.skip("Redis 不可用，跳过幂等标记测试")


# ── 存储降级：MinIO 未启用时纯本地 ──


def test_upload_attachment_local_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from app.modules.quality import storage as qs

    monkeypatch.setattr(qs, "ATTACH_LOCAL_DIR", tmp_path)
    qs.upload_attachment("t1/file.txt", b"hello", "text/plain")
    assert (tmp_path / "t1/file.txt").read_bytes() == b"hello"
    assert qs.read_attachment("t1/file.txt") == b"hello"
    qs.delete_attachment("t1/file.txt")
    assert qs.read_attachment("t1/file.txt") is None
