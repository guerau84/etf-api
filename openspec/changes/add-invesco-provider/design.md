# Design

## Context

The API has three providers following one pattern (see `amundi-etf-data` and
`blackrock-etf-data` specs): a stdlib-only client module (`amundi_client.py`,
`blackrock_client.py`) that normalizes an undocumented issuer JSON API into a
stable shape with typed errors reusing `JustETFScraper_modern.ETFError`
subclasses, an in-memory TTL cache per client, a cache-first `api_service`
(PostgreSQL snapshot → in-memory → live, per-key lock, shared semaphore), and
a thin FastAPI route. Persistence is one JSONB snapshot table per provider
(`amundi_snapshots`, `blackrock_snapshots` in `db/schema.sql`, applied
manually; the API never creates tables).

Verified upstream behavior of `dng-api.invesco.com` (live probes, Dec 2026):

- ETF index holdings (`holdings/index?loadType=initial`): `{effectiveDate,
  holdings:[{name, isin, cusip?, weight}]}` with weights already in percent
  (EQQQ `IE00BFZXGZ54` Apple 7.5659; S&P 500 `IE00B3YCGJ38`). No sector,
  country, currency or ticker per holding; names may contain HTML entities
  (`JOHNSON &amp; JOHNSON`).
- ETC weighted fund holdings (`weightedHoldings/fund?breakdown=
  benchmarkComposition&productCode=ETC&replicationMethod=Physical&
  assetType=Commodity`): `{isin, effectiveDate, holdingWeights:[{name,
  value}]}` (Physical Gold `IE00B579F325`, Physical Silver `IE00B43VDT70`,
  both 100 in one line).
- Share-class root (`shareclasses/{isin}?idType=isin`): full name, currency,
  `aliases.ticker`, `account.productType` (`ETF`/`ETC`), domicile,
  inception, `shareclassCharges.fundManagementCharge` (`"0.3%"`),
  `benchmarkRelationships[0].benchmarkFullName`, replication method, SFDR.
- Sector/country breakdowns only work as `weightedHoldings/fund` with the
  full query template used by invesco.com/es (`breakdown=sector|country`,
  `audienceType=Individual Investor`, `productType=ETF`, `productCode=ETF`,
  `replicationMethod=...`, `assetType=...`); omitting parameters returns
  `{}` and `weightedHoldings/index` returns HTTP 500. Names are joined
  camelCase (`informationTechnology`, `UnitedStates`, `SouthKorea`,
  `Cashand/orDerivatives`) and values can be negative.
- Unknown or non-Invesco ISINs return `200 {}` on every endpoint, including
  the root — there is no upstream 404.

## Goals / Non-Goals

**Goals:**

- Add Invesco as a fourth provider at `GET /invesco/{isin}` reusing the
  established client/service/store pattern end to end, including `/catalog`
  and `/health` integration.
- Route ETFs to index holdings and ETCs to benchmark-composition weighted
  holdings, decided from the share-class root document.

**Non-Goals:**

- No `holdings/fund` exposure (synthetic-ETF fund baskets stay out, unlike
  Amundi's `fund_*` fields), no `performance/standard` call (`performance`
  is `{}`), no ticker-based resolution, no accounts other than `es_ES`.

## Decisions

**Resolve the share-class root first and route on `productType`.**
The root call is the existence check (`{}` → 404) and supplies identity and
characteristics in the same round trip. Alternatives considered:
index-first with ETC fallback (ETCs also answer on `holdings/index`, so the
specified ETC endpoint would never be used) and ETC-first with index
fallback (every ETF costs two calls and identity stays `null`). Cost: one
extra call per cache miss — same order as Amundi's product+link calls.

**Fixed `es_ES` account; `language` accepted but forced to `es`.**
Mirrors BlackRock forcing `en` when only one catalog set is used. Mapping
`language` to accounts (`en_GB`, `it_IT`, …) is deferred: the route contract
and cache/DB keys stay canonical (`"es"`).

**Empty upstream document vs malformed document.**
Root `{}` or holdings `{}`/missing holdings → `ETFNotFoundError` (404),
because Invesco uses `200 {}` for "unknown". A non-empty payload whose
holdings structure is invalid → `UpstreamError` (502). Breakdown calls are
the exception: any failure (HTTP error, timeout, `{}`) yields `[]` for that
field only, following Amundi's best-effort product-URL precedent.

