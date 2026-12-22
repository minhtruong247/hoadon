from __future__ import annotations

import math
import re
from typing import Optional


def parse_vn_number(value: object, default: float = 0.0) -> float:
    """Parse Vietnamese or international formatted number strings into float.

    Examples:
        "3.000" -> 3000.0
        "8.200,00" -> 8200.0
        "24.600.000" -> 24600000.0
        "12,5" -> 12.5
        "1,230,000.50" -> 1230000.5
        "8200.50" -> 8200.5
    """
    if value is None:
        return default
    if isinstance(value, (int, float)):
        if math.isnan(value) or math.isinf(value):
            return default
        return float(value)

    s = str(value).strip()
    if not s:
        return default

    # Remove currency symbols, spaces, non-numeric noise except . , -
    s = re.sub(r"[^\d.,\-]", "", s)
    if not s or s == "-":
        return default

    neg = s.startswith("-")
    if neg:
        s = s[1:]

    has_dot = "." in s
    has_comma = "," in s

    if has_dot and has_comma:
        # Whichever appears last is the decimal separator
        last_dot = s.rfind(".")
        last_comma = s.rfind(",")
        if last_comma > last_dot:
            # Vietnamese format: 8.200,00
            s = s.replace(".", "").replace(",", ".")
        else:
            # English format: 8,200.00
            s = s.replace(",", "")
    elif has_comma:
        parts = s.split(",")
        # If multiple commas, or single comma with exactly 3 trailing digits and leading != "0"
        if len(parts) > 2:
            s = s.replace(",", "")
        elif len(parts) == 2 and len(parts[1]) == 3 and len(parts[0]) >= 1 and parts[0] != "0":
            # Ambiguous like "3,000" vs "1,250" - in Vietnamese invoices comma is usually decimal,
            # unless used as English thousands separator. If 3 digits and >=1000 context, check:
            # Usually VN invoices use dot for thousands; comma is decimal (e.g. "1,500" kg or "2,5").
            # Wait: XML often uses English format without thousands, whereas PDF uses VN format.
            # If someone writes "1,234" in English CSV, it's 1234; in VN PDF it's 1.234.
            # Treat comma followed by !=3 digits as decimal; if 3 digits, treat as decimal in VN style
            # EXCEPT when leading is 1-3 digits and looks like English thousands? Wait:
            # In Vietnamese e-invoices (VNPT/MISA), decimals like quantity 3.000 use dot, decimals use comma.
            # So single comma -> decimal!
            s = s.replace(",", ".")
        else:
            s = s.replace(",", ".")
    elif has_dot:
        parts = s.split(".")
        if len(parts) > 2:
            # Multiple dots: definitely thousands separator (e.g. 24.600.000)
            s = s.replace(".", "")
        elif len(parts) == 2:
            # Single dot: "3.000" (VN thousands) vs "8200.50" (XML decimal) vs "3.5" (XML decimal)
            if len(parts[1]) == 3 and parts[0] != "0":
                # In VN invoices, "3.000", "24.600", "1.230" are thousands!
                # Wait: XML decimal numbers like "10.5" or "8200.00" have 1 or 2 digits, or "0.125" starts with "0".
                s = s.replace(".", "")
            # Otherwise keep dot as decimal point (e.g. "8200.00", "0.5", "12.50")

    try:
        val = float(s)
        return -val if neg else val
    except ValueError:
        return default


