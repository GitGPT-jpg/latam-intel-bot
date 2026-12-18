"""Spanish CEFR (DELE A2-C1) readability classification and learning metadata.

Provides:
1. Detection of whether a news source/article is natively written in Spanish.
2. Deterministic CEFR level estimation (A2 / B1 / B2 / C1) based on Spanish
   sentence length, lexical complexity (long words >= 9 chars), and technical
   economic/legal/diplomatic register — used as an objective baseline or
   fallback if an LLM-assigned level is absent.
3. Canonical display labels, badges, and reading descriptions for WhatsApp and
   the web reader.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

SPANISH_LEVELS = ("A2", "B1", "B2", "C1")

SPANISH_LEVEL_META: dict[str, dict[str, str]] = {
    "A2": {
        "emoji": "🟢",
        "short": "A2 入门",
        "badge": "🟢 `西语 A2`",
        "heading": "🟢 *A2 入门（基础新闻 · 句式简明）*",
        "desc": "高频日常词汇与短句为主，适合西语入门精读",
    },
    "B1": {
        "emoji": "🔵",
        "short": "B1 进阶",
        "badge": "🔵 `西语 B1`",
        "heading": "🔵 *B1 进阶（标准资讯 · 泛读积累）*",
        "desc": "常见时政与社会新闻表达，适合日常阅读积累",
    },
    "B2": {
        "emoji": "🟣",
        "short": "B2 中高级",
        "badge": "🟣 `西语 B2`",
        "heading": "🟣 *B2 中高级（主流政经 · 核心精读）*",
        "desc": "财经、外交与政策术语较多，对标《国家报》/彭博拉美",
    },
    "C1": {
        "emoji": "🟠",
        "short": "C1 高级",
        "badge": "🟠 `西语 C1`",
        "heading": "🟠 *C1 高级（司法/宏观 · 高阶挑战）*",
        "desc": "法律、央行货币与复杂政论长难句，适合深度研读",
    },
}

_SPANISH_SOURCE_HINTS = (
    "bbc mundo", "el país", "el pais", "bloomberg línea", "bloomberg linea",
    "diario financiero", "la tercera", "la nación", "la nacion", "el nacional",
    "el tiempo", "dialogue earth español", "france 24 español", "radio universidad de chile",
    "biobiochile", "el ciudadano", "ciper", "nodal", "infobae", "yahoo finanzas",
    "independent en español", "univision", "clarín", "clarin", "semana", "el comercio",
    "el universal", "xinhua español",
)

_SPANISH_HOST_HINTS = (
    "elpais.com", "bloomberglinea.com", "df.cl", "latercera.com", "lanacion.com.ar",
    "elnacional.com", "eltiempo.com", "radio.uchile.cl", "biobiochile.cl",
    "elciudadano.com", "ciperchile.cl", "nodal.am", "infobae.com",
)

_SPANISH_URL_PATH_HINTS = ("/mundo/", "/es/", "/espanol/", "/america-latina/", "/latinoamerica/")

_SPANISH_STOPWORDS = frozenset({
    "el", "la", "los", "las", "del", "de", "que", "en", "por", "para", "con",
    "una", "uno", "sobre", "tras", "según", "entre", "como", "más", "pero",
    "gobierno", "país", "presidente", "millones", "contra", "durante",
})

_ADVANCED_C1_TERMS = (
    "inmunidad", "jurisdicción", "jurisdiccion", "constitucional", "inconstitucional",
    "reestructuración", "reestructuracion", "acreedores", "soberana", "soberano",
    "fiduciario", "amortización", "amortizacion", "arbitraje", "expropiación",
    "expropiacion", "arancelario", "arancelaria", "geopolítico", "geopolitico",
    "macroeconómico", "macroeconomico", "estabilidad cambiaria", "tasa de interés",
    "política monetaria", "corte penal internacional", "orden de arresto",
    "déficit fiscal", "consolidación fiscal", "calificación crediticia",
    "bonos soberanos", "litigio", "subyacente", "recesión técnica", "recesion tecnica",
    "主权豁免", "债务重组", "国际刑事法院", "主权信用", "货币政策", "财政整固",
    "合宪性", "逮捕令", "投资级", "投机级", "货币互换", "基准利率",
)

_INTERMEDIATE_B2_TERMS = (
    "presupuesto", "congreso", "senado", "diputados", "inflación", "inflacion",
    "exportaciones", "aranceles", "sanciones", "reforma", "inversión", "inversion",
    "ministro", "ministerio", "elecciones", "primarias", "crecimiento", "economía",
    "economia", "banco central", "perspectiva", "deuda", "petróleo", "petroleo",
    "litio", "minería", "mineria", "tratado", "mercosur", "celac", "g20",
    "预算", "国会", "参议院", "众议院", "通胀", "关税", "制裁", "改革", "投资",
    "央行", "出口", "评级", "衰退", "选举",
)

_WORD_RE = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]+")
_SENTENCE_SPLIT_RE = re.compile(r"[.!?。！？]+")


def normalize_spanish_level(value: object) -> str | None:
    """Return canonical CEFR level ('A2'/'B1'/'B2'/'C1') or None."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip().upper()
    for level in SPANISH_LEVELS:
        if cleaned == level or level in cleaned:
            return level
    return None


