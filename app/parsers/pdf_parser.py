from __future__ import annotations

import base64
import io
import re
import unicodedata
from typing import Any, Optional

import pymupdf as fitz  # PyMuPDF
import pdfplumber

from app.models import InvoiceItem, PartyInfo, StandardInvoice
from app.normalizer import normalize_invoice
from app.number_utils import parse_tax_rate, parse_vn_number


def _strip_accents(s: str) -> str:
    s = s.replace("đ", "d").replace("Đ", "D")
    s = unicodedata.normalize("NFD", s)
    return "".join(ch for ch in s if unicodedata.category(ch) != "Mn")


def _norm_header(s: str) -> str:
    s = _strip_accents(s or "").lower()
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _classify_column(header_text: str) -> Optional[str]:
    h = _norm_header(header_text)
    if not h:
        return None

    # Ignore pure index label rows like A, B, 1, 2, 3=1x2
    if re.fullmatch(r"[a-z]|[\d=+x*/\-]+", h):
        return None

    if any(k in h for k in ("stt", "so tt", "thu tu")) or h in ("no", "no."):
        return "stt"
    if any(k in h for k in ("so lo", "lo sx", "ma lo", "lot no", "batch")) or re.search(r"\blot\b", h):
        return "lot"
    if any(k in h for k in ("han su dung", "han dung", "hsd", "exp date", "expiry")):
        return "expiry"
    # Check "ma hang" / "ma hh" / "ma sp" BEFORE "hang hoa" so "Mã hàng hóa" is not misclassified as "name"
    if any(k in h for k in ("ma hang", "ma hh", "ma sp", "ma vat tu", "ma vt", "ma so hang", "item code", "sku")):
        return "code"
    if any(
        k in h
        for k in (
            "ten hang",
            "hang hoa",
            "dich vu",
            "ten san pham",
            "ten sp",
            "ten vat tu",
            "ten thuoc",
            "dien giai",
            "noi dung",
            "mat hang",
            "ten hh",
            "description",
        )
    ):
        return "name"
    if any(k in h for k in ("don vi tinh", "dvt", "d.v.t", "unit")):
        return "unit"
    if any(k in h for k in ("so luong", "s.luong", "sl", "qty", "quantity")):
        if h == "sl" or len(h) > 2:
            return "quantity"
    if "don gia" in h and ("sau thue" in h or "co thue" in h):
        return "unit_price_after_tax"
    if "don gia" in h or "price" in h:
        return "unit_price"
    if any(k in h for k in ("chiet khau", "tien ck", "discount")):
        return "discount"
    if any(k in h for k in ("thue suat", "% thue", "% gtgt", "vat rate", "tsuat", "vat %")):
        return "tax_rate"
    if any(k in h for k in ("tien thue", "thue gtgt", "vat amount", "tien vat")):
        if "sau thue" in h or "thanh tien" in h:
            return "amount_after_tax"
        return "vat_amount"
    # Check pre-tax totals BEFORE generic "tong tien"
    if ("truoc thue" in h or "chua thue" in h) and any(
        k in h for k in ("thanh tien", "tong tien", "tien hang", "amount", "total")
    ):
        return "amount_before_tax"
    if any(k in h for k in ("sau thue", "co thue", "thanh toan", "tong tien")):
        return "amount_after_tax"
    if any(k in h for k in ("thanh tien", "tien hang", "amount")):
        return "amount_before_tax"
    return None


def _is_sub_header_row(cells: list[str]) -> bool:
    non_empty = [c.strip() for c in cells if c and c.strip()]
    if not non_empty:
        return False
    # Numeric / letter index row: (A) (B) (1) (2) (3=1x2)
    idx_matches = sum(
        1
        for c in non_empty
        if re.fullmatch(r"\(?[A-Za-z]\)?|\(?\d+(?:\s*=\s*[\d\sxX+\-*/]+)?\)?", c.strip())
    )
    if idx_matches >= max(3, int(len(non_empty) * 0.6)):
        return True
    # Bilingual English sub-header row: (No.) (Description) (Unit) (Quantity) (Price) (Amount)
    eng_tokens = (
        "no", "description", "unit", "qty", "quantity", "price", "amount",
        "vat", "rate", "total", "lot", "exp", "expiry", "goods", "service",
    )
    joined = _strip_accents(" ".join(non_empty)).lower()
    if "(" in joined and sum(1 for k in eng_tokens if re.search(rf"\b{k}\b", joined)) >= 3:
        return True
    return False


def _is_summary_row(row_text: str) -> bool:
    norm = _strip_accents(row_text).lower()
    keywords = (
        "tong hop",
        "tong cong",
        "cong tien",
        "tong tien khong chiu",
        "tong tien chiu thue",
        "so tien viet bang chu",
        "tien thue gtgt",
        "thue suat gtgt",
        "tong thanh toan",
        "chiet khau thuong mai",
        "nguoi mua hang",
        "nguoi ban hang",
    )
    return any(k in norm for k in keywords)


def _table_has_collapsed_rows(raw_table: list[list[Optional[str]]]) -> bool:
    """Detect when pdfplumber merged multiple item rows into one cell separated by newlines."""
    for row in raw_table:
        if not row:
            continue
        first_non_empty = next(((c or "").strip() for c in row if (c or "").strip()), "")
        if "\n" not in first_non_empty:
            continue
        lines = [ln.strip() for ln in first_non_empty.splitlines() if ln.strip()]
        if len(lines) >= 2 and all(re.fullmatch(r"\d{1,3}", ln) for ln in lines):
            return True
    return False


def _extract_tables_with_ys(pdf_bytes: bytes) -> tuple[list[list[list[str]]], list[list[float]]]:
    tables: list[list[list[str]]] = []
    row_ys_list: list[list[float]] = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            settings = {
                "vertical_strategy": "lines",
                "horizontal_strategy": "lines",
                "snap_tolerance": 4,
                "join_tolerance": 4,
            }
            found = page.find_tables(table_settings=settings)
            raw_tables = [ft.extract() for ft in found] if found else []

            if not raw_tables or any(_table_has_collapsed_rows(t) for t in raw_tables):
                alt_settings = {
                    "vertical_strategy": "lines",
                    "horizontal_strategy": "text",
                    "snap_tolerance": 4,
                    "join_tolerance": 4,
                }
                alt_found = page.find_tables(table_settings=alt_settings)
                alt_tables = [ft.extract() for ft in alt_found] if alt_found else []
                if alt_tables and not any(_table_has_collapsed_rows(t) for t in alt_tables):
                    found, raw_tables = alt_found, alt_tables
                elif not raw_tables:
                    fb_settings = {
                        "vertical_strategy": "text",
                        "horizontal_strategy": "text",
                        "snap_tolerance": 4,
                    }
                    found = page.find_tables(table_settings=fb_settings)
                    raw_tables = [ft.extract() for ft in found] if found else []

            for ft, t in zip(found or [], raw_tables or []):
                cleaned: list[list[str]] = []
                ys: list[float] = []
                for r_idx, row in enumerate(t or []):
                    if not row:
                        continue
                    cleaned.append([(c or "").replace("\n", " ").strip() for c in row])
                    if r_idx < len(ft.rows) and ft.rows[r_idx].bbox:
                        bbox = ft.rows[r_idx].bbox
                        ys.append((bbox[1] + bbox[3]) / 2.0)
                    else:
                        ys.append(float(r_idx))
                if cleaned:
                    tables.append(cleaned)
                    row_ys_list.append(ys)
    return tables, row_ys_list


