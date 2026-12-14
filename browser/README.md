# Focus in Zen

The companion shows a block page in Zen for every site `focusd` blocks right
now: all the categories in the config, minus YouTube while an override is
open. A listed host also covers its subdomains. Tabs that were already open
when the lock started are replaced too, which the hosts file alone cannot do.
It adds no blocking of its own. Install the same add-on in Main and Focus.
Both use one native messaging registration under your desktop account. When
the override starts or the lock ends, click **Reopen page** on any tab you
want back. The button shows only once focus status says the site is allowed,
not while the status is unavailable.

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
    "description": "Read the sites focusd blocks",
    "path": str(helper),
    "type": "stdio",
    "allowed_extensions": ["focus-youtube@focus.local"],
}, indent=2) + "\n")
PY
```

The browser starts the helper as your login user. It queries
`/run/focus/focus.sock` and forwards only the `blocked_hosts` list from the
status reply. No calendar data is sent to the add-on. The helper needs a
`focusd` that includes `blocked_hosts`; with an older daemon the add-on
reports focus status as unavailable and blocks nothing.
For testing, point the native manifest at an executable wrapper that runs
`focus-browser-host --socket /absolute/path/to/test/runtime/focus.sock`.

## Try it and install it

1. In each Zen profile, open `about:debugging#/runtime/this-firefox`, select
   **Load Temporary Add-on**, and choose `browser/zen/manifest.json`.
2. In a development run with a temporary hosts file, start a test lock
   using the development socket. In each profile check an already-playing
   YouTube tab, an open tab on another blocked site, a new navigation, a
   nytimes.com tab (never blocked), and the pending and active override.
3. Bump `version` in `manifest.json` for each submission, and keep the
   add-on ID: the native manifest allows only that ID. Sign the reviewed
   add-on for the unlisted channel with your addons.mozilla.org API key.
   Set the key in the environment so it stays out of the command line and
   shell history:

   ```sh
   export WEB_EXT_API_KEY=...      # JWT issuer
   export WEB_EXT_API_SECRET=...   # JWT secret
   web-ext sign --source-dir browser/zen --channel unlisted
   ```

   It uploads the add-on, waits for signing (usually a minute or two) and
   saves the signed XPI in `web-ext-artifacts/`. It also writes
   `browser/zen/.amo-upload-uuid`, a local cache that lets a rerun reuse an
   interrupted upload; git ignores it. Use **Install Add-on From File** in `about:addons` in
   each profile to install the signed XPI. Restart Zen and test again.

Temporary add-ons are removed on browser restart. To remove the companion,
uninstall it in both profiles, then remove the one `focus_browser.json` native
manifest. LeechBlock continues to handle NYT games independently.
