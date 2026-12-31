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

Verified upstream behavior of `bitwiseinvestments.eu/etc_info.json` (live
probes, Dec 2026):

- One static document for every coin: `{"dateiso": "2023-02-09T13:30:02.468Z",
  "create-date": "February 9, 2023", "Bitcoin": {...}, "Ethereum": {...},
  ...}` with 13 coin keys (Bitcoin, Ethereum, Litecoin, Polkadot, Cardano,
  Solana, Stellar, Tezos, Uniswap, Polygon, Cosmos, Avalanche, XRP). Each
  coin carries `td-low-1m/3m/1y/2y`, `td-high-1m/3m/1y/2y` and
  `td-performance-1m/3m/1y/2y` as locale-formatted strings (leading space,
  `%` suffix; the decimal separator differs per coin: Bitcoin uses a comma
  (`" 30,68%"`), Ethereum a dot (`" 21.41%"`)). There is no ISIN, ticker,
  name, TER or AUM anywhere in the file.
- The `?date=` parameter is the website's own cache-buster, generated in
  `root-defer.min.js` as
  `` `${getDay()}${getMonth()}${getFullYear()}${(1e3*Math.random()).toFixed(0)}` ``
  (weekday with Sunday = 0, zero-based month, full year, random 0-1000) —
  e.g. `4112026985` on Thursday 31 Dec 2026. The server ignores it: the
  body is byte-identical with no parameter, with the current value and
  with an epoch timestamp.
- The file is frozen: `dateiso`/`create-date` read 2023-02-09 at probe
  time (e.g. Bitcoin `1y = -46,15%` is the February 2023 figure). Current
  per-ETP performance on the site (e.g. BTCE 1m `-17.34%` in Dec 2026) lives
  on the product pages and differs per ETP (TER 2.00% for BTCE vs 0.05% for
  BTC1, both Bitcoin), so it cannot be keyed by coin alone.
- All Bitwise products are single-coin ETCs/ETPs except the MSCI Digital
  Assets Select 20 basket (DA20) and the Diaman Bitcoin & Gold ETP (BTCG),
  which are out of scope here.

## Goals / Non-Goals

**Goals:**

- Add Bitwise as a dedicated provider at
  `GET /bitwiseinvestments/{isin}?crypto=...` reusing the established
  client/service/store pattern end to end, including `/catalog` and
  `/health` integration.
- Serve the single-element composition (one coin at 100%) and the coin's
  `etc_info.json` performance, with the upstream file date exposed via
  `as_of_date` so consumers can see how old the figures are.

**Non-Goals:**

- No ISIN→crypto catalog and no ISIN↔crypto cross-check: the caller
  supplies `crypto` (accepted trade-off; see Decisions).
- No current per-ETP performance (product-page scraping), no multi-asset
  products (DA20 basket, BTCG), no `td-low-*`/`td-high-*` ranges, no
  ticker-based resolution, and no language localization (always `"en"`).

## Decisions

**The caller supplies `crypto`; it accepts a coin name or a symbol.**
`etc_info.json` is keyed by coin name and carries no ISIN, so without an
ISIN catalog (rejected: a hand-maintained list that goes stale, and it
would need a second source for name/ticker/TER) the only way to select the
performance entry is the query parameter. Normalization is
case-insensitive against a small fixed table — canonical name or symbol →
canonical `etc_info.json` key: Bitcoin/BTC, Ethereum/ETH, Litecoin/LTC,
Polkadot/DOT, Cardano/ADA, Solana/SOL, Stellar/XLM, Tezos/XTZ,
Uniswap/UNI, Polygon/MATIC|POL, Cosmos/ATOM, Avalanche/AVAX, XRP/XRP.
A missing, empty or unknown value raises `InvalidISINError` (400),
following the BlackRock `region` validation precedent. The ISIN is only
format-validated (the Amundi 12-character check); a mismatched ISIN/crypto
pair is served as requested — the contract documents that `crypto` is the
caller's responsibility.

**One upstream GET, with the website's own `date` cache-buster.**
The whole file is a few KB and covers every coin, so one fetch per cache
miss serves any crypto; per-key document caching keeps repeat calls off
the network. The `date` value replicates the site formula (JS weekday:
Sunday = 0, so Python `(weekday + 1) % 7`; zero-based month; year; random
suffix 0-1000) for fidelity, even though the server ignores it.

**Performance is the coin's `td-performance-*`, nothing else.**
Only the four `td-performance-1m/3m/1y/2y` fields are mapped, to
`performance {"1m", "3m", "1y", "2y"}` floats. Parsing strips whitespace
and `%` and converts a decimal comma to a dot (safe: performance values
carry no thousands separators, unlike the dropped low/high ranges),
rounding to two decimals; missing/unparseable values are omitted, as in
Amundi/BlackRock. `as_of_date` is the `dateiso` date (`YYYY-MM-DD`,
`null` if unparseable).

