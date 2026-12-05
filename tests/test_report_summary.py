"""Unit tests for `_extract_report_summary` (pure) and `send_report_to_all`
(async). Covers the previously-uncovered branches in whatsapp_bot.py so that
the daily-brief push and summarization logic stay covered at the statement
boundary."""

from datetime import date
from unittest.mock import AsyncMock

import pytest

import whatsapp_bot
from config import config


def test_extract_summary_picks_keyword_and_first_bullet(monkeypatch):
    monkeypatch.setattr(whatsapp_bot, "_clean_for_template", lambda t: t)
    content = (
        "标题: 拉美资讯日报\n"
        "---\n"
        "要点速览\n"
        "• 要点一\n• 要点二\n"
        "\n---\n"
        "## 正文一\n"
        "正文内容\n"
    )
    out = whatsapp_bot._extract_report_summary(content, max_length=700)
    # snippet is sliced from the first bullet char
    assert out.startswith("•")
    assert "要点一" in out and "要点二" in out


def test_extract_summary_truncates_when_too_long(monkeypatch):
    monkeypatch.setattr(whatsapp_bot, "_clean_for_template", lambda t: t)
    bullets = "\n".join(f"- {i}" for i in range(200))
    content = "要点速览\n" + bullets + "\n---\n后文"
    out = whatsapp_bot._extract_report_summary(content, max_length=700)
    assert out.endswith("...")
    assert len(out) <= 700
    # bullet list gets truncated mid-way
    assert "- 99" in out or "- 100" in out


def test_extract_summary_falls_back_when_no_keyword(monkeypatch):
    monkeypatch.setattr(whatsapp_bot, "_clean_for_template", lambda t: t)
    content = "# 拉美资讯日报 2026-12-05\n\n正文前半部分内容\n\n## 正文二\n" \
              "更多正文内容继续扩展\n"
    out = whatsapp_bot._extract_report_summary(content, max_length=700)
    assert "正文前半部分" in out


def test_extract_summary_boundary_at_max_length(monkeypatch):
    monkeypatch.setattr(whatsapp_bot, "_clean_for_template", lambda t: t)
    # exactly max_length chars: no truncation, no ellipsis
    exact = "x" * 700
    out = whatsapp_bot._extract_report_summary(exact, max_length=700)
    assert out == "x" * 700
    # max_length-1: still fine, no ellipsis
    on_limit = "x" * 699
    out = whatsapp_bot._extract_report_summary(on_limit, max_length=700)
    assert out == on_limit


async def _forwarding_track(**kwargs):
    """Calls the wrapped send_func so send_template_message receives the real
    parameters and records its calls, mirroring production dispatch order."""
    send_func = kwargs.pop("send_func")
    return await send_func(**kwargs)





@pytest.mark.asyncio
async def test_send_report_to_all_happy_path(monkeypatch):
    targets = ["13800000001", "13800000002"]
    monkeypatch.setattr(config, "TARGET_PHONE_NUMBERS", targets)
    monkeypatch.setattr(whatsapp_bot, "send_template_message",
                        AsyncMock(return_value=(True, "ok", "mid")))
    monkeypatch.setattr(whatsapp_bot, "_track_send", _forwarding_track)

    result = await whatsapp_bot.send_report_to_all("内容", report_type="日报")
    assert result["success"] == 2
    assert result["failed"] == 0
    assert len(result["per_recipient"]) == 2
    assert all(p["status"] == "accepted" for p in result["per_recipient"])
    calls = whatsapp_bot.send_template_message.call_args_list
    assert len(calls) == 2
    first, _second = calls[0], calls[1]
    params_first = first.kwargs["parameters"]
    # today flows into the {{1}} parameter (asserted dynamically, like the
    # project convention, so the test does not couple to a particular day)
    assert params_first[0]["text"] == date.today().strftime("%Y-%m-%d")
    assert params_first[1]["text"] == whatsapp_bot._extract_report_summary("内容")


@pytest.mark.asyncio
async def test_send_report_to_all_partial_failure(monkeypatch):
    targets = ["13800000001", "13800000002"]
    monkeypatch.setattr(config, "TARGET_PHONE_NUMBERS", targets)
    monkeypatch.setattr(whatsapp_bot, "send_template_message",
                        AsyncMock(return_value=(True, "ok", "mid")))

    async def track(**kwargs):
        send_func = kwargs.pop("send_func")
        ok = kwargs["recipient"] == "13800000001"
        res = await send_func(**kwargs)
        return (ok, res[0], res[2])

    monkeypatch.setattr(whatsapp_bot, "_track_send", track)

    result = await whatsapp_bot.send_report_to_all("内容", report_type="日报")
    assert result["success"] == 1
    assert result["failed"] == 1
    statuses = sorted(p["status"] for p in result["per_recipient"])
    assert statuses == ["accepted", "failed"]


@pytest.mark.asyncio
async def test_send_report_to_all_empty_targets(monkeypatch):
    monkeypatch.setattr(config, "TARGET_PHONE_NUMBERS", [])
    monkeypatch.setattr(whatsapp_bot, "send_template_message", AsyncMock(return_value=(True, "ok", "mid")))
    result = await whatsapp_bot.send_report_to_all("内容", report_type="日报")
    # early-return on empty targets deliberately omits per_recipient
    assert result["success"] == 0
    assert result["failed"] == 0


@pytest.mark.asyncio
async def test_send_report_to_all_per_recipient_tracking(monkeypatch):
    targets = ["13800000001"]
    monkeypatch.setattr(config, "TARGET_PHONE_NUMBERS", targets)
    monkeypatch.setattr(whatsapp_bot, "send_template_message",
                        AsyncMock(return_value=(True, "ok", "mid")))
    monkeypatch.setattr(whatsapp_bot, "_track_send", _forwarding_track)
    await whatsapp_bot.send_report_to_all("内容", report_type="日报")
    recipients = [c.kwargs["recipient"] for c in
                  whatsapp_bot.send_template_message.call_args_list]
    assert recipients == ["13800000001"]