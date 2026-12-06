#!/usr/bin/env python3
"""
amundi_client - Amundi ETF provider for the HTTP API.

Amundi exposes an internal JSON API that requires an explicit payload listing
the characteristics, metrics, breakdowns and composition fields to return.
This module builds that payload, performs the POST with the standard library,
normalises the response into the API's stable shape and keeps an in-memory TTL
cache. `api_service` treats it like the JustETF scraper: cache-first, typed
errors and best-effort persistence.

Configuration (environment variables, see `.env.example`):
- `AMUNDI_API_TIMEOUT`  request timeout in seconds (default 30)
- `AMUNDI_PAYLOAD_FILE` optional JSON file merged over the curated payload
- `AMUNDI_CA_BUNDLE`    optional CA bundle; defaults to certifi when installed
- `ETF_API_CACHE_TTL`   in-memory TTL when no per-call `max_age` is given
"""
import copy
import gzip
import json
import logging
import os
import socket
import ssl
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:  # certifi fixes Amundi's chain on Windows; the client still works without it.
    import certifi
except ImportError:  # pragma: no cover - exercised only in minimal installs
    certifi = None

import JustETFScraper_modern as scraper

logger = logging.getLogger("justetf.amundi")

PRODUCT_URL = "https://www.amundietf.es/mapi/ProductAPI/getProductsData"
LINK_URL = (
    "https://www.amundietf.es/mapi/PageContentAPI/"
    "getProductsLinkByProductIdsAndContext"
)

# The product endpoint accepts this minimal context. The link endpoint needs a
# profile to disambiguate the individual/professional product pages.
PRODUCT_CONTEXT = {
    "countryCode": "ESP",
    "countryName": "Spain",
    "googleCountryCode": "ES",
    "domainName": "www.amundietf.es",
    "languageCode": "es",
    "userProfileName": "RETAIL",
}
LINK_CONTEXT = {
    "countryCode": "ESP",
    "languageCode": "es",
    "userProfileName": "RETAIL",
}

HEADERS = {
    "Referer": "https://www.amundietf.es/",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/158.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
}

DEFAULT_UPSTREAM_TIMEOUT_SECONDS = 30.0
DEFAULT_CACHE_TTL_SECONDS = 300.0
MAX_CACHE_AGE_SECONDS = 86400.0

# Field codes verified against Amundi's product-page payload.
DEFAULT_CHARACTERISTICS = [
    "ISIN",
    "SHARE_MARKETING_NAME",
    "FUND_FUND_NAME",
    "TICKER",
    "TER",
    "AUM",
    "BENCHMARK_NAME",
    "INVESTMENT_OBJECTIVE",
    "REPLICATION_METHODOLOGY",
    "FUND_REPLICATION_METHODOLOGY",
    "DISTRIBUTION_POLICY",
    "FUND_SFDR_CLASSIFICATION",
    "CURRENCY",
    "CURRENCY_HEDGE",
    "SRRI",
    "LAUNCH_DATE",
    "DOMICILE",
    "FUND_DOMICILATION_COUNTRY",
    "FUND_ISSUER",
    "ASSET_CLASS",
    "SUBASSET_CLASS",
    "INVESTMENT_ZONE",
    "STRATEGY",
    "FUND_LEGAL_FORM",
]
DEFAULT_METRICS = [
    {"indicator": indicator, "period": period}
    for indicator in (
        "shareAnnualizedPerformance",
        "benchmarkAnnualizedPerformance",
    )
    for period in ("ONE_YEAR", "THREE_YEARS", "FIVE_YEARS", "TEN_YEARS")
]
DEFAULT_AGGREGATION_FIELDS = [
    "INDEX_TOP10",
    "INDEX_COUNTRIES",
    "INDEX_SECTORS",
    "FUND_TOP10",
    "FUND_COUNTRIES",
    "FUND_SECTORS",
]
DEFAULT_COMPOSITION_FIELDS = [
    "date",
    "type",
    "bbg",
    "isin",
    "name",
    "weight",
    "quantity",
    "currency",
    "sector",
    "country",
    "countryOfRisk",
]

