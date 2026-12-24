# focus

Calendar-driven distraction blocker for one Arch Linux + Hyprland + Waybar
user. When a focus block on the main Google Calendar starts, blocked sites and
apps go away; when it ends, they come back.

The full design is in [`docs/design.md`](docs/design.md). The rules and
milestones are in [`AGENTS.md`](AGENTS.md).
The [build plan](docs/build-plan.md) tracks implementation and the next review.

## Status

Milestone 7 adds a root-owned systemd installation for Arch. The deployed
service has been used with the private calendar, the real hosts file, and
Waybar. Startup after reboot is still pending verification.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

## Run

Use an unprivileged account for development. Create a private temporary
directory and copy the example config and a hosts file into it.

```bash
focus_tmp=$(mktemp -d)
mkdir -m 700 "$focus_tmp/run" "$focus_tmp/state"
cp focus/config.example.toml "$focus_tmp/config.toml"
chmod 600 "$focus_tmp/config.toml"
cp /etc/hosts "$focus_tmp/hosts"
```

In the copy of the config, set `[hosts].path` to the absolute path printed by
`printf '%s\n' "$focus_tmp/hosts"` and set `[calendar].url` to the main
calendar's private iCal link. For a development run without a live calendar,
use the synthetic URL `https://127.0.0.1:1/calendar.ics`.

```bash
.venv/bin/focusd --development --config "$focus_tmp/config.toml" \
  --runtime-dir "$focus_tmp/run" --state-dir "$focus_tmp/state" &
focusd_pid=$!

# Run these after focusd creates "$focus_tmp/run/focus.sock".
.venv/bin/focus --socket "$focus_tmp/run/focus.sock" status
.venv/bin/focus --socket "$focus_tmp/run/focus.sock" on 15
.venv/bin/focus --socket "$focus_tmp/run/focus.sock" override youtube

kill -TERM "$focusd_pid"
wait "$focusd_pid"
```

The development daemon reconciles only the configured temporary hosts file.
It does run the Steam and Lutris watcher on the current account while locked.
The automated tests use synthetic process data. A bare `focus on` locks for
60 minutes. A YouTube override takes a typed reason, takes effect after the
configured wait, and expires by the end of its original block. Accepted
reasons are kept in `overrides.log` in the private state directory.

## Waybar

Copy the `custom/focus` definition from [the Waybar example](waybar/focus.json)
into your Waybar config. Add `"custom/focus"` before `"clock"` in
`modules-right`. The module polls every 15 seconds and exposes the
`locked`, `open`, and `unavailable` CSS classes on `#custom-focus`.

The JSON also has a `title` field for other front ends: the current focus
block's title while locked, otherwise `null`. Waybar ignores it.

For a development daemon, set the module's `exec` to an absolute CLI path
and pass the temporary socket before the `status` subcommand:

```text
/absolute/path/to/focus/.venv/bin/focus --socket /absolute/path/to/run/focus.sock status --json
```

## Zen Browser

The optional companion shows a block page in the Main and Focus profiles for
every site the hosts file blocks right now, including tabs already open. See the [Zen setup and testing guide](browser/README.md).

## Calendar diagnostic

For the standalone calendar diagnostic, source a gitignored environment file
that sets `FOCUS_CALENDAR_URL`, or export the variable outside shell history.

```bash
.venv/bin/python -m focus.calendar_check
# locked until 2026-11-25 18:48 (Project)
```

The diagnostic cache defaults to `~/.cache/focus/calendar.ics`. Set
`FOCUS_CACHE` to use a different path.

Use the **main** calendar's private iCal URL, not a combined feed, so the Work
calendar stays out. Never commit the URL or the cache.

## Bedtime lighting

