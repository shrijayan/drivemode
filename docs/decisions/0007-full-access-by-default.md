# 0007: Full access is the default access mode

Status: Accepted
Date: 2026-12-05

## Context

Handsfri had three access modes and defaulted to `ask`. In `ask` a voice task starts Claude Code
with the `default` permission mode (shown as Manual) and a PreToolUse hook that sends every command,
edit and web request to the voice app as a yes-or-no question. In real use the owner had to approve
dozens of `approve_task` calls for one task, which defeats hands-free use. Switching the session to
bypass in a terminal did not help: the hook still asked, and each follow-up woke the session with
the options it was started with.

## Decision

`full` is the default for new settings files and for `handsfri setup` without `--mode`. Tasks start
with `--permission-mode bypassPermissions --allow-dangerously-skip-permissions`, also when they
continue or fork an existing session, so bypass stays in the mode cycle for an owner who attaches;
the hook allows every tool without asking. A follow-up wakes the session with its saved options, so
it stays in bypass. `ask` and `read-only` remain available through `handsfri mode`. A settings file
that already names a mode keeps it.

## Alternatives considered

- Keep `ask` as the default and document `handsfri mode full`: leaves new users with the same flood
  of questions.
- Remove `ask` and `read-only`: takes away a safer choice from owners who want it.

## Consequences

By default a signed-in voice app can make Claude Code do anything the owner can, including acting on
prompt-injected text in files or web pages it reads. Owners who want a spoken yes or no first must
choose `ask`.
