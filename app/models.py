from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


class PartyInfo(BaseModel):
    name: str = ""
    tax_code: str = ""
    address: str = ""
    phone: str = ""
    hotline: str = ""
    email: str = ""
    website: str = ""
    buyer_person: str = ""
    unit_code: str = ""
    id_card: str = ""
    passport: str = ""
    payment_method: str = ""


class InvoiceItem(BaseModel):
    stt: int = 1
    name: str = ""
    lot_number: str = ""          # Số lô
    expiry_date: str = ""         # Hạn sử dụng
    unit: str = ""                # ĐVT
    quantity: float = 0.0         # Số lượng
    unit_price: float = 0.0       # Đơn giá (trước thuế)
    amount_before_tax: float = 0.0  # Thành tiền (trước thuế)
    tax_rate: str = "0%"          # Thuế suất ("0%", "5%", "8%", "10%", "KCT")
    vat_amount: float = 0.0       # Tiền thuế GTGT
    amount_after_tax: float = 0.0 # Thành tiền sau thuế GTGT
    unit_price_after_tax: float = 0.0  # Đơn giá sau thuế (Thành tiền sau thuế / Số lượng)
    discount_amount: float = 0.0  # Chiết khấu (nếu có)
    note: str = ""


class TaxBreakdownRow(BaseModel):
    label: str
    tax_rate_key: str             # "KCT", "0%", "5%", "8%", "10%"
    amount_before_tax: float = 0.0
    vat_amount: float = 0.0
    amount_after_tax: float = 0.0


class StandardInvoice(BaseModel):
    id: str = ""
    source_filename: str = ""
    source_type: Literal["xml", "pdf", "image", "manual"] = "pdf"
    supplier_template: str = "generic"

    title: str = "HÓA ĐƠN GIÁ TRỊ GIA TĂNG"
    subtitle: str = "(Bản thể hiện của hóa đơn điện tử)"
    serial: str = ""              # Ký hiệu: 1C26TNP
    invoice_number: str = ""      # Số: 00006008
    invoice_date: str = ""        # DD/MM/YYYY
    cqt_code: str = ""            # Mã CQT
    lookup_code: str = ""         # Mã tra cứu
    lookup_url: str = ""          # Website tra cứu

    seller: PartyInfo = Field(default_factory=PartyInfo)
    buyer: PartyInfo = Field(default_factory=PartyInfo)

    prices_include_vat: bool = False
    items: list[InvoiceItem] = Field(default_factory=list)
    tax_breakdown: list[TaxBreakdownRow] = Field(default_factory=list)

    total_before_tax: float = 0.0
    total_vat: float = 0.0
    total_after_tax: float = 0.0
    amount_in_words: str = ""

    signed_by: str = ""
    signed_date: str = ""
    warnings: list[str] = Field(default_factory=list)
    preview_image_base64: Optional[str] = None
