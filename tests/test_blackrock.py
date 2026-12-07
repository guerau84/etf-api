"""Network-free tests for the BlackRock client, service layer and endpoint."""
import copy
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import blackrock_client
import api_service
import JustETFScraper_modern as scraper


FIXTURES = Path(__file__).parent / "fixtures"
US_CATALOG = FIXTURES / "blackrock_catalog_us.json"
EMEA_CATALOG = FIXTURES / "blackrock_catalog_emea.json"
US_HOLDINGS = FIXTURES / "blackrock_holdings_us.json"
EMEA_HOLDINGS = FIXTURES / "blackrock_holdings_emea.json"

ISIN_US = "US4642872000"
ISIN_EMEA = "IE00B4L5Y983"
EXPECTED_KEYS = {
    "isin", "product_id", "source_region", "name", "ticker", "url",
    "language", "as_of_date", "characteristics", "num_holdings",
    "top_10_weight_pct", "holdings", "countries", "sectors", "performance",
    "composition", "scraped_at",
}


# =============================================================================
# Helpers
# =============================================================================

def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def us_catalog():
    return _load(US_CATALOG)


@pytest.fixture
def emea_catalog():
    return _load(EMEA_CATALOG)


@pytest.fixture
def us_holdings():
    return _load(US_HOLDINGS)


@pytest.fixture
def emea_holdings():
    return _load(EMEA_HOLDINGS)


def _fake_get_json(monkeypatch, us_catalog, emea_catalog,
                   us_holdings=None, emea_holdings=None, calls=None):
    def fake(url):
        if calls is not None:
            calls.append(url)
        if "us/product-screener" in url:
            return copy.deepcopy(us_catalog)
        if "blk-product-screener-server" in url:
            return copy.deepcopy(emea_catalog)
        if "us-ishares" in url:
            return copy.deepcopy(us_holdings)
        return copy.deepcopy(emea_holdings)

    monkeypatch.setattr(blackrock_client, "_get_json", fake)


def _us_record(us_catalog):
    for node in blackrock_client._iter_product_records(us_catalog):
        record = blackrock_client._extract_record(node)
        if record and record["isin"] == ISIN_US:
            return record
    raise AssertionError("IVV not found in the US catalog fixture")


def _emea_record(emea_catalog):
    index = blackrock_client._build_catalog_index(emea_catalog)
    return index["by_isin"][ISIN_EMEA]


