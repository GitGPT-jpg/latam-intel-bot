"""
WhatsApp 口令更新向导

用法：
  python fix_whatsapp.py           - 诊断当前 Token 状态
  python fix_whatsapp.py <新口令>  - 验证新口令并写入 .env
"""
import os, sys, re, asyncio
import httpx
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

TOKEN   = os.getenv("WHATSAPP_ACCESS_TOKEN", "")
PHONE_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
TARGET  = os.getenv("TARGET_PHONE_NUMBERS", "").split(",")[0].strip()
ENV_FILE = Path(__file__).parent / ".env"


def update_env_token(new_token: str) -> bool:
    if not ENV_FILE.exists():
        print("❌ .env 文件不存在")
        return False
    text = ENV_FILE.read_text(encoding="utf-8")
    pattern = r"(WHATSAPP_ACCESS_TOKEN\s*=\s*).*"
    if not re.search(pattern, text):
        print("❌ .env 中未找到 WHATSAPP_ACCESS_TOKEN")
        return False
    new_text = re.sub(pattern, rf"\g<1>{new_token}", text)
    ENV_FILE.write_text(new_text, encoding="utf-8")
    print("✅ .env 已更新")
    return True


def check_token(token: str, phone_id: str) -> dict | None:
    r = httpx.get(
        f"https://graph.facebook.com/v25.0/{phone_id}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
    )
    data = r.json()
    if "error" in data:
        return None, data["error"]
    return data, None


# ── 模式1：更新新 Token ──────────────────────────────────────
if len(sys.argv) >= 2 and not sys.argv[1] in ("send", "diag"):
    new_token = sys.argv[1].strip()
    print(f"\n🔍 验证新口令中（Phone ID: {PHONE_ID}）...\n")
    info, err = check_token(new_token, PHONE_ID)
    if err:
        code = err.get("code")
        msg  = err.get("message")
        print(f"❌ 验证失败（code={code}）：{msg}")
        if code == 200:
            print("   → 系统用户可能被禁用，请检查 Meta Business Settings")
        elif code == 190:
            print("   → 此 Token 已过期")
        print("\n⚠️  .env 未修改。")
        sys.exit(1)
    print(f"✅ Token 有效！号码：{info.get('display_phone_number')}")
    update_env_token(new_token)
    print("\n🎉 完成！现在可以运行：")
    print("   python fix_whatsapp.py send   ← 发送测试消息")
    print("   python check_setup.py          ← 完整状态检查")
    sys.exit(0)

# ── 模式2：诊断 / 发送测试消息 ──────────────────────────────
print("=" * 60)
print("  WhatsApp 配置诊断")
print("=" * 60)

print(f"\n[1] 检查 Token（Phone ID: {PHONE_ID}）...")
info, err = check_token(TOKEN, PHONE_ID)
if err:
    code = err.get("code")
    print(f"  ❌ 错误（code={code}）：{err.get('message')}")
    if code == 200:
        print("""
  ── API access blocked 修复步骤 ──

  1. 检查系统用户状态：
     https://business.facebook.com/settings/system-users

  2. 重新生成口令（需要权限：whatsapp_business_messaging）

  3. 运行：
     python fix_whatsapp.py <新口令>
""")
    elif code == 190:
        print("  → Token 已过期，请重新生成永久口令")
    sys.exit(1)

display = info.get("display_phone_number", "")
status  = info.get("code_verification_status", "")
print(f"  ✅ 号码：{display}，状态：{status}")

# 发送测试
if len(sys.argv) > 1 and sys.argv[1] == "send":
    print(f"\n[2] 向 {TARGET} 发送测试消息...")
    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": TARGET,
        "type": "text",
        "text": {"body": "✅ 拉美资讯监测系统连接正常！每日08:00（北京时间）将推送拉美情报日报。"},
    }
    r = httpx.post(
        f"https://graph.facebook.com/v25.0/{PHONE_ID}/messages",
        json=payload,
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
        timeout=10,
    )
    d = r.json()
    if r.status_code == 200:
        print(f"  ✅ 发送成功！ID: {d.get('messages',[{}])[0].get('id','')}")
    else:
        err = d.get("error", {})
        print(f"  ❌ 发送失败: {err.get('message')}")
        if err.get("code") == 131047:
            print("  → 需要先在 24h 窗口内（用户先发消息给你）才能发自由文本")
else:
    print("\n诊断完成。如需发送测试：python fix_whatsapp.py send")

