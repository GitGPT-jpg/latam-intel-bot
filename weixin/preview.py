"""Offline sample conversation and an optional credential-free connectivity check."""

import asyncio
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import aiohttp

import database
from config import config
from report_store import save_report_bundle
from weixin import state
from weixin.chat import reply
from weixin.ilink import Account, ORIGIN, VERIFY


async def check_edition(bundle):
    """Exercise the installed renderer with the real report, without sending or saving it."""
    from weixin.edition import Edition, build

    try:
        edition = build(bundle)
        if not isinstance(edition, Edition) or not edition.cover:
            return
        links = sum(
            line.startswith(("https://", "http://"))
            for page in edition.pages
            for line in page.splitlines()
        )
        print(
            f"微信排版 · {len(edition.ids)} 条 · {links} 个链接 · {len(edition.pages)} 页",
            flush=True,
        )
    except Exception as exc:
        print(f"本期排版检查失败（{type(exc).__name__}）。请核对日报格式。", flush=True)
        return
    try:
        from weixin.card import render

        jpeg = await asyncio.to_thread(render, edition)
        print(f"本机图卡已生成 · {len(jpeg) // 1024} KB · 未上传或发送", flush=True)
    except Exception as exc:
        print(f"本机图卡生成失败（{type(exc).__name__}），仍可发送文字。", flush=True)


async def demo(questions):
    """Exercise real reader commands in a disposable, separate pair of databases."""
    original = (
        database.DB_PATH,
        config.WEIXIN_STATE_DIR,
        config.DRY_RUN,
        config.DEEPSEEK_API_KEY,
        config.WEIXIN_LOCAL_API_PORT,
    )
    with tempfile.TemporaryDirectory() as temp:
        try:
            database.DB_PATH = str(Path(temp) / "sample.db")
            config.WEIXIN_STATE_DIR = str(Path(temp) / "private")
            config.DRY_RUN, config.DEEPSEEK_API_KEY = True, ""
            config.WEIXIN_LOCAL_API_PORT = ""
            await database.init_db()
            await state.init()
            fid = await state.add("demo", Account("example-bot", "example-reader", "offline"))
            date = datetime.now(ZoneInfo(config.TIMEZONE)).date().isoformat()
            items = [
                {
                    "country": "BR",
                    "title": "巴西某港口试行分时预约",
                    "facts": ["试点覆盖两个时段。"],
                    "why_it_matters": "缺少吞吐量对照，暂时无法判断交货期是否缩短。",
                    "source_ids": ["S001"],
                },
                {
                    "country": "MX",
                    "title": "墨西哥某地讨论数字申报",
                    "facts": ["方案处于征求意见阶段。"],
                    "why_it_matters": "材料中没有生效日期，需等待正式公告。",
                    "source_ids": ["S002"],
                },
            ]
            evidence = [
                {
                    "source_id": item["source_ids"][0],
                    "source": "虚构示例",
                    "url": f"https://example.org/demo/{i}",
                }
                for i, item in enumerate(items, 1)
            ]
            await save_report_bundle(
                date, "演示", "演示", "UNKNOWN", {"stories": items}, evidence, {}
            )
            print("虚构演示 · 无真实新闻，无模型调用，不连接微信，退出即清除。")
            for message in questions or ["日报", "第2条", "关注 巴西", "日报", "来源 1"]:
                answer, shown = await reply(await state.get(fid), message)
                if shown:
                    await state.update(fid, shown=shown)
                print(f"\n你 › {message}\n助手 › {answer}")
        finally:
            (
                database.DB_PATH,
                config.WEIXIN_STATE_DIR,
                config.DRY_RUN,
                config.DEEPSEEK_API_KEY,
                config.WEIXIN_LOCAL_API_PORT,
            ) = original


async def check():
    """GET origins only. A root page response does not certify API or account access."""
    good = True
    async with aiohttp.ClientSession(
        trust_env=True, timeout=aiohttp.ClientTimeout(total=10)
    ) as http:
        for name, url in (("管理员授权", VERIFY.split("/security/")[0]), ("微信消息", ORIGIN)):
            try:
                async with http.get(url + "/", allow_redirects=False) as res:
                    print(f"{name} · {url}  HTTP {res.status}")
                    good &= res.status < 500 and res.status not in {401, 403, 429}
            except aiohttp.ClientHttpProxyError as exc:
                print(f"{name} · 代理拒绝连接（HTTP {exc.status}）")
                good = False
            except Exception as exc:
                print(f"{name} · 连接失败（{type(exc).__name__}）")
                good = False
    print("仅检查域名连通性，仍需实际扫码和私聊验证。")
    return good