def _normalised_us(us_catalog, us_holdings, include_composition=False):
    container = blackrock_client._find_holdings_container(us_holdings)
    rows = blackrock_client._holdings_rows(container["dataPointsByNameMap"])
    return blackrock_client.normalize_product(
        _us_record(us_catalog), rows, "2026-12-05", "us", 1765000000.0,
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
# Configuration (task 1.1)
# =============================================================================

def test_default_timeout_and_catalog_ttl(monkeypatch):
    monkeypatch.delenv("BLACKROCK_API_TIMEOUT", raising=False)
    monkeypatch.delenv("BLACKROCK_CATALOG_TTL", raising=False)

    assert blackrock_client.timeout_seconds() == 30.0
    assert blackrock_client.catalog_ttl_seconds() == 21600.0


def test_environment_overrides_timeout_and_catalog_ttl(monkeypatch):
    monkeypatch.setenv("BLACKROCK_API_TIMEOUT", "7")
    monkeypatch.setenv("BLACKROCK_CATALOG_TTL", "120")

    assert blackrock_client.timeout_seconds() == 7.0
    assert blackrock_client.catalog_ttl_seconds() == 120.0


# =============================================================================
# HTTP (task 1.2)
# =============================================================================

def test_get_json_uses_browser_headers_timeout_and_context(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout=None, context=None):
        seen["request"] = request
        seen["timeout"] = timeout
        seen["context"] = context
        return FakeResponse('{"ok": true}')

    monkeypatch.setattr(blackrock_client, "urlopen", fake_urlopen)

    assert blackrock_client._get_json("https://example.test/json") == {"ok": True}
    request = seen["request"]
    assert request.full_url == "https://example.test/json"
    assert request.get_method() == "GET"
    assert "Mozilla" in request.get_header("User-agent")
    assert seen["timeout"] == blackrock_client.timeout_seconds()
    assert seen["context"] is not None


def test_get_json_decompresses_gzip(monkeypatch):
    import gzip

    monkeypatch.setattr(
        blackrock_client, "urlopen",
        lambda *args, **kwargs: FakeResponse(
            gzip.compress(b'{"ok": 1}')))

    assert blackrock_client._get_json("https://example.test/gz") == {"ok": 1}


def test_get_json_maps_html_body_to_upstream_error(monkeypatch):
    monkeypatch.setattr(
        blackrock_client, "urlopen",
        lambda *args, **kwargs: FakeResponse("<html>nope</html>"))

    with pytest.raises(scraper.UpstreamError):
        blackrock_client._get_json("https://example.test/html")


def test_get_json_maps_http_errors(monkeypatch):
    def raise_http(code):
        def _raise(request, timeout=None, context=None):
            from urllib.error import HTTPError
            raise HTTPError(request.full_url, code, "error", {}, None)
        return _raise

    monkeypatch.setattr(blackrock_client, "urlopen", raise_http(404))
    with pytest.raises(scraper.ETFNotFoundError):
        blackrock_client._get_json("https://example.test/404")

    monkeypatch.setattr(blackrock_client, "urlopen", raise_http(403))
    with pytest.raises(scraper.UpstreamError):
        blackrock_client._get_json("https://example.test/403")

    monkeypatch.setattr(blackrock_client, "urlopen", raise_http(500))
    with pytest.raises(scraper.UpstreamError):
        blackrock_client._get_json("https://example.test/500")


def test_get_json_maps_timeouts_and_malformed_json(monkeypatch):
    def timeout(*args, **kwargs):
        raise TimeoutError("timed out")

    monkeypatch.setattr(blackrock_client, "urlopen", timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        blackrock_client._get_json("https://example.test/timeout")

    monkeypatch.setattr(
        blackrock_client, "urlopen",
        lambda *args, **kwargs: FakeResponse("{not json"))
    with pytest.raises(scraper.UpstreamError):
        blackrock_client._get_json("https://example.test/json")


def test_ssl_context_prefers_ca_bundle(tmp_path, monkeypatch):
    bundle = tmp_path / "ca.pem"
    bundle.write_text("", encoding="utf-8")
    seen = []
    monkeypatch.setenv("BLACKROCK_CA_BUNDLE", str(bundle))
    monkeypatch.setattr(
        blackrock_client.ssl, "create_default_context",
        lambda cafile=None: seen.append(cafile) or SimpleNamespace(cafile=cafile))

    context = blackrock_client._ssl_context()

    assert seen == [str(bundle)]
    assert context.cafile == str(bundle)


def test_ssl_context_uses_certifi_then_platform_store(monkeypatch):
    monkeypatch.delenv("BLACKROCK_CA_BUNDLE", raising=False)
    monkeypatch.setattr(blackrock_client, "certifi",
                        SimpleNamespace(where=lambda: "certifi.pem"))
    seen = []
    monkeypatch.setattr(
        blackrock_client.ssl, "create_default_context",
        lambda cafile=None: seen.append(cafile) or SimpleNamespace(cafile=cafile))

    assert blackrock_client._ssl_context().cafile == "certifi.pem"

    monkeypatch.setattr(blackrock_client, "certifi", None)
    seen.clear()
    assert blackrock_client._ssl_context().cafile is None
    assert seen == [None]


# =============================================================================
# Catalogs (tasks 1.3, 1.4)
# =============================================================================

def test_us_catalog_resolves_isin_ticker_and_portfolio_id(
        monkeypatch, us_catalog, emea_catalog):
    _fake_get_json(monkeypatch, us_catalog, emea_catalog)
    index = blackrock_client.get_catalog("us")

    record = index["by_isin"][ISIN_US]
    assert record["ticker"] == "IVV"
    assert record["portfolio_id"] == "239726"
    # The `{"d": ...}` scalar variant is unwrapped.
    assert record["name"] == "iShares Core S&P 500 ETF"
    assert record["ter"] == 0.03
    assert index["by_ticker"]["IVV"][0]["isin"] == ISIN_US
    assert index["by_portfolio_id"]["239726"]["isin"] == ISIN_US


def test_emea_catalog_resolves_isin_ticker_and_portfolio_id(
        monkeypatch, us_catalog, emea_catalog):
    _fake_get_json(monkeypatch, us_catalog, emea_catalog)
    index = blackrock_client.get_catalog("emea")

    record = index["by_isin"][ISIN_EMEA]
    assert record["ticker"] == "SWDA"
    assert record["portfolio_id"] == "251882"
    assert record["name"] == "iShares Core MSCI World UCITS ETF USD (Acc)"
    assert record["ter"] == 0.2
    assert record["domicile"] == "Ireland"
    assert index["by_ticker"]["SWDA"][0]["isin"] == ISIN_EMEA


# =============================================================================
# Catalog cache (task 1.5)
# =============================================================================

def test_catalog_is_fetched_once_within_the_ttl(
        monkeypatch, us_catalog, emea_catalog):
    calls = []
    _fake_get_json(monkeypatch, us_catalog, emea_catalog, calls=calls)

    blackrock_client.get_catalog("us")
    blackrock_client.get_catalog("us")

    assert len(calls) == 1


def test_expired_catalog_is_refreshed(monkeypatch, us_catalog, emea_catalog):
    calls = []
    _fake_get_json(monkeypatch, us_catalog, emea_catalog, calls=calls)
    blackrock_client.get_catalog("us")

    timestamp, index = blackrock_client._catalog_cache["us"]
    blackrock_client._catalog_cache["us"] = (timestamp - 100000, index)
    blackrock_client.get_catalog("us")

    assert len(calls) == 2


def test_failed_refresh_serves_the_previous_catalog(
        monkeypatch, us_catalog, emea_catalog):
    _fake_get_json(monkeypatch, us_catalog, emea_catalog)
    index = blackrock_client.get_catalog("us")

    timestamp, cached = blackrock_client._catalog_cache["us"]
    blackrock_client._catalog_cache["us"] = (timestamp - 100000, cached)

    def boom(url):
        raise scraper.UpstreamError("catalog down")

    monkeypatch.setattr(blackrock_client, "_get_json", boom)

    assert blackrock_client.get_catalog("us") is index


def test_clear_catalog_cache_forces_a_refetch(
        monkeypatch, us_catalog, emea_catalog):
    calls = []
    _fake_get_json(monkeypatch, us_catalog, emea_catalog, calls=calls)
    blackrock_client.get_catalog("us")
    blackrock_client.clear_catalog_cache()
    blackrock_client.get_catalog("us")

    assert len(calls) == 2


# =============================================================================
# Identifier resolution (tasks 2.1, 2.2)
# =============================================================================

def test_us_isin_routes_to_the_us_catalog(monkeypatch, us_catalog, emea_catalog):
    _fake_get_json(monkeypatch, us_catalog, emea_catalog)

    record, region = blackrock_client.resolve(ISIN_US)

    assert region == "us"
    assert record["ticker"] == "IVV"


def test_non_us_isin_routes_to_the_emea_catalog(
        monkeypatch, us_catalog, emea_catalog):
    _fake_get_json(monkeypatch, us_catalog, emea_catalog)

    record, region = blackrock_client.resolve(ISIN_EMEA)

    assert region == "emea"
    assert record["ticker"] == "SWDA"


def test_emea_miss_falls_back_to_the_us_catalog(
        monkeypatch, us_catalog, emea_catalog):
    _fake_get_json(monkeypatch, us_catalog, emea_catalog)

    record, region = blackrock_client.resolve("IE00FALLBK01")

    assert region == "us"
    assert record["ticker"] == "FBKUS"


def test_us_miss_falls_back_to_the_emea_catalog(
        monkeypatch, us_catalog, emea_catalog):
    _fake_get_json(monkeypatch, us_catalog, emea_catalog)

    record, region = blackrock_client.resolve("US0000000001")

    assert region == "emea"
    assert record["ticker"] == "FBKEM"


def test_isin_missing_from_both_catalogs_raises_not_found(
        monkeypatch, us_catalog, emea_catalog):
    _fake_get_json(monkeypatch, us_catalog, emea_catalog)

    with pytest.raises(scraper.ETFNotFoundError):
        blackrock_client.resolve("IE00ZZZZZZ91")


def test_unique_ticker_resolves(monkeypatch, us_catalog, emea_catalog):
    _fake_get_json(monkeypatch, us_catalog, emea_catalog)

    record, region = blackrock_client.resolve("IVV")

    assert region == "us"
    assert record["isin"] == ISIN_US


def test_colliding_ticker_without_region_is_ambiguous(
        monkeypatch, us_catalog, emea_catalog):
    _fake_get_json(monkeypatch, us_catalog, emea_catalog)

    with pytest.raises(blackrock_client.AmbiguousIdentifierError) as excinfo:
        blackrock_client.resolve("IWD")

    assert "region" in str(excinfo.value)


@pytest.mark.parametrize("region,expected", [
    ("us", "US4642874090"),
    ("emea", "IE00B0M62S72"),
])
def test_region_disambiguates_a_ticker(
        monkeypatch, us_catalog, emea_catalog, region, expected):
    _fake_get_json(monkeypatch, us_catalog, emea_catalog)

    record, resolved_region = blackrock_client.resolve("IWD", region=region)

    assert resolved_region == region
    assert record["isin"] == expected


def test_unknown_ticker_raises_not_found(monkeypatch, us_catalog, emea_catalog):
    _fake_get_json(monkeypatch, us_catalog, emea_catalog)

    with pytest.raises(scraper.ETFNotFoundError):
        blackrock_client.resolve("NOPE")


# =============================================================================
# Validation (task 2.3)
# =============================================================================

@pytest.mark.parametrize("identifier", [ISIN_US, "IVV", "brk.b", "X"])
def test_valid_identifiers_pass_validation(identifier):
    blackrock_client.validate(identifier)


@pytest.mark.parametrize("identifier", ["", "BAD ISIN", "TOOLONGTICKER1234",
                                        "$$$", "BAD_ISIN"])
def test_invalid_identifiers_are_rejected(identifier):
    with pytest.raises(scraper.InvalidISINError):
        blackrock_client.validate(identifier)


def test_invalid_region_is_rejected(monkeypatch):
    with pytest.raises(scraper.InvalidISINError):
        blackrock_client.resolve("IVV", region="asia")


# =============================================================================
# Holdings (tasks 3.1, 3.2)
# =============================================================================

def test_holdings_fetch_reads_the_column_oriented_payload(
        monkeypatch, us_catalog, emea_catalog, us_holdings, emea_holdings):
    calls = []
    _fake_get_json(monkeypatch, us_catalog, emea_catalog, us_holdings,
                   emea_holdings, calls=calls)

    rows, as_of = blackrock_client.fetch_holdings(
        _us_record(us_catalog), "us")

    assert as_of == "2026-12-05"
    assert len(rows) == 12
    assert rows[0]["ticker"] == "AAPL"
    assert rows[0]["weight"] == 5.77894
    url = calls[-1]
    assert "component=holdings.all" in url
    assert "locale=en_US" in url
    assert "targetSite=us-ishares" in url


def test_emea_holdings_use_the_uk_endpoint(
        monkeypatch, us_catalog, emea_catalog, us_holdings, emea_holdings):
    calls = []
    _fake_get_json(monkeypatch, us_catalog, emea_catalog, us_holdings,
                   emea_holdings, calls=calls)

    rows, as_of = blackrock_client.fetch_holdings(
        _emea_record(emea_catalog), "emea")

    assert as_of == "2026-12-04"
    assert len(rows) == 5
    assert rows[0]["weight"] == 4.123456
    url = calls[-1]
    assert "component=holdings" in url
    assert "component=holdings.all" not in url
    assert "locale=en_GB" in url
    assert "targetSite=ishares-uk" in url


def test_positional_zip_tolerates_short_columns(us_holdings):
    container = blackrock_client._find_holdings_container(us_holdings)
    points = container["dataPointsByNameMap"]
    # The fixture's `maturity` column has ten values for twelve positions.
    assert len(points["maturity"]["value"]) == 10

    rows = blackrock_client._holdings_rows(points)

    assert len(rows) == 12
    assert rows[11]["ticker"] == "ASML"
    assert rows[11]["weight"] == 1.2


# =============================================================================
# Normalisation (tasks 3.3, 3.4, 3.5)
# =============================================================================

def test_normalisation_has_the_stable_shape(us_catalog, us_holdings):
    data = _normalised_us(us_catalog, us_holdings)

    assert set(data) == EXPECTED_KEYS
    assert data["isin"] == ISIN_US
    assert data["product_id"] == "239726"
    assert data["source_region"] == "us"
    assert data["name"] == "iShares Core S&P 500 ETF"
    assert data["ticker"] == "IVV"
    assert data["url"] == (
        "https://www.ishares.com/us/products/239726/ishares-core-sp-500-etf")
    assert data["language"] == "en"
    assert data["as_of_date"] == "2026-12-05"
    assert data["composition"] is None
    assert data["scraped_at"] == datetime.fromtimestamp(
        1765000000.0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_characteristics_are_mapped(us_catalog, us_holdings):
    characteristics = _normalised_us(us_catalog, us_holdings)["characteristics"]

    assert characteristics["ter"] == 0.03
    assert characteristics["aum"] == 505000000000.0
    assert characteristics["inception_date"] == "2000-05-15"
    assert characteristics["asset_class"] == "Equity"
    assert characteristics["sub_asset_class"] == "Large Blend"
    # `source_region` is us/emea; the fund's focus comes from `aladdinRegion`.
    assert characteristics["investment_region"] == "North America"
    assert characteristics["country"] == "United States"
    assert characteristics["market_type"] == "Developed"
    assert characteristics["investment_style"] == "Large Blend"
    assert characteristics["currency"] == "USD"
    assert characteristics["domicile"] == "United States"
    assert characteristics["product_type"] == "ETF"
    assert characteristics["benchmark"] == "S&P 500 Index"


def test_missing_characteristic_is_null(emea_catalog, us_holdings):
    index = blackrock_client._build_catalog_index(emea_catalog)
    product = index["by_isin"]["IE00B4L5Y985"]
    container = blackrock_client._find_holdings_container(us_holdings)
    rows = blackrock_client._holdings_rows(container["dataPointsByNameMap"])

    data = blackrock_client.normalize_product(
        product, rows, "2026-12-05", "emea", 1765000000.0)

    assert data["characteristics"]["benchmark"] is None


def test_holdings_are_percentages_and_top_ten(us_catalog, us_holdings):
    data = _normalised_us(us_catalog, us_holdings)

    assert data["holdings"][0]["name"] == "Apple Inc."
    assert data["holdings"][0]["weight_pct"] == 5.78
    assert len(data["holdings"]) == 10
    assert data["num_holdings"] == 12
    assert data["top_10_weight_pct"] == 31.08


def test_composition_is_opt_in_and_sorted(us_catalog, us_holdings):
    default = _normalised_us(us_catalog, us_holdings)
    requested = _normalised_us(us_catalog, us_holdings,
                               include_composition=True)

    assert default["composition"] is None
    assert len(requested["composition"]) == 12
    weights = [item["weight_pct"] for item in requested["composition"]]
    assert weights == sorted(weights, reverse=True)


def test_countries_and_sectors_aggregate_without_nulls(
        us_catalog, us_holdings):
    data = _normalised_us(us_catalog, us_holdings)

    assert data["countries"][0] == {"name": "United States",
                                    "weight_pct": 31.08}
    assert {"name": "Switzerland", "weight_pct": 1.3} in data["countries"]
    assert {"name": "Netherlands", "weight_pct": 1.2} in data["countries"]
    assert data["sectors"][0] == {"name": "Information Technology",
                                  "weight_pct": 17.23}
    # The position without a sector contributes nothing to the aggregate.
    assert all(entry["name"] is not None for entry in data["sectors"])


def test_performance_is_mapped(us_catalog, us_holdings):
    performance = _normalised_us(us_catalog, us_holdings)["performance"]

    assert performance["nav_annualized_pct"] == {
        "1y": 16.8, "3y": 11.2, "5y": 14.05, "10y": 12.75}
    assert performance["ytd_pct"] == 8.42


def test_live_catalog_field_names_are_mapped():
    """Real iShares catalogs use `aladdin*`/`totalNetAssets`/`nav*Annualized`."""
    node = {
        "portfolioId": 251882,
        "isin": "IE00B4L5Y983",
        "localExchangeTicker": "SWDA",
        "fundName": "iShares Core MSCI World UCITS ETF USD (Acc)",
        "productPageUrl": "/uk/individual/products/251882/x",
        "ter": 0.2,
        "totalNetAssets": "140,863,687,636.26",
        "inceptionDate": "2009-09-25",
        "aladdinAssetClass": "Equity",
        "aladdinSubAssetClass": "Large/Mid Cap",
        "aladdinRegion": "Global",
        "aladdinCountry": "Ireland",
        "aladdinMarketType": "Developed",
        "investmentStyle": "Blend",
        "seriesBaseCurrency": "USD",
        "domicile": "Ireland",
        "productType": "ETF",
        "navOneYearAnnualized": 8.3,
        "navThreeYearAnnualized": 17.47,
        "navFiveYearAnnualized": 10.35,
        "navTenYearAnnualized": 9.9,
        "navYearToDate": 7.43,
    }

    record = blackrock_client._extract_record(node)

    assert record["aum"] == 140863687636.26
    assert record["asset_class"] == "Equity"
    assert record["sub_asset_class"] == "Large/Mid Cap"
    assert record["country"] == "Ireland"
    assert record["market_type"] == "Developed"
    assert record["currency"] == "USD"
    assert record["performance"] == {
        "nav_annualized_pct": {"1y": 8.3, "3y": 17.47, "5y": 10.35,
                                "10y": 9.9},
        "ytd_pct": 7.43,
    }


def test_no_performance_returns_an_empty_object(emea_catalog, us_holdings):
    index = blackrock_client._build_catalog_index(emea_catalog)
    product = index["by_isin"]["IE00B4L5Y985"]
    container = blackrock_client._find_holdings_container(us_holdings)
    rows = blackrock_client._holdings_rows(container["dataPointsByNameMap"])

    data = blackrock_client.normalize_product(
        product, rows, "2026-12-05", "emea", 1765000000.0)

    assert data["performance"] == {}


# =============================================================================
# Snapshot cache (task 3.6)
# =============================================================================

def _fake_product(us_catalog, us_holdings):
    container = blackrock_client._find_holdings_container(us_holdings)
    rows = blackrock_client._holdings_rows(container["dataPointsByNameMap"])
    return blackrock_client.normalize_product(
        _us_record(us_catalog), rows, "2026-12-05", "us", time.time(),
        include_composition=True)


def test_get_product_with_meta_uses_cache(
        monkeypatch, us_catalog, us_holdings):
    calls = []
    product = _fake_product(us_catalog, us_holdings)
    monkeypatch.setattr(
        blackrock_client, "resolve",
        lambda identifier, region=None: (calls.append(identifier)
                                         or (_us_record(us_catalog), "us")))
    monkeypatch.setattr(
        blackrock_client, "fetch_holdings",
        lambda record, region: (calls.append("holdings")
                                or ([], "2026-12-05")))

    first, _, first_cached = blackrock_client.get_product_with_meta(
        ISIN_US, max_age=300)
    second, _, second_cached = blackrock_client.get_product_with_meta(
        ISIN_US, max_age=300)

    assert first_cached is False
    assert second_cached is True
    assert calls == [ISIN_US, "holdings"]
    assert second == first
    assert first["isin"] == ISIN_US


def test_max_age_zero_bypasses_the_snapshot_cache(
        monkeypatch, us_catalog, us_holdings):
    calls = []
    monkeypatch.setattr(
        blackrock_client, "resolve",
        lambda identifier, region=None: (calls.append(identifier)
                                         or (_us_record(us_catalog), "us")))
    monkeypatch.setattr(
        blackrock_client, "fetch_holdings",
        lambda record, region: ([], "2026-12-05"))

    blackrock_client.get_product_with_meta(ISIN_US, max_age=300)
    blackrock_client.get_product_with_meta(ISIN_US, max_age=0)

    assert calls == [ISIN_US, ISIN_US]


def test_expired_snapshot_is_refetched(monkeypatch, us_catalog, us_holdings):
    calls = []
    monkeypatch.setattr(
        blackrock_client, "resolve",
        lambda identifier, region=None: (calls.append(identifier)
                                         or (_us_record(us_catalog), "us")))
    monkeypatch.setattr(
        blackrock_client, "fetch_holdings",
        lambda record, region: ([], "2026-12-05"))

    product = blackrock_client.get_product_with_meta(ISIN_US, max_age=300)[0]
    key = blackrock_client._cache_key(ISIN_US, None, "en")
    blackrock_client._cache[key] = (time.time() - 1000, product)

    _, _, from_cache = blackrock_client.get_product_with_meta(
        ISIN_US, max_age=60)

    assert from_cache is False
    assert calls == [ISIN_US, ISIN_US]


def test_cached_document_keeps_full_composition(
        monkeypatch, us_catalog, us_holdings):
    monkeypatch.setattr(
        blackrock_client, "resolve",
        lambda identifier, region=None: (_us_record(us_catalog), "us"))
    monkeypatch.setattr(
        blackrock_client, "fetch_holdings",
        lambda record, region: ([], "2026-12-05"))

    without = blackrock_client.get_product_with_meta(ISIN_US, max_age=300)[0]
    with_composition = blackrock_client.get_product_with_meta(
        ISIN_US, max_age=300, include_composition=True)[0]

    assert without["composition"] is None
    assert isinstance(with_composition["composition"], list)


def test_invalid_identifier_is_rejected_without_network(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not resolve for an invalid identifier")

    monkeypatch.setattr(blackrock_client, "resolve", boom)

    with pytest.raises(scraper.InvalidISINError):
        blackrock_client.get_product_with_meta("BAD ISIN")


# =============================================================================
# Service orchestration (tasks 5.1, 5.2)
# =============================================================================

def _iso_ago(seconds):
    from datetime import timedelta

    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def _normalised_emea(emea_catalog, emea_holdings, include_composition=False):
    container = blackrock_client._find_holdings_container(emea_holdings)
    rows = blackrock_client._holdings_rows(container["dataPointsByNameMap"])
    return blackrock_client.normalize_product(
        _emea_record(emea_catalog), rows, "2026-12-04", "emea", 1765000000.0,
        include_composition=include_composition)


def _normalised(us_catalog, us_holdings, emea_catalog=None,
                emea_holdings=None, identifier=ISIN_US, region=None):
    if identifier in (ISIN_EMEA, "SWDA"):
        return _normalised_emea(emea_catalog, emea_holdings)
    return _normalised_us(us_catalog, us_holdings)


def test_fresh_snapshot_avoids_the_client(
        monkeypatch, us_catalog, us_holdings):
    snapshot = dict(_normalised_us(us_catalog, us_holdings),
                    scraped_at=_iso_ago(10))
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_blackrock_snapshot",
                        lambda isin, language: snapshot)

    def boom(*args, **kwargs):
        raise AssertionError("client must not be called on a fresh snapshot")

    monkeypatch.setattr(api_service.blackrock_client,
                        "get_product_with_meta", boom)

    result = api_service.get_blackrock(ISIN_US)

    assert result["source"] == "cache"
    assert result["cached_at"] == snapshot["scraped_at"]
    assert result["data"]["composition"] is None
    assert result["remaining_ttl"] > 0


def test_stale_snapshot_triggers_live_call_and_store(
        monkeypatch, us_catalog, us_holdings):
    stale = dict(_normalised_us(us_catalog, us_holdings),
                 scraped_at="2020-01-01T00:00:00Z")
    stored = []
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_blackrock_snapshot",
                        lambda isin, language: stale)
    monkeypatch.setattr(api_service.db_store, "store_blackrock_snapshot",
                        lambda data: stored.append(data) or 0)
    monkeypatch.setattr(
        api_service.blackrock_client, "get_product_with_meta",
        lambda *args, **kwargs: (
            _normalised_us(us_catalog, us_holdings,
                           include_composition=True), time.time(), False))

    result = api_service.get_blackrock(ISIN_US)

    assert result["source"] == "scrape"
    assert result["remaining_ttl"] == api_service.CACHE_TTL_SECONDS
    assert stored and stored[0]["composition"] is not None


def test_fresh_true_bypasses_database_and_client_cache(
        monkeypatch, us_catalog, us_holdings):
    db_calls = []
    seen = {}
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(
        api_service.db_store, "get_blackrock_snapshot",
        lambda isin, language: db_calls.append((isin, language)))
    monkeypatch.setattr(api_service.db_store, "store_blackrock_snapshot",
                        lambda data: 0)

    def fake(identifier, region=None, language="en", max_age=None,
             include_composition=False):
        seen["max_age"] = max_age
        seen["region"] = region
        return (_normalised_us(us_catalog, us_holdings,
                               include_composition=True), time.time(), False)

    monkeypatch.setattr(api_service.blackrock_client,
                        "get_product_with_meta", fake)

    result = api_service.get_blackrock(ISIN_US, fresh=True)

    assert db_calls == []
    assert seen["max_age"] == 0
    assert result["source"] == "scrape"
    assert result["remaining_ttl"] == 0


def test_max_age_is_forwarded_to_the_client(
        monkeypatch, us_catalog, us_holdings):
    seen = {}

    def fake(identifier, region=None, language="en", max_age=None,
             include_composition=False):
        seen["max_age"] = max_age
        return (_normalised_us(us_catalog, us_holdings,
                               include_composition=True), time.time(), False)

    monkeypatch.setattr(api_service.blackrock_client,
                        "get_product_with_meta", fake)

    api_service.get_blackrock(ISIN_US, max_age=60)
    assert seen["max_age"] == 60


def test_failing_store_still_returns_data(
        monkeypatch, us_catalog, us_holdings):
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_blackrock_snapshot",
                        lambda isin, language: -1)
    monkeypatch.setattr(api_service.db_store, "store_blackrock_snapshot",
                        lambda data: -1)
    monkeypatch.setattr(
        api_service.blackrock_client, "get_product_with_meta",
        lambda *args, **kwargs: (
            _normalised_us(us_catalog, us_holdings,
                           include_composition=True), time.time(), False))

    result = api_service.get_blackrock(ISIN_US)

    assert result["source"] == "scrape"
    assert result["data"]["isin"] == ISIN_US


def test_blackrock_lock_key_is_prefixed():
    justetf = api_service._get_key_lock(ISIN_US, "en")
    blackrock = api_service._get_key_lock(ISIN_US, "en", source="blackrock")
    amundi = api_service._get_key_lock(ISIN_US, "en", source="amundi")

    assert blackrock is not justetf
    assert blackrock is not amundi
    assert blackrock is api_service._get_key_lock(
        ISIN_US, "en", source="blackrock")


def test_health_mentions_blackrock():
    health = api_service.health()
    assert "blackrock" in health["sources"]
    assert health["blackrock_timeout"] == blackrock_client.timeout_seconds()


def test_ticker_is_resolved_to_isin_for_the_snapshot_key(
        monkeypatch, us_catalog, us_holdings):
    seen = {}
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)

    def fake_snapshot(isin, language):
        seen["isin"] = isin
        return dict(_normalised_us(us_catalog, us_holdings),
                    scraped_at=_iso_ago(5))

    monkeypatch.setattr(api_service.db_store, "get_blackrock_snapshot",
                        fake_snapshot)
    monkeypatch.setattr(
        api_service.blackrock_client, "resolve",
        lambda identifier, region=None: (_us_record(us_catalog), "us"))

    def boom(*args, **kwargs):
        raise AssertionError("holdings must not be fetched on a fresh snapshot")

    monkeypatch.setattr(api_service.blackrock_client,
                        "get_product_with_meta", boom)

    result = api_service.get_blackrock("IVV")

    assert seen["isin"] == ISIN_US
    assert result["source"] == "cache"
    assert result["data"]["ticker"] == "IVV"


