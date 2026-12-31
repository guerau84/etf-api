# wisdomtree-etf-data Specification

## Purpose

Expose WisdomTree UCITS ETF data for a curated ISIN catalog through a dedicated HTTP endpoint with a stable, source-specific response contract, independent from JustETF, Amundi, BlackRock/iShares and Invesco.

## ADDED Requirements

### Requirement: Dedicated WisdomTree endpoint

The system SHALL expose `GET /wisdomtree/{isin}` to retrieve WisdomTree ETF data. The endpoint SHALL be independent from `GET /etf/{isin}`, `GET /amundi/{isin}`, `GET /blackrock/{identifier}` and `GET /invesco/{isin}`; failures on those endpoints MUST NOT affect it, and it MUST NOT require them.

#### Scenario: WisdomTree ISIN is available

- **WHEN** a client requests `GET /wisdomtree/IE00BZ56RN96`
- **THEN** the system responds `200` with a WisdomTree document

#### Scenario: Other endpoints are unaffected

- **WHEN** a client requests `GET /etf/IE00B4L5Y983` or `GET /invesco/IE00BFZXGZ54`
- **THEN** the response shape and status codes are the same as before this change

### Requirement: Closed curated catalog

The system SHALL serve only the ISINs in its curated WisdomTree catalog, which maps each ISIN to the numeric WisdomTree fund id required by the holdings endpoint (14 unique ISINs in v1). A well-formed ISIN outside the catalog SHALL respond `404` without any upstream call, even if WisdomTree knows the product.

#### Scenario: Catalog ISIN is served

- **WHEN** a client requests `GET /wisdomtree/IE00BZ56SY76`
- **THEN** the system resolves numeric fund id `1000492` for the holdings lookup

#### Scenario: ISIN outside the catalog

- **WHEN** a client requests `GET /wisdomtree/IE00B4L5Y983`
- **THEN** the system responds `404`
- **AND** no WisdomTree upstream request is made

### Requirement: Stable WisdomTree response shape

The response SHALL contain the top-level keys `isin`, `product_id`, `name`, `ticker`, `url`, `language`, `as_of_date`, `characteristics`, `num_holdings`, `top_10_weight_pct`, `holdings`, `countries`, `sectors`, `performance`, `composition` and `scraped_at`. `composition` SHALL be `null` unless explicitly requested.

#### Scenario: Successful response has the stable shape

- **WHEN** WisdomTree returns data for a catalog ISIN
- **THEN** every documented top-level key is present
- **AND** `composition` is `null` by default

### Requirement: Identity mapping

The system SHALL map `product_id` to the numeric WisdomTree fund id as a string, `name` and `ticker` to the latest performance row (`ticker` exactly as published, including any exchange suffix), and `url` to `null`. When performance is unavailable, `name` and `ticker` SHALL be `null` while `isin` and `product_id` still identify the catalog entry.

#### Scenario: Identity is mapped from performance

- **WHEN** the latest performance row carries `productName` `WisdomTree Global Quality Dividend Growth UCITS ETF - USD` and `fundTicker` `GGRW LN`
- **THEN** `name` and `ticker` match those values
- **AND** `product_id` is the mapped numeric fund id as a string

#### Scenario: Performance unavailable leaves identity null

- **WHEN** the performance endpoint has no data for a catalog ISIN
- **THEN** `name` and `ticker` are `null`
- **AND** `isin` and `product_id` still identify the catalog entry

### Requirement: Characteristics

`characteristics` MUST include TER, AUM, benchmark, replication method, distribution frequency, currency, currency hedging, domicile, inception date, asset class, management style, investment region, fund focus, product type and SFDR classification. Only `benchmark` SHALL be populated (from the latest performance row); every other value SHALL be `null` in v1.

#### Scenario: Only benchmark is populated

- **WHEN** the latest performance row carries an `idxBmkName`
- **THEN** `characteristics.benchmark` is that value
- **AND** `characteristics.ter` and the remaining keys are `null`

#### Scenario: Benchmark null without performance

- **WHEN** the performance endpoint has no data for a catalog ISIN
- **THEN** `characteristics.benchmark` is `null`

### Requirement: Calendar-year performance

The system SHALL map the performance endpoint's yearly rows into `performance.calendar_year_pct` (from `product`) and `performance.benchmark_calendar_year_pct` (from `idxBmk`), keyed by the four-digit year of `dt`. Values SHALL be fractions multiplied by 100 and rounded to two decimals; empty sub-series SHALL be omitted. An upstream `404` or empty list SHALL yield `performance` equal to `{}` while the request still succeeds.

#### Scenario: Yearly returns are mapped

- **WHEN** the performance endpoint returns `product` `0.28010106086730957` and `idxBmk` `0.2841585874557495` for `dt` `2017-12-31`
- **THEN** `performance.calendar_year_pct["2017"]` is `28.01`
- **AND** `performance.benchmark_calendar_year_pct["2017"]` is `28.42`

#### Scenario: Fund without a completed calendar year

