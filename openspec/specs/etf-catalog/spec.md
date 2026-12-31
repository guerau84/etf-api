# etf-catalog Specification

## Purpose

Expose a deduplicated inventory of every ISIN stored in PostgreSQL across the JustETF, Amundi and BlackRock snapshot tables, so clients can discover the cached catalog without requesting ETFs one by one.

## Requirements

### Requirement: Dedicated catalog endpoint

The system SHALL expose `GET /catalog` returning every ISIN stored in PostgreSQL across the JustETF, Amundi, BlackRock, Invesco, Xtrackers and J.P. Morgan snapshot tables. The endpoint SHALL be served only from PostgreSQL and MUST NOT call JustETF, Amundi, iShares, Invesco, Xtrackers or J.P. Morgan. Existing detail endpoints SHALL remain unchanged.

#### Scenario: Catalog is listed from the database

- **WHEN** a client requests `GET /catalog`
- **THEN** the system responds `200` with `count` and `etfs` built only from stored snapshots
- **AND** no upstream request is made

#### Scenario: Empty database

- **WHEN** no ETF snapshot is stored in any source table
- **THEN** the system responds `200` with `count` equal to `0` and an empty `etfs` list

#### Scenario: Xtrackers ISIN is listed

- **WHEN** `LU0274208692` is stored in `xtrackers_snapshots`
- **THEN** the catalog contains one item for `LU0274208692`
- **AND** its `sources` list contains `xtrackers`

#### Scenario: Invesco ISIN is listed

- **WHEN** `IE00BFZXGZ54` is stored in `invesco_snapshots`
- **THEN** the catalog contains one item for `IE00BFZXGZ54`
- **AND** its `sources` list contains `invesco`

#### Scenario: J.P. Morgan ISIN is listed

- **WHEN** `IE00BJRCLL96` is stored in `jpmorgan_snapshots`
- **THEN** the catalog contains one item for `IE00BJRCLL96`
- **AND** its `sources` list contains `jpmorgan`

### Requirement: Deduplication by ISIN

The catalog SHALL contain exactly one item per ISIN, even when the ISIN is stored by several sources or in several languages. Distinct ISINs SHALL remain distinct items even when they share a ticker.

#### Scenario: ISIN stored by multiple sources

- **WHEN** `IE00B4L5Y983` is stored in both `etfs` and `amundi_snapshots`
- **THEN** the catalog contains one item for `IE00B4L5Y983`
- **AND** its `sources` list contains both `justetf` and `amundi`

#### Scenario: Same ticker, different ISINs

- **WHEN** two stored ISINs share the same ticker
- **THEN** the catalog contains one item per ISIN

### Requirement: Stable catalog item shape

Each item SHALL contain `isin`, `ticker`, `name` and `sources`. When stored records for an ISIN disagree on `ticker` or `name`, the value from the most recently scraped record SHALL win. A missing `ticker` or `name` SHALL be `null`.

#### Scenario: Most recent record wins

- **WHEN** two sources store different names for the same ISIN
- **THEN** the catalog item shows the name from the most recently scraped record

#### Scenario: Missing ticker is null

- **WHEN** no stored record for an ISIN provides a ticker
- **THEN** the item's `ticker` field is `null`

### Requirement: Ordering and count

Items SHALL be ordered by ISIN ascending. The top-level `count` SHALL equal the number of items in the returned `etfs` list, after filtering.

#### Scenario: Items are ordered by ISIN

- **WHEN** a client requests `GET /catalog`
- **THEN** items appear in ascending ISIN order
- **AND** `count` equals the length of `etfs`

### Requirement: Text search filter

The endpoint SHALL accept an optional `q` query parameter. When `q` is present, only items whose ISIN, ticker or name contains `q` as a case-insensitive substring SHALL be returned. Filtering SHALL NOT remove sources from a returned item.

#### Scenario: Filter matches ticker case-insensitively

- **WHEN** a client requests `GET /catalog?q=iwda`
- **THEN** only items whose ISIN, ticker or name contains `iwda` are returned

#### Scenario: Filter matches nothing

- **WHEN** a client requests `GET /catalog?q=ZZZNOPE`
- **THEN** the system responds `200` with `count` equal to `0` and an empty `etfs` list

#### Scenario: Filter preserves sources

- **WHEN** `q` matches an ISIN stored by two sources
- **THEN** the returned item still lists both sources in `sources`

### Requirement: Database error mapping

The endpoint SHALL map a missing database configuration or an unreachable database to `503`, mirroring `GET /etf/{isin}/history`. An empty or filtered-out result SHALL NOT be mapped to `404`.

#### Scenario: Database not configured

- **WHEN** the database is not configured and a client requests `GET /catalog`
- **THEN** the system responds `503`

#### Scenario: Database unavailable

- **WHEN** the database is configured but unreachable and a client requests `GET /catalog`
- **THEN** the system responds `503`
