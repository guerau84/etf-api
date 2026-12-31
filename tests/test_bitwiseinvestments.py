"""Network-free tests for the Bitwise Investments client, service layer and endpoint."""
import copy
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

import pytest

import bitwiseinvestments_client
import api_service
import JustETFScraper_modern as scraper


FIXTURE_PATH = Path(__file__).parent / "fixtures" / "etc_info_response.json"
ISIN = "DE000A27Z304"
EXPECTED_KEYS = {
    "isin", "product_id", "name", "ticker", "url", "language",
    "as_of_date", "characteristics", "num_holdings",
    "top_10_weight_pct", "holdings", "countries", "sectors", "performance",
    "composition", "scraped_at",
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
def etc_info_response():
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def clear_bitwise_cache():
    bitwiseinvestments_client.clear_cache()
    yield
    bitwiseinvestments_client.clear_cache()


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
# Task 1.2: Config helpers, _get_json, cache-buster
# =============================================================================

def test_timeout_seconds_default():
    assert bitwiseinvestments_client.timeout_seconds() == 30.0


def test_timeout_seconds_from_env(monkeypatch):
    monkeypatch.setenv("BITWISEINVESTMENTS_API_TIMEOUT", "45")
    assert bitwiseinvestments_client.timeout_seconds() == 45.0


def test_timeout_seconds_invalid_env(monkeypatch):
    monkeypatch.setenv("BITWISEINVESTMENTS_API_TIMEOUT", "not-a-number")
    assert bitwiseinvestments_client.timeout_seconds() == 30.0


def test_date_cache_buster_format():
    buster = bitwiseinvestments_client._date_cache_buster()
    assert buster.isdigit()
    # Should be weekday(1 digit) + month(1 digit) + year(4 digits) + random(1-4 digits)
    assert len(buster) >= 6  # minimum: 1+1+4+0
    assert len(buster) <= 10  # maximum: 1+1+4+4


def test_get_json_timeout_mapping(etc_info_response, monkeypatch):
    def mock_urlopen_timeout(*args, **kwargs):
        raise TimeoutError("timed out")
    
    monkeypatch.setattr(bitwiseinvestments_client, "urlopen", mock_urlopen_timeout)
    
    with pytest.raises(scraper.UpstreamTimeoutError):
        bitwiseinvestments_client._get_json(
            bitwiseinvestments_client.ETC_INFO_URL)


def test_get_json_http_error_mapping(etc_info_response, monkeypatch):
    from urllib.error import HTTPError
    
    def mock_urlopen_http_error(*args, **kwargs):
        raise HTTPError("http://test", 500, "Internal Server Error", {}, None)
    
    monkeypatch.setattr(bitwiseinvestments_client, "urlopen", mock_urlopen_http_error)
    
    with pytest.raises(scraper.UpstreamError):
        bitwiseinvestments_client._get_json(
            bitwiseinvestments_client.ETC_INFO_URL)


def test_get_json_404_mapping(etc_info_response, monkeypatch):
    from urllib.error import HTTPError
    
    def mock_urlopen_404(*args, **kwargs):
        raise HTTPError("http://test", 404, "Not Found", {}, None)
    
    monkeypatch.setattr(bitwiseinvestments_client, "urlopen", mock_urlopen_404)
    
    with pytest.raises(scraper.ETFNotFoundError):
        bitwiseinvestments_client._get_json(
            bitwiseinvestments_client.ETC_INFO_URL)


def test_get_json_success(etc_info_response, monkeypatch):
    body = json.dumps(etc_info_response)
    
    def mock_urlopen_success(*args, **kwargs):
        return FakeResponse(body)
    
    monkeypatch.setattr(bitwiseinvestments_client, "urlopen", mock_urlopen_success)
    
    result = bitwiseinvestments_client._get_json(
        bitwiseinvestments_client.ETC_INFO_URL)
    assert result == etc_info_response


def test_get_json_includes_date_param(etc_info_response, monkeypatch):
    captured_url = {}
    
    def mock_urlopen_capture(request, *args, **kwargs):
        captured_url["url"] = request.full_url
        return FakeResponse(json.dumps(etc_info_response))
    
    monkeypatch.setattr(bitwiseinvestments_client, "urlopen", mock_urlopen_capture)
    
    bitwiseinvestments_client._get_json(
        bitwiseinvestments_client.ETC_INFO_URL)
    
    assert "date=" in captured_url["url"]
    assert captured_url["url"].startswith(
        bitwiseinvestments_client.ETC_INFO_URL)


# =============================================================================
# Task 1.3: Crypto selection
# =============================================================================

def test_validate_isin_valid():
    bitwiseinvestments_client.validate(ISIN)  # should not raise
    bitwiseinvestments_client.validate("US1234567890")


def test_validate_isin_invalid():
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.validate("")
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.validate("SHORT")
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.validate("1234567890123")  # starts with digit
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.validate("A123456789012³")  # 13 chars


def test_normalise_crypto_by_name():
    assert bitwiseinvestments_client.normalise_crypto("Bitcoin") == "Bitcoin"
    assert bitwiseinvestments_client.normalise_crypto("Ethereum") == "Ethereum"
    assert bitwiseinvestments_client.normalise_crypto("Litecoin") == "Litecoin"
    assert bitwiseinvestments_client.normalise_crypto("Solana") == "Solana"


def test_normalise_crypto_by_symbol():
    assert bitwiseinvestments_client.normalise_crypto("BTC") == "Bitcoin"
    assert bitwiseinvestments_client.normalise_crypto("ETH") == "Ethereum"
    assert bitwiseinvestments_client.normalise_crypto("LTC") == "Litecoin"
    assert bitwiseinvestments_client.normalise_crypto("SOL") == "Solana"


def test_normalise_crypto_case_insensitive():
    assert bitwiseinvestments_client.normalise_crypto("bitcoin") == "Bitcoin"
    assert bitwiseinvestments_client.normalise_crypto("BITCOIN") == "Bitcoin"
    assert bitwiseinvestments_client.normalise_crypto("btc") == "Bitcoin"
    assert bitwiseinvestments_client.normalise_crypto("BtC") == "Bitcoin"
    assert bitwiseinvestments_client.normalise_crypto("ethereum") == "Ethereum"
    assert bitwiseinvestments_client.normalise_crypto("ETH") == "Ethereum"


def test_normalise_crypto_polygon_aliases():
    assert bitwiseinvestments_client.normalise_crypto("Polygon") == "Polygon"
    assert bitwiseinvestments_client.normalise_crypto("MATIC") == "Polygon"
    assert bitwiseinvestments_client.normalise_crypto("POL") == "Polygon"
    assert bitwiseinvestments_client.normalise_crypto("matic") == "Polygon"
    assert bitwiseinvestments_client.normalise_crypto("pol") == "Polygon"


def test_normalise_crypto_all_coins():
    expected = {
        "Bitcoin": ["bitcoin", "btc"],
        "Ethereum": ["ethereum", "eth"],
        "Litecoin": ["litecoin", "ltc"],
        "Polkadot": ["polkadot", "dot"],
        "Cardano": ["cardano", "ada"],
        "Solana": ["solana", "sol"],
        "Stellar": ["stellar", "xlm"],
        "Tezos": ["tezos", "xtz"],
        "Uniswap": ["uniswap", "uni"],
        "Polygon": ["polygon", "matic", "pol"],
        "Cosmos": ["cosmos", "atom"],
        "Avalanche": ["avalanche", "avax"],
        "XRP": ["xrp"],
    }
    for canonical, aliases in expected.items():
        for alias in aliases:
            assert bitwiseinvestments_client.normalise_crypto(alias) == canonical
            assert bitwiseinvestments_client.normalise_crypto(alias.upper()) == canonical
            assert bitwiseinvestments_client.normalise_crypto(alias.lower()) == canonical


def test_normalise_crypto_missing():
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.normalise_crypto(None)
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.normalise_crypto("")
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.normalise_crypto("   ")


def test_normalise_crypto_unknown():
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.normalise_crypto("DOGE")
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.normalise_crypto("UNKNOWN")
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.normalise_crypto("ShibaInu")


# =============================================================================
# Task 1.4: Normalization
# =============================================================================

def test_normalize_etc_info_bitcoin(etc_info_response):
    result = bitwiseinvestments_client.normalize_etc_info(
        etc_info_response, ISIN, "Bitcoin", 1765000000.0)
    
    assert set(result.keys()) == EXPECTED_KEYS
    assert result["isin"] == ISIN
    assert result["product_id"] == ISIN
    assert result["name"] is None
    assert result["ticker"] is None
    assert result["url"] is None
    assert result["language"] == "en"
    assert result["as_of_date"] == "2023-02-09"
    
    # Characteristics
    chars = result["characteristics"]
    assert chars["underlying"] == "Bitcoin"
    assert chars["product_type"] == "ETC"
    assert chars["ter"] is None
    assert chars["aum"] is None
    assert chars["inception_date"] is None
    assert chars["domicile"] is None
    assert chars["currency"] is None
    assert chars["benchmark"] is None
    assert chars["replication_method"] is None
    
    # Single holding
    assert result["num_holdings"] == 1
    assert result["top_10_weight_pct"] == 100.0
    assert len(result["holdings"]) == 1
    assert result["holdings"][0]["name"] == "Bitcoin"
    assert result["holdings"][0]["weight_pct"] == 100.0
    assert result["countries"] == []
    assert result["sectors"] == []
    
    # Performance (Bitcoin uses decimal comma)
    perf = result["performance"]
    assert perf["1m"] == 30.68
    assert perf["3m"] == 15.25
    assert perf["1y"] == -46.15
    assert perf["2y"] == 120.50
    
    # Composition is None by default
    assert result["composition"] is None
    assert "scraped_at" in result


def test_normalize_etc_info_ethereum(etc_info_response):
    result = bitwiseinvestments_client.normalize_etc_info(
        etc_info_response, ISIN, "Ethereum", 1765000000.0)
    
    # Performance (Ethereum uses decimal point)
    perf = result["performance"]
    assert perf["1m"] == 21.41
    assert perf["3m"] == 10.75
    assert perf["1y"] == -38.20
    assert perf["2y"] == 95.30
    
    assert result["holdings"][0]["name"] == "Ethereum"
    assert result["characteristics"]["underlying"] == "Ethereum"


def test_normalize_etc_info_with_composition(etc_info_response):
    result = bitwiseinvestments_client.normalize_etc_info(
        etc_info_response, ISIN, "Bitcoin", 1765000000.0,
        include_composition=True)
    
    assert result["composition"] is not None
    assert len(result["composition"]) == 1
    assert result["composition"][0]["name"] == "Bitcoin"
    assert result["composition"][0]["weight_pct"] == 100.0


def test_normalize_etc_info_coin_not_found(etc_info_response):
    with pytest.raises(scraper.ETFNotFoundError):
        bitwiseinvestments_client.normalize_etc_info(
            etc_info_response, ISIN, "Solana", 1765000000.0)


def test_normalize_etc_info_non_object_document():
    with pytest.raises(scraper.UpstreamError):
        bitwiseinvestments_client.normalize_etc_info(
            "not a dict", ISIN, "Bitcoin", 1765000000.0)
    with pytest.raises(scraper.UpstreamError):
        bitwiseinvestments_client.normalize_etc_info(
            ["not", "a", "dict"], ISIN, "Bitcoin", 1765000000.0)


def test_normalize_etc_info_non_object_coin_entry():
    doc = {"dateiso": "2023-02-09T13:30:02.468Z", "Bitcoin": "not a dict"}
    with pytest.raises(scraper.UpstreamError):
        bitwiseinvestments_client.normalize_etc_info(
            doc, ISIN, "Bitcoin", 1765000000.0)


def test_parse_performance_value():
    parse = bitwiseinvestments_client._parse_performance_value
    assert parse(" 30,68%") == 30.68
    assert parse(" 21.41%") == 21.41
    assert parse("-46,15%") == -46.15
    assert parse(" 0%") == 0.0
    assert parse("") is None
    assert parse(None) is None
    assert parse("   ") is None
    assert parse("not-a-number") is None
    assert parse("  123.456%") == 123.46  # rounded to 2 decimals


def test_parse_dateiso():
    parse = bitwiseinvestments_client._parse_dateiso
    assert parse("2023-02-09T13:30:02.468Z") == "2023-02-09"
    assert parse("2023-02-09") == "2023-02-09"
    assert parse(None) is None
    assert parse("") is None
    assert parse("not-a-date") is None
    assert parse("2023/02/09") is None


# =============================================================================
# Task 1.5: Cache and public API
# =============================================================================

def test_get_product_with_meta_cache_miss_then_hit(etc_info_response, monkeypatch):
    call_count = {"count": 0}
    
    def mock_get_json(url):
        call_count["count"] += 1
        return etc_info_response
    
    monkeypatch.setattr(bitwiseinvestments_client, "_get_json", mock_get_json)
    
    # First call: cache miss
    data1, ts1, from_cache1 = bitwiseinvestments_client.get_product_with_meta(
        ISIN, "BTC")
    assert from_cache1 is False
    assert call_count["count"] == 1
    assert data1["holdings"][0]["name"] == "Bitcoin"
    
    # Second call: cache hit
    data2, ts2, from_cache2 = bitwiseinvestments_client.get_product_with_meta(
        ISIN, "BTC")
    assert from_cache2 is True
    assert call_count["count"] == 1  # no additional call
    assert data2["holdings"][0]["name"] == "Bitcoin"


def test_get_product_with_meta_per_crypto_separation(etc_info_response, monkeypatch):
    call_count = {"count": 0}
    
    def mock_get_json(url):
        call_count["count"] += 1
        return etc_info_response
    
    monkeypatch.setattr(bitwiseinvestments_client, "_get_json", mock_get_json)
    
    # Bitcoin
    data_btc, _, _ = bitwiseinvestments_client.get_product_with_meta(
        ISIN, "BTC")
    assert data_btc["holdings"][0]["name"] == "Bitcoin"
    
    # Ethereum (different cache key)
    data_eth, _, _ = bitwiseinvestments_client.get_product_with_meta(
        ISIN, "ETH")
    assert data_eth["holdings"][0]["name"] == "Ethereum"
    assert call_count["count"] == 2  # separate fetch for each crypto
    
    # Bitcoin again (cache hit)
    data_btc2, _, from_cache = bitwiseinvestments_client.get_product_with_meta(
        ISIN, "BTC")
    assert from_cache is True
    assert call_count["count"] == 2  # no additional call


def test_get_product_with_meta_max_age_zero_bypass(etc_info_response, monkeypatch):
    call_count = {"count": 0}
    
    def mock_get_json(url):
        call_count["count"] += 1
        return etc_info_response
    
    monkeypatch.setattr(bitwiseinvestments_client, "_get_json", mock_get_json)
    
    # First call
    bitwiseinvestments_client.get_product_with_meta(ISIN, "BTC")
    assert call_count["count"] == 1
    
    # Second call with max_age=0 (bypass cache)
    data, _, from_cache = bitwiseinvestments_client.get_product_with_meta(
        ISIN, "BTC", max_age=0)
    assert from_cache is False
    assert call_count["count"] == 2  # cache bypassed


def test_get_product_with_meta_include_composition(etc_info_response, monkeypatch):
    def mock_get_json(url):
        return etc_info_response
    
    monkeypatch.setattr(bitwiseinvestments_client, "_get_json", mock_get_json)
    
    # Without composition
    data1, _, _ = bitwiseinvestments_client.get_product_with_meta(
        ISIN, "BTC", include_composition=False)
    assert data1["composition"] is None
    
    # With composition
    data2, _, _ = bitwiseinvestments_client.get_product_with_meta(
        ISIN, "BTC", include_composition=True)
    assert data2["composition"] is not None
    assert len(data2["composition"]) == 1


def test_get_product_with_meta_invalid_isin():
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.get_product_with_meta("BAD", "BTC")


def test_get_product_with_meta_invalid_crypto():
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.get_product_with_meta(ISIN, "DOGE")
    with pytest.raises(scraper.InvalidISINError):
        bitwiseinvestments_client.get_product_with_meta(ISIN, "")


def test_clear_cache():
    bitwiseinvestments_client._cache["TEST"] = (time.time(), {})
    bitwiseinvestments_client.clear_cache()
    assert len(bitwiseinvestments_client._cache) == 0


def test_select_composition():
    data = {"composition": [{"name": "Bitcoin", "weight_pct": 100.0}], "other": "value"}
    
    result1 = bitwiseinvestments_client.select_composition(data, False)
    assert result1["composition"] is None
    assert result1["other"] == "value"
    
    result2 = bitwiseinvestments_client.select_composition(data, True)
    assert result2["composition"] is not None
    assert len(result2["composition"]) == 1
