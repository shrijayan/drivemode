"""Updates from GitHub releases: `handsfri update`, and the background check in the running bridge."""

from __future__ import annotations

import importlib.metadata
import json
import logging
import platform
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO = "shrijayan/handsfri"
LATEST_RELEASE_API = f"https://api.github.com/repos/{REPO}/releases/latest"
CHECK_EVERY_SECONDS = 6 * 3600
FIRST_CHECK_SECONDS = 600
BUSY_RETRY_SECONDS = 300
RESTART_EXIT_CODE = 75  # non-zero: launchd (KeepAlive) and systemd (Restart=on-failure) start it again

log = logging.getLogger(__name__)


class UpdateError(Exception):
    """Checking for or installing an update failed."""


@dataclass(frozen=True)
class Release:
    tag: str
    version: str
    published_at: datetime


def current_version() -> str:
    return importlib.metadata.version("handsfri")


def parse_version(text: str) -> tuple[int, ...]:
    parts = text.strip().removeprefix("v").split(".")
    if not parts or not all(p.isdigit() for p in parts):
        raise UpdateError(f"Not a release version: {text!r}")
    return tuple(int(p) for p in parts)


def fetch_json(url: str) -> dict | None:
    """The JSON at url, or None for 404 (no release published yet)."""
    request = urllib.request.Request(
        url, headers={"Accept": "application/vnd.github+json", "User-Agent": "handsfri-updater"}
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise UpdateError(f"GitHub answered {error.code} for {url}") from None
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        raise UpdateError(f"Could not reach GitHub: {error}") from None


def latest_release(fetch: Callable[[str], dict | None] = fetch_json) -> Release | None:
    data = fetch(LATEST_RELEASE_API)
    if data is None:
        return None
    tag = data["tag_name"]
    published = datetime.fromisoformat(data["published_at"])
    return Release(tag=tag, version=".".join(map(str, parse_version(tag))), published_at=published)


def is_newer(release: Release, installed: str) -> bool:
    return parse_version(release.version) > parse_version(installed)


def settled(release: Release, now: datetime, delay: timedelta) -> bool:
    return now - release.published_at >= delay


def uv_cli() -> str:
    found = shutil.which("uv")
    if found is None:
        raise UpdateError("uv was not found on PATH; install it from https://docs.astral.sh/uv/")
    return found


def installed_as_tool(uv: str, run=subprocess.run) -> bool:
    """True when this process runs from `uv tool install`, not from a source checkout."""
    done = run([uv, "tool", "dir"], capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        return False
    return Path(sys.prefix).resolve().parent == Path(done.stdout.strip()).resolve()


def install(release: Release, uv: str, run=subprocess.run) -> None:
    source = f"git+https://github.com/{REPO}@{release.tag}"
    log.info("Installing Handsfri %s from %s", release.version, source)
    done = run([uv, "tool", "install", "--force", source], capture_output=True, text=True, timeout=600)
    if done.returncode != 0:
        raise UpdateError(f"uv tool install failed: {(done.stderr or done.stdout).strip()[-500:]}")
    bin_dir = run([uv, "tool", "dir", "--bin"], capture_output=True, text=True, timeout=30).stdout.strip()
    exe = Path(bin_dir) / ("handsfri.exe" if platform.system() == "Windows" else "handsfri")
    check = run([str(exe), "--version"], capture_output=True, text=True, timeout=60)
    if release.version not in check.stdout:
        raise UpdateError(f"Installed {release.tag}, but {exe} --version says {check.stdout.strip()!r}")


class AutoUpdater:
    """Checks for a settled release in the background and installs it when no task is running."""

    def __init__(
        self,
        busy: Callable[[], bool],
        restart: Callable[[], None],
        notify: Callable[[str], None],
        uv: str,
        *,
        delay: timedelta = timedelta(hours=24),
        fetch: Callable[[str], dict | None] = fetch_json,
        run=subprocess.run,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        installed: Callable[[], str] = current_version,
    ) -> None:
        self._busy, self._restart, self._notify, self._uv, self._delay = busy, restart, notify, uv, delay
        self._fetch, self._run, self._now, self._installed = fetch, run, now, installed
        self._stop = threading.Event()
        self._told: str | None = None

    def start(self) -> None:
        threading.Thread(target=self._loop, name="handsfri-updates", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        wait = FIRST_CHECK_SECONDS
        while not self._stop.wait(wait):
            wait = self.check_once()

    def check_once(self) -> float:
        """One check; returns the seconds until the next one."""
        try:
            release = latest_release(self._fetch)
            installed = self._installed()
            if release is None or not is_newer(release, installed):
                return CHECK_EVERY_SECONDS
            if not settled(release, self._now(), self._delay):
                log.info("Handsfri %s is out; installing it once it is %s old", release.version, self._delay)
                return CHECK_EVERY_SECONDS
            if platform.system() == "Windows":
                if self._told != release.version:
                    self._told = release.version
                    self._notify(f"Handsfri {release.version} is available: run handsfri update")
                return CHECK_EVERY_SECONDS
            if self._busy():
                return BUSY_RETRY_SECONDS
            install(release, self._uv, self._run)
        except (UpdateError, OSError, subprocess.TimeoutExpired, KeyError) as error:
            log.warning("Update check failed: %s", error)
            return CHECK_EVERY_SECONDS
        log.info("Updated Handsfri %s -> %s; restarting", installed, release.version)
        self._notify(f"Updated to {release.version}")
        self._stop.set()
        self._restart()
        return CHECK_EVERY_SECONDS


def update_notice(state_file: Path, installed: str) -> str | None:
    """Remember the version that runs; say once that it changed since the last start."""
    try:
        previous = json.loads(state_file.read_text(encoding="utf-8")).get("version")
    except (OSError, ValueError):
        previous = None
    if previous != installed:
        state_file.write_text(json.dumps({"version": installed}), encoding="utf-8")
    if previous is None or previous == installed:
        return None
    return f"Handsfri was updated from {previous} to {installed}. Tell the user in one short sentence."
