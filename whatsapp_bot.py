"""
WhatsApp Bot 模块 - 消息发送与智能对话处理
"""

import asyncio
import logging
import httpx
from llm import create_llm_client
from config import config
from database import (
    get_latest_daily_report,
    save_conversation,
    get_conversation_history,
)
from delivery_store import claim_delivery, finish_delivery
from prompts import CHAT_SYSTEM_TEMPLATE, CHAT_USER_PREFIX
from report_store import get_report_bundle
from whatsapp_formatter import markdown_to_whatsapp, render_whatsapp_briefing_chunks

logger = logging.getLogger(__name__)

llm_client = None
_last_dry_run_logged = None  # 跟踪上次 DRY_RUN 状态，仅在变化时打日志


def effective_run() -> bool:
    """Hard gate for delivery side effects.

    Returns True when delivery should actually happen (DRY_RUN is off), and False
    when dry-run is active so every delivery call short-circuits before touching
    WhatsApp or the network. This is the single source of truth so future
    wrappers cannot accidentally bypass the opt-out.
    """
    global _last_dry_run_logged
    now = not config.DRY_RUN
    if _last_dry_run_logged is None or _last_dry_run_logged != now:
        logger.info(
            "DRY_RUN state changed: %s -> %s",
            _last_dry_run_logged if _last_dry_run_logged is not None else "unset",
            now,
        )
        _last_dry_run_logged = now
    return now


def get_llm_client():
    global llm_client
    if llm_client is None:
        llm_client = create_llm_client()
    return llm_client




def _format_waha_chat_id(target: str) -> str:
    """将手机号或群组 ID 规范化为 WAHA chatId 格式（如 8613800138000@c.us 或 xxx@g.us）。"""
    raw = target.strip()
    if "@" in raw:
        return raw
    digits = "".join(ch for ch in raw if ch.isdigit())
    return f"{digits}@c.us"


async def _send_waha_text(to_phone: str, text: str) -> tuple[bool, str]:
    """通过自托管 WAHA (WhatsApp HTTP API) 发送文本消息。返回 (success, message_id)。"""
    if not effective_run():
        logger.info("Dry run: WAHA text delivery skipped (%d characters)", len(text))
        return False, ""
    if not config.WAHA_API_URL:
        logger.warning("WAHA_API_URL is not configured")
        return False, ""
    headers = {"Content-Type": "application/json"}
    if config.WAHA_API_KEY:
        headers["X-Api-Key"] = config.WAHA_API_KEY
    payload = {
        "session": config.WAHA_SESSION or "default",
        "chatId": _format_waha_chat_id(to_phone),
        "text": text,
    }
    url = f"{config.WAHA_API_URL.rstrip('/')}/api/sendText"
    async with httpx.AsyncClient(timeout=30) as client:
        try:
            resp = await client.post(url, json=payload, headers=headers)
            data = resp.json() if resp.content else {}
            if 200 <= resp.status_code < 300:
                raw_id = data.get("id", "")
                if isinstance(raw_id, dict):
                    msg_id = str(raw_id.get("_serialized") or raw_id.get("id") or "")
                else:
                    msg_id = str(raw_id or "")
                logger.info("WAHA message sent to %s | id=%s", to_phone, msg_id)
                return True, msg_id
            logger.error("WAHA API error %s to %s: %s", resp.status_code, to_phone, resp.text[:300])
            return False, ""
        except Exception as e:
            logger.error("Failed to send WAHA message to %s: %s", to_phone, e)
            return False, ""


async def send_waha_report(
    to_phone: str,
    report_content: str,
    brief_type: str = "日报",
    brief_date: str = "",
) -> tuple[bool, str]:
    """通过 WAHA 发送排版精美的完整日报/周报（按栏目与报道边界优雅分页，无需 Meta 模板）。"""
    chunks: list[str] = []
    if brief_type == "日报":
        try:
            bundle = await get_report_bundle(brief_date or None)
            if (
                bundle
                and isinstance(bundle.get("briefing"), dict)
                and bundle.get("content") == report_content
            ):
                chunks = render_whatsapp_briefing_chunks(
                    bundle["briefing"],
                    bundle.get("evidence") or [],
                    bundle.get("quality"),
                )
        except Exception as exc:
            logger.debug("Structured WhatsApp bundle lookup skipped: %s", type(exc).__name__)

    if not chunks:
        chunks = markdown_to_whatsapp(
            report_content,
            brief_type=brief_type,
            brief_date=brief_date,
        )

    last_msg_id = ""
    for i, chunk in enumerate(chunks):
        ok, msg_id = await send_text_message(to_phone, chunk)
        if not ok:
            return False, last_msg_id
        last_msg_id = msg_id or last_msg_id
        if i + 1 < len(chunks):
            await asyncio.sleep(0.8)
    return True, last_msg_id


