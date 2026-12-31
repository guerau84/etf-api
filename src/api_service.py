#!/usr/bin/env python3
"""
api_service - business logic for the JustETF, Amundi, BlackRock, Invesco,
J.P. Morgan, Xtrackers and WisdomTree HTTP API.

This module deliberately does not import FastAPI: it can be used (and tested)
without the web framework. It implements the cache-first strategy for both
sources:

1. PostgreSQL persistent snapshot (fresh within the TTL) -> instant response
2. In-memory provider cache (fresh within the TTL)      -> no network
3. Live JustETF scrape, Amundi, iShares, Invesco, J.P. Morgan or Xtrackers
   request                                                -> store best-effort

Additional concurrency controls:
- a per-(source, isin, language) lock to prevent cache stampedes
- a global semaphore limiting concurrent upstream requests

Failures are raised as typed exceptions; `api.py` maps them to HTTP status
codes. The database is always best-effort: an outage never breaks `/etf`,
`/amundi`, `/blackrock`, `/invesco`, `/jpmorgan` or `/xtrackers`.
"""
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

# Import postgres_store first: it loads `.env` at import time, so the scraper
# picks up ETF_API_* settings from the same file.
import postgres_store as db_store  # noqa: E402  (import order is intentional)
import JustETFScraper_modern as scraper  # noqa: E402
import amundi_client  # noqa: E402
import blackrock_client  # noqa: E402
import bitwiseinvestments_client  # noqa: E402
import invesco_client  # noqa: E402
import jpmorgan_client  # noqa: E402
import wisdomtree_client  # noqa: E402
import xtrackers_client  # noqa: E402

logger = logging.getLogger("justetf.api")

API_VERSION = "1.0.0"
MAX_MAX_AGE_SECONDS = 86400


# =============================================================================
# Configuration
# =============================================================================

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return int(default)


CACHE_TTL_SECONDS = max(0, _env_int("ETF_API_CACHE_TTL", 300))
SCRAPE_CONCURRENCY = max(1, _env_int("ETF_API_SCRAPE_CONCURRENCY", 3))
SCRAPE_QUEUE_TIMEOUT_SECONDS = max(
    1.0, float(getattr(scraper, "UPSTREAM_TIMEOUT_SECONDS", 15.0)))


# =============================================================================
# Service-level errors (translated to HTTP by api.py)
# =============================================================================

class ServerBusyError(Exception):
    """Too many concurrent upstream scrapes; ask the client to retry."""


class DatabaseUnavailableError(Exception):
    """The database is not configured or could not be reached."""


# =============================================================================
# Concurrency primitives
# =============================================================================

_scrape_semaphore = threading.BoundedSemaphore(SCRAPE_CONCURRENCY)

_key_locks: Dict[Tuple[str, str, str], threading.Lock] = {}
_key_locks_guard = threading.Lock()


def _get_key_lock(isin: str, language: str,
                  source: str = "justetf") -> threading.Lock:
    key = (source, isin.upper(), language.lower())
    with _key_locks_guard:
        lock = _key_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _key_locks[key] = lock
        return lock


# =============================================================================
# TTL / timestamp helpers
# =============================================================================

def effective_ttl(max_age: Optional[int] = None) -> int:
    """Return the TTL in seconds, honouring a per-request `max_age` override."""
    if max_age is None:
        return CACHE_TTL_SECONDS
    try:
        value = int(max_age)
    except (TypeError, ValueError):
        return CACHE_TTL_SECONDS
    return max(0, min(value, MAX_MAX_AGE_SECONDS))


def _parse_timestamp(value: Any) -> Optional[datetime]:
    """Parse the ISO-8601 timestamps stored by data_models (e.g. ...Z)."""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _age_seconds(value: Any) -> Optional[float]:
    parsed = _parse_timestamp(value)
    if parsed is None:
        return None
    return max(0.0, (datetime.now(timezone.utc) - parsed).total_seconds())


