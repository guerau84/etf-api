# Design

## Context

See `proposal.md` for motivation and `specs/amundi-etf-data/spec.md` for the behavior contract.

The current API is a thin FastAPI layer over a stdlib-only JustETF scraper, a cache-first service layer and a PostgreSQL store. All modules stay flat in `src/` and import each other directly. `api_service` owns cache-first orchestration, per-key locks and a global semaphore that caps upstream requests; `api.py` owns routes, headers and error translation.

Amundi exposes an internal JSON API at `POST https://www.amundietf.es/mapi/ProductAPI/getProductsData`. It requires a request body that lists the fields and breakdowns to return; an empty or minimal body returns a product shell with empty data. The endpoint has no public contract.

## Goals / Non-Goals

**Goals:**

- Add an independent Amundi provider without changing the JustETF contract or response shape.
- Keep the stable response shape in one normalization module so payload changes do not leak to clients.
- Reuse the existing cache-first, best-effort persistence and error-mapping patterns.
- Make the Amundi payload and CA configuration overridable without code changes.

**Non-Goals:**

- Replacing or falling back from JustETF.
- Normalizing Amundi into the JustETF shape.
- Storing Amundi positions in dedicated normalized tables.
- Adding an Amundi history endpoint in this change.
- Requesting NAV/price history beyond annualized performance.

## Decisions

### 1. New `src/amundi_client.py` provider module

The module owns the Amundi request, curated payload, response normalization and in-memory cache. `api_service` calls it through a small interface (`get_product_with_meta(isin, language, max_age, include_composition)`), mirroring `scraper.get_data_with_meta`.

**Why:** keeps `api_service` source-agnostic and testable, and keeps Amundi-specific field names out of the HTTP layer.

**Alternative:** put everything in `api_service`. Rejected because the mapping is large and would mix two very different upstream contracts.

### 2. Curated payload with optional override

The default payload is built in code with only the fields needed by the response:

- `characteristics`: ISIN, name, ticker, TER, total expense ratio, AUM, benchmark, investment objective, replication, distribution policy, SFDR, currency, currency hedge, SRRI, launch date, domicile, issuer, asset class, sub-asset class, investment zone, strategy, legal form.
- `metrics`: `shareAnnualizedPerformance` and `benchmarkAnnualizedPerformance` for 1, 3, 5 and 10 years.
- `breakDown.aggregationFields`: `INDEX_TOP10`, `INDEX_COUNTRIES`, `INDEX_SECTORS`, `FUND_TOP10`, `FUND_COUNTRIES`, `FUND_SECTORS`.
- `composition.compositionFields`: date, type, bbg, isin, name, weight, quantity, currency, sector, country, countryOfRisk.
- `context`: `ESP` / `es` / `RETAIL`, fixed.
- `productType`: `PRODUCT`, `filters`: empty.

`AMUNDI_PAYLOAD_FILE` may point to a JSON file whose keys are merged over the default payload; `productIds` is always replaced with the requested ISIN. This allows refreshing the payload from a browser capture without a code change.

**Why:** the captured `payload.json` is large, opaque and not in the repository; a curated payload was verified to return all required data.

**Alternative:** require `payload.json`. Rejected as the default because it couples every deployment to an unversioned browser capture.

### 3. HTTP client: stdlib `urllib` + optional `certifi`

Use `urllib.request` with a JSON `POST`, consistent with the scraper. Build the SSL context with `certifi.where()` when `certifi` is importable, and allow `AMUNDI_CA_BUNDLE` to override the CA file. Add `certifi` to `requirements.txt`.

**Why:** in this environment Amundi's chain fails verification with the default Windows CA file but succeeds with certifi, and the project already uses `urllib`.

**Alternative:** add `requests`. Rejected to avoid a new HTTP stack for one call; `requests` was also not installed in the development environment.

The client sends `Referer: https://www.amundietf.es/`, a browser `User-Agent`, `Accept: application/json` and `Content-Type: application/json`. These headers are required in practice and stay in code.

### 4. Stable shape with INDEX as primary and FUND as secondary

Normalization maps:

- `holdings`, `countries`, `sectors`, `top_10_weight_pct` from `INDEX_*`.
- `fund_holdings`, `fund_countries`, `fund_sectors` from `FUND_*`.
- `num_holdings` from `composition.totalNumberOfInstruments`.
- `characteristics` from the flat characteristic names.
- `performance` from annualized metrics.
- `composition` from the composition block only when requested.

Weights are fractions in Amundi (`0.087...`), so they are multiplied by 100 and rounded to two decimals. For `*_TOP10`, the usable value is `adjustedWeight` (plain `weight` is often `0`); for countries and sectors, `weight` is the value. Normalization tolerates missing breakdowns by returning empty lists.

