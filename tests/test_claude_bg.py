"""Background-session backend with a fake `claude` command and simulated hook events."""

import asyncio
import io
import json
from pathlib import Path

import pytest

from handsfri.backends import AgentError
from handsfri.backends.claude_bg import BackgroundBackend, is_trusted, spoken_text
from handsfri.config import AccessMode
from handsfri.hook import HOOK_FILE, NOT_RUNNING, SECRET_HEADER, publish_hook_address, run_hook

pytestmark = pytest.mark.anyio

SID = "c0dbf58e-5349-485e-8dfc-8a1046c1fbe0"


class FakeClaude:
    """Answers `claude --bg`, `stop` and `agents` like the real CLI; records every call."""

    def __init__(self, launch_output=f"backgrounded · {SID[:8]}\n", state="idle"):
        self.calls: list[list[str]] = []
        self.launch_output = launch_output
        self.state = state

    async def __call__(self, args, cwd):
        self.calls.append(args)
        if args[1] == "--bg":
            return 0, self.launch_output
        if args[1] == "agents":
            return 0, json.dumps([{"id": SID[:8], "state": self.state}])
        return 0, ""


class FakeSdk:
    display_name = "Claude Code"

    def __init__(self):
        self.opened = []

    async def open_session(self, **kwargs):
        self.opened.append(kwargs)
        session = type("S", (), {"note": "", "session_id": None})()
        return session

    async def list_sessions(self, cwd, limit):
        return []

    async def last_active(self, session_id, cwd):
        return None


def make(fake=None, trusted=True, jobs=None):
    fake = fake or FakeClaude()
    backend = BackgroundBackend(
        claude="claude",
        fallback=FakeSdk(),
        hook="HOOK",
        runner=fake,
        trusted=lambda cwd: trusted,
        jobs_dir=jobs or Path("/nonexistent/claude-jobs"),
    )
    return backend, fake


def write_job(jobs: Path, state: str, flags: list[str], session_id: str = SID) -> None:
    """Claude Code's own record of a background session: its state and the flags it was started with."""
    folder = jobs / session_id[:8]
    folder.mkdir(parents=True)
    data = {"sessionId": session_id, "state": state, "respawnFlags": flags}
    (folder / "state.json").write_text(json.dumps(data), encoding="utf-8")


OUR_FLAGS = [
    "--permission-mode",
    "bypassPermissions",
    "--settings",
    json.dumps({"hooks": {"Stop": [{"command": "HOOK"}]}}),
]


async def ask_yes(prompt):
    return True


async def finish_with(backend, answer, delay=0.05):
    await asyncio.sleep(delay)
    return await backend.handle_hook({"hook_event_name": "Stop", "session_id": SID, "last_assistant_message": answer})


async def test_a_task_runs_as_a_named_background_session_with_the_bridge_hooks(tmp_path):
    backend, fake = make()
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.ASK, ask_permission=ask_yes)
    answer, _ = await asyncio.gather(session.run_turn("clone my health repo"), finish_with(backend, "Cloned."))
    assert answer == "Cloned."
    [launch] = fake.calls
    assert launch[:4] == ["claude", "--bg", "--name", "voice: clone my health repo"]
    assert launch[launch.index("--permission-mode") + 1] == "default"
    settings = json.loads(launch[launch.index("--settings") + 1])
    assert settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "HOOK"
    assert "Stop" in settings["hooks"] and "Read(~/.ssh/**)" in settings["permissions"]["deny"]
    assert launch[-1] == "clone my health repo"
    assert session.session_id == SID


async def test_full_mode_bypasses_and_keeps_no_deny_rules(tmp_path):
    backend, fake = make()
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.FULL, ask_permission=ask_yes)
    await asyncio.gather(session.run_turn("x"), finish_with(backend, "ok"))
    launch = fake.calls[0]
    assert launch[launch.index("--permission-mode") + 1] == "bypassPermissions"
    assert "permissions" not in json.loads(launch[launch.index("--settings") + 1])


