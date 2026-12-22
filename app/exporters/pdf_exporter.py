from __future__ import annotations

import io
import os
from typing import Sequence

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.models import StandardInvoice
from app.number_utils import format_vn_number


_FONTS_REGISTERED = False
_FONT_REG = "TimesVN"
_FONT_BOLD = "TimesVN-Bold"
_FONT_ITALIC = "TimesVN-Italic"
_FONT_BI = "TimesVN-BoldItalic"


def _ensure_fonts() -> None:
    global _FONTS_REGISTERED, _FONT_REG, _FONT_BOLD, _FONT_ITALIC, _FONT_BI
    if _FONTS_REGISTERED:
        return

    candidates = [
        (
            r"C:\Windows\Fonts\times.ttf",
            r"C:\Windows\Fonts\timesbd.ttf",
            r"C:\Windows\Fonts\timesi.ttf",
            r"C:\Windows\Fonts\timesbi.ttf",
        ),
        (
            r"C:\Windows\Fonts\arial.ttf",
            r"C:\Windows\Fonts\arialbd.ttf",
            r"C:\Windows\Fonts\ariali.ttf",
            r"C:\Windows\Fonts\arialbi.ttf",
        ),
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Italic.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-BoldItalic.ttf",
        ),
        (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-BoldOblique.ttf",
        ),
        (
            "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSerif-Italic.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSerif-BoldItalic.ttf",
        ),
    ]
    for reg, bold, italic, bi in candidates:
        if os.path.exists(reg):
            pdfmetrics.registerFont(TTFont(_FONT_REG, reg))
            pdfmetrics.registerFont(TTFont(_FONT_BOLD, bold if os.path.exists(bold) else reg))
            pdfmetrics.registerFont(
                TTFont(_FONT_ITALIC, italic if os.path.exists(italic) else reg)
            )
            pdfmetrics.registerFont(TTFont(_FONT_BI, bi if os.path.exists(bi) else reg))
            pdfmetrics.registerFontFamily(
                _FONT_REG,
                normal=_FONT_REG,
                bold=_FONT_BOLD,
                italic=_FONT_ITALIC,
                boldItalic=_FONT_BI,
            )
            _FONTS_REGISTERED = True
            return

    # Fallback built-in Helvetica (ASCII only if no system TTF found)
    _FONT_REG = "Helvetica"
    _FONT_BOLD = "Helvetica-Bold"
    _FONT_ITALIC = "Helvetica-Oblique"
    _FONT_BI = "Helvetica-BoldOblique"
    _FONTS_REGISTERED = True


