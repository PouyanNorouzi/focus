# Focus implementation plan

Build a calendar-driven blocker for Arch Linux, Hyprland, and Waybar. Review
each milestone before starting the next. Follow [AGENTS.md](../AGENTS.md) and
the [design](design.md) for project requirements.

## Current handoff

Calendar parsing, the temporary-file hosts writer, the Steam and Lutris
process watcher, and TOML configuration are integrated in `focusd`.
The CLI and custom Waybar module are at the milestone 6 review.
The [detailed hosts plan](superpowers/plans/2026-11-27-milestone-2-hosts-writer.md)
records the original implementation steps.

## Decisions carried into this plan

- Use a configurable five-minute YouTube wait and a typed reason. The CLI
  collects the reason when the override is requested. The daemon logs it and
  opens YouTube after the wait if the lock is still active. The exemption
  expires at the earlier of the lock's end and 30 minutes after it opens.
- Keep the agreed daily-game domains. Exclude `nytimes.com` and its subdomains.
  Leave NYT games to LeechBlock.
- Enforce app blocking through the Steam and Lutris process watcher. Defer
  Hyprland window rules pending a separate scope decision.
- Use the seven milestones in AGENTS.md. Give TOML configuration its own
  review before daemon and CLI integration.

## 1. Calendar parsing and lock decision

- [x] Parse the main calendar's private iCal feed, including recurring events.
- [x] Match job search, French, project, and workout by case-insensitive title.
  If blocks overlap, any locking block wins. Ignore the separate Work calendar.
- [x] Report the state and the time it changes. Use the last good copy on a
  failed fetch and stay open when the cache is empty.
- [x] Test overlaps, recurrence, and fetch failures.

## 2. Hosts writer

- [x] Build the category lists and enumerate YouTube hostnames explicitly.
- [x] Render and atomically reconcile the managed block, preserving unrelated
  content. Reject unterminated blocks with an error that calls for manual repair.
- [x] Verify idempotence, stale block replacement, lock and open, YouTube
  exemption, dry-run behavior, and write failures with temporary files.
- [x] Review `focus/hosts.py` as future root-facing code.

## 3. Steam and Lutris process watcher

- [x] Read Linux process IDs, parent IDs, and names from `/proc`. Keep process
  discovery, target selection, and signal delivery separately testable.
- [x] Select Steam, Lutris, and their descendants, including games several
  levels deep. Use SIGTERM. Handle processes exiting during a scan and guard
  against sending a signal to a reused PID.
- [x] Test launcher and descendant selection, exclusion of unrelated processes,
  and signal delivery with fixtures and mocks.
- [x] Review the signal code and scope app enforcement to the non-root desktop
  user. Retain verified game identities across locked sweeps.

## 4. TOML configuration

- [x] Add a loader and example TOML for the calendar feed, title keywords,
  category lists, poll interval, and YouTube wait and duration. Validate category
  and hostname constraints at load time.
- [x] Support a temporary hosts path for development. Specify root-owned
  production configuration and use placeholders for the private calendar URL.
- [x] Test defaults, malformed values, and temporary-path configuration.

## 5. Daemon and CLI

- [x] Integrate the existing calendar fetch and evaluation, hosts writer, and
  process watcher. Poll the feed about once per minute, reconcile hosts on
  startup and shutdown, and enforce the current state across transitions.
  Check the watcher worker's file descriptor budget under a busy desktop session.
- [x] Expose a local Unix socket for `status`, `override youtube`, and
  `on [minutes]`. Implement human-readable status and timed manual locks.
  Calendar locks take precedence over any shorter manual lock. The manual
  lock defaults to 60 minutes, also allows the YouTube exemption, and expires
  on its timer.
- [x] Implement the reason log, pending wait, and YouTube-only exemption.
  Reapply YouTube blocking at expiry or at the original block's end, whichever
  comes first, including when an overlapping lock continues.
- [x] Test request validation, overlap of manual and calendar locks, pending
  and active overrides, expiry near the end of a lock, and hosts reconciliation
  through the CLI and daemon with a temporary hosts file.

## 6. Waybar status

- [x] Add `focus status --json` with Waybar text, locked or open class, and a
  tooltip. Include transition and YouTube exemption times where applicable.
- [x] Add the Waybar custom module and test the JSON shape and visible states.

## 7. Root-owned installation

- [ ] Review the root-facing files and deployment paths before running any
  installation commands.
- [ ] With explicit authorization in the session, install the root-owned
  package, config, and systemd unit. Enter the private calendar URL locally.
- [ ] Verify startup and shutdown reconciliation, service restart and reboot,
  and the root-only emergency stop. Use temporary hosts files until explicitly
  authorized to use the real hosts file. Keep privilege changes free of
  sudoers entries and passwordless access.
