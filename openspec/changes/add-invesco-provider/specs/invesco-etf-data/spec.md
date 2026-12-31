# invesco-etf-data Specification

## Purpose

Expose Invesco ETF and physical ETC data through a dedicated HTTP endpoint with a stable, source-specific response contract, independent from JustETF, Amundi and BlackRock/iShares.

## ADDED Requirements

### Requirement: Dedicated Invesco endpoint

The system SHALL expose `GET /invesco/{isin}` to retrieve ETF or ETC data from Invesco. The endpoint SHALL be independent from `GET /etf/{isin}`, `GET /amundi/{isin}` and `GET /blackrock/{identifier}`; failures on those endpoints MUST NOT affect it, and it MUST NOT require them.

#### Scenario: Invesco ISIN is available

- **WHEN** a client requests `GET /invesco/IE00BFZXGZ54`
- **THEN** the system responds `200` with an Invesco document

#### Scenario: Other endpoints are unaffected

- **WHEN** a client requests `GET /etf/IE00B4L5Y983` or `GET /amundi/LU1681043599`
- **THEN** the response shape and status codes are the same as before this change

### Requirement: Stable Invesco response shape

The response SHALL contain the top-level keys `isin`, `product_id`, `name`, `ticker`, `url`, `language`, `as_of_date`, `characteristics`, `num_holdings`, `top_10_weight_pct`, `holdings`, `countries`, `sectors`, `performance`, `composition` and `scraped_at`. `composition` SHALL be `null` unless explicitly requested, and `performance` SHALL be an empty object in v1.

#### Scenario: Successful response has the stable shape

- **WHEN** Invesco returns a product for the requested ISIN
- **THEN** every documented top-level key is present
- **AND** `composition` is `null` by default
- **AND** `performance` is `{}`

### Requirement: Product routing by share-class type

The system SHALL resolve the Invesco share class for the ISIN in the `es_ES` account before fetching holdings. When `product_type` is `ETC` it SHALL use the weighted fund holdings with the benchmark-composition breakdown; otherwise it SHALL use the index holdings. An empty root document SHALL be treated as an unknown ISIN.

#### Scenario: ETF uses index holdings

- **WHEN** the share class `product_type` is `ETF`
- **THEN** holdings come from the index holdings endpoint

#### Scenario: Physical ETC uses benchmark composition

- **WHEN** the share class `product_type` is `ETC`
- **THEN** holdings come from the weighted fund holdings with `breakdown=benchmarkComposition`, `productCode=ETC`, `replicationMethod=Physical` and `assetType=Commodity`

#### Scenario: Unknown ISIN

- **WHEN** the share-class root document is empty (`{}`)
- **THEN** the endpoint responds `404` without fetching holdings

### Requirement: Identity and characteristics

The system SHALL map identity into `isin`, `product_id` (the ISIN), `name` (share-class full name), `ticker` (primary alias ticker), `url` (`null` in v1) and `language`. `characteristics` MUST include TER, AUM, benchmark, replication method, distribution frequency, currency, currency hedging, domicile, inception date, asset class, management style, investment region, fund focus, product type and SFDR classification when supplied; missing values SHALL be `null`.

#### Scenario: Characteristics are mapped

- **WHEN** Invesco supplies fund management charge `0.3%` and benchmark `NASDAQ - 100 Notional NTR Index`
- **THEN** `characteristics.ter` is `0.3`
- **AND** `characteristics.benchmark` is `NASDAQ - 100 Notional NTR Index`

#### Scenario: Missing values are null

- **WHEN** Invesco does not supply AUM for a product
- **THEN** `characteristics.aum` is `null`

### Requirement: ETF holdings come from the index

For ETFs the system SHALL populate `holdings` with the ten largest index positions, sorted by weight descending. Weights SHALL be percentages exactly as published, rounded to two decimals; security names SHALL have HTML entities decoded. Each position MUST include `name`, `isin`, `cusip`, `weight_pct`, `sector`, `country` and `currency`, with `null` for values Invesco does not supply.

#### Scenario: Index weights are used as published

- **WHEN** the index reports a holding `APPLE INC USD0.00001` with weight `7.5659`
- **THEN** the corresponding `weight_pct` is `7.57`
- **AND** its `isin` and `cusip` are preserved

#### Scenario: Holdings totals

- **WHEN** the index returns the full position list
- **THEN** `num_holdings` is the number of positions in that list
- **AND** `top_10_weight_pct` is the sum of the ten largest raw weights, rounded to two decimals
- **AND** `as_of_date` is the index holdings `effectiveDate`

### Requirement: ETC holdings come from the benchmark composition

