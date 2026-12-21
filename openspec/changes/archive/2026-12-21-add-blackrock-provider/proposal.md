# Proposal

## Why

The API currently exposes JustETF and Amundi data. BlackRock/iShares is the largest missing ETF issuer, and its public product pages already expose structured catalogs and full holdings for both US and European/UCITS funds. Adding it lets consumers query iShares data directly without changing the existing JustETF or Amundi contracts.

## What Changes

- Add `GET /blackrock/{identifier}` accepting an ISIN or a ticker, with `fresh`, `max_age` and `composition` query parameters.
- Add a `blackrock_client` provider that:
  - resolves ISIN/ticker to a `portfolioId` using the US and EMEA product catalogs;
  - routes `US...` ISINs to the US catalog and other ISINs to the EMEA catalog, with a fallback to the other catalog;
  - fetches full holdings from iShares' JSON product-data endpoint;
  - normalizes identity, characteristics, performance, top holdings, countries, sectors and optional full composition into a stable shape.
- Add cache-first retrieval: PostgreSQL JSONB snapshot, then the in-memory provider cache, then a live iShares request.
- Add an in-memory catalog cache with its own TTL so the multi-megabyte catalogs are never downloaded per request.
- Reuse the existing typed errors, per-source locks, global upstream semaphore and response metadata headers.
- Add `blackrock_snapshots` to the PostgreSQL schema.
- Add configuration for timeout, catalog TTL and optional CA bundle.
- Add network-free tests with trimmed US/EMEA catalog and holdings fixtures.
- Leave `GET /etf/{isin}`, `GET /etf/{isin}/history` and `GET /amundi/{isin}` untouched.

## Capabilities

### New Capabilities

- `blackrock-etf-data`: resolving, normalizing, caching and exposing BlackRock/iShares ETF data for US and European products through the HTTP API.

### Modified Capabilities

- None. The existing JustETF and Amundi behavior is not changing.

## Impact

- New module `src/blackrock_client.py`.
- Changes in `src/api_service.py`, `src/postgres_store.py` and `src/api.py`.
- New table `blackrock_snapshots` storing one JSONB snapshot per `(isin, language)`.
- New fixtures and tests in `tests/`.
- Updates to `.env.example`, `README.md` and `/health` metadata.
- New external dependency on undocumented iShares JSON endpoints (product catalog and product-data API), which may change without notice.
- No new Python dependencies: the client uses the standard library plus the existing optional `certifi`.
