# focus

Calendar-driven distraction blocker for one Arch Linux + Hyprland + Waybar
user. When a focus block on the main Google Calendar starts, blocked sites and
apps go away; when it ends, they come back.

The full design is in [`docs/design.md`](docs/design.md). The rules and
milestones are in [`AGENTS.md`](AGENTS.md).
The [build plan](docs/build-plan.md) tracks implementation and the next review.

## Status

Milestones 1–3 cover the calendar parser, the temporary-file hosts writer,
and a standalone Steam and Lutris watcher. Milestone 4 adds a TOML loader.
The current CLI runs the calendar parser.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

## Run

```bash
export FOCUS_CALENDAR_URL='https://calendar.google.com/calendar/ical/.../basic.ics'
.venv/bin/python -m focus
# locked until 2026-11-25 18:48 (Project)
```

Prefer the environment variable over `--url` so the private link does not show
up in `ps`. Exporting it still lands in your shell history, so source a
gitignored env file (or prefix the command with a space) if that matters. The
cache defaults to `~/.cache/focus/calendar.ics`; override it with
`FOCUS_CACHE`.

Use the **main** calendar's private iCal URL, not a combined feed, so the Work
calendar stays out. Never commit the URL or the cache.

## Tests

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check focus tests
.venv/bin/ruff format --check focus tests
```

## TOML configuration (milestone 4)

Copy [the example](focus/config.example.toml) to a local `config.toml` and
run `chmod 600 config.toml`, then enter the private iCal URL for the main
calendar under `[calendar]`. Keep the file out of Git. The other calendar settings, the hosts path, the
category lists, and the YouTube wait and duration are optional. Time settings
are in seconds.

A category specified in the file replaces its default list. Each hostname
belongs to one category. The `youtube` category accepts the reviewed
hostnames in the example. The other categories stay blocked during a YouTube
override.

For development, set `[hosts].path` to an absolute path to a temporary copy
and load the file with `load_config(Path("config.toml"), development=True)`
from `focus.config`. The loader reads settings only. The development
commands above still use their existing flags and environment variables.

The future service will read `/etc/focus/config.toml`. Install will place it
in a root-owned directory with the file owned by root and mode `0600`.
Review `focus/config.py` before it runs as root.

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
- A missing, symlinked or non-regular hosts file is refused, never created.
  A managed block with no end marker is refused too, rather than guessing
  where our lines stop and deleting what follows. Writes are atomic and keep
  the file's mode and owner.
- Applying the same state twice writes nothing, so polling every minute does
  not churn the file.

Try it against a copy (never `/etc/hosts` in this milestone):

```bash
cp /etc/hosts /tmp/focus-hosts.copy
.venv/bin/python -m focus.hosts --path /tmp/focus-hosts.copy --state locked --print
.venv/bin/python -m focus.hosts --path /tmp/focus-hosts.copy --state open
```

`focus/hosts.py` will run as root in milestone 7, so read it by hand before
then.

## App watcher (milestone 3)

`focus/processes.py` provides an `AppWatcher` for the future daemon. The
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
