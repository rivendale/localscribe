"""Image preprocessing and dual-layer searchable PDF builder for LocalScribe."""

from __future__ import annotations

import io
import textwrap
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import fitz  # PyMuPDF
from PIL import Image, ImageOps, ImageSequence

# PyMuPDF is not thread-safe across concurrent document operations.
FITZ_LOCK = threading.Lock()

ALLOWED_EXTENSIONS = frozenset({".pdf", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp"})
ALLOWED_IMAGE_FORMATS = ("PNG", "JPEG", "WEBP", "TIFF", "BMP")
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_PDF_PAGES = 100
MAX_IMAGE_PIXELS = 40_000_000
MAX_PAGE_PIXELS = 12_000_000
MAX_TOTAL_DOC_PIXELS = 400_000_000
RENDER_DPI = 220

# Strict allowlist blocks Ghostscript/EPS/other unsafe Pillow plugins.
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

_UNICODE_TO_ASCII = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "--",
        "\u2212": "-",
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2026": "...",
        "\u2265": ">=",
        "\u2264": "<=",
        "\u2192": "->",
        "\u2190": "<-",
        "\u00a7": "Sec. ",
        "\u00b0": " deg",
        "\u00d7": "x",
        "\u00a0": " ",
    }
)


def pdf_safe_text(text: str) -> str:
    """Transliterate common Unicode punctuation to Latin-1-safe equivalents for built-in PDF fonts."""
    return (text or "").translate(_UNICODE_TO_ASCII).encode("latin-1", "replace").decode("latin-1")


@dataclass(frozen=True)
class PageForPdf:
    page_number: int
    image_path: Path
    text: str
    verified: bool
    ocr_engine: str = ""


def _to_rgb_on_white(img: Image.Image) -> Image.Image:
    """Composite alpha-bearing images onto white and rescale 16-bit grayscale to 8-bit safely."""
    if img.mode == "RGB":
        return img
    if img.mode in ("I", "I;16", "I;16L", "I;16B", "I;16N"):
        img_i = img.convert("I")
        lo, hi = img_i.getextrema()
        if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and hi > lo:
            scale = 255.0 / (hi - lo)
            offset = -lo * scale
            return img_i.point(lambda px: px * scale + offset).convert("L").convert("RGB")
        val = 255 if (isinstance(hi, (int, float)) and hi > 0) else 0
        return Image.new("RGB", img.size, (val, val, val))
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return img.convert("RGB")


def _save_normalized_pil(img: Image.Image, dst_path: Path) -> Path:
    if img.width * img.height > MAX_IMAGE_PIXELS:
        raise ValueError(f"Image dimensions {img.width}x{img.height} exceed pixel safety limit.")
    img = ImageOps.exif_transpose(img)
    img = _to_rgb_on_white(img)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(dst_path, format="PNG", optimize=True)
    return dst_path


def preprocess_image_bytes(raw_bytes: bytes, dst_path: Path) -> Path:
    """Decode safely with strict format allowlist, EXIF-orient, convert RGB on white, and save PNG."""
    with Image.open(io.BytesIO(raw_bytes), formats=ALLOWED_IMAGE_FORMATS) as img:
        return _save_normalized_pil(img, dst_path)