PERIOD_LABELS = {
    "ONE_YEAR": "1y",
    "THREE_YEARS": "3y",
    "FIVE_YEARS": "5y",
    "TEN_YEARS": "10y",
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
    """Current Amundi request timeout (read on every call for tests/config)."""
    return max(
        1.0,
        _env_float("AMUNDI_API_TIMEOUT", DEFAULT_UPSTREAM_TIMEOUT_SECONDS),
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
# Payload
# =============================================================================

def _deep_merge(base: Dict, override: Dict) -> Dict:
    """Merge `override` into a copy of `base` (dicts recurse, values replace)."""
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _curated_payload(isin: str) -> Dict[str, Any]:
    return {
        "productIds": [isin.upper()],
        "productType": "PRODUCT",
        "filters": [],
        "context": dict(PRODUCT_CONTEXT),
        "characteristics": list(DEFAULT_CHARACTERISTICS),
        "metrics": copy.deepcopy(DEFAULT_METRICS),
        "breakDown": {"aggregationFields": list(DEFAULT_AGGREGATION_FIELDS)},
        "composition": {
            "compositionFields": list(DEFAULT_COMPOSITION_FIELDS),
        },
    }


def build_payload(isin: str) -> Dict[str, Any]:
    """
    Build the POST body for `getProductsData`.

    `AMUNDI_PAYLOAD_FILE`, when set, is merged over the curated payload so a
    browser capture can be used without a code change. `productIds` always
    points at the requested ISIN, even when the override contains its own list.
    """
    payload = _curated_payload(isin)
    path = (os.environ.get("AMUNDI_PAYLOAD_FILE") or "").strip()
    if path:
        with open(path, encoding="utf-8") as handle:
            override = json.load(handle)
        if not isinstance(override, dict):
            raise ValueError("AMUNDI_PAYLOAD_FILE must contain a JSON object")
        payload = _deep_merge(payload, override)
    payload["productIds"] = [isin.upper()]
    return payload


# =============================================================================
# HTTP / TLS
# =============================================================================

def _ssl_context() -> ssl.SSLContext:
    bundle = (os.environ.get("AMUNDI_CA_BUNDLE") or "").strip()
    if bundle:
        return ssl.create_default_context(cafile=bundle)
    if certifi is not None:
        try:
            return ssl.create_default_context(cafile=certifi.where())
        except Exception:  # fall back to the platform trust store
            logger.warning("certifi bundle unusable; using default CA store",
                           exc_info=True)
    return ssl.create_default_context()


def _post_json(url: str, payload: Dict) -> Any:
    """POST JSON to Amundi, translating failures into the scraper's errors."""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=data, headers=HEADERS, method="POST")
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
                "ETF not found on Amundi") from exc
        raise scraper.UpstreamError(
            f"Amundi returned HTTP {exc.code}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise scraper.UpstreamTimeoutError(
            f"Amundi request timed out after {timeout:.0f}s") from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)) or \
                "timed out" in str(reason).lower():
            raise scraper.UpstreamTimeoutError(
                f"Amundi request timed out after {timeout:.0f}s") from exc
        raise scraper.UpstreamError(
            f"Could not reach Amundi: {reason}") from exc
    except OSError as exc:
        raise scraper.UpstreamError(f"Could not reach Amundi: {exc}") from exc

    try:
        return json.loads(text)
    except ValueError as exc:
        raise scraper.UpstreamError("Amundi returned invalid JSON") from exc


def _fetch_url(isin: str) -> Optional[str]:
    """Resolve the public product-page URL; any failure means `None`."""
    try:
        data = _post_json(
            LINK_URL,
            {"productIds": [isin], "context": dict(LINK_CONTEXT)},
        )
    except Exception:
        logger.info("Amundi product URL unavailable for %s", isin)
        return None
    if not isinstance(data, dict):
        return None
    url = data.get(isin) or data.get(isin.upper()) or data.get(isin.lower())
    if not url:
        for key, value in data.items():
            if str(key).upper() == isin.upper():
                url = value
                break
    if not url:
        return None
    url = str(url)
    if not url.startswith(("http://", "https://")):
        url = "https://" + url.lstrip("/")
    return url


def _fetch_live(isin: str) -> Tuple[Dict, Optional[str]]:
    """Fetch one product and, best-effort, its public page URL."""
    data = _post_json(PRODUCT_URL, build_payload(isin))
    if not isinstance(data, dict):
        raise scraper.UpstreamError("Amundi returned an unexpected response")
    products = data.get("products")
    if not isinstance(products, list):
        raise scraper.UpstreamError("Amundi returned an unexpected response")
    if not products:
        raise scraper.ETFNotFoundError(f"ETF not found on Amundi: {isin}")
    product = products[0]
    if not isinstance(product, dict):
        raise scraper.UpstreamError("Amundi returned an unexpected product")
    return product, _fetch_url(isin)


# =============================================================================
# Normalisation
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
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _integer(value: Any) -> Optional[int]:
    number = _number(value)
    if number is None:
        return None
    return int(number)


