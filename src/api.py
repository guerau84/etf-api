#!/usr/bin/env python3
"""
api - FastAPI HTTP JSON API for the JustETF scraper.

Run with:
    uvicorn api:app --app-dir src --host 0.0.0.0 --port 8000

Swagger UI: /docs   ReDoc: /redoc   OpenAPI: /openapi.json
"""
import logging
import os
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

import api_service
import blackrock_client
import bitwiseinvestments_client
import invesco_client
import jpmorgan_client
import wisdomtree_client
import xtrackers_client
import JustETFScraper_modern as scraper
from rate_limit import RateLimitMiddleware

logger = logging.getLogger("justetf.api")

VERSION = api_service.API_VERSION


# =============================================================================
# Helpers
# =============================================================================

def _cors_origins():
    raw = os.environ.get("ETF_API_CORS_ORIGINS", "*")
    origins = [origin.strip() for origin in raw.split(",") if origin.strip()]
    return origins or ["*"]


def _resolve_any_language(language: Optional[str],
                          accept_language: Optional[str]) -> str:
    """
    Resolve the Amundi language without restricting it to JustETF's set.

    Explicit `?language=` wins. Otherwise the highest-quality Accept-Language
    tag is used (primary subtag only), falling back to "en".
    """
    if language:
        return language.lower()
    if accept_language:
        candidates = []
        for index, part in enumerate(accept_language.split(",")):
            pieces = part.split(";")
            tag = pieces[0].strip().lower()
            if not tag or tag == "*":
                continue
            quality = 1.0
            for piece in pieces[1:]:
                piece = piece.strip()
                if piece.startswith("q="):
                    try:
                        quality = float(piece[2:])
                    except ValueError:
                        quality = 0.0
            candidates.append((-quality, index, tag))
        for _, _, tag in sorted(candidates):
            primary = tag.split("-")[0]
            if primary:
                return primary
    return "en"


def _resolve_jpmorgan_language(language: Optional[str],
                                accept_language: Optional[str]) -> str:
    """
    Resolve the J.P. Morgan language.

    Explicit `?language=` wins. Otherwise the highest-quality Accept-Language
    tag is used (primary subtag only), falling back to "es" (the supplied
    plane). The client normalises through the verified-locale whitelist;
    unsupported languages are served as "es".
    """
    if language:
        return language.lower()
    if accept_language:
        candidates = []
        for index, part in enumerate(accept_language.split(",")):
            pieces = part.split(";")
            tag = pieces[0].strip().lower()
            if not tag or tag == "*":
                continue
            quality = 1.0
            for piece in pieces[1:]:
                piece = piece.strip()
                if piece.startswith("q="):
                    try:
                        quality = float(piece[2:])
                    except ValueError:
                        quality = 0.0
            candidates.append((-quality, index, tag))
        for _, _, tag in sorted(candidates):
            primary = tag.split("-")[0]
            if primary:
                return primary
    return "es"


def _resolve_xtrackers_language(language: Optional[str],
                                 accept_language: Optional[str]) -> str:
    """
    Resolve the Xtrackers language.

    Explicit `?language=` wins and is validated by the client (unsupported
    languages raise UnsupportedLanguageError → 400). Otherwise the first
    supported Accept-Language tag is used, falling back to "en".
    """
    supported = xtrackers_client.SUPPORTED_LANGUAGES
    if language:
        return language.lower()
    if accept_language:
        candidates = []
        for index, part in enumerate(accept_language.split(",")):
            pieces = part.split(";")
            tag = pieces[0].strip().lower()
            if not tag or tag == "*":
                continue
            quality = 1.0
            for piece in pieces[1:]:
                piece = piece.strip()
                if piece.startswith("q="):
                    try:
                        quality = float(piece[2:])
                    except ValueError:
                        quality = 0.0
            candidates.append((-quality, index, tag))
        for _, _, tag in sorted(candidates):
            primary = tag.split("-")[0]
            if primary in supported:
                return primary
    return "en"


