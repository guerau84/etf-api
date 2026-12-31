# **Python-Just-ETF-Scraper**
This program is a web scraper for the JustETF website, developed in Python. <br>
It downloads the HTML page of a selected ETF using its ISIN and then parses it to extract key data. <br>
The program is entirely open-source and can be used to implement APIs, however, it is not highly time-efficient, and the execution time may vary due to several factors, the time required to collect all the data ranges from 1 to 5 seconds.
The program was originally written with the intention of transforming it into a Telegram bot in the future. <br>
There are two versions of the software: one in Italian and one in English. Only these two languages are currently supported. However, the program is designed in a way that allows easy adaptation to other languages, to do so, simply modify the parsing strings accordingly.

## Recommendations 
- Ensure that Python v3.12.7 or higher is installed for optimal performance.
- When implementing, use individual data-handling functions instead of the "scraper" function to improve execution time.

## Currently supported features
- Downloading the HTML file with the correct data from JustETF
- Parsing the HTML and extracting all relevant data for a given ETF’s ISIN
- Support for both English and Italian pages, with customized output for each language
- Structured data access via `getDataDict()` (dict / JSON-serializable)
- Optional persistence of each scrape on an external **PostgreSQL** database (Aiven.io)
- Public JSON **HTTP API** (FastAPI) with caching, CORS and rate limiting
- Additional Amundi ETF provider exposed at `GET /amundi/{isin}`
- BlackRock/iShares ETF provider exposed at `GET /blackrock/{identifier}` (ISIN or ticker, US and EMEA)
- Invesco ETF/ETC provider exposed at `GET /invesco/{isin}` (ES account, ETFs and physical ETCs)
- J.P. Morgan ETF provider exposed at `GET /jpmorgan/{isin}` (UCITS ETFs, multiple verified locales)
- Xtrackers (DWS) ETF provider exposed at `GET /xtrackers/{isin}` (constituent .xlsx downloads, multiple locales)
- WisdomTree ETF provider exposed at `GET /wisdomtree/{isin}` (closed 14-ISIN catalog, calendar-year performance, best-effort holdings)
- Bitwise Investments crypto ETC provider exposed at `GET /bitwiseinvestments/{isin}?crypto=...` (single-coin ETCs, etc_info.json performance)

## Issues
- Unfortunately, it's not possible to determine if an ISIN exists or not. If the ISIN does not exist, the program will encounter a general error.
- It is not possible, at the moment, to search for a product without knowing the ISIN (it’s impossible to search using only the ticker).

## How to use the plug-in
- Create a new folder in the path you like
- Open the terminal and navigate to the path with the command `cd`
- Use the command `git clone https://github.com/Quadra-Ryo/Python-JustETF-Scraper-API`
- Write as a first string on your code `from JustETFScraper_modern import *` to import the functions
- Use the functions as you like

## Structured data: `getDataDict(isin, language)`
While `scrape()` keeps returning the formatted string (backward compatible),
`getDataDict(isin, language)` returns clean, structured data:

```python
from JustETFScraper_modern import getDataDict
import json

data = getDataDict("IE00B4L5Y983", "en")
print(json.dumps(data, indent=2, ensure_ascii=False))
```

```json
{
  "isin": "IE00B4L5Y983",
  "language": "en",
  "name": "iShares Core MSCI World UCITS ETF USD (Acc)",
  "ticker": "IWDA",
  "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00B4L5Y983#overview",
  "num_holdings": 1249,
  "top_10_weight_pct": 27.78,
  "holdings":  [{"name": "NVIDIA Corp.", "weight_pct": 5.79}, ...],
  "countries": [{"name": "United States", "weight_pct": 70.81}, ...],
  "sectors":   [{"name": "Technology", "weight_pct": 37.77}, ...],
  "general": {"index": "MSCI World", "ter": "0.20% p.a.", ...},
  "scraped_at": "2026-11-07T10:00:00Z"
}
```

Normalization rules:
- Percentages (`"5.79%"`, Italian `"5,79%"`) → `float`; `num_holdings` → `int`
- `general` keys use `snake_case`; missing values are `None` (not `"-"`)
- Returns `-1` for unsupported language, bad ISIN format or non-existent ISIN
  (same error contract as `scrape()`)

For programmatic use, `get_data(isin, language, max_age=None)` is the typed
core: instead of `-1` it raises `InvalidISINError`,
`UnsupportedLanguageError`, `ETFNotFoundError`, `UpstreamTimeoutError` or
`UpstreamError` (all subclasses of `ETFError`). `getDataDict()` is a thin
wrapper around it and keeps the old `-1` contract.

