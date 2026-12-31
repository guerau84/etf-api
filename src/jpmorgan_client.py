#!/usr/bin/env python3
"""
jpmorgan_client - J.P. Morgan ETF provider for the HTTP API.

J.P. Morgan Asset Management exposes an internal JSON API at
`am.jpmorgan.com/FundsMarketingHandler/product-data` (the same plane used by
jpmorgan.com product pages). This module fetches the full fund document for
an ISIN in a single GET, normalises it into the API's stable shape and keeps
an in-memory TTL cache. `api_service` treats it like the Amundi, BlackRock
and Invesco clients: cache-first, typed errors and best-effort persistence.

Configuration (environment variables, see `.env.example`):
- `JPMORGAN_API_TIMEOUT`  request timeout in seconds (default 30)
- `JPMORGAN_CA_BUNDLE`    optional CA bundle; defaults to certifi when installed
- `ETF_API_CACHE_TTL`     in-memory TTL when no per-call `max_age` is given

No third-party dependency is required: the client uses `urllib`, `json`,
`ssl`, `threading` and `time`, plus the optional `certifi` already used by
the other provider clients.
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
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

try:  # certifi fixes the chain on some platforms; the client works without it.
    import certifi
except ImportError:  # pragma: no cover - exercised only in minimal installs
    certifi = None

import JustETFScraper_modern as scraper

logger = logging.getLogger("justetf.jpmorgan")

# =============================================================================
# Upstream endpoints
# =============================================================================

BASE_URL = "https://am.jpmorgan.com/FundsMarketingHandler/product-data"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/158.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

DEFAULT_UPSTREAM_TIMEOUT_SECONDS = 30.0
DEFAULT_CACHE_TTL_SECONDS = 300.0
MAX_CACHE_AGE_SECONDS = 86400.0

_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")

# Verified against the live site (Dec 2026):
# - `es/es`, `gb/en`, `de/de`, `it/it`, `fr/fr`, `pt/pt` all answer 200 with
#   localized names. An unknown locale answers 200 with an all-null template
#   — the same shape as an unknown ISIN — so verbatim passthrough would
#   misclassify valid ETFs as 404. The whitelist prevents that.
_LOCALE_MAP = {
    "es": ("es", "es"),
    "en": ("gb", "en"),
    "de": ("de", "de"),
    "fr": ("fr", "fr"),
    "it": ("it", "it"),
    "pt": ("pt", "pt"),
}


# =============================================================================
# Configuration helpers
# =============================================================================

def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


def timeout_seconds() -> float:
    """Current J.P. Morgan request timeout (read on every call for tests/config)."""
    return max(
        1.0,
        _env_float("JPMORGAN_API_TIMEOUT", DEFAULT_UPSTREAM_TIMEOUT_SECONDS),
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
    bundle = (os.environ.get("JPMORGAN_CA_BUNDLE") or "").strip()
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
    """GET JSON from J.P. Morgan, translating failures into the typed errors."""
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
                "ETF not found on J.P. Morgan") from exc
        raise scraper.UpstreamError(
            f"J.P. Morgan returned HTTP {exc.code}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise scraper.UpstreamTimeoutError(
            f"J.P. Morgan request timed out after {timeout:.0f}s") from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)) or \
                "timed out" in str(reason).lower():
            raise scraper.UpstreamTimeoutError(
                f"J.P. Morgan request timed out after {timeout:.0f}s") from exc
        raise scraper.UpstreamError(
            f"Could not reach J.P. Morgan: {reason}") from exc
    except OSError as exc:
        raise scraper.UpstreamError(f"Could not reach J.P. Morgan: {exc}") from exc

    stripped = text.lstrip()
    if stripped.startswith("<"):
        raise scraper.UpstreamError(
            "J.P. Morgan returned an HTML page instead of JSON")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise scraper.UpstreamError("J.P. Morgan returned invalid JSON") from exc


# =============================================================================
# Value helpers
# =============================================================================

def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        return value if value.strip() else None
    return str(value)


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip().replace(",", "").replace("%", ""))
    except (TypeError, ValueError):
        return None


def _iso_date(value: Any) -> Optional[str]:
    """Normalise a date string to `YYYY-MM-DD` when possible."""
    text = _text(value)
    if not text:
        return None
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text


def _normalise_language(language: Optional[str]) -> str:
    """Map a requested language to a verified upstream locale pair.

    Returns the served language code (the primary subtag). Unsupported
    languages fall back to `es`.
    """
    if not language:
        return "es"
    primary = language.strip().lower().split("-")[0]
    if primary in _LOCALE_MAP:
        return primary
    return "es"


def _locale_pair(language: str) -> Tuple[str, str]:
    """Return the (country, language) pair for the upstream URL."""
    return _LOCALE_MAP.get(language, _LOCALE_MAP["es"])


# =============================================================================
# URL builders
# =============================================================================

def _product_data_url(isin: str, language: str) -> str:
    """Build the product-data URL for an ISIN and served language."""
    country, lang = _locale_pair(language)
    params = {
        "cusip": isin,
        "country": country,
        "language": lang,
        "role": "per",
        "userLoggedIn": "false",
    }
    return f"{BASE_URL}?{urlencode(params)}"


# =============================================================================
# Product resolution
# =============================================================================

def _fetch_fund_data(isin: str, language: str) -> Dict:
    """Fetch the full fund document for an ISIN.

    J.P. Morgan answers with one JSON document containing everything:
    identity, characteristics, holdings, breakdowns and performance.

    Maps:
    - `fundData` null or all-null template → `ETFNotFoundError` (404)
    - non-dict top level → `UpstreamError` (502)
    - `fundTypeCode != "N_ETF"` → `ETFNotFoundError` (404, ETF-only)
    - missing holdings structure on an ETF → `UpstreamError` (502)
    """
    url = _product_data_url(isin, language)
    logger.debug("J.P. Morgan request: %s", url)
    data = _get_json(url)
    logger.debug("J.P. Morgan response type: %s", type(data).__name__)
    if not isinstance(data, dict):
        raise scraper.UpstreamError(
            "J.P. Morgan returned an unexpected document")

    logger.debug("J.P. Morgan response keys: %s", list(data.keys()))
    fund_data = data.get("fundData")
    if fund_data is None:
        logger.debug("J.P. Morgan fundData is null for %s", isin)
        raise scraper.ETFNotFoundError(
            f"ETF not found on J.P. Morgan: {isin}")
    if not isinstance(fund_data, dict):
        logger.debug("J.P. Morgan fundData is not a dict: %s", type(fund_data).__name__)
        raise scraper.UpstreamError(
            "J.P. Morgan returned a malformed fundData document")

    logger.debug("J.P. Morgan fundData keys: %s", list(fund_data.keys()))
    share_class = fund_data.get("shareClass") or {}
    logger.debug("J.P. Morgan shareClass keys: %s", list(share_class.keys()) if isinstance(share_class, dict) else share_class)
    # All-null template: empty shareClass.name and cusip means unknown ISIN.
    sc_name = _text(share_class.get("name"))
    sc_cusip = _text(share_class.get("cusip")) or _text(share_class.get("isin"))
    if not sc_name and not sc_cusip:
        logger.debug("J.P. Morgan all-null template detected for %s", isin)
        raise scraper.ETFNotFoundError(
            f"ETF not found on J.P. Morgan: {isin}")

    fund_type = _text(fund_data.get("fundTypeCode"))
    logger.debug("J.P. Morgan fundTypeCode: %s", fund_type)
    if fund_type is not None and fund_type != "N_ETF":
        logger.debug("J.P. Morgan non-ETF fundTypeCode: %s", fund_type)
        raise scraper.ETFNotFoundError(
            f"Not an ETF on J.P. Morgan (fundTypeCode={fund_type}): {isin}")

    # An ETF document must have a valid daily holdings list.
    holdings_all = fund_data.get("dailyHoldingsAll")
    if not isinstance(holdings_all, dict) or \
            not isinstance(holdings_all.get("data"), list):
        logger.debug("J.P. Morgan missing/invalid dailyHoldingsAll: %s", holdings_all)
        raise scraper.UpstreamError(
            "J.P. Morgan returned an ETF document without a valid holdings list")

    return fund_data


# =============================================================================
# Normalisation
# =============================================================================

def _characteristics(fund_data: Dict) -> Dict[str, Any]:
    share_class = fund_data.get("shareClass") or {}
    fees = share_class.get("fees") or {}
    aum = fund_data.get("aum") or {}
    fund_company = fund_data.get("fundCompany") or {}
    string_wrapper = fund_data.get("stringValueWrapper") or {}

    benchmark = None
    benchmarks = fund_data.get("benchmarkNames") or []
    if isinstance(benchmarks, list) and benchmarks:
        benchmark = _text(benchmarks[0])

    ter = _number(fees.get("totalExpenseRatio"))
    if ter is None:
        ter = _number(fees.get("ongoingCharge"))

    hedged = share_class.get("hedgedShareclassIndicator")
    currency_hedged = None
    if hedged == "Y":
        currency_hedged = True
    elif hedged == "N":
        currency_hedged = False

    return {
        "ter": ter,
        "aum": _number(aum.get("value")),
        "benchmark": benchmark,
        "replication_method": _text(fund_data.get("replicationMethodTypeName")),
        "distribution_frequency": _text(
            share_class.get("distributionFrequency")),
        "currency": _text(share_class.get("currencyCode")),
        "currency_hedged": currency_hedged,
        "domicile": _text(fund_company.get("domicileCountryCode"))
                    or _text(fund_data.get("domicile")),
        "inception_date": _iso_date(share_class.get("shareClassInceptionDate")),
        "asset_class": _text(share_class.get("categoryCode")),
        "management_style": None,
        "investment_region": None,
        "fund_focus": None,
        "product_type": _text(fund_data.get("fundTypeCode")),
        "sfdr_classification": _text(string_wrapper.get("fundIndicatorValue")),
    }


def _parse_positions(fund_data: Dict) -> Tuple[List[Dict], Optional[str]]:
    """Parse the full daily holdings list into position dicts.

    Returns (positions, as_of_date). Weights are already percentages as
    published; they are rounded to 2 decimals during normalisation.
    """
    holdings_all = fund_data.get("dailyHoldingsAll") or {}
    rows = holdings_all.get("data") or []
    as_of_date = _iso_date(holdings_all.get("effectiveDate"))

    positions = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        positions.append({
            "name": _text(item.get("securityDescription")),
            "isin": _text(item.get("securityIsin")),
            "cusip": _text(item.get("securityCusip")),
            "weight": _number(item.get("marketValuePercent")),
            "sector": _text(item.get("sector")),
            "country": _text(item.get("country")),
            "currency": _text(item.get("currencyCode")),
        })
    return positions, as_of_date


def _parse_breakdown(fund_data: Dict, key: str) -> List[Dict]:
    """Parse a breakdown (regional/sector) into top-5 entries.

    Drops `Total` rows (case-insensitive), sorts by value descending,
    takes the top 5. Absent/empty breakdown → [].
    """
    breakdown = fund_data.get(key) or {}
    rows = breakdown.get("data") or []
    if not isinstance(rows, list):
        return []

    entries = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name"))
        value = _number(item.get("value"))
        if name is None or value is None:
            continue
        if name.lower() == "total":
            continue
        entries.append({"name": name, "weight_pct": round(value, 2)})

    entries.sort(key=lambda x: x["weight_pct"], reverse=True)
    return entries[:5]


def _parse_performance(fund_data: Dict, share_class: Dict) -> Dict:
    """Parse performance into the BlackRock shape.

    Selects the fund row from annualizedPerformanceReturns (matching
    shareClass.displayName/shortName when present, otherwise the first
    non-benchmark entry) and maps oneYear/threeYears/fiveYears/tenYears
    to nav_annualized_pct["1y"/"3y"/"5y"/"10y"], plus ytd from the
    matching cumulativePerformanceReturns row to ytd_pct.
    Fractions ×100, rounded to 2 decimals, null metrics omitted.
    """
    performance = {}

    annualized = fund_data.get("annualizedPerformanceReturns") or []
    if not isinstance(annualized, list):
        annualized = []

    # Find the fund row: match by name against shareClass names.
    fund_names = {
        _text(share_class.get("displayName")),
        _text(share_class.get("shortName")),
        _text(share_class.get("name")),
    }
    fund_names.discard(None)

    fund_row = None
    for row in annualized:
        if not isinstance(row, dict):
            continue
        row_name = _text(row.get("name"))
        if row_name in fund_names:
            fund_row = row
            break
    if fund_row is None and annualized:
        # Fallback: first non-benchmark entry (no name match).
        for row in annualized:
            if isinstance(row, dict) and _text(row.get("name")) not in fund_names:
                fund_row = row
                break
        if fund_row is None and annualized and isinstance(annualized[0], dict):
            fund_row = annualized[0]

    if fund_row:
        nav = {}
        for upstream_key, api_key in [
            ("oneYear", "1y"),
            ("threeYears", "3y"),
            ("fiveYears", "5y"),
            ("tenYears", "10y"),
        ]:
            value = _number(fund_row.get(upstream_key))
            if value is not None:
                nav[api_key] = round(value * 100, 2)
        if nav:
            performance["nav_annualized_pct"] = nav

    # YTD from cumulativePerformanceReturns.
    cumulative = fund_data.get("cumulativePerformanceReturns") or []
    if isinstance(cumulative, list):
        for row in cumulative:
            if not isinstance(row, dict):
                continue
            row_name = _text(row.get("name"))
            if fund_names and row_name in fund_names:
                ytd = _number(row.get("ytd"))
                if ytd is not None:
                    performance["ytd_pct"] = round(ytd * 100, 2)
                break

    return performance


def _sorted_positions(positions: List[Dict]) -> List[Dict]:
    """Sort positions by weight descending and round weights to 2 decimals."""
    result = []
    for pos in positions:
        weight = pos.get("weight")
        result.append({
            "name": pos.get("name"),
            "isin": pos.get("isin"),
            "cusip": pos.get("cusip"),
            "weight_pct": round(weight, 2) if weight is not None else None,
            "sector": pos.get("sector"),
            "country": pos.get("country"),
            "currency": pos.get("currency"),
        })
    result.sort(
        key=lambda item: item["weight_pct"]
        if item["weight_pct"] is not None else float("-inf"),
        reverse=True)
    return result


def normalize_product(fund_data: Dict, isin: str, language: str,
                      fetched_at: float,
                      include_composition: bool = False) -> Dict[str, Any]:
    """Map the J.P. Morgan fundData document into the stable API shape."""
    share_class = fund_data.get("shareClass") or {}
    positions, as_of_date = _parse_positions(fund_data)
    sorted_positions = _sorted_positions(positions)

    raw_weights = sorted(
        (p["weight"] for p in positions if p.get("weight") is not None),
        reverse=True)
    top_10_weight = round(sum(raw_weights[:10]), 2)

    countries = _parse_breakdown(fund_data, "emeaRegionalBreakdown")
    sectors = _parse_breakdown(fund_data, "emeaSectorBreakdown")
    performance = _parse_performance(fund_data, share_class)

    return {
        "isin": isin,
        "product_id": isin,
        "name": _text(share_class.get("name")),
        "ticker": _text(share_class.get("ticker")),
        "url": None,
        "language": language,
        "as_of_date": as_of_date,
        "characteristics": _characteristics(fund_data),
        "num_holdings": len(positions),
        "top_10_weight_pct": top_10_weight,
        "holdings": sorted_positions[:10],
        "countries": countries,
        "sectors": sectors,
        "performance": performance,
        "composition": sorted_positions if include_composition else None,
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
# In-memory cache
# =============================================================================

_cache: Dict[Tuple[str, str], Tuple[float, Dict]] = {}
_cache_lock = threading.Lock()


def _cache_key(isin: str, language: str) -> Tuple[str, str]:
    return (isin.upper(), language.lower())


def _cache_lookup(key: Tuple[str, str],
                  max_age: Optional[float] = None) -> Optional[Tuple[Dict, float]]:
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


def clear_cache(isin: Optional[str] = None,
                language: Optional[str] = None) -> int:
    """Clear the J.P. Morgan in-memory cache (all entries or one ISIN)."""
    with _cache_lock:
        if isin is None:
            _cache.clear()
        else:
            prefix = isin.upper()
            for key in [k for k in _cache if k[0] == prefix]:
                _cache.pop(key, None)
    return 0


# =============================================================================
# Public API
# =============================================================================

def validate(isin: str) -> None:
    """Raise `InvalidISINError` for a malformed ISIN."""
    value = (isin or "").strip().upper()
    if not _ISIN_RE.fullmatch(value):
        raise scraper.InvalidISINError(
            "Bad ISIN format, please check the ISIN code")


def _fetch_live(isin: str, language: str) -> Dict:
    """Fetch and normalise one product (single GET)."""
    fund_data = _fetch_fund_data(isin, language)
    fetched_at = time.time()
    return normalize_product(
        fund_data, isin, language, fetched_at, include_composition=True)


def get_product_with_meta(
        isin: str, language: str = "es", max_age: Optional[float] = None,
        include_composition: bool = False) -> Tuple[Dict, float, bool]:
    """
    Return (normalised product, fetch timestamp, from_cache).

    The language is normalised through the verified-locale whitelist;
    unsupported languages fall back to `es`. The cached document always
    contains the full composition; `include_composition` only controls
    the returned copy.
    """
    isin = (isin or "").strip().upper()
    validate(isin)
    served_language = _normalise_language(language)
    key = _cache_key(isin, served_language)

    cached = _cache_lookup(key, max_age=max_age)
    if cached is not None:
        data, timestamp = cached
        return select_composition(data, include_composition), timestamp, True

    data = _fetch_live(isin, served_language)
    fetched_at = time.time()
    # Re-stamp scraped_at with the actual fetch time.
    data["scraped_at"] = datetime.fromtimestamp(
        fetched_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _cache_store(key, data)
    return select_composition(data, include_composition), fetched_at, False
