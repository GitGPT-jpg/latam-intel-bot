"""
报告生成模块 - 调用 DeepSeek API 生成日报和周报
"""
import asyncio
import logging
from datetime import datetime, timedelta
import pytz
from openai import AsyncOpenAI
from config import config
from database import (
    get_recent_news,
    save_daily_report,
    get_recent_daily_reports,
    save_weekly_report,
)
from prompts import (
    DAILY_REPORT_SYSTEM,
    DAILY_REPORT_USER_TEMPLATE,
    WEEKLY_REPORT_SYSTEM,
    WEEKLY_REPORT_USER_TEMPLATE,
)

logger = logging.getLogger(__name__)

# DeepSeek 使用 OpenAI 兼容 SDK
llm_client = AsyncOpenAI(
    api_key=config.DEEPSEEK_API_KEY,
    base_url=config.DEEPSEEK_BASE_URL,
)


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
    """生成日报，返回报告内容字符串"""
    tz = pytz.timezone(config.TIMEZONE)
    if report_date is None:
        report_date = datetime.now(tz).strftime("%Y-%m-%d")

    logger.info("Generating daily report for %s", report_date)

    # 获取最近24小时新闻
    news_items = await get_recent_news(hours=24, limit=300)

    if not news_items:
        logger.warning("No news items found, generating report with note")
        news_content = "暂无最新新闻素材，请检查数据采集服务是否正常运行。"
    else:
        news_content = _format_news_for_prompt(news_items)

    user_prompt = DAILY_REPORT_USER_TEMPLATE.format(
        report_date=report_date,
        news_content=news_content,
    )

    try:
        response = await llm_client.chat.completions.create(
            model=config.LLM_MODEL,
            messages=[
                {"role": "system", "content": DAILY_REPORT_SYSTEM},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=4000,
            temperature=0.3,
        )
        report_content = response.choices[0].message.content or ""
    except Exception as e:
        logger.error("LLM call failed for daily report: %s", e)
        raise

    # 提取摘要（前200字）和风险等级
    summary = report_content[:200].replace("\n", " ")
    risk_level = _extract_risk_level(report_content)

    await save_daily_report(report_date, report_content, summary, risk_level)
    logger.info("Daily report saved for %s (risk: %s)", report_date, risk_level)

    return report_content


async def generate_weekly_report() -> str:
    """生成周报，返回报告内容字符串"""
    tz = pytz.timezone(config.TIMEZONE)
    today = datetime.now(tz).date()
    week_end = today.strftime("%Y-%m-%d")
    week_start = (today - timedelta(days=6)).strftime("%Y-%m-%d")

    logger.info("Generating weekly report %s ~ %s", week_start, week_end)

    daily_reports = await get_recent_daily_reports(days=7)

    if not daily_reports:
        logger.warning("No daily reports found for weekly summary")
        daily_summaries = "本周暂无日报数据"
    else:
        parts = []
        for r in daily_reports:
            parts.append(f"【{r['report_date']}】\n{r.get('summary', r['content'][:300])}")
        daily_summaries = "\n\n---\n\n".join(parts)

    user_prompt = WEEKLY_REPORT_USER_TEMPLATE.format(
        week_start=week_start,
        week_end=week_end,
        daily_summaries=daily_summaries,
    )

    try:
        response = await llm_client.chat.completions.create(
            model=config.LLM_MODEL,
            messages=[
                {"role": "system", "content": WEEKLY_REPORT_SYSTEM},
                {"role": "user", "content": user_prompt},
            ],
            max_tokens=5000,
            temperature=0.4,
        )
        report_content = response.choices[0].message.content or ""
    except Exception as e:
        logger.error("LLM call failed for weekly report: %s", e)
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
        if sig in content:
            return "HIGH"
    for sig in medium_signals:
        if sig in content:
            return "MEDIUM"
    return "LOW"


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    report = asyncio.run(generate_daily_report())
    print(report[:500])
