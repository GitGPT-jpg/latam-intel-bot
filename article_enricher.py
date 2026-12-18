"""Editorial pre-ranking, noise filtering, and bounded article-lead enrichment.

Runs between raw database news retrieval and `briefing.build_evidence()` / LLM
synthesis so that:
1. Sports, celebrity, horoscope, and entertainment noise never crowd out hard
   geopolitical, macroeconomic, and China-LatAm news.
2. Tier-1 outlets (WSJ, BBC, FT, Economist, NYT, Bloomberg Linea, El Pais,
   Dialogue Earth, MercoPress, Diario Financiero) are prioritized ahead of
   high-volume local tabloids, with per-source diversity caps.
3. Short 1-sentence RSS teasers from open/semi-open outlets are safely enriched
   with lead paragraphs (up to ~1,500 chars) so the LLM can write WSJ/BBC-depth
   dispatches grounded in real numbers, quotes, and dates.
"""

from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from collections import Counter
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import aiohttp

from news_utils import normalize_news_url

logger = logging.getLogger(__name__)

# Noise indicators in title/summary/URL (sports, entertainment, lifestyle)
_NOISE_TEXT_PATTERNS = (
    "conmebol", "recopa sudamericana", "copa libertadores", "copa sudamericana",
    "copa américa", "copa america", "champions league", "premier league",
    "boca juniors", "river plate", "palmeiras", "flamengo", "colo-colo",
    "universidad de chile vs", "selección chilena", "seleccion chilena",
    "fútbol", "futbol", "goleada", "golazo", "entrenador", "arquero",
    "fichaje", "liga mx", "brasileirão", "brasileirao", "mundial sub-",
    "nba ", "nfl ", "mlb ", "tenis ", "atp ", "wta ", "fórmula 1", "formula 1",
    "farándula", "farandula", "espectáculos", "espectaculos", "horóscopo",
    "horoscopo", "festival de viña", "teletón", "teleton", "alfombra roja",
    "estreno en netflix", "temporada de netflix", "telenovela", "reguetón",
    "reggaeton", "concierto en ", "receta de ", "pronóstico del tiempo",
    "pronostico del tiempo", "lotería", "quiniela", "loto ", "kino ",
)
_NOISE_URL_SEGMENTS = (
    "/deportes/", "/sports/", "/sport/", "/futbol/", "/espectaculos/",
    "/entretenimiento/", "/entertainment/", "/farandula/", "/cultura/cine",
    "/estilo-de-vida/", "/lifestyle/", "/gente/", "/horoscopo/", "/recetas/",
    "/tendencias/", "/viral/", "/vida-y-estilo/", "/esports/",
)
# Hard-news rescue tokens: never discard an article that touches these topics
_HARD_NEWS_RESCUE = (
    "china", "chinese", "beijing", "pekín", "pekin", "huawei", "byd", "litio",
    "lithium", "arancel", "tariff", "sancion", "sanction", "ofac", "banco central",
    "central bank", "inflación", "inflation", "pib", "gdp", "deuda", "debt",
    "petróleo", "petroleo", "oil ", "minería", "mineria", "mining", "cobre",
    "copper", "inversión", "inversion", "investment", "elección", "eleccion",
    "election", "presidente", "president", "ministro", "minister", "congreso",
    "congress", "senado", "senate", "militar", "military", "narcotráfico",
    "cartel", "mercosur", "celac", "g20", "brics", "fmi", "imf", "fed ",
    "trump", "washington", "maduro", "lula", "milei", "sheinbaum", "boric",
    "petro", "chancay", "canal de panamá", "panama canal", "acuerdo comercial",
    "trade deal", "expropiación", "nationalization",
)

