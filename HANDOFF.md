# HANDOFF — development history, not user documentation

## Origin (2026-12-03)

Grew out of a one-off cleanup: Cyrano scanned 90 days of Ghost's two mailboxes (800 PG: 13,042 messages / 898 senders; park: 1,659) via the iris token cache, Ghost picked 68 keeps on a checklist page, and 478 of 501 senders were unsubscribed by RFC 8058 one-click POST from mac-studio. lethe packages that flow.

Decisions (Ghost, 2026-12-03): separate MCP (not folded into iris — iris's no-send identity is load-bearing); M365 + Gmail at launch; Mail.Read only (mailto-only senders reported, not drafted); name **lethe**. iris also gets a scan-only subscription tool (no outbound actions).

## Lessons from the manual run, baked in

- Graph `$select=internetMessageHeaders` works on the list endpoint — no per-message GET needed.
- List-Unsubscribe headers arrive RFC 2047-encoded (`=?us-ascii?Q?...`), HTML-escaped (`&amp;`), with folded whitespace inside URLs, and as bare URLs without angle brackets. `parse_list_unsubscribe` handles all four (tests/test_parse.py).
- Some senders ship unrendered templates (`%%=CONCAT(CloudPagesURL(...))%%` — Spartan, Mariner Finance). Flagged, not attempted.
- Failures seen: 403 (Coinbase, Geneanet, GunStuff), 429 (Shop), 400 on GET to Brightline's click-tracker, a CNN cert error. Expect ~3% to need a human.
- Phishing senders carried List-Unsubscribe too ("U.S. Postal" @btrzt.com, "BOI" filing scams, "Bittrex" @ucbcomedy.com). Hence the flags.

## State

- 0.1.0 code written, unit tests for header parsing / flags / SSRF guard pass.
- NOT YET: own Entra app "lethe" (Mail.Read), live M365 run under lethe's own app, any Gmail run (needs a Google Cloud project + desktop client), GitHub repo, PyPI, MCP registry.
- Dev harness `tests/harness_iris_token.py` runs a scan using the iris token cache (Mail.ReadWrite reads fine) so the scan path can be tested before lethe has an app.

## Publishing checklist (same as iris / kairos)

1. Build wheel+sdist in a throwaway venv; install the WHEEL into a clean venv and run it (the mcp 2.0 trap only shows up there).
2. GitHub repo SuperAngryMonkey/lethe, public, MIT under 800 Pound Gorilla Inc.
3. PyPI `lethe-mcp` via GitHub Actions Trusted Publishing (copy kairos's publish.yml).
4. `mcp-publisher validate` then publish `io.github.SuperAngryMonkey/lethe` (description ≤ 100 chars, schema 2025-12-11).
