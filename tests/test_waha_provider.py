"""Unit tests for self-hosted WAHA WhatsApp provider and /webhook/waha."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

import app as app_module
import whatsapp_bot
from config import config


def test_format_waha_chat_id():
    assert whatsapp_bot._format_waha_chat_id("8613800138000") == "8613800138000@c.us"
    assert whatsapp_bot._format_waha_chat_id("+86 138-0013-8000") == "8613800138000@c.us"
    assert whatsapp_bot._format_waha_chat_id("8613800138000@c.us") == "8613800138000@c.us"
    assert whatsapp_bot._format_waha_chat_id("120363012345678901@g.us") == "120363012345678901@g.us"


@pytest.mark.asyncio
async def test_send_text_message_waha_dry_run(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_PROVIDER", "waha")
    monkeypatch.setattr(config, "DRY_RUN", True)
    ok, msg_id = await whatsapp_bot.send_text_message("8613800138000", "测试")
    assert (ok, msg_id) == (False, "")


@pytest.mark.asyncio
async def test_send_text_message_waha_success(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_PROVIDER", "waha")
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "WAHA_API_URL", "https://waha.local")
    monkeypatch.setattr(config, "WAHA_API_KEY", "secret-key")
    monkeypatch.setattr(config, "WAHA_SESSION", "default")

    captured = {}

    class FakeResp:
        status_code = 201
        content = b'{"id": {"_serialized": "true_8613800138000@c.us_ABC"}}'

        def json(self):
            return {"id": {"_serialized": "true_8613800138000@c.us_ABC"}}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, headers=None):
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return FakeResp()

    monkeypatch.setattr(whatsapp_bot.httpx, "AsyncClient", FakeClient)

    ok, msg_id = await whatsapp_bot.send_text_message("8613800138000", "你好拉美")
    assert ok is True
    assert msg_id == "true_8613800138000@c.us_ABC"
    assert captured["url"] == "https://waha.local/api/sendText"
    assert captured["headers"]["X-Api-Key"] == "secret-key"
    assert captured["json"] == {
        "session": "default",
        "chatId": "8613800138000@c.us",
        "text": "你好拉美",
    }


@pytest.mark.asyncio
async def test_send_report_to_all_waha_mode(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_PROVIDER", "waha")
    monkeypatch.setattr(config, "TARGET_PHONE_NUMBERS", ["8613800138000", "120363000001@g.us"])

    sent_calls = []

    async def fake_track_send(**kwargs):
        send_func = kwargs.pop("send_func")
        sent_calls.append((send_func, kwargs))
        return True, "waha-id-1", {"status": "accepted"}

    monkeypatch.setattr(whatsapp_bot, "_track_send", fake_track_send)

    result = await whatsapp_bot.send_report_to_all("今日拉美简报正文", report_type="日报")
    assert result["success"] == 2
    assert result["failed"] == 0
    assert all(fn is whatsapp_bot.send_waha_report for fn, _ in sent_calls)
    assert [kw["to_phone"] for _, kw in sent_calls] == ["8613800138000", "120363000001@g.us"]


def test_waha_webhook_enqueues_enrolled_message(monkeypatch):
    monkeypatch.setattr(config, "WAHA_WEBHOOK_SECRET", "top-secret")
    monkeypatch.setattr(config, "TARGET_PHONE_NUMBERS", ["8613800138000"])
    enqueued = []

    async def fake_enqueue(items):
        enqueued.extend(items)

    monkeypatch.setattr(app_module, "enqueue_webhook", fake_enqueue)

    client = TestClient(app_module.app)

    # Wrong secret -> 403
    bad = client.post(
        "/webhook/waha",
        headers={"X-Webhook-Secret": "wrong"},
        json={"event": "message", "payload": {"from": "8613800138000@c.us", "body": "日报"}},
    )
    assert bad.status_code == 403

    # fromMe -> ignored
    self_msg = client.post(
        "/webhook/waha",
        headers={"X-Webhook-Secret": "top-secret"},
        json={
            "event": "message",
            "payload": {"id": "m1", "from": "8613800138000@c.us", "fromMe": True, "body": "日报"},
        },
    )
    assert self_msg.status_code == 200
    assert enqueued == []

    # Valid message from enrolled friend -> enqueued
    ok = client.post(
        "/webhook/waha",
        headers={"X-Webhook-Secret": "top-secret"},
        json={
            "event": "message",
            "payload": {"id": "m2", "from": "8613800138000@c.us", "fromMe": False, "body": "日报"},
        },
    )
    assert ok.status_code == 200
    assert len(enqueued) == 1
    assert enqueued[0]["phone"] == "8613800138000"
    assert enqueued[0]["text"] == "日报"
