"""PDF 生成器测试：Offer（离职证明已改为 docxtpl 模板 + LibreOffice，见 test_departure_certificate）"""

from io import BytesIO

from app.modules.hr.service.offer_generator import (
    _generate_offer_pdf_fallback,
    generate_offer_html,
    generate_offer_pdf,
)


class TestOfferPdf:
    def test_generate_html_contains_chinese(self) -> None:
        """HTML 包含中文内容和字体引用"""
        html = generate_offer_html(
            name="张三", position="工程师", department="技术部",
            base_salary="8000", salary_range="8000-12000",
        )
        assert "张三" in html
        assert "工程师" in html
        # 字体引用存在
        assert "@font-face" in html
        assert "NotoSansSC" in html
        # 公司名存在
        assert "丽珠集团" in html

    def test_generate_html_with_minimal_params(self) -> None:
        """最少参数也能正常生成 HTML"""
        html = generate_offer_html(name="测试", position="岗位")
        assert "测试" in html
        assert "岗位" in html

    def test_generate_pdf_fallback_returns_bytes(self) -> None:
        """fpdf2 兜底返回有效 PDF 字节"""
        buf = _generate_offer_pdf_fallback(
            name="李四", position="操作工", department="生产部",
        )
        assert isinstance(buf, BytesIO)
        data = buf.read()
        assert len(data) > 1000  # 至少 1KB
        assert data[:5] == b"%PDF-"  # PDF magic number

    def test_generate_pdf_main_path_returns_bytes(self) -> None:
        """generate_offer_pdf 走主流/兜底都能返回 PDF（降级到 fpdf2 也 OK）"""
        buf = generate_offer_pdf(
            name="王五", position="QA", department="质量部",
            base_salary="6000", salary_range="6000-9000",
            report_date="2026-08-01", medical_date="2026-07-30",
        )
        assert isinstance(buf, BytesIO)
        data = buf.read()
        assert len(data) > 1000
        assert data[:5] == b"%PDF-"

    def test_generate_pdf_with_all_fields(self) -> None:
        """全字段 Offer PDF 正常生成"""
        buf = generate_offer_pdf(
            name="赵六", position="主管", department="人事行政部",
            base_salary="10000", salary_range="10000-15000",
            report_date="2026-09-01", medical_date="2026-08-25",
            offer_expire_date="2026-08-20", send_date="2026年08月15日",
        )
        data = buf.read()
        assert len(data) > 1000
