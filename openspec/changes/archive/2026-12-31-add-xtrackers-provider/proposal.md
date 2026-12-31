# Proposal

## Why

The API serves ETF data from JustETF (`/etf`), Amundi (`/amundi`) and
BlackRock/iShares (`/blackrock`), but Xtrackers (DWS) is one of the largest
European UCITS ETF issuers and none of those sources cover its products
from the issuer. Xtrackers publishes its constituent (holdings) list as an
`.xlsx` download per ISIN instead of a JSON API, so a fourth dedicated
provider endpoint can be added following the established pattern, with
pandas as the extraction library.

## What Changes

- Add `GET /xtrackers/{isin}` returning a stable, source-specific normalized
  document (identity-by-ISIN, holdings, countries, sectors, as-of date,
  optional full composition), independent from the existing endpoints.
- Add `src/xtrackers_client.py` mirroring `amundi_client.py`/`blackrock_client.py`:
  stdlib `urllib` download of the constituent `.xlsx` bytes with typed errors
  (reusing the scraper's `ETFError` hierarchy), parsing with
  `pandas.read_excel(..., engine="openpyxl")` over an in-memory `BytesIO`, an
  in-memory TTL cache and normalization to the API shape.
- Map the `language` parameter to the Xtrackers export locale
  (`en` → `GBR/ENG`, `es` → `ESP/SPA`, `it` → `ITA/ITA`, `de` → `DEU/DEU`);
  only the country/industry/security-type labels change per locale.
  Default is `en`; an explicitly requested unsupported language returns
  `400`; an unsupported `Accept-Language` falls back to a supported
  language, then `en`.
- Map upstream error pages to `404`: Xtrackers answers unknown or
  non-Xtrackers ISINs with an HTML error page (HTTP 500), not an `.xlsx`;
  a malformed `.xlsx` maps to `502` and timeouts to `504`.
- Cache-first serving in `api_service` (PostgreSQL snapshot → in-memory →
  live) with the usual per-key lock, shared upstream semaphore, metadata
  headers, `fresh` and `max_age`.
- Persist snapshots in a new `xtrackers_snapshots` PostgreSQL table and
  include Xtrackers in `GET /catalog`, `GET /` and `GET /health`.
- Add `XTRACKERS_API_TIMEOUT` / `XTRACKERS_CA_BUNDLE` configuration, README
  documentation and network-free tests.
- Add the new Python dependencies `pandas` and `openpyxl` to
  `requirements.txt` (the other clients are stdlib-only; this is the first
  client that needs a third-party parser).

## Capabilities

### New Capabilities

- `xtrackers-etf-data`: Expose Xtrackers constituent data through
  `GET /xtrackers/{isin}` with a stable response contract, locale-mapped
  language handling, cache-first retrieval, best-effort persistence and
  error mapping for the `.xlsx` export endpoint.

### Modified Capabilities

- `etf-catalog`: `GET /catalog` also aggregates the Xtrackers snapshot
  table (source `"xtrackers"`), and its no-upstream-calls guarantee extends
  to Xtrackers.

## Impact

- New API route `GET /xtrackers/{isin}`; existing routes unchanged (root `/`
  and `/health` gain an `"xtrackers"` source entry).
- New module `src/xtrackers_client.py`; changes to `src/api.py` (route and
  supported-language resolution), `src/api_service.py`, `src/postgres_store.py`
  (snapshot store + catalog union), `db/schema.sql` (new `xtrackers_snapshots`
  table + index, applied manually since the API never creates tables),
  `.env.example`, `README.md` and `requirements.txt`.
- New configuration variables `XTRACKERS_API_TIMEOUT` (default 30) and
  `XTRACKERS_CA_BUNDLE` (optional); new dependencies `pandas` and `openpyxl`.
- New tests in `tests/test_xtrackers.py`; existing test suite must keep passing.
- Out of scope for v1: fund identity and characteristics beyond the ISIN
  (the constituent file carries no name, ticker, TER, AUM or performance, so
  those fields are `null`/`{}`), ticker resolution (ISIN only), export locales
  beyond `GBR/ENG`, `ESP/SPA`, `ITA/ITA` and `DEU/DEU`, and any second
  Xtrackers endpoint for product data.
