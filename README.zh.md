[English](README.md) | **简体中文**

# 拉美资讯监测系统

## 个人微信 ClawBot

原服务器已在出报时，可[独立部署微信服务](docs/weixin-server.md)，只读原来的日报库，保留现有 WhatsApp 服务和出报计划。

朋友可用自己的微信扫码。发送「日报」即可阅读事实、分析、影响和原文链接，并收到一张[要闻图卡](docs/weixin-card-example.jpg)。可按国家筛选、搜索关键词、查七日回顾或订阅。独立部署默认关闭模型问答。
参见[中文绑定与部署指南](docs/weixin.md)。微信入口默认关闭，安装依赖后可运行
`python -m weixin demo` 离线试用。微信会话窗口会限制主动推送，真实账号收发尚需实测。

## 当前开发快照

本次已加入带证据引用的结构化日报、中文只读阅读工作台、管理接口鉴权、
Webhook 验签、UTC 时效筛选、有界 HTTPS RSS 抓取和离线回归测试。
这是开发检查点，不代表真实新闻质量、无人值守运行或 WhatsApp 送达已验收。
逐轮评分和验收边界见 [迭代记录](docs/iteration-log.md)。

无需密钥、不开启真实投递的本地启动方式：

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-dev.txt
PYTHON_DOTENV_DISABLED=1 DRY_RUN=true SCHEDULER_ENABLED=false .venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

访问 `http://127.0.0.1:8000/`。阅读页面不会主动生成、采集或投递，
演示资料必须主动进入且明确标注为非真实新闻。管理接口需要本地配置 Bearer token，
POST Webhook 需要 Meta App Secret 验签和配置的发送者白名单。

WhatsApp 入站队列和发送账本已接入，微信使用独立私有数据库。平台受理不代表送达。
公开阅读 API 暂无读者鉴权，非公开报告请保持仅本机监听。
引用存在、JSON 合法都不等于事实已经核实。

以下章节保留原有工作流介绍。模板审批须在自己的 Meta 账户核实；
运维工具的联网或变更操作现在需要显式参数。勿提交 `.env`、数据库或日志。

> 全自动新闻情报管道，通过 5 个 API + 35 个 RSS 源持续监测拉丁美洲时事，使用 DeepSeek 大模型生成 AI 日报/周报，并通过 WhatsApp Business API 推送给订阅者。

