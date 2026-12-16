"""No network access or real codes. Exercise Tencent's published text and QR contracts."""

import asyncio
import base64
import json
import time
from unittest.mock import AsyncMock, Mock

import pytest

from config import config
from weixin import bind, ilink
from weixin.__main__ import main, show_code


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(config, "WEIXIN_ENABLED", True)
    monkeypatch.setattr(config, "DRY_RUN", False)
    monkeypatch.setattr(bind.asyncio, "sleep", AsyncMock())


@pytest.mark.parametrize(
    "url",
    [
        "http://ilinkai.weixin.qq.com",
        "https://ilinkai.weixin.qq.com.evil.example",
        "https://ilinkai.weixin.qq.com/path",
        "https://ilinkai.weixin.qq.com?key=no",
        "https://bad@example.weixin.qq.com",
        "https://127.0.0.1",
        "//ilinkai.weixin.qq.com",
        "https://ilinkai.weixin.qq.com:80",
        "https://weixin.qq.com",
        None,
    ],
)
def test_origin_cannot_leak_bearer(url):
    with pytest.raises(ilink.ProtocolError):
        ilink.origin(url)


@pytest.mark.parametrize(("enabled", "dry"), [(True, True), (False, False), (False, True)])
async def test_no_live_io_without_both_gates(monkeypatch, enabled, dry, tmp_path):
    monkeypatch.setattr(config, "WEIXIN_ENABLED", enabled)
    monkeypatch.setattr(config, "DRY_RUN", dry)
    monkeypatch.setattr(config, "WEIXIN_STATE_DIR", str(tmp_path / "secret"))
    with pytest.raises(ilink.ProtocolError):
        await main(["bind", "reader", "--live"])
    with pytest.raises(ilink.ProtocolError):
        await ilink.Client(None).request("GET", ilink.VERIFY)
    assert not list(tmp_path.iterdir())


async def test_bind_explicit_flag_and_interactive_only(live, monkeypatch):
    with pytest.raises(ilink.ProtocolError):
        await main(["bind", "fred"])
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(ilink.ProtocolError):
        await main(["bind", "fred", "--live"])


def authorization():
    return {
        "data": {
            "expire_time": str(int(time.time()) + 240),
            "bot_spam_ticket": "f" * 32,
            "auth_url": "operator-qr",
        }
    }


QR = {"qrcode": "poll-value", "qrcode_img_content": "friend-qr"}
CONFIRMED = {
    "status": "confirmed",
    "ilink_bot_id": "robot",
    "ilink_user_id": "reader",
    "bot_token": "only-a-test",
    "baseurl": ilink.ORIGIN,
}


async def test_friend_login_two_distinct_codes_pin_then_confirmation(live):
    client = Mock()
    client.request = AsyncMock(
        side_effect=[
            authorization(),
            {"auth_status": "0"},
            {"data": {"auth_status": 1}},
            QR,
            {"status": "scaned_but_redirect", "redirect_host": "east.weixin.qq.com"},
            asyncio.TimeoutError(),
            {"status": "confirmed_but_need_verifycode"},
            {"status": "scaned"},
            CONFIRMED,
        ]
    )
    shown = []
    acct = await bind.bind(client, lambda *args: shown.append(args), lambda: "0057")
    assert shown == [("operator", "operator-qr"), ("reader", "friend-qr")]
    assert acct == ilink.Account("robot", "reader", "only-a-test")
    assert acct.token not in repr(acct)
    calls = client.request.await_args_list
    assert calls[0].args == ("GET", ilink.VERIFY)
    assert calls[3].kwargs["json"]["bot_spam_ticket"] == "f" * 32
    assert calls[4].kwargs["params"] == {"qrcode": "poll-value"}
    assert calls[7].args[1].startswith("https://east.weixin.qq.com/")
    assert calls[7].kwargs["params"]["verify_code"] == "0057"
    assert "verify_code" not in calls[8].kwargs["params"]
    assert all("Authorization" not in c.kwargs["headers"] for c in calls)


@pytest.mark.parametrize("state", [2, 3, "bad"])
async def test_refused_operator_never_produces_reader_code(live, state):
    client = Mock()
    client.request = AsyncMock(side_effect=[authorization(), {"auth_status": state}])
    shown = Mock()
    with pytest.raises(ilink.ProtocolError):
        await bind.bind(client, shown, Mock())
    shown.assert_called_once_with("operator", "operator-qr")
    assert client.request.await_count == 2


@pytest.mark.parametrize(
    "failure",
    [
        {"status": "expired"},
        {"status": "verify_code_blocked"},
        {"status": "binded_redirect"},
        {"status": "scaned_but_redirect", "redirect_host": "evil.example"},
        {**CONFIRMED, "ilink_user_id": ""},
        {**CONFIRMED, "baseurl": "https://evil.example"},
    ],
)
async def test_bad_binding_fails_closed(live, failure):
    client = Mock()
    client.request = AsyncMock(side_effect=[QR, failure])
    with pytest.raises(ilink.ProtocolError):
        await bind.bind(client, Mock(), Mock(), personal=True)
    assert client.request.await_args_list[0].kwargs["json"] == {"local_token_list": []}


def test_only_recipient_png_written(tmp_path, capsys):
    show_code(tmp_path, "operator", "dummy_1")
    assert not list(tmp_path.iterdir())
    show_code(tmp_path, "reader", "dummy_2")
    assert (tmp_path / "reader.png").read_bytes().startswith(b"\x89PNG")
    assert "dummy_" not in capsys.readouterr().out


