# bitwiseinvestments-etc-data Specification

## Purpose

Expose Bitwise single-coin ETC data through a dedicated HTTP endpoint with a stable, source-specific response contract, independent from JustETF, Amundi and BlackRock/iShares.

## ADDED Requirements

### Requirement: Dedicated BitwiseInvestments endpoint

The system SHALL expose `GET /bitwiseinvestments/{isin}` to retrieve Bitwise ETC data. The endpoint SHALL be independent from `GET /etf/{isin}`, `GET /amundi/{isin}` and `GET /blackrock/{identifier}`; failures on those endpoints MUST NOT affect it, and it MUST NOT require them.

#### Scenario: Bitwise ISIN is available

- **WHEN** a client requests `GET /bitwiseinvestments/DE000A27Z304?crypto=BTC`
- **THEN** the system responds `200` with a BitwiseInvestments document

#### Scenario: Other endpoints are unaffected

- **WHEN** a client requests `GET /etf/IE00B4L5Y983` or `GET /amundi/LU1681043599`
- **THEN** the response shape and status codes are the same as before this change

### Requirement: Stable BitwiseInvestments response shape

The response SHALL contain the top-level keys `isin`, `product_id`, `name`, `ticker`, `url`, `language`, `as_of_date`, `characteristics`, `num_holdings`, `top_10_weight_pct`, `holdings`, `countries`, `sectors`, `performance`, `composition` and `scraped_at`. `composition` SHALL be `null` unless explicitly requested.

#### Scenario: Successful response has the stable shape

- **WHEN** `etc_info.json` contains the requested coin
- **THEN** every documented top-level key is present
- **AND** `composition` is `null` by default

### Requirement: Caller-supplied crypto selection

The endpoint SHALL require a `crypto` query parameter naming the single underlying cryptocurrency, accepting its canonical name or symbol case-insensitively and normalizing it to the canonical `etc_info.json` key. A missing, empty or unknown value SHALL be rejected with `400`. The system SHALL NOT cross-check `crypto` against the ISIN and SHALL validate only the ISIN format.

#### Scenario: Symbol and name select the same coin

- **WHEN** a client requests `?crypto=BTC` and `?crypto=bitcoin`
- **THEN** both responses describe the Bitcoin coin

#### Scenario: Accepted names and symbols

- **WHEN** a client requests any of Bitcoin/BTC, Ethereum/ETH, Litecoin/LTC, Polkadot/DOT, Cardano/ADA, Solana/SOL, Stellar/XLM, Tezos/XTZ, Uniswap/UNI, Polygon/MATIC or POL, Cosmos/ATOM, Avalanche/AVAX or XRP/XRP (in any case)
- **THEN** the value is normalized to the canonical coin name

#### Scenario: Unknown crypto

- **WHEN** a client requests `?crypto=DOGE` or omits `crypto`
- **THEN** the endpoint responds `400`

#### Scenario: No ISIN-crypto cross-check

- **WHEN** a client pairs any well-formed ISIN with `?crypto=SOL`
- **THEN** the response describes Solana as the single holding, regardless of the ISIN

### Requirement: Single-element composition

The system SHALL populate `holdings` with exactly one position, `{"name": <canonical coin name>, "weight_pct": 100.0}`, and SHALL set `num_holdings` to `1` and `top_10_weight_pct` to `100.0`. `countries` and `sectors` SHALL be empty lists.

#### Scenario: One coin at 100%

- **WHEN** a client requests `?crypto=ETH`
- **THEN** `holdings` contains one position named `Ethereum` with `weight_pct` `100.0`
- **AND** `num_holdings` is `1`, `top_10_weight_pct` is `100.0`, and `countries` and `sectors` are `[]`

### Requirement: Identity and characteristics

The system SHALL echo the requested ISIN into `isin` and `product_id`, and SHALL set `name`, `ticker` and `url` to `null` and `language` to `"en"`. `characteristics` SHALL contain `underlying` (the canonical coin name) and `product_type` (`"ETC"`), with `ter`, `aum`, `inception_date`, `domicile`, `currency`, `benchmark` and `replication_method` set to `null`.

#### Scenario: Identity is minimal

- **WHEN** a client requests `GET /bitwiseinvestments/DE000A27Z304?crypto=BTC`
- **THEN** `characteristics.underlying` is `Bitcoin` and `characteristics.product_type` is `ETC`
- **AND** `name`, `ticker` and `url` are `null`

### Requirement: Performance from etc_info.json

