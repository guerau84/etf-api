# jpmorgan-etf-data Specification

## Purpose

Expose J.P. Morgan UCITS ETF data through a dedicated HTTP endpoint with a stable, source-specific response contract, independent from JustETF, Amundi, BlackRock/iShares and Invesco.

## ADDED Requirements

### Requirement: Dedicated J.P. Morgan endpoint

The system SHALL expose `GET /jpmorgan/{isin}` to retrieve UCITS ETF data from J.P. Morgan Asset Management. The endpoint SHALL be independent from `GET /etf/{isin}`, `GET /amundi/{isin}`, `GET /blackrock/{identifier}` and `GET /invesco/{isin}`; failures on those endpoints MUST NOT affect it, and it MUST NOT require them.

#### Scenario: J.P. Morgan ISIN is available

- **WHEN** a client requests `GET /jpmorgan/IE00BJRCLL96`
- **THEN** the system responds `200` with a J.P. Morgan document

#### Scenario: Other endpoints are unaffected

- **WHEN** a client requests `GET /etf/IE00B4L5Y983` or `GET /invesco/IE00BFZXGZ54`
- **THEN** the response shape and status codes are the same as before this change

### Requirement: Stable J.P. Morgan response shape

The response SHALL contain the top-level keys `isin`, `product_id`, `name`, `ticker`, `url`, `language`, `as_of_date`, `characteristics`, `num_holdings`, `top_10_weight_pct`, `holdings`, `countries`, `sectors`, `performance`, `composition` and `scraped_at`. `composition` SHALL be `null` unless explicitly requested.

#### Scenario: Successful response has the stable shape

- **WHEN** J.P. Morgan returns an ETF for the requested ISIN
- **THEN** every documented top-level key is present
- **AND** `composition` is `null` by default

### Requirement: ETF-only scope and unknown ISIN

The system SHALL serve only UCITS ETFs (`fundTypeCode` indicating an ETF). Products that are not ETFs (such as J.P. Morgan mutual funds) SHALL be treated as not found. An empty upstream document (`fundData` absent/null or an all-null template without a share-class name) SHALL also be treated as an unknown ISIN.

#### Scenario: Non-ETF J.P. Morgan fund

- **WHEN** the ISIN resolves upstream to a non-ETF fund
- **THEN** the endpoint responds `404`

#### Scenario: Unknown ISIN with empty document

- **WHEN** J.P. Morgan returns an empty `fundData` document for the ISIN
- **THEN** the endpoint responds `404`

### Requirement: Identity and characteristics

The system SHALL map identity into `isin`, `product_id` (the ISIN), `name` (share-class name), `ticker` (primary ticker), `url` (`null` in v1) and `language`. `characteristics` MUST include TER, AUM, benchmark, replication method, distribution frequency, currency, currency hedging, domicile, inception date, asset class, management style, investment region, fund focus, product type and SFDR classification when supplied; missing values SHALL be `null`.

#### Scenario: Characteristics are mapped

- **WHEN** J.P. Morgan supplies total expense ratio `0.19` and benchmark `JP Morgan Diversified Factor Global Developed (Region Aware) Equity Index`
- **THEN** `characteristics.ter` is `0.19`
- **AND** `characteristics.benchmark` is that benchmark name

#### Scenario: Missing values are null

- **WHEN** J.P. Morgan does not supply a replication method for a product
- **THEN** `characteristics.replication_method` is `null`

### Requirement: Holdings come from the full daily list

The system SHALL populate `holdings` with the ten largest positions of the full daily holdings list, sorted by weight descending. Weights SHALL be percentages exactly as published, rounded to two decimals. Each position MUST include `name`, `isin`, `cusip`, `weight_pct`, `sector`, `country` and `currency`, with `null` for values J.P. Morgan does not supply.

#### Scenario: Daily weights are used as published

- **WHEN** the daily list reports a holding with market value percent `0.350248`
- **THEN** the corresponding `weight_pct` is `0.35`
- **AND** its `isin`, `country` and `currency` are preserved when supplied

#### Scenario: Holdings totals

- **WHEN** the daily list returns the full position list
- **THEN** `num_holdings` is the number of positions in that list
- **AND** `top_10_weight_pct` is the sum of the ten largest raw weights, rounded to two decimals
- **AND** `as_of_date` is the daily holdings effective date

### Requirement: Countries and sectors breakdowns

The system SHALL populate `countries` and `sectors` with the top five entries of the regional and sector breakdowns, excluding any `Total` row. A breakdown that is absent or empty SHALL yield an empty list for that field only, and the endpoint SHALL still respond `200`.

#### Scenario: Breakdowns are returned without the Total row

- **WHEN** the regional breakdown returns `EE.UU.` with value `72.7` plus a `Total` row of `100.0`
- **THEN** `countries` contains `{"name": "EE.UU.", "weight_pct": 72.7}` among its top entries
- **AND** no returned entry is named `Total`

