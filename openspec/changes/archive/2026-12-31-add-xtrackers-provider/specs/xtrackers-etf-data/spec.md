# xtrackers-etf-data Specification

## Purpose

Expose Xtrackers (DWS) constituent data through a dedicated HTTP endpoint with a stable, source-specific response contract, independent from JustETF, Amundi and BlackRock/iShares.

## ADDED Requirements

### Requirement: Dedicated Xtrackers endpoint

The system SHALL expose `GET /xtrackers/{isin}` to retrieve constituent data from Xtrackers. The endpoint SHALL be independent from `GET /etf/{isin}`, `GET /amundi/{isin}` and `GET /blackrock/{identifier}`; failures on those endpoints MUST NOT affect it, and it MUST NOT require them.

#### Scenario: Xtrackers ISIN is available

- **WHEN** a client requests `GET /xtrackers/LU0274208692`
- **THEN** the system responds `200` with an Xtrackers document

#### Scenario: Other endpoints are unaffected

- **WHEN** a client requests `GET /etf/IE00B4L5Y983` or `GET /amundi/LU1681043599`
- **THEN** the response shape and status codes are the same as before this change

### Requirement: Stable Xtrackers response shape

The response SHALL contain the top-level keys `isin`, `product_id`, `name`, `ticker`, `url`, `language`, `as_of_date`, `characteristics`, `num_holdings`, `top_10_weight_pct`, `holdings`, `countries`, `sectors`, `performance`, `composition` and `scraped_at`. `composition` SHALL be `null` unless explicitly requested, and `performance` and `characteristics` SHALL be empty objects in v1.

#### Scenario: Successful response has the stable shape

- **WHEN** Xtrackers returns a constituent file for the requested ISIN
- **THEN** every documented top-level key is present
- **AND** `composition` is `null` by default
- **AND** `performance` and `characteristics` are `{}`

### Requirement: Identity comes from the requested ISIN only

The constituent file carries no fund identity, so the system SHALL set `product_id` to the requested ISIN and `name`, `ticker` and `url` to `null` in v1.

#### Scenario: Identity fields

- **WHEN** a client requests `GET /xtrackers/LU0274208692`
- **THEN** `product_id` is `LU0274208692`
- **AND** `name`, `ticker` and `url` are `null`

### Requirement: Constituent file parsing

The system SHALL download the Xtrackers constituent `.xlsx` for the ISIN, read its first sheet and locate the header row containing `Name`, `ISIN` and `Weighting`. Rows above the header (such as the legal disclaimer) and the leading rank column SHALL be ignored. `as_of_date` SHALL be the sheet name when it is an ISO-8601 date, otherwise `null`.

#### Scenario: Disclaimer above the header is ignored

- **WHEN** the workbook starts with a disclaimer row and a blank row before the header row
- **THEN** the data rows below the header are parsed as constituents
- **AND** no disclaimer or rank value appears in the response

#### Scenario: As-of date from the sheet name

- **WHEN** the first sheet is named `2026-12-31`
- **THEN** `as_of_date` is `2026-12-31`

### Requirement: Holdings normalization

Constituent `Weighting` values SHALL be treated as fractions and converted to percentages (`× 100`, rounded to two decimals). Positions SHALL be sorted by weight descending, `holdings` SHALL contain the ten largest, `num_holdings` SHALL be the constituent count and `top_10_weight_pct` SHALL be the sum of the ten largest raw weights rounded to two decimals. Placeholder values such as `-` SHALL become `null`.

#### Scenario: Fraction weights become percents

- **WHEN** the largest constituent has weighting `0.0843988395`
- **THEN** its `weight_pct` is `8.44`
- **AND** it sorts first in `holdings`

#### Scenario: Holdings totals

- **WHEN** the constituent file returns 415 data rows
- **THEN** `num_holdings` is `415`
- **AND** `top_10_weight_pct` is the rounded sum of the ten largest fractional weights

#### Scenario: Placeholder values

- **WHEN** a constituent row has `-` as its rating or exchange
- **THEN** the corresponding composition field is `null`

### Requirement: Position shape

Each position in `holdings` and `composition` MUST include `name`, `isin`, `weight_pct`, `sector`, `country` and `currency`, with `null` for missing values; `sector` comes from `Industry Classification` as published for the requested locale. Composition positions SHALL additionally include `exchange`, `rating`, `primary_listing` and `security_type`.

#### Scenario: Position fields are mapped

- **WHEN** a constituent row is `AMAZON.COM INC / US0231351067 / Estados Unidos / USD / NASDAQ... / Renta Variable / Baa1 / NASDAQ Composite Index / Consumo Discrecional / 0.0843988395`
- **THEN** the position has `name` `AMAZON.COM INC`, `isin` `US0231351067`, `country` `Estados Unidos`, `currency` `USD`, `sector` `Consumo Discrecional` and `weight_pct` `8.44`
- **AND** in `composition` it also has `exchange`, `rating`, `primary_listing` and `security_type`

