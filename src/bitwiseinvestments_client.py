#!/usr/bin/env python3
"""
bitwiseinvestments_client - Bitwise Europe crypto ETC/ETP provider for the HTTP API.

Bitwise publishes a single static JSON document at
`https://bitwiseinvestments.eu/etc_info.json` keyed by cryptocurrency name
(Bitcoin, Ethereum, ...). Each coin entry carries `td-performance-1m/3m/1y/2y`
and `td-low-*`/`td-high-*` ranges as locale-formatted strings.

This module fetches that document with the stdlib, normalises the requested
coin into the API's stable shape (single holding at 100%) and keeps an
in-memory TTL cache. `api_service` treats it like the Amundi/BlackRock
clients: cache-first, typed errors and best-effort persistence.

Configuration (environment variables, see `.env.example`):
- `BITWISEINVESTMENTS_API_TIMEOUT`  request timeout in seconds (default 30)
- `BITWISEINVESTMENTS_CA_BUNDLE`    optional CA bundle; defaults to certifi
- `ETF_API_CACHE_TTL`               in-memory TTL when no per-call `max_age`
"""
import copy
import gzip
import json
import logging
import os
import random
import socket
import ssl
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

try:  # certifi fixes TLS chain issues on Windows; works without it too.
    import certifi
except ImportError:  # pragma: no cover - exercised only in minimal installs
    certifi = None

import JustETFScraper_modern as scraper

logger = logging.getLogger("justetf.bitwiseinvestments")

ETC_INFO_URL = "https://bitwiseinvestments.eu/etc_info.json"

HEADERS = {
    "Referer": "https://bitwiseinvestments.eu/",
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

# Canonical mapping: accepted name or symbol (case-insensitive) ->
# canonical etc_info.json key.
CRYPTO_ALIASES: Dict[str, str] = {
    "bitcoin": "Bitcoin",
    "btc": "Bitcoin",
    "ethereum": "Ethereum",
    "eth": "Ethereum",
    "litecoin": "Litecoin",
    "ltc": "Litecoin",
    "polkadot": "Polkadot",
    "dot": "Polkadot",
    "cardano": "Cardano",
    "ada": "Cardano",
    "solana": "Solana",
    "sol": "Solana",
    "stellar": "Stellar",
    "xlm": "Stellar",
    "tezos": "Tezos",
    "xtz": "Tezos",
    "uniswap": "Uniswap",
    "uni": "Uniswap",
    "polygon": "Polygon",
    "matic": "Polygon",
    "pol": "Polygon",
    "cosmos": "Cosmos",
    "atom": "Cosmos",
    "avalanche": "Avalanche",
    "avax": "Avalanche",
    "xrp": "XRP",
}

PERFORMANCE_FIELDS = {
    "td-performance-1m": "1m",
    "td-performance-3m": "3m",
    "td-performance-1y": "1y",
    "td-performance-2y": "2y",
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
    """Current Bitwise request timeout (read on every call for tests/config)."""
    return max(
        1.0,
        _env_float(
            "BITWISEINVESTMENTS_API_TIMEOUT",
            DEFAULT_UPSTREAM_TIMEOUT_SECONDS,
        ),
    )


def _default_cache_ttl() -> float:
    return max(
        0.0,
        _env_float("ETF_API_CACHE_TTL", DEFAULT_CACHE_TTL_SECONDS),
    )


def _normalise_max_age(max_age: Optional[float]) -> float:
    if max_age is None:
        return _default_cache_ttl()
    try:
        value = float(max_age)
    except (TypeError, ValueError):
        return _default_cache_ttl()
    return max(0.0, min(value, MAX_CACHE_AGE_SECONDS))


# =============================================================================
# HTTP / TLS
# =============================================================================

def _ssl_context() -> ssl.SSLContext:
    bundle = (os.environ.get("BITWISEINVESTMENTS_CA_BUNDLE") or "").strip()
    if bundle:
        return ssl.create_default_context(cafile=bundle)
    if certifi is not None:
        try:
            return ssl.create_default_context(cafile=certifi.where())
        except Exception:  # fall back to the platform trust store
            logger.warning("certifi bundle unusable; using default CA store",
                           exc_info=True)
    return ssl.create_default_context()


def _date_cache_buster() -> str:
    """Replicate the Bitwise website's `date` cache-buster formula.

    JS: `${getDay()}${getMonth()}${getFullYear()}${(1e3*Math.random()).toFixed(0)}`
    - getDay(): weekday with Sunday = 0 -> Python (weekday + 1) % 7
    - getMonth(): zero-based month -> Python month - 1
    - getFullYear(): full year
    - random suffix 0-1000
    """
    now = datetime.now()
    js_weekday = (now.weekday() + 1) % 7  # Monday=0 -> Sunday=0 in JS
    js_month = now.month - 1  # zero-based
    random_suffix = random.randint(0, 1000)
    return f"{js_weekday}{js_month}{now.year}{random_suffix}"


def _get_json(url: str) -> Any:
    """GET JSON from Bitwise, translating failures into the scraper's errors."""
    # Add the date cache-buster as the website does.
    separator = "&" if "?" in url else "?"
    full_url = f"{url}{separator}{urlencode({'date': _date_cache_buster()})}"
    request = Request(full_url, headers=HEADERS, method="GET")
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
                "ETC info not found on Bitwise Investments") from exc
        raise scraper.UpstreamError(
            f"Bitwise Investments returned HTTP {exc.code}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise scraper.UpstreamTimeoutError(
            f"Bitwise Investments request timed out after {timeout:.0f}s") from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)) or \
                "timed out" in str(reason).lower():
            raise scraper.UpstreamTimeoutError(
                f"Bitwise Investments request timed out after {timeout:.0f}s") from exc
        raise scraper.UpstreamError(
            f"Could not reach Bitwise Investments: {reason}") from exc
    except OSError as exc:
        raise scraper.UpstreamError(
            f"Could not reach Bitwise Investments: {exc}") from exc

    try:
        return json.loads(text)
    except ValueError as exc:
        raise scraper.UpstreamError(
            "Bitwise Investments returned invalid JSON") from exc


