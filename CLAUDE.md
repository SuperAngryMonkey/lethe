# CLAUDE.md — working on lethe

- Single-file server: `server.py`. The wheel ships only that file (`only-include` in pyproject). Keep it that way.
- Run tests: `.venv/bin/python -m pytest -q tests`. Header-parsing cases come from real mail; add a test for every new header shape you meet.
- Never add a scope. The read-only guarantee in README/SECURITY/server.json depends on `M365_SCOPES = [Mail.Read]` and `GMAIL_SCOPES = [gmail.metadata]`. Changing either is an ADR, not a patch.
- `mcp` is pinned `<2`: mcp 2.0 removed `mcp.server.fastmcp`. Before any release, build the wheel and install it into a CLEAN venv; the local .venv hides dependency breaks.
- `tests/harness_iris_token.py` scans using the iris token cache (dev only, Ghost's machine).
- Release: bump version in `pyproject.toml`, `server.py` (`__version__`), `server.json` (twice), CHANGELOG; tag `vX.Y.Z`; the publish workflow uploads to PyPI; then `mcp-publisher publish`.
- Registry description max 100 characters.