def _weight_pct(value: Any) -> Optional[float]:
    number = _number(value)
    if number is None:
        return None
    return round(number * 100.0, 2)


def _breakdown(product: Dict, field: str,
               prefer_adjusted: bool = False) -> List[Dict]:
    entries: List[Dict] = []
    for breakdown in product.get("breakDowns") or []:
        if not isinstance(breakdown, dict):
            continue
        if breakdown.get("aggregationField") != field:
            continue
        for item in breakdown.get("breakDownData") or []:
            if not isinstance(item, dict):
                continue
            if prefer_adjusted:
                weight = item.get("adjustedWeight")
                if weight is None:
                    weight = item.get("weight")
            else:
                weight = item.get("weight")
                if weight is None:
                    weight = item.get("adjustedWeight")
            entries.append({
                "name": _text(item.get("aggregationName")),
                "weight_pct": _weight_pct(weight),
            })
        break
    return entries


def _breakdown_weight_pct(product: Dict, field: str,
                          prefer_adjusted: bool = True) -> float:
    """Sum a breakdown's raw weights before rounding, then convert to pct."""
    for breakdown in product.get("breakDowns") or []:
        if not isinstance(breakdown, dict):
            continue
        if breakdown.get("aggregationField") != field:
            continue
        total = 0.0
        for item in breakdown.get("breakDownData") or []:
            if not isinstance(item, dict):
                continue
            if prefer_adjusted:
                weight = item.get("adjustedWeight")
                if weight is None:
                    weight = item.get("weight")
            else:
                weight = item.get("weight")
                if weight is None:
                    weight = item.get("adjustedWeight")
            number = _number(weight)
            if number is not None:
                total += number
        return round(total * 100.0, 2)
    return 0.0


def _select_objective(objectives: Any, language: str) -> Optional[str]:
    if not isinstance(objectives, list):
        return None
    requested = (language or "en").lower()
    primary = requested.split("-")[0]
    for item in objectives:
        if not isinstance(item, dict):
            continue
        value = item.get("language")
        if value is not None and str(value).lower() == requested:
            return _text(item.get("content"))
    for item in objectives:
        if not isinstance(item, dict):
            continue
        value = item.get("language")
        if value is not None and str(value).lower().split("-")[0] == primary:
            return _text(item.get("content"))
    for item in objectives:
        if isinstance(item, dict):
            content = _text(item.get("content"))
            if content:
                return content
    return None


def _performance(metrics: Any) -> Dict[str, Dict[str, float]]:
    share: Dict[str, float] = {}
    benchmark: Dict[str, float] = {}
    for metric in metrics or []:
        if not isinstance(metric, dict):
            continue
        label = PERIOD_LABELS.get(str(metric.get("period") or "").upper())
        value = _number(metric.get("value"))
        if label is None or value is None:
            continue
        indicator = metric.get("indicator")
        if indicator == "shareAnnualizedPerformance":
            share[label] = round(value * 100.0, 2)
        elif indicator == "benchmarkAnnualizedPerformance":
            benchmark[label] = round(value * 100.0, 2)
    result: Dict[str, Dict[str, float]] = {}
    if share:
        result["share_annualized_pct"] = share
    if benchmark:
        result["benchmark_annualized_pct"] = benchmark
    return result


def _composition(product: Dict) -> List[Dict]:
    composition = product.get("composition") or {}
    positions: List[Dict] = []
    for item in composition.get("compositionData") or []:
        if not isinstance(item, dict):
            continue
        characteristics = item.get("compositionCharacteristics") or {}
        weight = characteristics.get("weight")
        if weight is None:
            weight = item.get("weight")
        positions.append({
            "date": _text(characteristics.get("date")),
            "type": _text(characteristics.get("type")),
            "isin": _text(characteristics.get("isin")),
            "name": _text(characteristics.get("name")),
            "weight_pct": _weight_pct(weight),
            "currency": _text(characteristics.get("currency")),
            "sector": _text(characteristics.get("sector")),
            "country": _text(characteristics.get("country")),
            "country_of_risk": _text(characteristics.get("countryOfRisk")),
        })
    return positions


