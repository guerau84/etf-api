#!/usr/bin/env python3
"""
invesco_client - Invesco ETF/ETC provider for the HTTP API.

Invesco exposes an internal JSON API at `dng-api.invesco.com` (the same plane
used by invesco.com/es). This module resolves the share-class root document,
routes on `account.productType` (ETF -> index holdings, ETC -> weighted
benchmark composition), fetches best-effort sector/country breakdowns for
ETFs, normalises everything into the API's stable shape and keeps an
in-memory TTL cache. `api_service` treats it like the Amundi and BlackRock
clients: cache-first, typed errors and best-effort persistence.

Configuration (environment variables, see `.env.example`):
- `INVESCO_API_TIMEOUT`  request timeout in seconds (default 30)
- `INVESCO_CA_BUNDLE`    optional CA bundle; defaults to certifi when installed
- `ETF_API_CACHE_TTL`    in-memory TTL when no per-call `max_age` is given

No third-party dependency is required: the client uses `urllib`, `json`,
`ssl`, `threading` and `time`, plus the optional `certifi` already used by
the other provider clients.
"""
import copy
import gzip
import html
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

logger = logging.getLogger("justetf.invesco")

# =============================================================================
# Upstream endpoints
# =============================================================================

BASE_URL = "https://dng-api.invesco.com/cache/v1/accounts/es_ES/shareclasses"

HEADERS = {
    "Referer": "https://www.invesco.com/es/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/158.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Encoding": "gzip",
}

DEFAULT_UPSTREAM_TIMEOUT_SECONDS = 30.0
DEFAULT_CACHE_TTL_SECONDS = 300.0
MAX_CACHE_AGE_SECONDS = 86400.0

_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")

# Verified against the live es_ES account (Dec 2026):
# - `investmentStrategy.assetType` values seen: "Equity",
#   "Physically Backed Commodity". The weightedHoldings/fund breakdown
#   expects a short code: Equity -> "Equity", commodity types -> "Commodity".
#   Fixed-income ETFs were not probed; breakdowns are best-effort, so an
#   unmapped assetType simply omits the parameter.
_ASSET_TYPE_MAP = {
    "Equity": "Equity",
    "Physically Backed Commodity": "Commodity",
    "Commodity": "Commodity",
}

# Fixed query-template fragments used by invesco.com/es for the
# weightedHoldings/fund breakdown calls.
_BREAKDOWN_COMMON = {
    "audienceType": "Individual Investor",
    "productType": "ETF",
    "productCode": "ETF",
}
_ETC_BREAKDOWN = {
    "breakdown": "benchmarkComposition",
    "productCode": "ETC",
    "replicationMethod": "Physical",
    "assetType": "Commodity",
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
    """Current Invesco request timeout (read on every call for tests/config)."""
    return max(
        1.0,
        _env_float("INVESCO_API_TIMEOUT", DEFAULT_UPSTREAM_TIMEOUT_SECONDS),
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
    bundle = (os.environ.get("INVESCO_CA_BUNDLE") or "").strip()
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
    """GET JSON from Invesco, translating failures into the typed errors."""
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
                "ETF not found on Invesco") from exc
        raise scraper.UpstreamError(
            f"Invesco returned HTTP {exc.code}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise scraper.UpstreamTimeoutError(
            f"Invesco request timed out after {timeout:.0f}s") from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)) or \
                "timed out" in str(reason).lower():
            raise scraper.UpstreamTimeoutError(
                f"Invesco request timed out after {timeout:.0f}s") from exc
        raise scraper.UpstreamError(
            f"Could not reach Invesco: {reason}") from exc
    except OSError as exc:
        raise scraper.UpstreamError(f"Could not reach Invesco: {exc}") from exc

    stripped = text.lstrip()
    if stripped.startswith("<"):
        raise scraper.UpstreamError(
            "Invesco returned an HTML page instead of JSON")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise scraper.UpstreamError("Invesco returned invalid JSON") from exc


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


def _parse_percent(value: Any) -> Optional[float]:
    """Parse a percent string like `"0.3%"` into `0.3`."""
    if value is None:
        return None
    text = str(value).strip()
    if text.endswith("%"):
        text = text[:-1].strip()
    number = _number(text)
    return number


def _humanize(name: Optional[str]) -> Optional[str]:
    """Split Invesco's joined camelCase names (`UnitedStates` ->
    `United States`) and capitalize each word."""
    if not name:
        return None
    # Insert a space before every uppercase letter that follows a lowercase
    # letter or a digit, then capitalize each word.
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name)
    spaced = re.sub(r"\s+", " ", spaced).strip()
    if not spaced:
        return None
    return " ".join(word[:1].upper() + word[1:] for word in spaced.split(" "))


def _iso_date(value: Any) -> Optional[str]:
    """Normalise a date string to `YYYY-MM-DD` when possible."""
    text = _text(value)
    if not text:
        return None
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text


# =============================================================================
# URL builders
# =============================================================================

def _root_url(isin: str) -> str:
    return f"{BASE_URL}/{isin}?idType=isin"


