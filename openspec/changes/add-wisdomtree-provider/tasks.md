# Tasks

## 1. WisdomTree client (`src/wisdomtree_client.py`)

- [x] 1.1 Spike: pin the holdings payload shape — obtain a real `fund-holdings/{id}` response (browser capture from the user, or a probe from an environment that passes the Cloudflare challenge) and record the list wrapper, field names for name/weight/isin/sector/country/currency/date, and whether weights are fractions or percents; verified by a trimmed sample fixture in `tests/test_wisdomtree.py` plus the recorded mapping constants the parser in 1.5 is built against
- [x] 1.2 Implement `wisdomtree_client.py` mirroring `invesco_client.py`: config helpers (`WISDOMTREE_API_TIMEOUT` default 30 read per call, `WISDOMTREE_CA_BUNDLE`/certifi SSL context), gzip-aware `_get_json` over the two base URLs with browser-like headers, HTML-interstitial detection, and HTTP/timeout/network failures mapped to the typed scraper errors; verified by unit tests for timeout/HTTP-error mapping in `tests/test_wisdomtree.py`
- [x] 1.3 Implement the closed catalog: `FUND_IDS` constant with the 14 unique ISIN → numeric-id pairs from the design table, strict 12-character ISIN validation → `InvalidISINError`, and well-formed ISINs absent from the table → `ETFNotFoundError` with no upstream call; verified by tests asserting a catalog ISIN resolves its id and an out-of-catalog ISIN (mocked transport) makes zero requests
- [x] 1.4 Implement performance fetch and mapping: `calendar_year_performance/?isin={isin}`; upstream `404`/empty list → `performance: {}` and continue, timeout/network/non-404 HTTP/malformed non-list → propagate typed errors (never degrade, never cache); valid rows → `calendar_year_pct`/`benchmark_calendar_year_pct` (fraction ×100, round 2, keyed by `dt[:4]`, empty sub-series omitted, bad rows skipped) and identity (`name`, `ticker` as published, `benchmark`) from the maximum-`dt` row; verified by fixture tests including the 2017 values (`28.01`/`28.42`), the 404 → `{}` case, and the malformed → error case
- [x] 1.5 Implement best-effort holdings per the shape pinned in 1.1: fetch `www.wisdomtree.com/api/fund-holdings/{id}` with the mapped id, parse positions into the stable position shape (sorted by weight descending, pinned weight-unit conversion, `num_holdings`/`top_10_weight_pct`/`as_of_date` derived from the payload; valid-but-empty payload → `0` counters); any failure (Cloudflare `403` HTML, HTTP error, timeout, malformed body) → empty positions and `null` counters, logged, never raising; verified by tests covering a successful fixture parse, the `403` HTML interstitial, and a malformed payload
- [x] 1.6 Implement normalization to the stable shape (identity/`product_id` as the numeric id string/`url: null`/`language: "en"`, Invesco characteristics key set with only `benchmark` non-null, `countries`/`sectors` always `[]`) and the in-memory cache keyed `(isin, "en")` always storing the full composition, with `get_product_with_meta(...)` and `select_composition(...)` matching the other clients' signatures; verified by fixture tests asserting the full document, cache hit/miss, `max_age=0` bypass and `composition` selection

## 2. Persistence (`src/postgres_store.py`, `db/schema.sql`)

- [x] 2.1 Add `wisdomtree_snapshots` table and `idx_wisdomtree_snapshots_scraped_at` index to `db/schema.sql` (all `IF NOT EXISTS`); verified by inspection that the statements match the `invesco_snapshots` block
- [x] 2.2 Add `store_wisdomtree_snapshot`/`get_wisdomtree_snapshot` copied from the Invesco functions (best-effort: `0` skipped when unconfigured, `-1` on failure), and add the `wisdomtree` branch to `_CATALOG_SQL` so `list_catalog` reports source `"wisdomtree"`; verified by mocked-pool tests following the existing Amundi/BlackRock/Invesco store tests

## 3. Service and HTTP API (`src/api_service.py`, `src/api.py`)

- [x] 3.1 Add `api_service.get_wisdomtree(isin, language="en", fresh, max_age, include_composition)` copying `get_invesco` (forced `"en"`, DB snapshot → client cache → live, lock source `"wisdomtree"`, shared semaphore, best-effort store, `ServerBusyError` on saturated queue), plus `_db_get_wisdomtree`/`_db_store_wisdomtree` helpers; verified by service tests with a mocked client and store, including that a propagated performance timeout stores nothing
- [x] 3.2 Add `GET /wisdomtree/{isin}` (`fresh`, `max_age`, `composition`, ignored `language`) using the shared `_data_response` helper, and register `"wisdomtree"` in the root endpoint/`sources` lists, the FastAPI description, and `health()` (`sources` + `wisdomtree_timeout`); verified by API tests asserting the stable shape, metadata headers, and error mapping (`400`/`404`/`504`/`502`/`503`), with holdings failures still returning `200`

## 4. Configuration and documentation

- [x] 4.1 Document `WISDOMTREE_API_TIMEOUT` and `WISDOMTREE_CA_BUNDLE` in `.env.example` mirroring the Invesco block; verified by checking the variables are read by the client code from task 1.2
- [x] 4.2 Update `README.md`: feature list, endpoint table, a dedicated WisdomTree endpoint section (closed 14-ISIN catalog, calendar-year performance mapping, best-effort holdings and the Cloudflare caveat, the two shell funds without a completed year, parameters, `countries`/`sectors` empty in v1), cache/concurrency notes, status-code table, configuration table, and the `wisdomtree_snapshots` schema note; verified by cross-checking every documented field/parameter against the spec scenarios

## 5. Integration verification

- [x] 5.1 Run the full network-free suite (`python -m pytest tests`) and confirm no regressions in JustETF/Amundi/BlackRock/Invesco tests
- [ ] 5.2 Live smoke test against a running API: `GET /wisdomtree/IE00BZ56RN96` (performance years + identity), `GET /wisdomtree/IE000X7DRW38` (`200` shell, `performance: {}`), an out-of-catalog ISIN → `404` with no upstream call, `?composition=true`, and `GET /catalog` listing `"wisdomtree"` after the requests; verified by the actual `200`/`404` responses
