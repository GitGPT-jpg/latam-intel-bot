"""Boundary tests for `submit_template.py` covering the dry-run / token
guard / routing logic of `submit` and `status`, plus `main` CLI dispatch.

All `check_setup` helpers are imported into `submit_template` at load time,
so patches target `submit_template.<helper>` rather than `check_setup.<helper>`.
"""

from unittest.mock import patch

import pytest

import submit_template


# ---------------------------------------------------------------------------
# `template_endpoint`
# ---------------------------------------------------------------------------

def test_template_endpoint_missing_token_returns_none(capsys):
    with patch("submit_template.is_configured", return_value=False), \
         patch("submit_template.graph_url", return_value="/graph/api"):
        out = submit_template.template_endpoint({"WHATSAPP_ACCESS_TOKEN": ""})
    assert out is None
    assert "认证配置缺失" in capsys.readouterr().out


def test_template_endpoint_with_token_returns_graph_url(capsys):
    with patch("submit_template.is_configured", return_value=True), \
         patch("submit_template.graph_url", return_value="/graph/api/message_templates"):
        out = submit_template.template_endpoint({"WHATSAPP_ACCESS_TOKEN": "tok"})
    assert out == "/graph/api/message_templates"


# ---------------------------------------------------------------------------
# `submit`
# ---------------------------------------------------------------------------

def test_submit_rejected_without_confirm():
    assert submit_template.submit(confirmed=False) == 1
    # rejection path is silent aside from the return code


def test_submit_dry_run_blocks(capsys):
    with patch("submit_template.dry_run", return_value=True), \
         patch("submit_template.is_configured", return_value=True), \
         patch("submit_template.graph_url", return_value="/x"):
        assert submit_template.submit(confirmed=True) == 1
    assert "DRY_RUN" in capsys.readouterr().out


def test_submit_success_returns_zero(capsys):
    fake_resp = {"id": "tpl_1"}
    with patch("submit_template.request_json", return_value=fake_resp), \
         patch("submit_template.is_configured", return_value=True), \
         patch("submit_template.graph_url", return_value="/x"), \
         patch("submit_template.dry_run", return_value=False), \
         patch("submit_template.read_settings", return_value={
             "WHATSAPP_ACCESS_TOKEN": "tok", "WHATSAPP_BUSINESS_ACCOUNT_ID": "acc"
         }):
        assert submit_template.submit(confirmed=True) == 0
    assert "模板提交成功" in capsys.readouterr().out


def test_submit_failure_returns_one(capsys):
    with patch("submit_template.request_json", return_value=None), \
         patch("submit_template.is_configured", return_value=True), \
         patch("submit_template.graph_url", return_value="/x"), \
         patch("submit_template.dry_run", return_value=False), \
         patch("submit_template.read_settings", return_value={
             "WHATSAPP_ACCESS_TOKEN": "tok", "WHATSAPP_BUSINESS_ACCOUNT_ID": "acc"
         }):
        assert submit_template.submit(confirmed=True) == 1
    assert "提交未确认" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# `status`
# ---------------------------------------------------------------------------

def test_status_rejected_without_live(capsys):
    assert submit_template.status(live=False) == 1
    assert "查询已拒绝" in capsys.readouterr().out


def test_status_missing_token_returns_one(capsys):
    with patch("submit_template.is_configured", return_value=False), \
         patch("submit_template.graph_url", return_value="/x"):
        assert submit_template.status(live=True) == 1
    assert "认证配置缺失" in capsys.readouterr().out


def test_status_ok_list_prints_counts(capsys):
    templates = [{"status": "APPROVED"}, {"status": "PENDING"}]
    settings = {"WHATSAPP_ACCESS_TOKEN": "tok", "WHATSAPP_BUSINESS_ACCOUNT_ID": "acc"}
    with patch("submit_template.request_json", return_value={"data": templates}), \
         patch("submit_template.is_configured", return_value=True), \
         patch("submit_template.graph_url", return_value="/x"):
        assert submit_template.status(live=True, settings=settings) == 0
    assert "本页模板数量：2" in capsys.readouterr().out


