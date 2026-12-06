# Tasks

## 1. BlackRock client foundation

- [ ] 1.1 Create `src/blackrock_client.py` with the US and EMEA catalog URLs, the two product-data holdings URLs, browser headers, and `BLACKROCK_API_TIMEOUT` / `BLACKROCK_CATALOG_TTL` / `BLACKROCK_CA_BUNDLE` configuration helpers. Verify a unit test asserts the default timeout, the catalog TTL and that the environment variables override both.
- [ ] 1.2 Implement `_get_json()` with `urllib`, browser headers, the `certifi`/`BLACKROCK_CA_BUNDLE` SSL context and gzip handling, translating HTTP, timeout, connection and malformed-JSON failures into the existing `ETFNotFoundError`, `UpstreamTimeoutError` and `UpstreamError`. Verify with a mocked `urlopen` test that no network call is made and that an HTML/`403` body raises `UpstreamError`.
- [ ] 1.3 Implement the US catalog loader and index it by ISIN, ticker and `portfolioId`, tolerating the `{"d": ..., "r": ...}` and plain scalar variants. Verify with a trimmed `tests/fixtures/blackrock_catalog_us.json` fixture that `US4642872000` resolves to `IVV` / `239726`.
- [ ] 1.4 Implement the EMEA catalog loader with the same indexing and variant tolerance. Verify with a trimmed `tests/fixtures/blackrock_catalog_emea.json` fixture that `IE00B4L5Y983` resolves to `SWDA` / `251882`.
- [ ] 1.5 Add the in-memory catalog cache keyed by region with `BLACKROCK_CATALOG_TTL`, lazy loading and stale-on-refresh-failure fallback, plus a `clear_catalog_cache()` test helper. Verify tests that two lookups fetch a catalog once, an expired catalog is refreshed, and a failed refresh still serves the previous index.
- [ ] 1.6 Document the three configuration variables in `.env.example` with their defaults and note that no new Python dependency is required. Verify the file parses and the variable names match the module.

## 2. Identifier resolution

- [ ] 2.1 Implement `resolve(identifier, region=None)` with ISIN `US...` → US catalog, other ISIN → EMEA catalog, EMEA miss → US fallback, and the reverse fallback for US misses. Verify tests for each routing branch and for a miss in both catalogs raising `ETFNotFoundError`.
- [ ] 2.2 Implement ticker search across both catalogs, the optional `?region=us|emea` restriction, and an `AmbiguousIdentifierError` when a ticker matches both catalogs without a region. Verify tests for a unique ticker, a region-restricted collision and an ambiguous collision.
- [ ] 2.3 Implement input validation accepting a 12-character ISIN or a 1–15 character ticker and raising `InvalidISINError` otherwise, keeping `validate()` behavior compatible with the Amundi client. Verify tests for valid ISIN, valid ticker, short/long/garbage identifiers.

## 3. Holdings and normalization

- [ ] 3.1 Implement the holdings fetch for both regions, selecting `component=holdings.all` / `locale=en_US` / `targetSite=us-ishares` for US and `component=holdings` / `locale=en_GB` / `targetSite=ishares-uk` for EMEA. Verify with trimmed `blackrock_holdings_us.json` and `blackrock_holdings_emea.json` fixtures that the column-oriented payload is read from `componentsByNameMap.holdings.containersByNameMap.all.dataPointsByNameMap`.
- [ ] 3.2 Implement a positional zip over the parallel `value` arrays that tolerates missing columns and returns one row per position. Verify a fixture test confirms row count, `asOfDate`, and that newer/older bond columns do not raise.
- [ ] 3.3 Implement `normalize_product()` producing the stable shape: `isin`, `product_id`, `source_region`, `name`, `ticker`, `url`, `language`, `as_of_date`, `characteristics`, `num_holdings`, `top_10_weight_pct`, `holdings` (top ten), `countries` and `sectors` (top five aggregated), `performance`, `composition` and `scraped_at`. Verify fixture tests assert every top-level key, `characteristics.investment_region` from `aladdinRegion`, and `as_of_date` in ISO-8601.
- [ ] 3.4 Implement percentage handling without rescaling: use `holdingPercent` → `marketWeight` → `notionalWeight`, round to two decimals, and drop `null` sectors/countries from the aggregates. Verify a test with a `5.77894` weight returning `5.78` and a position without sector not creating a `null` entry.
- [ ] 3.5 Implement performance mapping from the catalog (annualized 1/3/5/10-year NAV plus YTD, as percentages) and omit missing metrics. Verify tests for a fully populated catalog and for a catalog with no performance returning `{}`.
- [ ] 3.6 Add the in-memory snapshot cache and `get_product_with_meta(identifier, region, language, max_age, include_composition)` returning data, fetch timestamp and cache flag, keeping the full composition cached internally. Verify tests for cache hit, expiry, `max_age=0` and `composition` shaping.

