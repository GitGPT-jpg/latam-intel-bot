"""
FastAPI 主入口 - WhatsApp Webhook 处理
"""
import logging
import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, HTTPException, Query
from fastapi.responses import PlainTextResponse, JSONResponse
from config import config
from database import init_db
from whatsapp_bot import handle_incoming_message, send_text_message
from scheduler import start_scheduler, stop_scheduler

logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用启动 / 关闭生命周期"""
    logger.info("Starting Latam Intel Bot...")
    await init_db()
    start_scheduler()
    logger.info("Scheduler started. Bot is ready.")
    yield
    logger.info("Shutting down...")
    stop_scheduler()


app = FastAPI(
    title="拉美资讯监测系统",
    description="自动采集拉美资讯，通过 WhatsApp 推送日报、周报，支持对话查询",
    version="1.0.0",
    lifespan=lifespan,
)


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
    if hub_mode == "subscribe" and hub_verify_token == config.WHATSAPP_VERIFY_TOKEN:
        logger.info("Webhook verified successfully")
        return PlainTextResponse(hub_challenge or "")
    logger.warning("Webhook verification failed: invalid token")
    raise HTTPException(status_code=403, detail="Forbidden: invalid verify token")


@app.post("/webhook")
async def receive_webhook(request: Request):
    """接收 WhatsApp 消息（POST 请求）"""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    # 提取消息
    try:
        entry = body["entry"][0]
        changes = entry["changes"][0]
        value = changes["value"]

        # 处理消息
        if "messages" in value:
            for message in value["messages"]:
                phone = message.get("from", "")
                msg_type = message.get("type", "")

                if msg_type == "text":
                    text = message["text"]["body"]
                    # 异步处理，不阻塞 webhook 响应
                    asyncio.create_task(handle_incoming_message(phone, text))
                elif msg_type == "interactive":
                    # 处理按钮回复
                    interactive = message.get("interactive", {})
                    if interactive.get("type") == "button_reply":
                        text = interactive["button_reply"]["title"]
                        asyncio.create_task(handle_incoming_message(phone, text))
                else:
                    logger.debug("Unsupported message type: %s", msg_type)

    except (KeyError, IndexError, TypeError) as e:
        # Meta 会发送各种通知（已读回执、状态更新等），静默处理
        logger.debug("Non-message webhook event: %s", e)

    # Meta 要求立即返回 200
    return JSONResponse({"status": "ok"})


# ─────────────────────────────────────────────
# 管理端点（可选，用于手动触发）
# ─────────────────────────────────────────────

@app.get("/health")
async def health_check():
    """健康检查"""
    return {"status": "healthy", "service": "latam-intel-bot"}


@app.post("/admin/trigger-report")
async def trigger_daily_report():
    """手动触发日报生成（调试用）"""
    from report_generator import generate_daily_report
    from whatsapp_bot import send_report_to_all
    from database import mark_report_sent
    import pytz
    from datetime import datetime

    try:
        tz = pytz.timezone(config.TIMEZONE)
        report_date = datetime.now(tz).strftime("%Y-%m-%d")
        report_content = await generate_daily_report(report_date)
        results = await send_report_to_all(report_content, "日报")
        await mark_report_sent(report_date)
        return {"status": "ok", "date": report_date, "sent": results}
    except Exception as e:
        logger.error("Manual report trigger failed: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/admin/trigger-weekly")
async def trigger_weekly_report():
    """手动触发周报生成（调试用）"""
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
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/admin/trigger-collection")
async def trigger_collection():
    """手动触发新闻采集（调试用）"""
    from collector import collect_all_topics
    try:
        saved = await collect_all_topics()
        return {"status": "ok", "new_items_saved": saved}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))




@app.post("/admin/cleanup-db")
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


@app.get("/admin/db-stats")
async def db_stats():
    """查看数据库统计（各话题、国家新闻数量及时间范围）"""
    from database import get_news_stats
    return await get_news_stats()
@app.post("/admin/send-message")
async def send_test_message(phone: str, message: str):
    """手动发送测试消息"""
    ok = await send_text_message(phone, message)
    return {"status": "ok" if ok else "failed"}