[![Python](https://img.shields.io/badge/python-3.10+-blue.svg)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.111-green.svg)](https://fastapi.tiangolo.com)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

---

## 功能特性

- **多源新闻采集** — NewsAPI、GDELT（免费）、Google News RSS（免费）、TheNewsAPI、Mediastack + 35 个拉美主流媒体 RSS 订阅源
- **AI 智能情报报告** — 由 DeepSeek 大模型生成日报和周报，按主题分类，含风险等级评估（低/中/高/紧急）
- **WhatsApp 推送** — 通过 WhatsApp Business API 以格式化模板消息推送报告；用户也可与机器人对话，按需获取分析
- **全自动流水线** — APScheduler 定时任务：每 6 小时采集，每日 08:00（北京时间）推送日报，每周一生成周报并清理数据库
- **SQLite 持久化** — 异步存储新闻条目、报告和对话历史，自动保留 7 天内数据

---

## 系统架构

```
┌─────────────────────────────────────────────────────────────┐
│  APScheduler（定时任务）                                      │
│  ├── 每 6 小时  → collector.py → SQLite (news_items)        │
│  ├── 每日 8 时  → report_generator.py → WhatsApp 推送       │
│  └── 周一 6 时  → 周报生成 + 数据库清理                      │
├─────────────────────────────────────────────────────────────┤
│  FastAPI（uvicorn）                                          │
│  ├── GET/POST /webhook  → WhatsApp 消息处理                  │
│  └── POST /admin/*      → 手动操作触发                       │
└─────────────────────────────────────────────────────────────┘
```

**技术栈：** Python 3.10 · FastAPI · APScheduler · SQLite (aiosqlite) · DeepSeek API · WhatsApp Business API (Meta Graph API v25.0) · feedparser

---

## 项目结构

```
latam-intel-bot/
├── app.py               # FastAPI 入口，Webhook 路由
├── scheduler.py         # APScheduler 定时任务定义
├── collector.py         # 多源新闻采集（5 个 API + 35 个 RSS）
├── config.py            # 配置类：关键词、主题、环境变量加载
├── database.py          # 异步 SQLite CRUD 操作
├── report_generator.py  # 基于 LLM 的报告生成（DeepSeek）
├── whatsapp_bot.py      # WhatsApp Business API 集成
├── submit_template.py   # 工具：向 Meta 提交消息模板
├── check_setup.py       # 预检配置检查器
├── fix_whatsapp.py      # WhatsApp Token 更新/诊断工具
├── start-tunnel.sh      # Webhook 订阅 + 可选隧道启动
├── requirements.txt
├── .env.example         # ← 复制为 .env 并填写 API 密钥
└── docs/
    └── whatsapp-setup.md   # WhatsApp Business API 逐步配置教程
```

---

## 快速开始

### 1. 克隆并安装依赖

```bash
git clone https://github.com/GitGPT-jpg/latam-intel-bot.git
cd latam-intel-bot
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 2. 配置环境变量

```bash
cp .env.example .env
nano .env   # 填入你的 API 密钥
```

| 变量名 | 必填 | 获取地址 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 是 | [platform.deepseek.com](https://platform.deepseek.com/api_keys) |
| `WHATSAPP_ACCESS_TOKEN` | 是 | [Meta 开发者平台](https://developers.facebook.com) → 应用 → WhatsApp → API 设置 |
| `WHATSAPP_PHONE_NUMBER_ID` | 是 | 同上 |
| `WHATSAPP_BUSINESS_ACCOUNT_ID` | 是 | 同上 |
| `WHATSAPP_VERIFY_TOKEN` | 是 | 任意自定义字符串（与 Meta Webhook 配置保持一致） |
| `NEWS_API_KEY` | 是 | [newsapi.org](https://newsapi.org/register) — 有免费套餐 |
| `TARGET_PHONE_NUMBERS` | 是 | 接收消息的 WhatsApp 号码（国际格式，不含 `+`） |
| `THE_NEWS_API_KEY` | 否 | [thenewsapi.com](https://www.thenewsapi.com) |
| `MEDIASTACK_API_KEY` | 否 | [mediastack.com](https://mediastack.com) |

WhatsApp Business API 配置详见 **[docs/whatsapp-setup.md](docs/whatsapp-setup.md)**。

### 3. 初始化并验证

```bash
mkdir -p data logs
python check_setup.py   # 预检检查
```

### 4. 启动服务

```bash
uvicorn app:app --host 0.0.0.0 --port 8000
```

---

## 生产环境部署（systemd）

```ini
# /etc/systemd/system/latam-bot.service
[Unit]
Description=Latin America Intelligence Bot
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/opt/latam-intel-bot
ExecStart=/opt/latam-intel-bot/venv/bin/uvicorn app:app --host 127.0.0.1 --port 8000
Restart=always
RestartSec=10
EnvironmentFile=/opt/latam-intel-bot/.env

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload
systemctl enable latam-bot
systemctl start latam-bot
journalctl -u latam-bot -f
```

---

## 管理员 API

以下接口仅绑定到 `127.0.0.1`，本地访问：

```bash
curl -X POST http://127.0.0.1:8000/admin/trigger-collection  # 触发新闻采集
curl -X POST http://127.0.0.1:8000/admin/trigger-report       # 生成并推送日报
curl -X POST http://127.0.0.1:8000/admin/trigger-weekly       # 生成周报
curl      http://127.0.0.1:8000/admin/db-stats                # 数据库统计
curl -X POST http://127.0.0.1:8000/admin/cleanup-db           # 清理 7 天前数据
```

---

## 新闻来源

### API 来源
| 来源 | 费用 | 覆盖范围 |
|---|---|---|
| NewsAPI | 免费/付费 | 按关键词检索通用新闻 |
| GDELT | 免费 | 全球事件数据库 |
| Google News RSS | 免费 | 基于关键词的 RSS |
| TheNewsAPI | 付费 | 精选高质量新闻 |
| Mediastack | 付费 | 多语言新闻 |

### RSS 直连源（35 个）
**阿根廷：** Clarín、La Nación、Infobae、Página 12、Télam  
**巴西：** Folha de S.Paulo、UOL Notícias、Agência Brasil  
**墨西哥：** El Universal、Milenio、La Jornada、Proceso  
**智利：** La Tercera、BioBioChile、CIPER Chile、Radio UCH  
**地区综合：** BBC Mundo、El País América、NODAL、Telesur、DW Español

---

## 监测主题

| 主题键 | 监测重点 |
|---|---|
| `china_policy` | 中国与拉美的外交及经济关系 |
| `chinese_enterprises` | 中资企业在拉美的投资与布局 |
| `us_relations` | 美国与拉美关系、地缘政治动态 |
| `political_parties` | 选举、政党、重要政治人物 |
| `organizations` | NGO、CELAC、OAS、多边机构 |
| `risk_warning` | 抗议活动、政治危机、经济不稳定 |
| `latam_general` | 拉美综合新闻 |

---

## Webhook 配置

应用处理 `GET /webhook`（Meta 验证挑战）和 `POST /webhook`（收到消息）。你需要一个公网 HTTPS 地址指向服务器。

**推荐方案：**
- **Nginx + Let's Encrypt** — 推荐用于 VPS 生产环境
- **Cloudflare Tunnel**（免费，无需公网 IP）：`cloudflared tunnel --url http://localhost:8000`
- **ngrok** — 本地开发调试：`ngrok http 8000`

运行 `start-tunnel.sh` 可订阅 WABA Webhook 并可选启动 Cloudflare Tunnel。

---

## WhatsApp 消息模板

机器人使用名为 `latam_daily_brief` 的已审核 WhatsApp 模板：
- `{{1}}` — 日期字符串
- `{{2}}` — 简报摘要内容

运行 `python submit_template.py` 通过 Meta API 提交模板，等待审核（Utility 类别通常几分钟内通过）。

---

## 开源协议

MIT — 详见 [LICENSE](LICENSE)
