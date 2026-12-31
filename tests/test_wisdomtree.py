"""Network-free tests for the WisdomTree client, service layer and endpoint."""
import copy
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import api_service
import wisdomtree_client
import JustETFScraper_modern as scraper


FIXTURES = Path(__file__).parent / "fixtures"
ETF_ISIN = "IE00BZ56RN96"
SHELL_ISIN = "IE000X7DRW38"  # In catalog but no completed calendar year
OUT_OF_CATALOG_ISIN = "IE00B4L5Y983"

EXPECTED_KEYS = {
    "isin", "product_id", "name", "ticker", "url", "language", "as_of_date",
    "characteristics", "num_holdings", "top_10_weight_pct", "holdings",
    "countries", "sectors", "performance", "composition", "scraped_at",
}


# =============================================================================
# Helpers
# =============================================================================

def _iso_ago(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def performance_data():
    return _load("wisdomtree_performance.json")


@pytest.fixture
def holdings_data():
    return _load("wisdomtree_holdings.json")


class FakeResponse:
    def __init__(self, body, status=200):
        self.body = body.encode("utf-8") if isinstance(body, str) else body
        self.status = status

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _fake_urlopen_router(monkeypatch, routes):
    """Route urlopen calls by URL substring -> response body (or exception)."""
    def fake_urlopen(request, timeout=None, context=None):
        url = request.full_url
        for pattern, result in routes.items():
            if pattern in url:
                if isinstance(result, Exception):
                    raise result
                return FakeResponse(json.dumps(result))
        raise AssertionError(f"Unexpected URL: {url}")
    monkeypatch.setattr(wisdomtree_client, "urlopen", fake_urlopen)


# =============================================================================
# HTTP client (task 1.2)
# =============================================================================

def test_get_json_maps_http_errors(monkeypatch):
    from urllib.error import HTTPError

    def not_found(request, timeout=None, context=None):
        raise HTTPError(request.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(wisdomtree_client, "urlopen", not_found)
    with pytest.raises(scraper.ETFNotFoundError):
        wisdomtree_client._get_json("https://example.test/x")

    def server_error(request, timeout=None, context=None):
        raise HTTPError(request.full_url, 500, "boom", {}, None)

    monkeypatch.setattr(wisdomtree_client, "urlopen", server_error)
    with pytest.raises(scraper.UpstreamError):
        wisdomtree_client._get_json("https://example.test/x")


def test_get_json_maps_timeouts(monkeypatch):
    def timeout(request, timeout=None, context=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(wisdomtree_client, "urlopen", timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        wisdomtree_client._get_json("https://example.test/x")

    def url_timeout(request, timeout=None, context=None):
        from urllib.error import URLError
        raise URLError(TimeoutError("timed out"))

    monkeypatch.setattr(wisdomtree_client, "urlopen", url_timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        wisdomtree_client._get_json("https://example.test/x")


def test_get_json_maps_malformed_json(monkeypatch):
    monkeypatch.setattr(wisdomtree_client, "urlopen",
                        lambda *a, **k: FakeResponse("<html>nope</html>"))
    with pytest.raises(scraper.UpstreamError):
        wisdomtree_client._get_json("https://example.test/x")


def test_timeout_environment_variable_is_honoured(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout=None, context=None):
        seen["timeout"] = timeout
        return FakeResponse("{}")

    monkeypatch.setenv("WISDOMTREE_API_TIMEOUT", "7")
    monkeypatch.setattr(wisdomtree_client, "urlopen", fake_urlopen)

    wisdomtree_client._get_json("https://example.test/x")
    assert seen["timeout"] == 7.0


def test_ssl_context_prefers_ca_bundle(tmp_path, monkeypatch):
    bundle = tmp_path / "ca.pem"
    bundle.write_text("", encoding="utf-8")
    seen = []
    monkeypatch.setenv("WISDOMTREE_CA_BUNDLE", str(bundle))
    monkeypatch.setattr(
        wisdomtree_client.ssl, "create_default_context",
        lambda cafile=None: seen.append(cafile) or SimpleNamespace(cafile=cafile))

    context = wisdomtree_client._ssl_context()
    assert seen == [str(bundle)]
    assert context.cafile == str(bundle)


def test_ssl_context_uses_certifi_then_platform_store(monkeypatch):
    monkeypatch.delenv("WISDOMTREE_CA_BUNDLE", raising=False)
    monkeypatch.setattr(wisdomtree_client, "certifi",
                        SimpleNamespace(where=lambda: "certifi.pem"))
    seen = []
    monkeypatch.setattr(
        wisdomtree_client.ssl, "create_default_context",
        lambda cafile=None: seen.append(cafile) or SimpleNamespace(cafile=cafile))

    assert wisdomtree_client._ssl_context().cafile == "certifi.pem"
    assert seen == ["certifi.pem"]

    monkeypatch.setattr(wisdomtree_client, "certifi", None)
    seen.clear()
    assert wisdomtree_client._ssl_context().cafile is None
    assert seen == [None]


# =============================================================================
# Closed catalog (task 1.3)
# =============================================================================

def test_catalog_contains_14_unique_isins():
    assert len(wisdomtree_client.FUND_IDS) == 14


def test_catalog_isin_resolves_fund_id():
    assert wisdomtree_client.FUND_IDS["IE00BZ56RN96"] == 1000424
    assert wisdomtree_client.FUND_IDS["IE00BZ56SY76"] == 1000492


def test_validate_accepts_catalog_isin():
    wisdomtree_client.validate("IE00BZ56RN96")  # should not raise


def test_validate_rejects_malformed_isin():
    with pytest.raises(scraper.InvalidISINError):
        wisdomtree_client.validate("NOTANISIN")


def test_validate_rejects_out_of_catalog_isin(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for an out-of-catalog ISIN")

    monkeypatch.setattr(wisdomtree_client, "_get_json", boom)
    with pytest.raises(scraper.ETFNotFoundError):
        wisdomtree_client.get_product_with_meta(OUT_OF_CATALOG_ISIN)


# =============================================================================
# Performance fetch and mapping (task 1.4)
# =============================================================================

def test_performance_fetch_and_mapping(monkeypatch, performance_data):
    _fake_urlopen_router(monkeypatch, {
        "calendar_year_performance": performance_data,
    })
    performance, identity = wisdomtree_client._fetch_performance(ETF_ISIN)

    assert "calendar_year_pct" in performance
    assert "benchmark_calendar_year_pct" in performance
    assert performance["calendar_year_pct"]["2017"] == 28.01
    assert performance["benchmark_calendar_year_pct"]["2017"] == 28.42
    assert performance["calendar_year_pct"]["2026"] == 28.01
    assert identity["name"] == "WisdomTree Global Quality Dividend Growth UCITS ETF - USD"
    assert identity["ticker"] == "GGRW LN"
    assert identity["benchmark"] == "MSCI World Quality Dividend Growth Index"


def test_performance_404_degrades_to_empty(monkeypatch):
    from urllib.error import HTTPError

    def not_found(request, timeout=None, context=None):
        raise HTTPError(request.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(wisdomtree_client, "urlopen", not_found)
    performance, identity = wisdomtree_client._fetch_performance(SHELL_ISIN)

    assert performance == {}
    assert identity["name"] is None
    assert identity["ticker"] is None
    assert identity["benchmark"] is None


def test_performance_empty_list_degrades_to_empty(monkeypatch):
    _fake_urlopen_router(monkeypatch, {"calendar_year_performance": []})
    performance, identity = wisdomtree_client._fetch_performance(ETF_ISIN)

    assert performance == {}
    assert identity["name"] is None


def test_performance_malformed_raises(monkeypatch):
    _fake_urlopen_router(monkeypatch, {"calendar_year_performance": {"not": "a list"}})
    with pytest.raises(scraper.UpstreamError):
        wisdomtree_client._fetch_performance(ETF_ISIN)


def test_performance_timeout_propagates(monkeypatch):
    def timeout(request, timeout=None, context=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(wisdomtree_client, "urlopen", timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        wisdomtree_client._fetch_performance(ETF_ISIN)


# =============================================================================
# Best-effort holdings (task 1.5)
# =============================================================================

def test_holdings_fetch_and_parse(monkeypatch, holdings_data):
    _fake_urlopen_router(monkeypatch, {
        "fund-holdings": holdings_data,
    })
    positions, as_of_date, num_holdings, top_10_weight = \
        wisdomtree_client._fetch_holdings(1000424)

    assert num_holdings == 5
    assert as_of_date == "2026-12-30"
    assert len(positions) == 5
    # Sorted by weight descending
    assert positions[0]["name"] == "Microsoft Corp"
    assert abs(positions[0]["weight"] - 4.4739) < 0.01  # 0.0447 * 100
    assert positions[0]["sector"] == "Information Technology"
    assert positions[0]["isin"] is None  # FIGI, not ISIN
    assert top_10_weight == round(sum(
        p["weight"] for p in positions), 2)


def test_holdings_403_html_degrades_to_empty(monkeypatch):
    from urllib.error import HTTPError

    def cloudflare_block(request, timeout=None, context=None):
        raise HTTPError(request.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setattr(wisdomtree_client, "urlopen", cloudflare_block)
    positions, as_of_date, num_holdings, top_10_weight = \
        wisdomtree_client._fetch_holdings(1000424)

    assert positions == []
    assert as_of_date is None
    assert num_holdings is None
    assert top_10_weight is None


def test_holdings_malformed_degrades_to_empty(monkeypatch):
    _fake_urlopen_router(monkeypatch, {"fund-holdings": {"not": "a list"}})
    positions, as_of_date, num_holdings, top_10_weight = \
        wisdomtree_client._fetch_holdings(1000424)

    assert positions == []
    assert num_holdings is None


def test_holdings_empty_list_valid(monkeypatch):
    _fake_urlopen_router(monkeypatch, {"fund-holdings": []})
    positions, as_of_date, num_holdings, top_10_weight = \
        wisdomtree_client._fetch_holdings(1000424)

    assert positions == []
    assert num_holdings == 0
    assert top_10_weight == 0.0


def test_holdings_timeout_degrades_to_empty(monkeypatch):
    def timeout(request, timeout=None, context=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(wisdomtree_client, "urlopen", timeout)
    positions, as_of_date, num_holdings, top_10_weight = \
        wisdomtree_client._fetch_holdings(1000424)

    assert positions == []
    assert num_holdings is None


# =============================================================================
# Normalisation (task 1.6)
# =============================================================================

def test_normalisation_stable_shape(monkeypatch, performance_data, holdings_data):
    _fake_urlopen_router(monkeypatch, {
        "calendar_year_performance": performance_data,
        "fund-holdings": holdings_data,
    })
    data = wisdomtree_client._fetch_live(ETF_ISIN)

    assert set(data) == EXPECTED_KEYS
    assert data["isin"] == ETF_ISIN
    assert data["product_id"] == "1000424"
    assert data["name"] == "WisdomTree Global Quality Dividend Growth UCITS ETF - USD"
    assert data["ticker"] == "GGRW LN"
    assert data["url"] is None
    assert data["language"] == "en"
    assert data["as_of_date"] == "2026-12-30"
    assert data["num_holdings"] == 5
    assert data["composition"] is not None  # full composition stored
    assert data["countries"] == []
    assert data["sectors"] == []

    # Performance mapping
    assert data["performance"]["calendar_year_pct"]["2017"] == 28.01
    assert data["performance"]["benchmark_calendar_year_pct"]["2017"] == 28.42

    # Characteristics: only benchmark non-null
    c = data["characteristics"]
    assert c["benchmark"] == "MSCI World Quality Dividend Growth Index"
    assert c["ter"] is None
    assert c["aum"] is None
    assert c["replication_method"] is None

    # Holdings sorted by weight descending
    holdings = data["holdings"]
    assert holdings[0]["name"] == "Microsoft Corp"
    assert holdings[0]["weight_pct"] == 4.47
    assert holdings[0]["sector"] == "Information Technology"
    assert holdings[0]["isin"] is None


def test_normalisation_shell_fund(monkeypatch):
    from urllib.error import HTTPError

    def not_found(request, timeout=None, context=None):
        raise HTTPError(request.full_url, 404, "not found", {}, None)

    def cloudflare_block(request, timeout=None, context=None):
        raise HTTPError(request.full_url, 403, "Forbidden", {}, None)

    def fake_urlopen(request, timeout=None, context=None):
        url = request.full_url
        if "calendar_year_performance" in url:
            raise HTTPError(url, 404, "not found", {}, None)
        if "fund-holdings" in url:
            raise HTTPError(url, 403, "Forbidden", {}, None)
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(wisdomtree_client, "urlopen", fake_urlopen)
    data = wisdomtree_client._fetch_live(SHELL_ISIN)

    assert data["isin"] == SHELL_ISIN
    assert data["product_id"] == "58690129"
    assert data["name"] is None
    assert data["ticker"] is None
    assert data["performance"] == {}
    assert data["holdings"] == []
    assert data["num_holdings"] is None
    assert data["top_10_weight_pct"] is None
    assert data["as_of_date"] is None
    assert data["characteristics"]["benchmark"] is None


# =============================================================================
# In-memory cache (task 1.6)
# =============================================================================

def _sample_normalised():
    return {
        "isin": ETF_ISIN, "product_id": "1000424",
        "name": "Test", "ticker": "TST", "url": None, "language": "en",
        "as_of_date": "2026-12-30", "characteristics": {},
        "num_holdings": 1, "top_10_weight_pct": 100.0,
        "holdings": [{"name": "X", "weight_pct": 100.0}],
        "countries": [], "sectors": [], "performance": {},
        "composition": [{"name": "X", "weight_pct": 100.0}],
        "scraped_at": "2026-12-31T00:00:00Z",
    }


def _fake_live(monkeypatch, data, calls):
    def fake(isin):
        calls.append(isin)
        return copy.deepcopy(data)
    monkeypatch.setattr(wisdomtree_client, "_fetch_live", fake)


def test_get_product_with_meta_uses_cache(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    first, _, first_cached = wisdomtree_client.get_product_with_meta(
        ETF_ISIN, max_age=300)
    second, _, second_cached = wisdomtree_client.get_product_with_meta(
        ETF_ISIN, max_age=300)

    assert first_cached is False
    assert second_cached is True
    assert calls == [ETF_ISIN]
    assert second == first


def test_max_age_zero_bypasses_cache(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    wisdomtree_client.get_product_with_meta(ETF_ISIN, max_age=300)
    wisdomtree_client.get_product_with_meta(ETF_ISIN, max_age=0)

    assert calls == [ETF_ISIN, ETF_ISIN]


def test_cache_stores_full_composition_but_returns_it_opt_in(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    without = wisdomtree_client.get_product_with_meta(ETF_ISIN)[0]
    with_composition = wisdomtree_client.get_product_with_meta(
        ETF_ISIN, include_composition=True)[0]

    assert calls == [ETF_ISIN]
    assert without["composition"] is None
    assert isinstance(with_composition["composition"], list)


def test_language_is_forced_to_en(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    data, _, _ = wisdomtree_client.get_product_with_meta(ETF_ISIN, language="es")
    assert data["language"] == "en"
    # Same cache key regardless of the requested language.
    _, _, cached = wisdomtree_client.get_product_with_meta(ETF_ISIN, language="it")
    assert cached is True
    assert calls == [ETF_ISIN]


# =============================================================================
# Service orchestration (task 3.1)
# =============================================================================

def _normalised():
    return _sample_normalised()


def test_fresh_snapshot_avoids_the_client(monkeypatch):
    snapshot = dict(_normalised(), scraped_at=_iso_ago(10))
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_wisdomtree_snapshot",
                        lambda isin, language: snapshot)

    def boom(*args, **kwargs):
        raise AssertionError("client must not be called on a fresh snapshot")

    monkeypatch.setattr(api_service.wisdomtree_client, "get_product_with_meta", boom)

    result = api_service.get_wisdomtree(ETF_ISIN)

    assert result["source"] == "cache"
    assert result["cached_at"] == snapshot["scraped_at"]
    assert result["data"]["composition"] is None
    assert result["remaining_ttl"] > 0

    with_composition = api_service.get_wisdomtree(ETF_ISIN, include_composition=True)
    assert isinstance(with_composition["data"]["composition"], list)


def test_stale_snapshot_triggers_live_call_and_store(monkeypatch):
    stale = dict(_normalised(), scraped_at="2020-01-01T00:00:00Z")
    stored = []
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_wisdomtree_snapshot",
                        lambda isin, language: stale)
    monkeypatch.setattr(api_service.db_store, "store_wisdomtree_snapshot",
                        lambda data: stored.append(data) or 0)

    live = _normalised()
    monkeypatch.setattr(
        api_service.wisdomtree_client, "get_product_with_meta",
        lambda *args, **kwargs: (live, time.time(), False))

    result = api_service.get_wisdomtree(ETF_ISIN)

    assert result["source"] == "scrape"
    assert result["remaining_ttl"] == api_service.CACHE_TTL_SECONDS
    assert stored and stored[0]["composition"] is not None


def test_fresh_true_bypasses_database_and_client_cache(monkeypatch):
    db_calls = []
    seen = {}
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(
        api_service.db_store, "get_wisdomtree_snapshot",
        lambda isin, language: db_calls.append((isin, language)))
    monkeypatch.setattr(api_service.db_store, "store_wisdomtree_snapshot",
                        lambda data: 0)

    def fake(isin, language="en", max_age=None, include_composition=False):
        seen["max_age"] = max_age
        return _normalised(), time.time(), False

    monkeypatch.setattr(api_service.wisdomtree_client, "get_product_with_meta", fake)

    result = api_service.get_wisdomtree(ETF_ISIN, fresh=True)

    assert db_calls == []
    assert seen["max_age"] == 0
    assert result["source"] == "scrape"
    assert result["remaining_ttl"] == 0


def test_max_age_is_forwarded(monkeypatch):
    seen = {}

    def fake(isin, language="en", max_age=None, include_composition=False):
        seen["max_age"] = max_age
        return _normalised(), time.time(), False

    monkeypatch.setattr(api_service.wisdomtree_client, "get_product_with_meta", fake)

    api_service.get_wisdomtree(ETF_ISIN, max_age=60)
    assert seen["max_age"] == 60


def test_failing_store_still_returns_data(monkeypatch):
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_wisdomtree_snapshot",
                        lambda isin, language: -1)
    monkeypatch.setattr(api_service.db_store, "store_wisdomtree_snapshot",
                        lambda data: -1)
    monkeypatch.setattr(
        api_service.wisdomtree_client, "get_product_with_meta",
        lambda *args, **kwargs: (_normalised(), time.time(), False))

    result = api_service.get_wisdomtree(ETF_ISIN)

    assert result["source"] == "scrape"
    assert result["data"]["isin"] == ETF_ISIN


def test_wisdomtree_lock_key_is_prefixed():
    justetf = api_service._get_key_lock(ETF_ISIN, "en")
    wisdomtree = api_service._get_key_lock(ETF_ISIN, "en", source="wisdomtree")

    assert justetf is not wisdomtree
    assert wisdomtree is api_service._get_key_lock(ETF_ISIN, "en", source="wisdomtree")


def test_server_busy_raises(monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    with pytest.raises(api_service.ServerBusyError):
        api_service.get_wisdomtree(ETF_ISIN, fresh=True)


def test_performance_timeout_stores_nothing(monkeypatch):
    stored = []
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_wisdomtree_snapshot",
                        lambda isin, language: None)
    monkeypatch.setattr(api_service.db_store, "store_wisdomtree_snapshot",
                        lambda data: stored.append(data) or 0)

    def timeout(*args, **kwargs):
        raise scraper.UpstreamTimeoutError("performance timeout")

    monkeypatch.setattr(api_service.wisdomtree_client, "get_product_with_meta", timeout)

    with pytest.raises(scraper.UpstreamTimeoutError):
        api_service.get_wisdomtree(ETF_ISIN)

    assert stored == []


# =============================================================================
# HTTP endpoint (task 3.2)
# =============================================================================

def _fake_endpoint_client(monkeypatch, from_cache=False, calls=None):
    timestamp = time.time()

    def fake(isin, language="en", max_age=None, include_composition=False):
        if calls is not None:
            calls.update(isin=isin, language=language, max_age=max_age,
                         include_composition=include_composition)
        data = _normalised()
        if not include_composition:
            data["composition"] = None
        return data, timestamp, from_cache

    monkeypatch.setattr(api_service.wisdomtree_client, "get_product_with_meta", fake)
    return timestamp


def test_wisdomtree_endpoint_success(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/wisdomtree/{ETF_ISIN}")

    assert response.status_code == 200
    body = response.json()
    assert body["isin"] == ETF_ISIN
    assert body["language"] == "en"
    assert body["composition"] is None
    assert response.headers["x-data-source"] == "scrape"
    assert "x-cached-at" not in response.headers
    assert response.headers["cache-control"] == (
        f"public, max-age={api_service.CACHE_TTL_SECONDS}")
    assert response.headers["access-control-expose-headers"] == (
        "X-Data-Source, X-Cached-At")
    assert calls["include_composition"] is True


def test_wisdomtree_endpoint_cache_hit_headers(client, monkeypatch):
    timestamp = _fake_endpoint_client(monkeypatch, from_cache=True)
    cached_at = datetime.fromtimestamp(
        timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    response = client.get(f"/wisdomtree/{ETF_ISIN}")

    assert response.status_code == 200
    assert response.headers["x-data-source"] == "cache"
    assert response.headers["x-cached-at"] == cached_at


def test_wisdomtree_endpoint_composition_true(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/wisdomtree/{ETF_ISIN}?composition=true")

    assert response.status_code == 200
    assert isinstance(response.json()["composition"], list)
    assert calls["include_composition"] is True


def test_wisdomtree_endpoint_ignores_language(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/wisdomtree/{ETF_ISIN}?language=es")

    assert response.status_code == 200
    assert response.json()["language"] == "en"


def test_wisdomtree_endpoint_max_age_is_forwarded(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/wisdomtree/{ETF_ISIN}?max_age=60")

    assert response.status_code == 200
    assert calls["max_age"] == 60


@pytest.mark.parametrize("error,status", [
    (scraper.InvalidISINError("bad isin"), 400),
    (scraper.ETFNotFoundError("not found"), 404),
    (scraper.UpstreamTimeoutError("timeout"), 504),
    (scraper.UpstreamError("upstream"), 502),
])
def test_wisdomtree_typed_errors_map_to_http_status(client, monkeypatch,
                                                    error, status):
    def fake(*args, **kwargs):
        raise error

    monkeypatch.setattr(api_service.wisdomtree_client, "get_product_with_meta", fake)

    response = client.get(f"/wisdomtree/{ETF_ISIN}")

    assert response.status_code == status
    assert "detail" in response.json()


def test_wisdomtree_server_busy_maps_to_503(client, monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    response = client.get(f"/wisdomtree/{ETF_ISIN}")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


def test_wisdomtree_unexpected_error_hides_internal_details(monkeypatch):
    import api
    from fastapi.testclient import TestClient

    def fake(*args, **kwargs):
        raise RuntimeError("super secret internals")

    monkeypatch.setattr(api_service.wisdomtree_client, "get_product_with_meta", fake)

    with TestClient(api.create_app(), raise_server_exceptions=False) as client:
        response = client.get(f"/wisdomtree/{ETF_ISIN}")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "super secret" not in response.text


def test_root_and_health_mention_wisdomtree(client):
    root = client.get("/").json()
    assert "/wisdomtree/{isin}" in root["endpoints"]
    assert "wisdomtree" in root["sources"]

    health = client.get("/health").json()
    assert "wisdomtree" in health["sources"]
    assert health["wisdomtree_timeout"] == wisdomtree_client.timeout_seconds()
