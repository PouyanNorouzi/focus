# Milestone 2: Hosts-File Writer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Write and remove the `focusd`-owned block of host entries in a hosts file, safely and idempotently, without ever touching the real `/etc/hosts` in this milestone.

**Architecture:** Two small pure-ish modules. `focus/blocklist.py` owns the domain data and turns a locked/open decision into a concrete ordered list of hostnames. `focus/hosts.py` owns the marker comments, the reconcile function (strip our block, re-add it, write atomically), and a dev-only `python -m focus.hosts` entry point that refuses `/etc/hosts`. No daemon, no socket, no config file, no root in this milestone.

**Tech Stack:** Python 3.11+ standard library only (`os`, `stat`, `tempfile`, `pathlib`, `dataclasses`, `argparse`). pytest + ruff already installed in `.venv`.

**Spec:** `docs/design.md` (sections "Constraints", "Design (approach B)", "Calls made without Pouyan") and `AGENTS.md` ("Rules that matter", "Safety", milestone 2).

## Global Constraints

- Python 3.11+; **no new dependencies** (stdlib only).
- Never write to `/etc/hosts`; no `sudo`, no systemd unit, no sudoers change.
- The writer takes an explicit path; during development that path is a temp file.
- Block only lines between the two marker comments; everything else in the file is preserved byte-for-byte.
- No wildcards in the hosts list: every variant is listed by hand.
- No timestamps or other changing content inside the block, so a repeated run writes nothing.
- Ruff: line length 88, `ruff check` and `ruff format --check` must pass.
- No calendar URL, secret or private path in code, tests, logs or commit messages.
- `focus/hosts.py` will run as root in milestone 7: keep it small, no subprocess, no shell, no network.

## Review Focus

The inputs and conditions most likely to bite a person using this, each pinned to a test in the task that owns the code:

1. A hosts file with CRLF line endings or no trailing newline — must not mangle or merge lines.
2. A half-written or hand-edited managed block (start marker with no end marker, or two blocks) — must leave exactly one block and lose nothing outside it.
3. Non-UTF-8 bytes anywhere in `/etc/hosts` — must round-trip unchanged.
4. The same decision applied twice in a row (the daemon polls every minute) — must not rewrite the file.
5. A symlinked or missing hosts path — must refuse loudly, never create or replace something unexpected.

---

## File Structure

| File | Responsibility |
|---|---|
| `focus/blocklist.py` (create) | Category → hostname data, hostname validation, `hosts_for(locked, youtube_open)`. No I/O. |
| `focus/hosts.py` (create) | Markers, `render()` (pure text transform), `read_block()`, `apply()` (atomic file write), dev CLI. |
| `tests/test_blocklist.py` (create) | List contents, ordering, dedupe, validation, YouTube override. |
| `tests/test_hosts.py` (create) | Reconcile, idempotence, byte preservation, file safety, CLI refusal. |
| `README.md` (modify) | Status, block format, how to try it on a copy, root-code warning. |
| `AGENTS.md` (modify) | Insert the agreed config-file milestone; renumber the later ones. |

---

### Task 1: Blocklist data and selection

**Files:**
- Create: `focus/blocklist.py`
- Test: `tests/test_blocklist.py`

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `class BlocklistError(ValueError)`
  - `BLOCKED_HOSTS: dict[str, tuple[str, ...]]` with keys `youtube`, `twitch`, `netflix`, `uflix`, `games`, `social` in that order
  - `OVERRIDABLE_CATEGORY = "youtube"`
  - `validate_hosts(hosts: Iterable[str]) -> list[str]` — lowercase, strip, dedupe preserving order, raise `BlocklistError` on an invalid entry
  - `hosts_for(locked: bool, youtube_open: bool = False) -> list[str]`

- [ ] **Step 1: Write the failing tests** in `tests/test_blocklist.py`

