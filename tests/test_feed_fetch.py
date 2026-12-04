"""Synthetic RSS fixtures and mocked HTTP only; never contact a provider."""

import asyncio
import threading
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest

import feed_fetch


RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Example Press</title>
<link>https://example.com.br/</link><description>Test</description>
<language>pt-BR</language><item><title>Brazil report</title>
<link>https://example.com/story</link>
<pubDate>Wed, 10 Jun 2026 11:00:00 GMT</pubDate>
</item></channel></rss>"""


@pytest.fixture(autouse=True)
def forbid_real_http(monkeypatch):
    async def forbidden(*args, **kwargs):
        raise AssertionError("Real HTTP is forbidden in unit tests")
    monkeypatch.setattr(aiohttp.ClientSession, "_request", forbidden)


class Stream:
    def __init__(self, chunks, error=None):
        self.chunks = chunks
        self.error = error
        self.started = False

    async def iter_chunked(self, size):
        self.started = True
        if self.error:
            raise self.error
        for chunk in self.chunks:
            await asyncio.sleep(0)
            yield chunk


class Response:
    def __init__(self, status=200, *, chunks=None, length=None, headers=None, error=None):
        self.status = status
        self.content_length = length
        self.headers = headers or {}
        self.content = Stream([RSS] if chunks is None else chunks, error=error)
        self.text = AsyncMock(return_value="fake-key and private query URL")
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True


def session_with(*responses):
    return SimpleNamespace(get=Mock(side_effect=responses))


async def fetch(fetcher, url="https://example.com/rss"):
    return await fetcher.fetch(url, provider="DirectRSS", topic="latam_general")


@pytest.mark.asyncio
async def test_tls_total_timeout_bytes_and_worker_parser(monkeypatch):
    response = Response()
    session = session_with(response)
    original_parse = feed_fetch.feedparser.parse
    calls = []
    main_thread = threading.get_ident()

    def parse(body):
        calls.append((body, threading.get_ident()))
        return original_parse(body)

    monkeypatch.setattr(feed_fetch.feedparser, "parse", parse)
    result = await fetch(feed_fetch.FeedFetcher(session))
    assert result.entries[0].title == "Brazil report"
    assert result.feed.language == "pt-BR"
    assert calls == [(RSS, calls[0][1])]
    assert calls[0][1] != main_thread
    kwargs = session.get.call_args.kwargs
    assert kwargs["timeout"].total == 15
    assert kwargs["allow_redirects"] is False
    assert kwargs.get("ssl", True) is True
    assert response.closed


@pytest.mark.asyncio
async def test_declared_body_limit_rejects_before_reading(monkeypatch, caplog):
    response = Response(length=feed_fetch.MAX_FEED_BYTES + 1)
    session = session_with(response)
    parser = Mock()
    monkeypatch.setattr(feed_fetch.feedparser, "parse", parser)
    assert await fetch(feed_fetch.FeedFetcher(session)) is None
    assert not response.content.started
    parser.assert_not_called()
    assert response.closed
    assert "error=FeedTooLarge" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [None, 1])
async def test_streamed_body_limit_even_with_missing_or_false_length(length, monkeypatch):
    chunks = [b"x" * 65536] * 32 + [b"x"]
    session = session_with(Response(chunks=chunks, length=length))
    parser = Mock()
    monkeypatch.setattr(feed_fetch.feedparser, "parse", parser)
    assert await fetch(feed_fetch.FeedFetcher(session)) is None
    parser.assert_not_called()
    assert session.get.call_count == 1


@pytest.mark.asyncio
async def test_exact_two_mib_is_allowed(monkeypatch):
    body = b"x" * feed_fetch.MAX_FEED_BYTES
    session = session_with(Response(chunks=[body], length=len(body)))
    parser = Mock(return_value={"version": "rss20", "entries": []})
    monkeypatch.setattr(feed_fetch.feedparser, "parse", parser)
    assert await fetch(feed_fetch.FeedFetcher(session)) is not None
    parser.assert_called_once_with(body)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 500, 502, 503, 599])
async def test_only_retryable_rss_statuses_retry_with_short_wait(status, monkeypatch):
    first = Response(status, headers={"Retry-After": "3600"})
    session = session_with(first, Response())
    sleep = AsyncMock()
    monkeypatch.setattr(feed_fetch.asyncio, "sleep", sleep)
    assert await fetch(feed_fetch.FeedFetcher(session)) is not None
    assert session.get.call_count == 2
    sleep.assert_any_await(2.0)
    assert first.closed
    first.text.assert_not_awaited()


@pytest.mark.asyncio
async def test_retry_exhaustion_is_bounded(monkeypatch):
    session = session_with(*(Response(503, headers={"Retry-After": "999"}) for _ in range(3)))
    sleep = AsyncMock()
    monkeypatch.setattr(feed_fetch.asyncio, "sleep", sleep)
    assert await fetch(feed_fetch.FeedFetcher(session)) is None
    assert session.get.call_count == 3
    assert sleep.await_count == 2
    assert all(call.args == (2.0,) for call in sleep.await_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [301, 302, 400, 401, 403, 404])
async def test_other_statuses_and_redirects_never_retry_or_read_body(status):
    response = Response(status, headers={"Location": "http://example.com/?access_key=fake-key"})
    session = session_with(response)
    assert await fetch(feed_fetch.FeedFetcher(session)) is None
    assert session.get.call_count == 1
    assert session.get.call_args.kwargs["allow_redirects"] is False
    response.text.assert_not_awaited()
    assert not response.content.started


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["http://example.com/rss", "file:///rss", "https://[bad"])
async def test_reject_insecure_or_invalid_urls_without_http(url):
    session = session_with()
    assert await fetch(feed_fetch.FeedFetcher(session), url) is None
    session.get.assert_not_called()


@pytest.mark.asyncio
async def test_timeout_isolated_from_healthy_feed(caplog):
    session = session_with(Response(error=asyncio.TimeoutError("fake-key secret query")), Response())
    fetcher = feed_fetch.FeedFetcher(session)
    failed, healthy = await asyncio.gather(fetch(fetcher), fetch(fetcher))
    assert failed is None
    assert healthy.entries
    assert session.get.call_count == 2  # no blind timeout retries
    assert "error=TimeoutError" in caplog.text
    assert "fake-key" not in caplog.text
    assert "secret query" not in caplog.text


@pytest.mark.asyncio
async def test_exception_and_parse_errors_do_not_log_urls_secrets_or_bodies(monkeypatch, caplog):
    url = "https://example.com/rss?q=private-query&access_key=fake-key"
    session = session_with(RuntimeError(url + " body-secret"))
    assert await fetch(feed_fetch.FeedFetcher(session), url) is None
    parser = Mock(side_effect=ValueError(url + " parser-secret"))
    monkeypatch.setattr(feed_fetch.feedparser, "parse", parser)
    assert await fetch(feed_fetch.FeedFetcher(session_with(Response())), url) is None
    assert "provider=DirectRSS topic=latam_general" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "ValueError" in caplog.text
    for secret in ("fake-key", "private-query", "body-secret", "parser-secret", url):
        assert secret not in caplog.text


@pytest.mark.asyncio
async def test_html_is_failure_but_empty_valid_rss_is_success():
    html = session_with(Response(chunks=[b"<html>not a feed</html>"]))
    assert await fetch(feed_fetch.FeedFetcher(html)) is None
    empty_rss = RSS.replace(
        b"<item><title>Brazil report</title>\n<link>https://example.com/story</link>\n"
        b"<pubDate>Wed, 10 Jun 2026 11:00:00 GMT</pubDate>\n</item>", b""
    )
    result = await fetch(feed_fetch.FeedFetcher(session_with(Response(chunks=[empty_rss]))))
    assert result is not None
    assert result.entries == []


@pytest.mark.asyncio
async def test_concurrency_is_six_across_shared_fetcher():
    active = 0
    peak = 0
    all_six = asyncio.Event()

    class TrackingResponse(Response):
        async def __aenter__(self):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if active == 6:
                all_six.set()
            await all_six.wait()
            return self

        async def __aexit__(self, *args):
            nonlocal active
            active -= 1
            await super().__aexit__(*args)

    session = SimpleNamespace(get=Mock(side_effect=lambda *args, **kwargs: TrackingResponse()))
    fetcher = feed_fetch.FeedFetcher(session)
    results = await asyncio.wait_for(
        asyncio.gather(*(
            fetcher.fetch("https://example.com/rss", provider=provider)
            for provider in ["GoogleNewsRSS", "DirectRSS"] * 8
        )),
        timeout=3,
    )
    assert all(result is not None for result in results)
    assert peak == 6
    assert active == 0


@pytest.mark.parametrize(("value", "expected"), [
    ("1", 1.0), ("3600", 2.0), ("-10", 0.0), ("nonsense", 0.25), (None, 0.25),
    ("Wed, 10 Jun 2026 12:00:01 GMT", 1.0),
    ("Wed, 10 Jun 2026 13:00:00 GMT", 2.0),
    ("Wed, 10 Jun 2026 11:00:00 GMT", 0.0),
])
def test_retry_after_seconds_http_dates_and_cap(value, expected):
    now = datetime(2026, 6, 10, 12, tzinfo=timezone.utc)
    assert feed_fetch.retry_delay(value, 0, now=now) == expected


def test_logs_allow_only_known_provider_and_topic_labels(caplog):
    feed_fetch.log_failure("https://secret.example.com", "private query", 403, "HTTPError")
    assert "provider=unknown topic=unknown status=403 error=HTTPError" in caplog.text
    assert "secret.example.com" not in caplog.text
    assert "private query" not in caplog.text
