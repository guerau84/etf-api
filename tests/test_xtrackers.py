"""Network-free tests for the Xtrackers client, service layer and endpoint."""
import copy
import io
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import api_service
import xtrackers_client
import JustETFScraper_modern as scraper


ETF_ISIN = "LU0274208692"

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


def _make_workbook_bytes() -> bytes:
    """Generate an in-memory Xtrackers-style workbook with openpyxl.

    Layout mirrors the live file: row 1 empty, row 2 disclaimer, row 4 header
    (with an unnamed rank column first), then data rows. The sheet is named
    by an ISO date.
    """
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "2026-12-31"

    # Row 1: empty
    # Row 2: disclaimer
    ws.cell(row=2, column=1, value="Disclaimer: This document is for information only.")
    # Row 3: empty
    # Row 4: header row (column 1 is the unnamed rank column)
    headers = ["", "Name", "ISIN", "Country", "Currency", "Exchange",
               "Type of Security", "Rating", "Primary Listing",
               "Industry Classification", "Weighting"]
    for col_idx, header in enumerate(headers, start=1):
        ws.cell(row=4, column=col_idx, value=header)

    # Data rows (fractional weights, some with '-' placeholders)
    data = [
        [1, "AMAZON.COM INC", "US0231351067", "United States", "USD",
         "NASDAQ", "Renta Variable", "Baa1", "NASDAQ Composite Index",
         "Consumer Discretionary", 0.0843988395],
        [2, "MICROSOFT CORP", "US5949181045", "United States", "USD",
         "NASDAQ", "Renta Variable", "A3", "NASDAQ Composite Index",
         "Technology", 0.0721234567],
        [3, "APPLE INC", "US0378331005", "United States", "USD",
         "NASDAQ", "Renta Variable", "A1", "NASDAQ Composite Index",
         "Technology", 0.0654321098],
        [4, "NESTLE SA", "CH0038863350", "Switzerland", "CHF",
         "SIX", "Renta Variable", "-", "-", "Consumer Staples", 0.0123456789],
        [5, "-", "-", "-", "-", "-", "-", "-", "-", "-", 0.0000000002],
    ]
    for row_idx, row in enumerate(data, start=5):
        for col_idx, value in enumerate(row, start=1):
            ws.cell(row=row_idx, column=col_idx, value=value)

    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


class FakeResponse:
    def __init__(self, body, status=200):
        self.body = body
        self.status = status

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


@pytest.fixture
def workbook_bytes():
    return _make_workbook_bytes()


# =============================================================================
# HTTP client (task 2.1)
# =============================================================================

def test_get_bytes_returns_error_body_for_http_errors(monkeypatch):
    from urllib.error import HTTPError
    import io

    def server_error(request, timeout=None, context=None):
        # Simulate HTTP 500 with an HTML error body
        html_body = b"<html><body>Error page</body></html>"
        raise HTTPError(request.full_url, 500, "boom", {}, io.BytesIO(html_body))

    monkeypatch.setattr(xtrackers_client, "urlopen", server_error)
    # The body is returned so the caller can detect non-workbook content
    body = xtrackers_client._get_bytes("https://example.test/x")
    assert body == b"<html><body>Error page</body></html>"


def test_get_bytes_http_error_without_readable_body(monkeypatch):
    from urllib.error import HTTPError

    def server_error(request, timeout=None, context=None):
        # HTTPError with no readable body
        raise HTTPError(request.full_url, 500, "boom", {}, None)

    monkeypatch.setattr(xtrackers_client, "urlopen", server_error)
    with pytest.raises(scraper.UpstreamError):
        xtrackers_client._get_bytes("https://example.test/x")


