"""FastAPI application for LocalScribe (loopback-only, Host/Origin guarded, strict CSP)."""

from __future__ import annotations

import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from localscribe.llm_client import LocalLlmClient, ocr_tesseract_fallback, scrub_surrogates, tesseract_available
from localscribe.pdf_engine import MAX_UPLOAD_BYTES, PageForPdf, build_searchable_pdf, ingest_document
from localscribe.security import (
    DEFAULT_LLM_URL,
    LocalOnlyViolationError,
    is_loopback_endpoint,
    safe_vault_path,
    validate_local_endpoint,
)
from localscribe.vault import LocalVaultStore

STATIC_DIR = Path(__file__).parent / "static"
_ID_RE = re.compile(r"^[a-f0-9]{16}$")
_MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 2 * 1024 * 1024
_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


_HOST_IPV6_RE = re.compile(r"^\[([0-9a-f:]+)\](?::([0-9]{1,5}))?$")
_HOST_PLAIN_RE = re.compile(r"^([a-z0-9.-]+?)\.?(?::([0-9]{1,5}))?$")


def _extract_host(raw_host: str) -> str:
    h = (raw_host or "").strip().lower()
    if not h:
        return ""
    if h.startswith("["):
        m = _HOST_IPV6_RE.fullmatch(h)
    else:
        m = _HOST_PLAIN_RE.fullmatch(h)
    if not m:
        return ""
    host, port = m.group(1), m.group(2)
    if port is not None:
        port_num = int(port)
        if not (1 <= port_num <= 65535):
            return ""
    return host


def _apply_security_headers(resp, path: str) -> None:
    resp.headers["Content-Security-Policy"] = STRICT_CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"

STRICT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data: blob:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'self'"
)


def _check_id(value: str) -> str:
    if not _ID_RE.fullmatch(value or ""):
        raise HTTPException(status_code=400, detail="Invalid identifier format.")
    return value


def _cleanup_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _expected_origin(request) -> str:
    scheme = (request.scope.get("scheme") or "http").lower()
    host = (request.headers.get("host") or "").strip().lower()
    return f"{scheme}://{host}"


