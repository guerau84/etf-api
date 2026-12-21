# blackrock-etf-data Specification

## Purpose

Expose BlackRock/iShares ETF data for US and European products through a dedicated HTTP endpoint with a stable, source-specific response contract, independent from JustETF and Amundi.

## Requirements

### Requirement: Dedicated BlackRock endpoint

The system SHALL expose `GET /blackrock/{identifier}` to retrieve ETF data from BlackRock/iShares. The endpoint SHALL be independent from `GET /etf/{isin}` and `GET /amundi/{isin}`; failures on those endpoints MUST NOT affect it, and this endpoint MUST NOT require them.

#### Scenario: iShares product is available

- **WHEN** a client requests `GET /blackrock/IE00B4L5Y983`
- **THEN** the system responds `200` with a BlackRock ETF document

#### Scenario: Existing endpoints are unaffected

- **WHEN** a client requests `GET /etf/IE00B4L5Y983` or `GET /amundi/LU1681043599`
- **THEN** their response shapes and status codes are the same as before this change

### Requirement: ISIN and ticker resolution across regions

The endpoint SHALL accept a 12-character ISIN or a ticker. An ISIN beginning with `US` SHALL resolve against the US catalog; any other ISIN SHALL resolve against the EMEA catalog; a miss SHALL fall back to the other catalog. For a ticker, the system SHALL search both catalogs.

#### Scenario: US ISIN resolves in the US catalog

- **WHEN** a client requests `GET /blackrock/US4642872000`
- **THEN** `isin` is `US4642872000`, `ticker` is `IVV` and `source_region` is `us`

#### Scenario: European ISIN resolves in the EMEA catalog

- **WHEN** a client requests `GET /blackrock/IE00B4L5Y983`
- **THEN** `isin` is `IE00B4L5Y983`, `ticker` is `SWDA` and `source_region` is `emea`

#### Scenario: Unknown identifier

- **WHEN** the identifier matches no product in either catalog
- **THEN** the endpoint responds `404`

### Requirement: Ticker ambiguity and region selection

The endpoint SHALL accept an optional `region` query parameter with the value `us` or `emea`. When a ticker exists in both catalogs and `region` is absent, the endpoint SHALL respond `400` with a message asking for an ISIN or a region. When `region` is present, it SHALL restrict the lookup to that catalog.

#### Scenario: Ambiguous ticker without region

- **WHEN** a ticker exists in both catalogs and the request omits `region`
- **THEN** the endpoint responds `400`
- **AND** the detail explains that an ISIN or `region` is required

#### Scenario: Region disambiguates a ticker

- **WHEN** a ticker exists in both catalogs and the request includes `region=emea`
- **THEN** the endpoint resolves the EMEA product

### Requirement: Catalog caching

The system SHALL cache each product catalog in memory with a configurable TTL and MUST NOT download a catalog for every request. When a refresh fails, the system SHALL continue using the previously cached catalog if one exists.

#### Scenario: Repeated lookups reuse the catalog

- **WHEN** two requests resolve identifiers from the same region within the catalog TTL
- **THEN** the catalog is fetched at most once

#### Scenario: Catalog refresh failure uses the cached copy

- **WHEN** a catalog refresh fails and a previous catalog is cached
- **THEN** resolution continues using the cached catalog

### Requirement: Stable response shape

The response SHALL contain the top-level keys `isin`, `product_id`, `source_region`, `name`, `ticker`, `url`, `language`, `as_of_date`, `characteristics`, `num_holdings`, `top_10_weight_pct`, `holdings`, `countries`, `sectors`, `performance`, `composition` and `scraped_at`. `composition` SHALL be `null` unless explicitly requested.

#### Scenario: Successful response has the stable shape

- **WHEN** a product resolves successfully
- **THEN** every documented top-level key is present
- **AND** `composition` is `null` by default

#### Scenario: Language is English

- **WHEN** the request omits `language` or sends any value
- **THEN** the response `language` is `en`
- **AND** the catalogs are queried in English

### Requirement: Identity and characteristics

The system SHALL map product identity and characteristics into `isin`, `product_id`, `name`, `ticker`, `url`, `source_region` and `characteristics`. `characteristics` MUST include TER, AUM, inception date, asset class, sub-asset class, investment region, country, market type, investment style, currency, domicile and product type when the catalog supplies them. Missing values SHALL be `null`.

#### Scenario: Characteristics are mapped

- **WHEN** the catalog supplies TER `0.20`, AUM `140863687636.26` and domicile `Ireland`
- **THEN** `characteristics.ter` is `0.20`
- **AND** `characteristics.aum` is `140863687636.26`
- **AND** `characteristics.domicile` is `Ireland`