def _index_holdings_url(isin: str) -> str:
    return f"{BASE_URL}/{isin}/holdings/index?loadType=initial&idType=isin"


def _etc_holdings_url(isin: str) -> str:
    params = dict(_ETC_BREAKDOWN)
    params["idType"] = "isin"
    return f"{BASE_URL}/{isin}/weightedHoldings/fund?{urlencode(params)}"


def _breakdown_url(isin: str, root: Dict, breakdown: str) -> str:
    """Build the weightedHoldings/fund breakdown URL for an ETF.

    The query template mirrors invesco.com/es: audienceType, productType and
    productCode are fixed, `replicationMethod` comes from the root document
    (default `Physical`) and `assetType` is mapped from
    `investmentStrategy.assetType` (omitted when unknown - best-effort).
    """
    params = dict(_BREAKDOWN_COMMON)
    params["breakdown"] = breakdown
    params["replicationMethod"] = _text(root.get("replicationMethod")) or "Physical"
    asset_type = (root.get("investmentStrategy") or {}).get("assetType")
    mapped = _ASSET_TYPE_MAP.get(_text(asset_type) or "")
    if mapped:
        params["assetType"] = mapped
    params["idType"] = "isin"
    return f"{BASE_URL}/{isin}/weightedHoldings/fund?{urlencode(params)}"


# =============================================================================
# Share-class resolution and routing
# =============================================================================

def _fetch_root(isin: str) -> Dict:
    """Fetch the share-class root document.

    Invesco answers `200 {}` for unknown ISINs, so an empty document maps to
    `ETFNotFoundError`. A non-dict payload is an upstream error.
    """
    data = _get_json(_root_url(isin))
    if not isinstance(data, dict):
        raise scraper.UpstreamError("Invesco returned an unexpected root document")
    if not data:
        raise scraper.ETFNotFoundError(f"ETF not found on Invesco: {isin}")
    return data


def _product_type(root: Dict) -> str:
    account = root.get("account") or {}
    return (_text(account.get("productType")) or "ETF").upper()


def _fetch_holdings(isin: str, root: Dict) -> Tuple[List[Dict], Optional[str], str]:
    """Fetch the holdings for a product, routed on `account.productType`.

    Returns `(positions, as_of_date, kind)` where `kind` is `"etf"` or
    `"etc"`. ETF positions come from the index holdings endpoint; ETC
    positions come from the weighted benchmark composition.
    """
    product_type = _product_type(root)
    if product_type == "ETC":
        data = _get_json(_etc_holdings_url(isin))
        if not isinstance(data, dict):
            raise scraper.UpstreamError(
                "Invesco returned an unexpected ETC holdings document")
        weights = data.get("holdingWeights")
        if not isinstance(weights, list):
            if not data:
                raise scraper.ETFNotFoundError(
                    f"ETF not found on Invesco: {isin}")
            raise scraper.UpstreamError(
                "Invesco returned a malformed ETC holdings document")
        positions = []
        for item in weights:
            if not isinstance(item, dict):
                continue
            positions.append({
                "name": _text(item.get("name")),
                "isin": None,
                "cusip": None,
                "weight": _number(item.get("value")),
                "sector": None,
                "country": None,
                "currency": None,
            })
        return positions, _iso_date(data.get("effectiveDate")), "etc"

    # ETF (or any non-ETC product type): index holdings.
    data = _get_json(_index_holdings_url(isin))
    if not isinstance(data, dict):
        raise scraper.UpstreamError(
            "Invesco returned an unexpected index holdings document")
    holdings = data.get("holdings")
    if not isinstance(holdings, list):
        if not data:
            raise scraper.ETFNotFoundError(
                f"ETF not found on Invesco: {isin}")
        raise scraper.UpstreamError(
            "Invesco returned a malformed index holdings document")
    positions = []
    for item in holdings:
        if not isinstance(item, dict):
            continue
        positions.append({
            "name": _text(item.get("name")),
            "isin": _text(item.get("isin")),
            "cusip": _text(item.get("cusip")),
            "weight": _number(item.get("weight")),
            "sector": None,
            "country": None,
            "currency": None,
        })
    return positions, _iso_date(data.get("effectiveDate")), "etf"


def _fetch_breakdown(isin: str, root: Dict, kind: str,
                     breakdown: str) -> List[Dict]:
    """Best-effort sector/country breakdown for ETFs.

    Any failure (HTTP error, timeout, empty document, malformed payload)
    yields an empty list for that field only. ETCs skip breakdowns entirely.
    """
    if kind != "etf":
        return []
    try:
        data = _get_json(_breakdown_url(isin, root, breakdown))
    except Exception:
        logger.info("Invesco %s breakdown unavailable for %s",
                    breakdown, isin)
        return []
    if not isinstance(data, dict):
        return []
    weights = data.get("holdingWeights")
    if not isinstance(weights, list):
        return []
    entries: List[Dict] = []
    for item in weights:
        if not isinstance(item, dict):
            continue
        name = _humanize(_text(item.get("name")))
        value = _number(item.get("value"))
        if name is None or value is None:
            continue
        entries.append({"name": name, "weight_pct": round(value, 2)})
    entries.sort(key=lambda item: item["weight_pct"], reverse=True)
    return entries[:5]