def _read_bounded_upload(file_obj, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = file_obj.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(status_code=413, detail="File exceeds 50 MB safety limit.")
        chunks.append(chunk)
    return b"".join(chunks)


class LlmConfigUpdate(BaseModel):
    base_url: str
    vision_model: str = Field(default="qwen2.5vl:7b", max_length=120)


class PagePatch(BaseModel):
    verified_text: str = Field(max_length=100_000)
    verified: bool = True


def create_app(
    vault_dir: Path | None = None,
    llm_url: str | None = None,
    vision_model: str | None = None,
) -> FastAPI:
    store = LocalVaultStore(vault_dir)
    initial_url = validate_local_endpoint(llm_url or os.environ.get("LOCALSCRIBE_LLM_URL", DEFAULT_LLM_URL))
    runtime_cfg: dict[str, str] = {
        "base_url": initial_url,
        "vision_model": (vision_model or os.environ.get("LOCALSCRIBE_VISION_MODEL", "qwen2.5vl:7b")).strip(),
    }
    upload_sem = threading.Semaphore(2)

    def _client() -> LocalLlmClient:
        return LocalLlmClient(base_url=runtime_cfg["base_url"], vision_model=runtime_cfg["vision_model"])

    def _run_ocr(image_path: Path, engine_mode: str) -> tuple[str, list[str], str, str, bool]:
        fallback_note = ""
        if engine_mode == "tesseract":
            res = ocr_tesseract_fallback(image_path)
            return res.text, res.uncertain_spans, res.engine, res.notes, res.ok
        if engine_mode in {"auto", "vlm"}:
            client = _client()
            probe = client.probe()
            if probe.get("available"):
                try:
                    res = client.transcribe_image(image_path)
                    if res.ok or engine_mode == "vlm":
                        return res.text, res.uncertain_spans, res.engine, res.notes, res.ok
                    fallback_note = f"Vision LLM returned unusable output ({res.notes}); fell back to Tesseract. "
                except Exception as exc:
                    if engine_mode == "vlm":
                        raise HTTPException(
                            status_code=502,
                            detail=f"Local vision LLM failed: {scrub_surrogates(str(exc))[:180]}",
                        ) from exc
                    fallback_note = f"Vision LLM failed ({scrub_surrogates(str(exc))[:120]}); fell back to Tesseract. "
            elif engine_mode == "vlm":
                raise HTTPException(
                    status_code=503,
                    detail=f"Local vision LLM unreachable at {runtime_cfg['base_url']} ({probe.get('error')}).",
                )
            else:
                fallback_note = f"Vision LLM offline ({probe.get('error') or 'unreachable'}); fell back to Tesseract. "
        res = ocr_tesseract_fallback(image_path)
        return res.text, res.uncertain_spans, res.engine, (fallback_note + (res.notes or "")).strip(), res.ok

    def _safe_filename(name: str, fallback: str) -> str:
        base = re.sub(r"[^A-Za-z0-9._-]+", "_", name or "").strip("._")
        return base[:80] or fallback

    app = FastAPI(title="LocalScribe", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def security_and_csrf_middleware(request, call_next):
        req_path = request.scope.get("path", "")
        req_host = _extract_host(request.headers.get("host") or "")
        if req_host not in _ALLOWED_HOSTS:
            resp = JSONResponse(status_code=400, content={"detail": "Invalid host header."})
            _apply_security_headers(resp, req_path)
            return resp
        if request.method in _STATE_CHANGING_METHODS:
            if (request.headers.get("sec-fetch-site") or "").strip().lower() == "cross-site":
                resp = JSONResponse(status_code=403, content={"detail": "Cross-site state-changing requests are blocked."})
                _apply_security_headers(resp, req_path)
                return resp
            origin = (request.headers.get("origin") or "").strip()
            if origin:
                try:
                    parsed_o = urlsplit(origin)
                except ValueError:
                    resp = JSONResponse(status_code=403, content={"detail": "Malformed Origin header."})
                    _apply_security_headers(resp, req_path)
                    return resp
                o_norm = f"{parsed_o.scheme.lower()}://{parsed_o.netloc.lower()}" if parsed_o.scheme and parsed_o.netloc else ""
                if not o_norm or o_norm != _expected_origin(request):
                    resp = JSONResponse(status_code=403, content={"detail": "Cross-origin requests are blocked."})
                    _apply_security_headers(resp, req_path)
                    return resp
            if req_path == "/api/documents":
                cl_raw = request.headers.get("content-length")
                if cl_raw is not None:
                    try:
                        if int(cl_raw) > _MAX_REQUEST_BYTES:
                            resp = JSONResponse(status_code=413, content={"detail": "Upload exceeds 50 MB safety limit."})
                            _apply_security_headers(resp, req_path)
                            return resp
                    except ValueError:
                        resp = JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header."})
                        _apply_security_headers(resp, req_path)
                        return resp

        resp = await call_next(request)
        _apply_security_headers(resp, req_path)
        return resp

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "vault_dir": str(store.vault_dir),
            "tesseract_available": tesseract_available(),
            "llm": _client().probe(),
            "llm_is_loopback": is_loopback_endpoint(runtime_cfg["base_url"]),
            "config": dict(runtime_cfg),
        }

    @app.post("/api/config")
    def update_config(body: LlmConfigUpdate) -> dict[str, Any]:
        try:
            validated = validate_local_endpoint(body.base_url)
        except LocalOnlyViolationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        runtime_cfg["base_url"] = validated
        runtime_cfg["vision_model"] = body.vision_model.strip() or "qwen2.5vl:7b"
        return {
            **runtime_cfg,
            "is_loopback": is_loopback_endpoint(validated),
            "probe": _client().probe(),
        }

    @app.get("/api/documents")
    def list_documents() -> dict[str, Any]:
        return {"documents": store.list_documents()}

    @app.post("/api/documents")
    def upload_document(
        file: UploadFile = File(...),
        title: str = Form(default=""),
        doc_type: str = Form(default="notes"),
        ocr_engine: str = Form(default="auto"),
    ) -> dict[str, Any]:
        if ocr_engine not in {"auto", "vlm", "tesseract"}:
            raise HTTPException(status_code=400, detail="Invalid ocr_engine.")
        if not upload_sem.acquire(blocking=False):
            raise HTTPException(status_code=429, detail="Another upload is currently processing; please wait.")
        try:
            raw = _read_bounded_upload(file.file, MAX_UPLOAD_BYTES)
            orig_name = file.filename or "upload.png"
            doc = store.create_document(title=title, original_filename=orig_name, doc_type=doc_type)
            doc_dir = safe_vault_path(store.vault_dir, doc["id"], subdir="uploads")
            try:
                page_paths = ingest_document(raw, orig_name, doc_dir)
                for idx, p_path in enumerate(page_paths, start=1):
                    if store.get_document(doc["id"]) is None:
                        store.remove_upload_dir(doc["id"])
                        raise HTTPException(status_code=409, detail="Document was deleted while uploading.")
                    rel = str(p_path.relative_to(store.vault_dir))
                    text, spans, eng, notes, _ok = _run_ocr(p_path, ocr_engine)
                    if store.get_document(doc["id"]) is None:
                        store.remove_upload_dir(doc["id"])
                        raise HTTPException(status_code=409, detail="Document was deleted while uploading.")
                    store.add_page(doc["id"], idx, rel, text, spans, eng, notes)
            except HTTPException:
                store.delete_document(doc["id"])
                store.remove_upload_dir(doc["id"])
                raise
            except ValueError as exc:
                store.delete_document(doc["id"])
                store.remove_upload_dir(doc["id"])
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            except Exception as exc:
                store.delete_document(doc["id"])
                store.remove_upload_dir(doc["id"])
                raise HTTPException(status_code=400, detail=f"Could not process file: {scrub_surrogates(str(exc))[:160]}") from exc
            return {"document": store.get_document(doc["id"])}
        finally:
            upload_sem.release()

    @app.get("/api/documents/{doc_id}")
    def get_document(doc_id: str) -> dict[str, Any]:
        _check_id(doc_id)
        doc = store.get_document(doc_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found.")
        return {"document": doc}

    @app.delete("/api/documents/{doc_id}")
    def delete_document(doc_id: str) -> dict[str, Any]:
        _check_id(doc_id)
        res = store.delete_document(doc_id)
        if not res["deleted"]:
            if res.get("not_found"):
                raise HTTPException(status_code=404, detail="Document not found.")
            raise HTTPException(
                status_code=500,
                detail=f"Deletion incomplete (retained for retry): {'; '.join(res.get('warnings') or [])}",
            )
        return {"id": doc_id, **res}

    @app.get("/api/pages/{page_id}/image")
    def get_page_image(page_id: str):
        _check_id(page_id)
        page = store.get_page(page_id)
        if not page:
            raise HTTPException(status_code=404, detail="Page not found.")
        img_path = safe_vault_path(store.vault_dir, page["image_relpath"])
        if not img_path.exists():
            raise HTTPException(status_code=404, detail="Page image missing.")
        return FileResponse(img_path, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.post("/api/pages/{page_id}/ocr")
    def rerun_page_ocr(
        page_id: str,
        engine: str = Query(default="auto"),
        replace_verified: bool = Query(default=False),
    ) -> dict[str, Any]:
        _check_id(page_id)
        if engine not in {"auto", "vlm", "tesseract"}:
            raise HTTPException(status_code=400, detail="Invalid OCR engine.")
        page = store.get_page(page_id)
        if not page:
            raise HTTPException(status_code=404, detail="Page not found.")
        img_path = safe_vault_path(store.vault_dir, page["image_relpath"])
        text, spans, eng, notes, ok = _run_ocr(img_path, engine)
        effective_ok = bool(ok) and (bool(text.strip()) or not (page.get("verified_text") or "").strip())
        updated = store.update_page_ocr(page_id, text, spans, eng, notes, replace_verified=replace_verified, ocr_ok=effective_ok)
        if updated is None:
            raise HTTPException(status_code=404, detail="Page was deleted while running OCR.")
        return {"page": updated, "ocr_ok": effective_ok}

    @app.patch("/api/pages/{page_id}")
    def patch_page(page_id: str, body: PagePatch) -> dict[str, Any]:
        _check_id(page_id)
        updated = store.update_page_verified(page_id, body.verified_text, body.verified)
        if not updated:
            raise HTTPException(status_code=404, detail="Page not found.")
        return {"page": updated}

    @app.get("/api/documents/{doc_id}/searchable.pdf")
    def export_searchable_pdf(doc_id: str, appendix: bool = Query(default=True)):
        _check_id(doc_id)
        doc = store.get_document(doc_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found.")
        if not doc.get("pages"):
            raise HTTPException(status_code=409, detail="Document has no pages yet; wait for upload to finish.")
        pages = [
            PageForPdf(
                page_number=p["page_number"],
                image_path=safe_vault_path(store.vault_dir, p["image_relpath"]),
                text=p["verified_text"],
                verified=bool(p["verified"]),
                ocr_engine=p["ocr_engine"],
            )
            for p in doc["pages"]
        ]
        out_name = f"{_safe_filename(doc['title'], doc['id'])}_searchable.pdf"
        exports_dir = store.vault_dir / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f"{doc['id']}_", suffix=".pdf", dir=exports_dir)
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            build_searchable_pdf(doc["title"], pages, tmp_path, include_appendix=appendix)
        except Exception:
            _cleanup_file(tmp_path)
            raise
        return FileResponse(
            tmp_path,
            media_type="application/pdf",
            filename=out_name,
            headers={"Cache-Control": "no-store"},
            background=BackgroundTask(_cleanup_file, tmp_path),
        )

    @app.exception_handler(LocalOnlyViolationError)
    async def handle_local_violation(_req, exc: LocalOnlyViolationError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
    return app