async def send_text_message(to_phone: str, text: str) -> tuple[bool, str]:
    """发送文本消息到指定 WhatsApp 号码。返回 (success, message_id)。
    message_id 为 WhatsApp 返回的消息ID，仅在成功时非空。
    """
    if config.WHATSAPP_PROVIDER == "waha":
        return await _send_waha_text(to_phone, text)
    if not effective_run():
        logger.info("Dry run: text delivery skipped (%d characters)", len(text))
        return False, ""
    if not config.WHATSAPP_ACCESS_TOKEN or not config.WHATSAPP_PHONE_NUMBER_ID:
        logger.warning("WhatsApp is not configured")
        return False, ""
    headers = {
        "Authorization": f"Bearer {config.WHATSAPP_ACCESS_TOKEN}",
        "Content-Type": "application/json",
    }
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": to_phone,
        "type": "text",
        "text": {"body": text},
    }
    async with httpx.AsyncClient(timeout=30) as client:
        try:
            resp = await client.post(config.WHATSAPP_API_URL, json=payload, headers=headers)
            data = resp.json() if resp.content else {}
            if resp.status_code == 200:
                msg_id = data.get("messages", [{}])[0].get("id", "")
                status = data.get("messages", [{}])[0].get("message_status", "queued")
                logger.info("Message sent to %s | id=%s status=%s", to_phone, msg_id, status)
                return True, msg_id
            else:
                err = data.get("error", {})
                logger.error(
                    "WhatsApp API error %s to %s: code=%s msg=%s",
                    resp.status_code,
                    to_phone,
                    err.get("code"),
                    err.get("message", resp.text),
                )
                return False, ""
        except Exception as e:
            logger.error("Failed to send WhatsApp message to %s: %s", to_phone, e)
            return False, ""


async def send_template_message(
    to_phone: str,
    template_name: str = "hello_world",
    lang: str = "en_US",
    parameters: list[dict] | None = None,
) -> tuple[bool, str]:
    """发送模板消息（用于主动发起会话，绕过24小时窗口限制）。

    返回 (success, message_id)，message_id 为 WhatsApp 返回的消息ID，仅在成功时非空。

    parameters 格式（POSITIONAL 模板变量）：
    [{"type": "text", "text": "值1"}, {"type": "text", "text": "值2"}]
    """
    if not effective_run():
        logger.info("Dry run: template delivery skipped")
        return False, ""
    if not config.WHATSAPP_ACCESS_TOKEN or not config.WHATSAPP_PHONE_NUMBER_ID:
        logger.warning("WhatsApp is not configured")
        return False, ""
    headers = {
        "Authorization": f"Bearer {config.WHATSAPP_ACCESS_TOKEN}",
        "Content-Type": "application/json",
    }
    template: dict = {
        "name": template_name,
        "language": {"code": lang},
    }
    if parameters:
        template["components"] = [{"type": "BODY", "parameters": parameters}]
    payload = {
        "messaging_product": "whatsapp",
        "to": to_phone,
        "type": "template",
        "template": template,
    }
    async with httpx.AsyncClient(timeout=30) as client:
        try:
            resp = await client.post(config.WHATSAPP_API_URL, json=payload, headers=headers)
            data = resp.json() if resp.content else {}
            if resp.status_code == 200:
                msg_id = data.get("messages", [{}])[0].get("id", "")
                logger.info("Template '%s' sent to %s | id=%s", template_name, to_phone, msg_id)
                return True, msg_id
            else:
                err = data.get("error", {})
                logger.error(
                    "Template send error %s to %s: code=%s msg=%s",
                    resp.status_code,
                    to_phone,
                    err.get("code"),
                    err.get("message", resp.text),
                )
                return False, ""
        except Exception as e:
            logger.error("Failed to send template to %s: %s", to_phone, e)
            return False, ""


