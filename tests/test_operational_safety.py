"""Operational tools must be offline by default; all remote success paths are mocked."""

import builtins
import importlib
import logging
import os
from pathlib import Path
import runpy
import socket
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import aiohttp
import httpx
import pytest
import requests

import check_setup
import fix_whatsapp
import submit_template


ROOT = Path(__file__).resolve().parents[1]
TOOLS = (check_setup, fix_whatsapp, submit_template)
FAKE_SECRET = "fake-token-for-unit-test-only"
FAKE_PHONE = "+15555550123"


@pytest.fixture(autouse=True)
def block_side_effects(monkeypatch):
    """Tripwires apply even if a tested path accidentally selects another client."""
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected network/database/subprocess/environment mutation")

    async def async_forbidden(*args, **kwargs):
        forbidden()

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    monkeypatch.setattr(httpx.Client, "request", forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "request", async_forbidden)
    monkeypatch.setattr(aiohttp.ClientSession, "_request", async_forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "chdir", forbidden)
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", forbidden)
    monkeypatch.setattr(dotenv, "set_key", forbidden)
    monkeypatch.setattr(Path, "write_text", forbidden)
    monkeypatch.setattr(Path, "write_bytes", forbidden)
    monkeypatch.setattr(Path, "mkdir", forbidden)
    monkeypatch.setattr(os, "mkdir", forbidden)
    real_open = builtins.open

    def read_only_open(file, mode="r", *args, **kwargs):
        if any(flag in mode for flag in ("w", "a", "x", "+")):
            forbidden()
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", read_only_open)


@pytest.fixture
def settings(monkeypatch):
    values = {
        "DRY_RUN": "false",
        "DEEPSEEK_API_KEY": FAKE_SECRET,
        "DEEPSEEK_BASE_URL": "https://model.example.com/v1",
        "NEWS_API_KEY": FAKE_SECRET,
        "THE_NEWS_API_KEY": FAKE_SECRET,
        "WHATSAPP_ACCESS_TOKEN": FAKE_SECRET,
        "WHATSAPP_PHONE_NUMBER_ID": "123456789",
        "WHATSAPP_BUSINESS_ACCOUNT_ID": "987654321",
        "TARGET_PHONE_NUMBERS": FAKE_PHONE,
        "DATABASE_PATH": "private-database-location",
    }
    for module in TOOLS:
        monkeypatch.setattr(module, "read_settings", lambda: values.copy())
    return values


@pytest.fixture
def remote(monkeypatch):
    calls = []
    response = SimpleNamespace(
        status_code=200,
        json=Mock(return_value={"id": "fake-id", "data": [], "status": "ok",
                                "messages": [{"id": "fake-message"}], "articles": [],
                                "success": True}),
    )

    def fake_request(session, method, url, **kwargs):
        assert session.trust_env is False
        assert kwargs["verify"] is True
        assert kwargs["timeout"] == (5, 15)
        assert kwargs["allow_redirects"] is False
        assert url.startswith("https://")
        calls.append((method, url, kwargs))
        # Simulate a noisy transport with secret-bearing debug logs.
        logging.getLogger("urllib3").warning(FAKE_SECRET)
        return response

    monkeypatch.setattr(requests.sessions.Session, "request", fake_request)
    return calls, response


@pytest.mark.parametrize("module", TOOLS)
def test_import_has_no_side_effects(module, monkeypatch, capsys):
    environment = dict(os.environ)
    cwd = os.getcwd()
    real_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name.split(".")[0] in {"config", "database", "openai", "whatsapp_bot"}:
            pytest.fail("Operational import must not initialize application dependencies")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.setattr(sys, "argv", ["tool", FAKE_SECRET])
    importlib.reload(module)
    assert os.getcwd() == cwd
    assert dict(os.environ) == environment
    assert not capsys.readouterr().out


@pytest.mark.parametrize("module", TOOLS)
def test_default_offline_no_writes_or_secret_logs(module, settings, capsys):
    assert module.main([]) == 0
    output = capsys.readouterr()
    combined = output.out + output.err
    for private in (FAKE_SECRET, FAKE_SECRET[:6], FAKE_SECRET[-4:], FAKE_PHONE,
                    "123456789", "987654321", settings["DEEPSEEK_BASE_URL"],
                    settings["DATABASE_PATH"]):
        assert private not in combined


def test_local_mode_without_external_keys(monkeypatch, capsys):
    monkeypatch.setattr(check_setup, "read_settings", lambda: {})
    assert check_setup.main([]) == 0
    assert "缺失" in capsys.readouterr().out


