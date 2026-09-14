# Multi-Playlist Queue, Language Dropdown & Network-Resilient Resume Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the desktop app queue several playlists and process them one at a time, pick the fallback caption language from a dropdown, and survive being stopped, losing internet, or being quit entirely — resuming later without missing or re-downloading anything.

**Architecture:** A new `queue_state.py` module owns queue persistence (plain JSON, atomic writes). `subtitle_engine.py` gains a connectivity check, a per-playlist-URL `--download-archive` file pair (one per pass) so yt-dlp itself skips already-processed videos on any retry, an interruptible subprocess runner that cleanly kills yt-dlp on a manual stop or a dropped connection, and a `run_queue` orchestrator that drives multiple playlists through the existing single-playlist pipeline. `subtitle_downloader.py`'s UI is rewritten around this: a multi-line "paste playlists" box feeding a live queue list, a language dropdown, and Start/Stop/Resume controls.

**Tech Stack:** Python 3 (stdlib only: `subprocess`, `threading`, `socket`, `hashlib`, `json`, `tkinter`/`ttk`), yt-dlp's built-in `--download-archive` flag, `unittest` for tests (no new dependencies — pytest isn't installed on this machine and isn't needed).

**Spec:** [docs/superpowers/specs/2026-09-14-queue-resume-design.md](../specs/2026-09-14-queue-resume-design.md)

## Global Constraints

- Sequential only — playlists process one at a time, never in parallel (avoids extra YouTube rate-limit risk).
- The Chrome extension (`native_host.py`, `extension/`) is out of scope for new features this iteration, but must keep working — `download_playlist`'s call site there gets updated to match its new return signature, nothing more.
- Queue/app state (`state/queue.json`, `state/archives/*.txt`) lives inside the app folder (`~/Applications/PlaylistSubtitles/state/`), kept separate from the downloaded subtitles in `~/Downloads/Subtitles/`.
- No new third-party dependencies. Tests use `unittest` (stdlib), run directly as scripts (no pytest, no package installs).
- Every test file adds the project root to `sys.path` at the top so it can `import subtitle_engine` / `import queue_state` without packaging:
  ```python
  sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
  ```

---

## Task 1: Queue state persistence (`queue_state.py`)

**Files:**
- Create: `queue_state.py`
- Test: `tests/test_queue_state.py`

**Interfaces:**
- Produces: `STATE_DIR: str`, `QUEUE_STATE_PATH: str`, `new_queue_item(url: str) -> dict`, `default_queue(fallback_lang: str = "en") -> dict`, `load_queue(state_path: str) -> dict`, `save_queue(state_path: str, queue: dict) -> None`, `has_unfinished(queue: dict) -> bool`. These are the only names later tasks import from this module — `subtitle_engine.py` (Task 3) imports `STATE_DIR` and (Task 6) `save_queue`; the GUI (Task 7) imports `QUEUE_STATE_PATH` plus the item/queue helpers.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_queue_state.py`:

```python
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from queue_state import default_queue, has_unfinished, load_queue, new_queue_item, save_queue


class TestNewQueueItem(unittest.TestCase):
    def test_has_expected_fields(self):
        item = new_queue_item("https://example.com/playlist")
        self.assertEqual(item["url"], "https://example.com/playlist")
        self.assertEqual(item["status"], "pending")
        self.assertIsNone(item["title"])
        self.assertIsNone(item["error"])
        self.assertIsNone(item["finished_at"])
        self.assertTrue(item["id"])

    def test_ids_are_unique(self):
        a = new_queue_item("https://example.com/a")
        b = new_queue_item("https://example.com/b")
        self.assertNotEqual(a["id"], b["id"])


class TestDefaultQueue(unittest.TestCase):
    def test_defaults(self):
        queue = default_queue()
        self.assertEqual(queue["fallback_lang"], "en")
        self.assertEqual(queue["queue_status"], "idle")
        self.assertEqual(queue["current_index"], 0)
        self.assertEqual(queue["items"], [])

    def test_custom_fallback_lang(self):
        queue = default_queue(fallback_lang="ar")
        self.assertEqual(queue["fallback_lang"], "ar")