def test_status_non_list_data_returns_one(capsys):
    settings = {"WHATSAPP_ACCESS_TOKEN": "tok", "WHATSAPP_BUSINESS_ACCOUNT_ID": "acc"}
    with patch("submit_template.request_json", return_value={"data": None}), \
         patch("submit_template.is_configured", return_value=True), \
         patch("submit_template.graph_url", return_value="/x"):
        assert submit_template.status(live=True, settings=settings) == 1
    assert "状态查询失败" in capsys.readouterr().out


def test_status_unknown_status_falls_back_to_unknown(capsys):
    # statuses not in the allow-list render as "UNKNOWN"
    templates = [{"status": "weird"}]
    settings = {"WHATSAPP_ACCESS_TOKEN": "tok", "WHATSAPP_BUSINESS_ACCOUNT_ID": "acc"}
    with patch("submit_template.request_json", return_value={"data": templates}), \
         patch("submit_template.is_configured", return_value=True), \
         patch("submit_template.graph_url", return_value="/x"):
        assert submit_template.status(live=True, settings=settings) == 0
    assert "UNKNOWN" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# `main` CLI dispatch
# ---------------------------------------------------------------------------

def test_main_default_prints_template_and_does_not_touch_credentials(capsys):
    out = submit_template.main([])
    assert out == 0
    captured = capsys.readouterr()
    # TEMPLATE JSON is printed (pretty, ensure_ascii=False); config keys prove
    # no credential was read; hint line proves preview-only semantics.
    assert '"name": "latam_daily_brief"' in captured.out
    assert "仅预览，未读取凭据、未联网" in captured.out


def test_main_status_flag_routes_to_status_or_fails_on_credential(capsys):
    # --status alone exits through status(); with no WhatsApp token configured
    # the missing-token branch fires and returns 1 (does not print success).
    assert submit_template.main(["--status"]) == 1
    assert "认证配置缺失" in capsys.readouterr().out


def test_main_invalid_arg_raises_usage():
    # argparse errors on unknown flags and exits so untrusted process args stay safe
    with pytest.raises(SystemExit):
        submit_template.main(["--bogus"])


def test_main_submit_dispatch_validates_settings_readable(capsys):
    fake_resp = {"id": "tpl_1"}
    with patch("submit_template.read_settings", return_value={
        "WHATSAPP_ACCESS_TOKEN": "tok", "WHATSAPP_BUSINESS_ACCOUNT_ID": "acc"
    }), patch("submit_template.request_json", return_value=fake_resp), \
        patch("submit_template.is_configured", return_value=True), \
        patch("submit_template.graph_url", return_value="/x"), \
        patch("submit_template.dry_run", return_value=False):
        assert submit_template.main(["--submit"]) == 0
    assert "模板提交成功" in capsys.readouterr().out


def test_main_status_dispatch_calls_status(capsys):
    with patch("submit_template.read_settings", return_value={
        "WHATSAPP_ACCESS_TOKEN": "tok", "WHATSAPP_BUSINESS_ACCOUNT_ID": "acc"
    }), patch("submit_template.request_json", return_value={"data": [{"status": "APPROVED"}]}), \
        patch("submit_template.is_configured", return_value=True), \
        patch("submit_template.graph_url", return_value="/x"), \
        patch("submit_template.dry_run", return_value=False):
        assert submit_template.main(["--status"]) == 0
    assert "本页模板数量：1" in capsys.readouterr().out


def test_main_config_read_exception_returns_one(capsys):
    # read_settings() raises -> RuntimeError caught in main()
    with patch("submit_template.read_settings", side_effect=RuntimeError("boom")):
        code = submit_template.main(["--submit"])
    assert code == 1
    assert "本地配置读取失败（详细信息已隐藏）" in capsys.readouterr().out