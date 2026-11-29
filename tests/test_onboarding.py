"""The guided setup's public-link step, the tunnel helpers and the start-at-login files, with fakes."""

import argparse
import io
import json
import os
import plistlib
import subprocess
from pathlib import Path

import pytest

from handsfri import onboarding, service, tunnel
from handsfri.config import HOME_ENV, ConfigError, Tunnel
from handsfri.onboarding import Prompter, choose_public_link, ensure_claude_login

HOST = "laptop.tail1234.ts.net"


def args(**overrides):
    values = {"tunnel": None, "public_url": None, "port": 8765}
    return argparse.Namespace(**{**values, **overrides})


def answers(*replies):
    queue = list(replies)
    return Prompter(False, read=lambda prompt: queue.pop(0))


class FakeTailscale:
    """Records what setup asked Tailscale to do."""

    def __init__(self, monkeypatch, *, installed=True, running=True, port_443=None, funnel_fails=0):
        self.installed, self.running, self.port_443 = installed, running, port_443
        self.calls: list[str] = []
        self.funnel_fails = funnel_fails
        monkeypatch.setattr(onboarding, "tailscale_cli", lambda: "tailscale" if self.installed else None)
        monkeypatch.setattr(
            onboarding, "tailscale_status", lambda cli: {"BackendState": "Running" if self.running else "NeedsLogin"}
        )
        monkeypatch.setattr(onboarding, "tailscale_host", lambda cli: HOST)
        monkeypatch.setattr(onboarding, "port_443_target", lambda cli: self.port_443)
        monkeypatch.setattr(onboarding, "install_tailscale", self.install)
        monkeypatch.setattr(onboarding, "tailscale_login", lambda cli: self.calls.append("login"))
        monkeypatch.setattr(onboarding, "enable_funnel", self.funnel)

    def install(self, wait):
        self.calls.append("install")
        self.installed = True

    def funnel(self, cli, port):
        self.calls.append(f"funnel:{port}")
        if self.funnel_fails:
            self.funnel_fails -= 1
            raise ConfigError("not enabled")


def test_existing_tailscale_is_used_and_said_so(monkeypatch, capsys):
    fake = FakeTailscale(monkeypatch)
    assert choose_public_link(args(), answers()) == (Tunnel.TAILSCALE, f"https://{HOST}/mcp")
    assert f"Using your existing Tailscale: {HOST}" in capsys.readouterr().out
    assert fake.calls == ["funnel:8765"]


def test_missing_tailscale_is_installed_after_a_yes_then_signed_in(monkeypatch, capsys):
    fake = FakeTailscale(monkeypatch, installed=False, running=False)
    assert choose_public_link(args(), answers("")) == (Tunnel.TAILSCALE, f"https://{HOST}/mcp")
    assert fake.calls == ["install", "login", "funnel:8765"]
    out = capsys.readouterr().out
    assert "uses Tailscale (free)" in out and "create a free account" in out


def test_declining_tailscale_offers_ngrok_or_own_address(monkeypatch):
    fake = FakeTailscale(monkeypatch, installed=False)
    link = choose_public_link(args(), answers("n", "1", "my-bridge.ngrok-free.app"))
    assert link == (Tunnel.NGROK, "https://my-bridge.ngrok-free.app/mcp")
    assert fake.calls == []


def test_port_443_used_by_another_app_is_replaced_and_reported(monkeypatch, capsys):
    fake = FakeTailscale(monkeypatch, port_443="http://127.0.0.1:3000")
    assert choose_public_link(args(), answers())[0] is Tunnel.TAILSCALE
    assert fake.calls == ["funnel:8765"]
    assert "went to http://127.0.0.1:3000" in capsys.readouterr().out


def test_our_own_port_443_mapping_needs_no_question(monkeypatch):
    FakeTailscale(monkeypatch, port_443="http://127.0.0.1:8765")
    assert choose_public_link(args(), answers())[0] is Tunnel.TAILSCALE


def test_funnel_is_retried_once_after_enabling_it_in_the_browser(monkeypatch):
    fake = FakeTailscale(monkeypatch, funnel_fails=1)
    choose_public_link(args(), answers(""))
    assert fake.calls == ["funnel:8765", "funnel:8765"]


def test_claude_code_login_is_checked_and_started_when_needed(monkeypatch):
    monkeypatch.setattr(onboarding, "claude_cli", lambda: "claude")
    calls = []

    def run(command, **kwargs):
        calls.append(command[1:])
        status = {"loggedIn": len(calls) > 2}
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(status), stderr="")

    ensure_claude_login(run)
    assert calls == [["auth", "status"], ["auth", "login"]]


def test_claude_code_status_runs_without_stdin(monkeypatch):
    monkeypatch.setattr(onboarding, "claude_cli", lambda: "claude")
    seen = {}

    def run(command, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"loggedIn": True}), stderr="")

    ensure_claude_login(run)
    assert seen["stdin"] is subprocess.DEVNULL


def test_unreadable_claude_code_status_stops_setup_with_its_error(monkeypatch):
    monkeypatch.setattr(onboarding, "claude_cli", lambda: "claude")
    calls = []

    def run(command, **kwargs):
        calls.append(command[1:])
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="error: EINVAL: invalid argument, kqueue")

    with pytest.raises(ConfigError, match="kqueue"):
        ensure_claude_login(run)
    assert calls == [["auth", "status"]]


class FakeProcess:
    def __init__(self, lines, code=0):
        self.stdout = io.StringIO("".join(lines))
        self.code = code

    def wait(self, timeout):
        return self.code