# =============================================================================
# HTTP endpoint (tasks 6.1, 6.2, 6.3)
# =============================================================================

def _fake_endpoint_client(monkeypatch, us_catalog, us_holdings,
                          emea_catalog, emea_holdings, from_cache=False,
                          calls=None):
    timestamp = time.time()

    def fake(identifier, region=None, language="en", max_age=None,
             include_composition=False):
        if calls is not None:
            calls.update(identifier=identifier, region=region,
                         language=language, max_age=max_age,
                         include_composition=include_composition)
        if identifier in (ISIN_EMEA, "SWDA"):
            data = _normalised_emea(emea_catalog, emea_holdings,
                                    include_composition=include_composition)
        else:
            data = _normalised_us(us_catalog, us_holdings,
                                  include_composition=include_composition)
        data = dict(data)
        if not include_composition:
            data["composition"] = None
        return data, timestamp, from_cache

    monkeypatch.setattr(api_service.blackrock_client,
                        "get_product_with_meta", fake)
    return timestamp


def test_blackrock_endpoint_us_isin(
        client, monkeypatch, us_catalog, us_holdings, emea_catalog,
        emea_holdings):
    _fake_endpoint_client(monkeypatch, us_catalog, us_holdings,
                          emea_catalog, emea_holdings)

    response = client.get(f"/blackrock/{ISIN_US}")

    assert response.status_code == 200
    body = response.json()
    assert body["isin"] == ISIN_US
    assert body["ticker"] == "IVV"
    assert body["source_region"] == "us"
    assert body["composition"] is None
    assert response.headers["x-data-source"] == "scrape"
    assert "x-cached-at" not in response.headers
    assert response.headers["cache-control"] == (
        f"public, max-age={api_service.CACHE_TTL_SECONDS}")
    assert response.headers["access-control-expose-headers"] == (
        "X-Data-Source, X-Cached-At")


