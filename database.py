"""
数据库模块 - SQLite 异步操作
表：news_items, daily_reports, weekly_reports, conversations
"""
import aiosqlite
import json
import logging
from datetime import datetime, date
from pathlib import Path
from config import config

logger = logging.getLogger(__name__)

DB_PATH = config.DATABASE_PATH


async def init_db():
    """初始化数据库，创建所有表"""
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS news_items (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                topic       TEXT NOT NULL,
                title       TEXT NOT NULL,
                description TEXT,
                url         TEXT UNIQUE,
                source      TEXT,
                published_at TEXT,
                collected_at TEXT NOT NULL,
                country     TEXT,
                language    TEXT
            );

            CREATE TABLE IF NOT EXISTS daily_reports (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                report_date TEXT UNIQUE NOT NULL,
                content     TEXT NOT NULL,
                summary     TEXT,
                risk_level  TEXT,
                created_at  TEXT NOT NULL,
                sent        INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS weekly_reports (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                week_start  TEXT UNIQUE NOT NULL,
                week_end    TEXT NOT NULL,
                content     TEXT NOT NULL,
                created_at  TEXT NOT NULL,
                sent        INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS conversations (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                phone       TEXT NOT NULL,
                role        TEXT NOT NULL,
                content     TEXT NOT NULL,
                created_at  TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_news_topic ON news_items(topic);
            CREATE INDEX IF NOT EXISTS idx_news_collected ON news_items(collected_at);
            CREATE INDEX IF NOT EXISTS idx_conv_phone ON conversations(phone);
        """)
        await db.commit()
    logger.info("Database initialized at %s", DB_PATH)


async def save_news_items(items: list[dict]):
    """批量保存新闻条目，忽略重复 URL"""
    if not items:
        return 0
    now = datetime.utcnow().isoformat()
    saved = 0
    async with aiosqlite.connect(DB_PATH) as db:
        for item in items:
            try:
                await db.execute(
                    """INSERT OR IGNORE INTO news_items
                       (topic, title, description, url, source, published_at, collected_at, country, language)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        item.get("topic", ""),
                        item.get("title", ""),
                        item.get("description", ""),
                        item.get("url", ""),
                        item.get("source", ""),
                        item.get("published_at", ""),
                        now,
                        item.get("country", ""),
                        item.get("language", "en"),
                    ),
                )
                saved += 1
            except Exception as e:
                logger.warning("Failed to save news item: %s", e)
        await db.commit()
    return saved


async def get_recent_news(hours: int = 24, limit: int = 200) -> list[dict]:
    """获取发布时间在 hours 小时内的新闻（采集窗口放宽到 hours*2 确保覆盖）"""
    from datetime import timedelta

    # 采集时间窗口放宽，确保捞到足够素材
    collection_cutoff = (datetime.utcnow() - timedelta(hours=hours * 2)).isoformat()
    published_from = datetime.utcnow() - timedelta(hours=hours)

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT * FROM news_items
               WHERE collected_at >= ?
               ORDER BY topic, collected_at DESC
               LIMIT ?""",
            (collection_cutoff, limit * 4),
        ) as cursor:
            rows = await cursor.fetchall()

    # 按 published_at 过滤，确保新闻真正新鲜
    results = []
    for row in rows:
        item = dict(row)
        if _published_within(item.get("published_at", ""), published_from):
            results.append(item)

    return results[:limit]


def _published_within(published_str: str, from_dt: datetime) -> bool:
    """判断 published_at 字符串是否晚于 from_dt，无法解析则保留"""
    if not published_str:
        return True
    # ISO 8601 (NewsAPI: "2026-04-30T12:00:00Z")
    try:
        dt = datetime.strptime(published_str[:19], "%Y-%m-%dT%H:%M:%S")
        return dt >= from_dt
    except Exception:
        pass
    # GDELT ("20260430T120000Z")
    try:
        dt = datetime.strptime(published_str[:15], "%Y%m%dT%H%M%S")
        return dt >= from_dt
    except Exception:
        pass
    # RFC 2822 (Google News RSS: "Wed, 30 Apr 2026 12:00:00 GMT")
    try:
        from email.utils import parsedate_to_datetime
        from datetime import timezone
        dt = parsedate_to_datetime(published_str)
        return dt.replace(tzinfo=None) >= from_dt
    except Exception:
        pass
    return True  # 无法解析，保留


async def save_daily_report(report_date: str, content: str, summary: str, risk_level: str):
    """保存日报"""
    now = datetime.utcnow().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT OR REPLACE INTO daily_reports
               (report_date, content, summary, risk_level, created_at, sent)
               VALUES (?, ?, ?, ?, ?, 0)""",
            (report_date, content, summary, risk_level, now),
        )
        await db.commit()


