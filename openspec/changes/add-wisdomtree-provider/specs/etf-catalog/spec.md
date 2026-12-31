# etf-catalog Specification

## MODIFIED Requirements

### Requirement: Dedicated catalog endpoint

The system SHALL expose `GET /catalog` returning every ISIN stored in PostgreSQL across the JustETF, Amundi, BlackRock, Invesco and WisdomTree snapshot tables. The endpoint SHALL be served only from PostgreSQL and MUST NOT call JustETF, Amundi, iShares, Invesco or WisdomTree. Existing detail endpoints SHALL remain unchanged.

#### Scenario: Catalog is listed from the database

- **WHEN** a client requests `GET /catalog`
- **THEN** the system responds `200` with `count` and `etfs` built only from stored snapshots
- **AND** no upstream request is made

#### Scenario: Empty database

- **WHEN** no ETF snapshot is stored in any source table
- **THEN** the system responds `200` with `count` equal to `0` and an empty `etfs` list

#### Scenario: Invesco ISIN is listed

- **WHEN** `IE00BFZXGZ54` is stored in `invesco_snapshots`
- **THEN** the catalog contains one item for `IE00BFZXGZ54`
- **AND** its `sources` list contains `invesco`

#### Scenario: WisdomTree ISIN is listed

- **WHEN** `IE00BZ56RN96` is stored in `wisdomtree_snapshots`
- **THEN** the catalog contains one item for `IE00BZ56RN96`
- **AND** its `sources` list contains `wisdomtree`
