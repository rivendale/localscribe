"""Security and privacy boundary tests for LocalScribe."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import localscribe.security as security
from localscribe.security import (
    LocalOnlyViolationError,
    ensure_vault,
    is_loopback_endpoint,
    resolve_vault_dir,
    safe_vault_path,
    validate_bind_host,
    validate_local_endpoint,
)


@pytest.mark.parametrize(
    "url,expected_loopback",
    [
        ("http://127.0.0.1:11434/v1", True),
        ("http://localhost:11434/v1/", True),
        ("http://localhost.:11434/v1/", True),
        ("http://[::1]:1234/v1", True),
        ("http://192.168.1.50:11434/v1", False),
        ("http://172.24.16.1:11434/v1", False),
        ("http://10.0.0.5:8080/v1", False),
        ("https://127.0.0.1:8443/v1", True),
    ],
)
def test_allows_loopback_and_rfc1918_endpoints(url: str, expected_loopback: bool) -> None:
    cleaned = validate_local_endpoint(url)
    assert not cleaned.endswith("/")
    assert not cleaned.startswith("http://localhost.")
    assert is_loopback_endpoint(cleaned) is expected_loopback


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "ftp://127.0.0.1:21/v1",
        "file:///etc/passwd",
        "http://user:pass@127.0.0.1:11434/v1",
        "http://127.0.0.1:11434/v1?key=abc",
        "http://127.0.0.1:11434/v1#frag",
        "https://api.openai.com/v1",
        "http://ollama.internal:11434/v1",
        "http://localhost.evil.com:11434/v1",
        "http://8.8.8.8:11434/v1",
        "http://172.32.0.1:11434/v1",
        "http://100.64.0.1:11434/v1",
        "http://2130706433:11434/v1",
        "http://0x7f000001:11434/v1",
        "http://169.254.169.254/latest/meta-data",
        "http://[fd00:ec2::254]/latest/meta-data",
        "http://[fd00:ec2::254%1]/latest/meta-data",
        "http://[fe80::1]:11434/v1",
        "http://0.0.0.0:11434/v1",
        "http://[::ffff:8.8.8.8]:11434/v1",
        "http://127.0.0.1:99999/v1",
        "http://[::1/v1",
    ],
)
def test_blocks_non_local_and_unsafe_endpoints(bad_url: str) -> None:
    with pytest.raises(LocalOnlyViolationError):
        validate_local_endpoint(bad_url)


def test_bind_host_and_vault_containment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert validate_bind_host("127.0.0.1") == "127.0.0.1"
    with pytest.raises(LocalOnlyViolationError):
        validate_bind_host("0.0.0.0")

    fake_default = tmp_path / "default-vault"
    monkeypatch.setattr(security, "DEFAULT_VAULT_DIR", fake_default)
    monkeypatch.setenv("LOCALSCRIBE_VAULT_DIR", "   ")
    assert resolve_vault_dir(env_var="LOCALSCRIBE_VAULT_DIR", default_dir=security.DEFAULT_VAULT_DIR) == fake_default.resolve()

    vault = ensure_vault(tmp_path / "vault")
    if os.name == "posix":
        assert (vault.stat().st_mode & 0o777) == 0o700
    with pytest.raises(LocalOnlyViolationError):
        safe_vault_path(vault, "..", "etc", "passwd")
    with pytest.raises(LocalOnlyViolationError):
        safe_vault_path(vault, "../db/localscribe.sqlite3", subdir="uploads")
    with pytest.raises(LocalOnlyViolationError):
        safe_vault_path(vault, "a\x00.png", subdir="uploads")

    real_dir = tmp_path / "real"
    real_dir.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real_dir)
    with pytest.raises(LocalOnlyViolationError):
        ensure_vault(link)
