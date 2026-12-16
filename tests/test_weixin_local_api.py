"""Read-only fallback for a publisher running under a different Linux user."""

import sqlite3
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from config import config
from deploy import weixin_server as deploy
from weixin import chat, reports, worker
from weixin.ilink import ProtocolError

DAY = "2026-12-16"
HEALTH = {"service": "latam-intel-bot", "status": "healthy"}
REPORT = {
    "report_date": DAY,
    "content": "测试摘要",
    "created_at": DAY + "T08:00:00",
    "briefing": None,
    "evidence": [],
    "quality": {},
}


@pytest.fixture
async def local(monkeypatch):
    responses = {
        "/health": (200, HEALTH),
        "/api/briefings/latest": (200, REPORT),
        "/api/briefings/" + DAY: (200, REPORT),
    }
    paths = []

    async def handle(request):
        paths.append(request.path)
        assert request.method == "GET"
        assert not request.headers.get("Authorization")
        status, body = responses.get(request.path, (404, {"detail": "Not Found"}))
        if status == 302:
            raise web.HTTPFound("/other")
        return web.json_response(body, status=status)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handle)
    async with TestServer(app, host="127.0.0.1") as server:
        monkeypatch.setattr(config, "WEIXIN_LOCAL_API_PORT", str(server.port))
        monkeypatch.setattr(config, "WEIXIN_ENABLED", True)
        monkeypatch.setattr(config, "DRY_RUN", False)
        monkeypatch.setattr(reports, "read_sqlite", AsyncMock(side_effect=AssertionError))
        yield paths, responses


async def test_worker_and_chat_use_only_fixed_public_endpoints(local, capsys):
    paths, _ = local
    assert await worker.inspect_database() == REPORT
    assert "测试摘要" not in capsys.readouterr().out
    answer, shown = await chat.reply({"id": 1, "focus": ""}, DAY)
    assert shown == DAY and "测试摘要" in answer
    assert paths == ["/health", "/api/briefings/latest", "/health", "/api/briefings/" + DAY]


async def test_distinguishes_old_service_from_no_edition(local):
    _, responses = local
    with pytest.raises(ProtocolError, match="没有分条日报"):
        await reports.get_report_bundle("2026-01-01")
    responses["/api/briefings/latest"] = (404, {"detail": "No briefing is available yet."})
    assert await worker.inspect_database() is None


async def test_no_redirects_credentials_or_mismatched_server(local):
    paths, responses = local
    responses["/health"] = (200, {"status": "healthy", "service": "other"})
    with pytest.raises(ProtocolError, match="健康检查"):
        await worker.inspect_database()
    responses["/health"] = (302, {})
    with pytest.raises(ProtocolError, match="302"):
        await worker.inspect_database()
    assert paths == ["/health", "/health"]


async def test_no_phantom_dates_or_leaked_payloads(local):
    _, responses = local
    responses["/api/briefings/" + DAY] = (200, {**REPORT, "report_date": "2026-01-01"})
    with pytest.raises(ProtocolError, match="格式不兼容") as exc:
        await reports.get_report_bundle(DAY)
    assert "测试摘要" not in str(exc.value)


async def test_bad_request_paths_and_dry_run_no_io(local, monkeypatch):
    paths, _ = local
    assert await reports.get_report_bundle("../../admin/trigger-report") is None
    monkeypatch.setattr(config, "DRY_RUN", True)
    with pytest.raises(ProtocolError, match="演练"):
        await worker.inspect_database()
    assert paths == []


@pytest.mark.parametrize("bad", ["0", "88888", "8000@evil.example", "8000/admin", "abc"])
def test_cannot_configure_arbitrary_url(bad):
    with pytest.raises(SystemExit, match="端口"):
        deploy.environment("local-api:" + bad)


def test_preparation_remembers_local_source(monkeypatch, tmp_path):
    monkeypatch.setattr(deploy, "ROOT", tmp_path)
    monkeypatch.setattr(deploy, "SOURCE", tmp_path / "report-path")
    selected = deploy.find_source(None, 8000)
    deploy.SOURCE.write_text(selected + "\n")
    env = deploy.environment(deploy.find_source(None))
    assert env["WEIXIN_LOCAL_API_PORT"] == "8000" and env["DATABASE_PATH"] == ""


@pytest.mark.parametrize(
    ("cause", "expected"),
    [
        ("attempt to write a readonly database", "WAL/SHM"),
        ("no such table: sensitive", "缺少日报表"),
        ("database is locked", "正忙"),
    ],
)
async def test_safe_sqlite_diagnostics(monkeypatch, tmp_path, cause, expected):
    db = tmp_path / "report.db"
    db.touch()
    monkeypatch.setattr(worker.database, "DB_PATH", str(db))
    monkeypatch.setattr(config, "WEIXIN_LOCAL_API_PORT", "")
    monkeypatch.setattr(
        worker, "get_report_bundle", AsyncMock(side_effect=sqlite3.OperationalError(cause))
    )
    with pytest.raises(ProtocolError, match=expected) as exc:
        await worker.inspect_database()
    assert "sensitive" not in str(exc.value)
