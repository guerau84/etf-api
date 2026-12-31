# Proposal

## Why

The API serves ETF data from JustETF (`/etf`), Amundi (`/amundi`),
BlackRock/iShares (`/blackrock`) and Invesco (`/invesco`), but none of those
sources cover WisdomTree's European UCITS equity ETFs (quality dividend
growth family) from the issuer. WisdomTree publishes calendar-year
performance through its `dataspanapi.wisdomtree.com` JSON API and holdings
through `www.wisdomtree.com/api/fund-holdings/{id}`, so a fifth dedicated
provider endpoint can be added following the established pattern — with two
documented caveats: the holdings endpoint sits behind a Cloudflare bot
challenge that blocks plain server-side requests, and the holdings endpoint
is keyed by a numeric WisdomTree fund id, not by ISIN.

## What Changes

- Add `GET /wisdomtree/{isin}` returning a stable, source-specific normalized
  document (identity, characteristics, top holdings, optional full
  composition, calendar-year performance), independent from the existing
  endpoints.
- Add `src/wisdomtree_client.py` mirroring `invesco_client.py`: stdlib
  `urllib` client with typed errors (reusing the scraper's `ETFError`
  hierarchy), an in-memory TTL cache and normalization to the API shape,
  with `WISDOMTREE_API_TIMEOUT` / `WISDOMTREE_CA_BUNDLE` configuration.
- Serve a **closed catalog** of the 14 unique ISINs in the curated
  ISIN → numeric-id table (the table as supplied lists 16 rows with two
  duplicates). A well-formed ISIN outside the table answers `404` without
  any upstream call; the table is a code constant in the client.
- Fetch calendar-year performance from
  `dataspanapi.wisdomtree.com/funddetails/calendar_year_performance/?isin={isin}`:
  fractions become percentages keyed by year (`calendar_year_pct` and
  `benchmark_calendar_year_pct`), and the latest row supplies `name`,
  `ticker` and `characteristics.benchmark`. An upstream `404` or empty list
  degrades to `performance: {}` (two catalog funds launched in 2025 have no
  completed calendar year upstream yet), while timeouts, network errors and
  malformed payloads propagate as `504`/`502` so transient failures are
  never cached or persisted as empty documents.
- Fetch composition from
  `www.wisdomtree.com/api/fund-holdings/{id}` using the mapped numeric id,
  on a **best-effort** basis: any failure (Cloudflare challenge `403`,
  timeout, malformed payload) yields empty `holdings`/`composition` and
  `null` counters without failing the request, mirroring Invesco's
  best-effort breakdowns.
- Cache-first serving in `api_service` (PostgreSQL snapshot → in-memory →
  live) with the usual per-key lock, shared upstream semaphore, metadata
  headers, `fresh` and `max_age`; `language` is accepted but forced to `en`.
- Persist snapshots in a new `wisdomtree_snapshots` PostgreSQL table and
  include WisdomTree in `GET /catalog`, `GET /` and `GET /health`.
- Add README documentation and network-free tests.

## Capabilities

### New Capabilities

- `wisdomtree-etf-data`: Expose WisdomTree UCITS ETF data through
  `GET /wisdomtree/{isin}` for the curated ISIN catalog, with a stable
  response contract, calendar-year performance mapping, best-effort
  holdings, cache-first retrieval, best-effort persistence and error
  mapping.

### Modified Capabilities

- `etf-catalog`: `GET /catalog` also aggregates the WisdomTree snapshot
  table (source `"wisdomtree"`), and its no-upstream-calls guarantee extends
  to WisdomTree.

## Impact

- New API route `GET /wisdomtree/{isin}`; existing routes unchanged (root `/`
  and `/health` gain a `"wisdomtree"` source entry).
- New module `src/wisdomtree_client.py`; changes to `src/api.py`,
  `src/api_service.py`, `src/postgres_store.py` (snapshot store + catalog
  union), `db/schema.sql` (new `wisdomtree_snapshots` table + index, applied
  manually since the API never creates tables), `.env.example` and
  `README.md`.
- New configuration variables `WISDOMTREE_API_TIMEOUT` (default 30) and
  `WISDOMTREE_CA_BUNDLE` (optional); no new Python dependencies.
- New tests in `tests/test_wisdomtree.py`; existing test suite must keep
  passing.
- Out of scope for v1: ISINs outside the curated table (even ones the
  performance API knows), sector/country breakdowns (neither endpoint
  supplies aggregates; both fields stay empty), characteristics beyond the
  benchmark (TER, AUM, inception, etc. are `null`), the `productUV1K` /
  `idxBmkUV1K` growth-of-1000 series, ticker resolution (ISIN only), and any
  Cloudflare-bypass mechanism for the holdings endpoint beyond browser-like
  headers.
