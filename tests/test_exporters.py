import io

from fastapi.testclient import TestClient
from openpyxl import load_workbook
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from app.exporters.excel_exporter import export_invoices_to_excel
from app.exporters.pdf_exporter import export_invoices_to_pdf
from app.main import app
from app.models import InvoiceItem, PartyInfo, StandardInvoice
from app.normalizer import normalize_invoice
from app.parsers.pdf_parser import parse_pdf_invoice


def _build_sample_invoice() -> StandardInvoice:
    return normalize_invoice(
        StandardInvoice(
            source_filename="test.pdf",
            serial="1C26TNP",
            invoice_number="00006008",
            invoice_date="19/10/2026",
            cqt_code="00DD17FB407C434DC7AACBADBAB444626F",
            seller=PartyInfo(
                name="CÔNG TY CỔ PHẦN DƯỢC PHẨM NĂM PHÁT",
                tax_code="0310211515",
                address="364/1/16 Dương Quảng Hàm, TP.HCM",
            ),
            buyer=PartyInfo(
                name="CÔNG TY CỔ PHẦN BỆNH VIỆN MẮT SÀI GÒN - CẦN THƠ",
                tax_code="1800688997",
                address="717 Đường 3/2, Cần Thơ",
                payment_method="TM/CK",
            ),
            items=[
                InvoiceItem(
                    stt=1,
                    name="POLKAB",
                    lot_number="26037",
                    expiry_date="01/07/2028",
                    unit="ỐNG",
                    quantity=3000,
                    unit_price=8200,
                    amount_before_tax=24600000,
                    tax_rate="5%",
                    vat_amount=1230000,
                    amount_after_tax=25830000,
                )
            ],
        )
    )


def test_excel_and_pdf_export_roundtrip():
    inv = _build_sample_invoice()
    assert inv.items[0].unit_price_after_tax == 8610.0

    # Excel export check
    xlsx_bytes = export_invoices_to_excel([inv])
    wb = load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    assert "Chi tiết mặt hàng" in wb.sheetnames
    assert "Tổng hợp hóa đơn" in wb.sheetnames
    ws = wb["Chi tiết mặt hàng"]
    assert ws["G5"].value == "POLKAB"
    assert ws["H5"].value == "26037"
    assert ws["I5"].value == "01/07/2028"
    assert ws["P5"].value == "=M5+O5"
    assert ws["Q5"].value == "=IF(K5>0, P5/K5, 0)"

    # PDF export & re-parse check
    pdf_bytes = export_invoices_to_pdf([inv])
    assert pdf_bytes.startswith(b"%PDF")
    reparsed = parse_pdf_invoice(pdf_bytes, filename="exported.pdf")
    assert reparsed.serial == "1C26TNP"
    assert reparsed.invoice_number == "00006008"
    assert len(reparsed.items) == 1
    assert reparsed.items[0].name == "POLKAB"
    assert reparsed.items[0].lot_number == "26037"
    assert reparsed.items[0].quantity == 3000.0
    assert reparsed.items[0].amount_after_tax == 25830000.0
    assert reparsed.items[0].unit_price_after_tax == 8610.0


def test_borderless_supplier_pdf_fallback():
    # Simulate another supplier PDF without table grid lines and without per-line VAT
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(40, 790, "CONG TY TNHH THIET BI Y TE ABC")
    c.setFont("Helvetica", 9)
    c.drawString(40, 775, "MST: 0311223344")
    c.drawString(40, 755, "HOA DON GIA TRI GIA TANG")
    c.drawString(40, 740, "Ky hieu: 1C26ABC  So: 00000999")
    c.drawString(40, 725, "Ngay 05 thang 11 nam 2026")
    c.drawString(40, 700, "STT   Ten hang hoa, dich vu   DVT   So luong   Don gia   Thanh tien")
    c.drawString(40, 682, "1     Kim khau phau thuat     Hop   10         200.000   2.000.000")
    c.drawString(40, 650, "Thue suat GTGT: 8%")
    c.drawString(40, 635, "Cong tien hang: 2.000.000")
    c.drawString(40, 620, "Tien thue GTGT: 160.000")
    c.drawString(40, 605, "Tong cong tien thanh toan: 2.160.000")
    c.save()

    inv = parse_pdf_invoice(buf.getvalue(), filename="supplier_abc.pdf")
    assert inv.invoice_number == "00000999"
    assert len(inv.items) == 1
    assert inv.items[0].tax_rate == "8%"
    assert inv.items[0].vat_amount == 160000.0
    assert inv.items[0].amount_after_tax == 2160000.0
    assert inv.items[0].unit_price_after_tax == 216000.0