async def get_daily_report(report_date: str) -> dict | None:
    """获取指定日期日报"""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM daily_reports WHERE report_date = ?", (report_date,)
        ) as cursor:
            row = await cursor.fetchone()
    return dict(row) if row else None


async def get_latest_daily_report() -> dict | None:
    """获取最新日报"""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM daily_reports ORDER BY report_date DESC LIMIT 1"
        ) as cursor:
            row = await cursor.fetchone()
    return dict(row) if row else None


async def mark_report_sent(report_date: str):
    """标记日报已发送"""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE daily_reports SET sent = 1 WHERE report_date = ?", (report_date,)
        )
        await db.commit()


async def get_recent_daily_reports(days: int = 7) -> list[dict]:
    """获取最近 N 天的日报（用于生成周报）"""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT * FROM daily_reports
               ORDER BY report_date DESC
               LIMIT ?""",
            (days,),
        ) as cursor:
            rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def save_weekly_report(week_start: str, week_end: str, content: str):
    """保存周报"""
    now = datetime.utcnow().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT OR REPLACE INTO weekly_reports
               (week_start, week_end, content, created_at, sent)
               VALUES (?, ?, ?, ?, 0)""",
            (week_start, week_end, content, now),
        )
        await db.commit()


async def mark_weekly_report_sent(week_start: str):
    """标记周报已发送"""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE weekly_reports SET sent = 1 WHERE week_start = ?", (week_start,)
        )
        await db.commit()


async def save_conversation(phone: str, role: str, content: str):
    """保存一条对话消息"""
    now = datetime.utcnow().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO conversations (phone, role, content, created_at) VALUES (?, ?, ?, ?)",
            (phone, role, content, now),
        )
        await db.commit()


async def get_conversation_history(phone: str, limit: int = 10) -> list[dict]:
    """获取指定手机号的最近对话历史"""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT role, content FROM conversations
               WHERE phone = ?
               ORDER BY created_at DESC
               LIMIT ?""",
            (phone, limit),
        ) as cursor:
            rows = await cursor.fetchall()
    # 反转为时间正序
    return [dict(r) for r in reversed(rows)]


async def cleanup_old_news(days: int = 7) -> int:
    """删除 days 天前的新闻，保持数据库精简"""
    from datetime import timedelta
    cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM news_items WHERE collected_at < ?", (cutoff,)
        )
        deleted = cursor.rowcount
        await db.commit()
    logger.info("cleanup_old_news: deleted %d items older than %d days", deleted, days)
    return deleted


async def get_news_stats() -> dict:
    """返回数据库新闻统计，供周报使用"""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        total = (await (await db.execute("SELECT COUNT(*) FROM news_items")).fetchone())[0]
        by_topic = await (await db.execute(
            "SELECT topic, COUNT(*) as cnt FROM news_items GROUP BY topic ORDER BY cnt DESC"
        )).fetchall()
        by_country = await (await db.execute(
            "SELECT country, COUNT(*) as cnt FROM news_items WHERE country != '' GROUP BY country ORDER BY cnt DESC LIMIT 10"
        )).fetchall()
        oldest = (await (await db.execute(
            "SELECT MIN(collected_at) FROM news_items"
        )).fetchone())[0]
        newest = (await (await db.execute(
            "SELECT MAX(collected_at) FROM news_items"
        )).fetchone())[0]
    return {
        "total": total,
        "by_topic": [dict(r) for r in by_topic],
        "by_country": [dict(r) for r in by_country],
        "oldest": oldest,
        "newest": newest,
    }
