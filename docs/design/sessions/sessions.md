# Sessions
> How the bridge finds earlier agent sessions, continues them by resume or fork, and hands them to the terminal.

Code: `find_sessions` and `start_task` in [handsfri/server.py](../../../handsfri/server.py),
`read_sessions` in [handsfri/backends/claude.py](../../../handsfri/backends/claude.py).

## Where Claude Code keeps sessions

Claude Code stores each conversation as `~/.claude/projects/<folder-path-with-dashes>/<session-id>.jsonl`,
one folder per working directory. Its `/resume` picker lists the current folder's sessions;
`claude --resume <id>` finds a session from any folder (checked live) but then works in the folder
you are in. Hence the hand-over command is `cd <project> && claude --resume <id>`.

## Finding sessions

`find_sessions(search?, project?, within_days?)` answers "what happened with ..." without starting
an agent. It says, per session: short ID (first 8 characters), title, folder, how long ago it was
active and its last words, which is often the question it is waiting on.

With search words it looks **inside** the 150 most recent sessions of every folder: title, first
request, folder, and every request, reply and tool input (commands, file paths) in the transcript
([handsfri/session_search.py](../../../handsfri/session_search.py)). Filler words
are dropped; a session must contain at least half of the remaining words; more matching words rank
first, then recency. A named project only ranks its folder higher, because work about a project often
runs from another folder (a real miss: four PDF uploads for one project ran from the home folder). The
bridge's own `voice:` sessions rank lower, since they are often earlier searches for the same thing.
Transcript text is cached per file version: about 3 s the first time on 150 sessions, under 1 s after.
Without search words it lists the most recent sessions, of one project if named.

## Continuing a session

`start_task(request, session=<short id>)` looks the ID up among the 200 most recent sessions.

| Last active | Action | Why |
|---|---|---|
| A background session the bridge started, not working right now, at any age | Continue it itself: `claude stop`, then resume without flags | It keeps its saved options, hooks included; passing flags would start a copy. Checked first. |
| Within 10 minutes | Fork: a copy with a new ID | It may still be open in a terminal; two writers would interleave one transcript. |
| Earlier | Resume in place | The terminal sees the voice turns on its next `claude --resume`. |
| Any other background session (working, or not started by the bridge), at any age | Copy, reported by Claude Code | A background session keeps its own saved options, so the bridge's flags start a copy; the reply says "Claude Code could not continue that session itself, so I continued a copy of it". |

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