class TestLoadSaveQueue(unittest.TestCase):
    def test_load_missing_file_returns_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "nested", "queue.json")
            self.assertEqual(load_queue(path), default_queue())

    def test_save_then_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state", "queue.json")
            queue = default_queue(fallback_lang="es")
            queue["items"].append(new_queue_item("https://example.com/p1"))
            save_queue(path, queue)
            self.assertEqual(load_queue(path), queue)

    def test_save_creates_parent_directories(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a", "b", "c", "queue.json")
            save_queue(path, default_queue())
            self.assertTrue(os.path.exists(path))


class TestHasUnfinished(unittest.TestCase):
    def test_empty_queue_has_no_unfinished(self):
        self.assertFalse(has_unfinished(default_queue()))

    def test_pending_item_counts_as_unfinished(self):
        queue = default_queue()
        queue["items"].append(new_queue_item("https://example.com/p1"))
        self.assertTrue(has_unfinished(queue))

    def test_all_done_is_not_unfinished(self):
        queue = default_queue()
        item = new_queue_item("https://example.com/p1")
        item["status"] = "done"
        queue["items"].append(item)
        self.assertFalse(has_unfinished(queue))

    def test_running_counts_as_unfinished(self):
        queue = default_queue()
        item = new_queue_item("https://example.com/p1")
        item["status"] = "running"
        queue["items"].append(item)
        self.assertTrue(has_unfinished(queue))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `/opt/homebrew/bin/python3 tests/test_queue_state.py -v`
Expected: FAIL / ERROR — `ModuleNotFoundError: No module named 'queue_state'`

- [ ] **Step 3: Write the implementation**

Create `queue_state.py`:

```python
#!/usr/bin/env python3
"""Queue persistence: a small list of playlist URLs with per-item status,
saved to disk so a queue survives the app being stopped or quit."""

import json
import os
import time
import uuid

APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(APP_DIR, "state")
QUEUE_STATE_PATH = os.path.join(STATE_DIR, "queue.json")


def new_queue_item(url):
    return {
        "id": uuid.uuid4().hex[:8],
        "url": url,
        "status": "pending",
        "title": None,
        "error": None,
        "added_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "finished_at": None,
    }


def default_queue(fallback_lang="en"):
    return {
        "fallback_lang": fallback_lang,
        "queue_status": "idle",
        "current_index": 0,
        "items": [],
    }


def load_queue(state_path):
    if not os.path.exists(state_path):
        return default_queue()
    with open(state_path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_queue(state_path, queue):
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    tmp_path = state_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(queue, f, indent=2)
    os.replace(tmp_path, state_path)


def has_unfinished(queue):
    return any(item["status"] in ("pending", "running") for item in queue["items"])
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `/opt/homebrew/bin/python3 tests/test_queue_state.py -v`
Expected: all tests PASS

- [ ] **Step 5: Commit**

```bash
cd "/Users/fadielnajjar/Applications/PlaylistSubtitles"
git add queue_state.py tests/test_queue_state.py
git commit -m "Add queue_state module for persisting the playlist queue

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

## Task 2: Connectivity check (`is_online`)

**Files:**
- Modify: `subtitle_engine.py` (imports at top, and after the `YT_DLP_FALLBACK`/`TAG_RE` constants)
- Test: `tests/test_subtitle_engine.py` (new file — later tasks append to it)

**Interfaces:**
- Consumes: nothing new.
- Produces: `is_online(timeout: int = 3) -> bool`. Task 4's `_run_interruptible` and Task 5's `download_playlist` call this.

- [ ] **Step 1: Write the failing test**

Create `tests/test_subtitle_engine.py`:

```python
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import subtitle_engine


class TestIsOnline(unittest.TestCase):
    def test_online_when_socket_connects(self):
        with patch("subtitle_engine.socket.create_connection") as mock_connect:
            mock_connect.return_value.close.return_value = None
            self.assertTrue(subtitle_engine.is_online())

    def test_offline_when_socket_raises(self):
        with patch(
            "subtitle_engine.socket.create_connection", side_effect=OSError("no route")
        ):
            self.assertFalse(subtitle_engine.is_online())


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `/opt/homebrew/bin/python3 tests/test_subtitle_engine.py -v`
Expected: FAIL — `AttributeError: module 'subtitle_engine' has no attribute 'is_online'` (or the `socket` patch target fails because `subtitle_engine` doesn't import `socket` yet)

- [ ] **Step 3: Write the implementation**

In `subtitle_engine.py`, change the top imports from:

```python
import os
import re
import shutil
import subprocess
```

to:

```python
import os
import re
import shutil
import socket
import subprocess
```

Then add this function directly after `find_yt_dlp` (before `def vtt_to_text`):

```python
def is_online(timeout=3):
    """Cheap connectivity probe: True if we can open a TCP connection to
    a well-known, highly-available host."""
    try:
        socket.create_connection(("8.8.8.8", 53), timeout=timeout).close()
        return True
    except OSError:
        return False
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `/opt/homebrew/bin/python3 tests/test_subtitle_engine.py -v`
Expected: both tests PASS

- [ ] **Step 5: Commit**

```bash
cd "/Users/fadielnajjar/Applications/PlaylistSubtitles"
git add subtitle_engine.py tests/test_subtitle_engine.py
git commit -m "Add is_online connectivity check to subtitle_engine

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

## Task 3: Per-playlist archive file paths (`_archive_paths`)

**Files:**
- Modify: `subtitle_engine.py`
- Test: `tests/test_subtitle_engine.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: `_archive_paths(url: str) -> (str, str)` — (manual_archive_path, auto_archive_path). Task 5's `download_playlist` uses this to build its `--download-archive` flags.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_subtitle_engine.py` (above the `if __name__ == "__main__":` line):

```python
class TestArchivePaths(unittest.TestCase):
    def test_same_url_gives_same_paths(self):
        a1, b1 = subtitle_engine._archive_paths("https://example.com/p1")
        a2, b2 = subtitle_engine._archive_paths("https://example.com/p1")
        self.assertEqual(a1, a2)
        self.assertEqual(b1, b2)

    def test_different_urls_give_different_paths(self):
        a1, _ = subtitle_engine._archive_paths("https://example.com/p1")
        a2, _ = subtitle_engine._archive_paths("https://example.com/p2")
        self.assertNotEqual(a1, a2)

    def test_manual_and_auto_paths_differ(self):
        manual, auto = subtitle_engine._archive_paths("https://example.com/p1")
        self.assertNotEqual(manual, auto)
        self.assertTrue(manual.endswith("_manual.txt"))
        self.assertTrue(auto.endswith("_auto.txt"))
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `/opt/homebrew/bin/python3 tests/test_subtitle_engine.py -v`
Expected: FAIL — `AttributeError: module 'subtitle_engine' has no attribute '_archive_paths'`

- [ ] **Step 3: Write the implementation**

In `subtitle_engine.py`, add these imports (extend the block from Task 2):

```python
import hashlib
import os
import re
import shutil
import socket
import subprocess

from queue_state import STATE_DIR
```

Add this constant right after the imports, before `OUTPUT_DIR` (reusing `STATE_DIR` from `queue_state.py` rather than re-deriving it, so both modules always agree on one location):

```python
ARCHIVE_DIR = os.path.join(STATE_DIR, "archives")
```

Add this function directly after `is_online`:

```python
def _archive_paths(url):
    """Per-URL --download-archive file paths, one for each pass, so a
    resumed run can skip videos it already fully processed - even ones
    that turned out to have no subtitles at all."""
    key = hashlib.md5(url.encode("utf-8")).hexdigest()
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    manual = os.path.join(ARCHIVE_DIR, f"{key}_manual.txt")
    auto = os.path.join(ARCHIVE_DIR, f"{key}_auto.txt")
    return manual, auto
```

- [ ] **Step 4: Run the test to verify it passes**

Run: `/opt/homebrew/bin/python3 tests/test_subtitle_engine.py -v`
Expected: all tests PASS

- [ ] **Step 5: Commit**

```bash
cd "/Users/fadielnajjar/Applications/PlaylistSubtitles"
git add subtitle_engine.py tests/test_subtitle_engine.py
git commit -m "Add per-URL download-archive paths for resumable passes

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

## Task 4: Interruptible subprocess runner (`_run_interruptible`)

**Files:**
- Modify: `subtitle_engine.py` (replaces `_run_one`)
- Test: `tests/test_subtitle_engine.py`

**Interfaces:**
- Consumes: `is_online()` (Task 2).
- Produces: `_run_interruptible(cmd: list[str], log: Callable[[str], None], stop_event: threading.Event | None, poll_interval: float = 2) -> (str, int | str)`. Return is `("ok", returncode)` or `("interrupted", "stopped" | "offline")`. Task 5's `download_playlist` uses this as its default `run_fn`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_subtitle_engine.py`:

```python
import subprocess
import threading
import time


class TestRunInterruptible(unittest.TestCase):
    def test_normal_completion_returns_ok(self):
        lines = []
        cmd = [sys.executable, "-c", "print('hello')"]
        with patch("subtitle_engine.is_online", return_value=True):
            status, result = subtitle_engine._run_interruptible(
                cmd, lines.append, stop_event=None, poll_interval=0.05
            )
        self.assertEqual(status, "ok")
        self.assertEqual(result, 0)
        self.assertIn("hello", lines)

    def test_stop_event_terminates_process(self):
        stop_event = threading.Event()
        cmd = [sys.executable, "-c", "import time; time.sleep(30)"]

        def set_stop_soon():
            time.sleep(0.2)
            stop_event.set()

        threading.Thread(target=set_stop_soon, daemon=True).start()

        start = time.time()
        with patch("subtitle_engine.is_online", return_value=True):
            status, result = subtitle_engine._run_interruptible(
                cmd, lambda line: None, stop_event, poll_interval=0.05
            )
        elapsed = time.time() - start

        self.assertEqual(status, "interrupted")
        self.assertEqual(result, "stopped")
        self.assertLess(elapsed, 5)

    def test_offline_terminates_process(self):
        cmd = [sys.executable, "-c", "import time; time.sleep(30)"]
        with patch("subtitle_engine.is_online", return_value=False):
            start = time.time()
            status, result = subtitle_engine._run_interruptible(
                cmd, lambda line: None, stop_event=None, poll_interval=0.05
            )
            elapsed = time.time() - start

        self.assertEqual(status, "interrupted")
        self.assertEqual(result, "offline")
        self.assertLess(elapsed, 5)
```

Move the `import subprocess`, `import threading`, `import time` lines to the top of the file (alongside the existing `import os`, `import sys`, `import unittest`) rather than leaving them inline — that's just tidiness, functionally either placement works since Python caches imports.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `/opt/homebrew/bin/python3 tests/test_subtitle_engine.py -v`
Expected: FAIL — `AttributeError: module 'subtitle_engine' has no attribute '_run_interruptible'`

- [ ] **Step 3: Write the implementation**

In `subtitle_engine.py`, add `threading` and `time` to the imports (keep the `from queue_state import STATE_DIR` line from Task 3 as-is, right below):

```python
import hashlib
import os
import re
import shutil
import socket
import subprocess
import threading
import time

from queue_state import STATE_DIR
```

Replace the entire `_run_one` function with:

```python
def _run_interruptible(cmd, log, stop_event, poll_interval=2):
    """Run cmd, streaming its output to log(line). While it runs, a
    background check terminates it early if stop_event gets set or
    connectivity drops. Returns ("ok", returncode) on a normal exit, or
    ("interrupted", reason) with reason "stopped" or "offline"."""
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    interrupted = {"reason": None}

    def watchdog():
        while process.poll() is None:
            if stop_event is not None and stop_event.is_set():
                interrupted["reason"] = "stopped"
                process.terminate()
                return
            if not is_online():
                interrupted["reason"] = "offline"
                process.terminate()
                return
            time.sleep(poll_interval)

    watcher = threading.Thread(target=watchdog, daemon=True)
    watcher.start()

    for line in process.stdout:
        log(line.rstrip())

    try:
        returncode = process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        returncode = process.wait()

    watcher.join(timeout=1)

    if interrupted["reason"]:
        return "interrupted", interrupted["reason"]
    return "ok", returncode
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `/opt/homebrew/bin/python3 tests/test_subtitle_engine.py -v`
Expected: all tests PASS (this task's 3 new tests take under a second combined thanks to the small `poll_interval`)

- [ ] **Step 5: Commit**

```bash
cd "/Users/fadielnajjar/Applications/PlaylistSubtitles"
git add subtitle_engine.py tests/test_subtitle_engine.py
git commit -m "Replace _run_one with an interruptible runner for stop/offline handling

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

## Task 5: Archive- and stop-aware `download_playlist`

**Files:**
- Modify: `subtitle_engine.py`
- Modify: `native_host.py:44` (return-value unpacking, one line)
- Test: `tests/test_subtitle_engine.py`

**Interfaces:**
- Consumes: `find_yt_dlp()`, `_archive_paths()`, `_run_interruptible()`, `is_online()`, `convert_vtt_files()`, `OUTPUT_DIR`.
- Produces: `download_playlist(url: str, fallback_langs: str, log: Callable[[str], None], stop_event: threading.Event | None = None, run_fn=_run_interruptible) -> (str, int, int)`. Return is `(status, returncode, converted_count)` where `status` is `"done"`, `"stopped"`, or `"error"`. **This changes the old 2-tuple `(returncode, converted)` return to a 3-tuple** — Task 6's `run_queue` and `native_host.py` both rely on the new 3-tuple form.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_subtitle_engine.py`:

```python
import tempfile


class TestDownloadPlaylist(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output_patch = patch("subtitle_engine.OUTPUT_DIR", self.tmp.name)
        self.output_patch.start()
        self.addCleanup(self.output_patch.stop)
        self.yt_dlp_patch = patch(
            "subtitle_engine.find_yt_dlp", return_value="/usr/bin/yt-dlp"
        )
        self.yt_dlp_patch.start()
        self.addCleanup(self.yt_dlp_patch.stop)

    def test_missing_yt_dlp_returns_error(self):
        with patch("subtitle_engine.find_yt_dlp", return_value=None):
            status, returncode, converted = subtitle_engine.download_playlist(
                "https://example.com/p1", "en", lambda line: None
            )
        self.assertEqual(status, "error")
        self.assertEqual(returncode, 1)
        self.assertEqual(converted, 0)

    def test_both_passes_ok_returns_done(self):
        calls = []

        def fake_run(cmd, log, stop_event):
            calls.append(cmd)
            return "ok", 0

        with patch("subtitle_engine.convert_vtt_files", return_value=3):
            status, returncode, converted = subtitle_engine.download_playlist(
                "https://example.com/p1", "en", lambda line: None, run_fn=fake_run
            )

        self.assertEqual(status, "done")
        self.assertEqual(returncode, 0)
        self.assertEqual(converted, 3)
        self.assertEqual(len(calls), 2)
        self.assertIn("--download-archive", calls[0])
        self.assertIn("--download-archive", calls[1])

    def test_stop_during_first_pass_returns_stopped(self):
        def fake_run(cmd, log, stop_event):
            return "interrupted", "stopped"

        status, returncode, converted = subtitle_engine.download_playlist(
            "https://example.com/p1", "en", lambda line: None, run_fn=fake_run
        )

        self.assertEqual(status, "stopped")

    def test_offline_then_reconnect_retries_same_pass(self):
        attempts = {"count": 0}

        def fake_run(cmd, log, stop_event):
            attempts["count"] += 1
            if attempts["count"] == 1:
                return "interrupted", "offline"
            return "ok", 0

        online_sequence = [False, True]

        def fake_is_online():
            return online_sequence.pop(0) if online_sequence else True

        with patch("subtitle_engine.is_online", side_effect=fake_is_online), \
                patch("subtitle_engine.time.sleep", return_value=None), \
                patch("subtitle_engine.convert_vtt_files", return_value=0):
            status, returncode, converted = subtitle_engine.download_playlist(
                "https://example.com/p1", "en", lambda line: None, run_fn=fake_run
            )

        self.assertEqual(status, "done")
        self.assertGreaterEqual(attempts["count"], 3)  # pass 1 retried once, then pass 2
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `/opt/homebrew/bin/python3 tests/test_subtitle_engine.py -v`
Expected: FAIL — `test_missing_yt_dlp_returns_error` etc. fail because `download_playlist` still returns a 2-tuple, not `(status, returncode, converted)`

- [ ] **Step 3: Write the implementation**

In `subtitle_engine.py`, replace the entire `download_playlist` function with:

```python
def download_playlist(url, fallback_langs, log, stop_event=None,
                       run_fn=_run_interruptible):
    """Run the full pipeline for one playlist/video URL: real subtitles
    first, auto-caption fallback second, then convert everything to
    plain text. `log(line)` is called for each line of progress output.

    Uses a per-URL --download-archive file for each pass, so calling
    this again with the same url safely resumes: already-processed
    videos are skipped automatically, nothing is missed or redone.

    Returns (status, returncode, converted_count) where status is one
    of "done", "stopped" (stop_event was set, or a stop arrived while
    waiting to reconnect), or "error" (yt-dlp isn't installed)."""
    yt_dlp = find_yt_dlp()
    if not yt_dlp:
        log("Error: yt-dlp not found. Install it with: brew install yt-dlp")
        return "error", 1, 0

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    out_template = os.path.join(OUTPUT_DIR, "%(playlist_title)s/%(title)s.%(ext)s")
    manual_archive, auto_archive = _archive_paths(url)

    def run_pass(cmd, description):
        log(description)
        while True:
            status, result = run_fn(cmd, log, stop_event)
            if status == "ok":
                return result
            if result == "stopped":
                return None
            log("=== Connection lost - waiting to reconnect... ===")
            while True:
                if stop_event is not None and stop_event.is_set():
                    return None
                if is_online():
                    log("=== Back online, resuming... ===")
                    break
                time.sleep(5)

    # Pass 1: real subtitles in every language actually uploaded.
    # "all" is safe here since manual-subtitle counts per video are small.
    manual_cmd = [
        yt_dlp,
        "--sub-langs", "all",
        "--write-subs",
        "--skip-download",
        "--download-archive", manual_archive,
        "-o", out_template,
        url,
    ]
    returncode = run_pass(manual_cmd, "=== Fetching real subtitles ===")
    if returncode is None:
        return "stopped", 1, 0

    # Pass 2: auto-generated captions, only in the chosen fallback
    # language(s) - YouTube exposes ~100 auto-translated language
    # options for every video, and requesting "all" of them gets
    # rate-limited instantly. Videos that already got a real subtitle
    # in pass 1 are left untouched (yt-dlp won't overwrite an existing
    # file).
    auto_cmd = [
        yt_dlp,
        "--sub-langs", fallback_langs,
        "--write-auto-subs",
        "--skip-download",
        "--download-archive", auto_archive,
        "-o", out_template,
        url,
    ]
    auto_returncode = run_pass(
        auto_cmd,
        f"=== Fetching auto-generated captions as fallback ({fallback_langs}) ===",
    )
    if auto_returncode is None:
        return "stopped", 1, 0

    log("=== Converting to plain text ===")
    converted = convert_vtt_files(OUTPUT_DIR)
    log(f"Converted {converted} file(s) to plain .txt")

    return "done", (returncode or auto_returncode), converted
```

In `native_host.py`, change line 44 from:

```python
    returncode, converted = download_playlist(url, fallback_langs, log)
```

to:

```python
    _status, returncode, converted = download_playlist(url, fallback_langs, log)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `/opt/homebrew/bin/python3 tests/test_subtitle_engine.py -v`
Expected: all tests PASS

Also sanity-check `native_host.py` still parses correctly:
Run: `/opt/homebrew/bin/python3 -m py_compile native_host.py`
Expected: no output (success)

- [ ] **Step 5: Commit**

```bash
cd "/Users/fadielnajjar/Applications/PlaylistSubtitles"
git add subtitle_engine.py native_host.py tests/test_subtitle_engine.py
git commit -m "Make download_playlist archive-based and resumable

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

## Task 6: Queue orchestration (`run_queue`)

**Files:**
- Modify: `subtitle_engine.py`
- Test: `tests/test_subtitle_engine.py`

**Interfaces:**
- Consumes: `download_playlist()` (Task 5), `save_queue()` from `queue_state.py` (Task 1).
- Produces: `run_queue(queue: dict, log: Callable[[str], None], stop_event: threading.Event, on_item_update: Callable[[dict], None], state_path: str) -> None`. Mutates `queue` in place. Task 7 (GUI) calls this directly.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_subtitle_engine.py`:

```python
from queue_state import default_queue, load_queue, new_queue_item


class TestRunQueue(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_path = os.path.join(self.tmp.name, "queue.json")

    def test_processes_items_in_order_and_marks_done(self):
        queue = default_queue()
        queue["items"] = [
            new_queue_item("https://example.com/p1"),
            new_queue_item("https://example.com/p2"),
        ]
        seen_urls = []

        def fake_download(url, fallback_langs, log, stop_event=None):
            seen_urls.append(url)
            return "done", 0, 1

        updates = []
        with patch("subtitle_engine.download_playlist", side_effect=fake_download):
            subtitle_engine.run_queue(
                queue, lambda line: None, threading.Event(), updates.append,
                self.state_path,
            )

        self.assertEqual(
            seen_urls, ["https://example.com/p1", "https://example.com/p2"]
        )
        self.assertTrue(all(i["status"] == "done" for i in queue["items"]))
        self.assertEqual(queue["queue_status"], "idle")

        reloaded = load_queue(self.state_path)
        self.assertEqual(reloaded["items"][0]["status"], "done")

    def test_skips_already_done_items(self):
        queue = default_queue()
        done_item = new_queue_item("https://example.com/p1")
        done_item["status"] = "done"
        queue["items"] = [done_item, new_queue_item("https://example.com/p2")]
        seen_urls = []

        def fake_download(url, fallback_langs, log, stop_event=None):
            seen_urls.append(url)
            return "done", 0, 1

        with patch("subtitle_engine.download_playlist", side_effect=fake_download):
            subtitle_engine.run_queue(
                queue, lambda line: None, threading.Event(), lambda item: None,
                self.state_path,
            )

        self.assertEqual(seen_urls, ["https://example.com/p2"])

    def test_error_in_one_item_does_not_stop_the_rest(self):
        queue = default_queue()
        queue["items"] = [
            new_queue_item("https://example.com/bad"),
            new_queue_item("https://example.com/p2"),
        ]

        def fake_download(url, fallback_langs, log, stop_event=None):
            if "bad" in url:
                return "done", 1, 0
            return "done", 0, 1

        with patch("subtitle_engine.download_playlist", side_effect=fake_download):
            subtitle_engine.run_queue(
                queue, lambda line: None, threading.Event(), lambda item: None,
                self.state_path,
            )

        self.assertEqual(queue["items"][0]["status"], "error")
        self.assertEqual(queue["items"][1]["status"], "done")

    def test_stop_event_halts_queue_without_marking_remaining(self):
        queue = default_queue()
        queue["items"] = [
            new_queue_item("https://example.com/p1"),
            new_queue_item("https://example.com/p2"),
        ]
        stop_event = threading.Event()

        def fake_download(url, fallback_langs, log, stop_event=None):
            return "stopped", 1, 0

        with patch("subtitle_engine.download_playlist", side_effect=fake_download):
            subtitle_engine.run_queue(
                queue, lambda line: None, stop_event, lambda item: None,
                self.state_path,
            )

        self.assertEqual(queue["queue_status"], "stopped")
        self.assertEqual(queue["items"][0]["status"], "pending")
        self.assertEqual(queue["items"][1]["status"], "pending")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `/opt/homebrew/bin/python3 tests/test_subtitle_engine.py -v`
Expected: FAIL — `AttributeError: module 'subtitle_engine' has no attribute 'run_queue'`

- [ ] **Step 3: Write the implementation**

In `subtitle_engine.py`, change the `queue_state` import added in Task 3 from:

```python
from queue_state import STATE_DIR
```

to:

```python
from queue_state import STATE_DIR, save_queue
```

Add this function at the end of the file:

```python
def run_queue(queue, log, stop_event, on_item_update, state_path):
    """Process queue["items"] in order, skipping ones already "done".
    Mutates `queue` in place and persists it to state_path after every
    status change; calls on_item_update(item) on every change so a
    caller (e.g. a GUI) can reflect live progress.

    Stops without touching any remaining items as soon as an item's
    download reports status "stopped" (see download_playlist).
    queue["queue_status"] ends as "stopped" in that case, or "idle" once
    every item has been processed."""
    queue["queue_status"] = "running"
    save_queue(state_path, queue)

    total = len(queue["items"])
    for index, item in enumerate(queue["items"]):
        if item["status"] == "done":
            continue
        if stop_event is not None and stop_event.is_set():
            queue["queue_status"] = "stopped"
            save_queue(state_path, queue)
            return

        queue["current_index"] = index
        item["status"] = "running"
        item["error"] = None
        save_queue(state_path, queue)
        on_item_update(item)

        def item_log(line, index=index, total=total):
            log(f"[{index + 1}/{total}] {line}")

        status, returncode, _converted = download_playlist(
            item["url"], queue["fallback_lang"], item_log, stop_event
        )

        if status == "stopped":
            item["status"] = "pending"
            queue["queue_status"] = "stopped"
            save_queue(state_path, queue)
            on_item_update(item)
            return

        item["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        item["status"] = "done" if status == "done" and returncode == 0 else "error"
        if item["status"] == "error":
            item["error"] = "yt-dlp exited with an error - see log above."
        save_queue(state_path, queue)
        on_item_update(item)

    queue["queue_status"] = "idle"
    save_queue(state_path, queue)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `/opt/homebrew/bin/python3 tests/test_subtitle_engine.py -v`
Expected: all tests PASS (the full file should now have ~17 tests, all green)

- [ ] **Step 5: Commit**

```bash
cd "/Users/fadielnajjar/Applications/PlaylistSubtitles"
git add subtitle_engine.py tests/test_subtitle_engine.py
git commit -m "Add run_queue to sequentially process multiple playlists

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

## Task 7: GUI rewrite — queue input, list, language dropdown, Start/Stop/Resume

**Files:**
- Modify: `subtitle_downloader.py` (full rewrite of the `App` class body and the module-level imports)

**Interfaces:**
- Consumes: `new_queue_item`, `default_queue`, `load_queue`, `save_queue` (Task 1), `QUEUE_STATE_PATH`, `OUTPUT_DIR`, `find_yt_dlp`, `run_queue` (Tasks 3 & 6).
- Produces: nothing new for other tasks — Task 8 extends this same `App` class with one more method and a small `__main__` change.

This task has no automated tests (Tkinter GUI code — this project's established pattern, used throughout its development so far, is manual verification by actually running the app). Verification is a manual test at the end of this task.

- [ ] **Step 1: Replace `subtitle_downloader.py`**

Replace the entire file with:

```python
#!/usr/bin/env python3
"""Local GUI app: queue and download subtitles for one or more YouTube
playlists via yt-dlp."""

import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

from queue_state import QUEUE_STATE_PATH, default_queue, load_queue, new_queue_item, save_queue
from subtitle_engine import OUTPUT_DIR, find_yt_dlp, run_queue

LANGUAGES = [
    ("English", "en"),
    ("Arabic", "ar"),
    ("Spanish", "es"),
    ("French", "fr"),
    ("German", "de"),
    ("Portuguese", "pt"),
    ("Hindi", "hi"),
    ("Japanese", "ja"),
    ("Korean", "ko"),
    ("Russian", "ru"),
    ("Turkish", "tr"),
    ("Chinese", "zh-Hans"),
]
LANG_CODE_BY_NAME = dict(LANGUAGES)


class App:
    def __init__(self, root):
        self.root = root
        root.title("Playlist Subtitle Downloader")
        root.geometry("700x560")
        root.minsize(560, 420)

        self.queue = load_queue(QUEUE_STATE_PATH)
        self.stop_event = threading.Event()
        self.running = False

        pad = {"padx": 12, "pady": 6}

        tk.Label(root, text="Playlist URLs (one per line):").pack(anchor="w", **pad)
        self.add_text = tk.Text(root, height=4)
        self.add_text.pack(fill="x", padx=12)

        self.add_btn = tk.Button(root, text="Add to Queue", command=self.add_to_queue)
        self.add_btn.pack(pady=(4, 8))

        tk.Label(
            root, text=f"Subtitles save to: {OUTPUT_DIR}/<playlist name>/"
        ).pack(anchor="w", **pad)

        lang_frame = tk.Frame(root)
        lang_frame.pack(fill="x", padx=12)
        tk.Label(lang_frame, text="Auto-caption fallback language:").pack(side="left")
        self.lang_var = tk.StringVar(value="English")
        self.lang_combo = ttk.Combobox(
            lang_frame,
            textvariable=self.lang_var,
            values=[name for name, _code in LANGUAGES],
            state="readonly",
            width=15,
        )
        self.lang_combo.pack(side="left", padx=(6, 0))
        tk.Label(
            root,
            text="Used only for videos with no real subtitles.",
            fg="gray30",
        ).pack(anchor="w", padx=12)

        tk.Label(root, text="Queue:").pack(anchor="w", **pad)
        self.queue_tree = ttk.Treeview(
            root, columns=("status",), show="tree headings", height=6
        )
        self.queue_tree.heading("#0", text="Playlist URL")
        self.queue_tree.heading("status", text="Status")
        self.queue_tree.column("status", width=110, anchor="center")
        self.queue_tree.pack(fill="x", padx=12)

        btn_frame = tk.Frame(root)
        btn_frame.pack(pady=8)
        self.start_btn = tk.Button(
            btn_frame, text="Start Queue", command=self.start_queue
        )
        self.start_btn.pack(side="left", padx=4)
        self.stop_btn = tk.Button(
            btn_frame, text="Stop", command=self.stop_queue, state="disabled"
        )
        self.stop_btn.pack(side="left", padx=4)
        self.resume_btn = tk.Button(
            btn_frame, text="Resume", command=self.start_queue, state="disabled"
        )
        self.resume_btn.pack(side="left", padx=4)

        self.status_var = tk.StringVar(value="Ready.")
        tk.Label(root, textvariable=self.status_var, anchor="w").pack(
            fill="x", padx=12
        )

        self.log = scrolledtext.ScrolledText(root, state="disabled", height=12)
        self.log.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        self.refresh_queue_view()
        self.refresh_buttons()

    def log_line(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def refresh_queue_view(self):
        for row in self.queue_tree.get_children():
            self.queue_tree.delete(row)
        for item in self.queue["items"]:
            label = item["title"] or item["url"]
            self.queue_tree.insert(
                "", "end", iid=item["id"], text=label, values=(item["status"],)
            )

    def refresh_buttons(self):
        self.start_btn.configure(state="disabled" if self.running else "normal")
        self.stop_btn.configure(state="normal" if self.running else "disabled")
        can_resume = (
            not self.running and self.queue.get("queue_status") == "stopped"
        )
        self.resume_btn.configure(state="normal" if can_resume else "disabled")

    def add_to_queue(self):
        raw = self.add_text.get("1.0", "end")
        existing_urls = {item["url"] for item in self.queue["items"]}
        added = 0
        for line in raw.splitlines():
            url = line.strip()
            if not url or url in existing_urls:
                continue
            self.queue["items"].append(new_queue_item(url))
            existing_urls.add(url)
            added += 1
        if added:
            save_queue(QUEUE_STATE_PATH, self.queue)
            self.refresh_queue_view()
            self.add_text.delete("1.0", "end")
        else:
            messagebox.showinfo(
                "Nothing added", "Paste at least one new playlist URL."
            )

    def start_queue(self):
        if self.running:
            return
        if not self.queue["items"]:
            messagebox.showwarning(
                "Empty queue", "Add at least one playlist URL first."
            )
            return
        if not find_yt_dlp():
            messagebox.showerror(
                "yt-dlp not found",
                "Could not find yt-dlp on this machine.\n"
                "Install it with: brew install yt-dlp\n"
                "or: pip install yt-dlp",
            )
            return

        self.queue["fallback_lang"] = LANG_CODE_BY_NAME[self.lang_var.get()]
        self.stop_event.clear()
        self.running = True
        self.status_var.set("Downloading subtitles...")
        self.refresh_buttons()

        thread = threading.Thread(target=self.run_queue_thread, daemon=True)
        thread.start()

    def stop_queue(self):
        self.stop_event.set()
        self.status_var.set("Stopping...")

    def run_queue_thread(self):
        def log(line):
            self.root.after(0, self.log_line, line)

        def on_item_update(item):
            self.root.after(0, self.handle_item_update, dict(item))

        run_queue(self.queue, log, self.stop_event, on_item_update, QUEUE_STATE_PATH)
        self.root.after(0, self.on_queue_finished)

    def handle_item_update(self, item):
        if self.queue_tree.exists(item["id"]):
            label = item["title"] or item["url"]
            self.queue_tree.item(item["id"], text=label, values=(item["status"],))

    def on_queue_finished(self):
        self.running = False
        if self.queue.get("queue_status") == "stopped":
            self.status_var.set("Stopped. Click Resume to continue.")
        else:
            done = sum(1 for i in self.queue["items"] if i["status"] == "done")
            self.status_var.set(
                f"Done. {done}/{len(self.queue['items'])} playlist(s) saved to {OUTPUT_DIR}"
            )
        self.refresh_buttons()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)

    def _activate_and_redraw():
        # Launching from a .command/Terminal script often leaves the Tk
        # window as a background window, which on macOS's system Tk
        # renders labels/entries in a near-invisible inactive color.
        # Force it to the front and give it real focus, then nudge its
        # size to force a repaint.
        root.lift()
        root.attributes("-topmost", True)
        root.after(200, lambda: root.attributes("-topmost", False))
        root.focus_force()
        w, h = root.winfo_width(), root.winfo_height()
        root.geometry(f"{w+1}x{h+1}")
        root.geometry(f"{w}x{h}")

    root.after(50, _activate_and_redraw)
    root.mainloop()
```

- [ ] **Step 2: Syntax-check**

Run: `/opt/homebrew/bin/python3 -m py_compile subtitle_downloader.py`
Expected: no output (success)

- [ ] **Step 3: Manual test**

Run the app (`"/Users/fadielnajjar/Applications/PlaylistSubtitles/Launch Subtitle Downloader.command"` or directly `/opt/homebrew/bin/python3 subtitle_downloader.py`), then:
1. Paste 2 short YouTube playlist/video URLs into the text box (one per line), click **Add to Queue** — confirm both appear in the Queue list with status "pending".
2. Pick a language from the dropdown other than English, confirm it's selectable.
3. Click **Start Queue** — confirm the first item's status updates to "running" then "done" (or "error" for a bad URL), the log shows `[1/2] ...`-prefixed lines, and the second item then starts.
4. Click **Stop** partway through a download — confirm the log shows it stopping, the current item's status returns to "pending", and the **Resume** button becomes enabled.
5. Click **Resume** — confirm it continues (the log for that playlist should show far fewer "Downloading subtitles" lines than a from-scratch run, since already-processed videos are skipped via the archive file).

- [ ] **Step 4: Commit**

```bash
cd "/Users/fadielnajjar/Applications/PlaylistSubtitles"
git add subtitle_downloader.py
git commit -m "Rewrite GUI around a multi-playlist queue with Start/Stop/Resume

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

## Task 8: Resume-on-launch prompt

**Files:**
- Modify: `subtitle_downloader.py`

**Interfaces:**
- Consumes: `has_unfinished()` (Task 1), `App.start_queue()` (Task 7).

- [ ] **Step 1: Add the method**

In `subtitle_downloader.py`, add this import to the existing `from queue_state import ...` line — change:

```python
from queue_state import QUEUE_STATE_PATH, default_queue, load_queue, new_queue_item, save_queue
```

to:

```python
from queue_state import (
    QUEUE_STATE_PATH,
    default_queue,
    has_unfinished,
    load_queue,
    new_queue_item,
    save_queue,
)
```

Add this method to the `App` class, directly after `on_queue_finished`:

```python
    def maybe_prompt_resume(self):
        if not has_unfinished(self.queue):
            return
        unfinished = [i for i in self.queue["items"] if i["status"] != "done"]
        resume = messagebox.askyesno(
            "Resume queue?",
            f"Resume previous queue of {len(unfinished)} playlist(s)?",
        )
        if resume:
            self.start_queue()
        else:
            self.queue = default_queue()
            save_queue(QUEUE_STATE_PATH, self.queue)
            self.refresh_queue_view()
```

- [ ] **Step 2: Wire it up on launch**

Change the `if __name__ == "__main__":` block from:

```python
if __name__ == "__main__":
    root = tk.Tk()
    App(root)

    def _activate_and_redraw():
```

to:

```python
if __name__ == "__main__":
    root = tk.Tk()
    app = App(root)

    def _activate_and_redraw():
```

And add one line right after the existing `root.after(50, _activate_and_redraw)`:

```python
    root.after(50, _activate_and_redraw)
    root.after(300, app.maybe_prompt_resume)
    root.mainloop()
```

- [ ] **Step 3: Syntax-check**

Run: `/opt/homebrew/bin/python3 -m py_compile subtitle_downloader.py`
Expected: no output (success)

- [ ] **Step 4: Manual test**

1. Start the app, add a playlist to the queue, click **Start Queue**.
2. While it's downloading, quit the app entirely (Cmd+Q or close the window).
3. Relaunch the app — confirm a dialog appears: "Resume previous queue of 1 playlist(s)?"
4. Click **Yes** — confirm it resumes and continues from the archive (not from scratch).
5. Repeat steps 1-3, but click **No** this time — confirm the queue list is now empty and `state/queue.json` reflects an empty queue.

- [ ] **Step 5: Commit**

```bash
cd "/Users/fadielnajjar/Applications/PlaylistSubtitles"
git add subtitle_downloader.py
git commit -m "Prompt to resume an unfinished queue when the app relaunches

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

## Task 9: End-to-end verification

**Files:** none (verification only)

This is the integration pass the spec's Testing section calls for — confirming the pieces work together against real yt-dlp/network conditions, not just mocks.

- [ ] **Step 1: Run the full automated test suite**

```bash
cd "/Users/fadielnajjar/Applications/PlaylistSubtitles"
/opt/homebrew/bin/python3 tests/test_queue_state.py -v
/opt/homebrew/bin/python3 tests/test_subtitle_engine.py -v
```

Expected: every test PASSES.

- [ ] **Step 2: Real short playlist, killed and resumed**

Pick a real 2-3 video playlist. Start it in the app, force-quit the app (not the Stop button — actually kill it, e.g. `pkill -f subtitle_downloader.py`) partway through pass 1. Relaunch, accept the resume prompt, and confirm in the log that the videos already processed are skipped (no re-fetch) and the run completes with every video accounted for (check `~/Downloads/Subtitles/<playlist>/` has one `.txt` per video, or an error explicitly logged for any that had none).

- [ ] **Step 3: Network-loss toggle**

Start a real download, turn off Wi-Fi mid-run. Confirm the log shows `=== Connection lost - waiting to reconnect... ===` and the current yt-dlp process actually stops (check `ps aux | grep yt-dlp` shows nothing, not a hung process). Turn Wi-Fi back on, confirm the log shows `=== Back online, resuming... ===` and the run continues on its own without clicking anything.

- [ ] **Step 4: Multi-playlist queue with one bad URL**

Queue 2 real playlists plus one deliberately broken URL (e.g. `https://www.youtube.com/playlist?list=PLdoesnotexist000`) in between them. Start the queue. Confirm the bad one is marked "error" in the queue list (with a message), and both real playlists still complete successfully — the bad one doesn't stop the queue.

- [ ] **Step 5: Commit** (only if any fixes were needed above)

```bash
cd "/Users/fadielnajjar/Applications/PlaylistSubtitles"
git add -A
git commit -m "Fix issues found during end-to-end verification

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```
