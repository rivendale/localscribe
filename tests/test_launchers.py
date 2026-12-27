"""Regression checks for cross-platform 1-click LocalScribe launchers."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
_FORBIDDEN_SCOPE_RE = re.compile(r"\b(hipaa|veteran|vetscribe|va\.gov|38\s*cfr|rx\s*6700\s*xt)\b", re.IGNORECASE)


def test_launchers_exist_loopback_only_and_clean_scope() -> None:
    for name in ("run-local.sh", "launch-windows.bat", "launch-macos.command"):
        path = SCRIPTS_DIR / name
        assert path.is_file(), f"Missing launcher: {path}"
        text = path.read_text(encoding="utf-8")
        assert "127.0.0.1" in text, f"{name} must bind strictly to loopback 127.0.0.1"
        assert "0.0.0.0" not in text, f"{name} must never bind to 0.0.0.0"
        assert not _FORBIDDEN_SCOPE_RE.search(text), f"{name} contains out-of-scope terminology"


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_posix_launchers_pass_bash_syntax_check() -> None:
    for name in ("run-local.sh", "launch-macos.command"):
        proc = subprocess.run(["bash", "-n", str(SCRIPTS_DIR / name)], capture_output=True, text=True, timeout=10)
        assert proc.returncode == 0, f"bash -n failed for {name}: {proc.stderr}"
