"""Chat handler DRY_RUN gate.

`handle_incoming_message` previously ran LLM inference + DB save unconditionally,
even in dry-run mode. Now short-circuits at the top when DRY_RUN is active, so
incoming WhatsApp messages produce zero side effects in dry-run.
"""
from unittest.mock import AsyncMock, MagicMock

from config import config
from whatsapp_bot import handle_incoming_message
import whatsapp_bot as wb


async def test_handle_incoming_message_skipped_under_dry_run(monkeypatch):
    """DRY_RUN 时 handle_incoming_message 不触发任何副作用（LLM/DB/send）"""
    sent = AsyncMock(return_value=(True, ""))
    latest = AsyncMock(return_value={"report_date": "2026-12-04", "content": "R"})
    history = AsyncMock(return_value=[])
    llm = MagicMock()
    llm.chat.completions.create.return_value.choices[0].message.content = "回复"

    monkeypatch.setattr(wb, "save_conversation", AsyncMock(return_value=None))
    monkeypatch.setattr(wb, "get_latest_daily_report", latest)
    monkeypatch.setattr(wb, "get_conversation_history", history)
    monkeypatch.setattr(wb, "get_llm_client", lambda: llm)
    monkeypatch.setattr(wb, "send_text_message", sent)
    monkeypatch.setattr(config, "DRY_RUN", True)

    await handle_incoming_message("1234567890", "你好")

    assert wb.save_conversation.call_count == 0
    assert latest.call_count == 0
    assert history.call_count == 0
    assert llm.call_count == 0
    assert sent.call_count == 0


async def test_handle_incoming_message_runs_outside_dry_run(monkeypatch):
    """关闭 DRY_RUN 时 handle_incoming_message 完整跑通（LLM + save + send）"""
    sent = AsyncMock(return_value=(True, ""))
    latest = AsyncMock(return_value={"report_date": "2026-12-04", "content": "R"})
    history = AsyncMock(return_value=[])
    llm = MagicMock()
    llm.chat.completions.create.return_value.choices[0].message.content = "回复"

    monkeypatch.setattr(wb, "save_conversation", AsyncMock(return_value=None))
    monkeypatch.setattr(wb, "get_latest_daily_report", latest)
    monkeypatch.setattr(wb, "get_conversation_history", history)
    monkeypatch.setattr(wb, "get_llm_client", lambda: llm)
    monkeypatch.setattr(wb, "send_text_message", sent)
    monkeypatch.setattr(config, "DRY_RUN", False)

    await handle_incoming_message("1234567890", "你好")

    assert wb.save_conversation.call_count == 2  # user + assistant
    assert latest.call_count == 1
    assert history.call_count == 1
    assert llm.chat.completions.create.call_count == 1
    assert sent.call_count == 1