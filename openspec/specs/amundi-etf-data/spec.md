# amundi-etf-data Specification

## Purpose

Expose Amundi ETF information through a dedicated HTTP endpoint with a stable, source-specific response contract, independent from the existing JustETF endpoint.

## Requirements

### Requirement: Dedicated Amundi endpoint

The system SHALL expose `GET /amundi/{isin}` to retrieve ETF data from Amundi. The endpoint SHALL be independent from `GET /etf/{isin}`: the Amundi endpoint MUST NOT require JustETF, and the existing JustETF endpoint MUST remain unchanged.

#### Scenario: Amundi ISIN is available

- **WHEN** a client requests `GET /amundi/LU1681043599`
- **THEN** the system responds `200` with an Amundi ETF document

#### Scenario: JustETF endpoint is unaffected

- **WHEN** a client requests `GET /etf/IE00B4L5Y983`
- **THEN** the response shape and status codes are the same as before this change

### Requirement: Stable Amundi response shape

The response SHALL contain the top-level keys `isin`, `product_id`, `name`, `ticker`, `url`, `language`, `investment_objective`, `characteristics`, `num_holdings`, `top_10_weight_pct`, `holdings`, `countries`, `sectors`, `fund_holdings`, `fund_countries`, `fund_sectors`, `performance`, `composition` and `scraped_at`. `composition` SHALL be `null` unless explicitly requested.

#### Scenario: Successful response has the stable shape

- **WHEN** Amundi returns a product for the requested ISIN
- **THEN** every documented top-level key is present
- **AND** `composition` is `null` by default

### Requirement: Product identity and characteristics

The system SHALL map Amundi identity and characteristics into `isin`, `product_id`, `name`, `ticker`, `url` and `characteristics`. `characteristics` MUST include TER, AUM, benchmark, replication method, distribution policy, SFDR classification, SRRI, launch date, domicile, issuer, asset class, currency, currency hedging and legal form when Amundi supplies them. Missing values SHALL be `null`.

#### Scenario: Characteristics are mapped

- **WHEN** Amundi supplies TER `0.38` and benchmark `MSCI Daily Net TR World Euro`
- **THEN** `characteristics.ter` is `0.38`
- **AND** `characteristics.benchmark` is `MSCI Daily Net TR World Euro`

#### Scenario: Missing identity value is null

- **WHEN** Amundi does not supply a ticker
- **THEN** the `ticker` field is `null`

### Requirement: Index composition is the primary composition

The system SHALL populate `holdings`, `countries` and `sectors` from Amundi `INDEX_TOP10`, `INDEX_COUNTRIES` and `INDEX_SECTORS`. Weights MUST be converted from fractions to percentages. `top_10_weight_pct` MUST be the sum of the index top-10 weights, and `num_holdings` MUST come from Amundi's total instrument count when available.

#### Scenario: Index holdings are returned as percentages

- **WHEN** Amundi reports an index holding with adjusted weight `0.05871972823837`
- **THEN** the corresponding `weight_pct` is approximately `5.87`

#### Scenario: Number of holdings is mapped

- **WHEN** Amundi reports `totalNumberOfInstruments` equal to `168`
- **THEN** `num_holdings` is `168`

### Requirement: Fund composition is exposed separately

The system SHALL populate `fund_holdings`, `fund_countries` and `fund_sectors` from Amundi `FUND_TOP10`, `FUND_COUNTRIES` and `FUND_SECTORS`, using the same percentage normalization as the index composition. These fields SHALL NOT overwrite the index composition.

#### Scenario: Synthetic ETF exposes both compositions

- **WHEN** the requested ETF is swap-based and Amundi returns different `INDEX_*` and `FUND_*` breakdowns
- **THEN** `holdings` reflects the index and `fund_holdings` reflects the fund
- **AND** both are present in the response

#### Scenario: Missing fund breakdown

