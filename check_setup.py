"""Read-only configuration diagnostics. Network access requires --live."""

import argparse
import logging
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


class SafeArgumentParser(argparse.ArgumentParser):
    """Never echo unknown arguments: a legacy argument may contain a secret."""

    def error(self, message):
        self.print_usage()
        self.exit(2, "参数无效；请使用 --help。不要在命令行参数中传入密钥。\n")


def read_settings():
    """Read local settings without importing config, changing cwd/env or writing files."""
    from dotenv import dotenv_values

    values = {
        "DRY_RUN": "true",
        "DEEPSEEK_BASE_URL": "https://api.deepseek.com/v1",
        "LLM_MODEL": "deepseek-chat",
        "DATABASE_PATH": "./data/latam_intel.db",
    }
    previous_logging_disable = logging.root.manager.disable
    # Malformed dotenv data can contain secrets; do not log its raw contents.
    logging.disable(logging.CRITICAL)
    try:
        values.update(dotenv_values(Path(__file__).resolve().parent / ".env", interpolate=False))
    except Exception:
        raise RuntimeError("无法读取本地配置（详细信息已隐藏）。") from None
    finally:
        logging.disable(previous_logging_disable)
    values.update(os.environ)
    return values


def is_configured(value):
    if not isinstance(value, str) or not value.strip():
        return False
    lowered = value.strip().lower()
    return not any(marker in lowered for marker in ("填入", "your_", "your-", "placeholder"))


def dry_run(settings):
    """Only an explicit false permits writes; missing/invalid values fail closed."""
    return str(settings.get("DRY_RUN", "true")).strip().lower() != "false"


def https_url(url):
    """Reject HTTP, credentials in URLs, query strings and ambiguous URLs."""
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
            and not any(char.isspace() or ord(char) < 32 for char in url)
            and "\\" not in url
            and parsed.port in (None, 443)
        )
    except (TypeError, ValueError):
        return False


def graph_url(identifier, resource=""):
    if not isinstance(identifier, str) or not re.fullmatch(r"[0-9]+", identifier):
        print("Meta ID 缺失或格式无效（值不显示）。")
        return None
    return f"https://graph.facebook.com/v25.0/{identifier}{resource}"


