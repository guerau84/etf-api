"""Network-free tests for the Amundi client, service layer and endpoint."""
import copy
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import amundi_client
import api_service
import JustETFScraper_modern as scraper


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "amundi_response.json"
ISIN = "LU1681043599"
EXPECTED_KEYS = {
    "isin", "product_id", "name", "ticker", "url", "language",
    "investment_objective", "characteristics", "num_holdings",
    "top_10_weight_pct", "holdings", "countries", "sectors", "fund_holdings",
    "fund_countries", "fund_sectors", "performance", "composition",
    "scraped_at",
}


# =============================================================================
# Helpers
# =============================================================================

def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_ago(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def amundi_response():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def amundi_product(amundi_response):
    return amundi_response["products"][0]


def _normalise(product, language="en", include_composition=False):
    return amundi_client.normalize_product(
        product, ISIN, language, 1765000000.0,
        url=f"https://www.amundietf.es/es/individual/products/{ISIN}",
        include_composition=include_composition)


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


# =============================================================================
# Payload (task 1.1)
# =============================================================================

def test_build_payload_is_curated_for_the_requested_isin():
    payload = amundi_client.build_payload("lu1681043599")

    assert payload["productIds"] == [ISIN]
    assert payload["productType"] == "PRODUCT"
    assert payload["context"]["countryCode"] == "ESP"
    assert payload["context"]["languageCode"] == "es"
    assert payload["context"]["userProfileName"] == "RETAIL"
    assert "ISIN" in payload["characteristics"]
    assert "SHARE_MARKETING_NAME" in payload["characteristics"]
    assert "TER" in payload["characteristics"]
    assert {metric["indicator"] for metric in payload["metrics"]} == {
        "shareAnnualizedPerformance", "benchmarkAnnualizedPerformance"}
    assert {metric["period"] for metric in payload["metrics"]} == {
        "ONE_YEAR", "THREE_YEARS", "FIVE_YEARS", "TEN_YEARS"}
    assert payload["breakDown"]["aggregationFields"] == [
        "INDEX_TOP10", "INDEX_COUNTRIES", "INDEX_SECTORS",
        "FUND_TOP10", "FUND_COUNTRIES", "FUND_SECTORS"]
    assert payload["composition"]["compositionFields"] == [
        "date", "type", "bbg", "isin", "name", "weight", "quantity",
        "currency", "sector", "country", "countryOfRisk"]


def test_build_payload_merges_override_and_forces_product_ids(
        tmp_path, monkeypatch):
    override = {
        "productIds": ["OTHER"],
        "characteristics": ["ISIN", "TICKER"],
        "breakDown": {"aggregationFields": ["INDEX_TOP10"]},
        "custom": {"enabled": True},
    }
    path = tmp_path / "payload.json"
    path.write_text(json.dumps(override), encoding="utf-8")
    monkeypatch.setenv("AMUNDI_PAYLOAD_FILE", str(path))

    payload = amundi_client.build_payload(ISIN)

    assert payload["productIds"] == [ISIN]
    assert payload["characteristics"] == ["ISIN", "TICKER"]
    assert payload["breakDown"]["aggregationFields"] == ["INDEX_TOP10"]
    assert payload["custom"] == {"enabled": True}
    # Keys not overridden keep their curated values.
    assert payload["metrics"]


# =============================================================================
# HTTP client (task 1.2)
# =============================================================================

def test_fetch_live_posts_json_and_returns_product(monkeypatch, amundi_response):
    requests = []

    def fake_urlopen(request, timeout=None, context=None):
        requests.append((request, timeout, context))
        return FakeResponse(json.dumps(amundi_response))

    monkeypatch.setattr(amundi_client, "urlopen", fake_urlopen)
    monkeypatch.setattr(amundi_client, "_fetch_url",
                        lambda isin: f"https://example.test/{isin}")

    product, url = amundi_client._fetch_live(ISIN)

    assert product["productId"] == ISIN
    assert url == f"https://example.test/{ISIN}"
    assert len(requests) == 1
    request, timeout, context = requests[0]
    assert request.full_url == amundi_client.PRODUCT_URL
    assert request.get_method() == "POST"
    assert request.get_header("Content-type") == "application/json"
    assert request.get_header("Referer") == "https://www.amundietf.es/"
    body = json.loads(request.data.decode("utf-8"))
    assert body["productIds"] == [ISIN]
    assert timeout == amundi_client.timeout_seconds()
    assert context is not None


def test_fetch_live_maps_http_errors(monkeypatch):
    def not_found(request, timeout=None, context=None):
        from urllib.error import HTTPError
        raise HTTPError(request.full_url, 404, "not found", {}, None)

    monkeypatch.setattr(amundi_client, "urlopen", not_found)
    with pytest.raises(scraper.ETFNotFoundError):
        amundi_client._fetch_live(ISIN)

    def server_error(request, timeout=None, context=None):
        from urllib.error import HTTPError
        raise HTTPError(request.full_url, 500, "boom", {}, None)

    monkeypatch.setattr(amundi_client, "urlopen", server_error)
    with pytest.raises(scraper.UpstreamError):
        amundi_client._fetch_live(ISIN)


def test_fetch_live_maps_timeouts(monkeypatch):
    def timeout(request, timeout=None, context=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(amundi_client, "urlopen", timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        amundi_client._fetch_live(ISIN)

    def url_timeout(request, timeout=None, context=None):
        from urllib.error import URLError
        raise URLError(TimeoutError("timed out"))

    monkeypatch.setattr(amundi_client, "urlopen", url_timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        amundi_client._fetch_live(ISIN)


def test_fetch_live_maps_malformed_json(monkeypatch):
    monkeypatch.setattr(amundi_client, "urlopen",
                        lambda *args, **kwargs: FakeResponse("<html>nope</html>"))
    with pytest.raises(scraper.UpstreamError):
        amundi_client._fetch_live(ISIN)


def test_fetch_live_maps_empty_product_list(monkeypatch):
    monkeypatch.setattr(amundi_client, "urlopen",
                        lambda *args, **kwargs: FakeResponse('{"products": []}'))
    with pytest.raises(scraper.ETFNotFoundError):
        amundi_client._fetch_live(ISIN)


def test_timeout_environment_variable_is_honoured(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout=None, context=None):
        seen["timeout"] = timeout
        return FakeResponse('{"products": []}')

    monkeypatch.setenv("AMUNDI_API_TIMEOUT", "7")
    monkeypatch.setattr(amundi_client, "urlopen", fake_urlopen)

    with pytest.raises(scraper.ETFNotFoundError):
        amundi_client._fetch_live(ISIN)

    assert seen["timeout"] == 7.0


def test_ssl_context_prefers_ca_bundle(tmp_path, monkeypatch):
    bundle = tmp_path / "ca.pem"
    bundle.write_text("", encoding="utf-8")
    seen = []
    monkeypatch.setenv("AMUNDI_CA_BUNDLE", str(bundle))
    monkeypatch.setattr(
        amundi_client.ssl, "create_default_context",
        lambda cafile=None: seen.append(cafile) or SimpleNamespace(cafile=cafile))

    context = amundi_client._ssl_context()

    assert seen == [str(bundle)]
    assert context.cafile == str(bundle)


def test_ssl_context_uses_certifi_then_platform_store(monkeypatch):
    monkeypatch.delenv("AMUNDI_CA_BUNDLE", raising=False)
    monkeypatch.setattr(amundi_client, "certifi",
                        SimpleNamespace(where=lambda: "certifi.pem"))
    seen = []
    monkeypatch.setattr(
        amundi_client.ssl, "create_default_context",
        lambda cafile=None: seen.append(cafile) or SimpleNamespace(cafile=cafile))

    assert amundi_client._ssl_context().cafile == "certifi.pem"
    assert seen == ["certifi.pem"]

    monkeypatch.setattr(amundi_client, "certifi", None)
    seen.clear()
    assert amundi_client._ssl_context().cafile is None
    assert seen == [None]


def test_fetch_url_is_best_effort_and_prefixes_scheme(monkeypatch):
    monkeypatch.setattr(
        amundi_client, "_post_json",
        lambda *args, **kwargs: {ISIN: "www.amundietf.es/es/individual/x"})
    assert amundi_client._fetch_url(ISIN) == (
        "https://www.amundietf.es/es/individual/x")

    def boom(*args, **kwargs):
        raise scraper.UpstreamError("down")

    monkeypatch.setattr(amundi_client, "_post_json", boom)
    assert amundi_client._fetch_url(ISIN) is None


def test_module_imports_without_certifi():
    import subprocess
    import sys

    src = str(Path(__file__).resolve().parents[1] / "src")
    code = (
        "import sys\n"
        f"sys.path.insert(0, {src!r})\n"
        "sys.modules['certifi'] = None\n"
        "import amundi_client\n"
        "assert amundi_client.certifi is None\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr


# =============================================================================
# Normalisation (task 1.3)
# =============================================================================

def test_normalisation_has_the_stable_shape(amundi_product):
    data = _normalise(amundi_product)

    assert set(data) == EXPECTED_KEYS
    assert data["isin"] == ISIN
    assert data["product_id"] == ISIN
    assert data["name"] == "Amundi MSCI World Swap UCITS ETF EUR Acc"
    assert data["ticker"] is None
    assert data["url"].startswith("https://www.amundietf.es/")
    assert data["language"] == "en"
    assert data["composition"] is None
    assert data["scraped_at"] == datetime.fromtimestamp(
        1765000000.0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_characteristics_are_mapped(amundi_product):
    characteristics = _normalise(amundi_product)["characteristics"]

    assert characteristics["ter"] == 0.38
    assert characteristics["benchmark"] == "MSCI Daily Net TR World Euro"
    assert characteristics["aum"] > 0
    assert characteristics["replication_method"] == "Indirect (Unfunded swap)"
    assert characteristics["distribution_policy"] == "Capitalisation"
    assert characteristics["sfdr_classification"] == "Article 6"
    assert characteristics["srri"] == 5
    assert characteristics["launch_date"] == "2018-04-17"
    assert characteristics["issuer"] == "AMUNDI"
    assert characteristics["asset_class"] == "Equity"
    assert characteristics["currency"] == "EUR"
    assert characteristics["currency_hedged"] is False
    assert characteristics["legal_form"] == "SICAV"
    # Fields Amundi does not supply are null, not empty strings.
    assert characteristics["domicile"] is None
    assert characteristics["sub_asset_class"] is None
    assert characteristics["strategy"] is None


def test_index_and_fund_breakdowns_are_separate_and_percentages(
        amundi_product):
    data = _normalise(amundi_product)

    assert data["holdings"][0]["name"] == "APPLE INC"
    assert data["holdings"][0]["weight_pct"] == 5.87  # adjustedWeight * 100
    assert data["countries"][0]["name"] == "United States"
    assert data["countries"][0]["weight_pct"] == 72.81
    assert data["sectors"][0]["name"] == "Information Technology"
    assert data["sectors"][0]["weight_pct"] == 27.85

    assert data["fund_holdings"][0]["name"] == "ASML HOLDING NV"
    assert data["fund_holdings"][0]["weight_pct"] == 8.71
    assert data["fund_countries"][0]["name"] == "Germany"
    assert data["fund_countries"][0]["weight_pct"] == 33.11
    assert data["fund_sectors"][0]["name"] == "Information Technology"

    # The fund basket must not overwrite the index composition.
    assert data["holdings"] != data["fund_holdings"]
    assert data["num_holdings"] == 168
    assert isinstance(data["num_holdings"], int)
    assert data["top_10_weight_pct"] == 26.24


def test_missing_breakdowns_become_empty_lists(amundi_product):
    product = copy.deepcopy(amundi_product)
    product["breakDowns"] = []

    data = _normalise(product)

    assert data["holdings"] == []
    assert data["countries"] == []
    assert data["sectors"] == []
    assert data["fund_holdings"] == []
    assert data["fund_countries"] == []
    assert data["fund_sectors"] == []
    assert data["top_10_weight_pct"] == 0.0


def test_annualized_performance_is_converted(amundi_product):
    performance = _normalise(amundi_product)["performance"]

    assert performance["share_annualized_pct"]["1y"] == 16.8
    assert performance["share_annualized_pct"]["3y"] == 17.13
    assert performance["benchmark_annualized_pct"]["1y"] == 17.21


def test_no_performance_data_returns_empty_object(amundi_product):
    product = copy.deepcopy(amundi_product)
    product["metrics"] = []

    assert _normalise(product)["performance"] == {}


def test_composition_is_opt_in(amundi_product):
    default = _normalise(amundi_product)
    requested = _normalise(amundi_product, include_composition=True)

    assert default["composition"] is None
    assert isinstance(requested["composition"], list)
    first = requested["composition"][0]
    assert first["date"] == "2026-12-02"
    assert first["type"] == "EQUITY_ORDINARY"
    assert first["isin"] == "NL0010273215"
    assert first["name"] == "ASML HOLDING NV"
    assert first["weight_pct"] == 8.71
    assert first["currency"] == "EUR"
    assert first["sector"] == "Information Technology"
    assert first["country"] is None
    assert first["country_of_risk"] == "Netherlands"


def test_language_selects_investment_objective(amundi_product):
    english = _normalise(amundi_product, language="en")
    italian = _normalise(amundi_product, language="it")
    german = _normalise(amundi_product, language="de")
    unknown = _normalise(amundi_product, language="xx")

    assert "seeks to replicate" in english["investment_objective"]
    assert "ha l'obiettivo" in italian["investment_objective"]
    assert "zielt darauf ab" in german["investment_objective"]
    # Unknown languages fall back to the first available text.
    assert unknown["investment_objective"] == german["investment_objective"]


def test_english_uk_variant_is_selected(amundi_product):
    data = _normalise(amundi_product, language="en-uk")
    assert "KIID" in data["investment_objective"]


# =============================================================================
# In-memory cache (task 1.4)
# =============================================================================

def _fake_live(monkeypatch, product, calls):
    def fake(isin):
        calls.append(isin)
        return copy.deepcopy(product), f"https://example.test/{isin}"
    monkeypatch.setattr(amundi_client, "_fetch_live", fake)


def test_get_product_with_meta_uses_cache(monkeypatch, amundi_product):
    calls = []
    _fake_live(monkeypatch, amundi_product, calls)

    first, _, first_cached = amundi_client.get_product_with_meta(
        ISIN, "en", max_age=300)
    second, _, second_cached = amundi_client.get_product_with_meta(
        ISIN, "en", max_age=300)

    assert first_cached is False
    assert second_cached is True
    assert calls == [ISIN]
    assert second == first


def test_max_age_zero_bypasses_cache(monkeypatch, amundi_product):
    calls = []
    _fake_live(monkeypatch, amundi_product, calls)

    amundi_client.get_product_with_meta(ISIN, "en", max_age=300)
    amundi_client.get_product_with_meta(ISIN, "en", max_age=0)

    assert calls == [ISIN, ISIN]


def test_expired_entry_is_refetched(monkeypatch, amundi_product):
    calls = []
    _fake_live(monkeypatch, amundi_product, calls)
    data, _, _ = amundi_client.get_product_with_meta(ISIN, "en", max_age=300)

    key = amundi_client._cache_key(ISIN, "en")
    amundi_client._cache[key] = (time.time() - 1000, data)

    _, _, from_cache = amundi_client.get_product_with_meta(
        ISIN, "en", max_age=60)

    assert from_cache is False
    assert calls == [ISIN, ISIN]


def test_cache_key_includes_language(monkeypatch, amundi_product):
    calls = []
    _fake_live(monkeypatch, amundi_product, calls)

    english, _, english_cached = amundi_client.get_product_with_meta(
        ISIN, "en", max_age=300)
    italian, _, italian_cached = amundi_client.get_product_with_meta(
        ISIN, "it", max_age=300)
    _, _, english_again = amundi_client.get_product_with_meta(
        ISIN, "en", max_age=300)

    assert calls == [ISIN, ISIN]
    assert english_cached is False
    assert italian_cached is False
    assert english_again is True
    assert english["investment_objective"] != italian["investment_objective"]


def test_cache_stores_full_composition_but_returns_it_opt_in(
        monkeypatch, amundi_product):
    calls = []
    _fake_live(monkeypatch, amundi_product, calls)

    without = amundi_client.get_product_with_meta(ISIN, "en")[0]
    with_composition = amundi_client.get_product_with_meta(
        ISIN, "en", include_composition=True)[0]

    assert calls == [ISIN]
    assert without["composition"] is None
    assert isinstance(with_composition["composition"], list)


def test_invalid_isin_is_rejected_without_network(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for an invalid ISIN")

    monkeypatch.setattr(amundi_client, "_fetch_live", boom)

    with pytest.raises(scraper.InvalidISINError):
        amundi_client.get_product_with_meta("NOTANISIN", "en")


# =============================================================================
# Service orchestration (tasks 3.1, 3.2, 3.3)
# =============================================================================

def _normalised(amundi_product, language="en"):
    return amundi_client.normalize_product(
        amundi_product, ISIN, language, time.time(),
        url=f"https://example.test/{ISIN}", include_composition=True)


def test_fresh_snapshot_avoids_the_client(monkeypatch, amundi_product):
    snapshot = dict(_normalised(amundi_product), scraped_at=_iso_ago(10))
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_amundi_snapshot",
                        lambda isin, language: snapshot)

    def boom(*args, **kwargs):
        raise AssertionError("client must not be called on a fresh snapshot")

    monkeypatch.setattr(api_service.amundi_client, "get_product_with_meta", boom)

    result = api_service.get_amundi(ISIN, "en")

    assert result["source"] == "cache"
    assert result["cached_at"] == snapshot["scraped_at"]
    assert result["data"]["composition"] is None
    assert result["remaining_ttl"] > 0

    with_composition = api_service.get_amundi(
        ISIN, "en", include_composition=True)
    assert isinstance(with_composition["data"]["composition"], list)


def test_stale_snapshot_triggers_live_call_and_store(
        monkeypatch, amundi_product):
    stale = dict(_normalised(amundi_product), scraped_at="2020-01-01T00:00:00Z")
    stored = []
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_amundi_snapshot",
                        lambda isin, language: stale)
    monkeypatch.setattr(api_service.db_store, "store_amundi_snapshot",
                        lambda data: stored.append(data) or 0)

    live = _normalised(amundi_product)
    monkeypatch.setattr(
        api_service.amundi_client, "get_product_with_meta",
        lambda *args, **kwargs: (live, time.time(), False))

    result = api_service.get_amundi(ISIN, "en")

    assert result["source"] == "scrape"
    assert result["remaining_ttl"] == api_service.CACHE_TTL_SECONDS
    assert stored and stored[0]["composition"] is not None


def test_fresh_true_bypasses_database_and_client_cache(
        monkeypatch, amundi_product):
    db_calls = []
    seen = {}
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(
        api_service.db_store, "get_amundi_snapshot",
        lambda isin, language: db_calls.append((isin, language)))
    monkeypatch.setattr(api_service.db_store, "store_amundi_snapshot",
                        lambda data: 0)

    def fake(isin, language, max_age=None, include_composition=False):
        seen["max_age"] = max_age
        return _normalised(amundi_product), time.time(), False

    monkeypatch.setattr(api_service.amundi_client, "get_product_with_meta", fake)

    result = api_service.get_amundi(ISIN, "en", fresh=True)

    assert db_calls == []
    assert seen["max_age"] == 0
    assert result["source"] == "scrape"
    assert result["remaining_ttl"] == 0


def test_max_age_is_forwarded(monkeypatch, amundi_product):
    seen = {}

    def fake(isin, language, max_age=None, include_composition=False):
        seen["max_age"] = max_age
        return _normalised(amundi_product), time.time(), False

    monkeypatch.setattr(api_service.amundi_client, "get_product_with_meta", fake)

    api_service.get_amundi(ISIN, "en", max_age=60)
    assert seen["max_age"] == 60


def test_failing_store_still_returns_data(monkeypatch, amundi_product):
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_amundi_snapshot",
                        lambda isin, language: -1)
    monkeypatch.setattr(api_service.db_store, "store_amundi_snapshot",
                        lambda data: -1)
    monkeypatch.setattr(
        api_service.amundi_client, "get_product_with_meta",
        lambda *args, **kwargs: (
            _normalised(amundi_product), time.time(), False))

    result = api_service.get_amundi(ISIN, "en")

    assert result["source"] == "scrape"
    assert result["data"]["isin"] == ISIN


def test_language_snapshots_are_independent(monkeypatch, amundi_product):
    calls = []

    def fake_snapshot(isin, language):
        calls.append((isin, language))
        return dict(_normalised(amundi_product, language=language),
                    scraped_at=_iso_ago(5))

    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_amundi_snapshot",
                        fake_snapshot)

    english = api_service.get_amundi(ISIN, "en")
    italian = api_service.get_amundi(ISIN, "it")

    assert calls == [(ISIN, "en"), (ISIN, "it")]
    assert english["data"]["language"] == "en"
    assert italian["data"]["language"] == "it"
    assert english["data"]["investment_objective"] != (
        italian["data"]["investment_objective"])


def test_amundi_lock_key_is_prefixed_without_changing_justetf():
    justetf = api_service._get_key_lock(ISIN, "en")
    amundi = api_service._get_key_lock(ISIN, "en", source="amundi")

    assert justetf is not amundi
    assert justetf is api_service._get_key_lock(ISIN, "en")
    assert amundi is api_service._get_key_lock(ISIN, "en", source="amundi")


def test_server_busy_raises(monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    with pytest.raises(api_service.ServerBusyError):
        api_service.get_amundi(ISIN, "en", fresh=True)


# =============================================================================
# HTTP endpoint (tasks 4.1, 4.2, 4.3)
# =============================================================================

def _fake_endpoint_client(monkeypatch, amundi_product, from_cache=False,
                          calls=None):
    timestamp = time.time()

    def fake(isin, language, max_age=None, include_composition=False):
        if calls is not None:
            calls.update(isin=isin, language=language, max_age=max_age,
                         include_composition=include_composition)
        data = _normalised(amundi_product, language=language)
        if not include_composition:
            data["composition"] = None
        return data, timestamp, from_cache

    monkeypatch.setattr(api_service.amundi_client, "get_product_with_meta", fake)
    return timestamp


def test_amundi_endpoint_success(client, monkeypatch, amundi_product):
    calls = {}
    _fake_endpoint_client(monkeypatch, amundi_product, calls=calls)

    response = client.get(f"/amundi/{ISIN}?language=it")

    assert response.status_code == 200
    body = response.json()
    assert body["isin"] == ISIN
    assert body["language"] == "it"
    assert body["composition"] is None
    assert response.headers["x-data-source"] == "scrape"
    assert "x-cached-at" not in response.headers
    assert response.headers["cache-control"] == (
        f"public, max-age={api_service.CACHE_TTL_SECONDS}")
    assert response.headers["access-control-expose-headers"] == (
        "X-Data-Source, X-Cached-At")
    # The service always fetches the full composition so it can persist it;
    # the response still hides it unless `composition=true` was requested.
    assert calls["include_composition"] is True


def test_amundi_endpoint_cache_hit_headers(client, monkeypatch, amundi_product):
    timestamp = _fake_endpoint_client(
        monkeypatch, amundi_product, from_cache=True)
    cached_at = datetime.fromtimestamp(
        timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    response = client.get(f"/amundi/{ISIN}?language=en")

    assert response.status_code == 200
    assert response.headers["x-data-source"] == "cache"
    assert response.headers["x-cached-at"] == cached_at


def test_amundi_endpoint_composition_true(client, monkeypatch, amundi_product):
    calls = {}
    _fake_endpoint_client(monkeypatch, amundi_product, calls=calls)

    response = client.get(f"/amundi/{ISIN}?composition=true")

    assert response.status_code == 200
    assert isinstance(response.json()["composition"], list)
    assert calls["include_composition"] is True


def test_amundi_endpoint_accepts_any_language(client, monkeypatch,
                                              amundi_product):
    calls = {}
    _fake_endpoint_client(monkeypatch, amundi_product, calls=calls)

    response = client.get(
        f"/amundi/{ISIN}", headers={"Accept-Language": "de-DE,de;q=0.9"})

    assert response.status_code == 200
    assert calls["language"] == "de"


def test_amundi_endpoint_max_age_is_forwarded(client, monkeypatch,
                                              amundi_product):
    calls = {}
    _fake_endpoint_client(monkeypatch, amundi_product, calls=calls)

    response = client.get(f"/amundi/{ISIN}?max_age=60")

    assert response.status_code == 200
    assert calls["max_age"] == 60


@pytest.mark.parametrize("error,status", [
    (scraper.InvalidISINError("bad isin"), 400),
    (scraper.ETFNotFoundError("not found"), 404),
    (scraper.UpstreamTimeoutError("timeout"), 504),
    (scraper.UpstreamError("upstream"), 502),
])
def test_amundi_typed_errors_map_to_http_status(
        client, monkeypatch, error, status):
    def fake(*args, **kwargs):
        raise error

    monkeypatch.setattr(api_service.amundi_client, "get_product_with_meta", fake)

    response = client.get(f"/amundi/{ISIN}")

    assert response.status_code == status
    assert "detail" in response.json()


def test_amundi_server_busy_maps_to_503(client, monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    response = client.get(f"/amundi/{ISIN}")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


def test_amundi_unexpected_error_hides_internal_details(monkeypatch):
    import api
    from fastapi.testclient import TestClient

    def fake(*args, **kwargs):
        raise RuntimeError("super secret internals")

    monkeypatch.setattr(api_service.amundi_client, "get_product_with_meta", fake)

    with TestClient(api.create_app(), raise_server_exceptions=False) as client:
        response = client.get(f"/amundi/{ISIN}")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "super secret" not in response.text


def test_root_and_health_mention_amundi(client):
    root = client.get("/").json()
    assert "/amundi/{isin}" in root["endpoints"]
    assert "amundi" in root["sources"]

    health = client.get("/health").json()
    assert "amundi" in health["sources"]
    assert health["amundi_timeout"] == amundi_client.timeout_seconds()
