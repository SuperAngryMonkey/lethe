# Changelog

## Unreleased

- Review page: `lethe_review` writes one HTML page per scan with sections for phishing-looking senders, new senders, senders still mailing after unsubscribe (with each one's 10-business-day deadline), and frequent senders with no unsubscribe header. Each row has action buttons; Copy decisions makes text that the new `lethe_apply_review` carries out (dry run first, `confirm=true` to act). Junk and rule picks come back as a to-do, since lethe cannot touch the mailbox.
- Decisions (`decisions.json` in `LETHE_HOME`): keep, unsubscribed, junk, rule and leave are remembered, so later reviews only ask about what changed. `lethe_unsubscribe` records the senders it unsubscribes.
- Senders that run several lists from one address (newsletters like TLDR) are now unsubscribed from every list, not just the newest one. Scans record each list with its newest link; a partial failure is reported as `partial: n of m lists`.

- Manual unsubscribe list (`manual_unsubscribe.json` in `LETHE_HOME`): senders whose only route is a web link, or whose automatic unsubscribe failed, with sender, list ID, link and date first seen. New tools `lethe_manual_list` and `lethe_manual_done`. Scans now read the `List-Id` header.

## 0.1.0 — 2026-12-04

- First version. Microsoft 365 (`Mail.Read`, MSAL device code) and Gmail (`gmail.metadata`, loopback OAuth).
- Tools: `lethe_auth_status`, `lethe_login`, `lethe_login_finish`, `lethe_scan`, `lethe_senders`, `lethe_unsubscribe`, `lethe_report`.
- RFC 8058 one-click unsubscribe; plain links opt-in; mailto reported, never sent.
- Phishing / broken-header flags, SSRF guard on every hop, audit log (mode 600), kill switch.
- Gmail: retries quota 403s with backoff; fetches headers in chunks and stops at the cutoff date.
