"""OCR fallback in pdf_text.extract_pdf_text.

Unit tests never need the tesseract binary: the subprocess call is
monkeypatched. One extra test runs the real binary on TexasBill25.pdf and is
skipped when tesseract (or the PDF) is not available.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import fitz  # type: ignore
import pytest

PIPELINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PIPELINE))

import pdf_text  # noqa: E402
from pdf_text import extract_pdf_text  # noqa: E402

FAKE_OCR = "Fake OCR text recovered from the rendered page image."


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    monkeypatch.delenv("PDF_OCR", raising=False)
    monkeypatch.setattr(pdf_text, "_warned_missing", False)


def _forbid(*_a, **_k):
    raise AssertionError("tesseract must not be invoked here")


def _make_pdf(path: Path, kinds: list[str]) -> Path:
    """Build a PDF with one page per entry: 'text', 'image', 'drawing' or 'blank'."""
    doc = fitz.open()
    for kind in kinds:
        page = doc.new_page()
        if kind == "text":
            page.insert_text((72, 72), "Quantum Delta NL funds the national quantum programme.")
        elif kind == "image":
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 40), 0)
            pix.clear_with(120)
            page.insert_image(fitz.Rect(72, 72, 272, 272), pixmap=pix)
        elif kind == "drawing":
            page.draw_rect(fitz.Rect(72, 72, 300, 200), color=(0, 0, 0), fill=(0.5, 0.5, 0.5))
    doc.save(path)
    doc.close()
    return path


def _fake_tesseract(calls: list, stdout: str = FAKE_OCR):
    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout.encode(), stderr=b"")
    return run


def test_text_layer_page_returned_without_ocr(tmp_path, monkeypatch):
    pdf = _make_pdf(tmp_path / "t.pdf", ["text", "blank"])
    monkeypatch.setattr(pdf_text.subprocess, "run", _forbid)
    monkeypatch.setattr(pdf_text.shutil, "which", _forbid)

    pages = extract_pdf_text(pdf)

    assert [p["page"] for p in pages] == [1, 2]
    assert all(set(p) == {"page", "text"} for p in pages)
    assert "Quantum Delta NL funds" in pages[0]["text"]
    assert pages[1]["text"] == ""  # blank page: no OCR, no error


def test_text_layer_identical_to_plain_get_text(tmp_path, monkeypatch):
    pdf = _make_pdf(tmp_path / "t.pdf", ["text", "text"])
    monkeypatch.setattr(pdf_text.subprocess, "run", _forbid)
    doc = fitz.open(pdf)
    expected = [pg.get_text("text") for pg in doc]
    doc.close()

    assert [p["text"] for p in extract_pdf_text(pdf)] == expected


@pytest.mark.parametrize("kind", ["image", "drawing"])
def test_page_without_text_layer_is_ocrd(tmp_path, monkeypatch, capsys, kind):
    pdf = _make_pdf(tmp_path / "scan.pdf", ["text", kind, "blank"])
    calls = []
    monkeypatch.setattr(pdf_text.shutil, "which", lambda _n: "/fake/bin/tesseract")
    monkeypatch.setattr(pdf_text.subprocess, "run", _fake_tesseract(calls))

    pages = extract_pdf_text(pdf)

    assert len(calls) == 1  # only the image/drawing page; not the text or blank page
    cmd, kwargs = calls[0]
    assert cmd[0] == "/fake/bin/tesseract"
    assert cmd[1:5] == ["stdin", "stdout", "-l", "eng"]
    assert kwargs["input"].startswith(b"\x89PNG")
    assert kwargs["timeout"] == pdf_text.OCR_TIMEOUT_S
    assert "Quantum Delta NL funds" in pages[0]["text"]
    assert pages[1]["text"] == FAKE_OCR
    assert pages[2]["text"] == ""
    out = capsys.readouterr().out
    assert f"OCR: scan.pdf page 2: no text layer, {len(FAKE_OCR)} chars recovered" in out


def test_ocr_with_too_little_text_keeps_original(tmp_path, monkeypatch):
    pdf = _make_pdf(tmp_path / "logo.pdf", ["image"])
    monkeypatch.setattr(pdf_text.shutil, "which", lambda _n: "/fake/bin/tesseract")
    monkeypatch.setattr(pdf_text.subprocess, "run", _fake_tesseract([], stdout=" | ee =\n"))

    assert extract_pdf_text(pdf)[0]["text"] == ""


def test_tesseract_timeout_keeps_original(tmp_path, monkeypatch, capsys):
    pdf = _make_pdf(tmp_path / "slow.pdf", ["image"])
    monkeypatch.setattr(pdf_text.shutil, "which", lambda _n: "/fake/bin/tesseract")

    def timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
    monkeypatch.setattr(pdf_text.subprocess, "run", timeout)

    assert extract_pdf_text(pdf)[0]["text"] == ""
    assert "timed out" in capsys.readouterr().out


def test_tesseract_error_exit_keeps_original(tmp_path, monkeypatch, capsys):
    pdf = _make_pdf(tmp_path / "bad.pdf", ["image"])
    monkeypatch.setattr(pdf_text.shutil, "which", lambda _n: "/fake/bin/tesseract")
    monkeypatch.setattr(
        pdf_text.subprocess, "run",
        lambda cmd, **_k: subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=b"Error opening data file"),
    )

    assert extract_pdf_text(pdf)[0]["text"] == ""
    assert "exited with code 1" in capsys.readouterr().out


def test_missing_tesseract_warns_once_and_returns_empty_text(tmp_path, monkeypatch, capsys):
    pdf = _make_pdf(tmp_path / "scan.pdf", ["image", "drawing", "text"])
    monkeypatch.setattr(pdf_text.shutil, "which", lambda _n: None)
    monkeypatch.setattr(pdf_text.subprocess, "run", _forbid)

    pages = extract_pdf_text(pdf)
    pages_again = extract_pdf_text(pdf)

    assert [p["text"] for p in pages[:2]] == ["", ""]
    assert "Quantum Delta NL funds" in pages[2]["text"]
    assert pages_again == pages
    out = capsys.readouterr().out
    assert out.count("WARNING") == 1
    assert "tesseract" in out and "brew install tesseract" in out


@pytest.mark.parametrize("value", ["0", "false", "off"])
def test_pdf_ocr_0_disables_ocr(tmp_path, monkeypatch, capsys, value):
    pdf = _make_pdf(tmp_path / "scan.pdf", ["image"])
    monkeypatch.setenv("PDF_OCR", value)
    monkeypatch.setattr(pdf_text.subprocess, "run", _forbid)
    monkeypatch.setattr(pdf_text.shutil, "which", _forbid)

    assert extract_pdf_text(pdf) == [{"page": 1, "text": ""}]
    assert capsys.readouterr().out == ""


TEXAS = PIPELINE / "pdf_input" / "TexasBill25.pdf"


@pytest.mark.skipif(shutil.which("tesseract") is None or not TEXAS.exists(),
                    reason="needs the tesseract binary and pdf_input/TexasBill25.pdf")
def test_real_tesseract_on_texas_bill():
    pages = extract_pdf_text(TEXAS)

    assert len(pages) == 3
    for p in pages:
        assert len("".join(p["text"].split())) > 1000
    assert "TEXAS QUANTUM INITIATIVE" in " ".join(pages[0]["text"].split())
