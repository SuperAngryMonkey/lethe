# 0002 — Read-only scopes: Mail.Read and gmail.metadata

Date: 2026-12-03 · Status: accepted

## Context

Some senders accept unsubscribes only by email (`mailto:`). Supporting them needs `Mail.Send`, or at least `Mail.ReadWrite` to leave drafts.

## Decision

Request `Mail.Read` (Microsoft) and `gmail.metadata` (Google) only. mailto-only senders are reported back to the user.

## Reasons

- In the first real scan, mailto-only senders were about 2% of list senders. Not worth a write scope.
- A read-only token cannot be talked into deleting, forwarding or sending mail, whatever an assistant is told.
- `gmail.metadata` additionally cannot read message bodies. Graph has no equivalent, which SECURITY.md states plainly.

## Consequences

- No drafts for mailto senders. No archiving of existing mail from unsubscribed senders.
- Gmail's metadata scope forbids the `q=` search parameter, so Gmail scans page newest-first and stop at the cutoff date: slower on large mailboxes.
