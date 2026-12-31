#!/usr/bin/env python3
"""
xtrackers_client - Xtrackers (DWS) ETF provider for the HTTP API.

Xtrackers publishes its constituent (holdings) list as an `.xlsx` download
per ISIN at `etf.deutsche-am.com/etfdata/export/{locale}/excel/product/
constituent/{isin}`. This module downloads the workbook bytes with the
standard library, parses it with pandas (openpyxl engine) from an in-memory
BytesIO, normalises the result into the API's stable shape and keeps an
in-memory TTL cache. `api_service` treats it like the Amundi, BlackRock,
Invesco and J.P. Morgan clients: cache-first, typed errors and best-effort
persistence.

Configuration (environment variables, see `.env.example`):
- `XTRACKERS_API_TIMEOUT`  request timeout in seconds (default 30)
- `XTRACKERS_CA_BUNDLE`    optional CA bundle; defaults to certifi when installed
- `ETF_API_CACHE_TTL`      in-memory TTL when no per-call `max_age` is given

Requires `pandas` and `openpyxl` (declared in `requirements.txt`). pandas is
imported inside the parsing helper so a broken install cannot take down the
whole API on import.
"""
import copy
import gzip
import logging
import os
import re
import socket
import ssl
import threading
import time
from datetime import datetime, timezone
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:  # certifi fixes the chain on some platforms; the client works without it.
    import certifi
except ImportError:  # pragma: no cover - exercised only in minimal installs
    certifi = None

import JustETFScraper_modern as scraper

logger = logging.getLogger("justetf.xtrackers")

# =============================================================================
# Upstream endpoints
# =============================================================================

BASE_URL = "https://etf.deutsche-am.com/etfdata/export"

HEADERS = {
    "Referer": "https://etf.deutsche-am.com/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/158.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Encoding": "gzip",
}

DEFAULT_UPSTREAM_TIMEOUT_SECONDS = 30.0
DEFAULT_CACHE_TTL_SECONDS = 300.0
MAX_CACHE_AGE_SECONDS = 86400.0

_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")

# Verified export locales (Dec 2026). Only the country/industry/security-type
# labels change per locale.
LOCALE_MAP = {
    "en": "GBR/ENG",
    "es": "ESP/SPA",
    "it": "ITA/ITA",
    "de": "DEU/DEU",
}

SUPPORTED_LANGUAGES = set(LOCALE_MAP.keys())


# =============================================================================
# Configuration helpers
# =============================================================================

def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


def timeout_seconds() -> float:
    """Current Xtrackers request timeout (read on every call for tests/config)."""
    return max(
        1.0,
        _env_float("XTRACKERS_API_TIMEOUT", DEFAULT_UPSTREAM_TIMEOUT_SECONDS),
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
    bundle = (os.environ.get("XTRACKERS_CA_BUNDLE") or "").strip()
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

def _get_bytes(url: str) -> bytes:
    """GET raw bytes from Xtrackers, translating failures into typed errors.

    Xtrackers answers unknown ISINs with an HTML error page (HTTP 500), not
    a 404. The HTTP error body is returned so the caller can detect the
    non-workbook content via the PK magic check and map it to 404.
    """
    request = Request(url, headers=HEADERS, method="GET")
    timeout = timeout_seconds()
    try:
        with urlopen(request, timeout=timeout, context=_ssl_context()) as response:
            body = response.read()
            if body[:2] == b"\x1f\x8b":
                body = gzip.decompress(body)
            return body
    except HTTPError as exc:
        # Read the error body: Xtrackers returns an HTML error page with
        # HTTP 500 for unknown ISINs. The PK magic check in the parser
        # will detect this and raise ETFNotFoundError.
        try:
            body = exc.read()
            if not body:
                raise scraper.UpstreamError(
                    f"Xtrackers returned HTTP {exc.code}") from exc
            if body[:2] == b"\x1f\x8b":
                body = gzip.decompress(body)
            return body
        except scraper.UpstreamError:
            raise
        except Exception:
            raise scraper.UpstreamError(
                f"Xtrackers returned HTTP {exc.code}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise scraper.UpstreamTimeoutError(
            f"Xtrackers request timed out after {timeout:.0f}s") from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)) or \
                "timed out" in str(reason).lower():
            raise scraper.UpstreamTimeoutError(
                f"Xtrackers request timed out after {timeout:.0f}s") from exc
        raise scraper.UpstreamError(
            f"Could not reach Xtrackers: {reason}") from exc
    except OSError as exc:
        raise scraper.UpstreamError(f"Could not reach Xtrackers: {exc}") from exc


# =============================================================================
# Value helpers
# =============================================================================

def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        # Placeholder values used by Xtrackers
        if value in ("-", ""):
            return None
        return value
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
    return None


# =============================================================================
# ISIN validation and language normalization
# =============================================================================

def validate(isin: str) -> None:
    """Raise `InvalidISINError` for a malformed ISIN."""
    value = (isin or "").strip().upper()
    if not _ISIN_RE.fullmatch(value):
        raise scraper.InvalidISINError(
            "Bad ISIN format, please check the ISIN code")