def test_template_preview_does_not_even_read_settings(monkeypatch):
    monkeypatch.setattr(submit_template, "read_settings",
                        Mock(side_effect=AssertionError("Must not read credentials")))
    assert submit_template.main([]) == 0
    assert submit_template.TEMPLATE["name"] == "latam_daily_brief"
    assert "{{1}}" in submit_template.TEMPLATE["components"][0]["text"]


@pytest.mark.parametrize("module", TOOLS)
@pytest.mark.parametrize("argv", [[FAKE_SECRET], ["--token", FAKE_SECRET],
                                ["--unrecognized=" + FAKE_SECRET]])
def test_legacy_secret_arguments_rejected_without_echo(module, argv, capsys):
    with pytest.raises(SystemExit) as error:
        module.main(argv)
    assert error.value.code == 2
    output = capsys.readouterr()
    assert FAKE_SECRET not in output.out + output.err


@pytest.mark.parametrize("value", [None, "", "true", "TRUE", "0", "no", "invalid"])
@pytest.mark.parametrize("module,args", [
    (fix_whatsapp, ["--send-test"]),
    (fix_whatsapp, ["--live", "--send-test"]),
    (submit_template, ["--submit"]),
])
def test_dry_run_blocks_write_before_any_network(module, args, value, settings):
    if value is None:
        settings.pop("DRY_RUN")
    else:
        settings["DRY_RUN"] = value
    assert module.main(args) == 1


def test_direct_helpers_require_explicit_consent(settings):
    assert fix_whatsapp.send_test(settings) == 1
    assert submit_template.submit(settings) == 1
    assert submit_template.status(settings) == 1
    for checker in (check_setup.check_deepseek, check_setup.check_newsapi,
                    check_setup.check_thenewsapi, check_setup.check_whatsapp):
        assert checker(settings) is False
    assert check_setup.check_gdelt() is False


def test_live_check_is_get_only_never_generates_or_sends(settings, remote, capsys, caplog):
    calls, _ = remote
    assert check_setup.main(["--live"]) == 0
    assert len(calls) == 5
    assert all(method == "GET" for method, _, _ in calls)
    assert any(url.endswith("/models") for _, url, _ in calls)
    news_call = next(call for call in calls if call[1].startswith("https://newsapi.org/"))
    assert news_call[2]["headers"]["X-Api-Key"] == FAKE_SECRET
    assert "apiKey" not in news_call[2]["params"]
    assert all("completions" not in url and "/messages" not in url for _, url, _ in calls)
    output = capsys.readouterr().out
    assert "可能消耗配额或产生费用" in output
    assert FAKE_SECRET not in output + caplog.text


def test_live_whatsapp_does_not_send_even_when_dry_run_off(settings, remote):
    calls, _ = remote
    assert fix_whatsapp.main(["--live"]) == 0
    assert len(calls) == 1
    assert calls[0][0] == "GET"


def test_send_requires_own_switch(settings, remote, capsys):
    calls, _ = remote
    assert fix_whatsapp.main(["--send-test"]) == 0
    assert len(calls) == 1
    method, url, kwargs = calls[0]
    assert method == "POST" and url.endswith("/messages")
    assert kwargs["json"]["to"] == FAKE_PHONE
    assert FAKE_PHONE not in capsys.readouterr().out


def test_submit_and_status_are_distinct_actions(settings, remote):
    calls, _ = remote
    assert submit_template.main(["--submit"]) == 0
    assert calls[0][0] == "POST"
    calls.clear()
    settings["DRY_RUN"] = "true"
    assert submit_template.main(["--status"]) == 0
    assert len(calls) == 1 and calls[0][0] == "GET"


def test_submit_status_mutually_exclusive():
    with pytest.raises(SystemExit) as error:
        submit_template.main(["--submit", "--status"])
    assert error.value.code == 2


@pytest.mark.parametrize("url", [
    "http://model.example.com/v1", "https://user:fake-secret@model.example.com/v1",
    "https://model.example.com/v1?api_key=fake-secret", "https://model.example.com/#secret",
    "https://model.example.com:invalid/v1", "https://", "https://model.example.com:80",
    "https://model.example.com/\nsecret", "https://model.example.com\\private",
])
def test_unsafe_https_rejected_before_network(url, settings, capsys):
    settings["DEEPSEEK_BASE_URL"] = url
    assert not check_setup.check_deepseek(settings, live=True)
    assert check_setup.request_json("GET", url, token=FAKE_SECRET) is None
    assert url not in capsys.readouterr().out


@pytest.mark.parametrize("key,value", [
    ("WHATSAPP_ACCESS_TOKEN", ""), ("WHATSAPP_PHONE_NUMBER_ID", ""),
    ("WHATSAPP_PHONE_NUMBER_ID", "123/../../messages"),
    ("WHATSAPP_ACCESS_TOKEN", FAKE_SECRET + "\nInjected: header"),
    ("TARGET_PHONE_NUMBERS", "not-a-phone"),
])
def test_invalid_send_configuration_is_blocked(key, value, settings):
    settings[key] = value
    assert fix_whatsapp.main(["--send-test"]) == 1


