#!/usr/bin/env python3
"""
blackrock_client - BlackRock/iShares ETF provider for the HTTP API.

BlackRock/iShares publishes two undocumented JSON planes:

- **Product catalogs** for the US and EMEA sites, keyed by `portfolioId` and
  carrying the ISIN, ticker, name, product URL, TER, AUM and performance.
- **Product data**, a column-oriented holdings document read from
  `componentsByNameMap.holdings.containersByNameMap.all.dataPointsByNameMap`.

This module lazily downloads each catalog, indexes it by ISIN, ticker and
`portfolioId`, fetches holdings from the JSON product-data endpoint and
normalises the result into the API's stable shape. `api_service` treats it
like the JustETF scraper and the Amundi client: cache-first, typed errors and
best-effort persistence.

Configuration (environment variables, see `.env.example`):
- `BLACKROCK_API_TIMEOUT` request timeout in seconds (default 30)
- `BLACKROCK_CATALOG_TTL` catalog cache TTL in seconds (default 21600 = 6h)
- `BLACKROCK_CA_BUNDLE`   optional CA bundle; defaults to certifi if installed

No third-party dependency is required: the client uses `urllib`, `json`,
`ssl`, `threading` and `time`, plus the optional `certifi` already used by the
Amundi client.
"""
import copy
import gzip
import json
import logging
import os
import re
import socket
import ssl
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin
from urllib.request import Request, urlopen

try:  # certifi fixes iShares' chain on some platforms; works without it too.
    import certifi
except ImportError:  # pragma: no cover - exercised only in minimal installs
    certifi = None

import JustETFScraper_modern as scraper

logger = logging.getLogger("justetf.blackrock")

# =============================================================================
# Upstream endpoints
# =============================================================================

US_CATALOG_URL = (
    "https://www.ishares.com/us/product-screener/product-screener-v3.1.jsn"
    "?dcrPath=/templatedata/config/product-screener-v3/data/en/us-ishares/"
    "ishares-product-screener-backend-config"
    "&siteEntryPassthrough=true"
)
EMEA_CATALOG_URL = (
    "https://www.ishares.com/varnish-api/blk-product-screener-server/api/v1/"
    "product-screener/product-data"
    "?country=gb&language=en&siteName=ishares-uk&userType=individual"
)
US_PRODUCT_DATA_URL = (
    "https://www.ishares.com/varnish-api/blk-one01-product-data/"
    "product-data/api/v2/get-product-data"
)
EMEA_PRODUCT_DATA_URL = (
    "https://www.ishares.com/varnish-api/uk-retail01-product-data/"
    "product-data/api/v2/get-product-data"
)

ISHARES_BASE_URL = "https://www.ishares.com"

HEADERS = {
    "Referer": "https://www.ishares.com/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/158.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Encoding": "gzip",
}

REGION_US = "us"
REGION_EMEA = "emea"
REGIONS = (REGION_US, REGION_EMEA)

DEFAULT_UPSTREAM_TIMEOUT_SECONDS = 30.0
DEFAULT_CATALOG_TTL_SECONDS = 21600.0  # 6 hours
DEFAULT_CACHE_TTL_SECONDS = 300.0
MAX_CACHE_AGE_SECONDS = 86400.0

_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
_TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,14}$")


# =============================================================================
# Typed errors
# =============================================================================

class AmbiguousIdentifierError(scraper.ETFError):
    """A ticker matches both catalogs and no region was supplied."""


# =============================================================================
# Configuration helpers
# =============================================================================

def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


def timeout_seconds() -> float:
    """Current iShares request timeout (read on every call for tests/config)."""
    return max(
        1.0,
        _env_float("BLACKROCK_API_TIMEOUT", DEFAULT_UPSTREAM_TIMEOUT_SECONDS),
    )


def catalog_ttl_seconds() -> float:
    """Current product-catalog cache TTL in seconds."""
    return max(
        0.0,
        _env_float("BLACKROCK_CATALOG_TTL", DEFAULT_CATALOG_TTL_SECONDS),
    )


