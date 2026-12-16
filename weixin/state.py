"""Private local account state, deduplication and bounded per-reader memory."""

import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

from config import config
from weixin.ilink import Account

_SCHEMA = """
CREATE TABLE IF NOT EXISTS friends (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alias TEXT UNIQUE NOT NULL, bot TEXT UNIQUE NOT NULL, owner TEXT UNIQUE NOT NULL,
    token TEXT NOT NULL, origin TEXT NOT NULL, bound INTEGER NOT NULL,
    cursor TEXT NOT NULL DEFAULT '', context TEXT NOT NULL DEFAULT '',
    last_seen INTEGER NOT NULL DEFAULT 0, sent INTEGER NOT NULL DEFAULT 0,
    subscribed INTEGER NOT NULL DEFAULT 0, focus TEXT NOT NULL DEFAULT '',
    ai INTEGER NOT NULL DEFAULT 0, day TEXT NOT NULL DEFAULT '', used INTEGER NOT NULL DEFAULT 0,
    shown TEXT NOT NULL DEFAULT '', memory TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS events (
    friend INTEGER NOT NULL REFERENCES friends(id) ON DELETE CASCADE,
    event TEXT NOT NULL, created INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'uncertain',
    PRIMARY KEY (friend, event)
);
CREATE TABLE IF NOT EXISTS reading (
    friend INTEGER PRIMARY KEY REFERENCES friends(id) ON DELETE CASCADE,
    images INTEGER NOT NULL DEFAULT 1, bookmark TEXT NOT NULL DEFAULT '',
    card_status TEXT NOT NULL DEFAULT ''
);
"""


def directory():
    return Path(config.WEIXIN_STATE_DIR).expanduser()


@asynccontextmanager
async def connection(*, write=False):
    async with aiosqlite.connect(directory() / "friends.db", timeout=10) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA foreign_keys=ON")
        await db.execute("PRAGMA secure_delete=ON")
        if write:
            await db.execute("BEGIN IMMEDIATE")
        yield db
        if write:
            await db.commit()


async def init():
    root = directory()
    static = (Path(__file__).resolve().parents[1] / "static").resolve()
    if not config.WEIXIN_STATE_DIR.strip() or root.resolve().is_relative_to(static):
        raise PermissionError("请将微信数据保存在静态网站目录之外。")
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    if root.is_symlink() or root.stat().st_mode & 0o077:
        raise PermissionError("请使用权限为 0700 的微信专用目录。")
    path = root / "friends.db"
    if path.is_symlink():
        raise PermissionError("微信数据文件不能是软链接。")
    path.touch(mode=0o600, exist_ok=True)
    os.chmod(path, 0o600)
    async with connection() as db:
        await db.executescript(_SCHEMA)


def valid_alias(alias):
    return re.fullmatch(r"[A-Za-z0-9_-]{1,32}", alias) is not None


async def add(alias: str, account: Account) -> int:
    if not valid_alias(alias) or not all((account.bot, account.owner, account.token)):
        raise ValueError("invalid binding")
    async with connection(write=True) as db:
        row = await db.execute(
            "INSERT INTO friends(alias,bot,owner,token,origin,bound) VALUES(?,?,?,?,?,?)",
            (alias, account.bot, account.owner, account.token, account.origin, int(time.time())),
        )
        return row.lastrowid


async def revoke(alias):
    async with connection(write=True) as db:
        changed = await db.execute("DELETE FROM friends WHERE alias=?", (alias,))
        return changed.rowcount == 1


async def readers():
    async with connection() as db:
        return await db.execute_fetchall(
            """SELECT id,alias,subscribed,last_seen,
                (SELECT card_status FROM reading WHERE friend=friends.id) AS last_card,
                (SELECT status FROM events WHERE friend=friends.id AND event LIKE 'daily:%'
                 ORDER BY created DESC LIMIT 1) AS last_daily
               FROM friends ORDER BY id"""
        )


async def get(fid):
    async with connection() as db:
        rows = await db.execute_fetchall(
            """SELECT f.*, coalesce(r.images,1) AS images, coalesce(r.bookmark,'') AS bookmark
               FROM friends f LEFT JOIN reading r ON f.id=r.friend WHERE f.id=?""",
            (fid,),
        )
        return rows[0] if rows else None