def _esc(s: str) -> str:
    return (
        (s or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _format_date_vn(date_str: str) -> str:
    parts = [p.strip() for p in (date_str or "").replace("-", "/").split("/")]
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        if len(parts[0]) == 4:  # YYYY/MM/DD
            y, m, d = parts
        else:
            d, m, y = parts
        return f"Ngày <i>(Date)</i> {int(d):02d} tháng <i>(month)</i> {int(m):02d} năm <i>(year)</i> {y}"
    return f"Ngày <i>(Date)</i>: {_esc(date_str)}"


def export_invoices_to_pdf(invoices: Sequence[StandardInvoice]) -> bytes:
    """Render one or more normalized invoices into a standard A4 PDF matching hóa đơn chuẩn.pdf."""
    _ensure_fonts()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=20,
        rightMargin=20,
        topMargin=20,
        bottomMargin=20,
        title="Hóa đơn GTGT chuẩn hóa",
    )

    styles = _make_styles()
    story: list = []

    for idx, inv in enumerate(invoices):
        if idx > 0:
            story.append(PageBreak())
        story.extend(_build_invoice_flowables(inv, styles))

    doc.build(story)
    return buf.getvalue()


def _make_styles() -> dict[str, ParagraphStyle]:
    return {
        "seller_name": ParagraphStyle(
            "seller_name", fontName=_FONT_BOLD, fontSize=11, leading=14, textColor=colors.HexColor("#111827")
        ),
        "info": ParagraphStyle(
            "info", fontName=_FONT_REG, fontSize=8.5, leading=11.5, textColor=colors.HexColor("#1F2937")
        ),
        "title": ParagraphStyle(
            "title",
            fontName=_FONT_BOLD,
            fontSize=13,
            leading=16,
            alignment=TA_CENTER,
            textColor=colors.HexColor("#B91C1C"),
        ),
        "subtitle": ParagraphStyle(
            "subtitle",
            fontName=_FONT_ITALIC,
            fontSize=8.5,
            leading=11,
            alignment=TA_CENTER,
            textColor=colors.HexColor("#374151"),
        ),
        "th": ParagraphStyle(
            "th",
            fontName=_FONT_BOLD,
            fontSize=7.2,
            leading=9,
            alignment=TA_CENTER,
            textColor=colors.HexColor("#0F172A"),
        ),
        "th_sub": ParagraphStyle(
            "th_sub",
            fontName=_FONT_REG,
            fontSize=7.0,
            leading=8.5,
            alignment=TA_CENTER,
            textColor=colors.HexColor("#334155"),
        ),
        "td_left": ParagraphStyle(
            "td_left", fontName=_FONT_REG, fontSize=7.4, leading=9.5, alignment=TA_LEFT
        ),
        "td_center": ParagraphStyle(
            "td_center", fontName=_FONT_REG, fontSize=7.4, leading=9.5, alignment=TA_CENTER
        ),
        "td_right": ParagraphStyle(
            "td_right", fontName=_FONT_REG, fontSize=7.4, leading=9.5, alignment=TA_RIGHT
        ),
        "td_bold_right": ParagraphStyle(
            "td_bold_right", fontName=_FONT_BOLD, fontSize=7.5, leading=9.5, alignment=TA_RIGHT
        ),
        "td_bold_left": ParagraphStyle(
            "td_bold_left", fontName=_FONT_BOLD, fontSize=7.5, leading=9.5, alignment=TA_LEFT
        ),
        "words": ParagraphStyle(
            "words", fontName=_FONT_BI, fontSize=8.5, leading=11.5, textColor=colors.HexColor("#111827")
        ),
        "sig_center": ParagraphStyle(
            "sig_center", fontName=_FONT_BOLD, fontSize=8.5, leading=11, alignment=TA_CENTER
        ),
        "sig_sub": ParagraphStyle(
            "sig_sub", fontName=_FONT_ITALIC, fontSize=7.8, leading=10, alignment=TA_CENTER
        ),
    }


def _build_invoice_flowables(inv: StandardInvoice, st: dict[str, ParagraphStyle]) -> list:
    # Usable width on A4 with 20pt left/right margin = 595.27 - 40 = 555.27pt
    W = 555.0
    elems: list = []

    # Seller block
    seller_lines = [
        Paragraph(_esc(inv.seller.name or "ĐƠN VỊ BÁN HÀNG"), st["seller_name"]),
        Paragraph(
            f"Mã số thuế <i>(Tax code)</i>: <b>{_esc(inv.seller.tax_code)}</b>",
            st["info"],
        ),
        Paragraph(
            f"Địa chỉ <i>(Address)</i>: {_esc(inv.seller.address)}",
            st["info"],
        ),
    ]
    contact_parts = []
    if inv.seller.phone:
        contact_parts.append(f"Điện thoại <i>(Tel)</i>: {_esc(inv.seller.phone)}")
    if inv.seller.hotline:
        contact_parts.append(f"Hotline: {_esc(inv.seller.hotline)}")
    if inv.seller.email:
        contact_parts.append(f"Email: {_esc(inv.seller.email)}")
    if inv.seller.website:
        contact_parts.append(f"Website: {_esc(inv.seller.website)}")
    if contact_parts:
        seller_lines.append(Paragraph(" &nbsp;|&nbsp; ".join(contact_parts), st["info"]))

    seller_box = Table([[seller_lines]], colWidths=[W])
    seller_box.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor("#334155")),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    elems.append(seller_box)
    elems.append(Spacer(1, 5))

    # Title + Serial/Number row
    title_block = [
        Paragraph(_esc(inv.title), st["title"]),
        Paragraph("(Bản thể hiện của hóa đơn điện tử - Chuẩn hóa đầy đủ cột)", st["subtitle"]),
        Paragraph(_format_date_vn(inv.invoice_date), st["subtitle"]),
    ]
    if inv.cqt_code:
        title_block.append(
            Paragraph(f"Mã CQT <i>(Code)</i>: <i>{_esc(inv.cqt_code)}</i>", st["subtitle"])
        )

    serial_block = [
        Paragraph(f"Ký hiệu <i>(Serial)</i>: <b>{_esc(inv.serial)}</b>", st["info"]),
        Paragraph(
            f"Số <i>(No)</i>: <font color='#B91C1C'><b>{_esc(inv.invoice_number)}</b></font>",
            st["info"],
        ),
    ]
    header_grid = Table([[title_block, serial_block]], colWidths=[W - 145, 145])
    header_grid.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 2),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2),
            ]
        )
    )
    elems.append(header_grid)
    elems.append(Spacer(1, 4))

    # Buyer info box
    buyer_lines = [
        Paragraph(
            f"Họ tên người mua hàng <i>(Buyer)</i>: {_esc(inv.buyer.buyer_person)}",
            st["info"],
        ),
        Paragraph(
            f"Tên đơn vị <i>(Company's name)</i>: <b>{_esc(inv.buyer.name)}</b>",
            st["info"],
        ),
        Paragraph(f"Địa chỉ <i>(Address)</i>: {_esc(inv.buyer.address)}", st["info"]),
        Paragraph(
            f"Mã số thuế <i>(Tax code)</i>: <b>{_esc(inv.buyer.tax_code)}</b>"
            + (
                f" &nbsp;&nbsp;|&nbsp;&nbsp; Hình thức thanh toán: <b>{_esc(inv.buyer.payment_method)}</b>"
                if inv.buyer.payment_method
                else ""
            ),
            st["info"],
        ),
    ]
    buyer_box = Table([[buyer_lines]], colWidths=[W])
    buyer_box.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor("#334155")),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    elems.append(buyer_box)
    elems.append(Spacer(1, 5))

    # 12-column table (total width = 555pt)
    col_widths = [20, 118, 38, 44, 27, 36, 44, 52, 28, 46, 54, 48]
    # Sum = 20+118+38+44+27+36+44+52+28+46+54+48 = 555
    headers = [
        "STT",
        "Tên hàng hóa, dịch vụ",
        "Số lô",
        "Hạn sử dụng",
        "ĐVT",
        "Số lượng",
        "Đơn giá",
        "Tổng tiền trước thuế",
        "Thuế suất",
        "Tiền thuế GTGT",
        "Tổng tiền sau thuế",
        "Đơn giá sau thuế",
    ]
    sub_headers = ["A", "B", "C", "D", "E", "1", "2", "3=1x2", "4", "5=3x4", "6=3+5", "7=6/1"]

    table_data: list[list] = [
        [Paragraph(h, st["th"]) for h in headers],
        [Paragraph(sh, st["th_sub"]) for sh in sub_headers],
    ]

    for item in inv.items:
        table_data.append(
            [
                Paragraph(str(item.stt), st["td_center"]),
                Paragraph(_esc(item.name), st["td_left"]),
                Paragraph(_esc(item.lot_number), st["td_center"]),
                Paragraph(_esc(item.expiry_date), st["td_center"]),
                Paragraph(_esc(item.unit), st["td_center"]),
                Paragraph(format_vn_number(item.quantity), st["td_right"]),
                Paragraph(format_vn_number(item.unit_price, 2), st["td_right"]),
                Paragraph(format_vn_number(item.amount_before_tax, 0), st["td_right"]),
                Paragraph(_esc(item.tax_rate), st["td_center"]),
                Paragraph(format_vn_number(item.vat_amount, 0), st["td_right"]),
                Paragraph(format_vn_number(item.amount_after_tax, 0), st["td_bold_right"]),
                Paragraph(format_vn_number(item.unit_price_after_tax, 2), st["td_bold_right"]),
            ]
        )

    item_table = Table(table_data, colWidths=col_widths, repeatRows=2)
    item_table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#475569")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F1F5F9")),
                ("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#F8FAFC")),
                ("BACKGROUND", (11, 2), (11, -1), colors.HexColor("#EFF6FF")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 2.5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2.5),
            ]
        )
    )
    elems.append(item_table)

    # Summary block matching Tổng hợp (General)
    sum_widths = [355, 65, 65, 70]  # sum = 555
    sum_rows: list[list] = [
        [
            Paragraph("<b>Tổng hợp</b> <i>(General)</i>", st["td_left"]),
            Paragraph("Thành tiền<br/><i>(Amount)</i>", st["th"]),
            Paragraph("Tiền thuế<br/><i>(VAT amount)</i>", st["th"]),
            Paragraph("Giá trị thanh toán<br/><i>(Total)</i>", st["th"]),
        ]
    ]
    for brow in inv.tax_breakdown:
        sum_rows.append(
            [
                Paragraph(_esc(brow.label), st["td_left"]),
                Paragraph(format_vn_number(brow.amount_before_tax, 0), st["td_right"]),
                Paragraph(format_vn_number(brow.vat_amount, 0), st["td_right"]),
                Paragraph(format_vn_number(brow.amount_after_tax, 0), st["td_right"]),
            ]
        )
    sum_rows.append(
        [
            Paragraph("<b>Tổng cộng</b> <i>(Total amount)</i>", st["td_bold_left"]),
            Paragraph(format_vn_number(inv.total_before_tax, 0), st["td_bold_right"]),
            Paragraph(format_vn_number(inv.total_vat, 0), st["td_bold_right"]),
            Paragraph(format_vn_number(inv.total_after_tax, 0), st["td_bold_right"]),
        ]
    )
    sum_rows.append(
        [
            Paragraph(
                f"Số tiền viết bằng chữ <i>(Total amount in word)</i>: <b>{_esc(inv.amount_in_words)}</b>",
                st["td_left"],
            ),
            "",
            "",
            "",
        ]
    )

    sum_table = Table(sum_rows, colWidths=sum_widths)
    sum_table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#475569")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F8FAFC")),
                ("BACKGROUND", (0, -2), (-1, -2), colors.HexColor("#FEF3C7")),
                ("SPAN", (0, -1), (-1, -1)),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    elems.append(sum_table)
    elems.append(Spacer(1, 10))

    # Signatures
    buyer_sig = [
        Paragraph("Người mua hàng (Buyer)", st["sig_center"]),
        Paragraph("(Signature fullname)", st["sig_sub"]),
    ]
    seller_sig = [
        Paragraph("Người bán hàng (Seller)", st["sig_center"]),
        Paragraph("(Signature fullname)", st["sig_sub"]),
    ]
    if inv.signed_by:
        seller_sig.append(Spacer(1, 4))
        seller_sig.append(
            Paragraph(f"<i>Ký bởi: {_esc(inv.signed_by)}</i>", st["sig_sub"])
        )
    if inv.signed_date:
        seller_sig.append(
            Paragraph(f"<i>Ký ngày: {_esc(inv.signed_date)}</i>", st["sig_sub"])
        )

    sig_table = Table([[buyer_sig, seller_sig]], colWidths=[W / 2, W / 2])
    sig_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    elems.append(sig_table)

    if inv.lookup_code or inv.lookup_url:
        elems.append(Spacer(1, 10))
        elems.append(
            Paragraph(
                f"<i>Mã tra cứu: {_esc(inv.lookup_code)} &nbsp;|&nbsp; Tra cứu tại: {_esc(inv.lookup_url)}</i>",
                st["info"],
            )
        )

    return elems