# =============================================================================
# Normalisation
# =============================================================================

def _characteristics(root: Dict) -> Dict[str, Any]:
    account = root.get("account") or {}
    strategy = root.get("investmentStrategy") or {}
    charges = root.get("shareclassCharges") or {}
    benchmarks = root.get("benchmarkRelationships") or []
    benchmark = None
    if isinstance(benchmarks, list) and benchmarks:
        first = benchmarks[0]
        if isinstance(first, dict):
            benchmark = _text(first.get("benchmarkFullName"))
    sfdr = account.get("sfdrClassification")
    if isinstance(sfdr, list) and sfdr:
        sfdr_text = _text(sfdr[0])
    else:
        sfdr_text = _text(sfdr)
    return {
        "ter": _parse_percent(charges.get("fundManagementCharge")),
        "aum": None,  # Invesco does not supply AUM on this plane
        "benchmark": benchmark,
        "replication_method": _text(root.get("replicationMethod")),
        "distribution_frequency": _text(root.get("distributionFrequency")),
        "currency": _text(root.get("shareClassCurrency"))
                    or _text(account.get("currency")),
        "currency_hedged": bool(root.get("hedgedIndicator"))
                           if root.get("hedgedIndicator") is not None else None,
        "domicile": _text(account.get("domicileCountry")),
        "inception_date": _iso_date(root.get("shareClassInceptionDate"))
                          or _iso_date(account.get("inceptionDate")),
        "asset_class": _text(strategy.get("assetType")),
        "management_style": _text(strategy.get("managementStyle")),
        "investment_region": _text(account.get("region")),
        "fund_focus": _text(account.get("fundFocus")),
        "product_type": _text(account.get("productType")),
        "sfdr_classification": sfdr_text,
    }


def _sorted_positions(positions: List[Dict]) -> List[Dict]:
    """Sort positions by weight descending and round weights to 2 decimals."""
    result = []
    for pos in positions:
        weight = pos.get("weight")
        result.append({
            "name": html.unescape(pos.get("name")) if pos.get("name") else None,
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


def normalize_product(root: Dict, isin: str, positions: List[Dict],
                      as_of_date: Optional[str], kind: str,
                      countries: List[Dict], sectors: List[Dict],
                      fetched_at: float,
                      include_composition: bool = False) -> Dict[str, Any]:
    """Map the Invesco documents into the stable API shape."""
    aliases = root.get("aliases") or {}
    sorted_positions = _sorted_positions(positions)
    raw_weights = sorted(
        (p["weight"] for p in positions if p.get("weight") is not None),
        reverse=True)
    top_10_weight = round(sum(raw_weights[:10]), 2)

    return {
        "isin": isin,
        "product_id": isin,
        "name": _text(root.get("shareClassFullName")),
        "ticker": _text(aliases.get("ticker")),
        "url": None,
        "language": "es",
        "as_of_date": as_of_date,
        "characteristics": _characteristics(root),
        "num_holdings": len(positions),
        "top_10_weight_pct": top_10_weight,
        "holdings": sorted_positions[:10],
        "countries": countries,
        "sectors": sectors,
        "performance": {},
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
    # The account is fixed to es_ES, so the cache key is canonical on "es".
    return (isin.upper(), "es")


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
    """Clear the Invesco in-memory cache (all entries or one ISIN)."""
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


def _fetch_live(isin: str) -> Dict:
    """Fetch and normalise one product (root + holdings + breakdowns)."""
    root = _fetch_root(isin)
    positions, as_of_date, kind = _fetch_holdings(isin, root)
    if kind == "etf":
        countries = _fetch_breakdown(isin, root, kind, "country")
        sectors = _fetch_breakdown(isin, root, kind, "sector")
    else:
        countries = []
        sectors = []
    fetched_at = time.time()
    return normalize_product(
        root, isin, positions, as_of_date, kind, countries, sectors,
        fetched_at, include_composition=True)


def get_product_with_meta(
        isin: str, language: str = "es", max_age: Optional[float] = None,
        include_composition: bool = False) -> Tuple[Dict, float, bool]:
    """
    Return (normalised product, fetch timestamp, from_cache).

    The account is fixed to `es_ES`; `language` is accepted for consistency
    but the cache key and the returned document always use `es`. The cached
    document always contains the full composition; `include_composition`
    only controls the returned copy.
    """
    isin = (isin or "").strip().upper()
    validate(isin)
    key = _cache_key(isin, "es")

    cached = _cache_lookup(key, max_age=max_age)
    if cached is not None:
        data, timestamp = cached
        return select_composition(data, include_composition), timestamp, True

    data = _fetch_live(isin)
    fetched_at = time.time()
    # Re-stamp scraped_at with the actual fetch time.
    data["scraped_at"] = datetime.fromtimestamp(
        fetched_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _cache_store(key, data)
    return select_composition(data, include_composition), fetched_at, False