# =============================================================================
# Crypto selection
# =============================================================================

def validate(isin: str) -> None:
    """Raise `InvalidISINError` for a malformed ISIN (12 chars, Amundi-style)."""
    value = (isin or "").upper()
    if not (len(value) == 12
            and not value[0].isnumeric()
            and not value[1].isnumeric()):
        raise scraper.InvalidISINError(
            "Bad ISIN format, please check the ISIN code")


def normalise_crypto(crypto: Optional[str]) -> str:
    """
    Normalise a caller-supplied crypto name or symbol to the canonical
    etc_info.json key. Raises `InvalidISINError` (400) for missing, empty
    or unknown values.
    """
    if not crypto:
        raise scraper.InvalidISINError(
            "Missing required 'crypto' parameter (name or symbol)")
    key = crypto.strip().lower()
    if not key:
        raise scraper.InvalidISINError(
            "Empty 'crypto' parameter (name or symbol)")
    canonical = CRYPTO_ALIASES.get(key)
    if canonical is None:
        raise scraper.InvalidISINError(
            f"Unknown cryptocurrency: {crypto!r}. "
            f"Supported: {', '.join(sorted(set(CRYPTO_ALIASES.values())))}")
    return canonical


# =============================================================================
# Normalisation
# =============================================================================

def _parse_performance_value(value: Any) -> Optional[float]:
    """
    Parse a locale-formatted percentage string like " 30,68%" or " 21.41%".
    Strips whitespace and '%', converts decimal comma to dot, rounds to 2
    decimals. Returns None for missing/unparseable values.
    """
    if value is None:
        return None
    text = str(value).strip().rstrip("%").strip()
    if not text:
        return None
    # Replace decimal comma with dot (performance values have no thousands
    # separators, unlike the dropped low/high ranges).
    text = text.replace(",", ".")
    try:
        return round(float(text), 2)
    except ValueError:
        return None


def _parse_dateiso(value: Any) -> Optional[str]:
    """Extract the YYYY-MM-DD date part from an ISO-8601 dateiso string."""
    if not value:
        return None
    text = str(value).strip()
    # Try to parse as ISO-8601 and extract the date part.
    try:
        # Handle formats like "2023-02-09T13:30:02.468Z"
        if "T" in text:
            date_part = text.split("T")[0]
        else:
            date_part = text
        # Validate it looks like YYYY-MM-DD
        parts = date_part.split("-")
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            return date_part
    except (ValueError, AttributeError):
        pass
    return None