```python
from focus.blocklist import (
    BLOCKED_HOSTS,
    BlocklistError,
    hosts_for,
    validate_hosts,
)

def test_categories_are_the_agreed_six_in_order():
    assert list(BLOCKED_HOSTS) == ["youtube", "twitch", "netflix", "uflix", "games", "social"]

def test_every_category_has_entries():
    assert all(BLOCKED_HOSTS.values())

def test_no_host_is_listed_in_two_categories():
    flat = [h for hosts in BLOCKED_HOSTS.values() for h in hosts]
    assert len(flat) == len(set(flat))

def test_locked_blocks_everything():
    hosts = hosts_for(locked=True)
    for category in BLOCKED_HOSTS.values():
        assert category[0] in hosts

def test_open_blocks_nothing():
    assert hosts_for(locked=False) == []

def test_youtube_override_drops_only_youtube():
    locked = hosts_for(locked=True)
    overridden = hosts_for(locked=True, youtube_open=True)
    assert "youtube.com" in locked and "youtube.com" not in overridden
    assert "twitch.tv" in overridden
    assert overridden == [h for h in locked if h not in BLOCKED_HOSTS["youtube"]]

def test_youtube_variants_are_listed_by_hand():
    youtube = BLOCKED_HOSTS["youtube"]
    for name in ("youtube.com", "www.youtube.com", "m.youtube.com",
                 "music.youtube.com", "youtu.be", "youtube-nocookie.com",
                 "youtubei.googleapis.com", "i.ytimg.com"):
        assert name in youtube

def test_nytimes_is_never_blocked():
    assert not any("nytimes" in h for h in hosts_for(locked=True))

def test_order_is_category_order_then_list_order():
    assert hosts_for(locked=True)[:2] == list(BLOCKED_HOSTS["youtube"][:2])

def test_validate_lowercases_and_dedupes():
    assert validate_hosts(["YouTube.com", "youtube.com", "b.com"]) == ["youtube.com", "b.com"]

@pytest.mark.parametrize("bad", ["localhost", "localhost.localdomain", "127.0.0.1",
                                 "0.0.0.0", "::1", "no-dot", "a b.com", "*.b.com",
                                 "b.com/path", "#comment", ""])
def test_validate_rejects_unusable_entries(bad):
    with pytest.raises(BlocklistError):
        validate_hosts([bad])
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `.venv/bin/python -m pytest tests/test_blocklist.py -q`
Expected: collection error, `ModuleNotFoundError: No module named 'focus.blocklist'`.

- [ ] **Step 3: Implement `focus/blocklist.py`**

Data (exactly this, all lowercase, no wildcards, YouTube variants hand-listed):

```python
BLOCKED_HOSTS = {
    "youtube": (
        "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
        "youtube-nocookie.com", "www.youtube-nocookie.com", "youtu.be",
        "www.youtu.be", "youtube.googleapis.com", "youtubei.googleapis.com",
        "ytimg.com", "www.ytimg.com", "i.ytimg.com", "s.ytimg.com",
        "yt3.ggpht.com", "yt4.ggpht.com", "googlevideo.com",
        "redirector.googlevideo.com",
    ),
    "twitch": (
        "twitch.tv", "www.twitch.tv", "m.twitch.tv", "player.twitch.tv",
        "clips.twitch.tv", "dashboard.twitch.tv", "assets.twitch.tv",
        "static.twitchcdn.net", "ttvnw.net", "jtvnw.net",
    ),
    "netflix": (
        "netflix.com", "www.netflix.com", "nflxvideo.net", "nflximg.net",
        "nflxext.com", "nflxso.net",
    ),
    "uflix": ("uflix.cc", "www.uflix.cc"),
    "games": (
        "squaredle.app", "www.squaredle.app", "worldle.teuteuf.fr",
        "globle-game.com", "www.globle-game.com",
    ),
    "social": (
        "x.com", "www.x.com", "twitter.com", "www.twitter.com",
        "mobile.twitter.com", "instagram.com", "www.instagram.com",
        "facebook.com", "www.facebook.com", "m.facebook.com", "reddit.com",
        "www.reddit.com", "old.reddit.com", "tiktok.com", "www.tiktok.com",
        "threads.net", "www.threads.net", "bsky.app", "www.bsky.app",
        "snapchat.com", "www.snapchat.com", "pinterest.com",
        "www.pinterest.com", "tumblr.com", "www.tumblr.com",
    ),
}
```

`validate_hosts` rejects, in order: empty after strip; anything containing whitespace or one of `# / * ? :`; a name without a dot; a bare IPv4/IPv6 literal (try `ipaddress.ip_address`); the names `localhost`, `localhost.localdomain`, `broadcasthost`, `ip6-localhost`, `ip6-loopback`. Raise `BlocklistError(f"unusable hostname in blocklist: {host!r}")`.

