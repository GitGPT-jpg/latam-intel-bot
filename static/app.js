"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const ui = Object.fromEntries([
    "main-content", "history-list", "history-count", "history-status", "mode-label",
    "latest-button", "refresh-button", "demo-button", "exit-demo-button", "demo-banner",
    "print-button", "download-button", "live-status", "error-state", "error-title",
    "error-message", "retry-button", "empty-state", "empty-title", "empty-message",
    "report-shell", "report-date", "report-created", "report-kind", "executive-summary",
    "story-count", "source-count", "risk-value", "topic-filter", "country-filter",
    "risk-filter", "spanish-filter", "clear-filters-button", "filter-count", "story-list", "filtered-empty",
    "filtered-empty-title", "filtered-empty-message", "empty-clear-button",
    "legacy-report", "legacy-content", "quality-metrics", "quality-notes",
    "evidence-count", "evidence-list"
  ].map((id) => [id, $(id)]));
  const state = {
    mode: "live", reports: [], report: null, selectedDate: "", requestedDate: "latest",
    historyWarning: "", busy: false, generation: 0, controller: null, demos: [],
    filters: { topic: "", country: "", risk: "", spanish: "" }
  };
  const RISK = { CRITICAL: "极高风险", HIGH: "高风险", MEDIUM: "中等风险", LOW: "低风险", UNKNOWN: "未评定" };
  const SPANISH_LEVELS = { A2: "西语 A2 入门", B1: "西语 B1 进阶", B2: "西语 B2 中高级", C1: "西语 C1 高级" };
  const TOPICS = {
    china_policy: "中拉对华政策", chinese_enterprises: "中资企业动态", us_relations: "美拉关系与博弈",
    risk_warning: "风险预警雷达", political_parties: "拉美政局党派", organizations: "区域组织外交",
    latam_general: "拉美宏观综合",
    economy: "经济", economics: "经济", politics: "政治", policy: "政策",
    security: "安全", trade: "贸易", energy: "能源", infrastructure: "基础设施",
    technology: "科技", mining: "矿业", logistics: "物流", finance: "金融",
    other: "其他", ecommerce: "电子商务", cross_border_payment: "跨境支付"
  };
  const COUNTRIES = {
    BR: "巴西", BRAZIL: "巴西", MX: "墨西哥", MEXICO: "墨西哥", AR: "阿根廷",
    ARGENTINA: "阿根廷", CL: "智利", CHILE: "智利", CO: "哥伦比亚",
    COLOMBIA: "哥伦比亚", PE: "秘鲁", PERU: "秘鲁", VE: "委内瑞拉",
    CU: "古巴", PA: "巴拿马", EC: "厄瓜多尔", BO: "玻利维亚", UY: "乌拉圭", LATAM: "拉美区域"
  };
  const secretKeys = /(?:token|secret|password|passwd|api[-_]?key|credential|authorization|signature|session|密钥|密码)/i;
  const internalHost = /(?:^localhost$|(?:^|\.)[^.]*-int\.|(?:^|\.)(?:internal|intranet|corp|local|lan)(?:\.|$))/i;

  function text(value, fallback = "") {
    if (typeof value !== "string" && typeof value !== "number") return fallback;
    // Apply the same conservative redaction to screen, print and Markdown.
    return String(value)
      .replace(/\b(?:https?:\/\/)?[\w.-]+(?:-int\.[\w.-]+|\.(?:internal|intranet|corp|local|lan))(?::\d+)?(?:\/[^\s<>"'，。]*)?/gi, "[非公开地址已隐藏]")
      .replace(/\b(?:https?:\/\/)?(?:localhost|127\.0\.0\.1|10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?::\d+)?(?:\/[^\s<>"'，。]*)?/gi, "[非公开地址已隐藏]")
      .replace(/\/(?:Users|home)\/[^\s<>"'，。]+/g, "[本机路径已隐藏]")
      .replace(/\b[A-Z]:\\Users\\[^\s<>"'，。]+/gi, "[本机路径已隐藏]")
      .replace(/[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}/g, "[邮箱已隐藏]")
      .replace(/\bBearer\s+[A-Za-z0-9._~+/-]+=*/gi, "[凭据已隐藏]")
      .replace(/\bsk-[A-Za-z0-9_-]{12,}/g, "[密钥已隐藏]")
      .replace(/((?:api[-_ ]?key|access[-_ ]?token|token|secret|password|authorization|密钥|密码)\s*["']?\s*[:=]\s*)["']?[^\s"'&,;，。]+["']?/gi, "$1[已隐藏]");
  }
  function node(tag, className, value) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (value !== undefined) element.textContent = text(value);
    return element;
  }
  function show(id, visible) { ui[id].hidden = !visible; }
  function announce(message, error = false) {
    ui["live-status"].textContent = message;
    ui["live-status"].classList.toggle("is-error", error);
  }
  function risk(value) {
    const key = text(value).trim().toUpperCase();
    if (["HIGH", "高", "高风险"].includes(key)) return "HIGH";
    if (["MEDIUM", "MODERATE", "中", "中风险", "中等风险"].includes(key)) return "MEDIUM";
    if (["LOW", "低", "低风险"].includes(key)) return "LOW";
    return "UNKNOWN";
  }
  function confidence(value) {
    if (value !== "" && value !== null && value !== undefined && Number.isFinite(Number(value))) {
      const number = Number(value);
      const percent = number <= 1 ? number * 100 : number;
      if (percent >= 0 && percent <= 100) {
        return { label: `${Math.round(percent)}%`, low: percent < 60 };
      }
    }
    const key = text(value).trim().toUpperCase();
    const labels = { HIGH: "高", MEDIUM: "中等", LOW: "低", 高: "高", 中: "中等", 中等: "中等", 低: "低" };
    return { label: labels[key] || "未提供", low: key === "LOW" || key === "低" };
  }
  function dateValid(value) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
    const parsed = new Date(`${value}T12:00:00Z`);
    return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
  }
  function dateLabel(value) {
    if (!dateValid(value)) return "日期未提供";
    return new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "long", day: "numeric", timeZone: "UTC" })
      .format(new Date(`${value}T12:00:00Z`));
  }
  function createdLabel(value) {
    const raw = text(value);
    // Do not guess a timezone for a naive database timestamp.
    if (!raw || !/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(raw)) return "";
    if (!/(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw)) return `保存于 ${raw.slice(0, 16).replace("T", " ")}（时区未提供）`;
    const parsed = new Date(raw);
    if (!Number.isFinite(parsed.getTime())) return "";
    return `保存于 ${new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }).format(parsed)}（本地时间）`;
  }
  function publicUrl(value) {
    if (typeof value !== "string" || !/^https?:\/\//i.test(value.trim())) return "";
    try {
      const url = new URL(value.trim());
      if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return "";
      const host = url.hostname.toLowerCase().replace(/\.$/, "");
      // News sources should be public domains, never local, private or numeric hosts.
      if (!host.includes(".") || internalHost.test(host) || /^[\d.]+$/.test(host) || host.includes(":")) return "";
      if (url.port && !["80", "443"].includes(url.port)) return "";
      const decodedPath = decodeURIComponent(url.pathname);
      if (/\/(?:Users|home)\//i.test(decodedPath) || /(?:sk-[\w-]{12,}|Bearer\s)/i.test(decodedPath)) return "";
      for (const [key, valuePart] of url.searchParams) {
        if (secretKeys.test(key) || text(valuePart) !== valuePart) return "";
      }
      if (text(decodedPath) !== decodedPath) return "";
      url.hash = "";
      return url.href;
    } catch (_) { return ""; }
  }
  function normalizeReport(raw) {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw new Error("invalid");
    const briefing = raw.briefing && typeof raw.briefing === "object" && !Array.isArray(raw.briefing) ? raw.briefing : null;
    const reportDate = text(raw.report_date || (briefing && briefing.report_date));
    if (!dateValid(reportDate)) throw new Error("invalid");
    const structured = Boolean(briefing && Array.isArray(briefing.stories));
    const summaryValue = briefing && briefing.executive_summary;
    const summary = (Array.isArray(summaryValue) ? summaryValue.map((item) => text(item)).filter(Boolean).join("\n") : text(summaryValue)) || text(raw.summary);
    const stories = structured ? briefing.stories.filter((item) => item && typeof item === "object" && !Array.isArray(item)).map((item) => ({
      title: text(item.title, "未命名要点") || "未命名要点",
      topic: text(item.topic, "other").trim() || "other",
      country: text(item.country, "未标注").trim() || "未标注",
      facts: Array.isArray(item.facts) ? item.facts.map((fact) => text(fact)).filter(Boolean) : [],
      analysis: text(item.analysis), why: text(item.why_it_matters), risk: risk(item.risk),
      confidence: confidence(item.confidence),
      spanish: ["A2", "B1", "B2", "C1"].includes(text(item.spanish_level).trim().toUpperCase()) ? text(item.spanish_level).trim().toUpperCase() : "",
      spanishHeadline: text(item.spanish_headline),
      spanishVocab: Array.isArray(item.spanish_vocab) ? item.spanish_vocab.map((v) => text(v)).filter(Boolean) : [],
      spanishSentence: text(item.spanish_sentence),
      sourceIds: Array.isArray(item.source_ids) ? [...new Set(item.source_ids.map((id) => text(id)).filter(Boolean))] : []
    })) : [];
    const evidence = Array.isArray(raw.evidence) ? raw.evidence.filter((item) => item && typeof item === "object" && !Array.isArray(item)).map((item) => ({
      id: text(item.source_id), title: text(item.title, "未命名来源") || "未命名来源",
      description: text(item.description), url: publicUrl(item.url),
      source: text(item.source, "来源未标注") || "来源未标注", published: text(item.published_at),
      topic: text(item.topic), country: text(item.country)
    })).filter((item) => item.id) : [];
    const uniqueEvidence = [...new Map(evidence.map((item) => [item.id, item])).values()];
    const quality = raw.quality && typeof raw.quality === "object" ? raw.quality : {};
    const warnings = Array.isArray(quality.warnings) ? quality.warnings.map((item) => text(item)).filter(Boolean).slice(0, 8) : [];
    return {
      date: reportDate, summary, risk: risk((briefing && briefing.overall_risk) || raw.risk_level),
      created: createdLabel(raw.created_at), structured, stories, evidence: uniqueEvidence,
      content: text(raw.content), warnings
    };
  }
  function normalizeHistory(raw) {
    if (!raw || !Array.isArray(raw.reports)) throw new Error("invalid");
    const reports = raw.reports.filter((item) => item && dateValid(text(item.report_date))).map((item) => ({
      date: text(item.report_date), risk: risk(item.risk_level)
    }));
    return [...new Map(reports.map((item) => [item.date, item])).values()].sort((a, b) => b.date.localeCompare(a.date));
  }
  function setBusy(busy) {
    state.busy = busy;
    ui["main-content"].setAttribute("aria-busy", String(busy));
    ui["refresh-button"].disabled = busy || state.mode === "demo";
    ui["retry-button"].disabled = busy;
    ui["print-button"].disabled = busy || !state.report;
    ui["download-button"].disabled = busy || !state.report;
  }
  function updateMode() {
    const demo = state.mode === "demo";
    show("demo-banner", demo);
    ui["mode-label"].textContent = demo ? "演示数据 · 非真实新闻" : "真实数据 · 只读";
    ui["mode-label"].classList.toggle("is-demo", demo);
    ui["demo-button"].disabled = demo;
    ui["latest-button"].lastElementChild.textContent = demo ? "演示最新一期" : "最新一期";
  }
  function renderHistory() {
    const focusedDate = ui["history-list"].contains(document.activeElement) ? document.activeElement.dataset.date : "";
    ui["history-list"].replaceChildren();
    ui["history-count"].textContent = `${state.reports.length} 期`;
    ui["history-status"].textContent = state.historyWarning || (state.reports.length ? (state.mode === "demo" ? "以下日期均为虚构演示。" : "仅列出服务已保存的日报。") : "暂无已保存的日期。");
    for (const item of state.reports) {
      const button = node("button", "history-item");
      button.type = "button";
      button.dataset.date = item.date;
      button.setAttribute("aria-label", `${dateLabel(item.date)}，${RISK[item.risk]}${state.mode === "demo" ? "，虚构演示" : ""}`);
      if (item.date === state.selectedDate) button.setAttribute("aria-current", "date");
      button.append(node("span", "history-date", dateLabel(item.date)),
        node("span", "history-subtitle", `${RISK[item.risk]}${state.mode === "demo" ? " · 虚构示例" : " · 已保存"}`));
      button.addEventListener("click", () => selectDate(item.date));
      ui["history-list"].append(button);
      if (item.date === focusedDate) button.focus({ preventScroll: true });
    }
  }
  function clearFilters(render = true) {
    const wasEmptyButton = document.activeElement === ui["empty-clear-button"];
    state.filters = { topic: "", country: "", risk: "", spanish: "" };
    for (const key of ["topic", "country", "risk", "spanish"]) ui[`${key}-filter`].value = "";
    if (render && state.report) renderView(true);
    if (render && wasEmptyButton) ui["topic-filter"].focus({ preventScroll: true });
  }
  function optionLabel(key, value) {
    if (key === "risk") return RISK[value] || RISK.UNKNOWN;
    if (key === "spanish") return SPANISH_LEVELS[value] || value;
    if (key === "topic") return TOPICS[value.toLowerCase()] || value;
    return COUNTRIES[value.toUpperCase()] || value;
  }
  function buildFilters() {
    for (const [key, label] of [["topic", "全部主题"], ["country", "全部国家"], ["risk", "全部风险"], ["spanish", "全部等级"]]) {
      const select = ui[`${key}-filter`];
      const option = node("option", "", label);
      option.value = "";
      select.replaceChildren(option);
      const values = [...new Set(state.report.stories.map((item) => item[key]).filter(Boolean))];
      values.sort((a, b) => {
        if (key === "risk") return ["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"].indexOf(a) - ["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"].indexOf(b);
        if (key === "spanish") return ["A2", "B1", "B2", "C1"].indexOf(a) - ["A2", "B1", "B2", "C1"].indexOf(b);
        return optionLabel(key, a).localeCompare(optionLabel(key, b), "zh-CN");
      });
      for (const value of values) {
        const entry = node("option", "", optionLabel(key, value));
        entry.value = value;
        select.append(entry);
      }
      select.disabled = !state.report.structured || !values.length;
    }
  }
  function visibleStories() {
    return state.report ? state.report.stories.filter((item) => Object.entries(state.filters).every(([key, value]) => !value || item[key] === value)) : [];
  }
  function viewEvidence(stories) {
    const ids = new Set(stories.flatMap((story) => story.sourceIds));
    return state.report.evidence.filter((item) => !state.report.structured || ids.has(item.id));
  }
  function evidenceElement(item) {
    const wrapper = node("article", "evidence-item");
    const meta = node("div", "source-meta");
    meta.append(node("strong", "", item.id), node("span", "", item.source));
    const publishedDate = item.published.slice(0, 10);
    if (dateValid(publishedDate)) meta.append(node("span", "", publishedDate));
    wrapper.append(meta, node("h4", "", item.title));
    if (item.description) wrapper.append(node("p", "", item.description));
    if (item.url) {
      const link = node("a", "", "阅读来源");
      link.href = item.url;
      link.target = "_blank";
      link.rel = "noreferrer noopener";
      link.referrerPolicy = "no-referrer";
      link.setAttribute("aria-label", `阅读来源：${item.title}（新窗口）`);
      wrapper.append(link);
    } else {
      wrapper.append(node("div", "source-unavailable", "未提供可安全访问的公开链接"));
    }
    return wrapper;
  }
  function storyElement(story, index) {
    const article = node("article", "story-card");
    const headingId = `story-heading-${index}`;
    article.setAttribute("aria-labelledby", headingId);
    const tags = node("div", "story-tags");
    tags.append(node("span", "story-number", String(index + 1).padStart(2, "0")),
      node("span", "tag", optionLabel("topic", story.topic)), node("span", "tag", optionLabel("country", story.country)),
      node("span", `tag risk-${story.risk.toLowerCase()}`, RISK[story.risk]));
    if (story.spanish) {
      tags.append(node("span", `tag spanish-level-${story.spanish.toLowerCase()}`, SPANISH_LEVELS[story.spanish]));
    }
    const heading = node("h3", "", story.title);
    heading.id = headingId;
    article.append(tags, heading);
    if (story.spanishHeadline) {
      article.append(node("p", "spanish-headline", `🇪🇸 ${story.spanishHeadline}`));
    }
    const facts = node("section", "story-section");
    facts.append(node("h4", "", "事实 / 已报道信息"));
    if (story.facts.length) {
      const list = node("ul", "facts-list");
      for (const fact of story.facts) list.append(node("li", "", fact));
      facts.append(list);
    } else facts.append(node("p", "muted", "本条未提供结构化事实，请核对原始来源。"));
    article.append(facts);
    const analysis = node("section", "story-section analysis-section");
    analysis.append(node("h4", "", "分析 / 判断与推断"), node("p", "", story.analysis || "未提供分析，不补充推断。"));
    const why = node("section", "story-section why-section");
    why.append(node("h4", "", "为什么值得关注"), node("p", "", story.why || "未提供影响说明。"));
    article.append(analysis, why);
    if (story.spanishVocab.length || story.spanishSentence) {
      const study = node("section", "story-section spanish-study");
      study.append(node("h4", "", `📖 西语精读 · ${SPANISH_LEVELS[story.spanish] || "分级学习"}`));
      if (story.spanishVocab.length) {
        study.append(node("p", "spanish-vocab", `高频词组：${story.spanishVocab.join(" ｜ ")}`));
      }
      if (story.spanishSentence) {
        study.append(node("p", "spanish-sentence", `双语例句：${story.spanishSentence}`));
      }
      article.append(study);
    }
    article.append(node("p", "story-footnote", `简报标注置信度：${story.confidence.label} · 非独立核验结果`));
    const details = node("details", "evidence-details");
    details.append(node("summary", "", `查看证据 · ${story.sourceIds.length} 条引用`));
    const sources = node("div", "evidence-inline");
    if (!story.sourceIds.length) sources.append(node("p", "source-unavailable", "本条没有提供来源引用，事实尚无法追溯。"));
    for (const id of story.sourceIds) {
      const item = state.report.evidence.find((entry) => entry.id === id);
      sources.append(item ? evidenceElement(item) : node("p", "source-unavailable", `${id}：来源记录缺失，无法核对。`));
    }
    details.append(sources);
    article.append(details);
    return article;
  }
  function metric(label, value) {
    const row = node("div");
    row.append(node("dt", "", label), node("dd", "", value));
    ui["quality-metrics"].append(row);
  }
  function renderQuality(stories, evidence) {
    const ids = [...new Set(stories.flatMap((story) => story.sourceIds))];
    const linked = evidence.filter((item) => item.url).length;
    const missing = ids.filter((id) => !evidence.some((item) => item.id === id)).length;
    const unreferenced = stories.filter((item) => !item.sourceIds.length).length;
    const low = stories.filter((item) => item.confidence.low).length;
    ui["quality-metrics"].replaceChildren();
    metric("公开链接", `${linked} / ${evidence.length}`);
    metric("缺失来源记录", missing);
    metric("无引用要点", unreferenced);
    metric("低置信度要点", low);
    ui["quality-notes"].replaceChildren();
    const notes = state.report.warnings.slice();
    if (state.mode === "demo") notes.unshift("所有事实均为虚构示例，来源指向示例站点。");
    if (!state.report.structured) notes.push("旧版文本未结构化，无法计算要点级引用完整度。");
    if (missing || unreferenced) notes.push("部分要点缺少证据，请避免将其作为已核实事实。");
    if (evidence.some((item) => !item.url)) notes.push("无效、非公开或含凭据的来源链接已禁用。");
    if (!notes.length) notes.push("当前未发现缺失引用；这不代表报道已通过真实性核验。");
    for (const note of notes) ui["quality-notes"].append(node("li", "", note));
  }
  function renderView(notify = false) {
    if (!state.report) return;
    const stories = visibleStories();
    const evidence = viewEvidence(stories);
    const active = Object.values(state.filters).some(Boolean);
    ui["story-list"].replaceChildren(...stories.map((story) => storyElement(story, state.report.stories.indexOf(story))));
    ui["story-count"].textContent = state.report.structured ? `${stories.length} / ${state.report.stories.length}` : "未结构化";
    ui["source-count"].textContent = String(evidence.length);
    ui["evidence-count"].textContent = `${evidence.length} 条`;
    ui["filter-count"].textContent = state.report.structured ? `显示 ${stories.length} / ${state.report.stories.length} 条要点${active ? " · 已筛选" : ""}` : "旧版文本 · 筛选不可用";
    ui["clear-filters-button"].disabled = !active;
    show("filtered-empty", state.report.structured && !stories.length);
    ui["filtered-empty-title"].textContent = active ? "没有符合筛选条件的要点" : "本期没有结构化要点";
    ui["filtered-empty-message"].textContent = active ? "试试其他主题、国家或风险，或清除筛选查看全部。" : "本期仅提供摘要，没有可展开的新闻事实与分析。";
    show("empty-clear-button", active);
    show("legacy-report", !state.report.structured);
    ui["legacy-content"].textContent = state.report.content || state.report.summary || "本期未提供正文。";
    ui["evidence-list"].replaceChildren(...evidence.map(evidenceElement));
    if (!evidence.length) ui["evidence-list"].append(node("p", "muted small", "当前没有相关来源记录。"));
    renderQuality(stories, evidence);
    if (notify) announce(`${state.mode === "demo" ? "演示数据 · 非真实新闻。" : ""}筛选已更新，显示 ${stories.length} 条要点、${evidence.length} 条来源。`);
  }
  function setReport(report) {
    state.report = report;
    state.selectedDate = report.date;
    if (!state.reports.some((item) => item.date === report.date)) {
      state.reports.push({ date: report.date, risk: report.risk });
      state.reports.sort((a, b) => b.date.localeCompare(a.date));
    }
    clearFilters(false);
    buildFilters();
    ui["report-date"].dateTime = report.date;
    ui["report-date"].textContent = dateLabel(report.date);
    ui["report-created"].textContent = report.created;
    ui["report-kind"].textContent = state.mode === "demo" ? "演示数据 · 非真实新闻" : "已保存简报 · 只读";
    ui["executive-summary"].textContent = report.summary || "本期未提供执行摘要，请阅读下方已保存的内容。";
    ui["risk-value"].textContent = RISK[report.risk];
    show("empty-state", false);
    show("error-state", false);
    show("report-shell", true);
    renderHistory();
    renderView();
    setBusy(false);
  }
  function showEmpty(date) {
    state.report = null;
    state.selectedDate = date === "latest" ? "" : date;
    show("report-shell", false);
    show("error-state", false);
    show("empty-state", true);
    ui["empty-title"].textContent = date === "latest" ? "还没有可阅读的简报" : `${dateLabel(date)} 暂无简报`;
    ui["empty-message"].textContent = date === "latest" ? "当服务保存第一份日报后，这里就会显示内容。此页面不会主动生成新闻。" : "该日期没有已保存的日报。可选择其他日期，或读取最新一期；不会自动生成补报。";
    renderHistory();
    setBusy(false);
    announce(`暂无简报数据。${state.historyWarning || "可查看使用说明或主动进入演示。"}`);
  }
  function errorMessage(error) {
    if (error.message === "timeout") return "读取超时。请检查网络连接，稍后重试。";
    if (error.message === "invalid") return "服务返回的数据格式不符合简报契约。请稍后重试或联系服务维护者。";
    if (error.message === "http-401" || error.message === "http-403") return "当前无权读取简报。请通过服务提供的访问方式进入；此页面不收集凭据。";
    if (error.message === "http-429") return "读取请求过于频繁，请稍后再试。";
    if (/^http-5\d\d$/.test(error.message)) return "简报服务暂时不可用。请稍后重试，已有数据不会被修改。";
    if (/^http-\d+$/.test(error.message)) return "服务未能完成此次读取，请稍后重试。";
    return "无法连接简报服务。请检查网络或服务是否可用，然后重试。";
  }
  async function getJson(path, signal) {
    const timeoutController = new AbortController();
    const abort = () => timeoutController.abort();
    signal.addEventListener("abort", abort, { once: true });
    let timedOut = false;
    const timer = window.setTimeout(() => { timedOut = true; timeoutController.abort(); }, 15000);
    try {
      if (signal.aborted) throw new DOMException("Aborted", "AbortError");
      const response = await fetch(path, {
        method: "GET", headers: { Accept: "application/json" }, credentials: "same-origin",
        cache: "no-store", redirect: "error", signal: timeoutController.signal
      });
      if (response.status === 404 || response.status === 204) return null;
      if (!response.ok) throw new Error(`http-${response.status}`);
      try { return await response.json(); } catch (error) {
        if (timedOut || signal.aborted) throw error;
        throw new Error("invalid");
      }
    } catch (error) {
      if (timedOut && !signal.aborted) throw new Error("timeout");
      throw error;
    } finally {
      window.clearTimeout(timer);
      signal.removeEventListener("abort", abort);
    }
  }
  async function loadLive(date = "latest", refreshHistory = false) {
    if (date !== "latest" && !dateValid(date)) return;
    if ([ui["error-state"], ui["empty-state"], ui["demo-banner"]].some((element) => element.contains(document.activeElement))) {
      ui["main-content"].focus({ preventScroll: true });
    }
    if (state.controller) state.controller.abort();
    const generation = ++state.generation;
    const controller = new AbortController();
    state.controller = controller;
    state.mode = "live";
    state.requestedDate = date;
    state.report = null;
    state.selectedDate = date === "latest" ? "" : date;
    updateMode();
    setBusy(true);
    show("report-shell", false);
    show("empty-state", false);
    show("error-state", false);
    announce("正在读取已保存简报，不会生成或投递消息…");
    renderHistory();
    const current = () => generation === state.generation && !controller.signal.aborted;
    try {
      if (refreshHistory) {
        state.historyWarning = "";
        try {
          const history = await getJson("/api/briefings", controller.signal);
          if (!current()) return;
          state.reports = history === null ? [] : normalizeHistory(history);
        } catch (error) {
          if (!current()) return;
          state.historyWarning = `日期历史未能更新。${errorMessage(error)}`;
        }
        if (!current()) return;
        renderHistory();
      }
      const raw = await getJson(`/api/briefings/${date}`, controller.signal);
      if (!current()) return;
      if (raw === null) { showEmpty(date); return; }
      const report = normalizeReport(raw);
      if (date !== "latest" && report.date !== date) throw new Error("invalid");
      setReport(report);
      announce(`已读取 ${dateLabel(report.date)} 的真实简报。${state.historyWarning || `共 ${report.stories.length} 条结构化要点。`}`);
    } catch (error) {
      if (!current()) return;
      state.report = null;
      show("report-shell", false);
      show("empty-state", false);
      show("error-state", true);
      ui["error-title"].textContent = "暂时无法读取简报";
      ui["error-message"].textContent = errorMessage(error);
      renderHistory();
      setBusy(false);
      announce("读取失败，未使用演示数据替代真实简报。", true);
    } finally {
      if (generation === state.generation) state.controller = null;
    }
  }
  function localDate(offset = 0) {
    const date = new Date();
    date.setHours(12, 0, 0, 0);
    date.setDate(date.getDate() + offset);
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
  }
  function demoReports() {
    const sampleStories = [
      { title: "【虚构示例】巴西某港口试行货运预约分流", topic: "logistics", country: "BR",
        facts: ["示例事实：某虚构港口发布预约分流方案，拟先在两个货运时段试行。", "示例事实：方案仍处于试行阶段，未提供实际通行效率数据。"],
        analysis: "示例分析：分时预约可能降低排队波动，但无法据此判断实际运力增加。",
        why_it_matters: "示例影响：跨境物流团队可关注时段安排和后续评估，不应据此调整真实运输计划。",
        risk: "LOW", confidence: "HIGH", source_ids: ["S001"] },
      { title: "【虚构示例】墨西哥某地区讨论供应链数字申报", topic: "trade", country: "MX",
        facts: ["示例事实：一份虚构征求意见稿提出统一供应链数字申报字段。", "示例事实：示例材料未给出生效日期，也未公布最终执行范围。"],
        analysis: "示例分析：若规则落地，企业可能需要梳理数据字段；目前不构成已经生效的合规要求。",
        why_it_matters: "示例影响：展示如何区分政策讨论、正式规则与分析推断。",
        risk: "MEDIUM", confidence: "MEDIUM", source_ids: ["S002"] },
      { title: "【虚构示例】智利某试验项目评估储能接入方案", topic: "energy", country: "CL",
        facts: ["示例事实：某虚构能源实验项目提出储能接入评估方案。", "示例事实：尚未提供独立测试结果或商业部署承诺。"],
        analysis: "示例分析：技术可行性、成本和交付周期仍不确定，不宜将试验方案视为商业成果。",
        why_it_matters: "示例影响：提醒读者对早期技术消息保留置信度边界。",
        risk: "HIGH", confidence: "LOW", source_ids: ["S003"] }
    ];
    return [0, -1].map((offset) => {
      const date = localDate(offset);
      const stories = offset === 0 ? sampleStories : sampleStories.slice(0, 2);
      return normalizeReport({
        report_date: date, risk_level: "MEDIUM",
        briefing: { report_date: date, overall_risk: "MEDIUM",
          executive_summary: "演示数据 · 非真实新闻。以下用虚构的物流、贸易与能源事件，展示如何从事实走向有边界的判断。所有结论仅供界面体验，不能用于真实业务决策。",
          stories },
        evidence: stories.map((story, index) => ({
          source_id: `S00${index + 1}`, title: `虚构示例资料：${story.title.replace("【虚构示例】", "")}`,
          description: "示例资料，无真实报道。此链接仅指向公共示例站点。",
          url: `https://example.com/demo/${index + 1}`, source: "示例资料站（虚构）",
          published_at: date, topic: story.topic, country: story.country
        })),
        quality: { warnings: ["演示不会调用新闻采集、模型生成或消息投递。"] }
      });
    });
  }
  function enterDemo() {
    if (state.mode === "demo") return;
    if (state.controller) state.controller.abort();
    state.controller = null;
    state.generation++;
    state.mode = "demo";
    state.historyWarning = "";
    state.demos = demoReports();
    state.reports = state.demos.map((report) => ({ date: report.date, risk: report.risk }));
    updateMode();
    setReport(state.demos[0]);
    announce("演示数据 · 非真实新闻。已进入本地演示，未发起业务、模型或投递请求。");
    $("demo-heading").focus();
  }
  function selectDate(date) {
    if (state.mode === "demo") {
      const report = state.demos.find((item) => item.date === date);
      if (report) {
        setReport(report);
        announce(`演示数据 · 非真实新闻。已切换到 ${dateLabel(date)} 的虚构示例。`);
      }
    } else {
      loadLive(date);
    }
  }
  function markdownText(value) {
    return text(value).replace(/\\/g, "\\\\").replace(/([`*_{}\[\]()#+.!|~>-])/g, "\\$1").replace(/</g, "&lt;").replace(/\r?\n/g, "  \n");
  }
  function markdown() {
    const report = state.report;
    if (!report) return "";
    const stories = visibleStories();
    const evidence = viewEvidence(stories);
    const lines = ["# 拉美情报 · 每日简报", "", `日期：${report.date}`,
      state.mode === "demo" ? "**演示数据 · 非真实新闻。所有事件与事实均为虚构示例。**" : "数据模式：真实数据 · 已保存简报 · 只读",
      `整期风险判断：${RISK[report.risk]}`, "", "## 今日要点", "", markdownText(report.summary || "未提供摘要"), ""];
    const filters = Object.entries(state.filters).filter(([, value]) => value).map(([key, value]) => optionLabel(key, value));
    lines.push(`当前筛选：${filters.length ? filters.map(markdownText).join(" / ") : "全部"}`, "");
    if (!report.structured) lines.push("## 原始简报文本", "", "本期未结构化，未自动区分事实与分析。", "", markdownText(report.content || report.summary), "");
    else {
      lines.push(`当前要点：${stories.length} / ${report.stories.length}`, "");
      for (const story of stories) {
        lines.push(`## ${markdownText(story.title)}`, "",
          `${markdownText(optionLabel("topic", story.topic))} / ${markdownText(optionLabel("country", story.country))} / ${RISK[story.risk]}`, "",
          "### 事实 / 已报道信息", "");
        if (story.facts.length) for (const fact of story.facts) lines.push(`- ${markdownText(fact)}`);
        else lines.push("未提供结构化事实。");
        lines.push("", "### 分析 / 判断与推断", "", markdownText(story.analysis || "未提供分析。"),
          "", "### 为什么值得关注", "", markdownText(story.why || "未提供影响说明。"), "",
          `简报标注置信度：${story.confidence.label}（非独立核验结果）`,
          `来源引用：${story.sourceIds.length ? story.sourceIds.map(markdownText).join("、") : "未提供"}`, "");
        for (const id of story.sourceIds) if (!evidence.some((item) => item.id === id)) lines.push(`- ${markdownText(id)}：来源记录缺失。`, "");
      }
    }
    lines.push("## 引用来源", "");
    if (!evidence.length) lines.push("当前没有相关来源记录。", "");
    for (const item of evidence) {
      lines.push(`### ${markdownText(item.id)} · ${markdownText(item.title)}`, "",
        `来源：${markdownText(item.source)}`, markdownText(item.description),
        item.url ? `[阅读来源](<${item.url}>)` : "未提供可安全访问的公开链接", "");
    }
    lines.push("## 质量与阅读边界", "", "可追溯不等于已核实。风险与影响属于分析判断，请结合原始报道独立评估。",
      "本导出仅包含当前读取的数据及筛选结果，不包含凭据、原始响应或非公开地址。", "");
    for (const warning of report.warnings) lines.push(`- ${markdownText(warning)}`);
    return lines.join("\n");
  }
  function downloadMarkdown() {
    if (!state.report || state.busy) return;
    let url = "";
    let link = null;
    try {
      const blob = new Blob([markdown()], { type: "text/markdown;charset=utf-8" });
      url = URL.createObjectURL(blob);
      link = node("a");
      link.href = url;
      link.download = `latam-briefing-${state.report.date}${state.mode === "demo" ? "-DEMO" : ""}.md`;
      link.hidden = true;
      document.body.append(link);
      link.click();
      announce(`${state.mode === "demo" ? "演示数据 · 非真实新闻。" : ""}已准备当前筛选结果的 Markdown 下载。`);
    } catch (_) {
      announce("无法下载 Markdown，请检查浏览器下载权限或稍后重试。", true);
    } finally {
      if (link) link.remove();
      if (url) window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
  }
  let printDetails = [];
  function preparePrint() {
    printDetails = Array.from(ui["story-list"].querySelectorAll("details")).map((element) => ({ element, open: element.open }));
    for (const entry of printDetails) entry.element.open = true;
  }
  function restorePrint() {
    for (const entry of printDetails) entry.element.open = entry.open;
    printDetails = [];
  }
  window.addEventListener("beforeprint", preparePrint);
  window.addEventListener("afterprint", restorePrint);
  ui["print-button"].addEventListener("click", () => {
    if (!state.report || state.busy) return;
    try {
      announce("正在准备当前筛选结果的打印。请关闭浏览器页眉和页脚，避免附带访问地址。");
      window.print();
    } catch (_) {
      restorePrint();
      announce("无法打开打印窗口，请检查浏览器权限。", true);
    }
  });
  ui["download-button"].addEventListener("click", downloadMarkdown);
  for (const id of ["demo-button", "empty-demo-button", "error-demo-button"]) $(id).addEventListener("click", enterDemo);
  ui["exit-demo-button"].addEventListener("click", () => {
    state.reports = [];
    state.historyWarning = "";
    loadLive("latest", true);
  });
  ui["refresh-button"].addEventListener("click", () => {
    if (state.mode === "live") loadLive("latest", true);
  });
  ui["latest-button"].addEventListener("click", () => {
    if (state.mode === "demo") selectDate(state.demos[0].date);
    else loadLive("latest", true);
  });
  ui["retry-button"].addEventListener("click", () => loadLive(state.requestedDate, true));
  for (const key of ["topic", "country", "risk", "spanish"]) ui[`${key}-filter`].addEventListener("change", (event) => {
    state.filters[key] = event.target.value;
    renderView(true);
  });
  ui["clear-filters-button"].addEventListener("click", () => clearFilters());
  ui["empty-clear-button"].addEventListener("click", () => clearFilters());
  loadLive("latest", true);
})();
