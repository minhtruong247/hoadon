from __future__ import annotations

import os
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.exporters.excel_exporter import export_invoices_to_excel
from app.exporters.pdf_exporter import export_invoices_to_pdf
from app.models import StandardInvoice
from app.normalizer import normalize_invoice
from app.parsers import parse_invoice_file
from app.parsers.text_parser import parse_clipboard_table

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="Chuẩn Hóa Hóa Đơn GTGT", version="1.0.0")


class NormalizeRequest(BaseModel):
    invoice: StandardInvoice
    default_tax_rate: Optional[str] = None
    recalculate_vat: bool = True


class FolderScanRequest(BaseModel):
    folder_path: str
    gemini_api_key: Optional[str] = None
    recursive: bool = False


class ExportRequest(BaseModel):
    invoices: list[StandardInvoice]


class TextParseRequest(BaseModel):
    html: str = ""
    text: str = ""


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/parse", response_model=list[StandardInvoice])
async def parse_uploaded_files(
    files: list[UploadFile] = File(...),
    gemini_api_key: Optional[str] = Form(default=None),
) -> list[StandardInvoice]:
    results: list[StandardInvoice] = []
    for f in files:
        content = await f.read()
        fname = f.filename or "invoice"
        try:
            inv = parse_invoice_file(
                content, filename=fname, gemini_api_key=gemini_api_key
            )
            results.append(inv)
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Lỗi xử lý file '{fname}': {exc}",
            ) from exc
    return results


@app.post("/api/parse-folder", response_model=list[StandardInvoice])
def parse_folder(req: FolderScanRequest) -> list[StandardInvoice]:
    folder = Path(req.folder_path.strip().strip('"'))
    if not folder.exists() or not folder.is_dir():
        raise HTTPException(
            status_code=404,
            detail=f"Không tìm thấy thư mục: {req.folder_path}",
        )

    supported = {".xml", ".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
    iterator = folder.rglob("*") if req.recursive else folder.iterdir()
    files = sorted(
        p for p in iterator if p.is_file() and p.suffix.lower() in supported
    )
    if not files:
        raise HTTPException(
            status_code=404,
            detail="Thư mục không chứa file hóa đơn (.xml, .pdf, .png, .jpg) nào.",
        )

    results: list[StandardInvoice] = []
    for p in files:
        inv = parse_invoice_file(
            p.read_bytes(),
            filename=p.name,
            gemini_api_key=req.gemini_api_key,
        )
        results.append(inv)
    return results


@app.post("/api/normalize", response_model=StandardInvoice)
def normalize_endpoint(req: NormalizeRequest) -> StandardInvoice:
    return normalize_invoice(
        req.invoice,
        default_tax_rate=req.default_tax_rate,
        recalculate_vat=req.recalculate_vat,
    )


@app.post("/api/parse-text", response_model=StandardInvoice)
def parse_text_endpoint(req: TextParseRequest) -> StandardInvoice:
    return parse_clipboard_table(html=req.html, text=req.text)


@app.post("/api/export/excel")
def export_excel(req: ExportRequest) -> Response:
    if not req.invoices:
        raise HTTPException(status_code=400, detail="Chưa có hóa đơn nào để xuất Excel.")
    normalized = [normalize_invoice(inv) for inv in req.invoices]
    xlsx_bytes = export_invoices_to_excel(normalized)
    fname = quote("hoa-don-chuan-tong-hop.xlsx")
    return Response(
        content=xlsx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
    )


@app.post("/api/export/pdf")
def export_pdf(req: ExportRequest) -> Response:
    if not req.invoices:
        raise HTTPException(status_code=400, detail="Chưa có hóa đơn nào để xuất PDF.")
    normalized = [normalize_invoice(inv) for inv in req.invoices]
    pdf_bytes = export_invoices_to_pdf(normalized)
    fname = quote("hoa-don-chuan.pdf")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{fname}"},
    )


if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
