"""
配置模块 - 统一管理所有环境变量和系统配置
"""

import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    # --- LLM ---
    DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")
    DEEPSEEK_BASE_URL: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
    LLM_MODEL: str = os.getenv("LLM_MODEL", "deepseek-chat")
    LLM_TIMEOUT_SECONDS: float = float(os.getenv("LLM_TIMEOUT_SECONDS", "60"))

    # External side effects are opt-in. The API can be inspected without secrets.
    SCHEDULER_ENABLED: bool = os.getenv("SCHEDULER_ENABLED", "false").lower() == "true"
    DRY_RUN: bool = os.getenv("DRY_RUN", "true").lower() == "true"
    ADMIN_API_TOKEN: str = os.getenv("ADMIN_API_TOKEN", "")
    WEBHOOK_MAX_BYTES: int = 262_144
    WEBHOOK_MAX_TASKS: int = 32

    # --- WhatsApp ---
    # Provider: "meta" (official Cloud API) or "waha" (self-hosted QR-code WhatsApp HTTP API)
    WHATSAPP_PROVIDER: str = os.getenv("WHATSAPP_PROVIDER", "meta").strip().lower()
    WAHA_HOST: str = os.getenv("WAHA_HOST", "127.0.0.1")
    WAHA_PORT: str = os.getenv("WAHA_PORT", "3000")
    WAHA_API_URL: str = (
        os.getenv("WAHA_API_URL") or f"http://{WAHA_HOST}:{WAHA_PORT}"
    ).rstrip("/")
    WAHA_API_KEY: str = os.getenv("WAHA_API_KEY", "")
    WAHA_SESSION: str = os.getenv("WAHA_SESSION", "default")
    WAHA_WEBHOOK_SECRET: str = os.getenv("WAHA_WEBHOOK_SECRET", "")

    WHATSAPP_ACCESS_TOKEN: str = os.getenv("WHATSAPP_ACCESS_TOKEN", "")
    WHATSAPP_PHONE_NUMBER_ID: str = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
    WHATSAPP_VERIFY_TOKEN: str = os.getenv("WHATSAPP_VERIFY_TOKEN", "")
    WHATSAPP_APP_SECRET: str = os.getenv("WHATSAPP_APP_SECRET", "")
    WHATSAPP_API_URL: str = (
        f"https://graph.facebook.com/v25.0/{os.getenv('WHATSAPP_PHONE_NUMBER_ID', '')}/messages"
    )

    # --- NewsAPI ---
    NEWS_API_KEY: str = os.getenv("NEWS_API_KEY", "")

    # --- TheNewsAPI（付费优质源，https://www.thenewsapi.com）---
    THE_NEWS_API_KEY: str = os.getenv("THE_NEWS_API_KEY", "")

    # --- Mediastack（付费优质源，https://mediastack.com）---
    MEDIASTACK_API_KEY: str = os.getenv("MEDIASTACK_API_KEY", "")

    # --- 推送目标 ---
    TARGET_PHONE_NUMBERS: list[str] = [
        p.strip() for p in os.getenv("TARGET_PHONE_NUMBERS", "").split(",") if p.strip()
    ]

    # --- 时区 & 调度 ---
    TIMEZONE: str = os.getenv("TIMEZONE", "Asia/Shanghai")
    DAILY_REPORT_HOUR: int = int(os.getenv("DAILY_REPORT_HOUR", "8"))
    DAILY_REPORT_MINUTE: int = int(os.getenv("DAILY_REPORT_MINUTE", "0"))

    # --- 数据库 ---
    DATABASE_PATH: str = os.getenv("DATABASE_PATH", "./data/latam_intel.db")

    # --- 日志 ---
    LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")

    # --- 拉美国家列表（用于搜索过滤）---
    LATAM_COUNTRIES: list[str] = [
        "Mexico",
        "Brazil",
        "Argentina",
        "Colombia",
        "Chile",
        "Peru",
        "Venezuela",
        "Ecuador",
        "Bolivia",
        "Paraguay",
        "Uruguay",
        "Cuba",
        "Panama",
        "Costa Rica",
        "Guatemala",
        "Honduras",
        "El Salvador",
        "Nicaragua",
        "Dominican Republic",
        "Haiti",
        "Jamaica",
        "Trinidad",
        "Guyana",
        "Suriname",
        "Belize",
        "Barbados",
        "Bahamas",
    ]

    # --- 搜索关键词配置 ---
    SEARCH_TOPICS: dict = {
        "china_policy": {
            "name": "拉美对华政策",
            "keywords": [
                "Latin America China policy",
                "Latinoamerica China politica",
                "América Latina China relaciones",
                "CELAC China",
                "Latin America Belt Road Initiative",
                "拉美 中国 政策",
            ],
        },
        "us_relations": {
            "name": "拉美-美国关系",
            "keywords": [
                "Latin America United States military cooperation",
                "Latinoamerica Estados Unidos acuerdo economico",
                "Latin America US trade sanctions",
                "America Latina Washington relaciones",
            ],
        },
        "chinese_enterprises": {
            "name": "中国企业在拉美",
            "keywords": [
                "Chinese companies Latin America investment",
                "empresas chinas América Latina inversión",
                "China investment infrastructure Latin America",
                "华为 拉美",
                "比亚迪 拉美",
                "中国企业 拉丁美洲",
            ],
        },
        "organizations": {
            "name": "拉美组织涉华言论",
            "keywords": [
                "CELAC China statement",
                "ALBA China",
                "Mercosur China trade",
                "OAS China",
                "Latin America organization China position",
                "拉美组织 中国 声明",
            ],
        },
        "political_parties": {
            "name": "拉美党派动态",
            "keywords": [
                "Latin America political party China",
                "partido politico America Latina China relaciones",
                "left wing party Latin America China",
                "right wing party Latin America China policy",
                "Gabriel Boric",
                "Boric Chile",
                "Chile presidente",
                "gobierno de Chile",
                "Chile politica",
                "Chile government",
                "Boric gobierno",
                "Chilean president",
            ],
        },
        "risk_warning": {
            "name": "中资企业风险预警",
            "keywords": [
                "Latin America China business risk",
                "riesgo empresas chinas America Latina",
                "Chinese investment risk Latin America regulation",
                "Latin America nationalization foreign investment",
                "拉美 中资企业 风险 政策",
            ],
        },
        "latam_general": {
            "name": "拉美综合动态",
            "keywords": [
                "Latin America politics economy",
                "America Latina economia politica",
                "South America news today",
                "Mexico Brazil Argentina news",
                "拉美 经济 政治 动态",
            ],
        },
    }


config = Config()
