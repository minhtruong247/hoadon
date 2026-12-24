from __future__ import annotations

import base64
import io
import json
import os
import re
import subprocess
import tempfile
import time
from typing import Any, Optional

import pymupdf as fitz
import httpx
from PIL import Image

from app.models import InvoiceItem, PartyInfo, StandardInvoice
from app.normalizer import normalize_invoice
from app.number_utils import parse_tax_rate, parse_vn_number


_VISION_PROMPT = """Bạn là hệ thống trích xuất dữ liệu hóa đơn GTGT Việt Nam cực kỳ chính xác.
Hãy đọc toàn bộ hóa đơn trong ảnh và trả về DUY NHẤT một JSON hợp lệ (không markdown, không giải thích) theo cấu trúc sau:
{
  "serial": "Ký hiệu hóa đơn (ví dụ 1C26TNP)",
  "invoice_number": "Số hóa đơn (ví dụ 00006008)",
  "invoice_date": "DD/MM/YYYY",
  "cqt_code": "Mã CQT nếu có",
  "lookup_code": "Mã tra cứu nếu có",
  "lookup_url": "Website tra cứu nếu có",
  "prices_include_vat": false,
  "seller": {
    "name": "Tên đơn vị bán",
    "tax_code": "MST bên bán",
    "address": "Địa chỉ bên bán",
    "phone": "Số điện thoại",
    "email": "Email",
    "website": "Website"
  },
  "buyer": {
    "buyer_person": "Họ tên người mua hàng",
    "name": "Tên đơn vị mua",
    "tax_code": "MST bên mua",
    "address": "Địa chỉ bên mua",
    "payment_method": "TM/CK hoặc hình thức thanh toán"
  },
  "items": [
    {
      "stt": 1,
      "name": "Tên hàng hóa, dịch vụ",
      "lot_number": "Số lô nếu có, không thì rỗng",
      "expiry_date": "Hạn sử dụng DD/MM/YYYY nếu có",
      "unit": "ĐVT",
      "quantity": 0,
      "unit_price": 0,
      "amount_before_tax": 0,
      "tax_rate": "",
      "vat_amount": 0,
      "amount_after_tax": 0
    }
  ],
  "stated_total_before_tax": 0,
  "stated_total_vat": 0,
  "stated_total_after_tax": 0
}
Lưu ý quan trọng:
- Tất cả các trường số (quantity, unit_price, amount_before_tax, vat_amount, amount_after_tax, stated_total_*) phải là số thuần (dạng float/int trong JSON, ví dụ 24600000 hoặc 8200.5, KHÔNG dùng dấu chấm phân cách hàng nghìn).
- Nếu hóa đơn không ghi cột Thuế suất/Tiền thuế riêng từng dòng mà chỉ ghi ở phần tổng hợp cuối hóa đơn, vẫn trích xuất đầy đủ các dòng với tax_rate suy ra từ phần tổng hợp (hoặc để rỗng "" nếu không rõ) và vat_amount = 0 để hệ thống tự tách.
- Nếu ảnh là bảng sản phẩm/đơn hàng bán lẻ (chỉ có Đơn giá, Chiết khấu, Thành tiền mà không có cột Thuế suất hay bảng tổng hợp tiền thuế GTGT), thì Thành tiền đó là thành tiền SAU THUẾ: hãy đặt "prices_include_vat": true, điền Thành tiền vào "amount_after_tax", giữ "tax_rate": "" (để hệ thống tự áp dụng mặc định: sản phẩm "tròng kính" 5%, các sản phẩm khác 8%) và tách ngược trước thuế.
- Nếu Số lô / Hạn sử dụng nằm trong tên hàng hóa, hãy tách vào lot_number và expiry_date.
"""


def _image_bytes_to_png_b64_list(raw_bytes: bytes, is_pdf: bool) -> list[str]:
    images_b64: list[str] = []
    max_dim = 1600
    if is_pdf:
        doc = fitz.open(stream=raw_bytes, filetype="pdf")
        for page in doc[:5]:  # up to 5 pages
            pix = page.get_pixmap(dpi=150)
            img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
            img.thumbnail((max_dim, max_dim))
            buf = io.BytesIO()
            img.save(buf, format="PNG", optimize=True)
            images_b64.append(base64.b64encode(buf.getvalue()).decode("ascii"))
    else:
        img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        img.thumbnail((max_dim, max_dim))
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        images_b64.append(base64.b64encode(buf.getvalue()).decode("ascii"))
    return images_b64