def _resolve_language(language: Optional[str],
                      accept_language: Optional[str]) -> str:
    """
    Resolve the response language.

    Explicit `?language=` wins. Otherwise the first supported language in
    Accept-Language (respecting q-values) is used, falling back to "en".
    """
    if language:
        return language.lower()
    if accept_language:
        candidates = []
        for index, part in enumerate(accept_language.split(",")):
            pieces = part.split(";")
            tag = pieces[0].strip().lower()
            quality = 1.0
            for piece in pieces[1:]:
                piece = piece.strip()
                if piece.startswith("q="):
                    try:
                        quality = float(piece[2:])
                    except ValueError:
                        quality = 0.0
            candidates.append((-quality, index, tag))
        for _, _, tag in sorted(candidates):
            primary = tag.split("-")[0]
            if primary in scraper.SUPPORTED_LANGUAGES:
                return primary
    return "en"


def _error(status_code: int, detail: str,
           headers: Optional[dict] = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"detail": detail},
        headers=headers or {},
    )


def _data_response(result: dict) -> JSONResponse:
    """JSON response with the cache metadata headers shared by data routes."""
    response = JSONResponse(result["data"])
    response.headers["X-Data-Source"] = result["source"]
    if result["source"] == "cache" and result.get("cached_at"):
        response.headers["X-Cached-At"] = result["cached_at"]
    response.headers["Cache-Control"] = (
        f"public, max-age={result['remaining_ttl']}")
    response.headers["Access-Control-Expose-Headers"] = (
        "X-Data-Source, X-Cached-At")
    return response


# =============================================================================
# Routes
# =============================================================================

router = APIRouter()


@router.get("/")
def root():
    """Basic service information."""
    return {
        "name": "ETF Data API",
        "version": VERSION,
        "docs": "/docs",
        "openapi": "/openapi.json",
        "sources": ["justetf", "amundi", "blackrock", "invesco", "jpmorgan",
                    "xtrackers", "wisdomtree", "bitwiseinvestments"],
        "endpoints": ["/health", "/languages", "/catalog", "/etf/{isin}",
                      "/etf/{isin}/history",
                      "/etfs/count", "/etfs/popular", "/amundi/{isin}",
                      "/blackrock/{identifier}", "/invesco/{isin}",
                      "/jpmorgan/{isin}", "/xtrackers/{isin}",
                      "/wisdomtree/{isin}", "/bitwiseinvestments/{isin}"],
    }


@router.get("/health")
def health():
    """Health and configuration summary."""
    return api_service.health()


@router.get("/languages")
def languages():
    """Supported languages and the default one."""
    return {"languages": scraper.getSupportedLanguages(), "default": "en"}


@router.get("/etf/{isin}")
def get_etf(request: Request,
            isin: str,
            language: Optional[str] = None,
            fresh: bool = False,
            max_age: Optional[int] = Query(None, ge=0, le=86400)):
    """
    Return structured ETF data.

    - `language`: en/it; falls back to Accept-Language, then "en"
    - `fresh=true`: bypass the PostgreSQL snapshot and the in-memory cache
    - `max_age`: per-request TTL override in seconds (0-86400)
    """
    resolved_language = _resolve_language(
        language, request.headers.get("accept-language"))
    result = api_service.get_etf(
        isin, resolved_language, fresh=fresh, max_age=max_age)

    return _data_response(result)


@router.get("/etfs/popular")
def get_popular_etfs(request: Request,
                     language: Optional[str] = None,
                     fresh: bool = False,
                     max_age: Optional[int] = Query(None, ge=0, le=86400)):
    """
    Return the popular ETFs published on the JustETF home page.

    - `language`: en/it; falls back to Accept-Language, then "en"
    - `fresh=true`: bypass the in-memory cache
    - `max_age`: per-request TTL override in seconds (0-86400)
    """
    resolved_language = _resolve_language(
        language, request.headers.get("accept-language"))
    result = api_service.get_popular_etfs(
        resolved_language, fresh=fresh, max_age=max_age)

    return _data_response(result)


