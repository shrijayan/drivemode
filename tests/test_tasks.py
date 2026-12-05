import asyncio
import json
import time

import pytest
from conftest import HOME, make_manager, owner_only

from handsfri.tasks import KEEP_WAITING, State, TaskError

pytestmark = pytest.mark.anyio


async def test_quick_answer_comes_back_in_the_same_call(backend):
    manager = make_manager(backend)
    reply = await manager.start("hello", "home", HOME)
    assert reply == "Task 1 (home) is done: answer to hello"


async def test_slow_work_keeps_running_and_check_collects_it(backend):
    manager = make_manager(backend, reply_within=0.1)
    first = await manager.start("slow:0.3", "finance", HOME)
    assert "Task 1 (finance) is still working" in first and "check_tasks" in first
    manager._reply_within = 1.0
    assert await manager.check() == "Task 1 (finance) is done: answer to slow:0.3"
    assert await manager.check() == "No tasks are running and there is nothing new."


async def test_still_working_answers_tell_the_assistant_to_keep_waiting(backend):
    manager = make_manager(backend, reply_within=0.1)
    assert KEEP_WAITING in await manager.start("slow:0.5", "home", HOME)
    assert (await manager.check()).endswith(KEEP_WAITING)
    assert KEEP_WAITING in await manager.check(1)
    manager._reply_within = 1.0
    done = await manager.check()
    assert done == "Task 1 (home) is done: answer to slow:0.5" and KEEP_WAITING not in done


async def test_every_report_names_the_task_by_its_topic(backend):
    manager = make_manager(backend, reply_within=0.1)
    assert (
        await manager.start("hello", "home", HOME, topic="  CEO   deck ")
        == 'Task 1 (home, "CEO deck") is done: answer to hello'
    )
    assert 'Task 2 (home, "trust score") is still working' in await manager.start(
        "slow:0.3", "home", HOME, topic="trust score"
    )


async def test_a_follow_up_reaches_the_agent_at_its_next_step_not_after_the_turn(backend):
    manager = make_manager(backend, reply_within=0.05)
    await manager.start("steps:6", "home", HOME, topic="slides")
    await manager.reply(1, "make it six slides")
    manager._reply_within = 2.0
    done = await manager.check(1)
    assert "The user added this while you were working:\\nmake it six slides" in done
    assert backend.turns == ["steps:6"]  # taken in mid-turn: no extra turn afterwards


async def test_a_copy_made_at_launch_is_told_to_the_user(backend):
    manager = make_manager(backend)
    reply = await manager.start("copied", "home", HOME, resume="sid-x")
    assert reply == "I continued a copy. Task 1 (home) is done: answer to copied"
    assert manager.task_holding("sid-x") is None  # the copy has its own ID; the original is free


async def test_a_failed_task_names_the_follow_ups_it_never_passed_on(backend):
    manager = make_manager(backend, reply_within=0.05)
    await manager.start("failafter:0.3", "home", HOME)
    await manager.reply(1, "add a trust score section")
    manager._reply_within = 1.0
    failed = await manager.check(1)
    assert "failed: Claude Code finished, but its answer never reached me." in failed
    assert "not passed on; send them again with reply_to_task: add a trust score section" in failed


async def test_tasks_survive_a_restart_and_can_be_continued(backend, tmp_path):
    state = tmp_path / "tasks.json"
    first = make_manager(backend, state_file=state)
    assert "is done" in await first.start("hello", "home", HOME, topic="CEO deck")
    session_id = backend.sessions[0].session_id
    await first.close()  # what a self-update's restart does

    second = make_manager(backend, state_file=state)
    reply = await second.reply(1, "add slide 6")
    assert reply == 'Task 1 (home, "CEO deck") is done: answer to add slide 6'
    assert backend.sessions[-1].resume == session_id and not backend.sessions[-1].fork
    assert (await second.start("next", "home", HOME)).startswith("Task 2 ")


async def test_tasks_run_in_parallel(backend):
    manager = make_manager(backend, reply_within=1.0)
    started = time.monotonic()
    replies = await asyncio.gather(
        manager.start("slow:0.3", "a", HOME), manager.start("slow:0.3", "b", HOME), manager.start("slow:0.3", "a", HOME)
    )
    assert time.monotonic() - started < 0.6
    assert all("is done" in r for r in replies)
    assert len(backend.sessions) == 3


