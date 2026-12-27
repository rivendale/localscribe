"""Regression checks for cross-platform 1-click LocalScribe launchers."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"


def test_launchers_exist_loopback_only_and_safe_batch_echo() -> None:
    run_sh = (SCRIPTS_DIR / "run-local.sh").read_text(encoding="utf-8")
    assert 'HOST="${LOCALSCRIBE_HOST:-127.0.0.1}"' in run_sh
    assert '--host "${HOST}"' in run_sh
    assert "0.0.0.0" not in run_sh

    win_bat = (SCRIPTS_DIR / "launch-windows.bat").read_text(encoding="utf-8")
    assert 'set "HOST=127.0.0.1"' in win_bat
    assert "--host %HOST% --port %PORT%" in win_bat
    assert "0.0.0.0" not in win_bat
    # Guard against unquoted cmd.exe %LOCALSCRIBE_VAULT_DIR% echo expansion (& injection)
    assert not re.search(r"^\s*echo\b.*%LOCALSCRIBE_VAULT_DIR%", win_bat, re.IGNORECASE | re.MULTILINE)
    assert "sys.version_info >= (3, 11)" in win_bat
    assert "if errorlevel 1 pause" in win_bat
    assert ' -I -c "import localscribe"' in win_bat
    assert '\\"' not in win_bat  # cmd.exe does not support \" escaping

    mac_cmd = (SCRIPTS_DIR / "launch-macos.command").read_text(encoding="utf-8")
    assert 'HOST="127.0.0.1"' in mac_cmd
    assert '--host "${HOST}" --port "${PORT}"' in mac_cmd
    assert "0.0.0.0" not in mac_cmd
    assert "sys.version_info >= (3, 11)" in mac_cmd
    assert ' -I -c "import localscribe"' in mac_cmd


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not installed")
def test_posix_launchers_pass_bash_syntax_check() -> None:
    for name in ("run-local.sh", "launch-macos.command"):
        proc = subprocess.run(["bash", "-n", str(SCRIPTS_DIR / name)], capture_output=True, text=True, timeout=10)
        assert proc.returncode == 0, f"bash -n failed for {name}: {proc.stderr}"