@router.get("/etfs/count")
def get_etf_count(request: Request,
                  language: Optional[str] = None,
                  fresh: bool = False,
                  max_age: Optional[int] = Query(None, ge=0, le=86400)):
    """
    Return the number of ETFs published by the JustETF screener.

    - `language`: en/it; falls back to Accept-Language, then "en"
    - `fresh=true`: bypass the in-memory cache
    - `max_age`: per-request TTL override in seconds (0-86400)
    """
    resolved_language = _resolve_language(
        language, request.headers.get("accept-language"))
    result = api_service.get_etf_count(
        resolved_language, fresh=fresh, max_age=max_age)

    return _data_response(result)


@router.get("/amundi/{isin}")
def get_amundi(request: Request,
               isin: str,
               language: Optional[str] = None,
               fresh: bool = False,
               max_age: Optional[int] = Query(None, ge=0, le=86400),
               composition: bool = False):
    """
    Return structured ETF data from Amundi.

    - `language`: selects the investment objective text; falls back to
      Accept-Language, then "en"
    - `fresh=true`: bypass the PostgreSQL snapshot and the in-memory cache
    - `max_age`: per-request TTL override in seconds (0-86400)
    - `composition=true`: include the full Amundi composition list
    """
    resolved_language = _resolve_any_language(
        language, request.headers.get("accept-language"))
    result = api_service.get_amundi(
        isin, resolved_language, fresh=fresh, max_age=max_age,
        include_composition=composition)

    response = JSONResponse(result["data"])
    response.headers["X-Data-Source"] = result["source"]
    if result["source"] == "cache" and result.get("cached_at"):
        response.headers["X-Cached-At"] = result["cached_at"]
    response.headers["Cache-Control"] = (
        f"public, max-age={result['remaining_ttl']}")
    response.headers["Access-Control-Expose-Headers"] = (
        "X-Data-Source, X-Cached-At")
    return response


@router.get("/blackrock/{identifier}")
def get_blackrock(request: Request,
                  identifier: str,
                  region: Optional[str] = None,
                  language: Optional[str] = None,
                  fresh: bool = False,
                  max_age: Optional[int] = Query(None, ge=0, le=86400),
                  composition: bool = False):
    """
    Return structured ETF data from BlackRock/iShares.

    - `identifier`: ISIN (US... -> US catalog, other -> EMEA, with fallback)
      or ticker (searched in both catalogs)
    - `region`: `us` or `emea`; required when a ticker exists in both
    - `language`: accepted for consistency; responses are always English
    - `fresh=true`: bypass the PostgreSQL snapshot and the in-memory cache
    - `max_age`: per-request TTL override in seconds (0-86400)
    - `composition=true`: include the full iShares position list
    """
    # English catalogs only in this change; the client returns language "en".
    result = api_service.get_blackrock(
        identifier, region=region, language="en", fresh=fresh,
        max_age=max_age, include_composition=composition)

    response = JSONResponse(result["data"])
    response.headers["X-Data-Source"] = result["source"]
    if result["source"] == "cache" and result.get("cached_at"):
        response.headers["X-Cached-At"] = result["cached_at"]
    response.headers["Cache-Control"] = (
        f"public, max-age={result['remaining_ttl']}")
    response.headers["Access-Control-Expose-Headers"] = (
        "X-Data-Source, X-Cached-At")
    return response