def format_vn_number(value: float, decimals: Optional[int] = None) -> str:
    """Format a float into Vietnamese style (dot thousands, comma decimals).

    If decimals is None, strips unnecessary trailing zeros (up to 4 decimal places)
    except when explicitly requested (e.g. decimals=2 for unit prices).
    """
    if value is None or math.isnan(value) or math.isinf(value):
        return "0"

    if decimals is None:
        # Round to 4 decimals and trim trailing zeros
        rounded = round(float(value), 4)
        if abs(rounded - round(rounded)) < 1e-6:
            int_val = int(round(rounded))
            return f"{int_val:,}".replace(",", ".")
        text = f"{rounded:.4f}".rstrip("0").rstrip(".")
        int_part, dec_part = text.split(".")
        int_fmt = f"{int(int_part):,}".replace(",", ".")
        return f"{int_fmt},{dec_part}"
    elif decimals == 0:
        int_val = int(round(float(value)))
        return f"{int_val:,}".replace(",", ".")
    else:
        fmt = f"{float(value):,.{decimals}f}"
        # Swap , and .
        return fmt.replace(",", "_").replace(".", ",").replace("_", ".")


def parse_tax_rate(raw: object) -> tuple[str, Optional[float]]:
    """Normalize a tax rate string to canonical label and numeric ratio.

    Returns:
        (label, ratio) where ratio is None for KCT (non-VAT), else 0.0, 0.05, 0.08, 0.10, etc.
    """
    if raw is None:
        return "0%", 0.0

    s = str(raw).strip().upper()
    if not s:
        return "0%", 0.0

    if any(k in s for k in ("KCT", "KHÔNG CHỊU", "KHONG CHIU", "NON-VAT", "NON VAT", "KKKNT")):
        return "KCT", None

    # Extract number
    m = re.search(r"(-?\d+(?:[.,]\d+)?)", s)
    if not m:
        return "0%", 0.0

    num = parse_vn_number(m.group(1), 0.0)
    if num < 0:
        return "KCT", None
    if 0 < num < 1:
        # e.g. 0.05 -> 5%
        pct = num * 100
    else:
        pct = num

    if abs(pct - round(pct)) < 1e-6:
        pct_int = int(round(pct))
        return f"{pct_int}%", pct_int / 100.0
    return f"{pct:g}%", pct / 100.0


_VN_DIGITS = ["không", "một", "hai", "ba", "bốn", "năm", "sáu", "bảy", "tám", "chín"]


def _read_three_digits(num: int, full: bool) -> str:
    hundreds = num // 100
    tens = (num % 100) // 10
    ones = num % 10
    parts: list[str] = []

    if hundreds > 0 or full:
        parts.append(f"{_VN_DIGITS[hundreds]} trăm")
        if tens == 0 and ones > 0:
            parts.append("lẻ")

    if tens > 1:
        parts.append(f"{_VN_DIGITS[tens]} mươi")
        if ones == 1:
            parts.append("mốt")
        elif ones == 5:
            parts.append("lăm")
        elif ones > 0:
            parts.append(_VN_DIGITS[ones])
    elif tens == 1:
        parts.append("mười")
        if ones == 5:
            parts.append("lăm")
        elif ones > 0:
            parts.append(_VN_DIGITS[ones])
    elif ones > 0:
        parts.append(_VN_DIGITS[ones])

    return " ".join(parts)


def number_to_vietnamese_words(amount: float) -> str:
    """Convert an integer VND amount into standard Vietnamese invoice words."""
    n = int(round(amount))
    if n == 0:
        return "Không đồng chẵn."

    neg = n < 0
    n = abs(n)

    units = ["", "nghìn", "triệu", "tỷ", "nghìn tỷ", "triệu tỷ"]
    groups: list[int] = []
    while n > 0:
        groups.append(n % 1000)
        n //= 1000

    words: list[str] = []
    for i in range(len(groups) - 1, -1, -1):
        g = groups[i]
        if g == 0:
            continue
        full = i < len(groups) - 1
        part = _read_three_digits(g, full)
        unit = units[i] if i < len(units) else ""
        if unit:
            words.append(f"{part} {unit}")
        else:
            words.append(part)

    sentence = " ".join(words).strip()
    if neg:
        sentence = "âm " + sentence
    sentence = sentence[0].upper() + sentence[1:] + " đồng chẵn."
    return sentence
