import httpx
import pytest

import app as application
import database
from report_store import save_report_bundle


@pytest.fixture
async def reader_client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "reader.db"))
    await database.init_db()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application.app), base_url="http://test"
    ) as client:
        yield client


async def test_empty_is_not_fabricated(reader_client):
    response = await reader_client.get("/api/briefings")
    assert response.json() == {"reports": []}
    assert (await reader_client.get("/api/briefings/latest")).status_code == 404


async def test_reader_bundle_and_history(reader_client):
    await save_report_bundle(
        "2026-12-04",
        "body",
        "summary",
        "UNKNOWN",
        {"stories": []},
        [{"source_id": "S001", "url": "https://example.com/one"}],
        {"mode": "extractive"},
    )
    response = await reader_client.get("/api/briefings/latest")
    assert response.status_code == 200
    assert response.json()["evidence"][0]["source_id"] == "S001"
    assert response.json()["briefing"]["stories"] == []
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    history = (await reader_client.get("/api/briefings")).json()["reports"]
    assert history[0]["report_date"] == "2026-12-04"
    assert "content" not in history[0]
    assert (await reader_client.get("/api/briefings/2026-12-04")).status_code == 200
    assert (await reader_client.get("/api/briefings/2026-12-03")).status_code == 404


async def test_invalid_date_and_limit(reader_client):
    assert (await reader_client.get("/api/briefings/not-a-date")).status_code == 422
    assert (await reader_client.get("/api/briefings?limit=10000")).status_code == 422
