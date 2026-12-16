"""Build one reader's edition. Only evidence records supply outbound URLs."""

import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import briefing_chat as chat
from news_utils import normalize_news_url

PAGE = 2850  # Leave room for the delivery footer and page number.
BATCH = 3
RISKS = {"CRITICAL": "紧急", "HIGH": "高风险", "MEDIUM": "中风险", "LOW": "低风险"}
CONFIDENCE = {"single_source": "单一来源", "corroborated": "多来源", "uncertain": "尚待核实"}
VIEWS = {
    "daily": "要闻",
    "full": "全文",
    "detail": "详情",
    "links": "原文",
    "risk": "风险观察",
    "search": "筛选结果",
    "card": "图卡",
    "index": "目录",
}
_LINK = re.compile(r"(?i)(?:[a-z][a-z0-9+.-]*://|www\.)\S+")


def clean(text, limit=0):
    text = " ".join(_LINK.sub("", str(text or "")).split())
    return (text[: limit - 1].rstrip() + "…") if limit and len(text) > limit else text


def country(story):
    name = clean(story.get("country"), 30)
    if name.lower() in ("", "未提供", "未知", "unknown", "n/a", "latam", "拉美地区"):
        return "拉美"
    return next((cn for cn, aliases in chat.COUNTRIES.items() if name.casefold() in aliases), name)


def references(bundle, story):
    records = {e["source_id"]: e for e in bundle.get("evidence", []) if e.get("source_id")}
    sources = []
    seen = set()
    for sid in story.get("source_ids", []):
        e = records.get(sid)
        if not e:
            continue
        url = normalize_news_url(e.get("url"))
        if url and url in seen:
            continue
        if url:
            seen.add(url)
        name = clean(e.get("source"), 64) or (urlsplit(url).hostname if url else "来源未注明")
        stamp = (e.get("published_at") or "")[:10]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", stamp):
            stamp = ""
        sources.append((name, stamp, url))
    # Prefer a publisher link over an aggregator or a record with no URL.
    return sorted(
        sources, key=lambda r: (not r[2], urlsplit(r[2] or "").hostname == "news.google.com")
    )


def byline(row):
    name, stamp, url = row
    label = "报道入口" if url and urlsplit(url).hostname == "news.google.com" else "原文"
    line = " · ".join(filter(None, [name, stamp]))
    if not url:
        return f"来源 · {line}（未保存可用链接）"
    if len(url) > PAGE:
        return f"来源 · {line}（链接过长，请按标题检索）"
    return f"{label} · {line}\n{url}"


def facts_of(story):
    seen = {clean(story.get("title"))}
    lines = []
    for fact in story.get("facts", []):
        s = clean(re.sub(r"^(标题|摘要)摘录（未核实）[：:]\s*", "", fact))
        if s and s not in seen:
            lines.append(s)
            seen.add(s)
    return lines


def _story(bundle, n, mode):
    s = chat.stories(bundle)[n - 1]
    rich = mode in ("full", "detail")
    raw = bundle.get("quality", {}).get("mode") == "extractive"
    risk = RISKS.get(s.get("risk")) or ("待评估" if mode == "risk" else "")
    flags = [country(s), risk]
    if rich:
        flags.append(CONFIDENCE.get(s.get("confidence")))
    head = " · ".join(filter(None, flags))
    rows = [f"{n}. {clean(s.get('title'))}"]
    if mode == "index":
        return rows[0]
    if mode != "links":
        rows.append(head)
        facts = facts_of(s)
        if rich:
            rows.extend("• " + x for x in facts)
        elif facts:
            rows.append(clean(" ".join(facts), 240))
        if raw and rich:
            rows.append("影响 · 尚未评估，请查阅原文核实。")
        if not raw:
            analysis = clean(s.get("analysis"), 0 if rich else 140)
            impact = clean(s.get("why_it_matters"), 0 if rich else 135)
            if analysis and analysis != impact:
                rows.append("分析 · " + analysis)
            if impact:
                rows.append("影响 · " + impact)
    refs = references(bundle, s)
    if not refs:
        rows.append("本条没有保存可用的原文链接。")
    else:
        rows.extend(byline(r) for r in (refs if rich or mode == "links" else refs[:1]))
        if len(refs) > 1 and not rich and mode != "links":
            rows.append(f"另有 {len(refs) - 1} 个来源，发「来源 {n}」查看。")
    return "\n".join(rows)


