"""WSJ / BBC / Economist-inspired WhatsApp editorial formatter.

Converts structured daily briefings (`briefing` + `evidence` + `quality`) or raw
Markdown reports (weekly reports / fallback strings) into clean, mobile-first
WhatsApp messages:
- Native WhatsApp formatting (*bold*, _italic_, `badges`, > quote blocks)
- Zero raw Markdown escaping noise (\\:, \\_, \\., **, ###, [S001](<url>))
- Editorial newsroom desk grouping & country flag badges
- Atomic story-boundary chunking so no article is ever sliced in half
"""

from __future__ import annotations

import re
from datetime import date

from spanish_learning import (
    SPANISH_LEVELS,
    SPANISH_LEVEL_META,
    estimate_spanish_cefr,
    is_spanish_source,
    normalize_spanish_level,
)

_WEEKDAYS_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

_RISK_BADGES = {
    "CRITICAL": "🚨 `极高风险 CRITICAL`",
    "HIGH": "🔴 `高风险 HIGH`",
    "MEDIUM": "🟡 `中风险 MEDIUM`",
    "LOW": "🟢 `低风险 LOW`",
    "UNKNOWN": "⚪ `待评估`",
}

_RISK_SHORT = {
    "CRITICAL": "🚨 `极高`",
    "HIGH": "🔴 `高风险`",
    "MEDIUM": "🟡 `中风险`",
    "LOW": "🟢 `低风险`",
    "UNKNOWN": "⚪ `待评估`",
}

_RISK_PRIORITY = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2, "LOW": 1, "UNKNOWN": 0}

_CONFIDENCE_SHORT = {
    "corroborated": "✓ 多源印证",
    "single_source": "单一信源",
    "uncertain": "待核实",
}

# Newsroom desk grouping (ordered by strategic importance for Chinese readers)
_DESKS: list[tuple[str, str, set[str]]] = [
    ("china", "🇨🇳 *【中拉关系与中资动态】*", {"china_policy", "chinese_enterprises"}),
    ("geopolitics", "🌐 *【中美博弈与地缘外交】*", {"us_relations", "organizations"}),
    ("macro_politics", "🏛️ *【拉美政局与宏观经济】*", {"political_parties", "latam_general"}),
    ("risk", "⚠️ *【安全与营商风险雷达】*", {"risk_warning"}),
]

_COUNTRY_FLAGS: list[tuple[tuple[str, ...], str]] = [
    (("智利", "chile", "cl"), "🇨🇱"),
    (("巴西", "brazil", "brasil", "br"), "🇧🇷"),
    (("墨西哥", "mexico", "méxico", "mx"), "🇲🇽"),
    (("阿根廷", "argentina", "ar"), "🇦🇷"),
    (("哥伦比亚", "colombia", "co"), "🇨🇴"),
    (("秘鲁", "peru", "perú", "pe"), "🇵🇪"),
    (("委内瑞拉", "venezuela", "ve"), "🇻🇪"),
    (("古巴", "cuba", "cu"), "🇨🇺"),
    (("巴拿马", "panama", "panamá", "pa"), "🇵🇦"),
    (("厄瓜多尔", "ecuador", "ec"), "🇪🇨"),
    (("玻利维亚", "bolivia", "bo"), "🇧🇴"),
    (("乌拉圭", "uruguay", "uy"), "🇺🇾"),
    (("巴拉圭", "paraguay", "py"), "🇵🇾"),
    (("哥斯达黎加", "costa rica", "cr"), "🇨🇷"),
    (("萨尔瓦多", "el salvador", "sv"), "🇸🇻"),
    (("危地马拉", "guatemala", "gt"), "🇬🇹"),
    (("洪都拉斯", "honduras", "hn"), "🇭🇳"),
    (("尼加拉瓜", "nicaragua", "ni"), "🇳🇮"),
    (("多米尼加", "dominican", "do"), "🇩🇴"),
    (("海地", "haiti", "haití", "ht"), "🇭🇹"),
    (("圭亚那", "guyana", "gy"), "🇬🇾"),
    (("牙买加", "jamaica", "jm"), "🇯🇲"),
    (("中国", "china", "cn"), "🇨🇳"),
    (("美国", "united states", "us", "usa"), "🇺🇸"),
]

