# justetf-etf-count Specification

## Purpose

Expose as structured data the total number of ETFs that justETF publishes on
its screener page ("Filtered results"), per language edition, so API consumers
can know the size of the listed universe without scraping the screener.

## Requirements

### Requirement: ETF count endpoint
The system SHALL expose `GET /etfs/count` returning a JSON object with `language`, `source_url`, `scraped_at` (ISO-8601 UTC), and `count` as an integer. The `count` SHALL be the number of ETFs published by the justETF screener for the requested language edition at scrape time.

#### Scenario: Successful count
- **WHEN** a client requests `GET /etfs/count?language=en`
- **THEN** the response is 200 with `language` `en`, the English screener `source_url`, a `scraped_at` timestamp, and `count` equal to the total published by the English screener

#### Scenario: No hard-coded total
- **WHEN** justETF publishes a different total than the one observed when the endpoint was built
- **THEN** `count` equals the newly published total, without any code change

### Requirement: Canonical screener source
The system SHALL scrape `https://www.justetf.com/{language}/search.html?ls=any&search=ETFS&spc=all` and SHALL extract only the screener's published filtered-results total. It MUST NOT use the browser's Wicket AJAX fragment (`_wicket=1` and its component path), MUST NOT drop any of the three query parameters, and MUST NOT derive the total from PostgreSQL (`/catalog`) or by summing filter facets.

#### Scenario: Source URL fidelity
- **WHEN** a client requests `GET /etfs/count?language=it`
- **THEN** the response's `source_url` is `https://www.justetf.com/it/search.html?ls=any&search=ETFS&spc=all`
- **AND** the upstream request is made to that URL without `_wicket=1`

#### Scenario: Distinct from the stored catalog
- **WHEN** no ETF snapshot is stored in PostgreSQL
- **THEN** `GET /etfs/count` still returns the screener total, while `GET /catalog` returns `count` 0

### Requirement: Language resolution and validation
The system SHALL support only `en` and `it` for this endpoint, resolved exactly like the rest of the API: explicit `?language=` wins, otherwise the first supported `Accept-Language` entry, otherwise `en`. An explicitly requested unsupported language (including `es` in v1) SHALL be rejected with HTTP 400 before any upstream request.

#### Scenario: Explicit supported language
- **WHEN** a client requests `GET /etfs/count?language=it`
- **THEN** the response's `language` is `it` and the Italian screener is scraped

#### Scenario: Per-edition totals
- **WHEN** the same client requests `GET /etfs/count?language=en` and then `GET /etfs/count?language=it`
- **THEN** each response's `language` and `source_url` match its edition and each `count` is that edition's published total, even when the editions publish different totals

#### Scenario: Explicit unsupported language
- **WHEN** a client requests `GET /etfs/count?language=es`
- **THEN** the response is 400 and no upstream request is made

#### Scenario: Accept-Language fallback
- **WHEN** no `language` parameter is given and `Accept-Language` prefers Italian over English
- **THEN** the response's `language` is `it`

### Requirement: Numeric normalisation
The system SHALL normalise the published filtered-results string to the integer `count`. Thousand separators SHALL be interpreted according to the response language (`en`: `4,338`; `it`: `4.338`), so both become `4338`. The value MUST NOT be returned as a string.

#### Scenario: English formatting
- **WHEN** the English screener publishes `4,338`
- **THEN** the response contains `count` `4338` as a JSON number

#### Scenario: Italian formatting
- **WHEN** the Italian screener publishes `4.338`
- **THEN** the response contains `count` `4338` as a JSON number

### Requirement: Caching behaviour and headers
The system SHALL serve the count through the same cache contract as `GET /etfs/popular`: in-memory cache per language with the configured TTL (`ETF_API_CACHE_TTL`), `?fresh=true` bypassing it, `?max_age=` overriding the TTL per request, and headers `X-Data-Source` (`scrape`/`cache`), `X-Cached-At` on cache hits only, and `Cache-Control: public, max-age=<remaining>`. The count SHALL NOT be persisted to PostgreSQL in v1.

#### Scenario: Second request within TTL
- **WHEN** the endpoint is requested twice within the TTL for the same language
- **THEN** the second response has `X-Data-Source: cache`, carries `X-Cached-At`, and no second upstream request is made

#### Scenario: Fresh bypass
- **WHEN** a client requests `GET /etfs/count?fresh=true`
- **THEN** the screener is re-scraped and the response has `X-Data-Source: scrape` and `Cache-Control: public, max-age=0`

#### Scenario: Languages cached independently
- **WHEN** `GET /etfs/count?language=en` is requested and a cached Italian count exists
- **THEN** the English count is fetched or served from its own cache entry, not from the Italian one

### Requirement: Upstream error mapping
The system SHALL map failures like the rest of the API: upstream timeout to 504, other upstream failures (including the filtered-results count not being found on an otherwise reachable screener page) to 502, and saturation of the concurrent-scrape limit to 503 with `Retry-After`. Error bodies SHALL be `{"detail": ...}` without internal details.

#### Scenario: Upstream timeout
- **WHEN** scraping the screener times out
- **THEN** the response is 504

#### Scenario: Count element missing
- **WHEN** the screener page loads but contains no filtered-results count
- **THEN** the response is 502, not a 200 with `count` 0 or `null`

### Requirement: Programmatic scraper access
The scraper module SHALL offer the ETF count programmatically with the same conventions as `get_data`/`getDataDict` and `get_popular_data`/`getPopularETFs`: a typed function that raises the existing `ETFError` subclasses, and a legacy wrapper returning `-1` on any error instead of raising.

#### Scenario: Typed access rejects unsupported language
- **WHEN** the typed function is called with `es` in v1
- **THEN** it raises `UnsupportedLanguageError` without any network access

#### Scenario: Legacy wrapper error contract
- **WHEN** the legacy wrapper is called and scraping fails
- **THEN** it returns `-1` rather than raising
