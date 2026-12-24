from app.models import InvoiceItem, PartyInfo, StandardInvoice
from app.normalizer import normalize_invoice
from app.number_utils import (
    format_vn_number,
    number_to_vietnamese_words,
    parse_tax_rate,
    parse_vn_number,
)


def test_parse_vn_numbers():
    assert parse_vn_number("3.000") == 3000.0
    assert parse_vn_number("8.200,00") == 8200.0
    assert parse_vn_number("24.600.000") == 24600000.0
    assert parse_vn_number("12,5") == 12.5
    assert parse_vn_number("1,230,000.50") == 1230000.5


def test_format_vn_number():
    assert format_vn_number(3000) == "3.000"
    assert format_vn_number(8200, 2) == "8.200,00"
    assert format_vn_number(24600000, 0) == "24.600.000"


def test_number_to_vietnamese_words():
    assert (
        number_to_vietnamese_words(25830000)
        == "Hai mươi lăm triệu tám trăm ba mươi nghìn đồng chẵn."
    )
    assert number_to_vietnamese_words(0) == "Không đồng chẵn."


def test_parse_tax_rate():
    assert parse_tax_rate("5 %") == ("5%", 0.05)
    assert parse_tax_rate("8%") == ("8%", 0.08)
    assert parse_tax_rate("KCT") == ("KCT", None)
    assert parse_tax_rate("Không chịu thuế") == ("KCT", None)


def test_split_vat_and_post_tax_unit_price():
    # Supplier invoice only provided pre-tax quantity, unit price, amount and summary VAT 8%
    inv = StandardInvoice(
        seller=PartyInfo(name="NCC ABC", tax_code="0101234567"),
        items=[
            InvoiceItem(
                stt=1,
                name="Thuốc nhỏ mắt XYZ (Lô: L001, HSD: 12/2027)",
                unit="Lọ",
                quantity=100,
                unit_price=50000,
                amount_before_tax=5000000,
                tax_rate="",
            ),
            InvoiceItem(
                stt=2,
                name="Nước muối sinh lý",
                lot_number="NM99",
                expiry_date="01/05/2028",
                unit="Chai",
                quantity=3,
                unit_price=10000,
                amount_before_tax=30000,
                tax_rate="",
            ),
        ],
    )
    norm = normalize_invoice(inv, default_tax_rate="8%")
    assert norm.items[0].lot_number == "L001"
    assert norm.items[0].expiry_date == "12/2027"
    assert norm.items[0].tax_rate == "8%"
    assert norm.items[0].vat_amount == 400000.0
    assert norm.items[0].amount_after_tax == 5400000.0
    assert norm.items[0].unit_price_after_tax == 54000.0

    assert norm.items[1].vat_amount == 2400.0
    assert norm.items[1].amount_after_tax == 32400.0
    assert norm.items[1].unit_price_after_tax == 10800.0
    assert norm.total_after_tax == 5432400.0


def test_reverse_split_when_prices_include_vat():
    inv = StandardInvoice(
        prices_include_vat=True,
        items=[
            InvoiceItem(
                stt=1,
                name="Vật tư y tế",
                unit="Hộp",
                quantity=10,
                unit_price=110000,
                tax_rate="10%",
            )
        ],
    )
    norm = normalize_invoice(inv)
    assert norm.items[0].amount_after_tax == 1100000.0
    assert norm.items[0].amount_before_tax == 1000000.0
    assert norm.items[0].vat_amount == 100000.0
    assert norm.items[0].unit_price == 100000.0
    assert norm.items[0].unit_price_after_tax == 110000.0


def test_default_tax_by_product_name_and_after_tax_split():
    inv = StandardInvoice(
        prices_include_vat=True,
        items=[
            InvoiceItem(
                stt=1,
                name="Tròng kính SV 1.56 HMC+0.75-1.50",
                quantity=1,
                unit_price=125000,
                amount_after_tax=125000,
                tax_rate="",
            ),
            InvoiceItem(
                stt=2,
                name="Tròng kính SV 1.56 HMC+0.50-1.00",
                quantity=1,
                unit_price=125000,
                amount_after_tax=125000,
                tax_rate="",
            ),
            InvoiceItem(
                stt=3,
                name="Gọng kính trẻ em plastic hiệu Exfash EF422032 C5 45",
                quantity=1,
                unit_price=660000,
                amount_after_tax=660000,
                tax_rate="",
            ),
        ],
    )
    norm = normalize_invoice(inv)
    assert norm.items[0].tax_rate == "5%"
    assert norm.items[0].amount_before_tax == 119048.0
    assert norm.items[0].vat_amount == 5952.0
    assert norm.items[0].amount_after_tax == 125000.0

    assert norm.items[1].tax_rate == "5%"
    assert norm.items[1].amount_before_tax == 119048.0
    assert norm.items[1].vat_amount == 5952.0

    assert norm.items[2].tax_rate == "8%"
    assert norm.items[2].amount_before_tax == 611111.0
    assert norm.items[2].vat_amount == 48889.0
    assert norm.items[2].amount_after_tax == 660000.0
    assert norm.total_after_tax == 910000.0


def test_auto_optical_default_tax_mode():
    inv = StandardInvoice(
        prices_include_vat=True,
        items=[
            InvoiceItem(
                stt=1,
                name="Tròng kính chống ánh sáng xanh",
                quantity=1,
                amount_after_tax=105000,
                tax_rate="10%",
            ),
            InvoiceItem(
                stt=2,
                name="Hộp đựng kính",
                quantity=1,
                amount_after_tax=108000,
                tax_rate="0%",
            ),
        ],
    )
    norm = normalize_invoice(inv, default_tax_rate="AUTO_OPTICAL")
    assert norm.items[0].tax_rate == "5%"
    assert norm.items[0].amount_before_tax == 100000.0
    assert norm.items[0].vat_amount == 5000.0

    assert norm.items[1].tax_rate == "8%"
    assert norm.items[1].amount_before_tax == 100000.0
    assert norm.items[1].vat_amount == 8000.0


def test_ocr_json_to_invoice_infers_tax_inclusive_when_no_vat_info():
    from app.parsers.ocr_parser import _json_to_invoice

    data = {
        "prices_include_vat": False,
        "items": [
            {
                "stt": 1,
                "name": "Tròng kính SV 1.56 HMC+0.75-1.50",
                "quantity": 1,
                "unit_price": 125000,
                "amount_after_tax": 125000,
                "tax_rate": "",
                "vat_amount": 0,
            },
            {
                "stt": 2,
                "name": "Gọng kính trẻ em plastic hiệu Exfash EF422032 C5 45",
                "quantity": 1,
                "unit_price": 660000,
                "amount_after_tax": 660000,
                "tax_rate": "",
                "vat_amount": 0,
            },
        ],
    }
    inv = _json_to_invoice(data, filename="pos.jpg", source_type="image", preview_b64=None)
    assert inv.prices_include_vat is True
    assert inv.items[0].tax_rate == "5%"
    assert inv.items[0].amount_before_tax == 119048.0
    assert inv.items[1].tax_rate == "8%"
    assert inv.items[1].amount_before_tax == 611111.0