## Persistence on PostgreSQL (Aiven.io)
Scraped data can be stored on a managed [PostgreSQL](https://www.postgresql.org) database. The recommended provider is [Aiven.io](https://aiven.io), which offers a free PostgreSQL plan. The store uses `psycopg` 3 with a thread-safe connection pool and keeps the same best-effort contract as before.

### Setup
1. Create a **PostgreSQL** service in the [Aiven console](https://console.aiven.io) (the free plan is enough).
2. Copy the **Service URI** from the service overview.
3. Set the credentials - either copy `.env.example` to `.env` at the project root and fill it in (recommended; `postgres_store` picks it up automatically on import), or export the variables directly. Real environment variables always win over `.env` values, and `.env` is git-ignored, so credentials are never committed:
   ```bash
   cp .env.example .env
   # then edit .env:
   #   DATABASE_URL=postgres://avnadmin:<password>@<service>-<project>.aivencloud.com:<port>/defaultdb?sslmode=require
   ```
   ```bash
   # or without a .env file:
   set DATABASE_URL=postgres://avnadmin:<password>@...   # Windows cmd
   # (PowerShell: $env:DATABASE_URL=... / bash: export DATABASE_URL=...)
   ```
4. If the Aiven **allowed IP addresses** list is enabled, add the egress IP of the server running the API. Otherwise leave public access enabled.
5. TLS is enforced automatically: `sslmode=require` is added when the URI does not specify one. For strict checks set `PGSSLMODE=verify-full` and `PGSSLROOTCERT=./ca.pem` (the CA certificate downloaded from Aiven).
6. Create the tables by applying [`db/schema.sql`](db/schema.sql). The API never creates tables or indexes itself, so this must run before the first deploy (re-running it later is safe: every statement uses `IF NOT EXISTS`):
   ```bash
   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/schema.sql
   # PowerShell: psql $env:DATABASE_URL -v ON_ERROR_STOP=1 -f db/schema.sql
   ```
   Without this step the API still runs, but persistence stays disabled (warnings in the log) and data is served live without caching.

The standard libpq variables (`PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`, `PGDATABASE`) can be used instead of `DATABASE_URL`.

### Usage
```python
import postgres_store

postgres_store.store_etf(data)          # upsert one scrape (data = getDataDict output)
postgres_store.get_etf("IE00B4L5Y983", "en")  # read the latest snapshot back
postgres_store.store_amundi_snapshot(data)    # upsert one normalized Amundi document
postgres_store.get_amundi_snapshot("LU1681043599", "en")  # read it back
postgres_store.store_blackrock_snapshot(data)  # upsert one normalized BlackRock document
postgres_store.get_blackrock_snapshot("IE00B4L5Y983", "en")  # read it back
postgres_store.store_invesco_snapshot(data)    # upsert one normalized Invesco document
postgres_store.get_invesco_snapshot("IE00BFZXGZ54", "es")  # read it back
postgres_store.store_jpmorgan_snapshot(data)   # upsert one normalized J.P. Morgan document
postgres_store.get_jpmorgan_snapshot("IE00BJRCLL96", "es")  # read it back
postgres_store.store_xtrackers_snapshot(data)  # upsert one normalized Xtrackers document
postgres_store.get_xtrackers_snapshot("LU0274208692", "en")  # read it back
postgres_store.store_wisdomtree_snapshot(data)  # upsert one normalized WisdomTree document
postgres_store.get_wisdomtree_snapshot("IE00BZ56RN96", "en")  # read it back
postgres_store.store_bitwiseinvestments_snapshot(data)  # upsert one normalized Bitwise document
postgres_store.get_bitwiseinvestments_snapshot("DE000A27Z304", "Bitcoin", "en")  # read it back
postgres_store.history("IE00B4L5Y983")         # all stored scrapes (trend analysis)
postgres_store.close_pool()             # close the pool on shutdown
```

Every scrape performs one transaction: an upsert into `etfs` (primary key
`(isin, language)`), delete-then-insert of the holdings/countries/sectors rows,
and an append to `scrape_history`. End-to-end demo:
`python src/store_example.py [ISIN] [language]`.
When the credentials are missing the store functions skip gracefully with a
warning instead of crashing.

`scraped_at` is stored as `TIMESTAMPTZ` and converted to/from ISO-8601 `...Z`
at the store boundary, so the JSON response shape does not change.

### Tables
| Table | Content | Key |
|-------|---------|-----|
| `etfs` | one snapshot per ISIN+language | `(isin, language)` |
| `etf_holdings` | top 10 holdings, ranked | `(isin, language, rank)` |
| `etf_countries` | top 5 countries, ranked | `(isin, language, rank)` |
| `etf_sectors` | top 5 sectors, ranked | `(isin, language, rank)` |
| `scrape_history` | one row per scrape | `id` (uuid4 hex) |
| `amundi_snapshots` | one normalized Amundi document per ISIN+language | `(isin, language)` |
| `blackrock_snapshots` | one normalized BlackRock/iShares document per ISIN+language | `(isin, language)` |
| `invesco_snapshots` | one normalized Invesco document per ISIN+language | `(isin, language)` |
| `jpmorgan_snapshots` | one normalized J.P. Morgan document per ISIN+language | `(isin, language)` |
| `xtrackers_snapshots` | one normalized Xtrackers document per ISIN+language | `(isin, language)` |
| `wisdomtree_snapshots` | one normalized WisdomTree document per ISIN+language | `(isin, language)` |
| `bitwiseinvestments_snapshots` | one normalized Bitwise Investments document per ISIN+crypto+language | `(isin, crypto, language)` |


## HTTP API (FastAPI)
The scraper can be exposed as a public JSON HTTP API. The API is a thin
FastAPI layer on top of the existing scraper and PostgreSQL store; the scraper
itself stays dependency-free.

### Install and run
```bash
pip install -r requirements.txt
uvicorn api:app --app-dir src --host 0.0.0.0 --port 8000

# development (auto-reload):
uvicorn api:app --app-dir src --reload
```

- Swagger UI: `http://localhost:8000/docs`
- ReDoc: `http://localhost:8000/redoc`
- OpenAPI schema: `http://localhost:8000/openapi.json`

### Endpoints
| Method | Route | Description |
|--------|-------|-------------|
| GET | `/` | Service info + link to `/docs` |
| GET | `/health` | `{status, database_configured, database, cache_ttl, sources, amundi_timeout, blackrock_timeout, invesco_timeout, jpmorgan_timeout, xtrackers_timeout, wisdomtree_timeout, bitwiseinvestments_timeout, version}` |
| GET | `/languages` | `{"languages":["en","it"],"default":"en"}` |
| GET | `/etf/{isin}` | Structured ETF data (same shape as `getDataDict()`) |
| GET | `/etf/{isin}/history` | Scrape history from PostgreSQL (newest first) |
| GET | `/etfs/count` | Number of ETFs published by the JustETF screener (`en`/`it`) |
| GET | `/etfs/popular` | Popular ETFs from the JustETF home page (`en`/`it`) |
| GET | `/catalog` | Deduplicated catalog of stored ETFs (`{count, etfs}`, optional `q` filter) |
| GET | `/amundi/{isin}` | Structured ETF data from Amundi |
| GET | `/blackrock/{identifier}` | Structured ETF data from BlackRock/iShares (ISIN or ticker) |
| GET | `/invesco/{isin}` | Structured ETF/ETC data from Invesco |
| GET | `/jpmorgan/{isin}` | Structured ETF data from J.P. Morgan Asset Management |
| GET | `/xtrackers/{isin}` | Structured ETF constituent data from Xtrackers (DWS) |
| GET | `/wisdomtree/{isin}` | Structured ETF data from WisdomTree (closed catalog) |
| GET | `/bitwiseinvestments/{isin}` | Structured crypto ETC data from Bitwise Investments (`crypto` required) |

`/etf/{isin}` query parameters:

| Parameter | Meaning |
|-----------|---------|
| `language` | `en` or `it`; falls back to `Accept-Language`, then `en` |
| `fresh` | `true` bypasses both the PostgreSQL snapshot and the in-memory cache |
| `max_age` | Per-request TTL override in seconds (`0`–`86400`) |

### JustETF examples
```bash
curl -s "http://localhost:8000/etf/IE00B4L5Y983?language=en" | jq
curl -s -i "http://localhost:8000/etf/IE00B4L5Y983?fresh=true"
curl -s "http://localhost:8000/etf/IE00B4L5Y983/history?language=en" | jq
```

Successful `/etf/{isin}` responses carry metadata headers:

| Header | Meaning |
|--------|---------|
| `X-Data-Source` | `cache` (PostgreSQL or in-memory) or `scrape` (live JustETF) |
| `X-Cached-At` | ISO-8601 snapshot timestamp (cache hits) |
| `Cache-Control` | `public, max-age=<remaining TTL>` |
| `Access-Control-Expose-Headers` | Exposes `X-Data-Source` and `X-Cached-At` to browsers |

### Popular ETFs: `GET /etfs/popular`
Returns the "Popular ETFs and stocks" table of the JustETF home page as
structured data (the ETF table only; the twin stocks table is ignored). It
accepts the same `language`, `fresh` and `max_age` parameters and emits the
same metadata headers as `/etf/{isin}`. The list is cached in memory per
language (no PostgreSQL persistence in v1). Only `en` and `it` are supported:
`es` (or any other language) returns `400`.

```bash
curl -s "http://localhost:8000/etfs/popular?language=en" | jq
```

```json
{
  "language": "en",
  "source_url": "https://www.justetf.com/en/",
  "scraped_at": "2026-12-23T10:00:00Z",
  "count": 5,
  "etfs": [
    {
      "rank": 1,
      "isin": "IE00B4L5Y983",
      "name": "iShares Core MSCI World UCITS ETF USD (Acc)",
      "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00B4L5Y983#overview",
      "fund_size_m_eur": 131982,
      "ter_pct": 0.2,
      "return_1y_pct": 17.06
    },
    {
      "rank": 2,
      "isin": "IE00B5BMR087",
      "name": "iShares Core S&P 500 UCITS ETF USD (Acc)",
      "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00B5BMR087#overview",
      "fund_size_m_eur": 144207,
      "ter_pct": 0.07,
      "return_1y_pct": 17.59
    },
    {
      "rank": 3,
      "isin": "IE00BK5BQT80",
      "name": "Vanguard FTSE All-World UCITS ETF (USD) Accumulating",
      "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00BK5BQT80#overview",
      "fund_size_m_eur": 61557,
      "ter_pct": 0.14,
      "return_1y_pct": 17.1
    },
    {
      "rank": 4,
      "isin": "IE00B579F325",
      "name": "Invesco Physical Gold ETC",
      "url": "https://www.justetf.com/en/etf-profile.html?isin=IE00B579F325#overview",
      "fund_size_m_eur": 23898,
      "ter_pct": 0.12,
      "return_1y_pct": -10.83
    },
    {
      "rank": 5,
      "isin": "DE000A27Z304",
      "name": "Bitwise Physical Bitcoin ETP",
      "url": "https://www.justetf.com/en/etf-profile.html?isin=DE000A27Z304#overview",
      "fund_size_m_eur": 455,
      "ter_pct": 2.0,
      "return_1y_pct": -45.74
    }
  ]
}
```

`rank` follows the order published by JustETF (never reordered by fund size)
and `fund_size_m_eur` is the published amount in millions of euros. Numeric
cells are interpreted according to `language` (`en`: `131,982` / `0.20%`;
`it`: `131.982` / `0,20%`) and become `null` when the published cell is empty
or a placeholder such as `-`.

### Screener ETF count: `GET /etfs/count`
Returns the total number of ETFs published by the JustETF screener
("Filtered results") for the requested language edition. It scrapes the
canonical screener URL `https://www.justetf.com/{language}/search.html?ls=any&search=ETFS&spc=all`
and accepts the same `language`, `fresh` and `max_age` parameters and emits
the same metadata headers as `/etfs/popular`. The count is cached in memory
per language (no PostgreSQL persistence in v1). Only `en` and `it` are
supported: `es` (or any other language) returns `400`.

The count is **per language edition** — the English and Italian screeners can
publish different totals — and is **distinct from `/catalog`**, which reports
only the ETFs already stored in PostgreSQL.

```bash
curl -s "http://localhost:8000/etfs/count?language=en" | jq
```

```json
{
  "language": "en",
  "source_url": "https://www.justetf.com/en/search.html?ls=any&search=ETFS&spc=all",
  "scraped_at": "2026-12-26T10:00:00Z",
  "count": 4338
}
```

### Amundi endpoint

`GET /amundi/{isin}` retrieves the same kind of information directly from
Amundi's ETF API. It is independent from `/etf/{isin}`; a failure on one source
never affects the other.

| Parameter | Meaning |
|-----------|---------|
| `language` | Selects the `investment_objective` text (for example `en`, `it`, `en-uk`); falls back to `Accept-Language`, then `en` |
| `fresh` | `true` bypasses both the PostgreSQL snapshot and the in-memory cache |
| `max_age` | Per-request TTL override in seconds (`0`–`86400`) |
| `composition` | `true` includes the full Amundi position list; the default is `null` |

```bash
curl -s "http://localhost:8000/amundi/LU1681043599?language=en" | jq
curl -s "http://localhost:8000/amundi/LU1681043599?composition=true" | jq
curl -s -i "http://localhost:8000/amundi/LU1681043599?fresh=true"
```

The response contains `isin`, `product_id`, `name`, `ticker`, `url`,
`language`, `investment_objective`, `characteristics`, `num_holdings`,
`top_10_weight_pct`, `holdings`, `countries`, `sectors`, `fund_holdings`,
`fund_countries`, `fund_sectors`, `performance`, `composition` and
`scraped_at`. Weights are percentages rounded to two decimals.

For a synthetic (swap-based) ETF Amundi returns two different compositions:

- `holdings`, `countries`, `sectors` and `top_10_weight_pct` come from the
  **index** breakdown (`INDEX_*`), so they are comparable with the JustETF
  endpoint.
- `fund_holdings`, `fund_countries` and `fund_sectors` come from the **fund**
  breakdown (`FUND_*`), which reflects the swap basket actually held.

Both are returned; neither overwrites the other. `composition=true` adds the
full instrument list with date, type, ISIN, name, weight, currency, sector,
country and country of risk.

The Amundi endpoint uses the same metadata headers, cache-first strategy,
per-key locking and shared upstream concurrency budget as `/etf/{isin}`.

### BlackRock / iShares endpoint

`GET /blackrock/{identifier}` retrieves ETF data directly from BlackRock/
iShares. It is independent from `/etf/{isin}` and `/amundi/{isin}`; a failure
on one source never affects the others. The `{identifier}` is an ISIN or a
ticker.

**Identifier and `region` semantics**

- **ISIN starting with `US`** (e.g. `US4642872000` / `IVV`) resolves against
  the US catalog first, then falls back to EMEA.
- **Any other ISIN** (e.g. `IE00B4L5Y983` / `SWDA`) resolves against the EMEA
  catalog first, then falls back to the US catalog.
- **Ticker** is searched in both catalogs. If the ticker exists in both and
  `region` is omitted, the endpoint returns `400` asking for an ISIN or a
  `region`. Pass `?region=us` or `?region=emea` to restrict the lookup.
- `source_region` in the response (`us` or `emea`) is the catalog the product
  was resolved from. It is **not** the fund's geographic focus; that is
  `characteristics.investment_region` (from iShares' `aladdinRegion`).

| Parameter | Meaning |
|-----------|---------|
| `region` | `us` or `emea`; restricts ticker/ISIN resolution to that catalog first (see semantics above) |
| `language` | Accepted for consistency; responses are always English (`language: "en"`) because only the English catalogs are used |
| `fresh` | `true` bypasses both the PostgreSQL snapshot and the in-memory cache |
| `max_age` | Per-request TTL override in seconds (`0`–`86400`) |
| `composition` | `true` includes the full iShares position list; the default is `null` |

```bash
curl -s "http://localhost:8000/blackrock/US4642872000" | jq
curl -s "http://localhost:8000/blackrock/IE00B4L5Y983" | jq
curl -s "http://localhost:8000/blackrock/SWDA?region=emea" | jq
curl -s "http://localhost:8000/blackrock/IE00B4L5Y983?composition=true" | jq
curl -s -i "http://localhost:8000/blackrock/IE00B4L5Y983?fresh=true"
```

The response contains `isin`, `product_id`, `source_region`, `name`,
`ticker`, `url`, `language`, `as_of_date`, `characteristics`
(`ter`, `aum`, `inception_date`, `asset_class`, `sub_asset_class`,
`investment_region`, `country`, `market_type`, `investment_style`,
`currency`, `domicile`, `product_type`, `benchmark`; missing values are
`null`), `num_holdings`, `top_10_weight_pct`, `holdings` (top ten),
`countries` and `sectors` (top five aggregated from the full list),
`performance` (`nav_annualized_pct` for 1/3/5/10y plus `ytd_pct`, missing
metrics omitted), `composition` and `scraped_at`. Weights are the
percentages exactly as published by iShares (no rescaling), rounded to two
decimals.

The two multi-megabyte product catalogs are cached in memory per region
(`BLACKROCK_CATALOG_TTL`, default 6 hours) and are never downloaded per
request; a failed refresh keeps serving the previously cached catalog. The
endpoint uses the same metadata headers (`X-Data-Source`, `X-Cached-At`,
`Cache-Control`), cache-first strategy, best-effort persistence in
`blackrock_snapshots`, per-key locking (`("blackrock", isin, language)`) and
shared upstream concurrency budget as the other providers.

### Invesco endpoint

`GET /invesco/{isin}` retrieves ETF and physical ETC data directly from
Invesco's internal JSON API (`dng-api.invesco.com`, the `es_ES` account). It
is independent from `/etf/{isin}`, `/amundi/{isin}` and
`/blackrock/{identifier}`; a failure on one source never affects the others.
The `{isin}` must be a 12-character ISIN.

**Product routing by share-class type**

The endpoint first resolves the share-class root document, then routes on
`account.productType`:

- **ETF** → holdings come from the index holdings endpoint
  (`holdings/index`). Weights are percentages exactly as published by
  Invesco (no rescaling), rounded to two decimals. Security names have HTML
  entities decoded.
- **ETC** (e.g. Invesco Physical Gold ETC) → holdings come from the weighted
  fund holdings with the benchmark-composition breakdown
  (`weightedHoldings/fund?breakdown=benchmarkComposition&productCode=ETC&replicationMethod=Physical&assetType=Commodity`).
  Each entry maps to a position with `name` and `weight_pct`; `isin`, `cusip`,
  `sector`, `country` and `currency` are `null`.
- **Unknown ISIN** → Invesco answers `200 {}` on every endpoint; the API
  maps this to `404` without fetching holdings.

| Parameter | Meaning |
|-----------|---------|
| `language` | Accepted for consistency; responses are always Spanish (`language: "es"`) because only the `es_ES` account is used |
| `fresh` | `true` bypasses both the PostgreSQL snapshot and the in-memory cache |
| `max_age` | Per-request TTL override in seconds (`0`–`86400`) |
| `composition` | `true` includes the full Invesco position list; the default is `null` |

```bash
curl -s "http://localhost:8000/invesco/IE00BFZXGZ54" | jq
curl -s "http://localhost:8000/invesco/IE00B579F325" | jq
curl -s "http://localhost:8000/invesco/IE00BFZXGZ54?composition=true" | jq
curl -s -i "http://localhost:8000/invesco/IE00BFZXGZ54?fresh=true"
```

The response contains `isin`, `product_id` (the ISIN), `name`, `ticker`,
`url` (`null` in v1), `language` (`es`), `as_of_date`, `characteristics`,
`num_holdings`, `top_10_weight_pct`, `holdings` (top ten), `countries` and
`sectors` (top five, best-effort), `performance` (`{}` in v1), `composition`
and `scraped_at`.

`characteristics` includes `ter` (parsed from the fund management charge
percent string, e.g. `"0.3%"` → `0.3`), `aum` (`null` — Invesco does not
supply it on this plane), `benchmark`, `replication_method`,
`distribution_frequency`, `currency`, `currency_hedged`, `domicile`,
`inception_date`, `asset_class`, `management_style`, `investment_region`,
`fund_focus`, `product_type` and `sfdr_classification`; missing values are
`null`.

**Best-effort sector/country breakdowns.** For ETFs, `countries` and
`sectors` come from the `weightedHoldings/fund` breakdown calls
(`breakdown=country` / `breakdown=sector`) using the full invesco.com/es
query template. Names are humanized from Invesco's joined camelCase forms
(e.g. `UnitedStates` → `United States`, `Cashand/orDerivatives` →
`Cash and/or Derivatives`); negative values are kept as published. Any
failure (HTTP error, timeout, empty document) yields an empty list for that
field only — the endpoint still responds `200`. ETCs always return empty
`countries` and `sectors` without calling the breakdown endpoints.

The endpoint uses the same metadata headers (`X-Data-Source`, `X-Cached-At`,
`Cache-Control`), cache-first strategy, best-effort persistence in
`invesco_snapshots`, per-key locking (`("invesco", isin, "es")`) and shared
upstream concurrency budget as the other providers.

### J.P. Morgan endpoint

`GET /jpmorgan/{isin}` retrieves UCITS ETF data directly from J.P. Morgan
Asset Management's internal JSON API (`FundsMarketingHandler/product-data`).
It is independent from `/etf/{isin}`, `/amundi/{isin}`,
`/blackrock/{identifier}` and `/invesco/{isin}`; a failure on one source
never affects the others. The `{isin}` must be a 12-character ISIN.

**Single-GET provenance.** One upstream GET per cache miss returns the whole
document: identity, characteristics, full holdings list, sector/regional
breakdowns and performance. Holdings weights are percentages exactly as
published by J.P. Morgan (no rescaling), rounded to two decimals. The
`holdings` field contains the top ten positions; `composition=true` exposes
the full list.

**ETF-only scope.** Products whose `fundTypeCode` is not `N_ETF` (e.g. J.P.
Morgan Luxembourg mutual funds) are treated as not found (`404`). An empty
upstream document (`{"fundData":null}` or an all-null template) also maps to
`404`. Accepted limitation: some unknown/non-J.P.-Morgan ISINs make the
upstream answer HTTP 500 with an HTML error page, indistinguishable from a
real upstream failure, so they surface as `502`.

| Parameter | Meaning |
|-----------|---------|
| `language` | Verified locales: `es`, `en`, `de`, `fr`, `it`, `pt`; falls back to `Accept-Language`, then `es`. Unsupported languages are served as `es` |
| `fresh` | `true` bypasses both the PostgreSQL snapshot and the in-memory cache |
| `max_age` | Per-request TTL override in seconds (`0`–`86400`) |
| `composition` | `true` includes the full J.P. Morgan position list; the default is `null` |

```bash
curl -s "http://localhost:8000/jpmorgan/IE00BJRCLL96" | jq
curl -s "http://localhost:8000/jpmorgan/IE00BF59RW70" | jq
curl -s "http://localhost:8000/jpmorgan/IE00BJRCLL96?language=en" | jq
curl -s "http://localhost:8000/jpmorgan/IE00BJRCLL96?composition=true" | jq
curl -s -i "http://localhost:8000/jpmorgan/IE00BJRCLL96?fresh=true"
```

The response contains `isin`, `product_id` (the ISIN), `name`, `ticker`,
`url` (`null` in v1), `language` (the served language), `as_of_date`,
`characteristics`, `num_holdings`, `top_10_weight_pct`, `holdings` (top
ten), `countries` and `sectors` (top five, `Total` rows excluded),
`performance` (`nav_annualized_pct` for 1/3/5/10y plus `ytd_pct`, BlackRock
shape), `composition` and `scraped_at`.

`characteristics` includes `ter` (from `fees.totalExpenseRatio` with
`ongoingCharge` fallback), `aum`, `benchmark`, `replication_method`,
`distribution_frequency`, `currency`, `currency_hedged`, `domicile`,
`inception_date`, `asset_class`, `management_style`, `investment_region`,
`fund_focus`, `product_type` and `sfdr_classification`; missing values are
`null`.

The endpoint uses the same metadata headers (`X-Data-Source`, `X-Cached-At`,
`Cache-Control`), cache-first strategy, best-effort persistence in
`jpmorgan_snapshots`, per-key locking (`("jpmorgan", isin, language)`) and
shared upstream concurrency budget as the other providers.

### Xtrackers endpoint

`GET /xtrackers/{isin}` retrieves constituent (holdings) data directly from
Xtrackers (DWS). It is independent from `/etf/{isin}`, `/amundi/{isin}`,
`/blackrock/{identifier}`, `/invesco/{isin}` and `/jpmorgan/{isin}`; a failure
on one source never affects the others. The `{isin}` must be a 12-character
ISIN.

Xtrackers publishes its constituent list as an `.xlsx` download per ISIN at
`etf.deutsche-am.com/etfdata/export/{locale}/excel/product/constituent/{isin}`.
The API downloads the workbook, parses it with pandas (openpyxl engine) and
normalises the positions into the stable API shape. The workbook carries no
fund name, ticker, TER, AUM or performance, so `name`, `ticker` and `url` are
`null` and `characteristics`/`performance` are `{}` in v1.

**Locale mapping.** The `language` parameter maps by primary subtag to an
export locale: `en` → `GBR/ENG`, `es` → `ESP/SPA`, `it` → `ITA/ITA`, `de` →
`DEU/DEU`. Only the country/industry/security-type labels change per locale.
Without an explicit language, the first supported `Accept-Language` tag is
used, falling back to `en`; an explicitly requested unsupported language
returns `400`.

**Error mapping.** Xtrackers answers unknown or non-Xtrackers ISINs with an
HTML error page (HTTP 500), not an `.xlsx`; the API detects the non-workbook
body and maps it to `404`. A malformed workbook maps to `502` and timeouts to
`504`.

| Parameter | Meaning |
|-----------|---------|
| `language` | Verified locales: `en`, `es`, `it`, `de`; falls back to `Accept-Language`, then `en`. Explicit unsupported language returns `400` |
| `fresh` | `true` bypasses both the PostgreSQL snapshot and the in-memory cache |
| `max_age` | Per-request TTL override in seconds (`0`–`86400`) |
| `composition` | `true` includes the full Xtrackers position list; the default is `null` |

```bash
curl -s "http://localhost:8000/xtrackers/LU0274208692" | jq
curl -s "http://localhost:8000/xtrackers/LU0274208692?language=es" | jq
curl -s "http://localhost:8000/xtrackers/LU0274208692?composition=true" | jq
curl -s -i "http://localhost:8000/xtrackers/LU0274208692?fresh=true"
```

The response contains `isin`, `product_id` (the ISIN), `name` (`null` in v1),
`ticker` (`null`), `url` (`null`), `language` (the canonical language),
`as_of_date` (from the workbook sheet name), `characteristics` (`{}` in v1),
`num_holdings`, `top_10_weight_pct`, `holdings` (top ten), `countries` and
`sectors` (top five), `performance` (`{}` in v1), `composition` and
`scraped_at`.

Holdings positions carry `name`, `isin`, `weight_pct`, `sector`, `country` and
`currency`. Composition positions additionally include `exchange`, `rating`,
`primary_listing` and `security_type`. Weights are converted from fractions
to percentages (×100, rounded to two decimals) and sorted descending.

The endpoint uses the same metadata headers (`X-Data-Source`, `X-Cached-At`,
`Cache-Control`), cache-first strategy, best-effort persistence in
`xtrackers_snapshots`, per-key locking (`("xtrackers", isin, language)`) and
shared upstream concurrency budget as the other providers.

### WisdomTree endpoint

`GET /wisdomtree/{isin}` retrieves ETF data directly from WisdomTree. It is
independent from `/etf/{isin}`, `/amundi/{isin}`, `/blackrock/{identifier}`,
`/invesco/{isin}`, `/jpmorgan/{isin}` and `/xtrackers/{isin}`; a failure on
one source never affects the others. The `{isin}` must be a 12-character ISIN.

**Closed curated catalog.** The endpoint serves only the 14 ISINs in its
curated catalog, which maps each ISIN to the numeric WisdomTree fund id
required by the holdings endpoint. A well-formed ISIN outside the catalog
returns `404` without any upstream call, even if WisdomTree knows the product.

**Calendar-year performance.** Performance comes from
`dataspanapi.wisdomtree.com/funddetails/calendar_year_performance/?isin={isin}`.
Yearly rows are mapped into `performance.calendar_year_pct` (from `product`)
and `performance.benchmark_calendar_year_pct` (from `idxBmk`), keyed by the
four-digit year. Values are fractions multiplied by 100 and rounded to two
decimals. The latest row supplies `name`, `ticker` (exactly as published,
including exchange suffix) and `characteristics.benchmark`. An upstream `404`
or empty list yields `performance: {}` — two catalog funds launched in 2025
have no completed calendar year upstream yet and serve as identity shells
with `name`/`ticker` set to `null`.

**Best-effort holdings.** Holdings come from
`www.wisdomtree.com/api/fund-holdings/{id}` using the mapped numeric fund id.
This endpoint sits behind a Cloudflare bot challenge that blocks plain
server-side requests; any failure (Cloudflare `403`, HTTP error, timeout,
malformed payload) yields empty `holdings`/`composition` and `null` counters
without failing the request. When holdings are reachable, positions are
sorted by weight descending with `weight_pct` converted from fractions
(×100, rounded to two decimals). The payload supplies `securityName`,
`securityTicker`, `sectorName`/`descriptorA`, `figi` (not ISIN) and `dt`;
`country` and `currency` are `null`.

| Parameter | Meaning |
|-----------|---------|
| `language` | Accepted for consistency; responses are always English (`language: "en"`) |
| `fresh` | `true` bypasses both the PostgreSQL snapshot and the in-memory cache |
| `max_age` | Per-request TTL override in seconds (`0`–`86400`) |
| `composition` | `true` includes the full WisdomTree position list; the default is `null` |

```bash
curl -s "http://localhost:8000/wisdomtree/IE00BZ56RN96" | jq
curl -s "http://localhost:8000/wisdomtree/IE00BZ56RN96?composition=true" | jq
curl -s -i "http://localhost:8000/wisdomtree/IE00BZ56RN96?fresh=true"
```

The response contains `isin`, `product_id` (the numeric fund id as a string),
`name`, `ticker`, `url` (`null`), `language` (`en`), `as_of_date`,
`characteristics`, `num_holdings`, `top_10_weight_pct`, `holdings` (top ten),
`countries` (always `[]` in v1), `sectors` (always `[]` in v1), `performance`,
`composition` and `scraped_at`.

`characteristics` includes `ter`, `aum`, `benchmark`, `replication_method`,
`distribution_frequency`, `currency`, `currency_hedged`, `domicile`,
`inception_date`, `asset_class`, `management_style`, `investment_region`,
`fund_focus`, `product_type` and `sfdr_classification`; only `benchmark` is
populated (from the latest performance row), every other value is `null` in
v1.

The endpoint uses the same metadata headers (`X-Data-Source`, `X-Cached-At`,
`Cache-Control`), cache-first strategy, best-effort persistence in
`wisdomtree_snapshots`, per-key locking (`("wisdomtree", isin, "en")`) and
shared upstream concurrency budget as the other providers.

### Bitwise Investments endpoint

`GET /bitwiseinvestments/{isin}` retrieves crypto ETC/ETP data directly from
Bitwise Europe. It is independent from `/etf/{isin}`, `/amundi/{isin}`,
`/blackrock/{identifier}`, `/invesco/{isin}`, `/jpmorgan/{isin}`,
`/xtrackers/{isin}` and `/wisdomtree/{isin}`; a failure on one source never
affects the others. The `{isin}` must be a 12-character ISIN.

**Single-coin ETCs.** Bitwise publishes a single static JSON document at
`https://bitwiseinvestments.eu/etc_info.json` keyed by cryptocurrency name
(Bitcoin, Ethereum, ...). Each coin entry carries `td-performance-1m/3m/1y/2y`
and `td-low-*`/`td-high-*` ranges as locale-formatted strings. The API maps
one coin to a single-element composition: `holdings` contains exactly one
position at 100%, `num_holdings` is 1, `top_10_weight_pct` is 100.0, and
`countries`/`sectors` are empty.

**Caller-supplied `crypto`.** The `crypto` query parameter is **required** and
accepts the cryptocurrency name or symbol case-insensitively (e.g.
`Bitcoin`/`BTC`, `Ethereum`/`ETH`, `Polygon`/`MATIC`/`POL`). It is **not**
cross-checked against the ISIN — the caller is responsible for passing a
matching pair. A missing, empty or unknown `crypto` returns `400`.

**Performance provenance.** `performance` maps the coin's
`td-performance-1m/3m/1y/2y` values (decimal comma or point, `%` stripped) to
`1m`, `3m`, `1y`, `2y` percentages, omitting missing values. `as_of_date`
exposes the upstream file's `dateiso` date so clients can see how old the
figures are — the upstream file is frozen and may not reflect current
performance. The `td-low-*`/`td-high-*` ranges are not exposed.

| Parameter | Meaning |
|-----------|---------|
| `crypto` | **Required.** Cryptocurrency name or symbol (case-insensitive): Bitcoin/BTC, Ethereum/ETH, Litecoin/LTC, Polkadot/DOT, Cardano/ADA, Solana/SOL, Stellar/XLM, Tezos/XTZ, Uniswap/UNI, Polygon/MATIC/POL, Cosmos/ATOM, Avalanche/AVAX, XRP/XRP |
| `language` | Accepted for consistency; responses are always English (`language: "en"`) |
| `fresh` | `true` bypasses both the PostgreSQL snapshot and the in-memory cache |
| `max_age` | Per-request TTL override in seconds (`0`–`86400`) |
| `composition` | `true` includes the single position; the default is `null` |

```bash
curl -s "http://localhost:8000/bitwiseinvestments/DE000A27Z304?crypto=BTC" | jq
curl -s "http://localhost:8000/bitwiseinvestments/DE000A27Z304?crypto=Bitcoin" | jq
curl -s "http://localhost:8000/bitwiseinvestments/DE000A27Z304?crypto=ETH&composition=true" | jq
curl -s -i "http://localhost:8000/bitwiseinvestments/DE000A27Z304?crypto=SOL&fresh=true"
```

The response contains `isin`, `product_id` (the ISIN), `name` (`null`),
`ticker` (`null`), `url` (`null`), `language` (`en`), `as_of_date` (from the
upstream `dateiso`), `characteristics` (`underlying` and `product_type` set,
the rest `null`), `num_holdings` (1), `top_10_weight_pct` (100.0), `holdings`
(single position at 100%), `countries` (`[]`), `sectors` (`[]`), `performance`
(`1m`/`3m`/`1y`/`2y` from `td-performance-*`), `composition` and `scraped_at`.

The endpoint uses the same metadata headers (`X-Data-Source`, `X-Cached-At`,
`Cache-Control`), cache-first strategy, best-effort persistence in
`bitwiseinvestments_snapshots` (keyed by `(isin, crypto, language)`), per-key
locking (`("bitwiseinvestments", isin, "en")`) and shared upstream concurrency
budget as the other providers.

### Catalog endpoint

`GET /catalog` lists every ETF already stored in PostgreSQL across the JustETF,
Amundi, BlackRock, Invesco, J.P. Morgan, Xtrackers, WisdomTree and Bitwise
Investments snapshot tables. It is served only from the database and
never calls an upstream source, so it is the discovery endpoint for the cached
catalog. Items are deduplicated by ISIN (one item per ISIN even when several
sources or languages store it) and ordered by ISIN:

```json
{
  "count": 2,
  "etfs": [
    {"isin": "IE00B4L5Y983", "ticker": "IWDA", "name": "iShares Core MSCI World UCITS ETF USD (Acc)", "sources": ["amundi", "justetf"]},
    {"isin": "LU1681043599", "ticker": "CW8", "name": "Amundi MSCI World Swap UCITS ETF EUR Acc", "sources": ["amundi"]}
  ]
}
```

`ticker` and `name` come from the most recently scraped record that provides
them (`null` when no record does), and `sources` lists every source holding the
ISIN. The optional `q` parameter filters by a case-insensitive substring of
ISIN, ticker or name without removing sources from a matched item:

```bash
curl -s "http://localhost:8000/catalog" | jq
curl -s "http://localhost:8000/catalog?q=iwda" | jq
```

An empty catalog is `200` with `count: 0`; a missing or unreachable database is
`503`, like `/etf/{isin}/history`.

### Cache and concurrency
1. **PostgreSQL snapshot** — if `scraped_at` is within `ETF_API_CACHE_TTL` it is
   served instantly (`X-Data-Source: cache`). JustETF snapshots live in `etfs`;
   Amundi snapshots live in `amundi_snapshots`; BlackRock snapshots live in
   `blackrock_snapshots`; Invesco snapshots live in `invesco_snapshots`;
   J.P. Morgan snapshots live in `jpmorgan_snapshots`; Xtrackers snapshots
   live in `xtrackers_snapshots`; WisdomTree snapshots live in
   `wisdomtree_snapshots`; Bitwise Investments snapshots live in
   `bitwiseinvestments_snapshots`.
2. **In-memory cache** — parsed pages/documents are kept per process and per
   source with the same TTL.
3. **Live fetch** — only when both caches are stale; the result is stored in
   PostgreSQL best-effort. A database outage never breaks `/etf/{isin}`,
   `/amundi/{isin}`, `/blackrock/{identifier}`, `/invesco/{isin}`,
   `/jpmorgan/{isin}`, `/xtrackers/{isin}`, `/wisdomtree/{isin}` or
   `/bitwiseinvestments/{isin}`.

Simultaneous requests for the same `(source, isin, language)` are serialized to
avoid cache stampedes, and at most `ETF_API_SCRAPE_CONCURRENCY` upstream requests
run at once. If the queue is saturated the API returns `503` with `Retry-After`.

### Status codes
| Case | HTTP |
|------|------|
| Invalid ISIN/ticker format, unsupported language, ambiguous ticker without `region`, or missing/unknown `crypto` | `400` |
| ISIN/ticker not found on JustETF, Amundi, BlackRock/iShares, Invesco, J.P. Morgan, Xtrackers, WisdomTree or Bitwise Investments | `404` |
| JustETF, Amundi, iShares, Invesco, J.P. Morgan, Xtrackers, WisdomTree or Bitwise Investments timeout | `504` |
| Other upstream failure (403/5xx/network/malformed) | `502` |
| Database unavailable on `/etf/{isin}/history` or `/catalog` | `503` |
| Upstream queue saturated | `503` + `Retry-After` |
| Rate limit exceeded | `429` + `Retry-After` |
| Unexpected error | `500` (no traceback leaked) |

### Configuration
All variables are optional and can be set in `.env` (see `.env.example`) or in
the real environment:

| Variable | Default | Meaning |
|----------|---------|---------|
| `ETF_API_CACHE_TTL` | `300` | Snapshot freshness in seconds |
| `ETF_API_RATE_LIMIT` | `30` | Requests per minute per IP (`0` disables) |
| `ETF_API_SCRAPE_CONCURRENCY` | `3` | Max simultaneous upstream scrapes |
| `ETF_API_UPSTREAM_TIMEOUT` | `15` | JustETF request timeout in seconds |
| `ETF_API_CORS_ORIGINS` | `*` | Comma-separated allowed origins |
| `ETF_API_TRUST_PROXY` | `false` | Honour `X-Forwarded-For` behind a proxy |
| `AMUNDI_API_TIMEOUT` | `30` | Amundi request timeout in seconds |
| `AMUNDI_PAYLOAD_FILE` | — | JSON payload merged over the curated Amundi payload |
| `AMUNDI_CA_BUNDLE` | — | Custom CA bundle for Amundi TLS (certifi is the default) |
| `BLACKROCK_API_TIMEOUT` | `30` | BlackRock/iShares request timeout in seconds |
| `BLACKROCK_CATALOG_TTL` | `21600` | In-memory US/EMEA catalog cache TTL in seconds (6 hours) |
| `BLACKROCK_CA_BUNDLE` | — | Custom CA bundle for iShares TLS (certifi is the default) |
| `INVESCO_API_TIMEOUT` | `30` | Invesco request timeout in seconds |
| `INVESCO_CA_BUNDLE` | — | Custom CA bundle for Invesco TLS (certifi is the default) |
| `JPMORGAN_API_TIMEOUT` | `30` | J.P. Morgan request timeout in seconds |
| `JPMORGAN_CA_BUNDLE` | — | Custom CA bundle for J.P. Morgan TLS (certifi is the default) |
| `XTRACKERS_API_TIMEOUT` | `30` | Xtrackers request timeout in seconds |
| `XTRACKERS_CA_BUNDLE` | — | Custom CA bundle for Xtrackers TLS (certifi is the default) |
| `WISDOMTREE_API_TIMEOUT` | `30` | WisdomTree request timeout in seconds |
| `WISDOMTREE_CA_BUNDLE` | — | Custom CA bundle for WisdomTree TLS (certifi is the default) |
| `BITWISEINVESTMENTS_API_TIMEOUT` | `30` | Bitwise Investments request timeout in seconds |
| `BITWISEINVESTMENTS_CA_BUNDLE` | — | Custom CA bundle for Bitwise Investments TLS (certifi is the default) |
| `DATABASE_URL` | — | Aiven Service URI (or `PGHOST`/`PG*` fallback) |
| `DB_POOL_MIN` | `1` | Minimum pooled PostgreSQL connections |
| `DB_POOL_MAX` | `5` | Maximum pooled PostgreSQL connections |
| `DB_POOL_TIMEOUT` | `10` | Seconds to wait for a pooled connection |
| `DB_CONNECT_TIMEOUT` | `10` | Seconds for the initial connection |
| `PGSSLMODE` | `require` | TLS mode (`verify-full` for strict checks) |
| `PGSSLROOTCERT` | — | Path to Aiven `ca.pem` with `verify-full` |

### Deployment notes
- The rate limiter is **per process**. Run with `--workers 1` initially (the
  PostgreSQL cache is already shared across processes); use Redis for a shared
  limiter if you scale horizontally.
- Add the API server's egress IP to the Aiven *allowed IP addresses* list when
  that feature is enabled. `DB_POOL_MAX=5` keeps the connection count within
  the free plan's limits.
- Terminate TLS with a reverse proxy (Caddy/Nginx) and manage the process with
  systemd or a container.
- Set `ETF_API_TRUST_PROXY=true` only when the service sits behind a trusted
  reverse proxy, so the limiter sees the real client IP.

#### FPS.ms Container (c.pico free plan)
The root `app.py` is the FPS.ms entrypoint: it puts `src/` on `sys.path`,
re-exports the FastAPI `app`, and - only when run as `__main__` - starts
Uvicorn single-worker on `0.0.0.0:$SERVER_PORT` (falling back to `8000`).
Run it exactly as the platform does:

```bash
python app.py
curl -s http://localhost:8000/health
curl -s http://localhost:8000/
```

1. Create a **Python Container** with runtime **Python 3.12** on the
   **c.pico** plan (free: 128MB RAM / 25% CPU / 250MB SSD).
2. In the Environment tab (at most **8 custom variables** on the free plan) set:
   - `DATABASE_URL` - the Aiven PostgreSQL Service URI
   - `ETF_API_TRUST_PROXY=true` - FPS.ms terminates HTTPS and forwards plain
     HTTP, so the rate limiter must key on `X-Forwarded-For`

   Never set `SERVER_PORT`: FPS.ms injects it.
3. Upload only the runtime files: `app.py`, `requirements.txt` and `src/`.
   Do **not** upload `.env`, `.venv/`, `.git/`, `__pycache__/`, `.pytest_cache/`,
   `tests/`, `docs/`, `resources/`, or the root helper scripts `amundi.py` /
   `blackrock.py` (not part of the API; they need `requests`/`pandas`). Keep the
   Startup defaults `app.py` / `requirements.txt`.
4. After the first start, check the log for the pinned `Successfully installed`
   versions and `Uvicorn running on http://0.0.0.0:$SERVER_PORT`, then check the
   Public URL: `/`, `/health` (database configured), `/docs`, one endpoint per
   provider, and a repeated request returning `X-Data-Source: cache`.
5. Caveats: the free plan publishes a random `*.hostedbyfps.com` URL and
   requires a daily renewal - the URL can change and the service stops when
   the renewal lapses. If the first `/blackrock/{identifier}` request after a
   restart (it downloads and parses the catalog) is OOM-killed on c.pico, tune
   with configuration variables first (e.g. `ETF_API_SCRAPE_CONCURRENCY`,
   `DB_POOL_MAX`) within the 8-variable budget; if it still OOMs, the plan
   limit is the blocker and a plan upgrade is the fix.
   Validated live on 2026-12-22 at the Public URL: `/`, `/health`
   (`database_configured: true`), `/catalog`, `/docs`, one endpoint per
   provider, and a repeat request returning `X-Data-Source: cache` all
   responded `200`; after a Container restart and a cold
   `/blackrock/{identifier}` request the process stayed alive on c.pico
   (peak memory not recorded).

### Tests
```bash
pip install -r requirements-dev.txt
python -m pytest tests
```
The tests are network-free: the scraper, Amundi, BlackRock, Invesco,
J.P. Morgan, Xtrackers, WisdomTree and Bitwise Investments clients and the
PostgreSQL store are mocked (with trimmed iShares catalog/holdings fixtures,
Invesco share-class/holdings fixtures, J.P. Morgan product-data fixtures,
Xtrackers openpyxl-generated workbooks, WisdomTree performance/holdings
fixtures and a Bitwise `etc_info.json` fixture).
Set `POSTGRES_TEST_DATABASE_URL` to also run the opt-in integration test
against a real database.


## Execution time of all cases before the program returns
(Ryzen 7 5800H, 16GB DDR4 3200MHz, 30Mbps download speed):
- Case: Full page, language selected "it" = 1.317s
- Case: Full page, language selected "en" = 1.281s
- Case: Missing data, language selected "it" = 1.280s
- Case: Missing data, language selected "en" = 1.665s
- Case: Error type "Language not implemented" = 0.000s
- Case: Error type "ISIN bad format" = 0.001s
- Case: Error type "ISIN not existing" = 1.408s
- Case: getFile(isin, language) function called = 1.102s
- Case: getName(file, True) function called = 0.001s
- Case: getPercTenHoldings(file, language, True) function called = 0.001s
- Case: getGeneralInformations(file, language, True) function called = 0.001s
- Case: getTicker(tickerString, singleFunctionCall) function called = 0.001s
- Case: getTicker(tickerString, singleFunctionCall) function called = 0.001s
- Case: getHoldingsData(htmlFile, language, True) function called = 0.003s
- Case: getSectorsData(htmlFile, language, True) function called = 0.002s
- Case: getCountriesData(htmlFile, language, True) function called = 0.002s