def test_blackrock_endpoint_emea_isin(
        client, monkeypatch, us_catalog, us_holdings, emea_catalog,
        emea_holdings):
    _fake_endpoint_client(monkeypatch, us_catalog, us_holdings,
                          emea_catalog, emea_holdings)

    response = client.get(f"/blackrock/{ISIN_EMEA}")

    assert response.status_code == 200
    body = response.json()
    assert body["isin"] == ISIN_EMEA
    assert body["ticker"] == "SWDA"
    assert body["source_region"] == "emea"


def test_blackrock_endpoint_ticker_with_region_and_composition(
        client, monkeypatch, us_catalog, us_holdings, emea_catalog,
        emea_holdings):
    calls = {}
    _fake_endpoint_client(monkeypatch, us_catalog, us_holdings,
                          emea_catalog, emea_holdings, calls=calls)
    # Ticker resolution happens in the service before the client call.
    monkeypatch.setattr(
        api_service.blackrock_client, "resolve",
        lambda identifier, region=None: (_emea_record(emea_catalog), "emea"))

    response = client.get("/blackrock/SWDA?region=emea&composition=true")

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body["composition"], list)
    assert calls["region"] == "emea"
    assert calls["identifier"] == "SWDA"


def test_blackrock_endpoint_cache_hit_headers(
        client, monkeypatch, us_catalog, us_holdings, emea_catalog,
        emea_holdings):
    timestamp = _fake_endpoint_client(
        monkeypatch, us_catalog, us_holdings, emea_catalog, emea_holdings,
        from_cache=True)
    cached_at = datetime.fromtimestamp(
        timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    response = client.get(f"/blackrock/{ISIN_US}")

    assert response.status_code == 200
    assert response.headers["x-data-source"] == "cache"
    assert response.headers["x-cached-at"] == cached_at


@pytest.mark.parametrize("error,status", [
    (scraper.InvalidISINError("bad isin"), 400),
    (blackrock_client.AmbiguousIdentifierError(
        "Ticker IWD exists in both catalogs; pass ?region=us|emea"), 400),
    (scraper.ETFNotFoundError("not found"), 404),
    (scraper.UpstreamTimeoutError("timeout"), 504),
    (scraper.UpstreamError("upstream"), 502),
])
def test_blackrock_typed_errors_map_to_http_status(
        client, monkeypatch, error, status):
    def fake(*args, **kwargs):
        raise error

    monkeypatch.setattr(api_service.blackrock_client,
                        "get_product_with_meta", fake)

    response = client.get(f"/blackrock/{ISIN_US}")

    assert response.status_code == status
    assert "detail" in response.json()
    if status == 400 and isinstance(error, blackrock_client.AmbiguousIdentifierError):
        assert "region" in response.json()["detail"]


def test_blackrock_server_busy_maps_to_503(client, monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    response = client.get(f"/blackrock/{ISIN_US}")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


def test_blackrock_unexpected_error_hides_internal_details(monkeypatch):
    import api
    from fastapi.testclient import TestClient

    def fake(*args, **kwargs):
        raise RuntimeError("super secret internals")

    monkeypatch.setattr(api_service.blackrock_client,
                        "get_product_with_meta", fake)

    with TestClient(api.create_app(), raise_server_exceptions=False) as client:
        response = client.get(f"/blackrock/{ISIN_US}")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "super secret" not in response.text


def test_root_and_health_mention_blackrock(client):
    root = client.get("/").json()
    assert "/blackrock/{identifier}" in root["endpoints"]
    assert "blackrock" in root["sources"]

    health = client.get("/health").json()
    assert "blackrock" in health["sources"]
    assert health["blackrock_timeout"] == blackrock_client.timeout_seconds()
