# Tasks
> How agent work runs in the background so voice tool calls stay short, run in parallel and ask for approval.

Code: [handsfri/tasks.py](../../../handsfri/tasks.py).

## The 20-second rule

claude.ai cancelled tool calls at about 29 seconds in testing (its docs say 240). So every tool call
returns within `reply_within_seconds` (default 20, max 25). Each request becomes a **task** that runs
as an asyncio task; the tool waits up to the limit and then answers "still working". Cancelling the
tool call does not cancel the task. `check_tasks` collects the result later and itself waits up to
the limit for news, so a voice assistant can poll cheaply. Every "still working" answer ends with
`KEEP_WAITING`, which tells the assistant to call `check_tasks` again at once and to answer the user
in between if they speak; the server instructions say the same.

## One task, one agent session

Each `start_task` opens its own agent session (for Claude Code, its own process), started in the
project folder. Tasks therefore run in parallel, also within one project. `reply_to_task` continues
the same session with its context. A follow-up sent while the task is working is queued and handed
to the agent at its next step: the background backend adds it to the main agent's next tool call
(PreToolUse `additionalContext`), so "make it six slides" lands while five are being made. What is
still queued when the turn ends is passed on as one message, in order; the task's answer is the
last turn's. Every report names the task by the topic `start_task` gave it: `Task N (place, "topic")`.
While the task waits for a yes or no, `reply_to_task` is refused in favour of `approve_task`. `max_running_tasks` (default 6) caps how many work at once.

## Lifecycle

```mermaid
stateDiagram-v2
    [*] --> working: start_task / reply_to_task
    working --> working: reply_to_task (taken in at the next step)
    working --> needs_approval: agent asks permission
    needs_approval --> working: approve_task
    working --> done
    working --> failed: error or task_timeout_seconds
    done --> working: reply_to_task
    failed --> working: reply_to_task
    working --> stopped: stop_task
    needs_approval --> stopped: stop_task
    done --> done: idle_close_minutes (session closed, resumable)
```

- **Delivery.** Each result is reported once ("delivered"). A waiting question is repeated by every
  `check_tasks` until it is answered, so it cannot be lost.
- **Approvals.** In `ask` mode the agent's permission callback creates a future and sets the task to
  `needs approval` with one spoken sentence. Claude Code can ask several at once (parallel tool
  calls), so a task keeps a queue: `approve_task` answers the oldest and the next one is read out. A
  question the agent withdraws (the SDK cancels its callback) leaves the queue. Stopping or timing
  out a task answers every waiting question with "no" so the agent never waits forever.
- **Failures.** On an agent error the session is closed (its process may be gone); a follow-up
  reopens the conversation from its transcript.
- **Timeouts.** After `task_timeout_seconds` (default 30 minutes, including time waiting for a yes or
  no) the turn is interrupted and drained, and the session is kept for a follow-up.
- **Idle sessions** are closed after `idle_close_minutes` to free memory. The conversation stays on
  disk; a later `reply_to_task` resumes it.
- **Restarts.** `tasks.json` is read back at start (after a self-update or a reboot): tasks keep
  their numbers and topics, with no session open, and `reply_to_task` resumes the session. A task
  that fails names the queued follow-ups it never passed on, so they can be sent again.
- **Access mode** is read from the settings file for every new session, so `handsfri mode`
  (and later the tray) applies without a restart. Running sessions keep their mode.

## Handing over to the terminal

The manager writes `tasks.json` next to the settings (0600) on every change: task ID, project,
state, request and agent session ID. `handsfri sessions` prints a `claude --resume`
command per task. See [design/sessions/sessions.md](../sessions/sessions.md) for what happens when
both sides use one session.
