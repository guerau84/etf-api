# Design

## Context

See proposal.md for motivation. The relevant precedent is `GET /etfs/popular`
(spec `popular-etfs`), which already solves the same shape of problem: scrape
one justETF page per language, parse it with an `HTMLParser` subclass in
`src/JustETFScraper_modern.py`, hand raw rows to a `normalise_*` function in
`src/data_models.py`, serve them from `src/api_service.py` behind a per-key
lock and the shared scrape semaphore, and expose them from `src/api.py` with
the standard cache headers. This change adds a second member of that family
instead of introducing a new pattern.

Verified upstream facts (probed during exploration, 2026-12-26):

- `GET https://www.justetf.com/en/search.html?ls=any&search=ETFS&spc=all`
  returns the full screener page (~733 KB) containing
  `<span data-testid="comp_legacy-search_active-filters_count">4338</span>`.
- The same URL with `_wicket=1` and proper Wicket AJAX headers returns only
  `<ajax-response><redirect>.../en-de/search.html?...` — the browser URL is an
  AJAX fragment bound to a Wicket session, not a fetchable document.
- All three parameters are load-bearing: without `spc=all` the English total
  was 5133; without `ls=any` the count element is absent.
- The Italian edition publishes a different total (3342) under the same
  `data-testid`, so the count is per-edition, not per-language-label.

## Goals / Non-Goals

**Goals:**

- Serve the screener's published filtered-results total as
  `{language, source_url, scraped_at, count}` from `GET /etfs/count`, reusing
  the popular-ETFs pipeline (fetch, cache, lock, semaphore, headers, errors).
- Fail loudly (502) when the count element disappears from the markup, rather
  than guessing a total.

**Non-Goals:**

- No PostgreSQL persistence, schema change, or `/catalog` involvement in v1.
- No new query parameters beyond `language`, `fresh`, `max_age`; no filters
  over the screener (asset class, country, etc.) and no pagination.
- No support for languages beyond the existing `en`/`it` set.
- No fallback derivation of the total (facet sums, table row counting).

## Decisions

### Mirror the popular-ETFs pipeline end to end

`src/api.py` gets a thin route next to `get_popular_etfs` (same `_resolve_language`,
same `_data_response`); `src/api_service.py` gets `get_etf_count` following
`get_popular_etfs` (validate language, `effective_ttl`, per-key lock, semaphore,
no DB); `src/JustETFScraper_modern.py` gets the fetch/parse/typed/legacy
functions following `_get_popular_raw_with_meta` / `get_popular_data*` /
`getPopularETFs`; `src/data_models.py` gets `normalise_etf_count`.

Alternatives considered: a standalone module for this feature (rejected — it
would duplicate cache, language, and error plumbing that the scraper module
already centralises), and serving the count from `/catalog` (rejected — that
endpoint is defined as PostgreSQL-only and must not call upstream).

### Canonical URL without the Wicket fragment

The fetch target is built as
`https://www.justetf.com/{language}/search.html?ls=any&search=ETFS&spc=all`
(parameter order preserved as probed) via the existing `_fetch_url`, so timeout
and HTTP-error typing come for free. The user-supplied `_wicket=1` component
URL is used only as evidence of which page/parameters are intended.

Alternative considered: replaying the Wicket AJAX request (rejected — it
requires a session and returns a redirect/fragment, as verified above).

### Parser anchors on the `data-testid` span, with no fallback

A small `HTMLParser` subclass captures the text of the element with
`data-testid="comp_legacy-search_active-filters_count"`, following the
`PopularETFsParser` style (no regex over the whole document). An absent or
non-numeric capture raises `UpstreamError`, mirroring "popular section missing
-> 502".

Alternatives considered: matching the localised label text ("Filtered results:"
/ "Risultati filtrati:") (rejected — labels are translation-fragile and the
`data-testid` is the site's own stable hook, already relied on elsewhere);
summing the "All Asset Classes (N)" facet (rejected — unproven semantics and
another fragile text match). Distinguish "absent" from a published `0`: only
absence/non-numeric input is an error.

### Language-aware, cached per language

`?language=` is resolved by the existing `_resolve_language` (explicit wins,
then first supported `Accept-Language`, then `en`); unsupported explicit
languages raise `UnsupportedLanguageError` before any fetch, as in popular.
Cache entries are keyed `etf_count_{language}` in the scraper's existing
`_parsed_cache` (cannot collide with `{ISIN}_{language}` or `popular_{language}`
keys, and is cleared by the existing `clear_cache()`), guarded in the service
by `_get_key_lock("ETF_COUNT", language)` plus the shared semaphore. The raw
published string is cached and normalised per call, like popular's raw rows.

### Normalisation reuses `_count_to_int`

`normalise_etf_count(raw, language, scraped_at)` returns
`{language, source_url, scraped_at, count}` where `count` comes from the
existing `_count_to_int` (strips both `,` and `.` thousand separators). The
site currently publishes unseparated digits (4338), but a future `4,338` /
`4.338` past 10,000 is handled for free; an integer count has no decimal
ambiguity, so locale-specific parsing (`_locale_amount_to_float`) is unnecessary.

### Programmatic surface mirrors popular

Typed: `get_etf_count_data_with_meta(language, max_age)` returning
`(data, timestamp, from_cache)` and `get_etf_count_data(language, max_age)`;
legacy: `getETFCount(language, max_age)` returning `-1` on any error, following
`getPopularETFs`. No new exception types and no new HTTP handlers are needed —
`api.py` already maps `UnsupportedLanguageError`/`UpstreamTimeoutError`/
`UpstreamError`/`ServerBusyError`.

## Risks / Trade-offs

- [justETF renames the `data-testid`] → Parser finds nothing and the endpoint
  returns an explicit 502 instead of a wrong number. Mitigated by a trimmed
  real-markup fixture in tests and one manual live smoke check when applying;
  the fix would then be a one-line anchor change.
- [~700 KB screener page per fresh scrape] → Same cost class as the popular
  homepage scrape; bounded by the shared semaphore, the 300 s default TTL
  cache, and `fresh=true` being opt-in. No streaming parser needed at this size.
- [Upstream silently changes the meaning of `ls`/`search`/`spc`] → `source_url`
  in every response makes the exact source auditable, and the spec pins all
  three parameters. Dropping `spc=all` was measured to change the total, so
  the parameters are treated as part of the contract.
- [Count element present but total formatted with separators] → `_count_to_int`
  covers `4,338` and `4.338`; covered by unit tests.

## Migration Plan

Code-only deploy: no schema, config, or dependency changes, so rollback is
simply reverting the commit (the in-memory cache is per-process and dies with
the process). Existing endpoints are untouched.
