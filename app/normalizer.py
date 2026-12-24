from __future__ import annotations

import re
from typing import Optional

from app.models import InvoiceItem, StandardInvoice, TaxBreakdownRow
from app.number_utils import number_to_vietnamese_words, parse_tax_rate


_LOT_RE = re.compile(
    r"(?:số\s*lô|lô\s*sx|lô|lot(?:\s*no)?)\s*[:.\-]?\s*([A-Za-z0-9\-_/]+)",
    re.IGNORECASE,
)
_EXP_RE = re.compile(
    r"(?:hạn\s*sử\s*dụng|hạn\s*dùng|hsd|hd|exp(?:\s*date)?)\s*[:.\-]?\s*(\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}|\d{1,2}[/\-.]\d{2,4})",
    re.IGNORECASE,
)


def extract_lot_and_expiry_from_text(text: str) -> tuple[str, str]:
    """Extract lot number and expiry date embedded inside product name/description."""
    if not text:
        return "", ""
    lot = ""
    exp = ""
    m_lot = _LOT_RE.search(text)
    if m_lot:
        lot = m_lot.group(1).strip()
    m_exp = _EXP_RE.search(text)
    if m_exp:
        exp = m_exp.group(1).strip().replace("-", "/")
    return lot, exp


def infer_default_tax_rate_by_name(name: str) -> tuple[str, float]:
    """Return default VAT rate based on product name: 'tròng kính' -> 5%, others -> 8%."""
    lowered = (name or "").strip().lower()
    if "tròng kính" in lowered or "trong kinh" in lowered:
        return "5%", 0.05
    return "8%", 0.08


