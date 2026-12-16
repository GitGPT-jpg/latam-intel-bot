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
from weixin import live, runtime, state
from weixin.ilink import ProtocolError
from weixin.reports import get_report_bundle

log = logging.getLogger(__name__)


async def inspect_database():
    """Validate the publisher before touching any reader state or contacting Weixin."""
    path = Path(database.DB_PATH).expanduser()
    label = "本机日报接口" if config.WEIXIN_LOCAL_API_PORT else "日报库"
    if not config.WEIXIN_LOCAL_API_PORT:
        if not path.is_file():
            raise ProtocolError("未找到原日报数据库。请核对 DATABASE_PATH，不会创建空库。")
        friends = state.directory() / "friends.db"
        if friends.exists() and friends.samefile(path):
            raise ProtocolError("微信数据目录与日报库冲突，请分开保存。")
        if not os.access(path, os.R_OK):
            raise ProtocolError("当前用户没有日报文件读取权限。可改用本机日报接口。")
    try:
        bundle = await get_report_bundle()
        if bundle:
            date.fromisoformat(bundle["report_date"])
            if not isinstance(bundle["content"], str) or not bundle["created_at"]:
                raise ValueError
    except sqlite3.OperationalError as exc:
        reason = str(exc).lower()
        if "readonly" in reason or "read-only" in reason:
            raise ProtocolError(
                "SQLite 只读失败，请检查 WAL/SHM 辅助文件或改用本机日报接口。"
            ) from exc
        if "no such table" in reason or "no such column" in reason:
            raise ProtocolError("原库缺少日报表或字段，请核对数据库路径和版本。") from exc
        if "locked" in reason or "busy" in reason:
            raise ProtocolError("日报库正忙，请稍后重试。") from exc
        raise ProtocolError("无法只读打开日报库，请检查文件、目录和 WAL/SHM 权限。") from exc
    except (OSError, sqlite3.Error) as exc:
        raise ProtocolError("无法只读打开日报库，请检查 SQLite 文件格式和完整性。") from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise ProtocolError("日报记录格式不兼容，请核对日期和已保存的日报内容。") from exc
    if not bundle:
        print(f"{label}可读，暂无日报。", flush=True)
    else:
        kind = "分条日报" if bundle["briefing"] is not None else "旧版文字日报"
        print(f"{label}可读 · 最新一期 {bundle['report_date']} · {kind}", flush=True)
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
    latest = await get_report_bundle()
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
        except (sqlite3.Error, OSError, ValueError, ProtocolError) as exc:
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
