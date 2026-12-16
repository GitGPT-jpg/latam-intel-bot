"""Text and image client for Tencent's published openclaw-weixin 3.x protocol.

https://github.com/Tencent/openclaw-weixin/blob/main/docs/protocol_zh_CN.md
The server chooses the post-login origin. Never forward credentials on redirects.
"""

import base64
import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

import aiohttp
from yarl import URL

from weixin import live

ORIGIN = "https://ilinkai.weixin.qq.com"
VERIFY = "https://weixin110.qq.com/security/acct/botrealnameverifycgi"
VERSION = "3.0.0/latam-intel-1.0"
MAX_BODY = 2 * 1024 * 1024
CDN_UPLOAD = "https://novac2c.cdn.weixin.qq.com/c2c/upload"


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


def _upload_url(ticket, filekey):
    full = ticket.get("upload_full_url")
    if full:
        if (
            not isinstance(full, str)
            or len(full) > 16384
            or "\\" in full
            or not full.isascii()
            or any(ord(c) <= 32 or ord(c) == 127 for c in full)
        ):
            raise ProtocolError("无效的图片上传地址。")
        parts = urlsplit(full)
        if (
            parts.scheme != "https"
            or not re.fullmatch(r"(?:[a-z0-9-]+\.)+cdn\.weixin\.qq\.com(?::443)?", parts.netloc)
            or parts.fragment
            or not parts.path.startswith("/")
        ):
            raise ProtocolError("不受信任的微信图片上传地址。")
        return URL(full, encoded=True)
    query = urlencode(
        {"encrypted_query_param": required(ticket, "upload_param"), "filekey": filekey}
    )
    return URL(CDN_UPLOAD + "?" + query, encoded=True)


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
        await self._send_item(account, context, client_id, {"type": 1, "text_item": {"text": text}})

    async def upload_image(self, account, jpeg):
        """Upload one generated JPEG. Do not send account headers to the CDN."""
        if not live() or not jpeg.startswith(b"\xff\xd8") or len(jpeg) > MAX_BODY:
            raise ProtocolError("微信图片未启用或格式、大小不符。")
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives.padding import PKCS7

        key = secrets.token_bytes(16)
        filekey = secrets.token_hex(16)
        pad = PKCS7(128).padder()
        # The iLink CDN wire format requires AES-128-ECB and PKCS#7.
        cipher = Cipher(algorithms.AES128(key), modes.ECB()).encryptor()
        body = cipher.update(pad.update(jpeg) + pad.finalize()) + cipher.finalize()
        ticket = await self._post(
            account,
            "getuploadurl",
            {
                "filekey": filekey,
                "media_type": 1,
                "to_user_id": account.owner,
                "rawsize": len(jpeg),
                "rawfilemd5": hashlib.md5(jpeg, usedforsecurity=False).hexdigest(),
                "filesize": len(body),
                "no_need_thumb": True,
                "aeskey": key.hex(),
            },
        )
        if not live():
            raise ProtocolError("微信已停用。")
        async with self.http.request(
            "POST",
            _upload_url(ticket, filekey),
            data=body,
            headers={"Content-Type": "application/octet-stream"},
            allow_redirects=False,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as response:
            if response.status != 200:
                raise Rejected("微信图片上传失败。")
            param = required(response.headers, "x-encrypted-param")
        return {
            "type": 2,
            "image_item": {
                "media": {
                    "encrypt_query_param": param,
                    "aes_key": base64.b64encode(key.hex().encode()).decode(),
                    "encrypt_type": 1,
                },
                "mid_size": len(body),
            },
        }

    async def send_image(self, account, context, client_id, item):
        await self._send_item(account, context, client_id, item)

    async def _send_item(self, account, context, client_id, item):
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
                    "item_list": [item],
                }
            },
        )
        if result.get("ret") != 0:
            raise ProtocolError("未收到明确受理确认。")
