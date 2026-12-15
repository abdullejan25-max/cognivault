"""Optional local PyMuPDF operations on in-memory PDF bytes and 1-based page numbers."""

import os
from pathlib import Path

from ..contracts import GatewayError


MAX_OCR_PIXELS = 12_000_000
MAX_RENDER_PIXELS = 6_000_000
MAX_RENDER_BYTES = 4 * 1024 * 1024
PAGE_RENDER_DPI = 144
_OCR_DPI = 300


def _recognize_page(page, pymupdf, tessdata: str | None = None) -> str:
    pixels = page.rect.width * page.rect.height * (_OCR_DPI / 72) ** 2
    if pixels > MAX_OCR_PIXELS:
        raise GatewayError("PAYLOAD_TOO_LARGE", "OCR page exceeds size limit")
    if tessdata is None:
        tessdata = str(_tessdata_path(pymupdf))
    textpage = page.get_textpage_ocr(language="chi_sim+eng", dpi=_OCR_DPI, full=True, tessdata=tessdata)
    return page.get_text("text", textpage=textpage)


def ocr_pdf_page(content: bytes, page_number: int) -> str:
    """Run optional local Tesseract OCR for one 1-based page."""
    try:
        import pymupdf
    except ImportError:
        raise GatewayError("UNSUPPORTED_MEDIA_TYPE", "PDF OCR support is not installed") from None
    try:
        with pymupdf.open(stream=content, filetype="pdf") as document:
            return _recognize_page(document[page_number - 1], pymupdf)
    except GatewayError:
        raise
    except Exception:
        raise GatewayError("INVALID_ARGUMENT", "PDF page OCR could not be completed") from None


def ocr_pdf_pages(content: bytes, page_numbers: tuple[int, ...]) -> dict[int, str]:
    """OCR a bounded batch while opening and parsing the PDF only once."""
    try:
        import pymupdf
    except ImportError:
        raise GatewayError("UNSUPPORTED_MEDIA_TYPE", "PDF OCR support is not installed") from None
    try:
        with pymupdf.open(stream=content, filetype="pdf") as document:
            if document.needs_pass and not document.authenticate(""):
                raise GatewayError("UNSUPPORTED_MEDIA_TYPE", "PDF requires an unavailable password")
            tessdata = str(_tessdata_path(pymupdf))
            return {number: _recognize_page(document[number - 1], pymupdf, tessdata)
                    for number in page_numbers}
    except GatewayError:
        raise
    except Exception:
        raise GatewayError("INVALID_ARGUMENT", "PDF page OCR could not be completed") from None


def _tessdata_path(pymupdf) -> Path:
    configured = os.environ.get("TESSDATA_PREFIX")
    return Path(configured) if configured else Path(pymupdf.get_tessdata())


def ocr_runtime_available() -> bool:
    """Check PyMuPDF and language data; a Tesseract CLI on PATH is not required."""
    try:
        import pymupdf
    except ImportError:
        return False
    try:
        tessdata = _tessdata_path(pymupdf)
        return all((tessdata / f"{language}.traineddata").is_file()
                   for language in ("eng", "chi_sim"))
    except Exception:
        return False


def render_pdf_page(source: bytes, page_number: int) -> tuple[bytes, int, int]:
    """Return a bounded PNG and its dimensions, without any storage metadata."""
    try:
        import pymupdf
    except ImportError:
        raise GatewayError("UNSUPPORTED_MEDIA_TYPE", "PDF page rendering support is not installed") from None
    try:
        with pymupdf.open(stream=source, filetype="pdf") as pdf:
            if pdf.needs_pass and not pdf.authenticate(""):
                raise GatewayError("UNSUPPORTED_MEDIA_TYPE", "PDF requires an unavailable password")
            page = pdf[page_number - 1]
            pixels = page.rect.width * page.rect.height * (PAGE_RENDER_DPI / 72) ** 2
            if pixels > MAX_RENDER_PIXELS:
                raise GatewayError("PAYLOAD_TOO_LARGE", "PDF page render exceeds pixel limit")
            pixmap = page.get_pixmap(dpi=PAGE_RENDER_DPI, alpha=False, colorspace=pymupdf.csRGB)
            content = pixmap.tobytes("png")
            if len(content) > MAX_RENDER_BYTES:
                raise GatewayError("PAYLOAD_TOO_LARGE", "PDF page image exceeds result limit")
            return content, pixmap.width, pixmap.height
    except GatewayError:
        raise
    except Exception:
        raise GatewayError("INVALID_ARGUMENT", "PDF page could not be rendered") from None
