"""Preflight and isolation tests. Never invoke systemd, pip or a network service."""

import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from deploy import weixin_server as server


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    new = tmp_path / "latam-weixin"
    new.mkdir(mode=0o700)
    monkeypatch.setattr(server, "ROOT", new)
    monkeypatch.setattr(server, "PRIVATE", new / "data" / "weixin-server")
    monkeypatch.setattr(server, "PYTHON", server.PRIVATE / "venv" / "bin" / "python")
    monkeypatch.setattr(server, "SOURCE", server.PRIVATE / "report-path")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(server.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(server.shutil, "which", lambda _: None)
    monkeypatch.setattr(server.subprocess, "run", Mock(side_effect=AssertionError))
    return new


def test_setup_does_not_reuse_the_publisher_environment(checkout, monkeypatch):
    for name in (
        "WHATSAPP_ACCESS_TOKEN",
        "ADMIN_API_TOKEN",
        "DEEPSEEK_API_KEY",
        "TARGET_PHONE_NUMBERS",
    ):
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("SCHEDULER_ENABLED", "true")
    env = server.environment(checkout.parent / "publisher.db")
    assert "secret" not in env.values()
    assert env["SCHEDULER_ENABLED"] == "false" and env["PYTHON_DOTENV_DISABLED"] == "1"
    assert env["WEIXIN_AI_DAILY_LIMIT"] == "0"
    assert Path(env["WEIXIN_STATE_DIR"]).is_relative_to(checkout)


def test_no_missing_inside_or_ambiguous_database(checkout, monkeypatch):
    pub = checkout.parent / "latam-intel-bot/data/latam_intel.db"
    with pytest.raises(SystemExit):
        server.find_source(pub)
    assert not pub.exists()
    pub.parent.mkdir(parents=True)
    pub.touch()
    other = checkout.parent / "second"
    (other / "data").mkdir(parents=True)
    (other / "data/latam_intel.db").touch()
    monkeypatch.setattr(server.shutil, "which", lambda _: "systemctl")
    monkeypatch.setattr(
        server.subprocess, "run", Mock(return_value=subprocess.CompletedProcess([], 0, str(other)))
    )
    with pytest.raises(SystemExit, match="唯一"):
        server.find_source(None)
    assert server.find_source(pub) == pub
    inside = checkout / "db"
    inside.touch()
    with pytest.raises(SystemExit, match="单独"):
        server.find_source(inside)
    (checkout / ".env").touch()
    with pytest.raises(SystemExit, match="单独"):
        server.find_source(pub)


def test_service_manager_only_touches_separate_unit(checkout, monkeypatch):
    fake = Mock(return_value=subprocess.CompletedProcess([], 0, "not-found"))
    monkeypatch.setattr(server.subprocess, "run", fake)
    server.manage(True)
    service = checkout.parent / ".config/systemd/user/latam-weixin.service"
    body = service.read_text()
    assert "weixin_server.py run" in body and "uvicorn" not in body
    assert "latam-bot.service" not in body and "NoNewPrivileges=yes" in body
    server.manage(False)
    assert fake.call_args.args[0] == [
        "systemctl",
        "--user",
        "disable",
        "--now",
        "latam-weixin.service",
    ]
    service.write_text("unrelated existing service")
    fake.reset_mock()
    for enable in (True, False):
        with pytest.raises(SystemExit, match="同名"):
            server.manage(enable)
    fake.assert_not_called()
    assert service.read_text() == "unrelated existing service"


def test_do_not_switch_existing_source(checkout):
    server.PRIVATE.mkdir(parents=True, mode=0o700)
    server.SOURCE.write_text("original.db")
    with pytest.raises(SystemExit, match="不会切换"):
        server.prepare(checkout.parent / "another.db")
    assert server.SOURCE.read_text() == "original.db"