def ingest_document(src_bytes: bytes, filename: str, dest_dir: Path) -> list[Path]:
    """Convert an uploaded PDF, image, or multi-page TIFF into normalized per-page PNG files."""
    if len(src_bytes) == 0:
        raise ValueError("Uploaded file is empty.")
    if len(src_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError(f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB safety limit.")

    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"Unsupported file type {ext!r}. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}.")

    dest_dir.mkdir(parents=True, exist_ok=True)
    output_paths: list[Path] = []
    total_pixels = 0

    if ext == ".pdf":
        with FITZ_LOCK:
            with fitz.open(stream=src_bytes, filetype="pdf") as pdf:
                if pdf.is_encrypted:
                    raise ValueError("Encrypted/password-protected PDFs must be unlocked locally before upload.")
                if pdf.page_count == 0:
                    raise ValueError("PDF contains zero pages.")
                if pdf.page_count > MAX_PDF_PAGES:
                    raise ValueError(f"PDF has {pdf.page_count} pages; max supported per upload is {MAX_PDF_PAGES}.")
                base_scale = RENDER_DPI / 72.0
                page_specs: list[tuple[Any, float]] = []
                est_total = 0.0
                for idx in range(pdf.page_count):
                    rect = pdf.load_page(idx).rect
                    if rect.width <= 0 or rect.height <= 0:
                        raise ValueError(f"PDF page {idx + 1} has invalid dimensions.")
                    raw_pixels = rect.width * base_scale * rect.height * base_scale
                    p_scale = (
                        (MAX_PAGE_PIXELS / max(1.0, rect.width * rect.height)) ** 0.5
                        if raw_pixels > MAX_PAGE_PIXELS
                        else base_scale
                    )
                    page_specs.append((rect, p_scale))
                    est_total += rect.width * p_scale * rect.height * p_scale
                doc_factor = (MAX_TOTAL_DOC_PIXELS / est_total) ** 0.5 if est_total > MAX_TOTAL_DOC_PIXELS else 1.0
                doc_factor = min(1.0, doc_factor)

                for idx, (rect, p_scale) in enumerate(page_specs):
                    page = pdf.load_page(idx)
                    scale = p_scale * doc_factor
                    est_pixels = rect.width * scale * rect.height * scale
                    total_pixels += int(est_pixels)
                    if total_pixels > MAX_TOTAL_DOC_PIXELS * 1.01:
                        raise ValueError("PDF total rendered pixel budget exceeded.")
                    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)
                    out_png = dest_dir / f"page_{idx + 1:03d}.png"
                    preprocess_image_bytes(pix.tobytes("png"), out_png)
                    output_paths.append(out_png)
    else:
        with Image.open(io.BytesIO(src_bytes), formats=ALLOWED_IMAGE_FORMATS) as img:
            n_frames = getattr(img, "n_frames", 1)
            if n_frames > MAX_PDF_PAGES:
                raise ValueError(f"Image has {n_frames} frames; max supported per upload is {MAX_PDF_PAGES}.")
            for idx, frame in enumerate(ImageSequence.Iterator(img)):
                frame_pixels = frame.width * frame.height
                if frame_pixels > MAX_IMAGE_PIXELS:
                    raise ValueError(f"Image frame {idx + 1} ({frame.width}x{frame.height}) exceeds pixel safety limit.")
                total_pixels += frame_pixels
                if total_pixels > MAX_TOTAL_DOC_PIXELS:
                    raise ValueError("Image total pixel budget exceeded.")
                frame_copy = frame.copy()
                out_png = dest_dir / f"page_{idx + 1:03d}.png"
                _save_normalized_pil(frame_copy, out_png)
                output_paths.append(out_png)

    return output_paths


