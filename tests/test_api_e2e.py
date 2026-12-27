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

    # Verify [::1]:8768 IPv6 loopback host header works (GET + POST Origin allow/deny), and malformed Host returns 400 with CSP
    h6 = client.get("/api/health", headers={"Host": "[::1]:8768"})
    assert h6.status_code == 200
    p6_ok = client.post(
        "/api/config",
        json={"base_url": "http://127.0.0.1:11434/v1"},
        headers={"Host": "[::1]:8768", "Origin": "http://[::1]:8768"},
    )
    assert p6_ok.status_code == 200
    p6_bad = client.post(
        "/api/config",
        json={"base_url": "http://127.0.0.1:11434/v1"},
        headers={"Host": "[::1]:8768", "Origin": "http://127.0.0.1:8768"},
    )
    assert p6_bad.status_code == 403 and "default-src 'self'" in p6_bad.headers["content-security-policy"]
    for bad_host in ("evil.example.com", "[", "localhost:8768/x?", "localhost:99999", "localhost:abc", "::1"):
        bad_h = client.get("/api/health", headers={"Host": bad_host})
        assert bad_h.status_code == 400 and "default-src 'self'" in bad_h.headers["content-security-policy"], f"Host={bad_host!r} got {bad_h.status_code}"
    for hdrs in (
        {"Origin": "https://evil.example.com"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:9999"},
        {"Origin": "http://["},
        {"Sec-Fetch-Site": "cross-site"},
    ):
        r403 = client.post("/api/config", json={"base_url": "http://127.0.0.1:11434/v1"}, headers=hdrs)
        assert r403.status_code == 403 and "default-src 'self'" in r403.headers["content-security-policy"]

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

    # OCR rerun with effective_ok=False (empty or failed OCR) preserves existing text even when replace_verified=true
    from localscribe.llm_client import TranscriptionResult
    with patch("localscribe.app.ocr_tesseract_fallback", return_value=TranscriptionResult(text="", uncertain_spans=[], engine="tesseract", ok=False, notes="empty")):
        rr = client.post(f"/api/pages/{page_id}/ocr?engine=tesseract&replace_verified=true")
        assert rr.status_code == 200
        assert rr.json()["ocr_ok"] is False
        assert rr.json()["page"]["verified_text"] == "Flour 250g [ILLEGIBLE: sugar]"

    # Zero-page document: GET returns 200, searchable.pdf returns 409, DELETE returns 200
    from localscribe.vault import LocalVaultStore
    zero_store = LocalVaultStore(vault)
    zero_doc = zero_store.create_document("Interrupted Upload", "zero.png", "notes")
    assert client.get(f"/api/documents/{zero_doc['id']}").status_code == 200
    assert client.get(f"/api/documents/{zero_doc['id']}").json()["document"]["pages"] == []
    assert client.get(f"/api/documents/{zero_doc['id']}/searchable.pdf").status_code == 409
    assert client.delete(f"/api/documents/{zero_doc['id']}").status_code == 200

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

    # CLI scan smoke check + input!=output + --force + uvicorn.run signature check
    import inspect, uvicorn
    from unittest.mock import patch as _patch
    with _patch("localscribe.cli.uvicorn.run") as mock_run:
        assert cli_main(["serve", "--host", "127.0.0.1", "--port", "8768", "--vault", str(tmp_path / "cli_v")]) == 0
        _, kwargs = mock_run.call_args
        sig = inspect.signature(uvicorn.Config.__init__)
        for k in kwargs:
            assert k in sig.parameters, f"Invalid uvicorn.Config kwarg: {k}"
        assert kwargs.get("access_log") is False
        assert kwargs.get("factory") is True

    # Symlinked --vault must still be refused by _cmd_serve -> ensure_vault
    real_v = tmp_path / "real_v"
    real_v.mkdir()
    link_v = tmp_path / "link_v"
    link_v.symlink_to(real_v)
    import os
    from localscribe.security import ensure_vault, LocalOnlyViolationError
    with _patch("localscribe.cli.uvicorn.run"):
        cli_main(["serve", "--vault", str(link_v)])
    try:
        ensure_vault()
    except LocalOnlyViolationError:
        pass
    else:
        raise AssertionError("CLI --vault resolved symlink before ensure_vault")
    os.environ.pop("LOCALSCRIBE_VAULT_DIR", None)

    src_img = tmp_path / "cli_in.png"
    dst_pdf = tmp_path / "cli_out.pdf"
    src_img.write_bytes(_png_bytes())
    assert cli_main(["scan", str(src_img), "-o", str(dst_pdf), "--engine", "tesseract"]) == 0
    assert dst_pdf.is_file() and dst_pdf.read_bytes().startswith(b"%PDF-")

    # Refuses overwriting input in place and refuses existing output without --force
    try:
        cli_main(["scan", str(dst_pdf), "-o", str(dst_pdf), "--engine", "tesseract"])
    except SystemExit:
        pass
    else:
        raise AssertionError("CLI must refuse input == output")
    try:
        cli_main(["scan", str(src_img), "-o", str(dst_pdf), "--engine", "tesseract"])
    except SystemExit:
        pass
    else:
        raise AssertionError("CLI must refuse overwrite without --force")

    # --force overwrite succeeds when src != dst
    assert cli_main(["scan", str(src_img), "-o", str(dst_pdf), "--engine", "tesseract", "--force"]) == 0
    assert dst_pdf.is_file() and dst_pdf.read_bytes().startswith(b"%PDF-")

    # auto-mode VLM exception falls back to Tesseract and returns exit 1 when Tesseract also fails
    fail_out = tmp_path / "cli_fail.pdf"
    with (
        _patch("localscribe.cli.LocalLlmClient.probe", return_value={"available": True}),
        _patch("localscribe.cli.LocalLlmClient.transcribe_image", side_effect=RuntimeError("boom")),
        _patch("localscribe.cli.ocr_tesseract_fallback", return_value=TranscriptionResult(text="", uncertain_spans=[], engine="tesseract", ok=False, notes="no text")),
    ):
        rc = cli_main(["scan", str(src_img), "-o", str(fail_out), "--engine", "auto"])
        assert rc == 1
        assert fail_out.is_file() and fail_out.read_bytes().startswith(b"%PDF-")

    # sweep_stale_exports ignores unrelated PDFs, uppercase-hex PDFs, and fresh temp exports
    exports_dir = vault / "exports"
    user_pdf = exports_dir / "my_important_file.pdf"
    upper_hex_pdf = exports_dir / "0123456789ABCDEF_upper.pdf"
    fresh_tmp = exports_dir / "0123456789abcdef_fresh.pdf"
    old_tmp = exports_dir / "0123456789abcdef_old.pdf"
    user_pdf.write_bytes(b"%PDF-user")
    upper_hex_pdf.write_bytes(b"%PDF-upper")
    fresh_tmp.write_bytes(b"%PDF-fresh")
    old_tmp.write_bytes(b"%PDF-old")
    os.utime(upper_hex_pdf, (1000, 1000))
    os.utime(old_tmp, (1000, 1000))
    LocalVaultStore(vault)
    assert user_pdf.exists()
    assert upper_hex_pdf.exists()
    assert fresh_tmp.exists()
    assert not old_tmp.exists()
