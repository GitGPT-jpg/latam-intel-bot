"""Exercise the real stores, adapter and reader actions with in-process providers."""

import asyncio
import json
import logging
import sqlite3
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import httpx
import pytest

import app
import briefing_chat
import daily_delivery
import database
import delivery_store
import report_store
import scheduler
import whatsapp_bot
from config import config
from weixin import runtime, state
from weixin.__main__ import main
from weixin.ilink import Account, Client, Rejected


def today():
    return datetime.now(ZoneInfo(config.TIMEZONE)).date()


async def save(day, prefix="示例"):
    stories = []
    evidence = []
    for i, (country, title) in enumerate([("BR", "港口分流"), ("墨西哥", "关税征求意见")], 1):
        sid = f"S00{i}"
        stories.append(
            {
                "title": prefix + title,
                "country": country,
                "topic": "trade",
                "risk": "UNKNOWN",
                "facts": ["尚未生效"],
                "why_it_matters": "关注后续",
                "source_ids": [sid],
            }
        )
        evidence.append(
            {
                "source_id": sid,
                "source": "测试报",
                "url": f"https://example.org/{i}",
                "title": title,
                "description": "模拟资料",
            }
        )
    await report_store.save_report_bundle(
        day, "content", "", "UNKNOWN", {"stories": stories}, evidence, {"mode": "extractive"}
    )


@pytest.fixture
async def env(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "news.db"))
    monkeypatch.setattr(config, "WEIXIN_STATE_DIR", str(tmp_path / "private"))
    monkeypatch.setattr(config, "WEIXIN_ENABLED", True)
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", True)
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "")
    monkeypatch.setattr(config, "WEIXIN_AI_DAILY_LIMIT", 2)
    monkeypatch.setattr(config, "TARGET_PHONE_NUMBERS", [])
    monkeypatch.setattr(
        "aiohttp.ClientSession._request", AsyncMock(side_effect=AssertionError("network"))
    )
    await state.init()
    await database.init_db()
    await report_store.init_report_store()
    await delivery_store.init_delivery_store()
    await save(today().isoformat())
    for i in (1, 2):
        await state.add(f"friend{i}", Account(f"bot{i}", f"owner{i}", f"private-token{i}"))
    return monkeypatch


def incoming(fid, message_id, text, **changes):
    return dict(
        {
            "message_type": 1,
            "message_state": 2,
            "from_user_id": f"owner{fid}",
            "to_user_id": f"bot{fid}",
            "context_token": f"context{fid}",
            "message_id": message_id,
            "create_time_ms": int(time.time() * 1000),
            "item_list": [{"type": 1, "text_item": {"text": text}}],
        },
        **changes,
    )


class MockBot:
    def __init__(self):
        self.send = AsyncMock()
        self.poll = AsyncMock()

    async def exchange(self, fid, *texts):
        count = self.send.await_count
        msgs = [incoming(fid, count + i + 1, t) for i, t in enumerate(texts)]
        self.poll.return_value = {"msgs": msgs, "get_updates_buf": f"after-{count + len(msgs)}"}
        assert await runtime.poll_once(self, fid)
        return [call.args[3] for call in self.send.await_args_list[count:]]


async def test_friend_isolation_sources_and_dated_follow_up(env):
    yesterday = (today() - timedelta(days=1)).isoformat()
    await save(yesterday, "往期")
    bot = MockBot()
    replies = await bot.exchange(1, "你好", "关注 巴西", "日报", "昨天", "来源 1", "详情 1")
    assert "开启AI" in replies[0]
    assert "港口分流" in replies[2] and "关税" not in replies[2]
    assert "往期" in replies[3]
    assert "往期" in replies[4] and "https://example.org/1" in replies[4]
    assert "影响" in replies[5] and "往期" in replies[5]
    replies = await bot.exchange(2, "日报", "来源 2", "墨西哥", "详情 99")
    assert "关税" in replies[0] and "往期" not in replies[0]
    assert "https://example.org/2" in replies[1]
    assert "关税" in replies[2] and "港口" not in replies[2]
    assert "没有这个编号" in replies[3]
    assert (await state.get(2))["focus"] == ""
    assert bot.send.await_args_list[0].args[0].owner == "owner1"
    assert bot.send.await_args_list[-1].args[0].owner == "owner2"
    assert bot.send.await_args_list[-1].args[1] == "context2"
    assert (await state.get(1))["cursor"] == "after-6"
    assert (await state.get(2))["cursor"] == "after-10"


