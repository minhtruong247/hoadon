from __future__ import annotations

import io
import re
from typing import Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.models import StandardInvoice


_THIN_BORDER = Border(
    left=Side(style="thin", color="CBD5E1"),
    right=Side(style="thin", color="CBD5E1"),
    top=Side(style="thin", color="CBD5E1"),
    bottom=Side(style="thin", color="CBD5E1"),
)
_DARK_BORDER = Border(
    left=Side(style="thin", color="475569"),
    right=Side(style="thin", color="475569"),
    top=Side(style="thin", color="475569"),
    bottom=Side(style="thin", color="475569"),
)

_HEADER_FILL = PatternFill("solid", fgColor="1E3A8A")
_SUBHEADER_FILL = PatternFill("solid", fgColor="EFF6FF")
_TOTAL_FILL = PatternFill("solid", fgColor="FEF3C7")
_ZEBRA_FILL = PatternFill("solid", fgColor="F8FAFC")

_FONT_TITLE = Font(name="Arial", size=14, bold=True, color="1E3A8A")
_FONT_SUBTITLE = Font(name="Arial", size=10, italic=True, color="475569")
_FONT_HEADER = Font(name="Arial", size=10, bold=True, color="FFFFFF")
_FONT_CELL = Font(name="Arial", size=10, color="0F172A")
_FONT_BOLD = Font(name="Arial", size=10, bold=True, color="0F172A")


def _safe_sheet_name(base: str, used: set[str]) -> str:
    clean = re.sub(r'[\\/*?:\[\]]', "_", base).strip() or "HoaDon"
    clean = clean[:28]
    candidate = clean
    idx = 2
    while candidate in used:
        suffix = f"_{idx}"
        candidate = f"{clean[:31 - len(suffix)]}{suffix}"
        idx += 1
    used.add(candidate)
    return candidate


def _auto_fit_columns(ws, min_width: int = 8, max_width: int = 44) -> None:
    for col_idx in range(1, ws.max_column + 1):
        max_len = 0
        for row_idx in range(3, ws.max_row + 1):
            val = ws.cell(row=row_idx, column=col_idx).value
            if val is None:
                continue
            s = str(val)
            if s.startswith("="):
                s = "123.456.789"
            max_len = max(max_len, len(s))
        width = max(min_width, min(max_width, max_len + 4))
        ws.column_dimensions[get_column_letter(col_idx)].width = width