def _extract_tables_from_pdf(pdf_bytes: bytes) -> list[list[list[str]]]:
    tables, _ = _extract_tables_with_ys(pdf_bytes)
    return tables


def _parse_items_from_tables(
    tables: list[list[list[str]]],
    row_ys_list: Optional[list[list[float]]] = None,
) -> list[InvoiceItem]:
    items: list[InvoiceItem] = []
    col_map: dict[int, str] = {}

    for t_idx, table in enumerate(tables):
        row_ys = row_ys_list[t_idx] if row_ys_list and t_idx < len(row_ys_list) else []
        raw_records: list[dict[str, Any]] = []
        i = 0
        while i < len(table):
            row = table[i]
            row_joined = " ".join(c for c in row if c)

            # Check if this row is a table header (also try combining with next row for 2-line headers)
            candidate_map: dict[int, str] = {}
            for col_idx, cell in enumerate(row):
                role = _classify_column(cell)
                if role:
                    candidate_map[col_idx] = role

            consumed_next = False
            if (len(candidate_map) < 4 or "name" not in candidate_map.values()) and i + 1 < len(table):
                next_row = table[i + 1]
                if not _is_sub_header_row(next_row) and not any(
                    re.fullmatch(r"\d+", (c or "").strip()) for c in next_row[:2]
                ):
                    merged_map: dict[int, str] = {}
                    for col_idx in range(max(len(row), len(next_row))):
                        c1 = row[col_idx] if col_idx < len(row) else ""
                        c2 = next_row[col_idx] if col_idx < len(next_row) else ""
                        role = _classify_column(f"{c1} {c2}".strip())
                        if role:
                            merged_map[col_idx] = role
                    if len(merged_map) >= 4 and "name" in merged_map.values():
                        candidate_map = merged_map
                        consumed_next = True

            # Sometimes header spans 2 rows (e.g. "Số lô" / "Hạn sử dụng" or "(A) (B)...")
            if len(candidate_map) >= 4 and "name" in candidate_map.values():
                if raw_records:
                    items.extend(_group_records_into_items(raw_records, [], 0.0))
                    raw_records = []
                col_map = candidate_map
                i += 2 if consumed_next else 1
                while i < len(table) and (not any(c.strip() for c in table[i]) or _is_sub_header_row(table[i])):
                    i += 1
                continue

            if not col_map:
                i += 1
                continue

            if _is_summary_row(row_joined):
                # Reached invoice footer/summary section inside the same grid
                break

            if not row_joined.strip():
                i += 1
                continue

            if _is_sub_header_row(row):
                i += 1
                continue

            # Extract mapped fields
            fields: dict[str, str] = {}
            for col_idx, role in col_map.items():
                if col_idx < len(row):
                    val = row[col_idx].strip()
                    if val:
                        fields[role] = val

            name = fields.get("name", "").strip()
            stt_raw = fields.get("stt", "").strip()
            qty_raw = fields.get("quantity", "").strip()
            price_raw = fields.get("unit_price", "").strip()
            amt_raw = fields.get("amount_before_tax", "").strip()
            after_raw = fields.get("amount_after_tax", "").strip()
            row_y = row_ys[i] if i < len(row_ys) else float(i)

            # Guard against collapsed multi-row STT like "1 2 3 4"
            if stt_raw and re.fullmatch(r"\d+(?:\s+\d+)+", stt_raw):
                i += 1
                continue

            is_anchor = bool(
                (stt_raw and re.fullmatch(r"\d+", stt_raw) and (name or amt_raw or price_raw or qty_raw))
                or (not stt_raw and (amt_raw or qty_raw or price_raw))
            )
            if not is_anchor:
                if name or fields.get("lot") or fields.get("expiry"):
                    if not re.match(r"^\([a-zA-Z0-9\s.,=xX+\-*/]+\)$", name):
                        raw_records.append({"y": row_y, "fields": fields, "is_anchor": False})
                i += 1
                continue

            raw_records.append({"y": row_y, "fields": fields, "is_anchor": True})
            i += 1

        if raw_records:
            items.extend(_group_records_into_items(raw_records, [], 0.0))

    return items


