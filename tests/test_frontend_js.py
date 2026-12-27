"""Node syntax and async-guard check for LocalScribe app.js."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

APP_JS = Path(__file__).resolve().parents[1] / "src" / "localscribe" / "static" / "app.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_app_js_syntax_and_guards() -> None:
    proc = subprocess.run(["node", "--check", str(APP_JS)], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    src = APP_JS.read_text(encoding="utf-8")
    assert "busyPages: new Set()" in src
    assert "pendingSaves: new Set()" in src
    assert "openSeq" in src
    assert ".innerHTML" not in src
    html = (APP_JS.parent / "index.html").read_text(encoding="utf-8")
    assert "Checking…" in html
