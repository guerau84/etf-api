# Proposal

## Why

The API serves ETF data from JustETF (`/etf`), Amundi (`/amundi`) and
BlackRock/iShares (`/blackrock`), but Bitwise Europe issues crypto ETCs/ETPs
whose underlying is a single cryptocurrency (100% one coin), which none of
those sources cover from the issuer. Bitwise publishes per-coin
performance (1m/3m/1y/2y) in a public `etc_info.json` file, so a dedicated
provider endpoint can be added following the established pattern — with
`performance` included only in this endpoint's output.

## What Changes

- Add `GET /bitwiseinvestments/{isin}?crypto=<name-or-symbol>` returning a
  stable, source-specific normalized document for a single-element ETC:
  `holdings` holds exactly the requested cryptocurrency at 100%,
  `num_holdings` is 1, and `countries`/`sectors` are empty. `crypto` is
  required and accepts the cryptocurrency name or symbol (case-insensitive,
  e.g. `Bitcoin`/`BTC`); a missing, empty or unknown value returns `400`.
  The client-supplied `crypto` is not cross-checked against the ISIN.
- Add `src/bitwiseinvestments_client.py` mirroring `amundi_client.py` /
  `blackrock_client.py`: stdlib `urllib` client for
  `https://bitwiseinvestments.eu/etc_info.json` with the website's own
  `date` cache-buster (weekday + zero-based month + year + random suffix),
  typed errors reusing the scraper's `ETFError` hierarchy, an in-memory TTL
  cache keyed by `(isin, crypto)`, and normalization to the API shape.
- Include performance only in this endpoint: `performance` carries the
  `td-performance-1m/3m/1y/2y` values of the requested coin as percentages,
  and `as_of_date` exposes the upstream file's `dateiso` date so its age is
  visible to clients. The `td-low-*`/`td-high-*` ranges are not exposed.
- Cache-first serving in `api_service` (PostgreSQL snapshot → in-memory →
  live) with the usual per-key lock, shared upstream semaphore, metadata
  headers, `fresh` and `max_age`.
- Persist snapshots in a new `bitwiseinvestments_snapshots` table keyed by
  `(isin, crypto, language)` and include the source (`"bitwiseinvestments"`)
  in `GET /catalog`, `GET /` and `GET /health`.
- Add `BITWISEINVESTMENTS_API_TIMEOUT` / `BITWISEINVESTMENTS_CA_BUNDLE`
  configuration, README documentation and network-free tests.

## Capabilities

### New Capabilities

- `bitwiseinvestments-etc-data`: Expose Bitwise single-coin ETC data through
  `GET /bitwiseinvestments/{isin}?crypto=...` with a stable response
  contract, `etc_info.json` performance, cache-first retrieval, best-effort
  persistence and error mapping.

### Modified Capabilities

- `etf-catalog`: `GET /catalog` also aggregates the Bitwise snapshot table
  (source `"bitwiseinvestments"`), and its no-upstream-calls guarantee
  extends to `etc_info.json`.

## Impact

- New API route `GET /bitwiseinvestments/{isin}`; existing routes unchanged
  (root `/` and `/health` gain a `"bitwiseinvestments"` source entry).
- New module `src/bitwiseinvestments_client.py`; changes to `src/api.py`,
  `src/api_service.py`, `src/postgres_store.py` (snapshot store + catalog
  union), `db/schema.sql` (new `bitwiseinvestments_snapshots` table + index,
  applied manually since the API never creates tables), `.env.example` and
  `README.md`.
- New configuration variables `BITWISEINVESTMENTS_API_TIMEOUT` (default 30)
  and `BITWISEINVESTMENTS_CA_BUNDLE` (optional); no new Python dependencies.
- New tests in `tests/test_bitwiseinvestments.py` with a trimmed
  `etc_info.json` fixture; existing test suite must keep passing.
- Out of scope for v1: any ISIN→crypto catalog or cross-check (the caller
  supplies `crypto`), ticker resolution (ISIN only), multi-asset products
  (the MSCI Digital Assets Select 20 basket and the Bitcoin & Gold ETP),
  current per-ETP performance from product pages, the `td-low-*`/`td-high-*`
  ranges, and language localization (responses are always English).
