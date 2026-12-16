"""Conversation controls for one invited reader. Returns text and displayed report date."""

import asyncio
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import briefing_chat as chat
from config import config
from weixin import live, state
from weixin.edition import Edition, build, clean, references, resume
from weixin.reports import get_report_bundle


async def _week(today, focus):
    days = [(today - timedelta(days=i)).isoformat() for i in range(7)]
    editions = await asyncio.gather(
        *(get_report_bundle(day) for day in days), return_exceptions=True
    )
    entries = []
    for day, bundle in zip(days, editions):
        if not isinstance(bundle, dict):
            continue
        for story in chat.stories(bundle):
            if focus and not chat.matches(story, focus.split()):
                continue
            title = clean(story.get("title"), 105)
            refs = references(bundle, story)
            url = refs[0][2] if refs else ""
            label = " · 摘录" if bundle.get("quality", {}).get("mode") == "extractive" else ""
            line = f"{day}{label}\n{title}"
            if url and len(url) <= 320:
                line += "\n" + url
            entries.append(line)
            break
    if not entries:
        return "近七日未找到可读的匹配条目。发「日报」查最近一期。"
    return (
        f"拉美七日回顾 · {days[-1]} 至 {days[0]}\n"
        f"从 {len(entries)} 期日报各选一条。发送日期查看当期详情及来源。\n\n" + "\n\n".join(entries)
    )


async def reply(friend, text):
    """Text projection for the offline CLI and callers without a media adapter."""
    result, day = await compose(friend, text)
    if isinstance(result, Edition):
        return "\n\n".join(result.text(i) for i in range(result.start, len(result.pages))), day
    return result, day


async def compose(friend, text):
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
    if cmd in {"周报", "本周", "七日回顾", "最近一周", "近七天"}:
        return await _week(today, friend["focus"]), ""
    if cmd in {"纯文字", "关闭图片", "图文", "开启图片"}:
        enabled = cmd in {"图文", "开启图片"}
        await state.set_images(fid, enabled)
        return (
            "已开启图文日报。发「日报」查看。" if enabled else "已切换纯文字。发「图文」可恢复。"
        ), ""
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
    if (
        cmd
        in {
            "日报",
            "最新",
            "最新日报",
            "全部",
            "报告",
            "今日要闻",
            "发报告",
            "发送",
            "send",
            "report",
        }
        or selected
    ):
        bundle = await get_report_bundle(selected)
        if not bundle:
            return (
                f"{selected} 暂无日报，发「最新」看最近一期。" if selected else chat.NO_DATA
            ), ""
        return build(bundle, "" if cmd == "全部" else friend["focus"]), bundle["report_date"]

    # Follow-up numbers refer to the last report this reader saw, even after midnight.
    bundle = await get_report_bundle(friend["shown"] or None)
    if not bundle:
        return chat.NO_DATA, ""
    shown = bundle["report_date"]
    page = re.fullmatch(r"第?\s*([1-9]\d{0,3})\s*页", cmd)
    if cmd in {"下一页", "继续", "下页"} or page:
        bookmark = friend["bookmark"] if "bookmark" in friend.keys() else ""
        return resume(bundle, bookmark, int(page[1]) if page else None), shown
    modes = {
        "全文": "full",
        "完整日报": "full",
        "日报全文": "full",
        "完整版": "full",
        "原文": "links",
        "链接": "links",
        "来源": "links",
        "原文链接": "links",
        "目录": "index",
        "速览": "index",
        "风险": "risk",
        "风险预警": "risk",
        "图卡": "card",
        "图片": "card",
        "头图": "card",
        "海报": "card",
    }
    if cmd in modes:
        focus = "" if cmd == "目录" else friend["focus"]
        return build(bundle, focus, mode=modes[cmd]), shown
    item = re.fullmatch(r"(详情|来源|原文|链接|图卡|图片|海报|第)?\s*(\d{1,2})\s*条?", cmd)
    if item and chat.stories(bundle):
        mode = {
            "来源": "links",
            "原文": "links",
            "链接": "links",
            "图卡": "card",
            "图片": "card",
            "海报": "card",
        }.get(item[1], "detail")
        return build(bundle, mode=mode, ids=[int(item[2])]), shown
    if cmd in chat.COUNTRIES:
        return build(bundle, cmd, mode="search"), shown
    if cmd.startswith("搜索"):
        term = cmd[2:].strip()
        if not 1 <= len(term) <= 64:
            return "请发送简短关键词，例如「搜索 关税」。", ""
        return build(bundle, term, mode="search"), shown
    if not chat.stories(bundle):
        return chat.local_answer(bundle, cmd), shown
    fallback = chat.local_answer(bundle, text)
    if not friend["ai"]:
        terms = [cn for cn in chat.COUNTRIES if cn in text] or [text.strip()]
        if any(chat.matches(s, terms) for s in chat.stories(bundle)):
            return build(bundle, " ".join(terms), mode="search"), shown
        return fallback + "\n发「搜索 关税」查关键词，或发「帮助」看全部用法。", shown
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