def _split_line_into_spans(line_sorted: list[tuple[Any, ...]]) -> tuple[list[list[tuple[Any, ...]]], bool]:
    """Split a sorted line of PDF words into column spans.

    Returns (spans, is_tight_spaced) where is_tight_spaced is True when columns
    are separated by multiple spaces rather than wide geometric gaps (>= 14pt).
    """
    if not line_sorted:
        return [], False
    line_h = max((w[3] - w[1]) for w in line_sorted) or 10.0
    small_cap = min(line_h * 0.45, 5.0)
    gaps = [
        line_sorted[i][0] - line_sorted[i - 1][2]
        for i in range(1, len(line_sorted))
        if line_sorted[i][0] > line_sorted[i - 1][2]
    ]
    small_gaps = [g for g in gaps if g <= small_cap]
    if small_gaps:
        base_gap = sorted(small_gaps)[len(small_gaps) // 2]
        threshold = min(14.0, max(base_gap * 1.8, 5.5))
    else:
        threshold = 14.0

    spans: list[list[tuple[Any, ...]]] = []
    max_col_gap = 0.0
    for w in line_sorted:
        if not spans:
            spans.append([w])
        else:
            gap = w[0] - spans[-1][-1][2]
            if gap > threshold:
                max_col_gap = max(max_col_gap, gap)
                spans.append([w])
            else:
                spans[-1].append(w)

    is_tight_spaced = len(spans) > 1 and max_col_gap < 14.0
    return spans, is_tight_spaced


def _cluster_positions(vals: list[float], tol: float = 3.5) -> list[float]:
    if not vals:
        return []
    vals_sorted = sorted(vals)
    clusters: list[list[float]] = [[vals_sorted[0]]]
    for v in vals_sorted[1:]:
        if v - clusters[-1][-1] <= tol:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [sum(c) / len(c) for c in clusters]


def _extract_table_vertical_xs(page: fitz.Page, header_y: float) -> list[float]:
    """Find physical vertical column boundary X-coordinates from vector lines/rects.

    Also stitches short per-cell vertical border segments drawn row-by-row.
    """
    segments: list[tuple[float, float, float]] = []  # (x, y0, y1)
    try:
        drawings = page.get_drawings()
    except Exception:
        return []

    for d in drawings:
        for item in d.get("items") or []:
            kind = item[0]
            if kind == "l":
                p1, p2 = item[1], item[2]
                y0, y1 = min(p1.y, p2.y), max(p1.y, p2.y)
                if abs(p1.x - p2.x) <= 2.0 and (y1 - y0) >= 6.0 and y1 >= header_y - 25.0:
                    segments.append(((p1.x + p2.x) / 2.0, y0, y1))
            elif kind == "re":
                rect = item[1]
                if rect.height >= 6.0 and rect.y1 >= header_y - 25.0:
                    segments.append((rect.x0, rect.y0, rect.y1))
                    segments.append((rect.x1, rect.y0, rect.y1))

    if not segments:
        return []

    # Group by X (tolerance 3.0pt) and merge touching/contiguous vertical intervals (gap <= 8pt)
    segments.sort(key=lambda s: s[0])
    x_groups: list[list[tuple[float, float, float]]] = [[segments[0]]]
    for seg in segments[1:]:
        if seg[0] - x_groups[-1][-1][0] <= 3.0:
            x_groups[-1].append(seg)
        else:
            x_groups.append([seg])

    xs: list[float] = []
    for grp in x_groups:
        spans = sorted((s[1], s[2]) for s in grp)
        merged: list[list[float]] = [[spans[0][0], spans[0][1]]]
        for y0, y1 in spans[1:]:
            if y0 <= merged[-1][1] + 8.0:
                merged[-1][1] = max(merged[-1][1], y1)
            else:
                merged.append([y0, y1])
        if any(
            (my1 - my0) >= 35.0 and my0 <= header_y + 18.0 and my1 >= header_y + 25.0
            for my0, my1 in merged
        ):
            xs.append(sum(s[0] for s in grp) / len(grp))

    clustered = _cluster_positions(xs, tol=3.5)
    # Remove columns narrower than 14pt (decorative double borders) by merging close edges
    filtered: list[float] = []
    for x in clustered:
        if not filtered or (x - filtered[-1]) >= 14.0:
            filtered.append(x)
    return filtered


def _join_wrapped_name(prev: str, nxt: str) -> str:
    prev_s = (prev or "").strip()
    nxt_s = (nxt or "").strip()
    if not prev_s:
        return nxt_s
    if not nxt_s:
        return prev_s
    if prev_s.endswith("-") and nxt_s[:1].isalnum():
        return prev_s + nxt_s
    return f"{prev_s} {nxt_s}"


def _extract_table_horizontal_ys(
    page: fitz.Page, header_y: float, x_left: float, x_right: float
) -> list[float]:
    """Find horizontal row-divider Y-coordinates inside [x_left, x_right] below header_y.

    Handles solid lines, light gray lines, thin filled rects, and dashed/dotted borders.
    """
    table_w = x_right - x_left
    if table_w <= 20.0:
        return []
    try:
        drawings = page.get_drawings()
    except Exception:
        return []

    segments: list[tuple[float, float, float]] = []  # (y, x0, x1)
    for d in drawings:
        for item in d.get("items") or []:
            kind = item[0]
            if kind == "l":
                p1, p2 = item[1], item[2]
                if abs(p1.y - p2.y) <= 2.0:
                    y = (p1.y + p2.y) / 2.0
                    sx0, sx1 = min(p1.x, p2.x), max(p1.x, p2.x)
                    if y > header_y and sx1 >= x_left - 5 and sx0 <= x_right + 5:
                        segments.append((y, max(sx0, x_left), min(sx1, x_right)))
            elif kind == "re":
                rect = item[1]
                if rect.height <= 3.0 and rect.width >= table_w * 0.35:
                    y = (rect.y0 + rect.y1) / 2.0
                    if y > header_y and rect.x1 >= x_left - 5 and rect.x0 <= x_right + 5:
                        segments.append((y, max(rect.x0, x_left), min(rect.x1, x_right)))
                elif rect.height >= 20.0 and rect.width >= table_w * 0.75:
                    # Top/bottom edges of table frame box
                    for ey in (rect.y0, rect.y1):
                        if ey > header_y:
                            segments.append((ey, max(rect.x0, x_left), min(rect.x1, x_right)))

    if not segments:
        return []

    # Group segments by Y (tolerance 2.0pt) and keep rows spanning >= 80% of table width
    segments.sort(key=lambda s: s[0])
    groups: list[list[tuple[float, float, float]]] = [[segments[0]]]
    for seg in segments[1:]:
        if seg[0] - groups[-1][-1][0] <= 2.0:
            groups[-1].append(seg)
        else:
            groups.append([seg])

    ys: list[float] = []
    for grp in groups:
        min_x = min(s[1] for s in grp)
        max_x = max(s[2] for s in grp)
        covered = sum(max(0.0, s[2] - s[1]) for s in grp)
        if (max_x - min_x) >= table_w * 0.8 and (covered >= table_w * 0.2 or len(grp) >= 15):
            ys.append(sum(s[0] for s in grp) / len(grp))

    return _cluster_positions(ys, tol=3.5)


def _group_records_into_items(
    records: list[dict[str, Any]],
    h_ys: list[float],
    header_bottom_y: float,
) -> list[InvoiceItem]:
    """Group per-line column records into InvoiceItems using horizontal dividers or smart anchors."""
    anchors = [r for r in records if r["is_anchor"]]
    if not anchors:
        return []

    def _build_item_from_group(group: list[dict[str, Any]], fallback_stt: int) -> InvoiceItem:
        anchor = next((r for r in group if r["is_anchor"]), group[0])
        af = anchor["fields"]
        name_parts = [r["fields"].get("name", "").strip() for r in group if r["fields"].get("name", "").strip()]
        full_name = ""
        for part in name_parts:
            full_name = _join_wrapped_name(full_name, part)
        code_s = af.get("code", "").strip() or next(
            (r["fields"].get("code", "").strip() for r in group if r["fields"].get("code", "").strip()),
            "",
        )
        if code_s and full_name and code_s not in full_name:
            full_name = f"[{code_s}] {full_name}"
        lot_s = af.get("lot", "").strip() or next(
            (r["fields"].get("lot", "").strip() for r in group if r["fields"].get("lot", "").strip()),
            "",
        )
        exp_s = af.get("expiry", "").strip() or next(
            (r["fields"].get("expiry", "").strip() for r in group if r["fields"].get("expiry", "").strip()),
            "",
        )
        stt_s = af.get("stt", "").strip()
        stt_val = int(stt_s) if stt_s and re.fullmatch(r"\d+", stt_s) else fallback_stt
        rate_s = af.get("tax_rate", "").strip()
        rate_label, _ = parse_tax_rate(rate_s) if rate_s else ("", None)
        return InvoiceItem(
            stt=stt_val,
            name=full_name,
            lot_number=lot_s,
            expiry_date=exp_s,
            unit=af.get("unit", "").strip(),
            quantity=parse_vn_number(af.get("quantity", ""), 0.0),
            unit_price=parse_vn_number(af.get("unit_price", ""), 0.0),
            amount_before_tax=parse_vn_number(af.get("amount_before_tax", ""), 0.0),
            tax_rate=rate_label,
            vat_amount=parse_vn_number(af.get("vat_amount", ""), 0.0),
            amount_after_tax=parse_vn_number(af.get("amount_after_tax", ""), 0.0),
            unit_price_after_tax=parse_vn_number(af.get("unit_price_after_tax", ""), 0.0),
            discount_amount=parse_vn_number(af.get("discount", ""), 0.0),
        )

    # Method 1: Horizontal row-divider bands (if each band has <= 1 anchor)
    dividers = sorted(y for y in h_ys if y >= header_bottom_y - 3.0)
    if len(dividers) >= 2:
        bands: dict[int, list[dict[str, Any]]] = {}
        for rec in records:
            ry = rec["y"]
            b_idx = 0
            for d_y in dividers:
                if ry > d_y:
                    b_idx += 1
                else:
                    break
            bands.setdefault(b_idx, []).append(rec)

        anchor_bands = [g for g in bands.values() if any(r["is_anchor"] for r in g)]
        if anchor_bands and all(sum(1 for r in g if r["is_anchor"]) <= 1 for g in anchor_bands):
            out: list[InvoiceItem] = []
            for b_idx in sorted(bands.keys()):
                grp = bands[b_idx]
                if any(r["is_anchor"] for r in grp):
                    out.append(_build_item_from_group(grp, len(out) + 1))
            if len(out) == len(anchors):
                return out

    # Method 2: Smart alignment-aware anchor grouping (handles bottom, center, and top alignment)
    anchor_indices = [idx for idx, r in enumerate(records) if r["is_anchor"]]
    first_a_y = records[anchor_indices[0]]["y"]
    last_a_y = records[anchor_indices[-1]]["y"]
    orphans = [r for r in records if not r["is_anchor"]]

    has_before_first = any(r["y"] < first_a_y for r in orphans)
    has_after_last = any(r["y"] > last_a_y for r in orphans)
    closer_to_next = False
    for r in orphans:
        ry = r["y"]
        prev_as = [records[i]["y"] for i in anchor_indices if records[i]["y"] <= ry]
        next_as = [records[i]["y"] for i in anchor_indices if records[i]["y"] >= ry]
        if prev_as and next_as:
            if (next_as[0] - ry) < (ry - prev_as[-1]) - 1.5:
                closer_to_next = True
                break

    if not has_after_last and (has_before_first or closer_to_next):
        mode = "bottom"
    elif has_before_first or closer_to_next:
        mode = "center"
    else:
        mode = "top"

    anchor_pos_map = {ai: k for k, ai in enumerate(anchor_indices)}
    groups: list[list[dict[str, Any]]] = [[] for _ in anchor_indices]
    for r_idx, r in enumerate(records):
        ry = r["y"]
        if r["is_anchor"]:
            groups[anchor_pos_map[r_idx]].append(r)
            continue
        if mode == "bottom":
            target = next(
                (k for k, ai in enumerate(anchor_indices) if records[ai]["y"] >= ry),
                len(anchor_indices) - 1,
            )
        elif mode == "top":
            prev_ks = [k for k, ai in enumerate(anchor_indices) if records[ai]["y"] <= ry]
            target = prev_ks[-1] if prev_ks else 0
        else:
            target = min(
                range(len(anchor_indices)),
                key=lambda k: abs(records[anchor_indices[k]]["y"] - ry),
            )
        groups[target].append(r)

    result: list[InvoiceItem] = []
    for k, grp in enumerate(groups):
        grp_sorted = sorted(grp, key=lambda r: r["y"])
        result.append(_build_item_from_group(grp_sorted, k + 1))
    return result


def _is_header_candidate_line(norm: str) -> bool:
    if any(
        k in norm
        for k in (
            "tong cong",
            "cong tien",
            "thue suat gtgt",
            "tong hop",
            "so tien viet bang chu",
            "don vi ban",
            "don vi mua",
            "ma so thue",
        )
    ):
        return False
    hits = sum(
        1
        for k in (
            "ten hang",
            "hang hoa",
            "dich vu",
            "dien giai",
            "noi dung",
            "don vi tinh",
            "dvt",
            "so luong",
            "don gia",
            "thanh tien",
            "thue suat",
            "tien thue",
        )
        if k in norm
    )
    return hits >= 2


def _extract_items_using_vertical_lines(doc: fitz.Document) -> list[InvoiceItem]:
    """Extract items using exact vector vertical column lines + PyMuPDF word positions.

    Fixes centered headers spilling left-aligned product names into STT, dropped outer
    columns (STT / Thanh tien), and vertical-only grids with no horizontal row lines.
    """
    items: list[InvoiceItem] = []
    for page in doc:
        words = page.get_text("words")
        if not words:
            continue

        # Cluster words into visual lines
        words_sorted = sorted(words, key=lambda w: (round(w[1] / 2.5) * 2.5, w[0]))
        lines: list[list[tuple[Any, ...]]] = []
        for w in words_sorted:
            cy = (w[1] + w[3]) / 2.0
            if not lines or abs(cy - ((lines[-1][0][1] + lines[-1][0][3]) / 2.0)) > 4.2:
                lines.append([w])
            else:
                lines[-1].append(w)

        header_idx = -1
        for idx, line in enumerate(lines):
            line_sorted = sorted(line, key=lambda w: w[0])
            norm = _norm_header(" ".join(w[4] for w in line_sorted))
            if _is_header_candidate_line(norm):
                header_idx = idx
                break
        if header_idx < 0:
            continue

        header_y = (lines[header_idx][0][1] + lines[header_idx][0][3]) / 2.0
        v_xs = _extract_table_vertical_xs(page, header_y)
        if len(v_xs) < 5:
            continue

        # Group header lines (handle 2-line Vietnamese + optional bilingual English sub-header)
        header_end_idx = header_idx + 1
        for idx in range(header_idx + 1, min(len(lines), header_idx + 4)):
            line_sorted = sorted(line := lines[idx], key=lambda w: w[0])
            line_y = (line_sorted[0][1] + line_sorted[0][3]) / 2.0
            if line_y - header_y > 38.0:
                break
            tokens = [w[4] for w in line_sorted]
            first_col_words = [
                w[4]
                for w in line_sorted
                if v_xs[0] <= (w[0] + w[2]) / 2.0 <= v_xs[1]
            ]
            first_col_s = "".join(first_col_words).strip()
            line_joined = " ".join(tokens)
            # Stop if this line starts data item 1
            if re.fullmatch(r"\d{1,3}", first_col_s) and len(tokens) >= 3:
                break
            # Stop if we hit a row containing Vietnamese currency amounts like 2.027.778
            if re.search(r"\d{1,3}(?:\.\d{3})+", line_joined):
                break
            if _is_sub_header_row(tokens):
                header_end_idx = idx + 1
                continue
            # Also include wrapped Vietnamese header continuation (e.g. "dịch vụ", "tính")
            if _classify_column(line_joined) or any(
                k in _norm_header(line_joined) for k in ("dich vu", "tinh", "luong", "gia", "tien", "thue", "suat", "dung")
            ):
                header_end_idx = idx + 1
                continue
            break

        # Build column roles from exact vertical line intervals [v_xs[k], v_xs[k+1]]
        col_ranges: list[tuple[str, float, float]] = []
        used_roles: set[str] = set()
        for k in range(len(v_xs) - 1):
            x0, x1 = v_xs[k], v_xs[k + 1]
            col_words: list[str] = []
            for hline in lines[header_idx:header_end_idx]:
                for w in sorted(hline, key=lambda w: w[0]):
                    cx = (w[0] + w[2]) / 2.0
                    if x0 <= cx <= x1:
                        col_words.append(w[4])
            header_text = " ".join(col_words).strip()
            role = _classify_column(header_text)
            if role and role not in used_roles:
                col_ranges.append((role, x0, x1))
                used_roles.add(role)

        if len(col_ranges) < 4 or "name" not in used_roles:
            continue

        # Parse data lines strictly inside exact column boundaries, then group multi-line rows
        header_bottom_y = max(w[3] for hline in lines[header_idx:header_end_idx] for w in hline)
        h_ys = _extract_table_horizontal_ys(page, header_y, v_xs[0], v_xs[-1])

        raw_records: list[dict[str, Any]] = []
        for line in lines[header_end_idx:]:
            line_sorted = sorted(line, key=lambda w: w[0])
            line_text = " ".join(w[4] for w in line_sorted)
            line_ascii_low = _strip_accents(line_text).lower()
            if _is_summary_row(line_text):
                break
            if _is_sub_header_row([w[4] for w in line_sorted]):
                continue
            if re.match(r"^(?:trang|page)\s+\d+\s*/\s*\d+", line_ascii_low):
                continue
            if any(k in line_ascii_low for k in ("ky boi", "duoc ky", "tra cuu tai", "ma tra cuu")):
                break

            row_dict: dict[str, list[str]] = {}
            for w in line_sorted:
                cx = (w[0] + w[2]) / 2.0
                for role, left, right in col_ranges:
                    if left <= cx <= right:
                        row_dict.setdefault(role, []).append(w[4])
                        break

            fields = {r: " ".join(ws).strip() for r, ws in row_dict.items()}
            stt_s = fields.get("stt", "").strip()
            name_s = fields.get("name", "").strip()
            qty_s = fields.get("quantity", "").strip()
            price_s = fields.get("unit_price", "").strip()
            amt_s = fields.get("amount_before_tax", "").strip()
            after_s = fields.get("amount_after_tax", "").strip()
            line_y = sum((w[1] + w[3]) / 2.0 for w in line_sorted) / len(line_sorted)

            is_anchor = bool(
                (stt_s and re.fullmatch(r"\d+", stt_s) and (name_s or amt_s or price_s or qty_s))
                or (not stt_s and name_s and (amt_s or price_s))
            )
            if not is_anchor:
                # Ignore pure parenthetical noise on orphan lines
                if not name_s and not fields.get("lot") and not fields.get("expiry"):
                    continue
                if name_s and re.match(r"^\([a-zA-Z0-9\s.,=xX+\-*/]+\)$", name_s):
                    continue
                if qty_s or price_s or amt_s or after_s:
                    continue

            raw_records.append({"y": line_y, "fields": fields, "is_anchor": is_anchor})

        items.extend(_group_records_into_items(raw_records, h_ys, header_bottom_y))
    return items


def _extract_word_rows_fallback(doc: fitz.Document) -> list[InvoiceItem]:
    """Coordinate-based fallback parser for borderless PDF invoice tables."""
    items: list[InvoiceItem] = []
    for page in doc:
        words = page.get_text("words")  # (x0, y0, x1, y1, word, block, line, word_no)
        if not words:
            continue

        # Cluster words into lines by y0 center
        words_sorted = sorted(words, key=lambda w: (round(w[1] / 3) * 3, w[0]))
        lines: list[list[tuple[Any, ...]]] = []
        for w in words_sorted:
            if not lines or abs(w[1] - lines[-1][0][1]) > 4.5:
                lines.append([w])
            else:
                lines[-1].append(w)

        header_idx = -1
        header_bounds: list[tuple[str, float, float]] = []
        header_tight = False
        header_span_count = 0
        for idx, line in enumerate(lines):
            line_sorted = sorted(line, key=lambda w: w[0])
            line_text = " ".join(w[4] for w in line_sorted)
            norm = _norm_header(line_text)
            if "ten hang" in norm and ("don gia" in norm or "thanh tien" in norm or "so luong" in norm):
                header_idx = idx
                spans, header_tight = _split_line_into_spans(line_sorted)
                header_span_count = len(spans)
                for sp in spans:
                    label = " ".join(w[4] for w in sp)
                    role = _classify_column(label)
                    if role:
                        header_bounds.append((role, sp[0][0], sp[-1][2]))
                break

        if header_idx < 0 or len(header_bounds) < 4:
            continue

        # Sort column bounds left-to-right and widen to midpoints
        header_bounds.sort(key=lambda b: b[1])
        col_ranges: list[tuple[str, float, float]] = []
        for k, (role, x0, x1) in enumerate(header_bounds):
            left = 0.0 if k == 0 else (header_bounds[k - 1][2] + x0) / 2
            right = 9999.0 if k == len(header_bounds) - 1 else (x1 + header_bounds[k + 1][1]) / 2
            col_ranges.append((role, left, right))

        raw_records: list[dict[str, Any]] = []
        for line in lines[header_idx + 1 :]:
            line_sorted = sorted(line, key=lambda w: w[0])
            line_text = " ".join(w[4] for w in line_sorted)
            line_ascii_low = _strip_accents(line_text).lower()
            if _is_summary_row(line_text):
                break
            if _is_sub_header_row([w[4] for w in line_sorted]):
                continue
            if re.match(r"^(?:trang|page)\s+\d+\s*/\s*\d+", line_ascii_low):
                continue
            if any(k in line_ascii_low for k in ("ky boi", "duoc ky", "tra cuu tai", "ma tra cuu")):
                break

            row_dict: dict[str, list[str]] = {}
            data_spans, _ = _split_line_into_spans(line_sorted)
            if header_tight and len(data_spans) == len(header_bounds) == header_span_count:
                for (role, _, _), sp in zip(header_bounds, data_spans):
                    row_dict.setdefault(role, []).extend(w[4] for w in sp)
            else:
                for w in line_sorted:
                    cx = (w[0] + w[2]) / 2
                    for role, left, right in col_ranges:
                        if left <= cx <= right:
                            row_dict.setdefault(role, []).append(w[4])
                            break

            fields = {r: " ".join(ws).strip() for r, ws in row_dict.items()}
            stt_s = fields.get("stt", "").strip()
            name_s = fields.get("name", "").strip()
            qty_s = fields.get("quantity", "").strip()
            price_s = fields.get("unit_price", "").strip()
            amt_s = fields.get("amount_before_tax", "").strip()
            line_y = sum((w[1] + w[3]) / 2.0 for w in line_sorted) / len(line_sorted)

            is_anchor = bool(stt_s and re.fullmatch(r"\d+", stt_s) and (name_s or amt_s or price_s or qty_s))
            if not is_anchor:
                if not name_s and not fields.get("lot") and not fields.get("expiry"):
                    continue
                if name_s and re.match(r"^\([a-zA-Z0-9\s.,=xX+\-*/]+\)$", name_s):
                    continue
                if qty_s or price_s or amt_s:
                    continue
            raw_records.append({"y": line_y, "fields": fields, "is_anchor": is_anchor})

        items.extend(_group_records_into_items(raw_records, [], 0.0))

    return items


def _extract_metadata_from_text(full_text: str) -> dict[str, Any]:
    """Extract seller, buyer, serial, number, date, CQT code, and summary totals from PDF text."""
    lines = [ln.strip() for ln in full_text.splitlines() if ln.strip()]
    joined = "\n".join(lines)
    joined_ascii = _strip_accents(joined)

    # Serial & Number
    serial = ""
    invoice_number = ""
    m_serial = re.search(
        r"Ky\s*hieu\s*(?:\([^)]*\))?\s*[:\-]?\s*([A-Z0-9/\-]{4,15})",
        joined_ascii,
        re.IGNORECASE,
    )
    if m_serial:
        serial = m_serial.group(1).strip()

    m_no = re.search(
        r"(?:So|No)\s*(?:\([^)]*\))?\s*[:\-]?\s*(\d{5,10})",
        joined_ascii,
        re.IGNORECASE,
    )
    if m_no:
        invoice_number = m_no.group(1).strip()

    # Date
    invoice_date = ""
    m_date = re.search(
        r"Ngay\s*(?:\([^)]*\))?\s*(\d{1,2})\s+thang\s*(?:\([^)]*\))?\s*(\d{1,2})\s+nam\s*(?:\([^)]*\))?\s*(\d{4})",
        joined_ascii,
        re.IGNORECASE,
    )
    if m_date:
        invoice_date = (
            f"{int(m_date.group(1)):02d}/{int(m_date.group(2)):02d}/{m_date.group(3)}"
        )

    # CQT & Lookup
    cqt_code = ""
    m_cqt = re.search(
        r"Ma\s*CQT\s*(?:\([^)]*\))?\s*[:\-]?\s*([A-Z0-9]{15,50})",
        joined_ascii,
        re.IGNORECASE,
    )
    if m_cqt:
        cqt_code = m_cqt.group(1).strip()

    lookup_code = ""
    m_lookup = re.search(
        r"Ma\s*tra\s*cuu(?:\s*hoa\s*don)?\s*(?:\([^)]*\))?\s*[:\-]?\s*([A-Za-z0-9_\-]{5,40})",
        joined_ascii,
        re.IGNORECASE,
    )
    if m_lookup:
        lookup_code = m_lookup.group(1).strip()

    lookup_url = ""
    m_url = re.search(r"(https?://[^\s]+)", joined)
    if m_url:
        lookup_url = m_url.group(1).strip()

    # Split Seller and Buyer blocks cleanly (handles both Seller-before-title and Title-before-Seller)
    lines_ascii_low = [_strip_accents(ln).lower() for ln in lines]
    seller_marker_idx = next(
        (
            idx
            for idx, low in enumerate(lines_ascii_low)
            if re.search(r"(?:don vi ban hang|don vi ban|nguoi ban hang|nguoi ban)\b", low)
        ),
        -1,
    )
    buyer_marker_idx = next(
        (
            idx
            for idx, low in enumerate(lines_ascii_low)
            if re.search(r"(?:ho ten nguoi mua|ten don vi|don vi mua)\b", low)
        ),
        -1,
    )
    table_start_idx = next(
        (
            idx
            for idx, low in enumerate(lines_ascii_low)
            if idx >= max(0, buyer_marker_idx)
            and re.search(r"\b(?:stt|ten hang hoa|don vi tinh)\b", low)
        ),
        len(lines),
    )

    if seller_marker_idx >= 0 and buyer_marker_idx > seller_marker_idx:
        seller_lines = lines[seller_marker_idx:buyer_marker_idx]
        buyer_lines = lines[buyer_marker_idx:table_start_idx]
    else:
        split_idx = len(lines)
        for idx, low in enumerate(lines_ascii_low):
            if "hoa don" in low:
                split_idx = idx
                break
        seller_lines = lines[:split_idx]
        buyer_section_end = len(lines)
        for idx in range(split_idx, len(lines)):
            if re.search(r"\b(?:stt|ten hang hoa)\b", lines_ascii_low[idx]):
                buyer_section_end = idx
                break
        buyer_lines = lines[split_idx:buyer_section_end]

    seller = _parse_seller_lines(seller_lines)
    buyer = _parse_buyer_lines(buyer_lines)

    # Stated totals & inferred single tax rate
    stated_before = None
    stated_vat = None
    stated_after = None
    inferred_rate = None

    m_total_row = re.search(
        r"Tong\s*cong\s*(?:\([^)]*\))?\s*[:\-]?\s*([\d.,]+)\s+([\d.,]+)\s+([\d.,]+)",
        joined_ascii,
        re.IGNORECASE,
    )
    if m_total_row:
        stated_before = parse_vn_number(m_total_row.group(1))
        stated_vat = parse_vn_number(m_total_row.group(2))
        stated_after = parse_vn_number(m_total_row.group(3))
    else:
        m_b = re.search(
            r"(?:Cong\s*tien\s*hang|Tong\s*tien\s*hang)\s*(?:\([^)]*\))?\s*[:\-]?\s*([\d.,]+)",
            joined_ascii,
            re.IGNORECASE,
        )
        m_v = re.search(
            r"(?:Tong\s*tien\s*thue|Tien\s*thue\s*GTGT)\s*(?:\([^)]*\))?\s*[:\-]?\s*([\d.,]+)",
            joined_ascii,
            re.IGNORECASE,
        )
        m_a = re.search(
            r"(?:Tong\s*cong\s*tien\s*thanh\s*toan|Tong\s*tien\s*thanh\s*toan)\s*(?:\([^)]*\))?\s*[:\-]?\s*([\d.,]+)",
            joined_ascii,
            re.IGNORECASE,
        )
        if m_b:
            stated_before = parse_vn_number(m_b.group(1))
        if m_v:
            stated_vat = parse_vn_number(m_v.group(1))
        if m_a:
            stated_after = parse_vn_number(m_a.group(1))

    # Infer single rate from "Thuế suất GTGT: 8%"
    m_rate = re.search(
        r"Thue\s*suat\s*(?:GTGT)?\s*(?:\([^)]*\))?\s*[:\-]?\s*(\d{1,2}\s*%)",
        joined_ascii,
        re.IGNORECASE,
    )
    if m_rate:
        inferred_rate = m_rate.group(1).replace(" ", "")

    # Signed by / date
    signed_by = ""
    signed_date = ""
    m_sig = re.search(r"Ký\s*bởi\s*[:\-]?\s*(.+)", joined, re.IGNORECASE)
    if m_sig:
        signed_by = m_sig.group(1).strip()
    m_sdate = re.search(r"Ký\s*ngày\s*[:\-]?\s*(\d{1,2}/\d{1,2}/\d{4})", joined, re.IGNORECASE)
    if m_sdate:
        signed_date = m_sdate.group(1).strip()

    prices_include_vat = bool(
        re.search(r"da\s*bao\s*gom\s*thue\s*GTGT", joined_ascii, re.IGNORECASE)
    )

    return {
        "serial": serial,
        "invoice_number": invoice_number,
        "invoice_date": invoice_date,
        "cqt_code": cqt_code,
        "lookup_code": lookup_code,
        "lookup_url": lookup_url,
        "seller": seller,
        "buyer": buyer,
        "stated_before": stated_before,
        "stated_vat": stated_vat,
        "stated_after": stated_after,
        "inferred_rate": inferred_rate,
        "signed_by": signed_by,
        "signed_date": signed_date,
        "prices_include_vat": prices_include_vat,
    }


def _clean_label_value(line: str, pattern: str) -> str:
    val = re.sub(pattern, "", line, count=1, flags=re.IGNORECASE).strip()
    return val.lstrip(":").strip()


def _parse_seller_lines(lines: list[str]) -> PartyInfo:
    p = PartyInfo()
    skip_prefixes = (
        "phat hanh boi",
        "cung cap boi",
        "phan mem",
        "ma tra cuu",
        "tra cuu tai",
        "ma cqt",
        "ky hieu",
        "so (",
        "ngay ",
        "duoc ky",
        "ky boi",
        "ky ngay",
        "chu ky",
    )
    for ln in lines:
        ln_ascii = _strip_accents(ln)
        low_ascii = ln_ascii.lower()
        up_ascii = ln_ascii.upper()
        low = ln.lower()
        if any(low_ascii.startswith(sp) for sp in skip_prefixes):
            continue
        if any(k in low_ascii for k in ("ky boi", "duoc ky", "chu ky so")):
            continue
        if not p.name and (
            "CONG TY" in up_ascii
            or "DOANH NGHIEP" in up_ascii
            or "HO KINH DOANH" in up_ascii
            or "CHI NHANH" in up_ascii
            or re.search(r"^(?:Don\s*vi\s*ban\s*(?:hang)?|Nguoi\s*ban)\b", ln_ascii, re.IGNORECASE)
        ):
            if (
                re.search(r"^(?:Don\s*vi\s*ban\s*(?:hang)?|Nguoi\s*ban(?:\s*hang)?)\b", ln_ascii, re.IGNORECASE)
                and ":" in ln
            ):
                p.name = ln.split(":", 1)[1].strip()
            else:
                p.name = _clean_label_value(
                    ln,
                    r"^(?:Đơn\s*vị\s*bán\s*(?:hàng)?|Người\s*bán(?:\s*hàng)?)\s*(?:\([^)]*\))?\s*[:\-]?",
                )
        elif re.search(r"Ma\s*so\s*thue|MST", ln_ascii, re.IGNORECASE) and not p.tax_code:
            m = re.search(r"(\d{10}(?:-\d{3})?)", ln)
            if m:
                p.tax_code = m.group(1)
        elif re.search(r"Dia\s*chi|Address", ln_ascii, re.IGNORECASE) and not p.address:
            if ":" in ln:
                p.address = ln.split(":", 1)[1].strip()
            else:
                p.address = _clean_label_value(ln, r"^Địa\s*chỉ\s*(?:\([^)]*\))?\s*[:\-]?")
        elif re.search(r"Điện\s*thoại|Tel|Hotline", ln, re.IGNORECASE):
            m_hot = re.search(r"Hotline\s*[:\-]?\s*([0-9.\-\s]+)", ln, re.IGNORECASE)
            if m_hot:
                p.hotline = m_hot.group(1).strip()
                ln = ln[: m_hot.start()].strip()
            if not p.phone:
                p.phone = _clean_label_value(ln, r"^Điện\s*thoại\s*(?:\([^)]*\))?\s*[:\-]?")
        elif "email" in low and not p.email:
            m_em = re.search(r"([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})", ln)
            if m_em:
                p.email = m_em.group(1)
            m_web = re.search(r"Website\s*[:\-]?\s*([^\s]+)", ln, re.IGNORECASE)
            if m_web:
                p.website = m_web.group(1)
        elif "website" in low and not p.website:
            m_web = re.search(r"Website\s*[:\-]?\s*([^\s]+)", ln, re.IGNORECASE)
            if m_web:
                p.website = m_web.group(1)
    return p


def _parse_buyer_lines(lines: list[str]) -> PartyInfo:
    p = PartyInfo()
    for ln in lines:
        ln_ascii = _strip_accents(ln)
        if re.search(r"Ho\s*ten\s*nguoi\s*mua", ln_ascii, re.IGNORECASE) and not p.buyer_person:
            val = ln.split(":", 1)[1].strip() if ":" in ln else _clean_label_value(
                ln, r"^Họ\s*tên\s*người\s*mua\s*(?:hàng)?\s*(?:\([^)]*\))?\s*[:\-]?"
            )
            p.buyer_person = re.split(r"\s{2,}|\s+(?:CCCD|CMND|Số\s*CCCD|ID\s*Card)\b", val, maxsplit=1)[0].strip()
        if re.search(r"Ten\s*don\s*vi|Don\s*vi\s*mua|Company", ln_ascii, re.IGNORECASE) and not p.name:
            p.name = ln.split(":", 1)[1].strip() if ":" in ln else _clean_label_value(
                ln, r"^(?:Tên\s*đơn\s*vị|Đơn\s*vị\s*mua(?:\s*hàng)?)\s*(?:\([^)]*\))?\s*[:\-]?"
            )
        if re.search(r"Dia\s*chi|Address", ln_ascii, re.IGNORECASE) and not p.address:
            p.address = ln.split(":", 1)[1].strip() if ":" in ln else _clean_label_value(
                ln, r"^Địa\s*chỉ\s*(?:\([^)]*\))?\s*[:\-]?"
            )
        if re.search(r"Ma\s*so\s*thue|MST", ln_ascii, re.IGNORECASE) and not p.tax_code:
            m = re.search(r"(?:Ma\s*so\s*thue|MST)\s*(?:\([^)]*\))?\s*[:\-]?\s*(\d{10}(?:-\d{3})?)", ln_ascii, re.IGNORECASE)
            if not m:
                m = re.search(r"(\d{10}(?:-\d{3})?)", ln_ascii)
            if m:
                p.tax_code = m.group(1)
        if re.search(r"Ma\s*don\s*vi\s*co\s*quan|MDVQHNSach", ln_ascii, re.IGNORECASE) and not p.unit_code:
            p.unit_code = ln.split(":", 1)[1].strip() if ":" in ln else _clean_label_value(
                ln, r"^Mã\s*đơn\s*vị\s*cơ\s*quan\s*ngân\s*sách\s*(?:\([^)]*\))?\s*[:\-]?"
            )
        if re.search(r"Hinh\s*thuc\s*thanh\s*toan|Payment", ln_ascii, re.IGNORECASE) and not p.payment_method:
            m_pm = re.search(
                r"Hình\s*thức\s*thanh\s*toán\s*(?:\([^)]*\))?\s*[:\-]?\s*(.+?)(?=\s+(?:Mã\s*số\s*thuế|MST|Số\s*tài\s*khoản)|$)",
                ln,
                re.IGNORECASE,
            )
            if not m_pm:
                m_pm = re.search(
                    r"Hinh\s*thuc\s*thanh\s*toan\s*(?:\([^)]*\))?\s*[:\-]?\s*(.+?)(?=\s+(?:Ma\s*so\s*thue|MST|So\s*tai\s*khoan)|$)",
                    ln_ascii,
                    re.IGNORECASE,
                )
            if m_pm:
                p.payment_method = m_pm.group(1).strip()
            else:
                p.payment_method = _clean_label_value(
                    ln, r"^Hình\s*thức\s*thanh\s*toán\s*(?:\([^)]*\))?\s*[:\-]?"
                )
    return p


def render_pdf_preview_base64(pdf_bytes: bytes) -> Optional[str]:
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        if len(doc) == 0:
            return None
        pix = doc[0].get_pixmap(dpi=130)
        return base64.b64encode(pix.tobytes("png")).decode("ascii")
    except Exception:
        return None


def parse_pdf_invoice(
    pdf_bytes: bytes,
    filename: str = "",
    gemini_api_key: Optional[str] = None,
) -> StandardInvoice:
    """Parse a PDF supplier invoice (text-based or scanned fallback via OCR/Vision)."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    full_text = "\n".join(page.get_text("text") for page in doc)
    preview_b64 = render_pdf_preview_base64(pdf_bytes)

    # Check if scanned PDF (almost no embedded text)
    if len(full_text.strip()) < 40:
        from app.parsers.ocr_parser import parse_image_or_scanned_pdf

        inv = parse_image_or_scanned_pdf(
            pdf_bytes,
            filename=filename,
            is_pdf=True,
            gemini_api_key=gemini_api_key,
        )
        inv.preview_image_base64 = inv.preview_image_base64 or preview_b64
        return inv

    meta = _extract_metadata_from_text(full_text)
    grid_items = _extract_items_using_vertical_lines(doc)
    tables, row_ys_list = _extract_tables_with_ys(pdf_bytes)
    table_items = _parse_items_from_tables(tables, row_ys_list=row_ys_list)
    word_items = _extract_word_rows_fallback(doc)

    def _score(lst: list[InvoiceItem], priority: int) -> tuple[int, int, int, int, int]:
        valid_amt = sum(1 for it in lst if it.amount_before_tax > 0 or it.amount_after_tax > 0)
        valid_price = sum(1 for it in lst if it.unit_price > 0)
        valid_name = sum(1 for it in lst if len((it.name or "").strip()) >= 3)
        return (valid_amt, valid_price, len(lst), valid_name, priority)

    candidates = [
        ("pdf_grid", grid_items, _score(grid_items, 3)),
        ("pdf_table", table_items, _score(table_items, 2)),
        ("pdf_words", word_items, _score(word_items, 1)),
    ]
    winner_name, items, _ = max(candidates, key=lambda triple: triple[2])

    # If still no items and Gemini Vision key is provided, try Vision extraction
    if not items and gemini_api_key:
        from app.parsers.ocr_parser import parse_image_or_scanned_pdf

        inv = parse_image_or_scanned_pdf(
            pdf_bytes,
            filename=filename,
            is_pdf=True,
            gemini_api_key=gemini_api_key,
        )
        inv.preview_image_base64 = inv.preview_image_base64 or preview_b64
        return inv

    warnings: list[str] = []
    if not items:
        warnings.append(
            "Không tự động tách được bảng hàng hóa từ PDF này. "
            "Bạn có thể nhập Gemini API Key để trích xuất bằng AI Vision hoặc thêm dòng thủ công."
        )

    inv = StandardInvoice(
        source_filename=filename,
        source_type="pdf",
        supplier_template=winner_name if items else "pdf_auto",
        serial=meta["serial"],
        invoice_number=meta["invoice_number"],
        invoice_date=meta["invoice_date"],
        cqt_code=meta["cqt_code"],
        lookup_code=meta["lookup_code"],
        lookup_url=meta["lookup_url"],
        seller=meta["seller"],
        buyer=meta["buyer"],
        prices_include_vat=meta["prices_include_vat"],
        items=items,
        signed_by=meta["signed_by"],
        signed_date=meta["signed_date"],
        warnings=warnings,
        preview_image_base64=preview_b64,
    )

    return normalize_invoice(
        inv,
        default_tax_rate=meta["inferred_rate"],
        stated_total_before_tax=meta["stated_before"],
        stated_total_vat=meta["stated_vat"],
        stated_total_after_tax=meta["stated_after"],
    )
