# Tasks

## 1. Dependencies (`requirements.txt`)

- [x] 1.1 Add `pandas` and `openpyxl` to `requirements.txt` with `>=` minimums following the project style, pinning floors that install cleanly on the venv's Python; verified by `pip install -r requirements.txt` succeeding and `python -c "import pandas, openpyxl"` printing versions

## 2. Xtrackers client (`src/xtrackers_client.py`)

- [x] 2.1 Implement the HTTP layer mirroring `amundi_client.py`/`blackrock_client.py`: config helpers (`XTRACKERS_API_TIMEOUT` default 30 read per call, `XTRACKERS_CA_BUNDLE`/certifi SSL context), browser-like headers, and a gzip-aware `_get_bytes` mapping timeout/network failures to `UpstreamTimeoutError`/`UpstreamError`; verified by unit tests for timeout/HTTP-error mapping in `tests/test_xtrackers.py`
- [x] 2.2 Implement ISIN validation (strict 12-character → `InvalidISINError`) and language normalization: primary subtag → canonical language → export locale (`en→GBR/ENG`, `es→ESP/SPA`, `it→ITA/ITA`, `de→DEU/DEU`), unsupported explicit language → `UnsupportedLanguageError`; verified by tests covering `en-US`→`en`, `es`→`ESP/SPA` and `fr`→400-class error
- [x] 2.3 Implement workbook parsing: check the zip (`PK`) magic (non-workbook HTML body → `ETFNotFoundError` regardless of HTTP status), then `pandas.read_excel(BytesIO(...), engine="openpyxl", sheet_name=0, header=None)` with pandas imported inside the helper; locate the header row containing `ISIN`/`Weighting`, drop the disclaimer rows and rank column, capture the first sheet name as `as_of_date` when it is an ISO date, and map parse/header failures to `UpstreamError`; verified by tests using an openpyxl-generated in-memory workbook (disclaimer + header + data rows with `-` placeholders and fractional weights) plus the HTML-error → 404 and malformed-workbook → 502 cases
- [x] 2.4 Implement normalization to the stable shape: `product_id` = ISIN, `name`/`ticker`/`url` `null`, `characteristics`/`performance` `{}`, weights converted ×100 rounded to 2 decimals and sorted descending, `num_holdings`/`top_10_weight_pct` from raw fractions, `holdings` positions with `name/isin/weight_pct/sector/country/currency`, `countries`/`sectors` top-5 aggregations, and composition-only `exchange/rating/primary_listing/security_type` fields; verified by fixture tests asserting the full document for a trimmed LU0274208692-style workbook
- [x] 2.5 Add the in-memory cache keyed `(isin, canonical_language)` always storing the full composition, plus `get_product_with_meta(...)` and `select_composition(...)` with the same signatures as the other clients; verified by tests for cache hit/miss, `max_age=0` bypass, locale cache separation and `composition` selection

## 3. Persistence (`src/postgres_store.py`, `db/schema.sql`)

- [x] 3.1 Add the `xtrackers_snapshots` table and `idx_xtrackers_snapshots_scraped_at` index to `db/schema.sql` (all `IF NOT EXISTS`); verified by inspection that the statements match the `amundi_snapshots`/`blackrock_snapshots` blocks
- [x] 3.2 Add `store_xtrackers_snapshot`/`get_xtrackers_snapshot` copied from the BlackRock functions (best-effort: `0` skipped when unconfigured, `-1` on failure), and add the `xtrackers` branch to `_CATALOG_SQL` so `list_catalog` reports source `"xtrackers"` (name/ticker `null` when no other source provides them); verified by mocked-pool tests following the existing Amundi/BlackRock store tests

## 4. Service and HTTP API (`src/api_service.py`, `src/api.py`)

- [x] 4.1 Add `api_service.get_xtrackers(isin, language="en", fresh, max_age, include_composition)` copying `get_amundi` (normalize/validate the canonical language first, DB snapshot → client cache → live, lock source `"xtrackers"`, shared semaphore, best-effort store, `ServerBusyError` on saturated queue), plus `_db_get_xtrackers`/`_db_store_xtrackers` helpers; verified by service tests with a mocked client and store, including the canonical-language cache keys
- [x] 4.2 Add `GET /xtrackers/{isin}` (`fresh`, `max_age`, `composition`, locale-mapped `language`) using the shared `_data_response` helper, generalize `_resolve_language` with a supported-set parameter (`{"en", "es", "it", "de"}`), and register `"xtrackers"` in the root endpoint/`sources` lists, the FastAPI description, and `health()` (`sources` + `xtrackers_timeout`); verified by API tests asserting the stable shape, metadata headers, language scenarios (Spanish labels, `en-US` canonicalization, explicit `fr` → 400, `Accept-Language` fallback) and error mapping (`400`/`404`/`504`/`502`/`503`)

## 5. Configuration and documentation

- [x] 5.1 Document `XTRACKERS_API_TIMEOUT` and `XTRACKERS_CA_BUNDLE` in `.env.example` mirroring the Amundi/BlackRock blocks (noting the pandas/openpyxl dependency); verified by checking the variables are read by the client code from task 2.1
- [x] 5.2 Update `README.md`: feature list, endpoint table, a dedicated Xtrackers endpoint section (parameters, locale mapping, holdings-only shape with `null` identity, `performance`/`characteristics` `{}` in v1), cache/concurrency notes, status-code table, configuration table, and the `xtrackers_snapshots` schema note; verified by cross-checking every documented field/parameter against the spec scenarios

## 6. Integration verification

- [x] 6.1 Run the full network-free suite (`python -m pytest tests`) and confirm no regressions in JustETF/Amundi/BlackRock tests
- [x] 6.2 Live smoke test against a running API: `GET /xtrackers/LU0274208692`, `?language=es`, `?composition=true`, an unknown ISIN → `404`, and `GET /catalog` listing `"xtrackers"` after the requests; verified by the actual `200`/`404` responses