`hosts_for` returns `[]` when open; otherwise concatenates `BLOCKED_HOSTS` values in dict order, skipping `OVERRIDABLE_CATEGORY` when `youtube_open`, and returns `validate_hosts(...)`.

- [ ] **Step 4: Run the tests**

Run: `.venv/bin/python -m pytest tests/test_blocklist.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add focus/blocklist.py tests/test_blocklist.py
git commit -m "feat: blocklist data and locked/open host selection"
```

---

### Task 2: Render the managed block (pure text transform)

**Files:**
- Create: `focus/hosts.py`
- Test: `tests/test_hosts.py`

**Interfaces:**
- Consumes: `focus.blocklist.hosts_for` (tests only).
- Produces:
  - `BEGIN_MARKER = "# >>> focusd managed block — do not edit"`
  - `END_MARKER = "# <<< focusd managed block"`
  - `class HostsError(Exception)`
  - `render(text: str, hosts: Sequence[str]) -> str`
  - `read_block(text: str) -> tuple[bool, list[str]]`

**Behaviour pinned by this task**

- Block layout, one host per two lines, in list order:
  ```
  # >>> focusd managed block — do not edit
  0.0.0.0 youtube.com
  ::1 youtube.com
  # <<< focusd managed block
  ```
- Marker matching is on `line.strip()` equality with the exact marker strings.
- Every block is stripped, not just the first. A start marker with no end marker strips to EOF.
- Text outside markers is preserved character-for-character.
- `hosts == []` → return the stripped text with no block.
- Newline style is detected from the existing text (`\r\n` if present, else `\n`) and used for the block.
- A missing trailing newline is added before the block, never merged into the last line.
- No timestamps or other varying content.

- [ ] **Step 1: Write the failing tests** in `tests/test_hosts.py`

