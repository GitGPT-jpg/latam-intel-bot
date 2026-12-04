"""Collector tests import config/database stubs, never the real dotenv config."""

import asyncio
import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest


NOW = datetime(2026, 6, 10, 12, tzinfo=timezone.utc)
TOPICS = (
    "china_policy", "us_relations", "chinese_enterprises", "organizations",
    "political_parties", "risk_warning", "latam_general",
)
API_CASES = [
    ("NewsAPICollector", "NewsAPI", "NEWS_API_KEY", "articles", "publishedAt"),
    ("TheNewsAPICollector", "TheNewsAPI", "THE_NEWS_API_KEY", "data", "published_at"),
    ("MediastackCollector", "Mediastack", "MEDIASTACK_API_KEY", "data", "published_at"),
    ("GDELTCollector", "GDELT", None, "articles", "seendate"),
]


@pytest.fixture
def collector(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("Real HTTP is forbidden in unit tests")
    monkeypatch.setattr(aiohttp.ClientSession, "_request", forbidden)
    config_stub = ModuleType("config")
    config_stub.config = SimpleNamespace(
        NEWS_API_KEY="", THE_NEWS_API_KEY="", MEDIASTACK_API_KEY="",
        SEARCH_TOPICS={topic: {"keywords": ["Latin America report"]} for topic in TOPICS},
    )
    database_stub = ModuleType("database")
    database_stub.save_news_items = AsyncMock(return_value=0)
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("collector_under_test", root / "collector.py")
    module = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as imports:
        imports.setitem(sys.modules, "config", config_stub)
        imports.setitem(sys.modules, "database", database_stub)
        spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_utc_now", lambda: NOW)
    return module


class Response:
    def __init__(self, status=200, data=None):
        self.status = status
        self.json = AsyncMock(return_value=data if data is not None else {})
        self.text = AsyncMock(return_value="fake-key private-query body-secret")
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True


class Session:
    def __init__(self, response=None):
        self.get = Mock(return_value=response or Response())

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


def entry(title="Mexico report", **overrides):
    item = {
        "title": title, "summary": "Synthetic report",
        "link": "https://example.com/story", "published": NOW.isoformat(),
    }
    item.update(overrides)
    return item


def feed(entries=None, **metadata):
    return {"entries": [entry()] if entries is None else entries, "feed": metadata}


@pytest.mark.parametrize("published", [
    "2026-06-10T12:00:00Z", "2026-06-10T14:00:00+02:00",
    "2026-06-10T07:00:00-0500", "Wed, 10 Jun 2026 07:00:00 -0500",
    "20260610T120000Z", "2026-06-10T12:00:00", NOW,
    (NOW - timedelta(hours=24)).isoformat(),
])
def test_dates_preserve_offsets_and_utc_boundary(collector, published):
    assert collector._is_within_24h(published, now=NOW)
    assert collector.parse_published_at(published).tzinfo is timezone.utc


@pytest.mark.parametrize("published", [
    "", None, "unknown", "2026-06-10", "2026-06-10T12:00:00Zgarbage",
    "2026-06-10T12:00:01Z", "2026-06-11T12:00:00Z",
    "2026-06-09T11:59:59Z", "2026-06-10T12:00:00+00:99",
    "2026-06-10T12:00:00-05:00", "2026-06-09T12:00:00+05:00",
])
def test_future_unknown_old_and_invalid_dates_are_excluded(collector, published):
    assert not collector._is_within_24h(published, now=NOW)


@pytest.mark.asyncio
@pytest.mark.parametrize(("class_name", "provider", "key_attr", "records", "date_field"), API_CASES[:3])
@pytest.mark.parametrize("key_value", ["", "   ", "\n"])
async def test_empty_keys_skip_without_http(
    collector, class_name, provider, key_attr, records, date_field, key_value,
):
    setattr(collector.config, key_attr, key_value)
    stats = collector._new_status()
    session = Session()
    result = await getattr(collector, class_name)(stats).fetch_topic(session, "latam_general", ["test"])
    assert result == []
    session.get.assert_not_called()
    assert stats["providers"][provider] == {"success": 0, "failed": 0, "skipped": 1, "articles": 0}


@pytest.mark.asyncio
@pytest.mark.parametrize(("class_name", "provider", "key_attr", "records", "date_field"), API_CASES)
async def test_api_https_tls_dates_metadata_and_counts(
    collector, class_name, provider, key_attr, records, date_field,
):
    if key_attr:
        setattr(collector.config, key_attr, "fake-key")
    articles = [
        {"title": "Fresh", date_field: "2026-06-10T07:00:00-0500", "language": "es", "country": "mx"},
        {"title": "Unknown", date_field: "unknown"},
        {"title": "Future", date_field: "2026-06-10T12:00:01Z"},
        {"title": "Old", date_field: "2026-06-08T12:00:00Z"},
        {"title": "", date_field: NOW.isoformat()},
    ]
    response = Response(data={records: articles})
    session = Session(response)
    stats = collector._new_status()
    result = await getattr(collector, class_name)(stats).fetch_topic(session, "latam_general", ["test"])
    assert len(result) == 1
    assert result[0]["language"] == "es"
    assert result[0]["country"] == "mx"
    url = session.get.call_args.args[0]
    kwargs = session.get.call_args.kwargs
    assert url.startswith("https://")
    assert kwargs.get("ssl", True) is True
    assert kwargs["allow_redirects"] is False
    assert kwargs["timeout"].total in (15, 20)
    assert stats["providers"][provider] == {"success": 1, "failed": 0, "skipped": 0, "articles": 1}
    if provider == "NewsAPI":
        assert kwargs["params"]["from"] == "2026-06-09T12:00:00Z"
    if provider == "Mediastack":
        assert kwargs["params"]["date"] == "2026-06-09,2026-06-10"
    assert response.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(("class_name", "provider", "key_attr", "records", "date_field"), API_CASES[:3])
@pytest.mark.parametrize("status", [301, 422, 429, 503])
async def test_paid_api_never_retries_or_logs_response_body(
    collector, caplog, class_name, provider, key_attr, records, date_field, status,
):
    setattr(collector.config, key_attr, "fake-key")
    response = Response(status=status)
    session = Session(response)
    stats = collector._new_status()
    assert await getattr(collector, class_name)(stats).fetch_topic(
        session, "latam_general", ["private-query"],
    ) == []
    assert session.get.call_count == 1
    response.text.assert_not_awaited()
    response.json.assert_not_awaited()
    assert f"provider={provider} topic=latam_general status={status} error=HTTPError" in caplog.text
    assert stats["providers"][provider]["failed"] == 1
    for value in ("fake-key", "private-query", "body-secret", "http://"):
        assert value not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("class_name", "provider", "key_attr", "records", "date_field"), API_CASES)
