"""LLM client, JSON fragment guard, surrogate scrubbing, and Tesseract tests."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from localscribe.llm_client import LocalLlmClient, ocr_tesseract_fallback, scrub_surrogates, tesseract_available
from localscribe.security import LocalOnlyViolationError


def test_llm_client_guards_and_json_rejection(tmp_path: Path, monkeypatch) -> None:
    try:
        LocalLlmClient(base_url="https://api.openai.com/v1")
    except LocalOnlyViolationError:
        pass
    else:
        raise AssertionError("Public endpoint must be rejected")

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    captured = {}
    responses = [
        {"choices": []},
        {"choices": [{"finish_reason": "length", "message": {"content": "cut"}}]},
        {"choices": [{"message": {"content": 'Here:\n```json\n{"text": "cut'}}]},
        {"choices": [{"message": {"content": 'Here: {"notes": "a", "text": "cut'}}]},
        {"choices": [{"message": {"content": '[{"text": "arr"}]'}}]},
        {"choices": [{"message": {"content": '{"text": "ok\ud83d note"}'}}]},
    ]
    idx = {"n": 0}

    class DummyResp:
        status_code = 200

        def __init__(self, payload):
            self._p = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self._p

    class DummyClient:
        def __init__(self, **kw):
            captured.update(kw)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, _u):
            return DummyResp({"data": [{"id": "m1"}]})

        def post(self, _u, json=None):
            p = responses[idx["n"]]
            idx["n"] += 1
            return DummyResp(p)

    img = tmp_path / "p.png"
    Image.new("RGB", (64, 64), color=(255, 255, 255)).save(img, format="PNG")
    with patch("localscribe.llm_client.httpx.Client", DummyClient):
        c = LocalLlmClient(base_url="http://127.0.0.1:11434/v1")
        assert c.probe()["available"] is True
        assert captured["trust_env"] is False
        assert captured["follow_redirects"] is False
        for _ in range(5):
            assert c.transcribe_image(img).ok is False
        ok = c.transcribe_image(img)
        assert ok.ok is True and "\ud83d" not in ok.text
        assert "\ud83d" not in scrub_surrogates("x\ud83dy")


def test_tesseract_smoke(tmp_path: Path) -> None:
    assert tesseract_available()
    im = Image.new("RGB", (800, 160), color=(255, 255, 255))
    ImageDraw.Draw(im).text((30, 50), "MEETING NOTES 2026", fill=(0, 0, 0))
    p = tmp_path / "n.png"
    im.save(p, format="PNG")
    res = ocr_tesseract_fallback(p)
    assert res.ok is True and ("NOTES" in res.text.upper() or "MEETING" in res.text.upper())
