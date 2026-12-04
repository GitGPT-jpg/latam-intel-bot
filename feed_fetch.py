"""Bounded RSS GETs. feedparser only ever receives already-fetched bytes."""

import asyncio
import logging
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import aiohttp
import feedparser


logger = logging.getLogger(__name__)
MAX_FEED_BYTES = 2 * 1024 * 1024
FEED_TIMEOUT_SECONDS = 15
FEED_CONCURRENCY = 6
MAX_ATTEMPTS = 3
MAX_RETRY_DELAY = 2.0
TOPICS = frozenset({
    "china_policy", "us_relations", "chinese_enterprises", "organizations",
    "political_parties", "risk_warning", "latam_general", "all",
})
PROVIDERS = frozenset({
    "NewsAPI", "GDELT", "TheNewsAPI", "Mediastack", "GoogleNewsRSS", "DirectRSS",
})


def log_failure(provider: str, topic: str, status: int | None, error: str) -> None:
    """Never log URLs, response bodies, exception messages or caller keywords."""
    logger.warning(
        "provider=%s topic=%s status=%s error=%s",
        provider if provider in PROVIDERS else "unknown",
        topic if topic in TOPICS else "unknown",
        status if isinstance(status, int) else "-",
        error if error.isidentifier() else "Error",
    )


def retry_delay(value: str | None, attempt: int, *, now: datetime | None = None) -> float:
    """Honor seconds/HTTP-date Retry-After, capped to keep RSS waits short."""
    delay = min(0.25 * (2 ** attempt), MAX_RETRY_DELAY)
    if value:
        try:
            delay = float(value)
        except (ValueError, TypeError):
            try:
                retry_at = parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                current = now if now is not None else datetime.now(timezone.utc)
                if current.tzinfo is None:
                    current = current.replace(tzinfo=timezone.utc)
                delay = (retry_at - current).total_seconds()
            except (ValueError, TypeError, OverflowError):
                pass
    return max(0.0, min(delay, MAX_RETRY_DELAY))


class FeedTooLarge(ValueError):
    pass


class InvalidFeed(ValueError):
    pass


class FeedFetcher:
    """Share one instance between RSS collectors to bound GETs and parsing to six.

    Only 429/5xx are retried, at most twice. Redirects are refused (including
    HTTPS -> HTTP); no unbounded feedparser networking or exception logging.
    """

    def __init__(self, session: aiohttp.ClientSession):
        self.session = session
        self._slots = asyncio.Semaphore(FEED_CONCURRENCY)

    async def fetch(
        self, url: str, *, provider: str, topic: str = "all",
    ) -> feedparser.FeedParserDict | None:
        try:
            if urlsplit(url).scheme != "https":
                log_failure(provider, topic, None, "InsecureURL")
                return None
        except ValueError:
            log_failure(provider, topic, None, "InvalidURL")
            return None
        for attempt in range(MAX_ATTEMPTS):
            status = None
            delay = None
            try:
                async with self._slots:
                    async with self.session.get(
                        url,
                        timeout=aiohttp.ClientTimeout(total=FEED_TIMEOUT_SECONDS),
                        allow_redirects=False,
                    ) as response:
                        status = response.status
                        if status != 200:
                            log_failure(provider, topic, status, "HTTPError")
                            if (
                                (status == 429 or 500 <= status < 600)
                                and attempt < MAX_ATTEMPTS - 1
                            ):
                                delay = retry_delay(response.headers.get("Retry-After"), attempt)
                            else:
                                return None
                        else:
                            if (
                                response.content_length is not None
                                and response.content_length > MAX_FEED_BYTES
                            ):
                                raise FeedTooLarge
                            body = bytearray()
                            async for chunk in response.content.iter_chunked(64 * 1024):
                                if len(body) + len(chunk) > MAX_FEED_BYTES:
                                    raise FeedTooLarge
                                body.extend(chunk)
                    if delay is None:
                        # Parsing runs in a worker, still inside the six-slot bound.
                        feed = await asyncio.to_thread(feedparser.parse, bytes(body))
                        # Tolerate recoverable bozo entries, but not HTML/empty garbage.
                        if not feed.get("version") and not feed.get("entries"):
                            raise InvalidFeed
                        return feed
            except Exception as exc:
                log_failure(provider, topic, status, type(exc).__name__)
                return None
            # Release the slot/response before waiting; never sleep for minutes.
            if delay is not None:
                await asyncio.sleep(delay)
        return None