async def test_filter_commands_and_no_data(env):
    bot = MockBot()
    result = await bot.exchange(
        1,
        "关注 智利",
        "日报",
        "全部",
        "取消关注",
        "我的关注",
        "关注 一 二 三 四 五 六",
        "1900-01-01",
    )
    assert "没有匹配" in result[1] and "关税" in result[2]
    assert "全部" in result[4] and "5 个" in result[5] and "暂无" in result[6]
    assert "无法评估风险" in briefing_chat.digest({"report_date": "d", "briefing": {"stories": []}})
    env.setattr(runtime, "get_report_bundle", AsyncMock(return_value=None))
    assert (await runtime.push_daily(today().isoformat())) == {"no_data": True}


async def test_replays_unknown_senders_groups_old_and_outbound_are_ignored(env):
    bot = MockBot()
    huge_id = 18446744073709551599
    msgs = [incoming(1, huge_id, "订阅"), incoming(1, str(huge_id), "退订")]
    invalid = [
        {"from_user_id": "owner2"},
        {"group_id": "group"},
        {"message_type": 2},
        {"message_state": 1},
        {"to_user_id": "bot2"},
        {"context_token": ""},
        {"create_time_ms": 10},
        {"item_list": [None]},
    ]
    msgs.extend(incoming(1, i, "退订", **change) for i, change in enumerate(invalid))
    bot.poll.return_value = {"msgs": msgs, "get_updates_buf": "next"}
    await runtime.poll_once(bot, 1)
    await state.init()
    await runtime.poll_once(bot, 1)
    assert bot.poll.await_args.args[1] == "next"
    assert bot.send.await_count == 1 and (await state.get(1))["subscribed"]
    bot.poll.return_value = {"msgs": [incoming(2, huge_id, "订阅")]}
    await runtime.poll_once(bot, 2)
    assert bot.send.await_count == 2


async def test_concurrent_claims_and_ai_limit(env):
    timestamp = int(time.time())
    claims = await asyncio.gather(
        *(state.claim(1, "duplicate", incoming=(timestamp, "ctx")) for _ in range(6))
    )
    assert len([c for c in claims if c]) == 1
    await state.update(1, ai=1)
    assert sum(await asyncio.gather(*(state.take_ai_slot(1, "today") for _ in range(6)))) == 2
    assert await state.take_ai_slot(1, "tomorrow")
    assert not await state.take_ai_slot(2, "today")


async def test_daily_dispatch_only_once_and_requires_consent(env):
    bot = MockBot()
    day = today().isoformat()
    send = AsyncMock()
    env.setattr(Client, "send", send)
    await bot.exchange(1, "订阅", "关注 墨西哥")
    await bot.exchange(2, "订阅", "退订")
    assert await runtime.push_daily("2001-01-01") == {}
    outputs = await asyncio.gather(runtime.push_daily(day), runtime.push_daily(day))
    assert sum(r["accepted"] for r in outputs) == 1
    assert sum(r["skipped"] for r in outputs) == 1
    assert send.await_count == 1
    acct, ctx, _, body = send.await_args.args
    assert acct.owner == "owner1" and ctx == "context1"
    assert "关税" in body and "港口" not in body
    assert (await state.readers())[0]["last_daily"] == "accepted"


@pytest.mark.parametrize("condition", ["expired", "no_context", "limit"])
async def test_inactive_sessions_never_send(env, condition):
    bot = MockBot()
    await bot.exchange(1, "订阅")
    async with state.connection(write=True) as db:
        if condition == "expired":
            await db.execute("UPDATE friends SET last_seen=?", (int(time.time()) - 86401,))
        elif condition == "limit":
            await db.execute("UPDATE friends SET sent=10")
        else:
            await db.execute("UPDATE friends SET context=''")
    send = AsyncMock()
    env.setattr(Client, "send", send)
    assert (await runtime.push_daily(today().isoformat()))["skipped"] == 1
    send.assert_not_awaited()
    await bot.exchange(1, "日报")
    assert (await runtime.push_daily(today().isoformat()))["accepted"] == 1


