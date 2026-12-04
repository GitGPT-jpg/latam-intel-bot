import hashlib
import hmac
import json
from unittest.mock import AsyncMock

import httpx
import pytest

import app as application
from config import config
from llm import create_llm_client
from security import verify_webhook_signature
import whatsapp_bot
from whatsapp_bot import effective_run, send_text_message, send_template_message, _track_send


@pytest.fixture
def client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application.app), base_url="http://test"
    )


@pytest.fixture(autouse=True)
def safe_config(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_API_TOKEN", "test-admin")
    monkeypatch.setattr(config, "WHATSAPP_APP_SECRET", "test-secret")
    monkeypatch.setattr(config, "WHATSAPP_VERIFY_TOKEN", "test-verify")
    monkeypatch.setattr(config, "TARGET_PHONE_NUMBERS", ["test-recipient"])
    monkeypatch.setattr(config, "DRY_RUN", True)


def signed(data):
    raw = json.dumps(data).encode()
    signature = "sha256=" + hmac.new(b"test-secret", raw, hashlib.sha256).hexdigest()
    return raw, {"x-hub-signature-256": signature}


async def test_management_is_fail_closed(client, monkeypatch):
    async with client:
        assert (await client.get("/admin/db-stats")).status_code == 401
        assert (
            await client.get("/admin/db-stats", headers={"Authorization": "Bearer wrong"})
        ).status_code == 401
        monkeypatch.setattr(config, "ADMIN_API_TOKEN", "")
        assert (await client.get("/admin/db-stats")).status_code == 503


async def test_authorized_management(client, monkeypatch):
    import database

    monkeypatch.setattr(database, "get_news_stats", AsyncMock(return_value={"total": 7}))
    async with client:
        response = await client.get(
            "/admin/db-stats", headers={"Authorization": "Bearer test-admin"}
        )
        assert response.status_code == 200
        assert response.json()["total"] == 7


async def test_unsigned_or_tampered_webhook(client):
    raw, headers = signed({"entry": []})
    async with client:
        assert (await client.post("/webhook", content=raw)).status_code == 403
        assert (
            await client.post("/webhook", content=raw + b" ", headers=headers)
        ).status_code == 403
        assert (await client.post("/webhook", content=raw, headers=headers)).status_code == 200


async def test_empty_verify_token_rejected(client, monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_VERIFY_TOKEN", "")
    async with client:
        assert (
            await client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": ""})
        ).status_code == 403


async def test_payload_limit(client, monkeypatch):
    monkeypatch.setattr(config, "WEBHOOK_MAX_BYTES", 10)
    async with client:
        assert (await client.post("/webhook", content=b"x" * 11)).status_code == 413


async def test_all_entries_processed_and_allowlist(client, monkeypatch):
    """Allowed entries are enqueued; strangers are filtered out."""
    seen = []

    async def tracking_enqueue(payloads, *, max_queue=None):
        for p in payloads:
            if p.get("phone") == "test-recipient":
                seen.append(p)
        return []

    monkeypatch.setattr(application, "enqueue_webhook", tracking_enqueue)
    base_msg = {"from": "test-recipient", "type": "text", "text": {"body": "hi"}}
    data = {
        "entry": [
            {"changes": [{"value": {"messages": [base_msg, {"from": "stranger", "type": "text", "text": {"body": "no"}}]}}]},
        ]
    }
    raw, headers = signed(data)
    async with client:
        resp = await client.post("/webhook", content=raw, headers=headers)
        assert resp.status_code == 200
    assert len(seen) == 1
    assert seen[0]["phone"] == "test-recipient"


async def test_invalid_signed_structure(client):
    raw, headers = signed({"entry": [None]})
    async with client:
        assert (await client.post("/webhook", content=raw, headers=headers)).status_code == 400


async def test_capacity_backpressure(client, monkeypatch):
    from delivery_store import QueueFullError
    monkeypatch.setattr(config, "WEBHOOK_MAX_TASKS", 0)

    async def qfull_enqueue(*args, **kwargs):
        raise QueueFullError("queue full")

    monkeypatch.setattr(application, "enqueue_webhook", qfull_enqueue)
    raw, headers = signed(
        {
            "entry": [
                {
                    "changes": [
                        {
                            "value": {
                                "messages": [
                                    {
                                        "from": "test-recipient",
                                        "type": "text",
                                        "text": {"body": "hello"},
                                    }
                                ]
                            }
                        }
                    ]
                }
            ]
        }
    )
    async with client:
        assert (await client.post("/webhook", content=raw, headers=headers)).status_code == 503


def test_missing_key_is_only_required_on_model_use(monkeypatch):
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "")
    with pytest.raises(RuntimeError, match="not configured"):
        create_llm_client()


def test_signature_fails_without_secret(monkeypatch):
    monkeypatch.setattr(config, "WHATSAPP_APP_SECRET", "")
    assert not verify_webhook_signature(b"{}", "sha256=anything")


async def test_dry_run_never_sends(monkeypatch):
    import whatsapp_bot

    monkeypatch.setattr(httpx.AsyncClient, "post", AsyncMock(side_effect=AssertionError("network")))
    result = await whatsapp_bot.send_text_message("test-recipient", "hello")
    assert result[0] is False
    result = await whatsapp_bot.send_template_message("test-recipient")
    assert result[0] is False


def test_effective_run_reflects_config(monkeypatch):
    monkeypatch.setattr(config, "DRY_RUN", True)
    assert effective_run() is False  # dry-run active -> no real delivery
    monkeypatch.setattr(config, "DRY_RUN", False)
    assert effective_run() is True  # actually deliver


def test_effective_run_logs_once_on_each_transition(monkeypatch, caplog):
    """transition logs; no-op calls do not duplicate the log"""
    import logging
    from whatsapp_bot import effective_run
    monkeypatch.setattr(config, "DRY_RUN", True)
    monkeypatch.setattr("whatsapp_bot._last_dry_run_logged", None)
    with caplog.at_level(logging.INFO, logger="whatsapp_bot"):
        effective_run()  # first call: unset -> now (logs once)
        assert any("DRY_RUN state changed" in r.getMessage() for r in caplog.records)
        effective_run()  # no state change (no extra log)
        assert not any(
            "DRY_RUN state changed" in r.getMessage() for r in caplog.records[1:]
        )
        monkeypatch.setattr(config, "DRY_RUN", False)  # reverse transition
        effective_run()  # should log again
        transitions = sum(
            1 for r in caplog.records
            if "DRY_RUN state changed" in r.getMessage()
        )
        assert transitions == 2


async def test_dry_run_blocks_send_network(monkeypatch):
    assert await send_text_message("r", "hi") == (False, "")
    assert await send_template_message("r") == (False, "")


async def test_dry_run_blocks_tracking(monkeypatch):
    called_claim = AsyncMock(return_value=None)
    called_finish = AsyncMock(return_value=True)
    monkeypatch.setattr(whatsapp_bot, "claim_delivery", called_claim)
    monkeypatch.setattr(whatsapp_bot, "finish_delivery", called_finish)
    result = await _track_send("日报", "2026-05-07", "c", "r", send_template_message)
    assert result == (False, "", None)
    assert called_claim.call_count == 0
    assert called_finish.call_count == 0


async def test_missing_token_blocks_when_not_dry_run(monkeypatch):
    monkeypatch.setattr(config, "DRY_RUN", False)
    assert await send_text_message("r", "hi") == (False, "")
    assert await send_template_message("r") == (False, "")


async def test_trigger_collection_disabled_under_dry_run(client, monkeypatch):
    """DRY_RUN 禁用时 /trigger-collection 短路且不命中采集器"""
    called = AsyncMock(return_value=0)
    import collector
    monkeypatch.setattr(collector, "collect_all_topics", called)
    async with client:
        resp = await client.post("/admin/trigger-collection", headers={"Authorization": "Bearer test-admin"})
        assert resp.status_code == 200
        assert resp.json() == {"status": "dry_run", "notes": "manual collection disabled while DRY_RUN is active"}
    assert called.call_count == 0


async def test_trigger_collection_runs_outside_dry_run(client, monkeypatch):
    """DRY_RUN 关闭时 /trigger-collection 实际触发采集并返回新条数"""
    called = AsyncMock(return_value=7)
    import collector
    monkeypatch.setattr(collector, "collect_all_topics", called)
    monkeypatch.setattr(config, "DRY_RUN", False)
    async with client:
        resp = await client.post("/admin/trigger-collection", headers={"Authorization": "Bearer test-admin"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
        assert resp.json()["new_items_saved"] == 7
    assert called.call_count == 1


async def test_trigger_report_disabled_under_dry_run(client, monkeypatch):
    """DRY_RUN 禁用时 /trigger-report 短路且不命中生成/发送函数"""
    import report_generator
    import delivery_store
    gen = AsyncMock(return_value="R")
    send = AsyncMock(return_value=[])
    pending = AsyncMock(return_value=1)
    monkeypatch.setattr(report_generator, "generate_daily_report", gen)
    monkeypatch.setattr(whatsapp_bot, "send_report_to_all", send)
    monkeypatch.setattr(delivery_store, "pending_deliveries_for", pending)
    monkeypatch.setattr(config, "DRY_RUN", True)
    async with client:
        resp = await client.post("/admin/trigger-report", headers={"Authorization": "Bearer test-admin"})
        assert resp.status_code == 200
        assert resp.json() == {"status": "dry_run", "notes": "manual report trigger disabled while DRY_RUN is active"}
    assert gen.call_count == 0 and send.call_count == 0 and pending.call_count == 0


async def test_trigger_report_runs_outside_dry_run(client, monkeypatch):
    """DRY_RUN 关闭时 /trigger-report 实际触发生成并返回状态"""
    import report_generator
    import delivery_store
    gen = AsyncMock(return_value="R")
    send = AsyncMock(return_value=[])
    pending = AsyncMock(return_value=0)
    monkeypatch.setattr(report_generator, "generate_daily_report", gen)
    monkeypatch.setattr(whatsapp_bot, "send_report_to_all", send)
    monkeypatch.setattr(delivery_store, "pending_deliveries_for", pending)
    monkeypatch.setattr(config, "DRY_RUN", False)
    async with client:
        resp = await client.post("/admin/trigger-report", headers={"Authorization": "Bearer test-admin"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
        assert resp.json()["date"].startswith("202")
    assert gen.call_count == 1 and send.call_count == 1


async def test_trigger_weekly_disabled_under_dry_run(client, monkeypatch):
    """DRY_RUN 禁用时 /trigger-weekly 短路且不命中生成/发送函数"""
    import report_generator
    gen = AsyncMock(return_value="W")
    monkeypatch.setattr(report_generator, "generate_weekly_report", gen)
    async with client:
        resp = await client.post("/admin/trigger-weekly", headers={"Authorization": "Bearer test-admin"})
        assert resp.status_code == 200
        assert resp.json() == {"status": "dry_run", "notes": "manual report trigger disabled while DRY_RUN is active"}
    assert gen.call_count == 0


async def test_trigger_weekly_runs_outside_dry_run(client, monkeypatch):
    """DRY_RUN 关闭时 /trigger-weekly 实际触发生成并返回状态"""
    import report_generator
    import delivery_store
    gen = AsyncMock(return_value="W")
    send = AsyncMock(return_value=[])
    pending = AsyncMock(return_value=0)
    monkeypatch.setattr(report_generator, "generate_weekly_report", gen)
    monkeypatch.setattr(whatsapp_bot, "send_report_to_all", send)
    monkeypatch.setattr(delivery_store, "pending_deliveries_for", pending)
    monkeypatch.setattr(config, "DRY_RUN", False)
    async with client:
        resp = await client.post("/admin/trigger-weekly", headers={"Authorization": "Bearer test-admin"})
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
    assert gen.call_count == 1 and send.call_count == 1


async def test_send_message_disabled_under_dry_run(client, monkeypatch):
    """DRY_RUN 禁用时 /send-message 短路且不命中 send_text_message"""
    monkeypatch.setattr(whatsapp_bot, "send_text_message", AsyncMock(return_value=(False, "")))
    async with client:
        resp = await client.post(
            "/admin/send-message",
            headers={"Authorization": "Bearer test-admin"},
            params={"phone": "1", "message": "hi"},
        )
        assert resp.status_code == 200
        assert resp.json() == {"status": "dry_run", "notes": "message send disabled while DRY_RUN is active"}
    assert whatsapp_bot.send_text_message.call_count == 0


async def test_send_message_runs_outside_dry_run(client, monkeypatch):
    """DRY_RUN 关闭时 /send-message 实际走 send_text_message"""
    monkeypatch.setattr(application, "send_text_message", AsyncMock(return_value=(True, "")))
    monkeypatch.setattr(config, "DRY_RUN", False)
    async with client:
        resp = await client.post(
            "/admin/send-message",
            headers={"Authorization": "Bearer test-admin"},
            params={"phone": "1", "message": "hi"},
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"
    assert application.send_text_message.call_count == 1
