"""Command-line interface for LocalScribe (serve web UI or convert files directly)."""

from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path

import uvicorn

from localscribe.llm_client import LocalLlmClient, ocr_tesseract_fallback
from localscribe.pdf_engine import PageForPdf, build_searchable_pdf, ingest_document
from localscribe.security import DEFAULT_LLM_URL, validate_bind_host, validate_local_endpoint


def _cmd_serve(args: argparse.Namespace) -> int:
    host = validate_bind_host(args.host)
    if args.vault:
        os.environ["LOCALSCRIBE_VAULT_DIR"] = str(Path(args.vault).expanduser().resolve())
    if args.llm_url:
        os.environ["LOCALSCRIBE_LLM_URL"] = validate_local_endpoint(args.llm_url)
    uvicorn.run(
        "localscribe.app:create_app",
        factory=True,
        host=host,
        port=int(args.port),
        no_access_log=True,
    )
    return 0


def _cmd_scan(args: argparse.Namespace) -> int:
    src = Path(args.input).expanduser().resolve()
    dst = Path(args.output).expanduser().resolve()
    if not src.is_file():
        raise SystemExit(f"Input file not found: {src}")
    client = LocalLlmClient(
        base_url=validate_local_endpoint(args.llm_url),
        vision_model=args.vision_model,
    )
    use_vlm = args.engine in {"auto", "vlm"} and client.probe().get("available")
    if args.engine == "vlm" and not use_vlm:
        raise SystemExit(f"Local vision LLM unreachable at {client.base_url}")

    with tempfile.TemporaryDirectory(prefix="localscribe-cli-") as tmp:
        page_paths = ingest_document(src.read_bytes(), src.name, Path(tmp))
        pdf_pages: list[PageForPdf] = []
        for idx, p in enumerate(page_paths, start=1):
            if use_vlm:
                res = client.transcribe_image(p)
                if not res.ok and args.engine == "auto":
                    res = ocr_tesseract_fallback(p)
            else:
                res = ocr_tesseract_fallback(p)
            pdf_pages.append(
                PageForPdf(
                    page_number=idx,
                    image_path=p,
                    text=res.text,
                    verified=False,
                    ocr_engine=res.engine,
                )
            )
        build_searchable_pdf(args.title or src.stem, pdf_pages, dst, include_appendix=not args.no_appendix)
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
    p_scan.set_defaults(func=_cmd_scan)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
