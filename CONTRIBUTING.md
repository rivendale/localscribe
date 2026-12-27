# Contributing to LocalScribe

Thanks for contributing! LocalScribe stays intentionally small, domain-neutral, and easy to audit.

1. Keep changes strictly general-purpose (no domain-specific workflows or third-party cloud uploads).
2. Pin behavior and security boundaries with unit tests (`pytest -v`).
3. Keep frontend rendering DOM-only (zero `innerHTML` sinks) and compatible with strict CSP.
4. Run before opening a PR:
   ```bash
   PYTHONPATH=src pytest -v
   ```
