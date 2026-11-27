# 0005: Fork recently active sessions, resume older ones in place

Status: Accepted
Date: 2026-11-28

## Context

Users want to continue, by voice, sessions they started in a terminal, and to continue voice
sessions in a terminal. A session file written by two processes at once interleaves two
conversations. The bridge cannot tell for sure whether a terminal still has a session open.

## Decision

A session whose transcript changed in the last 10 minutes is continued as a fork (a copy with a new
ID), and the voice reply says so. Older sessions are resumed in place. Before a follow-up, if the
transcript changed after the bridge's last turn, the bridge reopens the session from the transcript.

## Alternatives considered

- Always fork: always safe, but the terminal never sees voice turns.
- Always resume: seamless, but can corrupt a session that is open in a terminal.

## Consequences

The 10-minute window is a guess. A terminal idle for longer and then used again while voice also
uses the session can still interleave turns.
