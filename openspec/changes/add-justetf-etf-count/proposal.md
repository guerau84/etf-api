# Proposal

## Why

The API can return data for a single ETF (`/etf/{isin}`), the popular ETFs
(`/etfs/popular`), and ETFs already stored in PostgreSQL (`/catalog`), but it
cannot answer "how many ETFs does justETF list right now?". justETF publishes
that total on its screener page ("Filtered results"), so clients should be able
to read it as structured JSON instead of scraping the screener themselves.

## What Changes

- Add `GET /etfs/count` returning the total number of ETFs published by the
  justETF screener for the requested language edition.
- The endpoint accepts the same `language`, `fresh`, and `max_age` parameters
  and metadata headers as `GET /etfs/popular`, and is served through the same
  in-memory cache, per-key lock, and upstream concurrency budget. No PostgreSQL
  persistence in v1.
- Add programmatic access in the scraper module following the existing
  conventions: a typed function raising `ETFError` subclasses and a legacy
  wrapper returning `-1` on error.
- The upstream source is the canonical screener URL
  `https://www.justetf.com/{language}/search.html?ls=any&search=ETFS&spc=all`
  without the browser's Wicket AJAX fragment (`_wicket=1`, component path),
  which only works inside a Wicket AJAX session and otherwise redirects.
  All three query parameters are load-bearing: dropping `spc=all` returns a
  different total, and dropping `ls=any` returns a page without the count.
- The count is language-aware: the English and Italian editions list different
  totals (observed at proposal time: `en` 4338, `it` 3342), so `?language=`
  selects which edition is scraped, exactly as in the rest of the API.
- List the new route from `GET /` and document it in the README.
- No breaking changes: all existing endpoints keep their current behaviour.

## Capabilities

### New Capabilities

- `justetf-etf-count`: Expose the total number of ETFs published by the
  justETF screener ("Filtered results") as structured JSON, per language
  edition, with the API's standard caching, parameters, and error mapping.

### Modified Capabilities

<!-- None. No existing capability's requirements change; /catalog keeps
     describing only ETFs stored in PostgreSQL and remains distinct from
     the justETF screener total. -->

## Impact

- Affected code: `src/JustETFScraper_modern.py` (fetch, parser, typed and
  legacy accessors), `src/data_models.py` (normalisation),
  `src/api_service.py` (service function with cache/lock/semaphore),
  `src/api.py` (route and root endpoint list), `tests/` (new network-free
  tests mirroring `test_popular.py`), `README.md` (endpoint table and section).
- APIs: new `GET /etfs/count`; no changes to existing routes, no new
  dependencies, no database schema changes.
