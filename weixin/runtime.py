"""Long-poll each bound owner independently. No shared OpenClaw agent or public webhook."""

import asyncio
import hashlib
import logging
import sqlite3
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp

from briefing_chat import digest, stories
from config import config
from report_store import get_report_bundle
from weixin import live, state
from weixin.chat import reply
from weixin.ilink import Account, Client, ProtocolError, Rejected, SessionExpired

log = logging.getLogger(__name__)


def _account(row):
    return Account(row["bot"], row["owner"], row["token"], row["origin"])


def _incoming(friend, msg):
    if not isinstance(msg, dict) or msg.get("message_type") != 1 or msg.get("group_id"):
        return None
    if msg.get("from_user_id") != friend["owner"] or msg.get("to_user_id") not in (
        None,
        "",
        friend["bot"],
    ):
        return None
    if msg.get("message_state") not in (None, 2):
        return None
    context = msg.get("context_token")
    items = msg.get("item_list")
    if not isinstance(context, str) or not context.strip() or len(context) > 8192:
        return None
    if not isinstance(items, list):
        return None
    parts = []
    for item in items:
        if not isinstance(item, dict) or item.get("type") != 1:
            continue
        obj = item.get("text_item")
        if isinstance(obj, dict) and isinstance(obj.get("text"), str):
            parts.append(obj["text"])
    text = " ".join(parts).strip()
    if not text:
        return None
    stamp = msg.get("create_time_ms")
    if stamp is not None and (not isinstance(stamp, int) or stamp <= 0):
        return None
    created = stamp // 1000 if stamp else int(time.time())
    message_id = msg.get("message_id") or msg.get("client_id")
    if not message_id:
        # A stable fallback for older clients with no server message ID.
        message_id = f"{stamp}:{msg.get('seq')}:{context}:{text}"
    key = "in:" + hashlib.sha256(str(message_id).encode()).hexdigest()
    return key, created, context, text


async def _send(client, fid, event, reservation, text, shown):
    friend = await state.get(fid)
    if not live() or not friend or (event.startswith("daily:") and not friend["subscribed"]):
        return "skipped"
    context, client_id = reservation
    try:
        await client.send(_account(friend), context, client_id, text[:3500])
        status = "accepted"
    except SessionExpired:
        await state.finish(fid, event, "rejected")
        raise
    except Rejected:
        status = "rejected"
    except Exception:
        # A network timeout after a write does not prove that no message was sent.
        status = "uncertain"
    await state.finish(fid, event, status, shown)
    if status != "accepted":
        log.warning("Weixin send status=%s", status)
    return status


async def poll_once(client, fid):
    if not live() or not (friend := await state.get(fid)):
        return False
    batch = await client.poll(_account(friend), friend["cursor"])
    messages = batch.get("msgs", [])
    if not isinstance(messages, list):
        raise ProtocolError("微信消息列表格式错误。")
    for msg in messages:
        friend = await state.get(fid)
        if not live() or not friend:
            return False
        incoming = _incoming(friend, msg)
        if not incoming:
            continue
        key, created, context, text = incoming
        reservation = await state.claim(fid, key, incoming=(created, context))
        if not reservation:
            continue
        if len(text) > 1200:
            answer, shown = "请将问题缩短到 1200 字以内。", ""
        else:
            try:
                answer, shown = await reply(friend, text)
            except Exception as exc:
                log.warning("Weixin reply unavailable (%s)", type(exc).__name__)
                answer, shown = "暂时无法读取日报，请稍后重试。", ""
        await _send(client, fid, key, reservation, answer, shown)
    cursor = batch.get("get_updates_buf")
    if isinstance(cursor, str) and cursor and cursor != friend["cursor"]:
        await state.update(fid, cursor=cursor)
    return True


async def _monitor(client, fid):
    delay = 1
    while live():
        try:
            if not await poll_once(client, fid):
                return
            delay = 1
            await asyncio.sleep(0.3)
        except SessionExpired:
            log.warning("Weixin session expired. Polling paused for one hour.")
            await asyncio.sleep(3600)
        except Exception as exc:
            log.warning("Weixin poll error (%s), retrying in %ds", type(exc).__name__, delay)
            await asyncio.sleep(delay)
            delay = min(60, delay * 2)


async def run():
    if not live():
        return
    tasks = {}
    async with aiohttp.ClientSession(trust_env=True, cookie_jar=aiohttp.DummyCookieJar()) as http:
        client = Client(http)
        try:
            while live():
                try:
                    ids = {row["id"] for row in await state.readers()}
                except sqlite3.Error as exc:
                    log.warning("Weixin reader list unavailable (%s)", type(exc).__name__)
                    await asyncio.sleep(5)
                    continue
                for fid in set(tasks) - ids:
                    task = tasks.pop(fid)
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                for fid in ids - set(tasks):
                    tasks[fid] = asyncio.create_task(_monitor(client, fid))
                await asyncio.sleep(3)
        finally:
            for task in tasks.values():
                task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)


async def _daily(client, fid, bundle):
    try:
        friend = await state.get(fid)
        if not live() or not friend:
            return "skipped"
        date = bundle["report_date"]
        key = "daily:" + date
        text = digest(bundle, friend["focus"]) + "\n发「退订」停止推送。"
        reservation = await state.claim(fid, key, focus=friend["focus"])
        if not reservation:
            return "skipped"
        return await _send(client, fid, key, reservation, text, date)
    except SessionExpired:
        return "rejected"
    except Exception as exc:
        log.warning("Weixin dispatch failed (%s)", type(exc).__name__)
        return "uncertain"


async def push_daily(date):
    """Shared by the scheduler and manual trigger. Never regenerate or send stale data."""
    if not live() or date != datetime.now(ZoneInfo(config.TIMEZONE)).date().isoformat():
        return {}
    bundle = await get_report_bundle(date, read_only=True)
    if not bundle or not publishable(bundle):
        return {"no_data": True}
    ids = [r["id"] for r in await state.readers() if r["subscribed"]]
    async with aiohttp.ClientSession(trust_env=True, cookie_jar=aiohttp.DummyCookieJar()) as http:
        client = Client(http)
        results = await asyncio.gather(*(_daily(client, fid, bundle) for fid in ids))
    return {k: results.count(k) for k in ("accepted", "skipped", "rejected", "uncertain")}


def publishable(bundle):
    if stories(bundle):
        return True
    # Only the standalone worker can encounter the previous, text-only schema.
    return (
        config.WEIXIN_WATCH_REPORTS
        and bundle.get("briefing") is None
        and bool((bundle.get("content") or "").strip())
    )
