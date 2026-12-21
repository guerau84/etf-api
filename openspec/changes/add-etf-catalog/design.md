# Design

## Context

See proposal.md for motivation. The relevant current state: PostgreSQL
holds three snapshot tables in `src/postgres_store.py` — `etfs` (JustETF,
with `ticker`, `name` and `scraped_at` columns), `amundi_snapshots` and
`blackrock_snapshots` (JSONB documents whose `ticker`/`name` live inside
`data`). All three are keyed by `(isin, language)`. The API is layered as
`postgres_store` -> `api_service` -> `api.py`, and `GET /etf/{isin}/history`
already defines the database-error contract this endpoint reuses.

## Goals / Non-Goals

**Goals:**

- One deduplicated item per stored ISIN across all three tables, with the
  small `{isin, ticker, name, sources}` shape.
- Reuse the existing service/store layering and the `503` database
  contract from the history endpoint.

**Non-Goals:**

- Pagination, `source`/`language` filters, or configurable ordering.
- Any upstream call, schema migration, or new index: the existing tables
  and their `(isin, language)` primary keys already support the scans.

## Decisions

**Route `GET /catalog`, not `/etf` or `/etf/list`.** `/etf/list` would be
captured by `GET /etf/{isin}` as `isin="list"` and rejected as invalid.
`/catalog` names the mixed-source inventory directly and collides with no
existing route.

**One `UNION ALL` over the three tables, aggregated per ISIN.** Each
branch projects `isin`, `ticker`, `name`, a source literal
(`justetf`/`amundi`/`blackrock`) and `scraped_at`; for the JSONB tables
`ticker`/`name` come from `data->>'ticker'` and `data->>'name'`, which
yield `null` when the key is absent. Grouping by ISIN collects `sources`
distinctly, and `ticker`/`name` are taken from the most recently scraped
row that provides a non-null value, implementing the spec's precedence
rule per field. Alternative considered: three separate queries merged in
Python — rejected because it multiplies round-trips and pushes
deduplication/precedence logic out of the store layer.

**Apply `q` after deduplication.** The filter runs on the aggregated
items (`ILIKE '%q%'` on isin/ticker/name in an outer query), so a match
never strips entries from `sources`. Filtering raw rows first was
rejected: a source whose stored name differs would silently disappear
from `sources`.

**Mirror the history error contract.** `postgres_store.list_catalog`
follows the module's existing conventions (skipped/`0` when unconfigured,
`-1` on failure); `api_service.list_catalog` translates those to
`DatabaseUnavailableError`, which `api.py` already maps to `503`. An
empty result is a normal `200`, not `404`.

## Risks / Trade-offs

- [Unbounded response as the cache grows] -> Items are tiny and the
  database only grows through explicit API requests, so v1 ships without
  pagination; `count` in the envelope lets a later change add
  `limit`/`offset` without breaking clients.
- [Conflicting ticker/name across sources or languages] -> The
  most-recent-non-null rule is deterministic and matches how fresh each
  stored record is; `sources` still reports every holder.
- [Same ticker on different ISINs] -> Deduplication is by ISIN only, so
  such listings stay as separate items, consistent with the BlackRock
  endpoint's ticker ambiguity handling.

## Migration Plan

No migration: tables are created by the existing `init_schema()` and the
endpoint is purely additive. Rollback is removing the route and the two
`list_catalog` functions; stored data is untouched.
