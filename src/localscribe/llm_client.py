"""Backend-agnostic local-only vision LLM client + Tesseract confidence-flagged fallback."""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from localscribe.security import DEFAULT_LLM_URL, LocalOnlyViolationError, validate_local_endpoint

UNCERTAIN_RE = re.compile(r"\[(?:UNCERTAIN|ILLEGIBLE)(?::[^\]]*)?\]", re.IGNORECASE)
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")

DEFAULT_VISION_SYSTEM_PROMPT = (
    "You transcribe handwritten notes, notebooks, journals, meeting notes, receipts, "
    "and scanned documents verbatim. Accuracy and honesty are critical. "
    "NEVER guess or autocomplete illegible words, dates, numbers, or names. "
    "Instead write [UNCERTAIN: best1 | best2] when unsure, or [ILLEGIBLE] when unreadable. "
    "Respond strictly with JSON matching: "
    '{"text": "<verbatim transcription preserving line breaks>", "uncertain_spans": ["<exact marker>", ...], "notes": "<brief legibility note>"}'
)


def scrub_surrogates(text: str) -> str:
    """Replace lone UTF-16 surrogates (legal in JSON, fatal in SQLite/UTF-8 responses)."""
    return _SURROGATE_RE.sub("\ufffd", text or "")


def strip_code_fence(raw: str) -> str:
    s = raw.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\s*```$", "", s)
    return s.strip()


def parse_json_object(raw: str) -> dict[str, Any] | None:
    """Parse a JSON object from LLM text, tolerating code fences and literal newlines."""
    cleaned = strip_code_fence(raw)
    try:
        parsed = json.loads(cleaned, strict=False)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1], strict=False)
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
    return None


def coerce_str_list(val: Any, *, max_items: int = 20, max_len: int = 400, inline: bool = False) -> list[str]:
    if not isinstance(val, list):
        return []
    out: list[str] = []
    for item in val:
        if isinstance(item, str):
            s = re.sub(r"\s+", " ", scrub_surrogates(item)).strip() if inline else scrub_surrogates(item).strip()
            if s:
                out.append(s[:max_len])
        if len(out) >= max_items:
            break
    return out


@dataclass
class TranscriptionResult:
    text: str
    engine: str
    uncertain_spans: list[str] = field(default_factory=list)
    notes: str = ""
    fallback_used: bool = False
    ok: bool = True


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def ocr_tesseract_fallback(image_path: Path, *, min_conf: int = 65) -> TranscriptionResult:
    """Run local tesseract TSV OCR and flag low-confidence tokens as [UNCERTAIN: ...]."""
    if not tesseract_available():
        return TranscriptionResult(
            text="[ILLEGIBLE: tesseract not installed on system]",
            engine="unavailable",
            uncertain_spans=["[ILLEGIBLE: tesseract not installed on system]"],
            notes="Install tesseract-ocr or connect a local Ollama/LM Studio/llama-server vision model.",
            fallback_used=True,
            ok=False,
        )

    try:
        proc = subprocess.run(
            ["tesseract", str(image_path), "stdout", "--psm", "6", "tsv"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return TranscriptionResult(
            text="[ILLEGIBLE]",
            engine="tesseract-error",
            uncertain_spans=["[ILLEGIBLE]"],
            notes="Tesseract timed out after 60s.",
            fallback_used=True,
            ok=False,
        )
    except OSError as exc:
        return TranscriptionResult(
            text="[ILLEGIBLE]",
            engine="tesseract-error",
            uncertain_spans=["[ILLEGIBLE]"],
            notes=scrub_surrogates(str(exc))[:200],
            fallback_used=True,
            ok=False,
        )

    if proc.returncode != 0:
        err = scrub_surrogates((proc.stderr or "tesseract failed").strip())[:200]
        return TranscriptionResult(
            text="[ILLEGIBLE]",
            engine="tesseract-error",
            uncertain_spans=["[ILLEGIBLE]"],
            notes=err,
            fallback_used=True,
            ok=False,
        )

    lines_map: dict[tuple[str, str, str, str], list[str]] = {}
    uncertain: list[str] = []
    rows = proc.stdout.splitlines()
    for row in rows[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        level, page_num, block_num, par_num, line_num = cols[0], cols[1], cols[2], cols[3], cols[4]
        if level != "5":
            continue
        word = scrub_surrogates(cols[11]).strip()
        if not word:
            continue
        try:
            conf = float(cols[10])
        except ValueError:
            conf = 0.0
        if conf < min_conf:
            marker = f"[UNCERTAIN: {word}]"
            uncertain.append(marker)
            token = marker
        else:
            token = word
        key = (page_num, block_num, par_num, line_num)
        lines_map.setdefault(key, []).append(token)

    text_lines = [" ".join(words) for words in lines_map.values() if words]
    full_text = "\n".join(text_lines).strip()
    note = (
        f"Tesseract local OCR ({len(uncertain)} low-confidence word(s) flagged below {min_conf}%). "
        "Note: cursive handwriting is transcribed much more accurately with a local vision LLM (e.g. qwen2.5vl:7b on Ollama)."
    )
    return TranscriptionResult(
        text=full_text,
        engine="tesseract",
        uncertain_spans=uncertain[:100],
        notes=note,
        fallback_used=True,
        ok=True,
    )


class LocalLlmClient:
    """OpenAI-compatible client restricted strictly to loopback or RFC-1918 local IPs (trust_env=False)."""

    def __init__(
        self,
        base_url: str = DEFAULT_LLM_URL,
        vision_model: str = "qwen2.5vl:7b",
        reasoning_model: str = "qwen3:8b",
        timeout_s: float = 120.0,
        system_prompt: str = DEFAULT_VISION_SYSTEM_PROMPT,
    ) -> None:
        self.base_url = validate_local_endpoint(base_url)
        self.vision_model = (vision_model or "qwen2.5vl:7b").strip()
        self.reasoning_model = (reasoning_model or "qwen3:8b").strip()
        self.timeout_s = max(5.0, min(300.0, float(timeout_s)))
        self.system_prompt = system_prompt

    def _validated_url(self, suffix: str) -> str:
        safe_base = validate_local_endpoint(self.base_url)
        return f"{safe_base}{suffix}"

    def probe(self) -> dict[str, Any]:
        """Probe local server models (OpenAI /models or Ollama /api/tags)."""
        try:
            url = self._validated_url("/models")
        except LocalOnlyViolationError as exc:
            return {"available": False, "endpoint": self.base_url, "models": [], "error": str(exc)}

        try:
            with httpx.Client(timeout=3.0, follow_redirects=False, trust_env=False) as client:
                resp = client.get(url)
                if resp.status_code == 200:
                    data = resp.json()
                    models = [
                        scrub_surrogates(str(m.get("id")))
                        for m in (data.get("data") or [])
                        if isinstance(m, dict) and m.get("id")
                    ]
                    return {"available": True, "endpoint": self.base_url, "models": models, "error": None}
                base_root = self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
                safe_root = validate_local_endpoint(base_root)
                resp2 = client.get(f"{safe_root}/api/tags")
                if resp2.status_code == 200:
                    data2 = resp2.json()
                    models2 = [
                        scrub_surrogates(str(m.get("name")))
                        for m in (data2.get("models") or [])
                        if isinstance(m, dict) and m.get("name")
                    ]
                    return {"available": True, "endpoint": self.base_url, "models": models2, "error": None}
                return {
                    "available": False,
                    "endpoint": self.base_url,
                    "models": [],
                    "error": f"HTTP {resp.status_code}",
                }
        except Exception as exc:
            return {
                "available": False,
                "endpoint": self.base_url,
                "models": [],
                "error": scrub_surrogates(str(exc))[:180],
            }

    def transcribe_image(self, image_path: Path, *, system_prompt: str | None = None) -> TranscriptionResult:
        """Transcribe a preprocessed page PNG via local vision LLM; returns ok=False on empty/truncated JSON."""
        url = self._validated_url("/chat/completions")
        img_b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
        payload = {
            "model": self.vision_model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": system_prompt or self.system_prompt},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "Transcribe every handwritten and printed word on this page verbatim. Flag anything uncertain.",
                        },
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{img_b64}"},
                        },
                    ],
                },
            ],
        }
        with httpx.Client(timeout=self.timeout_s, follow_redirects=False, trust_env=False) as client:
            resp = client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()

        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            return TranscriptionResult(
                text="",
                engine=f"vlm:{self.vision_model}",
                notes="Model returned empty choices array.",
                fallback_used=False,
                ok=False,
            )
        msg = choices[0].get("message") or {}
        finish_reason = str(choices[0].get("finish_reason") or "").lower()
        if finish_reason == "length":
            return TranscriptionResult(
                text="",
                engine=f"vlm:{self.vision_model}",
                notes="Model output was truncated (finish_reason=length).",
                fallback_used=False,
                ok=False,
            )
        content = scrub_surrogates(str(msg.get("content") or "")).strip()
        if not content:
            return TranscriptionResult(
                text="",
                engine=f"vlm:{self.vision_model}",
                notes="Model returned empty message content.",
                fallback_used=False,
                ok=False,
            )

        cleaned_fence = strip_code_fence(content)
        parsed = parse_json_object(content)
        if parsed and isinstance(parsed.get("text"), str):
            text = scrub_surrogates(parsed["text"]).strip()
            if not text:
                return TranscriptionResult(
                    text="",
                    engine=f"vlm:{self.vision_model}",
                    notes="Model JSON returned empty text field.",
                    fallback_used=False,
                    ok=False,
                )
            spans = coerce_str_list(parsed.get("uncertain_spans"), max_items=100, max_len=200)
            for m in UNCERTAIN_RE.findall(text):
                if m not in spans:
                    spans.append(m)
            notes = scrub_surrogates(str(parsed.get("notes") or ""))
            return TranscriptionResult(
                text=text,
                engine=f"vlm:{self.vision_model}",
                uncertain_spans=spans[:100],
                notes=notes,
                fallback_used=False,
                ok=True,
            )

        looks_like_json_fragment = (
            cleaned_fence.startswith("{")
            or cleaned_fence.startswith("[{")
            or re.match(r"^\[\s*\{", cleaned_fence) is not None
            or "```" in content
            or ("{" in content and re.search(r'"(?:text|uncertain_spans)"\s*:', content) is not None)
        )
        if looks_like_json_fragment:
            return TranscriptionResult(
                text="",
                engine=f"vlm:{self.vision_model}",
                notes="Model returned malformed or truncated JSON response.",
                fallback_used=False,
                ok=False,
            )

        spans = UNCERTAIN_RE.findall(content)
        return TranscriptionResult(
            text=content,
            engine=f"vlm:{self.vision_model}",
            uncertain_spans=spans[:100],
            notes="Model returned plain text rather than JSON; review carefully.",
            fallback_used=False,
            ok=True,
        )
