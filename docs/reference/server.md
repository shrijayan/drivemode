# MCP tools
> The six tools the voice assistant calls, their inputs and what they return.

Code: [handsfri/server.py](../../handsfri/server.py). Every tool returns plain
text meant to be spoken, and returns within `reply_within_seconds`. Errors the user can fix (unknown
task, ambiguous project, empty request) come back as tool errors with a spoken explanation.

| Tool | Inputs | Returns |
|---|---|---|
| `start_task` | `request`, `topic` (a few words, up to 60 characters); optional `project` (spoken name or path) or `session` (ID from `find_sessions`) | `Task N (place, "topic") is done: …`, `… needs a yes or no. <question> …`, `… failed: …` or `… is still working, 12 seconds so far. After passing on any news above, call check_tasks again now …` |
| `check_tasks` | optional `task_id` | With an ID: that task's status, waiting for a change. Without: every unheard result, every waiting question and every running task, one per line, then the keep-waiting hint while any task is running. |
| `reply_to_task` | `task_id`, `message` | Same as `start_task`; continues the task's session. While working, queued and taken in at the agent's next step (background backend) or when its turn ends; refused while waiting for a yes or no. |
| `approve_task` | `task_id`, `approve` (bool) | Same as `start_task`, after passing the yes or no to the agent. |
| `stop_task` | `task_id` | `Stopped task N.` Closes the session. |
| `find_sessions` | optional `search`, `project`, `within_days` | Up to 5 sessions from any folder: `Session <8-char id>: <title> (<folder>), active <when>. Last it said: …`, or a hint to use `start_task` when nothing matches |

Project names are matched against folders up to three levels below `project_roots`, ignoring case,
spaces and punctuation ("finance platform" finds `finance-platform`); no project means `home_dir`.

The server's MCP instructions tell the voice assistant to keep talking while tasks run, to read
questions aloud and answer them with `approve_task`, and not to read out task IDs unless needed.

The HTTP app serves MCP at the path of `public_url`, the OAuth endpoints at the root, and `/login`
([design/sign-in/sign-in.md](../design/sign-in/sign-in.md)).
