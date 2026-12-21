# Proposal

## Why

The API can return full ETF detail (`GET /etf/{isin}`, `GET /amundi/{isin}`,
`GET /blackrock/{identifier}`) and per-ISIN scrape history
(`GET /etf/{isin}/history`), but there is no way to discover which ISINs are
already stored in PostgreSQL without requesting them one by one. Clients need
a lightweight inventory of the cached catalog so they can offer only the ETFs
the database actually holds.

## What Changes

- Add `GET /catalog`, a database-only listing endpoint that returns every
  stored ISIN across the JustETF, Amundi and BlackRock snapshot tables,
  deduplicated by ISIN (one item per ISIN even when present in several
  sources or languages).
- Each item contains only `isin`, `ticker`, `name` and `sources` (the sources
  that hold the ISIN); the response is `{count, etfs}` ordered by ISIN.
- Accept an optional `q` query parameter that filters items by a
  case-insensitive substring of ISIN, ticker or name.
- Return `503` when the database is not configured or unavailable, mirroring
  `GET /etf/{isin}/history`; an empty catalog is `200` with `count: 0`.
- List `/catalog` in the root endpoint index and document it in `README.md`.
- No upstream calls (JustETF, Amundi, iShares): the endpoint never scrapes.
- No pagination and no `language`/`source` filters in this change.

## Capabilities

### New Capabilities

- `etf-catalog`: deduplicated inventory of every ISIN stored in PostgreSQL
  across all sources, exposed as `GET /catalog` with `isin`, `ticker`,
  `name` and `sources` per item, an optional `q` text filter, and the
  database-unavailable error contract shared with the history endpoint.

### Modified Capabilities

- None. The existing JustETF, Amundi and BlackRock detail endpoints keep
  their response shapes and status codes unchanged.

## Impact

- Code: new `list_catalog` functions in `src/postgres_store.py` and
  `src/api_service.py`, a new route handler in `src/api.py`, and the root
  endpoint index entry.
- API: one new additive endpoint, `GET /catalog`; no breaking changes and
  no changes to existing routes.
- Tests: new store and API tests covering deduplication across the three
  sources, JSONB ticker/name extraction, the `q` filter, the
  most-recent-record rule, empty results and `503` mapping.
- Docs: `README.md` endpoint table and an example request.
- Dependencies: none; uses the existing PostgreSQL tables and pool.
