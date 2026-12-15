"""One stored edition, independent delivery paths for the two providers."""

import asyncio
import logging

from config import config

logger = logging.getLogger(__name__)


async def dispatch_daily(report_date: str, content: str) -> dict:
    if config.DRY_RUN:
        return {"status": "dry_run"}
    from delivery_store import pending_deliveries_for
    from whatsapp_bot import send_report_to_all
    from weixin.runtime import push_daily

    whatsapp, weixin = await asyncio.gather(
        send_report_to_all(content, "日报", report_date=report_date),
        push_daily(report_date),
        return_exceptions=True,
    )
    result = {"status": "ok", "date": report_date}
    for key, value in (("sent", whatsapp), ("weixin", weixin)):
        if isinstance(value, BaseException):
            logger.error("Daily dispatch %s failed (%s)", key, type(value).__name__)
            result[key] = {"error": "dispatch_failed"}
            result["status"] = "partial"
        else:
            result[key] = value
            if isinstance(value, dict) and any(
                value.get(k) for k in ("failed", "uncertain", "rejected")
            ):
                result["status"] = "partial"
    result["pending"] = await pending_deliveries_for("日报", report_date)
    return result
