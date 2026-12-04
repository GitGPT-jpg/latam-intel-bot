"""
数据库模块 - SQLite 异步操作
表：news_items, daily_reports, weekly_reports, conversations
"""
import aiosqlite
import logging
from contextlib import asynccontextmanager
from datetime import datetime, date, timedelta, timezone
from pathlib import Path
from config import config
from news_utils import as_utc, normalize_news_url, parse_published_at, published_within

logger = logging.getLogger(__name__)

DB_PATH = config.DATABASE_PATH
BUSY_TIMEOUT_MS = 10_000


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@asynccontextmanager
async def _connect():
    """Apply per-connection settings; WAL is enabled once during init_db."""
    async with aiosqlite.connect(
        DB_PATH, timeout=BUSY_TIMEOUT_MS / 1000
    ) as db:
        async with db.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}"):
            pass
        async with db.execute("PRAGMA synchronous=NORMAL"):
            pass
        yield db


async def init_db():
    """初始化数据库，创建所有表"""
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    async with _connect() as db:
        async with db.execute("PRAGMA journal_mode=WAL") as cursor:
            await cursor.fetchone()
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
    logger.info("Database initialized")


async def save_news_items(items: list[dict]):
    """过滤无效条目、规范化 URL/UTC 时间，返回实际插入数。"""
    if not items:
        return 0
    now = _utc_now().isoformat()
    saved = 0
    async with _connect() as db:
        for item in items:
            if not isinstance(item, dict):
                continue
            title = item.get("title")
            url = normalize_news_url(item.get("url"))
            if not isinstance(title, str) or not title.strip() or url is None:
                continue
            published = parse_published_at(item.get("published_at"))
            raw_published = item.get("published_at")
            published_at = (
                published.isoformat() if published is not None
                else raw_published if isinstance(raw_published, str) else ""
            )
            try:
                async with db.execute(
                    """INSERT OR IGNORE INTO news_items
                       (topic, title, description, url, source, published_at, collected_at, country, language)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        item.get("topic") or "",
                        title.strip(),
                        item.get("description", ""),
                        url,
                        item.get("source", ""),
                        published_at,
                        now,
                        item.get("country", ""),
                        item.get("language", "en"),
                    ),
                ) as cursor:
                    saved += max(cursor.rowcount, 0)
            except (aiosqlite.Error, TypeError, ValueError) as exc:
                logger.warning("Failed to save news item (%s)", type(exc).__name__)
        await db.commit()
    return saved


async def get_recent_news(
    hours: int = 24, limit: int = 200, *, as_of: datetime | None = None
) -> list[dict]:
    """按真实 UTC 发布时间筛选、倒序排列，最后限制数量。

    读取旧库中的混合时间格式；不得在解析前按 topic 或采集时间截断。
    返回原有列名，并过滤旧库里的无效条目和规范化后重复的 URL。
    """
    if hours <= 0 or limit <= 0:
        return []
    now = as_utc(as_of) if as_of is not None else _utc_now()
    published_from = now - timedelta(hours=hours)
    candidates = []
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM news_items") as cursor:
            async for row in cursor:
                item = dict(row)
                title = item.get("title")
                url = normalize_news_url(item.get("url"))
                published = parse_published_at(item.get("published_at"))
                if (
                    isinstance(title, str) and title.strip() and url is not None
                    and published_within(published, published_from, now=now)
                ):
                    item["url"] = url
                    candidates.append((published, item["id"], item))
    candidates.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)
    results = []
    seen_urls = set()
    for _, _, item in candidates:
        if item["url"] in seen_urls:
            continue
        seen_urls.add(item["url"])
        results.append(item)
        if len(results) == limit:
            break
    return results


def _published_within(published_str: str, from_dt: datetime) -> bool:
    """兼容旧调用；未知时间及超前五分钟以上的时间均排除。"""
    return published_within(published_str, from_dt, now=_utc_now())


async def save_daily_report(report_date: str, content: str, summary: str, risk_level: str):
    """保存日报"""
    now = _utc_now().isoformat()
    async with _connect() as db:
        await db.execute(
            """INSERT INTO daily_reports
               (report_date, content, summary, risk_level, created_at, sent)
               VALUES (?, ?, ?, ?, ?, 0)
               ON CONFLICT(report_date) DO UPDATE SET
                   content = excluded.content,
                   summary = excluded.summary,
                   risk_level = excluded.risk_level,
                   created_at = excluded.created_at""",
            (report_date, content, summary, risk_level, now),
        )
        await db.commit()


async def get_daily_report(report_date: str) -> dict | None:
    """获取指定日期日报"""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM daily_reports WHERE report_date = ?", (report_date,)
        ) as cursor:
            row = await cursor.fetchone()
    return dict(row) if row else None


async def get_latest_daily_report() -> dict | None:
    """获取最新日报"""
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM daily_reports ORDER BY report_date DESC LIMIT 1"
        ) as cursor:
            row = await cursor.fetchone()
    return dict(row) if row else None


async def mark_report_sent(report_date: str):
    """标记日报已发送"""
    async with _connect() as db:
        await db.execute(
            "UPDATE daily_reports SET sent = 1 WHERE report_date = ?", (report_date,)
        )
        await db.commit()


async def get_recent_daily_reports(
    days: int = 7, end_date: date | str | None = None
) -> list[dict]:
    """获取含 end_date 在内的最近 N 个自然日，不用陈旧报告补足数量。

    end_date 默认 UTC 今天；周报可显式传入其业务时区的结束日期。
    """
    if days <= 0:
        return []
    if end_date is None:
        end_date = _utc_now().date()
    elif isinstance(end_date, str):
        end_date = date.fromisoformat(end_date)
    elif isinstance(end_date, datetime):
        end_date = end_date.date()
    if not isinstance(end_date, date):
        raise TypeError("end_date must be a date or ISO date string")
    start_date = end_date - timedelta(days=days - 1)
    async with _connect() as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            """SELECT * FROM daily_reports
               WHERE report_date >= ? AND report_date <= ?
                 AND date(report_date) = report_date
               ORDER BY report_date DESC""",
            (start_date.isoformat(), end_date.isoformat()),
        ) as cursor:
            rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def save_weekly_report(week_start: str, week_end: str, content: str):
    """保存周报"""
    now = _utc_now().isoformat()
    async with _connect() as db:
        await db.execute(
            """INSERT INTO weekly_reports
               (week_start, week_end, content, created_at, sent)
               VALUES (?, ?, ?, ?, 0)
               ON CONFLICT(week_start) DO UPDATE SET
                   week_end = excluded.week_end,
                   content = excluded.content,
                   created_at = excluded.created_at""",
            (week_start, week_end, content, now),
        )
        await db.commit()


async def mark_weekly_report_sent(week_start: str):
    """标记周报已发送"""
    async with _connect() as db:
        await db.execute(
            "UPDATE weekly_reports SET sent = 1 WHERE week_start = ?", (week_start,)
        )
        await db.commit()


async def save_conversation(phone: str, role: str, content: str):
    """保存一条对话消息"""
    now = _utc_now().isoformat()
    async with _connect() as db:
        await db.execute(
            "INSERT INTO conversations (phone, role, content, created_at) VALUES (?, ?, ?, ?)",
            (phone, role, content, now),
        )
        await db.commit()


async def get_conversation_history(phone: str, limit: int = 10) -> list[dict]:
    """获取指定手机号的最近对话历史"""
    async with _connect() as db:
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
    cutoff = (_utc_now() - timedelta(days=days)).isoformat()
    async with _connect() as db:
        cursor = await db.execute(
            "DELETE FROM news_items WHERE collected_at < ?", (cutoff,)
        )
        deleted = cursor.rowcount
        await db.commit()
    logger.info("cleanup_old_news: deleted %d items older than %d days", deleted, days)
    return deleted


async def get_news_stats() -> dict:
    """返回数据库新闻统计，供周报使用"""
    async with _connect() as db:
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