@router.get("/invesco/{isin}")
def get_invesco(request: Request,
                isin: str,
                language: Optional[str] = None,
                fresh: bool = False,
                max_age: Optional[int] = Query(None, ge=0, le=86400),
                composition: bool = False):
    """
    Return structured ETF/ETC data from Invesco.

    - `language`: accepted for consistency; responses are always Spanish
      (`language: "es"`) because only the es_ES account is used
    - `fresh=true`: bypass the PostgreSQL snapshot and the in-memory cache
    - `max_age`: per-request TTL override in seconds (0-86400)
    - `composition=true`: include the full Invesco position list
    """
    # Spanish account only in this change; the client returns language "es".
    result = api_service.get_invesco(
        isin, language="es", fresh=fresh,
        max_age=max_age, include_composition=composition)

    return _data_response(result)


@router.get("/jpmorgan/{isin}")
def get_jpmorgan(request: Request,
                 isin: str,
                 language: Optional[str] = None,
                 fresh: bool = False,
                 max_age: Optional[int] = Query(None, ge=0, le=86400),
                 composition: bool = False):
    """
    Return structured ETF data from J.P. Morgan Asset Management.

    - `language`: verified locales are es, en, de, fr, it, pt; falls back to
      Accept-Language, then "es". Unsupported languages are served as "es".
    - `fresh=true`: bypass the PostgreSQL snapshot and the in-memory cache
    - `max_age`: per-request TTL override in seconds (0-86400)
    - `composition=true`: include the full J.P. Morgan position list
    """
    resolved_language = _resolve_jpmorgan_language(
        language, request.headers.get("accept-language"))
    result = api_service.get_jpmorgan(
        isin, resolved_language, fresh=fresh, max_age=max_age,
        include_composition=composition)

    return _data_response(result)


@router.get("/xtrackers/{isin}")
def get_xtrackers(request: Request,
                  isin: str,
                  language: Optional[str] = None,
                  fresh: bool = False,
                  max_age: Optional[int] = Query(None, ge=0, le=86400),
                  composition: bool = False):
    """
    Return structured ETF constituent data from Xtrackers (DWS).

    - `language`: verified locales are en, es, it, de; falls back to
      Accept-Language, then "en". An explicitly requested unsupported
      language returns 400.
    - `fresh=true`: bypass the PostgreSQL snapshot and the in-memory cache
    - `max_age`: per-request TTL override in seconds (0-86400)
    - `composition=true`: include the full Xtrackers position list
    """
    resolved_language = _resolve_xtrackers_language(
        language, request.headers.get("accept-language"))
    result = api_service.get_xtrackers(
        isin, resolved_language, fresh=fresh, max_age=max_age,
        include_composition=composition)

    return _data_response(result)


@router.get("/wisdomtree/{isin}")
def get_wisdomtree(request: Request,
                   isin: str,
                   language: Optional[str] = None,
                   fresh: bool = False,
                   max_age: Optional[int] = Query(None, ge=0, le=86400),
                   composition: bool = False):
    """
    Return structured ETF data from WisdomTree.

    - `language`: accepted for consistency; responses are always English
      (`language: "en"`)
    - `fresh=true`: bypass the PostgreSQL snapshot and the in-memory cache
    - `max_age`: per-request TTL override in seconds (0-86400)
    - `composition=true`: include the full WisdomTree position list
    """
    # English documents only in this change; the client returns language "en".
    result = api_service.get_wisdomtree(
        isin, language="en", fresh=fresh,
        max_age=max_age, include_composition=composition)

    return _data_response(result)


@router.get("/bitwiseinvestments/{isin}")
def get_bitwiseinvestments(request: Request,
                           isin: str,
                           crypto: str,
                           language: Optional[str] = None,
                           fresh: bool = False,
                           max_age: Optional[int] = Query(None, ge=0, le=86400),
                           composition: bool = False):
    """
    Return structured crypto ETC data from Bitwise Investments.

    - `crypto`: required; cryptocurrency name or symbol (case-insensitive),
      e.g. `Bitcoin`/`BTC`, `Ethereum`/`ETH`. Not cross-checked against ISIN.
    - `language`: accepted for consistency; responses are always English
      (`language: "en"`)
    - `fresh=true`: bypass the PostgreSQL snapshot and the in-memory cache
    - `max_age`: per-request TTL override in seconds (0-86400)
    - `composition=true`: include the single position
    """
    # English documents only; the client returns language "en".
    result = api_service.get_bitwiseinvestments(
        isin, crypto, language="en", fresh=fresh,
        max_age=max_age, include_composition=composition)

    return _data_response(result)


