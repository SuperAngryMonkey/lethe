# Operations

## Day to day

Ask your assistant, in plain words:

- "Scan my mail for the last 90 days and show me the biggest mailing lists."
- "Show senders matching 'tldr'." → `lethe_senders(query="tldr")`
- "Unsubscribe from everything in that list except my bank, the airline and anything from the park." → the assistant builds the sender list, calls `lethe_unsubscribe` without `confirm` to show the plan, then with `confirm=true`.
- "What did you unsubscribe me from?" → `lethe_report`

Re-scan after a week or two to see who is still sending. Senders are allowed up to ten days to stop.

## Sign-in

| | Command | Lasts |
|---|---|---|
| M365 | `lethe_login` → enter code → `lethe_login_finish`, or `lethe-mcp auth` | Refresh token, renewed on use (typically 90 days of inactivity) |
| Gmail | `lethe-mcp auth` (opens a browser), or `lethe_login` | 7 days in Google's Testing mode |

`lethe_auth_status` tells you who is signed in and with what scope.

**M365 device page loops back to "Enter code" with no error:** the browser has a cached Microsoft session for a different account. Use a private window.

**AADSTS65001 (consent required):** your tenant blocks user consent. An admin must grant consent for the app (API permissions → Grant admin consent).

## Kill switch

```
touch "$LETHE_HOME/DISABLED"     # unsubscribe refuses to run
rm "$LETHE_HOME/DISABLED"        # back on
```

Or set `LETHE_DISABLED=1` in the MCP entry. Scans still work while disabled; unsubscribing does not.

## Audit log

`LETHE_HOME/audit.log`, one JSON object per line:

```json
{"ts":"2026-12-04T16:20:11+00:00","event":"unsubscribe","scan_id":"20261204-112003","addr":"news@example.com","method":"one-click","status":"unsubscribed","detail":"HTTP 200"}
```

## Reading results

| Status | Meaning | What to do |
|---|---|---|
| `unsubscribed` | Sender's one-click endpoint returned 2xx | Nothing |
| `link visited (may need a confirm click)` | Plain link loaded | Check that sender's next mail; open the link yourself if it keeps coming |
| `failed: HTTP 403/429` | Sender blocks automated requests or rate-limited | Unsubscribe by hand from one of their emails |
| `failed: HTTP 400/404` | Token expired or endpoint broken | Re-scan (newer header) and retry, or do it by hand |
| `failed: host does not resolve to a public address` | SSRF guard refused | Leave it; that URL was not safe to call |

## Removing lethe

Delete the MCP entry, delete `LETHE_HOME`, and remove the app's consent (Microsoft: My Apps → lethe → Revoke; Google: myaccount.google.com → Security → Third-party access).
