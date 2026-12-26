# Install focusd on Arch Linux

Review [the unit](../deploy/focusd.service), [the CLI wrapper](../deploy/focus),
[the display wrapper](../deploy/focus-display),
[the cleanup entry point](../focus/recovery.py),
[the update script](../deploy/update-focus),
and the root-facing paths in [the daemon](../focus/daemon.py),
[configuration loader](../focus/config.py), and [hosts writer](../focus/hosts.py)
before running privileged commands. The daemon and calendar helper run as root.
The launcher watcher drops to the configured desktop user.

## Build and stage

From the repository root, use Arch's system Python and the development virtual
environment. Arch's `python`, `python-pip`, `util-linux`, and `systemd` packages
provide the runtime and tools.

```sh
focus_stage=$(mktemp -d)
.venv/bin/python -m pip wheel --wheel-dir "$focus_stage/wheels" .
/usr/bin/python -m venv "$focus_stage/venv"
"$focus_stage/venv/bin/python" -m pip install --no-index --only-binary=:all: \
  --find-links "$focus_stage/wheels" focus
"$focus_stage/venv/bin/python" -m pip check
"$focus_stage/venv/bin/python" -I -m focus.daemon --help
"$focus_stage/venv/bin/python" -I -m focus --help
sed -e "s|/opt/focus/venv/bin/python|$focus_stage/venv/bin/python|g" \
  -e "s|/opt/focus/focusd-cleanup|$focus_stage/focusd-cleanup|g" \
  deploy/focusd.service > "$focus_stage/focusd.service"
cp "$focus_stage"/wheels/focus-*.whl "$focus_stage/recovery.whl"
sed "s|/opt/focus/recovery.whl|$focus_stage/recovery.whl|g" \
  deploy/focusd-cleanup > "$focus_stage/focusd-cleanup"
chmod 0755 "$focus_stage/focusd-cleanup"
"$focus_stage/focusd-cleanup" --help
systemd-analyze verify "$focus_stage/focusd.service"
```

## Install and test with a hosts copy

Run this section only after explicit approval for sudo and systemd installation.
These commands assume a first install. If an install, config, or unit already
exists, stop here and review those files before replacing anything.
Use `/usr/local/bin/focus` explicitly throughout verification. An older
`focus` script earlier on your PATH can have its own hosts block and timer.
Check that any legacy blocker is inactive before switching to the real hosts
file.

```sh
sudo install -d -o root -g root -m 0755 /opt/focus
sudo install -d -o root -g root -m 0700 /opt/focus/wheels /etc/focus
sudo install -o root -g root -m 0600 "$focus_stage"/wheels/*.whl /opt/focus/wheels/
sudo /usr/bin/python -I -m venv /opt/focus/venv
sudo /opt/focus/venv/bin/python -I -m pip --isolated install --no-index \
  --only-binary=:all: --find-links /opt/focus/wheels focus
sudo /opt/focus/venv/bin/python -I -m pip check
sudo install -o root -g root -m 0600 "$focus_stage/recovery.whl" /opt/focus/recovery.whl
sudo install -o root -g root -m 0755 deploy/focusd-cleanup /opt/focus/focusd-cleanup
sudo install -o root -g root -m 0755 deploy/focus /usr/local/bin/focus
sudo install -o root -g root -m 0755 deploy/focus-display /usr/local/bin/focus-display
sudo install -o root -g root -m 0644 deploy/focusd.service /etc/systemd/system/focusd.service
sudo install -o root -g root -m 0644 /etc/hosts /etc/focus/hosts.stage
sudo install -o root -g root -m 0600 focus/config.example.toml /etc/focus/staging.toml
sudo install -d -o root -g root -m 0755 /etc/systemd/system/focusd.service.d
sudo install -d -o root -g root -m 0700 /var/lib/focus-staging
```