@pytest.mark.parametrize("key,value", [
    ("WHATSAPP_ACCESS_TOKEN", ""),
    ("WHATSAPP_BUSINESS_ACCOUNT_ID", ""),
    ("WHATSAPP_BUSINESS_ACCOUNT_ID", "123/../../subscribed_apps"),
    ("WHATSAPP_ACCESS_TOKEN", FAKE_SECRET + "\r\nInjected: header"),
])
@pytest.mark.parametrize("action", ["--submit", "--status"])
def test_template_invalid_configuration_is_blocked(key, value, action, settings):
    settings[key] = value
    assert submit_template.main([action]) == 1


@pytest.mark.parametrize("failure", ["http", "api", "json", "exception", "redirect"])
def test_request_errors_and_transport_logs_never_leak(failure, remote, capsys, caplog,
                                                     monkeypatch):
    calls, response = remote
    previous = logging.root.manager.disable
    if failure in ("http", "redirect"):
        response.status_code = 500 if failure == "http" else 302
        response.json.return_value = {"error": {"message": FAKE_SECRET}}
    elif failure == "api":
        response.json.return_value = {"error": {"message": FAKE_SECRET}}
    elif failure == "json":
        response.json.side_effect = ValueError(FAKE_SECRET)
    else:
        monkeypatch.setattr(requests.sessions.Session, "request",
                            Mock(side_effect=requests.RequestException(FAKE_SECRET)))
    assert check_setup.request_json("GET", "https://api.example.com", token=FAKE_SECRET) is None
    assert logging.root.manager.disable == previous
    output = capsys.readouterr()
    assert FAKE_SECRET not in output.out + output.err + caplog.text
    if failure in ("http", "redirect"):
        response.json.assert_not_called()
    assert len(calls) <= 1


def test_status_remote_fields_are_allowlisted(settings, remote, capsys):
    _, response = remote
    response.json.return_value = {"data": [
        {"name": FAKE_SECRET, "status": FAKE_SECRET, "language": FAKE_PHONE},
        {"name": FAKE_SECRET, "status": "APPROVED", "language": FAKE_PHONE},
        {"status": [FAKE_SECRET]},
    ]}
    assert submit_template.main(["--status"]) == 0
    output = capsys.readouterr().out
    assert "APPROVED" in output and "UNKNOWN" in output
    assert FAKE_SECRET not in output and FAKE_PHONE not in output


def test_real_settings_reader_does_not_mutate_or_write(monkeypatch):
    import dotenv

    original_env = dict(os.environ)
    monkeypatch.setattr(dotenv, "dotenv_values", Mock(return_value={"DRY_RUN": "true"}))
    # Import-only tests may reload this module; get the original function from source.
    namespace = {"__file__": str(ROOT / "check_setup.py"), "__name__": "settings_test"}
    exec(compile((ROOT / "check_setup.py").read_text(), "check_setup.py", "exec"), namespace)
    namespace["read_settings"]()
    assert dict(os.environ) == original_env
    dotenv.dotenv_values.assert_called_once_with(ROOT / ".env", interpolate=False)


@pytest.mark.parametrize("module", TOOLS)
def test_actual_main_guard_runs_offline(module, monkeypatch, settings):
    import dotenv

    monkeypatch.setattr(dotenv, "dotenv_values", Mock(return_value={}))
    monkeypatch.setattr(sys, "argv", [module.__name__ + ".py"])
    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(ROOT / (module.__name__ + ".py")), run_name="__main__")
    assert error.value.code == 0


def test_configuration_read_failure_is_redacted(monkeypatch, capsys):
    import dotenv

    namespace = {"__file__": str(ROOT / "check_setup.py"), "__name__": "settings_test"}
    exec(compile((ROOT / "check_setup.py").read_text(), "check_setup.py", "exec"), namespace)
    monkeypatch.setattr(dotenv, "dotenv_values", Mock(side_effect=ValueError(FAKE_SECRET)))
    previous = logging.root.manager.disable
    assert namespace["main"]([]) == 1
    assert logging.root.manager.disable == previous
    assert FAKE_SECRET not in capsys.readouterr().out


def shell_namespace(monkeypatch, settings, subscribe=False, tunnel=False):
    """Run the actual embedded Python, with both process and transport mocked."""
    script = (ROOT / "start-tunnel.sh").read_text()
    source = script.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    monkeypatch.setattr(sys, "argv", ["-", str(ROOT), str(int(subscribe)), str(int(tunnel))])
    namespace = {"__name__": "shell_test"}
    exec(compile(source, "start-tunnel.sh", "exec"), namespace)
    return namespace


