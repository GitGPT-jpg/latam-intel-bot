"""Offline unit tests; all fixtures are synthetic and portable."""

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location(
    "news_utils_under_test", Path(__file__).resolve().parents[1] / "news_utils.py"
)
news_utils = importlib.util.module_from_spec(spec)
spec.loader.exec_module(news_utils)
normalize_news_url = news_utils.normalize_news_url
parse_published_at = news_utils.parse_published_at
published_within = news_utils.published_within
NOW = datetime(2026, 6, 10, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize("value", [
    None, "", "   ", 123, [], "not a URL", "//example.com/story",
    "ftp://example.com/story", "javascript:alert(1)", "file:///tmp/story",
    "https:///story", "https://user:pass@example.com/story",
    "https://example.com:invalid/story", "https://example.com:65536/story",
    "https://example.com:0/story", "https://example.com:/story",
    "https://example.com/a b", "https://example.com/a\nb",
    "https://example.com\\@localhost/story", "https://example.com/%zz",
    "http://localhost/story", "https://localhost./story",
    "http://printer/story", "http://service.local/story",
    "https://service.internal/story", "https://service.test/story",
    "http://127.0.0.1/story", "http://10.0.0.1/story",
    "http://172.16.0.1/story", "http://192.168.1.1/story",
    "http://169.254.169.254/story", "http://100.64.0.1/story",
    "http://0.0.0.0/story", "http://224.0.0.1/story",
    "http://[::1]/story", "http://[fc00::1]/story",
    "http://[::ffff:127.0.0.1]/story", "http://[fe80::1%25eth0]/story",
    "http://127.1/story", "http://2130706433/story",
    "http://0x7f000001/story", "https://-bad.example.com/story",
    "https://bad..example.com/story", "https://bad_host.example.com/story",
    "https://example.com../story", "http://127.0.0.0x1/story",
    "https://[2606:4700:4700::1111]junk/story",
])
def test_invalid_or_non_public_urls(value):
    assert normalize_news_url(value) is None


@pytest.mark.parametrize(("value", "expected"), [
    (" HTTPS://Example.COM:443/story?utm_source=rss&id=42#section ",
     "https://example.com/story?id=42"),
    ("http://Example.COM.:80", "http://example.com/"),
    ("https://example.com:8443/story", "https://example.com:8443/story"),
    ("https://example.com/story?UTM_MEDIUM=rss&%75tm_campaign=a&fbclid=x",
     "https://example.com/story"),
    ("https://example.com/story?id=42&id=43&ref=rss&source=press&lang=es",
     "https://example.com/story?id=42&id=43&ref=rss&source=press&lang=es"),
    ("https://example.com/story?token=a%2Fb+z&flag&empty=&utm_term=x&x=%20",
     "https://example.com/story?token=a%2Fb+z&flag&empty=&x=%20"),
    ("https://example.com/story?utm_custom=semantic&campaign_id=4",
     "https://example.com/story?utm_custom=semantic&campaign_id=4"),
    ("https://bücher.de/story", "https://xn--bcher-kva.de/story"),
    ("https://8.8.8.8/story", "https://8.8.8.8/story"),
    ("https://[2606:4700:4700::1111]:443/story",
     "https://[2606:4700:4700::1111]/story"),
])
def test_url_normalization(value, expected):
    assert normalize_news_url(value) == expected
    assert normalize_news_url(expected) == expected


def test_semantic_queries_remain_distinct():
    first = normalize_news_url("https://example.com/story?id=1&utm_source=rss")
    second = normalize_news_url("https://example.com/story?id=2&utm_source=rss")
    assert first != second


@pytest.mark.parametrize("value", [
    "2026-06-10T12:00:00Z", "2026-06-10T14:00:00+02:00",
    "2026-06-10T07:00:00-0500", "2026-06-10T12:00:00",
    "20260610T120000Z", "Wed, 10 Jun 2026 07:00:00 -0500",
    "Wed, 10 Jun 2026 12:00:00 GMT",
    datetime(2026, 6, 10, 12), NOW,
])
def test_publication_formats_are_utc(value):
    parsed = parse_published_at(value)
    assert parsed == NOW
    assert parsed.tzinfo is timezone.utc


def test_fractional_seconds_preserved():
    assert parse_published_at("2026-06-10T14:00:00.123456+02:00") == (
        NOW + timedelta(microseconds=123456)
    )


@pytest.mark.parametrize("value", [
    None, "", "  ", "unknown", "2026-06-10", "2026-02-30T12:00:00Z",
    "20261310T120000Z", "20260610T120000Zgarbage",
    "2026-06-10T12:00:00Zgarbage", "Wed, 99 Jun 2026 12:00:00 GMT",
    "2026-06-10T12:00:00+00:99", "2026-06-10T12:00:00+24:00",
    123, {}, [],
])
def test_unknown_publication_times_are_not_fresh(value):
    assert parse_published_at(value) is None
    assert not published_within(value, NOW - timedelta(hours=24), now=NOW)


@pytest.mark.parametrize(("seconds", "expected"), [
    (-86401, False), (-86400, True), (-1, True), (0, True),
    (299, True), (300, True), (301, False),
])
def test_freshness_boundaries(seconds, expected):
    value = (NOW + timedelta(seconds=seconds)).isoformat()
    assert published_within(
        value, (NOW - timedelta(hours=24)).replace(tzinfo=None), now=NOW
    ) is expected
