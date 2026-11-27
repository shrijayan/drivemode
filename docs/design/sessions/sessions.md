# Sessions
> How the bridge finds earlier agent sessions, continues them by resume or fork, and hands them to the terminal.

Code: `find_sessions` and `start_task` in [voice_agent_bridge/server.py](../../../voice_agent_bridge/server.py),
`read_sessions` in [voice_agent_bridge/backends/claude.py](../../../voice_agent_bridge/backends/claude.py).

## Where Claude Code keeps sessions

Claude Code stores each conversation as `~/.claude/projects/<folder-path-with-dashes>/<session-id>.jsonl`,
one folder per working directory. Its `/resume` picker lists the current folder's sessions;
`claude --resume <id>` finds a session from any folder (checked live) but then works in the folder
you are in. Hence the hand-over command is `cd <project> && claude --resume <id>`.

## Finding sessions

`find_sessions(project?, search?)` uses the SDK's `list_sessions()` (about 1.4 s across all
projects) and reads the last text the agent wrote from each transcript (about 0.03 s each). It says,
per session: short ID (first 8 characters), title, folder, how long ago it was active and its last
words, which is often the question it is waiting on. This answers "what is the finance platform doing?"
without starting an agent.

## Continuing a session

`start_task(request, session=<short id>)` looks the ID up among the 200 most recent sessions.

| Last active | Action | Why |
|---|---|---|
| Within 10 minutes | Fork: a copy with a new ID | It may still be open in a terminal; two writers would interleave one transcript. |
| Earlier | Resume in place | The terminal sees the voice turns on its next `claude --resume`. |
| Still running (`claude --bg`), at any age | Copy, reported by Claude Code | Claude Code refuses a second writer; the reply says "still running in the background, so I continued a copy". |

The first reply says which happened ("Continuing your earlier session …" or "… so I am continuing a
copy of it"). A session already open in a bridge task is refused with a pointer to `reply_to_task`.

## Seeing voice sessions in Claude Code

With the default backend every task is a real background session named `voice: <first words of the
request>`. While it runs it is listed by `claude agents` and can be joined live with `claude attach
<id>`; `claude logs <id>` prints its screen. After it stops, `/resume` lists it like any terminal
session. (Sessions on the SDK fallback are hidden from the `/resume` picker by Claude Code, which
skips SDK-tagged sessions; `claude --resume <id>` still works.)

## Back from the terminal

Before a `reply_to_task`, the bridge compares the transcript's modification time with the task's last
activity. If the transcript changed more than 10 seconds later, the user continued elsewhere: the
bridge closes its process and resumes from the transcript, and says "You continued this session
somewhere else, so I picked up from there."

## Not covered yet

A session that is running right now in the owner's terminal cannot be answered from voice: its
permission prompt lives in that terminal. Planned: Claude Code hooks that forward those prompts to
the bridge (see [overview.md](../../overview.md)).
