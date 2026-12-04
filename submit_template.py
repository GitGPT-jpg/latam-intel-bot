"""
提交 latam_daily_brief 消息模板到 Meta 审批。

模板格式：
  📰 拉美资讯日报 · {{1}}

  {{2}}

  ─────────────────
  回复"日报"获取完整版 | 回复任意问题进行智能查询

默认仅预览。--submit 显式提交，--status 显式查询；DRY_RUN 禁止提交。
"""

import json

from check_setup import (
    SafeArgumentParser,
    dry_run,
    graph_url,
    is_configured,
    read_settings,
    request_json,
)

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


def template_endpoint(settings):
    if not is_configured(settings.get("WHATSAPP_ACCESS_TOKEN")):
        print("认证配置缺失（值不显示）。")
        return None
    return graph_url(settings.get("WHATSAPP_BUSINESS_ACCOUNT_ID", ""), "/message_templates")


def submit(settings=None, *, confirmed=False):
    if not confirmed:
        print("提交已拒绝：需要显式 --submit。")
        return 1
    settings = read_settings() if settings is None else settings
    if dry_run(settings):
        print("提交已拒绝：DRY_RUN 启用或无效；仅明确配置为 false 才允许真实提交。")
        return 1
    url = template_endpoint(settings)
    if url is None:
        return 1
    print("--submit 已启用：将真实提交模板到 Meta 审批，可能产生费用。")
    data = request_json(
        "POST",
        url,
        token=settings["WHATSAPP_ACCESS_TOKEN"],
        payload=TEMPLATE,
    )
    if data is not None and data.get("id"):
        print("模板提交成功（标识不显示）；稍后使用 --status 查询审批状态。")
        return 0
    print("提交未确认；请先使用 --status 或官方控制台核查，勿盲目重复提交。")
    return 1


def status(settings=None, *, live=False):
    if not live:
        print("查询已拒绝：需要显式 --status。")
        return 1
    settings = read_settings() if settings is None else settings
    url = template_endpoint(settings)
    if url is None:
        return 1
    print("--status 已启用：只读查询，不提交模板。")
    data = request_json(
        "GET",
        url,
        token=settings["WHATSAPP_ACCESS_TOKEN"],
        params={"limit": 20},
    )
    if data is None or not isinstance(data.get("data"), list):
        print("状态查询失败（响应详情已隐藏）。")
        return 1
    templates = data["data"]
    print(f"本页模板数量：{len(templates)}（最多 20 条，不自动翻页）。")
    allowed = ("APPROVED", "PENDING", "REJECTED", "PAUSED", "DISABLED")
    for index, template in enumerate(templates, 1):
        value = template.get("status") if isinstance(template, dict) else None
        safe_status = value if isinstance(value, str) and value in allowed else "UNKNOWN"
        # Remote names, IDs, language values and error messages are untrusted.
        print(f"  模板 {index}：{safe_status}")
    return 0


def main(argv=None):
    parser = SafeArgumentParser(description="默认仅输出安全模板预览，不读取凭据、不联网。")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--submit", action="store_true", help="显式提交；DRY_RUN 必须为 false。")
    group.add_argument("--status", action="store_true", help="显式只读状态查询。")
    args = parser.parse_args(argv)
    if not args.submit and not args.status:
        print(json.dumps(TEMPLATE, ensure_ascii=False, indent=2))
        print("仅预览，未读取凭据、未联网。--submit 提交，--status 查询；提交尊重 DRY_RUN。")
        return 0
    try:
        settings = read_settings()
    except RuntimeError:
        print("本地配置读取失败（详细信息已隐藏）。")
        return 1
    return submit(settings, confirmed=True) if args.submit else status(settings, live=True)


if __name__ == "__main__":
    raise SystemExit(main())
