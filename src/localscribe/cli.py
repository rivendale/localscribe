"""Command-line interface for LocalScribe (serve web UI or convert files directly)."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

import uvicorn

from localscribe.llm_client import LocalLlmClient, ocr_tesseract_fallback
from localscribe.pdf_engine import PageForPdf, build_searchable_pdf, ingest_document
from localscribe.security import DEFAULT_LLM_URL, validate_bind_host, validate_local_endpoint


def _cmd_serve(args: argparse.Namespace) -> int:
    host = validate_bind_host(args.host)
    if args.vault:
        # Preserve symlinks (do NOT .resolve()) so ensure_vault() catches and refuses symlinked roots.
        os.environ["LOCALSCRIBE_VAULT_DIR"] = os.path.abspath(os.path.expanduser(args.vault))
    if args.llm_url:
        os.environ["LOCALSCRIBE_LLM_URL"] = validate_local_endpoint(args.llm_url)
    uvicorn.run(
        "localscribe.app:create_app",
        factory=True,
        host=host,
        port=int(args.port),
        access_log=False,
    )
    return 0


def _cmd_scan(args: argparse.Namespace) -> int:
    src = Path(args.input).expanduser().resolve()
    dst = Path(args.output).expanduser().resolve()
    if not src.is_file():
        raise SystemExit(f"Input file not found: {src}")
    if dst.exists():
        try:
            same = os.path.samefile(src, dst)
        except OSError:
            same = src == dst
        if same:
            raise SystemExit("Refusing to overwrite the input file in place. Choose a different --output path.")
        if not args.force:
            raise SystemExit(f"Output file already exists: {dst} (pass --force to overwrite).")

    client = LocalLlmClient(
        base_url=validate_local_endpoint(args.llm_url),
        vision_model=args.vision_model,
    )
    use_vlm = args.engine in {"auto", "vlm"} and client.probe().get("available")
    if args.engine == "vlm" and not use_vlm:
        raise SystemExit(f"Local vision LLM unreachable at {client.base_url}")

    failed_pages: list[int] = []
    with tempfile.TemporaryDirectory(prefix="localscribe-cli-") as tmp:
        page_paths = ingest_document(src.read_bytes(), src.name, Path(tmp))
        pdf_pages: list[PageForPdf] = []
        for idx, p in enumerate(page_paths, start=1):
            if use_vlm:
                try:
                    res = client.transcribe_image(p)
                except Exception as exc:
                    if args.engine == "vlm":
                        raise SystemExit(f"Vision LLM failed on page {idx}: {exc}") from exc
                    print(f"Warning: vision LLM failed on page {idx} ({exc}); falling back to Tesseract.", file=sys.stderr)
                    res = ocr_tesseract_fallback(p)
                if not res.ok and args.engine == "auto":
                    res = ocr_tesseract_fallback(p)
            else:
                res = ocr_tesseract_fallback(p)
            if not res.ok:
                failed_pages.append(idx)
            pdf_pages.append(
                PageForPdf(
                    page_number=idx,
                    image_path=p,
                    text=res.text,
                    verified=False,
                    ocr_engine=res.engine,
                )
            )
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_out_name = tempfile.mkstemp(prefix=".localscribe_", suffix=".pdf", dir=dst.parent)
        os.close(fd)
        tmp_out = Path(tmp_out_name)
        try:
            build_searchable_pdf(args.title or src.stem, pdf_pages, tmp_out, include_appendix=not args.no_appendix)
            os.replace(tmp_out, dst)
        except Exception:
            tmp_out.unlink(missing_ok=True)
            raise

    if failed_pages:
        print(f"Warning: OCR failed on page(s) {failed_pages}; output written to {dst}", file=sys.stderr)
        return 1
    print(f"Wrote searchable PDF ({len(pdf_pages)} page(s)): {dst}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="localscribe", description="100% local handwriting/scan to searchable PDF.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Run the loopback-only LocalScribe web UI.")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8768)
    p_serve.add_argument("--vault", default=None)
    p_serve.add_argument("--llm-url", default=None)
    p_serve.set_defaults(func=_cmd_serve)

    p_scan = sub.add_parser("scan", help="Convert a PDF or image to a searchable PDF.")
    p_scan.add_argument("input", help="Input PDF, PNG, JPG, WebP, TIFF, or BMP.")
    p_scan.add_argument("-o", "--output", required=True, help="Output searchable PDF path.")
    p_scan.add_argument("--title", default="")
    p_scan.add_argument("--engine", choices=("auto", "vlm", "tesseract"), default="auto")
    p_scan.add_argument("--llm-url", default=os.environ.get("LOCALSCRIBE_LLM_URL", DEFAULT_LLM_URL))
    p_scan.add_argument("--vision-model", default=os.environ.get("LOCALSCRIBE_VISION_MODEL", "qwen2.5vl:7b"))
    p_scan.add_argument("--no-appendix", action="store_true")
    p_scan.add_argument("--force", action="store_true", help="Overwrite an existing output file (never overwrites input).")
    p_scan.set_defaults(func=_cmd_scan)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
