"""Real temporary SQLite tests, with no application config or network access."""

import asyncio
import importlib.util
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace

import aiosqlite
import pytest
import pytest_asyncio


NOW = datetime(2026, 6, 10, 12, tzinfo=timezone.utc)


@pytest_asyncio.fixture
async def database(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root))
    config_stub = ModuleType("config")
    config_stub.config = SimpleNamespace(DATABASE_PATH=str(tmp_path / "news.sqlite"))
    spec = importlib.util.spec_from_file_location(
        "database_under_test", root / "database.py"
    )
    module = importlib.util.module_from_spec(spec)
    # Do not import config.py: its dotenv loader must never run in these tests.
    with monkeypatch.context() as imports:
        imports.setitem(sys.modules, "config", config_stub)
        spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_utc_now", lambda: NOW)
    await module.init_db()
    return module


def news(index=1, **overrides):
    item = {
        "topic": "general", "title": f"Story {index}",
        "description": "Synthetic test article",
        "url": f"https://example.com/story/{index}",
        "source": "Example Press", "published_at": NOW.isoformat(),
        "country": "AR", "language": "es",
    }
    item.update(overrides)
    return item


async def rows(database, table):
    async with aiosqlite.connect(database.DB_PATH) as connection:
        connection.row_factory = aiosqlite.Row
        async with connection.execute(f"SELECT * FROM {table}") as cursor:
            return [dict(row) for row in await cursor.fetchall()]


async def insert_legacy(database, items):
    """Bypass save normalization to exercise existing mixed-format databases."""
    async with aiosqlite.connect(database.DB_PATH) as connection:
        await connection.executemany(
            """INSERT INTO news_items
               (topic, title, url, published_at, collected_at)
               VALUES (?, ?, ?, ?, ?)""",
            [
                (
                    item["topic"], item["title"], item["url"],
                    item["published_at"],
                    item.get("collected_at", NOW.isoformat()),
                )
                for item in items
            ],
        )
        await connection.commit()


@pytest.mark.asyncio
async def test_duplicate_url_counts_actual_inserts(database):
    item = news()
    assert await database.save_news_items([item, item, news(2)]) == 2
    assert await database.save_news_items([item, news(2)]) == 0
    stored = await rows(database, "news_items")
    assert len(stored) == 2
    assert all(row["published_at"] == NOW.isoformat() for row in stored)


@pytest.mark.asyncio
async def test_tracking_dedup_keeps_semantic_queries(database):
    base = "https://example.com/story?id=42&lang=es"
    assert await database.save_news_items([
        news(url=base + "&utm_source=rss#heading"),
        news(url=base + "&utm_medium=email&fbclid=click"),
        news(url="HTTPS://EXAMPLE.COM:443/story?id=42&lang=es"),
        news(url="https://example.com/story?id=43&lang=es&utm_campaign=daily"),
    ]) == 2
    assert await database.save_news_items([news(url=base + "#footer")]) == 0
    assert {row["url"] for row in await rows(database, "news_items")} == {
        base, "https://example.com/story?id=43&lang=es",
    }


@pytest.mark.asyncio
async def test_empty_and_invalid_items_do_not_insert(database):
    assert await database.save_news_items([]) == 0
    assert await database.save_news_items([
        None, {}, [], "", news(title=""), news(title=" \t "),
        news(title=None), news(title=123), news(url=""), news(url=None),
        news(url="ftp://example.com/story"), news(url="http://localhost/story"),
        news(url="http://192.168.1.1/story"), news(url="not-a-url"),
    ]) == 0
    assert await rows(database, "news_items") == []
    assert await database.get_recent_news() == []
    assert await database.save_news_items([news(title="  Valid title  ", topic=None)]) == 1
    assert (await rows(database, "news_items"))[0]["title"] == "Valid title"


