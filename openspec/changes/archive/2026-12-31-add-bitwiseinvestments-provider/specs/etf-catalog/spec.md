# etf-catalog Specification

## MODIFIED Requirements

### Requirement: Dedicated catalog endpoint

The system SHALL expose `GET /catalog` returning every ISIN stored in PostgreSQL across the JustETF, Amundi, BlackRock and BitwiseInvestments snapshot tables. The endpoint SHALL be served only from PostgreSQL and MUST NOT call JustETF, Amundi, iShares or `etc_info.json`. Existing detail endpoints SHALL remain unchanged.

#### Scenario: Catalog is listed from the database

- **WHEN** a client requests `GET /catalog`
- **THEN** the system responds `200` with `count` and `etfs` built only from stored snapshots
- **AND** no upstream request is made

#### Scenario: Empty database

- **WHEN** no ETF snapshot is stored in any source table
- **THEN** the system responds `200` with `count` equal to `0` and an empty `etfs` list

#### Scenario: BitwiseInvestments ISIN is listed

- **WHEN** `DE000A27Z304` is stored in `bitwiseinvestments_snapshots`
- **THEN** the catalog contains one item for `DE000A27Z304`
- **AND** its `sources` list contains `bitwiseinvestments`
