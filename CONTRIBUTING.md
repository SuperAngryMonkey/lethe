# Contributing

Issues and pull requests welcome.

- **Found a `List-Unsubscribe` header lethe misreads?** Open an issue with the header value (replace your address and any token with `X`). Each one becomes a test in `tests/test_parse.py`.
- **A sender lethe flags wrongly, or one it should flag?** Same: include the From line and why.
- **Scope changes** (anything that would let lethe write, send or move mail) will not be merged. That is the point of the project. See `docs/decisions/0002-read-only-scopes.md`.

Development:

```
python3 -m venv .venv && .venv/bin/pip install -e . pytest
.venv/bin/python -m pytest -q tests
```
