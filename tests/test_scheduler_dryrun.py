"""Scheduler jobs must honor DRY_RUN gate.

Every scheduled job (collect / daily / weekly / weekly+cleanup) short-circuits
when DRY_RUN is active and touches zero production-side effects. Outside dry-run
each job runs its full pipeline and invokes the real dependency functions.
"""
from unittest.mock import AsyncMock

import pytest

from config import config
from scheduler import (
    _job_collect_news,
    _job_daily_report,
    _job_weekly_report,
    _job_weekly_cleanup_and_report,
)


@pytest.mark.asyncio
async def test_job_collect_news_skipped_under_dry_run(monkeypatch):
    """DRY_RUN 时 collect_news 不调用 collect_all_topics"""
    import collector
    called = AsyncMock(return_value=0)
    monkeypatch.setattr(collector, "collect_all_topics", called)
    await _job_collect_news()
    assert called.call_count == 0


@pytest.mark.asyncio
async def test_job_collect_news_runs_without_dry_run(monkeypatch):
    """关闭 DRY_RUN 时 collect_news 实际调用 collect_all_topics"""
    import collector
    called = AsyncMock(return_value=7)
    monkeypatch.setattr(collector, "collect_all_topics", called)
    monkeypatch.setattr(config, "DRY_RUN", False)
    await _job_collect_news()
    assert called.call_count == 1


@pytest.mark.asyncio
async def test_job_daily_report_skipped_under_dry_run(monkeypatch):
    """DRY_RUN 时 daily_report 不调用生成/发送函数"""
    import report_generator
    gen = AsyncMock(return_value="R")
    send = AsyncMock(return_value=[])
    monkeypatch.setattr(report_generator, "generate_daily_report", gen)
    monkeypatch.setattr(config, "DRY_RUN", True)
    monkeypatch.setattr("whatsapp_bot.send_report_to_all", send)
    await _job_daily_report()
    assert gen.call_count == 0
    assert send.call_count == 0


@pytest.mark.asyncio
async def test_job_daily_report_runs_without_dry_run(monkeypatch):
    """关闭 DRY_RUN 时 daily_report 实际跑通全流程"""
    import report_generator
    gen = AsyncMock(return_value="R")
    send = AsyncMock(return_value=[])
    monkeypatch.setattr(report_generator, "generate_daily_report", gen)
    monkeypatch.setattr("whatsapp_bot.send_report_to_all", send)
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr("delivery_store.pending_deliveries_for", AsyncMock(return_value=0))
    await _job_daily_report()
    assert gen.call_count == 1
    assert send.call_count == 1


@pytest.mark.asyncio
async def test_job_weekly_report_skipped_under_dry_run(monkeypatch):
    """DRY_RUN 时 weekly_report 不调用生成/发送函数"""
    import report_generator
    gen = AsyncMock(return_value="W")
    send = AsyncMock(return_value=[])
    monkeypatch.setattr(report_generator, "generate_weekly_report", gen)
    monkeypatch.setattr(config, "DRY_RUN", True)
    monkeypatch.setattr("whatsapp_bot.send_report_to_all", send)
    await _job_weekly_report()
    assert gen.call_count == 0
    assert send.call_count == 0


@pytest.mark.asyncio
async def test_job_weekly_report_runs_without_dry_run(monkeypatch):
    """关闭 DRY_RUN 时 weekly_report 实际跑通全流程"""
    import report_generator
    gen = AsyncMock(return_value="W")
    send = AsyncMock(return_value=[])
    monkeypatch.setattr(report_generator, "generate_weekly_report", gen)
    monkeypatch.setattr("whatsapp_bot.send_report_to_all", send)
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr("delivery_store.pending_deliveries_for", AsyncMock(return_value=0))
    await _job_weekly_report()
    assert gen.call_count == 1
    assert send.call_count == 1


@pytest.mark.asyncio
async def test_job_weekly_cleanup_runs_skipped_under_dry_run(monkeypatch):
    """DRY_RUN 时 weekly_cleanup 不调用生成/发送/清理函数"""
    import report_generator
    gen = AsyncMock(return_value="W")
    send = AsyncMock(return_value=[])
    clean = AsyncMock(return_value=10)
    stats = AsyncMock(return_value={"total": 100})
    monkeypatch.setattr(report_generator, "generate_weekly_report", gen)
    monkeypatch.setattr("whatsapp_bot.send_report_to_all", send)
    monkeypatch.setattr("database.cleanup_old_news", clean)
    monkeypatch.setattr("database.get_news_stats", stats)
    monkeypatch.setattr(config, "DRY_RUN", True)
    await _job_weekly_cleanup_and_report()
    assert gen.call_count == 0
    assert send.call_count == 0
    assert clean.call_count == 0
    assert stats.call_count == 0


@pytest.mark.asyncio
async def test_job_weekly_cleanup_runs_without_dry_run(monkeypatch):
    """关闭 DRY_RUN 时 weekly_cleanup 实际跑通全流程"""
    import report_generator
    gen = AsyncMock(return_value="W")
    send = AsyncMock(return_value=[])
    clean = AsyncMock(return_value=10)
    stats = AsyncMock(return_value={"total": 100})
    monkeypatch.setattr(report_generator, "generate_weekly_report", gen)
    monkeypatch.setattr("whatsapp_bot.send_report_to_all", send)
    monkeypatch.setattr("delivery_store.pending_deliveries_for", AsyncMock(return_value=0))
    monkeypatch.setattr("database.cleanup_old_news", clean)
    monkeypatch.setattr("database.get_news_stats", stats)
    monkeypatch.setattr(config, "DRY_RUN", False)
    await _job_weekly_cleanup_and_report()
    assert gen.call_count == 1
    assert send.call_count == 1
    assert clean.call_count == 1
    assert stats.call_count == 1