# Design

## Context

See `proposal.md` for motivation and `specs/blackrock-etf-data/spec.md` for the behavior contract.

The API is a thin FastAPI layer over provider clients, a cache-first service layer and a PostgreSQL store. All modules stay flat in `src/`. `api_service` owns orchestration, per-key locks and a global semaphore; `api.py` owns routes, headers and error translation. The Amundi provider already established the pattern this change follows: a self-contained client module, a JSONB snapshot table and a typed-error contract.

BlackRock/iShares publishes two undocumented JSON planes that were verified live:

- **Product catalogs** keyed by `portfolioId`, with `isin`, ticker, name, URL, TER, AUM, inception, asset class and performance:
  - US: `https://www.ishares.com/us/product-screener/product-screener-v3.1.jsn?dcrPath=/templatedata/config/product-screener-v3/data/en/us-ishares/ishares-product-screener-backend-config&siteEntryPassthrough=true` (~2 MB, ~528 products).
  - EMEA: `https://www.ishares.com/varnish-api/blk-product-screener-server/api/v1/product-screener/product-data?country=gb&language=en&siteName=ishares-uk&userType=individual` (~4 MB, ~1440 products).
- **Holdings** in column-oriented JSON:
  - US: `/varnish-api/blk-one01-product-data/product-data/api/v2/get-product-data?component=holdings.all&locale=en_US&targetSite=us-ishares...`
  - EMEA: `/varnish-api/uk-retail01-product-data/product-data/api/v2/get-product-data?component=holdings&locale=en_GB&targetSite=ishares-uk...`

The older `1467271812596.ajax?fileType=csv` endpoint used by `blackrock.py` is retired: it now returns the product page HTML or `404`. This design uses the JSON product-data endpoint instead.

## Goals / Non-Goals

**Goals:**

- Add an independent BlackRock/iShares provider for US and European products without touching JustETF or Amundi behavior.
- Resolve ISINs and tickers with deterministic region routing and a clear ambiguity contract.
- Keep the multi-megabyte catalogs out of the per-request path.
- Reuse the existing cache-first, best-effort persistence, locking and error-mapping patterns.
- Keep the provider dependency-free beyond the existing standard library and optional `certifi`.

**Non-Goals:**

- Replacing or falling back from JustETF or Amundi.
- Normalizing iShares into the JustETF or Amundi response shape.
- Localized catalogs beyond English in this change.
- Historical holdings by `asOfDate`.
- Persisting catalogs in PostgreSQL.
- Proxying upstream requests.

## Decisions

### 1. New self-contained `src/blackrock_client.py`

The module owns catalog fetch/cache, identifier resolution, holdings fetch, normalization and the in-memory snapshot cache. `api_service` calls it through `get_product_with_meta(identifier, region, language, max_age, include_composition)`, mirroring the Amundi interface.

**Why:** keeps source-specific field names and routing out of the service and HTTP layers, and makes the provider testable with fixtures.

**Alternative:** put the logic in `api_service`. Rejected because two catalogs, two holdings endpoints and a large mapping would mix unrelated contracts.

### 2. Two catalogs, region routing by ISIN prefix

The client lazily loads each catalog on first use and indexes it by both ISIN and ticker:

- ISIN `US...` → US catalog first, then EMEA on a miss.
- Any other ISIN → EMEA first, then US on a miss.
- Ticker → search both catalogs; if both match and no `region` is supplied, raise an ambiguity error that maps to `400`.

`source_region` in the response is `us` or `emea`.

**Why:** ISIN prefixes are stable and make the common case a single catalog lookup. The fallback covers funds that are cross-listed or catalogued differently.

**Alternative:** always search both catalogs. Rejected because it doubles catalog memory and latency for the common case.

### 3. Catalog cache with TTL and stale fallback

Each catalog is cached in memory as `(timestamp, index)` with `BLACKROCK_CATALOG_TTL` (default 6 hours). A refresh failure reuses the previous index and logs a warning. The cache is process-local, matching the existing in-memory provider caches.

**Why:** catalogs change slowly and are large; downloading them per request would dominate latency and bandwidth. A stale copy is more useful than a hard failure.

**Alternative:** persist catalogs in PostgreSQL. Deferred until multi-process startup cost or memory pressure justifies it.

### 4. Use the JSON product-data endpoint, not the retired CSV

Holdings are read from `componentsByNameMap.holdings.containersByNameMap.all.dataPointsByNameMap`. Each column carries parallel `value` (raw) and `formattedValue` (display) arrays. The client zips `value` arrays and tolerates missing columns, which covers bond funds with coupon/maturity fields.

Weight column preference is `holdingPercent` → `marketWeight` → `notionalWeight`. Both published columns are already percentages, so no multiplication is applied.

