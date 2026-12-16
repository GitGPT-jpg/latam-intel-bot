"""Lazy OpenAI-compatible client: local startup never requires a model key."""

from typing import TYPE_CHECKING

from config import config

if TYPE_CHECKING:
    from openai import AsyncOpenAI


def create_llm_client() -> "AsyncOpenAI":
    if not config.DEEPSEEK_API_KEY:
        raise RuntimeError("Model is not configured; set DEEPSEEK_API_KEY locally.")
    from openai import AsyncOpenAI

    return AsyncOpenAI(
        api_key=config.DEEPSEEK_API_KEY,
        base_url=config.DEEPSEEK_BASE_URL,
        timeout=config.LLM_TIMEOUT_SECONDS,
        max_retries=2,
    )