async def test_a_cancelled_call_leaves_the_work_running(backend):
    manager = make_manager(backend, reply_within=5)
    call = asyncio.create_task(manager.start("slow:0.2", "home", HOME))
    await asyncio.sleep(0.05)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await asyncio.sleep(0.3)
    assert await manager.check(1) == "Task 1 (home) is done: answer to slow:0.2"


async def test_approval_is_asked_by_voice_and_answered(backend):
    manager = make_manager(backend)
    reply = await manager.start("ask:Claude Code wants to run: npm test", "web", HOME)
    assert reply == (
        "Task 1 (web) needs a yes or no. Claude Code wants to run: npm test. Ask the user, then call approve_task."
    )
    assert await manager.approve(1, True) == "Task 1 (web) is done: allowed=True"


async def test_no_is_passed_to_the_agent(backend):
    manager = make_manager(backend)
    await manager.start("ask:delete it?", "web", HOME)
    assert await manager.approve(1, False) == "Task 1 (web) is done: allowed=False"


async def test_approving_a_task_that_is_not_asking_is_refused(backend):
    manager = make_manager(backend)
    await manager.start("hello", "home", HOME)
    with pytest.raises(TaskError, match="not waiting for approval"):
        await manager.approve(1, True)


async def test_check_reports_a_question_from_a_background_task(backend):
    manager = make_manager(backend, reply_within=0.05)
    await manager.start("forever", "a", HOME)
    await manager.start("ask:may I push?", "b", HOME)
    news = await manager.check()
    assert "Task 2 (b) needs a yes or no. may I push?" in news
    assert "Task 1 (a) is still working" in news


async def test_follow_up_reuses_the_session(backend):
    manager = make_manager(backend)
    await manager.start("hello", "home", HOME)
    assert await manager.reply(1, "and then?") == "Task 1 (home) is done: answer to and then?"
    assert len(backend.sessions) == 1


async def test_follow_up_to_a_busy_task_is_queued_into_the_same_session(backend):
    manager = make_manager(backend, reply_within=0.05)
    await manager.start("slow:0.2", "home", HOME)
    queued = await manager.reply(1, "also check Hello Robbie")
    assert "Task 1 (home) is still working" in queued
    await manager.reply(1, "and its branch")
    manager._reply_within = 1.0
    done = await manager.check(1)
    assert done.startswith("Task 1 (home) is done: answer to The user added these, in order")
    assert len(backend.sessions) == 1
    assert backend.turns == [
        "slow:0.2",
        "The user added these, in order, while you were working:\n- also check Hello Robbie\n- and its branch",
    ]


async def test_follow_up_to_a_task_waiting_for_a_yes_or_no_is_refused(backend):
    manager = make_manager(backend)
    await manager.start("ask:may I push?", "home", HOME)
    with pytest.raises(TaskError, match="approve_task"):
        await manager.reply(1, "more")


async def test_stop_interrupts_and_closes(backend):
    manager = make_manager(backend, reply_within=0.05)
    await manager.start("forever", "home", HOME)
    assert await manager.stop(1) == "Stopped task 1."
    assert backend.sessions[0].closed
    with pytest.raises(TaskError, match="has ended"):
        await manager.reply(1, "more")


async def test_stop_releases_a_pending_question(backend):
    manager = make_manager(backend)
    await manager.start("ask:ok?", "home", HOME)
    await manager.stop(1)
    assert manager._tasks[1].approvals == []


async def test_two_questions_at_once_are_asked_one_after_the_other(backend):
    manager = make_manager(backend)
    first = await manager.start("asktwo:run npm test|push to main", "web", HOME)
    assert "run npm test" in first
    second = await manager.approve(1, True)
    assert "needs a yes or no. push to main" in second
    assert "push to main" in await manager.check()  # still waiting, so repeated
    assert await manager.approve(1, False) == "Task 1 (web) is done: allowed=[True, False]"


async def test_a_withdrawn_question_is_not_left_waiting(backend):
    manager = make_manager(backend, reply_within=0.3)
    assert "may I?" in await manager.start("withdraw", "home", HOME)
    await asyncio.sleep(0.1)
    task = manager._tasks[1]
    assert task.state is State.WORKING and task.approvals == []
    assert "still working" in await manager.check()
    with pytest.raises(TaskError, match="not waiting for approval"):
        await manager.approve(1, True)


async def test_a_dead_process_is_replaced_on_the_next_follow_up(backend):
    manager = make_manager(backend)
    reply = await manager.start("process died", "home", HOME)
    assert reply == "Task 1 (home) failed: Claude Code stopped running. Start a new task."
    assert backend.sessions[0].closed
    assert await manager.reply(1, "try again") == "Task 1 (home) is done: answer to try again"
    assert backend.sessions[1].resume == backend.sessions[0].session_id


