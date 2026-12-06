# Proposal

## Why

The API currently exposes only JustETF data. Amundi publishes ETF information through its own product API, including fund/index composition, breakdowns and performance for products where JustETF may be incomplete or absent. Adding a separate Amundi endpoint lets consumers query that source directly without changing the existing JustETF contract.

## What Changes

- Add `GET /amundi/{isin}` returning a stable, Amundi-specific JSON shape.
- Add an Amundi client that sends a curated payload to `mapi/ProductAPI/getProductsData`, with an optional file/environment override.
- Normalize Amundi characteristics, `INDEX_*` and `FUND_*` breakdowns, optional full composition and annualized performance.
- Add cache-first behavior: PostgreSQL JSONB snapshot with TTL, then in-memory cache, then a live Amundi call.
- Reuse the existing error mapping (`400`, `404`, `502`, `503`, `504`) and response metadata headers.
- Add configuration for timeout, payload override and CA bundle.
- Leave `GET /etf/{isin}` and its response shape untouched.

## Capabilities

### New Capabilities

- `amundi-etf-data`: querying, normalizing, caching and exposing Amundi ETF data through the HTTP API.

### Modified Capabilities

- None. The existing JustETF behavior is not changing.

## Impact

- New module `src/amundi_client.py`.
- Changes in `src/api_service.py`, `src/postgres_store.py` and `src/api.py`.
- New table `amundi_snapshots` storing one JSONB snapshot per `(isin, language)`.
- New tests in `tests/test_amundi.py`.
- Updates to `.env.example`, `requirements.txt` (adds `certifi`) and `README.md`.
- New external dependency on Amundi's internal `mapi/ProductAPI`, which has no public contract and may change without notice.
