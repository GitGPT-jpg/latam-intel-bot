"""Conversation controls for one invited reader. Returns text and displayed report date."""

import asyncio
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import briefing_chat as chat
from config import config
from report_store import get_report_bundle
from weixin import live, state


async def reply(friend, text):
    fid = friend["id"]
    cmd = text.strip().lower().rstrip("？。！!?")
    if re.fullmatch(
        r"(请|麻烦)?(给我|帮我)?(看看|发一下|发|来一份|看一下)?(今天的?|今日|最新的?)?(拉美)?(日报|早报|简报)",
        cmd,
    ):
        cmd = "今天" if "今日" in cmd or "今天" in cmd else "日报"
    if cmd in {"今天有什么新闻", "拉美今天有什么新闻", "今天有什么大事", "今天拉美有什么大事"}:
        cmd = "今天"
    today = datetime.now(ZoneInfo(config.TIMEZONE)).date()
    if not cmd:
        return chat.HELP, ""
    if cmd in {"帮助", "菜单", "你好", "hi", "hello", "help", "开始"}:
        return chat.HELP, ""
    if cmd in {"订阅", "订阅日报", "退订", "取消订阅", "停止推送"}:
        enable = cmd.startswith("订阅")
        await state.update(fid, subscribed=int(enable))
        if not enable:
            return "已退订，不再主动推送。随时发「日报」仍可查看。", ""
        if config.WEIXIN_WATCH_REPORTS:
            return "已订阅。原服务发布新日报后尝试推送。超过 24 小时未互动时请发「日报」查看。", ""
        if not config.SCHEDULER_ENABLED:
            return "已记录订阅。当前自动出报未开启，暂时请发「日报」查看。", ""
        return (
            f"已订阅。每天 {config.DAILY_REPORT_HOUR:02d}:{config.DAILY_REPORT_MINUTE:02d}"
            f"（{config.TIMEZONE}）开始出报。超过 24 小时未互动可能收不到，发「日报」即可再查。",
            "",
        )
    if cmd in {"取消关注", "清空关注"}:
        await state.update(fid, focus="")
        return "已恢复全部主题。", ""
    if cmd in {"我的关注", "关注", "我的订阅"}:
        status = "已订阅" if friend["subscribed"] else "未订阅"
        return (
            f"{status}。关注范围 · {friend['focus'] or '全部'}。发送「关注 巴西 墨西哥」更改。",
            "",
        )
    if cmd.startswith("关注"):
        words = list(dict.fromkeys(re.split(r"[\s、,，]+", text[2:].strip())))
        if not 1 <= len(words) <= 5 or not all(re.fullmatch(r"[\w-]{1,20}", w) for w in words):
            return "请输入 1 至 5 个关键词，用空格分开。如「关注 巴西 汽车」。", ""
        focus = " ".join(words)
        await state.update(fid, focus=focus)
        return f"已保存关注范围 · {focus}。发「日报」查看，发「订阅」开启提醒。", ""
    if cmd in {"关闭ai", "清空对话"}:
        await state.update(fid, memory="", ai=0 if cmd == "关闭ai" else friend["ai"])
        return ("AI 问答已关闭，" if cmd == "关闭ai" else "") + "已清空上一轮问答。", ""
    if cmd == "开启ai":
        if not config.DEEPSEEK_API_KEY or not config.WEIXIN_AI_DAILY_LIMIT:
            return "暂未开放 AI 问答，可发「日报」「详情 1」查阅。", ""
        await state.update(fid, ai=1)
        return f"已开启 AI 问答。每天最多 {config.WEIXIN_AI_DAILY_LIMIT} 次。请勿发送隐私信息。", ""

    selected = None
    if cmd in {"昨天", "昨日日报", "昨日"}:
        selected = (today - timedelta(days=1)).isoformat()
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", cmd):
        selected = cmd
    elif cmd in {"今天", "今日", "今天的日报"}:
        selected = today.isoformat()
    if cmd in {"日报", "最新", "最新日报", "全部", "报告", "今日要闻"} or selected:
        bundle = await get_report_bundle(selected, read_only=True)
        if not bundle:
            return (
                f"{selected} 暂无日报，发「最新」看最近一期。" if selected else chat.NO_DATA
            ), ""
        return chat.digest(bundle, "" if cmd == "全部" else friend["focus"]), bundle["report_date"]

    # Follow-up numbers refer to the last report this reader saw, even after midnight.
    bundle = await get_report_bundle(friend["shown"] or None, read_only=True)
    if not bundle:
        return chat.NO_DATA, ""
    shown = bundle["report_date"]
    if (
        cmd in chat.COUNTRIES
        or re.fullmatch(r"(详情|来源|原文|第)?\s*\d{1,2}\s*条?", cmd)
        or not chat.stories(bundle)
    ):
        return chat.local_answer(bundle, cmd), shown
    fallback = chat.local_answer(bundle, text)
    if not friend["ai"]:
        return fallback + "\n如需 AI 追问，发「帮助」查看数据使用说明。", shown
    if not live() or not config.DEEPSEEK_API_KEY:
        return fallback, shown
    if not await state.take_ai_slot(fid, today.isoformat()):
        return "今天的 AI 额度已用完。\n" + fallback, shown
    try:
        prior = friend["memory"]
        result = await asyncio.wait_for(
            chat.ask(bundle, text, prior if prior.startswith(shown) else ""), timeout=35
        )
    except Exception:
        result = None
    if not result:
        return "未获得带有效出处的回答。\n" + fallback, shown
    await state.update(fid, memory=f"{shown} 问题 {text[:500]} 回答 {result[:900]}")
    return result, shown
