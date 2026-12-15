"""Text-only client for Tencent's published openclaw-weixin 3.x protocol.

https://github.com/Tencent/openclaw-weixin/blob/main/docs/protocol_zh_CN.md
The server chooses the post-login origin. Never forward credentials on redirects.
"""

import base64
import json
import re
import secrets
from dataclasses import dataclass

import aiohttp

from weixin import live

ORIGIN = "https://ilinkai.weixin.qq.com"
VERIFY = "https://weixin110.qq.com/security/acct/botrealnameverifycgi"
VERSION = "3.0.0/latam-intel-1.0"
MAX_BODY = 2 * 1024 * 1024


class ProtocolError(Exception):
    """Only static, safe-to-display descriptions belong here."""


class SessionExpired(ProtocolError):
    pass


class Rejected(ProtocolError):
    pass


@dataclass(frozen=True, repr=False)
class Account:
    bot: str
    owner: str
    token: str
    origin: str = ORIGIN


def origin(url: str) -> str:
    # Only a bare Weixin HTTPS origin, including Tencent's regional hosts.
    if not isinstance(url, str) or not re.fullmatch(
        r"https://(?:[a-z0-9-]+\.)+weixin\.qq\.com/?", url
    ):
        raise ProtocolError("微信返回了未受信任的服务器地址。")
    return url.rstrip("/")


def required(obj: dict, key: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > 8192:
        raise ProtocolError("微信响应缺少有效的必要字段。")
    return value.strip()


def headers(*, post=False, token="") -> dict:
    result = {"iLink-App-Id": "bot", "iLink-App-ClientVersion": str(3 << 16)}
    if post:
        uin = str(secrets.randbits(32)).encode()
        result.update(
            {
                "Content-Type": "application/json",
                "AuthorizationType": "ilink_bot_token",
                "X-WECHAT-UIN": base64.b64encode(uin).decode(),
            }
        )
    if token:
        result["Authorization"] = f"Bearer {token}"
    return result


class Client:
    def __init__(self, http: aiohttp.ClientSession):
        self.http = http

    async def request(self, method, url, *, timeout=15, **kwargs) -> dict:
        if not live():
            raise ProtocolError("微信未启用或当前处于演练模式。")
        async with self.http.request(
            method,
            url,
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=timeout),
            **kwargs,
        ) as response:
            if response.status in {401, 403}:
                raise SessionExpired("微信授权不可用，请核实绑定和访问权限。")
            if response.status != 200:
                raise ProtocolError("微信请求未成功。")
            raw = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                raw.extend(chunk)
                if len(raw) > MAX_BODY:
                    raise ProtocolError("微信响应过大。")
            try:
                data = json.loads(raw)
            except (ValueError, RecursionError):
                raise ProtocolError("微信响应格式错误。") from None
            if not isinstance(data, dict):
                raise ProtocolError("微信响应格式错误。")
            return data

    async def _post(self, account, action, payload, timeout=15):
        result = await self.request(
            "POST",
            f"{origin(account.origin)}/ilink/bot/{action}",
            json={
                **payload,
                "base_info": {"channel_version": VERSION, "bot_agent": "LatamIntel/1.0"},
            },
            headers=headers(post=True, token=account.token),
            timeout=timeout,
        )
        if -14 in (result.get("ret"), result.get("errcode")):
            raise SessionExpired("微信会话失效。")
        if result.get("ret", 0) != 0 or result.get("errcode", 0) != 0:
            raise Rejected("微信未接受请求。")
        if not result:
            raise ProtocolError("微信没有返回处理结果。")
        return result

    async def poll(self, account, cursor):
        return await self._post(account, "getupdates", {"get_updates_buf": cursor}, timeout=45)

    async def send(self, account, context, client_id, text):
        result = await self._post(
            account,
            "sendmessage",
            {
                "msg": {
                    "from_user_id": "",
                    "to_user_id": account.owner,
                    "client_id": client_id,
                    "message_type": 2,
                    "message_state": 2,
                    "context_token": context,
                    "item_list": [{"type": 1, "text_item": {"text": text}}],
                }
            },
        )
        if result.get("ret") != 0:
            raise ProtocolError("未收到明确受理确认。")
