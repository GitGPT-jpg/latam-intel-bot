"""
新闻采集模块 - 从 NewsAPI、GDELT、Google News RSS、直连 RSS 采集拉美资讯
"""
import asyncio
import logging
import re
import aiohttp
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit
from config import config
from database import save_news_items
from feed_fetch import FeedFetcher, log_failure
from news_utils import as_utc, parse_published_at

FRESHNESS_HOURS = 24  # 只保留24小时内的新闻，确保每日内容新鲜


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _is_within_24h(published_str: object, *, now: datetime | None = None) -> bool:
    """Strict [now - 24h, now] using the shared, offset-preserving UTC parser."""
    current = as_utc(now if now is not None else _utc_now())
    published = parse_published_at(published_str)
    return (
        published is not None
        and current - timedelta(hours=FRESHNESS_HOURS) <= published <= current
    )


def _new_status() -> dict:
    return {
        "started_at": None, "finished_at": None, "articles": 0, "saved": 0,
        "providers": {
            name: {"success": 0, "failed": 0, "skipped": 0, "articles": 0}
            for name in (
                "NewsAPI", "GDELT", "GoogleNewsRSS", "DirectRSS", "TheNewsAPI", "Mediastack",
            )
        },
    }


# Mutated in place so a main-thread import sees the most recent run.
# success/failed count logical requests (RSS retries are one request).
last_collection_status = _new_status()


def _record(stats: dict | None, provider: str, field: str, count: int = 1) -> None:
    if stats is not None:
        stats["providers"][provider][field] += count


def _fresh_items(items: list[dict]) -> list[dict]:
    now = _utc_now()
    return [
        item for item in items
        if item.get("title") and _is_within_24h(item.get("published_at"), now=now)
    ]


async def _api_items(
    session, url, params, provider, topic, stats, *, records="data",
) -> list[dict]:
    """One request per topic, no paid-quota retries or credential redirects."""
    status = None
    try:
        if urlsplit(url).scheme != "https":
            raise ValueError("HTTPS required")
        async with session.get(
            url, params=params,
            timeout=aiohttp.ClientTimeout(total=20 if provider == "GDELT" else 15),
            allow_redirects=False,
        ) as response:
            status = response.status
            if status != 200:
                log_failure(provider, topic, status, "HTTPError")
                _record(stats, provider, "failed")
                return []
            data = await response.json()
            if not isinstance(data, dict) or data.get("error") or data.get("status") == "error":
                raise ValueError("Invalid API response")
            articles = data.get(records, [])
            if not isinstance(articles, list):
                raise ValueError("Invalid articles")
            items = []
            for article in articles:
                if not isinstance(article, dict):
                    continue
                source = article.get("source") or provider
                if isinstance(source, dict):
                    source = source.get("name", provider)
                items.append({
                    "topic": topic,
                    "title": article.get("title", ""),
                    "description": (
                        article.get("description") or article.get("snippet")
                        or article.get("seendescription", "")
                    ),
                    "url": article.get("url", ""),
                    "source": article.get("domain") or source,
                    "published_at": (
                        article.get("publishedAt") or article.get("published_at")
                        or article.get("seendate", "")
                    ),
                    "language": article.get("language") or "",
                    "country": (
                        article.get("country") or article.get("locale")
                        or article.get("sourcecountry") or ""
                    ),
                })
        items = _fresh_items(items)
        _record(stats, provider, "success")
        _record(stats, provider, "articles", len(items))
        return items
    except Exception as exc:
        log_failure(provider, topic, status, type(exc).__name__)
        _record(stats, provider, "failed")
        return []


def _rss_metadata(entry: dict, feed: dict) -> dict:
    """Prefer explicit entry/channel metadata; ccTLD only hints source country.

    Never infer article language from a country, or country from en-US language.
    Unknowns stay empty instead of pretending every source is English.
    """
    source = entry.get("source") or {}
    if not isinstance(source, dict):
        source = {}
    language = entry.get("language") or source.get("language") or feed.get("language") or ""
    if isinstance(language, str):
        language = language.strip().lower().replace("_", "-")
        language = (
            language.split("-")[0]
            if re.fullmatch(r"[a-z]{2,3}(?:-[a-z0-9]+)*", language) else ""
        )
    else:
        language = ""
    country = entry.get("country") or source.get("country") or feed.get("country") or ""
    if isinstance(country, str) and re.fullmatch(r"[a-zA-Z]{2}", country.strip()):
        country = country.strip().upper()
    else:
        country = ""
    if not country:
        # Publisher metadata link only; an entry's linked foreign story isn't proof.
        for link in (source.get("href"), feed.get("link")):
            try:
                tld = (urlsplit(link or "").hostname or "").rsplit(".", 1)[-1].lower()
            except ValueError:
                continue
            if tld in {"mx", "br", "ar", "co", "cl", "pe", "ve", "ec", "bo", "py", "uy",
                       "cu", "pa", "cr", "gt", "hn", "ni", "sv", "do", "ht", "jm", "gy",
                       "sr", "bz", "bb", "bs", "tt"}:
                country = tld.upper()
                break
    return {"language": language, "country": country}