def _iso_from_epoch(timestamp: float) -> str:
    return datetime.fromtimestamp(float(timestamp), timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


# =============================================================================
# Database helpers (best-effort)
# =============================================================================

def database_configured() -> bool:
    return db_store.is_configured()


def _db_get(isin: str, language: str) -> Optional[Dict]:
    """Read a snapshot; return None on miss/failure (best-effort)."""
    if not db_store.is_configured():
        return None
    try:
        snapshot = db_store.get_etf(isin, language)
    except Exception:
        logger.warning("PostgreSQL get_etf failed for %s/%s", isin, language,
                       exc_info=True)
        return None
    if isinstance(snapshot, dict):
        return snapshot
    if snapshot == -1:
        logger.warning("PostgreSQL get_etf returned an error for %s/%s",
                       isin, language)
    return None


def _db_store(data: Dict) -> None:
    """Persist a snapshot; failures are logged but never propagated."""
    if not db_store.is_configured():
        return
    try:
        if db_store.store_etf(data) == -1:
            logger.warning("PostgreSQL store_etf failed for %s/%s",
                           data.get("isin"), data.get("language"))
    except Exception:
        logger.warning("PostgreSQL store_etf raised for %s/%s",
                       data.get("isin"), data.get("language"), exc_info=True)


def _db_get_amundi(isin: str, language: str) -> Optional[Dict]:
    """Read an Amundi snapshot; return None on miss/failure (best-effort)."""
    if not db_store.is_configured():
        return None
    try:
        snapshot = db_store.get_amundi_snapshot(isin, language)
    except Exception:
        logger.warning("PostgreSQL get_amundi_snapshot failed for %s/%s",
                       isin, language, exc_info=True)
        return None
    if isinstance(snapshot, dict):
        return snapshot
    if snapshot == -1:
        logger.warning(
            "PostgreSQL get_amundi_snapshot returned an error for %s/%s",
            isin, language)
    return None


def _db_store_amundi(data: Dict) -> None:
    """Persist an Amundi snapshot; failures are logged, never propagated."""
    if not db_store.is_configured():
        return
    try:
        if db_store.store_amundi_snapshot(data) == -1:
            logger.warning("PostgreSQL store_amundi_snapshot failed for %s/%s",
                           data.get("isin"), data.get("language"))
    except Exception:
        logger.warning("PostgreSQL store_amundi_snapshot raised for %s/%s",
                       data.get("isin"), data.get("language"), exc_info=True)


def _db_get_blackrock(isin: str, language: str) -> Optional[Dict]:
    """Read a BlackRock snapshot; return None on miss/failure (best-effort)."""
    if not db_store.is_configured():
        return None
    try:
        snapshot = db_store.get_blackrock_snapshot(isin, language)
    except Exception:
        logger.warning("PostgreSQL get_blackrock_snapshot failed for %s/%s",
                       isin, language, exc_info=True)
        return None
    if isinstance(snapshot, dict):
        return snapshot
    if snapshot == -1:
        logger.warning(
            "PostgreSQL get_blackrock_snapshot returned an error for %s/%s",
            isin, language)
    return None


def _db_store_blackrock(data: Dict) -> None:
    """Persist a BlackRock snapshot; failures are logged, never propagated."""
    if not db_store.is_configured():
        return
    try:
        if db_store.store_blackrock_snapshot(data) == -1:
            logger.warning(
                "PostgreSQL store_blackrock_snapshot failed for %s/%s",
                data.get("isin"), data.get("language"))
    except Exception:
        logger.warning("PostgreSQL store_blackrock_snapshot raised for %s/%s",
                       data.get("isin"), data.get("language"), exc_info=True)


def _db_get_invesco(isin: str, language: str) -> Optional[Dict]:
    """Read an Invesco snapshot; return None on miss/failure (best-effort)."""
    if not db_store.is_configured():
        return None
    try:
        snapshot = db_store.get_invesco_snapshot(isin, language)
    except Exception:
        logger.warning("PostgreSQL get_invesco_snapshot failed for %s/%s",
                       isin, language, exc_info=True)
        return None
    if isinstance(snapshot, dict):
        return snapshot
    if snapshot == -1:
        logger.warning(
            "PostgreSQL get_invesco_snapshot returned an error for %s/%s",
            isin, language)
    return None


def _db_store_invesco(data: Dict) -> None:
    """Persist an Invesco snapshot; failures are logged, never propagated."""
    if not db_store.is_configured():
        return
    try:
        if db_store.store_invesco_snapshot(data) == -1:
            logger.warning("PostgreSQL store_invesco_snapshot failed for %s/%s",
                           data.get("isin"), data.get("language"))
    except Exception:
        logger.warning("PostgreSQL store_invesco_snapshot raised for %s/%s",
                       data.get("isin"), data.get("language"), exc_info=True)


def _db_get_jpmorgan(isin: str, language: str) -> Optional[Dict]:
    """Read a J.P. Morgan snapshot; return None on miss/failure (best-effort)."""
    if not db_store.is_configured():
        return None
    try:
        snapshot = db_store.get_jpmorgan_snapshot(isin, language)
    except Exception:
        logger.warning("PostgreSQL get_jpmorgan_snapshot failed for %s/%s",
                       isin, language, exc_info=True)
        return None
    if isinstance(snapshot, dict):
        return snapshot
    if snapshot == -1:
        logger.warning(
            "PostgreSQL get_jpmorgan_snapshot returned an error for %s/%s",
            isin, language)
    return None


def _db_store_jpmorgan(data: Dict) -> None:
    """Persist a J.P. Morgan snapshot; failures are logged, never propagated."""
    if not db_store.is_configured():
        return
    try:
        if db_store.store_jpmorgan_snapshot(data) == -1:
            logger.warning("PostgreSQL store_jpmorgan_snapshot failed for %s/%s",
                           data.get("isin"), data.get("language"))
    except Exception:
        logger.warning("PostgreSQL store_jpmorgan_snapshot raised for %s/%s",
                       data.get("isin"), data.get("language"), exc_info=True)


def _db_get_xtrackers(isin: str, language: str) -> Optional[Dict]:
    """Read an Xtrackers snapshot; return None on miss/failure (best-effort)."""
    if not db_store.is_configured():
        return None
    try:
        snapshot = db_store.get_xtrackers_snapshot(isin, language)
    except Exception:
        logger.warning("PostgreSQL get_xtrackers_snapshot failed for %s/%s",
                       isin, language, exc_info=True)
        return None
    if isinstance(snapshot, dict):
        return snapshot
    if snapshot == -1:
        logger.warning(
            "PostgreSQL get_xtrackers_snapshot returned an error for %s/%s",
            isin, language)
    return None


def _db_store_xtrackers(data: Dict) -> None:
    """Persist an Xtrackers snapshot; failures are logged, never propagated."""
    if not db_store.is_configured():
        return
    try:
        if db_store.store_xtrackers_snapshot(data) == -1:
            logger.warning("PostgreSQL store_xtrackers_snapshot failed for %s/%s",
                           data.get("isin"), data.get("language"))
    except Exception:
        logger.warning("PostgreSQL store_xtrackers_snapshot raised for %s/%s",
                       data.get("isin"), data.get("language"), exc_info=True)


def _db_get_wisdomtree(isin: str, language: str) -> Optional[Dict]:
    """Read a WisdomTree snapshot; return None on miss/failure (best-effort)."""
    if not db_store.is_configured():
        return None
    try:
        snapshot = db_store.get_wisdomtree_snapshot(isin, language)
    except Exception:
        logger.warning("PostgreSQL get_wisdomtree_snapshot failed for %s/%s",
                       isin, language, exc_info=True)
        return None
    if isinstance(snapshot, dict):
        return snapshot
    if snapshot == -1:
        logger.warning(
            "PostgreSQL get_wisdomtree_snapshot returned an error for %s/%s",
            isin, language)
    return None


def _db_store_wisdomtree(data: Dict) -> None:
    """Persist a WisdomTree snapshot; failures are logged, never propagated."""
    if not db_store.is_configured():
        return
    try:
        if db_store.store_wisdomtree_snapshot(data) == -1:
            logger.warning("PostgreSQL store_wisdomtree_snapshot failed for %s/%s",
                           data.get("isin"), data.get("language"))
    except Exception:
        logger.warning("PostgreSQL store_wisdomtree_snapshot raised for %s/%s",
                       data.get("isin"), data.get("language"), exc_info=True)


def _db_get_bitwiseinvestments(isin: str, crypto: str,
                                language: str) -> Optional[Dict]:
    """Read a Bitwise Investments snapshot; return None on miss/failure."""
    if not db_store.is_configured():
        return None
    try:
        snapshot = db_store.get_bitwiseinvestments_snapshot(
            isin, crypto, language)
    except Exception:
        logger.warning(
            "PostgreSQL get_bitwiseinvestments_snapshot failed for %s/%s/%s",
            isin, crypto, language, exc_info=True)
        return None
    if isinstance(snapshot, dict):
        return snapshot
    if snapshot == -1:
        logger.warning(
            "PostgreSQL get_bitwiseinvestments_snapshot returned an error "
            "for %s/%s/%s", isin, crypto, language)
    return None


def _db_store_bitwiseinvestments(data: Dict) -> None:
    """Persist a Bitwise Investments snapshot; failures are never propagated."""
    if not db_store.is_configured():
        return
    try:
        if db_store.store_bitwiseinvestments_snapshot(data) == -1:
            holdings = data.get("holdings") or []
            crypto = holdings[0].get("name") if holdings else "Unknown"
            logger.warning(
                "PostgreSQL store_bitwiseinvestments_snapshot failed for "
                "%s/%s/%s", data.get("isin"), crypto, data.get("language"))
    except Exception:
        holdings = data.get("holdings") or []
        crypto = holdings[0].get("name") if holdings else "Unknown"
        logger.warning(
            "PostgreSQL store_bitwiseinvestments_snapshot raised for "
            "%s/%s/%s", data.get("isin"), crypto, data.get("language"),
            exc_info=True)


def close_store() -> None:
    """Close the database pool on application shutdown. Never raises."""
    try:
        db_store.close_pool()
    except Exception:
        logger.warning("Closing the PostgreSQL pool failed", exc_info=True)


# =============================================================================
# Public service API
# =============================================================================

def _result(data: Dict, source: str, cached_at: Optional[str],
            remaining_ttl: int) -> Dict[str, Any]:
    return {
        "data": data,
        "source": source,
        "cached_at": cached_at,
        "remaining_ttl": max(0, int(remaining_ttl)),
    }


def get_etf(isin: str, language: str, fresh: bool = False,
            max_age: Optional[int] = None) -> Dict[str, Any]:
    """
    Return an ETF snapshot using the cache-first strategy.

    Raises the scraper's typed ETFError subclasses and ServerBusyError.
    """
    isin = (isin or "").upper()
    language = (language or "").lower()
    scraper.validate(isin, language)

    ttl = effective_ttl(max_age)

    # 1. Persistent cache (skipped when the client explicitly asks for fresh data)
    if not fresh:
        snapshot = _db_get(isin, language)
        if snapshot is not None:
            age = _age_seconds(snapshot.get("scraped_at"))
            if age is not None and age <= ttl:
                return _result(
                    snapshot, "cache", snapshot.get("scraped_at"),
                    max(0, int(ttl - age)))

    # 2. In-memory cache / live scrape, serialized per (isin, language) to
    #    prevent a cache stampede when several requests arrive together.
    lock = _get_key_lock(isin, language)
    with lock:
        acquired = _scrape_semaphore.acquire(
            timeout=SCRAPE_QUEUE_TIMEOUT_SECONDS)
        if not acquired:
            raise ServerBusyError("Server busy, please retry later")
        try:
            data, fetched_at, from_cache = scraper.get_data_with_meta(
                isin, language, max_age=0 if fresh else ttl)
        finally:
            _scrape_semaphore.release()

        # Only a real scrape is persisted; cache hits are already stored.
        if not from_cache:
            _db_store(data)

        age = max(0.0, time.time() - float(fetched_at))
        if fresh:
            remaining = 0
        elif from_cache:
            remaining = max(0, int(ttl - age))
        else:
            # A live scrape was just stored, so the full TTL is available.
            remaining = ttl
        return _result(
            data, "cache" if from_cache else "scrape",
            _iso_from_epoch(fetched_at), remaining)


def get_popular_etfs(language: str, fresh: bool = False,
                     max_age: Optional[int] = None) -> Dict[str, Any]:
    """
    Return the popular-ETF list using the in-memory cache.

    No PostgreSQL layer in v1: the list is cached per language in the scraper
    process (TTL governed by ETF_API_CACHE_TTL, `max_age` override, `fresh`
    bypass) and serialized with the same per-key lock and scrape semaphore as
    `/etf/{isin}`.

    Raises the scraper's typed ETFError subclasses and ServerBusyError.
    """
    language = (language or "").lower()
    scraper.validate_language(language)

    ttl = effective_ttl(max_age)

    lock = _get_key_lock("POPULAR", language)
    with lock:
        acquired = _scrape_semaphore.acquire(
            timeout=SCRAPE_QUEUE_TIMEOUT_SECONDS)
        if not acquired:
            raise ServerBusyError("Server busy, please retry later")
        try:
            data, fetched_at, from_cache = scraper.get_popular_data_with_meta(
                language, max_age=0 if fresh else ttl)
        finally:
            _scrape_semaphore.release()

    age = max(0.0, time.time() - float(fetched_at))
    if fresh:
        remaining = 0
    elif from_cache:
        remaining = max(0, int(ttl - age))
    else:
        # A live scrape was just cached, so the full TTL is available.
        remaining = ttl
    return _result(
        data, "cache" if from_cache else "scrape",
        _iso_from_epoch(fetched_at), remaining)


def get_etf_count(language: str, fresh: bool = False,
                  max_age: Optional[int] = None) -> Dict[str, Any]:
    """
    Return the total number of ETFs published by the JustETF screener.

    No PostgreSQL layer in v1: the published count is cached per language in
    the scraper process (TTL governed by ETF_API_CACHE_TTL, `max_age` override,
    `fresh` bypass) and serialized with the same per-key lock and scrape
    semaphore as `get_popular_etfs`.

    Raises the scraper's typed ETFError subclasses and ServerBusyError.
    """
    language = (language or "").lower()
    scraper.validate_language(language)

    ttl = effective_ttl(max_age)

    lock = _get_key_lock("ETF_COUNT", language)
    with lock:
        acquired = _scrape_semaphore.acquire(
            timeout=SCRAPE_QUEUE_TIMEOUT_SECONDS)
        if not acquired:
            raise ServerBusyError("Server busy, please retry later")
        try:
            data, fetched_at, from_cache = scraper.get_etf_count_data_with_meta(
                language, max_age=0 if fresh else ttl)
        finally:
            _scrape_semaphore.release()

    age = max(0.0, time.time() - float(fetched_at))
    if fresh:
        remaining = 0
    elif from_cache:
        remaining = max(0, int(ttl - age))
    else:
        # A live scrape was just cached, so the full TTL is available.
        remaining = ttl
    return _result(
        data, "cache" if from_cache else "scrape",
        _iso_from_epoch(fetched_at), remaining)


def get_amundi(isin: str, language: str = "en", fresh: bool = False,
               max_age: Optional[int] = None,
               include_composition: bool = False) -> Dict[str, Any]:
    """
    Return an Amundi ETF snapshot using the same cache-first strategy.

    Order: PostgreSQL snapshot, Amundi in-memory cache, live Amundi call.
    Raises the scraper's typed ETFError subclasses and ServerBusyError.
    """
    isin = (isin or "").upper()
    language = (language or "en").lower()
    amundi_client.validate(isin)

    ttl = effective_ttl(max_age)

    if not fresh:
        snapshot = _db_get_amundi(isin, language)
        if snapshot is not None:
            age = _age_seconds(snapshot.get("scraped_at"))
            if age is not None and age <= ttl:
                return _result(
                    amundi_client.select_composition(
                        snapshot, include_composition),
                    "cache", snapshot.get("scraped_at"),
                    max(0, int(ttl - age)))

    # Serialize per (source, isin, language) so Amundi and JustETF requests
    # for the same ISIN do not block each other, then share the upstream
    # concurrency budget.
    lock = _get_key_lock(isin, language, source="amundi")
    with lock:
        acquired = _scrape_semaphore.acquire(
            timeout=SCRAPE_QUEUE_TIMEOUT_SECONDS)
        if not acquired:
            raise ServerBusyError("Server busy, please retry later")
        try:
            # Always fetch/store the full composition so later requests can
            # expose it without another upstream call.
            data, fetched_at, from_cache = amundi_client.get_product_with_meta(
                isin, language, max_age=0 if fresh else ttl,
                include_composition=True)
        finally:
            _scrape_semaphore.release()

        if not from_cache:
            _db_store_amundi(data)

        age = max(0.0, time.time() - float(fetched_at))
        if fresh:
            remaining = 0
        elif from_cache:
            remaining = max(0, int(ttl - age))
        else:
            remaining = ttl
        return _result(
            amundi_client.select_composition(data, include_composition),
            "cache" if from_cache else "scrape",
            _iso_from_epoch(fetched_at), remaining)


def get_blackrock(identifier: str, region: Optional[str] = None,
                  language: str = "en", fresh: bool = False,
                  max_age: Optional[int] = None,
                  include_composition: bool = False) -> Dict[str, Any]:
    """
    Return a BlackRock/iShares snapshot using the cache-first strategy.

    Order: PostgreSQL snapshot, BlackRock in-memory cache, live iShares call.
    `source_region` in the returned document is the catalog the product was
    resolved from (`us` or `emea`); tickers are resolved through the cached
    catalogs so the persistent snapshot can be keyed by ISIN.

    Raises the scraper's typed ETFError subclasses (including
    `AmbiguousIdentifierError`) and ServerBusyError.
    """
    identifier = (identifier or "").strip().upper()
    # English catalogs only in this change: `language` is accepted for API
    # consistency but the stored/returned document is always English, so the
    # cache keys stay canonical.
    language = "en"
    blackrock_client.validate(identifier)
    normalised_region = blackrock_client.normalise_region(region)

    if blackrock_client.is_isin(identifier):
        db_isin = identifier
    else:
        record, _source_region = blackrock_client.resolve(
            identifier, region=normalised_region)
        db_isin = (record.get("isin") or identifier).upper()

    ttl = effective_ttl(max_age)

    if not fresh:
        snapshot = _db_get_blackrock(db_isin, language)
        if snapshot is not None:
            age = _age_seconds(snapshot.get("scraped_at"))
            if age is not None and age <= ttl:
                return _result(
                    blackrock_client.select_composition(
                        snapshot, include_composition),
                    "cache", snapshot.get("scraped_at"),
                    max(0, int(ttl - age)))

    lock = _get_key_lock(db_isin, language, source="blackrock")
    with lock:
        acquired = _scrape_semaphore.acquire(
            timeout=SCRAPE_QUEUE_TIMEOUT_SECONDS)
        if not acquired:
            raise ServerBusyError("Server busy, please retry later")
        try:
            data, fetched_at, from_cache = \
                blackrock_client.get_product_with_meta(
                    identifier, region=normalised_region, language=language,
                    max_age=0 if fresh else ttl,
                    include_composition=True)
        finally:
            _scrape_semaphore.release()

        if not from_cache:
            _db_store_blackrock(data)

        age = max(0.0, time.time() - float(fetched_at))
        if fresh:
            remaining = 0
        elif from_cache:
            remaining = max(0, int(ttl - age))
        else:
            remaining = ttl
        return _result(
            blackrock_client.select_composition(data, include_composition),
            "cache" if from_cache else "scrape",
            _iso_from_epoch(fetched_at), remaining)


def get_invesco(isin: str, language: str = "es", fresh: bool = False,
                max_age: Optional[int] = None,
                include_composition: bool = False) -> Dict[str, Any]:
    """
    Return an Invesco ETF/ETC snapshot using the cache-first strategy.

    Order: PostgreSQL snapshot, Invesco in-memory cache, live Invesco call.
    The account is fixed to `es_ES`; `language` is accepted for consistency
    but the stored/returned document always uses `es`.

    Raises the scraper's typed ETFError subclasses and ServerBusyError.
    """
    isin = (isin or "").strip().upper()
    # Fixed es_ES account: `language` is accepted for API consistency but the
    # stored/returned document is always Spanish, so cache keys stay canonical.
    language = "es"
    invesco_client.validate(isin)

    ttl = effective_ttl(max_age)

    if not fresh:
        snapshot = _db_get_invesco(isin, language)
        if snapshot is not None:
            age = _age_seconds(snapshot.get("scraped_at"))
            if age is not None and age <= ttl:
                return _result(
                    invesco_client.select_composition(
                        snapshot, include_composition),
                    "cache", snapshot.get("scraped_at"),
                    max(0, int(ttl - age)))

    lock = _get_key_lock(isin, language, source="invesco")
    with lock:
        acquired = _scrape_semaphore.acquire(
            timeout=SCRAPE_QUEUE_TIMEOUT_SECONDS)
        if not acquired:
            raise ServerBusyError("Server busy, please retry later")
        try:
            # Always fetch/store the full composition so later requests can
            # expose it without another upstream call.
            data, fetched_at, from_cache = invesco_client.get_product_with_meta(
                isin, language, max_age=0 if fresh else ttl,
                include_composition=True)
        finally:
            _scrape_semaphore.release()

        if not from_cache:
            _db_store_invesco(data)

        age = max(0.0, time.time() - float(fetched_at))
        if fresh:
            remaining = 0
        elif from_cache:
            remaining = max(0, int(ttl - age))
        else:
            remaining = ttl
        return _result(
            invesco_client.select_composition(data, include_composition),
            "cache" if from_cache else "scrape",
            _iso_from_epoch(fetched_at), remaining)


def get_jpmorgan(isin: str, language: str = "es", fresh: bool = False,
                 max_age: Optional[int] = None,
                 include_composition: bool = False) -> Dict[str, Any]:
    """
    Return a J.P. Morgan ETF snapshot using the cache-first strategy.

    Order: PostgreSQL snapshot, J.P. Morgan in-memory cache, live J.P. Morgan
    call. The language is resolved through the verified-locale whitelist
    (unsupported languages fall back to `es`); the served language is used
    for cache and persistence keys.

    Raises the scraper's typed ETFError subclasses and ServerBusyError.
    """
    isin = (isin or "").strip().upper()
    language = (language or "es").lower()
    jpmorgan_client.validate(isin)

    ttl = effective_ttl(max_age)

    if not fresh:
        snapshot = _db_get_jpmorgan(isin, language)
        if snapshot is not None:
            age = _age_seconds(snapshot.get("scraped_at"))
            if age is not None and age <= ttl:
                return _result(
                    jpmorgan_client.select_composition(
                        snapshot, include_composition),
                    "cache", snapshot.get("scraped_at"),
                    max(0, int(ttl - age)))

    lock = _get_key_lock(isin, language, source="jpmorgan")
    with lock:
        acquired = _scrape_semaphore.acquire(
            timeout=SCRAPE_QUEUE_TIMEOUT_SECONDS)
        if not acquired:
            raise ServerBusyError("Server busy, please retry later")
        try:
            # Always fetch/store the full composition so later requests can
            # expose it without another upstream call.
            data, fetched_at, from_cache = jpmorgan_client.get_product_with_meta(
                isin, language, max_age=0 if fresh else ttl,
                include_composition=True)
        finally:
            _scrape_semaphore.release()

        if not from_cache:
            _db_store_jpmorgan(data)

        age = max(0.0, time.time() - float(fetched_at))
        if fresh:
            remaining = 0
        elif from_cache:
            remaining = max(0, int(ttl - age))
        else:
            remaining = ttl
        return _result(
            jpmorgan_client.select_composition(data, include_composition),
            "cache" if from_cache else "scrape",
            _iso_from_epoch(fetched_at), remaining)


def get_xtrackers(isin: str, language: str = "en", fresh: bool = False,
                  max_age: Optional[int] = None,
                  include_composition: bool = False) -> Dict[str, Any]:
    """
    Return an Xtrackers ETF snapshot using the cache-first strategy.

    Order: PostgreSQL snapshot, Xtrackers in-memory cache, live Xtrackers call.
    The language is normalised to a canonical primary subtag (en, es, it, de);
    unsupported languages raise UnsupportedLanguageError. The canonical
    language is used for cache and persistence keys.

    Raises the scraper's typed ETFError subclasses and ServerBusyError.
    """
    isin = (isin or "").strip().upper()
    language = (language or "en").lower()
    xtrackers_client.validate(isin)
    # Normalise/validate the language before any cache or DB access.
    canonical_language = xtrackers_client.normalise_language(language)

    ttl = effective_ttl(max_age)

    if not fresh:
        snapshot = _db_get_xtrackers(isin, canonical_language)
        if snapshot is not None:
            age = _age_seconds(snapshot.get("scraped_at"))
            if age is not None and age <= ttl:
                return _result(
                    xtrackers_client.select_composition(
                        snapshot, include_composition),
                    "cache", snapshot.get("scraped_at"),
                    max(0, int(ttl - age)))

    lock = _get_key_lock(isin, canonical_language, source="xtrackers")
    with lock:
        acquired = _scrape_semaphore.acquire(
            timeout=SCRAPE_QUEUE_TIMEOUT_SECONDS)
        if not acquired:
            raise ServerBusyError("Server busy, please retry later")
        try:
            # Always fetch/store the full composition so later requests can
            # expose it without another upstream call.
            data, fetched_at, from_cache = \
                xtrackers_client.get_product_with_meta(
                    isin, canonical_language, max_age=0 if fresh else ttl,
                    include_composition=True)
        finally:
            _scrape_semaphore.release()

        if not from_cache:
            _db_store_xtrackers(data)

        age = max(0.0, time.time() - float(fetched_at))
        if fresh:
            remaining = 0
        elif from_cache:
            remaining = max(0, int(ttl - age))
        else:
            remaining = ttl
        return _result(
            xtrackers_client.select_composition(data, include_composition),
            "cache" if from_cache else "scrape",
            _iso_from_epoch(fetched_at), remaining)


def get_wisdomtree(isin: str, language: str = "en", fresh: bool = False,
                   max_age: Optional[int] = None,
                   include_composition: bool = False) -> Dict[str, Any]:
    """
    Return a WisdomTree ETF snapshot using the cache-first strategy.

    Order: PostgreSQL snapshot, WisdomTree in-memory cache, live WisdomTree call.
    `language` is accepted for consistency but the stored/returned document is
    always English (`en`), so cache and persistence keys stay canonical.

    Raises the scraper's typed ETFError subclasses and ServerBusyError.
    """
    isin = (isin or "").strip().upper()
    # Fixed English documents: `language` is accepted for API consistency but
    # the stored/returned document is always "en", so cache keys stay canonical.
    language = "en"
    wisdomtree_client.validate(isin)

    ttl = effective_ttl(max_age)

    if not fresh:
        snapshot = _db_get_wisdomtree(isin, language)
        if snapshot is not None:
            age = _age_seconds(snapshot.get("scraped_at"))
            if age is not None and age <= ttl:
                return _result(
                    wisdomtree_client.select_composition(
                        snapshot, include_composition),
                    "cache", snapshot.get("scraped_at"),
                    max(0, int(ttl - age)))

    lock = _get_key_lock(isin, language, source="wisdomtree")
    with lock:
        acquired = _scrape_semaphore.acquire(
            timeout=SCRAPE_QUEUE_TIMEOUT_SECONDS)
        if not acquired:
            raise ServerBusyError("Server busy, please retry later")
        try:
            # Always fetch/store the full composition so later requests can
            # expose it without another upstream call.
            data, fetched_at, from_cache = wisdomtree_client.get_product_with_meta(
                isin, language, max_age=0 if fresh else ttl,
                include_composition=True)
        finally:
            _scrape_semaphore.release()

        if not from_cache:
            _db_store_wisdomtree(data)

        age = max(0.0, time.time() - float(fetched_at))
        if fresh:
            remaining = 0
        elif from_cache:
            remaining = max(0, int(ttl - age))
        else:
            remaining = ttl
        return _result(
            wisdomtree_client.select_composition(data, include_composition),
            "cache" if from_cache else "scrape",
            _iso_from_epoch(fetched_at), remaining)


def get_bitwiseinvestments(isin: str, crypto: str, language: str = "en",
                           fresh: bool = False,
                           max_age: Optional[int] = None,
                           include_composition: bool = False) -> Dict[str, Any]:
    """
    Return a Bitwise Investments ETC snapshot using the cache-first strategy.

    Order: PostgreSQL snapshot, Bitwise in-memory cache, live etc_info.json call.
    `language` is accepted for consistency but the stored/returned document is
    always English (`en`), so cache and persistence keys stay canonical.
    The `crypto` parameter (name or symbol) selects the coin; it is not
    cross-checked against the ISIN.

    Raises the scraper's typed ETFError subclasses and ServerBusyError.
    """
    isin = (isin or "").strip().upper()
    # Fixed English documents: `language` is accepted for API consistency but
    # the stored/returned document is always "en", so cache keys stay canonical.
    language = "en"
    bitwiseinvestments_client.validate(isin)
    canonical_crypto = bitwiseinvestments_client.normalise_crypto(crypto)

    ttl = effective_ttl(max_age)

    if not fresh:
        snapshot = _db_get_bitwiseinvestments(isin, canonical_crypto, language)
        if snapshot is not None:
            age = _age_seconds(snapshot.get("scraped_at"))
            if age is not None and age <= ttl:
                return _result(
                    bitwiseinvestments_client.select_composition(
                        snapshot, include_composition),
                    "cache", snapshot.get("scraped_at"),
                    max(0, int(ttl - age)))

    lock = _get_key_lock(isin, language, source="bitwiseinvestments")
    with lock:
        acquired = _scrape_semaphore.acquire(
            timeout=SCRAPE_QUEUE_TIMEOUT_SECONDS)
        if not acquired:
            raise ServerBusyError("Server busy, please retry later")
        try:
            # Always fetch/store the full composition so later requests can
            # expose it without another upstream call.
            data, fetched_at, from_cache = \
                bitwiseinvestments_client.get_product_with_meta(
                    isin, crypto, language, max_age=0 if fresh else ttl,
                    include_composition=True)
        finally:
            _scrape_semaphore.release()

        if not from_cache:
            _db_store_bitwiseinvestments(data)

        age = max(0.0, time.time() - float(fetched_at))
        if fresh:
            remaining = 0
        elif from_cache:
            remaining = max(0, int(ttl - age))
        else:
            remaining = ttl
        return _result(
            bitwiseinvestments_client.select_composition(
                data, include_composition),
            "cache" if from_cache else "scrape",
            _iso_from_epoch(fetched_at), remaining)


def get_history(isin: str, language: Optional[str] = None) -> List[Dict]:
    """
    Return the stored scrape history for an ISIN.

    Raises DatabaseUnavailableError when the database is not configured or
    unreachable.
    """
    isin = (isin or "").upper()
    language = (language or "").lower() if language else None
    # Validate the ISIN (and language, when given) before touching the DB.
    scraper.validate(isin, language or "en")

    if not db_store.is_configured():
        raise DatabaseUnavailableError("Database is not configured")

    try:
        rows = db_store.history(isin, language)
    except Exception as exc:
        logger.warning("PostgreSQL history failed for %s", isin, exc_info=True)
        raise DatabaseUnavailableError("Database is unavailable") from exc

    if rows == -1 or rows == 0:
        raise DatabaseUnavailableError("Database is unavailable")
    return rows or []


def list_catalog(q: Optional[str] = None) -> List[Dict]:
    """
    Return the deduplicated catalog of stored ETFs, one item per ISIN.

    `q` optionally filters by a case-insensitive substring of ISIN, ticker or
    name. Raises DatabaseUnavailableError when the database is not configured
    or unreachable.
    """
    query = (q or "").strip() or None

    if not db_store.is_configured():
        raise DatabaseUnavailableError("Database is not configured")

    try:
        rows = db_store.list_catalog(query)
    except Exception as exc:
        logger.warning("PostgreSQL list_catalog failed", exc_info=True)
        raise DatabaseUnavailableError("Database is unavailable") from exc

    if rows == -1 or rows == 0:
        raise DatabaseUnavailableError("Database is unavailable")
    return rows or []


def health() -> Dict[str, Any]:
    """Health/configuration summary for GET /health."""
    return {
        "status": "ok",
        "database_configured": db_store.is_configured(),
        "database": "postgres",
        "cache_ttl": CACHE_TTL_SECONDS,
        "sources": ["justetf", "amundi", "blackrock", "invesco", "jpmorgan",
                    "xtrackers", "wisdomtree", "bitwiseinvestments"],
        "amundi_timeout": amundi_client.timeout_seconds(),
        "blackrock_timeout": blackrock_client.timeout_seconds(),
        "invesco_timeout": invesco_client.timeout_seconds(),
        "jpmorgan_timeout": jpmorgan_client.timeout_seconds(),
        "xtrackers_timeout": xtrackers_client.timeout_seconds(),
        "wisdomtree_timeout": wisdomtree_client.timeout_seconds(),
        "bitwiseinvestments_timeout":
            bitwiseinvestments_client.timeout_seconds(),
        "version": API_VERSION,
    }