async def test_timeout_stops_the_turn_and_keeps_the_session(backend):
    manager = make_manager(backend, reply_within=1.0, task_timeout=0.1)
    reply = await manager.start("forever", "home", HOME)
    assert reply == "Task 1 (home) failed: It did not finish within 0 minutes, so I stopped it."
    assert backend.sessions[0].interrupts == 1
    assert not backend.sessions[0].closed


async def test_agent_errors_and_crashes_are_reported(backend):
    manager = make_manager(backend)
    assert await manager.start("fail", "home", HOME) == "Task 1 (home) failed: Claude Code could not finish."
    crash = await manager.start("crash", "home", HOME)
    assert crash == "Task 2 (home) failed: It failed unexpectedly. Details are in the bridge log."
    assert backend.sessions[1].closed


async def test_running_tasks_are_capped(backend):
    manager = make_manager(backend, reply_within=0.01, max_running=2)
    await manager.start("forever", "a", HOME)
    await manager.start("forever", "b", HOME)
    with pytest.raises(TaskError, match="2 tasks are already running"):
        await manager.start("forever", "c", HOME)


async def test_unknown_task(backend):
    with pytest.raises(TaskError, match="There is no task 9"):
        await make_manager(backend).check(9)


async def test_idle_sessions_close_and_can_be_resumed(backend):
    manager = make_manager(backend, idle_close_seconds=0)
    await manager.start("hello", "home", HOME)
    await manager.close_idle_sessions()
    assert backend.sessions[0].closed
    assert await manager.reply(1, "again") == "Task 1 (home) is done: answer to again"
    assert backend.sessions[1].resume == backend.sessions[0].session_id
    assert not backend.sessions[1].fork


async def test_resumed_session_says_so_once(backend):
    manager = make_manager(backend)
    reply = await manager.start("go on", "finance", HOME, resume="abc", intro="Continuing your session 'x'.")
    assert reply == "Continuing your session 'x'. Task 1 (finance) is done: answer to go on"
    assert await manager.check(1) == "Task 1 (finance) is done: answer to go on"


async def test_a_session_held_by_a_task_is_not_opened_twice(backend):
    manager = make_manager(backend)
    await manager.start("go on", "finance", HOME, resume="abc")
    with pytest.raises(TaskError, match="Task 1 is already in that session"):
        await manager.start("again", "finance", HOME, resume="abc")


async def test_turns_made_in_the_terminal_are_picked_up(backend):
    manager = make_manager(backend)
    await manager.start("hello", "home", HOME)
    first = backend.sessions[0]
    backend.changed_at[first.session_id] = time.time() + 60
    reply = await manager.reply(1, "what did I do?")
    assert reply.startswith("You continued this session somewhere else, so I picked up from there.")
    assert first.closed and backend.sessions[1].resume == first.session_id


async def test_state_file_lists_tasks_for_the_terminal(backend, tmp_path):
    path = tmp_path / "tasks.json"
    manager = make_manager(backend, state_file=path)
    await manager.start("hello", "home", HOME)
    [row] = json.loads(path.read_text())
    assert row["id"] == 1 and row["state"] == str(State.DONE) and row["session_id"].startswith("sid-")
    assert owner_only(path)


async def test_mode_is_read_for_each_new_session(backend):
    modes = iter(["ask", "full"])
    manager = make_manager(backend)
    manager._access_mode = lambda: next(modes)
    await manager.start("a", "home", HOME)
    await manager.start("b", "home", HOME)
    assert [s.mode for s in backend.sessions] == ["ask", "full"]


async def test_close_ends_everything(backend):
    manager = make_manager(backend, reply_within=0.01)
    await manager.start("forever", "a", HOME)
    await manager.start("hello", "b", HOME)
    await manager.close()
    assert all(s.closed for s in backend.sessions)


async def test_a_backend_note_is_said_once_and_marks_the_copy(backend):
    original = backend.open_session

    async def open_with_note(**kwargs):
        session = await original(**{**kwargs, "fork": True})
        session.note = "That session is still running in the background, so I continued a copy of it."
        return session

    backend.open_session = open_with_note
    manager = make_manager(backend)
    reply = await manager.start("go on", "finance", HOME, resume="abc", intro="Continuing your earlier session 'x'.")
    assert reply.startswith("That session is still running in the background, so I continued a copy of it. Task 1")
    assert manager.task_holding("abc") is None
