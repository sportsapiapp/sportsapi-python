# Changelog

## 2.1.0 — 2026-12-13

Regenerated from the API contract of 2026-12-13.

- New fields: `CalendarTournament.hostCity`, `CalendarTournament.drawSize`, `RankingRow.totalTeams`, `RankingRow.playingTeams`, `TrackedPlayer.firstName`, `TrackedPlayer.lastName`, `TrackedEvent.pointFlags`.
- New types: `IncidentDetail: values penaltyTry`, `TennisChances`, `TennisPointFlags`, `WsPointByPoint`.
- Documentation of 3 types and operations updated.

## 2.0.0 — 2026-12-12

Regenerated from the API contract of 2026-12-12.

- New operations: `GET /v2/fixtures/changed`, `GET /v2/fixtures/{id}/tracking/spots`, `GET /v2/fixtures/{id}/tracking/rally`, `GET /v2/players/{id}/pitches`.
- New field `meta.media` in the response of 168 operations.
- New fields: `ScoreSide.unplayedPeriods`, `MatchFormat.gameAdvantage`, `MatchFormat.periodScores`, `Fixture.updatedAt`, `Fixture.scheduledEndTime`, `Fixture.homePlaceholder`, `Fixture.awayPlaceholder`, `ScoreSidePatch.unplayedPeriods`, `MissingPlayer.injuryStatus`, `WeatherObservation.precipitationMm`, `FixtureSummary.homePlaceholder`, `FixtureSummary.awayPlaceholder`, `StandingsRow.expectedGoals`, `StandingsRow.expectedGoalsAgainst`, `SearchFixture.homePlaceholder`, `SearchFixture.awayPlaceholder`, `PlayerFixture.updatedAt`, `PlayerFixture.scheduledEndTime`, `PlayerFixture.homePlaceholder`, `PlayerFixture.awayPlaceholder`, `PlayerStatRanking.perSetRank`, `Circuit.trackType`, `Circuit.banking`, `Circuit.frontstretchMeters`, `Circuit.backstretchMeters`, `RaceSessionPart.winner`, `RaceSessionStats.distanceCompletedMeters`, `RaceSession.rallyDay`, `RaceSession.raceFormat`, `RaceSummary.hasTeamResults`, `Race.hasTeamResults`, `TeamRanking.year`, `TrackingSummary.scoutSpots`, `TrackingSummary.rallyEvents`, `BallFrame.side`, `TrackedEvent.fault`, `TimelineEvent.playerId`, `TimelineEvent.freeThrow`, `TimelineEvent.basketball`, `TrackingSnapshot.spots`, `TrackingSnapshot.rally`.
- New types: `IncidentDetail: values fourPoints`, `BuildUpAction: values cornerKick`, `InjuryStatus: values physicallyUnableToPerform`, `EsportsPeriodScores`, `EsportsStartingSide`, `MotorsportDriverRef`, `OvalTrackType`, `Weekday`, `RaceFormat`, `SeasonPitch`, `SeasonPitches`, `ScoutSpot`, `ScoutSpots`, `RallyBall`, `RallyPlayer`, `RallyEventType`, `RallyEvent`, `TennisFault`, `TimelineFreeThrow`, `BasketballRebound`, `BasketballReviewOutcome`, `TimelineBasketball`, `WsGames`, `WsScoutSpots`, `RallyOp`, `WsRallyEvent`.
- **Changed:** field EsportsGame.homeStartingSide: type changed; field MotorsportInfo.drivers: type changed.
- Documentation of 14 types and operations updated.

**Breaking** (compile-time, for typed code):
- `EsportsGame["homeStartingSide"]` is now `EsportsStartingSide | None` (was `CsSide | None`): besides `"ct"` and `"t"` it can be `"radiant"` or `"dire"` (a Dota 2 game's side). Migration: handle the two new values (or an `else` / `case _` branch) wherever you match on it, and annotate it as `EsportsStartingSide`.
- `MotorsportInfo["drivers"]` is now `list[MotorsportDriverRef]` (was `list[TeamRef]`); `MotorsportDriverRef` is `TeamRef` plus `racingNumber: int | None`. Migration: code that only reads it needs nothing; update annotations to `list[MotorsportDriverRef]` so a type checker accepts it.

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
