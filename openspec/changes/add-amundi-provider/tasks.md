# Tasks

## 1. Amundi client foundation

- [x] 1.1 Create `src/amundi_client.py` with the Amundi URL, default context, timeout and curated payload builder, including `AMUNDI_PAYLOAD_FILE` merge behavior. Verify a unit test asserts the payload contains the requested `productIds` and the expected `characteristics`, `metrics`, `breakDown` and `composition` keys.
- [x] 1.2 Implement the JSON `POST` with `urllib`, browser headers, configurable timeout and the `certifi` / `AMUNDI_CA_BUNDLE` SSL context. Verify with a mocked `urlopen` test that no real network call is made and that HTTP, timeout and malformed-JSON failures raise the expected typed errors.
- [x] 1.3 Implement response normalization into the stable shape: identity, characteristics, `INDEX_*` and `FUND_*` breakdowns, weights as percentages, `num_holdings`, annualized performance, optional composition and language-selected investment objective. Verify with fixture-based unit tests covering index/fund separation, `adjustedWeight`, missing breakdowns and language fallback.
- [x] 1.4 Add the in-memory TTL cache and `get_product_with_meta(isin, language, max_age, include_composition)` to `amundi_client`, returning data plus fetch timestamp and cache flag. Verify tests for cache hit, expiry and `max_age=0`.
- [x] 1.5 Add `AMUNDI_API_TIMEOUT`, `AMUNDI_PAYLOAD_FILE` and `AMUNDI_CA_BUNDLE` to `.env.example`, and add `certifi` to `requirements.txt`. Verify the module imports with and without `certifi` and that the timeout environment variable is honoured.

## 2. PostgreSQL snapshot

- [x] 2.1 Add the `amundi_snapshots` table and index plus `store_amundi_snapshot()` and `get_amundi_snapshot()` to `src/postgres_store.py`, keeping the existing best-effort contract. Verify with mocked-pool unit tests for upsert, read, and `-1` on failure.
- [x] 2.2 Verify the snapshot round-trip keeps the JSON document and ISO-8601 `scraped_at` unchanged, using the existing store test style. Run the opt-in integration test when `POSTGRES_TEST_DATABASE_URL` is set.

## 3. Service orchestration

- [x] 3.1 Add `get_amundi()` to `src/api_service.py` with the cache-first order (PostgreSQL snapshot, in-memory cache, live Amundi call), per-key lock and shared upstream semaphore. Verify with mocked client/store tests that a fresh snapshot avoids the client call and a stale one triggers it.
- [x] 3.2 Implement `fresh`, `max_age` and best-effort persistence in `get_amundi()`, and extend the lock key with the Amundi source prefix without changing JustETF locking. Verify tests for `fresh=true`, TTL override and a failing store that still returns data.
- [x] 3.3 Verify the cache key includes `language` so two languages do not share a stored objective text. Add a test that requests `en` and `it` and asserts both snapshots are read independently.

## 4. HTTP endpoint

- [x] 4.1 Add `GET /amundi/{isin}` to `src/api.py` with `language`, `fresh`, `max_age` and `composition` parameters, plus `X-Data-Source`, `X-Cached-At` and `Cache-Control` headers. Verify TestClient tests for a successful response, cache hit headers and `composition=true`.
- [x] 4.2 Confirm the existing exception handlers map Amundi failures to `400`, `404`, `502`, `504`, `503` and `500` without new handlers. Verify TestClient tests for each status code.
- [x] 4.3 Update the root endpoint list and health payload to mention the Amundi source. Verify the root and health tests.
- [x] 4.4 Document the endpoint in `README.md`: route, query parameters, response shape, `INDEX_*` vs `FUND_*` semantics, status codes and new configuration variables. Verify the documented examples match the TestClient behavior.

## 5. Integration and regression

- [x] 5.1 Run the full test suite and confirm the existing `/etf/{isin}` tests still pass unchanged. Verify with `pytest tests`.
- [x] 5.2 Run `openspec validate add-amundi-provider --strict` and fix any spec formatting or scenario warnings.

## Workflow follow-up

- Review the planning artifacts, then start the apply workflow.
- Archive the change after implementation and verification are complete.
