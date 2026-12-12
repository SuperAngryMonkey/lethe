# Changelog

## Unreleased

- Manual unsubscribe list (`manual_unsubscribe.json` in `LETHE_HOME`): senders whose only route is a web link, or whose automatic unsubscribe failed, with sender, list ID, link and date first seen. New tools `lethe_manual_list` and `lethe_manual_done`. Scans now read the `List-Id` header.

## 0.1.0 — 2026-12-04

- First version. Microsoft 365 (`Mail.Read`, MSAL device code) and Gmail (`gmail.metadata`, loopback OAuth).
- Tools: `lethe_auth_status`, `lethe_login`, `lethe_login_finish`, `lethe_scan`, `lethe_senders`, `lethe_unsubscribe`, `lethe_report`.
- RFC 8058 one-click unsubscribe; plain links opt-in; mailto reported, never sent.
- Phishing / broken-header flags, SSRF guard on every hop, audit log (mode 600), kill switch.
- Gmail: retries quota 403s with backoff; fetches headers in chunks and stops at the cutoff date.
