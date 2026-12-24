from __future__ import annotations

import re
from html.parser import HTMLParser
from typing import Optional

from app.models import InvoiceItem, StandardInvoice
from app.normalizer import normalize_invoice
from app.number_utils import parse_tax_rate, parse_vn_number


_EN_THOUSANDS_RE = re.compile(r"^-?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")


def _parse_table_number(raw: object, default: float = 0.0) -> float:
    """Parse number from web/Excel tables, treating '660,000' as 660000."""
    if raw is None:
        return default
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).strip()
    if not s:
        return default
    cleaned = re.sub(r"[^\d.,\-]", "", s)
    if _EN_THOUSANDS_RE.match(cleaned):
        try:
            return float(cleaned.replace(",", ""))
        except ValueError:
            pass
    return parse_vn_number(s, default)


class _TableHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._in_table = False
        self._in_row = False
        self._in_cell = False
        self._current_table: list[list[str]] = []
        self._current_row: list[str] = []
        self._current_cell: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t == "table":
            self._in_table = True
            self._current_table = []
        elif t == "tr" and self._in_table:
            self._in_row = True
            self._current_row = []
        elif t in ("td", "th") and self._in_row:
            self._in_cell = True
            self._current_cell = []
        elif t in ("br", "p", "div", "li") and self._in_cell:
            self._current_cell.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._in_cell:
            self._in_cell = False
            text = "".join(self._current_cell).strip()
            self._current_row.append(text)
        elif t == "tr" and self._in_row:
            self._in_row = False
            if any(c.strip() for c in self._current_row):
                self._current_table.append(self._current_row)
        elif t == "table" and self._in_table:
            self._in_table = False
            if self._current_table:
                self.tables.append(self._current_table)

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._current_cell.append(data)


def _clean_product_name(cell_text: str) -> str:
    """Take the main product name line, ignoring POS sub-labels like 'Mặc định' or SKU."""
    lines = [ln.strip() for ln in cell_text.splitlines() if ln.strip()]
    if not lines:
        return ""
    return lines[0]


def _is_numeric_like(s: str) -> bool:
    s = s.strip()
    if not s:
        return False
    return bool(re.match(r"^-?[\d.,\s]+%?$", s))