**Single-element normalization.**
`holdings` is `[{"name": <canonical coin>, "weight_pct": 100.0}]`,
`num_holdings` is 1, `top_10_weight_pct` is 100.0, and `countries`/`sectors`
are `[]`. Identity minimal by necessity: `product_id` is the ISIN, `name`,
`ticker` and `url` are `null` (the file has none, and a coin symbol would
be mistaken for an exchange ticker in `/catalog`), `language` is forced to
`"en"`. `characteristics` is a fixed object: `underlying` (canonical coin)
and `product_type` (`"ETC"`) set, `ter`, `aum`, `inception_date`,
`domicile`, `currency`, `benchmark` and `replication_method` `null`.
`composition` mirrors the other providers: `null` unless
`composition=true`, then the single holding.

**Error split: bad caller input vs bad upstream document.**
ISIN format and unknown `crypto` → `InvalidISINError` (400). A canonical
coin absent from a well-formed document → `ETFNotFoundError` (404). A
non-object document or a non-object coin entry → `UpstreamError` (502).
Timeout → `504`, other HTTP/network failures → `502`, saturated queue →
`503`; no new exception handlers are needed.

**Client/service/store mirror the existing providers.**
`bitwiseinvestments_client.py` copies the Amundi/BlackRock structure:
`_get_json` (gzip-aware, certifi/`BITWISEINVESTMENTS_CA_BUNDLE`, per-call
`BITWISEINVESTMENTS_API_TIMEOUT` default 30), in-memory cache keyed
`(isin, canonical_crypto, "en")` always storing the full composition, and
`get_product_with_meta(isin, crypto, ...)` / `select_composition` with the
same signatures. `api_service.get_bitwiseinvestments` copies `get_amundi`
(DB snapshot → in-memory → live, lock source `"bitwiseinvestments"`, shared
semaphore, best-effort store). Because the caller chooses `crypto`, the
snapshot key must include it: `bitwiseinvestments_snapshots` has primary
key `(isin, crypto, language)` with `language` always `"en"`;
`postgres_store` gains `store_bitwiseinvestments_snapshot` /
`get_bitwiseinvestments_snapshot` and one `UNION ALL` branch in
`_CATALOG_SQL`. The route in `api.py` uses the shared `_data_response`
helper. The per-key lock stays `(source, isin, language)` (shared across
cryptos for one ISIN): it only serializes, never conflates documents.

## Risks / Trade-offs

- [The upstream file is frozen at 2023-02-09 and may never update again] →
  `as_of_date` exposes the file date on every response; fixtures pin the
  current shape. Consumers must not treat the performance as current.
- [Undocumented static file moves or changes keys] → coin missing from a
  well-formed document maps to 404 and malformed documents to 502, keeping
  failures legible instead of serving wrong data.
- [Caller can pair any ISIN with any crypto] → wrong performance is served
  silently. Accepted by design for v1 (no catalog to maintain); the spec
  states the contract explicitly so clients pass matching pairs.
- [`date` cache-buster is ignored by the server, so CDNs may cache the
  file regardless] → the in-memory and PostgreSQL TTLs govern freshness on
  our side; the file content only changes when Bitwise republishes it.
- [New `bitwiseinvestments_snapshots` table must exist before deploy] →
  `db/schema.sql` is re-runnable (`IF NOT EXISTS`); without it the endpoint
  still serves live data (best-effort persistence), only DB caching is off.

## Migration Plan

1. Apply `db/schema.sql` to the database (adds
   `bitwiseinvestments_snapshots`; no-op for existing tables).
2. Deploy the code; verify `GET /bitwiseinvestments/DE000A27Z304?crypto=BTC`
   and `?crypto=Bitcoin` return the same document, an unknown `crypto`
   returns `400`, a malformed ISIN returns `400`, and `GET /catalog` /
   `/health` list `"bitwiseinvestments"`.
3. Rollback: revert the code deploy. The new table is harmless if left
   behind; no existing data or routes change.

## Open Questions

- Should a follow-up add an ISIN→crypto catalog (and then drop or validate
  `crypto`) or current per-ETP performance from the product pages? Out of
  v1 scope; the response shape leaves room (`characteristics` keys are
  already stable, currently `null`).
- Is `POL` the right canonical symbol to accept alongside legacy `MATIC`
  for Polygon? Both are accepted as aliases in v1; output never emits a
  coin symbol, so the choice has no visible effect.
