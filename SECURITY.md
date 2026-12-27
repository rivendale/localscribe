# Security Policy

LocalScribe is designed for **100% local, single-user document digitization**.

## Design Boundaries
- Binds strictly to loopback (`127.0.0.1`, `::1`, `localhost`).
- Local LLM endpoints are restricted to `localhost` or literal loopback / private LAN IPs (RFC-1918 IPv4 and IPv6 ULA `fc00::/7`) with `trust_env=False` and `follow_redirects=False` (blocks DNS rebinding, proxy leaks, metadata IPs, and scoped IPv6 bypasses).
- Vault directories are created with owner-only (`0700`) permissions; symlinked roots/subdirectories are refused.
- Strict CSP (`default-src 'self'; script-src 'self'; object-src 'none'; frame-ancestors 'none'`) and exact scheme+host+port `Origin` CSRF validation on mutations.

## Reporting a Vulnerability
Please open a private GitHub Security Advisory on `rivendale/localscribe`. Do not include real personal documents in issue reports.
