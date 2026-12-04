"""Offline WhatsApp diagnostics; metadata and test sends are separate opt-ins."""

import re

from check_setup import (
    SafeArgumentParser,
    check_whatsapp,
    dry_run,
    graph_url,
    is_configured,
    read_settings,
    request_json,
)


def send_test(settings, *, confirmed=False):
    """No implicit sending, including when this helper is called from Python."""
    if not confirmed:
        print("发送已拒绝：需要显式 --send-test。")
        return 1
    if dry_run(settings):
        print("发送已拒绝：DRY_RUN 启用或无效；仅明确配置为 false 才允许真实发送。")
        return 1
    token = settings.get("WHATSAPP_ACCESS_TOKEN", "")
    url = graph_url(settings.get("WHATSAPP_PHONE_NUMBER_ID", ""), "/messages")
    target = str(settings.get("TARGET_PHONE_NUMBERS", "")).split(",")[0].strip()
    if url is None or not is_configured(token) or not re.fullmatch(r"\+?[0-9]{7,15}", target):
        print("发送已拒绝：认证、发送号码 ID 或首个目标号码配置缺失/无效（值不显示）。")
        return 1
    print("--send-test 已启用：将向首个配置目标真实发送一条消息，可能产生费用。")
    result = request_json(
        "POST",
        url,
        token=token,
        payload={
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": target,
            "type": "text",
            "text": {"body": "拉美资讯监测系统连接测试。"},
        },
    )
    ok = result is not None and bool(result.get("messages"))
    print(
        "测试消息已发送（标识不显示）。"
        if ok
        else "发送未确认；请在 Meta 控制台核查，勿盲目重试。自由文本需要有效会话窗口。"
    )
    return 0 if ok else 1


def main(argv=None):
    parser = SafeArgumentParser(
        description="默认离线检查；不修改 .env，不接受口令位置参数。",
    )
    parser.add_argument("--live", action="store_true", help="只读取 Meta 元信息，不发送消息。")
    parser.add_argument(
        "--send-test",
        action="store_true",
        help="单独授权真实发送一条测试消息，可能产生费用；DRY_RUN 必须为 false。",
    )
    args = parser.parse_args(argv)
    try:
        settings = read_settings()
    except RuntimeError:
        print("本地配置读取失败（详细信息已隐藏）。")
        return 1
    for key in ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID", "TARGET_PHONE_NUMBERS"):
        print(f"{key}：{'已配置' if is_configured(settings.get(key)) else '缺失'}")
    print("更换口令：在 Meta 官方控制台生成后，仅在本地编辑 .env 或安全配置环境变量。")
    print("不要通过 shell 参数传入口令；本工具不会修改配置文件。")
    # Reject a combined live/send request before even making a metadata request.
    if args.send_test and dry_run(settings):
        return send_test(settings, confirmed=True)
    if args.live and not check_whatsapp(settings, live=True):
        return 1
    if args.send_test:
        return send_test(settings, confirmed=True)
    if not args.live:
        print("离线诊断完成；--live 仅查元信息，--send-test 单独授权真实发送。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