def normalize_etc_info(
        document: Dict,
        isin: str,
        canonical_crypto: str,
        fetched_at: float,
        include_composition: bool = False) -> Dict[str, Any]:
    """
    Map a Bitwise etc_info.json document into the stable API shape for the
    requested canonical coin.
    """
    if not isinstance(document, dict):
        raise scraper.UpstreamError(
            "Bitwise Investments returned an unexpected response")

    coin_entry = document.get(canonical_crypto)
    if coin_entry is None:
        raise scraper.ETFNotFoundError(
            f"Cryptocurrency not found in Bitwise Investments data: "
            f"{canonical_crypto}")
    if not isinstance(coin_entry, dict):
        raise scraper.UpstreamError(
            "Bitwise Investments returned an unexpected coin entry")

    # Parse performance fields
    performance: Dict[str, float] = {}
    for upstream_key, api_key in PERFORMANCE_FIELDS.items():
        value = _parse_performance_value(coin_entry.get(upstream_key))
        if value is not None:
            performance[api_key] = value

    # Single holding at 100%
    holding = {
        "name": canonical_crypto,
        "weight_pct": 100.0,
    }

    as_of_date = _parse_dateiso(document.get("dateiso"))

    return {
        "isin": isin,
        "product_id": isin,
        "name": None,
        "ticker": None,
        "url": None,
        "language": "en",
        "as_of_date": as_of_date,
        "characteristics": {
            "underlying": canonical_crypto,
            "product_type": "ETC",
            "ter": None,
            "aum": None,
            "inception_date": None,
            "domicile": None,
            "currency": None,
            "benchmark": None,
            "replication_method": None,
        },
        "num_holdings": 1,
        "top_10_weight_pct": 100.0,
        "holdings": [holding],
        "countries": [],
        "sectors": [],
        "performance": performance,
        "composition": [holding] if include_composition else None,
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

_cache: Dict[Tuple[str, str, str], Tuple[float, Dict]] = {}
_cache_lock = threading.Lock()


def _cache_key(isin: str, canonical_crypto: str, language: str) -> Tuple[str, str, str]:
    return (isin.upper(), canonical_crypto, (language or "en").lower())


def _cache_lookup(key: Tuple[str, str, str],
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


def _cache_store(key: Tuple[str, str, str], data: Dict) -> float:
    timestamp = time.time()
    with _cache_lock:
        _cache[key] = (timestamp, data)
    return timestamp


def clear_cache(isin: Optional[str] = None,
                canonical_crypto: Optional[str] = None,
                language: Optional[str] = None) -> int:
    """Clear the Bitwise in-memory cache (all entries or one key/ISIN)."""
    with _cache_lock:
        if isin is None:
            _cache.clear()
        elif canonical_crypto is not None and language is not None:
            _cache.pop(_cache_key(isin, canonical_crypto, language), None)
        else:
            prefix = (isin or "").upper()
            for key in [k for k in _cache if k[0] == prefix]:
                _cache.pop(key, None)
    return 0


# =============================================================================
# Public API
# =============================================================================

def get_product_with_meta(
        isin: str, crypto: str, language: str = "en",
        max_age: Optional[float] = None,
        include_composition: bool = False) -> Tuple[Dict, float, bool]:
    """
    Return (normalised product, fetch timestamp, from_cache).

    The cache key includes the canonical crypto because each coin has its own
    performance data. The cached document always contains the full composition;
    `include_composition` only controls the returned copy.
    """
    isin = (isin or "").upper()
    validate(isin)
    canonical_crypto = normalise_crypto(crypto)
    language = "en"  # Bitwise responses are always English
    key = _cache_key(isin, canonical_crypto, language)

    cached = _cache_lookup(key, max_age=max_age)
    if cached is not None:
        data, timestamp = cached
        return select_composition(data, include_composition), timestamp, True

    document = _get_json(ETC_INFO_URL)
    fetched_at = time.time()
    data = normalize_etc_info(
        document, isin, canonical_crypto, fetched_at,
        include_composition=True)
    _cache_store(key, data)
    return select_composition(data, include_composition), fetched_at, False
