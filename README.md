# LocalScribe

**100% local handwritten notes & document scans → verifiable searchable PDF.**

Built by **Pennview Labs** (`Rygiel Holdings LLC`) as a clean, general-purpose open-source tool for digitizing notebooks, journals, meeting notes, receipts, field logs, recipes, and personal archive scans without uploading files to any cloud service.

> **Scope:** LocalScribe is a general-purpose local document digitization utility provided AS-IS under the MIT License. It is **not** a hosted SaaS product or a regulated-records compliance platform.

![LocalScribe local web UI showing vault upload, OCR engine selector, and loopback LLM status](docs/localscribe-ui.png)

## Key Capabilities

- **Backend-Agnostic Local Vision AI:** Works with any OpenAI-compatible local server (Ollama, LM Studio, `llama-server`) using loopback or private LAN endpoints (RFC-1918 IPv4 / IPv6 ULA `fc00::/7`) — plus automatic offline **Tesseract OCR** CPU fallback.
- **Note on Character Set & Rendering:** Built-in PDF fonts use Latin-1 transliteration (non-Latin scripts become `?`), and uploaded PDFs are rasterized during ingestion with a normalized visual layer. Keep original source files archived if lossless originals are needed.
- **Honest Uncertainty Markers:** Prompts vision models to flag unclear ink with `[UNCERTAIN: opt1 | opt2]` or `[ILLEGIBLE]` instead of guessing.
- **Dual-Layer Archival Searchable PDF:** Keeps every normalized page image intact with an invisible wrapped searchable text layer and an optional verification appendix page showing exact review status (`VERIFIED` vs `NEEDS REVIEW`) on every page.
- **Privacy & Security by Default:** Loopback-only web UI (`127.0.0.1:8768`), a loopback Host allowlist + exact scheme/host/port `Origin` CSRF guard, strict CSP, `trust_env=False` + `follow_redirects=False` on LLM calls, scoped-IPv6/metadata/DNS-rebinding endpoint rejection, atomic SQLite (`WAL` + `secure_delete` + `BEGIN IMMEDIATE`), and owner-only (`0700`) vault directories.
- **Reusable Python Library + CLI:** Import `localscribe` modules directly in your own local-first apps, or run `localscribe scan` / `localscribe serve` from the command line.

## 60-Second Quick Start

Pick your OS — LocalScribe opens strictly on `http://127.0.0.1:8768` and keeps scans on your machine in `~/localscribe-vault` / `%USERPROFILE%\localscribe-vault` (unless you explicitly configure a private LAN inference endpoint in Local LLM Setup):

- **Windows (double-click, creates `.venv` automatically):** `scripts\launch-windows.bat`
- **macOS (double-click, creates `.venv` automatically):** `scripts/launch-macos.command`
  - *If downloaded as a ZIP:* run `chmod +x scripts/launch-macos.command` once in Terminal.
  - *If Gatekeeper blocks first launch (macOS 15+):* open **System Settings → Privacy & Security → Open Anyway**.
- **Linux / WSL2:**
  ```bash
  pip install -e ".[dev]"
  bash scripts/run-local.sh
  ```
- **CLI usage:**
  ```bash
  localscribe scan notes.png -o notes_searchable.pdf
  ```

### Connect Windows GPU Ollama (Optional — Better Handwriting Accuracy)

```powershell
ollama pull qwen2.5vl:7b
```

Then configure the endpoint in **Local LLM Setup** (e.g., `http://127.0.0.1:11434/v1` on localhost or `http://<wsl-host-ip>:11434/v1` from WSL2). Public URLs and arbitrary DNS hostnames are blocked.

## Contributing & Security

- [Contributing Guide](CONTRIBUTING.md)
- [Security Policy](SECURITY.md)
- [MIT License](LICENSE)