@pytest.mark.parametrize("subscribe,tunnel", [(True, False), (False, True), (True, True)])
@pytest.mark.parametrize("value", [None, "", "true", "invalid"])
def test_shell_dry_run_blocks_subscription_and_tunnel(monkeypatch, settings,
                                                     subscribe, tunnel, value):
    if value is None:
        settings.pop("DRY_RUN")
    else:
        settings["DRY_RUN"] = value
    namespace = shell_namespace(monkeypatch, settings, subscribe, tunnel)
    assert namespace["main"]() == 1


def test_shell_subscribe_only_does_not_start_tunnel(monkeypatch, settings, remote, capsys):
    calls, _ = remote
    namespace = shell_namespace(monkeypatch, settings, subscribe=True)
    assert namespace["main"]() == 0
    assert len(calls) == 1 and calls[0][0] == "POST"
    assert calls[0][1].endswith("/subscribed_apps")
    assert FAKE_SECRET not in capsys.readouterr().out


def test_shell_tunnel_only_does_not_subscribe(monkeypatch, settings, remote):
    calls, _ = remote
    namespace = shell_namespace(monkeypatch, settings, tunnel=True)
    monkeypatch.setattr(namespace["shutil"], "which", Mock(return_value="/mock/cloudflared"))
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(subprocess, "run", run)
    assert namespace["main"]() == 0
    assert not calls
    argv = run.call_args.args[0]
    assert argv == ["/mock/cloudflared", "tunnel", "--url", "http://127.0.0.1:8000",
                    "--no-autoupdate"]
    assert FAKE_SECRET not in repr(run.call_args)
    assert run.call_args.kwargs["stdout"] == subprocess.DEVNULL
    assert run.call_args.kwargs["stderr"] == subprocess.DEVNULL


def test_shell_missing_tool_does_not_install_or_subscribe(monkeypatch, settings):
    namespace = shell_namespace(monkeypatch, settings, subscribe=True, tunnel=True)
    monkeypatch.setattr(namespace["shutil"], "which", Mock(return_value=None))
    assert namespace["main"]() == 1


@pytest.mark.parametrize("key,value", [
    ("WHATSAPP_ACCESS_TOKEN", ""),
    ("WHATSAPP_BUSINESS_ACCOUNT_ID", ""),
    ("WHATSAPP_BUSINESS_ACCOUNT_ID", "123/../../messages"),
    ("WHATSAPP_ACCESS_TOKEN", FAKE_SECRET + "\nInjected: header"),
])
def test_shell_invalid_configuration_is_blocked(key, value, monkeypatch, settings):
    settings[key] = value
    namespace = shell_namespace(monkeypatch, settings, subscribe=True)
    assert namespace["main"]() == 1


def test_shell_error_response_is_hidden(monkeypatch, settings, remote, capsys):
    _, response = remote
    response.json.return_value = {"error": {"message": FAKE_SECRET}}
    namespace = shell_namespace(monkeypatch, settings, subscribe=True)
    assert namespace["main"]() == 1
    assert FAKE_SECRET not in capsys.readouterr().out


@pytest.mark.parametrize("args,expected", [([], 0), (["--help"], 0), ([FAKE_SECRET], 2),
                                        (["--token", FAKE_SECRET], 2)])
def test_real_shell_default_and_argument_parser_are_local(args, expected, monkeypatch):
    """Run only known offline shell paths; no .env, Python child or tool may be read."""
    # The fixture blocks process creation; bypass it solely for this local bash parser.
    with monkeypatch.context() as context:
        context.setattr(subprocess, "Popen", _LOCAL_POPEN)
        result = _LOCAL_RUN(["bash", str(ROOT / "start-tunnel.sh"), *args],
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == expected
    assert FAKE_SECRET not in result.stdout + result.stderr
    assert "curl错误" not in result.stdout


def test_shell_syntax_and_no_unsafe_legacy_commands(monkeypatch):
    script = (ROOT / "start-tunnel.sh").read_text()
    with monkeypatch.context() as context:
        context.setattr(subprocess, "Popen", _LOCAL_POPEN)
        result = _LOCAL_RUN(["bash", "-n", str(ROOT / "start-tunnel.sh")],
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 0
    for unsafe in ("\nsource ", "\nmkdir ", "RESP=$(curl", "brew ", "apt-get ", "tunnel.log",
                   "tunnel_url.txt"):
        assert unsafe not in script


# Capture before the autouse fixture patches subprocess.run/Popen. No remote execution.
_LOCAL_RUN = subprocess.run
_LOCAL_POPEN = subprocess.Popen