def export_invoices_to_excel(invoices: Sequence[StandardInvoice]) -> bytes:
    """Export normalized invoices to a formatted .xlsx workbook."""
    wb = Workbook()

    # Sheet 1: Consolidated line items (all 12 standard columns + invoice metadata)
    ws_detail = wb.active
    ws_detail.title = "Chi tiết mặt hàng"
    _build_detail_sheet(ws_detail, invoices)

    # Sheet 2: Invoice-level summary
    ws_summary = wb.create_sheet("Tổng hợp hóa đơn")
    _build_summary_sheet(ws_summary, invoices)

    # Individual standard invoice sheets (when <= 15 invoices)
    if len(invoices) <= 15:
        used_names = {ws_detail.title, ws_summary.title}
        for idx, inv in enumerate(invoices, start=1):
            label = inv.invoice_number or inv.serial or f"HD_{idx}"
            ws_ind = wb.create_sheet(_safe_sheet_name(f"HD_{label}", used_names))
            _build_individual_invoice_sheet(ws_ind, inv)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_detail_sheet(ws, invoices: Sequence[StandardInvoice]) -> None:
    ws.views.sheetView[0].showGridLines = True

    ws["A1"] = "BẢNG KÊ CHI TIẾT HÓA ĐƠN CHUẨN (TÁCH TIỀN SAU THUẾ TỪNG MẶT HÀNG)"
    ws["A1"].font = _FONT_TITLE
    ws["A2"] = (
        f"Tổng số hóa đơn: {len(invoices)} | "
        f"Tổng số dòng hàng: {sum(len(inv.items) for inv in invoices)}"
    )
    ws["A2"].font = _FONT_SUBTITLE

    headers = [
        "STT",
        "Ký hiệu HĐ",
        "Số HĐ",
        "Ngày HĐ",
        "Nhà cung cấp (Bên bán)",
        "MST Bên bán",
        "Tên hàng hóa, dịch vụ",
        "Số lô",
        "Hạn sử dụng",
        "ĐVT",
        "Số lượng",
        "Đơn giá (trước thuế)",
        "Thành tiền (trước thuế)",
        "Thuế suất",
        "Tiền thuế GTGT",
        "Thành tiền sau thuế GTGT",
        "Đơn giá sau thuế (1 ĐVT)",
    ]

    header_row = 4
    for col_idx, title in enumerate(headers, start=1):
        cell = ws.cell(row=header_row, column=col_idx, value=title)
        cell.font = _FONT_HEADER
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = _DARK_BORDER
    ws.row_dimensions[header_row].height = 32

    row_num = header_row + 1
    global_stt = 0
    first_data_row = row_num

    for inv in invoices:
        for item in inv.items:
            global_stt += 1
            vals = [
                global_stt,
                inv.serial,
                inv.invoice_number,
                inv.invoice_date,
                inv.seller.name,
                inv.seller.tax_code,
                item.name,
                item.lot_number,
                item.expiry_date,
                item.unit,
                item.quantity,
                item.unit_price,
                item.amount_before_tax,
                item.tax_rate,
                item.vat_amount,
                f"=M{row_num}+O{row_num}",
                f"=IF(K{row_num}>0, P{row_num}/K{row_num}, 0)",
            ]
            for col_idx, val in enumerate(vals, start=1):
                c = ws.cell(row=row_num, column=col_idx, value=val)
                c.font = _FONT_CELL
                c.border = _THIN_BORDER
                if global_stt % 2 == 0:
                    c.fill = _ZEBRA_FILL

                if col_idx in (1, 2, 3, 4, 6, 8, 9, 10, 14):
                    c.alignment = Alignment(horizontal="center", vertical="center")
                elif col_idx in (11, 12, 13, 15, 16, 17):
                    c.alignment = Alignment(horizontal="right", vertical="center")
                    if col_idx in (11, 12, 17):
                        c.number_format = "#,##0.##"
                    else:
                        c.number_format = "#,##0"
                else:
                    c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            ws.row_dimensions[row_num].height = 22
            row_num += 1

    # Totals row
    last_data_row = row_num - 1
    if last_data_row >= first_data_row:
        ws.cell(row=row_num, column=7, value="TỔNG CỘNG").font = _FONT_BOLD
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=row_num, column=col_idx)
            c.fill = _TOTAL_FILL
            c.border = _DARK_BORDER
            c.font = _FONT_BOLD

        for col_idx, col_letter in ((11, "K"), (13, "M"), (15, "O"), (16, "P")):
            c = ws.cell(
                row=row_num,
                column=col_idx,
                value=f"=SUM({col_letter}{first_data_row}:{col_letter}{last_data_row})",
            )
            c.alignment = Alignment(horizontal="right", vertical="center")
            c.number_format = "#,##0.##" if col_idx == 11 else "#,##0"
        ws.row_dimensions[row_num].height = 24

    ws.freeze_panes = "A5"
    _auto_fit_columns(ws)
    ws.column_dimensions["A"].width = 6
    ws.column_dimensions["G"].width = 36
    ws.column_dimensions["E"].width = 30