```python
from focus.hosts import BEGIN_MARKER, END_MARKER, read_block, render

BASE = "127.0.0.1\tlocalhost\n::1\t\tlocalhost\n"

def test_render_appends_the_block():
    out = render(BASE, ["youtube.com", "twitch.tv"])
    assert out.startswith(BASE)
    assert out.splitlines()[-6:] == [
        BEGIN_MARKER, "0.0.0.0 youtube.com", "::1 youtube.com",
        "0.0.0.0 twitch.tv", "::1 twitch.tv", END_MARKER,
    ]

def test_render_is_idempotent():
    once = render(BASE, ["a.com"])
    assert render(once, ["a.com"]) == once

def test_render_removes_the_block_when_open():
    locked = render(BASE, ["a.com"])
    assert render(locked, []) == BASE

def test_render_keeps_content_after_the_block():
    text = BASE + BEGIN_MARKER + "\n0.0.0.0 a.com\n" + END_MARKER + "\n# trailing note\n"
    out = render(text, ["b.com"])
    assert "# trailing note" in out
    assert "0.0.0.0 a.com" not in out

def test_render_removes_two_blocks():
    block = BEGIN_MARKER + "\n0.0.0.0 a.com\n" + END_MARKER + "\n"
    out = render(BASE + block + block, [])
    assert out == BASE

def test_render_strips_an_unterminated_block_to_eof():
    text = BASE + BEGIN_MARKER + "\n0.0.0.0 a.com\n0.0.0.0 b.com\n"
    assert render(text, []) == BASE

def test_render_drops_a_stray_end_marker():
    assert render(BASE + END_MARKER + "\n", []) == BASE

def test_render_adds_a_newline_when_the_file_has_none():
    out = render("127.0.0.1 localhost", ["a.com"])
    assert out.startswith("127.0.0.1 localhost\n" + BEGIN_MARKER + "\n")

def test_render_keeps_crlf():
    out = render("127.0.0.1 localhost\r\n", ["a.com"])
    assert out.endswith("0.0.0.0 a.com\r\n::1 a.com\r\n" + END_MARKER + "\r\n")
    assert out.count("\n") == out.count("\r\n")

def test_render_preserves_non_utf8_round_trip():
    text = "127.0.0.1 localhost\n\udcff\udcfe\n"
    out = render(text, ["a.com"])
    assert text in out

def test_read_block_reports_presence_and_hosts():
    present, hosts = read_block(render(BASE, ["a.com", "b.com"]))
    assert present is True
    assert hosts == ["a.com", "b.com"]

def test_read_block_on_a_plain_file():
    assert read_block(BASE) == (False, [])

def test_render_empty_hosts_on_a_plain_file_is_a_no_op():
    assert render(BASE, []) == BASE
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `.venv/bin/python -m pytest tests/test_hosts.py -q`
Expected: collection error, `ModuleNotFoundError: No module named 'focus.hosts'`.

- [ ] **Step 3: Implement `render()` and `read_block()` in `focus/hosts.py`**

Approach the implementer must follow: one private `_strip(text) -> str` walks `text.splitlines(keepends=True)`, keeps a boolean `inside`, drops marker lines, drops every line while `inside`, and joins the rest. `render()` calls `_strip`, returns it unchanged when `hosts` is empty, otherwise appends `"\n"` if the stripped text is non-empty and lacks a newline, then joins `[BEGIN_MARKER, *pairs, END_MARKER]` with the detected newline and ends with one. `read_block()` runs the same walk and collects field 2 of each line inside the block, deduped in order.

- [ ] **Step 4: Run the tests**

Run: `.venv/bin/python -m pytest tests/test_hosts.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add focus/hosts.py tests/test_hosts.py
git commit -m "feat: render and strip the focusd hosts block"
```

---

### Task 3: Apply the block to a file, atomically

**Files:**
- Modify: `focus/hosts.py`
- Test: `tests/test_hosts.py`

**Interfaces:**
- Consumes: `render()` from Task 2.
- Produces:
  - `@dataclass(frozen=True) class WriteResult: changed: bool; path: Path; host_count: int; text: str`
  - `apply(path: Path, hosts: Sequence[str], dry_run: bool = False) -> WriteResult`

**Behaviour pinned by this task**

- Read the file as UTF-8 with `errors="surrogateescape"`; write it back the same way.
- Compute `render(current, hosts)`; when it equals `current`, return `changed=False` and do not open the file for writing (no inode churn).
- `dry_run=True` returns the would-be text and writes nothing.
- Guards, each raising `HostsError` with a plain message: path not absolute; path does not exist; `path.is_symlink()`; not a regular file.
- Atomic replace: `tempfile.mkstemp(dir=path.parent, prefix=".focus-hosts-")`, write, flush, `os.fsync`, `os.chmod` to the original permission bits, best-effort `os.chown` to the original uid/gid (ignore `OSError`), `os.replace`. Unlink the temp file on any failure.
- A failure leaves the original file untouched.

- [ ] **Step 1: Write the failing tests**

Extend the imports at the top of `tests/test_hosts.py` with `pytest`, `Path`, `apply` and `HostsError` as needed; later tasks add `main` the same way.

```python
def test_apply_locks_and_unlocks_round_trip(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    first = apply(target, ["a.com"])
    assert first.changed is True and first.host_count == 1
    assert BEGIN_MARKER in target.read_text()
    second = apply(target, [])
    assert second.changed is True
    assert target.read_text() == BASE

def test_apply_twice_does_not_rewrite(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    apply(target, ["a.com"])
    before = target.stat().st_ino, target.stat().st_mtime_ns
    result = apply(target, ["a.com"])
    assert result.changed is False
    assert (target.stat().st_ino, target.stat().st_mtime_ns) == before

def test_apply_open_on_a_plain_file_is_a_no_op(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    assert apply(target, []).changed is False
    assert target.read_text() == BASE

def test_apply_dry_run_writes_nothing(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    result = apply(target, ["a.com"], dry_run=True)
    assert result.changed is True and BEGIN_MARKER in result.text
    assert target.read_text() == BASE

def test_apply_touches_nothing_else(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    other = tmp_path / "other"
    other.write_text("keep me")
    apply(target, ["a.com"])
    assert other.read_text() == "keep me"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hosts", "other"]

def test_apply_preserves_the_mode(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    target.chmod(0o644)
    apply(target, ["a.com"])
    assert target.stat().st_mode & 0o777 == 0o644

def test_apply_preserves_non_utf8_bytes(tmp_path):
    target = tmp_path / "hosts"
    target.write_bytes(b"127.0.0.1 localhost\n\xff\xfe\n")
    apply(target, ["a.com"])
    data = target.read_bytes()
    assert data.startswith(b"127.0.0.1 localhost\n\xff\xfe\n")

def test_apply_refuses_a_symlink(tmp_path):
    real = tmp_path / "real"
    real.write_text(BASE)
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(HostsError, match="symlink"):
        apply(link, ["a.com"])
    assert real.read_text() == BASE

def test_apply_refuses_a_missing_file(tmp_path):
    target = tmp_path / "missing"
    with pytest.raises(HostsError):
        apply(target, ["a.com"])
    assert not target.exists()

def test_apply_refuses_a_relative_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "hosts").write_text(BASE)
    with pytest.raises(HostsError):
        apply(Path("hosts"), ["a.com"])
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `.venv/bin/python -m pytest tests/test_hosts.py -q`
Expected: `ImportError: cannot import name 'apply'` (or `HostsError`).

- [ ] **Step 3: Implement `apply()`**

Signature and guards as above. Keep the body flat and readable: guard block, read, render, compare, dry-run return, then `_write_atomic(path, text, stat_result)`. Do not add logging in this task; the daemon owns logging in milestone 5.

- [ ] **Step 4: Run the tests**

Run: `.venv/bin/python -m pytest tests/test_hosts.py -q`
Expected: all pass, including Task 2's tests.

- [ ] **Step 5: Commit**

```bash
git add focus/hosts.py tests/test_hosts.py
git commit -m "feat: apply the hosts block atomically with safety guards"
```

---

### Task 4: Dev entry point that cannot hit the real file

**Files:**
- Modify: `focus/hosts.py`
- Test: `tests/test_hosts.py`

**Interfaces:**
- Consumes: `apply()`, `hosts_for()`.
- Produces: `main(argv: list[str] | None = None) -> int`; `python -m focus.hosts` runs it.

**Behaviour pinned by this task**

- Flags: `--path` (required, no default), `--state {locked,open}` (required), `--youtube-open` (flag), `--dry-run`, `--print`.
- Refuses `/etc/hosts` after resolving the path: prints `refusing to write /etc/hosts; milestone 2 only targets a copy` to stderr and returns `2`, without calling `apply`.
- `HostsError` → message to stderr, return `1`.
- Otherwise prints one line, e.g. `locked: 66 hosts written to /tmp/x/hosts` or `open: block removed (no change)`, and with `--print` also the resulting file text.
- No default path means the only way to reach `/etc/hosts` is milestone 6.

- [ ] **Step 1: Write the failing tests**

Add `main` to the `focus.hosts` imports in `tests/test_hosts.py`.

```python
def test_cli_refuses_etc_hosts(tmp_path, monkeypatch, capsys):
    def explode(*args, **kwargs):
        raise AssertionError("apply must not be called for /etc/hosts")
    monkeypatch.setattr("focus.hosts.apply", explode)
    code = main(["--path", "/etc/hosts", "--state", "locked"])
    assert code == 2
    assert "refusing" in capsys.readouterr().err

def test_cli_applies_to_a_copy(tmp_path, capsys):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    assert main(["--path", str(target), "--state", "locked"]) == 0
    assert BEGIN_MARKER in target.read_text()
    assert "written" in capsys.readouterr().out

def test_cli_open_removes_the_block(tmp_path, capsys):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    main(["--path", str(target), "--state", "locked"])
    assert main(["--path", str(target), "--state", "open"]) == 0
    assert target.read_text() == BASE

def test_cli_dry_run_leaves_the_file_alone(tmp_path, capsys):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    assert main(["--path", str(target), "--state", "locked", "--dry-run", "--print"]) == 0
    assert target.read_text() == BASE
    assert BEGIN_MARKER in capsys.readouterr().out

def test_cli_reports_a_missing_file(tmp_path, capsys):
    assert main(["--path", str(tmp_path / "missing"), "--state", "locked"]) == 1
    assert "missing" in capsys.readouterr().err

def test_cli_youtube_open_drops_youtube(tmp_path, capsys):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    main(["--path", str(target), "--state", "locked", "--youtube-open"])
    present, hosts = read_block(target.read_text())
    assert present and "youtube.com" not in hosts and "twitch.tv" in hosts
```

- [ ] **Step 2: Run the tests and watch them fail**

Run: `.venv/bin/python -m pytest tests/test_hosts.py -q -k cli`
Expected: `ImportError: cannot import name 'main'`.

- [ ] **Step 3: Implement `main()` and the `__main__` guard**

`argparse` with `prog="focus.hosts"`, description marking it a development tool. Resolve with `Path(args.path).expanduser()`; compare `resolve()` to `Path("/etc/hosts").resolve()` before anything else. Counts for the summary line come from `WriteResult.host_count` and `changed`.

- [ ] **Step 4: Run the tests**

Run: `.venv/bin/python -m pytest -q`
Expected: the whole suite passes (milestone 1 tests included).

- [ ] **Step 5: Commit**

```bash
git add focus/hosts.py tests/test_hosts.py
git commit -m "feat: add a dev-only hosts writer CLI that refuses /etc/hosts"
```

---

### Task 5: Docs, milestone list, and end-to-end verification

**Files:**
- Modify: `README.md`
- Modify: `AGENTS.md` (milestone list only)

**Interfaces:**
- Consumes: everything above.
- Produces: nothing importable.

- [ ] **Step 1: Update `README.md`**

Status line becomes milestone 2 (hosts writer, still no `/etc/hosts`). Add: the exact block format with both markers, that the block is appended at the end and removed when open, that nothing outside the markers is touched, that `youtube` is the only category an override can drop, the dev command with a `/tmp` copy example, and a one-line warning that `focus/hosts.py` will run as root in milestone 7 and is worth reading by hand.

- [ ] **Step 2: Update the milestone list in `AGENTS.md`**

Insert the agreed config-file milestone and renumber, exact wording:

```
  1. Parse the iCal link and print "locked or open, until when" from titles.
  2. Hosts-file writer against a temp file.
  3. Steam and Lutris process watcher.
  4. Config file: root-owned TOML with the calendar URL, the title keywords that mean lock, the category lists, and the override friction numbers.
  5. `focusd` service and `focus` CLI, including the YouTube override.
  6. Waybar JSON output.
  7. Root-owned install and the real hosts file (only with the user's go-ahead).
```

Also change the `## Parts` config line from "(for example `/etc/focus/config.toml`)" wording only if it contradicts the new list; otherwise leave it. Do not touch `docs/design.md`.

- [ ] **Step 3: Run the full verification**

```bash
.venv/bin/python -m pytest -q
.venv/bin/ruff check focus tests
.venv/bin/ruff format --check focus tests
```

Expected: all tests pass, both ruff commands report no issues.

- [ ] **Step 4: Prove it against a real copy, by hand**

```bash
mkdir -p /tmp/opencode
cp /etc/hosts /tmp/opencode/hosts.copy
.venv/bin/python -m focus.hosts --path /tmp/opencode/hosts.copy --state locked --print
diff /etc/hosts /tmp/opencode/hosts.copy   # only the marked block differs
.venv/bin/python -m focus.hosts --path /tmp/opencode/hosts.copy --state open
diff /etc/hosts /tmp/opencode/hosts.copy   # must print nothing
```

Expected: the first diff shows only added lines between the two markers; the second diff is empty. `/etc/hosts` itself is never written (it is only read by `cp`).

- [ ] **Step 5: Confirm the safety checklist before reporting done**

- `git diff` and the new files contain no calendar URL, no secret, no private path.
- No `sudo` was run, no systemd unit was installed, no sudoers entry was added.
- No test or command wrote to `/etc/hosts`; the only writes were under `tmp_path` and `/tmp/opencode`.
- `.venv/bin/python -m pytest -q` output is quoted in the report, not inferred.

- [ ] **Step 6: Commit**

```bash
git add README.md AGENTS.md
git commit -m "docs: milestone 2 status, hosts block format, config milestone"
```

---

## Notes for the implementer

- Milestone 2 ends here. Do not wire the writer into a service, do not add a socket, do not add TOML loading — the config milestone is next and owns `focus/blocklist.py`'s data.
- Keep `focus/hosts.py` free of logging, subprocess and network code; it is the file the user will read by hand before it runs as root.
- If a test forces a design change (for example, CRLF handling needing a different strip), change the test and say so in the report rather than special-casing silently.