def _default_cache_ttl() -> float:
    return max(0.0, _env_float("ETF_API_CACHE_TTL", DEFAULT_CACHE_TTL_SECONDS))


def _normalise_max_age(max_age: Optional[float]) -> float:
    if max_age is None:
        return _default_cache_ttl()
    try:
        value = float(max_age)
    except (TypeError, ValueError):
        return _default_cache_ttl()
    return max(0.0, min(value, MAX_CACHE_AGE_SECONDS))


def _ssl_context() -> ssl.SSLContext:
    bundle = (os.environ.get("BLACKROCK_CA_BUNDLE") or "").strip()
    if bundle:
        return ssl.create_default_context(cafile=bundle)
    if certifi is not None:
        try:
            return ssl.create_default_context(cafile=certifi.where())
        except Exception:  # fall back to the platform trust store
            logger.warning("certifi bundle unusable; using default CA store",
                           exc_info=True)
    return ssl.create_default_context()


# =============================================================================
# HTTP
# =============================================================================

def _get_json(url: str) -> Any:
    """GET JSON from iShares, translating failures into the typed errors."""
    request = Request(url, headers=HEADERS, method="GET")
    timeout = timeout_seconds()
    try:
        with urlopen(request, timeout=timeout, context=_ssl_context()) as response:
            body = response.read()
            if body[:2] == b"\x1f\x8b":
                body = gzip.decompress(body)
            text = body.decode("utf-8")
    except HTTPError as exc:
        if exc.code == 404:
            raise scraper.ETFNotFoundError(
                "ETF not found on BlackRock/iShares") from exc
        raise scraper.UpstreamError(
            f"BlackRock/iShares returned HTTP {exc.code}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise scraper.UpstreamTimeoutError(
            f"BlackRock/iShares request timed out after {timeout:.0f}s") from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)) or \
                "timed out" in str(reason).lower():
            raise scraper.UpstreamTimeoutError(
                f"BlackRock/iShares request timed out after {timeout:.0f}s"
            ) from exc
        raise scraper.UpstreamError(
            f"Could not reach BlackRock/iShares: {reason}") from exc
    except OSError as exc:
        raise scraper.UpstreamError(
            f"Could not reach BlackRock/iShares: {exc}") from exc

    stripped = text.lstrip()
    if stripped.startswith("<"):
        raise scraper.UpstreamError(
            "BlackRock/iShares returned an HTML page instead of JSON")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise scraper.UpstreamError(
            "BlackRock/iShares returned invalid JSON") from exc


# =============================================================================
# Value helpers
# =============================================================================

def _unwrap(value: Any) -> Any:
    """Unwrap the `{"d": ..., "r": ...}` scalar variant used by the US feed."""
    if isinstance(value, dict) and "d" in value and set(value).issubset({"d", "r"}):
        return _unwrap(value["d"])
    return value


def _field(record: Dict, *names: str) -> Any:
    """Return the first present field (exact or case-insensitive), unwrapped."""
    if not isinstance(record, dict):
        return None
    for name in names:
        if name in record:
            return _unwrap(record[name])
    lowered = {str(key).lower(): key for key in record}
    for name in names:
        key = lowered.get(name.lower())
        if key is not None:
            return _unwrap(record[key])
    return None


def _text(value: Any) -> Optional[str]:
    value = _unwrap(value)
    if value is None:
        return None
    if isinstance(value, str):
        return value if value.strip() else None
    return str(value)


def _number(value: Any) -> Optional[float]:
    value = _unwrap(value)
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip().replace(",", "").replace("%", ""))
    except (TypeError, ValueError):
        return None