def test_fastapi_endpoints():
    client = TestClient(app)
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}

    inv = _build_sample_invoice()
    excel_resp = client.post(
        "/api/export/excel", json={"invoices": [inv.model_dump()]}
    )
    assert excel_resp.status_code == 200
    assert len(excel_resp.content) > 1000

    pdf_resp = client.post(
        "/api/export/pdf", json={"invoices": [inv.model_dump()]}
    )
    assert pdf_resp.status_code == 200
    assert pdf_resp.content.startswith(b"%PDF")


def test_vertical_only_grid_bilingual_invoice_pdf():
    # Simulate an e-invoice where title comes BEFORE seller, table has vertical borders
    # but NO horizontal borders between item rows, and summary has a single VAT rate.
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(180, 800, "HOA DON GIA TRI GIA TANG")
    c.setFont("Helvetica", 9)
    c.drawString(410, 795, "Ky hieu (Serial): 1C26TAA")
    c.drawString(410, 782, "So (No): 00000600")
    c.drawString(180, 785, "Ngay 09 thang 12 nam 2026")
    c.drawString(40, 760, "Don vi ban hang (Seller): CONG TY TNHH CONG NGHE TIN HOC K39")
    c.drawString(40, 747, "Ma so thue (Tax code): 1801725305")
    c.drawString(40, 734, "Dia chi (Address): 123 Duong 3/2, Can Tho")
    c.drawString(40, 712, "Don vi mua (Buyer): CONG TY CO PHAN BENH VIEN MAT SAI GON")
    c.drawString(40, 699, "Hinh thuc thanh toan (Payment method): TM/CK   Ma so thue (Tax code): 1800688997")

    # Table box with vertical lines ONLY (no horizontal dividers between rows)
    xs = [35, 65, 295, 345, 395, 475, 560]
    y_top, y_hdr_bot, y_bot = 680, 650, 560
    c.rect(xs[0], y_bot, xs[-1] - xs[0], y_top - y_bot)
    c.line(xs[0], y_hdr_bot, xs[-1], y_hdr_bot)
    for x in xs[1:-1]:
        c.line(x, y_bot, x, y_top)

    c.setFont("Helvetica-Bold", 8)
    c.drawString(42, 668, "STT")
    c.drawString(130, 668, "Ten hang hoa, dich vu")
    c.drawString(305, 668, "Don vi tinh")
    c.drawString(353, 668, "So luong")
    c.drawString(418, 668, "Don gia")
    c.drawString(495, 668, "Thanh tien")
    c.setFont("Helvetica", 7)
    c.drawString(42, 656, "(No.)")
    c.drawString(145, 656, "(Description)")
    c.drawString(310, 656, "(Unit)")
    c.drawString(355, 656, "(Quantity)")
    c.drawString(420, 656, "(Price)")
    c.drawString(500, 656, "(Amount)")

    rows = [
        ("1", "Camera IP Dome Hikvision DS-2CD1323", "Cai", "1", "2.027.778", "2.027.778"),
        ("2", "Camera IP than Hikvision DS-2CD1023", "Cai", "4", "1.935.185", "7.740.740"),
        ("3", "Dau ghi hinh IP 32 kenh", "Cai", "1", "12.708.333", "12.708.333"),
    ]
    c.setFont("Helvetica", 8)
    y = 634
    for r in rows:
        c.drawString(45, y, r[0])
        c.drawString(72, y, r[1])
        c.drawString(308, y, r[2])
        c.drawString(365, y, r[3])
        c.drawString(415, y, r[4])
        c.drawString(495, y, r[5])
        y -= 20

    c.drawString(40, 540, "Thue suat GTGT (VAT rate): 8%")
    c.drawString(350, 540, "Cong tien hang (Sub total): 22.476.851")
    c.drawString(350, 525, "Tien thue GTGT (VAT amount): 1.798.148")
    c.drawString(350, 510, "Tong cong tien thanh toan (Total payment): 24.274.999")
    c.drawString(40, 480, "Duoc ky boi: CONG TY TNHH CONG NGHE TIN HOC K39")
    c.save()

    inv = parse_pdf_invoice(buf.getvalue(), filename="k39_sample.pdf")
    assert inv.serial == "1C26TAA"
    assert inv.invoice_number == "00000600"
    assert inv.seller.name == "CONG TY TNHH CONG NGHE TIN HOC K39"
    assert inv.seller.tax_code == "1801725305"
    assert inv.buyer.tax_code == "1800688997"
    assert inv.buyer.payment_method == "TM/CK"
    assert len(inv.items) == 3
    assert [it.quantity for it in inv.items] == [1.0, 4.0, 1.0]
    assert all(it.tax_rate == "8%" for it in inv.items)
    assert all(it.vat_amount > 0 for it in inv.items)
    assert all(it.amount_after_tax == it.amount_before_tax + it.vat_amount for it in inv.items)
    assert inv.total_before_tax == 22476851.0
    assert inv.total_vat == 1798148.0
    assert inv.total_after_tax == 24274999.0
    assert inv.items[0].name == "Camera IP Dome Hikvision DS-2CD1323"
    assert inv.items[1].name == "Camera IP than Hikvision DS-2CD1023"
    assert inv.items[2].name == "Dau ghi hinh IP 32 kenh"
    assert [it.unit for it in inv.items] == ["Cai", "Cai", "Cai"]
    assert [it.amount_before_tax for it in inv.items] == [2027778.0, 7740740.0, 12708333.0]


