"""
FastAPI 主入口 - WhatsApp Webhook 处理
"""

import logging
import asyncio
import uuid
import hmac
import json
from contextlib import asynccontextmanager, suppress
from datetime import date
from pathlib import Path
from fastapi import APIRouter, Depends, FastAPI, Request, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from config import config
from database import init_db
from delivery_store import (
    init_delivery_store,
    enqueue_webhook,
    pending_webhooks,
    claim_webhook,
    finish_webhook,
    QueueFullError,
)
from whatsapp_bot import handle_incoming_message, send_text_message
from whatsapp_bot import effective_run as _effective_run
from scheduler import start_scheduler, stop_scheduler
from security import require_admin, verify_webhook_signature
from report_store import get_report_bundle, init_report_store, list_reports

logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)
_WEBHOOK_WORKER_TASK: asyncio.Task | None = None
_WEBHOOK_POLL_INTERVAL = 2.0
_WEBHOOK_PROCESSING_TIMEOUT = 30.0


async def _webhook_worker_loop():
    """Drain the durable webhook_inbox queue: claim → process → finish.

    Polls pending items every few seconds, promoting each to 'processing',
    running handle_incoming_message, then marking it completed or failed.
    Worker cancellations propagate immediately so lifespan shutdown is clean.
    """
    try:
        while True:
            batch = await pending_webhooks(limit=config.WEBHOOK_MAX_TASKS)
            for item in batch:
                msg_id = item["message_id"]
                if not await claim_webhook(msg_id):
                    continue
                try:
                    await asyncio.wait_for(
                        handle_incoming_message(item["phone"], item["text"]),
                        timeout=_WEBHOOK_PROCESSING_TIMEOUT,
                    )
                    await finish_webhook(msg_id, status="completed")
                except asyncio.TimeoutError:
                    await finish_webhook(msg_id, status="failed", error_code="timeout")
                except Exception:
                    logger.exception("Webhook processing failed for %s", msg_id)
                    await finish_webhook(msg_id, status="failed", error_code="processing_error")
            await asyncio.sleep(_WEBHOOK_POLL_INTERVAL)
    except asyncio.CancelledError:
        raise


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用启动 / 关闭生命周期"""
    logger.info("Starting Latam Intel Bot...")
    await init_db()
    await init_report_store()
    await init_delivery_store()
    if config.SCHEDULER_ENABLED:
        start_scheduler()
    logger.info(
        "Bot ready; scheduler_enabled=%s dry_run=%s", config.SCHEDULER_ENABLED, config.DRY_RUN
    )
    _WEBHOOK_WORKER_TASK = asyncio.create_task(_webhook_worker_loop())
    logger.info("webhook worker started")
    try:
        yield
    finally:
        logger.info("Shutting down...")
        stop_scheduler()
        if _WEBHOOK_WORKER_TASK is not None:
            _WEBHOOK_WORKER_TASK.cancel()
            with suppress(asyncio.CancelledError):
                await _WEBHOOK_WORKER_TASK


app = FastAPI(
    title="拉美资讯监测系统",
    description="自动采集拉美资讯，通过 WhatsApp 推送日报、周报，支持对话查询",
    version="2.0.0",
    lifespan=lifespan,
)
admin = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR, check_dir=False), name="static")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    if request.url.path == "/" or request.url.path.startswith("/static"):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; img-src 'self'; font-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
    if request.url.path.startswith(("/api/", "/admin/")):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/", include_in_schema=False)
async def reader():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/briefings")
async def briefing_history(limit: int = Query(30, ge=1, le=90)):
    return {"reports": await list_reports(limit)}


@app.get("/api/briefings/latest")
async def latest_briefing():
    report = await get_report_bundle()
    if report is None:
        raise HTTPException(404, "No briefing is available yet.")
    return report


@app.get("/api/briefings/{report_date}")
async def dated_briefing(report_date: date):
    report = await get_report_bundle(report_date.isoformat())
    if report is None:
        raise HTTPException(404, "No briefing for this date.")
    return report


# ─────────────────────────────────────────────
# WhatsApp Webhook 端点
# ─────────────────────────────────────────────


@app.get("/webhook")
async def verify_webhook(
    hub_mode: str = Query(None, alias="hub.mode"),
    hub_challenge: str = Query(None, alias="hub.challenge"),
    hub_verify_token: str = Query(None, alias="hub.verify_token"),
):
    """Meta WhatsApp Webhook 验证（GET 请求）"""
    if (
        hub_mode == "subscribe"
        and config.WHATSAPP_VERIFY_TOKEN
        and hub_verify_token
        and hmac.compare_digest(hub_verify_token.encode(), config.WHATSAPP_VERIFY_TOKEN.encode())
    ):
        logger.info("Webhook verified successfully")
        return PlainTextResponse(hub_challenge or "")
    logger.warning("Webhook verification failed: invalid token")
    raise HTTPException(status_code=403, detail="Forbidden: invalid verify token")


@app.post("/webhook")
async def receive_webhook(request: Request):
    """接收 WhatsApp 消息（POST 请求）"""
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > config.WEBHOOK_MAX_BYTES:
            raise HTTPException(413, "Webhook payload too large.")
    if not config.WHATSAPP_APP_SECRET:
        raise HTTPException(503, "Webhook is not configured.")
    if not verify_webhook_signature(bytes(raw), request.headers.get("x-hub-signature-256")):
        raise HTTPException(403, "Invalid webhook signature.")
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(status_code=400, detail="Invalid JSON")

    if not isinstance(body, dict):
        raise HTTPException(400, "Invalid webhook object.")
    messages = []
    try:
        for entry in body.get("entry", []):
            for change in entry.get("changes", []):
                for message in change.get("value", {}).get("messages", []):
                    phone = message.get("from", "")
                    # Only enrolled recipients may consume model resources.
                    if phone not in config.TARGET_PHONE_NUMBERS:
                        continue
                    text = None
                    if message.get("type") == "text":
                        text = message.get("text", {}).get("body")
                    elif message.get("type") == "interactive":
                        interactive = message.get("interactive", {})
                        if interactive.get("type") == "button_reply":
                            text = interactive.get("button_reply", {}).get("title")
                    if isinstance(text, str) and text.strip():
                        messages.append((phone, text[:4000]))
    except (AttributeError, TypeError):
        raise HTTPException(400, "Invalid webhook structure.")
    try:
        for phone, text in messages:
            await enqueue_webhook(
                [{"id": uuid.uuid4().hex, "phone": phone, "text": text[:4000]}]
            )
    except QueueFullError:
        raise HTTPException(503, "Webhook processing capacity reached.")

    # Meta 要求立即返回 200
    return JSONResponse({"status": "ok"})


@app.post("/webhook/waha")
async def receive_waha_webhook(request: Request):
    """接收自托管 WAHA 网关转发的 WhatsApp 消息（支持朋友回复「日报」或提问）"""
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > config.WEBHOOK_MAX_BYTES:
            raise HTTPException(413, "Webhook payload too large.")
    if not config.WAHA_WEBHOOK_SECRET:
        raise HTTPException(503, "WAHA webhook is not configured.")
    provided_secret = request.headers.get("x-webhook-secret", "")
    if not provided_secret or not hmac.compare_digest(
        provided_secret.encode(), config.WAHA_WEBHOOK_SECRET.encode()
    ):
        raise HTTPException(403, "Invalid WAHA webhook secret.")
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(status_code=400, detail="Invalid JSON")

    if not isinstance(body, dict):
        raise HTTPException(400, "Invalid webhook object.")
    if body.get("event") not in (None, "message", "message.any"):
        return JSONResponse({"status": "ignored"})
    payload = body.get("payload")
    if not isinstance(payload, dict) or payload.get("fromMe"):
        return JSONResponse({"status": "ignored"})

    sender_raw = str(payload.get("from") or "")
    sender_plain = sender_raw.split("@", 1)[0]
    if sender_raw not in config.TARGET_PHONE_NUMBERS and sender_plain not in config.TARGET_PHONE_NUMBERS:
        return JSONResponse({"status": "ignored"})

    text = payload.get("body")
    if isinstance(text, str) and text.strip():
        target_id = sender_raw if sender_raw in config.TARGET_PHONE_NUMBERS else sender_plain
        try:
            await enqueue_webhook(
                [{"id": str(payload.get("id") or uuid.uuid4().hex), "phone": target_id, "text": text[:4000]}]
            )
        except QueueFullError:
            raise HTTPException(503, "Webhook processing capacity reached.")
    return JSONResponse({"status": "ok"})


# ─────────────────────────────────────────────
# 管理端点（可选，用于手动触发）
# ─────────────────────────────────────────────


@app.get("/health")
async def health_check():
    """健康检查"""
    return {"status": "healthy", "service": "latam-intel-bot"}


@admin.post("/trigger-report")
async def trigger_daily_report():
    """手动触发日报生成（调试用）

    DRY_RUN 启用时立即短路，避免在调试期无谓地生成报告或调用 WhatsApp 发送。
    """
    if not _effective_run():
        logger.info("Dry run: manual daily report trigger skipped")
        return {"status": "dry_run", "notes": "manual report trigger disabled while DRY_RUN is active"}
    from report_generator import generate_daily_report
    from whatsapp_bot import send_report_to_all
    from delivery_store import pending_deliveries_for
    import pytz
    from datetime import datetime

    try:
        tz = pytz.timezone(config.TIMEZONE)
        report_date = datetime.now(tz).strftime("%Y-%m-%d")
        report_content = await generate_daily_report(report_date)
        results = await send_report_to_all(report_content, "日报")
        pending = await pending_deliveries_for("日报", report_date)
        if pending == 0:
            logger.info("手动日报 %s delivered to all recipients", report_date)
        return {"status": "ok", "date": report_date, "pending": pending, "sent": results}
    except Exception as e:
        logger.error("Manual report trigger failed: %s", e)
        raise HTTPException(status_code=500, detail="Report generation failed.")


@admin.post("/trigger-weekly")
async def trigger_weekly_report():
    """手动触发周报生成（调试用）

    DRY_RUN 启用时立即短路，避免在调试期无谓地生成报告或调用 WhatsApp 发送。
    """
    if not _effective_run():
        logger.info("Dry run: manual weekly report trigger skipped")
        return {"status": "dry_run", "notes": "manual report trigger disabled while DRY_RUN is active"}
    from report_generator import generate_weekly_report
    from whatsapp_bot import send_report_to_all
    import pytz
    from datetime import datetime, timedelta

    try:
        tz = pytz.timezone(config.TIMEZONE)
        today = datetime.now(tz).date()
        week_start = (today - timedelta(days=6)).strftime("%Y-%m-%d")
        report_content = await generate_weekly_report()
        results = await send_report_to_all(report_content, "周报")
        return {"status": "ok", "week_start": week_start, "sent": results}
    except Exception as e:
        logger.error("Manual weekly trigger failed: %s", e)
        raise HTTPException(status_code=500, detail="Weekly report generation failed.")


@admin.post("/trigger-collection")
async def trigger_collection():
    """手动触发新闻采集（调试用）

    当 DRY_RUN 启用时立即短路，避免在调试期无谓地对外暴露回调或调用
    采集器，保证行为显式可控。真实采集失败仍返回 500。
    """
    if _effective_run():
        from collector import collect_all_topics
        try:
            saved = await collect_all_topics()
            return {"status": "ok", "new_items_saved": saved}
        except Exception:
            logger.error("Manual collection failed")
            raise HTTPException(status_code=500, detail="Collection failed.")
    logger.info("Dry run: collection skipped")
    return {"status": "dry_run", "notes": "manual collection disabled while DRY_RUN is active"}


@admin.post("/cleanup-db")
async def trigger_cleanup():
    """手动触发数据库清理（删除7天前旧数据）"""
    from database import cleanup_old_news, get_news_stats

    deleted = await cleanup_old_news(days=7)
    stats = await get_news_stats()
    return {
        "status": "ok",
        "deleted_items": deleted,
        "remaining_items": stats["total"],
        "date_range": {"oldest": stats["oldest"], "newest": stats["newest"]},
    }


@admin.get("/db-stats")
async def db_stats():
    """查看数据库统计（各话题、国家新闻数量及时间范围）"""
    from database import get_news_stats

    return await get_news_stats()


@admin.get("/deliveries")
async def list_deliveries(limit: int = Query(50, ge=1, le=500)):
    """List recent delivery records with status."""
    from delivery_store import get_deliveries

    return await get_deliveries(limit=limit)


@admin.post("/send-message")
async def send_test_message(phone: str, message: str):
    """手动发送测试消息

    DRY_RUN 启用时立即短路，避免在调试期无谓地向测试号码发送消息。
    """
    if not _effective_run():
        logger.info("Dry run: message send skipped (DRY_RUN)")
        return {"status": "dry_run", "notes": "message send disabled while DRY_RUN is active"}
    ok, msg_id = await send_text_message(phone, message)
    return {"status": "ok" if ok else "failed", "message_id": msg_id}


app.include_router(admin)
