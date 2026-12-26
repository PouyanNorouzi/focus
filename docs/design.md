# Focus app: calendar-driven blocker (design)

Status: draft for approval. Nothing is built yet.
Working name: `focus` (service: `focusd`).

## Intent and why
Pouyan wants to follow a strict schedule on days off and be able to completely lock in when needed. He already color-codes time blocks on Google Calendar. This app makes the calendar the single source of truth: when a focus block starts, distractions on his computer turn off by themselves, and when it ends they come back. Nobody has to remember to run a command or decide in the moment.

The setup is new, so there is no history of what pulls him away. The need is stated, not yet proven by failures. Treat the first weeks as a test (see Success).

## Goals
- Blocking starts and stops automatically from calendar blocks, on his Arch + Hyprland computer.
- Block websites: YouTube, Twitch, uflix.cc (and mirrors as they appear), daily games, plus Netflix, social media and similar.
- Block apps: Steam and Lutris (no other launchers) by stopping their processes during a block.
- Two kinds of category: hard-lock (cannot be opened during a block) and overridable. YouTube is the only overridable item. Overriding YouTube opens YouTube and nothing else.
- Waybar shows the current state and when it changes.
- A CLI for status and the YouTube override.

## Non-goals (for now)
- The Android phone. He is fine with it.
- A GUI. Wanted later, out of scope now. Keep the core (daemon plus CLI) separate from any front end so a GUI can be added without a rewrite.
- Other game launchers, other operating systems, editing the calendar, usage analytics (ActivityWatch covers that separately).
- NYT games (Wordle, Connections, Strands, Mini). The hosts file cannot block nytimes.com/games without blocking the news. LeechBlock NG in the browser keeps handling those.

## Anti-goals (my proposal)
- A crash, bad config or lost network must never leave him locked out of the whole internet or with a broken hosts file or DNS.
- It must not block things he needs for the work itself (job boards, documentation, his own project sites).
- A weak moment must not be able to defeat a hard-lock with one easy command.

## Constraints
- Platform: Arch Linux, Hyprland, Waybar, Zen Browser (separate "Focus" profile exists), LeechBlock NG stays alongside.
- Calendar source: the Google Calendar private iCal link (read-only, no OAuth). iCal does not carry event colors, so matching is by event title, not color.
- The hosts file cannot do wildcards or paths. Each YouTube host variant (youtube.com, www, m, music, youtu.be, youtube-nocookie and so on) has to be listed. Browser tabs and DNS caches may keep working until reloaded or flushed.
- Enforcement needs root. Do not make anything passwordless via sudoers while it lives in the home folder. Install root-owned.
- His shifts live on a separate "Work" calendar and change weekly. The app reads only his main calendar of focus blocks.

## Approaches considered
- A. Grow the current bash `focus` script with a systemd timer. Fastest, but categories and overrides get awkward in bash and hosts-file lists are hand-maintained.
- B. Small Python service with a config file (root systemd service, TOML categories, CLI over a socket, Waybar JSON). Cleaner, makes the override a real feature, easy to extend and to put a GUI on later. **Chosen by Pouyan.**
- C. B plus a local DNS blocker (dnsmasq) in place of the hosts file. Catches every subdomain but adds moving parts and can break DNS if misconfigured. Possible later swap if YouTube variants keep leaking.

## Design (approach B)
Parts:
1. `focusd`: root systemd service. Polls the iCal link about once a minute, keeps the last good copy, decides the current state, and enforces it.
2. `focus` CLI: talks to `focusd` over a local socket. Commands: `status` (human and `--json` for Waybar), `override youtube`, `on [minutes]`. No command exists to lower a hard-lock.
3. Config: root-owned TOML (for example `/etc/focus/config.toml`) with the calendar URL, the title keywords that mean "lock", and the category lists. The category lists can instead live in an optional root-owned `blocklist.toml` in the same directory, which holds nothing private. It replaces the lists in the config file. If it is broken or untrusted, `focusd` keeps running on the lists it would use without it and reports `blocklist` in the status errors. It is read only when the service starts; no command or socket request reloads it.
4. Waybar: a custom module that runs `focus status --json`, with a class for locked and open and a tooltip.