async def test_exception_logs_only_type_not_secret_url(
    collector, caplog, class_name, provider, key_attr, records, date_field,
):
    if key_attr:
        setattr(collector.config, key_attr, "fake-key")
    session = Session()
    session.get.side_effect = RuntimeError("https://example.com/?key=fake-key&q=private-query")
    assert await getattr(collector, class_name)().fetch_topic(
        session, "latam_general", ["private-query"],
    ) == []
    assert "error=RuntimeError" in caplog.text
    assert "fake-key" not in caplog.text
    assert "private-query" not in caplog.text
    assert "https://" not in caplog.text
    assert session.get.call_count == 1


@pytest.mark.asyncio
async def test_mediastack_refuses_plain_http_even_if_base_url_changed(collector, monkeypatch, caplog):
    collector.config.MEDIASTACK_API_KEY = "fake-key"
    monkeypatch.setattr(collector.MediastackCollector, "BASE_URL", "http://example.com/news")
    session = Session()
    assert await collector.MediastackCollector().fetch_topic(session, "latam_general", ["test"]) == []
    session.get.assert_not_called()
    assert "fake-key" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [
    {"error": {"message": "fake-key private-query"}}, {"status": "error"}, [],
    {"articles": "bad data"},
])
async def test_api_semantic_or_schema_errors_count_as_failure(collector, data, caplog):
    stats = collector._new_status()
    session = Session(Response(data=data))
    assert await collector.GDELTCollector(stats).fetch_topic(session, "latam_general", ["test"]) == []
    assert stats["providers"]["GDELT"]["failed"] == 1
    assert "fake-key" not in caplog.text
    assert "private-query" not in caplog.text


