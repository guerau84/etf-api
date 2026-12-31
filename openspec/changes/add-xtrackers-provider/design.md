# Design

## Context

The API has three providers following one pattern (see `amundi-etf-data` and
`blackrock-etf-data` specs): a stdlib-only client module (`amundi_client.py`,
`blackrock_client.py`) that normalizes an undocumented issuer API into a
stable shape with typed errors reusing `JustETFScraper_modern.ETFError`
subclasses, an in-memory TTL cache per client, a cache-first `api_service`
(PostgreSQL snapshot → in-memory → live, per-key lock, shared semaphore), and
a thin FastAPI route. Persistence is one JSONB snapshot table per provider
(`amundi_snapshots`, `blackrock_snapshots` in `db/schema.sql`, applied
manually; the API never creates tables).

Verified upstream behavior of `etf.deutsche-am.com/etfdata/export/{locale}/
excel/product/constituent/{isin}` (live probes, Dec 2026):

- `LU0274208692` returns `200` with an `.xlsx` workbook (~36 KB) whose only
  sheet is named by date (e.g. `2026-12-31`). Row 1 is empty in the used
  range, row 2 holds a long legal disclaimer, row 4 is the header
  (`Name, ISIN, Country, Currency, Exchange, Type of Security, Rating,
  Primary Listing, Industry Classification, Weighting`, preceded by an
  unnamed rank column), and data rows follow (415 rows here). The last row
  uses `-` placeholders and a negligible weight (`2e-10`).
- `Weighting` values are fractions summing to 1.0 (largest
  `0.0843988395`); rows arrive in descending weight order. Country and
  industry values are localized per export locale.
- Unknown ISINs and valid non-Xtrackers ISINs (probed: a guessed Xtrackers
  ISIN and iShares `IE00B4L5Y983`) both return an HTML error page with
  HTTP 500 — there is no upstream 404 distinction for this endpoint.
- Locale pairs that work: `GBR/ENG`, `ESP/SPA`, `ITA/ITA`, `DEU/DEU`
  (only the country/industry/security-type labels change). `ESP/ENG`
  returns HTTP 500 and `USA/ENG` HTTP 404.
- The workbook contains no fund name, ticker, TER, AUM or performance.
- pandas/openpyxl are not currently installed or declared anywhere.

## Goals / Non-Goals

**Goals:**

- Add Xtrackers as a fourth provider at `GET /xtrackers/{isin}` reusing the
  established client/service/store pattern end to end, including `/catalog`
  and `/health` integration.
- Parse the constituent workbook with pandas (`read_excel`, `openpyxl`
  engine) from in-memory bytes, normalizing weights/countries/sectors the
  same way the other providers do.
- Support the four verified export locales through the `language` parameter
  with the API's usual resolution rules (explicit → `Accept-Language` →
  `en`).

**Non-Goals:**

- No fund identity beyond the ISIN (name/ticker/URL `null`,
  `characteristics`/`performance` `{}` — no second Xtrackers endpoint is
  probed in v1), no ticker resolution, no locales beyond the four verified
  pairs.

## Decisions

**Download bytes with `urllib`, then parse with pandas from `BytesIO`.**
The client mirrors the other providers' HTTP layer (`_get_bytes` with
browser headers, certifi/`XTRACKERS_CA_BUNDLE`, per-call
`XTRACKERS_API_TIMEOUT` default 30, gzip-aware) and hands the bytes to
`pandas.read_excel`. Alternatives considered: `pd.read_excel(url)`
directly (rejected: no control over timeout/TLS certifi, no content
sniffing for the HTML error page, and harder to mock network-free) and
parsing the `.xlsx` zip/XML with stdlib or openpyxl alone (rejected: the
change explicitly adopts pandas; the download-then-parse split keeps the
typed-error and test-mocking behaviour of the existing clients).

**Explicit `engine="openpyxl"` and first-sheet reads.** Per current pandas
docs (Context7), the default `.xlsx` engine changes from `openpyxl` to
`calamine` in pandas 3.1, so the engine is pinned explicitly. The sheet
index (`sheet_name=0`) is used because the sheet *name* is the as-of date
and changes daily; the sheet name is captured (first sheet name) and
exposed as `as_of_date` when it parses as an ISO date, else `null`.
`ExcelFile.parse()` is avoided (deprecated in pandas 3.1); `read_excel`
with `sheet_name=None`/index is used instead. Alternatives considered:
hardcoding the sheet name (impossible — it is a date) and reading all
sheets (needless — workbooks carry one sheet).

**Locate the header row instead of fixing `header=3`.**
The workbook is read with `header=None`, the row containing `ISIN` and
`Weighting` is promoted to column names, rows above it (disclaimer) are
dropped, and the unnamed rank column is discarded. This tolerates DWS
moving the disclaimer block; a fixed `header=3` is simpler but breaks
silently into garbage columns if the preamble changes. Cost is negligible
at these file sizes.

