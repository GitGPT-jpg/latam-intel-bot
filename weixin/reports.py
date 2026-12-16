"""Read a saved edition from SQLite or the publisher on this same machine."""

import asyncio
import json
from datetime import date

import aiohttp

from config import config
from report_store import get_report_bundle as read_sqlite
from weixin import live
from weixin.ilink import ProtocolError

MAX_BYTES = 4 * 1024 * 1024


async def _fetch(http, url, missing=None):
    async with http.get(url, allow_redirects=False) as response:
        if response.status not in (200, 404):
            raise ProtocolError(f"原日报服务返回 HTTP {response.status}，请核对本机端口。")
        raw = bytearray()
        async for part in response.content.iter_chunked(65536):
            raw.extend(part)
            if len(raw) > MAX_BYTES:
                raise ProtocolError("本机日报响应过大。")
        data = json.loads(raw)
        if response.status == 404:
            if missing and data == {"detail": missing}:
                return None
            raise ProtocolError("本机服务没有分条日报 API，请核对端口或使用数据库模式。")
        if not isinstance(data, dict):
            raise ValueError
        return data


async def get_report_bundle(report_date=None):
    port = config.WEIXIN_LOCAL_API_PORT
    if not port:
        return await read_sqlite(report_date, read_only=True)
    if not live():
        raise ProtocolError("微信未启用或处于演练模式，不请求本机日报接口。")
    if not (port.isascii() and port.isdigit() and len(port) <= 5 and 1 <= int(port) <= 65535):
        raise ProtocolError("本机日报端口无效。")
    if report_date is not None:
        try:
            if date.fromisoformat(report_date).isoformat() != report_date:
                return None
        except (TypeError, ValueError):
            return None
    origin = f"http://127.0.0.1:{int(port)}"
    missing = "No briefing for this date." if report_date else "No briefing is available yet."
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=5),
            cookie_jar=aiohttp.DummyCookieJar(),
            trust_env=False,
        ) as http:
            health = await _fetch(http, origin + "/health")
            if health.get("service") != "latam-intel-bot" or health.get("status") != "healthy":
                raise ProtocolError("端口上的服务未通过拉美日报健康检查。")
            data = await _fetch(
                http, origin + "/api/briefings/" + (report_date or "latest"), missing
            )
        if data is None:
            return None
        day = date.fromisoformat(data["report_date"]).isoformat()
        if (
            day != data["report_date"]
            or (report_date and day != report_date)
            or not isinstance(data["content"], str)
            or not isinstance(data["created_at"], str)
            or not data["created_at"]
            or not isinstance(data["evidence"], list)
            or not isinstance(data["quality"], dict)
            or not (data["briefing"] is None or isinstance(data["briefing"], dict))
        ):
            raise ValueError
        return data
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        raise ProtocolError("无法连接本机日报服务，请核对运行状态和端口。") from exc
    except (TypeError, ValueError, KeyError, RecursionError) as exc:
        raise ProtocolError("本机接口返回的日报格式不兼容。") from exc