async def test_timeout_is_not_retried_and_rejection_is_separate(env, caplog):
    bot = MockBot()
    await bot.exchange(1, "订阅")
    await bot.exchange(2, "订阅")

    async def send(self, account, *args):
        if account.owner == "owner1":
            raise asyncio.TimeoutError("sensitive transport data")
        raise Rejected()

    env.setattr(Client, "send", send)
    day = today().isoformat()
    result = await runtime.push_daily(day)
    assert result["rejected"] == result["uncertain"] == 1 and result["accepted"] == 0
    assert (await runtime.push_daily(day))["skipped"] == 2
    assert "sensitive" not in caplog.text


async def test_revoke_and_list_do_not_expose_readers(env, capsys):
    assert state.directory().stat().st_mode & 0o777 == 0o700
    assert (state.directory() / "friends.db").stat().st_mode & 0o777 == 0o600
    with pytest.raises(sqlite3.IntegrityError):
        await state.add("again", Account("new", "owner1", "private-token"))
    bot = MockBot()
    await bot.exchange(1, "订阅", "关注 私密偏好")
    await main(["list"])
    out = capsys.readouterr().out
    assert "friend1" in out and "已订阅" in out
    assert not any(s in out for s in ("private-token", "owner1", "私密偏好", "context1"))
    await main(["revoke", "friend1", "--confirm"])
    assert await state.get(1) is None
    assert not await runtime.poll_once(bot, 1)
    assert await state.get(2)
    async with state.connection() as db:
        assert not await db.execute_fetchall("SELECT * FROM events WHERE friend=1")


async def test_revoke_during_poll_blocks_reply(env):
    async def revoke(*args):
        await state.revoke("friend1")
        return {"msgs": [incoming(1, 1, "日报")]}

    bot = MockBot()
    bot.poll.side_effect = revoke
    assert not await runtime.poll_once(bot, 1)
    bot.send.assert_not_called()


def fake_ai(env, output):
    message = SimpleNamespace(content=json.dumps(output))
    client = Mock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.chat.completions.create = AsyncMock(
        return_value=SimpleNamespace(
            choices=[SimpleNamespace(finish_reason="stop", message=message)]
        )
    )
    env.setattr(briefing_chat, "create_llm_client", lambda: client)
    env.setattr(config, "DEEPSEEK_API_KEY", "fake-only")
    return client.chat.completions.create


async def test_opt_in_private_ai_and_quota(env):
    call = fake_ai(env, {"answer": "资料没有确认具体日期。", "ids": ["S002"]})
    bot = MockBot()
    await bot.exchange(1, "生效了吗")
    call.assert_not_awaited()
    replies = await bot.exchange(1, "开启AI", "私密追问甲", "何时执行", "再问")
    assert "https://example.org/2" in replies[1]
    assert "额度" in replies[-1] and call.await_count == 2
    assert "私密追问甲" in call.await_args.kwargs["messages"][1]["content"]
    await bot.exchange(2, "开启AI", "私密追问乙")
    prompt = call.await_args.kwargs["messages"][1]["content"]
    assert "私密追问甲" not in prompt and "私密追问乙" in prompt and "private-token" not in prompt
    await bot.exchange(2, "关闭AI", "再问")
    assert call.await_count == 3 and not (await state.get(2))["memory"]


@pytest.mark.parametrize(
    "answer",
    [
        {"ids": ["S999"], "answer": "伪造答案"},
        {"ids": [], "answer": "伪造答案"},
        {"ids": ["S001"], "answer": "伪造答案 https://evil.example"},
    ],
)
async def test_unsubstantiated_model_response_is_not_forwarded(env, answer):
    fake_ai(env, answer)
    _, result = await MockBot().exchange(1, "开启AI", "对巴西有何影响")
    assert "伪造" not in result and "未获得" in result


async def test_dry_run_short_circuits_every_channel(env):
    env.setattr(config, "DRY_RUN", True)
    wa = AsyncMock()
    env.setattr(whatsapp_bot, "send_report_to_all", wa)
    bot = MockBot()
    assert not await runtime.poll_once(bot, 1)
    await runtime.run()
    assert not await runtime.push_daily(today().isoformat())
    assert await daily_delivery.dispatch_daily("date", "test") == {"status": "dry_run"}
    bot.poll.assert_not_called()
    wa.assert_not_called()