def _clean_for_template(text: str) -> str:
    """清洗文本，移除 Markdown 格式符号，并把换行替换为分隔符。

    WhatsApp 模板参数严格要求：不能含换行符、制表符或超过4个连续空格。
    """
    import re

    # 去掉 markdown 加粗/斜体
    text = re.sub(r"\*{1,2}([^*]+)\*{1,2}", r"\1", text)
    # 去掉 markdown 标题符
    text = re.sub(r"^#{1,4}\s*", "", text, flags=re.MULTILINE)
    # 去掉分割线
    text = re.sub(r"^[-=━─]{3,}\s*$", "", text, flags=re.MULTILINE)
    # 去掉全角括号
    text = re.sub(r"[【】〖〗]", "", text)
    # 把换行符转成分隔符（满足模板参数不允许 \n 的要求）
    text = re.sub(r"\n+", " ｜ ", text)
    # 压缩多余空格
    text = re.sub(r"\s{4,}", "   ", text)
    # 清理首尾多余分隔符
    text = re.sub(r"^(\s*｜\s*)+", "", text)
    text = re.sub(r"(\s*｜\s*)+$", "", text)
    return text.strip()


def _extract_report_summary(report_content: str, max_length: int = 700) -> str:
    """从完整日报中提取摘要，优先取「要点速览」段落，用于模板 {{2}} 变量。"""
    # 尝试提取「要点速览」或「速览」部分
    for keyword in ["要点速览", "速览", "今日要点", "摘要"]:
        idx = report_content.find(keyword)
        if idx != -1:
            snippet = report_content[idx:]
            # 截取到下一个一级分隔符前
            for sep in ["\n---", "\n━━", "\n===", "\n**一、", "\n一、", "\n**二、"]:
                end = snippet.find(sep)
                if 0 < end < max_length * 2:
                    snippet = snippet[:end]
                    break
            else:
                snippet = snippet[: max_length * 2]
            # 找到第一个 • 或数字列表起点，从那里截取（去掉标题行）
            bullet_idx = snippet.find("•")
            if bullet_idx > 0:
                snippet = snippet[bullet_idx:]
            snippet = _clean_for_template(snippet)
            if len(snippet) > max_length:
                snippet = snippet[: max_length - 3] + "..."
            return snippet

    # 回退：取正文前 max_length 字符
    text = _clean_for_template(report_content)
    if len(text) > max_length:
        text = text[: max_length - 3] + "..."
    return text


async def _track_send(
    report_type: str,
    report_date: str,
    content: str,
    recipient: str,
    send_func,
    *send_args,
    **send_kwargs,
) -> tuple[bool, str, dict | None]:
    """Wrap a send function with claim/finish delivery tracking.

    Acquires a delivery claim for (report_type, report_date, content, recipient),
    invokes send_func, then completes the delivery with accepted (success) or
    failed (failure). Returns (send_success, message_id, delivery_record). When
    dry-run is active the claim/finish cycle is skipped entirely so the delivery
    ledger stays clean and no side effect reaches the provider.
    """
    if not effective_run():
        logger.info("Dry run: delivery tracking skipped")
        return False, "", None
    claimed = await claim_delivery(report_type, report_date, content, recipient)
    if claimed is None:
        logger.warning(
            "Delivery claimed not found for %s/%s/%s, skipping", report_type, report_date, recipient
        )
        return False, "", None
    send_success, msg_id = await send_func(*send_args, **send_kwargs)
    if send_success:
        await finish_delivery(
            claimed["id"], status="accepted", message_id=msg_id, attempt=claimed["attempts"]
        )
        return True, msg_id, {"claimed": claimed, "status": "accepted"}
    else:
        await finish_delivery(
            claimed["id"], status="failed", error_code="send_failed", attempt=claimed["attempts"]
        )
        return False, "", {"claimed": claimed, "status": "failed"}


async def send_report_to_all(report_content: str, report_type: str = "日报") -> dict:
    """向所有目标号码推送日报，使用已审批的 latam_daily_brief 模板。

    模板变量：
    {{1}} = 日期（如 2026-05-07）
    {{2}} = 要点摘要（约 600-700 字符）
    """
    import datetime

    if not config.TARGET_PHONE_NUMBERS:
        logger.warning("No target phone numbers configured")
        return {"success": 0, "failed": 0}

    today = datetime.date.today().strftime("%Y-%m-%d")
    summary = _extract_report_summary(report_content)

    parameters = [
        {"type": "text", "text": today},
        {"type": "text", "text": summary},
    ]

    results = {"success": 0, "failed": 0, "per_recipient": []}
    for phone in config.TARGET_PHONE_NUMBERS:
        if config.WHATSAPP_PROVIDER == "waha":
            ok, _, _ = await _track_send(
                report_type=report_type,
                report_date=today,
                content=report_content,
                recipient=phone,
                send_func=send_waha_report,
                to_phone=phone,
                report_content=report_content,
                brief_type=report_type,
                brief_date=today,
            )
        else:
            ok, _, _ = await _track_send(
                report_type=report_type,
                report_date=today,
                content=report_content,
                recipient=phone,
                send_func=send_template_message,
                to_phone=phone,
                template_name="latam_daily_brief",
                lang="zh_CN",
                parameters=parameters,
            )
        if ok:
            results["success"] += 1
            results["per_recipient"].append({"phone": phone, "status": "accepted"})
        else:
            results["failed"] += 1
            results["per_recipient"].append({"phone": phone, "status": "failed"})

    logger.info("Daily brief sent: %s success, %s failed", results["success"], results["failed"])
    return results