#### Scenario: Empty breakdown does not fail the request

- **WHEN** the sector breakdown is empty for a government bond ETF
- **THEN** the endpoint still responds `200`
- **AND** `sectors` is an empty list

### Requirement: Performance in BlackRock shape

The system SHALL populate `performance` with annualized NAV returns for 1, 3, 5 and 10 years (`nav_annualized_pct`, keyed `1y`/`3y`/`5y`/`10y`) plus `ytd_pct` when supplied, converting upstream fractions to percentages rounded to two decimals and omitting metrics J.P. Morgan does not supply.

#### Scenario: Performance fractions are converted

- **WHEN** the annualized one-year return fraction is `0.138839`
- **THEN** `performance.nav_annualized_pct["1y"]` is `13.88`

#### Scenario: Missing metrics are omitted

- **WHEN** J.P. Morgan supplies no ten-year return for a fund
- **THEN** `performance.nav_annualized_pct` has no `10y` key

### Requirement: Optional full composition

The endpoint SHALL accept `composition=true`. When true, the response SHALL include the full position list in `composition` with the same position shape as `holdings`. When false or absent, `composition` SHALL be `null`.

#### Scenario: Composition requested

- **WHEN** a client requests `GET /jpmorgan/IE00BJRCLL96?composition=true`
- **THEN** `composition` is the full position list

#### Scenario: Composition not requested

- **WHEN** a client requests `GET /jpmorgan/IE00BJRCLL96`
- **THEN** `composition` is `null`

### Requirement: Language passthrough to verified locales

The endpoint SHALL resolve the requested language from `?language=` or, failing that, the highest-quality `Accept-Language` primary subtag, then pass it to J.P. Morgan using the matching upstream country/language pair for the verified locales `es`, `en`, `de`, `fr`, `it` and `pt`. Absent or unsupported languages SHALL fall back to `es`. The response `language`, cache keys and persistence keys SHALL use the language actually served.

#### Scenario: Supported language is passed through

- **WHEN** a client requests `GET /jpmorgan/IE00BJRCLL96?language=en`
- **THEN** the response has `language` equal to `en` and localized texts come from the English upstream locale

#### Scenario: Unsupported language falls back to Spanish

- **WHEN** a client requests `?language=xx` for a valid ETF
- **THEN** the endpoint still responds `200`
- **AND** the response has `language` equal to `es`

### Requirement: Cache-first retrieval

The system SHALL serve a stored J.P. Morgan snapshot when its age is within the effective TTL, use the in-memory provider cache next, and call J.P. Morgan only when both caches are stale. `fresh=true` MUST bypass both caches, and `max_age` MUST override the TTL for that request.

#### Scenario: Fresh snapshot is served from cache

- **WHEN** a matching snapshot is younger than the effective TTL
- **THEN** the system responds without calling J.P. Morgan
- **AND** `X-Data-Source` is `cache`

#### Scenario: Fresh request bypasses caches

- **WHEN** a client requests `?fresh=true`
- **THEN** the system calls J.P. Morgan
- **AND** `X-Data-Source` is `scrape`

### Requirement: Best-effort persistence

The system SHALL persist each live J.P. Morgan snapshot and MUST continue serving the response when persistence is unavailable or not configured. Persistence failures SHALL NOT change the response status.

#### Scenario: Persistence is unavailable

- **WHEN** the snapshot store is unreachable during a live J.P. Morgan request
- **THEN** the endpoint still responds `200` with the J.P. Morgan data

### Requirement: Error mapping

The endpoint SHALL map an invalid ISIN format to `400`, an ISIN unknown to J.P. Morgan (including empty upstream documents and non-ETF products) to `404`, a J.P. Morgan timeout to `504`, other upstream failures (including the upstream HTTP 500 HTML error page some unknown ISINs produce) to `502`, and a saturated upstream queue to `503` with `Retry-After`. Unexpected errors SHALL return `500` without leaking internal details.

#### Scenario: Unknown ISIN

- **WHEN** J.P. Morgan returns an empty document for the ISIN
- **THEN** the endpoint responds `404`

#### Scenario: Timeout

- **WHEN** a J.P. Morgan request exceeds the configured timeout
- **THEN** the endpoint responds `504`

#### Scenario: Malformed upstream response

- **WHEN** J.P. Morgan returns an ETF document without a valid daily holdings list
- **THEN** the endpoint responds `502`

### Requirement: Response metadata

Successful responses SHALL include `X-Data-Source`, `X-Cached-At` on cache hits, `Cache-Control` with the remaining TTL, and the CORS exposure header.

#### Scenario: Cache hit metadata

- **WHEN** the response is served from a cached snapshot
- **THEN** `X-Data-Source` is `cache`
- **AND** `X-Cached-At` is the snapshot timestamp
