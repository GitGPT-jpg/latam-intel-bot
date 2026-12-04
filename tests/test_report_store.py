import aiosqlite
import pytest

import database
from report_store import get_report_bundle, list_reports, save_report_bundle


@pytest.fixture
async def initialized_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "report.db"))
    await database.init_db()


async def test_atomic_bundle_roundtrip(initialized_db):
    await save_report_bundle(
        "2026-12-04",
        "content",
        "summary",
        "UNKNOWN",
        {"stories": []},
        [{"source_id": "S001"}],
        {"mode": "extractive"},
    )
    result = await get_report_bundle()
    assert result["report_date"] == "2026-12-04"
    assert result["content"] == "content"
    assert result["briefing"] == {"stories": []}
    assert result["evidence"] == [{"source_id": "S001"}]
    assert result["quality"] == {"mode": "extractive"}
    assert result["sent"] == 0


async def test_rewrite_preserves_sent(initialized_db):
    args = ("2026-12-04", "one", "summary", "UNKNOWN", {}, [], {})
    await save_report_bundle(*args)
    await database.mark_report_sent("2026-12-04")
    await save_report_bundle("2026-12-04", "two", "new", "LOW", {}, [], {"new": True})
    report = await get_report_bundle("2026-12-04")
    assert report["content"] == "two"
    assert report["sent"] == 1


async def test_missing_and_legacy_reports(initialized_db):
    assert await get_report_bundle() is None
    await database.save_daily_report("2026-12-03", "legacy", "summary", "LOW")
    bundle = await get_report_bundle()
    assert bundle["briefing"] is None
    assert bundle["evidence"] == []
    assert await get_report_bundle("2026-12-04") is None
    assert len(await list_reports()) == 1


async def test_failed_artifact_write_rolls_back_report(initialized_db):
    await save_report_bundle("2026-12-04", "old", "summary", "LOW", {}, [], {})
    async with aiosqlite.connect(database.DB_PATH) as db:
        await db.execute("""
            CREATE TRIGGER artifact_failure BEFORE UPDATE ON report_artifacts
            BEGIN SELECT RAISE(ABORT, 'test failure'); END
        """)
        await db.commit()
    with pytest.raises(aiosqlite.IntegrityError):
        await save_report_bundle("2026-12-04", "new", "new", "HIGH", {}, [], {})
    assert (await get_report_bundle())["content"] == "old"
