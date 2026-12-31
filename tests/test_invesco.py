"""Network-free tests for the Invesco client, service layer and endpoint."""
import copy
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import api_service
import invesco_client
import JustETFScraper_modern as scraper


FIXTURES = Path(__file__).parent / "fixtures"
ETF_ISIN = "IE00BFZXGZ54"
ETC_ISIN = "IE00B579F325"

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
def etf_root():
    return _load("invesco_root_etf.json")


@pytest.fixture
def etf_holdings():
    return _load("invesco_holdings_index_etf.json")


@pytest.fixture
def etc_root():
    return _load("invesco_root_etc.json")


@pytest.fixture
def etc_holdings():
    return _load("invesco_holdings_etc.json")


@pytest.fixture
def sector_breakdown():
    return _load("invesco_breakdown_sector.json")


@pytest.fixture
def country_breakdown():
    return _load("invesco_breakdown_country.json")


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
    monkeypatch.setattr(invesco_client, "urlopen", fake_urlopen)


# =============================================================================
# HTTP client (task 1.2)
# =============================================================================

def test_get_json_maps_http_errors(monkeypatch):
    from urllib.error import HTTPError

    def not_found(request, timeout=None, context=None):
        raise HTTPError(request.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(invesco_client, "urlopen", not_found)
    with pytest.raises(scraper.ETFNotFoundError):
        invesco_client._get_json("https://example.test/x")

    def server_error(request, timeout=None, context=None):
        raise HTTPError(request.full_url, 500, "boom", {}, None)

    monkeypatch.setattr(invesco_client, "urlopen", server_error)
    with pytest.raises(scraper.UpstreamError):
        invesco_client._get_json("https://example.test/x")


def test_get_json_maps_timeouts(monkeypatch):
    def timeout(request, timeout=None, context=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(invesco_client, "urlopen", timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        invesco_client._get_json("https://example.test/x")

    def url_timeout(request, timeout=None, context=None):
        from urllib.error import URLError
        raise URLError(TimeoutError("timed out"))

    monkeypatch.setattr(invesco_client, "urlopen", url_timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        invesco_client._get_json("https://example.test/x")


def test_get_json_maps_malformed_json(monkeypatch):
    monkeypatch.setattr(invesco_client, "urlopen",
                        lambda *a, **k: FakeResponse("<html>nope</html>"))
    with pytest.raises(scraper.UpstreamError):
        invesco_client._get_json("https://example.test/x")


def test_timeout_environment_variable_is_honoured(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout=None, context=None):
        seen["timeout"] = timeout
        return FakeResponse("{}")

    monkeypatch.setenv("INVESCO_API_TIMEOUT", "7")
    monkeypatch.setattr(invesco_client, "urlopen", fake_urlopen)

    invesco_client._get_json("https://example.test/x")
    assert seen["timeout"] == 7.0


def test_ssl_context_prefers_ca_bundle(tmp_path, monkeypatch):
    bundle = tmp_path / "ca.pem"
    bundle.write_text("", encoding="utf-8")
    seen = []
    monkeypatch.setenv("INVESCO_CA_BUNDLE", str(bundle))
    monkeypatch.setattr(
        invesco_client.ssl, "create_default_context",
        lambda cafile=None: seen.append(cafile) or SimpleNamespace(cafile=cafile))

    context = invesco_client._ssl_context()
    assert seen == [str(bundle)]
    assert context.cafile == str(bundle)


def test_ssl_context_uses_certifi_then_platform_store(monkeypatch):
    monkeypatch.delenv("INVESCO_CA_BUNDLE", raising=False)
    monkeypatch.setattr(invesco_client, "certifi",
                        SimpleNamespace(where=lambda: "certifi.pem"))
    seen = []
    monkeypatch.setattr(
        invesco_client.ssl, "create_default_context",
        lambda cafile=None: seen.append(cafile) or SimpleNamespace(cafile=cafile))

    assert invesco_client._ssl_context().cafile == "certifi.pem"
    assert seen == ["certifi.pem"]

    monkeypatch.setattr(invesco_client, "certifi", None)
    seen.clear()
    assert invesco_client._ssl_context().cafile is None
    assert seen == [None]


# =============================================================================
# Share-class resolution and routing (task 1.3)
# =============================================================================

def test_root_empty_document_raises_not_found(monkeypatch):
    _fake_urlopen_router(monkeypatch, {"shareclasses": {}})
    with pytest.raises(scraper.ETFNotFoundError):
        invesco_client._fetch_root(ETF_ISIN)


def test_root_non_dict_raises_upstream(monkeypatch):
    _fake_urlopen_router(monkeypatch, {"shareclasses": [1, 2, 3]})
    with pytest.raises(scraper.UpstreamError):
        invesco_client._fetch_root(ETF_ISIN)


def test_product_type_routing_etf(monkeypatch, etf_root, etf_holdings):
    _fake_urlopen_router(monkeypatch, {
        "shareclasses/IE00BFZXGZ54?": etf_root,
        "holdings/index": etf_holdings,
    })
    root = invesco_client._fetch_root(ETF_ISIN)
    positions, as_of_date, kind = invesco_client._fetch_holdings(ETF_ISIN, root)

    assert kind == "etf"
    assert as_of_date == "2026-12-30"
    assert len(positions) == 4
    assert positions[0]["name"] == "APPLE INC USD0.00001"
    assert positions[0]["isin"] == "US0378331005"
    assert positions[0]["cusip"] == "037833100"
    assert positions[0]["weight"] == 7.5659


def test_product_type_routing_etc(monkeypatch, etc_root, etc_holdings):
    _fake_urlopen_router(monkeypatch, {
        "shareclasses/IE00B579F325?": etc_root,
        "weightedHoldings/fund": etc_holdings,
    })
    root = invesco_client._fetch_root(ETC_ISIN)
    positions, as_of_date, kind = invesco_client._fetch_holdings(ETC_ISIN, root)

    assert kind == "etc"
    assert as_of_date == "2026-12-30"
    assert len(positions) == 1
    assert positions[0]["name"] == "gold"
    assert positions[0]["weight"] == 100.0
    assert positions[0]["isin"] is None


def test_malformed_holdings_raises_upstream(monkeypatch, etf_root):
    _fake_urlopen_router(monkeypatch, {
        "shareclasses/IE00BFZXGZ54?": etf_root,
        "holdings/index": {"effectiveDate": "2026-12-30"},  # no holdings key
    })
    root = invesco_client._fetch_root(ETF_ISIN)
    with pytest.raises(scraper.UpstreamError):
        invesco_client._fetch_holdings(ETF_ISIN, root)


def test_invalid_isin_rejected(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for an invalid ISIN")

    monkeypatch.setattr(invesco_client, "_get_json", boom)
    with pytest.raises(scraper.InvalidISINError):
        invesco_client.get_product_with_meta("NOTANISIN")


# =============================================================================
# Normalisation (task 1.4)
# =============================================================================

def test_normalisation_stable_shape_etf(etf_root, etf_holdings,
                                        sector_breakdown, country_breakdown):
    positions, as_of_date, kind = invesco_client._fetch_holdings(
        ETF_ISIN, etf_root) if False else ([
            {"name": h["name"], "isin": h.get("isin"), "cusip": h.get("cusip"),
             "weight": h.get("weight"), "sector": None, "country": None,
             "currency": None}
            for h in etf_holdings["holdings"]],
        etf_holdings["effectiveDate"], "etf")

    countries = [
        {"name": "United States", "weight_pct": 97.47},
        {"name": "Canada", "weight_pct": 1.11},
    ]
    sectors = [
        {"name": "Information Technology", "weight_pct": 54.68},
        {"name": "Communication Services", "weight_pct": 15.19},
    ]

    data = invesco_client.normalize_product(
        etf_root, ETF_ISIN, positions, as_of_date, kind,
        countries, sectors, 1765000000.0, include_composition=False)

    assert set(data) == EXPECTED_KEYS
    assert data["isin"] == ETF_ISIN
    assert data["product_id"] == ETF_ISIN
    assert data["name"] == "Invesco EQQQ Nasdaq-100 UCITS ETF Acc"
    assert data["ticker"] == "EQAC"
    assert data["url"] is None
    assert data["language"] == "es"
    assert data["as_of_date"] == "2026-12-30"
    assert data["composition"] is None
    assert data["performance"] == {}
    assert data["num_holdings"] == 4
    assert data["scraped_at"] == datetime.fromtimestamp(
        1765000000.0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Holdings sorted by weight descending, HTML-unescaped, 2-decimal weights.
    holdings = data["holdings"]
    assert holdings[0]["name"] == "APPLE INC USD0.00001"
    assert holdings[0]["weight_pct"] == 7.57
    assert holdings[0]["isin"] == "US0378331005"
    assert holdings[0]["cusip"] == "037833100"
    assert holdings[0]["sector"] is None
    assert holdings[0]["country"] is None
    assert holdings[0]["currency"] is None
    # HTML entity decoded.
    jj = next(h for h in holdings if "JOHNSON" in (h["name"] or ""))
    assert jj["name"] == "JOHNSON & JOHNSON"

    # top_10_weight_pct = sum of the four raw weights, rounded.
    assert data["top_10_weight_pct"] == round(7.5659 + 5.2554 + 5.0436 + 2.1234, 2)

    assert data["countries"] == countries
    assert data["sectors"] == sectors


def test_characteristics_are_mapped(etf_root, etf_holdings):
    positions = [{"name": h["name"], "weight": h["weight"]} for h in
                 etf_holdings["holdings"]]
    data = invesco_client.normalize_product(
        etf_root, ETF_ISIN, positions, "2026-12-30", "etf", [], [],
        1765000000.0)

    c = data["characteristics"]
    assert c["ter"] == 0.3
    assert c["benchmark"] == "NASDAQ - 100 Notional NTR Index"
    assert c["replication_method"] == "Physical"
    assert c["distribution_frequency"] == "Accumulating"
    assert c["currency"] == "USD"
    assert c["currency_hedged"] is False
    assert c["domicile"] == "IE"
    assert c["inception_date"] == "2018-09-24"
    assert c["asset_class"] == "Equity"
    assert c["management_style"] == "PASSIVE"
    assert c["investment_region"] == "US"
    assert c["fund_focus"] == "Large cap"
    assert c["product_type"] == "ETF"
    assert c["sfdr_classification"] == "article6"
    assert c["aum"] is None


def test_normalisation_stable_shape_etc(etc_root, etc_holdings):
    positions = [{"name": "gold", "weight": 100.0, "isin": None, "cusip": None,
                  "sector": None, "country": None, "currency": None}]
    data = invesco_client.normalize_product(
        etc_root, ETC_ISIN, positions, "2026-12-30", "etc", [], [],
        1765000000.0, include_composition=True)

    assert data["isin"] == ETC_ISIN
    assert data["name"] == "Invesco Physical Gold ETC"
    assert data["ticker"] == "SGLD"
    assert data["language"] == "es"
    assert data["num_holdings"] == 1
    assert data["top_10_weight_pct"] == 100.0
    assert len(data["holdings"]) == 1
    assert data["holdings"][0]["weight_pct"] == 100.0
    assert data["holdings"][0]["isin"] is None
    assert data["countries"] == []
    assert data["sectors"] == []
    assert isinstance(data["composition"], list)

    c = data["characteristics"]
    assert c["ter"] == 0.12
    assert c["asset_class"] == "Physically Backed Commodity"
    assert c["product_type"] == "ETC"


def test_unparseable_ter_becomes_null(etf_root, etf_holdings):
    root = copy.deepcopy(etf_root)
    root["shareclassCharges"]["fundManagementCharge"] = "not-a-number"
    positions = [{"name": "X", "weight": 1.0}]
    data = invesco_client.normalize_product(
        root, ETF_ISIN, positions, "2026-12-30", "etf", [], [], 1765000000.0)
    assert data["characteristics"]["ter"] is None


# =============================================================================
# Breakdowns (task 1.5)
# =============================================================================

def test_breakdown_humanizes_names(sector_breakdown):
    root = {"replicationMethod": "Physical",
            "investmentStrategy": {"assetType": "Equity"}}
    _fake_urlopen_router(monkeypatch := pytest.MonkeyPatch(), {
        "weightedHoldings/fund": sector_breakdown,
    })
    try:
        entries = invesco_client._fetch_breakdown(
            ETF_ISIN, root, "etf", "sector")
    finally:
        monkeypatch.undo()

    names = [e["name"] for e in entries]
    assert "Information Technology" in names
    assert "Communication Services" in names
    assert "Consumer Discretionary" in names
    # Sorted by weight descending, top 5.
    assert len(entries) <= 5
    weights = [e["weight_pct"] for e in entries]
    assert weights == sorted(weights, reverse=True)


def test_breakdown_failure_yields_empty_list(monkeypatch, etf_root):
    def failing_urlopen(request, timeout=None, context=None):
        from urllib.error import HTTPError
        raise HTTPError(request.full_url, 500, "boom", {}, None)

    monkeypatch.setattr(invesco_client, "urlopen", failing_urlopen)
    entries = invesco_client._fetch_breakdown(ETF_ISIN, etf_root, "etf", "sector")
    assert entries == []


def test_breakdown_empty_document_yields_empty_list(monkeypatch, etf_root):
    _fake_urlopen_router(monkeypatch, {"weightedHoldings/fund": {}})
    entries = invesco_client._fetch_breakdown(ETF_ISIN, etf_root, "etf", "country")
    assert entries == []


def test_etc_skips_breakdowns(monkeypatch, etc_root):
    def boom(*args, **kwargs):
        raise AssertionError("ETC must not call breakdown endpoints")

    monkeypatch.setattr(invesco_client, "_get_json", boom)
    entries = invesco_client._fetch_breakdown(ETC_ISIN, etc_root, "etc", "sector")
    assert entries == []


def test_breakdown_url_contains_template_params(etf_root):
    url = invesco_client._breakdown_url(ETF_ISIN, etf_root, "sector")
    assert "breakdown=sector" in url
    assert "audienceType=Individual+Investor" in url or \
           "audienceType=Individual%20Investor" in url
    assert "productType=ETF" in url
    assert "productCode=ETF" in url
    assert "replicationMethod=Physical" in url
    assert "assetType=Equity" in url
    assert "idType=isin" in url


def test_breakdown_url_omits_unknown_asset_type():
    root = {"replicationMethod": "Physical",
            "investmentStrategy": {"assetType": "FixedIncome"}}
    url = invesco_client._breakdown_url(ETF_ISIN, root, "country")
    assert "assetType=" not in url


# =============================================================================
# In-memory cache (task 1.6)
# =============================================================================

def _fake_live(monkeypatch, data, calls):
    def fake(isin):
        calls.append(isin)
        return copy.deepcopy(data)
    monkeypatch.setattr(invesco_client, "_fetch_live", fake)


def _sample_normalised():
    return {
        "isin": ETF_ISIN, "product_id": ETF_ISIN, "name": "Test", "ticker": "TST",
        "url": None, "language": "es", "as_of_date": "2026-12-30",
        "characteristics": {}, "num_holdings": 1, "top_10_weight_pct": 100.0,
        "holdings": [{"name": "X", "weight_pct": 100.0}],
        "countries": [], "sectors": [], "performance": {},
        "composition": [{"name": "X", "weight_pct": 100.0}],
        "scraped_at": "2026-12-31T00:00:00Z",
    }


def test_get_product_with_meta_uses_cache(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    first, _, first_cached = invesco_client.get_product_with_meta(
        ETF_ISIN, max_age=300)
    second, _, second_cached = invesco_client.get_product_with_meta(
        ETF_ISIN, max_age=300)

    assert first_cached is False
    assert second_cached is True
    assert calls == [ETF_ISIN]
    assert second == first


def test_max_age_zero_bypasses_cache(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    invesco_client.get_product_with_meta(ETF_ISIN, max_age=300)
    invesco_client.get_product_with_meta(ETF_ISIN, max_age=0)

    assert calls == [ETF_ISIN, ETF_ISIN]


def test_cache_stores_full_composition_but_returns_it_opt_in(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    without = invesco_client.get_product_with_meta(ETF_ISIN)[0]
    with_composition = invesco_client.get_product_with_meta(
        ETF_ISIN, include_composition=True)[0]

    assert calls == [ETF_ISIN]
    assert without["composition"] is None
    assert isinstance(with_composition["composition"], list)


def test_language_is_forced_to_es(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    data, _, _ = invesco_client.get_product_with_meta(ETF_ISIN, language="en")
    assert data["language"] == "es"
    # Same cache key regardless of the requested language.
    _, _, cached = invesco_client.get_product_with_meta(ETF_ISIN, language="it")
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
    monkeypatch.setattr(api_service.db_store, "get_invesco_snapshot",
                        lambda isin, language: snapshot)

    def boom(*args, **kwargs):
        raise AssertionError("client must not be called on a fresh snapshot")

    monkeypatch.setattr(api_service.invesco_client, "get_product_with_meta", boom)

    result = api_service.get_invesco(ETF_ISIN)

    assert result["source"] == "cache"
    assert result["cached_at"] == snapshot["scraped_at"]
    assert result["data"]["composition"] is None
    assert result["remaining_ttl"] > 0

    with_composition = api_service.get_invesco(ETF_ISIN, include_composition=True)
    assert isinstance(with_composition["data"]["composition"], list)


def test_stale_snapshot_triggers_live_call_and_store(monkeypatch):
    stale = dict(_normalised(), scraped_at="2020-01-01T00:00:00Z")
    stored = []
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_invesco_snapshot",
                        lambda isin, language: stale)
    monkeypatch.setattr(api_service.db_store, "store_invesco_snapshot",
                        lambda data: stored.append(data) or 0)

    live = _normalised()
    monkeypatch.setattr(
        api_service.invesco_client, "get_product_with_meta",
        lambda *args, **kwargs: (live, time.time(), False))

    result = api_service.get_invesco(ETF_ISIN)

    assert result["source"] == "scrape"
    assert result["remaining_ttl"] == api_service.CACHE_TTL_SECONDS
    assert stored and stored[0]["composition"] is not None


def test_fresh_true_bypasses_database_and_client_cache(monkeypatch):
    db_calls = []
    seen = {}
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(
        api_service.db_store, "get_invesco_snapshot",
        lambda isin, language: db_calls.append((isin, language)))
    monkeypatch.setattr(api_service.db_store, "store_invesco_snapshot",
                        lambda data: 0)

    def fake(isin, language="es", max_age=None, include_composition=False):
        seen["max_age"] = max_age
        return _normalised(), time.time(), False

    monkeypatch.setattr(api_service.invesco_client, "get_product_with_meta", fake)

    result = api_service.get_invesco(ETF_ISIN, fresh=True)

    assert db_calls == []
    assert seen["max_age"] == 0
    assert result["source"] == "scrape"
    assert result["remaining_ttl"] == 0


def test_max_age_is_forwarded(monkeypatch):
    seen = {}

    def fake(isin, language="es", max_age=None, include_composition=False):
        seen["max_age"] = max_age
        return _normalised(), time.time(), False

    monkeypatch.setattr(api_service.invesco_client, "get_product_with_meta", fake)

    api_service.get_invesco(ETF_ISIN, max_age=60)
    assert seen["max_age"] == 60


def test_failing_store_still_returns_data(monkeypatch):
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_invesco_snapshot",
                        lambda isin, language: -1)
    monkeypatch.setattr(api_service.db_store, "store_invesco_snapshot",
                        lambda data: -1)
    monkeypatch.setattr(
        api_service.invesco_client, "get_product_with_meta",
        lambda *args, **kwargs: (_normalised(), time.time(), False))

    result = api_service.get_invesco(ETF_ISIN)

    assert result["source"] == "scrape"
    assert result["data"]["isin"] == ETF_ISIN


def test_invesco_lock_key_is_prefixed():
    justetf = api_service._get_key_lock(ETF_ISIN, "es")
    invesco = api_service._get_key_lock(ETF_ISIN, "es", source="invesco")

    assert justetf is not invesco
    assert invesco is api_service._get_key_lock(ETF_ISIN, "es", source="invesco")


def test_server_busy_raises(monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    with pytest.raises(api_service.ServerBusyError):
        api_service.get_invesco(ETF_ISIN, fresh=True)


# =============================================================================
# HTTP endpoint (task 3.2)
# =============================================================================

def _fake_endpoint_client(monkeypatch, from_cache=False, calls=None):
    timestamp = time.time()

    def fake(isin, language="es", max_age=None, include_composition=False):
        if calls is not None:
            calls.update(isin=isin, language=language, max_age=max_age,
                         include_composition=include_composition)
        data = _normalised()
        if not include_composition:
            data["composition"] = None
        return data, timestamp, from_cache

    monkeypatch.setattr(api_service.invesco_client, "get_product_with_meta", fake)
    return timestamp


def test_invesco_endpoint_success(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/invesco/{ETF_ISIN}")

    assert response.status_code == 200
    body = response.json()
    assert body["isin"] == ETF_ISIN
    assert body["language"] == "es"
    assert body["composition"] is None
    assert response.headers["x-data-source"] == "scrape"
    assert "x-cached-at" not in response.headers
    assert response.headers["cache-control"] == (
        f"public, max-age={api_service.CACHE_TTL_SECONDS}")
    assert response.headers["access-control-expose-headers"] == (
        "X-Data-Source, X-Cached-At")
    assert calls["include_composition"] is True


def test_invesco_endpoint_cache_hit_headers(client, monkeypatch):
    timestamp = _fake_endpoint_client(monkeypatch, from_cache=True)
    cached_at = datetime.fromtimestamp(
        timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    response = client.get(f"/invesco/{ETF_ISIN}")

    assert response.status_code == 200
    assert response.headers["x-data-source"] == "cache"
    assert response.headers["x-cached-at"] == cached_at


def test_invesco_endpoint_composition_true(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/invesco/{ETF_ISIN}?composition=true")

    assert response.status_code == 200
    assert isinstance(response.json()["composition"], list)
    assert calls["include_composition"] is True


def test_invesco_endpoint_ignores_language(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/invesco/{ETF_ISIN}?language=en")

    assert response.status_code == 200
    assert response.json()["language"] == "es"


def test_invesco_endpoint_max_age_is_forwarded(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/invesco/{ETF_ISIN}?max_age=60")

    assert response.status_code == 200
    assert calls["max_age"] == 60


@pytest.mark.parametrize("error,status", [
    (scraper.InvalidISINError("bad isin"), 400),
    (scraper.ETFNotFoundError("not found"), 404),
    (scraper.UpstreamTimeoutError("timeout"), 504),
    (scraper.UpstreamError("upstream"), 502),
])
def test_invesco_typed_errors_map_to_http_status(client, monkeypatch,
                                                  error, status):
    def fake(*args, **kwargs):
        raise error

    monkeypatch.setattr(api_service.invesco_client, "get_product_with_meta", fake)

    response = client.get(f"/invesco/{ETF_ISIN}")

    assert response.status_code == status
    assert "detail" in response.json()


def test_invesco_server_busy_maps_to_503(client, monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    response = client.get(f"/invesco/{ETF_ISIN}")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


def test_invesco_unexpected_error_hides_internal_details(monkeypatch):
    import api
    from fastapi.testclient import TestClient

    def fake(*args, **kwargs):
        raise RuntimeError("super secret internals")

    monkeypatch.setattr(api_service.invesco_client, "get_product_with_meta", fake)

    with TestClient(api.create_app(), raise_server_exceptions=False) as client:
        response = client.get(f"/invesco/{ETF_ISIN}")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "super secret" not in response.text


def test_root_and_health_mention_invesco(client):
    root = client.get("/").json()
    assert "/invesco/{isin}" in root["endpoints"]
    assert "invesco" in root["sources"]

    health = client.get("/health").json()
    assert "invesco" in health["sources"]
    assert health["invesco_timeout"] == invesco_client.timeout_seconds()
