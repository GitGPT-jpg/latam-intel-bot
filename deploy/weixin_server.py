"""Install the Weixin reader in its own clone on the publisher's Linux server."""

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / "data" / "weixin-server"
PYTHON = PRIVATE / "venv" / "bin" / "python"
SOURCE = PRIVATE / "report-path"
UNIT = "latam-weixin.service"


def find_source(explicit, local_api=None):
    if (ROOT / ".env").exists():
        raise SystemExit("请在单独的新目录部署微信，原项目目录和 .env 保持不变。")
    if local_api is not None:
        if not 1 <= local_api <= 65535:
            raise SystemExit("本机日报 API 的端口应为 1 至 65535。")
        return f"local-api:{local_api}"
    if explicit:
        paths = [Path(explicit).expanduser()]
    elif SOURCE.exists():
        saved = SOURCE.read_text().strip()
        if saved.startswith("local-api:"):
            return saved
        paths = [Path(saved)]
    else:
        roots = [Path("/opt/latam-intel-bot"), Path.home() / "latam-intel-bot"]
        if shutil.which("systemctl"):
            result = subprocess.run(
                ["systemctl", "show", "latam-bot.service", "-p", "WorkingDirectory", "--value"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            directory = result.stdout.strip()
            if result.returncode == 0 and directory.startswith("/"):
                roots.append(Path(directory))
        paths = [root / "data" / "latam_intel.db" for root in roots]
    matches = {p.resolve() for p in paths if p.is_file()}
    if len(matches) != 1:
        raise SystemExit("没有唯一的原日报库，请用 prepare --db /完整路径/latam_intel.db 指定。")
    db = matches.pop()
    if db.is_relative_to(ROOT):
        raise SystemExit("请在单独的新目录部署微信，原项目目录和 .env 保持不变。")
    if any(c in str(db) for c in "\r\n"):
        raise SystemExit("数据库路径含换行符。")
    return db


def environment(db):
    # Never load the original service's tokens, scheduler, administrator or LLM settings.
    env = {
        k: v
        for k, v in os.environ.items()
        if k in {"PATH", "HOME", "LANG", "LC_ALL", "TERM", "SSL_CERT_FILE", "SSL_CERT_DIR"}
        or k.lower() in {"https_proxy", "http_proxy", "no_proxy"}
    }
    port = ""
    if str(db).startswith("local-api:"):
        port = str(db).partition(":")[2]
        if not re.fullmatch("[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
            raise SystemExit("已保存的本机日报端口无效。")
    return dict(
        env,
        PYTHON_DOTENV_DISABLED="1",
        PYTHONUTF8="1",
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        WEIXIN_STATE_DIR=str(PRIVATE / "readers"),
        DATABASE_PATH="" if port else str(db),
        WEIXIN_LOCAL_API_PORT=port,
        SCHEDULER_ENABLED="false",
        WEIXIN_ENABLED="true",
        DRY_RUN="false",
        WEIXIN_AI_DAILY_LIMIT="0",
        TIMEZONE="Asia/Shanghai",
    )


def prepare(db):
    if SOURCE.exists() and SOURCE.read_text().strip() != str(db):
        raise SystemExit("该目录已绑定其他日报库，不会切换数据源。")
    if PRIVATE.parent.is_symlink():
        raise SystemExit("微信数据目录不能是软链接。")
    PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (
        (PRIVATE / "venv").is_symlink()
        or PRIVATE.is_symlink()
        or SOURCE.is_symlink()
        or PRIVATE.stat().st_mode & 0o077
    ):
        raise SystemExit("微信运行目录应是权限 0700 的独立目录。")
    if not PYTHON.exists():
        subprocess.run([sys.executable, "-m", "venv", str(PRIVATE / "venv")], check=True)
    subprocess.run(
        [
            str(PYTHON),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "-q",
            "-r",
            str(ROOT / "requirements-weixin.txt"),
        ],
        cwd=ROOT,
        check=True,
    )
    subprocess.run(
        [str(PYTHON), "-m", "weixin", "check", "--database"],
        cwd=ROOT,
        env=environment(db),
        check=True,
    )
    if not SOURCE.exists():
        with SOURCE.open("x") as out:
            out.write(str(db) + "\n")
    print("微信独立环境已准备。未修改原项目，未绑定或启动服务。", flush=True)


def service_text():
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(ROOT)):
        raise SystemExit("安装系统服务时请使用不含空格、特殊字符的英文目录。")
    return f"""[Unit]
Description=Latam Weixin reader
After=network-online.target

[Service]
Type=simple
WorkingDirectory={ROOT}
ExecStart={PYTHON} {ROOT}/deploy/weixin_server.py run
Restart=on-failure
RestartSec=15
UMask=0077
NoNewPrivileges=yes

[Install]
WantedBy={"multi-user.target" if os.geteuid() == 0 else "default.target"}
"""


def manage(enable):
    system = os.geteuid() == 0
    folder = Path("/etc/systemd/system") if system else Path.home() / ".config/systemd/user"
    path = folder / UNIT
    ctl = ["systemctl"] if system else ["systemctl", "--user"]
    content = service_text()
    if path.is_symlink() or (path.exists() and path.read_text() != content):
        raise SystemExit("已有不同的同名服务，未操作。")
    if enable:
        if not path.exists():
            check = subprocess.run(
                [*ctl, "show", UNIT, "-p", "LoadState", "--value"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if check.stdout.strip() != "not-found":
                raise SystemExit("无法确认 systemd 可用且无同名服务，未安装。可用 run 前台试用。")
            folder.mkdir(parents=True, exist_ok=True)
            with path.open("x") as out:
                out.write(content)
            path.chmod(0o644)
        subprocess.run([*ctl, "daemon-reload"], check=True)
        subprocess.run([*ctl, "enable", "--now", UNIT], check=True)
        subprocess.run([*ctl, "is-active", UNIT], check=True)
        if not system:
            print("已启用用户服务，退出登录后持续运行需要该用户启用 linger。")
    elif path.exists():
        subprocess.run([*ctl, "disable", "--now", UNIT], check=True)


def main():
    if sys.version_info < (3, 10) or not sys.platform.startswith("linux"):
        raise SystemExit("需在原 Linux 服务器使用 Python 3.10 或更高版本。")
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="拉美日报 · 独立微信服务")
    actions = parser.add_subparsers(dest="action", required=True)
    setup = actions.add_parser("prepare", help="安装独立环境，只读检查日报库，测试微信连通性")
    source = setup.add_mutually_exclusive_group()
    source.add_argument("--db", help="原服务器的日报 SQLite 文件路径")
    source.add_argument(
        "--local-api", type=int, metavar="PORT", help="通过原机 127.0.0.1 的日报接口读取"
    )
    for name in ("check", "list", "run", "enable", "disable"):
        actions.add_parser(name)
    bind = actions.add_parser("bind", help="在可信交互终端内扫码")
    bind.add_argument("alias")
    bind.add_argument("--self", action="store_true")
    revoke = actions.add_parser("revoke")
    revoke.add_argument("alias")
    revoke.add_argument("--confirm", action="store_true", required=True)
    args = parser.parse_args()
    if args.action == "disable":
        return manage(False)
    if os.geteuid() == 0 and (ROOT.stat().st_uid != 0 or ROOT.stat().st_mode & 0o022):
        raise SystemExit("请使用独立目录的所有者执行，并关闭目录的组写入和公共写入权限。")
    if args.action == "prepare":
        prepare(find_source(args.db, args.local_api))
    if not SOURCE.is_file() or not PYTHON.is_file():
        raise SystemExit("请先运行 prepare。")
    db = SOURCE.read_text().strip()
    if args.action == "enable":
        subprocess.run(
            [str(PYTHON), "-m", "weixin", "check", "--database"],
            cwd=ROOT,
            env=environment(db),
            check=True,
        )
        return manage(True)
    command = [args.action]
    if args.action == "prepare":
        command = ["check", "--network"]
    elif args.action == "check":
        command.extend(["--database", "--network"])
    elif args.action == "run":
        command = ["worker", "--live", "--watch-reports"]
    elif args.action == "bind":
        command.extend([args.alias, "--live"])
        if args.self:
            command.append("--self")
    elif args.action == "revoke":
        command.extend([args.alias, "--confirm"])
    os.chdir(ROOT)
    os.execve(PYTHON, [str(PYTHON), "-m", "weixin", *command], environment(db))


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        if exc.cmd[1:4] == ["-m", "weixin", "check"]:
            sys.exit("日报来源检查未通过，未启动服务。")
        sys.exit(f"部署步骤未完成（退出码 {exc.returncode}），请检查上方报错。")
    except (OSError, subprocess.SubprocessError) as exc:
        sys.exit(f"部署步骤未完成（{type(exc).__name__}），请检查上方报错和目录权限。")
