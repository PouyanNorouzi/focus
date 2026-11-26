---
description: Verify the current focus milestone before calling it done
---

Verify the current milestone of the `focus` project before reporting it done.

1. Read `AGENTS.md` and `docs/design.md`. Identify which of the six milestones this change implements.
2. Run the tests for that milestone yourself and report the exact commands and their output. Do not infer passing tests from reading the code. Calendar tests must cover overlaps, recurring events and fetch failure; the hosts test must cover reconcile.
3. Confirm the hosts writer targeted only the configured temp file, never `/etc/hosts`.
4. Confirm no systemd unit was installed and no sudo was used.
5. Confirm no calendar URL, API key, or password appears in the diff, changed files, or logs.
6. Report pass or fail with evidence. If a check was skipped or failed, say so explicitly instead of claiming the milestone is done.
