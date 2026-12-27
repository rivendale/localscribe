"""End-to-end API, CSP, CSRF, OCR protection, and CLI smoke tests for LocalScribe."""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from localscribe.app import create_app
from localscribe.cli import main as cli_main


def _png_bytes() -> bytes:
    im = Image.new("RGB", (600, 180), color=(255, 255, 255))
    ImageDraw.Draw(im).text((20, 60), "ARCHIVE NOTE: recipe flour 200g", fill=(0, 0, 0))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def test_api_workflow_security_and_cleanup(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    app = create_app(vault_dir=vault, llm_url="http://127.0.0.1:1")
    client = TestClient(app, base_url="http://127.0.0.1")

    h = client.get("/api/health")
    assert h.status_code == 200
    csp = h.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert h.headers["x-content-type-options"] == "nosniff"
    assert h.headers["cache-control"] == "no-store"

    assert client.get("/api/health", headers={"Host": "evil.example.com"}).status_code == 400
    for hdrs in (
        {"Origin": "https://evil.example.com"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:9999"},
        {"Origin": "http://["},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        assert client.post("/api/config", json={"base_url": "http://127.0.0.1:11434/v1"}, headers=hdrs).status_code == 403

    up = client.post(
        "/api/documents",
        data={"title": "Recipe", "doc_type": "notes", "ocr_engine": "tesseract"},
        files={"file": ("r.png", _png_bytes(), "image/png")},
    )
    assert up.status_code == 200
    doc_id = up.json()["document"]["id"]
    page_id = up.json()["document"]["pages"][0]["id"]

    # Hand-edited draft protected unless replace_verified=true
    client.patch(f"/api/pages/{page_id}", json={"verified_text": "Flour 250g [ILLEGIBLE: sugar]", "verified": False})
    p = client.post(f"/api/pages/{page_id}/ocr?engine=tesseract&replace_verified=false").json()["page"]
    assert p["verified_text"] == "Flour 250g [ILLEGIBLE: sugar]"
    assert "[ILLEGIBLE: sugar]" in p["uncertain_spans"]

    # Searchable PDF export cleans up temp file immediately
    pdf_resp = client.get(f"/api/documents/{doc_id}/searchable.pdf")
    assert pdf_resp.status_code == 200 and pdf_resp.content.startswith(b"%PDF-")
    assert list((vault / "exports").glob(f"{doc_id}_*.pdf")) == []

    # Failed unlink retains DB row for retry
    with patch.object(Path, "unlink", side_effect=OSError("locked")):
        assert client.delete(f"/api/documents/{doc_id}").status_code == 500
    assert client.get(f"/api/documents/{doc_id}").status_code == 200

    assert client.delete(f"/api/documents/{doc_id}").status_code == 200
    assert not (vault / "uploads" / doc_id).exists()

    # CLI scan smoke check
    src_img = tmp_path / "cli_in.png"
    dst_pdf = tmp_path / "cli_out.pdf"
    src_img.write_bytes(_png_bytes())
    assert cli_main(["scan", str(src_img), "-o", str(dst_pdf), "--engine", "tesseract"]) == 0
    assert dst_pdf.is_file() and dst_pdf.read_bytes().startswith(b"%PDF-")