- **WHEN** the performance endpoint answers `404` for catalog ISIN `IE000X7DRW38`
- **THEN** the system responds `200` with `performance` equal to `{}`

### Requirement: Holdings mapping

When the holdings endpoint returns a usable payload, the system SHALL populate `holdings` with the ten largest positions sorted by weight descending, each including `name`, `isin`, `cusip`, `weight_pct`, `sector`, `country` and `currency` (`null` when WisdomTree does not supply a value), and SHALL derive `num_holdings`, `top_10_weight_pct` and `as_of_date` from that payload. `countries` and `sectors` SHALL be empty lists in v1.

#### Scenario: Holdings are returned when reachable

- **WHEN** the holdings endpoint returns a valid payload for a catalog ISIN
- **THEN** `holdings` contains up to ten positions sorted by `weight_pct` descending
- **AND** `num_holdings` is the number of positions in the payload
- **AND** `countries` and `sectors` are empty lists

### Requirement: Holdings degradation

Any holdings failure (Cloudflare challenge, HTTP error, timeout, malformed payload) SHALL yield `holdings` `[]`, `num_holdings` `null`, `top_10_weight_pct` `null` and `as_of_date` `null` without failing the request. Holdings failures MUST NOT surface as an error status.

#### Scenario: Holdings blocked by Cloudflare

- **WHEN** the holdings endpoint answers the Cloudflare challenge (`403` HTML) for a catalog ISIN
- **THEN** the system still responds `200`
- **AND** `holdings` is `[]` and `num_holdings` is `null`

### Requirement: Optional full composition

The endpoint SHALL accept `composition=true`. When true, the response SHALL include the full position list in `composition` with the same position shape as `holdings` (empty when holdings are unavailable). When false or absent, `composition` SHALL be `null`.

#### Scenario: Composition requested

- **WHEN** a client requests `GET /wisdomtree/IE00BZ56RN96?composition=true` and holdings are reachable
- **THEN** `composition` is the full position list

#### Scenario: Composition not requested

- **WHEN** a client requests `GET /wisdomtree/IE00BZ56RN96`
- **THEN** `composition` is `null`

### Requirement: Fixed language

The endpoint SHALL accept a `language` parameter for consistency with the other providers, but it SHALL NOT change the upstream requests or the response: documents SHALL always have `language` set to `en`, and cache and persistence keys SHALL use `en`.

#### Scenario: Language parameter is ignored

- **WHEN** a client requests `?language=es`
- **THEN** the response still has `language` equal to `en`
- **AND** the same data is served as without the parameter

### Requirement: Cache-first retrieval

The system SHALL serve a stored WisdomTree snapshot when its age is within the effective TTL, use the in-memory provider cache next, and call WisdomTree only when both caches are stale. `fresh=true` MUST bypass both caches, and `max_age` MUST override the TTL for that request.

#### Scenario: Fresh snapshot is served from cache

- **WHEN** a matching snapshot is younger than the effective TTL
- **THEN** the system responds without calling WisdomTree
- **AND** `X-Data-Source` is `cache`

#### Scenario: Fresh request bypasses caches

- **WHEN** a client requests `?fresh=true`
- **THEN** the system calls WisdomTree
- **AND** `X-Data-Source` is `scrape`

### Requirement: Best-effort persistence

The system SHALL persist each live WisdomTree snapshot and MUST continue serving the response when persistence is unavailable or not configured. Persistence failures SHALL NOT change the response status.

#### Scenario: Persistence is unavailable

- **WHEN** the snapshot store is unreachable during a live WisdomTree request
- **THEN** the endpoint still responds `200` with the WisdomTree data

### Requirement: Error mapping

The endpoint SHALL map a malformed ISIN format to `400`, a well-formed ISIN outside the curated catalog to `404`, a performance-endpoint timeout to `504`, other performance-endpoint failures or malformed performance payloads to `502`, and a saturated upstream queue to `503` with `Retry-After`. Holdings failures SHALL NOT be mapped to an error status. Unexpected errors SHALL return `500` without leaking internal details.

#### Scenario: ISIN outside the catalog

- **WHEN** a client requests a well-formed ISIN that is not in the WisdomTree catalog
- **THEN** the endpoint responds `404`

#### Scenario: Performance timeout is not degraded

- **WHEN** a performance request exceeds the configured timeout
- **THEN** the endpoint responds `504`
- **AND** no empty document is cached or persisted for that ISIN

#### Scenario: Malformed performance payload

- **WHEN** the performance endpoint returns a non-empty payload that is not a list of yearly rows
- **THEN** the endpoint responds `502`

### Requirement: Response metadata

Successful responses SHALL include `X-Data-Source`, `X-Cached-At` on cache hits, `Cache-Control` with the remaining TTL, and the CORS exposure header.

#### Scenario: Cache hit metadata

- **WHEN** the response is served from a cached snapshot
- **THEN** `X-Data-Source` is `cache`
- **AND** `X-Cached-At` is the snapshot timestamp
