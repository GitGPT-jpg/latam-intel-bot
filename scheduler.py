"""
定时任务模块 - APScheduler 管理日报、周报、采集的定时执行
"""
import logging
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
import pytz
from config import config
from whatsapp_bot import effective_run

logger = logging.getLogger(__name__)

scheduler = AsyncIOScheduler(timezone=pytz.timezone(config.TIMEZONE))


async def _job_collect_news():
    """定时采集新闻任务"""
    logger.info("⏰ Scheduled job: collect_news started")
    try:
        if not effective_run():
            logger.info("Dry run: scheduled job 'collect_news' skipped (DRY_RUN)")
            return
        from collector import collect_all_topics
        saved = await collect_all_topics()
        logger.info("⏰ collect_news done: %d new items", saved)
    except Exception as e:
        logger.error("⏰ collect_news failed: %s", e)


async def _job_daily_report():
    """定时日报生成并推送任务"""
    logger.info("⏰ Scheduled job: daily_report started")
    try:
        if not effective_run():
            logger.info("Dry run: scheduled job 'daily_report' skipped (DRY_RUN)")
            return
        from report_generator import generate_daily_report
        from whatsapp_bot import send_report_to_all
        from delivery_store import pending_deliveries_for
        import pytz
        from datetime import datetime

        tz = pytz.timezone(config.TIMEZONE)
        report_date = datetime.now(tz).strftime("%Y-%m-%d")

        report_content = await generate_daily_report(report_date)
        results = await send_report_to_all(report_content, "日报")
        pending = await pending_deliveries_for("日报", report_date)
        if pending == 0:
            logger.info("日报 %s delivered to all recipients", report_date)
        logger.info("⏰ daily_report done: %s, sent %s", report_date, results)
    except Exception as e:
        logger.error("⏰ daily_report failed: %s", e)


async def _job_weekly_report():
    """定时周报生成并推送任务"""
    logger.info("⏰ Scheduled job: weekly_report started")
    try:
        if not effective_run():
            logger.info("Dry run: scheduled job 'weekly_report' skipped (DRY_RUN)")
            return
        from report_generator import generate_weekly_report
        from whatsapp_bot import send_report_to_all
        from delivery_store import pending_deliveries_for
        import pytz
        from datetime import datetime, timedelta

        tz = pytz.timezone(config.TIMEZONE)
        today = datetime.now(tz).date()
        week_start = (today - timedelta(days=6)).strftime("%Y-%m-%d")

        report_content = await generate_weekly_report()
        results = await send_report_to_all(report_content, "周报")
        pending = await pending_deliveries_for("周报", week_start)
        if pending == 0:
            logger.info("周报 %s delivered to all recipients", week_start)
        logger.info("⏰ weekly_report done, sent %s", results)
    except Exception as e:
        logger.error("⏰ weekly_report failed: %s", e)


async def _job_weekly_cleanup_and_report():
    """每周一 06:00 北京时间：先发周报，再清理7天前旧数据"""
    logger.info("⏰ Scheduled job: weekly_cleanup_and_report started")
    try:
        if not effective_run():
            logger.info("Dry run: scheduled job 'weekly_cleanup_and_report' skipped (DRY_RUN)")
            return
        from report_generator import generate_weekly_report
        from whatsapp_bot import send_report_to_all
        from delivery_store import pending_deliveries_for
        from database import cleanup_old_news, get_news_stats
        import pytz
        from datetime import datetime, timedelta

        tz = pytz.timezone(config.TIMEZONE)
        today = datetime.now(tz).date()
        week_start = (today - timedelta(days=6)).strftime("%Y-%m-%d")
        # 生成周报（在清理前，确保数据完整）
        report_content = await generate_weekly_report()
        results = await send_report_to_all(report_content, "周报")
        pending = await pending_deliveries_for("周报", week_start)
        if pending == 0:
            logger.info("周报 %s delivered to all recipients", week_start)
        logger.info("⏰ weekly_report done, sent %s", results)

        # 清理7天前旧数据
        deleted = await cleanup_old_news(days=7)
        stats = await get_news_stats()
        logger.info(
            "⏰ weekly_cleanup done: deleted %d old items, DB now has %d items (%s ~ %s)",
            deleted, stats["total"], stats["oldest"], stats["newest"]
        )
    except Exception as e:
        logger.error("⏰ weekly_cleanup_and_report failed: %s", e, exc_info=True)

def start_scheduler():
    """启动所有定时任务"""
    if not config.SCHEDULER_ENABLED or scheduler.running:
        return
    tz = pytz.timezone(config.TIMEZONE)

    # 每6小时采集一次新闻（00:00 / 06:00 / 12:00 / 18:00）
    scheduler.add_job(
        _job_collect_news,
        CronTrigger(hour="0,6,12,18", minute=0, timezone=tz),
        id="collect_news",
        name="新闻采集",
        replace_existing=True,
        misfire_grace_time=300,
    )

    # 每天指定时间推送日报（默认 08:00 北京时间）
    scheduler.add_job(
        _job_daily_report,
        CronTrigger(
            hour=config.DAILY_REPORT_HOUR,
            minute=config.DAILY_REPORT_MINUTE,
            timezone=tz,
        ),
        id="daily_report",
        name="拉美资讯日报",
        replace_existing=True,
        misfire_grace_time=600,
    )

    # 每周一 06:00 北京时间：推送周报 + 清理7天前旧数据
    scheduler.add_job(
        _job_weekly_cleanup_and_report,
        CronTrigger(day_of_week="mon", hour=6, minute=0, timezone=tz),
        id="weekly_report",
        name="周报+数据库清理",
        replace_existing=True,
        misfire_grace_time=600,
    )

    scheduler.start()
    logger.info(
        "Scheduler started. Daily report at %02d:%02d %s. Weekly report: Monday 06:00.",
        config.DAILY_REPORT_HOUR,
        config.DAILY_REPORT_MINUTE,
        config.TIMEZONE,
    )


def stop_scheduler():
    """停止定时任务"""
    if scheduler.running:
        scheduler.shutdown(wait=False)
        logger.info("Scheduler stopped.")