def request_json(method, url, *, token=None, api_key=None, params=None, payload=None):
    """Bounded, TLS-verified request; neither exceptions nor responses enter logs."""
    if not https_url(url):
        print("请求已拒绝：必须使用不含凭据的有效 HTTPS 地址。")
        return None
    for credential in (token, api_key):
        if credential is not None and (
            not is_configured(credential)
            or any(ord(char) < 32 or ord(char) == 127 for char in credential)
        ):
            print("请求已拒绝：认证配置缺失或格式无效。")
            return None
    previous_logging_disable = logging.root.manager.disable
    # Transport debug logs can contain query-string API tokens. Restore after the call.
    logging.disable(logging.CRITICAL)
    try:
        import requests

        headers = {"Accept": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if api_key is not None:
            headers["X-Api-Key"] = api_key
        with requests.Session() as session:
            # Ignore ambient proxy/netrc credentials; never follow redirects with secrets.
            session.trust_env = False
            response = session.request(
                method,
                url,
                headers=headers,
                params=params,
                json=payload,
                timeout=(5, 15),
                verify=True,
                allow_redirects=False,
            )
            if not 200 <= response.status_code < 300:
                print("远端请求未成功（响应详情已隐藏）。")
                return None
            data = response.json()
            if not isinstance(data, dict) or "error" in data:
                print("远端返回无效或错误结果（响应详情已隐藏）。")
                return None
            return data
    except Exception:
        print("远端请求失败（异常详情已隐藏）。")
        return None
    finally:
        logging.disable(previous_logging_disable)


def check_env(settings=None):
    """Missing external keys do not make the local/offline mode fail."""
    settings = read_settings() if settings is None else settings
    print("本地配置检查：只显示配置状态，不验证凭据有效性。")
    keys = (
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_BASE_URL",
        "NEWS_API_KEY",
        "THE_NEWS_API_KEY",
        "MEDIASTACK_API_KEY",
        "WHATSAPP_ACCESS_TOKEN",
        "WHATSAPP_PHONE_NUMBER_ID",
        "WHATSAPP_BUSINESS_ACCOUNT_ID",
        "WHATSAPP_VERIFY_TOKEN",
        "WHATSAPP_APP_SECRET",
        "TARGET_PHONE_NUMBERS",
        "ADMIN_API_TOKEN",
        "DATABASE_PATH",
    )
    for key in keys:
        print(f"  {key}：{'已配置' if is_configured(settings.get(key)) else '缺失'}")
    print(f"DRY_RUN：{'启用' if dry_run(settings) else '关闭'}")
    print("数据库未打开、未初始化、未写入；本地模式不要求外部密钥。")
    return True


def check_deepseek(settings, *, live=False):
    """Use read-only model metadata, not a billable chat completion."""
    if not live:
        return False
    base_url = settings.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
    if not https_url(base_url):
        print("模型检查已拒绝：BASE_URL 必须为有效 HTTPS 地址（值不显示）。")
        return False
    result = request_json(
        "GET", base_url.rstrip("/") + "/models", token=settings.get("DEEPSEEK_API_KEY", "")
    )
    ok = result is not None and isinstance(result.get("data"), list)
    print(f"模型元信息检查：{'通过' if ok else '未通过'}（未生成内容）。")
    return ok


def check_newsapi(settings, *, live=False):
    if not live:
        return False
    result = request_json(
        "GET",
        "https://newsapi.org/v2/everything",
        # Keep the key out of the URL even for this explicitly requested read.
        api_key=settings.get("NEWS_API_KEY", ""),
        params={"q": "Latin America", "pageSize": 1},
    )
    ok = result is not None and result.get("status") == "ok"
    print(f"NewsAPI 检查：{'通过' if ok else '未通过'}。")
    return ok


def check_thenewsapi(settings, *, live=False):
    if not live:
        return False
    if not is_configured(settings.get("THE_NEWS_API_KEY")):
        print("TheNewsAPI：跳过（配置缺失）。")
        return False
    result = request_json(
        "GET",
        "https://api.thenewsapi.com/v1/news/all",
        params={
            "api_token": settings.get("THE_NEWS_API_KEY", ""),
            "search": "China Latin America",
            "language": "en,es,pt",
            "limit": 3,
        },
    )
    ok = result is not None and isinstance(result.get("data"), list)
    print(f"TheNewsAPI 检查：{'通过' if ok else '未通过'}。")
    return ok


def check_gdelt(*, live=False):
    if not live:
        return False
    result = request_json(
        "GET",
        "https://api.gdeltproject.org/api/v2/doc/doc",
        params={
            "query": "Latin America China",
            "mode": "artlist",
            "maxrecords": 2,
            "format": "json",
        },
    )
    ok = result is not None and isinstance(result.get("articles"), list)
    print(f"GDELT 检查：{'通过' if ok else '未通过'}。")
    return ok


def check_whatsapp(settings, *, live=False):
    if not live:
        return False
    url = graph_url(settings.get("WHATSAPP_PHONE_NUMBER_ID", ""))
    if url is None:
        return False
    result = request_json(
        "GET",
        url,
        token=settings.get("WHATSAPP_ACCESS_TOKEN", ""),
        params={"fields": "id"},
    )
    ok = result is not None and bool(result.get("id"))
    print(f"WhatsApp 元信息检查：{'通过' if ok else '未通过'}（未发送消息）。")
    return ok


def main(argv=None):
    parser = SafeArgumentParser(description="默认离线、只读、不显示配置值的诊断工具。")
    parser.add_argument(
        "--live",
        action="store_true",
        help="显式联网查询；可能消耗配额或产生费用，不发送 WhatsApp、不写数据库。",
    )
    args = parser.parse_args(argv)
    try:
        settings = read_settings()
    except RuntimeError:
        print("本地配置读取失败（详细信息已隐藏）。")
        return 1
    check_env(settings)
    if not args.live:
        print("离线检查完成。需要联网时使用 --live；联网可能消耗配额或产生费用。")
        return 0
    print("--live 已启用：外部查询可能消耗配额或产生费用；不发送消息、不写数据库。")
    results = []
    for label, key, check in (
        ("模型", "DEEPSEEK_API_KEY", check_deepseek),
        ("NewsAPI", "NEWS_API_KEY", check_newsapi),
        ("TheNewsAPI", "THE_NEWS_API_KEY", check_thenewsapi),
        ("WhatsApp", "WHATSAPP_ACCESS_TOKEN", check_whatsapp),
    ):
        if not is_configured(settings.get(key)):
            print(f"{label}：跳过（配置缺失）。")
            continue
        results.append(check(settings, live=True))
    results.append(check_gdelt(live=True))
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