def _build_summary_sheet(ws, invoices: Sequence[StandardInvoice]) -> None:
    ws["A1"] = "TỔNG HỢP HÓA ĐƠN THEO THUẾ SUẤT GTGT"
    ws["A1"].font = _FONT_TITLE

    headers = [
        "STT",
        "Tên file gốc",
        "Ký hiệu",
        "Số hóa đơn",
        "Ngày hóa đơn",
        "Nhà cung cấp",
        "MST Bên bán",
        "Đơn vị mua",
        "Tiền KCT",
        "Tiền 0%",
        "Tiền 5%",
        "Tiền 8%",
        "Tiền 10%",
        "Tổng tiền trước thuế",
        "Tổng tiền thuế GTGT",
        "Tổng giá trị thanh toán",
        "Số tiền viết bằng chữ",
    ]
    header_row = 3
    for col_idx, title in enumerate(headers, start=1):
        c = ws.cell(row=header_row, column=col_idx, value=title)
        c.font = _FONT_HEADER
        c.fill = _HEADER_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = _DARK_BORDER
    ws.row_dimensions[header_row].height = 30

    row_num = header_row + 1
    for idx, inv in enumerate(invoices, start=1):
        by_rate = {row.tax_rate_key: row.amount_before_tax for row in inv.tax_breakdown}
        vals = [
            idx,
            inv.source_filename,
            inv.serial,
            inv.invoice_number,
            inv.invoice_date,
            inv.seller.name,
            inv.seller.tax_code,
            inv.buyer.name,
            by_rate.get("KCT", 0.0),
            by_rate.get("0%", 0.0),
            by_rate.get("5%", 0.0),
            by_rate.get("8%", 0.0),
            by_rate.get("10%", 0.0),
            inv.total_before_tax,
            inv.total_vat,
            inv.total_after_tax,
            inv.amount_in_words,
        ]
        for col_idx, val in enumerate(vals, start=1):
            c = ws.cell(row=row_num, column=col_idx, value=val)
            c.font = _FONT_CELL
            c.border = _THIN_BORDER
            if 9 <= col_idx <= 16:
                c.alignment = Alignment(horizontal="right", vertical="center")
                c.number_format = "#,##0"
            elif col_idx in (1, 3, 4, 5, 7):
                c.alignment = Alignment(horizontal="center", vertical="center")
            else:
                c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        ws.row_dimensions[row_num].height = 22
        row_num += 1

    if invoices:
        first_r = header_row + 1
        last_r = row_num - 1
        ws.cell(row=row_num, column=6, value="TỔNG CỘNG").font = _FONT_BOLD
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=row_num, column=col_idx)
            c.fill = _TOTAL_FILL
            c.border = _DARK_BORDER
            c.font = _FONT_BOLD
        for col_idx in range(9, 17):
            col_l = get_column_letter(col_idx)
            c = ws.cell(
                row=row_num, column=col_idx, value=f"=SUM({col_l}{first_r}:{col_l}{last_r})"
            )
            c.alignment = Alignment(horizontal="right", vertical="center")
            c.number_format = "#,##0"

    ws.freeze_panes = "A4"
    _auto_fit_columns(ws)
    ws.column_dimensions["A"].width = 6
    ws.column_dimensions["Q"].width = 45