async def test_dispatch_keeps_channels_independent(env):
    day = today().isoformat()
    await MockBot().exchange(1, "订阅")
    send = AsyncMock()
    env.setattr(Client, "send", send)
    env.setattr(whatsapp_bot, "send_report_to_all", AsyncMock(side_effect=RuntimeError("network")))
    result = await daily_delivery.dispatch_daily(day, "content")
    assert result["status"] == "partial" and result["weixin"]["accepted"] == 1
    send.assert_awaited_once()


async def test_lifespan_starts_and_cancels_worker_without_scheduler(env):
    env.setattr(config, "SCHEDULER_ENABLED", False)
    polling = asyncio.Event()
    stopped = asyncio.Event()

    async def poll(*args):
        polling.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    env.setattr(Client, "poll", poll)
    async with app.lifespan(app.app):
        await asyncio.wait_for(polling.wait(), timeout=2)
    assert stopped.is_set()


async def test_scheduled_poll_precedes_daily_and_no_false_delivery(env, caplog):
    caplog.set_level(logging.INFO)
    import collector
    import report_generator

    events = []

    async def collect():
        events.append("collect")
        return 0

    async def generate(date):
        events.append("generate")
        return "content"

    env.setattr(collector, "collect_all_topics", collect)
    env.setattr(report_generator, "generate_daily_report", generate)
    env.setattr(whatsapp_bot, "send_report_to_all", AsyncMock(return_value={"failed": 1}))
    await scheduler._collect_then_publish()
    assert events == ["collect", "generate"]
    assert "delivered to all" not in caplog.text and "status=partial" in caplog.text


async def test_real_whatsapp_replay_and_admin_contracts(env):
    import hashlib
    import hmac

    env.setattr(config, "TARGET_PHONE_NUMBERS", ["test-reader"])
    env.setattr(config, "WHATSAPP_APP_SECRET", "test-signature")
    env.setattr(config, "ADMIN_API_TOKEN", "admin-test")
    msg = {"from": "test-reader", "id": "duplicate", "type": "text", "text": {"body": "日报"}}
    body = json.dumps({"entry": [{"changes": [{"value": {"messages": [msg]}}]}]}).encode()
    sig = "sha256=" + hmac.new(b"test-signature", body, hashlib.sha256).hexdigest()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app.app), base_url="http://test"
    ) as client:
        for i in range(2):
            response = await client.post(
                "/webhook", content=body, headers={"x-hub-signature-256": sig}
            )
            assert response.status_code == 200
        assert len(await delivery_store.pending_webhooks()) == 1
        response = await client.get(
            "/admin/deliveries?limit=3", headers={"Authorization": "Bearer admin-test"}
        )
        assert response.json() == []
    env.setattr(app, "send_text_message", AsyncMock(return_value=(False, "")))
    assert await app.send_test_message("test-reader", "hi") == {"status": "failed"}


async def test_offline_demo_never_touches_real_friends(env, capsys):
    before = database.DB_PATH, config.WEIXIN_STATE_DIR
    env.setattr(config, "DEEPSEEK_API_KEY", "test-key")
    await main(["demo", "给我来一份拉美日报", "关注 墨西哥", "详情 2", "开启AI"])
    out = capsys.readouterr().out
    assert "虚构演示" in out and "数字申报" in out
    assert "暂未开放" in out and "example.org/demo/2" in out
    assert (database.DB_PATH, config.WEIXIN_STATE_DIR) == before
    assert not config.DRY_RUN and config.DEEPSEEK_API_KEY == "test-key"
    assert len(await state.readers()) == 2 and not (await state.get(1))["focus"]


async def test_new_morning_item_included_in_real_scheduled_report(env):
    import collector
    from datetime import timezone

    # Model a publication between the previous poll and the daily run.
    published = datetime.now(timezone.utc) - timedelta(hours=1)

    async def refresh():
        return await database.save_news_items(
            [
                {
                    "topic": "trade",
                    "country": "BR",
                    "source": "示例媒体",
                    "title": "采集时段测试新闻",
                    "url": "https://example.com/refresh",
                    "published_at": published.isoformat(),
                }
            ]
        )

    env.setattr(collector, "collect_all_topics", refresh)
    await MockBot().exchange(1, "订阅")
    send = AsyncMock()
    env.setattr(Client, "send", send)
    await scheduler._collect_then_publish()
    assert "采集时段测试新闻" in send.await_args.args[-1]
    assert "未经核实" in send.await_args.args[-1]
    assert (await report_store.get_report_bundle())["quality"]["mode"] == "extractive"


