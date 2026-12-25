"""Tests for the justETF screener ETF count feature (no network)."""
import time

import pytest

import api_service
import JustETFScraper_modern as scraper
from data_models import normalise_etf_count


SCREENER_URL_EN = (
    "https://www.justetf.com/en/search.html?ls=any&search=ETFS&spc=all")
SCREENER_URL_IT = (
    "https://www.justetf.com/it/search.html?ls=any&search=ETFS&spc=all")


# =============================================================================
# Fixtures sanity / canonical fetch / parser (task 1.1)
# =============================================================================

@pytest.mark.parametrize("fixture_name,expected", [
    ("etf_count_html_en", "4338"),
    ("etf_count_html_it", "3342"),
])
def test_count_fixture_shape(request, fixture_name, expected):
    html = request.getfixturevalue(fixture_name)
    assert f'data-testid="{scraper.ETF_COUNT_TESTID}">{expected}<' in html
    # Other numbers in the document act as decoys.
    assert "5133" in html


@pytest.mark.parametrize("language,expected_url", [
    ("en", SCREENER_URL_EN),
    ("it", SCREENER_URL_IT),
])
def test_fetch_screener_uses_canonical_url(monkeypatch, language, expected_url):
    seen = []
    monkeypatch.setattr(scraper, "_fetch_url",
                        lambda url: seen.append(url) or "<html></html>")

    scraper._fetch_screener(language)

    assert seen == [expected_url]
    assert "_wicket=1" not in seen[0]


def test_parser_extracts_only_published_count(etf_count_html_en, etf_count_html_it):
    assert scraper._parse_etf_count_html(etf_count_html_en) == "4338"
    assert scraper._parse_etf_count_html(etf_count_html_it) == "3342"


def test_parser_handles_nested_text_and_ignores_other_testids():
    html = (
        '<html><body><span data-testid="comp_legacy-search_active-filters_count">'
        ' <span>4,338</span> </span>'
        '<p>5133</p></body></html>'
    )
    assert scraper._parse_etf_count_html(html) == "4,338"


def test_parser_returns_none_without_count_element():
    assert scraper._parse_etf_count_html(
        "<html><body><p>No filtered results</p></body></html>") is None


# =============================================================================
# Normalisation (task 1.2)
# =============================================================================

@pytest.mark.parametrize("raw,language", [
    ("4338", "en"),
    ("4,338", "en"),
    ("4.338", "it"),
])
def test_normalise_etf_count_separators(raw, language):
    data = normalise_etf_count(raw, language=language,
                               scraped_at="2026-12-26T10:00:00Z")

    assert data == {
        "language": language,
        "source_url": SCREENER_URL_EN if language == "en" else SCREENER_URL_IT,
        "scraped_at": "2026-12-26T10:00:00Z",
        "count": 4338,
    }
    assert isinstance(data["count"], int)


def test_normalise_etf_count_source_url_per_language():
    en = normalise_etf_count("4338", language="en")
    it = normalise_etf_count("3342", language="it")
    assert en["source_url"] == SCREENER_URL_EN
    assert it["source_url"] == SCREENER_URL_IT
    assert en["scraped_at"].endswith("Z")
    assert it["scraped_at"].endswith("Z")


# =============================================================================
# Typed / legacy scraper access, cache and error handling (task 1.3)
# =============================================================================

def test_get_etf_count_data_with_meta_success(monkeypatch, etf_count_html_en):
    seen = []
    monkeypatch.setattr(scraper, "_fetch_url",
                        lambda url: seen.append(url) or etf_count_html_en)

    data, timestamp, from_cache = scraper.get_etf_count_data_with_meta("en")

    assert seen == [SCREENER_URL_EN]
    assert from_cache is False
    assert timestamp > 0
    assert data == {
        "language": "en",
        "source_url": SCREENER_URL_EN,
        "scraped_at": scraper._epoch_to_iso(timestamp),
        "count": 4338,
    }
    assert scraper._parsed_cache[scraper._etf_count_cache_key("en")][1] == "4338"


