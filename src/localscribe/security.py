"""Privacy & local-only security guards for LocalScribe."""

from __future__ import annotations

import ipaddress
import os
import warnings
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

DEFAULT_VAULT_DIR = Path.home() / "localscribe-vault"
DEFAULT_LLM_URL = "http://127.0.0.1:11434/v1"
DEFAULT_VAULT_ENV = "LOCALSCRIBE_VAULT_DIR"

ALLOWED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

_ALLOWED_PRIVATE_V4 = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_ALLOWED_PRIVATE_V6 = (ipaddress.ip_network("fc00::/7"),)
_BLOCKED_METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)


class LocalOnlyViolationError(ValueError):
    """Raised when an operation attempts to reach a non-local endpoint or escape a vault."""


def is_loopback_endpoint(url: str) -> bool:
    """Return True if the validated URL points strictly to loopback (same machine)."""
    try:
        parsed = urlsplit((url or "").strip())
        host = (parsed.hostname or "").lower().rstrip(".")
        if host == "localhost":
            return True
        if "%" in host:
            return False
        addr = ipaddress.ip_address(host)
        if isinstance(addr, ipaddress.IPv6Address):
            if addr.scope_id is not None:
                return False
            if addr.ipv4_mapped is not None:
                addr = addr.ipv4_mapped
        return addr.is_loopback
    except ValueError:
        return False


def _is_allowed_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.scope_id is not None:
            return False
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
    if addr in _BLOCKED_METADATA_IPS:
        return False
    if addr.is_loopback:
        return True
    if addr.is_unspecified or addr.is_multicast or addr.is_link_local or addr.is_reserved:
        return False
    if isinstance(addr, ipaddress.IPv4Address):
        return any(addr in net for net in _ALLOWED_PRIVATE_V4)
    return any(addr in net for net in _ALLOWED_PRIVATE_V6)


def validate_local_endpoint(url: str) -> str:
    """Validate that an LLM endpoint URL uses strictly 'localhost' or a literal loopback/RFC-1918 IP.

    Refusing arbitrary DNS hostnames eliminates the validate-then-re-resolve DNS-rebinding gap.
    Also blocks credentials, non-HTTP(S) schemes, query/fragment, scoped IPv6, link-local metadata
    IPs (169.254.169.254, fd00:ec2::254, fe80::/10), unspecified addresses, and all public IPs.
    """
    raw = (url or "").strip()
    if not raw:
        raise LocalOnlyViolationError("LLM endpoint URL cannot be empty.")

    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise LocalOnlyViolationError(f"Malformed LLM endpoint URL: {exc}") from exc

    if parsed.scheme not in {"http", "https"}:
        raise LocalOnlyViolationError(f"Unsupported URL scheme {parsed.scheme!r}; only http/https allowed.")
    if parsed.username is not None or parsed.password is not None:
        raise LocalOnlyViolationError("Credentials in LLM endpoint URLs are forbidden.")
    if parsed.query or parsed.fragment:
        raise LocalOnlyViolationError("Query strings and fragments are not allowed in LLM base URL.")

    host = parsed.hostname
    if not host:
        raise LocalOnlyViolationError("LLM endpoint URL is missing a hostname.")

    lower_host = host.lower().rstrip(".")
    if "%" in lower_host:
        raise LocalOnlyViolationError("Scoped IPv6 addresses are not permitted in LLM endpoint URL.")
    port_suffix = f":{port}" if port is not None else ""

    if lower_host == "localhost":
        normalized_netloc = f"localhost{port_suffix}"
    else:
        try:
            ip = ipaddress.ip_address(lower_host)
        except ValueError as exc:
            raise LocalOnlyViolationError(
                f"Hostname {host!r} is not allowed (prevents DNS rebinding). "
                "Use 'localhost' or a literal loopback / RFC-1918 IP (e.g. 127.0.0.1 or 172.x.x.1)."
            ) from exc
        if not _is_allowed_ip(ip):
            raise LocalOnlyViolationError(
                f"Refusing non-local IP address {ip}; only loopback and RFC-1918 private LAN are permitted."
            )
        normalized_netloc = f"[{ip}]{port_suffix}" if isinstance(ip, ipaddress.IPv6Address) else f"{ip}{port_suffix}"

    clean_path = parsed.path.rstrip("/")
    return urlunsplit((parsed.scheme, normalized_netloc, clean_path, "", ""))


def validate_bind_host(host: str) -> str:
    """Allow binding the LocalScribe web UI strictly to loopback interfaces."""
    normalized = (host or "127.0.0.1").strip().lower().rstrip(".")
    if normalized not in ALLOWED_LOOPBACK_HOSTS:
        raise LocalOnlyViolationError(
            f"Refusing to bind LocalScribe to non-loopback host {host!r}. Allowed: 127.0.0.1, ::1, localhost."
        )
    return normalized


