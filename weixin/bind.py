"""Consent flow for a host and a friend. No public callback or admin URL."""

import asyncio
import re
import time

from weixin.ilink import ORIGIN, VERIFY, VERSION, Account, ProtocolError, headers, origin, required


async def _authorization(client, show):
    async def verify(step, **params):
        obj = await client.request(
            "GET",
            VERIFY,
            timeout=10,
            headers={"Accept": "application/json"},
            params={"step": step, **params},
        )
        data = obj.get("data", obj)
        if not isinstance(data, dict):
            raise ProtocolError("实名授权响应格式错误。")
        return data

    data = await verify("get_auth_url", plugin_version=VERSION)
    ticket = required(data, "bot_spam_ticket")
    expires = int(data.get("expire_time", 0))
    if not re.fullmatch(r"[a-fA-F0-9]{32}", ticket) or expires <= time.time():
        raise ProtocolError("微信授权凭证无效，请重新开始。")
    show("operator", required(data, "auth_url"))
    deadline = min(time.time() + 480, expires)
    while time.time() < deadline:
        result = await verify("query_auth_result", bot_spam_ticket=ticket)
        status = str(result.get("auth_status"))
        if status == "1":
            return ticket
        if status != "0":
            raise ProtocolError("实名授权未通过，已停止绑定。")
        await asyncio.sleep(1)
    raise ProtocolError("实名授权超时，请重新开始。")


async def bind(client, show, read_pin, *, personal=False):
    body = {"local_token_list": []}
    if not personal:
        body["bot_spam_ticket"] = await _authorization(client, show)
    # Follow the default binding flow. The server may require a PIN on any login.
    qr = await client.request(
        "POST",
        ORIGIN + "/ilink/bot/get_bot_qrcode",
        headers=headers(post=True),
        params={"bot_type": "3"},
        json=body,
    )
    params = {"qrcode": required(qr, "qrcode")}
    show("reader", required(qr, "qrcode_img_content"))
    host = ORIGIN
    deadline = time.monotonic() + 480
    while time.monotonic() < deadline:
        try:
            result = await client.request(
                "GET",
                host + "/ilink/bot/get_qrcode_status",
                params=params.copy(),
                headers=headers(),
                timeout=35,
            )
        except asyncio.TimeoutError:
            continue
        status = required(result, "status")
        if "need_verifycode" in status:
            pin = read_pin()
            if not re.fullmatch(r"[0-9]{1,12}", pin):
                raise ProtocolError("验证码格式错误，已停止绑定。")
            params["verify_code"] = pin
        elif status == "scaned":
            params.pop("verify_code", None)
        elif status == "scaned_but_redirect":
            host = origin("https://" + required(result, "redirect_host"))
        elif status == "confirmed":
            return Account(
                required(result, "ilink_bot_id"),
                required(result, "ilink_user_id"),
                required(result, "bot_token"),
                origin(result.get("baseurl") or host),
            )
        elif status != "wait":
            raise ProtocolError("绑定码已失效、已绑定或授权未完成，请在微信核实后重新开始。")
        await asyncio.sleep(1)
    raise ProtocolError("微信绑定超时，请重新开始。")
