# Proposal

## Why

The API serves ETF data from JustETF (`/etf`), Amundi (`/amundi`) and
BlackRock/iShares (`/blackrock`), but Invesco accounts for a large share of
European UCITS ETFs and physical ETCs (e.g. Invesco Physical Gold ETC) that
none of those sources cover from the issuer. Invesco publishes the same kind
of data through its internal `dng-api.invesco.com` JSON API, so a fourth
dedicated provider endpoint can be added following the established pattern.

## What Changes

- Add `GET /invesco/{isin}` returning a stable, source-specific normalized
  document (identity, characteristics, top holdings, countries, sectors,
  optional full composition), independent from the existing endpoints.
- Add `src/invesco_client.py` mirroring `amundi_client.py`/`blackrock_client.py`:
  stdlib `urllib` client for the Invesco `es_ES` account with typed errors
  (reusing the scraper's `ETFError` hierarchy), an in-memory TTL cache and
  normalization to the API shape.
- Route by product type: resolve the share class root document first; ETCs
  use `weightedHoldings/fund?breakdown=benchmarkComposition...`, ETFs use
  `holdings/index`. Unknown ISINs (Invesco answers `200 {}`) map to `404`.
- Serve sector/country breakdowns from `weightedHoldings/fund` with
  `breakdown=sector|country` on a best-effort basis (empty lists on failure).
- Cache-first serving in `api_service` (PostgreSQL snapshot → in-memory →
  live) with the usual per-key lock, shared upstream semaphore, metadata
  headers, `fresh` and `max_age`.
- Persist snapshots in a new `invesco_snapshots` PostgreSQL table and include
  Invesco in `GET /catalog`, `GET /` and `GET /health`.
- Add `INVESCO_API_TIMEOUT` / `INVESCO_CA_BUNDLE` configuration, README
  documentation and network-free tests.

## Capabilities

### New Capabilities

- `invesco-etf-data`: Expose Invesco ETF and physical ETC data through
  `GET /invesco/{isin}` with a stable response contract, product-type
  routing, cache-first retrieval, best-effort persistence and error mapping.

### Modified Capabilities

- `etf-catalog`: `GET /catalog` also aggregates the Invesco snapshot table
  (source `"invesco"`), and its no-upstream-calls guarantee extends to Invesco.

## Impact

- New API route `GET /invesco/{isin}`; existing routes unchanged (root `/`
  and `/health` gain an `"invesco"` source entry).
- New module `src/invesco_client.py`; changes to `src/api.py`,
  `src/api_service.py`, `src/postgres_store.py` (snapshot store + catalog
  union), `db/schema.sql` (new `invesco_snapshots` table + index, applied
  manually since the API never creates tables), `.env.example` and `README.md`.
- New configuration variables `INVESCO_API_TIMEOUT` (default 30) and
  `INVESCO_CA_BUNDLE` (optional); no new Python dependencies.
- New tests in `tests/test_invesco.py`; existing test suite must keep passing.
- Out of scope for v1: performance endpoints (`performance/standard` exists
  but is not called; `performance` is `{}`), fund-holdings exposure for
  synthetic ETFs (`holdings/fund`), ticker resolution (ISIN only), and
  non-`es_ES` Invesco accounts/locales.