def test_tailscale_links_open_in_the_browser_once(monkeypatch, capsys):
    opened = []
    monkeypatch.setattr(tunnel.webbrowser, "open", opened.append)
    lines = [
        "To authenticate, visit:\n",
        "\thttps://login.tailscale.com/a/abc123\n",
        "https://login.tailscale.com/a/abc123\n",
    ]
    tunnel.tailscale_login("tailscale", popen=lambda *a, **k: FakeProcess(lines))
    assert opened == ["https://login.tailscale.com/a/abc123"]
    with pytest.raises(ConfigError, match="Approve Funnel"):
        tunnel.enable_funnel("tailscale", 8765, popen=lambda *a, **k: FakeProcess(["Funnel is not enabled\n"], 1))


def test_port_443_target_reads_serve_status():
    status = {
        "Web": {
            f"{HOST}:8444": {"Handlers": {"/": {"Proxy": "x"}}},
            f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8766"}}},
        }
    }

    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(status), stderr="")

    assert tunnel.port_443_target("tailscale", run) == "http://127.0.0.1:8766"
    assert tunnel.port_443_target("tailscale", lambda c, **k: subprocess.CompletedProcess(c, 0, "{}", "")) is None


def test_install_commands_use_each_platforms_package_manager(monkeypatch):
    monkeypatch.setattr(tunnel.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert tunnel.install_command("Darwin") == ["brew", "install", "--cask", "tailscale-app"]
    assert "tailscale.com/install.sh" in tunnel.install_command("Linux")[-1]
    assert tunnel.install_command("Windows")[:3] == ["winget", "install", "--id"]
    monkeypatch.setattr(tunnel.shutil, "which", lambda name: None)
    assert tunnel.install_command("Darwin") is None


def test_launchd_plist_runs_this_install_and_keeps_the_settings_folder(tmp_path):
    plist = plistlib.loads(service.launchd_plist(tmp_path))
    assert plist["Label"] == service.LABEL and plist["RunAtLoad"] is True
    assert plist["ProgramArguments"][1:] == [
        "-m",
        "handsfri",
        "run",
        "--log-file",
        str(tmp_path / "bridge.log"),
    ]
    assert plist["EnvironmentVariables"][HOME_ENV] == str(tmp_path)


@pytest.mark.skipif(os.name == "nt", reason="systemd is Linux only")
def test_systemd_unit_quotes_paths(tmp_path):
    folder = tmp_path / "with space"
    unit = service.systemd_unit(folder)
    assert f'"{folder / "bridge.log"}"' in unit and "WantedBy=default.target" in unit


def test_finish_copies_the_url_and_opens_the_connectors_page(monkeypatch, capsys):
    opened, copied = [], []
    monkeypatch.setattr(onboarding.webbrowser, "open", opened.append)
    monkeypatch.setattr(onboarding, "copy_to_clipboard", lambda text: copied.append(text) or True)
    onboarding.finish(f"https://{HOST}/mcp")
    assert copied == [f"https://{HOST}/mcp"] and opened == [onboarding.add_connector_link(f"https://{HOST}/mcp")]
    assert "(copied)" in capsys.readouterr().out


def test_yes_takes_every_default():
    prompter = Prompter(True, read=lambda _: pytest.fail("should not ask"))
    assert prompter.confirm("x") and prompter.text("x", "d") == "d" and prompter.pick("x", [1, 2], {}) == 1


def test_service_is_unsupported_elsewhere(monkeypatch, tmp_path):
    monkeypatch.setattr(service.platform, "system", lambda: "Plan9")
    with pytest.raises(ConfigError, match="not supported"):
        service.install(tmp_path, run=lambda *a, **k: None)
    assert Path(tmp_path / "bridge.log").exists()


def test_launchd_reload_waits_for_the_old_job_and_retries(monkeypatch, tmp_path):
    monkeypatch.setattr(service.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(service.os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(service.Path, "home", lambda: tmp_path)
    calls, prints, boots = [], iter([0, 0, 1]), iter([5, 0])

    def run(command, **kwargs):
        calls.append(command[1])
        code = {"print": lambda: next(prints), "bootstrap": lambda: next(boots)}.get(command[1], lambda: 0)()
        return subprocess.CompletedProcess(command, code, stdout="", stderr="Bootstrap failed: 5")

    service.install(tmp_path / "home", run=run, sleep=lambda s: None)
    assert calls == ["bootout", "print", "print", "print", "bootstrap", "bootstrap"]
    assert (tmp_path / "Library" / "LaunchAgents" / f"{service.LABEL}.plist").exists()


def test_launchd_reload_reports_a_lasting_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(service.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(service.os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(service.Path, "home", lambda: tmp_path)

    def run(command, **kwargs):
        code = 1 if command[1] in ("print", "bootstrap") else 0
        return subprocess.CompletedProcess(command, code, stdout="", stderr="Bootstrap failed: 5")

    with pytest.raises(ConfigError, match="launchctl failed"):
        service.install(tmp_path / "home", run=run, sleep=lambda s: None)


def test_add_connector_link_prefills_name_and_encoded_url():
    link = onboarding.add_connector_link("https://box.example/mcp")
    assert link == (
        "https://claude.ai/customize/connectors?modal=add-custom-connector"
        "&connectorName=Claude+Code+MCP&connectorUrl=https%3A%2F%2Fbox.example%2Fmcp"
    )


def test_chatgpt_finish_opens_its_plugins_page(monkeypatch):
    opened = []
    monkeypatch.setattr(onboarding, "copy_to_clipboard", lambda text: True)
    monkeypatch.setattr(onboarding.webbrowser, "open", opened.append)
    onboarding.finish(f"https://{HOST}/mcp", "chatgpt")
    assert opened == [onboarding.CHATGPT_PLUGINS_PAGE]
