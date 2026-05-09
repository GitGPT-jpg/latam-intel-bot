"""
配置验证脚本 - 检查 .env 配置是否完整，并测试各 API 连通性
运行：python check_setup.py
"""
import asyncio
import sys
import os

# 确保从项目根目录运行
os.chdir(os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv()

from config import config

PASS = "✅"
FAIL = "❌"
WARN = "⚠️"


def check_env():
    """检查环境变量完整性"""
    print("\n=== 1. 环境变量检查 ===")
    issues = []

    checks = {
        "DEEPSEEK_API_KEY": (config.DEEPSEEK_API_KEY, "DeepSeek API Key"),
        "WHATSAPP_ACCESS_TOKEN": (config.WHATSAPP_ACCESS_TOKEN, "WhatsApp Access Token"),
        "WHATSAPP_PHONE_NUMBER_ID": (config.WHATSAPP_PHONE_NUMBER_ID, "WhatsApp Phone Number ID"),
        "NEWS_API_KEY": (config.NEWS_API_KEY, "NewsAPI Key"),
        "TARGET_PHONE_NUMBERS": (",".join(config.TARGET_PHONE_NUMBERS), "目标手机号"),
    }

    for key, (value, label) in checks.items():
        if not value or "填入" in value:
            print(f"  {FAIL} {label}（{key}）：未配置")
            issues.append(key)
        else:
            masked = value[:6] + "****" + value[-4:] if len(value) > 10 else "****"
            print(f"  {PASS} {label}：{masked}")

    if issues:
        print(f"\n  {WARN} 还有 {len(issues)} 项未配置，请编辑 .env 文件")
    else:
        print(f"\n  {PASS} 所有环境变量已配置")

    return len(issues) == 0


async def check_deepseek():
    """测试 DeepSeek API"""
    print("\n=== 2. DeepSeek API 测试 ===")
    if not config.DEEPSEEK_API_KEY or "填入" in config.DEEPSEEK_API_KEY:
        print(f"  {WARN} 跳过（Key 未配置）")
        return False

    from openai import AsyncOpenAI
    client = AsyncOpenAI(api_key=config.DEEPSEEK_API_KEY, base_url=config.DEEPSEEK_BASE_URL)
    try:
        resp = await client.chat.completions.create(
            model=config.LLM_MODEL,
            messages=[{"role": "user", "content": "回复'OK'两个字"}],
            max_tokens=10,
        )
        reply = resp.choices[0].message.content
        print(f"  {PASS} DeepSeek 连通正常，测试回复：{reply}")
        return True
    except Exception as e:
        print(f"  {FAIL} DeepSeek 连接失败：{e}")
        return False


async def check_newsapi():
    """测试 NewsAPI"""
    print("\n=== 3. NewsAPI 测试 ===")
    if not config.NEWS_API_KEY or "填入" in config.NEWS_API_KEY:
        print(f"  {WARN} 跳过（Key 未配置）")
        return False

    import aiohttp
    url = "https://newsapi.org/v2/everything"
    params = {"q": "Latin America", "pageSize": 1, "apiKey": config.NEWS_API_KEY}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                data = await resp.json()
                if data.get("status") == "ok":
                    total = data.get("totalResults", 0)
                    print(f"  {PASS} NewsAPI 连通正常，拉美相关新闻约 {total} 条")
                    return True
                else:
                    print(f"  {FAIL} NewsAPI 返回错误：{data.get('message', '未知错误')}")
                    return False
    except Exception as e:
        print(f"  {FAIL} NewsAPI 连接失败：{e}")
        return False


async def check_gdelt():
    """测试 GDELT（无需 Key）"""
    print("\n=== 4. GDELT 测试（免费数据源）===")
    import aiohttp
    url = "https://api.gdeltproject.org/api/v2/doc/doc"
    params = {"query": "Latin America China", "mode": "artlist", "maxrecords": 2, "format": "json"}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    count = len(data.get("articles", []))
                    print(f"  {PASS} GDELT 连通正常，获取到 {count} 条测试数据")
                    return True
                else:
                    print(f"  {WARN} GDELT 返回状态码 {resp.status}（可能是临时限流）")
                    return False
    except Exception as e:
        print(f"  {WARN} GDELT 连接失败（网络问题）：{e}")
        return False


async def check_thenewsapi():
    """测试 TheNewsAPI"""
    print("\n=== 4b. TheNewsAPI 测试 ===")
    if not config.THE_NEWS_API_KEY:
        print(f"  {WARN} 跳过（THE_NEWS_API_KEY 未配置）")
        return False
    import aiohttp
    from datetime import datetime, timedelta, timezone
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get("https://api.thenewsapi.com/v1/news/all", params={
                "api_token": config.THE_NEWS_API_KEY,
                "search": "China Latin America",
                "language": "en,es,pt",
                "published_after": cutoff,
                "limit": 3,
            }, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    found = data.get("meta", {}).get("found", 0)
                    returned = len(data.get("data", []))
                    plan = "免费版（3条/次）" if returned <= 3 else "付费版"
                    print(f"  {PASS} TheNewsAPI 正常 | 24h内找到 {found} 篇，返回 {returned} 条 | {plan}")
                    return True
                elif resp.status == 401:
                    print(f"  {FAIL} TheNewsAPI Key 无效")
                    return False
                else:
                    print(f"  {WARN} TheNewsAPI 返回 {resp.status}")
                    return False
    except Exception as e:
        print(f"  {FAIL} TheNewsAPI 连接失败：{e}")
        return False


async def check_whatsapp():
    """测试 WhatsApp API"""
    print("\n=== 5. WhatsApp API 测试 ===")
    if not config.WHATSAPP_ACCESS_TOKEN or "填入" in config.WHATSAPP_ACCESS_TOKEN:
        print(f"  {WARN} 跳过（Token 未配置）")
        return False
    if not config.WHATSAPP_PHONE_NUMBER_ID or "填入" in config.WHATSAPP_PHONE_NUMBER_ID:
        print(f"  {WARN} 跳过（Phone Number ID 未配置）")
        return False

    import httpx
    url = f"https://graph.facebook.com/v25.0/{config.WHATSAPP_PHONE_NUMBER_ID}"
    headers = {"Authorization": f"Bearer {config.WHATSAPP_ACCESS_TOKEN}"}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(url, headers=headers)
            data = resp.json()
            if "error" in data:
                err = data["error"]
                code = err.get("code")
                msg = err.get("message", "未知")
                print(f"  {FAIL} WhatsApp API 错误（code={code}）：{msg}")
                if code == 190:
                    print(f"       → Token 已过期，请在 Meta 控制台重新生成永久口令")
                elif code == 200:
                    print(f"       → API access blocked（OAuthException），可能原因：")
                    print(f"         1. 系统用户被禁用 → 检查 https://business.facebook.com/settings/system-users")
                    print(f"         2. Meta App 被暂停 → 检查 https://developers.facebook.com/apps/")
                    print(f"         3. 口令已被撤销 → 重新生成系统用户永久口令")
                    print(f"         修复：生成新口令后运行 python fix_whatsapp.py <新口令>")
                return False
            else:
                display_name = data.get("display_phone_number", "未知")
                print(f"  {PASS} WhatsApp API 正常，号码：{display_name}")
                return True
    except Exception as e:
        print(f"  {FAIL} WhatsApp 连接失败：{e}")
        return False


async def check_database():
    """测试数据库初始化"""
    print("\n=== 6. 数据库测试 ===")
    try:
        from database import init_db, save_news_items, get_recent_news
        await init_db()
        # 写入测试数据
        await save_news_items([{
            "topic": "test",
            "title": "测试新闻",
            "description": "系统测试",
            "url": "https://test.example.com/1",
            "source": "Test",
            "published_at": "2024-01-01T00:00:00Z",
            "language": "zh",
        }])
        items = await get_recent_news(hours=24*365)
        print(f"  {PASS} 数据库正常，当前共 {len(items)} 条记录（含测试数据）")
        return True
    except Exception as e:
        print(f"  {FAIL} 数据库错误：{e}")
        return False


async def main():
    print("=" * 50)
    print("  拉美资讯监测系统 - 配置检查工具")
    print("=" * 50)

    env_ok = check_env()
    db_ok = await check_database()
    deepseek_ok = await check_deepseek()
    newsapi_ok = await check_newsapi()
    gdelt_ok = await check_gdelt()
    thenews_ok = await check_thenewsapi()
    wa_ok = await check_whatsapp()

    print("\n" + "=" * 50)
    print("  检查结果汇总")
    print("=" * 50)
    results = {
        "环境变量配置": env_ok,
        "数据库": db_ok,
        "DeepSeek API": deepseek_ok,
        "NewsAPI": newsapi_ok,
        "GDELT（免费）": gdelt_ok,
        "TheNewsAPI": thenews_ok,
        "WhatsApp API": wa_ok,
    }
    all_critical = all([env_ok, db_ok, deepseek_ok, newsapi_ok])
    for name, ok in results.items():
        icon = PASS if ok else (WARN if name in ["GDELT（免费）", "TheNewsAPI"] else FAIL)
        print(f"  {icon} {name}")

    if all_critical and wa_ok:
        print(f"\n🎉 所有检查通过！可以运行 'python -m uvicorn app:app --host 0.0.0.0 --port 8000' 启动服务")
    elif all_critical:
        print(f"\n{WARN} 核心功能就绪，但 WhatsApp 尚未配置，完成后系统即可正式运行")
    else:
        print(f"\n{FAIL} 还有未完成的配置，请参考上方提示完成后重新运行此脚本")


if __name__ == "__main__":
    asyncio.run(main())