def test_classify_column_edge_cases():
    from app.parsers.pdf_parser import _classify_column

    assert _classify_column("Mã hàng hóa") == "code"
    assert _classify_column("Tên hàng hóa, dịch vụ") == "name"
    assert _classify_column("Tên hàng hóa, dịch vụ (Description)") == "name"
    assert _classify_column("Tổng tiền trước thuế") == "amount_before_tax"
    assert _classify_column("Tổng tiền chưa thuế") == "amount_before_tax"
    assert _classify_column("Thành tiền trước thuế") == "amount_before_tax"
    assert _classify_column("Thuế suất GTGT") == "tax_rate"
    assert _classify_column("Tiền thuế GTGT") == "vat_amount"
    assert _classify_column("Tổng tiền sau thuế") == "amount_after_tax"
    assert _classify_column("Thành tiền sau thuế GTGT") == "amount_after_tax"
    assert _classify_column("Đơn giá sau thuế") == "unit_price_after_tax"
    assert _classify_column("Đơn giá (trước thuế)") == "unit_price"


def test_multiline_header_and_wrapped_product_name():
    # Header wrapped across 2 lines + centered "Ten hang hoa, dich vu" + left-aligned names right at border
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica", 9)
    c.drawString(40, 780, "Don vi ban hang (Seller): CONG TY TNHH TEST GRID")
    c.drawString(40, 767, "Ma so thue (Tax code): 0101234567")

    xs = [30, 62, 115, 310, 355, 400, 478, 565]
    y_top, y_hdr_bot, y_bot = 740, 706, 610
    c.rect(xs[0], y_bot, xs[-1] - xs[0], y_top - y_bot)
    c.line(xs[0], y_hdr_bot, xs[-1], y_hdr_bot)
    for x in xs[1:-1]:
        c.line(x, y_bot, x, y_top)

    c.setFont("Helvetica-Bold", 8)
    c.drawString(38, 725, "STT")
    c.drawString(68, 725, "Ma hang")
    c.drawString(175, 727, "Ten hang hoa,")
    c.drawString(188, 715, "dich vu")
    c.drawString(318, 727, "Don vi")
    c.drawString(323, 715, "tinh")
    c.drawString(362, 727, "So")
    c.drawString(360, 715, "luong")
    c.drawString(420, 725, "Don gia")
    c.drawString(500, 725, "Thanh tien")

    c.setFont("Helvetica", 8)
    c.drawString(42, 686, "1")
    c.drawString(68, 686, "CAM01")
    c.drawString(118, 686, "Camera IP Dome Hikvision")
    c.drawString(118, 674, "DS-2CD1323G2-LIU chong nuoc")
    c.drawString(322, 686, "Cai")
    c.drawString(372, 686, "2")
    c.drawString(420, 686, "1.500.000")
    c.drawString(500, 686, "3.000.000")

    c.drawString(40, 585, "Thue suat GTGT: 8%")
    c.drawString(40, 570, "Cong tien hang: 3.000.000")
    c.drawString(40, 555, "Tien thue GTGT: 240.000")
    c.drawString(40, 540, "Tong cong tien thanh toan: 3.240.000")
    c.save()

    inv = parse_pdf_invoice(buf.getvalue(), filename="multiline_grid.pdf")
    assert len(inv.items) == 1
    it = inv.items[0]
    assert it.name == "[CAM01] Camera IP Dome Hikvision DS-2CD1323G2-LIU chong nuoc"
    assert it.unit == "Cai"
    assert it.quantity == 2.0
    assert it.unit_price == 1500000.0
    assert it.amount_before_tax == 3000000.0
    assert it.tax_rate == "8%"
    assert it.vat_amount == 240000.0
    assert it.amount_after_tax == 3240000.0
    assert it.unit_price_after_tax == 1620000.0