### Requirement: Countries and sectors aggregation

The system SHALL populate `countries` from the constituent `Country` column and `sectors` from the `Industry Classification` column, aggregating raw fractional weights per name, converting to percentages rounded to two decimals and keeping the top five entries sorted descending.

#### Scenario: Aggregated breakdowns

- **WHEN** constituents are grouped by country and industry classification
- **THEN** `countries` and `sectors` each contain at most five `{name, weight_pct}` entries
- **AND** the largest aggregated weight sorts first

### Requirement: Optional full composition

The endpoint SHALL accept `composition=true`. When true, the response SHALL include the full constituent list in `composition` in the same order as holdings. When false or absent, `composition` SHALL be `null`.

#### Scenario: Composition requested

- **WHEN** a client requests `GET /xtrackers/LU0274208692?composition=true`
- **THEN** `composition` is the full constituent list

#### Scenario: Composition not requested

- **WHEN** a client requests `GET /xtrackers/LU0274208692`
- **THEN** `composition` is `null`

### Requirement: Locale-mapped language

The endpoint SHALL map `language` by primary subtag to an export locale: `en` → `GBR/ENG`, `es` → `ESP/SPA`, `it` → `ITA/ITA`, `de` → `DEU/DEU`. Without an explicit language, the first supported `Accept-Language` tag SHALL be used, falling back to `en`; an explicitly requested unsupported language SHALL return `400`. Cache and persistence keys SHALL use the canonical mapped language.

#### Scenario: Spanish labels

- **WHEN** a client requests `GET /xtrackers/LU0274208692?language=es`
- **THEN** `language` is `es` and country/sector labels are the Spanish ones (e.g. `Estados Unidos`)

#### Scenario: Regional tags normalize to the primary subtag

- **WHEN** a client requests `?language=en-US`
- **THEN** the response language is `en` and the same cached snapshot is served as for `?language=en`

#### Scenario: Unsupported explicit language

- **WHEN** a client requests `?language=fr`
- **THEN** the system responds `400` without calling Xtrackers

#### Scenario: Unsupported Accept-Language falls back

- **WHEN** a client sends `Accept-Language: fr-FR,es;q=0.8` without `?language=`
- **THEN** the response language is `es`

### Requirement: Cache-first retrieval

The system SHALL serve a stored Xtrackers snapshot when its age is within the effective TTL, use the in-memory provider cache next, and call Xtrackers only when both caches are stale. `fresh=true` MUST bypass both caches, and `max_age` MUST override the TTL for that request.

#### Scenario: Fresh snapshot is served from cache

- **WHEN** a matching snapshot is younger than the effective TTL
- **THEN** the system responds without calling Xtrackers
- **AND** `X-Data-Source` is `cache`

#### Scenario: Fresh request bypasses caches

- **WHEN** a client requests `?fresh=true`
- **THEN** the system calls Xtrackers
- **AND** `X-Data-Source` is `scrape`

### Requirement: Best-effort persistence

The system SHALL persist each live Xtrackers snapshot and MUST continue serving the response when persistence is unavailable or not configured. Persistence failures SHALL NOT change the response status.

#### Scenario: Persistence is unavailable

- **WHEN** the snapshot store is unreachable during a live Xtrackers request
- **THEN** the endpoint still responds `200` with the Xtrackers data

### Requirement: Error mapping

The endpoint SHALL map an invalid ISIN format or unsupported explicit language to `400`, an ISIN unknown to Xtrackers to `404`, an Xtrackers timeout to `504`, a malformed constituent file to `502`, and a saturated upstream queue to `503` with `Retry-After`. Unexpected errors SHALL return `500` without leaking internal details. A non-`.xlsx` upstream response (the HTML error page Xtrackers returns for unknown ISINs) SHALL count as unknown, i.e. `404`.

#### Scenario: Unknown ISIN

- **WHEN** Xtrackers answers the ISIN with an HTML error page instead of a workbook
- **THEN** the endpoint responds `404`

#### Scenario: Timeout

- **WHEN** an Xtrackers request exceeds the configured timeout
- **THEN** the endpoint responds `504`

#### Scenario: Malformed constituent file

- **WHEN** the downloaded workbook has no recognizable header row or required columns
- **THEN** the endpoint responds `502`

### Requirement: Response metadata

Successful responses SHALL include `X-Data-Source`, `X-Cached-At` on cache hits, `Cache-Control` with the remaining TTL, and the CORS exposure header.

#### Scenario: Cache hit metadata

- **WHEN** the response is served from a cached snapshot
- **THEN** `X-Data-Source` is `cache`
- **AND** `X-Cached-At` is the snapshot timestamp