The optional Hyprland companion warms and dims the displays when a timed
`Wind-down` event starts, switches to its bedtime preset when the event ends,
and restores daytime lighting when the next `Wake up` event starts.
Set `calendar.wind_down_titles` and `calendar.wake_titles` for custom event names. See the
[bedtime lighting setup](docs/install.md#bedtime-lighting).

The companion also offers a manual night light for desktop shells. It warms
the color temperature only, works during the day, yields to the calendar
presets, and turns itself off at the next lighting phase change:

```bash
focus-display status --json
focus-display night-light toggle   # or: on, off
focus-display brightness DP-1 45   # DDC brightness of one output, in percent
focus-display contrast DP-1 70     # DDC contrast of one output, in percent
```

See [manual night light](docs/install.md#manual-night-light-for-desktop-shells),
[DDC brightness](docs/install.md#ddc-brightness-for-desktop-shells)
and [DDC contrast](docs/install.md#ddc-contrast-for-desktop-shells).

## Tests

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check focus tests
.venv/bin/ruff format --check focus tests
```

## TOML configuration (milestone 4)

Copy [the example](focus/config.example.toml) to a local `config.toml` and
run `chmod 600 config.toml`, then enter the private iCal URL for the main
calendar under `[calendar]`. Keep the file out of Git. The other calendar
settings, the hosts path, the category lists, and the YouTube wait and
duration are optional. Time settings are in seconds.

A category specified in the file replaces its default list. Each hostname
belongs to one category. The `youtube` category accepts the reviewed
hostnames in the example. The other categories stay blocked during a YouTube
override.

The category lists can also live in their own `blocklist.toml` next to the
config file, with nothing private in it. See
[the site blocklist file](docs/install.md#site-blocklist-file).

Production uses a private root-owned `/etc/focus/config.toml`, a socket
at `/run/focus/focus.sock`, and private state under `/var/lib/focus`.
Set `[apps].desktop_user` to the non-root desktop account in production.
The watcher uses `/usr/bin/setpriv` from util-linux to clear inherited
capabilities and prevent gaining privileges.

Review `focus/daemon.py`, `focus/app_worker.py`, `focus/ipc.py`,
`focus/config.py`, and `focus/hosts.py` before running the daemon as root.
See the [Arch installation runbook](docs/install.md) for staged testing,
systemd installation, and rollback.

## Hosts block (milestone 2)

`focusd` owns one block of lines in a hosts file, between two markers:

```
# >>> focusd managed block — do not edit
0.0.0.0 youtube.com
::1 youtube.com
0.0.0.0 www.youtube.com
::1 www.youtube.com
# <<< focusd managed block
```

- The block is appended at the end of the file when locked, and removed when
  open. Every line outside the markers is preserved byte-for-byte (a file with
  no trailing newline gains one when the block is added, and keeps it).
- Each host gets a `0.0.0.0` line and a `::1` line, so IPv6 cannot slip past.
  Hosts files have no wildcards, so every variant is listed by hand in
  `focus/config.example.toml`.
- `youtube` is the only category an override may drop.
- The writer refuses missing, symlinked, or non-regular files and malformed
  marker sequences. It checks for external changes just before an atomic
  replacement and retries from the current file if it detects a conflict.
  Stop `focusd` before editing the real hosts file by hand to avoid racing
  the final rename.
- The daemon rechecks the hosts file while running and restores the managed
  entries if an external edit removes them during a lock. An already-correct
  file needs no write.

Try it against a copy (never `/etc/hosts` in this milestone):

```bash
cp /etc/hosts /tmp/focus-hosts.copy
.venv/bin/python -m focus.hosts --path /tmp/focus-hosts.copy --state locked --print
.venv/bin/python -m focus.hosts --path /tmp/focus-hosts.copy --state open
```

`focus/hosts.py` will run as root in milestone 7, so read it by hand before
then.

## App watcher (milestone 3)

`focus/processes.py` provides the daemon's `AppWatcher`. The
watcher must run as the configured non-root desktop user with no extra
capabilities. During locked sweeps it finds Steam, Lutris, the Lutris game
wrapper, and their descendants under that account. It reads metadata and
sends SIGTERM through the same process-bound `/proc` handles, with children
signaled before their parents.

Keep one watcher across sweeps so it can retry verified games that outlive
their launcher. Passing an open state or closing the watcher releases its
retained handles. A game that detached before any sweep can identify its
launcher or wrapper may escape detection.

## Locking rules (milestone 1)

- Title keywords lock: `job search`, `french`, `project`, `workout`.
- Matching is case-insensitive substring; everything else is open.
- If blocks overlap, any locking block wins.
- If the feed cannot be fetched, use the last good cached copy; with no cache,
  stay open.