@pytest.mark.asyncio
async def test_google_query_encoding_and_entry_metadata(collector):
    keyword = '华为 México + BYD & China # policy? "deal"'
    entries = [entry(
        link="https://news.google.com/rss/articles/123",
        source={"title": "Example Press", "href": "https://example.com.mx"},
        language="es-MX",
    )]
    fetcher = SimpleNamespace(fetch=AsyncMock(return_value=feed(entries, language="en-US")))
    stats = collector._new_status()
    items = await collector.GoogleNewsRSSCollector(fetcher, stats).fetch_topic("china_policy", [keyword])
    url = fetcher.fetch.call_args.args[0]
    params = parse_qs(urlsplit(url).query)
    assert params == {"q": [keyword], "hl": ["en-US"], "gl": ["US"], "ceid": ["US:en"]}
    assert " " not in url and "华为" not in url and "& China" not in url
    assert urlsplit(url).fragment == ""
    assert items[0]["url"] == "https://news.google.com/articles/123"
    assert items[0]["language"] == "es"
    assert items[0]["country"] == "MX"
    assert items[0]["source"] == "Example Press"
    assert stats["providers"]["GoogleNewsRSS"]["success"] == 1


@pytest.mark.asyncio
async def test_google_failure_isolation_and_freshness(collector, caplog):
    fetcher = SimpleNamespace(fetch=AsyncMock(side_effect=[
        RuntimeError("fake-key private-query"),
        feed([entry(), entry("Unknown", published=""), entry("Future", published="2026-06-10T12:00:01Z")]),
    ]))
    stats = collector._new_status()
    items = await collector.GoogleNewsRSSCollector(fetcher, stats).fetch_topic(
        "latam_general", ["one", "two", "unused"],
    )
    assert len(items) == 1
    assert fetcher.fetch.await_count == 2
    assert stats["providers"]["GoogleNewsRSS"] == {"success": 1, "failed": 1, "skipped": 0, "articles": 1}
    assert "fake-key" not in caplog.text and "private-query" not in caplog.text


@pytest.mark.parametrize(("entry_metadata", "feed_metadata", "expected"), [
    ({}, {}, {"language": "", "country": ""}),
    ({}, {"language": "pt-BR", "link": "https://example.com.br"}, {"language": "pt", "country": "BR"}),
    ({}, {"language": "es", "country": "cl"}, {"language": "es", "country": "CL"}),
    ({"language": "es", "country": "ar"}, {"language": "pt", "country": "BR"}, {"language": "es", "country": "AR"}),
    ({"source": {"language": "es", "country": "pe"}}, {"language": "en"}, {"language": "es", "country": "PE"}),
    ({}, {"language": "en-US", "link": "https://example.com"}, {"language": "en", "country": ""}),
    ({"link": "https://example.com.mx/story"}, {}, {"language": "", "country": ""}),
    ({"source": {"href": "https://example.com.co"}}, {}, {"language": "", "country": "CO"}),
    ({"language": 42, "country": 42}, {}, {"language": "", "country": ""}),
])
def test_rss_country_and_language_are_not_blanket_english(
    collector, entry_metadata, feed_metadata, expected,
):
    assert collector._rss_metadata(entry_metadata, feed_metadata) == expected


@pytest.mark.asyncio
async def test_direct_rss_classification_precedence_and_bbc_geo_filter(collector):
    entries = [
        entry("Chinese Huawei factory in Brazil"),
        entry("Chinese Huawei faces expropriation in Mexico"),
        entry("Chinese CELAC joint statement in Chile"),
        entry("Chinese agreement and partido election in Peru"),
        entry("Chinese relations with United States in Colombia"),
        entry("Beijing China cooperation with Argentina"),
        entry("México tourism report"),
        entry("Chinese companies in Europe"),
        entry("Old Brazil story", published="2026-06-08T12:00:00Z"),
        entry("Unknown Brazil story", published="unknown"),
        entry("Future Brazil story", published="2026-06-10T12:00:01Z"),
        entry("", summary="Brazil summary without a title"),
    ]
    fetcher = SimpleNamespace(fetch=AsyncMock(return_value=feed(entries, language="es")))
    stats = collector._new_status()
    direct = collector.DirectRSSCollector(fetcher, stats)
    bbc = next(value for value in direct.FEEDS if value[1] == "BBC Mundo")
    assert bbc[2] is False
    direct.FEEDS = [bbc]
    items = await direct.fetch_all_topics()
    assert [item["topic"] for item in items] == [
        "chinese_enterprises", "risk_warning", "organizations", "political_parties",
        "us_relations", "china_policy", "latam_general",
    ]
    assert all(item["language"] == "es" for item in items)
    assert stats["providers"]["DirectRSS"] == {"success": 1, "failed": 0, "skipped": 0, "articles": 7}