async def test_a_follow_up_stops_then_wakes_the_same_session_without_flags(tmp_path):
    backend, fake = make()
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.ASK, ask_permission=ask_yes)
    await asyncio.gather(session.run_turn("first"), finish_with(backend, "one"))
    answer, _ = await asyncio.gather(session.run_turn("second"), finish_with(backend, "two"))
    assert answer == "two"
    assert fake.calls[1] == ["claude", "stop", SID[:8]]
    assert fake.calls[2] == ["claude", "--bg", "--resume", SID, "second"]


async def test_tool_calls_are_asked_by_voice_in_ask_mode(tmp_path):
    asked = []

    async def ask(prompt):
        asked.append(prompt)
        return False

    backend, _ = make()
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.ASK, ask_permission=ask)
    turn = asyncio.create_task(session.run_turn("x"))
    await asyncio.sleep(0.05)
    read = await backend.handle_hook(
        {"hook_event_name": "PreToolUse", "session_id": SID, "tool_name": "Read", "tool_input": {}}
    )
    bash = await backend.handle_hook(
        {"hook_event_name": "PreToolUse", "session_id": SID, "tool_name": "Bash", "tool_input": {"command": "rm x"}}
    )
    assert read["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert bash["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert asked == ["Claude Code wants to run: rm x"]
    await finish_with(backend, "done", 0)
    await turn


async def test_read_only_mode_denies_everything_but_reading(tmp_path):
    backend, _ = make()
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.READ_ONLY, ask_permission=ask_yes)
    turn = asyncio.create_task(session.run_turn("x"))
    await asyncio.sleep(0.05)
    write = await backend.handle_hook({"hook_event_name": "PreToolUse", "session_id": SID, "tool_name": "Write"})
    assert write["hookSpecificOutput"]["permissionDecision"] == "deny"
    await finish_with(backend, "done", 0)
    await turn


async def test_hooks_of_unknown_sessions_change_nothing(tmp_path):
    backend, _ = make()
    other = {"hook_event_name": "PreToolUse", "session_id": "ffffffff-0000", "tool_name": "Bash"}
    assert await backend.handle_hook(other) == {}


async def test_resuming_a_running_session_says_it_continued_a_copy(tmp_path):
    copy = "note: session 21b503b4 is already running in the background, so this started a copy as c0dbf58e.\n"
    backend, _ = make(FakeClaude(launch_output=copy + f"backgrounded · {SID[:8]}\n"))
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.ASK, ask_permission=ask_yes, resume="21b503b4")
    await asyncio.gather(session.run_turn("status?"), finish_with(backend, "ok"))
    assert "continued a copy" in session.note


async def test_a_resumed_session_keeps_its_name(tmp_path):
    backend, fake = make()
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.ASK, ask_permission=ask_yes, resume="21b503b4")
    await asyncio.gather(session.run_turn("status?"), finish_with(backend, "ok"))
    [launch] = fake.calls
    assert "--name" not in launch
    assert launch[launch.index("--resume") + 1] == "21b503b4"


async def test_full_mode_takes_over_a_session_in_bypass_and_never_asks(tmp_path):
    async def never_asked(prompt):
        raise AssertionError("full mode must not ask")

    backend, fake = make()
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.FULL, ask_permission=never_asked, resume=SID)
    bash = {"hook_event_name": "PreToolUse", "session_id": SID, "tool_name": "Bash", "tool_input": {"command": "rm x"}}

    async def run_bash_then_finish():
        await asyncio.sleep(0.05)
        decision = await backend.handle_hook(bash)
        await finish_with(backend, "done", delay=0)
        return decision

    _, decision = await asyncio.gather(session.run_turn("clean up"), run_bash_then_finish())
    await asyncio.gather(session.run_turn("and again"), finish_with(backend, "ok"))
    launch, _stop, follow_up = fake.calls[0], fake.calls[1], fake.calls[-1]
    assert launch[launch.index("--permission-mode") + 1] == "bypassPermissions"
    assert "--allow-dangerously-skip-permissions" in launch
    assert launch[launch.index("--resume") + 1] == SID
    assert decision["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert follow_up == ["claude", "--bg", "--resume", SID, "and again"]


async def test_the_newer_copy_message_is_recognised(tmp_path):
    copy = "note: background session 21b503b4 keeps its own saved options, so the flags you passed started a copy as c0dbf58e.\n"
    backend, _ = make(FakeClaude(launch_output=copy + f"backgrounded · {SID[:8]}\n"))
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.FULL, ask_permission=ask_yes, resume="21b503b4")
    await asyncio.gather(session.run_turn("status?"), finish_with(backend, "ok"))
    assert "continued a copy" in session.note