@router.get("/etf/{isin}/history")
def get_history(request: Request,
                isin: str,
                language: Optional[str] = None):
    """Return the stored scrape history for an ISIN (newest first)."""
    resolved_language = _resolve_language(
        language, request.headers.get("accept-language"))
    rows = api_service.get_history(isin, resolved_language)
    return {
        "isin": isin.upper(),
        "language": resolved_language,
        "history": rows,
    }


@router.get("/catalog")
def get_catalog(q: Optional[str] = None):
    """
    Return the deduplicated catalog of every ETF stored in PostgreSQL.

    - `q`: optional case-insensitive substring filter on ISIN, ticker or name
    """
    items = api_service.list_catalog(q)
    return {"count": len(items), "etfs": items}


# =============================================================================
# Exception handlers
# =============================================================================

def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(scraper.InvalidISINError)
    async def invalid_isin_handler(request: Request, exc: Exception):
        return _error(400, str(exc))

    @app.exception_handler(blackrock_client.AmbiguousIdentifierError)
    async def ambiguous_identifier_handler(request: Request, exc: Exception):
        return _error(400, str(exc))

    @app.exception_handler(scraper.UnsupportedLanguageError)
    async def unsupported_language_handler(request: Request, exc: Exception):
        return _error(400, str(exc))

    @app.exception_handler(scraper.ETFNotFoundError)
    async def not_found_handler(request: Request, exc: Exception):
        return _error(404, str(exc))

    @app.exception_handler(scraper.UpstreamTimeoutError)
    async def timeout_handler(request: Request, exc: Exception):
        return _error(504, str(exc))

    @app.exception_handler(scraper.UpstreamError)
    async def upstream_handler(request: Request, exc: Exception):
        return _error(502, str(exc))

    @app.exception_handler(api_service.DatabaseUnavailableError)
    async def database_handler(request: Request, exc: Exception):
        return _error(503, str(exc))

    @app.exception_handler(api_service.ServerBusyError)
    async def busy_handler(request: Request, exc: Exception):
        return _error(503, str(exc), headers={"Retry-After": "5"})

    @app.exception_handler(Exception)
    async def unexpected_handler(request: Request, exc: Exception):
        # Never leak tracebacks or internal details to clients.
        logger.exception("Unhandled error on %s", request.url.path, exc_info=exc)
        return _error(500, "Internal server error")


# =============================================================================
# Application factory
# =============================================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    # The database schema is managed outside the API (db/schema.sql);
    # this module assumes the tables already exist and creates nothing.
    try:
        yield
    finally:
        api_service.close_store()


def create_app() -> FastAPI:
    """Build a fresh FastAPI application (useful for tests)."""
    application = FastAPI(
        title="ETF Data API",
        description=(
            "Structured JSON API for JustETF, Amundi, BlackRock/iShares, "
            "Invesco, J.P. Morgan, Xtrackers, WisdomTree and Bitwise "
            "Investments ETF/ETC data, backed by a "
            "PostgreSQL cache with TTL and live upstream fallbacks."
        ),
        version=VERSION,
        lifespan=lifespan,
    )

    # CORS must be the outermost middleware so even 429 responses get the
    # CORS headers. Starlette makes the last added middleware outermost.
    application.add_middleware(RateLimitMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins(),
        allow_methods=["GET"],
        allow_headers=["*"],
        expose_headers=["X-Data-Source", "X-Cached-At"],
    )

    application.include_router(router)
    _register_exception_handlers(application)
    return application


app = create_app()