@pytest.mark.asyncio
async def test_time_offsets_future_unknown_and_real_order(database):
    assert await database.save_news_items([
        news(1, published_at="2026-06-10T14:00:00+02:00"),
        news(2, published_at="Wed, 10 Jun 2026 06:30:00 -0500"),
        news(3, published_at="20260610T110000Z"),
        news(4, published_at=(NOW - timedelta(hours=24)).isoformat()),
        news(5, published_at=(NOW - timedelta(hours=24, seconds=1)).isoformat()),
        news(6, published_at=(NOW + timedelta(minutes=5)).isoformat()),
        news(7, published_at=(NOW + timedelta(minutes=5, seconds=1)).isoformat()),
        news(8, published_at="unknown"),
        news(9, published_at=""),
        news(10, published_at="2026-06-11T00:30:00+14:00"),
        news(11, published_at="2026-06-09T05:00:00-10:00"),
        news(12, published_at="2026-06-09T23:00:00+14:00"),
    ]) == 12
    recent = await database.get_recent_news()
    assert [row["title"] for row in recent] == [
        "Story 6", "Story 1", "Story 2", "Story 3", "Story 10",
        "Story 11", "Story 4",
    ]
    assert set(recent[0]) == {
        "id", "topic", "title", "description", "url", "source",
        "published_at", "collected_at", "country", "language",
    }
    assert not database._published_within("unknown", NOW.replace(tzinfo=None))
    assert not database._published_within(
        (NOW + timedelta(minutes=6)).isoformat(), NOW - timedelta(hours=24)
    )


@pytest.mark.asyncio
async def test_topic_and_invalid_candidate_flood_cannot_starve_news(database):
    await insert_legacy(database, [
        news(index, topic="aaa", published_at="unknown")
        for index in range(30)
    ] + [
        news(index, topic="aaa", published_at="2026-06-10T09:00:00Z")
        for index in range(30, 60)
    ] + [
        news(61, topic="zzz", published_at="2026-06-10T13:00:00+02:00",
             collected_at=(NOW - timedelta(days=4)).isoformat()),
        news(62, topic="zzz", published_at="Wed, 10 Jun 2026 07:30:00 -0400"),
        news(63, topic="zzz", published_at="20260610T120000Z"),
    ])
    assert [row["title"] for row in await database.get_recent_news(limit=2)] == [
        "Story 63", "Story 62",
    ]
    assert [row["title"] for row in await database.get_recent_news(limit=3)] == [
        "Story 63", "Story 62", "Story 61",
    ]


@pytest.mark.asyncio
async def test_legacy_invalid_and_canonical_duplicates_filtered(database):
    await insert_legacy(database, [
        news(1, title=" "), news(2, url="http://127.0.0.1/story"),
        news(3, url="https://example.com/shared?utm_source=rss"),
        news(4, url="https://example.com/shared#heading"),
        news(5),
    ])
    recent = await database.get_recent_news(limit=2)
    assert [row["title"] for row in recent] == ["Story 5", "Story 4"]
    assert recent[1]["url"] == "https://example.com/shared"


@pytest.mark.asyncio
@pytest.mark.parametrize(("hours", "limit"), [(0, 200), (-1, 200), (24, 0), (24, -1)])
async def test_non_positive_news_window_or_limit(database, hours, limit):
    assert await database.get_recent_news(hours=hours, limit=limit) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("end_date", ["2026-06-10", date(2026, 6, 10), None])
async def test_weekly_window_uses_real_recent_days(database, end_date):
    for report_date in [
        "2025-06-10", "2026-06-03", "2026-06-04", "2026-06-08",
        "2026-06-10", "2026-06-11", "2026-06-09garbage",
        "2026-06-09T12:00:00Z",
    ]:
        await database.save_daily_report(report_date, "Body", "Summary", "low")
    recent = await database.get_recent_daily_reports(days=7, end_date=end_date)
    assert [row["report_date"] for row in recent] == [
        "2026-06-10", "2026-06-08", "2026-06-04",
    ]
    assert len(await database.get_recent_daily_reports(days=1, end_date=end_date)) == 1
    assert await database.get_recent_daily_reports(
        days=7, end_date="2026-07-01"
    ) == []
    assert await database.get_recent_daily_reports(days=0) == []
    assert await database.get_recent_daily_reports(days=-1) == []


@pytest.mark.asyncio
async def test_report_end_date_rejects_invalid_input(database):
    with pytest.raises(ValueError):
        await database.get_recent_daily_reports(end_date="not-a-date")
    with pytest.raises(TypeError):
        await database.get_recent_daily_reports(end_date=123)


