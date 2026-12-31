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

Verified upstream behavior (live probes, Dec 2026):

- Performance (`dataspanapi.wisdomtree.com/funddetails/calendar_year_performance/?isin=…`):
  works without a key when sent browser-like headers. Returns a JSON list
  of yearly rows `{dt, cobDate, isin, issuerShort, product, productUV1K,
  idxBmk, idxBmkUV1K, fundTicker, productName, idxBmkTicker, idxBmkName,
  checkDiffSumDataSet}`. `product`/`idxBmk` are fractions (`0.2801` =
  28.01%). Unknown ISINs answer HTTP `404`. Of the 14 catalog ISINs, 12
  return rows (1 to 9 years); `IE000X7DRW38` (inception Sep 2025) and
  `IE000Y83YZ44` (Feb 2025) answer `404` — no completed calendar year
  upstream yet.
- Holdings (`www.wisdomtree.com/api/fund-holdings/{id}`): behind a
  Cloudflare managed challenge. Plain requests (stdlib `urllib` and
  `curl.exe`, browser UA) receive `403` with `Cf-Mitigated: challenge` and
  an HTML interstitial — never JSON. Guessed `dataspanapi` alternatives
  (`funddetails/details/`, `funddetails/holdings/`, month-end performance
  by ISIN) all answer `404`. The holdings payload shape is therefore
  **unverified**; pinning it requires a browser-captured sample (see Open
  Questions and the first implementation task).
- The supplied ISIN → id table has 16 rows but only 14 unique ISINs
  (`IE00BZ56RD98` and `IE00BZ56SY76` are duplicated with identical ids).

## Goals / Non-Goals

**Goals:**

- Add WisdomTree as a fifth provider at `GET /wisdomtree/{isin}` reusing the
  established client/service/store pattern end to end, including `/catalog`
  and `/health` integration.
- Serve the 14-ISIN curated catalog today with correct calendar-year
  performance and identity, and holdings whenever the deployment
  environment can reach them.

**Non-Goals:**

- No open catalog: ISINs outside the curated table are `404` even if the
  performance API knows them.
- No Cloudflare bypass beyond browser-like headers (no clearance cookies,
  no headless browser, no third-party holdings API).
- No sector/country breakdowns, no characteristics beyond benchmark, no
  growth-of-1000 series, no ticker resolution.

## Decisions

**Closed catalog as a code constant; membership is the existence check.**
`FUND_IDS` maps the 14 unique ISINs to their numeric ids in
`wisdomtree_client.py` (deduplicated from the supplied table).
`validate()` keeps the strict 12-character ISIN regex; a well-formed ISIN
absent from the table raises `ETFNotFoundError` before any upstream call.
Alternatives considered: open catalog gated on the performance endpoint
(rejected — `IE000X7DRW38`/`IE000Y83YZ44` are real catalog funds that
answer `404` there, and holdings ids cannot be derived from an ISIN) and a
DB/env-driven table (deferred — no precedent among the providers, and the
catalog changes rarely).

Curated table (ISIN → id): `IE000LRRPK60`→40562011, `IE0007M3MLF3`→40562010,
`IE00BZ56RN96`→1000424, `IE00BZ56SW52`→1000422, `IE00BZ56RG20`→1000494,
`IE000IGMB3E1`→43750531, `IE000CXVOXQ1`→43750530, `IE00BZ56RD98`→1000496,
`IE00BZ56SY76`→1000492, `IE00BZ56TQ67`→1000490, `IE000YGEAK03`→49567173,
`IE000X7DRW38`→58690129, `IE0003UH9270`→46531181, `IE000Y83YZ44`→57124744.

**Asymmetric failure handling: performance propagates, holdings degrade.**
Performance is fetched first. HTTP `404` or an empty list degrade to
`performance: {}` and `null` identity (the documented "no completed year"
state) and the request continues to holdings. Timeouts, network errors,
non-`404` HTTP errors and malformed payloads (non-list top level, invalid
JSON) propagate as the typed `504`/`502` errors — because `api_service`
caches and persists every successful live document, degrading a transient
outage to `200` would poison both caches with an empty shell. Holdings is
the mirror image: *any* failure (Cloudflare `403` HTML, HTTP error,
timeout, malformed body) yields empty positions and `null` counters,
following Invesco's best-effort breakdown precedent, since the Cloudflare
block is the expected state from a server today.