def test_get_etf_count_data_rejects_unsupported_language(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for an unsupported language")

    monkeypatch.setattr(scraper, "_fetch_url", boom)

    with pytest.raises(scraper.UnsupportedLanguageError):
        scraper.get_etf_count_data("es")
    with pytest.raises(scraper.UnsupportedLanguageError):
        scraper.get_etf_count_data_with_meta("es")
    assert scraper.getETFCount("es") == -1


@pytest.mark.parametrize("count_html", [
    "<html><body>no count element</body></html>",
    '<html><body><span data-testid="comp_legacy-search_active-filters_count">N/A</span></body></html>',
    '<html><body><span data-testid="comp_legacy-search_active-filters_count"></span></body></html>',
])
def test_get_etf_count_data_missing_or_non_numeric_raises_upstream(
        monkeypatch, count_html):
    monkeypatch.setattr(scraper, "_fetch_url", lambda url: count_html)

    with pytest.raises(scraper.UpstreamError):
        scraper.get_etf_count_data("en")
    assert scraper.getETFCount("en") == -1
    assert scraper._etf_count_cache_key("en") not in scraper._parsed_cache


def test_get_etf_count_data_accepts_published_zero(monkeypatch):
    html = ('<html><body><span data-testid="'
            'comp_legacy-search_active-filters_count">0</span></body></html>')
    monkeypatch.setattr(scraper, "_fetch_url", lambda url: html)

    data = scraper.get_etf_count_data("en")

    assert data["count"] == 0
    assert isinstance(data["count"], int)


def test_get_etf_count_cache_ttl_and_max_age_zero(
        monkeypatch, etf_count_html_en, etf_count_html_it):
    calls = []
    monkeypatch.setattr(scraper, "CACHE_TTL_SECONDS", 300)

    def fake_fetch(url):
        calls.append(url)
        return etf_count_html_en if "/en/" in url else etf_count_html_it

    monkeypatch.setattr(scraper, "_fetch_url", fake_fetch)

    en_first, ts1, from_cache1 = scraper.get_etf_count_data_with_meta("en")
    en_second, ts2, from_cache2 = scraper.get_etf_count_data_with_meta("en")
    assert from_cache1 is False and from_cache2 is True
    assert ts1 == ts2 and en_first["count"] == en_second["count"] == 4338
    assert len(calls) == 1

    # Italian edition has its own cache entry / published total.
    it_data, _, it_from_cache = scraper.get_etf_count_data_with_meta("it")
    assert it_from_cache is False
    assert it_data["count"] == 3342
    assert it_data["source_url"] == SCREENER_URL_IT
    assert len(calls) == 2

    en_forced, ts3, from_cache3 = scraper.get_etf_count_data_with_meta(
        "en", max_age=0)
    assert from_cache3 is False
    assert en_forced["count"] == 4338
    assert ts3 >= ts1
    assert len(calls) == 3


def test_get_etf_count_legacy_success(monkeypatch, etf_count_html_it):
    monkeypatch.setattr(scraper, "_fetch_url", lambda url: etf_count_html_it)

    data = scraper.getETFCount("it")

    assert isinstance(data, dict)
    assert data["count"] == 3342


# =============================================================================
# Service layer (task 2.1)
# =============================================================================

def _fake_count_scraper(monkeypatch, calls, from_cache=False):
    payload = {
        "language": "en",
        "source_url": SCREENER_URL_EN,
        "scraped_at": "2026-12-26T10:00:00Z",
        "count": 4338,
    }

    def fake(language, max_age=None):
        calls.update(language=language, max_age=max_age)
        return payload, time.time(), from_cache

    monkeypatch.setattr(api_service.scraper, "get_etf_count_data_with_meta", fake)


def test_service_propagates_max_age_and_fresh(monkeypatch):
    calls = {}
    _fake_count_scraper(monkeypatch, calls)

    api_service.get_etf_count("en", max_age=60)
    assert calls["max_age"] == 60

    api_service.get_etf_count("en", fresh=True)
    assert calls["max_age"] == 0

    api_service.get_etf_count("en")
    assert calls["max_age"] == api_service.CACHE_TTL_SECONDS


def test_service_reports_scrape_and_cache_source(monkeypatch):
    calls = {}
    _fake_count_scraper(monkeypatch, calls, from_cache=False)
    scraped = api_service.get_etf_count("en")
    assert scraped["source"] == "scrape"
    assert scraped["remaining_ttl"] == api_service.CACHE_TTL_SECONDS
    assert scraped["data"]["count"] == 4338

    calls.clear()
    _fake_count_scraper(monkeypatch, calls, from_cache=True)
    cached = api_service.get_etf_count("en")
    assert cached["source"] == "cache"
    assert cached["cached_at"]
    assert 0 <= cached["remaining_ttl"] <= api_service.CACHE_TTL_SECONDS


def test_service_server_busy_maps_to_error(monkeypatch):
    class BusySemaphore:
        def acquire(self, timeout=None):
            return False

        def release(self):
            pass

    monkeypatch.setattr(api_service, "_scrape_semaphore", BusySemaphore())

    with pytest.raises(api_service.ServerBusyError):
        api_service.get_etf_count("en")


def test_service_unsupported_language_does_not_scrape(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not scrape for an unsupported language")

    monkeypatch.setattr(api_service.scraper, "get_etf_count_data_with_meta", boom)

    with pytest.raises(scraper.UnsupportedLanguageError):
        api_service.get_etf_count("es")


def test_service_en_and_it_cache_entries_are_independent(
        monkeypatch, etf_count_html_en, etf_count_html_it):
    calls = []
    monkeypatch.setattr(scraper, "CACHE_TTL_SECONDS", 300)

    def fake_fetch(url):
        calls.append(url)
        return etf_count_html_en if "/en/" in url else etf_count_html_it

    monkeypatch.setattr(scraper, "_fetch_url", fake_fetch)

    en = api_service.get_etf_count("en")
    it = api_service.get_etf_count("it")
    en_again = api_service.get_etf_count("en")
    it_again = api_service.get_etf_count("it")

    assert en["source"] == it["source"] == "scrape"
    assert en_again["source"] == it_again["source"] == "cache"
    assert en["data"]["count"] == en_again["data"]["count"] == 4338
    assert it["data"]["count"] == it_again["data"]["count"] == 3342
    assert en["data"]["source_url"] == SCREENER_URL_EN
    assert it["data"]["source_url"] == SCREENER_URL_IT
    assert calls == [SCREENER_URL_EN, SCREENER_URL_IT]


# =============================================================================
# HTTP endpoint (task 2.2)
# =============================================================================

def test_count_endpoint_shape_and_headers_on_scrape(
        client, monkeypatch, etf_count_html_en):
    monkeypatch.setattr(scraper, "_fetch_url",
                        lambda url: etf_count_html_en)

    response = client.get("/etfs/count?language=en")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"language", "source_url", "scraped_at", "count"}
    assert body["language"] == "en"
    assert body["source_url"] == SCREENER_URL_EN
    assert body["scraped_at"].endswith("Z")
    assert body["count"] == 4338
    assert isinstance(body["count"], int)
    assert response.headers["x-data-source"] == "scrape"
    assert "x-cached-at" not in response.headers
    assert response.headers["cache-control"] == (
        f"public, max-age={api_service.CACHE_TTL_SECONDS}")
    assert response.headers["access-control-expose-headers"] == (
        "X-Data-Source, X-Cached-At")


def test_count_endpoint_second_request_uses_cache(
        client, monkeypatch, etf_count_html_en):
    calls = []
    monkeypatch.setattr(scraper, "_fetch_url",
                        lambda url: calls.append(url) or etf_count_html_en)

    first = client.get("/etfs/count?language=en")
    second = client.get("/etfs/count?language=en")

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.headers["x-data-source"] == "scrape"
    assert second.headers["x-data-source"] == "cache"
    assert second.headers["x-cached-at"]
    assert 0 <= int(second.headers["cache-control"].split("=")[1]) <= (
        api_service.CACHE_TTL_SECONDS)
    assert calls == [SCREENER_URL_EN]


def test_count_endpoint_italian_and_per_edition_totals(
        client, monkeypatch, etf_count_html_en, etf_count_html_it):
    monkeypatch.setattr(scraper, "_fetch_url",
                        lambda url: etf_count_html_en if "/en/" in url
                        else etf_count_html_it)

    en = client.get("/etfs/count?language=en")
    it = client.get("/etfs/count?language=it")

    assert en.status_code == it.status_code == 200
    assert en.json()["language"] == "en"
    assert en.json()["source_url"] == SCREENER_URL_EN
    assert en.json()["count"] == 4338
    assert it.json()["language"] == "it"
    assert it.json()["source_url"] == SCREENER_URL_IT
    assert it.json()["count"] == 3342


def test_count_endpoint_accept_language_fallback(client, monkeypatch, etf_count_html_it):
    seen = []
    monkeypatch.setattr(scraper, "_fetch_url",
                        lambda url: seen.append(url) or etf_count_html_it)

    response = client.get(
        "/etfs/count",
        headers={"Accept-Language": "de-DE,de;q=0.9,it;q=0.8,en;q=0.7"})

    assert response.status_code == 200
    assert response.json()["language"] == "it"
    assert seen == [SCREENER_URL_IT]


def test_count_endpoint_unsupported_language_no_fetch(client, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("must not fetch for an unsupported language")

    monkeypatch.setattr(scraper, "_fetch_url", boom)

    response = client.get("/etfs/count?language=es")

    assert response.status_code == 400
    assert "detail" in response.json()


@pytest.mark.parametrize("error,status", [
    (scraper.UpstreamTimeoutError("timeout"), 504),
    (scraper.UpstreamError("upstream"), 502),
])
def test_count_endpoint_error_mapping(client, monkeypatch, error, status):
    def fake(*args, **kwargs):
        raise error

    monkeypatch.setattr(scraper, "_fetch_url", fake)

    response = client.get("/etfs/count?language=en")

    assert response.status_code == status
    assert "detail" in response.json()


def test_count_endpoint_missing_count_element_is_502(client, monkeypatch):
    monkeypatch.setattr(scraper, "_fetch_url",
                        lambda url: "<html><body>no count</body></html>")

    response = client.get("/etfs/count?language=en")

    assert response.status_code == 502
    assert "detail" in response.json()


def test_count_endpoint_fresh_bypasses_cache(
        client, monkeypatch, etf_count_html_en):
    calls = []
    monkeypatch.setattr(scraper, "_fetch_url",
                        lambda url: calls.append(url) or etf_count_html_en)

    client.get("/etfs/count?language=en")
    response = client.get("/etfs/count?language=en&fresh=true")

    assert response.status_code == 200
    assert response.headers["x-data-source"] == "scrape"
    assert "x-cached-at" not in response.headers
    assert response.headers["cache-control"] == "public, max-age=0"
    assert calls == [SCREENER_URL_EN, SCREENER_URL_EN]


def test_root_lists_count_endpoint(client):
    response = client.get("/")

    assert response.status_code == 200
    assert "/etfs/count" in response.json()["endpoints"]