def _map_header_columns(header: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for idx, col in enumerate(header):
        c = " ".join(col.lower().split())
        if c in ("stt", "tt", "#"):
            mapping["stt"] = idx
        elif any(k in c for k in ("tên sản phẩm", "tên hàng", "hàng hóa", "sản phẩm", "diễn giải", "mặt hàng")):
            mapping["name"] = idx
        elif any(k in c for k in ("đvt", "đơn vị", "unit")):
            mapping["unit"] = idx
        elif any(k in c for k in ("số lượng", "sl", "qty")):
            mapping["quantity"] = idx
        elif "đơn giá" in c or "giá bán" in c or "price" in c:
            mapping["unit_price"] = idx
        elif "chiết khấu" in c or "giảm giá" in c or "ck" == c:
            mapping["discount"] = idx
        elif "thuế suất" in c or "vat" == c or "thuế" == c:
            mapping["tax_rate"] = idx
        elif "thành tiền" in c or "tổng tiền" in c or "total" in c:
            mapping["amount"] = idx
    return mapping


def _rows_to_items(rows: list[list[str]]) -> list[InvoiceItem]:
    if not rows:
        return []

    header_map = _map_header_columns(rows[0])
    data_rows = rows[1:] if "name" in header_map or "amount" in header_map or "quantity" in header_map else rows

    items: list[InvoiceItem] = []
    for r_idx, row in enumerate(data_rows, start=1):
        cells = [c.strip() for c in row]
        if not any(cells):
            continue

        joined_lower = " ".join(cells).lower()
        if any(k in joined_lower for k in ("tổng cộng", "cộng tiền", "total amount")):
            continue

        if "name" in header_map and header_map["name"] < len(cells):
            name = _clean_product_name(cells[header_map["name"]])
            if not name:
                continue
            unit = (
                cells[header_map["unit"]]
                if "unit" in header_map and header_map["unit"] < len(cells)
                else ""
            )
            qty = (
                _parse_table_number(cells[header_map["quantity"]], 1.0)
                if "quantity" in header_map and header_map["quantity"] < len(cells)
                else 1.0
            )
            unit_price = (
                _parse_table_number(cells[header_map["unit_price"]], 0.0)
                if "unit_price" in header_map and header_map["unit_price"] < len(cells)
                else 0.0
            )
            discount = (
                _parse_table_number(cells[header_map["discount"]], 0.0)
                if "discount" in header_map and header_map["discount"] < len(cells)
                else 0.0
            )
            amount = (
                _parse_table_number(cells[header_map["amount"]], 0.0)
                if "amount" in header_map and header_map["amount"] < len(cells)
                else 0.0
            )
            raw_rate = (
                cells[header_map["tax_rate"]]
                if "tax_rate" in header_map and header_map["tax_rate"] < len(cells)
                else ""
            )
            rate_label, _ = parse_tax_rate(raw_rate) if raw_rate else ("", None)
        else:
            # Heuristic row parsing when header row wasn't copied
            non_empty = [c for c in cells if c]
            if not non_empty:
                continue
            text_candidates = [c for c in non_empty if not _is_numeric_like(c)]
            if not text_candidates:
                continue
            name_cell = max(text_candidates, key=len)
            name_idx = cells.index(name_cell)
            name = _clean_product_name(name_cell)
            if not name:
                continue

            trailing_nums = [
                _parse_table_number(c, 0.0)
                for c in cells[name_idx + 1 :]
                if _is_numeric_like(c)
            ]
            if not trailing_nums:
                continue

            unit = ""
            discount = 0.0
            rate_label = ""
            if len(trailing_nums) >= 4:
                qty, unit_price, discount, amount = (
                    trailing_nums[0],
                    trailing_nums[1],
                    trailing_nums[2],
                    trailing_nums[-1],
                )
            elif len(trailing_nums) == 3:
                qty, unit_price, amount = trailing_nums[0], trailing_nums[1], trailing_nums[2]
            elif len(trailing_nums) == 2:
                qty, amount = trailing_nums[0], trailing_nums[1]
                unit_price = round(amount / qty, 4) if qty > 0 else 0.0
            else:
                qty = 1.0
                amount = trailing_nums[0]
                unit_price = amount

        if amount == 0.0 and qty > 0 and unit_price > 0:
            amount = round(qty * unit_price - discount)

        items.append(
            InvoiceItem(
                stt=len(items) + 1,
                name=name,
                unit=unit,
                quantity=qty,
                unit_price=unit_price,
                discount_amount=discount,
                tax_rate=rate_label,
                amount_after_tax=amount,
            )
        )

    return items


def parse_clipboard_table(html: str = "", text: str = "") -> StandardInvoice:
    """Parse pasted HTML table or tab-separated text from POS/web/Excel into a normalized invoice."""
    items: list[InvoiceItem] = []

    if html and "<table" in html.lower():
        parser = _TableHTMLParser()
        parser.feed(html)
        for tbl in parser.tables:
            parsed = _rows_to_items(tbl)
            if parsed:
                items = parsed
                break

    if not items and text:
        lines = [ln for ln in text.splitlines() if ln.strip()]
        tab_rows = [ln.split("\t") for ln in lines if "\t" in ln]
        if tab_rows:
            items = _rows_to_items(tab_rows)

    inv = StandardInvoice(
        source_filename="bang-dan-truc-tiep",
        source_type="manual",
        supplier_template="clipboard_table",
        prices_include_vat=True,
        items=items,
    )
    if not items:
        inv.warnings.append(
            "Không nhận diện được dòng hàng hóa từ nội dung vừa dán. "
            "Hãy bôi đen cả bảng sản phẩm trên web/Excel rồi bấm Ctrl+V, hoặc bấm '+ Thêm / Sửa dòng'."
        )
    return normalize_invoice(inv)
