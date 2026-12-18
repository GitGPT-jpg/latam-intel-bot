"""
报告生成模块 - 调用 DeepSeek API 生成日报和周报
"""

import asyncio
import json
import logging
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
import pytz
from article_enricher import enrich_evidence_articles, prioritize_news_for_briefing
from llm import create_llm_client
from spanish_learning import estimate_spanish_cefr, normalize_spanish_level
from briefing import (
    MAX_STORIES,
    build_evidence,
    build_prompt,
    coverage_metrics,
    deterministic_fallback,
    render_markdown,
    validate_briefing,
)
from report_store import save_report_bundle
from config import config
from database import (
    get_recent_news,
    get_recent_daily_reports,
    save_weekly_report,
)
from prompts import WEEKLY_REPORT_SYSTEM, WEEKLY_REPORT_USER_TEMPLATE

logger = logging.getLogger(__name__)

# DeepSeek 使用 OpenAI 兼容 SDK
llm_client = None


def use_model() -> bool:
    """Whether the model pipeline can run. Centralized here so both report
    generators share a single source of truth for DRY_RUN and key presence."""
    return not (config.DRY_RUN or not config.DEEPSEEK_API_KEY)

def get_llm_client():
    global llm_client
    if llm_client is None:
        llm_client = create_llm_client()
    return llm_client


def _format_news_for_prompt(news_items: list[dict]) -> str:
    """将新闻列表格式化为 LLM 输入文本"""
    topic_groups: dict[str, list] = {}
    for item in news_items:
        topic = item.get("topic", "other")
        if topic not in topic_groups:
            topic_groups[topic] = []
        topic_groups[topic].append(item)

    lines = []
    topic_names = {k: v["name"] for k, v in config.SEARCH_TOPICS.items()}

    for topic, items in topic_groups.items():
        topic_label = topic_names.get(topic, topic)
        lines.append(f"\n=== {topic_label} ===")
        for i, item in enumerate(items[:25], 1):  # 每主题最多25条
            lines.append(f"{i}. 【{item.get('source', '未知来源')}】{item.get('title', '')}")
            if item.get("description"):
                lines.append(f"   摘要：{item['description'][:200]}")
            if item.get("url"):
                lines.append(f"   链接：{item['url']}")
            if item.get("published_at"):
                lines.append(f"   时间：{item['published_at'][:10]}")
            lines.append("")

    return "\n".join(lines) if lines else "暂无新闻素材"


