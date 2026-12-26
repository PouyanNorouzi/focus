# AGENTS.md

## What this is
`focus` is a calendar-driven distraction blocker for one user on Arch Linux + Hyprland + Waybar + Zen Browser. When a focus block on Google Calendar starts, blocked websites and apps turn off by themselves. When it ends, they come back. Full design: `docs/design.md`. Read it before changing anything, and do not contradict it.

## Parts
- `focusd`: root systemd service. Polls the iCal link about once a minute, decides locked or open, enforces it.
- `focus`: CLI that talks to `focusd` over a local socket. Commands: `status` (add `--json` for Waybar), `override youtube`, `on [minutes]`.
- Config: root-owned TOML with the calendar URL, the title keywords that mean "lock", and the category lists.
- Waybar: a custom module that runs `focus status --json`.

## Rules that matter
- Python 3. Use an iCal library that handles recurring events. Keep dependencies small and available on Arch.
- The calendar link is read-only iCal. It has no event colors, so match blocks by title keywords, case-insensitive. Never hard-code the URL or any secret in the repo.
- Locking blocks: job search, French, project, workout. Everything else is open. If blocks overlap, any locking block wins. Ignore the Work calendar.
- Only YouTube is overridable. Every other blocked site and app is hard-locked for the whole block. The override opens YouTube only, and ends at the block's end or after 30 minutes, whichever is first.
- Override friction: a 5 minute wait plus a typed reason, logged to a file. Make these numbers config values.
- There is no command that lowers a hard-lock. The socket accepts only `status`, `override youtube` and `on`. No manual off during a calendar lock. Stopping the service with root is the emergency exit. With the optional stop guard (`deploy/focusd.service.d/60-stop-guard.conf`) installed, a direct stop is refused even under sudo: suspend the drop-in, reload systemd, then stop (`docs/install.md#emergency-stop-and-maintenance`). No script, command or socket request may do these steps for the user, with one exception: `deploy/update-focus` may lift the guard to restart `focusd` when an update changed the package, even during a lock. It must restore the guard, must not leave the service stopped on purpose, and must not offer a way to only lift the guard.
- Blocking sites: edit only the lines between marker comments that `focusd` owns in the hosts file. List every YouTube variant by hand (hosts files have no wildcards). Blocking apps: stop Steam and Lutris and the games they launch while locked. No other launchers.
- Never block nytimes.com. NYT games are handled by LeechBlock in the browser.
- Failure behavior: if the calendar fetch fails, use the last good copy; if there is nothing cached, stay open. On service start or stop, reconcile the hosts file so a crash never leaves stale entries.

## Safety (important)
- Never write to the real `/etc/hosts`, install a systemd unit, or run anything with sudo unless the user says so in this session. During development, point the hosts writer at a temp file via config or an environment variable.
- Do not add sudoers entries. Do not make anything passwordless.
- Keep the root-facing code small and easy to read. Flag any code that runs as root or edits system files so the user can review it by hand.
- Do not put API keys, calendar URLs or passwords in files, logs or commit messages.

## Codex development workflow
- Before editing repository files, use a linked Git worktree on a dedicated `codex/<task-slug>` branch. Give each independent task its own branch and worktree. Reuse them for follow-up work on that task. Read-only tasks can use the current checkout.
- Base independent tasks on local `main` so they inherit workflow updates merged there. When the task depends on an existing branch or pull request, use its committed tip. Prefer a Codex-managed worktree and attach the task branch if it starts detached. If managed worktrees are unavailable, use `git worktree add` under `../focus-worktrees/` with the required permissions.
- Verify the linked worktree path and task branch before editing and again before committing. If you cannot set up isolation, stop before editing and report the blocker.
- After verifying a completed task, stage only its changes, run `git diff --cached --check`, and review the staged diff for unrelated edits and secrets. Create one local commit before reporting back. If the task has no changes, skip the commit. If verification fails or the task changes cannot be safely separated from existing edits, leave the work in place and report the blocker.
- Report the branch, worktree path, and commit hash. Remind the user to merge the task branch into `main` after review if the commit is still pending integration. Pushes and merges require an explicit request.

## Issues and pull requests
- Every pull request names who the change is for. Start its description with a **For:** line, for example "**For:** the Quickshell desktop shell".
- Every issue names who it is for, says who is asking and why, and lists what that reader needs. Issue #1 is the model.
- Every issue ends with a "What to send back" section. It asks that, once the work is merged and installed, the whole report goes in a comment on the issue for that reader, and then the issue is closed. The report covers the commits and pull request, the exact commands with examples and output, new status keys, exit codes, edge cases, anything decided differently and why, and how to test without touching the user's real system.
- When you finish work on an issue, post that report as a comment on the issue before closing it.
- Start from the templates in `.github/`: `ISSUE_TEMPLATE/feature-for-a-consumer.md` for something a reader needs, `ISSUE_TEMPLATE/bug.md` for a bug, and `pull_request_template.md` for a pull request. `gh` skips them when you pass `--body` or `--body-file`, so copy their structure into the body yourself.

## How to work
- Do one milestone at a time and stop for review after each:
  1. Parse the iCal link and print "locked or open, until when" from titles.
  2. Hosts-file writer against a temp file.
  3. Steam and Lutris process watcher.
  4. Config file: root-owned TOML with the calendar URL, the title keywords that mean lock, the category lists, and the override friction numbers.
  5. `focusd` service and `focus` CLI, including the YouTube override.
  6. Waybar JSON output.
  7. Root-owned install and the real hosts file (only with the user's go-ahead).
- Write tests for the calendar logic (overlaps, recurring events, fetch failure) and the hosts-file reconcile step. Run them before saying a milestone is done.
- Keep the core (daemon plus CLI) separate from any front end. A GUI comes later and is out of scope now.
- Out of scope: the phone, a GUI, other launchers, other operating systems, editing the calendar, analytics.
- Prefer small, plain code over clever code. If something in the design is unclear or seems wrong, ask instead of guessing.
