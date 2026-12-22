from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
from typing import Optional

from app.models import InvoiceItem, PartyInfo, StandardInvoice
from app.normalizer import normalize_invoice
from app.number_utils import parse_tax_rate, parse_vn_number


def _strip_ns(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _norm_key(s: str) -> str:
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _find_text(elem: Optional[ET.Element], *names: str) -> str:
    if elem is None:
        return ""
    wanted = set(names)
    for child in elem.iter():
        if _strip_ns(child.tag) in wanted and child.text and child.text.strip():
            return child.text.strip()
    return ""


def _direct_text(elem: Optional[ET.Element], *names: str) -> str:
    if elem is None:
        return ""
    wanted = set(names)
    for child in elem:
        if _strip_ns(child.tag) in wanted and child.text and child.text.strip():
            return child.text.strip()
    return ""


def _find_child(elem: Optional[ET.Element], name: str) -> Optional[ET.Element]:
    if elem is None:
        return None
    for child in elem.iter():
        if _strip_ns(child.tag) == name:
            return child
    return None


def _format_xml_date(raw: str) -> str:
    raw = raw.strip()
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", raw)
    if m:
        return f"{int(m.group(3)):02d}/{int(m.group(2)):02d}/{m.group(1)}"
    return raw


def _extract_ttkhac(elem: Optional[ET.Element]) -> dict[str, str]:
    """Extract custom fields from <TTKhac><TTin><TTruong>...</TTruong><DLieu>...</DLieu></TTin>."""
    out: dict[str, str] = {}
    if elem is None:
        return out
    for node in elem.iter():
        if _strip_ns(node.tag) == "TTin":
            field = _direct_text(node, "TTruong", "FieldName", "Name")
            val = _direct_text(node, "DLieu", "Value", "Data")
            if field and val:
                out[_norm_key(field)] = val
    return out


_LOT_KEYS = ("solo", "lotno", "losx", "malo", "batchno", "lo", "lot", "solohang")
_EXP_KEYS = ("hansd", "hsd", "hansudung", "handung", "expdate", "ngayhh", "ngayhethan", "han")
_VAT_KEYS = ("tthue", "tienthue", "tienthuegtgt", "vatamount", "thuegtgt", "vat")
_AFTER_TAX_KEYS = (
    "tgtttbso",
    "thanhtiensauthue",
    "ttiensauthue",
    "thanhtiencothue",
    "totalamount",
    "tongtien",
    "sauthue",
)


def _pick_dict(d: dict[str, str], keys: tuple[str, ...]) -> str:
    for k in keys:
        if k in d and d[k]:
            return d[k]
    for dk, dv in d.items():
        for k in keys:
            if k in dk and dv:
                return dv
    return ""


def parse_xml_invoice(xml_bytes: bytes, filename: str = "") -> StandardInvoice:
    """Parse Vietnamese e-invoice XML (TT78/ND123 and TT32 formats)."""
    text = xml_bytes.decode("utf-8-sig", errors="replace").strip()
    root = ET.fromstring(text)
    root_name = _strip_ns(root.tag)

    # Check whether TT78 (<HDon>/<DLHDon>) or legacy TT32 (<Invoice>/<Inv>)
    dlhdon = _find_child(root, "DLHDon")
    if dlhdon is not None or root_name == "HDon":
        return _parse_tt78(root, dlhdon if dlhdon is not None else root, filename)

    return _parse_tt32(root, filename)


def _parse_tt78(root: ET.Element, dlhdon: ET.Element, filename: str) -> StandardInvoice:
    ttchung = _find_child(dlhdon, "TTChung")
    ndhdon = _find_child(dlhdon, "NDHDon")
    nban = _find_child(ndhdon, "NBan")
    nmua = _find_child(ndhdon, "NMua")
    ttoan = _find_child(ndhdon, "TToan")

    khmshdon = _direct_text(ttchung, "KHMSHDon")
    khhdon = _direct_text(ttchung, "KHHDon")
    serial = f"{khmshdon}{khhdon}"
    invoice_number = _direct_text(ttchung, "SHDon")
    invoice_date = _format_xml_date(_direct_text(ttchung, "NLap"))
    cqt_code = _find_text(root, "MCCQT")

    global_extra = _extract_ttkhac(ttchung)
    global_extra.update(_extract_ttkhac(dlhdon))
    lookup_code = _pick_dict(global_extra, ("matracuu", "lookupcode", "macode", "sohoadon"))
    lookup_url = _pick_dict(global_extra, ("linktracuu", "urltracuu", "website", "tracuu"))

    seller = PartyInfo(
        name=_direct_text(nban, "Ten"),
        tax_code=_direct_text(nban, "MST"),
        address=_direct_text(nban, "DChi"),
        phone=_direct_text(nban, "SDThoai"),
        email=_direct_text(nban, "DCTDTu"),
        website=_direct_text(nban, "Website"),
    )

    buyer = PartyInfo(
        buyer_person=_direct_text(nmua, "HVTNMHang"),
        name=_direct_text(nmua, "Ten"),
        tax_code=_direct_text(nmua, "MST"),
        address=_direct_text(nmua, "DChi"),
        unit_code=_direct_text(nmua, "MDVQHNSach", "MKQNSach"),
        id_card=_direct_text(nmua, "CCCDan"),
        passport=_direct_text(nmua, "HChieu"),
        payment_method=_direct_text(ttchung, "HTTToan"),
    )

    # Infer invoice-level tax rate if TToan has a single LTSuat
    inferred_rate = None
    if ttoan is not None:
        rates_found: list[str] = []
        for lts in ttoan.iter():
            if _strip_ns(lts.tag) == "LTSuat":
                ts = _direct_text(lts, "TSuat")
                if ts:
                    rates_found.append(ts)
        if len(rates_found) == 1:
            inferred_rate = rates_found[0]

    items: list[InvoiceItem] = []
    dshhdvu = _find_child(ndhdon, "DSHHDVu")
    if dshhdvu is not None:
        for idx, hhdvu in enumerate(dshhdvu, start=1):
            if _strip_ns(hhdvu.tag) != "HHDVu":
                continue
            extra = _extract_ttkhac(hhdvu)
            stt = int(parse_vn_number(_direct_text(hhdvu, "STT"), idx))
            name = _direct_text(hhdvu, "THHDVu")
            unit = _direct_text(hhdvu, "DVTinh")
            qty = parse_vn_number(_direct_text(hhdvu, "SLuong"), 0.0)
            unit_price = parse_vn_number(_direct_text(hhdvu, "DGia"), 0.0)
            discount = parse_vn_number(_direct_text(hhdvu, "STCKhau"), 0.0)
            amount_before = parse_vn_number(_direct_text(hhdvu, "ThTien"), 0.0)
            raw_ts = _direct_text(hhdvu, "TSuat")
            rate_label, _ = parse_tax_rate(raw_ts) if raw_ts else ("", None)

            lot = _direct_text(hhdvu, "SoLo", "LoSX") or _pick_dict(extra, _LOT_KEYS)
            exp = _format_xml_date(
                _direct_text(hhdvu, "HanSD", "HSD", "HanSuDung") or _pick_dict(extra, _EXP_KEYS)
            )
            vat_str = _direct_text(hhdvu, "TThue", "TienThue") or _pick_dict(extra, _VAT_KEYS)
            after_str = _direct_text(hhdvu, "TgTTTBSo", "TTienSauThue") or _pick_dict(
                extra, _AFTER_TAX_KEYS
            )

            items.append(
                InvoiceItem(
                    stt=stt,
                    name=name,
                    lot_number=lot,
                    expiry_date=exp,
                    unit=unit,
                    quantity=qty,
                    unit_price=unit_price,
                    amount_before_tax=amount_before,
                    tax_rate=rate_label,
                    vat_amount=parse_vn_number(vat_str, 0.0),
                    amount_after_tax=parse_vn_number(after_str, 0.0),
                    discount_amount=discount,
                )
            )

    stated_before = parse_vn_number(_direct_text(ttoan, "TgTCThue"), 0.0)
    stated_vat = parse_vn_number(_direct_text(ttoan, "TgTThue"), 0.0)
    stated_after = parse_vn_number(_direct_text(ttoan, "TgTTTBSo"), 0.0)

    inv = StandardInvoice(
        source_filename=filename,
        source_type="xml",
        supplier_template="xml_tt78",
        serial=serial,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        cqt_code=cqt_code,
        lookup_code=lookup_code,
        lookup_url=lookup_url,
        seller=seller,
        buyer=buyer,
        items=items,
    )

    return normalize_invoice(
        inv,
        default_tax_rate=inferred_rate,
        stated_total_before_tax=stated_before if stated_before > 0 else None,
        stated_total_vat=stated_vat if stated_vat > 0 else None,
        stated_total_after_tax=stated_after if stated_after > 0 else None,
    )


def _parse_tt32(root: ET.Element, filename: str) -> StandardInvoice:
    inv_node = _find_child(root, "InvoiceData") or _find_child(root, "Inv") or root
    serial = _find_text(inv_node, "Serial", "Pattern")
    serial_p = _find_text(inv_node, "Pattern")
    serial_s = _find_text(inv_node, "Serial")
    if serial_p and serial_s and serial_p != serial_s:
        serial = f"{serial_p} - {serial_s}"

    invoice_number = _find_text(inv_node, "InvoiceNo", "No")
    invoice_date = _format_xml_date(_find_text(inv_node, "ArisingDate", "InvoiceDate"))

    seller = PartyInfo(
        name=_find_text(inv_node, "ComName", "SellerName"),
        tax_code=_find_text(inv_node, "ComTaxCode", "SellerTaxCode"),
        address=_find_text(inv_node, "ComAddress", "SellerAddress"),
        phone=_find_text(inv_node, "ComPhone"),
    )
    buyer = PartyInfo(
        buyer_person=_find_text(inv_node, "Buyer"),
        name=_find_text(inv_node, "CusName", "BuyerName"),
        tax_code=_find_text(inv_node, "CusTaxCode", "BuyerTaxCode"),
        address=_find_text(inv_node, "CusAddress", "BuyerAddress"),
        payment_method=_find_text(inv_node, "PaymentMethod"),
    )

    inferred_rate = _find_text(inv_node, "VATRate")
    items: list[InvoiceItem] = []
    products = _find_child(inv_node, "Products")
    if products is not None:
        for idx, prod in enumerate(products, start=1):
            if _strip_ns(prod.tag) != "Product":
                continue
            rate_str = _direct_text(prod, "VATRate") or inferred_rate
            rate_label, _ = parse_tax_rate(rate_str) if rate_str else ("", None)
            items.append(
                InvoiceItem(
                    stt=idx,
                    name=_direct_text(prod, "ProdName"),
                    lot_number=_direct_text(prod, "LotNo", "SoLo", "Extra1"),
                    expiry_date=_format_xml_date(
                        _direct_text(prod, "ExpDate", "HanSD", "Extra2")
                    ),
                    unit=_direct_text(prod, "ProdUnit"),
                    quantity=parse_vn_number(_direct_text(prod, "ProdQuantity"), 0.0),
                    unit_price=parse_vn_number(_direct_text(prod, "ProdPrice"), 0.0),
                    amount_before_tax=parse_vn_number(_direct_text(prod, "Total"), 0.0),
                    tax_rate=rate_label,
                    vat_amount=parse_vn_number(_direct_text(prod, "VATAmount"), 0.0),
                    amount_after_tax=parse_vn_number(_direct_text(prod, "Amount"), 0.0),
                )
            )

    stated_before = parse_vn_number(_find_text(inv_node, "Total"), 0.0)
    stated_vat = parse_vn_number(_find_text(inv_node, "VATAmount"), 0.0)
    stated_after = parse_vn_number(_find_text(inv_node, "Amount"), 0.0)

    inv = StandardInvoice(
        source_filename=filename,
        source_type="xml",
        supplier_template="xml_tt32",
        serial=serial,
        invoice_number=invoice_number,
        invoice_date=invoice_date,
        seller=seller,
        buyer=buyer,
        items=items,
    )

    return normalize_invoice(
        inv,
        default_tax_rate=inferred_rate or None,
        stated_total_before_tax=stated_before if stated_before > 0 else None,
        stated_total_vat=stated_vat if stated_vat > 0 else None,
        stated_total_after_tax=stated_after if stated_after > 0 else None,
    )