def test_get_bytes_maps_timeouts(monkeypatch):
    def timeout(request, timeout=None, context=None):
        raise TimeoutError("timed out")

    monkeypatch.setattr(xtrackers_client, "urlopen", timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        xtrackers_client._get_bytes("https://example.test/x")

    def url_timeout(request, timeout=None, context=None):
        from urllib.error import URLError
        raise URLError(TimeoutError("timed out"))

    monkeypatch.setattr(xtrackers_client, "urlopen", url_timeout)
    with pytest.raises(scraper.UpstreamTimeoutError):
        xtrackers_client._get_bytes("https://example.test/x")


def test_timeout_environment_variable_is_honoured(monkeypatch, workbook_bytes):
    seen = {}

    def fake_urlopen(request, timeout=None, context=None):
        seen["timeout"] = timeout
        return FakeResponse(workbook_bytes)

    monkeypatch.setenv("XTRACKERS_API_TIMEOUT", "7")
    monkeypatch.setattr(xtrackers_client, "urlopen", fake_urlopen)

    xtrackers_client._get_bytes("https://example.test/x")
    assert seen["timeout"] == 7.0


def test_ssl_context_prefers_ca_bundle(tmp_path, monkeypatch):
    bundle = tmp_path / "ca.pem"
    bundle.write_text("", encoding="utf-8")
    seen = []
    monkeypatch.setenv("XTRACKERS_CA_BUNDLE", str(bundle))
    monkeypatch.setattr(
        xtrackers_client.ssl, "create_default_context",
        lambda cafile=None: seen.append(cafile) or SimpleNamespace(cafile=cafile))

    context = xtrackers_client._ssl_context()
    assert seen == [str(bundle)]
    assert context.cafile == str(bundle)


def test_ssl_context_uses_certifi_then_platform_store(monkeypatch):
    monkeypatch.delenv("XTRACKERS_CA_BUNDLE", raising=False)
    monkeypatch.setattr(xtrackers_client, "certifi",
                        SimpleNamespace(where=lambda: "certifi.pem"))
    seen = []
    monkeypatch.setattr(
        xtrackers_client.ssl, "create_default_context",
        lambda cafile=None: seen.append(cafile) or SimpleNamespace(cafile=cafile))

    assert xtrackers_client._ssl_context().cafile == "certifi.pem"
    assert seen == ["certifi.pem"]

    monkeypatch.setattr(xtrackers_client, "certifi", None)
    seen.clear()
    assert xtrackers_client._ssl_context().cafile is None
    assert seen == [None]


# =============================================================================
# ISIN validation and language normalization (task 2.2)
# =============================================================================

def test_validate_accepts_valid_isin():
    xtrackers_client.validate(ETF_ISIN)
    xtrackers_client.validate(ETF_ISIN.lower())


def test_validate_rejects_invalid_isin():
    with pytest.raises(scraper.InvalidISINError):
        xtrackers_client.validate("NOTANISIN")
    with pytest.raises(scraper.InvalidISINError):
        xtrackers_client.validate("")
    with pytest.raises(scraper.InvalidISINError):
        xtrackers_client.validate("SHORT")


def test_normalise_language_primary_subtag():
    assert xtrackers_client.normalise_language("en-US") == "en"
    assert xtrackers_client.normalise_language("es-ES") == "es"
    assert xtrackers_client.normalise_language("EN") == "en"
    assert xtrackers_client.normalise_language("  de-AT  ") == "de"


def test_normalise_language_unsupported():
    with pytest.raises(scraper.UnsupportedLanguageError):
        xtrackers_client.normalise_language("fr")
    with pytest.raises(scraper.UnsupportedLanguageError):
        xtrackers_client.normalise_language("pt")


def test_export_locale_mapping():
    assert xtrackers_client.export_locale("en") == "GBR/ENG"
    assert xtrackers_client.export_locale("es") == "ESP/SPA"
    assert xtrackers_client.export_locale("it") == "ITA/ITA"
    assert xtrackers_client.export_locale("de") == "DEU/DEU"
    # Regional tags normalize to primary subtag
    assert xtrackers_client.export_locale("en-US") == "GBR/ENG"


def test_constituent_url():
    url = xtrackers_client.constituent_url(ETF_ISIN, "en")
    assert url == f"https://etf.deutsche-am.com/etfdata/export/GBR/ENG/excel/product/constituent/{ETF_ISIN}"

    url = xtrackers_client.constituent_url(ETF_ISIN, "es")
    assert "/ESP/SPA/" in url

    url = xtrackers_client.constituent_url(ETF_ISIN.lower(), "en-US")
    assert ETF_ISIN in url  # uppercased
    assert "/GBR/ENG/" in url


# =============================================================================
# Workbook parsing (task 2.3)
# =============================================================================

def test_parse_workbook_non_pk_body_raises_not_found():
    html_body = b"<html><body>Error page</body></html>"
    with pytest.raises(scraper.ETFNotFoundError):
        xtrackers_client._parse_workbook(html_body, ETF_ISIN, "en", time.time())


def test_parse_workbook_malformed_raises_upstream():
    # PK magic but not a valid xlsx
    fake_pk = b"PK\x03\x04" + b"\x00" * 100
    with pytest.raises(scraper.UpstreamError):
        xtrackers_client._parse_workbook(fake_pk, ETF_ISIN, "en", time.time())


def test_parse_workbook_success(workbook_bytes):
    data = xtrackers_client._parse_workbook(
        workbook_bytes, ETF_ISIN, "en", 1765000000.0)

    assert set(data) == EXPECTED_KEYS
    assert data["isin"] == ETF_ISIN
    assert data["product_id"] == ETF_ISIN
    assert data["name"] is None
    assert data["ticker"] is None
    assert data["url"] is None
    assert data["language"] == "en"
    assert data["as_of_date"] == "2026-12-31"
    assert data["characteristics"] == {}
    assert data["performance"] == {}
    assert data["num_holdings"] == 5
    assert data["composition"] is not None  # include_composition=True
    assert data["scraped_at"] == datetime.fromtimestamp(
        1765000000.0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_parse_workbook_header_not_found(workbook_bytes):
    # Create a workbook without the ISIN/Weighting header
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "2026-12-31"
    ws.cell(row=1, column=1, value="Some other data")
    ws.cell(row=2, column=1, value="No header here")
    buffer = io.BytesIO()
    wb.save(buffer)

    with pytest.raises(scraper.UpstreamError):
        xtrackers_client._parse_workbook(
            buffer.getvalue(), ETF_ISIN, "en", time.time())


# =============================================================================
# Normalization (task 2.4)
# =============================================================================

def test_normalization_weights_and_sorting(workbook_bytes):
    data = xtrackers_client._parse_workbook(
        workbook_bytes, ETF_ISIN, "en", 1765000000.0)

    holdings = data["holdings"]
    assert len(holdings) == 5  # all 5 positions (less than 10)

    # Sorted by weight descending
    weights = [h["weight_pct"] for h in holdings]
    assert weights == sorted(weights, reverse=True)

    # First position: AMAZON with 0.0843988395 -> 8.44%
    assert holdings[0]["name"] == "AMAZON.COM INC"
    assert holdings[0]["isin"] == "US0231351067"
    assert holdings[0]["weight_pct"] == 8.44
    assert holdings[0]["country"] == "United States"
    assert holdings[0]["currency"] == "USD"
    assert holdings[0]["sector"] == "Consumer Discretionary"

    # Placeholder row: '-' values become None
    last = holdings[-1]
    assert last["name"] is None
    assert last["isin"] is None


def test_normalization_top_10_weight(workbook_bytes):
    data = xtrackers_client._parse_workbook(
        workbook_bytes, ETF_ISIN, "en", 1765000000.0)

    # Sum of all raw weights * 100, rounded to 2 decimals
    expected = round(
        (0.0843988395 + 0.0721234567 + 0.0654321098 + 0.0123456789 + 0.0000000002) * 100,
        2)
    assert data["top_10_weight_pct"] == expected


def test_normalization_countries_and_sectors(workbook_bytes):
    data = xtrackers_client._parse_workbook(
        workbook_bytes, ETF_ISIN, "en", 1765000000.0)

    countries = data["countries"]
    assert len(countries) <= 5
    # United States should be first (largest aggregated weight)
    assert countries[0]["name"] == "United States"
    assert countries[0]["weight_pct"] > 0

    sectors = data["sectors"]
    assert len(sectors) <= 5
    # Technology should be among the top
    tech = next((s for s in sectors if s["name"] == "Technology"), None)
    assert tech is not None


def test_normalization_composition_fields(workbook_bytes):
    data = xtrackers_client._parse_workbook(
        workbook_bytes, ETF_ISIN, "en", 1765000000.0,
        include_composition=True)

    composition = data["composition"]
    assert composition is not None
    assert len(composition) == 5

    first = composition[0]
    assert "exchange" in first
    assert "rating" in first
    assert "primary_listing" in first
    assert "security_type" in first
    assert first["exchange"] == "NASDAQ"
    assert first["rating"] == "Baa1"
    assert first["primary_listing"] == "NASDAQ Composite Index"
    assert first["security_type"] == "Renta Variable"


def test_normalize_product_direct():
    positions = [
        {"name": "TEST1", "isin": "US0000000001", "weight": 0.5,
         "country": "USA", "currency": "USD", "sector": "Tech",
         "exchange": "NYSE", "rating": "A1", "primary_listing": "NYSE",
         "security_type": "Equity"},
        {"name": "TEST2", "isin": "US0000000002", "weight": 0.3,
         "country": "USA", "currency": "USD", "sector": "Tech",
         "exchange": "NASDAQ", "rating": "A3", "primary_listing": "NASDAQ",
         "security_type": "Equity"},
        {"name": "TEST3", "isin": "US0000000003", "weight": 0.2,
         "country": "Germany", "currency": "EUR", "sector": "Finance",
         "exchange": "XETRA", "rating": "Baa1", "primary_listing": "XETRA",
         "security_type": "Equity"},
    ]
    data = xtrackers_client.normalize_product(
        positions, ETF_ISIN, "en", "2026-12-31", 1765000000.0,
        include_composition=False)

    assert data["num_holdings"] == 3
    assert data["top_10_weight_pct"] == 100.0
    assert len(data["holdings"]) == 3
    assert data["holdings"][0]["weight_pct"] == 50.0
    assert data["holdings"][1]["weight_pct"] == 30.0
    assert data["holdings"][2]["weight_pct"] == 20.0
    assert data["composition"] is None

    # Countries aggregation
    assert len(data["countries"]) == 2
    assert data["countries"][0]["name"] == "USA"
    assert data["countries"][0]["weight_pct"] == 80.0
    assert data["countries"][1]["name"] == "Germany"
    assert data["countries"][1]["weight_pct"] == 20.0


# =============================================================================
# In-memory cache (task 2.5)
# =============================================================================

def _sample_normalised():
    return {
        "isin": ETF_ISIN, "product_id": ETF_ISIN, "name": None, "ticker": None,
        "url": None, "language": "en", "as_of_date": "2026-12-31",
        "characteristics": {}, "num_holdings": 1, "top_10_weight_pct": 100.0,
        "holdings": [{"name": "X", "isin": "US0000000001", "weight_pct": 100.0,
                      "sector": "Tech", "country": "USA", "currency": "USD"}],
        "countries": [{"name": "USA", "weight_pct": 100.0}],
        "sectors": [{"name": "Tech", "weight_pct": 100.0}],
        "performance": {},
        "composition": [{"name": "X", "isin": "US0000000001", "weight_pct": 100.0,
                         "sector": "Tech", "country": "USA", "currency": "USD",
                         "exchange": "NYSE", "rating": "A1",
                         "primary_listing": "NYSE", "security_type": "Equity"}],
        "scraped_at": "2026-12-31T00:00:00Z",
    }


def _fake_live(monkeypatch, data, calls):
    def fake(isin, language):
        calls.append((isin, language))
        return copy.deepcopy(data)
    monkeypatch.setattr(xtrackers_client, "_fetch_live", fake)


def test_get_product_with_meta_uses_cache(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    first, _, first_cached = xtrackers_client.get_product_with_meta(
        ETF_ISIN, max_age=300)
    second, _, second_cached = xtrackers_client.get_product_with_meta(
        ETF_ISIN, max_age=300)

    assert first_cached is False
    assert second_cached is True
    assert calls == [(ETF_ISIN, "en")]
    assert second == first


def test_max_age_zero_bypasses_cache(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    xtrackers_client.get_product_with_meta(ETF_ISIN, max_age=300)
    xtrackers_client.get_product_with_meta(ETF_ISIN, max_age=0)

    assert calls == [(ETF_ISIN, "en"), (ETF_ISIN, "en")]


def test_cache_stores_full_composition_but_returns_it_opt_in(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    without = xtrackers_client.get_product_with_meta(ETF_ISIN)[0]
    with_composition = xtrackers_client.get_product_with_meta(
        ETF_ISIN, include_composition=True)[0]

    assert calls == [(ETF_ISIN, "en")]
    assert without["composition"] is None
    assert isinstance(with_composition["composition"], list)


def test_language_cache_separation(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    # Different languages use different cache keys
    xtrackers_client.get_product_with_meta(ETF_ISIN, language="en")
    xtrackers_client.get_product_with_meta(ETF_ISIN, language="es")
    xtrackers_client.get_product_with_meta(ETF_ISIN, language="en")

    assert calls == [(ETF_ISIN, "en"), (ETF_ISIN, "es")]


def test_regional_language_shares_cache(monkeypatch):
    calls = []
    _fake_live(monkeypatch, _sample_normalised(), calls)

    # en-US normalizes to en, so it shares the cache
    xtrackers_client.get_product_with_meta(ETF_ISIN, language="en")
    _, _, cached = xtrackers_client.get_product_with_meta(
        ETF_ISIN, language="en-US")

    assert cached is True
    assert calls == [(ETF_ISIN, "en")]


def test_invalid_isin_rejected_before_fetch(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for an invalid ISIN")

    monkeypatch.setattr(xtrackers_client, "_fetch_live", boom)
    with pytest.raises(scraper.InvalidISINError):
        xtrackers_client.get_product_with_meta("NOTANISIN")


def test_unsupported_language_rejected_before_fetch(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for an unsupported language")

    monkeypatch.setattr(xtrackers_client, "_fetch_live", boom)
    with pytest.raises(scraper.UnsupportedLanguageError):
        xtrackers_client.get_product_with_meta(ETF_ISIN, language="fr")


# =============================================================================
# Service orchestration (task 4.1)
# =============================================================================

def test_fresh_snapshot_avoids_the_client(monkeypatch):
    snapshot = dict(_sample_normalised(), scraped_at=_iso_ago(10))
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_xtrackers_snapshot",
                        lambda isin, language: snapshot)

    def boom(*args, **kwargs):
        raise AssertionError("client must not be called on a fresh snapshot")

    monkeypatch.setattr(api_service.xtrackers_client, "get_product_with_meta", boom)

    result = api_service.get_xtrackers(ETF_ISIN)

    assert result["source"] == "cache"
    assert result["cached_at"] == snapshot["scraped_at"]
    assert result["data"]["composition"] is None
    assert result["remaining_ttl"] > 0

    with_composition = api_service.get_xtrackers(ETF_ISIN, include_composition=True)
    assert isinstance(with_composition["data"]["composition"], list)


def test_stale_snapshot_triggers_live_call_and_store(monkeypatch):
    stale = dict(_sample_normalised(), scraped_at="2020-01-01T00:00:00Z")
    stored = []
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_xtrackers_snapshot",
                        lambda isin, language: stale)
    monkeypatch.setattr(api_service.db_store, "store_xtrackers_snapshot",
                        lambda data: stored.append(data) or 0)

    live = _sample_normalised()
    monkeypatch.setattr(
        api_service.xtrackers_client, "get_product_with_meta",
        lambda *args, **kwargs: (live, time.time(), False))

    result = api_service.get_xtrackers(ETF_ISIN)

    assert result["source"] == "scrape"
    assert result["remaining_ttl"] == api_service.CACHE_TTL_SECONDS
    assert stored and stored[0]["composition"] is not None


def test_fresh_true_bypasses_database_and_client_cache(monkeypatch):
    db_calls = []
    seen = {}
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(
        api_service.db_store, "get_xtrackers_snapshot",
        lambda isin, language: db_calls.append((isin, language)))
    monkeypatch.setattr(api_service.db_store, "store_xtrackers_snapshot",
                        lambda data: 0)

    def fake(isin, language="en", max_age=None, include_composition=False):
        seen["max_age"] = max_age
        seen["language"] = language
        return _sample_normalised(), time.time(), False

    monkeypatch.setattr(api_service.xtrackers_client, "get_product_with_meta", fake)

    result = api_service.get_xtrackers(ETF_ISIN, fresh=True)

    assert db_calls == []
    assert seen["max_age"] == 0
    assert result["source"] == "scrape"
    assert result["remaining_ttl"] == 0


def test_max_age_is_forwarded(monkeypatch):
    seen = {}

    def fake(isin, language="en", max_age=None, include_composition=False):
        seen["max_age"] = max_age
        return _sample_normalised(), time.time(), False

    monkeypatch.setattr(api_service.xtrackers_client, "get_product_with_meta", fake)

    api_service.get_xtrackers(ETF_ISIN, max_age=60)
    assert seen["max_age"] == 60


def test_canonical_language_cache_keys(monkeypatch):
    seen = {}

    def fake(isin, language="en", max_age=None, include_composition=False):
        seen["language"] = language
        return _sample_normalised(), time.time(), False

    monkeypatch.setattr(api_service.xtrackers_client, "get_product_with_meta", fake)

    # en-US should be normalized to en before reaching the client
    api_service.get_xtrackers(ETF_ISIN, language="en-US")
    assert seen["language"] == "en"


def test_failing_store_still_returns_data(monkeypatch):
    monkeypatch.setattr(api_service.db_store, "is_configured", lambda: True)
    monkeypatch.setattr(api_service.db_store, "get_xtrackers_snapshot",
                        lambda isin, language: -1)
    monkeypatch.setattr(api_service.db_store, "store_xtrackers_snapshot",
                        lambda data: -1)
    monkeypatch.setattr(
        api_service.xtrackers_client, "get_product_with_meta",
        lambda *args, **kwargs: (_sample_normalised(), time.time(), False))

    result = api_service.get_xtrackers(ETF_ISIN)

    assert result["source"] == "scrape"
    assert result["data"]["isin"] == ETF_ISIN


def test_xtrackers_lock_key_is_prefixed():
    justetf = api_service._get_key_lock(ETF_ISIN, "en")
    xtrackers = api_service._get_key_lock(ETF_ISIN, "en", source="xtrackers")

    assert justetf is not xtrackers
    assert xtrackers is api_service._get_key_lock(ETF_ISIN, "en", source="xtrackers")


def test_server_busy_raises(monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    with pytest.raises(api_service.ServerBusyError):
        api_service.get_xtrackers(ETF_ISIN, fresh=True)


def test_unsupported_language_raises(monkeypatch):
    with pytest.raises(scraper.UnsupportedLanguageError):
        api_service.get_xtrackers(ETF_ISIN, language="fr")


# =============================================================================
# HTTP endpoint (task 4.2)
# =============================================================================

def _fake_endpoint_client(monkeypatch, from_cache=False, calls=None):
    timestamp = time.time()

    def fake(isin, language="en", max_age=None, include_composition=False):
        if calls is not None:
            calls.update(isin=isin, language=language, max_age=max_age,
                         include_composition=include_composition)
        data = _sample_normalised()
        data["language"] = language
        if not include_composition:
            data["composition"] = None
        return data, timestamp, from_cache

    monkeypatch.setattr(api_service.xtrackers_client, "get_product_with_meta", fake)
    return timestamp


def test_xtrackers_endpoint_success(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/xtrackers/{ETF_ISIN}")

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


def test_xtrackers_endpoint_cache_hit_headers(client, monkeypatch):
    timestamp = _fake_endpoint_client(monkeypatch, from_cache=True)
    cached_at = datetime.fromtimestamp(
        timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    response = client.get(f"/xtrackers/{ETF_ISIN}")

    assert response.status_code == 200
    assert response.headers["x-data-source"] == "cache"
    assert response.headers["x-cached-at"] == cached_at


def test_xtrackers_endpoint_composition_true(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/xtrackers/{ETF_ISIN}?composition=true")

    assert response.status_code == 200
    assert isinstance(response.json()["composition"], list)
    assert calls["include_composition"] is True


def test_xtrackers_endpoint_language_param(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/xtrackers/{ETF_ISIN}?language=es")

    assert response.status_code == 200
    assert calls["language"] == "es"


def test_xtrackers_endpoint_regional_language_normalized(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/xtrackers/{ETF_ISIN}?language=en-US")

    assert response.status_code == 200
    # The service normalizes en-US to en before calling the client
    assert calls["language"] == "en"


def test_xtrackers_endpoint_accept_language_fallback(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(
        f"/xtrackers/{ETF_ISIN}",
        headers={"Accept-Language": "fr-FR,es;q=0.8"})

    assert response.status_code == 200
    # fr is not supported, es is the first supported tag
    assert calls["language"] == "es"


def test_xtrackers_endpoint_max_age_is_forwarded(client, monkeypatch):
    calls = {}
    _fake_endpoint_client(monkeypatch, calls=calls)

    response = client.get(f"/xtrackers/{ETF_ISIN}?max_age=60")

    assert response.status_code == 200
    assert calls["max_age"] == 60


@pytest.mark.parametrize("error,status", [
    (scraper.InvalidISINError("bad isin"), 400),
    (scraper.UnsupportedLanguageError("bad lang"), 400),
    (scraper.ETFNotFoundError("not found"), 404),
    (scraper.UpstreamTimeoutError("timeout"), 504),
    (scraper.UpstreamError("upstream"), 502),
])
def test_xtrackers_typed_errors_map_to_http_status(client, monkeypatch,
                                                  error, status):
    def fake(*args, **kwargs):
        raise error

    monkeypatch.setattr(api_service.xtrackers_client, "get_product_with_meta", fake)

    response = client.get(f"/xtrackers/{ETF_ISIN}")

    assert response.status_code == status
    assert "detail" in response.json()


def test_xtrackers_server_busy_maps_to_503(client, monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    response = client.get(f"/xtrackers/{ETF_ISIN}")

    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"


def test_xtrackers_unexpected_error_hides_internal_details(monkeypatch):
    import api
    from fastapi.testclient import TestClient

    def fake(*args, **kwargs):
        raise RuntimeError("super secret internals")

    monkeypatch.setattr(api_service.xtrackers_client, "get_product_with_meta", fake)

    with TestClient(api.create_app(), raise_server_exceptions=False) as client:
        response = client.get(f"/xtrackers/{ETF_ISIN}")

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert "super secret" not in response.text


def test_root_and_health_mention_xtrackers(client):
    root = client.get("/").json()
    assert "/xtrackers/{isin}" in root["endpoints"]
    assert "xtrackers" in root["sources"]

    health = client.get("/health").json()
    assert "xtrackers" in health["sources"]
    assert health["xtrackers_timeout"] == xtrackers_client.timeout_seconds()