**HTML error page → `404`; malformed workbook → `502`.**
Because unknown and foreign ISINs both answer an HTML page (HTTP 500),
any non-`.xlsx` body (not starting with the zip `PK` magic, whatever the
HTTP status) maps to `ETFNotFoundError`. A body that *is* a workbook but
fails to parse or lacks the header/`Weighting` column maps to
`UpstreamError`, following the "empty = unknown, malformed = 502" rule
used for Invesco. Timeouts/network failures keep the existing
`504`/`502` mapping from the shared urllib pattern. Trade-off: a genuine
DWS outage serving the same HTML page is masked as `404` — accepted,
because the alternative (treating 500 as `502`) would break the not-found
contract for every unknown ISIN.

**Locale mapping with canonical-language keys.**
A constant maps primary subtags to export locales
(`en→GBR/ENG`, `es→ESP/SPA`, `it→ITA/ITA`, `de→DEU/DEU`); the client
normalizes `language` to its primary subtag, raises
`UnsupportedLanguageError` for anything else, and uses the canonical
language everywhere (upstream locale, cache key, DB key, response
`language`) so `en-US` and `en` share one snapshot. The route generalizes
`_resolve_language` with a supported-set parameter: explicit `?language=`
wins and is validated (→ existing `400` handler), otherwise the first
supported `Accept-Language` tag wins, falling back to `en` — so an
unsupported header never errors the request. Alternatives considered:
forcing one locale like BlackRock (`en`) or Invesco (`es`) (rejected per
the confirmed option 2: the four locales are verified and cheap), and
validating only in the route (rejected: the client already owns
validation for the other providers and must be safe standalone).

**Normalization follows BlackRock's aggregation rules.**
`Weighting` fractions are multiplied by 100 and rounded to two decimals;
positions are sorted by weight descending regardless of file order;
`top_10_weight_pct` sums the ten largest raw fractions before conversion;
countries/sectors aggregate raw fractions per name (top 5) before
conversion. Text values go through the usual `_text` helper (`-`/empty →
`null`); localized labels are published as-is (including `desconocido`
for the placeholder last row). `holdings` positions carry
`name/isin/weight_pct/sector/country/currency` like BlackRock;
`composition` adds `exchange/rating/primary_listing/security_type` from
the remaining columns. Identity stays `null`/`{}` (see Non-Goals).

**Client/service/store mirror the existing providers.**
`xtrackers_client.py` copies the Amundi/BlackRock structure: in-memory
cache keyed `(isin, canonical_language)` always storing the full
composition, and `get_product_with_meta`/`select_composition` with the
same signatures. `api_service.get_xtrackers` copies `get_amundi` (lock
source `"xtrackers"`, shared semaphore, best-effort store) after
normalizing/validating the language. `postgres_store` gains
`store_xtrackers_snapshot`/`get_xtrackers_snapshot` copies and one
`UNION ALL` branch in `_CATALOG_SQL`; `db/schema.sql` gains the
`xtrackers_snapshots` table and index. The route in `api.py` uses the
shared `_data_response` helper. pandas is imported inside the parsing
helper (not at module top) so a broken pandas install cannot take down
the whole API on import — the other routes keep serving.

**Dependencies declared in `requirements.txt`.**
`pandas` and `openpyxl` are added with `>=` minimums following the
project's style (exact floors pinned during implementation against the
venv's Python). Tests generate the fixture workbook in memory with
openpyxl (transitively present via the runtime dependency), mirroring the
disclaimer/header/data layout, and mock `urlopen` to return its bytes —
no network and no committed binary fixture.

## Risks / Trade-offs

- [Undocumented export endpoint changes shape, preamble or locales] →
  Header-row location tolerates preamble moves; missing header → legible
  `502`; fixtures trimmed from the live layout pin the current shape.
- [HTML 500 ambiguity: genuine outage masked as `404`] → Accepted (see
  error-mapping decision); revisit if DWS error pages ever distinguish
  "unknown product" from outages.
- [New heavy dependencies (pandas pulls numpy et al.) vs the current
  stdlib-only clients] → Explicitly accepted by the change; lazy import
  inside the client limits blast radius, and the shared semaphore bounds
  concurrent parses (files are ~36 KB–a few hundred KB).
- [Sheet-name date format changes] → `as_of_date` falls back to `null`;
  holdings data is unaffected.
- [New `xtrackers_snapshots` table must exist before deploy] →
  `db/schema.sql` is re-runnable (`IF NOT EXISTS`); without it the
  endpoint still serves live data (best-effort persistence), only
  DB-layer caching is off.

## Migration Plan

1. Apply `db/schema.sql` to the database (adds `xtrackers_snapshots`;
   no-op for existing tables).
2. Deploy the code (including the new `pandas`/`openpyxl` dependencies);
   verify `GET /xtrackers/LU0274208692`, `?language=es`,
   `?composition=true`, an unknown ISIN → `404`, `GET /catalog` and
   `/health`.
3. Rollback: revert the code deploy and uninstall nothing. The new table
   is harmless if left behind; no existing data or routes change.

## Open Questions

- Should a follow-up probe a second Xtrackers endpoint for product data
  (name, TER, AUM, performance) to fill the currently `null`/`{}`
  identity and characteristics? Out of v1 scope; the spec leaves room
  because the stable shape already carries those keys.