def test_bottom_aligned_multiline_rows_k39_pattern():
    # Mirror exact K39 pattern: multi-line product names where STT/unit/qty/price/amount
    # align with the BOTTOM line of each row, with NO horizontal lines between rows.
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica", 9)
    c.drawString(40, 800, "Don vi ban hang (Seller): CONG TY TNHH CONG NGHE TIN HOC K39")
    c.drawString(40, 787, "Ma so thue (Tax code): 1801725305")

    xs = [30, 60, 290, 340, 390, 475, 560]
    y_top, y_hdr_bot, y_bot = 760, 735, 500
    c.rect(xs[0], y_bot, xs[-1] - xs[0], y_top - y_bot)
    c.line(xs[0], y_hdr_bot, xs[-1], y_hdr_bot)
    for x in xs[1:-1]:
        c.line(x, y_bot, x, y_top)

    c.setFont("Helvetica-Bold", 8)
    c.drawString(38, 745, "STT")
    c.drawString(135, 745, "Ten hang hoa, dich vu")
    c.drawString(305, 745, "DVT")
    c.drawString(348, 745, "So luong")
    c.drawString(415, 745, "Don gia")
    c.drawString(495, 745, "Thanh tien")

    c.setFont("Helvetica", 8)
    # Row 1..3 single line; Row 4, 6, 7, 8 multi-line with STT on bottom line
    lines = [
        (715, "1", "Camera IP Dome Hikvision DS-2CD1143G2-LIU", "Cai", "1", "2.027.777,78", "2.027.778"),
        (693, "2", "Camera IP than Hikvision DS-2CD1043G2-LIU", "Cai", "4", "1.935.185,19", "7.740.741"),
        (671, "3", "Dau ghi hinh IP 32 kenh Hikvision DS-7732NI-M4", "Cai", "1", "12.768.518,52", "12.768.519"),
        (649, "", "O cung giam sat WD Purple 6TB (WD64PURZ), SATA", "", "", "", ""),
        (637, "4", '3,5"', "Cai", "1", "9.166.666,67", "9.166.667"),
        (615, "5", "Cap mang Commscope/AMP Cat6 UTP (thung 305m)", "Cuon", "1", "3.972.222,22", "3.972.222"),
        (593, "", "Bo chuyen doi quang dien Aptek AP100-40A + AP100-", "", "", "", ""),
        (581, "6", "40B (1 soi, 100 Mbps)", "Bo", "1", "833.333,33", "833.333"),
        (559, "", "Goi vat tu thi cong chung (cap quang 1FO SM, dau noi", "", "", "", ""),
        (547, "7", "SC/UPC, RJ45, ong luon, nep, phu kien)", "Goi", "1", "2.777.777,78", "2.777.778"),
        (525, "", "Cong kiem tra, sua chua, lap dat va cau hinh he thong", "", "", "", ""),
        (513, "8", "camera", "Goi", "1", "9.259.259,26", "9.259.259"),
    ]
    for y, stt, name, unit, qty, price, amt in lines:
        if stt:
            c.drawString(42, y, stt)
        c.drawString(65, y, name)
        if unit:
            c.drawString(305, y, unit)
        if qty:
            c.drawString(362, y, qty)
        if price:
            c.drawString(410, y, price)
        if amt:
            c.drawString(495, y, amt)

    c.drawString(40, 475, "Thue suat GTGT: 8%")
    c.drawString(350, 475, "Cong tien hang: 48.546.297")
    c.drawString(350, 460, "Tien thue GTGT: 3.883.704")
    c.drawString(350, 445, "Tong cong tien thanh toan: 52.430.001")
    c.save()

    inv = parse_pdf_invoice(buf.getvalue(), filename="k39_bottom_aligned.pdf")
    assert len(inv.items) == 8
    assert inv.items[2].name == "Dau ghi hinh IP 32 kenh Hikvision DS-7732NI-M4"
    assert inv.items[3].name == 'O cung giam sat WD Purple 6TB (WD64PURZ), SATA 3,5"'
    assert inv.items[4].name == "Cap mang Commscope/AMP Cat6 UTP (thung 305m)"
    assert inv.items[5].name == "Bo chuyen doi quang dien Aptek AP100-40A + AP100-40B (1 soi, 100 Mbps)"
    assert inv.items[6].name == "Goi vat tu thi cong chung (cap quang 1FO SM, dau noi SC/UPC, RJ45, ong luon, nep, phu kien)"
    assert inv.items[7].name == "Cong kiem tra, sua chua, lap dat va cau hinh he thong camera"