## 4. PostgreSQL snapshot

- [ ] 4.1 Add the `blackrock_snapshots` table with `PRIMARY KEY (isin, language)` plus `store_blackrock_snapshot()` and `get_blackrock_snapshot()` to `src/postgres_store.py`, keeping the best-effort contract used by Amundi. Verify with mocked-pool unit tests for upsert, read and `-1` on failure.
- [ ] 4.2 Verify the snapshot round-trip preserves the JSON document and the ISO-8601 `scraped_at`, extending the existing store tests. Run the opt-in integration test when `POSTGRES_TEST_DATABASE_URL` is set.

## 5. Service orchestration

- [ ] 5.1 Add `get_blackrock()` to `src/api_service.py` with the cache-first order (PostgreSQL snapshot, in-memory cache, live iShares call), a `("blackrock", isin, language)` lock and the shared upstream semaphore. Verify with mocked client/store tests that a fresh snapshot avoids the client call and a stale one triggers it.
- [ ] 5.2 Implement `fresh`, `max_age`, `composition` and best-effort persistence in `get_blackrock()`, and extend `health()` with the BlackRock source and timeout. Verify tests for `fresh=true`, TTL override, a failing store that still returns data, and the health payload.

## 6. HTTP endpoint

- [ ] 6.1 Add `GET /blackrock/{identifier}` to `src/api.py` with `region`, `language`, `fresh`, `max_age` and `composition` parameters plus the `X-Data-Source`, `X-Cached-At` and `Cache-Control` headers. Verify TestClient tests for a successful US ISIN, an EMEA ISIN, a ticker with `region` and `composition=true`.
- [ ] 6.2 Confirm the existing exception handlers map BlackRock failures to `400`, `404`, `502`, `504`, `503` and `500` without new handlers, and that `AmbiguousIdentifierError` maps to `400` with an actionable detail. Verify TestClient tests for each status code.
- [ ] 6.3 Update the root endpoint list and `/health` payload to announce the BlackRock/iShares source. Verify the root and health tests.
- [ ] 6.4 Document the endpoint in `README.md`: route, identifier and `region` semantics, query parameters, response shape, the difference between `source_region` and `characteristics.investment_region`, status codes and the three configuration variables. Verify the documented examples match the TestClient behavior.

## 7. Integration and regression

- [ ] 7.1 Run the full test suite and confirm the existing `/etf/{isin}` and `/amundi/{isin}` tests still pass unchanged. Verify with `pytest tests`.
- [ ] 7.2 Run `openspec validate add-blackrock-provider --strict` and fix any spec formatting or scenario warnings.
- [ ] 7.3 Smoke-test against live iShares with a US ISIN and an EMEA ISIN, confirm a second request is served from cache via `X-Data-Source`, and record the result. Run only when network access to iShares is available.

## Workflow follow-up

- Review the planning artifacts, then start the apply workflow.
- Archive the change after implementation and verification are complete.
