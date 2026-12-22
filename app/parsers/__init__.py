from __future__ import annotations

import os
import uuid
from typing import Optional

from app.models import StandardInvoice
from app.parsers.ocr_parser import parse_image_or_scanned_pdf
from app.parsers.pdf_parser import parse_pdf_invoice
from app.parsers.xml_parser import parse_xml_invoice


def parse_invoice_file(
    file_bytes: bytes,
    filename: str,
    gemini_api_key: Optional[str] = None,
) -> StandardInvoice:
    """Dispatch invoice parsing by file extension (.xml, .pdf, images)."""
    ext = os.path.splitext(filename or "")[1].lower()

    if ext == ".xml":
        inv = parse_xml_invoice(file_bytes, filename=filename)
    elif ext == ".pdf":
        inv = parse_pdf_invoice(
            file_bytes, filename=filename, gemini_api_key=gemini_api_key
        )
    elif ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
        inv = parse_image_or_scanned_pdf(
            file_bytes,
            filename=filename,
            is_pdf=False,
            gemini_api_key=gemini_api_key,
        )
    else:
        raise ValueError(
            f"Định dạng file không được hỗ trợ: '{ext}'. Hỗ trợ .xml, .pdf, .png, .jpg, .jpeg, .webp."
        )

    if not inv.id:
        inv.id = str(uuid.uuid4())[:8]
    return inv
