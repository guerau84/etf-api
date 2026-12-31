# Tasks

## 1. Invesco client (`src/invesco_client.py`)

- [ ] 1.1 Probe the live `weightedHoldings/fund` breakdown for one fixed-income Invesco ETF to pin the `assetType` value (and confirm `replicationMethod` handling); record the mapping used in the client constants, verified by a `200` response with non-empty `holdingWeights`
- [ ] 1.2 Implement `invesco_client.py` mirroring `amundi_client.py`: config helpers (`INVESCO_API_TIMEOUT` default 30 read per call, `INVESCO_CA_BUNDLE`/certifi SSL context), gzip-aware `_get_json` mapping HTTP/timeout/network failures to the typed scraper errors, and browser-like headers; verified by unit tests for timeout/HTTP-error mapping in `tests/test_invesco.py`
- [ ] 1.3 Implement share-class resolution: fetch the `es_ES` root by ISIN (strict 12-character ISIN validation → `InvalidISINError`; empty `{}` → `ETFNotFoundError`) and route on `account.productType` (`ETC` → weighted benchmark-composition URL exactly as specified, otherwise → index holdings URL); verified by tests with trimmed live fixtures for EQQQ (ETF) and Physical Gold (ETC) plus the `{}` → 404 case
- [ ] 1.4 Implement normalization to the stable shape: identity/characteristics from the root (TER parsed from `fundManagementCharge`, ticker from `aliases.ticker`, `url` `null`, `language` `"es"`), positions sorted by weight descending with weights as published rounded to 2 decimals and HTML-unescaped names, `num_holdings`/`top_10_weight_pct`/`as_of_date` rules, and malformed non-empty holdings → `UpstreamError`; verified by fixture tests asserting the full document for one ETF and one ETC
- [ ] 1.5 Implement best-effort fund breakdowns for ETFs (`breakdown=sector|country` with the full invesco.com/es query template derived from the root, top 5, camelCase names humanized, any failure → `[]`; ETCs return `[]` without calling them); verified by tests covering a successful breakdown, a failed breakdown, and the ETC skip
- [ ] 1.6 Add the in-memory cache keyed `(isin, "es")` always storing the full composition, `get_product_with_meta(...)` and `select_composition(...)` with the same signatures as the other clients; verified by tests for cache hit/miss, `max_age=0` bypass and `composition` selection

## 2. Persistence (`src/postgres_store.py`, `db/schema.sql`)

- [ ] 2.1 Add `invesco_snapshots` table and `idx_invesco_snapshots_scraped_at` index to `db/schema.sql` (all `IF NOT EXISTS`); verified by inspection that the statements match the `amundi_snapshots`/`blackrock_snapshots` blocks
- [ ] 2.2 Add `store_invesco_snapshot`/`get_invesco_snapshot` copied from the BlackRock functions (best-effort: `0` skipped when unconfigured, `-1` on failure), and add the `invesco` branch to `_CATALOG_SQL` so `list_catalog` reports source `"invesco"`; verified by mocked-pool tests following the existing Amundi/BlackRock store tests

## 3. Service and HTTP API (`src/api_service.py`, `src/api.py`)

- [ ] 3.1 Add `api_service.get_invesco(isin, language="es", fresh, max_age, include_composition)` copying `get_amundi` (forced `"es"`, DB snapshot → client cache → live, lock source `"invesco"`, shared semaphore, best-effort store, `ServerBusyError` on saturated queue), plus `_db_get_invesco`/`_db_store_invesco` helpers; verified by service tests with a mocked client and store
- [ ] 3.2 Add `GET /invesco/{isin}` (`fresh`, `max_age`, `composition`, ignored `language`) using the shared `_data_response` helper, and register `"invesco"` in the root endpoint/`sources` lists, the FastAPI description, and `health()` (`sources` + `invesco_timeout`); verified by API tests asserting the stable shape, metadata headers, and error mapping (`400`/`404`/`504`/`502`/`503`)

## 4. Configuration and documentation

- [ ] 4.1 Document `INVESCO_API_TIMEOUT` and `INVESCO_CA_BUNDLE` in `.env.example` mirroring the Amundi/BlackRock blocks; verified by checking the variables are read by the client code from task 1.2
- [ ] 4.2 Update `README.md`: feature list, endpoint table, a dedicated Invesco endpoint section (parameters, ETF-vs-ETC routing, best-effort sector/country provenance, `performance` `{}` in v1), cache/concurrency notes, status-code table, configuration table, and the `invesco_snapshots` schema note; verified by cross-checking every documented field/parameter against the spec scenarios

## 5. Integration verification

- [ ] 5.1 Run the full network-free suite (`python -m pytest tests`) and confirm no regressions in JustETF/Amundi/BlackRock tests
- [ ] 5.2 Live smoke test against a running API: `GET /invesco/IE00BFZXGZ54` (ETF, index holdings), `GET /invesco/IE00B579F325` (ETC, one position at 100%), an unknown ISIN → `404`, `?composition=true`, and `GET /catalog` listing `"invesco"` after the requests; verified by the actual `200`/`404` responses