def test_dotted_horizontal_lines_centered_stt_exact_k39():
    # Mirror exact K39 visual layout from original invoice screenshot:
    # dotted horizontal row dividers + vertically centered STT/DVT/qty/price/amount
    # strictly BETWEEN Line 1 and Line 2 of multi-line rows.
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica", 9)
    c.drawString(40, 800, "Don vi ban hang (Seller): CONG TY TNHH CONG NGHE TIN HOC K39")
    c.drawString(40, 787, "Ma so thue (Tax code): 1801725305")

    xs = [30, 60, 290, 340, 390, 475, 560]
    y_top, y_hdr_bot, y_sub_bot, y_bot = 760, 732, 718, 494
    c.rect(xs[0], y_bot, xs[-1] - xs[0], y_top - y_bot)
    c.line(xs[0], y_hdr_bot, xs[-1], y_hdr_bot)
    c.line(xs[0], y_sub_bot, xs[-1], y_sub_bot)
    for x in xs[1:-1]:
        c.line(x, y_bot, x, y_top)

    c.setFont("Helvetica-Bold", 8)
    c.drawString(38, 747, "STT")
    c.drawString(135, 747, "Ten hang hoa, dich vu")
    c.drawString(305, 747, "DVT")
    c.drawString(348, 747, "So luong")
    c.drawString(415, 747, "Don gia")
    c.drawString(495, 747, "Thanh tien")
    c.setFont("Helvetica", 7)
    c.drawString(40, 736, "(No.)")
    c.drawString(148, 736, "(Description)")
    c.drawString(304, 736, "(Unit)")
    c.drawString(352, 736, "(Quantity)")
    c.drawString(418, 736, "(Price)")
    c.drawString(498, 736, "(Amount)")
    c.drawString(43, 722, "1")
    c.drawString(170, 722, "2")
    c.drawString(312, 722, "3")
    c.drawString(362, 722, "4")
    c.drawString(426, 722, "5")
    c.drawString(512, 722, "6")

    row_defs = [
        (["Camera IP Dome Hikvision DS-2CD1143G2-LIU"], "1", "Cai", "1", "2.027.777,78", "2.027.778"),
        (["Camera IP than Hikvision DS-2CD1043G2-LIU"], "2", "Cai", "4", "1.935.185,19", "7.740.741"),
        (["Dau ghi hinh IP 32 kenh Hikvision DS-7732NI-M4"], "3", "Cai", "1", "12.768.518,52", "12.768.519"),
        (["O cung giam sat WD Purple 6TB (WD64PURZ), SATA", '3,5"'], "4", "Cai", "1", "9.166.666,67", "9.166.667"),
        (["Cap mang Commscope/AMP Cat6 UTP (thung 305m)"], "5", "Cuon", "1", "3.972.222,22", "3.972.222"),
        (["Bo chuyen doi quang dien Aptek AP100-40A + AP100-", "40B (1 soi, 100 Mbps)"], "6", "Bo", "1", "833.333,33", "833.333"),
        (["Goi vat tu thi cong chung (cap quang 1FO SM, dau noi", "SC/UPC, RJ45, ong luon, nep, phu kien)"], "7", "Goi", "1", "2.777.777,78", "2.777.778"),
        (["Cong kiem tra, sua chua, lap dat va cau hinh he thong", "camera"], "8", "Goi", "1", "9.259.259,26", "9.259.259"),
    ]

    c.setFont("Helvetica", 8)
    y_cur = y_sub_bot
    for idx, (name_lines, stt, unit, qty, price, amt) in enumerate(row_defs):
        row_h = 22 if len(name_lines) == 1 else 34
        y_next = y_cur - row_h
        y_mid = (y_cur + y_next) / 2 - 2.5
        if len(name_lines) == 1:
            c.drawString(65, y_mid, name_lines[0])
        else:
            c.drawString(65, y_cur - 13, name_lines[0])
            c.drawString(65, y_cur - 26, name_lines[1])
        c.drawString(42, y_mid, stt)
        c.drawString(305, y_mid, unit)
        c.drawString(362, y_mid, qty)
        c.drawString(410, y_mid, price)
        c.drawString(495, y_mid, amt)
        # Dotted divider
        if idx < len(row_defs) - 1:
            c.saveState()
            c.setDash(1, 2)
            c.line(xs[0], y_next, xs[-1], y_next)
            c.restoreState()
        y_cur = y_next

    c.drawString(40, 470, "Thue suat GTGT: 8%")
    c.drawString(350, 470, "Cong tien hang: 48.546.297")
    c.drawString(350, 455, "Tien thue GTGT: 3.883.704")
    c.drawString(350, 440, "Tong cong tien thanh toan: 52.430.001")
    c.save()

    inv = parse_pdf_invoice(buf.getvalue(), filename="k39_exact_dotted.pdf")
    assert len(inv.items) == 8
    assert [it.name for it in inv.items] == [
        "Camera IP Dome Hikvision DS-2CD1143G2-LIU",
        "Camera IP than Hikvision DS-2CD1043G2-LIU",
        "Dau ghi hinh IP 32 kenh Hikvision DS-7732NI-M4",
        'O cung giam sat WD Purple 6TB (WD64PURZ), SATA 3,5"',
        "Cap mang Commscope/AMP Cat6 UTP (thung 305m)",
        "Bo chuyen doi quang dien Aptek AP100-40A + AP100-40B (1 soi, 100 Mbps)",
        "Goi vat tu thi cong chung (cap quang 1FO SM, dau noi SC/UPC, RJ45, ong luon, nep, phu kien)",
        "Cong kiem tra, sua chua, lap dat va cau hinh he thong camera",
    ]


