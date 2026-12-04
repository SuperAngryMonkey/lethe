# 0003 — RFC 8058 one-click by default; plain links opt-in

Date: 2026-12-03 · Status: accepted

## Context

`List-Unsubscribe` can carry an https URL, a mailto, or both. RFC 8058 adds `List-Unsubscribe-Post: List-Unsubscribe=One-Click`, meaning a bare POST to the URL completes the unsubscribe. Without it, the URL is a web page that may or may not unsubscribe on load.

## Decision

Default to one-click POST only. Plain links require `allow_link_visits=true` and are reported as "visited", never "unsubscribed".

## Evidence

Manual run, 2026-12-03, 501 senders: 461 one-click POSTs returned 2xx on the first pass. Plain-link GETs mostly returned 200, but some land on a confirm page, so a 200 from them proves nothing.

## Consequences

Honest status reporting. A small number of senders need a human click.