_COUNTRY_CODE_ZH = {
    "CL": "智利", "BR": "巴西", "MX": "墨西哥", "AR": "阿根廷",
    "CO": "哥伦比亚", "PE": "秘鲁", "VE": "委内瑞拉", "CU": "古巴",
    "PA": "巴拿马", "EC": "厄瓜多尔", "BO": "玻利维亚", "UY": "乌拉圭",
    "PY": "巴拉圭", "CR": "哥斯达黎加", "SV": "萨尔瓦多", "GT": "危地马拉",
    "HN": "洪都拉斯", "NI": "尼加拉瓜", "DO": "多米尼加", "HT": "海地",
    "GY": "圭亚那", "JM": "牙买加", "US": "美国", "CN": "中国",
}

_SOURCE_NAMES_ZH = {
    "WSJ World": "华尔街日报",
    "WSJ Markets": "华尔街日报·市场",
    "BBC Latin America": "BBC 拉美",
    "BBC Mundo": "BBC 西语",
    "Financial Times LatAm": "金融时报·拉美",
    "Financial Times World": "金融时报",
    "The Economist Americas": "经济学人",
    "NYT Americas": "纽约时报·美洲",
    "NYT World": "纽约时报",
    "Bloomberg Línea": "彭博拉美",
    "El País América": "西班牙国家报",
    "Dialogue Earth": "中外对话地球",
    "Dialogue Earth Español": "中外对话地球",
    "France 24 Americas": "法兰西24",
    "France 24 Español": "法兰西24",
    "Mercopress": "南大西洋通讯社",
    "Diario Financiero Chile": "智利财经日报",
    "La Tercera Chile": "智利第三版报",
    "La Nación Argentina": "阿根廷国家报",
    "Buenos Aires Times": "布宜诺斯艾利斯时报",
    "Mexico News Daily": "墨西哥每日新闻",
    "Folha São Paulo": "巴西圣保罗页报",
    "El Nacional Venezuela": "委内瑞拉国民报",
    "El Tiempo Colombia": "哥伦比亚时代报",
    "CIPER Chile": "智利调查报道中心",
    "Radio Universidad de Chile": "智利大学电台",
    "BioBioChile": "智利 BioBio 电台",
    "El Ciudadano Chile": "智利公民报",
    "CNBC World": "CNBC",
    "DW World": "德国之声",
    "Al Jazeera": "半岛电视台",
    "SCMP": "南华早报",
    "Xinhua World": "新华社",
    "NODAL": "拉美新闻网 NODAL",
}

