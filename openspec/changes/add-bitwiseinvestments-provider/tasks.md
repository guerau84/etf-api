# Tasks

## 1. BitwiseInvestments client (`src/bitwiseinvestments_client.py`)

- [ ] 1.1 Trim a live `etc_info.json` capture (two coins with different decimal locales, e.g. Bitcoin and Ethereum) into `tests/fixtures/etc_info_response.json`; verified by inspection that `dateiso` and the `td-performance-*` fields match the live document
- [ ] 1.2 Implement `bitwiseinvestments_client.py` mirroring `amundi_client.py`: config helpers (`BITWISEINVESTMENTS_API_TIMEOUT` default 30 read per call, `BITWISEINVESTMENTS_CA_BUNDLE`/certifi SSL context), gzip-aware `_get_json` mapping HTTP/timeout/network failures to the typed scraper errors, browser-like headers, and the `date` cache-buster built as JS weekday (Sunday = 0) + zero-based month + year + random 0-1000 suffix; verified by unit tests for timeout/HTTP-error mapping and a non-empty `date` parameter in `tests/test_bitwiseinvestments.py`
- [ ] 1.3 Implement crypto selection: strict 12-character ISIN validation (`InvalidISINError`), case-insensitive name-or-symbol normalization to the canonical `etc_info.json` key (Bitcoin/BTC, Ethereum/ETH, Litecoin/LTC, Polkadot/DOT, Cardano/ADA, Solana/SOL, Stellar/XLM, Tezos/XTZ, Uniswap/UNI, Polygon/MATIC|POL, Cosmos/ATOM, Avalanche/AVAX, XRP/XRP) with missing/empty/unknown → `InvalidISINError` (400) before any network call, and a canonical coin absent from the document → `ETFNotFoundError` (404); verified by tests covering name, symbol, case-insensitivity, both Polygon aliases, and the 400/404 cases
- [ ] 1.4 Implement normalization to the stable shape: `product_id` = ISIN, `name`/`ticker`/`url` `null`, `language` `"en"`, `as_of_date` from `dateiso`, `characteristics` with `underlying`/`product_type` set and the rest `null`, single holding at 100.0% with `num_holdings` 1 and `top_10_weight_pct` 100.0, `performance` from `td-performance-1m/3m/1y/2y` only (decimal comma or point, `%` stripped, missing values omitted), and a non-object document or coin entry → `UpstreamError`; verified by fixture tests asserting the full document for one coin (comma-decimal) and one coin (point-decimal)
- [ ] 1.5 Add the in-memory cache keyed `(isin, canonical_crypto, "en")` always storing the full composition, `get_product_with_meta(isin, crypto, language="en", max_age, include_composition)` and `select_composition(...)` with the same signatures as the other clients; verified by tests for cache hit/miss, per-crypto key separation, `max_age=0` bypass and `composition` selection

## 2. Persistence (`src/postgres_store.py`, `db/schema.sql`)

- [ ] 2.1 Add `bitwiseinvestments_snapshots` table (primary key `(isin, crypto, language)`) and `idx_bitwiseinvestments_snapshots_scraped_at` index to `db/schema.sql` (all `IF NOT EXISTS`); verified by inspection that the statements match the `amundi_snapshots`/`blackrock_snapshots` blocks
- [ ] 2.2 Add `store_bitwiseinvestments_snapshot`/`get_bitwiseinvestments_snapshot` copied from the BlackRock functions and keyed by `(isin, crypto, language)` (best-effort: `0` skipped when unconfigured, `-1` on failure), and add the `bitwiseinvestments` branch to `_CATALOG_SQL` so `list_catalog` reports source `"bitwiseinvestments"`; verified by mocked-pool tests following the existing Amundi/BlackRock store tests

## 3. Service and HTTP API (`src/api_service.py`, `src/api.py`)

- [ ] 3.1 Add `api_service.get_bitwiseinvestments(isin, crypto, language="en", fresh, max_age, include_composition)` copying `get_amundi` (forced `"en"`, DB snapshot → client cache → live, lock source `"bitwiseinvestments"`, shared semaphore, best-effort store, `ServerBusyError` on saturated queue), plus `_db_get_bitwiseinvestments`/`_db_store_bitwiseinvestments` helpers; verified by service tests with a mocked client and store
- [ ] 3.2 Add `GET /bitwiseinvestments/{isin}` (`crypto` required, `fresh`, `max_age`, `composition`, ignored `language`) using the shared `_data_response` helper, and register `"bitwiseinvestments"` in the root endpoint/`sources` lists, the FastAPI description, and `health()` (`sources` + `bitwiseinvestments_timeout`); verified by API tests asserting the stable shape, metadata headers, and error mapping (`400` ISIN/crypto, `404`, `504`, `502`, `503`)

## 4. Configuration and documentation

- [ ] 4.1 Document `BITWISEINVESTMENTS_API_TIMEOUT` and `BITWISEINVESTMENTS_CA_BUNDLE` in `.env.example` mirroring the Amundi/BlackRock blocks; verified by checking the variables are read by the client code from task 1.2
- [ ] 4.2 Update `README.md`: feature list, endpoint table, a dedicated BitwiseInvestments endpoint section (parameters incl. name-or-symbol `crypto`, single-element holdings, `etc_info.json` performance provenance with `as_of_date` age warning, no ISIN↔crypto cross-check), cache/concurrency notes, status-code table, configuration table, and the `bitwiseinvestments_snapshots` schema note; verified by cross-checking every documented field/parameter against the spec scenarios

## 5. Integration verification

- [ ] 5.1 Run the full network-free suite (`python -m pytest tests`) and confirm no regressions in JustETF/Amundi/BlackRock tests
- [ ] 5.2 Live smoke test against a running API: `GET /bitwiseinvestments/DE000A27Z304?crypto=BTC` and `?crypto=Bitcoin` return the same document (one holding at 100%, `performance` present, `as_of_date` = upstream file date), `?crypto=` unknown/missing → `400`, malformed ISIN → `400`, `?composition=true` returns the single position, and `GET /catalog` lists `"bitwiseinvestments"` after the requests; verified by the actual `200`/`400` responses