# Editorial authority tiers (matched case-insensitively on source name or host)
_TIER_1_SOURCES = (
    "wsj", "wall street journal", "dowjones", "financial times", "ft.com",
    "bbc", "economist", "nytimes", "nyt ", "reuters", "associated press",
    "bloomberg", "el país", "el pais", "elpais", "dialogue earth",
    "diálogo chino", "mercopress", "americas quarterly", "diario financiero",
    "df.cl", "insight crime",
)
_TIER_2_SOURCES = (
    "france 24", "france24", "cnbc", "dw ", "dw.com", "al jazeera", "aljazeera",
    "scmp", "la nación", "la nacion", "lanacion", "la tercera", "latercera",
    "buenos aires times", "batimes", "mexico news daily", "mexiconewsdaily",
    "folha", "el tiempo", "eltiempo", "ciper", "xinhua", "nodal",
    "el nacional", "elnacional", "infobae", "yahoo finanzas",
)
_TIER_LOW_VOLUME_LOCAL = (
    "biobiochile", "el ciudadano", "elciudadano", "radio universidad de chile",
    "radio.uchile",
)

# Strategic topic priority boost (China-LatAm and risk alerts surface first)
_TOPIC_BOOST = {
    "chinese_enterprises": 30,
    "china_policy": 28,
    "risk_warning": 22,
    "us_relations": 18,
    "organizations": 14,
    "political_parties": 12,
    "latam_general": 6,
}

# Skip direct HTML body fetch for hard-paywalled, JS-redirect, or synthetic test hosts
_SKIP_ENRICH_HOSTS = (
    "example.com", "example.org", "example.net",
    "wsj.com", "ft.com", "economist.com", "nytimes.com",
    "news.google.com", "bloomberg.com", "washingtonpost.com",
)

_BOILERPLATE_RE = re.compile(
    r"(?:suscr[ií]bete|inicia sesi[oó]n|reg[ií]strate|newsletter|cookies?|"
    r"all rights reserved|derechos reservados|copyright|te puede interesar|"
    r"lee tambi[eé]n|tambi[eé]n te puede|s[ií]guenos en|compartir en|"
    r"la entrada .+ se public[oó] primero en|sign up for|subscribe to|"
    r"already a subscriber|enable javascript|ver tambi[eé]n|publicidad)",
    re.IGNORECASE,
)

MAX_ARTICLE_BYTES = 512 * 1024
ENRICH_CONCURRENCY = 8


def is_editorial_noise(title: str, description: str = "", url: str = "") -> bool:
    """Return True if an article is clearly sports/entertainment/lifestyle noise."""
    combined = f"{title or ''} {description or ''}".lower()
    url_lower = (url or "").lower()
    if any(token in combined for token in _HARD_NEWS_RESCUE):
        return False
    if any(seg in url_lower for seg in _NOISE_URL_SEGMENTS):
        return True
    return any(pat in combined for pat in _NOISE_TEXT_PATTERNS)


def source_authority_score(source: str, url: str = "") -> int:
    """Score outlet authority for editorial pre-ranking (0-100)."""
    haystack = f"{source or ''} {url or ''}".lower()
    if any(tok in haystack for tok in _TIER_1_SOURCES):
        return 100
    if any(tok in haystack for tok in _TIER_2_SOURCES):
        return 75
    if any(tok in haystack for tok in _TIER_LOW_VOLUME_LOCAL):
        return 25
    return 50


def _source_bucket(item: dict) -> str:
    url = item.get("url") or ""
    host = (urlsplit(url).hostname or "").lower() if url else ""
    if host.startswith("www."):
        host = host[4:]
    return host or str(item.get("source") or "unknown").strip().lower()


