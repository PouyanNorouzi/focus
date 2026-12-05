# Focus in Zen

The companion replaces top-level YouTube pages in Zen when `focusd` blocks
YouTube. Install the same add-on in Main and Focus. Both use one native
messaging registration under your desktop account. When the override starts
or the lock ends, click **Reopen YouTube** on any tab you want back.

## Register the helper

Run from the repository root as your desktop user. The regular development
environment provides the helper. Reinstall the editable package if the
environment predates this feature.

```sh
.venv/bin/pip install -e .
.venv/bin/python - <<'PY'
import json
from pathlib import Path

helper = Path(".venv/bin/focus-browser-host").absolute()
if not helper.is_file():
    raise SystemExit("Install the focus package in .venv first.")
manifest = Path.home() / ".mozilla/native-messaging-hosts/focus_browser.json"
manifest.parent.mkdir(parents=True, exist_ok=True)
manifest.write_text(json.dumps({
    "name": "focus_browser",
    "description": "Read focusd's YouTube status",
    "path": str(helper),
    "type": "stdio",
    "allowed_extensions": ["focus-youtube@focus.local"],
}, indent=2) + "\n")
PY
```

The browser starts the helper as your login user. It queries
`/run/focus/focus.sock` and no calendar data is sent to the add-on.
For testing, point the native manifest at an executable wrapper that runs
`focus-browser-host --socket /absolute/path/to/test/runtime/focus.sock`.

## Try it and install it

1. In each Zen profile, open `about:debugging#/runtime/this-firefox`, select
   **Load Temporary Add-on**, and choose `browser/zen/manifest.json`.
2. In a development run with a temporary hosts file, start a test lock
   using the development socket. Check an already-playing YouTube tab in
   each profile, a new navigation, and the pending and active override.
3. Build a package with `web-ext build --source-dir browser/zen`. Submit
   the reviewed package for unlisted signing using Mozilla's Add-on
   Developer Hub. Use **Install Add-on From File** in `about:addons` in
   each profile to install the signed XPI. Restart Zen and test again.

Temporary add-ons are removed on browser restart. To remove the companion,
uninstall it in both profiles, then remove the one `focus_browser.json` native
manifest. LeechBlock continues to handle NYT games independently.