_RISK_ORDER = {"UNKNOWN": -1, "LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
_VALID_RISKS = frozenset(_RISK_ORDER)
_VALID_CONF = frozenset({"single_source", "corroborated", "uncertain"})
_STORY_KEYS = frozenset({
    "title", "topic", "country", "facts", "analysis",
    "why_it_matters", "risk", "confidence", "source_ids",
    "spanish_level", "spanish_headline", "spanish_vocab", "spanish_sentence",
})
_BRIEFING_KEYS = frozenset({"report_date", "executive_summary", "overall_risk", "stories"})
_SOURCE_ID_RE = re.compile(r"S(\d{1,3})", re.IGNORECASE)


def _strip_json_fences(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _normalize_model_json(raw: str, report_date: str, evidence: list[dict]) -> str:
    """Safely normalize minor structural slips before strict `validate_briefing`.

    Fixes recoverable LLM formatting defects (e.g., 13 stories instead of <=12,
    code fences, duplicate source_ids, stray extra keys, understated overall_risk,
    slightly over-length prose) WITHOUT fabricating facts or invalid source_ids.
    If JSON is fundamentally malformed or stories are empty, returns `raw` unchanged
    so strict validation + repair/fallback handles it transparently.
    """
    cleaned = _strip_json_fences(raw)
    try:
        data = json.loads(cleaned)
    except Exception:
        return raw
    if not isinstance(data, dict):
        return raw

    valid_ids = {row.get("source_id") for row in evidence if isinstance(row, dict)}
    raw_stories = data.get("stories")
    if not isinstance(raw_stories, list):
        return raw
    # Preserve explicit empty stories as-is (so callers/tests observing empty output stay intact)
    if len(raw_stories) == 0:
        return cleaned

    normalized_stories = []
    for item in raw_stories:
        if not isinstance(item, dict):
            continue
        story = {k: v for k, v in item.items() if k in _STORY_KEYS}

        # Normalize & deduplicate source_ids while strictly keeping only evidence IDs
        raw_sids = story.get("source_ids")
        if isinstance(raw_sids, list):
            seen_ids: set[str] = set()
            clean_sids: list[str] = []
            for sid in raw_sids:
                if not isinstance(sid, str):
                    continue
                m = _SOURCE_ID_RE.search(sid.strip())
                if not m:
                    continue
                canonical = f"S{int(m.group(1)):03d}"
                if canonical in valid_ids and canonical not in seen_ids:
                    seen_ids.add(canonical)
                    clean_sids.append(canonical)
            story["source_ids"] = clean_sids
        else:
            continue

        if not story["source_ids"]:
            continue

        # Normalize facts list cleanly within bounds
        raw_facts = story.get("facts")
        if isinstance(raw_facts, str) and raw_facts.strip():
            raw_facts = [raw_facts.strip()]
        if not isinstance(raw_facts, list):
            continue
        clean_facts = [
            f.strip()[:1580] for f in raw_facts
            if isinstance(f, str) and f.strip()
        ][:20]
        if not clean_facts:
            continue
        story["facts"] = clean_facts

        # Clip prose fields cleanly if model slightly exceeded schema max_length
        for field, limit in (
            ("title", 295), ("topic", 95), ("country", 95),
            ("analysis", 3950), ("why_it_matters", 3950),
        ):
            val = story.get(field)
            if isinstance(val, str):
                story[field] = val.strip()[:limit]

        # Normalize risk & confidence enums
        risk = str(story.get("risk") or "UNKNOWN").strip().upper()
        story["risk"] = risk if risk in _VALID_RISKS else "UNKNOWN"
        conf = str(story.get("confidence") or "single_source").strip().lower()
        story["confidence"] = conf if conf in _VALID_CONF else "uncertain"

        # Normalize optional Spanish CEFR study fields
        es_level = normalize_spanish_level(story.get("spanish_level"))
        if es_level is None:
            # Deterministic baseline using referenced source text + story prose
            ev_map = {r.get("source_id"): r for r in evidence if isinstance(r, dict)}
            source_sample = " ".join(
                f"{ev_map[sid].get('title', '')} {ev_map[sid].get('description', '')}"
                for sid in story["source_ids"]
                if sid in ev_map
            )
            es_level = estimate_spanish_cefr(
                f"{source_sample} {story.get('title', '')} {story.get('analysis', '')}",
                topic=str(story.get("topic") or ""),
                risk=story["risk"],
            )
        story["spanish_level"] = es_level

        if isinstance(story.get("spanish_headline"), str):
            sh = story["spanish_headline"].strip()[:315]
            story["spanish_headline"] = sh or None
        else:
            story["spanish_headline"] = None

        if isinstance(story.get("spanish_sentence"), str):
            ss = story["spanish_sentence"].strip()[:590]
            story["spanish_sentence"] = ss or None
        else:
            story["spanish_sentence"] = None

        raw_vocab = story.get("spanish_vocab")
        if isinstance(raw_vocab, str) and raw_vocab.strip():
            raw_vocab = [v.strip() for v in re.split(r"[;；|｜\n]+", raw_vocab) if v.strip()]
        if isinstance(raw_vocab, list):
            clean_vocab = [
                v.strip()[:135] for v in raw_vocab
                if isinstance(v, str) and v.strip()
            ][:5]
            story["spanish_vocab"] = clean_vocab or None
        else:
            story["spanish_vocab"] = None

        normalized_stories.append(story)

    # Sort excess stories (> MAX_STORIES) by risk severity + multi-source corroboration, preserving relative order
    if len(normalized_stories) > MAX_STORIES:
        indexed = list(enumerate(normalized_stories))
        indexed.sort(
            key=lambda pair: (
                _RISK_ORDER.get(pair[1]["risk"], -1),
                len(pair[1]["source_ids"]),
                -pair[0],
            ),
            reverse=True,
        )
        kept_indices = sorted(pair[0] for pair in indexed[:MAX_STORIES])
        normalized_stories = [normalized_stories[i] for i in kept_indices]

    if not normalized_stories:
        return cleaned

    # Keep overall_risk >= highest known story risk (and UNKNOWN if all stories UNKNOWN)
    known_risks = [s["risk"] for s in normalized_stories if s["risk"] != "UNKNOWN"]
    overall = str(data.get("overall_risk") or "UNKNOWN").strip().upper()
    if overall not in _VALID_RISKS:
        overall = "UNKNOWN"
    if not known_risks:
        overall = "UNKNOWN"
    else:
        highest = max(known_risks, key=lambda r: _RISK_ORDER[r])
        if _RISK_ORDER[overall] < _RISK_ORDER[highest]:
            overall = highest

    clean_root = {k: v for k, v in data.items() if k in _BRIEFING_KEYS}
    clean_root["report_date"] = report_date
    clean_root["overall_risk"] = overall
    clean_root["stories"] = normalized_stories
    if isinstance(clean_root.get("executive_summary"), str):
        clean_root["executive_summary"] = clean_root["executive_summary"].strip()[:5950]

    return json.dumps(clean_root, ensure_ascii=False, allow_nan=False)


async def generate_daily_report(report_date: str | None = None) -> str:
    """Generate an evidence-bound briefing, or an explicitly unassessed digest.

    DRY_RUN disables model consumption as well as delivery. Stored snapshots
    contain the exact sources used; JSON validation is not factual verification.
    """
    tz = ZoneInfo(config.TIMEZONE)
    now = datetime.now(tz)
    target = date.fromisoformat(report_date) if report_date else now.date()
    if target > now.date():
        raise ValueError("Cannot generate a future briefing.")
    report_date = target.isoformat()
    as_of = (
        now
        if target == now.date()
        else datetime.combine(target + timedelta(days=1), time.min, tzinfo=tz)
    )
    news_items = await get_recent_news(hours=24, limit=500, as_of=as_of)
    prioritized_items = prioritize_news_for_briefing(news_items)
    evidence = build_evidence(prioritized_items)
    mode = "model"
    reason = None
    usage = {}
    enriched_scope = "titles_and_provider_summaries"
    if not evidence:
        reason, mode = "no_data", "no_data"
    elif not use_model():
        reason, mode = "no_model", "extractive"
    if reason:
        briefing = deterministic_fallback(report_date, evidence, reason)
    else:
        evidence = await enrich_evidence_articles(evidence)
        enriched_scope = "titles_summaries_and_article_leads"
        try:
            prompt_messages = build_prompt(report_date, evidence)
            response = await get_llm_client().chat.completions.create(
                model=config.LLM_MODEL,
                messages=prompt_messages,
                response_format={"type": "json_object"},
                max_tokens=8192,
                temperature=0.25,
            )
            choice = response.choices[0]
            if choice.finish_reason != "stop":
                # If truncated due to length, retry once with a concise 7-story budget
                logger.warning(
                    "Initial model output truncated (finish_reason=%s); retrying concise 7-story edition",
                    choice.finish_reason,
                )
                concise_messages = [
                    *prompt_messages,
                    {
                        "role": "user",
                        "content": (
                            "刚才输出超出了长度上限被截断。请严格精选最重要的 7 篇报道，"
                            "每篇 facts 保留 3 条、analysis 控制在 150 字以内、why_it_matters 控制在 100 字以内，"
                            "保留全部西语学习字段（spanish_level / spanish_headline / spanish_vocab / spanish_sentence），"
                            "确保完整输出合法 JSON 对象。"
                        ),
                    },
                ]
                response = await get_llm_client().chat.completions.create(
                    model=config.LLM_MODEL,
                    messages=concise_messages,
                    response_format={"type": "json_object"},
                    max_tokens=8192,
                    temperature=0.2,
                )
                choice = response.choices[0]
                if choice.finish_reason != "stop":
                    raise ValueError("Incomplete model output.")
            raw_output = choice.message.content or ""
            normalized = _normalize_model_json(raw_output, report_date, evidence)
            try:
                briefing = validate_briefing(normalized, report_date, evidence)
            except Exception as first_exc:
                # 1-shot JSON self-repair pass before falling back to extractive digest
                logger.warning(
                    "Initial briefing validation failed (%s); attempting 1-shot JSON repair",
                    type(first_exc).__name__,
                )
                repair_messages = [
                    *prompt_messages,
                    {"role": "assistant", "content": raw_output[:12000]},
                    {
                        "role": "user",
                        "content": (
                            f"你刚才返回的 JSON 未通过严格 Schema 校验（错误类型：{type(first_exc).__name__}："
                            f"{str(first_exc)[:400]}）。请修正上述问题，严格遵守 stories 数量在 1 到 12 条之间、"
                            "仅使用 evidence 中已存在的 source_ids 且不重复、不增加额外字段、report_date 严格为 "
                            f"{report_date}，并仅返回修正后的完整 JSON 对象。"
                        ),
                    },
                ]
                repair_resp = await get_llm_client().chat.completions.create(
                    model=config.LLM_MODEL,
                    messages=repair_messages,
                    response_format={"type": "json_object"},
                    max_tokens=8192,
                    temperature=0.1,
                )
                repair_choice = repair_resp.choices[0]
                if repair_choice.finish_reason != "stop":
                    raise ValueError("Incomplete repair model output.")
                repaired = _normalize_model_json(
                    repair_choice.message.content or "", report_date, evidence
                )
                briefing = validate_briefing(repaired, report_date, evidence)
                response = repair_resp

            if not briefing.stories:
                raise ValueError("Model did not select any evidence-backed stories.")
            if response.usage:
                usage = {
                    "prompt_tokens": response.usage.prompt_tokens,
                    "completion_tokens": response.usage.completion_tokens,
                    "total_tokens": response.usage.total_tokens,
                }
        except Exception as exc:
            logger.warning(
                "Briefing model step failed (%s: %s); using unassessed digest",
                type(exc).__name__,
                str(exc)[:240],
            )
            reason, mode = "validation_failed", "extractive"
            briefing = deterministic_fallback(report_date, evidence, reason)
    content = render_markdown(briefing, evidence)
    quality = {
        **coverage_metrics(evidence, briefing),
        "mode": mode,
        "fallback_reason": reason,
        "material_scope": enriched_scope,
        "human_verified": False,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_start": (as_of.astimezone(timezone.utc) - timedelta(hours=24)).isoformat(),
        "window_end": as_of.astimezone(timezone.utc).isoformat(),
        "model": config.LLM_MODEL if mode == "model" else None,
        "usage": usage,
    }
    await save_report_bundle(
        report_date,
        content,
        briefing.executive_summary,
        briefing.overall_risk,
        briefing.model_dump(mode="json"),
        evidence,
        quality,
    )
    logger.info("Daily briefing stored; mode=%s evidence=%d", mode, len(evidence))
    return content


async def generate_weekly_report() -> str:
    """生成周报，返回报告内容字符串"""
    tz = pytz.timezone(config.TIMEZONE)
    today = datetime.now(tz).date()
    week_end = today.strftime("%Y-%m-%d")
    week_start = (today - timedelta(days=6)).strftime("%Y-%m-%d")

    logger.info("Generating weekly report %s ~ %s", week_start, week_end)

    daily_reports = await get_recent_daily_reports(days=7, end_date=week_end)

    if not daily_reports:
        logger.warning("No daily reports found for weekly summary")
        daily_summaries = "本周暂无日报数据"
    else:
        parts = []
        for r in daily_reports:
            parts.append(f"【{r['report_date']}】\n{r['content'][:8000]}")
        daily_summaries = "\n\n---\n\n".join(parts)

    user_prompt = WEEKLY_REPORT_USER_TEMPLATE.format(
        week_start=week_start,
        week_end=week_end,
        daily_summaries=daily_summaries,
    )

    if not daily_reports or not use_model():
        report_content = (
            f"# 拉美资讯周报 {week_start} ~ {week_end}\n\n"
            "当前为资料汇编模式，未调用模型、未进行周度风险研判。\n\n" + daily_summaries
        )
        await save_weekly_report(week_start, week_end, report_content)
        return report_content

    try:
        response = await get_llm_client().chat.completions.create(
            model=config.LLM_MODEL,
            messages=[
                {"role": "system", "content": WEEKLY_REPORT_SYSTEM},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=5000,
            temperature=0.4,
        )
        choice = response.choices[0]
        report_content = choice.message.content or ""
        if choice.finish_reason != "stop" or not report_content.strip():
            raise ValueError("Weekly model output is empty or incomplete.")
    except Exception as e:
        logger.error("Weekly model step failed (%s)", type(e).__name__)
        raise

    await save_weekly_report(week_start, week_end, report_content)
    logger.info("Weekly report saved for %s ~ %s", week_start, week_end)

    return report_content


def _extract_risk_level(content: str) -> str:
    """从报告内容中提取整体风险等级"""
    content_lower = content.lower()
    high_signals = ["🔴高风险", "高风险", "high risk", "严重", "紧急预警"]
    medium_signals = ["🟡中等风险", "中等风险", "medium risk", "需关注", "值得注意"]

    for sig in high_signals:
        if sig.lower() in content_lower:
            return "HIGH"
    for sig in medium_signals:
        if sig.lower() in content_lower:
            return "MEDIUM"
    return "UNKNOWN"


if __name__ == "__main__":  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    report = asyncio.run(generate_daily_report())
    print(report[:500])