def prioritize_news_for_briefing(
    items: list[dict],
    *,
    max_per_source_per_topic: int = 4,
    max_per_source_total: int = 8,
) -> list[dict]:
    """Filter noise and rank news by authority, topic importance, and diversity.

    Does not mutate `items`. Output feeds directly into `briefing.build_evidence`
    so its 12-per-topic / 80-total selection receives the highest-value stories.
    """
    if not items:
        return []

    scored: list[tuple[float, int, dict]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "")
        desc = str(item.get("description") or "")
        url = str(item.get("url") or "")
        if is_editorial_noise(title, desc, url):
            continue

        auth = source_authority_score(str(item.get("source") or ""), url)
        topic = str(item.get("topic") or "other")
        topic_bonus = _TOPIC_BOOST.get(topic, 0)
        # Reward substantive descriptions (up to +15 points)
        desc_bonus = min(len(desc.strip()) / 40.0, 15.0)
        # Small recency preference preserving input's newest-first ordering
        recency_bonus = max(0.0, 10.0 - (idx * 0.04))
        total_score = auth + topic_bonus + desc_bonus + recency_bonus
        scored.append((total_score, -idx, item))

    # If everything was filtered out (edge case), preserve original items
    if not scored:
        return list(items)

    scored.sort(key=lambda entry: (entry[0], entry[1]), reverse=True)

    primary: list[dict] = []
    overflow: list[dict] = []
    per_source_total: Counter = Counter()
    per_source_topic: Counter = Counter()

    for _, _, item in scored:
        bucket = _source_bucket(item)
        topic = str(item.get("topic") or "other")
        if (
            per_source_total[bucket] < max_per_source_total
            and per_source_topic[(bucket, topic)] < max_per_source_per_topic
        ):
            primary.append(item)
            per_source_total[bucket] += 1
            per_source_topic[(bucket, topic)] += 1
        else:
            overflow.append(item)

    return primary + overflow


class _ArticleLeadParser(HTMLParser):
    """Extract clean article paragraphs and meta description without external deps."""

    _SKIP_TAGS = frozenset({
        "script", "style", "noscript", "svg", "math", "iframe", "object",
        "template", "nav", "footer", "aside", "form", "button", "figure",
        "figcaption", "header",
    })

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip_stack: list[str] = []
        self.in_article = 0
        self.in_p = False
        self.cur_buf: list[str] = []
        self.article_paragraphs: list[str] = []
        self.body_paragraphs: list[str] = []
        self.meta_desc: str = ""

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "meta":
            attr_map = {k.lower(): (v or "") for k, v in attrs if k}
            name = (attr_map.get("name") or attr_map.get("property") or "").lower()
            if name in ("description", "og:description", "twitter:description"):
                content = attr_map.get("content", "").strip()
                if len(content) > len(self.meta_desc):
                    self.meta_desc = content
            return
        if tag in self._SKIP_TAGS:
            self.skip_stack.append(tag)
            return
        if self.skip_stack:
            return
        if tag in ("article", "main"):
            self.in_article += 1
        elif tag == "p":
            self.in_p = True
            self.cur_buf = []

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.skip_stack:
            pos = len(self.skip_stack) - 1 - self.skip_stack[::-1].index(tag)
            del self.skip_stack[pos:]
            return
        if self.skip_stack:
            return
        if tag in ("article", "main") and self.in_article > 0:
            self.in_article -= 1
        elif tag == "p" and self.in_p:
            self.in_p = False
            text = _normalize_ws("".join(self.cur_buf))
            self.cur_buf = []
            if len(text) >= 45 and not _BOILERPLATE_RE.search(text):
                if self.in_article > 0:
                    self.article_paragraphs.append(text)
                else:
                    self.body_paragraphs.append(text)

    def handle_data(self, data):
        if self.in_p and not self.skip_stack:
            self.cur_buf.append(data)


def _normalize_ws(text: str) -> str:
    text = unescape(text)
    text = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in text)
    return " ".join(text.split())


def extract_article_lead(html_bytes: bytes, *, max_chars: int = 1500) -> str:
    """Extract clean article lead paragraphs from raw HTML bytes."""
    if not html_bytes:
        return ""
    html_text = html_bytes.decode("utf-8", errors="ignore")
    parser = _ArticleLeadParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        pass

    paragraphs = parser.article_paragraphs or parser.body_paragraphs
    selected: list[str] = []
    seen: set[str] = set()
    total = 0
    for para in paragraphs:
        if para in seen:
            continue
        seen.add(para)
        if total + len(para) + 1 > max_chars:
            if not selected:
                selected.append(para[:max_chars].rstrip())
            break
        selected.append(para)
        total += len(para) + 1
        if len(selected) >= 6:
            break

    if selected:
        return " ".join(selected)[:max_chars].rstrip()
    meta = _normalize_ws(parser.meta_desc)
    return meta[:max_chars].rstrip() if len(meta) >= 45 else ""


