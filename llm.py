"""Lazy OpenAI-compatible client: local startup never requires a model key."""

from openai import AsyncOpenAI

from config import config


def create_llm_client() -> AsyncOpenAI:
    if not config.DEEPSEEK_API_KEY:
        raise RuntimeError("Model is not configured; set DEEPSEEK_API_KEY locally.")
    return AsyncOpenAI(
        api_key=config.DEEPSEEK_API_KEY,
        base_url=config.DEEPSEEK_BASE_URL,
        timeout=config.LLM_TIMEOUT_SECONDS,
        max_retries=2,
    )