- **WHEN** Amundi returns no `FUND_SECTORS` breakdown
- **THEN** `fund_sectors` is an empty list

### Requirement: Performance metrics

The system SHALL include annualized performance for the fund and its benchmark in `performance.share_annualized_pct` and `performance.benchmark_annualized_pct` for the periods Amundi supplies, including 1, 3, 5 and 10 years. Values MUST be expressed as percentages, and null metrics SHALL be omitted.

#### Scenario: Annualized performance is converted

- **WHEN** Amundi reports share annualized performance `0.16804447545305168` for one year
- **THEN** `performance.share_annualized_pct` contains a one-year value of approximately `16.80`

#### Scenario: No performance data

- **WHEN** Amundi returns no non-null performance metrics
- **THEN** `performance` is an empty object

### Requirement: Optional full composition

The endpoint SHALL accept `composition=true`. When true, the response SHALL include the full Amundi composition list with date, type, ISIN, name, weight, currency, sector, country and country of risk when supplied, with weights normalized to percentages. When false or absent, `composition` SHALL be `null`.

#### Scenario: Composition requested

- **WHEN** a client requests `GET /amundi/LU1681043599?composition=true`
- **THEN** `composition` is a list of positions with normalized percentage weights

#### Scenario: Composition not requested

- **WHEN** a client requests `GET /amundi/LU1681043599`
- **THEN** `composition` is `null`

### Requirement: Language selection

The endpoint SHALL accept `language`. The value MUST be used only to select the `investment_objective` text from the languages Amundi returns, defaulting to `en` and falling back to the first available language. Other fields SHALL be language-independent.

#### Scenario: English objective is selected

- **WHEN** a client requests `?language=en`
- **THEN** `investment_objective` is the text whose language is `EN`

#### Scenario: Unknown language falls back

- **WHEN** a client requests a language that Amundi does not return
- **THEN** `investment_objective` is the first available text

### Requirement: Cache-first retrieval

The system SHALL serve a stored Amundi snapshot when its age is within the effective TTL, use the in-memory cache next, and call Amundi only when both caches are stale. `fresh=true` MUST bypass both caches, and `max_age` MUST override the TTL for that request.

#### Scenario: Fresh snapshot is served from cache

- **WHEN** a matching snapshot is younger than the effective TTL
- **THEN** the system responds without calling Amundi
- **AND** `X-Data-Source` is `cache`

#### Scenario: Fresh request bypasses caches

- **WHEN** a client requests `?fresh=true`
- **THEN** the system calls Amundi
- **AND** `X-Data-Source` is `scrape`

### Requirement: Best-effort persistence

The system SHALL persist each live Amundi snapshot and MUST continue serving the response when persistence is unavailable or not configured. Persistence failures SHALL NOT change the response status.

#### Scenario: Persistence is unavailable

- **WHEN** the snapshot store is unreachable during a live Amundi request
- **THEN** the endpoint still responds `200` with the Amundi data

### Requirement: Error mapping

The endpoint SHALL map an invalid ISIN format to `400`, an ISIN unknown to Amundi to `404`, an Amundi timeout to `504`, other upstream or malformed responses to `502`, and a saturated upstream queue to `503` with `Retry-After`. Unexpected errors SHALL return `500` without leaking internal details.

#### Scenario: Unknown ISIN

- **WHEN** Amundi returns an empty product list
- **THEN** the endpoint responds `404`

#### Scenario: Timeout

- **WHEN** the Amundi request exceeds the configured timeout
- **THEN** the endpoint responds `504`

### Requirement: Response metadata

Successful responses SHALL include `X-Data-Source`, `X-Cached-At` on cache hits, `Cache-Control` with the remaining TTL, and the CORS exposure header.

#### Scenario: Cache hit metadata

- **WHEN** the response is served from a cached snapshot
- **THEN** `X-Data-Source` is `cache`
- **AND** `X-Cached-At` is the snapshot timestamp