def _should_enrich_url(url: str) -> bool:
    clean = normalize_news_url(url)
    if not clean or not clean.startswith("https://"):
        return False
    host = (urlsplit(clean).hostname or "").lower()
    if any(host == skip or host.endswith(f".{skip}") for skip in _SKIP_ENRICH_HOSTS):
        return False
    return True


async def _fetch_article_html(
    session: aiohttp.ClientSession,
    url: str,
    sem: asyncio.Semaphore,
    timeout_seconds: float,
) -> bytes:
    """Fetch bounded HTTPS HTML with at most 1 SSRF-validated HTTPS redirect."""
    current = normalize_news_url(url)
    if not current or not current.startswith("https://"):
        return b""
    for _ in range(2):
        try:
            async with sem:
                async with session.get(
                    current,
                    timeout=aiohttp.ClientTimeout(total=timeout_seconds),
                    allow_redirects=False,
                ) as resp:
                    if resp.status in (301, 302, 303, 307, 308):
                        loc = resp.headers.get("Location") or ""
                        next_url = normalize_news_url(urljoin(current, loc))
                        if not next_url or not _should_enrich_url(next_url):
                            return b""
                        current = next_url
                        continue
                    if resp.status != 200:
                        return b""
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if ctype and "html" not in ctype and "xml" not in ctype and "text" not in ctype:
                        return b""
                    buf = bytearray()
                    async for chunk in resp.content.iter_chunked(32 * 1024):
                        buf.extend(chunk)
                        if len(buf) >= MAX_ARTICLE_BYTES:
                            break
                    return bytes(buf)
        except Exception:
            return b""
    return b""


async def enrich_evidence_articles(
    evidence: list[dict],
    *,
    max_fetch: int = 24,
    min_existing_len: int = 650,
    timeout_seconds: float = 6.0,
) -> list[dict]:
    """Safely enrich short RSS teasers in `evidence` with actual article lead text.

    Returns a new list of evidence dicts (preserving exact `source_id`s and keys).
    Silently preserves the original RSS description if a site is paywalled, slow,
    or unreachable.
    """
    if not evidence:
        return []

    enriched = [dict(row) for row in evidence]
    targets: list[tuple[int, str]] = []
    for idx, row in enumerate(enriched):
        if len(targets) >= max_fetch:
            break
        desc = str(row.get("description") or "")
        url = str(row.get("url") or "")
        if len(desc) < min_existing_len and _should_enrich_url(url):
            targets.append((idx, url))

    if not targets:
        return enriched

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "es-419,es;q=0.9,en-US;q=0.8,en;q=0.7,pt;q=0.6",
    }
    sem = asyncio.Semaphore(ENRICH_CONCURRENCY)
    connector = aiohttp.TCPConnector(limit=ENRICH_CONCURRENCY)
    updated_count = 0
    try:
        async with aiohttp.ClientSession(connector=connector, headers=headers) as session:
            html_results = await asyncio.gather(
                *(_fetch_article_html(session, url, sem, timeout_seconds) for _, url in targets),
                return_exceptions=True,
            )
        for (idx, _), raw in zip(targets, html_results):
            if not isinstance(raw, bytes) or not raw:
                continue
            lead = extract_article_lead(raw, max_chars=1500)
            old_desc = str(enriched[idx].get("description") or "")
            if len(lead) > max(len(old_desc) + 80, 200):
                # Keep original RSS teaser prefix if not already repeated in lead
                if old_desc and old_desc[:60].lower() not in lead.lower():
                    combined = f"{old_desc} {lead}"[:1550].rstrip()
                else:
                    combined = lead[:1550].rstrip()
                enriched[idx]["description"] = combined
                updated_count += 1
    except Exception as exc:
        logger.warning("Article enrichment skipped (%s)", type(exc).__name__)

    if updated_count:
        logger.info("Enriched %d/%d evidence articles with full lead text", updated_count, len(targets))
    return enriched
