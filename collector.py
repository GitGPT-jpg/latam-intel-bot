"""
新闻采集模块 - 从 NewsAPI、GDELT、Google News RSS、直连 RSS 采集拉美资讯
"""
import asyncio
import logging
import feedparser
import aiohttp
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from config import config
from database import save_news_items

logger = logging.getLogger(__name__)

FRESHNESS_HOURS = 24  # 只保留24小时内的新闻，确保每日内容新鲜


def _is_within_24h(published_str: str) -> bool:
    """判断发布时间是否在24小时内，无法解析则默认保留"""
    if not published_str:
        return True
    now_utc = datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(hours=FRESHNESS_HOURS)
    # RFC 2822 格式（Google News RSS）
    try:
        dt = parsedate_to_datetime(published_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt >= cutoff
    except Exception:
        pass
    # ISO 8601 格式（NewsAPI: "2026-04-30T12:00:00Z"）
    try:
        dt = datetime.strptime(published_str[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        return dt >= cutoff
    except Exception:
        pass
    # GDELT 格式（"20260430T120000Z"）
    try:
        dt = datetime.strptime(published_str[:15], "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc)
        return dt >= cutoff
    except Exception:
        pass
    return True  # 无法解析则保留


class NewsAPICollector:
    """NewsAPI 采集器"""

    BASE_URL = "https://newsapi.org/v2/everything"

    def __init__(self):
        self.api_key = config.NEWS_API_KEY

    async def fetch_topic(self, session: aiohttp.ClientSession, topic: str, keywords: list[str]) -> list[dict]:
        if not self.api_key:
            logger.warning("NEWS_API_KEY not set, skipping NewsAPI collection")
            return []

        items = []
        from_date = (datetime.utcnow() - timedelta(hours=FRESHNESS_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")

        # 将前3个关键词合并成一个 OR 查询，减少 API 请求数
        query = " OR ".join(f'"{kw}"' for kw in keywords[:3])
        params = {
            "q": query,
            "from": from_date,
            "sortBy": "publishedAt",
            "pageSize": 30,
            "apiKey": self.api_key,
        }
        try:
            async with session.get(self.BASE_URL, params=params, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    for article in data.get("articles", []):
                        lang = article.get("language", "")
                        items.append({
                            "topic": topic,
                            "title": article.get("title", ""),
                            "description": article.get("description", ""),
                            "url": article.get("url", ""),
                            "source": article.get("source", {}).get("name", "NewsAPI"),
                            "published_at": article.get("publishedAt", ""),
                            "language": lang or "en",
                        })
                elif resp.status == 429:
                    logger.warning("NewsAPI rate limit hit for topic: %s", topic)
                else:
                    body = await resp.text()
                    logger.warning("NewsAPI %s for topic '%s': %s", resp.status, topic, body[:200])
        except Exception as e:
            logger.error("NewsAPI error for topic '%s': %s", topic, e)

        return items


class GDELTCollector:
    """GDELT 2.0 Doc API 采集器（免费，无需 key）"""

    BASE_URL = "https://api.gdeltproject.org/api/v2/doc/doc"

    async def fetch_topic(self, session: aiohttp.ClientSession, topic: str, keywords: list[str]) -> list[dict]:
        items = []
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
        try:
            async with session.get(self.BASE_URL, params=params, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                if resp.status == 200:
                    content_type = resp.headers.get("content-type", "")
                    if "json" not in content_type:
                        logger.warning("GDELT returned non-JSON for topic '%s': %s", topic, content_type)
                        return []
                    data = await resp.json()
                    for article in data.get("articles", []):
                        items.append({
                            "topic": topic,
                            "title": article.get("title", ""),
                            "description": article.get("seendescription", ""),
                            "url": article.get("url", ""),
                            "source": article.get("domain", "GDELT"),
                            "published_at": article.get("seendate", ""),
                            "language": article.get("language", "en"),
                        })
                else:
                    logger.warning("GDELT returned HTTP %s for topic '%s'", resp.status, topic)
        except Exception as e:
            logger.error("GDELT error for topic '%s': %s", topic, e)

        return items

        return items


class GoogleNewsRSSCollector:
    """Google News RSS 采集器（免费，无需 key）"""

    RSS_BASE = "https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en"

    async def fetch_topic(self, topic: str, keywords: list[str]) -> list[dict]:
        items = []
        for keyword in keywords[:2]:
            url = self.RSS_BASE.format(query=keyword.replace(" ", "+"))
            try:
                # feedparser 是同步的，用线程池执行
                loop = asyncio.get_event_loop()
                feed = await loop.run_in_executor(None, feedparser.parse, url)
                for entry in feed.entries[:15]:
                    raw_url = entry.get("link", "")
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
                        "source": entry.get("source", {}).get("title", "Google News"),
                        "published_at": entry.get("published", ""),
                        "language": "en",
                    }
                    if _is_within_24h(item["published_at"]):
                        items.append(item)
            except Exception as e:
                logger.error("Google News RSS error for '%s': %s", keyword, e)

        return items


class DirectRSSCollector:
    """直连知名媒体 RSS 源，按关键词过滤，映射到监测主题"""

    # (feed_url, feed_name, latam_only) — latam_only=True 表示该 feed 已是拉美专属无需再过滤
    FEEDS: list[tuple[str, str, bool]] = [
        # ── 英语国际主流媒体（拉美专版）────────────────────────────────
        ("https://feeds.reuters.com/reuters/latamNews", "Reuters LatAm", True),
        ("https://apnews.com/hub/latin-america?format=rss", "AP Latin America", True),
        ("https://www.economist.com/the-americas/rss.xml", "The Economist Americas", True),
        ("https://feeds.bbci.co.uk/mundo/rss.xml", "BBC Mundo", True),

        # ── 拉美本土主流媒体 ─────────────────────────────────────────
        ("https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/section/america/portada", "El País América", True),
        ("https://www.lanacion.com.ar/arc/outboundfeeds/rss/", "La Nación Argentina", True),
        ("https://en.mercopress.com/rss", "Mercopress", True),
        ("https://www.nodal.am/feed/", "NODAL", True),
        ("https://www.elnacional.com/feed/", "El Nacional Venezuela", True),
        ("https://www.infobae.com/feeds/rss/", "Infobae", True),
        ("https://www.clarin.com/rss/elmundo/", "Clarín Argentina", True),
        ("https://www.eluniversal.com.mx/rss.xml", "El Universal México", True),
        ("https://oglobo.globo.com/rss.xml", "O Globo Brasil", True),
        ("https://www.semana.com/rss-feed/", "Semana Colombia", True),
        ("https://elcomercio.pe/arc/outboundfeeds/rss/", "El Comercio Perú", True),
        ("https://www.latercera.com/rss/", "La Tercera Chile", True),
        ("https://feeds.feedburner.com/biobiochile", "BioBioChile", True),
        ("https://radio.uchile.cl/feed/", "Radio Universidad de Chile", True),
        ("https://ciperchile.cl/feed/", "CIPER Chile", True),
        ("https://www.elciudadano.com/feed/", "El Ciudadano Chile", True),
        ("https://www.eltiempo.com/rss/mundo.xml", "El Tiempo Colombia", True),

        # ── 拉美安全/调查媒体 ─────────────────────────────────────────
        ("https://insightcrime.org/feed/", "InSight Crime", True),
        ("https://www.americasquarterly.org/feed/", "Americas Quarterly", True),

        # ── 智库/政策机构 ─────────────────────────────────────────────
        ("https://www.as-coa.org/rss.xml", "AS/COA Americas", True),
        ("https://www.wilsoncenter.org/rss.xml", "Wilson Center", False),
        ("https://nacla.org/rss.xml", "NACLA", True),

        # ── 中国对拉美视角 ────────────────────────────────────────────
        ("http://www.xinhuanet.com/english/rss/worldrss.xml", "Xinhua World", False),
        ("https://www.chinadaily.com.cn/rss/cndy_rss.xml", "China Daily", False),
        ("http://spanish.xinhuanet.com/rss/america.xml", "Xinhua Español", True),

        # ── 全球综合（地域关键词过滤）────────────────────────────────
        ("https://rss.nytimes.com/services/xml/rss/nyt/World.xml", "NYT World", False),
        ("https://feeds.washingtonpost.com/rss/world", "WashPost World", False),
        ("https://www.scmp.com/rss/2/feed", "SCMP", False),
        ("https://rss.dw.com/rdf/rss-en-world", "DW World", False),
        ("https://feeds.folha.uol.com.br/mundo/rss091.xml", "Folha São Paulo", False),
        ("https://rss.dw.com/rdf/rss-es-world", "DW Español", False),
        ("https://www.ft.com/world?format=rss", "Financial Times World", False),
    ]

    # 拉美地理上下文词（非专属 feed 需至少匹配一个），含英语/西语常见形式
    LATAM_CONTEXT: list[str] = [
        "latin america", "latinoamerica", "latin-america", "latam",
        "south america", "sudamerica", "central america", "centroamerica",
        "caribbean", "caribe",
        # 国家/形容词（英语+西语两种形式）
        "mexico", "mexicano", "mexicana", "mexican",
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
        # 地区组织
        "mercosur", "celac", "alba ", "caricom",
    ]

    # 每个主题的关键词集合（小写）
    TOPIC_KEYWORDS: dict[str, list[str]] = {
        "china_policy": [
            "chinese", "beijing", "xi jinping", "belt road", "belt and road",
            "china policy", "china relation", "china trade", "china deal",
            "china agreement", "china cooperation", "china summit",
            "relaciones con china", "política china", "china acuerdo",
            "china inversión", "bri ", "silk road",
        ],
        "us_relations": [
            "united states", "estados unidos", "washington", "pentagon",
            "trade deal", "tariff", "sanction", "military cooperation",
            "narco", "cartel", "drug trafficking", "drug war",
            "eeuu", "u.s.", "biden", "trump", "white house",
            "state department", "usaid", "dea ", "southcom",
        ],
        "chinese_enterprises": [
            "chinese compan", "chinese invest", "huawei", "byd", "alibaba",
            "tencent", "sinopec", "cosco", "china invest", "empresa china",
            "inversión china", "compañía china", "chinese firm",
            "chinese bank", "sinohydro", "crcc ", "citic ", "exim bank",
            "saic ", "chery", "geely", "xiaomi", "zte ",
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

    async def fetch_all_topics(self) -> list[dict]:
        """一次性拉取所有 RSS 源，按关键词 + 拉美地域过滤，映射到各主题"""
        all_items: list[dict] = []
        loop = asyncio.get_event_loop()

        for feed_url, feed_name, latam_only in self.FEEDS:
            try:
                feed = await loop.run_in_executor(None, feedparser.parse, feed_url)
                for entry in feed.entries[:30]:
                    pub = entry.get("published", entry.get("updated", ""))
                    if not _is_within_24h(pub):
                        continue
                    title = entry.get("title", "")
                    summary = entry.get("summary", "")
                    combined = (title + " " + summary).lower()

                    # 非拉美专属 feed：要求内容包含拉美地理词
                    if not latam_only and not any(lw in combined for lw in self.LATAM_CONTEXT):
                        continue

                    # 按优先顺序匹配主题（latam_general 兜底）
                    matched_topic = None
                    for topic_key, kws in self.TOPIC_KEYWORDS.items():
                        if topic_key == "latam_general":
                            continue  # 最后再判断兜底
                        if any(kw in combined for kw in kws):
                            matched_topic = topic_key
                            break

                    # 兜底：拉美专属 feed 直接归入 latam_general，
                    # 非专属 feed 已通过地域词过滤，也归入 latam_general
                    if matched_topic is None:
                        matched_topic = "latam_general"

                    all_items.append({
                        "topic": matched_topic,
                        "title": title,
                        "description": summary[:500],
                        "url": entry.get("link", ""),
                        "source": feed_name,
                        "published_at": pub,
                        "language": "en",
                    })
            except Exception as e:
                logger.error("DirectRSS error for '%s': %s", feed_url, e)

        logger.info("DirectRSS collected %d fresh items from %d feeds", len(all_items), len(self.FEEDS))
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

    def __init__(self):
        self.api_token = config.THE_NEWS_API_KEY

    async def fetch_topic(self, session: aiohttp.ClientSession, topic: str, keywords: list[str]) -> list[dict]:
        if not self.api_token:
            return []

        items = []
        published_after = (datetime.now(timezone.utc) - timedelta(hours=FRESHNESS_HOURS)).strftime("%Y-%m-%dT%H:%M:%S")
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
        try:
            async with session.get(self.BASE_URL, params=params, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    for article in data.get("data", []):
                        items.append({
                            "topic": topic,
                            "title": article.get("title", ""),
                            "description": article.get("description", "") or article.get("snippet", ""),
                            "url": article.get("url", ""),
                            "source": article.get("source", "TheNewsAPI"),
                            "published_at": article.get("published_at", ""),
                            "language": article.get("language", "en"),
                        })
                elif resp.status == 422:
                    body = await resp.text()
                    logger.warning("TheNewsAPI 422 for topic '%s': %s", topic, body[:200])
                elif resp.status == 429:
                    logger.warning("TheNewsAPI rate limit hit for topic: %s", topic)
                else:
                    body = await resp.text()
                    logger.warning("TheNewsAPI %s for topic '%s': %s", resp.status, topic, body[:200])
        except Exception as e:
            logger.error("TheNewsAPI error for topic '%s': %s", topic, e)

        return items


class MediastackCollector:
    """Mediastack 付费采集器 — 13种语言，7500+新闻源
    注册地址：https://mediastack.com/signup/standard
    推荐套餐：Standard $25/mo（1万次请求/月）"""

    BASE_URL = "http://api.mediastack.com/v1/news"
    LATAM_COUNTRIES = "mx,br,ar,co,cl,pe,ve,cu,pa,ec,bo,uy,py"

    def __init__(self):
        self.api_key = config.MEDIASTACK_API_KEY

    async def fetch_topic(self, session: aiohttp.ClientSession, topic: str, keywords: list[str]) -> list[dict]:
        if not self.api_key:
            return []

        items = []
        # Mediastack 用 keywords 参数，逗号分隔
        kw_str = ",".join(keywords[:3])
        today = datetime.utcnow().strftime("%Y-%m-%d")
        yesterday = (datetime.utcnow() - timedelta(hours=FRESHNESS_HOURS)).strftime("%Y-%m-%d")
        params = {
            "access_key": self.api_key,
            "keywords": kw_str,
            "languages": "en,es,pt",
            "countries": self.LATAM_COUNTRIES,
            "date": f"{yesterday},{today}",
            "sort": "published_desc",
            "limit": 25,
        }
        try:
            async with session.get(self.BASE_URL, params=params, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    for article in data.get("data", []):
                        items.append({
                            "topic": topic,
                            "title": article.get("title", ""),
                            "description": article.get("description", ""),
                            "url": article.get("url", ""),
                            "source": article.get("source", "Mediastack"),
                            "published_at": article.get("published_at", ""),
                            "language": article.get("language", "en"),
                        })
                elif resp.status == 429:
                    logger.warning("Mediastack rate limit hit for topic: %s", topic)
                else:
                    body = await resp.text()
                    logger.warning("Mediastack %s for topic '%s': %s", resp.status, topic, body[:200])
        except Exception as e:
            logger.error("Mediastack error for topic '%s': %s", topic, e)

        return items




async def collect_all_topics() -> int:
    """采集所有主题的新闻，返回保存的新闻数量"""
    all_items = []
    newsapi = NewsAPICollector()
    gdelt = GDELTCollector()
    rss = GoogleNewsRSSCollector()
    direct_rss = DirectRSSCollector()
    thenewsapi = TheNewsAPICollector()
    mediastack = MediastackCollector()

    connector = aiohttp.TCPConnector(limit=10, ssl=False)
    async with aiohttp.ClientSession(connector=connector) as session:
        tasks = []
        for topic_key, topic_cfg in config.SEARCH_TOPICS.items():
            keywords = topic_cfg["keywords"]
            tasks.append(newsapi.fetch_topic(session, topic_key, keywords))
            tasks.append(gdelt.fetch_topic(session, topic_key, keywords))
            tasks.append(rss.fetch_topic(topic_key, keywords))
            tasks.append(thenewsapi.fetch_topic(session, topic_key, keywords))
            tasks.append(mediastack.fetch_topic(session, topic_key, keywords))

        results = await asyncio.gather(*tasks, return_exceptions=True)

    # 直连 RSS 单独收集（不依赖 aiohttp session）
    direct_items = await direct_rss.fetch_all_topics()

    for result in results:
        if isinstance(result, Exception):
            logger.error("Collection task failed: %s", result)
        elif isinstance(result, list):
            all_items.extend(result)

    all_items.extend(direct_items)

    # 过滤空标题，并过滤24小时以外的旧新闻
    all_items = [item for item in all_items if item.get("title")]
    fresh_count = len(all_items)
    all_items = [item for item in all_items if _is_within_24h(item.get("published_at", ""))]
    stale_filtered = fresh_count - len(all_items)
    if stale_filtered > 0:
        logger.info("Filtered out %d articles older than 24h", stale_filtered)

    saved = await save_news_items(all_items)
    logger.info("Collected %d items, saved %d new items", len(all_items), saved)
    return saved


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(collect_all_topics())
