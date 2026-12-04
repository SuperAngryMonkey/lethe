# 0001 — lethe is its own MCP, not part of iris

Date: 2026-12-03 · Status: accepted

## Context

The capability started as a one-off run against iris's token. iris already reads mail, so adding an unsubscribe tool to iris was the obvious shortcut.

## Decision

Ship lethe as a separate package with its own app registration. iris gets, at most, a read-only "list my subscriptions" tool that makes no outbound requests.

## Reasons

- iris's guarantee is that its default token cannot send. An unsubscribe tool makes outbound requests to third parties on the user's behalf. Putting both in one server makes "what can this thing do?" harder to answer.
- Separate app registrations mean separate consent screens: a user sees exactly what each tool asks for.
- Same reasoning already applied to kairos (Planner writes): one published thing, one promise.

## Consequences

Two installs for someone who wants both. Accepted.
