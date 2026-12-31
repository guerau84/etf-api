# Proposal

## Why

The API serves ETF data from JustETF (`/etf`), Amundi (`/amundi`),
BlackRock/iShares (`/blackrock`) and Invesco (`/invesco`), but J.P. Morgan
Asset Management publishes a large range of European UCITS ETFs (equity,
bond, active and BetaBuilders ranges, e.g. `IE00BJRCLL96`,
`IE00BF59RW70`) that none of those sources cover from the issuer. J.P.
Morgan's product pages are backed by an internal JSON API
(`FundsMarketingHandler/product-data`, one GET per ISIN returning identity,
characteristics, full holdings, sector/country breakdowns and performance),
so a fifth dedicated provider endpoint can be added following the
established pattern.

## What Changes

- Add `GET /jpmorgan/{isin}` returning a stable, source-specific normalized
  document (identity, characteristics, top holdings, countries, sectors,
  BlackRock-style performance, optional full composition), independent from
  the existing endpoints.
- Add `src/jpmorgan_client.py` mirroring `invesco_client.py`: stdlib-only
  `urllib` client for the `FundsMarketingHandler/product-data` endpoint with
  typed errors (reusing the scraper's `ETFError` hierarchy), an in-memory
  TTL cache and normalization to the API shape. A single upstream GET per
  cache miss supplies holdings, breakdowns and performance.
- ETF-only in v1: products whose `fundTypeCode` is not `N_ETF` (e.g. J.P.
  Morgan Luxembourg mutual funds, which use a different holdings plane)
  are treated as not found.
- Pass the requested `language` through to the upstream locale
  (`country`/`language` pairs verified live: `es→es`, `en→gb`, `de→de`,
  `fr→fr`, `it→it`, `pt→pt`; anything else falls back to the supplied
  `es` plane), following the Amundi resolution (explicit parameter, then
  `Accept-Language`, then `es`).
- Map unknown ISINs to `404` when J.P. Morgan answers an empty document
  (`{"fundData":null}` or an all-null `fundData` template). Accepted
  limitation: some unknown/non-J.P.-Morgan ISINs make the upstream answer
  HTTP 500 HTML, indistinguishable from a real upstream failure, so they
  surface as `502`.
- Cache-first serving in `api_service` (PostgreSQL snapshot → in-memory →
  live) with the usual per-key lock, shared upstream semaphore, metadata
  headers, `fresh` and `max_age`.
- Persist snapshots in a new `jpmorgan_snapshots` PostgreSQL table and
  include J.P. Morgan in `GET /catalog`, `GET /` and `GET /health`.
- Add `JPMORGAN_API_TIMEOUT` / `JPMORGAN_CA_BUNDLE` configuration, README
  documentation and network-free tests.

## Capabilities

### New Capabilities

- `jpmorgan-etf-data`: Expose J.P. Morgan UCITS ETF data through
  `GET /jpmorgan/{isin}` with a stable response contract, ETF-only product
  filtering, language passthrough to verified upstream locales,
  BlackRock-style performance, cache-first retrieval, best-effort
  persistence and error mapping.

### Modified Capabilities

- `etf-catalog`: `GET /catalog` also aggregates the J.P. Morgan snapshot
  table (source `"jpmorgan"`), and its no-upstream-calls guarantee extends
  to J.P. Morgan.

## Impact

- New API route `GET /jpmorgan/{isin}`; existing routes unchanged (root `/`
  and `/health` gain a `"jpmorgan"` source entry).
- New module `src/jpmorgan_client.py`; changes to `src/api.py`,
  `src/api_service.py`, `src/postgres_store.py` (snapshot store + catalog
  union), `db/schema.sql` (new `jpmorgan_snapshots` table + index, applied
  manually since the API never creates tables), `.env.example` and
  `README.md`.
- New configuration variables `JPMORGAN_API_TIMEOUT` (default 30) and
  `JPMORGAN_CA_BUNDLE` (optional); no new Python dependencies.
- New tests in `tests/test_jpmorgan.py` (plus store/catalog coverage);
  existing test suite must keep passing.
- Out of scope for v1: non-ETF J.P. Morgan funds (mutual funds/ETCs on
  other planes), ticker resolution (ISIN only), unverified locales beyond
  the six probed (they fall back to `es`), and locales beyond the fixed
  `role=per` audience.