async def set_images(fid, enabled):
    async with connection(write=True) as db:
        await db.execute(
            """INSERT INTO reading(friend,images) VALUES (?,?)
               ON CONFLICT(friend) DO UPDATE SET images=excluded.images""",
            (fid, int(enabled)),
        )


async def record_card(fid, status):
    async with connection(write=True) as db:
        await db.execute(
            """INSERT INTO reading(friend,card_status) SELECT id,? FROM friends WHERE id=?
               ON CONFLICT(friend) DO UPDATE SET card_status=excluded.card_status""",
            (status, fid),
        )


async def claim_extra(fid, context, daily_focus=None):
    """Count every additional page or image against the current interaction."""
    now = int(time.time())
    async with connection(write=True) as db:
        changed = await db.execute(
            """UPDATE friends SET sent=sent+1 WHERE id=? AND context=? AND sent<10
               AND ?-last_seen BETWEEN 0 AND 86399
               AND (? IS NULL OR (subscribed=1 AND focus=?))""",
            (fid, context, now, daily_focus, daily_focus),
        )
        return changed.rowcount == 1


async def update(fid, **values):
    if not values or values.keys() - {"cursor", "focus", "subscribed", "ai", "memory", "shown"}:
        raise ValueError("unsupported update")
    statements = ", ".join(f"{key}=?" for key in values)
    async with connection(write=True) as db:
        await db.execute(f"UPDATE friends SET {statements} WHERE id=?", (*values.values(), fid))


async def take_ai_slot(fid, day):
    async with connection(write=True) as db:
        row = await db.execute(
            """UPDATE friends SET day=?, used=CASE WHEN day=? THEN used+1 ELSE 1 END
               WHERE id=? AND ai=1 AND (day<>? OR used<?) AND ?>0""",
            (day, day, fid, day, config.WEIXIN_AI_DAILY_LIMIT, config.WEIXIN_AI_DAILY_LIMIT),
        )
        return row.rowcount == 1


async def claim(fid, event, *, incoming=None, focus=None):
    """Reserve once before model/network I/O. Never assume a timeout means non-delivery."""
    now = int(time.time())
    async with connection(write=True) as db:
        rows = await db.execute_fetchall("SELECT * FROM friends WHERE id=?", (fid,))
        if not rows:
            return None
        friend = rows[0]
        if incoming:
            timestamp, context = incoming
            if not friend["bound"] - 5 <= timestamp <= now + 300 or now - timestamp >= 86400:
                return None
        else:
            if (
                not friend["subscribed"]
                or not friend["context"]
                or not 0 <= now - friend["last_seen"] < 86400
                or friend["sent"] >= 10
                or focus != friend["focus"]
            ):
                return None
            context = friend["context"]
        row = await db.execute(
            "INSERT OR IGNORE INTO events(friend,event,created) VALUES(?,?,?)",
            (fid, event, now),
        )
        if row.rowcount != 1:
            return None
        if incoming:
            if timestamp >= friend["last_seen"]:
                await db.execute(
                    "UPDATE friends SET last_seen=?,context=?,sent=1 WHERE id=?",
                    (min(timestamp, now), context, fid),
                )
            await db.execute(
                "DELETE FROM events WHERE friend=? AND created<?", (fid, now - 30 * 86400)
            )
        else:
            await db.execute("UPDATE friends SET sent=sent+1 WHERE id=?", (fid,))
        return context, "latam-" + secrets.token_hex(16)


async def finish(fid, event, status, shown="", bookmark=""):
    async with connection(write=True) as db:
        await db.execute(
            "UPDATE events SET status=? WHERE friend=? AND event=?", (status, fid, event)
        )
        if shown and status == "accepted":
            updated = await db.execute("UPDATE friends SET shown=? WHERE id=?", (shown, fid))
            if updated.rowcount:
                await db.execute(
                    """INSERT INTO reading(friend,bookmark) VALUES (?,?)
                       ON CONFLICT(friend) DO UPDATE SET bookmark=excluded.bookmark""",
                    (fid, bookmark),
                )