def _characteristics(product: Dict) -> Dict[str, Any]:
    values = product.get("characteristics") or {}
    return {
        "ter": _number(values.get("TER")),
        "aum": _number(values.get("AUM")),
        "benchmark": _text(values.get("BENCHMARK_NAME")),
        "replication_method": _text(
            values.get("REPLICATION_METHODOLOGY")
            or values.get("FUND_REPLICATION_METHODOLOGY")),
        "distribution_policy": _text(values.get("DISTRIBUTION_POLICY")),
        "sfdr_classification": _text(values.get("FUND_SFDR_CLASSIFICATION")),
        "srri": _integer(values.get("SRRI")),
        "launch_date": _text(values.get("LAUNCH_DATE")),
        "domicile": _text(
            values.get("DOMICILE") or values.get("FUND_DOMICILATION_COUNTRY")),
        "issuer": _text(values.get("FUND_ISSUER")),
        "asset_class": _text(values.get("ASSET_CLASS")),
        "sub_asset_class": _text(values.get("SUBASSET_CLASS")),
        "investment_zone": _text(values.get("INVESTMENT_ZONE")),
        "strategy": _text(values.get("STRATEGY")),
        "legal_form": _text(values.get("FUND_LEGAL_FORM")),
        "currency": _text(values.get("CURRENCY")),
        "currency_hedged": values.get("CURRENCY_HEDGE"),
    }


def normalize_product(product: Dict, isin: str, language: str,
                      fetched_at: float, url: Optional[str] = None,
                      include_composition: bool = False) -> Dict[str, Any]:
    """Map an Amundi product document into the stable API shape."""
    characteristics = product.get("characteristics") or {}
    composition = product.get("composition") or {}

    holdings = _breakdown(product, "INDEX_TOP10", prefer_adjusted=True)
    countries = _breakdown(product, "INDEX_COUNTRIES")
    sectors = _breakdown(product, "INDEX_SECTORS")
    fund_holdings = _breakdown(product, "FUND_TOP10", prefer_adjusted=True)
    fund_countries = _breakdown(product, "FUND_COUNTRIES")
    fund_sectors = _breakdown(product, "FUND_SECTORS")

    top_10_weight = _breakdown_weight_pct(
        product, "INDEX_TOP10", prefer_adjusted=True)

    product_id = _text(product.get("productId")) or isin
    return {
        "isin": _text(characteristics.get("ISIN")) or isin,
        "product_id": product_id,
        "name": (_text(characteristics.get("SHARE_MARKETING_NAME"))
                 or _text(characteristics.get("FUND_FUND_NAME"))),
        "ticker": _text(characteristics.get("TICKER")),
        "url": url,
        "language": (language or "en").lower(),
        "investment_objective": _select_objective(
            characteristics.get("INVESTMENT_OBJECTIVE"), language),
        "characteristics": _characteristics(product),
        "num_holdings": _integer(composition.get("totalNumberOfInstruments")),
        "top_10_weight_pct": top_10_weight,
        "holdings": holdings,
        "countries": countries,
        "sectors": sectors,
        "fund_holdings": fund_holdings,
        "fund_countries": fund_countries,
        "fund_sectors": fund_sectors,
        "performance": _performance(product.get("metrics")),
        "composition": _composition(product) if include_composition else None,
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
    return (isin.upper(), (language or "en").lower())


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
    """Clear the Amundi in-memory cache (all entries or one key/ISIN)."""
    with _cache_lock:
        if isin is None:
            _cache.clear()
        elif language is not None:
            _cache.pop(_cache_key(isin, language), None)
        else:
            prefix = (isin or "").upper()
            for key in [k for k in _cache if k[0] == prefix]:
                _cache.pop(key, None)
    return 0


# =============================================================================
# Public API
# =============================================================================

def validate(isin: str) -> None:
    """Raise `InvalidISINError` for a malformed ISIN."""
    value = (isin or "").upper()
    if not (len(value) == 12
            and not value[0].isnumeric()
            and not value[1].isnumeric()):
        raise scraper.InvalidISINError(
            "Bad ISIN format, please check the ISIN code")


def get_product_with_meta(
        isin: str, language: str = "en", max_age: Optional[float] = None,
        include_composition: bool = False) -> Tuple[Dict, float, bool]:
    """
    Return (normalised product, fetch timestamp, from_cache).

    The cache key includes `language` because the selected investment
    objective differs per language. The cached document always contains the
    full composition; `include_composition` only controls the returned copy.
    """
    isin = (isin or "").upper()
    validate(isin)
    language = (language or "en").lower()
    key = _cache_key(isin, language)

    cached = _cache_lookup(key, max_age=max_age)
    if cached is not None:
        data, timestamp = cached
        return select_composition(data, include_composition), timestamp, True

    product, url = _fetch_live(isin)
    fetched_at = time.time()
    data = normalize_product(
        product, isin, language, fetched_at, url=url,
        include_composition=True)
    _cache_store(key, data)
    return select_composition(data, include_composition), fetched_at, False