class Response:
    def __init__(self, body, status=200):
        self.status = status
        self.body = body
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def iter_chunked(self, size):
        yield self.body


async def test_wire_format_and_ack(live):
    http = Mock()
    http.request.side_effect = [
        Response(json.dumps({"ret": 0, "msgs": [], "get_updates_buf": "new"}).encode()),
        Response(b'{"ret":0}'),
    ]
    client = ilink.Client(http)
    account = ilink.Account("bot", "friend", "test-only")
    assert (await client.poll(account, "cursor"))["get_updates_buf"] == "new"
    await client.send(account, "context", "message", "日报")
    poll, send = http.request.call_args_list
    assert poll.kwargs["json"]["get_updates_buf"] == "cursor"
    assert poll.kwargs["headers"]["Authorization"] == "Bearer test-only"
    assert base64.b64decode(send.kwargs["headers"]["X-WECHAT-UIN"]).isdigit()
    assert send.kwargs["allow_redirects"] is False
    assert send.args[1] == ilink.ORIGIN + "/ilink/bot/sendmessage"
    assert send.kwargs["json"]["msg"] == {
        "from_user_id": "",
        "to_user_id": "friend",
        "client_id": "message",
        "context_token": "context",
        "message_type": 2,
        "message_state": 2,
        "item_list": [{"type": 1, "text_item": {"text": "日报"}}],
    }


@pytest.mark.parametrize(
    ("body", "code", "error"),
    [
        (b"{}", 200, ilink.ProtocolError),
        (b"", 200, ilink.ProtocolError),
        (b"[]", 200, ilink.ProtocolError),
        (b"{}", 302, ilink.ProtocolError),
        (b'{"ret":0,"errcode":-14}', 200, ilink.SessionExpired),
        (b'{"ret":1,"errmsg":"private"}', 200, ilink.Rejected),
        (b'{"ret":0}', 403, ilink.SessionExpired),
        (b'{"errmsg":"private"}', 200, ilink.ProtocolError),
        (b"x" * 1000, 200, ilink.ProtocolError),
    ],
)
async def test_unconfirmed_is_never_accepted(live, body, code, error, monkeypatch):
    monkeypatch.setattr(ilink, "MAX_BODY", 500)
    http = Mock()
    http.request.return_value = Response(body, code)
    with pytest.raises(error) as exc:
        await ilink.Client(http).send(ilink.Account("b", "u", "secret"), "ctx", "id", "hi")
    assert "private" not in str(exc.value)


async def test_image_upload_and_separate_wire_request(live):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.padding import PKCS7

    http = Mock()
    cdn = Response(b"")
    cdn.headers = {"x-encrypted-param": "response-param"}
    http.request.side_effect = [
        Response(b'{"ret":0,"upload_param":"some+value/="}'),
        cdn,
        Response(b'{"ret":0}'),
    ]
    client = ilink.Client(http)
    account = ilink.Account("bot", "owner", "fake-only")
    image = b"\xff\xd8" + b"test" * 32
    item = await client.upload_image(account, image)
    await client.send_image(account, "ctx", "img-1", item)
    geturl, upload, send = http.request.call_args_list
    ticket = geturl.kwargs["json"]
    assert geturl.args[1].endswith("/getuploadurl")
    assert ticket["to_user_id"] == "owner" and ticket["media_type"] == 1
    assert ticket["rawsize"] == len(image) and ticket["no_need_thumb"]
    assert upload.kwargs["headers"] == {"Content-Type": "application/octet-stream"}
    assert upload.kwargs["allow_redirects"] is False
    assert upload.args[1].host == "novac2c.cdn.weixin.qq.com"
    assert upload.args[1].query["encrypted_query_param"] == "some+value/="
    assert ticket["filesize"] == len(upload.kwargs["data"]) == item["image_item"]["mid_size"]
    key = bytes.fromhex(ticket["aeskey"])
    cipher = Cipher(algorithms.AES128(key), modes.ECB()).decryptor()
    raw = cipher.update(upload.kwargs["data"]) + cipher.finalize()
    unpad = PKCS7(128).unpadder()
    assert unpad.update(raw) + unpad.finalize() == image
    msg = send.kwargs["json"]["msg"]
    assert msg["item_list"] == [item] and msg["context_token"] == "ctx"
    assert item["type"] == 2
    media = item["image_item"]["media"]
    assert base64.b64decode(media["aes_key"]).decode() == ticket["aeskey"]
    assert media["encrypt_query_param"] == "response-param" and media["encrypt_type"] == 1


@pytest.mark.parametrize(
    "bad",
    [
        "https://evil.example/upload",
        "https://novac2c.cdn.weixin.qq.com.evil.example/",
        "http://novac2c.cdn.weixin.qq.com/x",
        "https://x@novac2c.cdn.weixin.qq.com/upload",
        "https://127.0.0.1/x",
        "https://novac2c.cdn.weixin.qq.com:444/x",
    ],
)
async def test_media_never_sends_bytes_to_unknown_hosts(live, bad):
    client = ilink.Client(Mock())
    client._post = AsyncMock(return_value={"upload_full_url": bad})
    with pytest.raises(ilink.ProtocolError):
        await client.upload_image(ilink.Account("b", "o", "fake"), b"\xff\xd8testing")
    client.http.request.assert_not_called()


async def test_media_obeys_dry_run(live, monkeypatch):
    monkeypatch.setattr(config, "DRY_RUN", True)
    client = ilink.Client(Mock())
    with pytest.raises(ilink.ProtocolError):
        await client.upload_image(ilink.Account("b", "o", "fake"), b"\xff\xd8testing")
    client.http.request.assert_not_called()