def safe_vault_path(vault_root: Path, *parts: str, subdir: str | None = None) -> Path:
    """Join path components and verify the resolved path remains strictly inside vault_root[/subdir]."""
    if subdir is not None and "\x00" in subdir:
        raise LocalOnlyViolationError("NUL byte in vault subdirectory path.")
    for p in parts:
        if "\x00" in str(p):
            raise LocalOnlyViolationError("NUL byte in vault path component.")

    root = vault_root.resolve()
    try:
        base = root.joinpath(subdir).resolve() if subdir else root
        base.relative_to(root)
    except ValueError as exc:
        raise LocalOnlyViolationError(f"Subdirectory escapes vault root: {subdir!r}") from exc

    if not parts:
        raise LocalOnlyViolationError("Refusing empty vault path reference.")
    try:
        candidate = base.joinpath(*parts).resolve()
    except ValueError as exc:
        raise LocalOnlyViolationError(f"Invalid vault path reference: {exc}") from exc
    if candidate == base or candidate == root:
        raise LocalOnlyViolationError(f"Refusing path equal to vault boundary: {parts!r}")
    try:
        candidate.relative_to(base)
    except ValueError as exc:
        raise LocalOnlyViolationError(f"Path escapes vault boundary ({subdir or 'root'}): {parts!r}") from exc
    return candidate


def _raw_vault_dir(
    vault_root: Path | None = None,
    *,
    env_var: str = DEFAULT_VAULT_ENV,
    default_dir: Path = DEFAULT_VAULT_DIR,
) -> Path:
    if vault_root is not None:
        return Path(vault_root)
    env_val = (os.environ.get(env_var) or "").strip()
    return Path(env_val) if env_val else default_dir


def resolve_vault_dir(
    vault_root: Path | None = None,
    *,
    env_var: str = DEFAULT_VAULT_ENV,
    default_dir: Path = DEFAULT_VAULT_DIR,
) -> Path:
    """Resolve the active vault directory from explicit arg, env var, or default_dir."""
    return _raw_vault_dir(vault_root, env_var=env_var, default_dir=default_dir).expanduser().resolve()


def ensure_vault(
    vault_root: Path | None = None,
    *,
    subdirs: tuple[str, ...] = ("uploads", "exports", "db"),
    env_var: str = DEFAULT_VAULT_ENV,
    default_dir: Path = DEFAULT_VAULT_DIR,
) -> Path:
    """Create the local vault directory tree with owner-only permissions (0700)."""
    raw_root = _raw_vault_dir(vault_root, env_var=env_var, default_dir=default_dir).expanduser()
    if raw_root.is_symlink():
        raise LocalOnlyViolationError(f"Refusing symlinked vault root directory: {raw_root}")
    root = raw_root.resolve()
    root_existed = root.exists()
    if not root_existed:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        current_mode = root.stat().st_mode & 0o777
        if root_existed:
            if current_mode & 0o077:
                warnings.warn(
                    f"Existing vault root {root} has permissive mode {oct(current_mode)}; not auto-chmodding pre-existing directory.",
                    stacklevel=2,
                )
        else:
            os.chmod(root, 0o700)
            after_mode = root.stat().st_mode & 0o777
            if after_mode & 0o077:
                warnings.warn(
                    f"Vault directory {root} has permissive mode {oct(after_mode)}; expected 0o700.",
                    stacklevel=2,
                )
    except OSError as exc:
        warnings.warn(f"Could not inspect/restrict permissions on vault root {root}: {exc}", stacklevel=2)

    for sub in subdirs:
        target = root / sub
        if target.is_symlink():
            raise LocalOnlyViolationError(f"Refusing symlinked vault directory: {target}")
        existed = target.exists()
        if not existed:
            target.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            current_mode = target.stat().st_mode & 0o777
            if existed and (current_mode & 0o077):
                warnings.warn(
                    f"Existing vault directory {target} had permissive mode {oct(current_mode)}; tightening to 0o700.",
                    stacklevel=2,
                )
            os.chmod(target, 0o700)
            after_mode = target.stat().st_mode & 0o777
            if after_mode & 0o077:
                warnings.warn(
                    f"Vault directory {target} has permissive mode {oct(after_mode)}; expected 0o700.",
                    stacklevel=2,
                )
        except OSError as exc:
            warnings.warn(f"Could not restrict permissions on vault directory {target}: {exc}", stacklevel=2)
    return root