**Breakdown parameters derived from the root document.**
Sector/country calls use the invesco.com/es template with
`productType=ETF&productCode=ETF`, `replicationMethod` from the root
(`Physical`/`Synthetic`, default `Physical`) and `assetType` mapped from
`investmentStrategy.assetType` (`Equity` → `Equity`, commodity types →
`Commodity`, unknown → omit best-effort). ETCs skip breakdowns entirely.
The `assetType` enum for fixed-income ETFs has not been probed; because
breakdowns are best-effort this cannot break the endpoint (see Open
Questions).

**Normalization follows BlackRock, not Amundi, for weights.**
Weights are already percentages, so they are rounded to two decimals as
published (no ×100). Positions are sorted by weight descending regardless
of upstream order; `top_10_weight_pct` sums the ten largest raw weights
before rounding. Names are HTML-unescaped. Breakdown names are humanized
by splitting before uppercase letters (`informationTechnology` →
`Information Technology`, `UnitedStates` → `United States`); negative
values are kept as published. TER is parsed from the
`fundManagementCharge` percent string (`"0.3%"` → `0.3`); unparseable →
`null`. `ticker` is `aliases.ticker` (other listings are ignored);
`url` is `null` (no endpoint returns the product page and slug
construction is unreliable); `product_id` is the ISIN.

**Client/service/store mirror the existing providers.**
`invesco_client.py` copies the Amundi/BlackRock structure: `_get_json`
(gzip-aware, certifi/`INVESCO_CA_BUNDLE`, per-call `INVESCO_API_TIMEOUT`
default 30), ISIN validation with the strict 12-character regex, in-memory
cache keyed `(isin, "es")` always storing the full composition, and
`get_product_with_meta`/`select_composition` with the same signatures.
`api_service.get_invesco` copies `get_amundi` (lock source `"invesco"`,
shared semaphore, best-effort store). `postgres_store` gains
`store_invesco_snapshot`/`get_invesco_snapshot` copies and one
`UNION ALL` branch in `_CATALOG_SQL`; `db/schema.sql` gains the
`invesco_snapshots` table and index. The route in `api.py` uses the shared
`_data_response` helper.

## Risks / Trade-offs

- [Undocumented upstream API changes shape or the `{}` convention] →
  Fixtures trimmed from live payloads pin the current shapes; `{}` → 404 and
  malformed → 502 keep failures legible.
- [Up to four sequential upstream calls per cache miss (root, holdings, two
  breakdowns) under the shared semaphore of 3 → latency and queue timeouts
  under load] → Breakdowns are best-effort but still consume time; accepted
  for v1 (Amundi already makes two sequential calls). Parallelizing inside
  the semaphore is a possible follow-up.
- [`replicationMethod`/`assetType` parameters select different datasets and
  may not match for every product type] → Wrong values return `{}` or an
  index-flavoured variant; breakdowns only degrade to `[]` or fund-based
  values, never fail the request.
- [New `invesco_snapshots` table must exist before deploy] → `db/schema.sql`
  is re-runnable (`IF NOT EXISTS`); without it the endpoint still serves
  live data (best-effort persistence), only caching at the DB layer is off.

## Migration Plan

1. Apply `db/schema.sql` to the database (adds `invesco_snapshots`; no-op
   for existing tables).
2. Deploy the code; verify `GET /invesco/IE00BFZXGZ54`,
   `GET /invesco/IE00B579F325`, `GET /catalog` and `/health`.
3. Rollback: revert the code deploy. The new table is harmless if left
   behind; no existing data or routes change.

## Open Questions

- Which `assetType` values does `weightedHoldings/fund` expect for
  fixed-income Invesco ETFs? Deferrable: breakdowns are best-effort, so
  bond ETFs may return `[]` for `countries`/`sectors` until probed during
  implementation.
- Should a follow-up expose `performance/standard` (confirmed working for
  ETFs) or `holdings/fund` for synthetic ETFs? Out of v1 scope; the spec
  leaves room (`performance` key already present).
