# Changelog

## 1.3.0 — 2026-12-09

Regenerated from the API contract of 2026-12-09.

- New fields: `Incident.key`, `TeamDetail.relatedTeams`, `AgencyDetail.image`.
- Documentation of 1 type or operation updated.

## 1.2.0 — 2026-12-08

Regenerated from the API contract of 2026-12-07.

- New fields: `LiveWireEvent.correction`.
- New types: `InjuryStatus: values questionable`.
- Documentation of 7 types and operations updated.

## 1.1.0 — 2026-12-07

Regenerated from the API contract of 2026-12-07.

- New fields: `OddsChoice.settlement`, `TrackedEvent.violation`.
- New types: `OddsSettlement`, `TennisViolation`.
- Documentation of 48 types and operations updated.

## 1.0.0 — 2026-12-04

First release.

- `SportsAPI` (sync) and `AsyncSportsAPI` (asyncio) over `httpx`: one method per API operation,
  every response typed as a `TypedDict` envelope (`data`, `meta`).
- Errors per status: `BadRequestError`, `AuthenticationError`, `PaymentRequiredError`
  (402 `free_trial_ended`, with `upgrade_url`), `PermissionDeniedError`, `NotFoundError`,
  `RateLimitError`, `UnavailableError`, `ServerError`, `APIConnectionError`, `APITimeoutError`.
- Retries on 429 `rate_limited` and 503 (`Retry-After` in seconds or as an HTTP date, at most
  60 s), and on a GET's connection error or timeout; `client.last_rate_limit` and
  `error.rate_limit` from the `RateLimit-*` headers.
- `…_pages` iterators for paged operations, following `meta.nextCursor` where the API gives one.
- `client.stream([...])`: the WebSocket stream (protocol 5) with tickets, per-channel state,
  seq tracking and resync, reconnects with `lastSeq`, silent-connection detection,
  `on_reconnected`, `on_error` and `connect_options`.