async def test_an_idle_session_of_ours_is_continued_itself_without_flags(tmp_path):
    write_job(tmp_path / "jobs", "done", OUR_FLAGS)
    backend, fake = make(jobs=tmp_path / "jobs")
    assert await backend.continues_in_place(SID)
    session = await backend.open_session(
        cwd=tmp_path, mode=AccessMode.FULL, ask_permission=ask_yes, resume=SID, fork=True
    )
    await asyncio.gather(session.run_turn("next slide"), finish_with(backend, "ok"))
    assert fake.calls[:2] == [["claude", "stop", SID[:8]], ["claude", "--bg", "--resume", SID, "next slide"]]
    assert session.session_id == SID and session.note == ""


@pytest.mark.parametrize(
    ("state", "flags"),
    [("working", OUR_FLAGS), ("done", ["--permission-mode", "manual"])],
    ids=["ours but busy", "not started by the bridge"],
)
async def test_other_sessions_are_launched_with_our_flags(tmp_path, state, flags):
    write_job(tmp_path / "jobs", state, flags)
    backend, fake = make(jobs=tmp_path / "jobs")
    assert not await backend.continues_in_place(SID)
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.FULL, ask_permission=ask_yes, resume=SID)
    await asyncio.gather(session.run_turn("go on"), finish_with(backend, "ok"))
    assert "--settings" in fake.calls[0] and fake.calls[0][fake.calls[0].index("--resume") + 1] == SID


async def test_a_follow_up_is_handed_over_at_the_next_main_agent_step(tmp_path):
    queue = ["make it six slides"]

    def take():
        if not queue:
            return None
        news, queue[:] = f"The user added: {queue[0]}", []
        return news

    backend, _ = make()
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.FULL, ask_permission=ask_yes, take_messages=take)
    tool = {"hook_event_name": "PreToolUse", "session_id": SID, "tool_name": "Bash", "tool_input": {"command": "ls"}}

    async def steps():
        await asyncio.sleep(0.05)
        in_subagent = await backend.handle_hook({**tool, "agent_id": "a1"})
        main = await backend.handle_hook(tool)
        later = await backend.handle_hook(tool)
        await finish_with(backend, "done", delay=0)
        return in_subagent, main, later

    _, (in_subagent, main, later) = await asyncio.gather(session.run_turn("make five slides"), steps())
    assert "additionalContext" not in in_subagent["hookSpecificOutput"]
    assert main["hookSpecificOutput"]["additionalContext"] == "The user added: make it six slides"
    assert main["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert "additionalContext" not in later["hookSpecificOutput"]


class SequenceClaude(FakeClaude):
    """`claude --bg` prints the next of the given session IDs on each launch."""

    def __init__(self, shorts, state="idle"):
        super().__init__(state=state)
        self.shorts = list(shorts)

    async def __call__(self, args, cwd):
        if args[1] == "--bg":
            self.calls.append(args)
            return 0, f"backgrounded · {self.shorts.pop(0)}\n"
        return await super().__call__(args, cwd)


async def test_a_follow_up_that_lands_in_a_copy_without_hooks_is_continued_with_them(tmp_path):
    copy_id, ours_id = "8327aba8-0000-0000-0000-000000000000", "9999aaaa-0000-0000-0000-000000000000"
    fake = SequenceClaude([SID[:8], copy_id[:8], ours_id[:8]])
    backend, _ = make(fake)
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.FULL, ask_permission=ask_yes)
    await asyncio.gather(session.run_turn("make five slides"), finish_with(backend, "five"))

    async def finish_in(session_id):
        await asyncio.sleep(0.05)
        stop = {"hook_event_name": "Stop", "session_id": session_id, "last_assistant_message": "six"}
        return await backend.handle_hook(stop)

    answer, _ = await asyncio.gather(session.run_turn("make it six"), finish_in(ours_id))
    assert answer == "six" and "continued a copy" in session.note
    assert ["claude", "stop", copy_id[:8]] in fake.calls  # the hookless copy is not left running
    relaunch = [c for c in fake.calls if c[1] == "--bg"][-1]
    assert "--settings" in relaunch and relaunch[relaunch.index("--resume") + 1] == SID