_NON_SPANISH_HINTS = (
    "folha", "oglobo", ".com.br", ".gov.br", "brazilian report",
)


def is_spanish_source(
    source: str = "",
    url: str = "",
    title: str = "",
    description: str = "",
) -> bool:
    """Determine whether an evidence item originates from a Spanish-language source."""
    src_l = (source or "").lower()
    url_l = (url or "").lower()
    if any(hint in src_l or hint in url_l for hint in _NON_SPANISH_HINTS):
        return False
    if any(hint in src_l for hint in _SPANISH_SOURCE_HINTS):
        return True
    if url_l:
        host = (urlsplit(url_l).hostname or "").lower()
        if any(host == h or host.endswith(f".{h}") for h in _SPANISH_HOST_HINTS):
            return True
        if any(seg in url_l for seg in _SPANISH_URL_PATH_HINTS):
            return True
    sample = f"{title or ''} {description or ''}"
    if any(ch in sample for ch in ("¿", "¡", "ñ", "Ñ")):
        return True
    words = [w.lower() for w in _WORD_RE.findall(sample)[:40]]
    if len(words) >= 6:
        hits = sum(1 for w in words if w in _SPANISH_STOPWORDS)
        if hits >= 3 and (hits / len(words)) >= 0.18:
            return True
    return False


def estimate_spanish_cefr(
    text: str,
    *,
    topic: str = "",
    risk: str = "",
) -> str:
    """Estimate Spanish news reading CEFR level (A2 / B1 / B2 / C1) deterministically."""
    raw = (text or "").strip()
    lower = raw.lower()

    c1_hits = sum(1 for term in _ADVANCED_C1_TERMS if term in lower)
    b2_hits = sum(1 for term in _INTERMEDIATE_B2_TERMS if term in lower)

    words = _WORD_RE.findall(raw)
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(raw) if len(s.strip()) > 10]
    avg_words = (len(words) / max(1, len(sentences))) if words else 0.0
    long_word_ratio = (
        sum(1 for w in words if len(w) >= 9) / len(words) if len(words) >= 8 else 0.0
    )

    score = 0
    if c1_hits >= 3:
        score += 4
    elif c1_hits >= 1:
        score += 2
    if b2_hits >= 3:
        score += 2
    elif b2_hits >= 1:
        score += 1
    if avg_words >= 24:
        score += 2
    elif avg_words >= 17:
        score += 1
    if long_word_ratio >= 0.24:
        score += 2
    elif long_word_ratio >= 0.16:
        score += 1
    if topic in ("risk_warning", "organizations") and risk in ("HIGH", "CRITICAL"):
        score += 1

    if score >= 6:
        return "C1"
    if score >= 3:
        return "B2"
    if score >= 1:
        return "B1"
    return "A2"


def level_meta(level: str | None) -> dict[str, str]:
    key = normalize_spanish_level(level) or "B2"
    return SPANISH_LEVEL_META[key]
