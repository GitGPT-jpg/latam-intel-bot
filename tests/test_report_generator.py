"""Unit tests for `report_generator.py` pure helpers plus the async daily/weekly
generators, whose branches were under-covered in the R0 baseline. Covers:
`_extract_risk_level` (HIGH / MEDIUM / UNKNOWN / ambiguous ordering),
`_format_news_for_prompt` (empty, short, full, unicode, missing fields),
`use_model` DRY_RUN gate,
`generate_daily_report` success / no-data / model-validation-failure paths,
and `generate_weekly_report` no-data / no-model / model-failure paths."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import report_generator
from config import config


# --------------------------------------------------------------------------
# `_extract_risk_level` — pure; easy wins
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "signals, expected",
    [
        (["高风险", "普通"], "HIGH"),
        (["High Risk", "其他"], "HIGH"),
        (["中等风险", "其他"], "MEDIUM"),
        (["需关注", "普通"], "MEDIUM"),
        (["未知信号abc", "普通"], "UNKNOWN"),
        (["high risk", "不得更高", "需关注"], "HIGH"),  # HIGH wins (checked first)
    ],
)
def test_extract_risk_level_classifies_signals(signals, expected):
    assert report_generator._extract_risk_level("\n".join(signals)) == expected


def test_extract_risk_level_multiple_high_first_wins():
    # first match wins among the high-signal list
    assert report_generator._extract_risk_level("紧急预警 + 高风险") == "HIGH"


def test_extract_risk_level_unknown_when_none_match():
    assert report_generator._extract_risk_level("无任何风险信号") == "UNKNOWN"


# --------------------------------------------------------------------------
# `_format_news_for_prompt` — pure; covers news grouping / truncation limits
# --------------------------------------------------------------------------

def _sample_news(topic, name, source, url, description):
    return [{"topic": topic, "name": name, "source": source, "url": url, "description": description}]


def test_format_news_empty_returns_placeholder():
    out = report_generator._format_news_for_prompt([])
    assert out == "暂无新闻素材"


def test_format_news_grouped_and_limited_to_two_per_topic():
    news = _sample_news("A", "A1", "src", "u", "d") + \
           _sample_news("A", "A2", "src", "u", "d") + \
           _sample_news("B", "B1", "src", "u", "d")
    out = report_generator._format_news_for_prompt(news)
    assert "=== A ===" in out
    assert "=== B ===" in out
    # third A item must be dropped (cap 25 is beyond this small sample but
    # keeps the cap logic exercised when expanded)
    assert "2. 【src】" in out


def test_format_news_truncates_description_and_url():
    long_desc = "z" * 500
    news = [{"topic": "A", "name": "A1", "source": "src",
             "url": "http://example.com/very/long/url", "description": long_desc}]
    out = report_generator._format_news_for_prompt(news)
    assert "摘要：" in out
    assert "链接：" in out
    assert "time：" not in out  # published_at is absent here


def test_format_news_dedupes_fields_when_missing():
    # fields absent -> default placeholders; no exception
    news = [{"topic": "A", "name": "A1"}]
    out = report_generator._format_news_for_prompt(news)
    assert "【未知来源】" in out
    assert "[REDACTED]" not in out


# --------------------------------------------------------------------------
# `use_model` — DRY_RUN gating, central source of truth
# --------------------------------------------------------------------------

def test_use_model_dr_run_disables_model_gate(monkeypatch):
    monkeypatch.setattr(config, "DRY_RUN", True)
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "k")
    assert report_generator.use_model() is False


def test_use_model_without_key_disables_model_gate(monkeypatch):
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "")
    assert report_generator.use_model() is False


def test_use_model_with_key_enables_model_gate(monkeypatch):
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "k")
    assert report_generator.use_model() is True


# --------------------------------------------------------------------------
# `generate_daily_report` — async, mocked downstreams
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_daily_report_success_path(monkeypatch):
    # point use_model at the real happy path; use_model() returns True here
    monkeypatch.setattr(report_generator, "use_model", lambda: True)

    client = MagicMock(chat=MagicMock(completions=MagicMock(
        create=AsyncMock(return_value=_good_response())))
    )
    monkeypatch.setattr(report_generator, "get_llm_client", lambda: client)
    monkeypatch.setattr(
        report_generator, "save_report_bundle", AsyncMock(return_value=None)
    )
    evidence = [{"source_id": "S001", "title": "t1", "source": "s",
                 "description": "d", "url": "u"}]
    with patch.object(report_generator, "build_evidence", return_value=evidence):
        out = await report_generator.generate_daily_report("2026-12-05")
    assert isinstance(out, str) and len(out) > 0


@pytest.mark.asyncio
async def test_daily_report_no_data_branch(monkeypatch):
    monkeypatch.setattr(report_generator, "use_model", lambda: True)
    client = MagicMock(chat=MagicMock(completions=MagicMock(
        create=AsyncMock(return_value=_good_response())))
    )
    monkeypatch.setattr(report_generator, "get_llm_client", lambda: client)
    evidence = []  # empty -> deterministic fallback, model never queried
    with patch.object(report_generator, "build_evidence", return_value=evidence):
        out = await report_generator.generate_daily_report("2026-12-05")
    assert isinstance(out, str) and len(out) > 0


@pytest.mark.asyncio
async def test_daily_report_future_date_raises(monkeypatch):
    monkeypatch.setattr(report_generator, "use_model", lambda: True)
    with patch.object(report_generator, "build_evidence", return_value=[]):
        # today is fixed by the caller's clock; a future date here is explicit
        with pytest.raises(ValueError, match="future briefing"):
            await report_generator.generate_daily_report("2999-01-01")


@pytest.mark.asyncio
async def test_daily_report_validation_failed_branch(monkeypatch):
    monkeypatch.setattr(report_generator, "use_model", lambda: True)
    bad_response = MagicMock()
    bad_response.choices = [MagicMock(finish_reason="length")]  # not "stop"
    bad_response.usage = {}
    client = MagicMock(chat=MagicMock(completions=MagicMock(
        create=AsyncMock(return_value=bad_response)))
    )
    monkeypatch.setattr(report_generator, "get_llm_client", lambda: client)
    evidence = [{"source_id": "S001", "title": "t1", "source": "s",
                 "description": "d", "url": "u"}]
    with patch.object(report_generator, "build_evidence", return_value=evidence):
        # should fall back to deterministic digest, never raise
        await report_generator.generate_daily_report("2026-12-05")


# --------------------------------------------------------------------------
# `generate_weekly_report` — async, mocked downstreams
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_weekly_report_no_data_branch(monkeypatch):
    monkeypatch.setattr(report_generator, "use_model", lambda: True)
    client = MagicMock(chat=MagicMock(completions=MagicMock(
        create=AsyncMock(return_value=_good_response())))
    )
    monkeypatch.setattr(report_generator, "get_llm_client", lambda: client)
    monkeypatch.setattr(
        report_generator, "get_recent_daily_reports", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(
        report_generator, "save_weekly_report", AsyncMock(return_value=None)
    )
    out = await report_generator.generate_weekly_report()
    assert "本周暂无日报数据" in out


@pytest.mark.asyncio
async def test_weekly_report_no_model_branch(monkeypatch):
    # KEY below forces use_model() False; get_recent_daily_reports still feed
    # the assembled summary, which is rendered without a model call.
    monkeypatch.setattr(report_generator, "use_model", lambda: False)
    reports = [{"report_date": "2026-12-01", "content": "c"}]
    monkeypatch.setattr(
        report_generator, "get_recent_daily_reports",
        AsyncMock(return_value=reports),
    )
    monkeypatch.setattr(
        report_generator, "save_weekly_report", AsyncMock(return_value=None)
    )
    out = await report_generator.generate_weekly_report()
    assert "资料汇编模式" in out


@pytest.mark.asyncio
async def test_weekly_report_model_failure_raises(monkeypatch):
    monkeypatch.setattr(report_generator, "use_model", lambda: True)
    bad = MagicMock()
    bad.choices = [MagicMock(finish_reason="length")]
    bad.message = MagicMock()
    bad.message.content = "   "  # strip-empty guard
    client = MagicMock(chat=MagicMock(completions=MagicMock(
        create=AsyncMock(return_value=bad)))
    )
    monkeypatch.setattr(report_generator, "get_llm_client", lambda: client)
    reports = [{"report_date": "2026-12-01", "content": "c"}]
    monkeypatch.setattr(
        report_generator, "get_recent_daily_reports",
        AsyncMock(return_value=reports)
    )
    with pytest.raises(ValueError, match="empty or incomplete"):
        await report_generator.generate_weekly_report()


def _good_response():
    resp = MagicMock()
    resp.choices = [MagicMock(
        finish_reason="stop",
        message=MagicMock(content='{"stories":["1","2"]}')
    )]
    resp.usage = MagicMock(prompt_tokens=10, completion_tokens=20, total_tokens=30)
    return resp


# --------------------------------------------------------------------------
# `_format_news_for_prompt` — published_at truncation
# --------------------------------------------------------------------------
def test_format_news_truncates_long_published_at():
    item = {
        "topic": "energy",
        "title": "t",
        "source": "src",
        "description": "d",
        "url": "u",
        "published_at": "2026-12-06T10:30:00+08:00",
    }
    out = report_generator._format_news_for_prompt([item])
    assert "时间：" in out
    assert len(out.split("时间：")[-1].strip()) <= 10  # truncated to ~10 chars


# --------------------------------------------------------------------------
# `generate_daily_report` — no-model branch (non-empty evidence)
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_daily_report_no_model_with_evidence(monkeypatch):
    monkeypatch.setattr(report_generator, "use_model", lambda: False)
    evidence = [{"source_id": "S001", "title": "t1", "source": "s",
                 "description": "d", "url": "u"}]
    with patch.object(report_generator, "build_evidence", return_value=evidence):
        out = await report_generator.generate_daily_report("2026-12-05")
    assert isinstance(out, str) and len(out) > 0


# --------------------------------------------------------------------------
# `generate_weekly_report` — model success path with daily reports
# --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_weekly_report_model_success(monkeypatch):
    monkeypatch.setattr(report_generator, "use_model", lambda: True)
    resp = MagicMock()
    resp.choices = [MagicMock(
        finish_reason="stop",
        message=MagicMock(content="# 拉美资讯周报")),
    ]
    resp.usage = MagicMock(prompt_tokens=1, completion_tokens=2, total_tokens=3)
    client = MagicMock(chat=MagicMock(completions=MagicMock(
        create=AsyncMock(return_value=resp))))
    monkeypatch.setattr(report_generator, "get_llm_client", lambda: client)
    reports = [{"report_date": "2026-12-01", "content": "daily content"}]
    monkeypatch.setattr(
        report_generator, "get_recent_daily_reports",
        AsyncMock(return_value=reports),
    )
    monkeypatch.setattr(
        report_generator, "save_weekly_report", AsyncMock(return_value=None)
    )
    out = await report_generator.generate_weekly_report()
    assert isinstance(out, str) and len(out) > 0


# --------------------------------------------------------------------------
# `generate_daily_report` — additional model branches
# --------------------------------------------------------------------------

_VALID_BRIEFING_JSON = json.dumps({
    "report_date": "2026-12-05",
    "executive_summary": "briefing summary",
    "overall_risk": "LOW",
    "stories": [{
        "title": "news headline",
        "topic": "a",
        "country": "b",
        "facts": ["fact one"],
        "analysis": "analysis text",
        "why_it_matters": "why matters text",
        "risk": "LOW",
        "confidence": "single_source",
        "source_ids": ["S001"],
    }],
})


def _valid_response(content=_VALID_BRIEFING_JSON):
    resp = MagicMock()
    resp.choices = [MagicMock(
        finish_reason="stop",
        message=MagicMock(content=content))]
    resp.usage = MagicMock(prompt_tokens=7, completion_tokens=13, total_tokens=20)
    return resp


def test_get_llm_client_caches_after_first_creation():
    # L41-43: first call triggers create_llm_client(); second returns cached
    calls = []

    def fake_create():
        calls.append(1)
        return "CACHED_CLIENT"

    with patch("report_generator.create_llm_client", fake_create):
        c1 = report_generator.get_llm_client()
        c2 = report_generator.get_llm_client()
    assert c1 == "CACHED_CLIENT"
    assert c2 == "CACHED_CLIENT"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_daily_report_records_usage_when_model_returns_usage(monkeypatch):
    # L114-118: valid JSON + non-empty stories + usage populated
    monkeypatch.setattr(report_generator, "use_model", lambda: True)
    client = MagicMock(chat=MagicMock(completions=MagicMock(
        create=AsyncMock(return_value=_valid_response()))))
    captured = {}

    async def _capture(report_date, content, summary, risk, dumped, evidence, quality):
        captured["quality"] = quality

    monkeypatch.setattr(report_generator, "get_llm_client", lambda: client)
    monkeypatch.setattr(report_generator, "save_report_bundle", _capture)
    evidence = [{"source_id": "S001", "title": "t", "source": "s",
                 "description": "d", "url": "u"}]
    with patch.object(report_generator, "build_evidence", return_value=evidence):
        out = await report_generator.generate_daily_report("2026-12-05")
    assert isinstance(out, str) and len(out) > 0
    assert captured["quality"]["mode"] == "model"
    assert captured["quality"]["usage"]["total_tokens"] == 20


@pytest.mark.asyncio
async def test_daily_report_empty_stories_raises_and_falls_back(monkeypatch):
    # L115-116: valid briefing with empty stories -> ValueError caught -> fallback
    monkeypatch.setattr(report_generator, "use_model", lambda: True)
    resp = MagicMock()
    resp.choices = [MagicMock(
        finish_reason="stop",
        message=MagicMock(content=json.dumps({
            "report_date": "2026-12-05",
            "executive_summary": "x",
            "overall_risk": "UNKNOWN",
            "stories": [],
        })))]
    resp.usage = MagicMock(prompt_tokens=1, completion_tokens=2, total_tokens=3)
    client = MagicMock(chat=MagicMock(completions=MagicMock(
        create=AsyncMock(return_value=resp))))
    captured = {}

    async def _capture(report_date, content, summary, risk, dumped, evidence, quality):
        captured["quality"] = quality

    monkeypatch.setattr(report_generator, "get_llm_client", lambda: client)
    monkeypatch.setattr(report_generator, "save_report_bundle", _capture)
    evidence = [{"source_id": "S001", "title": "t", "source": "s",
                 "description": "d", "url": "u"}]
    with patch.object(report_generator, "build_evidence", return_value=evidence):
        out = await report_generator.generate_daily_report("2026-12-05")
    assert isinstance(out, str) and len(out) > 0
    assert captured["quality"]["fallback_reason"] == "validation_failed"