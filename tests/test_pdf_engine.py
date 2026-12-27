"""PDF/TIFF ingestion and dual-layer searchable PDF tests for LocalScribe."""

from __future__ import annotations

import io
from pathlib import Path

import fitz
import pytest
from PIL import Image, ImageDraw, UnidentifiedImageError

from localscribe.pdf_engine import PageForPdf, build_searchable_pdf, ingest_document


def _sample_note_png() -> bytes:
    im = Image.new("RGB", (900, 320), color=(248, 246, 238))
    draw = ImageDraw.Draw(im)
    draw.text((40, 60), "Field notebook: rain gauge 12 mm at north ridge.", fill=(20, 20, 20))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_ingest_png_rgba_16bit_pdf_and_tiff(tmp_path: Path) -> None:
    assert len(ingest_document(_sample_note_png(), "note.png", tmp_path / "img")) == 1

    rgba = Image.new("RGBA", (120, 80), color=(0, 0, 0, 0))
    rb = io.BytesIO()
    rgba.save(rb, format="PNG")
    tp = ingest_document(rb.getvalue(), "alpha.png", tmp_path / "alpha")
    with Image.open(tp[0]) as im:
        assert im.getpixel((10, 10)) == (255, 255, 255)

    g16 = Image.new("I;16", (80, 80), color=0)
    g16.putpixel((40, 40), 32000)
    gb = io.BytesIO()
    g16.save(gb, format="PNG")
    gp = ingest_document(gb.getvalue(), "scan16.png", tmp_path / "g16")
    with Image.open(gp[0]) as im:
        assert im.getpixel((0, 0)) == (0, 0, 0)
        assert im.getpixel((40, 40)) == (255, 255, 255)

    src = fitz.open()
    for i in range(100):
        pg = src.new_page(width=612, height=792)
        if i == 0:
            pg.insert_text(fitz.Point(40, 80), "Page 1")
    pb = src.tobytes()
    src.close()
    assert len(ingest_document(pb, "hundred.pdf", tmp_path / "p100")) == 100

    f1 = Image.new("RGB", (100, 100), color=(255, 255, 255))
    f2 = Image.new("RGB", (100, 100), color=(240, 240, 240))
    tb = io.BytesIO()
    f1.save(tb, format="TIFF", save_all=True, append_images=[f2])
    assert len(ingest_document(tb.getvalue(), "fax.tiff", tmp_path / "tiff")) == 2


def test_searchable_pdf_unicode_and_long_title_status(tmp_path: Path) -> None:
    pages = ingest_document(_sample_note_png(), "note.png", tmp_path / "img")
    out = tmp_path / "out.pdf"
    long_title = "Very Long Personal Archive Notebook Title " * 4
    body = ("Field notebook — reading >= 12 mm at ridge. " * 90).strip()
    build_searchable_pdf(
        long_title[:120],
        [PageForPdf(1, pages[0], body, verified=False, ocr_engine="tesseract")],
        out,
        include_appendix=True,
    )
    with fitz.open(out) as doc:
        assert doc.page_count >= 3
        s0 = doc.load_page(0).get_text()
        assert "rain" not in s0 or "ridge" in s0
        assert "--" in s0 and ">=" in s0
        for idx in range(1, doc.page_count):
            ap = doc.load_page(idx).get_text()
            assert "NEEDS HUMAN REVIEW" in ap

    # Measured glyph-width wrap: 105+ char line with appendix disabled MUST preserve final word!
    no_ap = tmp_path / "no_ap.pdf"
    line_105 = "Alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma FINALWORD123"
    build_searchable_pdf(
        "WidthCheck",
        [PageForPdf(1, pages[0], line_105, verified=True, ocr_engine="tesseract")],
        no_ap,
        include_appendix=False,
    )
    with fitz.open(no_ap) as doc:
        txt = doc.load_page(0).get_text()
        assert "FINALWORD123" in txt

    # Oversized unbroken token shrinks to fit line width without clipping
    tok_pdf = tmp_path / "tok.pdf"
    long_tok = "TOKEN_" + ("X" * 160) + "_END"
    build_searchable_pdf(
        "TokenShrink",
        [PageForPdf(1, pages[0], long_tok, verified=True, ocr_engine="tesseract")],
        tok_pdf,
        include_appendix=False,
    )
    with fitz.open(tok_pdf) as doc:
        txt = doc.load_page(0).get_text()
        assert "TOKEN_" in txt and "_END" in txt


def test_rejects_empty_bad_ext_encrypted_and_eps(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        ingest_document(b"", "empty.png", tmp_path)
    with pytest.raises(ValueError):
        ingest_document(b"x", "bad.exe", tmp_path)
    with pytest.raises(UnidentifiedImageError):
        ingest_document(b"%!PS-Adobe-3.0 EPSF-3.0\nshowpage\n", "fake.png", tmp_path)
    enc = fitz.open()
    enc.new_page(width=200, height=200)
    eb = enc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="pw", owner_pw="opw")
    enc.close()
    with pytest.raises(ValueError, match="Encrypted"):
        ingest_document(eb, "locked.pdf", tmp_path)
