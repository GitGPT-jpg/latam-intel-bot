"""Weixin-only Linux worker for a separately running daily report publisher."""

import asyncio
import fcntl
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import date
from pathlib import Path

import database
from config import config
from report_store import get_report_bundle
from weixin import live, runtime, state
from weixin.ilink import ProtocolError

log = logging.getLogger(__name__)


async def inspect_database():
    """Validate the publisher before touching any reader state or contacting Weixin."""
    path = Path(database.DB_PATH).expanduser()
    if not path.is_file():
        raise ProtocolError("未找到原日报数据库。请核对 DATABASE_PATH，不会创建空库。")
    friends = state.directory() / "friends.db"
    if friends.exists() and friends.samefile(path):
        raise ProtocolError("微信数据目录与日报库冲突，请分开保存。")
    try:
        bundle = await get_report_bundle(read_only=True)
        if bundle:
            date.fromisoformat(bundle["report_date"])
            if not isinstance(bundle["content"], str) or not bundle["created_at"]:
                raise ValueError
    except (OSError, sqlite3.Error, KeyError, TypeError, ValueError) as exc:
        raise ProtocolError("无法只读打开日报库，或表结构不兼容。请核对文件和权限。") from exc
    if not bundle:
        print("日报库可读，暂无日报。", flush=True)
    else:
        kind = "分条日报" if bundle["briefing"] is not None else "旧版文字日报"
        print(f"日报库可读 · 最新一期 {bundle['report_date']} · {kind}", flush=True)
    return bundle


@contextmanager
def single_worker():
    """Linux directory lock released even if the worker exits unexpectedly."""
    fd = os.open(state.directory(), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ProtocolError("该微信目录已有独立进程在运行，请勿重复启动。") from exc
        yield
    finally:
        os.close(fd)


def edition(bundle):
    return (bundle["report_date"], bundle["created_at"]) if bundle else None


async def check_new(previous):
    latest = await get_report_bundle(read_only=True)
    current = edition(latest)
    if current and current != previous:
        await runtime.push_daily(latest["report_date"])
        return current
    return previous


async def watch(previous):
    """Ignore the startup edition and re-use the per-account, per-day reservation."""
    while live():
        await asyncio.sleep(30)
        try:
            previous = await check_new(previous)
        except (sqlite3.Error, OSError, ValueError) as exc:
            log.warning("Weixin report check unavailable (%s)", type(exc).__name__)


async def serve(*, watch_reports=False):
    if not live():
        raise ProtocolError("微信独立进程需要 WEIXIN_ENABLED=true 和 DRY_RUN=false。")
    if config.SCHEDULER_ENABLED:
        raise ProtocolError("独立进程请设置 SCHEDULER_ENABLED=false，原日报服务无需修改。")
    latest = await inspect_database()
    await state.init()
    with single_worker():
        config.WEIXIN_WATCH_REPORTS = watch_reports
        print("仅运行微信收发 · " + ("跟随新日报" if watch_reports else "仅响应私聊"), flush=True)
        tasks = [asyncio.create_task(runtime.run())]
        if watch_reports:
            tasks.append(asyncio.create_task(watch(edition(latest))))
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            config.WEIXIN_WATCH_REPORTS = False
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