def normalise_language(language: str) -> str:
    """
    Normalise a language tag to its canonical primary subtag.

    Raises `UnsupportedLanguageError` for languages outside the verified
    export locales (en, es, it, de).
    """
    value = (language or "en").strip().lower()
    primary = value.split("-")[0]
    if primary not in SUPPORTED_LANGUAGES:
        raise scraper.UnsupportedLanguageError(
            f"Language '{language}' is not supported by Xtrackers. "
            f"Supported: {', '.join(sorted(SUPPORTED_LANGUAGES))}")
    return primary


def export_locale(language: str) -> str:
    """Return the Xtrackers export locale for a canonical language."""
    canonical = normalise_language(language)
    return LOCALE_MAP[canonical]


def constituent_url(isin: str, language: str = "en") -> str:
    """Build the constituent .xlsx download URL for an ISIN and language."""
    isin = (isin or "").strip().upper()
    validate(isin)
    locale = export_locale(language)
    return f"{BASE_URL}/{locale}/excel/product/constituent/{isin}"


# =============================================================================
# Workbook parsing
# =============================================================================

def _parse_workbook(body: bytes, isin: str, language: str,
                    fetched_at: float,
                    include_composition: bool = True) -> Dict[str, Any]:
    """
    Parse the Xtrackers constituent .xlsx workbook into the stable API shape.

    The workbook's first sheet is named by date (e.g. `2026-12-31`). Row 1 is
    empty, row 2 holds a legal disclaimer, row 4 is the header row
    (`Name, ISIN, Country, Currency, Exchange, Type of Security, Rating,
    Primary Listing, Industry Classification, Weighting`, preceded by an
    unnamed rank column), and data rows follow.

    Raises `ETFNotFoundError` when the body is not a workbook (HTML error
    page) and `UpstreamError` when the workbook is malformed.
    """
    # Check the zip magic: a non-workbook body (HTML error page) means the
    # ISIN is unknown to Xtrackers, regardless of the HTTP status.
    if not body.startswith(b"PK"):
        raise scraper.ETFNotFoundError(
            f"ETF not found on Xtrackers: {isin}")

    try:
        import pandas as pd
    except ImportError as exc:
        raise scraper.UpstreamError(
            "pandas is required to parse Xtrackers workbooks") from exc

    try:
        # Read the first sheet with no header row; we locate the header
        # dynamically to tolerate preamble changes.
        excel_file = pd.ExcelFile(BytesIO(body), engine="openpyxl")
        sheet_name = excel_file.sheet_names[0] if excel_file.sheet_names else None
        df = pd.read_excel(
            BytesIO(body), engine="openpyxl", sheet_name=0, header=None)
    except Exception as exc:
        raise scraper.UpstreamError(
            f"Could not parse Xtrackers workbook: {exc}") from exc

    as_of_date = _iso_date(sheet_name)

    # Locate the header row containing ISIN and Weighting.
    header_row_idx = None
    for idx in range(min(len(df), 20)):
        row_values = [str(v).strip() for v in df.iloc[idx].tolist()]
        if "ISIN" in row_values and "Weighting" in row_values:
            header_row_idx = idx
            break

    if header_row_idx is None:
        raise scraper.UpstreamError(
            "Xtrackers workbook has no recognizable header row")

    header_values = [str(v).strip() if v is not None else ""
                     for v in df.iloc[header_row_idx].tolist()]

    # Build column name -> index mapping. Skip the unnamed rank column.
    col_map: Dict[str, int] = {}
    for col_idx, name in enumerate(header_values):
        if name and name not in col_map:
            col_map[name] = col_idx

    required = ["Name", "ISIN", "Country", "Currency", "Weighting"]
    for col in required:
        if col not in col_map:
            raise scraper.UpstreamError(
                f"Xtrackers workbook is missing required column: {col}")

    # Optional columns (may be absent in some exports)
    optional_cols = [
        "Exchange", "Type of Security", "Rating", "Primary Listing",
        "Industry Classification",
    ]

    # Parse data rows below the header.
    positions: List[Dict[str, Any]] = []
    for row_idx in range(header_row_idx + 1, len(df)):
        row = df.iloc[row_idx]

        def get(col: str) -> Any:
            idx = col_map.get(col)
            if idx is None or idx >= len(row):
                return None
            return row.iloc[idx]

        name = _text(get("Name"))
        row_isin = _text(get("ISIN"))
        weight = _number(get("Weighting"))

        # Skip completely empty rows (no name, no ISIN, no weight).
        # Rows with placeholder values like '-' are kept with null fields.
        if name is None and row_isin is None and weight is None:
            continue

        position: Dict[str, Any] = {
            "name": name,
            "isin": row_isin,
            "weight": weight,
            "country": _text(get("Country")),
            "currency": _text(get("Currency")),
            "sector": _text(get("Industry Classification")),
            "exchange": _text(get("Exchange")),
            "security_type": _text(get("Type of Security")),
            "rating": _text(get("Rating")),
            "primary_listing": _text(get("Primary Listing")),
        }
        positions.append(position)

    if not positions:
        raise scraper.UpstreamError(
            "Xtrackers workbook contains no constituent rows")

    return normalize_product(
        positions, isin, language, as_of_date, fetched_at,
        include_composition=include_composition)