#### Scenario: Missing characteristic is null

- **WHEN** the catalog does not supply a benchmark
- **THEN** `characteristics.benchmark` is `null`

### Requirement: Holdings use published percentages

The system SHALL populate `holdings` with the ten largest positions and `composition` with the full position list when requested. Weights SHALL be expressed as percentages exactly as published by iShares, without multiplying by 100. Each position MUST include `name`, `ticker`, `isin`, `weight_pct`, `sector`, `country`, `asset_class` and `currency` when available.

#### Scenario: Top holdings are returned in percentage

- **WHEN** iShares publishes a position with weight `5.77894`
- **THEN** the corresponding `weight_pct` is `5.78`

#### Scenario: Full composition is opt-in

- **WHEN** a client requests `GET /blackrock/IE00B4L5Y983?composition=true`
- **THEN** `composition` is the full position list
- **AND** a request without `composition=true` returns `composition: null`

### Requirement: Countries and sectors are aggregated

The system SHALL aggregate `countries` and `sectors` from the full position list, sorting by total weight and returning the top five entries. Weights SHALL be percentages and missing classification values SHALL be ignored.

#### Scenario: Country weights are aggregated

- **WHEN** the full holdings list contains several United States positions
- **THEN** `countries` includes a single `United States` entry whose weight is the sum of those positions

#### Scenario: Missing sector is ignored

- **WHEN** a position has no sector
- **THEN** it does not create a `null` sector entry

### Requirement: Holdings totals

The system SHALL set `num_holdings` to the number of positions in the full holdings list and `top_10_weight_pct` to the sum of the ten largest raw weights. `as_of_date` SHALL be the holdings report date in ISO-8601 date format.

#### Scenario: Number of holdings is counted

- **WHEN** the holdings payload contains 1249 positions
- **THEN** `num_holdings` is `1249`

#### Scenario: Top ten weight is summed

- **WHEN** the ten largest raw weights sum to `24.5`
- **THEN** `top_10_weight_pct` is `24.5`

### Requirement: Performance metrics

The system SHALL include annualized NAV performance for one, three, five and ten years and year-to-date performance in `performance`. Values MUST be expressed as percentages, and null metrics SHALL be omitted.

#### Scenario: Annualized performance is mapped

- **WHEN** the catalog reports a one-year annualized NAV return of `16.80`
- **THEN** `performance.nav_annualized_pct["1y"]` is `16.80`

#### Scenario: No performance data

- **WHEN** the catalog supplies no performance metrics
- **THEN** `performance` is an empty object

### Requirement: Cache-first retrieval

The system SHALL serve a stored BlackRock snapshot when its age is within the effective TTL, use the in-memory provider cache next, and call iShares only when both caches are stale. `fresh=true` MUST bypass both caches, and `max_age` MUST override the TTL for that request.

#### Scenario: Fresh snapshot is served from cache

- **WHEN** a matching snapshot is younger than the effective TTL
- **THEN** the system responds without calling iShares
- **AND** `X-Data-Source` is `cache`

#### Scenario: Fresh request bypasses caches

- **WHEN** a client requests `?fresh=true`
- **THEN** the system calls iShares
- **AND** `X-Data-Source` is `scrape`

### Requirement: Best-effort persistence

The system SHALL persist each live BlackRock snapshot and MUST continue serving the response when persistence is unavailable or not configured. Persistence failures SHALL NOT change the response status.

#### Scenario: Persistence is unavailable

- **WHEN** the snapshot store is unreachable during a live request
- **THEN** the endpoint still responds `200` with the BlackRock data

### Requirement: Error mapping

The endpoint SHALL map an invalid identifier format to `400`, an identifier unknown to both catalogs to `404`, an iShares timeout to `504`, other upstream or malformed responses to `502`, and a saturated upstream queue to `503` with `Retry-After`. Unexpected errors SHALL return `500` without leaking internal details.

#### Scenario: Invalid identifier

- **WHEN** the identifier is neither a valid ISIN nor a plausible ticker
- **THEN** the endpoint responds `400`

#### Scenario: Upstream returns HTML instead of JSON

- **WHEN** iShares returns an HTML page or malformed payload
- **THEN** the endpoint responds `502`

### Requirement: Response metadata

Successful responses SHALL include `X-Data-Source`, `X-Cached-At` on cache hits, `Cache-Control` with the remaining TTL, and the CORS exposure header.

#### Scenario: Cache hit metadata

- **WHEN** the response is served from a cached snapshot
- **THEN** `X-Data-Source` is `cache`
- **AND** `X-Cached-At` is the snapshot timestamp
