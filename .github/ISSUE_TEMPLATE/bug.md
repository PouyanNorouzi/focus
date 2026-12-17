---
name: Bug
about: Something in focus doesn't work as it should
labels: bug
---

**For:** <who is affected, e.g. the Quickshell desktop shell, or the user>

## What happened
<What you saw. Paste the command, its output and its exit code, or the
relevant log lines. Never paste the calendar URL or any other secret.>

## What should have happened
<What you expected instead.>

## How to reproduce
1. <step>
2. <step>

When it happened, and what was going on: <time, calendar block or phase,
whether the service had just started or restarted, anything else unusual>

## What to send back: a report for <who>
When the fix is merged and installed, post the report as a **comment on
this issue**, then close the issue. Put the whole report in the comment.
Include:
- the commit hash(es) and the pull request, if there is one
- what caused it, in plain words
- what changed for <who>: commands, status keys or exit codes, if any
- how to check that it's fixed, without changing the user's real system if
  there's a way
