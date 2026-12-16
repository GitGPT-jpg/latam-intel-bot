"""Local admin CLI. No web surface or plaintext credential arguments."""

import argparse
import asyncio
import getpass
import sqlite3
import sys
import tempfile
from pathlib import Path

import aiohttp
import qrcode
from qrcode.image.pure import PyPNGImage

from weixin import live, state
from weixin.bind import bind
from weixin.ilink import Client, ProtocolError


def show_code(folder, kind, content):
    qr = qrcode.QRCode(border=4)
    qr.add_data(content)
    qr.make(fit=True)
    if kind == "operator":
        print("第一个码只给管理员本人，用已实名的微信扫码授权。切勿转发。")
    else:
        path = folder / "reader.png"
        with path.open("xb") as out:
            path.chmod(0o600)
            qr.make_image(image_factory=PyPNGImage).save(out)
        print(f"读者绑定码。只给本次受邀人使用，命令结束后自动清理图片。\n{path}")
    qr.print_ascii(invert=True)


async def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m weixin")
    subs = parser.add_subparsers(dest="action", required=True)
    demo = subs.add_parser("demo", help="离线体验虚构日报，支持连续输入多条消息")
    demo.add_argument("questions", nargs="*")
    check = subs.add_parser("check", help="检查日报库或微信域名，不申请绑定码")
    check.add_argument("--network", action="store_true")
    check.add_argument("--database", action="store_true", help="只读检查原日报数据库")
    worker = subs.add_parser("worker", help="独立收发微信，只读原日报库，不启动网站或 WhatsApp")
    worker.add_argument("--live", action="store_true", required=True)
    worker.add_argument("--watch-reports", action="store_true", help="向已订阅读者推送新出日报")
    subs.add_parser("list", help="仅列出本地代号和订阅状态")
    command = subs.add_parser("bind", help="管理员实名授权后请朋友扫码")
    command.add_argument("alias", help="本地代号，使用字母、数字、下划线或短横线")
    command.add_argument("--self", action="store_true", help="仅用于绑定管理员本人")
    command.add_argument("--live", action="store_true", help="允许向微信发起绑定")
    revoke = subs.add_parser("revoke", help="删除该读者本地授权和偏好")
    revoke.add_argument("alias")
    revoke.add_argument("--confirm", action="store_true", required=True)
    args = parser.parse_args(argv)
    if args.action == "worker":
        from weixin.worker import serve

        await serve(watch_reports=args.watch_reports)
        return
    if args.action in ("demo", "check"):
        from weixin import preview

        if args.action == "demo":
            await preview.demo(args.questions)
            return
        if not args.network and not args.database:
            parser.error("check 需要 --network 或 --database")
        if args.database:
            from weixin.worker import inspect_database

            latest = await inspect_database()
            if latest:
                await preview.check_edition(latest)
        if args.network and not await preview.check():
            raise ProtocolError("请在可连接微信的主机上重试。")
        return
    if args.action == "bind":
        if not args.live or not live():
            raise ProtocolError("绑定需要 --live、WEIXIN_ENABLED=true 和 DRY_RUN=false。")
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise ProtocolError("只允许在交互终端绑定，禁止重定向二维码。")
    if args.action != "list" and not state.valid_alias(args.alias):
        raise ProtocolError("代号只支持 1 至 32 位英文字母、数字、下划线或短横线。")
    if args.action != "bind" and not (state.directory() / "friends.db").is_file():
        print("暂无读者。")
        return
    await state.init()
    if args.action == "list":
        rows = await state.readers()
        if not rows:
            print("暂无读者。")
        for row in rows:
            subscription = "已订阅" if row["subscribed"] else "未订阅"
            seen = "已互动" if row["last_seen"] else "等待首条消息"
            print(
                row["alias"],
                subscription,
                seen,
                "最近日报",
                row["last_daily"] or "无",
                "最近图卡",
                row["last_card"] or "无",
            )
    elif args.action == "revoke":
        print(
            "已撤销本地访问，请同时在微信中解绑。"
            if await state.revoke(args.alias)
            else "没有找到该代号。"
        )
    else:
        if any(row["alias"] == args.alias for row in await state.readers()):
            raise ProtocolError("代号已使用，请更换代号或先撤销旧授权。")
        with tempfile.TemporaryDirectory(dir=state.directory()) as folder:

            def show(kind, content):
                show_code(Path(folder), kind, content)

            def pin():
                return getpass.getpass(
                    "请扫码者本人在可信终端输入微信 ClawBot 绑定 PIN，不要转发验证码："
                )

            async with aiohttp.ClientSession(trust_env=True) as http:
                account = await bind(Client(http), show, pin, personal=args.self)
        await state.add(args.alias, account)
        print("已绑定。请在微信 ClawBot 发送「日报」，发送「订阅」可开启定时提醒。")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except ProtocolError as exc:
        sys.exit(str(exc))
    except sqlite3.IntegrityError:
        sys.exit("该账号或代号已存在，未覆盖原有授权。")
    except (KeyboardInterrupt, EOFError):
        sys.exit("已取消。")
    except Exception as exc:
        sys.exit(f"操作失败，已隐藏敏感信息。请检查网络和本地目录权限。({type(exc).__name__})")