For ETCs the system SHALL map each `holdingWeights` entry (`name`, `value`) into a position with `name` and `weight_pct` equal to `value` rounded to two decimals, with `isin`, `cusip`, `sector`, `country` and `currency` set to `null`. `num_holdings`, `top_10_weight_pct` and `as_of_date` SHALL follow the same rules as ETF holdings.

#### Scenario: Physical Gold ETC

- **WHEN** the benchmark composition is `[{"name": "gold", "value": 100}]`
- **THEN** `holdings` contains one position with `weight_pct` `100`
- **AND** `num_holdings` is `1` and `top_10_weight_pct` is `100`

### Requirement: Countries and sectors are best-effort breakdowns

For ETFs the system SHALL populate `countries` and `sectors` with the top five entries of the weighted fund breakdowns (`breakdown=country` and `breakdown=sector`), with names humanized from Invesco's joined forms (e.g. `UnitedStates` → `United States`). A failed or empty breakdown SHALL yield an empty list for that field only; ETCs SHALL return empty `countries` and `sectors`.

#### Scenario: Breakdowns are returned

- **WHEN** the country breakdown returns `UnitedStates` with value `97.47`
- **THEN** `countries` contains `{"name": "United States", "weight_pct": 97.47}` among its top entries

#### Scenario: Breakdown failure does not fail the request

- **WHEN** a breakdown request fails or returns an empty document
- **THEN** the endpoint still responds `200`
- **AND** the affected field is an empty list

### Requirement: Optional full composition

The endpoint SHALL accept `composition=true`. When true, the response SHALL include the full position list in `composition` with the same position shape as `holdings`. When false or absent, `composition` SHALL be `null`.

#### Scenario: Composition requested

- **WHEN** a client requests `GET /invesco/IE00BFZXGZ54?composition=true`
- **THEN** `composition` is the full position list

#### Scenario: Composition not requested

- **WHEN** a client requests `GET /invesco/IE00BFZXGZ54`
- **THEN** `composition` is `null`

### Requirement: Fixed language

The endpoint SHALL accept a `language` parameter for consistency with the other providers, but it SHALL NOT change the upstream account or the response: documents SHALL always have `language` set to `es`, and cache and persistence keys SHALL use `es`.

#### Scenario: Language parameter is ignored

- **WHEN** a client requests `?language=en`
- **THEN** the response still has `language` equal to `es`
- **AND** the same data is served as without the parameter

### Requirement: Cache-first retrieval

The system SHALL serve a stored Invesco snapshot when its age is within the effective TTL, use the in-memory provider cache next, and call Invesco only when both caches are stale. `fresh=true` MUST bypass both caches, and `max_age` MUST override the TTL for that request.

#### Scenario: Fresh snapshot is served from cache

- **WHEN** a matching snapshot is younger than the effective TTL
- **THEN** the system responds without calling Invesco
- **AND** `X-Data-Source` is `cache`

#### Scenario: Fresh request bypasses caches

- **WHEN** a client requests `?fresh=true`
- **THEN** the system calls Invesco
- **AND** `X-Data-Source` is `scrape`

### Requirement: Best-effort persistence

The system SHALL persist each live Invesco snapshot and MUST continue serving the response when persistence is unavailable or not configured. Persistence failures SHALL NOT change the response status.

#### Scenario: Persistence is unavailable

- **WHEN** the snapshot store is unreachable during a live Invesco request
- **THEN** the endpoint still responds `200` with the Invesco data

### Requirement: Error mapping

The endpoint SHALL map an invalid ISIN format to `400`, an ISIN unknown to Invesco (including empty `{}` upstream documents) to `404`, an Invesco timeout to `504`, other upstream or malformed responses to `502`, and a saturated upstream queue to `503` with `Retry-After`. Unexpected errors SHALL return `500` without leaking internal details.

#### Scenario: Unknown ISIN

- **WHEN** Invesco returns an empty document for the ISIN
- **THEN** the endpoint responds `404`

#### Scenario: Timeout

- **WHEN** an Invesco request exceeds the configured timeout
- **THEN** the endpoint responds `504`

#### Scenario: Malformed upstream response

- **WHEN** Invesco returns a non-empty holdings document without a valid holdings list
- **THEN** the endpoint responds `502`

### Requirement: Response metadata

Successful responses SHALL include `X-Data-Source`, `X-Cached-At` on cache hits, `Cache-Control` with the remaining TTL, and the CORS exposure header.

#### Scenario: Cache hit metadata

- **WHEN** the response is served from a cached snapshot
- **THEN** `X-Data-Source` is `cache`
- **AND** `X-Cached-At` is the snapshot timestamp
