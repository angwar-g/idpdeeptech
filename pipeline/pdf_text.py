"""Shared PDF text extraction for feed_pdf.py and interactions_pdf.py.

Text comes from the PDF's text layer (PyMuPDF ``page.get_text("text")``).
Some PDFs have no text layer on some or all pages: scans, slides exported as
images, or text converted to vector outlines (e.g. TexasBill25.pdf). For those
pages we fall back to OCR with the ``tesseract`` binary:

- A page is OCR'd only if its text layer has fewer than OCR_MIN_CHARS
  non-whitespace characters AND it has something drawn on it (an image or a
  vector drawing). Genuinely blank pages are left alone.
- The OCR text replaces the text-layer text only if OCR recovers at least
  OCR_MIN_CHARS non-whitespace characters; otherwise the page keeps exactly
  what get_text returned (so pages with a logo or a photo do not change).
- PDF_OCR=0 in the environment / .env turns OCR off completely.
- If tesseract is not installed (``brew install tesseract``), one warning is
  printed and pages keep their (empty) text-layer text. Nothing raises.

No caching: OCR runs only on the few pages that need it, so redoing it in both
LLM steps is cheap.
"""

import os
import shutil
import subprocess
from pathlib import Path

import fitz  # type: ignore  # PyMuPDF

# A page whose text layer has fewer non-whitespace characters than this is
# treated as "no text layer". 20 is below a typical running header/footer or a
# short title line and well above stray characters such as a lone page number.
OCR_MIN_CHARS = 20
OCR_DPI = 300
OCR_LANG = "eng"
OCR_TIMEOUT_S = 120

_warned_missing = False


def _nonws_len(text: str) -> int:
    return len("".join(text.split()))


def ocr_enabled() -> bool:
    return os.environ.get("PDF_OCR", "1").strip().lower() not in {"0", "false", "no", "off"}


def _has_drawable_content(page) -> bool:
    try:
        if page.get_images(full=True):
            return True
        return bool(page.get_drawings())
    except Exception:
        # If PyMuPDF cannot inspect the page, still try OCR; worst case it
        # returns nothing and the page keeps its original text.
        return True


def _tesseract_path() -> str | None:
    global _warned_missing
    path = shutil.which("tesseract")
    if path is None and not _warned_missing:
        _warned_missing = True
        print(
            "WARNING: some PDF pages have no text layer, but the 'tesseract' OCR "
            "binary is not on PATH, so they are processed as empty. Install it "
            "(macOS: brew install tesseract) or set PDF_OCR=0 to silence this."
        )
    return path


def run_tesseract(png_bytes: bytes, tesseract: str) -> str:
    """OCR one PNG image with the tesseract binary; return its text ("" on failure)."""
    try:
        result = subprocess.run(
            [tesseract, "stdin", "stdout", "-l", OCR_LANG, "--dpi", str(OCR_DPI)],
            input=png_bytes,
            capture_output=True,
            timeout=OCR_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        print(f"WARNING: tesseract timed out after {OCR_TIMEOUT_S}s; page kept without OCR text.")
        return ""
    except OSError as exc:
        print(f"WARNING: could not run tesseract ({exc}); page kept without OCR text.")
        return ""
    if result.returncode != 0:
        err = result.stderr.decode("utf-8", "replace").strip().splitlines()
        print(f"WARNING: tesseract exited with code {result.returncode}"
              f"{': ' + err[-1] if err else ''}; page kept without OCR text.")
        return ""
    return result.stdout.decode("utf-8", "replace")


def extract_pdf_text(pdf_path: Path) -> list[dict]:
    """Return [{"page": <1-based number>, "text": <str>}, ...] for every page."""
    doc = fitz.open(pdf_path)
    pages = []
    use_ocr = ocr_enabled()

    for page_num, page in enumerate(doc, start=1):  # type: ignore
        text = page.get_text("text")

        if use_ocr and _nonws_len(text) < OCR_MIN_CHARS and _has_drawable_content(page):
            tesseract = _tesseract_path()
            if tesseract is None:
                use_ocr = False  # warned once; skip the check for the other pages
            else:
                png = page.get_pixmap(dpi=OCR_DPI).tobytes("png")
                ocr_text = run_tesseract(png, tesseract)
                recovered = _nonws_len(ocr_text)
                if recovered >= OCR_MIN_CHARS:
                    print(f"OCR: {Path(pdf_path).name} page {page_num}: no text layer, "
                          f"{len(ocr_text)} chars recovered by tesseract.")
                    text = ocr_text
                else:
                    print(f"OCR: {Path(pdf_path).name} page {page_num}: no text layer, "
                          f"tesseract found no usable text ({recovered} chars); page kept as is.")

        pages.append({
            "page": page_num,
            "text": text,
        })

    doc.close()
    return pages