# =============================================================================
# Normalisation
# =============================================================================

def _sorted_positions(positions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Sort positions by weight descending and convert weights to percentages."""
    result = []
    for pos in positions:
        weight = pos.get("weight")
        result.append({
            "name": pos.get("name"),
            "isin": pos.get("isin"),
            "weight_pct": round(weight * 100.0, 2) if weight is not None else None,
            "sector": pos.get("sector"),
            "country": pos.get("country"),
            "currency": pos.get("currency"),
            # Composition-only fields
            "exchange": pos.get("exchange"),
            "rating": pos.get("rating"),
            "primary_listing": pos.get("primary_listing"),
            "security_type": pos.get("security_type"),
        })
    result.sort(
        key=lambda item: item["weight_pct"]
        if item["weight_pct"] is not None else float("-inf"),
        reverse=True)
    return result


def _aggregate(positions: List[Dict[str, Any]], column: str,
               limit: int = 5) -> List[Dict[str, Any]]:
    """Aggregate raw fractional weights per name, convert to percentages."""
    totals: Dict[str, float] = {}
    for pos in positions:
        name = pos.get(column)
        weight = pos.get("weight")
        if name is None or weight is None:
            continue
        totals[name] = totals.get(name, 0.0) + weight
    ordered = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    return [{"name": name, "weight_pct": round(weight * 100.0, 2)}
            for name, weight in ordered[:limit]]


def _holding_position(pos: Dict[str, Any]) -> Dict[str, Any]:
    """Project a position to the holdings shape (no composition-only fields)."""
    return {
        "name": pos.get("name"),
        "isin": pos.get("isin"),
        "weight_pct": pos.get("weight_pct"),
        "sector": pos.get("sector"),
        "country": pos.get("country"),
        "currency": pos.get("currency"),
    }


def _composition_position(pos: Dict[str, Any]) -> Dict[str, Any]:
    """Project a position to the full composition shape."""
    return {
        "name": pos.get("name"),
        "isin": pos.get("isin"),
        "weight_pct": pos.get("weight_pct"),
        "sector": pos.get("sector"),
        "country": pos.get("country"),
        "currency": pos.get("currency"),
        "exchange": pos.get("exchange"),
        "rating": pos.get("rating"),
        "primary_listing": pos.get("primary_listing"),
        "security_type": pos.get("security_type"),
    }


def normalize_product(positions: List[Dict[str, Any]], isin: str,
                      language: str, as_of_date: Optional[str],
                      fetched_at: float,
                      include_composition: bool = False) -> Dict[str, Any]:
    """Map parsed constituent positions into the stable API shape."""
    canonical_language = normalise_language(language)
    sorted_positions = _sorted_positions(positions)

    raw_weights = sorted(
        (p["weight"] for p in positions if p.get("weight") is not None),
        reverse=True)
    top_10_weight = round(sum(raw_weights[:10]) * 100.0, 2)

    holdings = [_holding_position(p) for p in sorted_positions[:10]]
    composition = ([_composition_position(p) for p in sorted_positions]
                   if include_composition else None)

    return {
        "isin": isin,
        "product_id": isin,
        "name": None,
        "ticker": None,
        "url": None,
        "language": canonical_language,
        "as_of_date": as_of_date,
        "characteristics": {},
        "num_holdings": len(positions),
        "top_10_weight_pct": top_10_weight,
        "holdings": holdings,
        "countries": _aggregate(positions, "country", 5),
        "sectors": _aggregate(positions, "sector", 5),
        "performance": {},
        "composition": composition,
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
    return (isin.upper(), normalise_language(language))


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
    """Clear the Xtrackers in-memory cache (all entries or one ISIN)."""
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

def _fetch_live(isin: str, language: str) -> Dict:
    """Fetch and parse one product's constituent workbook."""
    url = constituent_url(isin, language)
    body = _get_bytes(url)
    fetched_at = time.time()
    return _parse_workbook(body, isin, language, fetched_at)


def get_product_with_meta(
        isin: str, language: str = "en", max_age: Optional[float] = None,
        include_composition: bool = False) -> Tuple[Dict, float, bool]:
    """
    Return (normalised product, fetch timestamp, from_cache).

    The cache key includes the canonical language because country/industry
    labels differ per export locale. The cached document always contains the
    full composition; `include_composition` only controls the returned copy.
    """
    isin = (isin or "").strip().upper()
    validate(isin)
    canonical_language = normalise_language(language)
    key = _cache_key(isin, canonical_language)

    cached = _cache_lookup(key, max_age=max_age)
    if cached is not None:
        data, timestamp = cached
        return select_composition(data, include_composition), timestamp, True

    data = _fetch_live(isin, canonical_language)
    fetched_at = time.time()
    # Re-stamp scraped_at with the actual fetch time.
    data["scraped_at"] = datetime.fromtimestamp(
        fetched_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _cache_store(key, data)
    return select_composition(data, include_composition), fetched_at, False