@pytest.mark.asyncio
async def test_daily_upsert_preserves_id(database, monkeypatch):
    report_date = "2026-06-10"
    await database.save_daily_report(report_date, "Old", "Old summary", "low")
    old = await database.get_daily_report(report_date)
    assert old["id"] is not None
    monkeypatch.setattr(database, "_utc_now", lambda: NOW + timedelta(minutes=1))
    await database.save_daily_report(report_date, "New", "New summary", "high")
    current = await database.get_daily_report(report_date)
    assert current["id"] == old["id"]
    assert current["content"] == "New"
    assert current["summary"] == "New summary"
    assert current["risk_level"] == "high"
    assert current["created_at"] != old["created_at"]
    assert await database.get_latest_daily_report() == current
    assert len(await rows(database, "daily_reports")) == 1


@pytest.mark.asyncio
async def test_daily_upsert_distinguishes_concurrent_dates(database):
    for day in ("2026-06-10", "2026-06-11"):
        await database.save_daily_report(day, "c", "s", "low")
    assert len(await rows(database, "daily_reports")) == 2


@pytest.mark.asyncio
async def test_daily_upsert_preserves_id_and_content(database, monkeypatch):
    report_date = "2026-06-10"
    await database.save_daily_report(report_date, "Old", "Old summary", "low")
    old = await database.get_daily_report(report_date)
    assert old["id"] is not None
    monkeypatch.setattr(database, "_utc_now", lambda: NOW + timedelta(minutes=1))
    await database.save_daily_report(report_date, "New", "New summary", "high")
    current = await database.get_daily_report(report_date)
    assert current["id"] == old["id"]
    assert current["content"] == "New"
    assert current["summary"] == "New summary"


@pytest.mark.asyncio
async def test_weekly_upsert_preserves_id_and_content(database, monkeypatch):
    await database.save_weekly_report("2026-06-04", "2026-06-09", "Old")
    old = (await rows(database, "weekly_reports"))[0]
    assert old["id"] is not None
    monkeypatch.setattr(database, "_utc_now", lambda: NOW + timedelta(minutes=1))
    await database.save_weekly_report("2026-06-04", "2026-06-10", "New")
    stored = await rows(database, "weekly_reports")
    assert len(stored) == 1
    assert stored[0]["id"] == old["id"]
    assert stored[0]["content"] == "New"
    assert stored[0]["week_end"] == "2026-06-10"
    assert stored[0]["created_at"] != old["created_at"]


@pytest.mark.asyncio
async def test_connections_use_wal_and_busy_timeout(database):
    # init is repeatable, and connection-scoped pragmas apply to new connections.
    await database.init_db()
    async with database._connect() as connection:
        for pragma, expected in [
            ("journal_mode", "wal"),
            ("busy_timeout", database.BUSY_TIMEOUT_MS),
            ("synchronous", 1),
        ]:
            async with connection.execute(f"PRAGMA {pragma}") as cursor:
                assert (await cursor.fetchone())[0] == expected
    async with database._connect() as writer:
        await writer.execute("BEGIN IMMEDIATE")
        await writer.execute(
            """INSERT INTO daily_reports (report_date, content, created_at)
               VALUES (?, ?, ?)""",
            ("2026-06-10", "Pending", NOW.isoformat()),
        )
        # WAL readers see the committed snapshot rather than blocking on writer.
        assert await database.get_daily_report("2026-06-10") is None
        await writer.commit()
    assert (await database.get_daily_report("2026-06-10"))["content"] == "Pending"


@pytest.mark.asyncio
async def test_concurrent_writes_count_only_one_insert(database):
    counts = await asyncio.gather(*[
        database.save_news_items([news()]) for _ in range(8)
    ])
    assert sum(counts) == 1
    assert len(await rows(database, "news_items")) == 1


@pytest.mark.asyncio
async def test_stats_cleanup_and_conversation_compatibility(database, monkeypatch):
    await database.save_news_items([news()])
    stats = await database.get_news_stats()
    assert stats["total"] == 1
    assert stats["by_topic"] == [{"topic": "general", "cnt": 1}]
    await database.save_conversation("test-contact", "user", "Question")
    monkeypatch.setattr(database, "_utc_now", lambda: NOW + timedelta(minutes=1))
    await database.save_conversation("test-contact", "assistant", "Answer")
    assert await database.get_conversation_history("test-contact") == [
        {"role": "user", "content": "Question"},
        {"role": "assistant", "content": "Answer"},
    ]
    monkeypatch.setattr(database, "_utc_now", lambda: NOW + timedelta(days=8))
    assert await database.cleanup_old_news(days=7) == 1
    assert (await database.get_news_stats())["total"] == 0