Behavior:
- Locking blocks (my proposal): job search, French, project, workout. Open (no blocking): wake, breakfast, lunch and other meals, flex, get ready, wind-down, and anything with no calendar block. If blocks overlap, any locking block wins.
- At a locking block's start: hosts-file entries (inside marked lines `focusd` owns) go on for all categories, and a watcher stops Steam and Lutris (and games they launch) while locked. At its end everything is removed and the hosts file is restored.
- YouTube override: the CLI asks, `focusd` waits, then YouTube entries come off. It ends at the block's end or after a time limit, whichever is first, and then YouTube is blocked again for the rest of the block.
- Manual `focus on [minutes]` works any time. Manual off is not available during a calendar lock.
- Failure behavior: if the calendar cannot be fetched, use the last good copy for events it already holds; if there is nothing cached, stay open. On start or stop of the service, reconcile the hosts file with the marked section so a crash never leaves stale entries.
- Emergency exit: stop the service as root. The [optional systemd stop guard](install.md#optional-stop-guard) refuses direct stops and restarts even under sudo, and restarts the daemon after a clean process exit. With the guard enabled, suspend its drop-in and reload systemd before stopping the service. The one exception is the [update script](install.md#update-an-existing-install), which lifts the guard for the restart when the package changed, even during a lock, and then restores it. The guard adds friction to an impulsive stop while preserving the desktop account's sudo access.

Waybar sketch:
```
🔒 Project until 5:30
🔒 Project until 5:30 (youtube open 4:50)
🔓 Flex, locks 6:30
```

### Optional Hyprland bedtime lighting

The main calendar also drives display lighting. The `Wind-down` event starts
the first preset, its end starts the bedtime preset, and the next timed
`Wake up` event restores daytime lighting. The bedtime preset requires a
wake event within 16 hours of the wind-down end. Titles match case-insensitively
and can include notes after a comma or colon. The authorized `status` response
exposes the display phase derived from the same live or cached calendar.

A separate desktop user service applies Hyprsunset color temperature and
optionally dims configured monitors through DDC/CI. It records and restores
each monitor's pre-wind-down brightness. If `wind_down_contrast` and
`bedtime_contrast` are configured, it also sets those exact contrast percents
and restores each monitor's pre-wind-down contrast in the same way. If it cannot read the phase from
focusd, it keeps the last known phase for four polls (about a minute) before
treating the phase as unknown, which lights like daytime. A focusd restart at
night therefore doesn't flash daytime lighting. See the
[activation and rollback instructions](install.md#bedtime-lighting).

The companion is the only program that writes Hyprsunset temperature, gamma
and DDC brightness and contrast. Desktop shells show and change night light
and monitor brightness and contrast through it and never call
`hyprctl hyprsunset` or `ddcutil` themselves. It serves a user socket at
`$XDG_RUNTIME_DIR/focus/display.sock` (mode 0600, same-user peers only) that
accepts only a status request, a manual night light request (`on`, `off`
or `toggle`), a manual night light temperature request (whole kelvin), a
brightness request and a contrast request (each an output name and a
percent). This
socket is separate from focusd's root socket, which still accepts only
`status`, `override youtube` and `on`.

Shell brightness precedence:
- Monitors with a configured output name are read every
  `brightness_read_seconds` (default 30), so shells see changes made with the
  monitor's buttons. Reads never correct anything.
- By day a shell may set any brightness. It replaces a saved brightness that
  has not been restored yet.
- During wind-down and bedtime the preset wins, but a shell may dim further:
  values up to the preset level are applied and kept until the next change of
  lighting phase; higher values are refused. Like manual night light, this
  setting is in memory only.

Shell contrast follows the same rules as brightness. It is read on the same
schedule. When contrast levels are configured, wind-down and bedtime set them
(never above the monitor's daytime contrast), and a shell may only go lower
until the next phase change. The wake event restores the daytime contrast.
Without contrast levels the calendar never changes contrast, and a shell may
set any value at any time. A monitor without contrast control is reported as
such, not as a DDC failure.

Manual night light precedence:
- During daytime (including while focusd or its calendar is unavailable),
  manual night light can be turned on and off freely. It sets only the color
  temperature. It never changes gamma or DDC brightness.
- By day a shell may also choose the manual temperature, from 2500 K to
  6000 K. Choosing it never turns night light on or off; while it is on, the
  new temperature applies at once. Until a shell chooses one, the configured
  `night_light_temperature` (default 4000 K) is used.
- During wind-down and bedtime the calendar preset wins. Manual requests,
  including a temperature change, are refused and status reports the preset.
- Manual night light turns itself off at the next change of lighting phase,
  so the day after a `Wake up` event starts neutral. On a night with no
  wind-down event it stays on until the next phase change.
- Whether manual night light is on is in memory only. A companion stop
  restores neutral lighting, and a restart starts with manual night light off.
  The chosen temperature is saved and survives restarts and reboots.

## Calls made without Pouyan (change any of these)
- Python for the service. It fits his existing tooling; use an iCal library that handles recurring events.
- Matching by event title keywords, because iCal has no colors.
- Which blocks lock (list above), and ignoring the Work calendar.
- Override friction: a 5 minute wait plus typing a short reason, logged to a file for the Friday review, lasting at most 30 minutes or until the block ends. He has not chosen this yet.
- Manual off is blocked during a calendar lock.
- The CLI socket allows only `status`, `override youtube` and `on`, so no password-free command can weaken a hard-lock.

## Success
- Within about a minute of a locking block starting, the blocked sites fail to load in Zen and Steam and Lutris are stopped. At the block's end everything returns.
- Waybar shows the right state and time.
- YouTube override works, expires on time, and touches nothing else.
- Survives reboot. Fetch failure and a crash leave no stale blocking.
- After a week of real use: if the same block keeps getting overridden or skipped, change the block or the category, not the person.

## Left to the builder
Code layout, exact domain and process-name lists, polling interval, Waybar JSON fields, the install script and systemd hardening, how to deal with tabs that keep working after a block starts, and tests.
