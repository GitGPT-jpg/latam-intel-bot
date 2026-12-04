"""WhatsApp bot unit tests: dry-run gating, pure helpers, real-run path."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

import whatsapp_bot
from whatsapp_bot import effective_run, _split_message
from config import config


@pytest.fixture(autouse=True)
def _restore_dry_run(monkeypatch):
    """Ensure tests don't leak DRY_RUN state across modules."""
    yield
    config.DRY_RUN = True


# --------------------------------------------------------------------------- #
# _split_message (pure helper)
# --------------------------------------------------------------------------- #

def test_split_short_text_unchanged():
    assert _split_message("hi") == ["hi"]


def test_split_single_chunk_no_newline():
    text = "x" * 4000
    assert _split_message(text) == [text]


def test_split_preserves_paragraph_marker():
    text = "a" * 2000 + "\n\n" + "b" * 2000
    parts = _split_message(text, max_length=1000)
    assert len(parts) == 4
    assert parts[0] == "a" * 1000
    assert parts[1] == "a" * 1000
    assert parts[-1] == "b" * 1000


def test_split_hard_boundary_when_no_double_newline():
    text = "x" * 4000
    parts = _split_message(text, max_length=1000)
    assert len(parts) == 4
    assert all(len(p) <= 1000 for p in parts)


def test_split_strips_trailing_whitespace():
    text = "x" * 3000 + "  \n  "
    parts = _split_message(text, max_length=1000)
    assert all(not p.endswith(" ") for p in parts)


# --------------------------------------------------------------------------- #
# effective_run
# --------------------------------------------------------------------------- #

def test_effective_run_false_when_dry_run():
    config.DRY_RUN = True
    assert effective_run() is False


def test_effective_run_true_when_dry_run_off():
    config.DRY_RUN = False
    assert effective_run() is True


# --------------------------------------------------------------------------- #
# Real-run delivery path (DRY_RUN off, httpx mocked)
# --------------------------------------------------------------------------- #

class _FakeResponse:
    def __init__(self, status=200, msg_id="WA-1", msg_status="queued"):
        self.status_code = status
        self.content = b"WA-1"  # truthy -> response.json() is used
        self._body = {"messages": [{"id": msg_id, "message_status": msg_status}]}

    def json(self):
        return self._body


def _patch_httpx(monkeypatch, resp):
    async def fake_post(self, url, json=None, headers=None):
        assert url == whatsapp_bot.WHATSAPP_API_URL
        return resp

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)


def test_send_text_real_run(monkeypatch):
    config.DRY_RUN = False
    monkeypatch.setattr(config, "WHATSAPP_ACCESS_TOKEN", "tok")
    monkeypatch.setattr(config, "WHATSAPP_PHONE_NUMBER_ID", "12345")
    _patch_httpx(monkeypatch, _FakeResponse(status=200, msg_id="WA-1"))
    result = asyncio.run(whatsapp_bot.send_text_message("1", "hello"))
    assert result == (True, "WA-1")


def test_send_text_real_run_http_error(monkeypatch):
    config.DRY_RUN = False
    monkeypatch.setattr(config, "WHATSAPP_ACCESS_TOKEN", "tok")
    monkeypatch.setattr(config, "WHATSAPP_PHONE_NUMBER_ID", "12345")
    _patch_httpx(monkeypatch, _FakeResponse(status=401))
    result = asyncio.run(whatsapp_bot.send_text_message("1", "hello"))
    assert result == (False, "")


def test_send_text_real_run_network_failure(monkeypatch):
    config.DRY_RUN = False
    monkeypatch.setattr(config, "WHATSAPP_ACCESS_TOKEN", "tok")
    monkeypatch.setattr(config, "WHATSAPP_PHONE_NUMBER_ID", "12345")

    async def boom(self, url, json=None, headers=None):
        raise ConnectionError("boom")

    monkeypatch.setattr(httpx.AsyncClient, "post", boom)
    result = asyncio.run(whatsapp_bot.send_text_message("1", "hello"))
    assert result == (False, "")


def test_send_template_real_run(monkeypatch):
    config.DRY_RUN = False
    monkeypatch.setattr(config, "WHATSAPP_ACCESS_TOKEN", "tok")
    monkeypatch.setattr(config, "WHATSAPP_PHONE_NUMBER_ID", "12345")
    _patch_httpx(monkeypatch, _FakeResponse(status=200, msg_id="T-1"))
    result = asyncio.run(whatsapp_bot.send_template_message("1"))
    assert result == (True, "T-1")


def _patch_chat_side_effects(monkeypatch, llm_response=None, raise_exc=None):
    """Patch LLM, history, DB saves so handle_incoming_message runs cleanly.

    Args:
        llm_response: the object returned by ``create``; if None a successful
            ChatCompletion with one choice whose content is ``"ok"`` is returned.
        raise_exc: if given, the mock LLM call raises this exception to force the
            error-handling branch in ``handle_incoming_message``.
    """
    mock_llm = MagicMock()
    if raise_exc is not None:
        mock_llm.chat.completions.create = AsyncMock(side_effect=raise_exc)
    elif llm_response is not None:
        mock_llm.chat.completions.create = AsyncMock(return_value=llm_response)
    else:
        choice = MagicMock()
        choice.message.content = "ok"
        mock_llm.chat.completions.create = AsyncMock(return_value=MagicMock(choices=[choice]))
    monkeypatch.setattr(whatsapp_bot, "get_llm_client", lambda: mock_llm)
    monkeypatch.setattr(whatsapp_bot, "get_conversation_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(whatsapp_bot, "save_conversation", AsyncMock(return_value=None))
    monkeypatch.setattr(whatsapp_bot, "send_text_message", AsyncMock(return_value=(True, "")))


def test_chat_response_renders_system_template(monkeypatch):
    config.DRY_RUN = False
    _patch_chat_side_effects(monkeypatch)
    reply = asyncio.run(whatsapp_bot.handle_incoming_message("1", "what's the weather?"))
    assert isinstance(reply, str)
    assert reply.startswith("ok")


def test_chat_response_handles_incomplete_output(monkeypatch):
    config.DRY_RUN = False
    _patch_chat_side_effects(monkeypatch, raise_exc=RuntimeError("LLM exploded"))
    reply = asyncio.run(whatsapp_bot.handle_incoming_message("1", "weather"))
    assert reply == "⚠️ 系统暂时繁忙，请稍后再试。"