"""LocalScribe: 100% local handwritten notes & scans to verifiable searchable PDF."""

__version__ = "0.1.0"

from localscribe.llm_client import (
    LocalLlmClient,
    TranscriptionResult,
    ocr_tesseract_fallback,
    scrub_surrogates,
    tesseract_available,
)
from localscribe.pdf_engine import (
    FITZ_LOCK,
    PageForPdf,
    build_searchable_pdf,
    ingest_document,
    pdf_safe_text,
    preprocess_image_bytes,
)
from localscribe.security import (
    DEFAULT_LLM_URL,
    LocalOnlyViolationError,
    ensure_vault,
    is_loopback_endpoint,
    resolve_vault_dir,
    safe_vault_path,
    validate_bind_host,
    validate_local_endpoint,
)
from localscribe.vault import LocalVaultStore

__all__ = [
    "DEFAULT_LLM_URL",
    "FITZ_LOCK",
    "LocalLlmClient",
    "LocalOnlyViolationError",
    "LocalVaultStore",
    "PageForPdf",
    "TranscriptionResult",
    "__version__",
    "build_searchable_pdf",
    "ensure_vault",
    "ingest_document",
    "is_loopback_endpoint",
    "ocr_tesseract_fallback",
    "pdf_safe_text",
    "preprocess_image_bytes",
    "resolve_vault_dir",
    "safe_vault_path",
    "scrub_surrogates",
    "tesseract_available",
    "validate_bind_host",
    "validate_local_endpoint",
]
