"""
提交 latam_daily_brief 消息模板到 Meta 审批。

模板格式：
  📰 拉美资讯日报 · {{1}}

  {{2}}

  ─────────────────
  回复"日报"获取完整版 | 回复任意问题进行智能查询

用法：
  python submit_template.py          # 提交模板
  python submit_template.py status   # 查看已有模板状态
"""
import os, sys, json, httpx
from dotenv import load_dotenv

load_dotenv()

TOKEN   = os.getenv("WHATSAPP_ACCESS_TOKEN", "")
WABA_ID = os.getenv("WHATSAPP_BUSINESS_ACCOUNT_ID", "")

HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}

TEMPLATE = {
    "name": "latam_daily_brief",
    "language": "zh_CN",
    "category": "UTILITY",
    "components": [
        {
            "type": "BODY",
            "text": (
                "📰 *拉美资讯日报 · {{1}}*\n\n"
                "{{2}}\n\n"
                "─────────────────\n"
                "回复「日报」获取完整版 | 回复任意问题进行智能查询"
            ),
            "example": {
                "body_text": [
                    [
                        "2026-05-04",
                        (
                            "📌 巴西宣布对华贸易新政策，扩大农产品出口配额\n"
                            "📌 墨西哥总统会见中国驻墨大使，讨论基建合作\n"
                            "📌 阿根廷中资矿业项目环保审批受阻\n"
                            "整体风险评级：🟡 中等"
                        ),
                    ]
                ]
            },
        }
    ],
}


def submit():
    url = f"https://graph.facebook.com/v25.0/{WABA_ID}/message_templates"
    r = httpx.post(url, json=TEMPLATE, headers=HEADERS, timeout=15)
    data = r.json()
    if r.status_code == 200 and "id" in data:
        print(f"✅ 模板提交成功！")
        print(f"   id     : {data['id']}")
        print(f"   status : {data.get('status', '待审核')}")
        print("\n📋 审批通常需要 1-3 个工作日。")
        print("   审批通过后运行 `python submit_template.py status` 确认状态。")
    else:
        err = data.get("error", data)
        code = err.get("code") if isinstance(err, dict) else ""
        msg  = err.get("message", json.dumps(data, ensure_ascii=False)) if isinstance(err, dict) else str(err)
        print(f"❌ 提交失败 (code={code}): {msg}")
        if code == 100:
            print("   → 模板名称已存在，可能已提交过，运行 status 命令查看状态")


def status():
    url = f"https://graph.facebook.com/v25.0/{WABA_ID}/message_templates"
    r = httpx.get(url, headers=HEADERS, params={"limit": 20}, timeout=10)
    data = r.json()
    templates = data.get("data", [])
    if not templates:
        print("暂无模板（或查询失败）:", json.dumps(data, ensure_ascii=False))
        return
    print(f"找到 {len(templates)} 个模板：\n")
    for t in templates:
        status_icon = {"APPROVED": "✅", "PENDING": "⏳", "REJECTED": "❌"}.get(t["status"], "❓")
        print(f"  {status_icon} {t['name']:<30} status={t['status']:<10} lang={t.get('language')}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "status":
        status()
    else:
        submit()