@pytest.mark.parametrize("unsafe", ["static/secrets", "static", ""])
async def test_refuse_static_or_empty_storage(monkeypatch, unsafe):
    monkeypatch.setattr(config, "WEIXIN_STATE_DIR", unsafe)
    with pytest.raises(PermissionError):
        await state.init()


async def test_wire_and_database_roundtrip_with_two_reader_batches(env):
    # A text-only reader should still make exactly the original four calls.
    await state.set_images(1, False)
    client = Client(None)
    client.request = AsyncMock(
        side_effect=[
            {"ret": 0, "get_updates_buf": "p1", "msgs": [incoming(1, 77, "给我来一份拉美日报")]},
            {"ret": 0},
            {"ret": 0, "get_updates_buf": "p2", "msgs": [incoming(2, 77, "来源 2")]},
            {"ret": 0},
        ]
    )
    await runtime.poll_once(client, 1)
    await runtime.poll_once(client, 2)
    calls = client.request.await_args_list
    assert len(calls) == 4
    for n in (1, 2):
        poll, send = calls[2 * n - 2 : 2 * n]
        assert poll.args[1].endswith("/getupdates")
        assert send.args[1].endswith("/sendmessage")
        assert send.kwargs["headers"]["Authorization"] == f"Bearer private-token{n}"
        msg = send.kwargs["json"]["msg"]
        assert msg["to_user_id"] == f"owner{n}" and msg["context_token"] == f"context{n}"
        assert (await state.get(n))["cursor"] == f"p{n}"
        expected = "港口分流" if n == 1 else "https://example.org/2"
        assert expected in msg["item_list"][0]["text_item"]["text"]


class RichBot(MockBot):
    def __init__(self):
        super().__init__()
        self.upload_image = AsyncMock(return_value={"type": 2, "image_item": {}})
        self.send_image = AsyncMock()


async def test_default_card_follows_text_replay_and_optout(env):
    bot = RichBot()
    replies = await bot.exchange(1, "日报")
    assert "https://example.org/1" in replies[0] and "https://example.org/2" in replies[0]
    assert "尚未生效" in replies[0] and "未经核实" in replies[0]
    assert bot.send_image.await_count == 1
    assert bot.upload_image.await_args.args[1].startswith(b"\xff\xd8")
    assert bot.send_image.await_args.args[0].owner == "owner1"
    assert bot.send_image.await_args.args[1] == "context1"
    assert bot.send_image.await_args.args[2] != bot.send.await_args.args[2]
    assert (await state.get(1))["sent"] == 2
    await runtime.poll_once(bot, 1)
    assert bot.send_image.await_count == 1
    await bot.exchange(1, "纯文字", "日报")
    assert bot.send_image.await_count == 1
    await bot.exchange(1, "图片 2")
    assert bot.send_image.await_count == 2 and not (await state.get(1))["images"]
    await bot.exchange(2, "日报")
    assert bot.send_image.await_args.args[0].owner == "owner2"
    assert (await state.readers())[0]["last_card"] == "accepted"


async def test_installed_edition_preflight_is_private_and_offline(env, capsys):
    await main(["check", "--database"])
    out = capsys.readouterr().out
    assert "2 条 · 2 个链接 · 1 页" in out and "未上传或发送" in out
    assert "https://" not in out and "港口分流" not in out
    assert (await state.readers())[0]["last_card"] is None


