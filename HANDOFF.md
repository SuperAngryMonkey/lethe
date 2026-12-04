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

## State (2026-12-04)

- Entra app **lethe** in the 800 Pound Gorilla tenant: delegated Mail.Read + User.Read, public client flows on, no secret. Device-code sign-in verified end to end as james@bigassmonkey.com. 90-day scan under lethe's own token: 12,753 messages, 897 senders, 591 list senders (573 one-click, 9 link, 9 mailto), 7 flagged.
- Google Cloud project **lethe-516716** under monkeydivers@gmail.com: Gmail API on, consent screen External/Testing, scope gmail.metadata, test user monkeydivers@gmail.com, desktop client "lethe desktop". Client JSON lives only at ~/.config/lethe-gmail/client_secret.json on mac-studio (mode 600) — never in the repo. Loopback sign-in verified.
- Gmail lessons: a brand-new project hits "Units per minute per user" quota fast and Gmail reports it as **403**, not 429, so `_http_json` treats quota 403s as retryable. Fetching metadata for a whole 500-id page is wasteful for short windows: now chunks of 20 with early stop (14-day scan 203s → 6s).
- GitHub: SuperAngryMonkey/lethe, public. Remote is SSH.
- Dev harness `tests/harness_iris_token.py` scans using the iris token cache (no longer needed now lethe has its own app).

## Publishing checklist (same as iris / kairos)

1. Build wheel+sdist in a throwaway venv; install the WHEEL into a clean venv and run it (the mcp 2.0 trap only shows up there).
2. GitHub repo SuperAngryMonkey/lethe, public, MIT under 800 Pound Gorilla Inc.
3. PyPI `lethe-mcp` via GitHub Actions Trusted Publishing (copy kairos's publish.yml).
4. `mcp-publisher validate` then publish `io.github.SuperAngryMonkey/lethe` (description ≤ 100 chars, schema 2025-12-11).