class NewsAPICollector:
    """NewsAPI 采集器"""

    BASE_URL = "https://newsapi.org/v2/everything"

    def __init__(self, stats: dict | None = None):
        self.api_key = (config.NEWS_API_KEY or "").strip()
        self.stats = stats

    async def fetch_topic(self, session: aiohttp.ClientSession, topic: str, keywords: list[str]) -> list[dict]:
        if not self.api_key:
            _record(self.stats, "NewsAPI", "skipped")
            return []

        from_date = (_utc_now() - timedelta(hours=FRESHNESS_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")

        # 将前3个关键词合并成一个 OR 查询，减少 API 请求数
        query = " OR ".join(f'"{kw}"' for kw in keywords[:3])
        params = {
            "q": query,
            "from": from_date,
            "sortBy": "publishedAt",
            "pageSize": 30,
            "apiKey": self.api_key,
        }
        return await _api_items(
            session, self.BASE_URL, params, "NewsAPI", topic, self.stats, records="articles",
        )


class GDELTCollector:
    """GDELT 2.0 Doc API 采集器（免费，无需 key）"""

    BASE_URL = "https://api.gdeltproject.org/api/v2/doc/doc"

    def __init__(self, stats: dict | None = None):
        self.stats = stats

    async def fetch_topic(self, session: aiohttp.ClientSession, topic: str, keywords: list[str]) -> list[dict]:
        # 用前2个关键词组合，去掉复杂的 sourcelang 过滤（会触发 GDELT HTML 错误页）
        query = " OR ".join(f'"{kw}"' for kw in keywords[:2])
        params = {
            "query": query,
            "mode": "artlist",
            "maxrecords": 25,
            "format": "json",
            "sort": "DateDesc",
            "timespan": "1d",
        }
        return await _api_items(
            session, self.BASE_URL, params, "GDELT", topic, self.stats, records="articles",
        )


class GoogleNewsRSSCollector:
    """Google News RSS 采集器（免费，无需 key）"""

    RSS_BASE = "https://news.google.com/rss/search"

    def __init__(self, fetcher: FeedFetcher | None = None, stats: dict | None = None):
        self.fetcher = fetcher
        self.stats = stats

    async def fetch_topic(self, topic: str, keywords: list[str]) -> list[dict]:
        if self.fetcher is None:
            async with aiohttp.ClientSession() as session:
                collector = GoogleNewsRSSCollector(FeedFetcher(session), self.stats)
                return await collector.fetch_topic(topic, keywords)
        items = []

        async def fetch_keyword(keyword):
            url = self.RSS_BASE + "?" + urlencode({
                "q": keyword, "hl": "en-US", "gl": "US", "ceid": "US:en",
            })
            try:
                feed = await self.fetcher.fetch(url, provider="GoogleNewsRSS", topic=topic)
                if feed is None:
                    _record(self.stats, "GoogleNewsRSS", "failed")
                    return []
                found = []
                for entry in feed.get("entries", [])[:15]:
                    raw_url = entry.get("link") or ""
                    # Google News RSS 返回 /rss/articles/ 路径，浏览器无法直接打开
                    # 改为 /articles/ 路径，点击后正常跳转到原文
                    article_url = raw_url.replace(
                        "news.google.com/rss/articles/",
                        "news.google.com/articles/"
                    )
                    item = {
                        "topic": topic,
                        "title": entry.get("title", ""),
                        "description": entry.get("summary", ""),
                        "url": article_url,
                        "source": (entry.get("source") or {}).get("title", "Google News"),
                        "published_at": entry.get("published") or entry.get("updated", ""),
                        **_rss_metadata(entry, feed.get("feed", {})),
                    }
                    found.append(item)
                found = _fresh_items(found)
                _record(self.stats, "GoogleNewsRSS", "success")
                _record(self.stats, "GoogleNewsRSS", "articles", len(found))
                return found
            except Exception as exc:
                log_failure("GoogleNewsRSS", topic, None, type(exc).__name__)
                _record(self.stats, "GoogleNewsRSS", "failed")
                return []

        for found in await asyncio.gather(*(fetch_keyword(keyword) for keyword in keywords[:2])):
            items.extend(found)
        return items


class DirectRSSCollector:
    """直连知名媒体 RSS 源，按关键词过滤，映射到监测主题"""

    # (feed_url, feed_name, latam_only) — 均经实测直连 HTTP 200（无重定向）
    # latam_only=True 表示该 feed 已是拉美专属无需再做地域词过滤
    FEEDS: list[tuple[str, str, bool]] = [
        # ── 国际一线财经与权威媒体（对标 WSJ / BBC / FT / Economist / NYT）────
        ("https://feeds.content.dowjones.io/public/rss/RSSWorldNews", "WSJ World", False),
        ("https://feeds.content.dowjones.io/public/rss/RSSMarketsMain", "WSJ Markets", False),
        ("https://feeds.bbci.co.uk/news/world/latin_america/rss.xml", "BBC Latin America", True),
        ("https://feeds.bbci.co.uk/mundo/rss.xml", "BBC Mundo", False),
        ("https://www.ft.com/latin-america?format=rss", "Financial Times LatAm", True),
        ("https://www.ft.com/world?format=rss", "Financial Times World", False),
        ("https://www.economist.com/the-americas/rss.xml", "The Economist Americas", False),
        ("https://rss.nytimes.com/services/xml/rss/nyt/Americas.xml", "NYT Americas", True),
        ("https://rss.nytimes.com/services/xml/rss/nyt/World.xml", "NYT World", False),
        ("https://www.cnbc.com/id/100727362/device/rss/rss.html", "CNBC World", False),
        ("https://rss.dw.com/rdf/rss-en-world", "DW World", False),
        ("https://www.aljazeera.com/xml/rss/all.xml", "Al Jazeera", False),
        ("https://www.scmp.com/rss/2/feed/", "SCMP", False),
        ("https://www.xinhuanet.com/english/rss/worldrss.xml", "Xinhua World", False),

        # ── 中拉深度专题媒体（能源/矿产/基建/对华投资）────────────────────────
        ("https://dialogue.earth/en/feed/", "Dialogue Earth", False),
        ("https://dialogue.earth/es/feed/", "Dialogue Earth Español", True),

        # ── 拉美一线财经与区域主流大报 ────────────────────────────────────────
        ("https://www.bloomberglinea.com/arc/outboundfeeds/rss/?outputType=xml", "Bloomberg Línea", True),
        ("https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/america/portada", "El País América", True),
        ("https://www.france24.com/en/americas/rss", "France 24 Americas", True),
        ("https://www.france24.com/es/am%C3%A9rica-latina/rss", "France 24 Español", True),
        ("https://en.mercopress.com/rss", "Mercopress", True),
        ("https://www.df.cl/noticias/site/list/port/rss.xml", "Diario Financiero Chile", True),
        ("https://www.latercera.com/arc/outboundfeeds/rss/?outputType=xml", "La Tercera Chile", False),
        ("https://www.ciperchile.cl/feed/", "CIPER Chile", False),
        ("https://www.lanacion.com.ar/arc/outboundfeeds/rss/", "La Nación Argentina", False),
        ("https://www.batimes.com.ar/feed", "Buenos Aires Times", True),
        ("https://mexiconewsdaily.com/feed/", "Mexico News Daily", True),
        ("https://feeds.folha.uol.com.br/mundo/rss091.xml", "Folha São Paulo", False),
        ("https://www.elnacional.com/feed/", "El Nacional Venezuela", False),
        ("https://www.eltiempo.com/rss/mundo.xml", "El Tiempo Colombia", False),
        ("https://www.nodal.am/feed/", "NODAL", True),
        ("https://radio.uchile.cl/feed/", "Radio Universidad de Chile", False),
        ("https://feeds.feedburner.com/biobiochile", "BioBioChile", False),
        ("https://www.elciudadano.com/feed/", "El Ciudadano Chile", False),
    ]

    # 拉美地理上下文词（非专属 feed 需至少匹配一个），含英语/西语常见形式
    LATAM_CONTEXT: list[str] = [
        "latin america", "latinoamerica", "latinoamérica", "américa latina",
        "america latina", "latin-america", "latam",
        "south america", "sudamerica", "sudamérica", "central america", "centroamerica",
        "caribbean", "caribe",
        # 国家/形容词（英语+西语两种形式）
        "mexico", "méxico", "mexicano", "mexicana", "mexican",
        "brasil", "brazil", "brasileño", "brasileira", "brazilian",
        "argentin",  # argentina/argentino/argentina 共同前缀
        "colombia", "colombiano", "colombian",
        "chile", "chileno", "chilean",
        "peru", "perú", "peruano", "peruvian",
        "venezuel",  # venezuela/venezolano 前缀
        "ecuador",
        "bolivia", "boliviano",
        "paraguay", "paraguayo",
        "uruguay", "uruguayo",
        "cuba", "cubano", "cuban",
        "panama", "panamá",
        "costa rica",
        "guatemal",  # guatemala/guatemalteco
        "hondur",  # honduras/hondureño
        "nicarag",  # nicaragua/nicaragüense
        "salvador",  # el salvador
        "dominican", "dominicana", "haiti", "haití", "jamaica", "guyana",
        "suriname", "surinam", "belize", "belice", "barbados", "bahamas", "trinidad",
        # 地区组织
        "mercosur", "celac", "alba ", "caricom",
    ]

    # 每个主题的关键词集合（小写）
    TOPIC_KEYWORDS: dict[str, list[str]] = {
        "china_policy": [
            "chinese", "beijing", "pekín", "pekin", "xi jinping", "belt road", "belt and road",
            "china policy", "china relation", "china trade", "china deal",
            "china agreement", "china cooperation", "china summit",
            "relaciones con china", "política china", "china acuerdo",
            "china inversión", "bri ", "silk road", "brics", "china ",
            "comercio con china", "gobierno chino",
        ],
        "us_relations": [
            "united states", "estados unidos", "washington", "pentagon",
            "trade deal", "tariff", "arancel", "sanction", "sancion", "military cooperation",
            "narco", "cartel", "drug trafficking", "drug war",
            "eeuu", "u.s.", "biden", "trump", "white house", "ofac",
            "state department", "usaid", "dea ", "southcom",
        ],
        "chinese_enterprises": [
            "chinese compan", "chinese invest", "huawei", "byd ", "alibaba",
            "tencent", "sinopec", "cosco", "chancay", "china invest", "empresa china",
            "inversión china", "compañía china", "chinese firm",
            "chinese bank", "sinohydro", "crcc ", "citic ", "exim bank",
            "saic ", "chery", "geely", "xiaomi", "zte ", "tianqi", "ganfeng",
            "catl", "zijin", "state grid", "cnooc", "petrochina", "china mobile",
            "didi ", "temu ", " shein ", "tiktok",
        ],
        "organizations": [
            "celac", "alba ", "mercosur", "caricom",
            "organización", "declaración conjunta", "cumbre",
            "oas ", "unasur", "paho ", "idb ", "iadb ",
            "inter-american", "interamerican", "cepal", "eclac",
        ],
        "political_parties": [
            "partido ", "political party", "election", "elección",
            "izquierda", "derecha", "populist", "socialist", "conservative",
            "gobierno", "gobernador", "presidente", "president ",
            "congress", "senado", "parlamento", "legisl",
            "campaña electoral", "voto", "referendum", "plebiscito",
            "boric", "gabriel boric", "chile president", "chile gobierno",
        ],
        "risk_warning": [
            "nationalization", "expropri", "protest", "protesta",
            "instability", "inestabilidad", "corruption", "corrupción",
            "crisis ", "riesgo", "regulatory risk", "sanction",
            "narcotráfico", "narcotrafico", "cartel", "violencia",
            "coup", "golpe", "uprising", "levantamiento",
            "strike", "huelga", "devaluation", "default",
            "inflation", "inflación", "poverty", "pobreza",
        ],
        "latam_general": [
            # 兜底分类：只要涉及拉美地域，没被其他主题匹配的文章放这里
            # 关键词与 LATAM_CONTEXT 一致，确保所有拉美相关文章都能落入至少一个主题
            "latin america", "latinoamerica", "latam", "south america",
            "mexico", "brazil", "brasil", "argentina", "colombia", "chile",
            "peru", "venezuela", "ecuador", "bolivia", "cuba", "panama",
            "costa rica", "guatemala", "honduras", "nicaragua", "uruguay",
            "celac", "mercosur",
        ],
    }

    TOPIC_PRIORITY = (
        "risk_warning", "chinese_enterprises", "organizations",
        "political_parties", "us_relations", "china_policy",
    )

    def __init__(self, fetcher: FeedFetcher | None = None, stats: dict | None = None):
        self.fetcher = fetcher
        self.stats = stats

    async def fetch_all_topics(self) -> list[dict]:
        """一次性拉取所有 RSS 源，按关键词 + 拉美地域过滤，映射到各主题"""
        if self.fetcher is None:
            async with aiohttp.ClientSession() as session:
                collector = DirectRSSCollector(FeedFetcher(session), self.stats)
                collector.FEEDS = self.FEEDS
                return await collector.fetch_all_topics()

        async def fetch_one(feed_url, feed_name, latam_only):
            try:
                feed = await self.fetcher.fetch(feed_url, provider="DirectRSS")
                if feed is None:
                    _record(self.stats, "DirectRSS", "failed")
                    return []
                items = []
                now = _utc_now()
                for entry in feed.get("entries", [])[:30]:
                    pub = entry.get("published") or entry.get("updated", "")
                    if not _is_within_24h(pub, now=now):
                        continue
                    title = entry.get("title") or ""
                    if not title:
                        continue
                    summary = entry.get("summary") or ""
                    combined = (title + " " + summary).lower()

                    # 非拉美专属 feed：要求内容包含拉美地理词
                    if not latam_only and not any(lw in combined for lw in self.LATAM_CONTEXT):
                        continue

                    # 按优先顺序匹配主题（latam_general 兜底）
                    matched_topic = None
                    for topic_key in self.TOPIC_PRIORITY:
                        kws = self.TOPIC_KEYWORDS[topic_key]
                        if any(kw in combined for kw in kws):
                            matched_topic = topic_key
                            break

                    # 兜底：拉美专属 feed 直接归入 latam_general，
                    # 非专属 feed 已通过地域词过滤，也归入 latam_general
                    if matched_topic is None:
                        matched_topic = "latam_general"

                    items.append({
                        "topic": matched_topic,
                        "title": title,
                        "description": summary[:1200],
                        "url": entry.get("link", ""),
                        "source": feed_name,
                        "published_at": pub,
                        **_rss_metadata(entry, feed.get("feed", {})),
                    })
                _record(self.stats, "DirectRSS", "success")
                _record(self.stats, "DirectRSS", "articles", len(items))
                return items
            except Exception as exc:
                log_failure("DirectRSS", "all", None, type(exc).__name__)
                _record(self.stats, "DirectRSS", "failed")
                return []

        results = await asyncio.gather(*(fetch_one(*feed) for feed in self.FEEDS))
        all_items = [item for result in results for item in result]
        return all_items


class TheNewsAPICollector:
    """TheNewsAPI.com 付费采集器 — 每日万次请求，100条/次，支持西语/葡语
    注册地址：https://www.thenewsapi.com/register
    推荐套餐：Standard $49/mo（10K请求/天，100条/次）"""

    BASE_URL = "https://api.thenewsapi.com/v1/news/all"

    # 每个主题使用简短关键词（不加引号），TheNewsAPI 对精确短语匹配较严格
    # 同时加 locale 过滤拉美国家媒体，大幅提升相关性
    TOPIC_QUERIES: dict[str, str] = {
        "china_policy": "China Latin America OR China Mexico OR China Brazil OR CELAC China OR China Caribbean",
        "us_relations": "United States Latin America OR Washington Mexico OR US Venezuela OR narco cartel drug",
        "chinese_enterprises": "Chinese investment Latin America OR Huawei Mexico OR BYD Brazil OR China infrastructure",
        "organizations": "CELAC OR Mercosur OR ALBA China OR OAS Latin America OR UNASUR",
        "political_parties": "Latin America election OR Mexico partido OR Venezuela Maduro OR Brazil Lula OR Colombia election",
        "risk_warning": "Venezuela crisis OR Mexico cartel violence OR Cuba protest OR Bolivia nationalization OR Latin America corruption",
    }
    LATAM_LOCALES = "mx,br,ar,co,cl,pe,ve,cu,pa,ec,bo,uy,py,cr"

    def __init__(self, stats: dict | None = None):
        self.api_token = (config.THE_NEWS_API_KEY or "").strip()
        self.stats = stats

    async def fetch_topic(self, session: aiohttp.ClientSession, topic: str, keywords: list[str]) -> list[dict]:
        if not self.api_token:
            _record(self.stats, "TheNewsAPI", "skipped")
            return []

        published_after = (_utc_now() - timedelta(hours=FRESHNESS_HOURS)).strftime("%Y-%m-%dT%H:%M:%S")
        query = self.TOPIC_QUERIES.get(topic)
        if not query:
            # Fallback: take first 2 words of each keyword phrase, no quoting
            parts = []
            for kw in keywords[:3]:
                words = kw.strip().split()
                parts.append(" ".join(words[:3]))
            query = " OR ".join(parts)

        params = {
            "api_token": self.api_token,
            "search": query,
            "language": "en,es,pt",
            "published_after": published_after,
            "sort": "published_at",
            "limit": 25,
        }
        return await _api_items(session, self.BASE_URL, params, "TheNewsAPI", topic, self.stats)


class MediastackCollector:
    """Mediastack 付费采集器 — 13种语言，7500+新闻源
    注册地址：https://mediastack.com/signup/standard
    推荐套餐：Standard $25/mo（1万次请求/月）"""

    BASE_URL = "https://api.mediastack.com/v1/news"
    LATAM_COUNTRIES = "mx,br,ar,co,cl,pe,ve,cu,pa,ec,bo,uy,py"

    def __init__(self, stats: dict | None = None):
        self.api_key = (config.MEDIASTACK_API_KEY or "").strip()
        self.stats = stats

    async def fetch_topic(self, session: aiohttp.ClientSession, topic: str, keywords: list[str]) -> list[dict]:
        if not self.api_key:
            _record(self.stats, "Mediastack", "skipped")
            return []

        # Mediastack 用 keywords 参数，逗号分隔
        kw_str = ",".join(keywords[:3])
        now = _utc_now()
        today = now.strftime("%Y-%m-%d")
        yesterday = (now - timedelta(hours=FRESHNESS_HOURS)).strftime("%Y-%m-%d")
        params = {
            "access_key": self.api_key,
            "keywords": kw_str,
            "languages": "en,es,pt",
            "countries": self.LATAM_COUNTRIES,
            "date": f"{yesterday},{today}",
            "sort": "published_desc",
            "limit": 25,
        }
        return await _api_items(session, self.BASE_URL, params, "Mediastack", topic, self.stats)


async def collect_all_topics() -> int:
    """采集所有主题的新闻，返回保存的新闻数量"""
    last_collection_status.clear()
    last_collection_status.update(_new_status())
    stats = last_collection_status
    stats["started_at"] = _utc_now().isoformat()
    try:
        # Default certificate and hostname verification.
        connector = aiohttp.TCPConnector(limit=10)
        headers = {"User-Agent": "Mozilla/5.0 (compatible; LatamIntelBot/2.1)"}
        async with aiohttp.ClientSession(
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=20),
            headers=headers,
        ) as session:
            fetcher = FeedFetcher(session)
            rss = GoogleNewsRSSCollector(fetcher, stats)
            direct_rss = DirectRSSCollector(fetcher, stats)
            providers = (
                ("NewsAPI", NewsAPICollector(stats)),
                ("GDELT", GDELTCollector(stats)),
                ("TheNewsAPI", TheNewsAPICollector(stats)),
                ("Mediastack", MediastackCollector(stats)),
            )
            tasks = []
            labels = []
            for topic_key, topic_cfg in config.SEARCH_TOPICS.items():
                keywords = topic_cfg["keywords"]
                for provider, collector in providers:
                    tasks.append(collector.fetch_topic(session, topic_key, keywords))
                    labels.append((provider, topic_key))
                tasks.append(rss.fetch_topic(topic_key, keywords))
                labels.append(("GoogleNewsRSS", topic_key))
            tasks.append(direct_rss.fetch_all_topics())
            labels.append(("DirectRSS", "all"))
            results = await asyncio.gather(*tasks, return_exceptions=True)

        all_items = []
        for (provider, topic), result in zip(labels, results):
            if isinstance(result, BaseException):
                log_failure(provider, topic, None, type(result).__name__)
                _record(stats, provider, "failed")
            elif isinstance(result, list):
                all_items.extend(result)
        all_items = _fresh_items(all_items)
        stats["articles"] = len(all_items)
        saved = await save_news_items(all_items)
        stats["saved"] = saved
        return saved
    finally:
        stats["finished_at"] = _utc_now().isoformat()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(collect_all_topics())
