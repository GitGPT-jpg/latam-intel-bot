"""
报告生成模块 - 调用 DeepSeek API 生成日报和周报
"""

import asyncio
import logging
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
import pytz
from llm import create_llm_client
from briefing import (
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
    evidence = build_evidence(news_items)
    mode = "model"
    reason = None
    usage = {}
    if not evidence:
        reason, mode = "no_data", "no_data"
    elif not use_model():
        reason, mode = "no_model", "extractive"
    if reason:
        briefing = deterministic_fallback(report_date, evidence, reason)
    else:
        try:
            response = await get_llm_client().chat.completions.create(
                model=config.LLM_MODEL,
                messages=build_prompt(report_date, evidence),
                response_format={"type": "json_object"},
                max_tokens=6000,
                temperature=0.2,
            )
            choice = response.choices[0]
            if choice.finish_reason != "stop":
                raise ValueError("Incomplete model output.")
            briefing = validate_briefing(choice.message.content or "", report_date, evidence)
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
                "Briefing model step failed (%s); using unassessed digest", type(exc).__name__
            )
            reason, mode = "validation_failed", "extractive"
            briefing = deterministic_fallback(report_date, evidence, reason)
    content = render_markdown(briefing, evidence)
    quality = {
        **coverage_metrics(evidence, briefing),
        "mode": mode,
        "fallback_reason": reason,
        "material_scope": "titles_and_provider_summaries",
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
