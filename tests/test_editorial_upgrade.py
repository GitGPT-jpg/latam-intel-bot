"""Unit tests for WSJ/BBC editorial upgrade: enrichment, JSON self-repair, and WhatsApp formatter."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import article_enricher
import report_generator
import whatsapp_bot
from whatsapp_formatter import markdown_to_whatsapp, render_whatsapp_briefing_chunks


def test_noise_filter_drops_sports_and_rescues_hard_news():
    assert article_enricher.is_editorial_noise(
        "La Conmebol definió las fechas de los partidos entre Boca y Palmeiras por la Recopa Sudamericana",
        "El duelo deportivo será en marzo.",
        "https://lanacion.com.ar/deportes/futbol/recopa",
    )
    assert article_enricher.is_editorial_noise(
        "Horóscopo de hoy y estreno en Netflix",
        "Entretención diaria",
        "https://example.cl/espectaculos/nota",
    )
    # Hard-news rescue: mentions tariff / China / lithium even if sports word appears
    assert not article_enricher.is_editorial_noise(
        "China y Chile firman acuerdo de litio por US$ 1.200 millones",
        "El ministro de Minería destacó la inversión.",
        "https://df.cl/economia/litio-china",
    )


def test_prioritize_news_prefers_tier1_and_caps_single_source():
    items = [
        {
            "title": f"Local Chilean police report {i}",
            "description": "Short local item",
            "url": f"https://biobiochile.cl/news/{i}",
            "source": "BioBioChile",
            "topic": "political_parties",
        }
        for i in range(10)
    ] + [
        {
            "title": "La Conmebol definió Copa Libertadores",
            "description": "Fútbol sudamericano",
            "url": "https://lanacion.com.ar/deportes/1",
            "source": "La Nación Argentina",
            "topic": "latam_general",
        },
        {
            "title": "China BYD expands EV plant in Brazil with $1B investment",
            "description": "Detailed report on BYD Bahia factory capacity and local supply chain.",
            "url": "https://feeds.content.dowjones.io/wsj/byd",
            "source": "WSJ World",
            "topic": "chinese_enterprises",
        },
        {
            "title": "Chile central bank holds rates amid copper export surge",
            "description": "Financial Times analysis on Chilean peso and inflation.",
            "url": "https://www.ft.com/content/chile-rates",
            "source": "Financial Times LatAm",
            "topic": "political_parties",
        },
        {
            "title": "Mexico negotiates tariff exemption with Washington",
            "description": "BBC Latin America dispatches from Mexico City.",
            "url": "https://feeds.bbci.co.uk/news/mexico",
            "source": "BBC Latin America",
            "topic": "us_relations",
        },
    ]
    ranked = article_enricher.prioritize_news_for_briefing(
        items, max_per_source_per_topic=3, max_per_source_total=4
    )
    # Sports noise removed
    assert all("Conmebol" not in r["title"] for r in ranked)
    # Tier-1 WSJ, FT & BBC float to the top ahead of BioBioChile
    assert {r["source"] for r in ranked[:3]} == {"WSJ World", "Financial Times LatAm", "BBC Latin America"}
    # Primary slice respects per-source cap before overflow
    first_six_biobio = [r for r in ranked[:6] if r["source"] == "BioBioChile"]
    assert len(first_six_biobio) <= 3


def test_extract_article_lead_strips_boilerplate_and_uses_article_paragraphs():
    html = b"""
    <html><head>
      <meta name="description" content="Fallback meta description that is long enough to be retained.">
    </head><body>
      <nav><p>Menu item that should never be extracted even if long enough for the threshold.</p></nav>
      <article>
        <p>Suscribete ahora para leer noticias ilimitadas en nuestra plataforma digital.</p>
        <p>El Banco Central de Brasil mantuvo la tasa Selic en 13,25% tras una votacion unanime del comite monetario en Brasilia.</p>
        <p>Los analistas de Bloomberg senalaron que la inflacion subyacente se ubico en 4,8% interanual durante noviembre, presionando al real.</p>
      </article>
      <footer><p>All rights reserved 2026 Example Media Group.</p></footer>
    </body></html>
    """
    lead = article_enricher.extract_article_lead(html, max_chars=800)
    assert "Banco Central de Brasil" in lead
    assert "13,25%" in lead
    assert "Suscribete" not in lead
    assert "Menu item" not in lead
    assert "All rights reserved" not in lead


def test_normalize_model_json_recovers_13_stories_and_risk_mismatch():
    evidence = [
        {
            "source_id": f"S{i:03d}",
            "title": f"Story {i}",
            "description": "desc",
            "url": f"https://media{i}.example.com/p/{i}",
            "source": f"Media {i}",
            "published_at": "2026-12-18T00:00:00+00:00",
            "topic": "us_relations" if i <= 7 else "china_policy",
            "country": "智利",
        }
        for i in range(1, 15)
    ]
    raw_stories = [
        {
            "title": f"新闻 {i}",
            "topic": "us_relations",
            "country": "智利",
            "facts": [f"事实 {i}"],
            "analysis": f"分析 {i}",
            "why_it_matters": f"影响 {i}",
            "risk": "HIGH" if i == 1 else "MEDIUM",
            "confidence": "single_source",
            "source_ids": [f"S{i:03d}", f"S{i:03d}"],  # duplicate ID
            "url": "https://invented.invalid",  # forbidden extra key
        }
        for i in range(1, 14)  # 13 stories (exceeds MAX_STORIES=12!)
    ]
    raw = "```json\n" + json.dumps({
        "report_date": "2026-12-17",  # wrong date
        "executive_summary": "今日总编导读摘要。",
        "overall_risk": "LOW",  # understated vs HIGH story
        "stories": raw_stories,
        "extra_root": True,
    }, ensure_ascii=False) + "\n```"

    normalized = report_generator._normalize_model_json(raw, "2026-12-18", evidence)
    briefing = report_generator.validate_briefing(normalized, "2026-12-18", evidence)
    assert len(briefing.stories) == 12
    assert briefing.overall_risk == "HIGH"
    assert briefing.report_date.isoformat() == "2026-12-18"
    assert briefing.stories[0].source_ids == ["S001"]


@pytest.mark.asyncio
async def test_daily_report_one_shot_repair_recovers_from_invalid_first_pass(monkeypatch):
    monkeypatch.setattr(report_generator, "use_model", lambda: True)
    monkeypatch.setattr(
        report_generator,
        "enrich_evidence_articles",
        AsyncMock(side_effect=lambda ev: ev),
    )

    bad_first = MagicMock()
    bad_first.choices = [MagicMock(finish_reason="stop", message=MagicMock(content="{not valid json"))]
    bad_first.usage = MagicMock(prompt_tokens=10, completion_tokens=5, total_tokens=15)

    valid_second = MagicMock()
    valid_second.choices = [
        MagicMock(
            finish_reason="stop",
            message=MagicMock(
                content=json.dumps({
                    "report_date": "2026-12-18",
                    "executive_summary": "修复后的高质量导读。",
                    "overall_risk": "MEDIUM",
                    "stories": [{
                        "title": "巴西央行维持基准利率不变",
                        "topic": "latam_general",
                        "country": "巴西",
                        "facts": ["巴西央行宣布维持基准利率在 13.25%。"],
                        "analysis": "通胀黏性制约降息空间。",
                        "why_it_matters": "高利率推升中资当地融资成本。",
                        "risk": "MEDIUM",
                        "confidence": "single_source",
                        "source_ids": ["S001"],
                    }],
                }, ensure_ascii=False)
            ),
        )
    ]
    valid_second.usage = MagicMock(prompt_tokens=20, completion_tokens=40, total_tokens=60)

    create_mock = AsyncMock(side_effect=[bad_first, valid_second])
    client = MagicMock(chat=MagicMock(completions=MagicMock(create=create_mock)))
    monkeypatch.setattr(report_generator, "get_llm_client", lambda: client)

    saved = {}

    async def capture_bundle(report_date, content, summary, risk, dumped, ev, quality):
        saved["quality"] = quality
        saved["briefing"] = dumped

    monkeypatch.setattr(report_generator, "save_report_bundle", capture_bundle)
    evidence = [{
        "source_id": "S001",
        "title": "Brazil holds rates",
        "description": "Selic unchanged at 13.25%",
        "url": "https://example.com/brazil-rates",
        "source": "WSJ World",
        "published_at": "2026-12-18T00:00:00+00:00",
        "topic": "latam_general",
        "country": "BR",
    }]
    with patch.object(report_generator, "build_evidence", return_value=evidence):
        out = await report_generator.generate_daily_report("2026-12-18")

    assert create_mock.await_count == 2
    assert saved["quality"]["mode"] == "model"
    assert "巴西央行维持基准利率不变" in out


def test_whatsapp_briefing_renderer_produces_clean_wsj_cards():
    evidence = [
        {
            "source_id": "S001",
            "title": "BYD Brazil expansion",
            "description": "Details",
            "url": "https://feeds.content.dowjones.io/story/1",
            "source": "WSJ World",
            "published_at": "2026-12-18T01:00:00+00:00",
            "topic": "chinese_enterprises",
            "country": "BR",
        },
        {
            "source_id": "S002",
            "title": "BYD Bahia factory",
            "description": "Details 2",
            "url": "https://feeds.bbci.co.uk/story/2",
            "source": "BBC Latin America",
            "published_at": "2026-12-18T02:00:00+00:00",
            "topic": "chinese_enterprises",
            "country": "BR",
        },
    ]
    briefing = {
        "report_date": "2026-12-18",
        "executive_summary": "今日拉美主线聚焦中资新能源投资加速与南美央行利率走势。",
        "overall_risk": "MEDIUM",
        "stories": [{
            "title": "比亚迪扩大巴西巴伊亚州电动工厂产能，总投资增至 10 亿美元",
            "topic": "chinese_enterprises",
            "country": "巴西",
            "facts": [
                "华尔街日报与 BBC 均报道比亚迪将巴西工厂年产能上调至 30 万辆。",
                "首批本地组装车型预计 2027 年一季度交付。",
            ],
            "analysis": "巴西提高整车进口关税倒逼车企本地化，比亚迪借此巩固拉美第一大新能源市场份额。",
            "why_it_matters": "带动上游中资电池与零部件供应商加速赴巴设厂，需重点关注本地化率合规细则。",
            "risk": "MEDIUM",
            "confidence": "corroborated",
            "source_ids": ["S001", "S002"],
        }],
    }
    chunks = render_whatsapp_briefing_chunks(
        briefing,
        evidence,
        {"total_sources": 50, "independent_domains": 15, "mode": "model"},
    )
    full = "\n".join(chunks)
    assert "LATAM BRIEF" in full
    assert "🇧🇷" in full
    assert "中拉关系与中资动态" in full
    assert "华尔街日报 / BBC 拉美" in full
    assert "✓ 多源印证" in full
    assert "https://feeds.content.dowjones.io/story/1" in full
    # Strictly zero raw Markdown escape noise or broken links
    for forbidden in (r"\:", r"\_", r"\.", "**", "###", "[S001](<"):
        assert forbidden not in full
    assert all(len(c) <= 3600 for c in chunks)


def test_markdown_to_whatsapp_strips_escapes_and_converts_headings():
    raw_md = (
        "# 拉美情报日报 | 2026-12-18\n\n"
        "**整体风险：HIGH（高）**\n\n"
        "### 1. Cuba en la mira\\: riesgo\\_alto\\.\n"
        "- 事实一\n"
        "引用：[S001](<https://example.com/news>)\n"
    )
    chunks = markdown_to_whatsapp(raw_md, brief_type="日报", brief_date="2026-12-18")
    joined = "\n".join(chunks)
    assert r"\:" not in joined
    assert r"\_" not in joined
    assert r"\." not in joined
    assert "**" not in joined
    assert "###" not in joined
    assert "[S001](<" not in joined
    assert "https://example.com/news" in joined
    assert "▸ 事实一" in joined


@pytest.mark.asyncio
async def test_send_waha_report_uses_structured_bundle_when_content_matches(monkeypatch):
    bundle = {
        "content": "EXACT_STORED_MD",
        "briefing": {
            "report_date": "2026-12-18",
            "executive_summary": "结构化导读",
            "overall_risk": "LOW",
            "stories": [{
                "title": "智利铜出口创阶段新高",
                "topic": "latam_general",
                "country": "智利",
                "facts": ["智利 11 月铜出口同比增长 8.4%。"],
                "analysis": "亚洲需求稳健支撑价格。",
                "why_it_matters": "利好中资矿企盈利预期。",
                "risk": "LOW",
                "confidence": "single_source",
                "source_ids": ["S001"],
            }],
        },
        "evidence": [{
            "source_id": "S001",
            "source": "Diario Financiero Chile",
            "url": "https://www.df.cl/copper",
        }],
        "quality": {"total_sources": 40, "independent_domains": 10, "mode": "model"},
    }
    monkeypatch.setattr(whatsapp_bot, "get_report_bundle", AsyncMock(return_value=bundle))
    sent_texts = []

    async def fake_send(phone, text):
        sent_texts.append((phone, text))
        return True, f"id-{len(sent_texts)}"

    monkeypatch.setattr(whatsapp_bot, "send_text_message", fake_send)

    ok, msg_id = await whatsapp_bot.send_waha_report(
        "56988828232", "EXACT_STORED_MD", brief_type="日报", brief_date="2026-12-18"
    )
    assert ok is True
    assert msg_id == "id-1"
    assert len(sent_texts) == 1
    assert "🇨🇱" in sent_texts[0][1]
    assert "智利财经日报" in sent_texts[0][1]
    assert "EXACT_STORED_MD" not in sent_texts[0][1]


def test_sheinbaum_not_routed_to_china_desk_and_lead_bullets_formatted():
    briefing = {
        "report_date": "2026-12-18",
        "executive_summary": "今日主线有二：其一，墨西哥削减Pemex预算；其二，中国驻智利使馆发声。",
        "overall_risk": "MEDIUM",
        "stories": [
            {
                "title": "墨西哥总统Sheinbaum否认Pemex将获支持至2029年",
                "topic": "chinese_enterprises",  # mis-tagged upstream
                "country": "墨西哥",
                "facts": ["Sheinbaum称2027年Pemex支持降至800亿比索。"],
                "analysis": "财政纪律考量。",
                "why_it_matters": "影响主权信用。",
                "risk": "MEDIUM",
                "confidence": "single_source",
                "source_ids": ["S001"],
            }
        ],
    }
    evidence = [{"source_id": "S001", "source": "Bloomberg Línea", "url": "https://www.bloomberglinea.com/mx"}]
    chunks = render_whatsapp_briefing_chunks(briefing, evidence)
    full = "\n".join(chunks)
    assert "中拉关系与中资动态" not in full
    assert "拉美政局与宏观经济" in full
    assert "> • *其一*，" in full
    assert "> • *其二*，" in full


def test_spanish_source_detection_and_cefr_estimation():
    import spanish_learning as sl

    assert sl.is_spanish_source("Bloomberg Línea", "https://www.bloomberglinea.com/latinoamerica/mx/a")
    assert sl.is_spanish_source("El País América", "https://elpais.com/america/1")
    assert sl.is_spanish_source("BBC Mundo", "https://www.bbc.com/mundo/articles/c1")
    assert not sl.is_spanish_source("WSJ World", "https://www.wsj.com/world/story", "US tariff talks", "Washington met Mexico.")

    simple_level = sl.estimate_spanish_cefr("El clima mejora hoy en Lima y abre un nuevo parque.")
    assert simple_level in ("A2", "B1")

    advanced_level = sl.estimate_spanish_cefr(
        "La Corte Penal Internacional emitió órdenes de arresto mientras el comité de acreedores "
        "exige una reestructuración de deuda soberana con calificación crediticia y consolidación fiscal "
        "tras debatir la inmunidad soberana y la constitucionalidad en jurisdicción federal.",
        topic="risk_warning",
        risk="HIGH",
    )
    assert advanced_level == "C1"


def test_briefing_accepts_optional_spanish_study_fields_and_rejects_bad_level():
    from pydantic import ValidationError
    from briefing import build_evidence, render_markdown, validate_briefing

    ev = build_evidence([{
        "title": "Moody's rebaja perspectiva de Colombia",
        "description": "Ajuste fiscal insuficiente.",
        "url": "https://www.bloomberglinea.com/colombia/moodys",
        "source": "Bloomberg Línea",
        "published_at": "2026-12-18T00:00:00Z",
        "topic": "risk_warning",
        "country": "CO",
    }])
    payload = {
        "report_date": "2026-12-18",
        "executive_summary": "今日主线摘要。",
        "overall_risk": "HIGH",
        "stories": [{
            "title": "穆迪下调哥伦比亚评级展望至负面",
            "topic": "risk_warning",
            "country": "哥伦比亚",
            "facts": ["穆迪维持哥伦比亚 Baa3 评级，展望调整为负面。"],
            "analysis": "财政赤字压力上升。",
            "why_it_matters": "推高中资融资成本。",
            "risk": "HIGH",
            "confidence": "single_source",
            "source_ids": ["S001"],
            "spanish_level": "B2",
            "spanish_headline": "Moody's rebaja la perspectiva de Colombia a negativa",
            "spanish_vocab": ["perspectiva negativa（负面展望）", "ajuste fiscal（财政整固）"],
            "spanish_sentence": "Moody's advirtió que el ajuste fiscal sería insuficiente.（穆迪警告财政整固可能不足。）",
        }],
    }
    briefing = validate_briefing(json.dumps(payload, ensure_ascii=False), "2026-12-18", ev)
    assert briefing.stories[0].spanish_level == "B2"
    assert len(briefing.stories[0].spanish_vocab) == 2
    md = render_markdown(briefing, ev)
    assert "西语等级：B2" in md
    assert "【西语精读】" in md

    payload["stories"][0]["spanish_level"] = "Z9"
    with pytest.raises(ValidationError):
        validate_briefing(json.dumps(payload, ensure_ascii=False), "2026-12-18", ev)


def test_whatsapp_renderer_includes_spanish_study_corner_and_graded_index():
    evidence = [
        {
            "source_id": "S001",
            "title": "Embajada de China exige seguridad",
            "description": "Caso en Cerrillos",
            "url": "https://www.latercera.com/nacional/china-seguridad",
            "source": "La Tercera Chile",
            "topic": "china_policy",
            "country": "CL",
        },
        {
            "source_id": "S002",
            "title": "ICC arrest warrants in Venezuela",
            "description": "Legal proceedings",
            "url": "https://www.wsj.com/world/venezuela-icc",
            "source": "WSJ World",
            "topic": "us_relations",
            "country": "VE",
        },
    ]
    briefing = {
        "report_date": "2026-12-18",
        "executive_summary": "今日聚焦中智治安交涉与委内瑞拉国际司法追责。",
        "overall_risk": "HIGH",
        "stories": [
            {
                "title": "中国驻智利使馆就华商遇害提出正式交涉",
                "topic": "china_policy",
                "country": "智利",
                "facts": ["中国驻智利使馆要求保障中国公民安全。"],
                "analysis": "治安议题升温。",
                "why_it_matters": "提示驻智中企加强安保。",
                "risk": "MEDIUM",
                "confidence": "single_source",
                "source_ids": ["S001"],
                "spanish_level": "B1",
                "spanish_headline": "Embajada de China exige garantizar seguridad de sus ciudadanos en Chile",
                "spanish_vocab": ["gestión formal（正式交涉）", "seguridad ciudadana（公共安全）"],
                "spanish_sentence": "La embajada pidió garantizar la seguridad de los ciudadanos chinos.（使馆要求保障中国公民安全。）",
            },
            {
                "title": "国际刑事法院公开委内瑞拉高官逮捕令",
                "topic": "us_relations",
                "country": "委内瑞拉",
                "facts": ["国际刑事法院公开对两名安全高官逮捕令。"],
                "analysis": "过渡政府承压。",
                "why_it_matters": "影响委内瑞拉合规与石油复产。",
                "risk": "HIGH",
                "confidence": "single_source",
                "source_ids": ["S002"],
                "spanish_level": "C1",
                "spanish_headline": "La Corte Penal Internacional desclasifica órdenes de arresto en Venezuela",
                "spanish_vocab": ["orden de arresto（逮捕令）", "inmunidad soberana（主权豁免）"],
                "spanish_sentence": "El tribunal internacional hizo públicas las órdenes de arresto.（国际法庭公开了逮捕令。）",
            },
        ],
    }
    chunks = render_whatsapp_briefing_chunks(briefing, evidence, {"total_sources": 40, "independent_domains": 12, "mode": "model"})
    full = "\n".join(chunks)
    assert "🔵 `西语 B1`" in full
    assert "🟠 `西语 C1`" in full
    assert "📖 *西语精读* `B1 进阶`" in full
    assert "gestión formal（正式交涉）" in full
    assert "智利第三版报 · 西语原文" in full
    assert "🇪🇸 *【今日西语分级阅读指南 · DELE/CEFR】*" in full
    # B1 section appears before C1 section in the graded index
    idx_section = full.split("今日西语分级阅读指南")[1]
    assert idx_section.index("B1 进阶") < idx_section.index("C1 高级")
    assert "西语原文·智利第三版报" in idx_section
    assert "双语精编" in idx_section