The system SHALL fetch `https://bitwiseinvestments.eu/etc_info.json` with a current-date `date` cache-buster as the Bitwise website generates it. `performance` SHALL map the coin's `td-performance-1m/3m/1y/2y` values to `1m`, `3m`, `1y` and `2y` percentages, omitting missing or unparseable values. `as_of_date` SHALL be the date part of upstream `dateiso`, or `null` when unparseable. The `td-low-*`/`td-high-*` ranges SHALL NOT be exposed.

#### Scenario: Performance is normalized

- **WHEN** the upstream coin entry is `{"td-performance-1m": " 30,68%", "td-performance-1y": " -46.15%"}`
- **THEN** `performance` contains `"1m": 30.68` and `"1y": -46.15`

#### Scenario: File age is visible

- **WHEN** the upstream document carries `"dateiso": "2023-02-09T13:30:02.468Z"`
- **THEN** `as_of_date` is `2023-02-09`

### Requirement: Optional full composition

The endpoint SHALL accept `composition=true`. When true, the response SHALL include the single position in `composition` with the same shape as `holdings`. When false or absent, `composition` SHALL be `null`.

#### Scenario: Composition requested

- **WHEN** a client requests `GET /bitwiseinvestments/DE000A27Z304?crypto=BTC&composition=true`
- **THEN** `composition` contains the Bitcoin position at 100%

#### Scenario: Composition not requested

- **WHEN** a client requests `GET /bitwiseinvestments/DE000A27Z304?crypto=BTC`
- **THEN** `composition` is `null`

### Requirement: Fixed language

The endpoint SHALL accept a `language` parameter for consistency with the other providers, but it SHALL NOT change the response: documents SHALL always have `language` set to `"en"`, and cache and persistence keys SHALL use `"en"`.

#### Scenario: Language parameter is ignored

- **WHEN** a client requests `?language=it`
- **THEN** the response still has `language` equal to `"en"`
- **AND** the same data is served as without the parameter

### Requirement: Cache-first retrieval

The system SHALL serve a stored BitwiseInvestments snapshot matching `(isin, crypto, language)` when its age is within the effective TTL, use the in-memory provider cache next, and call `etc_info.json` only when both caches are stale. `fresh=true` MUST bypass both caches, and `max_age` MUST override the TTL for that request.

#### Scenario: Fresh snapshot is served from cache

- **WHEN** a matching snapshot is younger than the effective TTL
- **THEN** the system responds without calling `etc_info.json`
- **AND** `X-Data-Source` is `cache`

#### Scenario: Fresh request bypasses caches

- **WHEN** a client requests `?fresh=true`
- **THEN** the system calls `etc_info.json`
- **AND** `X-Data-Source` is `scrape`

#### Scenario: Different crypto, different document

- **WHEN** the same ISIN is requested with `?crypto=BTC` and then with `?crypto=ETH`
- **THEN** each response describes its own coin and neither is served the other's cache entry

### Requirement: Best-effort persistence

The system SHALL persist each live BitwiseInvestments snapshot keyed by `(isin, crypto, language)` and MUST continue serving the response when persistence is unavailable or not configured. Persistence failures SHALL NOT change the response status.

#### Scenario: Persistence is unavailable

- **WHEN** the snapshot store is unreachable during a live request
- **THEN** the endpoint still responds `200` with the BitwiseInvestments data

### Requirement: Error mapping

The endpoint SHALL map an invalid ISIN format to `400`, a missing, empty or unknown `crypto` to `400`, a canonical coin absent from the upstream document to `404`, an upstream timeout to `504`, other upstream or malformed responses to `502`, and a saturated upstream queue to `503` with `Retry-After`. Unexpected errors SHALL return `500` without leaking internal details.

#### Scenario: Unknown crypto value

- **WHEN** a client requests `?crypto=UNKNOWN`
- **THEN** the endpoint responds `400` without calling upstream

#### Scenario: Coin absent upstream

- **WHEN** the upstream document is well-formed but has no entry for the requested canonical coin
- **THEN** the endpoint responds `404`

#### Scenario: Timeout

- **WHEN** the `etc_info.json` request exceeds the configured timeout
- **THEN** the endpoint responds `504`

#### Scenario: Malformed upstream response

- **WHEN** the upstream document is not a JSON object or the coin entry is not an object
- **THEN** the endpoint responds `502`

### Requirement: Response metadata

Successful responses SHALL include `X-Data-Source`, `X-Cached-At` on cache hits, `Cache-Control` with the remaining TTL, and the CORS exposure header.

#### Scenario: Cache hit metadata

- **WHEN** the response is served from a cached snapshot
- **THEN** `X-Data-Source` is `cache`
- **AND** `X-Cached-At` is the snapshot timestamp
