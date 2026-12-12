# Design

## The problem

Bulk mail accumulates because unsubscribing is per-sender, per-click, and spread across hundreds of senders. Mail clients now show an Unsubscribe button, but only one message at a time. An assistant with mailbox access can see the whole picture at once, but giving an assistant broad mailbox powers to do it is the wrong trade.

lethe's answer: give the assistant **read-only header access** plus **one narrowly scoped outbound action**, the unsubscribe request the sender itself published.

## Flow

```
lethe_scan ──► read From / List-Unsubscribe / List-Unsubscribe-Post
               for every message in the window (not Sent/Drafts/Outbox)
           ──► group by sender address, keep the NEWEST header per sender
           ──► classify: one-click | link | mailto | none, plus flags
           ──► save LETHE_HOME/scans/<scan_id>.json

lethe_senders ──► page/filter the saved scan (no mailbox access)

lethe_unsubscribe(senders, confirm=false) ──► plan only
lethe_unsubscribe(senders, confirm=true)  ──► for each sender:
     one-click → POST "List-Unsubscribe=One-Click" to its https URL (RFC 8058)
     link      → skipped unless allow_link_visits=true, then GET
     mailto    → returned to the user, never sent
     flagged   → skipped unless include_flagged=true
  ──► status written back into the scan, every request appended to audit.log
```

The scan and the act are separate calls on purpose. The user (or the assistant on the user's behalf) reviews the sender list between them. Nothing touches the network outside the mailbox API until `confirm=true`.

## Why these choices

**Separate from iris.** iris's selling point is a mailbox token that cannot send. lethe must make outbound requests. Keeping them separate keeps each one's promise simple. See [ADR 0001](docs/decisions/0001-separate-from-iris.md).

**Read-only scopes.** `Mail.Read` and `gmail.metadata`. Graph exposes `internetMessageHeaders` on the list endpoint, so one paged query covers the whole window. There is no narrower Graph scope; Gmail has one (`gmail.metadata`, headers only, no bodies), and lethe uses it. See [ADR 0002](docs/decisions/0002-read-only-scopes.md).

**One-click first.** RFC 8058 one-click is a single POST with a fixed body, designed for exactly this: no cookies, no page to render, no JavaScript. Mail providers use the same mechanism behind their own Unsubscribe buttons, and Gmail and Yahoo have required it of bulk senders since 2024, so it covers most of a real inbox (96% of list senders in the first real mailbox lethe scanned). Plain links can land on a page that needs a click, so they are opt-in and reported as "visited", not "unsubscribed". See [ADR 0003](docs/decisions/0003-one-click-first.md).

**mailto is never sent.** Sending would need `Mail.Send` and break the read-only guarantee. The address is handed back so the user can send it.

**Newest header wins.** Unsubscribe URLs usually embed a per-recipient, sometimes time-limited token. The scan keeps the header from each sender's most recent message.

**Flags.** Phishing mail often carries a `List-Unsubscribe` header too, and "unsubscribing" from it confirms the address is live. lethe flags freemail senders with list headers, display names that imitate postal/tax/government brands on unrelated domains, and headers containing unrendered templates (`%%=…%%`, `{{…}}`). Flagged senders are skipped unless the caller explicitly includes them.

**SSRF guard.** The URL comes from an email anyone can send you. lethe only follows https, resolves the host, refuses non-public addresses, and re-checks every redirect hop.

**Local stdio.** The token never leaves the user's machine, installation is one command, and there is no service for the author to run or secure. A hosted variant is possible later (as iris-worker was for iris) but changes the trust model and is out of scope for 0.x.

## State

```
LETHE_HOME/           (mode 700)
  token.json          refresh token (mode 600)
  pending_flow.json   M365 device-code flow in progress (mode 600, transient)
  scans/<id>.json     saved scans with per-sender status (mode 600)
  manual_unsubscribe.json  senders to unsubscribe from by hand, kept across scans (mode 600)
  audit.log           JSONL: login, scan, unsubscribe
  DISABLED            kill switch, if present
```

## Not built, on purpose

- Moving, archiving or deleting existing mail from unsubscribed senders. It needs write scopes.
- Creating mail rules or filters. Same reason.
- Sending mailto unsubscribes. Same reason.
- Shared or delegated M365 mailboxes (`/me` only).