def test_cell_by_cell_borders_k39_centered_stt():
    # Every single table cell is drawn as a separate short rect (22pt / 34pt tall)
    # with dotted horizontal lines between rows (HTML-to-PDF style).
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Helvetica", 9)
    c.drawString(40, 800, "Don vi ban hang (Seller): CONG TY TNHH CONG NGHE TIN HOC K39")
    c.drawString(40, 787, "Ma so thue (Tax code): 1801725305")

    xs = [30, 60, 290, 340, 390, 475, 560]

    def draw_row_boxes(y_top: float, y_bot: float) -> None:
        h = y_top - y_bot
        for k in range(len(xs) - 1):
            c.rect(xs[k], y_bot, xs[k + 1] - xs[k], h)

    draw_row_boxes(760, 732)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(38, 747, "STT")
    c.drawString(135, 747, "Ten hang hoa, dich vu")
    c.drawString(305, 747, "DVT")
    c.drawString(348, 747, "So luong")
    c.drawString(415, 747, "Don gia")
    c.drawString(495, 747, "Thanh tien")

    row_defs = [
        (["Camera IP Dome Hikvision DS-2CD1143G2-LIU"], "1", "Cai", "1", "2.027.777,78", "2.027.778"),
        (["O cung giam sat WD Purple 6TB (WD64PURZ), SATA", '3,5"'], "2", "Cai", "1", "9.166.666,67", "9.166.667"),
        (["Bo chuyen doi quang dien Aptek AP100-40A + AP100-", "40B (1 soi, 100 Mbps)"], "3", "Bo", "1", "833.333,33", "833.333"),
        (["Cong kiem tra, sua chua, lap dat va cau hinh he thong", "camera"], "4", "Goi", "1", "9.259.259,26", "9.259.259"),
    ]

    c.setFont("Helvetica", 8)
    y_cur = 732
    for name_lines, stt, unit, qty, price, amt in row_defs:
        row_h = 22 if len(name_lines) == 1 else 32
        y_next = y_cur - row_h
        # Draw short vertical borders per cell (NO single tall line)
        for x in xs:
            c.line(x, y_next, x, y_cur)
        c.line(xs[0], y_next, xs[-1], y_next)
        y_mid = (y_cur + y_next) / 2 - 2.5
        if len(name_lines) == 1:
            c.drawString(65, y_mid, name_lines[0])
        else:
            c.drawString(65, y_cur - 12, name_lines[0])
            c.drawString(65, y_cur - 25, name_lines[1])
        c.drawString(42, y_mid, stt)
        c.drawString(305, y_mid, unit)
        c.drawString(362, y_mid, qty)
        c.drawString(410, y_mid, price)
        c.drawString(495, y_mid, amt)
        y_cur = y_next

    c.drawString(40, y_cur - 20, "Thue suat GTGT: 8%")
    c.drawString(350, y_cur - 20, "Cong tien hang: 21.287.037")
    c.save()

    inv = parse_pdf_invoice(buf.getvalue(), filename="k39_cell_borders.pdf")
    assert inv.supplier_template == "pdf_grid"
    assert [it.name for it in inv.items] == [
        "Camera IP Dome Hikvision DS-2CD1143G2-LIU",
        'O cung giam sat WD Purple 6TB (WD64PURZ), SATA 3,5"',
        "Bo chuyen doi quang dien Aptek AP100-40A + AP100-40B (1 soi, 100 Mbps)",
        "Cong kiem tra, sua chua, lap dat va cau hinh he thong camera",
    ]
