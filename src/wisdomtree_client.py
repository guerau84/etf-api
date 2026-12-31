#!/usr/bin/env python3
"""
wisdomtree_client - WisdomTree ETF provider for the HTTP API.

WisdomTree publishes calendar-year performance through its
`dataspanapi.wisdomtree.com` JSON API and holdings through
`www.wisdomtree.com/api/fund-holdings/{id}`. This module resolves a closed
catalog of 14 curated ISINs to their numeric fund ids, fetches calendar-year
performance (which propagates failures) and best-effort holdings (which
degrade to empty on any failure, including the Cloudflare challenge), normalises
everything into the API's stable shape and keeps an in-memory TTL cache.
`api_service` treats it like the Amundi, BlackRock, Invesco, J.P. Morgan and
Xtrackers clients: cache-first, typed errors and best-effort persistence.

Configuration (environment variables, see `.env.example`):
- `WISDOMTREE_API_TIMEOUT`  request timeout in seconds (default 30)
- `WISDOMTREE_CA_BUNDLE`    optional CA bundle; defaults to certifi when installed
- `ETF_API_CACHE_TTL`       in-memory TTL when no per-call `max_age` is given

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

logger = logging.getLogger("justetf.wisdomtree")

# =============================================================================
# Upstream endpoints
# =============================================================================

PERFORMANCE_BASE_URL = "https://dataspanapi.wisdomtree.com/funddetails/calendar_year_performance/"
HOLDINGS_BASE_URL = "https://www.wisdomtree.com/api/fund-holdings/"

HEADERS = {
    "Referer": "https://www.wisdomtree.com/",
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

# =============================================================================
# Closed catalog: ISIN -> numeric WisdomTree fund id
# =============================================================================
# Deduplicated from the supplied table (16 rows, 14 unique ISINs).
# IE00BZ56RD98 and IE00BZ56SY76 were duplicated with identical ids.
FUND_IDS: Dict[str, int] = {
    "IE000LRRPK60": 40562011,
    "IE0007M3MLF3": 40562010,
    "IE00BZ56RN96": 1000424,
    "IE00BZ56SW52": 1000422,
    "IE00BZ56RG20": 1000494,
    "IE000IGMB3E1": 43750531,
    "IE000CXVOXQ1": 43750530,
    "IE00BZ56RD98": 1000496,
    "IE00BZ56SY76": 1000492,
    "IE00BZ56TQ67": 1000490,
    "IE000YGEAK03": 49567173,
    "IE000X7DRW38": 58690129,
    "IE0003UH9270": 46531181,
    "IE000Y83YZ44": 57124744,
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
    """Current WisdomTree request timeout (read on every call for tests/config)."""
    return max(
        1.0,
        _env_float("WISDOMTREE_API_TIMEOUT", DEFAULT_UPSTREAM_TIMEOUT_SECONDS),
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
    bundle = (os.environ.get("WISDOMTREE_CA_BUNDLE") or "").strip()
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
    """GET JSON from WisdomTree, translating failures into the typed errors."""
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
                "ETF not found on WisdomTree") from exc
        raise scraper.UpstreamError(
            f"WisdomTree returned HTTP {exc.code}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise scraper.UpstreamTimeoutError(
            f"WisdomTree request timed out after {timeout:.0f}s") from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)) or \
                "timed out" in str(reason).lower():
            raise scraper.UpstreamTimeoutError(
                f"WisdomTree request timed out after {timeout:.0f}s") from exc
        raise scraper.UpstreamError(
            f"Could not reach WisdomTree: {reason}") from exc
    except OSError as exc:
        raise scraper.UpstreamError(f"Could not reach WisdomTree: {exc}") from exc

    stripped = text.lstrip()
    if stripped.startswith("<"):
        raise scraper.UpstreamError(
            "WisdomTree returned an HTML page instead of JSON")
    try:
        return json.loads(text)
    except ValueError as exc:
        raise scraper.UpstreamError("WisdomTree returned invalid JSON") from exc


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
    # Handle ISO-8601 with time component like "2026-12-30T00:00:00.000Z"
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text


# =============================================================================
# URL builders
# =============================================================================

def _performance_url(isin: str) -> str:
    return f"{PERFORMANCE_BASE_URL}?isin={isin}"


def _holdings_url(fund_id: int) -> str:
    return f"{HOLDINGS_BASE_URL}{fund_id}"


# =============================================================================
# Performance fetch and mapping
# =============================================================================

def _fetch_performance(isin: str) -> Tuple[Dict, Optional[Dict]]:
    """Fetch calendar-year performance and identity from the latest row.

    Returns `(performance_dict, identity_dict)` where `performance_dict` has
    `calendar_year_pct` and `benchmark_calendar_year_pct` (both possibly
    empty) and `identity_dict` has `name`, `ticker` and `benchmark` from the
    maximum-`dt` row (all None when no rows).

    Upstream 404 or an empty list yields `({}, {name: None, ...})` and the
    request continues. Timeouts, network errors, non-404 HTTP errors and
    malformed payloads (non-list top level) propagate as typed errors.
    """
    try:
        data = _get_json(_performance_url(isin))
    except scraper.ETFNotFoundError:
        # Upstream 404: no completed calendar year yet — degrade to {}.
        return {}, {"name": None, "ticker": None, "benchmark": None}

    if not isinstance(data, list):
        raise scraper.UpstreamError(
            "WisdomTree returned a malformed performance payload (expected a list)")
    if not data:
        return {}, {"name": None, "ticker": None, "benchmark": None}

    calendar_pct: Dict[str, float] = {}
    benchmark_pct: Dict[str, float] = {}
    latest_row: Optional[Dict] = None
    latest_dt = ""

    for row in data:
        if not isinstance(row, dict):
            continue
        dt = _text(row.get("dt"))
        if not dt or len(dt) < 4:
            continue
        year = dt[:4]

        product = _number(row.get("product"))
        if product is not None:
            calendar_pct[year] = round(product * 100, 2)

        idx_bmk = _number(row.get("idxBmk"))
        if idx_bmk is not None:
            benchmark_pct[year] = round(idx_bmk * 100, 2)

        if dt > latest_dt:
            latest_dt = dt
            latest_row = row

    performance: Dict[str, Any] = {}
    if calendar_pct:
        performance["calendar_year_pct"] = calendar_pct
    if benchmark_pct:
        performance["benchmark_calendar_year_pct"] = benchmark_pct

    identity = {"name": None, "ticker": None, "benchmark": None}
    if latest_row is not None:
        identity["name"] = _text(latest_row.get("productName"))
        identity["ticker"] = _text(latest_row.get("fundTicker"))
        identity["benchmark"] = _text(latest_row.get("idxBmkName"))

    return performance, identity


# =============================================================================
# Best-effort holdings
# =============================================================================

def _fetch_holdings(fund_id: int) -> Tuple[List[Dict], Optional[str], Optional[int], Optional[float]]:
    """Best-effort holdings fetch.

    Returns `(positions, as_of_date, num_holdings, top_10_weight_pct)`.
    Any failure (Cloudflare 403 HTML, HTTP error, timeout, malformed body)
    yields `([], None, None, None)` — logged, never raising.
    A valid-but-empty payload yields `([], date, 0, 0.0)`.
    """
    try:
        data = _get_json(_holdings_url(fund_id))
    except Exception as exc:
        logger.info("WisdomTree holdings unavailable for fund id %s: %s",
                    fund_id, exc)
        return [], None, None, None

    if not isinstance(data, list):
        logger.info("WisdomTree holdings malformed for fund id %s: expected a list",
                    fund_id)
        return [], None, None, None

    positions: List[Dict] = []
    as_of_date: Optional[str] = None
    raw_weights: List[float] = []

    for item in data:
        if not isinstance(item, dict):
            continue
        if as_of_date is None:
            as_of_date = _iso_date(item.get("dt"))
        weight = _number(item.get("wgt"))
        if weight is not None:
            raw_weights.append(weight * 100)  # wgt is a fraction
        positions.append({
            "name": _text(item.get("securityName")),
            "isin": None,  # WisdomTree supplies FIGI, not ISIN, in this payload
            "cusip": None,
            "weight": weight * 100 if weight is not None else None,
            "sector": _text(item.get("sectorName")) or _text(item.get("descriptorA")),
            "country": None,
            "currency": None,
        })

    # Sort by weight descending
    positions.sort(
        key=lambda p: p["weight"] if p["weight"] is not None else float("-inf"),
        reverse=True)

    num_holdings = len(positions)
    top_10_weight = round(sum(sorted(raw_weights, reverse=True)[:10]), 2) if raw_weights else 0.0

    return positions, as_of_date, num_holdings, top_10_weight


# =============================================================================
# Normalisation
# =============================================================================

def _characteristics(benchmark: Optional[str]) -> Dict[str, Any]:
    """Invesco characteristics key set; only `benchmark` is non-null in v1."""
    return {
        "ter": None,
        "aum": None,
        "benchmark": benchmark,
        "replication_method": None,
        "distribution_frequency": None,
        "currency": None,
        "currency_hedged": None,
        "domicile": None,
        "inception_date": None,
        "asset_class": None,
        "management_style": None,
        "investment_region": None,
        "fund_focus": None,
        "product_type": None,
        "sfdr_classification": None,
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


def normalize_product(isin: str, fund_id: int, performance: Dict,
                      identity: Dict, positions: List[Dict],
                      as_of_date: Optional[str], num_holdings: Optional[int],
                      top_10_weight_pct: Optional[float],
                      fetched_at: float,
                      include_composition: bool = False) -> Dict[str, Any]:
    """Map the WisdomTree documents into the stable API shape."""
    sorted_positions = _sorted_positions(positions)

    return {
        "isin": isin,
        "product_id": str(fund_id),
        "name": identity.get("name"),
        "ticker": identity.get("ticker"),
        "url": None,
        "language": "en",
        "as_of_date": as_of_date,
        "characteristics": _characteristics(identity.get("benchmark")),
        "num_holdings": num_holdings,
        "top_10_weight_pct": top_10_weight_pct,
        "holdings": sorted_positions[:10],
        "countries": [],
        "sectors": [],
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
    # Language is always "en" for WisdomTree.
    return (isin.upper(), "en")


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
    """Clear the WisdomTree in-memory cache (all entries or one ISIN)."""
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
    """Raise `InvalidISINError` for a malformed ISIN, `ETFNotFoundError` for
    a well-formed ISIN outside the curated catalog."""
    value = (isin or "").strip().upper()
    if not _ISIN_RE.fullmatch(value):
        raise scraper.InvalidISINError(
            "Bad ISIN format, please check the ISIN code")
    if value not in FUND_IDS:
        raise scraper.ETFNotFoundError(
            f"ETF not found in the WisdomTree catalog: {value}")


def _fetch_live(isin: str) -> Dict:
    """Fetch and normalise one product (performance + best-effort holdings)."""
    fund_id = FUND_IDS[isin]

    # Performance propagates: 404/empty degrades to {}, other failures raise.
    performance, identity = _fetch_performance(isin)

    # Holdings is best-effort: any failure yields empty positions.
    positions, as_of_date, num_holdings, top_10_weight = _fetch_holdings(fund_id)

    fetched_at = time.time()
    return normalize_product(
        isin, fund_id, performance, identity, positions, as_of_date,
        num_holdings, top_10_weight, fetched_at, include_composition=True)


def get_product_with_meta(
        isin: str, language: str = "en", max_age: Optional[float] = None,
        include_composition: bool = False) -> Tuple[Dict, float, bool]:
    """
    Return (normalised product, fetch timestamp, from_cache).

    `language` is accepted for consistency but the cache key and the returned
    document always use `en`. The cached document always contains the full
    composition; `include_composition` only controls the returned copy.
    """
    isin = (isin or "").strip().upper()
    validate(isin)
    key = _cache_key(isin, "en")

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