async def test_main_edition_keeps_saved_analysis_and_prefers_publisher(env):
    d = today().isoformat()
    b = await report_store.get_report_bundle(d)
    s = b["briefing"]["stories"][0]
    s.update(analysis="成本可能上升", risk="HIGH", source_ids=["S003", "S001"])
    b["briefing"]["overall_risk"] = "HIGH"
    b["evidence"].append(
        dict(b["evidence"][0], source_id="S003", url="https://news.google.com/articles/id")
    )
    await report_store.save_report_bundle(
        d, "text", "summary", "HIGH", b["briefing"], b["evidence"], {"mode": "model"}
    )
    daily, detail = await MockBot().exchange(1, "日报", "详情 1")
    assert "整体研判 · 高风险" in daily and "分析 · 成本可能上升" in daily
    assert "影响 · 关注后续" in daily and "https://example.org/1" in daily
    assert "news.google.com" not in daily and "另有 1 个来源" in daily
    assert "报道入口" in detail and "https://news.google.com/articles/id" in detail


async def test_card_failure_preserves_text_and_replay_safety(env, caplog):
    bot = RichBot()
    bot.upload_image.side_effect = RuntimeError("private-url-content")
    result = await bot.exchange(1, "日报")
    assert "https://example.org/1" in result[0]
    await runtime.poll_once(bot, 1)
    assert bot.send.await_count == bot.upload_image.await_count == 1
    assert not bot.send_image.called
    assert (await state.readers())[0]["last_card"] == "unavailable"
    assert "private-url-content" not in caplog.text


async def test_revoke_while_uploading_never_delivers_card(env):
    bot = RichBot()

    async def revoke(*_):
        await state.revoke("friend1")
        return {"type": 2}

    bot.upload_image.side_effect = revoke
    await bot.exchange(1, "日报")
    assert bot.send.await_count == 1 and not bot.send_image.called
    assert not await state.get(1)


async def test_private_search_risk_and_week(env):
    await save((today() - timedelta(days=1)).isoformat(), "旧报")
    result = await MockBot().exchange(1, "搜索 关税", "原文 2", "风险", "关注 巴西", "周报", "目录")
    assert "关税" in result[0] and "港口" not in result[0]
    assert "https://example.org/2" in result[1]
    assert "待评估" in result[2]
    assert "2 期日报" in result[4] and "旧报" in result[4] and "关税" not in result[4]
    assert "港口" in result[5] and "关税" in result[5] and "https://" not in result[5]


async def test_automatic_daily_is_rich_and_respects_remaining_quota(env):
    await MockBot().exchange(1, "订阅")
    bot = RichBot()
    env.setattr(runtime, "Client", lambda _: bot)
    result = await runtime.push_daily(today().isoformat())
    assert result["accepted"] == 1 and bot.send_image.await_count == 1
    assert "退订" in bot.send.await_args.args[3] and "https://" in bot.send.await_args.args[3]
    assert (await runtime.push_daily(today().isoformat()))["skipped"] == 1
    await MockBot().exchange(2, "订阅")
    async with state.connection(write=True) as db:
        await db.execute("UPDATE friends SET sent=9 WHERE id=2")
    assert (await runtime.push_daily(today().isoformat()))["accepted"] == 1
    assert (await state.get(2))["sent"] == 10 and bot.send_image.await_count == 1


async def test_long_full_edition_resumes_and_never_splits_links(env):
    d = today().isoformat()
    b = await report_store.get_report_bundle(d)
    b["quality"]["mode"] = "model"
    story = b["briefing"]["stories"][0]
    story.update(
        analysis="分析abc" * 600,
        why_it_matters="原材料成本可能变化",
        facts=["内容" + str(i) + "中" * 1420 for i in range(9)],
    )
    link = "https://example.com/article?q=" + "a" * 620
    b["evidence"][0]["url"] = link
    await report_store.save_report_bundle(
        d, "text", "summary", "LOW", b["briefing"], b["evidence"], b["quality"]
    )
    bot = MockBot()
    replies = await bot.exchange(1, "全文")
    assert len(replies) == 3 and "下一页" in replies[-1]
    assert (await state.get(1))["sent"] == 3
    assert "请先" in (await bot.exchange(2, "下一页"))[0]
    for _ in range(5):
        if "下一页" not in replies[-1]:
            break
        more = await bot.exchange(1, "下一页")
        assert 1 <= len(more) <= 3
        replies.extend(more)
    assert all(len(r) <= 3500 for r in replies)
    text = "".join(replies)
    assert link in text and text.count(link) == 1
    assert "原材料成本可能变化" in text and "内容8" in text
    replay = await bot.exchange(1, "第2页")
    assert replay[0] == replies[1] and "内容1" in replay[0]
