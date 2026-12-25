# Tasks

## 1. Scraper core and normalisation

- [x] 1.1 In `src/JustETFScraper_modern.py`, add the canonical screener fetch (`https://www.justetf.com/{language}/search.html?ls=any&search=ETFS&spc=all`, all three parameters, no `_wicket=1`) via the existing `_fetch_url`, plus an `HTMLParser` subclass capturing the text of the element with `data-testid="comp_legacy-search_active-filters_count"`; add trimmed en/it HTML fixtures to `tests/conftest.py` and verify with unit tests in a new `tests/test_etf_count.py` asserting the exact fetch URL per language and that the parser extracts the published total (and nothing else) from each fixture.
- [x] 1.2 In `src/data_models.py`, add `normalise_etf_count` returning `{language, source_url, scraped_at, count}`, reusing `_count_to_int` for separator handling; verify with unit tests that plain `4338`, English `4,338`, and Italian `4.338` all normalise to the integer `4338` and that `source_url` matches the requested language edition.
- [x] 1.3 In `src/JustETFScraper_modern.py`, add the typed accessors (`get_etf_count_data_with_meta`, `get_etf_count_data`) and the legacy wrapper (`getETFCount` returning `-1` on error), with the raw published string cached under an `etf_count_{language}` key and `UpstreamError` raised when the count element is absent or non-numeric; verify with unit tests covering unsupported language raising `UnsupportedLanguageError` with no fetch, missing element raising `UpstreamError`, a published `0` being accepted, legacy `-1` on failure, TTL cache hits, and `max_age=0` forcing a refetch.

## 2. Service layer, HTTP endpoint, and documentation

- [x] 2.1 In `src/api_service.py`, add `get_etf_count(language, fresh, max_age)` mirroring `get_popular_etfs` (language validation, `effective_ttl`, `_get_key_lock("ETF_COUNT", language)`, shared scrape semaphore, no PostgreSQL access in v1); verify with service tests in `tests/test_etf_count.py` covering `max_age`/`fresh` propagation to the scraper, cache-vs-scrape source reporting, `ServerBusyError` when the semaphore cannot be acquired, and independent en/it cache entries.
- [x] 2.2 In `src/api.py`, add the `GET /etfs/count` route next to `/etfs/popular` (same `_resolve_language` and `_data_response`) and list `/etfs/count` in the `GET /` endpoint list; verify with endpoint tests covering the response shape and headers on scrape and on a second cached request, `?language=it`, `Accept-Language` fallback, `?language=es` returning 400 with no upstream fetch, timeout returning 504, missing count element returning 502, `?fresh=true` bypassing the cache, and `/` listing the new route.
- [x] 2.3 Document the endpoint in `README.md` (endpoints table plus a short section with a `curl` example and the response shape, noting the count is per language edition and distinct from `/catalog`); verify by checking the documented example matches the shape asserted by the endpoint tests in 2.2.

## 3. Integration verification

- [x] 3.1 Run the full network-free suite with `python -m pytest tests` and verify all tests pass, including the pre-existing endpoint suites.
- [x] 3.2 Run a one-off live smoke check against justETF (outside pytest): start the API, request `GET /etfs/count?language=en` and `?language=it`, and verify both return totals matching the live screener pages (`data-testid="comp_legacy-search_active-filters_count"`) at that moment.
- [x] 3.3 Run `openspec validate "add-justetf-etf-count" --strict` and verify it passes.