**Why:** JustETF exposes index composition for the tested swap ETF, while the Amundi fund composition is the swap basket. Exposing both avoids silently choosing one reality.

**Alternative:** expose only `FUND_*`. Rejected because it is not comparable with the existing JustETF endpoint and can mislead users expecting index exposure.

### 5. Cache-first with a JSONB snapshot

Add `amundi_snapshots (isin, language, data JSONB, scraped_at TIMESTAMPTZ, PRIMARY KEY (isin, language))` to `postgres_store`. The service reads a snapshot, checks its age against the effective TTL, then falls back to the in-memory cache in `amundi_client`, then to a live call. A live result is stored best-effort.

The cache key includes `language` because the selected `investment_objective` differs per language. The rest of the document is identical, so the duplication is small.

**Why:** the existing API already promises TTL-based caching and survives database outages; consistency keeps clients predictable. JSONB avoids modeling 168 positions per snapshot.

**Alternative:** normalized tables for characteristics, holdings and composition. Rejected as disproportionate for a source that returns one nested document and may change shape.

### 6. Reuse typed errors and HTTP translation

`amundi_client` raises the existing `InvalidISINError`, `ETFNotFoundError`, `UpstreamTimeoutError` and `UpstreamError` from `JustETFScraper_modern`. An empty `products` list maps to `ETFNotFoundError`. `api.py` needs no new exception handlers.

**Why:** the API already translates these types to `400`, `404`, `504` and `502`; reusing them avoids duplicate mapping and keeps status codes consistent.

**Alternative:** define an `AmundiError` hierarchy and new handlers. Rejected as unnecessary surface for identical semantics.

### 7. Share the upstream concurrency budget

Reuse the existing semaphore and per-key lock pattern. Extend the lock key with a source prefix (for example `("amundi", isin, language)`) so Amundi and JustETF requests for the same ISIN do not block each other. Keep one global semaphore so total upstream load stays bounded.

**Why:** two independent budgets double the tuning surface and can overload the host during mixed traffic.

**Alternative:** a separate Amundi semaphore. Deferred until measurements show contention.

### 8. Language selects only the objective text

`language` defaults to `en`. The client picks the `investment_objective` entry whose language matches (`en`, `EN-UK` accepted), then falls back to the first entry. The Amundi context stays `ESP`/`es`/`RETAIL`, so the request and field names remain stable.

**Why:** Amundi returns all objective languages in one payload; changing the full context would multiply request variants for no data benefit.

### 9. URL is best-effort

The product page URL is resolved through `PageContentAPI/getProductsLinkByProductIdsAndContext` and stored in the snapshot. If that call fails, `url` is `null` and the main request still succeeds.

**Why:** the URL is useful but requires a second Amundi call; it must not turn a successful data response into an error.

### 10. Optional full composition

`GET /amundi/{isin}?composition=true` includes the full position list. By default `composition` is `null`.

**Why:** a 168-position list is large and rarely needed for the common case; keeping it opt-in keeps default responses small.

## Risks / Trade-offs

- **Amundi's internal API changes its payload or field names** → keep the mapping isolated in `amundi_client`, test it with a captured fixture, and support `AMUNDI_PAYLOAD_FILE` for payload refreshes. A shape change will fail normalization tests instead of leaking to clients.
- **TLS interception or missing roots** → use `certifi` and expose `AMUNDI_CA_BUNDLE`.
- **Ambiguous `INDEX_*` vs `FUND_*` data** → expose both with explicit names and document the difference in the README.
- **Database outage** → persistence is best-effort; the endpoint still returns `200`.
- **Per-language snapshots duplicate data** → acceptable because only the objective text differs and the document is small relative to the database plan.
- **Amundi latency or rate limiting** → TTL caching and the shared semaphore bound load; a timeout maps to `504`.
- **Snapshot staleness across processes** → the PostgreSQL snapshot is shared, matching the existing JustETF behavior.
- **Products without breakdowns or performance** → normalization returns empty lists or an empty performance object instead of failing.

## Migration Plan

1. Deploy the new module, service function, route and table. `init_schema()` creates `amundi_snapshots` additively; no data migration is needed.
2. Smoke-test `GET /amundi/{isin}` with and without `composition=true`, then verify a second request is served from cache.
3. Rollback: remove the route and module; the table can stay without affecting existing endpoints. `/etf/{isin}` is untouched throughout.

## Open Questions

- Whether to add `GET /amundi/{isin}/history` later. It is deferrable and does not change the current specs or task breakdown.
- Whether to expose additional breakdowns (currencies, asset classes, maturities, ratings) in a future iteration. The current shape covers the agreed composition and performance data.
