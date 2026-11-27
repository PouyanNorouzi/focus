# focus

Calendar-driven distraction blocker for one Arch Linux + Hyprland + Waybar
user. When a focus block on the main Google Calendar starts, blocked sites and
apps go away; when it ends, they come back.

The full design is in [`docs/design.md`](docs/design.md). The rules and
milestones are in [`AGENTS.md`](AGENTS.md).

## Status

Milestone 1 only: parse the main calendar's private iCal feed and print
`locked`/`open` and until when. Nothing touches `/etc/hosts`, Steam, Lutris,
systemd, or the network beyond fetching the feed.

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

## Locking rules (milestone 1)

- Title keywords lock: `job search`, `french`, `project`, `workout`.
- Matching is case-insensitive substring; everything else is open.
- If blocks overlap, any locking block wins.
- If the feed cannot be fetched, use the last good cached copy; with no cache,
  stay open.