def _pack(blocks):
    """Keep normal stories together. Wrap long prose, never split a link."""
    pages = []
    page = ""
    for block in blocks:
        if len(block) <= PAGE:
            if page and len(page) + len(block) + 2 > PAGE:
                pages.append(page)
                page = ""
            page = (page + "\n\n" + block).strip()
            continue
        if page and len(page) > PAGE // 2:
            pages.append(page)
            page = ""
        elif page:
            page += "\n"
        for line in block.splitlines():
            if len(line) > PAGE and _LINK.search(line):
                line = "链接过长，请按标题检索。"
            while len(line) > PAGE:
                if page:
                    pages.append(page)
                    page = ""
                pages.append(line[:PAGE])
                line = line[PAGE:]
            if len(page) + len(line) + 1 > PAGE:
                pages.append(page)
                page = ""
            page = (page + "\n" + line).strip()
    if page:
        pages.append(page)
    return pages


@dataclass(frozen=True)
class Edition:
    bundle: dict
    mode: str
    ids: tuple
    pages: tuple
    start: int = 0
    cover: bool = False

    def mark(self, index):
        # Store only navigation state, never the user's free-text search.
        return json.dumps([self.mode, self.ids, index])

    def text(self, index, daily=False):
        count = len(self.pages)
        label = VIEWS[self.mode]
        top = f"拉美日报 · {self.bundle['report_date']} · {label}"
        if count > 1:
            top += f"  {index + 1}/{count}"
        footer = []
        if index + 1 < count and index + 1 >= self.start + BATCH:
            footer.append("发「下一页」接着读。")
        if self.ids and self.mode in ("daily", "search", "risk", "index") and index == count - 1:
            footer.append(f"发「详情 {self.ids[0]}」展开，发「原文」查链接。")
        if daily:
            footer.append("发「退订」停止推送。")
        return "\n\n".join(filter(None, [top, self.pages[index], "".join(footer)]))


def build(bundle, focus="", *, mode="daily", ids=None, start=0):
    stories = chat.stories(bundle)
    if not stories:
        if bundle.get("briefing") or mode == "card":
            return chat.digest(bundle)
        if mode != "full":
            return chat.digest(bundle) + "\n发「全文」查看已保存的文字日报。"
        blocks = [bundle.get("content") or bundle.get("summary") or "暂无正文。"]
        selected = ()
    else:
        if ids is None:
            selected = tuple(
                i for i, s in enumerate(stories, 1) if not focus or chat.matches(s, focus.split())
            )
            if mode == "risk":
                selected = tuple(i for i in selected if stories[i - 1].get("risk") != "LOW")
                rank = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2}
                selected = tuple(
                    sorted(selected, key=lambda i: rank.get(stories[i - 1].get("risk"), 3))
                )
        else:
            selected = tuple(i for i in ids if isinstance(i, int) and 1 <= i <= len(stories))
        if not selected:
            if ids:
                return "本期没有这个编号。请发「目录」查看。"
            if mode == "risk":
                return "本期筛选结果中没有中高风险或待评估的事项。发「全部」查看完整日报。"
            return f"拉美日报 · {bundle['report_date']}\n本期没有匹配内容。发「全部」查看完整日报。"
        subset = len(selected) != len(stories)
        raw = bundle.get("quality", {}).get("mode") == "extractive"
        b = bundle["briefing"]
        intro = []
        if subset and mode in ("daily", "full", "index", "search", "links", "risk"):
            intro.append(f"已筛选 · {len(selected)} 条，保留原编号。")
        if raw:
            intro.append("资料摘录，未经核实，未研判风险。")
        elif mode in ("daily", "full") and not subset:
            overall = RISKS.get(b.get("overall_risk"))
            if overall:
                intro.append(f"整体研判 · {overall}")
            summary = clean(
                b.get("executive_summary") or bundle.get("summary"), 0 if mode == "full" else 350
            )
            if summary:
                intro.append(summary)
        if mode == "risk":
            intro.append("按紧急、高、中、待评估排列。未评估不代表低风险。")
        blocks = ["\n".join(intro)] if intro else []
        if mode == "card":
            blocks.append(" · ".join(clean(stories[i - 1]["title"], 58) for i in selected[:3]))
            refs = references(bundle, stories[selected[0] - 1])
            if refs:
                blocks.append(byline(refs[0]))
        else:
            blocks.extend(_story(bundle, n, mode) for n in selected)
    pages = tuple(_pack(blocks))
    if start < 0 or start >= len(pages):
        return f"本次共 {len(pages)} 页，已到末页。发「日报」回到最新一期。"
    return Edition(
        bundle,
        mode,
        selected,
        pages,
        start,
        bool(selected and mode in ("daily", "full", "card") and not start),
    )


def resume(bundle, saved, requested):
    try:
        mode, ids, index = json.loads(saved)
        if mode not in VIEWS or not isinstance(ids, list) or not isinstance(index, int):
            raise ValueError
    except (TypeError, ValueError):
        return "请先发「日报」，再发「下一页」。"
    return build(
        bundle, mode=mode, ids=ids, start=index + 1 if requested is None else requested - 1
    )