def _iso_date(value: Any) -> Optional[str]:
    """Normalise a report date to an ISO-8601 date (`YYYY-MM-DD`)."""
    value = _unwrap(value)
    if isinstance(value, dict):
        for key in ("value", "asOfDate", "formattedAsOfDate",
                    "formattedValue", "d"):
            if value.get(key) is not None:
                value = value[key]
                break
        else:
            return None
        value = _unwrap(value)
    if isinstance(value, list):
        value = value[0] if value else None
    text = _text(value)
    if not text:
        return None
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    # Compact `YYYYMMDD` (the unit iShares uses for the holdings as-of date).
    compact = text.strip()
    if len(compact) == 8 and compact.isdigit():
        try:
            return datetime.strptime(compact, "%Y%m%d").strftime("%Y-%m-%d")
        except ValueError:
            return None
    for fmt in ("%b %d, %Y", "%d/%b/%Y", "%d %b %Y", "%B %d, %Y",
                "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    number = _number(text)
    if number is not None:
        try:
            seconds = number / 1000.0 if number > 1e11 else number
            return datetime.fromtimestamp(seconds, timezone.utc).strftime(
                "%Y-%m-%d")
        except (ValueError, OSError, OverflowError):
            return None
    return None


# =============================================================================
# Catalog loading and caching
# =============================================================================

def _iter_product_records(node: Any) -> Iterator[Dict]:
    """Yield every dict that looks like a catalog product, tolerating nesting."""
    if isinstance(node, dict):
        if _looks_like_product(node):
            yield node
            return
        for value in node.values():
            yield from _iter_product_records(value)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_product_records(item)


def _looks_like_product(node: Dict) -> bool:
    isin = _text(_field(node, "isin"))
    ticker = _text(_field(node, "localExchangeTicker", "ticker",
                          "exchangeTicker"))
    portfolio_id = _text(_field(node, "portfolioId", "portfolio_id",
                                "productId"))
    return bool((isin or ticker) and portfolio_id)


_PERIOD_LABELS = ("1y", "3y", "5y", "10y")
_PERIOD_FIELDS = {
    # Verified against the live catalogs: `navOneYearAnnualized`, etc.
    "1y": ("navOneYearAnnualized", "returns1Y", "nav1Y", "annualizedNav1Y",
           "nav_annualized_1y", "annualizedReturn1Y"),
    "3y": ("navThreeYearAnnualized", "returns3Y", "nav3Y",
           "annualizedNav3Y", "nav_annualized_3y", "annualizedReturn3Y"),
    "5y": ("navFiveYearAnnualized", "returns5Y", "nav5Y",
           "annualizedNav5Y", "nav_annualized_5y", "annualizedReturn5Y"),
    "10y": ("navTenYearAnnualized", "returns10Y", "nav10Y",
            "annualizedNav10Y", "nav_annualized_10y",
            "annualizedReturn10Y"),
}
_YTD_FIELDS = ("navYearToDate", "ytdReturn", "ytd", "returnYTD",
               "yearToDateReturn")


def _extract_performance(record: Dict) -> Dict[str, Any]:
    """Map catalog performance into `{nav_annualized_pct, ytd_pct}`."""
    annualized: Dict[str, float] = {}
    ytd: Optional[float] = None

    nested = _field(record, "performance", "returns", "performanceData")
    if isinstance(nested, dict):
        nav = _field(nested, "nav_annualized", "navAnnualized", "annualized")
        if isinstance(nav, dict):
            lowered = {str(key).lower(): value for key, value in nav.items()}
            for label in _PERIOD_LABELS:
                value = _number(lowered.get(label))
                if value is not None:
                    annualized[label] = round(value, 2)
        ytd_value = _number(_field(nested, *_YTD_FIELDS))
        if ytd_value is not None:
            ytd = round(ytd_value, 2)

    for label in _PERIOD_LABELS:
        if label in annualized:
            continue
        value = _number(_field(record, *_PERIOD_FIELDS[label]))
        if value is not None:
            annualized[label] = round(value, 2)

    if ytd is None:
        ytd_value = _number(_field(record, *_YTD_FIELDS))
        if ytd_value is not None:
            ytd = round(ytd_value, 2)

    result: Dict[str, Any] = {}
    if annualized:
        result["nav_annualized_pct"] = {
            label: annualized[label] for label in _PERIOD_LABELS
            if label in annualized}
    if ytd is not None:
        result["ytd_pct"] = ytd
    return result


def _product_url(raw: Any, portfolio_id: Optional[str]) -> Optional[str]:
    url = _text(raw)
    if not url and portfolio_id:
        url = f"/us/products/{portfolio_id}"
    if not url:
        return None
    if url.startswith(("http://", "https://")):
        return url
    return urljoin(ISHARES_BASE_URL, url)


def _extract_record(node: Dict) -> Optional[Dict[str, Any]]:
    portfolio_id = _text(_field(node, "portfolioId", "portfolio_id",
                                "productId"))
    isin = _text(_field(node, "isin"))
    ticker = _text(_field(node, "localExchangeTicker", "ticker",
                          "exchangeTicker"))
    if portfolio_id is None:
        match = re.search(r"/products/(\d+)",
                          _text(_field(node, "productPageUrl")) or "")
        if match:
            portfolio_id = match.group(1)
    if not portfolio_id or not (isin or ticker):
        return None
    if isin:
        isin = isin.upper()
    if ticker:
        ticker = ticker.upper()
    return {
        "isin": isin,
        "ticker": ticker,
        "portfolio_id": portfolio_id,
        "name": _text(_field(node, "fundName", "name", "productName")),
        "url": _product_url(_field(node, "productPageUrl", "productPageURL",
                                   "url"), portfolio_id),
        "ter": _number(_field(node, "ter", "totalExpenseRatio",
                              "expenseRatio")),
        # Live catalogs use `totalNetAssets`, `aladdinAssetClass`,
        # `aladdinCountry`, `aladdinMarketType` and `seriesBaseCurrency`
        # (values are comma-formatted strings). Fixture names stay as
        # fallbacks.
        "aum": _number(_field(node, "totalNetAssets", "aum", "netAssets",
                              "fundSize")),
        "inception_date": _iso_date(_field(
            node, "inceptionDate", "launchDate", "inception_date")),
        "asset_class": _text(_field(node, "aladdinAssetClass", "assetClass",
                                    "asset_class")),
        "sub_asset_class": _text(_field(node, "aladdinSubAssetClass",
                                        "subAssetClass", "sub_asset_class")),
        "investment_region": _text(_field(node, "aladdinRegion",
                                          "investmentRegion")),
        "country": _text(_field(node, "aladdinCountry", "country",
                                "fundCountry")),
        "market_type": _text(_field(node, "aladdinMarketType", "marketType",
                                    "market_type")),
        "investment_style": _text(_field(node, "investmentStyle",
                                         "investment_style")),
        "currency": _text(_field(node, "seriesBaseCurrency", "currency",
                                 "fundCurrency")),
        "domicile": _text(_field(node, "domicile", "fundDomicile")),
        "product_type": _text(_field(node, "productType", "product_type")),
        "benchmark": _text(_field(node, "benchmark", "benchmarkName")),
        "performance": _extract_performance(node),
    }


def _build_catalog_index(raw: Any) -> Dict[str, Dict]:
    """Index a catalog payload by ISIN, ticker and `portfolioId`."""
    index: Dict[str, Dict] = {
        "by_isin": {},
        "by_ticker": {},
        "by_portfolio_id": {},
    }
    for node in _iter_product_records(raw):
        record = _extract_record(node)
        if record is None:
            continue
        if record["isin"]:
            index["by_isin"].setdefault(record["isin"], record)
        if record["ticker"]:
            index["by_ticker"].setdefault(record["ticker"], []).append(record)
        index["by_portfolio_id"].setdefault(record["portfolio_id"], record)
    return index


_catalog_cache: Dict[str, Tuple[float, Dict]] = {}
_catalog_lock = threading.Lock()


def _catalog_url(region: str) -> str:
    return US_CATALOG_URL if region == REGION_US else EMEA_CATALOG_URL


def get_catalog(region: str) -> Dict:
    """Return the in-memory catalog index for a region, loading it lazily."""
    region = (region or "").lower()
    ttl = catalog_ttl_seconds()
    with _catalog_lock:
        entry = _catalog_cache.get(region)
    if entry is not None and (time.time() - float(entry[0])) < ttl:
        return entry[1]

    try:
        raw = _get_json(_catalog_url(region))
        index = _build_catalog_index(raw)
    except Exception:
        if entry is not None:
            logger.warning(
                "BlackRock catalog refresh failed for %s; using cached copy",
                region, exc_info=True)
            return entry[1]
        raise

    with _catalog_lock:
        _catalog_cache[region] = (time.time(), index)
    return index


def clear_catalog_cache() -> None:
    """Drop every cached catalog (test helper)."""
    with _catalog_lock:
        _catalog_cache.clear()


# =============================================================================
# Identifier resolution
# =============================================================================

def _normalise_region(region: Optional[str]) -> Optional[str]:
    if region is None:
        return None
    value = str(region).strip().lower()
    if not value:
        return None
    if value not in REGIONS:
        raise scraper.InvalidISINError(
            "region must be 'us' or 'emea'")
    return value


def _is_isin(value: str) -> bool:
    return bool(_ISIN_RE.fullmatch(value))


def _first_ticker(index: Dict, ticker: str) -> Optional[Dict]:
    matches = index["by_ticker"].get(ticker) or []
    return matches[0] if matches else None


def resolve(identifier: str, region: Optional[str] = None
            ) -> Tuple[Dict[str, Any], str]:
    """
    Resolve an ISIN or ticker to a catalog record and its source region.

    Raises `InvalidISINError`, `ETFNotFoundError` or
    `AmbiguousIdentifierError`.
    """
    identifier = (identifier or "").strip().upper()
    validate(identifier)
    region = _normalise_region(region)

    if _is_isin(identifier):
        order = ([REGION_US, REGION_EMEA] if identifier.startswith("US")
                 else [REGION_EMEA, REGION_US])
        if region is not None:
            order = [region] + [item for item in order if item != region]
        for candidate in order:
            record = get_catalog(candidate)["by_isin"].get(identifier)
            if record is not None:
                return record, candidate
        raise scraper.ETFNotFoundError(
            f"ETF not found on BlackRock/iShares: {identifier}")

    if region is not None:
        record = _first_ticker(get_catalog(region), identifier)
        if record is not None:
            return record, region
        raise scraper.ETFNotFoundError(
            f"ETF not found on BlackRock/iShares: {identifier}")

    matches: List[Tuple[Dict, str]] = []
    for candidate in REGIONS:
        record = _first_ticker(get_catalog(candidate), identifier)
        if record is not None:
            matches.append((record, candidate))

    if not matches:
        raise scraper.ETFNotFoundError(
            f"ETF not found on BlackRock/iShares: {identifier}")
    if len(matches) > 1:
        raise AmbiguousIdentifierError(
            f"Ticker {identifier} exists in both the US and EMEA catalogs; "
            "request it by ISIN or pass ?region=us|emea")
    record, candidate = matches[0]
    return record, candidate


# =============================================================================
# Holdings
# =============================================================================

_HOLDING_COLUMNS = {
    "ticker": ("ticker", "localExchangeTicker"),
    "name": ("issueName", "name", "securityName"),
    "isin": ("isin", "securityIsin"),
    # Verified against the live product-data payloads: the columns are
    # `sectorName`, `countryOfRisk` and `currencyCode`/`marketCurrencyCode`.
    "sector": ("sectorName", "sector", "gicsSector", "industrySector"),
    "country": ("country", "countryOfRisk", "location", "countryName"),
    "asset_class": ("assetClass", "asset_class", "securityType"),
    "currency": ("currency", "currencyCode", "marketCurrencyCode",
                 "marketCurrency"),
}
_WEIGHT_COLUMNS = ("holdingPercent", "marketWeight", "notionalWeight", "weight")


def _holdings_url(region: str, portfolio_id: str) -> str:
    if region == REGION_US:
        base = US_PRODUCT_DATA_URL
        params = {
            "component": "holdings.all",
            "locale": "en_US",
            "targetSite": "us-ishares",
            "portfolioId": portfolio_id,
        }
    else:
        base = EMEA_PRODUCT_DATA_URL
        params = {
            "component": "holdings",
            "locale": "en_GB",
            "targetSite": "ishares-uk",
            "portfolioId": portfolio_id,
        }
    return f"{base}?{urlencode(params)}"


def _find_holdings_container(payload: Any) -> Optional[Dict]:
    """Locate the `containersByNameMap.all` holdings container."""
    if isinstance(payload, dict):
        components = payload.get("componentsByNameMap")
        if isinstance(components, dict):
            holdings = components.get("holdings")
            if isinstance(holdings, dict):
                containers = holdings.get("containersByNameMap")
                if isinstance(containers, dict):
                    for key in ("all", "holdings"):
                        candidate = containers.get(key)
                        if isinstance(candidate, dict) and \
                                "dataPointsByNameMap" in candidate:
                            return candidate
                    for candidate in containers.values():
                        if isinstance(candidate, dict) and \
                                "dataPointsByNameMap" in candidate:
                            return candidate
        if "dataPointsByNameMap" in payload:
            return payload
        for value in payload.values():
            found = _find_holdings_container(value)
            if found is not None:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = _find_holdings_container(item)
            if found is not None:
                return found
    return None


def _column_values(points: Dict, *names: str) -> Optional[List]:
    if not isinstance(points, dict):
        return None
    lowered = {str(key).lower(): key for key in points}
    for name in names:
        key = lowered.get(name.lower())
        if key is None:
            continue
        value = _unwrap(points[key])
        if isinstance(value, dict):
            value = _unwrap(value.get("value"))
            if value is None:
                value = _unwrap(value)
        if isinstance(value, list):
            return value
    return None


def _at(values: List, index: int) -> Any:
    return values[index] if index < len(values) else None


def _holdings_rows(points: Dict) -> List[Dict[str, Any]]:
    """Zip the parallel `value` arrays positionally, tolerating missing columns."""
    arrays: Dict[str, List] = {}
    for logical, names in _HOLDING_COLUMNS.items():
        arrays[logical] = _column_values(points, *names) or []

    weight_arrays: List[List] = []
    for name in _WEIGHT_COLUMNS:
        values = _column_values(points, name)
        if values is not None:
            weight_arrays.append(values)

    lengths = [len(values) for values in arrays.values()]
    lengths += [len(values) for values in weight_arrays]
    row_count = max(lengths, default=0)

    rows: List[Dict[str, Any]] = []
    for index in range(row_count):
        row: Dict[str, Any] = {
            logical: _at(values, index) for logical, values in arrays.items()}
        weight = None
        for values in weight_arrays:
            weight = _number(_at(values, index))
            if weight is not None:
                break
        row["weight"] = weight
        rows.append(row)
    return rows


def _find_as_of_date(payload: Any, container: Optional[Dict]) -> Optional[str]:
    if isinstance(container, dict):
        # Live payloads carry the report date as a scalar `asOfDate` column
        # inside `dataPointsByNameMap` (e.g. value 20261204).
        points = _unwrap(container.get("dataPointsByNameMap"))
        if isinstance(points, dict):
            lowered = {str(key).lower(): key for key in points}
            key = lowered.get("asofdate")
            if key is not None:
                value = _iso_date(points[key])
                if value:
                    return value
        for key in ("asOfDate", "asOfDateValue", "reportDate", "date"):
            value = _iso_date(container.get(key))
            if value:
                return value
    if isinstance(payload, dict):
        for key in ("asOfDate", "asOfDateValue", "reportDate"):
            value = _iso_date(payload.get(key))
            if value:
                return value
    return None


def fetch_holdings(product: Dict, region: str
                   ) -> Tuple[List[Dict], Optional[str]]:
    """Fetch and zip the holdings for a catalog product."""
    payload = _get_json(_holdings_url(region, product["portfolio_id"]))
    container = _find_holdings_container(payload)
    if container is None:
        raise scraper.UpstreamError(
            "BlackRock/iShares returned an unexpected holdings payload")
    points = _unwrap(container.get("dataPointsByNameMap"))
    if not isinstance(points, dict):
        raise scraper.UpstreamError(
            "BlackRock/iShares returned an unexpected holdings payload")
    rows = _holdings_rows(points)
    as_of_date = _find_as_of_date(payload, container)
    return rows, as_of_date


# =============================================================================
# Normalisation
# =============================================================================

def _sorted_positions(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    positions = []
    for row in rows:
        weight = _number(row.get("weight"))
        positions.append({
            "name": _text(row.get("name")),
            "ticker": _text(row.get("ticker")),
            "isin": _text(row.get("isin")),
            "weight_pct": round(weight, 2) if weight is not None else None,
            "sector": _text(row.get("sector")),
            "country": _text(row.get("country")),
            "asset_class": _text(row.get("asset_class")),
            "currency": _text(row.get("currency")),
        })
    positions.sort(
        key=lambda item: item["weight_pct"]
        if item["weight_pct"] is not None else float("-inf"),
        reverse=True)
    return positions


def _aggregate(rows: List[Dict[str, Any]], column: str,
               limit: int = 5) -> List[Dict[str, Any]]:
    totals: Dict[str, float] = {}
    for row in rows:
        name = _text(row.get(column))
        weight = _number(row.get("weight"))
        if name is None or weight is None:
            continue
        totals[name] = totals.get(name, 0.0) + weight
    ordered = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    return [{"name": name, "weight_pct": round(weight, 2)}
            for name, weight in ordered[:limit]]


def _characteristics(product: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "ter": product.get("ter"),
        "aum": product.get("aum"),
        "inception_date": product.get("inception_date"),
        "asset_class": product.get("asset_class"),
        "sub_asset_class": product.get("sub_asset_class"),
        "investment_region": product.get("investment_region"),
        "country": product.get("country"),
        "market_type": product.get("market_type"),
        "investment_style": product.get("investment_style"),
        "currency": product.get("currency"),
        "domicile": product.get("domicile"),
        "product_type": product.get("product_type"),
        "benchmark": product.get("benchmark"),
    }


def normalize_product(product: Dict[str, Any],
                      holdings_rows: List[Dict[str, Any]],
                      as_of_date: Optional[str],
                      source_region: str,
                      fetched_at: float,
                      language: str = "en",
                      include_composition: bool = False) -> Dict[str, Any]:
    """Map a catalog record plus holdings rows into the stable API shape."""
    positions = _sorted_positions(holdings_rows)
    raw_weights = sorted(
        (weight for weight in (_number(row.get("weight"))
                               for row in holdings_rows)
         if weight is not None),
        reverse=True)
    top_10_weight = round(sum(raw_weights[:10]), 2)

    return {
        "isin": product.get("isin"),
        "product_id": product.get("portfolio_id"),
        "source_region": source_region,
        "name": product.get("name"),
        "ticker": product.get("ticker"),
        "url": product.get("url"),
        "language": "en",
        "as_of_date": as_of_date,
        "characteristics": _characteristics(product),
        "num_holdings": len(positions),
        "top_10_weight_pct": top_10_weight,
        "holdings": positions[:10],
        "countries": _aggregate(holdings_rows, "country", 5),
        "sectors": _aggregate(holdings_rows, "sector", 5),
        "performance": product.get("performance") or {},
        "composition": positions if include_composition else None,
        "scraped_at": datetime.fromtimestamp(
            float(fetched_at), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


def select_composition(data: Dict, include_composition: bool) -> Dict:
    """Return a copy with `composition` exposed only when requested."""
    result = copy.deepcopy(data)
    if not include_composition:
        result["composition"] = None
    return result


# =============================================================================
# In-memory snapshot cache
# =============================================================================

_cache: Dict[Tuple[str, str], Tuple[float, Dict]] = {}
_cache_lock = threading.Lock()


def _cache_key(identifier: str, region: Optional[str],
               language: str) -> Tuple[str, str]:
    return (f"{identifier.upper()}:{(region or 'auto').lower()}",
            (language or "en").lower())


def _cache_lookup(key: Tuple[str, str],
                  max_age: Optional[float] = None
                  ) -> Optional[Tuple[Dict, float]]:
    ttl = _normalise_max_age(max_age)
    if ttl <= 0:
        return None
    with _cache_lock:
        entry = _cache.get(key)
    if entry is None:
        return None
    timestamp, data = entry
    if (time.time() - float(timestamp)) >= ttl:
        return None
    return data, float(timestamp)


def _cache_store(key: Tuple[str, str], data: Dict) -> float:
    timestamp = time.time()
    with _cache_lock:
        _cache[key] = (timestamp, data)
    return timestamp


def clear_cache(identifier: Optional[str] = None,
                language: Optional[str] = None) -> int:
    """Clear the BlackRock in-memory snapshot cache (all or one identifier)."""
    with _cache_lock:
        if identifier is None:
            _cache.clear()
        else:
            prefix = identifier.upper()
            for key in [k for k in _cache if k[0].split(":", 1)[0] == prefix]:
                _cache.pop(key, None)
    return 0


# =============================================================================
# Public API
# =============================================================================

def is_isin(value: str) -> bool:
    """True when `value` is a syntactically valid 12-character ISIN."""
    return _is_isin(str(value or "").strip().upper())


def normalise_region(region: Optional[str]) -> Optional[str]:
    """Normalise `region` to `us`/`emea` (or None), rejecting other values."""
    return _normalise_region(region)


def validate(identifier: str) -> None:
    """Raise `InvalidISINError` for a malformed ISIN or ticker."""
    value = (identifier or "").strip().upper()
    if not value:
        raise scraper.InvalidISINError(
            "Bad ISIN or ticker format, please check the identifier")
    if _is_isin(value):
        return
    if _TICKER_RE.fullmatch(value):
        return
    raise scraper.InvalidISINError(
        "Bad ISIN or ticker format, please check the identifier")


def get_product_with_meta(
        identifier: str, region: Optional[str] = None, language: str = "en",
        max_age: Optional[float] = None,
        include_composition: bool = False) -> Tuple[Dict, float, bool]:
    """
    Return (normalised product, fetch timestamp, from_cache).

    The cache key includes the identifier, the requested region and the
    language. The cached document always contains the full composition;
    `include_composition` only controls the returned copy.
    """
    identifier = (identifier or "").strip().upper()
    validate(identifier)
    normalised_region = _normalise_region(region)
    key = _cache_key(identifier, normalised_region, language)

    cached = _cache_lookup(key, max_age=max_age)
    if cached is not None:
        data, timestamp = cached
        return select_composition(data, include_composition), timestamp, True

    product, source_region = resolve(identifier, region=normalised_region)
    rows, as_of_date = fetch_holdings(product, source_region)
    fetched_at = time.time()
    data = normalize_product(
        product, rows, as_of_date, source_region, fetched_at,
        language=language, include_composition=True)
    _cache_store(key, data)
    return select_composition(data, include_composition), fetched_at, False
