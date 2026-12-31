"""Network-free tests for the J.P. Morgan client, service layer and endpoint."""
import copy
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import api_service
import jpmorgan_client
import JustETFScraper_modern as scraper


FIXTURES = Path(__file__).parent / "fixtures"
ETF_ISIN = "IE00BJRCLL96"
BOND_ISIN = "IE00BF59RW70"
MUTUAL_FUND_ISIN = "LU0210532015"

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
def equity_fixture():
    return _load("jpmorgan_equity_IE00BJRCLL96.json")


@pytest.fixture
def bond_fixture():
    return _load("jpmorgan_bond_IE00BF59RW70.json")


@pytest.fixture
def null_funddata_fixture():
    return _load("jpmorgan_null_funddata.json")


@pytest.fixture
def all_null_template_fixture():
    return _load("jpmorgan_all_null_template.json")


@pytest.fixture
def mutual_fund_fixture():
    return _load("jpmorgan_mutual_fund_LU0210532015.json")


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
    monkeypatch.setattr(jpmorgan_client, "urlopen", fake_urlopen)


# =============================================================================
# HTTP client (task 1.2)
# =============================================================================

def test_get_json_maps_http_errors(monkeypatch):
    from urllib.error import HTTPError

    def not_found(request, timeout=None, context=None):
        raise HTTPError(request.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(jpmorgan_client, "urlopen", not_found)
    with pytest.raises(scraper.ETFNotFoundError):
        jpmorgan_client._get_json("https://example.test/x")

    def server_error(request, timeout=None, context=None):
        raise HTTPError(request.full_url, 500, "boom", {}, None)

    monkeypatch.setattr(jpmorgan_client, "urlopen", server_error)
    with pytest.raises(scraper.UpstreamError):
        jpmorgan_client._get_json("https://example.test/x")


def test_get_json_maps_timeouts(monkeypatch):
    def timeout(request, timeout=None, context=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(jpmorgan_client, "urlopen", timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        jpmorgan_client._get_json("https://example.test/x")

    def url_timeout(request, timeout=None, context=None):
        from urllib.error import URLError
        raise URLError(TimeoutError("timed out"))

    monkeypatch.setattr(jpmorgan_client, "urlopen", url_timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        jpmorgan_client._get_json("https://example.test/x")


def test_get_json_maps_malformed_json(monkeypatch):
    monkeypatch.setattr(jpmorgan_client, "urlopen",
                        lambda *a, **k: FakeResponse("<html>nope</html>"))
    with pytest.raises(scraper.UpstreamError):
        jpmorgan_client._get_json("https://example.test/x")


def test_get_json_handles_gzip(monkeypatch):
    import gzip
    payload = json.dumps({"fundData": {"name": "test"}}).encode("utf-8")
    gzipped = gzip.compress(payload)
    monkeypatch.setattr(jpmorgan_client, "urlopen",
                        lambda *a, **k: FakeResponse(gzipped))
    result = jpmorgan_client._get_json("https://example.test/x")
    assert result["fundData"]["name"] == "test"


def test_timeout_environment_variable_is_honoured(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout=None, context=None):
        seen["timeout"] = timeout
        return FakeResponse("{}")

    monkeypatch.setenv("JPMORGAN_API_TIMEOUT", "7")
    monkeypatch.setattr(jpmorgan_client, "urlopen", fake_urlopen)

    jpmorgan_client._get_json("https://example.test/x")
    assert seen["timeout"] == 7.0


def test_ssl_context_prefers_ca_bundle(tmp_path, monkeypatch):
    bundle = tmp_path / "ca.pem"
    bundle.write_text("", encoding="utf-8")
    seen = []
    monkeypatch.setenv("JPMORGAN_CA_BUNDLE", str(bundle))
    monkeypatch.setattr(
        jpmorgan_client.ssl, "create_default_context",
        lambda cafile=None: seen.append(cafile) or SimpleNamespace(cafile=cafile))

    context = jpmorgan_client._ssl_context()
    assert seen == [str(bundle)]
    assert context.cafile == str(bundle)


def test_ssl_context_uses_certifi_then_platform_store(monkeypatch):
    monkeypatch.delenv("JPMORGAN_CA_BUNDLE", raising=False)
    monkeypatch.setattr(jpmorgan_client, "certifi",
                        SimpleNamespace(where=lambda: "certifi.pem"))
    seen = []
    monkeypatch.setattr(
        jpmorgan_client.ssl, "create_default_context",
        lambda cafile=None: seen.append(cafile) or SimpleNamespace(cafile=cafile))

    assert jpmorgan_client._ssl_context().cafile == "certifi.pem"
    assert seen == ["certifi.pem"]

    monkeypatch.setattr(jpmorgan_client, "certifi", None)
    seen.clear()
    assert jpmorgan_client._ssl_context().cafile is None
    assert seen == [None]


# =============================================================================
# Product resolution (task 1.3)
# =============================================================================

def test_null_funddata_raises_not_found(monkeypatch, null_funddata_fixture):
    _fake_urlopen_router(monkeypatch, {"product-data": null_funddata_fixture})
    with pytest.raises(scraper.ETFNotFoundError):
        jpmorgan_client._fetch_fund_data(ETF_ISIN, "es")


def test_all_null_template_raises_not_found(monkeypatch, all_null_template_fixture):
    _fake_urlopen_router(monkeypatch, {"product-data": all_null_template_fixture})
    with pytest.raises(scraper.ETFNotFoundError):
        jpmorgan_client._fetch_fund_data(ETF_ISIN, "es")


def test_mutual_fund_raises_not_found(monkeypatch, mutual_fund_fixture):
    _fake_urlopen_router(monkeypatch, {"product-data": mutual_fund_fixture})
    with pytest.raises(scraper.ETFNotFoundError):
        jpmorgan_client._fetch_fund_data(MUTUAL_FUND_ISIN, "es")


def test_non_dict_top_level_raises_upstream(monkeypatch):
    _fake_urlopen_router(monkeypatch, {"product-data": [1, 2, 3]})
    with pytest.raises(scraper.UpstreamError):
        jpmorgan_client._fetch_fund_data(ETF_ISIN, "es")


def test_malformed_holdings_raises_upstream(monkeypatch, equity_fixture):
    bad = copy.deepcopy(equity_fixture)
    bad["fundData"]["dailyHoldingsAll"] = {"effectiveDate": "2026-12-30"}
    _fake_urlopen_router(monkeypatch, {"product-data": bad})
    with pytest.raises(scraper.UpstreamError):
        jpmorgan_client._fetch_fund_data(ETF_ISIN, "es")


def test_invalid_isin_rejected(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for an invalid ISIN")

    monkeypatch.setattr(jpmorgan_client, "_get_json", boom)
    with pytest.raises(scraper.InvalidISINError):
        jpmorgan_client.get_product_with_meta("NOTANISIN")


def test_url_builder_verified_locales():
    url = jpmorgan_client._product_data_url(ETF_ISIN, "es")
    assert "cusip=IE00BJRCLL96" in url
    assert "country=es" in url
    assert "language=es" in url
    assert "role=per" in url
    assert "userLoggedIn=false" in url

    url = jpmorgan_client._product_data_url(ETF_ISIN, "en")
    assert "country=gb" in url
    assert "language=en" in url

    url = jpmorgan_client._product_data_url(ETF_ISIN, "de")
    assert "country=de" in url
    assert "language=de" in url

    url = jpmorgan_client._product_data_url(ETF_ISIN, "fr")
    assert "country=fr" in url
    assert "language=fr" in url

    url = jpmorgan_client._product_data_url(ETF_ISIN, "it")
    assert "country=it" in url
    assert "language=it" in url

    url = jpmorgan_client._product_data_url(ETF_ISIN, "pt")
    assert "country=pt" in url
    assert "language=pt" in url


def test_url_builder_unsupported_language_falls_back_to_es():
    url = jpmorgan_client._product_data_url(ETF_ISIN, "xx")
    assert "country=es" in url
    assert "language=es" in url


def test_normalise_language():
    assert jpmorgan_client._normalise_language("es") == "es"
    assert jpmorgan_client._normalise_language("en") == "en"
    assert jpmorgan_client._normalise_language("EN") == "en"
    assert jpmorgan_client._normalise_language("en-GB") == "en"
    assert jpmorgan_client._normalise_language("de") == "de"
    assert jpmorgan_client._normalise_language("fr") == "fr"
    assert jpmorgan_client._normalise_language("it") == "it"
    assert jpmorgan_client._normalise_language("pt") == "pt"
    assert jpmorgan_client._normalise_language("xx") == "es"
    assert jpmorgan_client._normalise_language(None) == "es"
    assert jpmorgan_client._normalise_language("") == "es"


# =============================================================================
# Normalisation (task 1.4)
# =============================================================================

def test_normalisation_stable_shape_equity(equity_fixture):
    fund_data = equity_fixture["fundData"]
    data = jpmorgan_client.normalize_product(
        fund_data, ETF_ISIN, "es", 1765000000.0, include_composition=False)

    assert set(data) == EXPECTED_KEYS
    assert data["isin"] == ETF_ISIN
    assert data["product_id"] == ETF_ISIN
    assert data["name"] == "JPM Global Equity Multi-Factor UCITS ETF - USD (acc)"
    assert data["ticker"] == "JPGL"
    assert data["url"] is None
    assert data["language"] == "es"
    assert data["as_of_date"] == "2026-12-30"
    assert data["composition"] is None
    assert data["num_holdings"] == 5
    assert data["scraped_at"] == datetime.fromtimestamp(
        1765000000.0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Holdings sorted by weight descending, 2-decimal weights.
    holdings = data["holdings"]
    assert holdings[0]["name"] == "APPLE INC"
    assert holdings[0]["weight_pct"] == 7.57
    assert holdings[0]["isin"] == "US0378331005"
    assert holdings[0]["country"] == "United States"
    assert holdings[0]["currency"] == "USD"

    # top_10_weight_pct = sum of all raw weights (only 5 positions), rounded.
    expected_top10 = round(7.5659 + 6.2341 + 5.8923 + 2.1500 + 0.350248, 2)
    assert data["top_10_weight_pct"] == expected_top10

    # Characteristics.
    c = data["characteristics"]
    assert c["ter"] == 0.19
    assert c["aum"] == 123456789.12
    assert c["benchmark"] == "JP Morgan Diversified Factor Global Developed (Region Aware) Equity Index"
    assert c["replication_method"] is None
    assert c["distribution_frequency"] == "Accumulating"
    assert c["currency"] == "USD"
    assert c["currency_hedged"] is False
    assert c["domicile"] == "IE"
    assert c["inception_date"] == "2021-03-18"
    assert c["asset_class"] == "ETF"
    assert c["product_type"] == "N_ETF"
    assert c["sfdr_classification"] == "Article 6"

    # Performance (BlackRock shape).
    perf = data["performance"]
    assert perf["nav_annualized_pct"]["1y"] == 13.88
    assert perf["nav_annualized_pct"]["3y"] == 8.54
    assert "5y" not in perf["nav_annualized_pct"]
    assert "10y" not in perf["nav_annualized_pct"]
    assert perf["ytd_pct"] == 15.23


def test_normalisation_stable_shape_bond(bond_fixture):
    fund_data = bond_fixture["fundData"]
    data = jpmorgan_client.normalize_product(
        fund_data, BOND_ISIN, "es", 1765000000.0, include_composition=True)

    assert data["isin"] == BOND_ISIN
    assert data["name"] == "JPM Global Aggregate Bond UCITS ETF - EUR (dist)"
    assert data["ticker"] == "JR15"
    assert data["num_holdings"] == 3
    assert isinstance(data["composition"], list)

    c = data["characteristics"]
    assert c["ter"] == 0.10
    assert c["currency_hedged"] is True
    assert c["distribution_frequency"] == "Distributing"

    # Empty sector breakdown → [].
    assert data["sectors"] == []
    assert len(data["countries"]) > 0

    perf = data["performance"]
    assert perf["nav_annualized_pct"]["1y"] == 3.21
    assert perf["nav_annualized_pct"]["3y"] == 1.56
    assert perf["nav_annualized_pct"]["5y"] == 0.89
    assert "10y" not in perf["nav_annualized_pct"]


def test_ter_fallback_to_ongoing_charge():
    fund_data = {
        "shareClass": {
            "name": "Test ETF",
            "cusip": "IE00BJRCLL96",
            "fees": {"ongoingCharge": 0.25},
        },
        "fundTypeCode": "N_ETF",
        "dailyHoldingsAll": {"data": [], "effectiveDate": "2026-12-30"},
    }
    data = jpmorgan_client.normalize_product(
        fund_data, ETF_ISIN, "es", 1765000000.0)
    assert data["characteristics"]["ter"] == 0.25


# =============================================================================
# Breakdowns (task 1.5)
# =============================================================================

def test_breakdown_drops_total_row(equity_fixture):
    fund_data = equity_fixture["fundData"]
    countries = jpmorgan_client._parse_breakdown(fund_data, "emeaRegionalBreakdown")

    names = [c["name"] for c in countries]
    assert "Total" not in names
    assert "total" not in names
    assert len(countries) <= 5
    # Sorted by weight descending.
    weights = [c["weight_pct"] for c in countries]
    assert weights == sorted(weights, reverse=True)
    assert countries[0]["name"] == "EE.UU."
    assert countries[0]["weight_pct"] == 72.7


def test_breakdown_empty_yields_empty_list():
    fund_data = {"emeaSectorBreakdown": {"data": []}}
    sectors = jpmorgan_client._parse_breakdown(fund_data, "emeaSectorBreakdown")
    assert sectors == []


def test_breakdown_absent_yields_empty_list():
    fund_data = {}
    sectors = jpmorgan_client._parse_breakdown(fund_data, "emeaSectorBreakdown")
    assert sectors == []


def test_breakdown_localized_names(bond_fixture):
    fund_data = bond_fixture["fundData"]
    countries = jpmorgan_client._parse_breakdown(fund_data, "emeaRegionalBreakdown")
    names = [c["name"] for c in countries]
    assert "United States" in names
    assert "Germany" in names


# =============================================================================
# In-memory cache (task 1.6)
# =============================================================================

def _fake_live(monkeypatch, data, calls):
    def fake(isin, language):
        calls.append((isin, language))
        return copy.deepcopy(data)
    monkeypatch.setattr(jpmorgan_client, "_fetch_live", fake)


def _sample_normalised(language="es"):
    return {
        "isin": ETF_ISIN, "product_id": ETF_ISIN, "name": "Test", "ticker": "TST",
        "url": None, "language": language, "as_of_date": "2026-12-30",
        "characteristics": {}, "num_holdings": 1, "top_10_weight_pct": 100.0,
        "holdings": [{"name": "X", "weight_pct": 100.0}],
        "countries": [], "sectors": [], "performance": {},
        "composition": [{"name": "X", "weight_pct": 100.0}],
        "scraped_at": "2026-12-31T00:00:00Z",
    }


def test_get_product_with_meta_uses_cache(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    first, _, first_cached = jpmorgan_client.get_product_with_meta(
        ETF_ISIN, max_age=300)
    second, _, second_cached = jpmorgan_client.get_product_with_meta(
        ETF_ISIN, max_age=300)

    assert first_cached is False
    assert second_cached is True
    assert calls == [(ETF_ISIN, "es")]
    assert second == first


def test_max_age_zero_bypasses_cache(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    jpmorgan_client.get_product_with_meta(ETF_ISIN, max_age=300)
    jpmorgan_client.get_product_with_meta(ETF_ISIN, max_age=0)

    assert calls == [(ETF_ISIN, "es"), (ETF_ISIN, "es")]


def test_cache_stores_full_composition_but_returns_it_opt_in(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    without = jpmorgan_client.get_product_with_meta(ETF_ISIN)[0]
    with_composition = jpmorgan_client.get_product_with_meta(
        ETF_ISIN, include_composition=True)[0]

    assert calls == [(ETF_ISIN, "es")]
    assert without["composition"] is None
    assert isinstance(with_composition["composition"], list)


def test_per_language_cache_separation(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised("es"), calls)

    jpmorgan_client.get_product_with_meta(ETF_ISIN, language="es")
    jpmorgan_client.get_product_with_meta(ETF_ISIN, language="en")

    assert calls == [(ETF_ISIN, "es"), (ETF_ISIN, "en")]


def test_unsupported_language_falls_back_to_es(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised("es"), calls)

    data, _, _ = jpmorgan_client.get_product_with_meta(ETF_ISIN, language="xx")
    assert data["language"] == "es"
    assert calls == [(ETF_ISIN, "es")]


# =============================================================================
# Service orchestration (task 3.1)
# =============================================================================

def test_fresh_snapshot_avoids_the_client(monkeypatch):
    snapshot = dict(_sample_normalised(), scraped_at=_iso_ago(10))
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_jpmorgan_snapshot",
                        lambda isin, language: snapshot)

    def boom(*args, **kwargs):
        raise AssertionError("client must not be called on a fresh snapshot")

    monkeypatch.setattr(api_service.jpmorgan_client, "get_product_with_meta", boom)

    result = api_service.get_jpmorgan(ETF_ISIN)

    assert result["source"] == "cache"
    assert result["cached_at"] == snapshot["scraped_at"]
    assert result["data"]["composition"] is None
    assert result["remaining_ttl"] > 0

    with_composition = api_service.get_jpmorgan(ETF_ISIN, include_composition=True)
    assert isinstance(with_composition["data"]["composition"], list)


def test_stale_snapshot_triggers_live_call_and_store(monkeypatch):
    stale = dict(_sample_normalised(), scraped_at="2020-01-01T00:00:00Z")
    stored = []
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_jpmorgan_snapshot",
                        lambda isin, language: stale)
    monkeypatch.setattr(api_service.db_store, "store_jpmorgan_snapshot",
                        lambda data: stored.append(data) or 0)

    live = _sample_normalised()
    monkeypatch.setattr(
        api_service.jpmorgan_client, "get_product_with_meta",
        lambda *args, **kwargs: (live, time.time(), False))

    result = api_service.get_jpmorgan(ETF_ISIN)

    assert result["source"] == "scrape"
    assert result["remaining_ttl"] == api_service.CACHE_TTL_SECONDS
    assert stored and stored[0]["composition"] is not None


def test_fresh_true_bypasses_database_and_client_cache(monkeypatch):
    db_calls = []
    seen = {}
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(
        api_service.db_store, "get_jpmorgan_snapshot",
        lambda isin, language: db_calls.append((isin, language)))
    monkeypatch.setattr(api_service.db_store, "store_jpmorgan_snapshot",
                        lambda data: 0)

    def fake(isin, language="es", max_age=None, include_composition=False):
        seen["max_age"] = max_age
        return _sample_normalised(), time.time(), False

    monkeypatch.setattr(api_service.jpmorgan_client, "get_product_with_meta", fake)

    result = api_service.get_jpmorgan(ETF_ISIN, fresh=True)

    assert db_calls == []
    assert seen["max_age"] == 0
    assert result["source"] == "scrape"
    assert result["remaining_ttl"] == 0


def test_max_age_is_forwarded(monkeypatch):
    seen = {}

    def fake(isin, language="es", max_age=None, include_composition=False):
        seen["max_age"] = max_age
        return _sample_normalised(), time.time(), False

    monkeypatch.setattr(api_service.jpmorgan_client, "get_product_with_meta", fake)

    api_service.get_jpmorgan(ETF_ISIN, max_age=60)
    assert seen["max_age"] == 60


def test_failing_store_still_returns_data(monkeypatch):
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_jpmorgan_snapshot",
                        lambda isin, language: -1)
    monkeypatch.setattr(api_service.db_store, "store_jpmorgan_snapshot",
                        lambda data: -1)
    monkeypatch.setattr(
        api_service.jpmorgan_client, "get_product_with_meta",
        lambda *args, **kwargs: (_sample_normalised(), time.time(), False))

    result = api_service.get_jpmorgan(ETF_ISIN)

    assert result["source"] == "scrape"
    assert result["data"]["isin"] == ETF_ISIN


def test_jpmorgan_lock_key_is_prefixed():
    justetf = api_service._get_key_lock(ETF_ISIN, "es")
    jpmorgan = api_service._get_key_lock(ETF_ISIN, "es", source="jpmorgan")

    assert justetf is not jpmorgan
    assert jpmorgan is api_service._get_key_lock(ETF_ISIN, "es", source="jpmorgan")


def test_server_busy_raises(monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    with pytest.raises(api_service.ServerBusyError):
        api_service.get_jpmorgan(ETF_ISIN, fresh=True)


# =============================================================================
# HTTP endpoint (task 3.2)
# =============================================================================

def _fake_endpoint_client(monkeypatch, from_cache=False, calls=None):
    timestamp = time.time()

    def fake(isin, language="es", max_age=None, include_composition=False):
        if calls is not None:
            calls.update(isin=isin, language=language, max_age=max_age,
                         include_composition=include_composition)
        # Normalise the language through the whitelist like the real client.
        served = jpmorgan_client._normalise_language(language)
        data = _sample_normalised(served)
        if not include_composition:
            data["composition"] = None
        return data, timestamp, from_cache

    monkeypatch.setattr(api_service.jpmorgan_client, "get_product_with_meta", fake)
    return timestamp


def test_jpmorgan_endpoint_success(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/jpmorgan/{ETF_ISIN}")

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


def test_jpmorgan_endpoint_cache_hit_headers(client, monkeypatch):
    timestamp = _fake_endpoint_client(monkeypatch, from_cache=True)
    cached_at = datetime.fromtimestamp(
        timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    response = client.get(f"/jpmorgan/{ETF_ISIN}")

    assert response.status_code == 200
    assert response.headers["x-data-source"] == "cache"
    assert response.headers["x-cached-at"] == cached_at


def test_jpmorgan_endpoint_composition_true(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/jpmorgan/{ETF_ISIN}?composition=true")

    assert response.status_code == 200
    assert isinstance(response.json()["composition"], list)
    assert calls["include_composition"] is True


def test_jpmorgan_endpoint_language_passthrough(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/jpmorgan/{ETF_ISIN}?language=en")

    assert response.status_code == 200
    assert response.json()["language"] == "en"
    assert calls["language"] == "en"


def test_jpmorgan_endpoint_unsupported_language_served_as_es(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/jpmorgan/{ETF_ISIN}?language=xx")

    assert response.status_code == 200
    # The client normalises unsupported languages to es.
    assert response.json()["language"] == "es"


def test_jpmorgan_endpoint_max_age_is_forwarded(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/jpmorgan/{ETF_ISIN}?max_age=60")

    assert response.status_code == 200
    assert calls["max_age"] == 60


@pytest.mark.parametrize("error,status", [
    (scraper.InvalidISINError("bad isin"), 400),
    (scraper.ETFNotFoundError("not found"), 404),
    (scraper.UpstreamTimeoutError("timeout"), 504),
    (scraper.UpstreamError("upstream"), 502),
])
def test_jpmorgan_typed_errors_map_to_http_status(client, monkeypatch,
                                                  error, status):
    def fake(*args, **kwargs):
        raise error

    monkeypatch.setattr(api_service.jpmorgan_client, "get_product_with_meta", fake)

    response = client.get(f"/jpmorgan/{ETF_ISIN}")

    assert response.status_code == status
    assert "detail" in response.json()


def test_jpmorgan_server_busy_maps_to_503(client, monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    response = client.get(f"/jpmorgan/{ETF_ISIN}")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


def test_jpmorgan_unexpected_error_hides_internal_details(monkeypatch):
    import api
    from fastapi.testclient import TestClient

    def fake(*args, **kwargs):
        raise RuntimeError("super secret internals")

    monkeypatch.setattr(api_service.jpmorgan_client, "get_product_with_meta", fake)

    with TestClient(api.create_app(), raise_server_exceptions=False) as client:
        response = client.get(f"/jpmorgan/{ETF_ISIN}")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "super secret" not in response.text


def test_root_and_health_mention_jpmorgan(client):
    root = client.get("/").json()
    assert "/jpmorgan/{isin}" in root["endpoints"]
    assert "jpmorgan" in root["sources"]

    health = client.get("/health").json()
    assert "jpmorgan" in health["sources"]
    assert health["jpmorgan_timeout"] == jpmorgan_client.timeout_seconds()