**Holdings payload pinned by a spike before normalization.**
Because the endpoint is unreachable from here, the first implementation
task obtains a real sample (browser capture requested from the user, or a
probe from an environment that passes the challenge) and pins: field names
for name/weight/isin/sector/country/currency/date, whether weights are
fractions or percents, and the list wrapper shape. The parser is then
built defensively against that pinned shape with trimmed fixtures, but
must still degrade to `[]` on any unexpected shape rather than raise.
Alternatives: guessing key names now (rejected — silently wrong weights
are worse than empty holdings) and dropping holdings from v1 (rejected by
the user; best-effort keeps the endpoint useful either way).

**Normalization follows Invesco's shape.**
Top-level keys identical to Invesco's. `product_id` is the numeric fund id
as a string; `ticker` is `fundTicker` exactly as published (exchange
suffix included, e.g. `GGRW LN`); `name`/`benchmark` come from the row
with the maximum `dt`. `characteristics` reuses Invesco's key set with
only `benchmark` possibly non-`null`. `url` is `null` (product-page slugs
are not derivable from id or ISIN). Performance maps to
`calendar_year_pct` / `benchmark_calendar_year_pct` dicts keyed by
`dt[:4]`, fractions ×100 rounded to 2 decimals, empty sub-series omitted,
bad rows skipped individually. `as_of_date` comes from the holdings
payload date when pinned, else `null` — deliberately *not* the
performance `cobDate`, whose semantics (data date, shared by all rows)
differ from a holdings as-of date. When holdings are unavailable,
`num_holdings`/`top_10_weight_pct` are `null` (unknown ≠ 0, following the
JustETF no-holdings precedent); a valid-but-empty holdings payload yields
`0`. `language` is forced to `en`; the cache key is `(isin, "en")`.

**Client/service/store mirror Invesco.**
`wisdomtree_client.py` copies the Invesco structure: gzip-aware `_get_json`
adapted to two base URLs (dataspan performance, www holdings),
certifi/`WISDOMTREE_CA_BUNDLE`, per-call `WISDOMTREE_API_TIMEOUT`
(default 30), in-memory cache always storing the full composition, and
`get_product_with_meta`/`select_composition` with the same signatures.
`api_service.get_wisdomtree` copies `get_invesco` (lock source
`"wisdomtree"`, shared semaphore, best-effort store). `postgres_store`
gains `store_wisdomtree_snapshot`/`get_wisdomtree_snapshot` copies and one
`UNION ALL` branch in `_CATALOG_SQL`; `db/schema.sql` gains the
`wisdomtree_snapshots` table and index. The route uses the shared
`_data_response` helper.

## Risks / Trade-offs

- [Cloudflare keeps blocking holdings in production] → Holdings stay empty
  (`200` with performance/identity) instead of erroring; if a deployment
  environment passes the challenge, the same code starts returning
  composition with no change.
- [Holdings payload shape is unpinned until the spike] → Normalization is
  fixture-tested against a captured sample; any drift degrades to `[]`
  (logged) rather than failing or emitting wrong weights.
- [Transient dataspanapi outage] → Performance timeouts propagate as
  `504` and are never cached/persisted; cost is an error response the
  client can retry.
- [Two catalog funds serve as identity shells until their first full
  calendar year appears upstream] → Accepted for v1; the default 300s TTL
  bounds staleness once data appears, and `fresh=true` bypasses caches.
- [dataspanapi starts requiring the documented `x-wt-dataspan-key`] →
  Would surface as propagated `502`s (visible, not silent); adding a key
  env var is a follow-up configuration change.
- [New `wisdomtree_snapshots` table must exist before deploy] →
  `db/schema.sql` is re-runnable (`IF NOT EXISTS`); without it the endpoint
  still serves live data (best-effort persistence), only DB caching is off.

## Migration Plan

1. Apply `db/schema.sql` to the database (adds `wisdomtree_snapshots`;
   no-op for existing tables).
2. Deploy the code; verify `GET /wisdomtree/IE00BZ56RN96` (performance +
   identity, holdings best-effort), `GET /wisdomtree/IE000X7DRW38`
   (`200` shell with `performance: {}`), an out-of-catalog ISIN → `404`,
   `?composition=true`, and `GET /catalog` listing `"wisdomtree"` after
   the requests.
3. Rollback: revert the code deploy. The new table is harmless if left
   behind; no existing data or routes change.

## Open Questions

- What are the holdings payload's field names, list wrapper, weight unit
  (fraction vs percent) and date field? Answered by the spike task in
  `tasks.md` (browser-captured sample) before holdings normalization is
  implemented; the specs are behavioral and do not change either way.
- Does the production deployment's IP/UA pass the Cloudflare challenge
  unaided? Observable only after deploy; behavior is correct in both
  cases (holdings populated or `[]`).