def normalize_invoice(
    invoice: StandardInvoice,
    default_tax_rate: Optional[str] = None,
    recalculate_vat: bool = False,
    stated_total_before_tax: Optional[float] = None,
    stated_total_vat: Optional[float] = None,
    stated_total_after_tax: Optional[float] = None,
) -> StandardInvoice:
    """Normalize line items, split per-item VAT and post-tax unit price, and build summary."""
    warnings: list[str] = list(invoice.warnings)
    auto_optical_mode = (default_tax_rate or "").strip().upper() == "AUTO_OPTICAL"
    default_label, default_ratio = (
        parse_tax_rate(default_tax_rate)
        if default_tax_rate and not auto_optical_mode
        else ("", None)
    )

    normalized_items: list[InvoiceItem] = []

    for idx, raw_item in enumerate(invoice.items, start=1):
        item = raw_item.model_copy()
        item.stt = idx

        # Extract embedded lot/expiry if missing
        if not item.lot_number or not item.expiry_date:
            emb_lot, emb_exp = extract_lot_and_expiry_from_text(item.name)
            if not item.lot_number and emb_lot:
                item.lot_number = emb_lot
            if not item.expiry_date and emb_exp:
                item.expiry_date = emb_exp

        # Normalize tax rate
        raw_rate_str = (item.tax_rate or "").strip()
        if auto_optical_mode:
            rate_label, rate_ratio = infer_default_tax_rate_by_name(item.name)
        elif not raw_rate_str:
            if default_label:
                rate_label, rate_ratio = default_label, default_ratio
            else:
                rate_label, rate_ratio = infer_default_tax_rate_by_name(item.name)
        else:
            rate_label, rate_ratio = parse_tax_rate(raw_rate_str)

        item.tax_rate = rate_label
        eff_rate = 0.0 if rate_ratio is None else rate_ratio

        qty = float(item.quantity or 0.0)

        if invoice.prices_include_vat:
            # Source prices are tax-inclusive
            gross_total = float(item.amount_after_tax or 0.0)
            if gross_total == 0.0 and qty > 0 and item.unit_price > 0:
                gross_total = round(qty * item.unit_price - item.discount_amount)
            elif gross_total == 0.0 and item.amount_before_tax > 0:
                gross_total = float(item.amount_before_tax)

            if eff_rate > 0:
                pre_tax = round(gross_total / (1.0 + eff_rate))
                vat = gross_total - pre_tax
            else:
                pre_tax = gross_total
                vat = 0.0

            item.amount_before_tax = float(pre_tax)
            item.vat_amount = float(vat)
            item.amount_after_tax = float(gross_total)
            item.unit_price = round(pre_tax / qty, 4) if qty > 0 else float(item.unit_price or 0.0)
            item.unit_price_after_tax = round(gross_total / qty, 4) if qty > 0 else 0.0
        else:
            # Source prices are pre-tax (standard Vietnamese VAT invoice)
            pre_tax = float(item.amount_before_tax or 0.0)
            if pre_tax == 0.0 and qty > 0 and item.unit_price > 0:
                pre_tax = round(qty * item.unit_price - item.discount_amount)
            elif item.unit_price == 0.0 and qty > 0 and pre_tax > 0:
                item.unit_price = round(pre_tax / qty, 4)

            item.amount_before_tax = float(pre_tax)

            if recalculate_vat or (item.vat_amount == 0.0 and eff_rate > 0 and pre_tax > 0):
                # If after-tax was provided and matches pre_tax * (1 + eff_rate), trust it
                if (
                    not recalculate_vat
                    and item.amount_after_tax > pre_tax
                    and abs((item.amount_after_tax - pre_tax) - round(pre_tax * eff_rate)) <= 2
                ):
                    item.vat_amount = float(item.amount_after_tax - pre_tax)
                else:
                    item.vat_amount = float(round(pre_tax * eff_rate))
            elif item.vat_amount == 0.0 and item.amount_after_tax > pre_tax:
                item.vat_amount = float(item.amount_after_tax - pre_tax)

            if recalculate_vat or item.amount_after_tax == 0.0:
                item.amount_after_tax = float(item.amount_before_tax + item.vat_amount)
            else:
                # Verify consistency between pre_tax + vat and amount_after_tax
                expected_after = item.amount_before_tax + item.vat_amount
                if abs(item.amount_after_tax - expected_after) > 2:
                    warnings.append(
                        f"Dòng {idx} ({item.name[:30]}): Thành tiền sau thuế ({item.amount_after_tax:,.0f}) "
                        f"khác Thành tiền + Thuế ({expected_after:,.0f})."
                    )

            item.unit_price_after_tax = (
                round(item.amount_after_tax / qty, 4) if qty > 0 else 0.0
            )

        normalized_items.append(item)

    # Reconcile small VAT rounding difference if stated_total_vat was extracted
    if (
        stated_total_vat is not None
        and stated_total_vat > 0
        and normalized_items
        and not invoice.prices_include_vat
    ):
        calc_vat = sum(it.vat_amount for it in normalized_items)
        diff = round(stated_total_vat - calc_vat)
        if 0 < abs(diff) <= max(5.0, len(normalized_items) * 2.0):
            # Apply rounding adjustment to the item with largest VAT
            taxed = [it for it in normalized_items if it.vat_amount > 0]
            if taxed:
                target = max(taxed, key=lambda x: x.vat_amount)
                target.vat_amount += diff
                target.amount_after_tax = target.amount_before_tax + target.vat_amount
                if target.quantity > 0:
                    target.unit_price_after_tax = round(
                        target.amount_after_tax / target.quantity, 4
                    )

    invoice.items = normalized_items

    # Build standard 5-tier tax breakdown matching hóa đơn chuẩn.pdf
    buckets: dict[str, list[float]] = {
        "KCT": [0.0, 0.0, 0.0],
        "0%": [0.0, 0.0, 0.0],
        "5%": [0.0, 0.0, 0.0],
        "8%": [0.0, 0.0, 0.0],
        "10%": [0.0, 0.0, 0.0],
    }
    extra_buckets: dict[str, list[float]] = {}

    for it in normalized_items:
        key = it.tax_rate or "0%"
        target_map = buckets if key in buckets else extra_buckets
        if key not in target_map:
            target_map[key] = [0.0, 0.0, 0.0]
        target_map[key][0] += it.amount_before_tax
        target_map[key][1] += it.vat_amount
        target_map[key][2] += it.amount_after_tax

    labels = {
        "KCT": "Tổng tiền không chịu thuế GTGT (Total non-VAT)",
        "0%": "Tổng tiền chịu thuế suất 0% (Total VAT)",
        "5%": "Tổng tiền chịu thuế suất 5% (Total VAT)",
        "8%": "Tổng tiền chịu thuế suất 8% (Total VAT)",
        "10%": "Tổng tiền chịu thuế suất 10% (Total VAT)",
    }

    breakdown: list[TaxBreakdownRow] = []
    for k in ("KCT", "0%", "5%", "8%", "10%"):
        amt, vat, tot = buckets[k]
        breakdown.append(
            TaxBreakdownRow(
                label=labels[k],
                tax_rate_key=k,
                amount_before_tax=amt,
                vat_amount=vat,
                amount_after_tax=tot,
            )
        )
    for k, (amt, vat, tot) in extra_buckets.items():
        breakdown.append(
            TaxBreakdownRow(
                label=f"Tổng tiền chịu thuế suất {k} (Total VAT)",
                tax_rate_key=k,
                amount_before_tax=amt,
                vat_amount=vat,
                amount_after_tax=tot,
            )
        )

    invoice.tax_breakdown = breakdown
    invoice.total_before_tax = sum(it.amount_before_tax for it in normalized_items)
    invoice.total_vat = sum(it.vat_amount for it in normalized_items)
    invoice.total_after_tax = sum(it.amount_after_tax for it in normalized_items)
    invoice.amount_in_words = number_to_vietnamese_words(invoice.total_after_tax)

    # Check stated totals vs computed totals
    if stated_total_before_tax is not None and stated_total_before_tax > 0:
        if abs(invoice.total_before_tax - stated_total_before_tax) > 5:
            warnings.append(
                f"Tổng thành tiền trước thuế tính được ({invoice.total_before_tax:,.0f}) "
                f"chênh với tổng trên hóa đơn gốc ({stated_total_before_tax:,.0f})."
            )
    if stated_total_after_tax is not None and stated_total_after_tax > 0:
        if abs(invoice.total_after_tax - stated_total_after_tax) > 5:
            warnings.append(
                f"Tổng tiền thanh toán tính được ({invoice.total_after_tax:,.0f}) "
                f"chênh với tổng trên hóa đơn gốc ({stated_total_after_tax:,.0f})."
            )

    # Deduplicate warnings preserving order
    seen: set[str] = set()
    unique_warnings: list[str] = []
    for w in warnings:
        if w not in seen:
            seen.add(w)
            unique_warnings.append(w)
    invoice.warnings = unique_warnings

    return invoice