Edit `/etc/focus/staging.toml` with `sudoedit`. Set `[calendar].url` to
`https://127.0.0.1:1/calendar.ics`, `[hosts].path` to
`/etc/focus/hosts.stage`, and `[apps].desktop_user` to your login name.
For quick checks set `poll_interval_seconds = 2` and set the YouTube
wait and duration to 5 and 15 seconds in the staging config.

Create `/etc/systemd/system/focusd.service.d/staging.conf` with `sudoedit`.

```ini
[Service]
Environment=FOCUS_CONFIG_PATH=/etc/focus/staging.toml
Environment=FOCUS_HOSTS_PATH=/etc/focus/hosts.stage
StateDirectory=
StateDirectory=focus-staging
StateDirectoryMode=0700
```

After reloading systemd, run
`systemctl show focusd.service -p Environment -p StateDirectoryMode`.
Confirm the staging TOML, the hosts-copy path, and mode `0700` are active
before starting the unit. Resetting `StateDirectory` also resets its mode.
Add the [Waybar module](../README.md#waybar) to your desktop configuration
and reload Waybar before checking its display.

Seed the test cache with a two-minute Project block so the service can start
locked even though the synthetic URL cannot be fetched. Repeat from a stopped
service whenever a fresh block is needed.

```sh
{
  printf '%s\n' BEGIN:VCALENDAR VERSION:2.0 'PRODID:-//focus//staging//EN' BEGIN:VEVENT
  printf '%s\n' UID:focus-stage@example.invalid "DTSTART:$(date -u +%Y%m%dT%H%M%SZ)"
  printf '%s\n' DURATION:PT2M SUMMARY:Project END:VEVENT END:VCALENDAR
} > "$focus_stage/calendar.ics"
sudo install -o root -g root -m 0600 "$focus_stage/calendar.ics" /var/lib/focus-staging/calendar.ics
sudo systemctl daemon-reload
sudo systemctl start focusd.service
```

- Give the daemon a few seconds to load the cache and open its socket after
  systemd starts it. Confirm `/usr/local/bin/focus status` reports a cached lock and the Waybar
  module displays it. Check that the copy has just one managed block. During
  the lock, use a disposable Steam or Lutris session to check that it closes.
- Run `/usr/local/bin/focus override youtube`, enter a test reason, and inspect the copy
  before the wait, while YouTube is open, and after expiry. Verify the hard-lock
  entries stay in place and the block disappears when the event ends.
- During a fresh lock, run
  `sudo systemctl kill --kill-whom=main --signal=SIGKILL focusd.service`.
  Watch the copy through the restart delay. The block should disappear before
  the restarted daemon reapplies the cached lock. Confirm with the unit journal
  and the managed markers.
- Run `sudo systemctl restart focusd.service`, then
  `sudo systemctl stop focusd.service`. Check the stopped unit stays inactive,
  the socket is gone, and `sudo cmp /etc/hosts /etc/focus/hosts.stage` succeeds
  if the original file ends with a newline. The writer adds a final newline to
  a file that lacks one.

## Optional stop guard

The [stop guard drop-in](../deploy/focusd.service.d/60-stop-guard.conf) applies
only to `focusd.service`. It refuses a direct stop or restart even under sudo.
It also restarts the daemon after an unexpected clean exit, subject to the
unit's existing restart delay and rate limit. Normal shutdown still stops
the service and runs its cleanup.
The [update script](#update-an-existing-install) lifts the guard while it
restarts focusd, and then restores it.

For the first installation, review the drop-in and get explicit approval for
sudo and systemd changes. From the repository root, install it and confirm
the effective settings:

```sh
sudo install -D -o root -g root -m 0644 deploy/focusd.service.d/60-stop-guard.conf \
  /etc/systemd/system/focusd.service.d/60-stop-guard.conf
sudo systemctl daemon-reload
systemctl show focusd.service -p RefuseManualStop -p Restart
```

Expect `RefuseManualStop=yes` and `Restart=always`.

### Emergency stop and maintenance

Suspend the guard and stop the service:

```sh
sudo mv /etc/systemd/system/focusd.service.d/60-stop-guard.conf \
  /etc/systemd/system/focusd.service.d/60-stop-guard.conf.disabled
sudo systemctl daemon-reload
sudo systemctl stop focusd.service
```

After maintenance, restore the guard and start the service:

```sh
sudo mv /etc/systemd/system/focusd.service.d/60-stop-guard.conf.disabled \
  /etc/systemd/system/focusd.service.d/60-stop-guard.conf
sudo systemctl daemon-reload
sudo systemctl start focusd.service
```

### Verify against the hosts copy

With the staging paths active, start the service with a fresh cached Project
block and the guard enabled.

- Run `sudo systemctl stop focusd.service` and
  `sudo systemctl restart focusd.service`. Both should report refusal. Verify
  the unit remains active and the managed entries stay in the hosts copy.
- Run `sudo systemctl kill --kill-whom=main --signal=SIGTERM focusd.service`.
  Verify in the journal that the daemon exits and restarts after the configured
  delay, then check that it reapplies the cached lock to the hosts copy.
- Follow the emergency stop above. Verify the unit stays inactive beyond the
  restart delay and the managed entries clear from the copy. Restore the
  guard and start the service while the cached block is active. Verify the
  managed entries return.
- For an approved reboot test, use a cached block long enough to span the
  reboot. With the staging settings and guard still active, enable the
  service for boot and reboot. Confirm the unit stopped cleanly in the
  previous boot's journal and reapplies the lock after boot. Suspend the
  guard and stop the unit before switching out of staging.

## Switch to real enforcement

Get explicit approval to write to `/etc/hosts` before this step. Keep the
service stopped, save a private backup, and replace the staging settings.

```sh
sudo install -o root -g root -m 0600 /etc/hosts /etc/focus/hosts.before-focusd
sudo install -o root -g root -m 0600 focus/config.example.toml /etc/focus/config.toml
sudoedit /etc/focus/config.toml
```

Enter the main calendar's private iCal URL directly in the editor, set the
desktop login name, and leave the hosts target at `/etc/hosts`. Remove the
staging drop-in, run `sudo systemctl daemon-reload`, and start the service.
Use a real calendar lock to check that Zen blocks the expected domains on
reload, Steam and Lutris close, and Waybar reports the transition. Check that
the managed block clears at the end. Test the emergency stop during a lock
with `sudo systemctl stop focusd.service`. If you staged the optional guard,
restore it after this test. Then run
`sudo systemctl enable --now focusd.service` and verify the service, CLI, and
hosts state after an approved reboot.

## Site blocklist file

The site lists can live in `/etc/focus/blocklist.toml`, apart from the private
calendar URL, so a copy can be kept in another repository. It holds one
`[categories]` table in the same format as `config.toml` and nothing else. See
[the complete example](../deploy/blocklist.example.toml).

The file must be a regular file (not a symlink), owned by root and writable
only by root. Use mode 0644. focusd looks for `blocklist.toml` in the directory
of the config file it uses, so a staging config in `/etc/focus` uses it too.

- **Missing:** the lists come from `[categories]` in `config.toml`, or the
  packaged defaults.
- **Valid:** it replaces `[categories]` in `config.toml`. The two are never
  merged. That table must still be valid while it is there.
- **A category is left out:** that category gets its packaged default list.
- **A site is listed twice:** in one category the repeat is dropped. In two
  categories the file is refused.
- **Refused** (empty, no categories, not valid, a symlink, wrong owner or
  mode): focusd still runs, with the lists it would use if the file were
  missing. These may be shorter than yours. The reason is in the journal,
  `errors` in the status reply includes `blocklist`, `focus status` shows
  `enforcement degraded: blocklist`, and Waybar shows `degraded`.

### Check and apply a change

Check a candidate file as your desktop user. This needs no root, calendar URL
or running service, and exits with 0 for a valid file, 1 for an invalid or
unreadable one, and 2 for wrong usage. It doesn't check owner or mode.

```sh
/opt/focus/venv/bin/python -I -m focus.blocklist_check blocklist.toml
```

`/etc/focus` is private, so comparing needs sudo. Then install the file:

```sh
sudo diff /etc/focus/blocklist.toml blocklist.toml
sudo install -o root -g root -m 0644 blocklist.toml /etc/focus/blocklist.toml
```

Reboot to apply it. focusd reads the file only when it starts, and no command
reloads it. After the reboot, check which lists are in use:

```sh
focus status
sudo journalctl -u focusd.service -b | grep -E 'site lists|refused'
```

Expect `site lists from blocklist.toml` and no `refused` line.

### Move the lists out of config.toml

Copy only the `[categories]` table into a new file. The calendar URL is in
another table and is not printed:

```sh
sudo awk '/^[[:space:]]*\[/ { keep = /^[[:space:]]*\[categories\]/ } keep' \
  /etc/focus/config.toml > blocklist.toml
```

Read the result, then check, install and reboot as above. If the check fails
because no category is listed, `config.toml` has no such table: start from the
example instead. Until you remove the old table, the journal says
`site lists from blocklist.toml, ignoring [categories] in config.toml`. Once
you see that, you can delete the table with `sudoedit /etc/focus/config.toml`.
If you keep it, it is the fallback for a missing or refused `blocklist.toml`.

## Update an existing install

Review the changes first. Then run the update script from the repository root
as your desktop user, not with sudo. It asks for sudo only for the root-owned
steps:

```sh
deploy/update-focus
```

The script compares the checkout with the install and changes only what
differs. If nothing does, it prints `Already up to date` and doesn't use sudo.

1. It builds a wheel with the system Python and compares its contents with the
   package in `/opt/focus/venv`.
2. If the package changed, it reinstalls it, runs `pip check`, and copies the
   same wheel to `/opt/focus/recovery.whl` (root-owned, 0600), so cleanup after
   a stop matches the installed package.
3. It reinstalls `/opt/focus/focusd-cleanup`, `/usr/local/bin/focus` and
   `/usr/local/bin/focus-display` (root-owned, 0755), each only if it changed.
4. If the package changed, it restarts focusd with
   `sudo systemctl restart focusd.service` if it was running, and checks a few
   seconds later that it still is. It restarts the companion with
   `systemctl --user try-restart focus-display.service` as you. A service that
   was stopped stays stopped. A changed wrapper alone needs no restart.

The restart briefly lifts an active lock: cleanup removes the managed block,
and the new daemon puts it back from the cached calendar within seconds.
A manual `focus on` lock is kept only in memory, so the restart ends it. Run
`focus on` again after the update if you still want it.
The script doesn't install unit files, drop-ins or configuration. If those
changed, review and install them by hand and run `sudo systemctl daemon-reload`.

If an update fails or is interrupted, run the script again. A root-owned
`/opt/focus/update-pending` marks an unfinished package update, so the next run
repeats the install and the restarts even if the files already match. It also
starts focusd again if it was running before the unfinished update.

The script can't tell if an older version of it, or a manual `pip install`,
stopped halfway. To repeat the full install and restart in that case, run
`sudo touch /opt/focus/update-pending` and then the script.

### Updates with the stop guard

If the [stop guard](#optional-stop-guard) is active, the script lifts it just
for the focusd restart, including during a lock. It adds a temporary override,
`/run/systemd/system/focusd.service.d/70-update-focus.conf`, reloads systemd,
restarts focusd, then removes the override and reloads again. One root process
does all of this and ignores Ctrl-C and a closed terminal, so the override is
removed even if the restart fails. The guard's own file is never touched. If
that process is killed outright, the override lasts until the next run or
reboot.

If the script reports that it could not restore the guard, remove the override
and check the settings:

```sh
sudo rm -f /run/systemd/system/focusd.service.d/70-update-focus.conf
sudo systemctl daemon-reload
systemctl show focusd.service -p RefuseManualStop -p Restart
```

Expect `RefuseManualStop=yes` and `Restart=always`. Then run the script again
to finish the update, and check `/usr/local/bin/focus status`.

## Arch Python upgrades

If the stop guard is enabled, use the
[maintenance procedure](#emergency-stop-and-maintenance) to suspend it and stop
the service. Stop and disable the service before upgrading the system Python
to a new minor version. After the upgrade, rebuild the wheelhouse with the new
interpreter, replace the root-owned virtual environment using the installation
steps above, and verify `pip check` and both isolated module entry points.
Re-enable and start the service after those checks pass, restoring the guard
if you suspended it. Keep `/opt/focus/recovery.whl` in sync with the installed
package on upgrades. Post-stop cleanup uses that wheel and the system Python,
so it can run when the virtual environment is broken.

## Stop or roll back

If the stop guard is enabled, follow the
[emergency stop procedure](#emergency-stop-and-maintenance) first. Run
`sudo systemctl disable --now focusd.service` before removing the unit or
installed Python files. Use `sudo journalctl -u focusd.service -b` to diagnose
startup or cleanup failures. If a managed block remains, review the error and
use `sudoedit /etc/hosts` to remove only the lines from the begin marker through
the end marker. For malformed markers, compare with the private backup to
identify the owned lines before editing. Keep the service stopped while
editing hosts by hand, and preserve other changes made since the backup.
Keep private config, state, and backups outside the repository.

## Bedtime lighting

Review the root-facing calendar, calendar worker, config, and status changes
before updating the deployed Focus package. The desktop companion runs from
that package as the Hyprland session user. The new status field is
`display_phase` and can be `day`, `wind_down`, `bedtime`, or null while the
daemon has no calendar data.

For physical brightness, run `ddcutil detect --brief` in the desktop session.
Use the reported manufacturer, full model name, and serial for each supported
display in `~/.config/focus/display.toml`. Start from
[the display config example](../deploy/display.example.toml). To confirm
access, use `ddcutil --sn YOUR_SERIAL --brief getvcp 10`. Without a configured
monitor the companion uses Hyprsunset gamma for dimming. With mixed DDC/CI
availability, gamma stays neutral while any monitor is controlled in hardware,
so a monitor whose DDC fails keeps its brightness. Status lists it under
`ddc_unavailable`.

The companion finds each monitor's I2C bus once with `ddcutil detect` and
then addresses it by bus, so a call takes about a tenth of a second of CPU.
Before each call it checks in `/sys` that the bus's adapter (its name and
place in the device tree) and the connector's EDID are unchanged; after a
cable swap, an unplug, renumbered buses or a failed call it detects again (a
few tenths of a second). A monitor that detect doesn't list, for example one
that is asleep, is selected by manufacturer, model and serial, as before, and
detect looks for it again after five minutes. Shell brightness writes skip
ddcutil's read-back, except one that replaces a saved daytime level;
calendar dimming and restores always keep it. The companion uses DDC for a monitor when the lighting phase changes and
otherwise at most every `ddc_check_minutes` (default 5, from 1 to 60). A brightness change made
with the monitor's own buttons during wind-down or bedtime, or a monitor whose
DDC comes back, is corrected up to that long after it happens. Stopping the
companion restores saved brightness at once.

Contrast (VCP 0x12) can follow the calendar too. Set `wind_down_contrast` and
`bedtime_contrast` in `display.toml` to the exact contrast percents you want
(both or neither, from 1 to 100, bedtime at most wind-down). At wind-down the
companion saves each monitor's contrast and sets the configured value, never
raising a monitor above its daytime contrast; the wake event restores it, and
stopping the companion restores it at once. Saved contrast is kept in
`${XDG_STATE_HOME:-$HOME/.local/state}/focus/contrast.json`, handled like
`brightness.json` below. Without these keys the calendar never changes
contrast. To check a monitor, use `ddcutil --sn YOUR_SERIAL --brief getvcp 12`:
`VCP 12 C 75 100` means it has contrast control, `VCP 12 ERR` that it has none
(or that it did not answer).

To let a desktop shell show and set a monitor's brightness, add its Hyprland
output name, such as `output = "DP-1"`, to that monitor's entry (the `DRM
connector` line of `ddcutil detect --brief`, without the `card1-` prefix).
Monitors with an output are also read every `brightness_read_seconds`
(default 30, from 5 to 300), so a change made with the monitor's buttons shows
up in the shell that long after it happens. These reads never correct
anything.

After review and approval to activate the integration:

1. Deploy the updated Focus package with the
   [update script](#update-an-existing-install).
2. Back up `~/.config/hypr/hyprsunset.conf`. Remove all of its profiles so
   they don't override the calendar, and keep only the gamma limit.

   ```ini
   max-gamma = 150
   ```

   Don't keep even a single neutral profile: Hyprsunset switches to each
   profile at its time every day, so a `time = 00:00` profile resets the
   screen to neutral each midnight until the companion's next check. With no
   profiles Hyprsunset starts at its default 6000 K, and the companion sets the
   calendar's lighting on its first check a few seconds later.

3. Copy [the user unit](../deploy/focus-display.service) to
   `~/.config/systemd/user/focus-display.service`, run
   `systemctl --user daemon-reload`, and restart Hyprsunset with
   `systemctl --user restart hyprsunset.service`. Enable and start the companion
   with `systemctl --user enable --now focus-display.service`.
4. Check `journalctl --user -u focus-display.service` during the first transition.
   The service checks calendar status about every 15 seconds. If focusd can't
   be read, it keeps the last known phase for four checks (about a minute),
   then returns to daytime lighting.

To roll back, run `systemctl --user disable --now focus-display.service` with
the configured monitors awake so it can restore their brightness. If a monitor
is disconnected, reconnect it and let the companion reconcile during daytime
before removing its configuration. Saved brightness is kept in
`${XDG_STATE_HOME:-$HOME/.local/state}/focus/brightness.json` until restored.
If that file is corrupt, the companion logs it, moves it to
`brightness.json.invalid` and starts with nothing saved. Until the next
daytime phase it leaves those monitors' brightness alone (gamma dims instead
when no monitor is dimmed through DDC), so a dimmed level never becomes the
daytime brightness. Monitors that were dimmed then stay dimmed until you set
their brightness by hand; the moved file still holds the old values. A file
that can't be read (wrong owner or mode, or a directory) is logged and moved
aside the same way. `contrast.json` works the same way
for contrast.
Restore the backed-up Hyprsunset config and restart Hyprsunset.

### Manual night light for desktop shells

Set the default manual temperature in `~/.config/focus/display.toml` with
`night_light_temperature = 4000` (an integer from 1000 to 6500, default
4000; a value outside 2500 to 6000 is logged and moved to the nearer end). A desktop shell can choose another temperature (see below); its choice
is saved and used instead. Manual night light changes only the color
temperature.

The install steps and the [update script](#update-an-existing-install) put
the companion's command wrapper at `/usr/local/bin/focus-display`, next to
`focus` (review [the wrapper](../deploy/focus-display)).

A desktop shell polls the status and sends toggles. It must never call
`hyprctl hyprsunset` itself.

```sh
/usr/local/bin/focus-display status --json
/usr/local/bin/focus-display night-light toggle   # or: on, off
/usr/local/bin/focus-display night-light-temperature 3500   # whole kelvin
```

`status --json` always exits 0 and prints one line:

```json
{"available": true, "phase": "day", "night_light": "manual", "temperature": 4000, "ddc_unavailable": [], "brightness": {}, "night_light_temperature": 4000, "night_light_range": {"min": 2500, "max": 6000}, "contrast": {}}
```

- `available` is false when the companion is not running or Hyprsunset is
  unreachable.
- `phase` is `day`, `wind_down`, `bedtime`, or null when focusd or its
  calendar data is unavailable. When focusd can't be read, the last known
  phase is kept for about a minute before it becomes null.
- `night_light` is `off`, `manual`, `wind_down`, or `bedtime`.
- `temperature` is the applied Kelvin value, or null when neutral.
- `ddc_unavailable` lists the model names of configured monitors whose last
  DDC/CI call failed, so their brightness was not changed. It is empty when
  every monitor answers or the companion is unreachable. Shells should accept
  a status without it from an older companion, and ignore keys they don't know.
- `brightness` maps each monitor with an `output` to
  `{"percent": P, "limit": L}`, and is `{}` when the companion is unreachable.
  `percent` is the current brightness from 0 to 100, or null while it is
  unknown (not read yet, or the last DDC call failed). `limit` is the highest
  percent a set may ask for: 100 by day, the preset level during wind-down and
  bedtime, or null when no set is possible yet. Shells should accept a status
  without `brightness` from an older companion.
- `night_light_temperature` is the chosen manual temperature in kelvin: the
  value manual night light uses whenever it is on. It is shown while night
  light is off and during wind-down and bedtime too, and is null when the
  companion is unreachable.
- `night_light_range` is `{"min": 2500, "max": 6000}`, the temperatures a
  shell may choose, or null when the companion is unreachable. Shells should
  accept a status without these two keys from an older companion.
- `contrast` maps each monitor with an `output` to
  `{"supported": S, "percent": P, "limit": L}`, and is `{}` when the companion
  is unreachable. `supported` is true when the monitor reported its contrast,
  false when it answers DDC but has no contrast control, and null until it has
  been read. `percent` and `limit` work like brightness: `percent` is the
  current contrast from 0 to 100 (null while unknown or unsupported), and
  `limit` is the highest percent a set may ask for (100 by day or when the
  calendar doesn't manage contrast, the preset during wind-down and bedtime,
  null when no set is possible). The allowed range is 0 to `limit`. Shells
  should accept a status without `contrast` from an older companion.

### DDC brightness for desktop shells

The shell reads brightness from `status --json` (above) and sets it with:

```sh
/usr/local/bin/focus-display brightness DP-1 45   # output name, whole percent 0-100
```

It prints the resulting status JSON on one line. An accepted value is in
that status at once; the companion writes it to the monitor within about a
second and writes only the latest value when several arrive while one is in
progress. Send at most one request every 300 ms per monitor. If the write
fails, the monitor shows up in `ddc_unavailable` and its `percent` becomes
null. Exit codes:

- 0: accepted.
- 1: the companion is unreachable (the unavailable status is printed).
- 2: refused because a calendar preset is active and the value is above
  `limit`.
- 3: not accepted: the percent is not a whole number from 0 to 100 (nothing
  is printed on stdout), no monitor has that output, its brightness is not
  known yet, or the companion is busy. A retry is safe.

During wind-down and bedtime the preset wins, as it does for night light, but
a shell may dim further: any value up to `limit` is applied and kept until the
next change of lighting phase. At the next phase (bedtime, or the wake event)
the companion applies that phase's level, and the wake event restores each
monitor's brightness from before wind-down. A value set by day replaces a
saved brightness that the companion has not been able to restore yet.

### DDC contrast for desktop shells

The shell reads contrast from `status --json` (above) and sets it with:

```sh
/usr/local/bin/focus-display contrast DP-1 70   # output name, whole percent 0-100
```

It works like `brightness`: the reply is the resulting status JSON on one
line, an accepted value is in it at once, the companion writes it within
about a second without a read-back, and only the latest value is written
when several arrive. Send at most one request every 300 ms per monitor, one
at a time. If the write fails, the monitor's contrast `percent` becomes null
(it is not added to `ddc_unavailable`, which is about brightness). Exit codes:

- 0: accepted.
- 1: the companion is unreachable (the unavailable status is printed).
- 2: refused because a calendar preset is active and the value is above
  `limit`.
- 3: not accepted: the percent is not a whole number from 0 to 100 (nothing
  is printed on stdout), no monitor has that output, its contrast is not
  known yet, or the companion is busy. A retry is safe.
- 4: the monitor has no contrast control (`supported` is false). Retrying
  won't help until the status shows it as supported.

During wind-down and bedtime, with contrast levels configured, any value up
to `limit` is applied and kept until the next change of lighting phase. A
value set by day replaces a saved contrast that the companion has not been
able to restore yet. The companion itself never saves the contrast a shell
chose; the monitor keeps it, usually across power cycles.

`night-light` applies the change before replying and prints the resulting
status JSON. Exit codes:

- 0: applied.
- 1: the companion is unreachable (the unavailable status is printed).
- 2: refused because a calendar preset is active.
- 3: not applied because Hyprsunset is unavailable or the companion is busy.

On 2 and 3 night light was not changed, so a retry is safe. The companion answers
requests on their own thread, so a slow calendar or DDC poll doesn't delay
them.

### Manual night light temperature for desktop shells

`night-light-temperature KELVIN` chooses the manual temperature, within
`night_light_range` from the status. It never turns night light on or off.
While manual night light is on, the new temperature is applied before the
reply; while it is off, it is only saved. It prints the resulting status JSON
on one line, like `night-light`. Exit codes:

- 0: chosen (and applied, if night light is on).
- 1: the companion is unreachable (the unavailable status is printed).
- 2: refused because a calendar preset is active.
- 3: not changed: the argument is not a whole number (nothing is printed on
  stdout), it is outside `night_light_range`, Hyprsunset is unavailable while
  night light is on, the choice could not be saved, or the companion is busy.

On 2 and 3 nothing was saved, and nothing on screen changed, with one rare
exception: if the save fails while night light is on and the old temperature
can't be put back on screen either, the screen and the status show the new
temperature, but it is not saved. Any exit is safe to retry: choosing the
same temperature twice has the same effect as once. Send one request at a
time (wait for the previous command to exit), at most one every 100 ms, and
only the latest value. A faster or overlapping request waits its turn; if it
waits more than half a second it gets exit 3 and changes nothing.

The choice lasts across phase changes, companion restarts and reboots; only
on/off resets at the next phase change. It is saved in
`${XDG_STATE_HOME:-$HOME/.local/state}/focus/night-light.json` as
`{"temperature": 3500}`, next to `brightness.json`. To go back to the
configured `night_light_temperature`, stop the companion, delete that file
and start it again, or simply choose the value again. A corrupt or
out-of-range file is moved to `night-light.json.invalid`, logged, and the
configured temperature is used. A file that can't be read is logged and
ignored the same way, so it never stops the companion.

To try it without touching the real display, put fake `hyprctl` and
`ddcutil` scripts first on `PATH` (the fake `hyprctl` should print `ok`), and
run a companion with its own paths:

```sh
python -m focus.display --socket /nonexistent --control /tmp/fd/d.sock \
    --state /tmp/fd/brightness.json --config /tmp/fd/none.toml &
python -m focus.display --control /tmp/fd/d.sock night-light-temperature 3500
```

With no focusd socket the phase is unknown, which counts as day.
The companion listens on `$XDG_RUNTIME_DIR/focus/display.sock`. Pass
`--control PATH` before the subcommand to use another socket during
development.