_MD_UNESCAPE_RE = re.compile(r"\\([\\`*_{}\[\]()#+.!|~:-])")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(<?(https?://[^)>\s]+)>?\)")


def _clean_wa_prose(text: str) -> str:
    """Strip Markdown escapes and stray formatting markers for clean WhatsApp text."""
    s = _MD_UNESCAPE_RE.sub(r"\1", str(text or ""))
    # Neutralize raw asterisks/backticks inside prose so WhatsApp bold/code never breaks
    s = s.replace("*", "").replace("`", "'")
    return " ".join(s.split()).strip()


def _format_date_zh(iso_date: str) -> str:
    try:
        d = date.fromisoformat(iso_date)
        return f"{d.year}年{d.month}月{d.day}日（{_WEEKDAYS_ZH[d.weekday()]}）"
    except Exception:
        return iso_date


def _country_flag(country: str) -> str:
    c = (country or "").strip().lower()
    if not c:
        return "🌎"
    for aliases, flag in _COUNTRY_FLAGS:
        if c in aliases or any(alias in c for alias in aliases if len(alias) > 2):
            return flag
    return "🌎"


def _country_label(country: str) -> str:
    raw = (country or "").strip()
    if not raw or raw == "未提供":
        return "拉美区域"
    return _COUNTRY_CODE_ZH.get(raw.upper(), raw)


def _source_label(source: str) -> str:
    raw = (source or "").strip()
    return _SOURCE_NAMES_ZH.get(raw, raw or "公开信源")


_CHINA_DESK_SIGNALS = (
    "中国", "中资", "中方", "北京", "华商", "华为", "比亚迪", "中企", "中拉",
    "中智", "中巴", "中墨", "中阿", "中秘", "钱凯", "使馆", "一带一路",
    "china", "chinese", "beijing", "huawei", "byd", "chancay", "brics",
)


def _desk_for_story(story: dict) -> str:
    t = str(story.get("topic") or "").strip().lower()
    if t in {"china_policy", "chinese_enterprises"}:
        # Guard against mis-tagged non-China stories landing in the China desk
        text = " ".join([
            str(story.get("title") or ""),
            " ".join(str(f) for f in (story.get("facts") or [])),
        ]).lower()
        if any(sig in text for sig in _CHINA_DESK_SIGNALS):
            return "china"
        return "macro_politics"
    for desk_id, _, topics in _DESKS:
        if t in topics:
            return desk_id
    return "macro_politics"


def _format_lead_quote(summary: str) -> str:
    """Format executive summary cleanly inside WhatsApp quote blocks with readable line breaks."""
    clean = _clean_wa_prose(summary)
    if not clean:
        return "> 本期暂无导读。"
    # Break enumerated "其一/其二/其三/其四" or "一是/二是/三是" clauses onto scannable bullet lines
    formatted = re.sub(
        r"[；;。]\s*(其[一二三四五六]|第[一二三四五六]|[一二三四五六]是)[，,：:]",
        r"。\n>\n> • *\1*，",
        clean,
    )
    formatted = re.sub(
        r"([：:])\s*(其一|第一|一是)[，,：:]",
        r"\1\n>\n> • *\2*，",
        formatted,
    )
    lines = formatted.split("\n")
    return "\n".join(line if line.startswith(">") else f"> {line}" for line in lines)


def _resolve_story_spanish_level(story: dict, ev_index: dict[str, dict]) -> str:
    lvl = normalize_spanish_level(story.get("spanish_level"))
    if lvl:
        return lvl
    source_sample = " ".join(
        f"{ev_index[sid].get('title', '')} {ev_index[sid].get('description', '')}"
        for sid in (story.get("source_ids") or [])
        if sid in ev_index
    )
    return estimate_spanish_cefr(
        f"{source_sample} {story.get('title', '')} {story.get('analysis', '')}",
        topic=str(story.get("topic") or ""),
        risk=str(story.get("risk") or ""),
    )


def _story_spanish_source_label(story: dict, ev_index: dict[str, dict]) -> str:
    """Return the first native Spanish outlet label if any cited source is in Spanish."""
    for sid in story.get("source_ids") or []:
        row = ev_index.get(sid)
        if not row:
            continue
        if is_spanish_source(
            row.get("source", ""), row.get("url", ""), row.get("title", ""), row.get("description", "")
        ):
            return _source_label(row.get("source", ""))
    return ""


def _render_story_card(index_num: int, story: dict, ev_index: dict[str, dict]) -> str:
    flag = _country_flag(story.get("country", ""))
    country = _country_label(story.get("country", ""))
    title = _clean_wa_prose(story.get("title", ""))
    risk_badge = _RISK_SHORT.get(story.get("risk", "UNKNOWN"), "⚪ `待评估`")
    conf_label = _CONFIDENCE_SHORT.get(story.get("confidence", "single_source"), "单一信源")
    es_level = _resolve_story_spanish_level(story, ev_index)
    es_meta = SPANISH_LEVEL_META[es_level]

    # Resolve source labels and deduplicated clean links (prefer Spanish native links first for learning)
    source_names: list[str] = []
    source_links: list[tuple[str, str, bool]] = []
    seen_names: set[str] = set()
    seen_urls: set[str] = set()
    for sid in story.get("source_ids") or []:
        row = ev_index.get(sid)
        if not row:
            continue
        label = _source_label(row.get("source", ""))
        if label not in seen_names:
            seen_names.add(label)
            source_names.append(label)
        url = (row.get("url") or "").strip()
        if url and url not in seen_urls:
            seen_urls.add(url)
            es_native = is_spanish_source(
                row.get("source", ""), url, row.get("title", ""), row.get("description", "")
            )
            source_links.append((label, url, es_native))
    # Sort so native Spanish article links appear first, keep up to 2 links per card
    source_links.sort(key=lambda item: (not item[2],))
    source_links = source_links[:2]

    sources_str = " / ".join(source_names[:3]) if source_names else "多源聚合"
    if len(source_names) > 3:
        sources_str += f" 等{len(source_names)}家"

    lines = [f"{flag} *{index_num:02d}｜{title}*"]
    es_headline = _clean_wa_prose(story.get("spanish_headline") or "")
    if es_headline:
        lines.append(f"_🇪🇸 {es_headline}_")
    lines.extend([
        f"{risk_badge} · {es_meta['badge']} · {country} · {conf_label} · _{sources_str}_",
        "",
        "*▪ 核心事实*",
    ])
    for fact in story.get("facts") or []:
        clean_fact = _clean_wa_prose(fact)
        if clean_fact:
            lines.append(f"▸ {clean_fact}")

    analysis = _clean_wa_prose(story.get("analysis", ""))
    if analysis:
        lines.extend(["", "*▪ 深度解析*", f"> {analysis}"])

    impact = _clean_wa_prose(story.get("why_it_matters", ""))
    if impact:
        lines.extend(["", f"💡 *中国视角 / 关注要点*：{impact}"])

    # Compact Spanish study corner (CEFR level + high-frequency vocab + 1 bilingual sentence)
    raw_vocab = story.get("spanish_vocab") or []
    clean_vocab = [_clean_wa_prose(v) for v in raw_vocab if _clean_wa_prose(v)][:3]
    es_sentence = _clean_wa_prose(story.get("spanish_sentence") or "")
    if clean_vocab or es_sentence:
        lines.extend(["", f"📖 *西语精读* `{es_meta['short']}`"])
        if clean_vocab:
            lines.append("• 词组：" + " ｜ ".join(clean_vocab))
        if es_sentence:
            lines.append(f"• 例句：_{es_sentence}_")

    if source_links:
        if len(source_links) == 1:
            lbl, url, is_es = source_links[0]
            lang_tag = " · 西语原文" if is_es else ""
            lines.append(f"🔗 原文（{lbl}{lang_tag}）：{url}")
        else:
            lines.append("🔗 原文参考：")
            for lbl, url, is_es in source_links:
                lang_tag = " · 西语原文" if is_es else ""
                lines.append(f"• {lbl}{lang_tag}：{url}")

    return "\n".join(lines)


def _render_spanish_graded_index(
    numbered_all: list[tuple[int, dict]],
    ev_index: dict[str, dict],
) -> str:
    """Build the DELE/CEFR graded reading index grouped from A2 -> C1."""
    if not numbered_all:
        return ""
    buckets: dict[str, list[tuple[int, dict]]] = {lvl: [] for lvl in SPANISH_LEVELS}
    for num, story in numbered_all:
        lvl = _resolve_story_spanish_level(story, ev_index)
        buckets[lvl].append((num, story))

    lines = [
        "━━━━━━━━━━━━━━━━━━",
        "🇪🇸 *【今日西语分级阅读指南 · DELE/CEFR】*",
        "_按西语阅读难度由浅入深分类，方便按水平选读与精学：_",
    ]
    for lvl in SPANISH_LEVELS:
        items = buckets[lvl]
        if not items:
            continue
        meta = SPANISH_LEVEL_META[lvl]
        lines.extend(["", meta["heading"]])
        for num, story in items:
            flag = _country_flag(story.get("country", ""))
            clean_title = _clean_wa_prose(story.get("title", ""))
            if len(clean_title) > 34:
                clean_title = clean_title[:33].rstrip("，、：: ") + "…"
            es_src = _story_spanish_source_label(story, ev_index)
            tag = f"西语原文·{es_src}" if es_src else "双语精编"
            lines.append(f"• *{num:02d}*｜{flag} {clean_title}（_{tag}_）")
    return "\n".join(lines)


def render_whatsapp_briefing_chunks(
    briefing: dict,
    evidence: list[dict],
    quality: dict | None = None,
    *,
    max_chunk_chars: int = 3500,
) -> list[str]:
    """Render a validated structured briefing into cohesive WSJ/BBC WhatsApp cards."""
    report_date = str(briefing.get("report_date") or "")
    date_zh = _format_date_zh(report_date)
    overall_risk = str(briefing.get("overall_risk") or "UNKNOWN")
    risk_badge = _RISK_BADGES.get(overall_risk, "⚪ `待评估`")
    exec_summary = _clean_wa_prose(briefing.get("executive_summary", ""))
    stories = list(briefing.get("stories") or [])

    ev_index = {
        row["source_id"]: row
        for row in evidence
        if isinstance(row, dict) and row.get("source_id")
    }

    # Group stories into editorial desks and sort each desk by severity then corroboration
    grouped: dict[str, list[dict]] = {desk_id: [] for desk_id, _, _ in _DESKS}
    for story in stories:
        desk_id = _desk_for_story(story)
        grouped[desk_id].append(story)

    ordered_desks: list[tuple[str, list[tuple[int, dict]]]] = []
    numbered_all: list[tuple[int, dict]] = []
    toc_lines: list[str] = []
    seq = 1
    for desk_id, desk_header, _ in _DESKS:
        desk_stories = grouped[desk_id]
        if not desk_stories:
            continue
        desk_stories.sort(
            key=lambda s: (
                _RISK_PRIORITY.get(str(s.get("risk", "UNKNOWN")), 0),
                len(s.get("source_ids") or []),
            ),
            reverse=True,
        )
        numbered: list[tuple[int, dict]] = []
        for s in desk_stories:
            flag = _country_flag(s.get("country", ""))
            short_risk = _RISK_SHORT.get(s.get("risk", "UNKNOWN"), "")
            es_lvl = _resolve_story_spanish_level(s, ev_index)
            es_badge = SPANISH_LEVEL_META[es_lvl]["badge"]
            clean_title = _clean_wa_prose(s.get("title", ""))
            toc_lines.append(f"{seq:02d}. {flag} {clean_title} {short_risk} · {es_badge}")
            numbered.append((seq, s))
            numbered_all.append((seq, s))
            seq += 1
        ordered_desks.append((desk_header, numbered))

    # --- Block 0: Masthead + Executive Lead + Table of Contents ---
    masthead_lines = [
        "🌎 *拉美政经情报日报 · LATAM BRIEF*",
        f"📅 {date_zh} ｜ {risk_badge}",
        "━━━━━━━━━━━━━━━━━━",
        "",
        "📌 *【总编导读 · THE LEAD】*",
        _format_lead_quote(exec_summary),
    ]
    if toc_lines:
        masthead_lines.extend(["", "🗂️ *【今日要闻速览】*", *toc_lines])
    masthead_block = "\n".join(masthead_lines)

    # --- Atomic story blocks (never split mid-story) ---
    atomic_blocks: list[str] = [masthead_block]
    for desk_header, numbered_stories in ordered_desks:
        for pos, (num, story) in enumerate(numbered_stories):
            card = _render_story_card(num, story, ev_index)
            if pos == 0:
                block = f"━━━━━━━━━━━━━━━━━━\n{desk_header}\n\n{card}"
            else:
                block = f"──────────────────\n{card}"
            atomic_blocks.append(block)

    # --- Spanish CEFR Graded Reading Guide ---
    spanish_index_block = _render_spanish_graded_index(numbered_all, ev_index)
    if spanish_index_block:
        atomic_blocks.append(spanish_index_block)

    # --- Colophon / Editorial Footer ---
    total_src = (quality or {}).get("total_sources", len(evidence))
    indep_dom = (quality or {}).get("independent_domains", 0)
    corrob_cnt = sum(1 for s in stories if s.get("confidence") == "corroborated")
    mode = (quality or {}).get("mode", "model")
    if mode == "model":
        footer = (
            "━━━━━━━━━━━━━━━━━━\n"
            f"📊 *本期采编覆盖*：监测 {total_src} 条国际与拉美主流信源"
            + (f"（{indep_dom} 个独立媒体域名）" if indep_dom else "")
            + f"，精编 {len(stories)} 篇深度报道"
            + (f"（{corrob_cnt} 篇跨源印证）" if corrob_cnt else "")
            + "。\n"
            "_拉美政经情报编辑部自动编撰 · 商业与合规决策建议结合原文核查_"
        )
    else:
        footer = (
            "━━━━━━━━━━━━━━━━━━\n"
            f"📊 *本期采编说明*：当前为降级汇编模式（收录 {total_src} 条原始素材），"
            "建议稍后重跑或查阅原文。"
        )
    atomic_blocks.append(footer)

    # --- Pack atomic blocks into well-balanced WhatsApp chunks ---
    # Reserve space for pagination footer (~26 chars)
    budget = max(800, max_chunk_chars - 40)
    chunks: list[str] = []
    current_parts: list[str] = []
    current_len = 0

    for block in atomic_blocks:
        sep_len = 2 if current_parts else 0
        if current_parts and current_len + sep_len + len(block) > budget:
            chunks.append("\n\n".join(current_parts))
            current_parts = [block]
            current_len = len(block)
        else:
            if len(block) > budget:
                # Rare safety split if a single huge card exceeds budget
                if current_parts:
                    chunks.append("\n\n".join(current_parts))
                    current_parts = []
                    current_len = 0
                chunks.extend(_split_plain_chunks(block, budget))
            else:
                current_parts.append(block)
                current_len += sep_len + len(block)

    if current_parts:
        chunks.append("\n\n".join(current_parts))

    total_pages = len(chunks)
    if total_pages > 1:
        paginated: list[str] = []
        for idx, chunk in enumerate(chunks, 1):
            if idx < total_pages:
                tag = f"\n\n_— 第 {idx}/{total_pages} 篇 · 续下条 —_"
            else:
                tag = f"\n\n_— 全文完（{idx}/{total_pages}）—_"
            paginated.append(chunk + tag)
        return paginated

    return chunks


def markdown_to_whatsapp(
    markdown_text: str,
    brief_type: str = "日报",
    brief_date: str = "",
    *,
    max_chunk_chars: int = 3500,
) -> list[str]:
    """Convert legacy/weekly Markdown text into clean, escape-free WhatsApp chunks."""
    text = (markdown_text or "").replace("\r\n", "\n")

    # Convert [label](<url>) -> label：url
    text = _MD_LINK_RE.sub(lambda m: f"{m.group(1)}（{m.group(2)}）", text)
    # Remove backslash escapes from render_markdown (\:, \_, \., \-, etc.)
    text = _MD_UNESCAPE_RE.sub(r"\1", text)
    # Convert Markdown headings (# / ## / ###) to WhatsApp *bold*
    text = re.sub(r"(?m)^#{1,2}\s+(.+)$", r"*\1*", text)
    text = re.sub(r"(?m)^###\s+(.+)$", r"▸ *\1*", text)
    # Convert **bold** to WhatsApp *bold*
    text = re.sub(r"\*\*([^*\n]+)\*\*", r"*\1*", text)
    # Clean horizontal rules
    text = re.sub(r"(?m)^-{3,}\s*$", "──────────────────", text)
    # Replace leading `- ` bullet with sleek `▸ `
    text = re.sub(r"(?m)^-\s+", "▸ ", text)
    # Collapse excess blank lines
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    if not text.startswith(("🌎", "📰", "📊", "📋")):
        date_str = _format_date_zh(brief_date) if brief_date else ""
        head = (
            f"🌎 *拉美政经情报{brief_type} · {date_str}*\n━━━━━━━━━━━━━━━━━━\n\n"
            if date_str
            else f"🌎 *拉美政经情报{brief_type}*\n━━━━━━━━━━━━━━━━━━\n\n"
        )
        text = head + text

    chunks = _split_plain_chunks(text, max_chunk_chars - 40)
    if len(chunks) > 1:
        total = len(chunks)
        return [
            chunk + (f"\n\n_— 第 {i}/{total} 篇 · 续下条 —_" if i < total else f"\n\n_— 全文完（{i}/{total}）—_")
            for i, chunk in enumerate(chunks, 1)
        ]
    return chunks


def _split_plain_chunks(text: str, max_length: int = 3500) -> list[str]:
    if len(text) <= max_length:
        return [text] if text.strip() else []
    chunks: list[str] = []
    remaining = text.strip()
    while remaining:
        if len(remaining) <= max_length:
            chunks.append(remaining)
            break
        pos = remaining.rfind("\n\n", 0, max_length)
        if pos == -1:
            pos = remaining.rfind("\n", 0, max_length)
        if pos == -1:
            pos = max_length
        part = remaining[:pos].strip()
        if part:
            chunks.append(part)
        remaining = remaining[pos:].strip()
    return chunks