**Why:** the JSON endpoint is what the product page itself uses, it is keyed by `portfolioId` rather than a renameable slug, and it avoids HTML/CSV parsing. The raw arrays preserve precision for totals.

**Alternative:** port the CSV parser from `blackrock.py`. Rejected because the endpoint is retired and the responses are no longer CSV.

### 5. Stable shape with explicit naming

The response keeps the Amundi-style top-level keys and adds `source_region` and `as_of_date`. To avoid confusing `source_region` (`us`/`emea`) with the fund's geographic focus, the catalog's `aladdinRegion` maps to `characteristics.investment_region`.

`holdings` is the top ten; `composition` is the full list only when requested. Countries and sectors are aggregated from the full list and truncated to five. `num_holdings` is the number of position rows; `top_10_weight_pct` is the sum of the ten largest raw weights.

**Why:** clients get one predictable document per source while retaining the option to request the large list.

**Alternative:** always return the full composition. Rejected because broad index funds return thousands of rows and the common case only needs the top ten.

### 6. Cache-first with a JSONB snapshot

Add `blackrock_snapshots (isin, language, data JSONB, scraped_at TIMESTAMPTZ, PRIMARY KEY (isin, language))` to `postgres_store`. `api_service.get_blackrock` mirrors `get_amundi`: read a fresh snapshot, then the in-memory cache, then a live request; store live results best-effort.

The key includes `language` for consistency with the other providers, even though this change only serves English.

**Why:** consistent client behavior and a shared persistent cache across processes.

**Alternative:** normalized tables for characteristics, holdings and composition. Rejected as disproportionate for a nested document that may change shape.

### 7. Reuse typed errors and the shared upstream budget

`blackrock_client` raises the existing `InvalidISINError`, `ETFNotFoundError`, `UpstreamTimeoutError` and `UpstreamError`. A new `AmbiguousIdentifierError` maps to `400` with a message asking for an ISIN or `region`. Per-key locks use the `"blackrock"` source prefix; the global semaphore remains shared.

**Why:** identical HTTP semantics and bounded upstream load without duplicating handlers or tuning knobs.

**Alternative:** a separate semaphore. Deferred until measurements show contention.

### 8. English catalogs only

The US catalog uses `en_US`; the EMEA catalog uses `country=gb&language=en&siteName=ishares-uk`. The endpoint accepts `language` but returns `en`. Localized catalogs are a later extension.

**Why:** product identity and holdings are language-independent; localization would multiply catalog downloads and product-name variants for little API value now.

**Alternative:** map `language` to ES/DE/IT/FR catalogs immediately. Deferred to keep the change and its fixture surface small.

### 9. No new dependencies

Use `urllib.request`, `json`, `ssl`, `threading` and `time`, with the optional `certifi` bundle already used by Amundi. Do not add `requests` or `pandas`.

**Why:** the project deliberately keeps provider clients dependency-free, and the JSON endpoints remove the need for dataframe parsing.

**Alternative:** reuse `requests`/`pandas` from `blackrock.py`. Rejected because neither is installed and both would add weight for a single client.

## Risks / Trade-offs

- **Undocumented endpoints change with no notice** → isolate URLs and field names in `blackrock_client`, pin them with fixtures, and detect HTML/malformed bodies as `502`.
- **Catalog size (~6 MB combined)** → lazy per-region loading, in-memory TTL cache, no per-request downloads.
- **Akamai blocks the egress IP** → browser-like User-Agent, explicit `502` on HTML/403, and a documented future proxy option.
- **Ticker collisions across regions** → require `region` on ambiguity and return `400` with actionable detail.
- **Catalog entries differ by share class** → index by ISIN, prefer ETF/fund entries deterministically when duplicates exist.
- **Missing columns for bond or derivative funds** → normalization tolerates absent fields and returns `null`/empty lists.
- **Stale catalog** → stale fallback keeps the endpoint working; a refresh failure is logged.
- **Database outage** → persistence is best-effort; the endpoint still returns `200`.

## Migration Plan

1. Deploy the new module, service function, route and table. `init_schema()` creates `blackrock_snapshots` additively; no data migration is needed.
2. Smoke-test a US ISIN (`US4642872000`), an EMEA ISIN (`IE00B4L5Y983`), a ticker with and without `region`, and `composition=true`; then verify a second request is served from cache.
3. Rollback: remove the route and module; the table can stay without affecting existing endpoints. `/etf/{isin}` and `/amundi/{isin}` remain untouched throughout.

## Open Questions

- Whether to add ES/DE/IT/FR catalog locales later.
- Whether to expose historical holdings through an `as_of` parameter.
- Whether to persist catalogs in PostgreSQL if multi-process startup cost becomes significant.
- Whether to add an outbound proxy option for environments where Akamai rejects the host IP.
