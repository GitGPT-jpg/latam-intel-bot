import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import database
import report_generator as generator
from config import config
from report_store import get_report_bundle


@pytest.fixture
async def report_env(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "generator.db"))
    await database.init_db()
    monkeypatch.setattr(config, "DRY_RUN", True)
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", "")
    monkeypatch.setattr(generator, "llm_client", None)
    return monkeypatch


def news():
    return [
        {
            "title": "巴西示例政策发布",
            "description": "测试材料：官方宣布示例政策，本文不是真实新闻。",
            "source": "Example publisher",
            "url": "https://example.com/policy",
            "published_at": datetime.now(timezone.utc).isoformat(),
            "topic": "china_policy",
            "country": "Brazil",
        }
    ]


def valid_output(report_date="2026-12-04"):
    return json.dumps(
        {
            "report_date": report_date,
            "executive_summary": "测试摘要，不是真实日报。",
            "overall_risk": "MEDIUM",
            "stories": [
                {
                    "title": "示例政策",
                    "topic": "china_policy",
                    "country": "Brazil",
                    "facts": ["发布示例政策。"],
                    "analysis": "仍需人工核对影响。",
                    "why_it_matters": "示例行业需要关注实施细则。",
                    "risk": "MEDIUM",
                    "confidence": "single_source",
                    "source_ids": ["S001"],
                }
            ],
        }
    )


def fake_client(raw, finish_reason="stop"):
    response = SimpleNamespace(
        choices=[
            SimpleNamespace(finish_reason=finish_reason, message=SimpleNamespace(content=raw))
        ],
        usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50, total_tokens=150),
    )
    call = AsyncMock(return_value=response)
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=call))), call


async def test_no_data_never_calls_model(report_env):
    report_env.setattr(generator, "get_recent_news", AsyncMock(return_value=[]))
    report_env.setattr(
        generator, "get_llm_client", lambda: pytest.fail("No-data must not consume a model")
    )
    content = await generator.generate_daily_report("2026-12-04")
    bundle = await get_report_bundle()
    assert bundle["risk_level"] == "UNKNOWN"
    assert bundle["quality"]["mode"] == "no_data"
    assert bundle["briefing"]["stories"] == []
    assert content.strip()


async def test_dry_run_never_consumes_model_even_with_key(report_env):
    report_env.setattr(config, "DEEPSEEK_API_KEY", "test-only-key")
    report_env.setattr(generator, "get_recent_news", AsyncMock(return_value=news()))
    report_env.setattr(
        generator, "get_llm_client", lambda: pytest.fail("Dry-run must not consume a model")
    )
    await generator.generate_daily_report("2026-12-04")
    bundle = await get_report_bundle()
    assert bundle["quality"]["mode"] == "extractive"
    assert bundle["risk_level"] == "UNKNOWN"
    assert bundle["quality"]["human_verified"] is False
    assert bundle["quality"]["usage"] == {}


async def test_valid_model_output_is_bound_to_evidence(report_env):
    report_env.setattr(config, "DRY_RUN", False)
    report_env.setattr(config, "DEEPSEEK_API_KEY", "test-only-key")
    report_env.setattr(generator, "get_recent_news", AsyncMock(return_value=news()))
    client, call = fake_client(valid_output())
    report_env.setattr(generator, "llm_client", client)
    content = await generator.generate_daily_report("2026-12-04")
    bundle = await get_report_bundle()
    assert bundle["risk_level"] == "MEDIUM"
    assert bundle["quality"]["mode"] == "model"
    assert bundle["quality"]["usage"]["total_tokens"] == 150
    assert "https://example.com/policy" in content
    assert call.call_args.kwargs["response_format"] == {"type": "json_object"}
    assert "test-only-key" not in json.dumps(bundle)


@pytest.mark.parametrize(
    "raw,finish_reason",
    [
        ("", "stop"),
        ("not json", "stop"),
        (valid_output().replace("S001", "S999"), "stop"),
        (valid_output(), "length"),
        (valid_output("2025-01-01"), "stop"),
    ],
)
async def test_invalid_output_falls_back_without_fake_low_risk(report_env, raw, finish_reason):
    report_env.setattr(config, "DRY_RUN", False)
    report_env.setattr(config, "DEEPSEEK_API_KEY", "test-only-key")
    report_env.setattr(generator, "get_recent_news", AsyncMock(return_value=news()))
    client, _ = fake_client(raw, finish_reason)
    report_env.setattr(generator, "llm_client", client)
    await generator.generate_daily_report("2026-12-04")
    bundle = await get_report_bundle()
    assert bundle["risk_level"] == "UNKNOWN"
    assert bundle["quality"]["mode"] == "extractive"
    assert bundle["quality"]["fallback_reason"] == "validation_failed"


async def test_model_timeout_is_not_logged_as_secret(report_env, caplog):
    report_env.setattr(config, "DRY_RUN", False)
    report_env.setattr(config, "DEEPSEEK_API_KEY", "test-only-key")
    report_env.setattr(generator, "get_recent_news", AsyncMock(return_value=news()))
    client, call = fake_client("")
    call.side_effect = TimeoutError("secret-response-fragment")
    report_env.setattr(generator, "llm_client", client)
    await generator.generate_daily_report("2026-12-04")
    assert "secret-response-fragment" not in caplog.text
    assert (await get_report_bundle())["quality"]["mode"] == "extractive"


async def test_future_date_is_rejected_before_database_or_model(report_env):
    with pytest.raises(ValueError, match="future"):
        await generator.generate_daily_report("2099-01-01")


async def test_historical_window_uses_requested_local_date(report_env):
    mock = AsyncMock(return_value=[])
    report_env.setattr(generator, "get_recent_news", mock)
    await generator.generate_daily_report("2025-01-03")
    as_of = mock.call_args.kwargs["as_of"]
    assert as_of.isoformat() == "2025-01-04T00:00:00+08:00"
    bundle = await get_report_bundle()
    assert bundle["quality"]["window_end"] == "2025-01-03T16:00:00+00:00"


async def test_weekly_dry_run_uses_full_reports_and_correct_window(report_env):
    mock = AsyncMock(
        return_value=[
            {"report_date": "2026-12-03", "summary": "short", "content": "complete evidence"}
        ]
    )
    report_env.setattr(generator, "get_recent_daily_reports", mock)
    report_env.setattr(
        generator, "get_llm_client", lambda: pytest.fail("Dry-run weekly must not use model")
    )
    content = await generator.generate_weekly_report()
    assert "complete evidence" in content
    assert mock.call_args.kwargs["end_date"]