def _call_gemini_vision(images_b64: list[str], api_key: str) -> dict[str, Any]:
    parts: list[dict[str, Any]] = [{"text": _VISION_PROMPT}]
    for b64 in images_b64:
        parts.append({"inline_data": {"mime_type": "image/png", "data": b64}})

    key = api_key.strip()
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    models = [
        "gemini-2.0-flash",
        "gemini-2.5-flash",
        "gemini-2.5-flash-lite",
        "gemini-flash-latest",
    ]
    if key.startswith("AQ."):
        candidate_urls = [
            f"https://aiplatform.googleapis.com/v1/publishers/google/models/{m}:generateContent?key={key}"
            for m in models
        ] + [
            f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={key}"
            for m in models
        ]
    else:
        candidate_urls = [
            f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={key}"
            for m in models
        ]

    resp: Optional[httpx.Response] = None
    last_exc: Optional[Exception] = None
    retryable_statuses = {404, 429, 500, 502, 503, 504}
    for url in candidate_urls:
        for attempt in range(2):
            try:
                r = httpx.post(url, json=payload, timeout=25.0)
                if r.status_code == 404:
                    resp = r
                    break
                if r.status_code in {429, 500, 502, 503, 504}:
                    resp = r
                    if attempt == 0:
                        time.sleep(1.0)
                        continue
                    break
                r.raise_for_status()
                resp = r
                break
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in retryable_statuses:
                    last_exc = exc
                    if exc.response.status_code != 404 and attempt == 0:
                        time.sleep(1.0)
                        continue
                    break
                raise
        if resp is not None and resp.status_code < 400:
            break
    else:
        if last_exc is not None:
            raise last_exc
        if resp is not None:
            resp.raise_for_status()

    assert resp is not None
    data = resp.json()
    text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
    # Strip markdown code fences if present
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return json.loads(text)


def _windows_ocr_image(png_bytes: bytes) -> str:
    """Best-effort OCR using built-in Windows.Media.Ocr via PowerShell."""
    ps_script = r"""
param([string]$ImgPath)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($WinRtTask, $ResultType) {
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    $lang = [Windows.Globalization.Language]::new("en-US")
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
}
if ($null -ne $engine) {
    $res = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    Write-Output $res.Text
}
"""
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        tf.write(png_bytes)
        img_path = tf.name
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script, "-ImgPath", img_path],
            capture_output=True,
            text=True,
            timeout=20,
            encoding="utf-8",
            errors="replace",
        )
        return completed.stdout.strip()
    except Exception:
        return ""
    finally:
        try:
            os.remove(img_path)
        except OSError:
            pass


def parse_image_or_scanned_pdf(
    raw_bytes: bytes,
    filename: str = "",
    is_pdf: bool = False,
    gemini_api_key: Optional[str] = None,
) -> StandardInvoice:
    """Parse an image invoice or scanned PDF using Gemini Vision (preferred) or Windows OCR fallback."""
    images_b64 = _image_bytes_to_png_b64_list(raw_bytes, is_pdf=is_pdf)
    preview_b64 = images_b64[0] if images_b64 else None
    source_type = "pdf" if is_pdf else "image"

    if gemini_api_key and gemini_api_key.strip():
        try:
            parsed = _call_gemini_vision(images_b64, gemini_api_key.strip())
            return _json_to_invoice(
                parsed,
                filename=filename,
                source_type=source_type,
                preview_b64=preview_b64,
            )
        except Exception as exc:
            safe_msg = re.sub(r"([?&]key=)[^&\s'\"]+", r"\1***", str(exc))
            inv = StandardInvoice(
                source_filename=filename,
                source_type=source_type,
                supplier_template="vision_error",
                preview_image_base64=preview_b64,
                warnings=[f"Lỗi khi gọi Gemini Vision API: {safe_msg}"],
            )
            return normalize_invoice(inv)

    # Local OCR fallback
    ocr_texts: list[str] = []
    for b64 in images_b64[:2]:
        txt = _windows_ocr_image(base64.b64decode(b64))
        if txt:
            ocr_texts.append(txt)
    combined_ocr = "\n".join(ocr_texts)

    from app.parsers.pdf_parser import _extract_metadata_from_text

    meta = _extract_metadata_from_text(combined_ocr) if combined_ocr else {}
    warnings = [
        "File là ảnh hoặc PDF scan. Để trích xuất bảng hàng hóa chính xác 100% từ ảnh/scan, "
        "vui lòng nhập Gemini API Key ở mục Cài đặt AI hoặc nhập/chỉnh sửa trực tiếp các dòng bên dưới."
    ]

    inv = StandardInvoice(
        source_filename=filename,
        source_type=source_type,
        supplier_template="ocr_fallback",
        serial=meta.get("serial", ""),
        invoice_number=meta.get("invoice_number", ""),
        invoice_date=meta.get("invoice_date", ""),
        cqt_code=meta.get("cqt_code", ""),
        lookup_code=meta.get("lookup_code", ""),
        lookup_url=meta.get("lookup_url", ""),
        seller=meta.get("seller", PartyInfo()),
        buyer=meta.get("buyer", PartyInfo()),
        items=[],
        warnings=warnings,
        preview_image_base64=preview_b64,
    )
    return normalize_invoice(inv)