@pytest.mark.asyncio
async def test_only_region_feeds_skip_geo_filter(collector):
    fetcher = SimpleNamespace(fetch=AsyncMock(return_value=feed([entry("Regional economic report")])))
    direct = collector.DirectRSSCollector(fetcher)
    direct.FEEDS = [
        ("https://example.com/latam", "Regional", True),
        ("https://example.com/world", "World", False),
    ]
    items = await direct.fetch_all_topics()
    assert len(items) == 1
    assert items[0]["source"] == "Regional"
    assert items[0]["topic"] == "latam_general"
    assert items[0]["language"] == ""


@pytest.mark.asyncio
async def test_direct_feeds_run_concurrently_with_error_isolation(collector, caplog):
    calls = 0
    both_started = asyncio.Event()

    async def fetch(url, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            both_started.set()
        await both_started.wait()
        if url.endswith("broken"):
            raise RuntimeError("fake-key private-query")
        return feed(language="es", link="https://example.com.mx")

    stats = collector._new_status()
    direct = collector.DirectRSSCollector(SimpleNamespace(fetch=fetch), stats)
    direct.FEEDS = [
        ("https://example.com/broken", "Broken", True),
        ("https://example.com/healthy", "Healthy", True),
    ]
    items = await asyncio.wait_for(direct.fetch_all_topics(), timeout=1)
    assert len(items) == 1
    assert items[0]["country"] == "MX"
    assert stats["providers"]["DirectRSS"] == {"success": 1, "failed": 1, "skipped": 0, "articles": 1}
    assert "fake-key" not in caplog.text and "private-query" not in caplog.text


@pytest.mark.asyncio
async def test_collect_preserves_seven_topics_int_tls_and_in_memory_stats(collector, monkeypatch):
    session = Session(Response(data={"articles": [
        {"title": "Fresh Brazil story", "seendate": "20260610T110000Z"},
    ]}))
    connectors = []
    original_connector = aiohttp.TCPConnector

    def connector(**kwargs):
        result = original_connector(**kwargs)
        connectors.append(result)
        return result

    fetchers = []

    def fetcher(current_session):
        assert current_session is session
        result = SimpleNamespace(fetch=AsyncMock(return_value=feed(language="pt", link="https://example.com.br")))
        fetchers.append(result)
        return result

    monkeypatch.setattr(collector.aiohttp, "TCPConnector", connector)
    monkeypatch.setattr(collector.aiohttp, "ClientSession", lambda **kwargs: session)
    monkeypatch.setattr(collector, "FeedFetcher", fetcher)
    monkeypatch.setattr(collector.DirectRSSCollector, "FEEDS", [("https://example.com/rss", "Test", True)])
    collector.save_news_items.return_value = 3
    status_reference = collector.last_collection_status
    try:
        assert await collector.collect_all_topics() == 3
        assert connectors[0]._ssl is True
        assert len(fetchers) == 1  # one six-slot fetcher for both RSS providers
        assert session.get.call_count == 7  # only GDELT; keyed APIs were skipped
        items = collector.save_news_items.call_args.args[0]
        assert {item["topic"] for item in items} == set(TOPICS)
        assert len(items) == 15  # 7 GDELT + 7 Google + 1 direct
        assert collector.last_collection_status is status_reference
        status = collector.last_collection_status
        assert status["articles"] == 15
        assert status["saved"] == 3
        assert status["started_at"] == NOW.isoformat()
        assert status["finished_at"] == NOW.isoformat()
        assert status["providers"]["NewsAPI"]["skipped"] == 7
        assert status["providers"]["GDELT"]["success"] == 7
        assert status["providers"]["DirectRSS"]["articles"] == 1
        assert status["providers"]["GoogleNewsRSS"]["articles"] == 7
        collector.save_news_items.return_value = 0
        assert await collector.collect_all_topics() == 0
        assert status["providers"]["GDELT"]["success"] == 7  # reset, not accumulation
    finally:
        for result in connectors:
            await result.close()


@pytest.mark.asyncio
async def test_unexpected_task_failure_does_not_cancel_other_topics(collector, monkeypatch, caplog):
    async def fail(self, session, topic, keywords):
        raise RuntimeError("fake-key private-query")

    monkeypatch.setattr(collector.GDELTCollector, "fetch_topic", fail)
    monkeypatch.setattr(collector.aiohttp, "TCPConnector", lambda **kwargs: Mock())
    monkeypatch.setattr(collector.aiohttp, "ClientSession", lambda **kwargs: Session())
    monkeypatch.setattr(collector, "FeedFetcher", lambda session: SimpleNamespace(fetch=AsyncMock(return_value=feed())))
    monkeypatch.setattr(collector.DirectRSSCollector, "FEEDS", [])
    assert await collector.collect_all_topics() == 0
    assert len(collector.save_news_items.call_args.args[0]) == 7
    assert collector.last_collection_status["providers"]["GDELT"]["failed"] == 7
    assert "fake-key" not in caplog.text and "private-query" not in caplog.text


@pytest.mark.asyncio
async def test_legacy_rss_call_signatures_create_managed_sessions(collector, monkeypatch):
    sessions = []

    def session(**kwargs):
        result = Session()
        sessions.append(result)
        return result

    monkeypatch.setattr(collector.aiohttp, "ClientSession", session)
    fetchers = []

    def fetcher(current_session):
        result = SimpleNamespace(fetch=AsyncMock(return_value=feed()))
        fetchers.append(result)
        return result

    monkeypatch.setattr(collector, "FeedFetcher", fetcher)
    google = await collector.GoogleNewsRSSCollector().fetch_topic("latam_general", ["test"])
    direct = collector.DirectRSSCollector()
    direct.FEEDS = [("https://example.com/rss", "Test", True)]
    direct_items = await direct.fetch_all_topics()
    assert len(google) == len(direct_items) == 1
    assert len(sessions) == len(fetchers) == 2
    assert fetchers[1].fetch.await_count == 1  # preserve an instance's custom feed list


@pytest.mark.asyncio
async def test_none_rss_results_are_failures_not_empty_success(collector):
    stats = collector._new_status()
    fetcher = SimpleNamespace(fetch=AsyncMock(return_value=None))
    google = collector.GoogleNewsRSSCollector(fetcher, stats)
    assert await google.fetch_topic("latam_general", ["one", "two"]) == []
    direct = collector.DirectRSSCollector(fetcher, stats)
    direct.FEEDS = [("https://example.com/rss", "Test", True)]
    assert await direct.fetch_all_topics() == []
    assert stats["providers"]["GoogleNewsRSS"]["failed"] == 2
    assert stats["providers"]["DirectRSS"]["failed"] == 1
    assert stats["providers"]["DirectRSS"]["success"] == 0


@pytest.mark.asyncio
async def test_json_exception_is_logged_safely_and_not_retried(collector, caplog):
    response = Response()
    response.json.side_effect = ValueError("https://example.com/?key=fake-key&q=private-query")
    session = Session(response)
    stats = collector._new_status()
    assert await collector.GDELTCollector(stats).fetch_topic(session, "latam_general", ["test"]) == []
    assert stats["providers"]["GDELT"]["failed"] == 1
    assert session.get.call_count == 1
    assert "error=ValueError" in caplog.text
    assert "fake-key" not in caplog.text and "private-query" not in caplog.text


@pytest.mark.asyncio
async def test_save_failure_still_marks_run_finished(collector, monkeypatch):
    monkeypatch.setattr(collector.aiohttp, "TCPConnector", lambda **kwargs: Mock())
    monkeypatch.setattr(collector.aiohttp, "ClientSession", lambda **kwargs: Session())
    monkeypatch.setattr(collector, "FeedFetcher", lambda session: SimpleNamespace(fetch=AsyncMock(return_value=feed())))
    monkeypatch.setattr(collector.DirectRSSCollector, "FEEDS", [])
    collector.save_news_items.side_effect = RuntimeError("synthetic database failure")
    with pytest.raises(RuntimeError, match="synthetic database failure"):
        await collector.collect_all_topics()
    assert collector.last_collection_status["finished_at"] == NOW.isoformat()
    assert collector.last_collection_status["articles"] == 7
    assert collector.last_collection_status["saved"] == 0
