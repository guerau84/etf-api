# Design

## Context

See proposal.md for motivation. The API has four providers following one
pattern (see `amundi-etf-data`, `blackrock-etf-data`, `invesco-etf-data`
specs): a stdlib-only client module that normalizes an undocumented issuer
JSON API into a stable shape with typed errors reusing
`JustETFScraper_modern.ETFError` subclasses, an in-memory TTL cache per
client, a cache-first `api_service` (PostgreSQL snapshot → in-memory →
live, per-key lock, shared semaphore), and a thin FastAPI route.
Persistence is one JSONB snapshot table per provider (`db/schema.sql`,
applied manually; the API never creates tables).

Verified upstream behavior of `FundsMarketingHandler/product-data`
(live probes, Dec 2026):

- One GET per ISIN returns the whole document:
  `?cusip={isin}&country=es&role=per&language=es&userLoggedIn=false&version=9.22.2_1797926000`
  → `200 application/json`, `{"fundData": {...}, "error": null}`, ~270–670 KB,
  ~1 s, no special headers required (plain `urllib` default UA works). The
  `version` parameter is ignored upstream (bogus or absent values answer
  identically); it is kept as a constant copied from the live site. Sending
  `Accept-Encoding: gzip` returns a gzipped body, so parsing must tolerate
  it (copy Invesco's gzip-magic handling; do not request gzip explicitly).
- Identity lives under `fundData.shareClass`: `name`
  (`JPM Global Equity Multi-Factor UCITS ETF - USD (acc)`), `ticker`
  (`JPGL`), `cusip` (holds the ISIN; `isin` itself is `null`), `categoryCode`
  (`ETF`), `fees.totalExpenseRatio` (`0.19`, `ongoingCharge` `0.1907`),
  `shareClassInceptionDate`, `currencyCode`, `hedgedShareclassIndicator`
  (`Y`/`N`), and annualized/cumulative performance rows as fractions.
  `fundData.name` is the sub-fund name without the share class;
  `fundTypeCode` is `N_ETF` for ETFs and `FT_LUX_FUND` for Luxembourg mutual
  funds; `aum.value` is fund size as a number; `benchmarkNames[0]` is the
  benchmark; `fundData.domicile` is the localized country name (`Irlanda`)
  while `fundCompany.domicileCountryCode` is `IE`; SFDR is
  `stringValueWrapper.fundIndicatorValue` (`Article 6`).
- Holdings: `dailyHoldingsAll.data` is the full list (529 rows for JPGL,
  already sorted by `marketValuePercent` descending, weights already in
  percent and summing to 100.0); `dailyHoldings.data` is its first 10 rows.
  Row fields: `securityDescription`, `securityIsin`, `securityCusip` (null
  throughout JPGL), `marketValuePercent`, `country` (English names),
  `currencyCode`; `sector`/`industry`/`assetClass` are null. Cash and
  futures lines are included as ordinary rows.
- Breakdowns: `emeaRegionalBreakdown.data` and `emeaSectorBreakdown.data`
  hold `{name, value}` percentages with localized names and a month-end
  `effectiveDate` earlier than the holdings date. Both end with a `Total`
  row (`100.0`). A government-bond ETF (`IE00BJK9HD13`) returns an empty
  sector breakdown. Bond-only breakdowns (`bondQualityBreakdown`,
  `emeaMaturity`) also exist but have no place in the stable shape.
- Locales: `es/es`, `gb/en` (roles `per` and `adv`), `de/de`, `it/it`,
  `fr/fr` and `pt/pt` all answer `200` with localized asset-class/sector
  names. An unknown locale (`xx`) answers `200` with an all-null template —
  the same shape as an unknown ISIN — so verbatim language passthrough
  would misclassify valid ETFs as `404`.
- Unknown/non-J.P.-Morgan ISINs are inconsistent: `LU1681043599` answers
  `200 {"fundData":null,"error":null}`; `XX0000000000` answers an all-null
  `fundData` template; `IE00B4L5Y983`, a GB ISIN, a US stock ISIN and
  `IE00ZZZZZZZZ` answer HTTP 500 with an HTML "Site Page Down" page,
  indistinguishable from a genuine upstream failure.
- A J.P. Morgan mutual fund (`LU0210532015`, `FT_LUX_FUND`) also answers on
  this endpoint but exposes holdings under `holdings.monthlyHoldings`
  instead of `dailyHoldingsAll`, confirming a different plane per product
  type.

## Goals / Non-Goals

**Goals:**

- Add J.P. Morgan as a fifth provider at `GET /jpmorgan/{isin}` reusing the
  established client/service/store pattern end to end, including `/catalog`
  and `/health` integration.
- Serve the full document from a single upstream GET per cache miss, with
  holdings, breakdowns and BlackRock-style performance included.

**Non-Goals:**

- No non-ETF products (mutual funds on the monthly-holdings plane, ETCs),
  no ticker-based resolution, no `role=adv` audience, no locales beyond
  the six verified pairs, no bond-quality/maturity breakdowns in the
  stable shape.

## Decisions

**Single GET, parse the whole `fundData` document.**
Identity, characteristics, holdings, breakdowns and performance all live
in one response, so `_fetch_live` is one `_get_json` call. Alternatives
considered: none needed — there is no per-section endpoint to prefer, and
the payload size (~670 KB worst probed) is acceptable behind the
cache-first layers.

**ETF-only gate on `fundTypeCode`.**
After the existence check, `fundTypeCode != "N_ETF"` raises
`ETFNotFoundError` (decided: ETFs only for now). Mutual funds use a
different holdings plane, so serving them would need a second parser;
`shareClass.categoryCode == "ETF"` is kept as a sanity fallback only if
`fundTypeCode` is absent.

**Empty upstream document vs malformed document.**
Top level not a dict, or `fundData` present but `shareClass` missing while
other data exists, is malformed → `UpstreamError` (502). `fundData` null,
or `shareClass.name`/`cusip` empty (all-null template), is unknown →
`ETFNotFoundError` (404). An ETF document whose `dailyHoldingsAll.data`
is missing or not a list is malformed → 502 (Invesco precedent); an empty
sector/regional breakdown is valid data → `[]` for that field. HTTP 500
HTML (some unknown ISINs) maps to `UpstreamError` like any other non-404
HTTP failure — accepted limitation, documented in the spec.

**Language passthrough via a verified-locale whitelist.**
`api.py` resolves the language Amundi-style (explicit `?language=`, else
highest-quality `Accept-Language` primary subtag, else `es` — the supplied
plane — via a small JPMorgan-specific resolver or a defaulted parameter),
and the client normalises defensively: primary subtag lowercased, mapped
through `es→(es,es)`, `en→(gb,en)`, `de→(de,de)`, `fr→(fr,fr)`,
`it→(it,it)`, `pt→(pt,pt)`, anything else → `es`. `role` stays `per`.
Response `language`, in-memory cache key `(isin, language)` and snapshot
key all use the served language (Amundi-style per-language documents, not
Invesco's forced single language). Alternatives considered: forced `es`
(rejected by the user in favour of attempting passthrough) and verbatim
passthrough (rejected: unknown locales return the all-null template, which
would turn valid ETFs into false 404s; the whitelist prevents that).

**Normalization follows Invesco for positions, BlackRock for performance.**
Holdings weights are already percentages, so they are rounded to two
decimals as published (no ×100), positions sorted by weight descending
regardless of upstream order, and `top_10_weight_pct` sums the ten largest
raw weights before rounding (Invesco rules). Position shape mirrors
Invesco's `{name, isin, cusip, weight_pct, sector, country, currency}`
with `null` for fields J.P. Morgan does not supply (`sector` always
null in probed payloads). Breakdown rows named `Total` (case-insensitive)
are dropped before taking the top five. Performance selects the fund row
of `annualizedPerformanceReturns` (matching `shareClass.displayName`/
`shortName` when present, otherwise the first non-benchmark entry) and
maps `oneYear/threeYears/fiveYears/tenYears` to
`nav_annualized_pct["1y"/"3y"/"5y"/"10y"]`, plus `ytd` from the matching
`cumulativePerformanceReturns` row to `ytd_pct` — fractions ×100, rounded
to two decimals, `null` metrics omitted (BlackRock rules). TER is
`fees.totalExpenseRatio` verbatim (fallback `ongoingCharge`); `aum` is
`fundData.aum.value` as a number; `domicile` prefers
`fundCompany.domicileCountryCode` over the localized `fundData.domicile`;
`currency_hedged` maps `hedgedShareclassIndicator` `Y`/`N` to bool
(`null` otherwise); `distribution_frequency` prefers
`shareClass.distributionFrequency` over
`emeaFundShareclass.intendedDividendFrequency`; `replication_method`
(`replicationMethodTypeName`, null in probed payloads), `management_style`
and `fund_focus` stay `null` when absent. `product_id` is the ISIN and
`url` is `null` (product-page slugs are not reliably derivable from the
share-class name).

**Client/service/store mirror Invesco, with per-language keys.**
`jpmorgan_client.py` copies the Invesco structure: gzip-aware `_get_json`
(certifi/`JPMORGAN_CA_BUNDLE`, per-call `JPMORGAN_API_TIMEOUT` default 30,
browser-like `User-Agent` + `Accept: application/json`), strict
12-character ISIN validation, in-memory cache keyed `(isin, language)`
always storing the full composition, and
`get_product_with_meta`/`select_composition` with the same signatures.
`api_service.get_jpmorgan` copies `get_invesco` but keeps the resolved
language (lock source `"jpmorgan"`, shared semaphore, best-effort store).
`postgres_store` gains `store_jpmorgan_snapshot`/`get_jpmorgan_snapshot`
copies and one `UNION ALL` branch in `_CATALOG_SQL`; `db/schema.sql`
gains the `jpmorgan_snapshots` table and index. The route in `api.py`
uses the shared `_data_response` helper.

## Risks / Trade-offs

- [Undocumented upstream API changes shape] → Fixtures trimmed from live
  payloads pin the current shapes; empty documents map to 404 and
  malformed ones to 502, keeping failures legible.
- [Some unknown ISINs return upstream HTTP 500 HTML instead of an empty
  document] → Accepted limitation (confirmed with the user): those ISINs
  surface as `502`, not `404`, because the response is indistinguishable
  from a real upstream outage.
- [Large payload (~670 KB) per cache miss under the shared semaphore of
  3] → ~1 s observed per fetch; PostgreSQL + in-memory caches absorb
  repeats. Accepted for v1.
- [Locale whitelist is incomplete (e.g. `nl` falls back to `es`)] →
  Only locales probed live are passed through; extending the map later is
  a constant change per verified locale.
- [The `version` query constant goes stale] → Verified ignored upstream;
  even a bogus value answers `200`, so staleness cannot break the client.
- [New `jpmorgan_snapshots` table must exist before deploy] →
  `db/schema.sql` is re-runnable (`IF NOT EXISTS`); without it the
  endpoint still serves live data (best-effort persistence), only DB
  caching is off.

## Migration Plan

1. Apply `db/schema.sql` to the database (adds `jpmorgan_snapshots`;
   no-op for existing tables).
2. Deploy the code; verify `GET /jpmorgan/IE00BJRCLL96` (equity),
   `GET /jpmorgan/IE00BF59RW70` (bond), `?language=en`, an unknown ISIN →
   `404`, `?composition=true`, and `GET /catalog` listing `"jpmorgan"`
   after the requests.
3. Rollback: revert the code deploy. The new table is harmless if left
   behind; no existing data or routes change.

## Open Questions

- What do `distributionFrequency`/`replicationMethodTypeName` contain for
  distributing share classes and other locales (both null in probed
  accumulating ES payloads)? Deferrable: mapping is null-safe either way;
  pin with a distributing-ETF fixture during implementation if one is
  reachable.
- Should a follow-up construct the product-page `url` from the share-class
  slug, or expose bond-quality/maturity breakdowns? Out of v1 scope; the
  stable shape already leaves room (`url` key present, `null` in v1).