def _json_to_invoice(
    data: dict[str, Any],
    filename: str,
    source_type: str,
    preview_b64: Optional[str],
) -> StandardInvoice:
    s_raw = data.get("seller") or {}
    b_raw = data.get("buyer") or {}
    items: list[InvoiceItem] = []

    for idx, it in enumerate(data.get("items") or [], start=1):
        raw_rate = str(it.get("tax_rate") or "").strip()
        rate_label, _ = parse_tax_rate(raw_rate) if raw_rate else ("", None)
        items.append(
            InvoiceItem(
                stt=int(it.get("stt") or idx),
                name=str(it.get("name") or "").strip(),
                lot_number=str(it.get("lot_number") or "").strip(),
                expiry_date=str(it.get("expiry_date") or "").strip(),
                unit=str(it.get("unit") or "").strip(),
                quantity=parse_vn_number(it.get("quantity"), 0.0),
                unit_price=parse_vn_number(it.get("unit_price"), 0.0),
                amount_before_tax=parse_vn_number(it.get("amount_before_tax"), 0.0),
                tax_rate=rate_label,
                vat_amount=parse_vn_number(it.get("vat_amount"), 0.0),
                amount_after_tax=parse_vn_number(it.get("amount_after_tax"), 0.0),
            )
        )

    inv = StandardInvoice(
        source_filename=filename,
        source_type=source_type,  # type: ignore[arg-type]
        supplier_template="gemini_vision",
        serial=str(data.get("serial") or ""),
        invoice_number=str(data.get("invoice_number") or ""),
        invoice_date=str(data.get("invoice_date") or ""),
        cqt_code=str(data.get("cqt_code") or ""),
        lookup_code=str(data.get("lookup_code") or ""),
        lookup_url=str(data.get("lookup_url") or ""),
        prices_include_vat=bool(data.get("prices_include_vat", False)),
        seller=PartyInfo(
            name=str(s_raw.get("name") or ""),
            tax_code=str(s_raw.get("tax_code") or ""),
            address=str(s_raw.get("address") or ""),
            phone=str(s_raw.get("phone") or ""),
            email=str(s_raw.get("email") or ""),
            website=str(s_raw.get("website") or ""),
        ),
        buyer=PartyInfo(
            buyer_person=str(b_raw.get("buyer_person") or ""),
            name=str(b_raw.get("name") or ""),
            tax_code=str(b_raw.get("tax_code") or ""),
            address=str(b_raw.get("address") or ""),
            payment_method=str(b_raw.get("payment_method") or ""),
        ),
        items=items,
        preview_image_base64=preview_b64,
    )

    sb = parse_vn_number(data.get("stated_total_before_tax"), 0.0)
    sv = parse_vn_number(data.get("stated_total_vat"), 0.0)
    sa = parse_vn_number(data.get("stated_total_after_tax"), 0.0)

    # Retail/POS screenshots without any tax rate or VAT info have tax-inclusive Thành tiền
    if (
        not inv.prices_include_vat
        and sb == 0.0
        and sv == 0.0
        and items
        and all(not it.tax_rate and it.vat_amount == 0.0 for it in items)
    ):
        inv.prices_include_vat = True

    return normalize_invoice(
        inv,
        stated_total_before_tax=sb if sb > 0 else None,
        stated_total_vat=sv if sv > 0 else None,
        stated_total_after_tax=sa if sa > 0 else None,
    )