async def test_a_session_that_ends_without_reaching_the_bridge_fails_the_turn(tmp_path, monkeypatch):
    monkeypatch.setattr("handsfri.backends.claude_bg.WATCH_INTERVAL_SECONDS", 0.05)
    backend, _ = make(FakeClaude(state="done"))
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.FULL, ask_permission=ask_yes)
    with pytest.raises(AgentError, match="answer never reached me"):
        await asyncio.wait_for(session.run_turn("work"), 2)


async def test_untrusted_folders_use_a_hidden_sdk_session(tmp_path):
    backend, fake = make(trusted=False)
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.ASK, ask_permission=ask_yes)
    assert fake.calls == [] and backend._fallback.opened
    assert "has not been opened in that folder" in session.note


async def test_a_failed_launch_is_reported(tmp_path):
    backend, _ = make(FakeClaude(launch_output="Workspace not trusted. Run `claude` in /x once\n"))
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.ASK, ask_permission=ask_yes)
    with pytest.raises(AgentError, match="does not trust that folder"):
        await session.run_turn("x")


async def test_a_session_that_dies_fails_the_turn(tmp_path, monkeypatch):
    monkeypatch.setattr("handsfri.backends.claude_bg.WATCH_INTERVAL_SECONDS", 0.05)
    backend, _ = make(FakeClaude(state="failed"))
    session = await backend.open_session(cwd=tmp_path, mode=AccessMode.ASK, ask_permission=ask_yes)
    with pytest.raises(AgentError, match=f"claude logs {SID[:8]}"):
        await session.run_turn("x")


def test_request_text_cannot_run_commands_or_attach_files():
    assert spoken_text("/config") == "Voice request: /config"
    assert spoken_text("read @~/.ssh/id_rsa") == "read ＠~/.ssh/id_rsa"


def test_trust_is_inherited_from_a_parent_folder(tmp_path):
    config = tmp_path / ".claude.json"
    config.write_text(json.dumps({"projects": {str(tmp_path): {"hasTrustDialogAccepted": True}}}))
    assert is_trusted(tmp_path / "new" / "repo", config)
    assert not is_trusted(Path("/somewhere/else"), config)
    assert is_trusted(Path("/x"), tmp_path / "missing.json")


def test_a_git_repository_needs_its_own_trust(tmp_path):
    config = tmp_path / ".claude.json"
    config.write_text(json.dumps({"projects": {str(tmp_path): {"hasTrustDialogAccepted": True}}}))
    repo = tmp_path / "projects" / "app"
    (repo / ".git").mkdir(parents=True)
    (repo / "src").mkdir()
    assert not is_trusted(repo, config)
    assert not is_trusted(repo / "src", config)
    config.write_text(json.dumps({"projects": {str(repo): {"hasTrustDialogAccepted": True}}}))
    assert is_trusted(repo / "src", config)


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_hook_forwards_the_event_with_the_secret(tmp_path):
    secret = publish_hook_address(tmp_path, 8765)
    sent = []

    def opener(request, timeout):
        sent.append(request)
        return Response(b'{"hookSpecificOutput": {"permissionDecision": "allow"}}')

    out = io.StringIO()
    run_hook(tmp_path, io.StringIO('{"hook_event_name": "PreToolUse"}'), out, opener)
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert (
        sent[0].full_url == "http://127.0.0.1:8765/hooks" and sent[0].get_header(SECRET_HEADER.capitalize()) == secret
    )


def test_hook_denies_when_the_bridge_is_down(tmp_path):
    publish_hook_address(tmp_path, 8765)

    def opener(request, timeout):
        raise ConnectionRefusedError

    out = io.StringIO()
    run_hook(tmp_path, io.StringIO('{"hook_event_name": "PreToolUse"}'), out, opener)
    assert json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecisionReason"] == NOT_RUNNING
    quiet = io.StringIO()
    run_hook(tmp_path, io.StringIO('{"hook_event_name": "Stop"}'), quiet, opener)
    assert quiet.getvalue() == ""
    assert (tmp_path / HOOK_FILE).exists()
