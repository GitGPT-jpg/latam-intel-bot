"""Exercise a second, read-only process alongside old and current daily publishers."""

import sqlite3
import time
from datetime import datetime
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

import database
import report_store
from config import config
from weixin import chat, runtime, state, worker
from weixin.__main__ import main
from weixin.ilink import Account, Client, ProtocolError


@pytest.fixture
def source(monkeypatch, tmp_path):
    path = tmp_path / "日报 ? #.db"
    monkeypatch.setattr(database, "DB_PATH", str(path))
    monkeypatch.setattr(config, "WEIXIN_STATE_DIR", str(tmp_path / "readers"))
    monkeypatch.setattr(config, "WEIXIN_ENABLED", True)
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(config, "WEIXIN_WATCH_REPORTS", False)
    monkeypatch.setattr("aiohttp.ClientSession._request", AsyncMock(side_effect=AssertionError))
    return path


def today():
    return datetime.now(ZoneInfo(config.TIMEZONE)).date().isoformat()


async def test_no_creation_on_wrong_path_or_incompatible_schema(source):
    with pytest.raises(ProtocolError, match="未找到"):
        await main(["check", "--database"])
    assert not source.exists()
    source.write_bytes(b"not a report database")
    with pytest.raises(ProtocolError, match="无法只读"):
        await main(["worker", "--live"])
    assert not state.directory().exists()


@pytest.mark.parametrize(
    "flag,value", [("DRY_RUN", True), ("WEIXIN_ENABLED", False), ("SCHEDULER_ENABLED", True)]
)
async def test_worker_gates(source, flag, value, monkeypatch):
    monkeypatch.setattr(config, flag, value)
    with pytest.raises(ProtocolError):
        await main(["worker", "--live"])
    assert not state.directory().exists() and not source.exists()


async def test_legacy_no_ddl_no_changes_no_leak(source, capsys):
    await database.init_db()
    await database.save_daily_report(today(), "内部测试旧报", "简短摘要", "UNKNOWN")
    before = source.read_bytes()
    source.chmod(0o400)
    await main(["check", "--database"])
    printed = capsys.readouterr().out
    assert "旧版文字日报" in printed and "内部测试" not in printed
    text, shown = await chat.reply({"id": 1, "focus": ""}, "日报")
    assert "内部测试旧报" in text and "未保存" in text and shown == today()
    assert source.read_bytes() == before
    with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='report_artifacts'"
        ).fetchall()


async def test_overlapping_paths_refused(source, monkeypatch):
    await database.init_db()
    state.directory().mkdir(mode=0o700)
    (state.directory() / "friends.db").hardlink_to(source)
    with pytest.raises(ProtocolError, match="冲突"):
        await worker.serve()


async def test_worker_never_starts_app_scheduler_or_webhook(source, monkeypatch):
    await database.init_db()
    seen = []

    async def polling():
        seen.append(config.WEIXIN_WATCH_REPORTS)
        with pytest.raises(ProtocolError, match="已有"):
            with worker.single_worker():
                pytest.fail("duplicate poller")

    monkeypatch.setattr(runtime, "run", polling)
    monkeypatch.setattr("scheduler.start_scheduler", lambda: pytest.fail("scheduler"))
    monkeypatch.setattr("app._webhook_worker_loop", AsyncMock(side_effect=AssertionError))
    await main(["worker", "--live"])
    await main(["worker", "--live", "--watch-reports"])
    assert seen == [False, True] and not config.WEIXIN_WATCH_REPORTS
    with worker.single_worker():
        pass


async def test_watch_skips_startup_and_duplicate_reports_and_unsubscribed(source, monkeypatch):
    await database.init_db()
    await state.init()
    monkeypatch.setattr(config, "WEIXIN_WATCH_REPORTS", True)
    send = AsyncMock()
    monkeypatch.setattr(Client, "send", send)
    for i in ("a", "b"):
        fid = await state.add(i, Account("bot" + i, "reader" + i, "fake"))
        await state.claim(fid, "in:1", incoming=(int(time.time()), "ctx" + i))
    answer, _ = await chat.reply(await state.get(1), "订阅")
    assert "原服务" in answer
    await database.save_daily_report(today(), "已发布", "", "LOW")
    initial = worker.edition(await worker.inspect_database())
    assert await worker.check_new(initial) == initial
    send.assert_not_awaited()
    await database.save_daily_report(today(), "新内容", "", "LOW")
    current = await worker.check_new(initial)
    assert current != initial
    assert send.await_count == 1 and send.await_args.args[0].owner == "readera"
    assert "新内容" in send.await_args.args[-1]
    await worker.check_new(current)
    await database.save_daily_report(today(), "修订", "", "LOW")
    await worker.check_new(current)
    assert send.await_count == 1


async def test_live_wal_updates_and_empty_editions(source, monkeypatch):
    await database.init_db()
    await report_store.init_report_store()
    monkeypatch.setattr(config, "WEIXIN_WATCH_REPORTS", True)
    with sqlite3.connect(source) as writer:
        assert writer.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert await worker.inspect_database() is None
        await report_store.save_report_bundle(
            today(), "无有效素材", "", "UNKNOWN", {"stories": []}, [], {"mode": "no_data"}
        )
        assert (await worker.inspect_database())["quality"]["mode"] == "no_data"
        assert await runtime.push_daily(today()) == {"no_data": True}
