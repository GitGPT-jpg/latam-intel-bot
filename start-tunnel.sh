#!/bin/bash
set -euo pipefail
# Do not inherit shell tracing: expanded credentials must never be logged.
set +x

usage() {
    printf '%s\n' \
        '默认仅展示本地说明，不读密钥、不联网、不创建日志/PID/目录。' \
        '本地检查：bash -n start-tunnel.sh；python check_setup.py' \
        '本地服务检查：curl --max-time 5 http://127.0.0.1:8000/health' \
        '--subscribe：显式授权真实 WABA 订阅（DRY_RUN 必须为 false）。' \
        '--tunnel：显式启动已安装的 cloudflared 公网隧道（DRY_RUN 必须为 false）。' \
        '不安装工具，不接受 token 参数，不修改 .env；仅在本地安全编辑配置。' \
        '隧道以前台方式运行，Ctrl-C 停止；不输出隧道原始日志或写入 URL 文件。'
}

SUBSCRIBE=0
TUNNEL=0
for argument in "$@"; do
    case "$argument" in
        --subscribe) SUBSCRIBE=1 ;;
        --tunnel) TUNNEL=1 ;;
        --help|-h) usage; exit 0 ;;
        *) printf '%s\n' '参数无效；使用 --help。不要在参数中传入密钥。' >&2; exit 2 ;;
    esac
done

if [[ "$SUBSCRIBE" == 0 && "$TUNNEL" == 0 ]]; then
    usage
    exit 0
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$SCRIPT_DIR/.venv/bin/python"
if [[ ! -x "$PYTHON" ]]; then
    PYTHON="$(command -v python3 || true)"
fi
if [[ -z "$PYTHON" ]]; then
    printf '%s\n' '操作已拒绝：需要已安装的项目 Python 环境。' >&2
    exit 1
fi

# Credentials are read inside Python, not passed through argv or curl headers.
# Never source .env: dotenv content is data, not shell code.
exec "$PYTHON" - "$SCRIPT_DIR" "$SUBSCRIBE" "$TUNNEL" <<'PY'
import shutil
import subprocess
import sys

sys.path.insert(0, sys.argv[1])
from check_setup import dry_run, graph_url, is_configured, read_settings, request_json


def main():
    subscribe, tunnel = sys.argv[2] == "1", sys.argv[3] == "1"
    settings = read_settings()
    if dry_run(settings):
        print("操作已拒绝：DRY_RUN 启用或无效；真实订阅/隧道要求明确配置为 false。")
        return 1
    url = None
    if subscribe:
        url = graph_url(settings.get("WHATSAPP_BUSINESS_ACCOUNT_ID", ""), "/subscribed_apps")
        if url is None or not is_configured(settings.get("WHATSAPP_ACCESS_TOKEN")):
            print("订阅已拒绝：WABA 或认证配置缺失/无效（值不显示）。")
            return 1
    executable = shutil.which("cloudflared") if tunnel else None
    if tunnel and executable is None:
        print("隧道已拒绝：cloudflared 未安装；本脚本不会安装任何系统工具。")
        return 1
    # Validate both requested actions before performing either.
    if subscribe:
        print("--subscribe 已启用：将真实修改 WABA 应用订阅。")
        data = request_json(
            "POST", url, token=settings["WHATSAPP_ACCESS_TOKEN"],
            payload={"subscribed_fields": ["messages"]},
        )
        if data is None or data.get("success") is not True:
            print("订阅未确认；请在官方控制台核查（响应详情已隐藏）。")
            return 1
        print("WABA 订阅已确认（响应详情不显示）。")
    if tunnel:
        print("--tunnel 已启用：将把本地 8000 端口暴露到公网；Ctrl-C 停止。", flush=True)
        # Foreground only. No directories, PID files, raw tool output or URL files.
        result = subprocess.run(
            [executable, "tunnel", "--url", "http://127.0.0.1:8000", "--no-autoupdate"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode != 0:
            print("隧道进程未正常退出（工具详情已隐藏）。")
            return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("操作已停止。")
        raise SystemExit(130) from None
    except Exception:
        print("操作失败（详细信息已隐藏）。")
        raise SystemExit(1) from None
PY