def _build_individual_invoice_sheet(ws, inv: StandardInvoice) -> None:
    """Build a single-invoice sheet matching the exact layout of hóa đơn chuẩn.pdf + Đơn giá sau thuế."""
    ws["A1"] = inv.seller.name or "ĐƠN VỊ BÁN HÀNG"
    ws["A1"].font = Font(name="Arial", size=12, bold=True, color="1E3A8A")
    ws["A2"] = f"MST: {inv.seller.tax_code} | Địa chỉ: {inv.seller.address}"
    ws["A2"].font = _FONT_SUBTITLE

    ws["A4"] = "HÓA ĐƠN GIÁ TRỊ GIA TĂNG (Bản chuẩn hóa)"
    ws["A4"].font = Font(name="Arial", size=13, bold=True, color="B91C1C")
    ws["A5"] = (
        f"Ký hiệu: {inv.serial}  |  Số: {inv.invoice_number}  |  "
        f"Ngày: {inv.invoice_date}  |  Mã CQT: {inv.cqt_code}"
    )
    ws["A5"].font = _FONT_BOLD

    ws["A6"] = f"Đơn vị mua: {inv.buyer.name}  |  MST: {inv.buyer.tax_code}"
    ws["A7"] = f"Địa chỉ: {inv.buyer.address}  |  HTTT: {inv.buyer.payment_method}"

    headers = [
        "STT",
        "Tên hàng hóa, dịch vụ",
        "Số lô",
        "Hạn sử dụng",
        "ĐVT",
        "Số lượng",
        "Đơn giá",
        "Thành tiền",
        "Thuế suất",
        "Tiền thuế GTGT",
        "Thành tiền sau thuế GTGT",
        "Đơn giá sau thuế",
    ]
    sub_headers = ["A", "B", "C", "D", "E", "1", "2", "3=1x2", "4", "5=3x4", "6=5+3", "7=6/1"]

    h_row = 9
    for col_idx, h in enumerate(headers, start=1):
        c = ws.cell(row=h_row, column=col_idx, value=h)
        c.font = _FONT_HEADER
        c.fill = _HEADER_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        c.border = _DARK_BORDER
        sc = ws.cell(row=h_row + 1, column=col_idx, value=sub_headers[col_idx - 1])
        sc.font = _FONT_BOLD
        sc.fill = _SUBHEADER_FILL
        sc.alignment = Alignment(horizontal="center", vertical="center")
        sc.border = _THIN_BORDER

    ws.row_dimensions[h_row].height = 28
    r = h_row + 2
    first_r = r

    for item in inv.items:
        row_vals = [
            item.stt,
            item.name,
            item.lot_number,
            item.expiry_date,
            item.unit,
            item.quantity,
            item.unit_price,
            item.amount_before_tax,
            item.tax_rate,
            item.vat_amount,
            f"=H{r}+J{r}",
            f"=IF(F{r}>0, K{r}/F{r}, 0)",
        ]
        for col_idx, v in enumerate(row_vals, start=1):
            c = ws.cell(row=r, column=col_idx, value=v)
            c.font = _FONT_CELL
            c.border = _THIN_BORDER
            if col_idx in (1, 3, 4, 5, 9):
                c.alignment = Alignment(horizontal="center", vertical="center")
            elif col_idx in (6, 7, 8, 10, 11, 12):
                c.alignment = Alignment(horizontal="right", vertical="center")
                c.number_format = "#,##0.##" if col_idx in (6, 7, 12) else "#,##0"
            else:
                c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        r += 1

    # Tax breakdown block
    r += 1
    ws.cell(row=r, column=2, value="Tổng hợp (General)").font = _FONT_BOLD
    ws.cell(row=r, column=8, value="Thành tiền").font = _FONT_BOLD
    ws.cell(row=r, column=10, value="Tiền thuế").font = _FONT_BOLD
    ws.cell(row=r, column=11, value="Giá trị thanh toán").font = _FONT_BOLD
    r += 1

    for brow in inv.tax_breakdown:
        ws.cell(row=r, column=2, value=brow.label).font = _FONT_CELL
        for col_idx, val in (
            (8, brow.amount_before_tax),
            (10, brow.vat_amount),
            (11, brow.amount_after_tax),
        ):
            c = ws.cell(row=r, column=col_idx, value=val)
            c.font = _FONT_CELL
            c.number_format = "#,##0"
            c.alignment = Alignment(horizontal="right", vertical="center")
        r += 1

    ws.cell(row=r, column=2, value="Tổng cộng (Total amount)").font = _FONT_BOLD
    for col_idx, val in (
        (8, inv.total_before_tax),
        (10, inv.total_vat),
        (11, inv.total_after_tax),
    ):
        c = ws.cell(row=r, column=col_idx, value=val)
        c.font = _FONT_BOLD
        c.fill = _TOTAL_FILL
        c.number_format = "#,##0"
        c.alignment = Alignment(horizontal="right", vertical="center")
    r += 1
    ws.cell(row=r, column=2, value=f"Số tiền viết bằng chữ: {inv.amount_in_words}").font = Font(
        name="Arial", size=10, italic=True, bold=True
    )

    _auto_fit_columns(ws)
    ws.column_dimensions["A"].width = 6
    ws.column_dimensions["B"].width = 36
