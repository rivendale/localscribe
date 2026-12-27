"""Atomic SQLite local document vault (owner-only directory, WAL, secure_delete, BEGIN IMMEDIATE)."""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from localscribe.llm_client import UNCERTAIN_RE, scrub_surrogates
from localscribe.security import ensure_vault, safe_vault_path

VALID_DOC_TYPES = frozenset({"notes", "journal", "meeting", "receipt", "letter", "archive"})


_APP_EXPORT_RE = re.compile(r"^[0-9a-f]{16}_.+\.pdf$", re.IGNORECASE)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class LocalVaultStore:
    def __init__(self, vault_dir: Path | None = None, *, db_name: str = "localscribe.sqlite3") -> None:
        self.vault_dir = ensure_vault(vault_dir)
        self.db_path = safe_vault_path(self.vault_dir, db_name, subdir="db")
        self._init_schema()
        self.sweep_stale_exports()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA secure_delete = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA secure_delete = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    original_filename TEXT NOT NULL,
                    doc_type TEXT NOT NULL DEFAULT 'notes',
                    page_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pages (
                    id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    page_number INTEGER NOT NULL,
                    image_relpath TEXT NOT NULL,
                    raw_text TEXT NOT NULL DEFAULT '',
                    verified_text TEXT NOT NULL DEFAULT '',
                    uncertain_json TEXT NOT NULL DEFAULT '[]',
                    ocr_engine TEXT NOT NULL DEFAULT '',
                    ocr_notes TEXT NOT NULL DEFAULT '',
                    verified INTEGER NOT NULL DEFAULT 0,
                    verified_at TEXT,
                    manually_edited INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(document_id) REFERENCES documents(id) ON DELETE CASCADE
                );
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(pages)").fetchall()}
            if "manually_edited" not in cols:
                conn.execute("ALTER TABLE pages ADD COLUMN manually_edited INTEGER NOT NULL DEFAULT 0")

    def sweep_stale_exports(self, *, max_age_s: float = 3600.0) -> int:
        """Delete only stale app-generated temp export PDFs matching <16-hex>_*.pdf."""
        exports_dir = self.vault_dir / "exports"
        removed = 0
        cutoff = time.time() - max_age_s
        if exports_dir.exists():
            for child in list(exports_dir.iterdir()):
                if not child.is_file() or not _APP_EXPORT_RE.fullmatch(child.name):
                    continue
                try:
                    if child.stat().st_mtime <= cutoff:
                        child.unlink(missing_ok=True)
                        removed += 1
                except OSError:
                    pass
        return removed

    def remove_upload_dir(self, doc_id: str) -> list[str]:
        warnings: list[str] = []
        doc_dir = safe_vault_path(self.vault_dir, doc_id, subdir="uploads")
        if doc_dir.exists():
            for child in list(doc_dir.iterdir()):
                if child.is_file() or child.is_symlink():
                    try:
                        child.unlink(missing_ok=True)
                    except OSError as exc:
                        warnings.append(f"Could not remove {child.name}: {exc}")
            try:
                if doc_dir.exists():
                    doc_dir.rmdir()
            except OSError as exc:
                warnings.append(f"Could not remove upload folder: {exc}")
        return warnings

    def create_document(self, title: str, original_filename: str, doc_type: str = "notes") -> dict[str, Any]:
        doc_id = uuid.uuid4().hex[:16]
        now = _utc_now()
        raw_title = (title or "").strip()
        fallback_title = Path(original_filename).stem.strip() if original_filename else ""
        clean_title = (raw_title or fallback_title or "Untitled")[:120]
        clean_type = doc_type if doc_type in VALID_DOC_TYPES else "notes"
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO documents (id, title, original_filename, doc_type, page_count, created_at) VALUES (?, ?, ?, ?, 0, ?)",
                (doc_id, scrub_surrogates(clean_title), scrub_surrogates(original_filename)[:180], clean_type, now),
            )
        return self.get_document(doc_id)  # type: ignore[return-value]

    def add_page(
        self,
        document_id: str,
        page_number: int,
        image_relpath: str,
        raw_text: str,
        uncertain_spans: list[str],
        ocr_engine: str,
        ocr_notes: str = "",
    ) -> dict[str, Any]:
        page_id = uuid.uuid4().hex[:16]
        clean_text = scrub_surrogates(raw_text)
        clean_spans = [scrub_surrogates(str(s))[:200] for s in uncertain_spans[:100]]
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pages (id, document_id, page_number, image_relpath, raw_text, verified_text, uncertain_json, ocr_engine, ocr_notes, verified, manually_edited)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0)
                """,
                (
                    page_id,
                    document_id,
                    int(page_number),
                    image_relpath,
                    clean_text,
                    clean_text,
                    json.dumps(clean_spans),
                    scrub_surrogates(ocr_engine)[:80],
                    scrub_surrogates(ocr_notes)[:400],
                ),
            )
            conn.execute(
                "UPDATE documents SET page_count = (SELECT COUNT(*) FROM pages WHERE document_id = ?) WHERE id = ?",
                (document_id, document_id),
            )
        return self.get_page(page_id)  # type: ignore[return-value]

    def list_documents(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT d.*,
                       COALESCE((SELECT COUNT(*) FROM pages p WHERE p.document_id = d.id AND p.verified = 1), 0) AS verified_pages
                FROM documents d
                ORDER BY d.created_at DESC, d.rowid DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def get_document(self, doc_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
            if not row:
                return None
            pages = conn.execute(
                "SELECT * FROM pages WHERE document_id = ? ORDER BY page_number ASC",
                (doc_id,),
            ).fetchall()
        doc = dict(row)
        doc["pages"] = [self._hydrate_page(p) for p in pages]
        return doc

    def delete_document(self, doc_id: str) -> dict[str, Any]:
        doc = self.get_document(doc_id)
        if not doc:
            return {"deleted": False, "not_found": True, "warnings": []}

        warnings: list[str] = []
        warnings.extend(self.remove_upload_dir(doc_id))
        exports_dir = self.vault_dir / "exports"
        if exports_dir.exists():
            for child in list(exports_dir.glob(f"{doc_id}_*")):
                if child.is_file():
                    try:
                        child.unlink(missing_ok=True)
                    except OSError as exc:
                        warnings.append(f"Could not remove export {child.name}: {exc}")
        if warnings:
            return {"deleted": False, "not_found": False, "warnings": warnings}

        with self._tx() as conn:
            exists = conn.execute("SELECT 1 FROM documents WHERE id = ?", (doc_id,)).fetchone()
            if not exists:
                return {"deleted": False, "not_found": True, "warnings": []}
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))

        with self._connect() as conn:
            try:
                chk = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if chk is not None and chk[0] != 0:
                    warnings.append("WAL checkpoint reported busy; remnants will clear on next connection close.")
            except sqlite3.Error as exc:
                warnings.append(f"WAL checkpoint skipped: {exc}")

        return {"deleted": True, "not_found": False, "warnings": warnings}

    def _hydrate_page(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["verified"] = bool(d.get("verified"))
        d["manually_edited"] = bool(d.get("manually_edited")) or (
            (d.get("verified_text") or "").strip() != (d.get("raw_text") or "").strip()
        )
        try:
            d["uncertain_spans"] = json.loads(d.pop("uncertain_json", "[]"))
        except json.JSONDecodeError:
            d["uncertain_spans"] = []
        return d

    def get_page(self, page_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
        return self._hydrate_page(row) if row else None

    def update_page_ocr(
        self,
        page_id: str,
        raw_text: str,
        uncertain_spans: list[str],
        ocr_engine: str,
        ocr_notes: str = "",
        *,
        replace_verified: bool = False,
        ocr_ok: bool = True,
    ) -> dict[str, Any] | None:
        clean_raw = scrub_surrogates(raw_text)
        clean_notes = scrub_surrogates(ocr_notes)
        clean_engine = scrub_surrogates(ocr_engine)[:80]
        clean_spans = [scrub_surrogates(str(s))[:200] for s in uncertain_spans[:100]]

        with self._tx() as conn:
            row = conn.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
            if not row:
                return None
            current = self._hydrate_page(row)

            if not ocr_ok or (not clean_raw.strip() and (current.get("verified_text") or "").strip()):
                reason = clean_notes if not ocr_ok else "OCR returned empty text; existing transcript preserved."
                conn.execute(
                    "UPDATE pages SET ocr_notes = ? WHERE id = ?",
                    (f"OCR re-run failed ({clean_engine}): {reason}"[:400], page_id),
                )
            elif (bool(current["verified"]) or bool(current.get("manually_edited"))) and not replace_verified:
                suffix = f" ({clean_notes[:180]})" if clean_notes else ""
                note_out = f"Re-ran OCR ({clean_engine}); kept existing verified/edited transcript intact.{suffix}"
                conn.execute(
                    "UPDATE pages SET raw_text = ?, ocr_notes = ? WHERE id = ?",
                    (clean_raw, note_out[:400], page_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE pages
                    SET raw_text = ?, verified_text = ?, uncertain_json = ?, ocr_engine = ?, ocr_notes = ?, verified = 0, verified_at = NULL, manually_edited = 0
                    WHERE id = ?
                    """,
                    (
                        clean_raw,
                        clean_raw,
                        json.dumps(clean_spans),
                        clean_engine,
                        clean_notes[:400],
                        page_id,
                    ),
                )
            updated = conn.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
            return self._hydrate_page(updated) if updated else None

    def update_page_verified(self, page_id: str, verified_text: str, verified: bool) -> dict[str, Any] | None:
        clean_text = scrub_surrogates(verified_text)
        recomputed_spans = UNCERTAIN_RE.findall(clean_text)[:100]
        now = _utc_now() if verified else None
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE pages SET verified_text = ?, uncertain_json = ?, verified = ?, verified_at = ?, manually_edited = 1 WHERE id = ?",
                (clean_text, json.dumps(recomputed_spans), 1 if verified else 0, now, page_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()
            return self._hydrate_page(row) if row else None