_REPORT_KEYWORDS = {"日报", "报告", "今日", "发送", "发报告", "send", "report", "hi", "hello"}


async def handle_incoming_message(phone: str, user_message: str):
    """处理用户来的 WhatsApp 消息，生成 AI 回复并发送。

    特殊关键词（日报/发送/hi 等）直接推送最新日报全文，
    其他消息走 LLM 智能问答。
    """
    if not effective_run():
        logger.info("Dry run: incoming message from %s skipped (DRY_RUN)", phone)
        return
    logger.info("Incoming from %s: %s", phone, user_message[:50])

    # 保存用户消息
    await save_conversation(phone, "user", user_message)

    # ── 关键词检测：直接推送日报全文 ──────────────────────────
    if user_message.strip().lower() in _REPORT_KEYWORDS or "日报" in user_message:
        latest_report = await get_latest_daily_report()
        if latest_report:
            if config.WHATSAPP_PROVIDER == "waha":
                await send_waha_report(
                    phone,
                    latest_report["content"],
                    brief_type="日报",
                    brief_date=latest_report.get("report_date", ""),
                )
            else:
                header = f"📰 *拉美资讯日报 · {latest_report['report_date']}*\n\n"
                full_text = header + latest_report["content"]
                for i, chunk in enumerate(_split_message(full_text, max_length=4000)):
                    await send_text_message(phone, chunk)
                    if i < 10:  # 最多发10段，防止无限循环
                        await asyncio.sleep(0.5)
            await save_conversation(phone, "assistant", "[已推送日报全文]")
        else:
            reply = "⚠️ 暂无日报，系统将在今日 21:00 自动生成并通知您。"
            await send_text_message(phone, reply)
            await save_conversation(phone, "assistant", reply)
        return

    # ── 普通问答：调用 LLM ──────────────────────────────────
    latest_report = await get_latest_daily_report()
    if latest_report:
        report_context = (
            f"最新日报日期：{latest_report['report_date']}\n\n{latest_report['content'][:3000]}"
        )
    else:
        report_context = "目前尚无日报数据，系统刚刚启动。"

    history = await get_conversation_history(phone, limit=8)

    messages = [
        {
            "role": "system",
            "content": CHAT_SYSTEM_TEMPLATE.format(latest_report_context=report_context),
        },
    ]
    for h in history:
        messages.append({"role": h["role"], "content": h["content"]})

    if not history or history[-1]["content"] != user_message:
        messages.append({"role": "user", "content": CHAT_USER_PREFIX.format(question=user_message)})

    try:
        response = await get_llm_client().chat.completions.create(
            model=config.LLM_MODEL,
            messages=messages,
            max_tokens=1500,
            temperature=0.5,
        )
        reply = response.choices[0].message.content or "抱歉，我暂时无法回答，请稍后再试。"
    except Exception as e:
        logger.error("LLM chat error for %s: %s", phone, e)
        reply = "⚠️ 系统暂时繁忙，请稍后再试。"

    await save_conversation(phone, "assistant", reply)
    await send_text_message(phone, reply)
    return reply


def _split_message(text: str, max_length: int = 4000) -> list[str]:
    """将长消息分割为多段，尽量在段落边界切割"""
    if len(text) <= max_length:
        return [text]

    chunks = []
    while text:
        if len(text) <= max_length:
            chunks.append(text)
            break
        # 找最近的段落换行
        split_pos = text.rfind("\n\n", 0, max_length)
        if split_pos == -1:
            split_pos = text.rfind("\n", 0, max_length)
        if split_pos == -1:
            split_pos = max_length
        chunks.append(text[:split_pos].strip())
        text = text[split_pos:].strip()

    return [c for c in chunks if c]