def build_searchable_pdf(
    doc_title: str,
    pages: list[PageForPdf],
    out_path: Path,
    *,
    include_appendix: bool = True,
    producer: str = "LocalScribe (PyMuPDF)",
    verified_label: str = "VERIFIED",
    unverified_label: str = "NEEDS HUMAN REVIEW",
) -> Path:
    """Create a dual-layer archival PDF: original scan intact + invisible searchable text layer."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with FITZ_LOCK:
        pdf = fitz.open()
        try:
            for page in pages:
                with Image.open(page.image_path, formats=ALLOWED_IMAGE_FORMATS) as im:
                    w_px, h_px = im.size
                scale = 72.0 / 150.0
                page_w = max(360.0, min(842.0, w_px * scale))
                page_h = page_w * (h_px / max(1, w_px))
                rect = fitz.Rect(0, 0, page_w, page_h)
                pdf_page = pdf.new_page(width=page_w, height=page_h)
                pdf_page.insert_image(rect, filename=str(page.image_path))

                clean_text = pdf_safe_text((page.text or "").strip())
                if clean_text:
                    margin = 18.0
                    max_line_w = max(80.0, page_w - margin * 2)
                    usable_h = max(40.0, page_h - margin * 2)

                    def _wrap_by_width(raw_text: str, fsize: float) -> list[str]:
                        out: list[str] = []
                        for ln in raw_text.splitlines():
                            words = ln.split()
                            if not words:
                                continue
                            cur = words[0]
                            for w in words[1:]:
                                cand = f"{cur} {w}"
                                if fitz.get_text_length(cand, fontname="helv", fontsize=fsize) <= max_line_w:
                                    cur = cand
                                else:
                                    out.append(cur)
                                    cur = w
                            out.append(cur)
                        return out

                    font_size = 10.0
                    wrapped_lines = _wrap_by_width(clean_text, font_size)
                    while wrapped_lines and len(wrapped_lines) * (font_size * 1.15) > usable_h and font_size > 4.0:
                        font_size = max(4.0, font_size - 1.0)
                        wrapped_lines = _wrap_by_width(clean_text, font_size)
                    if wrapped_lines:
                        step_y = usable_h / max(1, len(wrapped_lines))
                        draw_size = max(3.5, min(font_size, step_y * 0.85))
                        for i, line in enumerate(wrapped_lines):
                            y = margin + (i + 0.8) * step_y
                            # Shrink further only if a single unbroken token exceeds max_line_w.
                            lw = fitz.get_text_length(line, fontname="helv", fontsize=draw_size)
                            line_fs = draw_size * (max_line_w / lw) if lw > max_line_w and lw > 0 else draw_size
                            pdf_page.insert_text(
                                fitz.Point(margin, min(page_h - 6.0, y)),
                                line,
                                fontsize=max(2.0, line_fs),
                                fontname="helv",
                                render_mode=3,
                            )

            if include_appendix:
                letter_w, letter_h = 612.0, 792.0
                margin = 48.0
                line_h = 14.0

                def _new_appendix_page(page_num: int, status: str, *, cont: bool = False) -> tuple[fitz.Page, float]:
                    p = pdf.new_page(width=letter_w, height=letter_h)
                    suffix = " (cont.)" if cont else ""
                    short_title = pdf_safe_text(doc_title)[:54]
                    p.insert_text(
                        fitz.Point(margin, 38.0),
                        pdf_safe_text(f"Transcript -- {short_title}{suffix}"),
                        fontsize=12,
                        fontname="hebo",
                        color=(0.08, 0.14, 0.24),
                    )
                    status_color = (0.04, 0.45, 0.30) if status == verified_label else (0.58, 0.25, 0.05)
                    p.insert_text(
                        fitz.Point(margin, 54.0),
                        pdf_safe_text(f"Page {page_num} | Status: [{status}]"),
                        fontsize=10,
                        fontname="hebo",
                        color=status_color,
                    )
                    p.draw_line(
                        fitz.Point(margin, 62.0),
                        fitz.Point(letter_w - margin, 62.0),
                        color=(0.6, 0.65, 0.72),
                        width=0.75,
                    )
                    return p, 80.0

                for page in pages:
                    status = verified_label if page.verified else unverified_label
                    ap_page, y = _new_appendix_page(page.page_number, status, cont=False)
                    ap_page.insert_text(
                        fitz.Point(margin, y),
                        pdf_safe_text(f"OCR Engine: {page.ocr_engine or 'unknown'} | Keep original scan intact as primary visual copy."),
                        fontsize=9,
                        fontname="helv",
                        color=(0.35, 0.4, 0.48),
                    )
                    y += 22.0
                    body = pdf_safe_text(page.text or "(No text recorded for this page)").splitlines()
                    for raw_line in body:
                        wrapped = textwrap.wrap(raw_line, width=84) or [""]
                        for wline in wrapped:
                            if y > letter_h - margin:
                                ap_page, y = _new_appendix_page(page.page_number, status, cont=True)
                            ap_page.insert_text(
                                fitz.Point(margin, y),
                                wline,
                                fontsize=10.5,
                                fontname="cour",
                                color=(0.08, 0.1, 0.14),
                            )
                            y += line_h

            pdf.set_metadata(
                {
                    "title": pdf_safe_text(f"{doc_title} (Searchable PDF)"),
                    "producer": producer,
                    "subject": "Verifiable dual-layer transcript generated locally",
                }
            )
            pdf.save(out_path, deflate=True, garbage=3)
        finally:
            pdf.close()
    return out_path
