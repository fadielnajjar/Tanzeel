#!/usr/bin/env python3
"""Subtitle download/convert logic, plus the interruptible yt-dlp runner
shared with media_engine."""

import hashlib
import os
import re
import shutil
import socket
import subprocess
import threading
import time

from queue_state import STATE_DIR, save_queue

ARCHIVE_DIR = os.path.join(STATE_DIR, "archives")
OUTPUT_DIR = os.path.expanduser("~/Downloads/Subtitles")
YT_DLP_FALLBACK = os.path.expanduser("~/.local/bin/yt-dlp")

TAG_RE = re.compile(r"<[^>]+>")


def find_yt_dlp():
    found = shutil.which("yt-dlp")
    if found:
        return found
    if os.path.isfile(YT_DLP_FALLBACK) and os.access(YT_DLP_FALLBACK, os.X_OK):
        return YT_DLP_FALLBACK
    return None


def is_online(timeout=3):
    """Cheap connectivity probe: True if we can open a TCP connection to
    a well-known, highly-available host. Tries a second host before
    giving up, since some networks block one of these outright even
    when the real internet is fine."""
    for host, port in (("8.8.8.8", 53), ("1.1.1.1", 53)):
        try:
            socket.create_connection((host, port), timeout=timeout).close()
            return True
        except OSError:
            continue
    return False


def _archive_paths(url, fallback_langs):
    """Per-URL --download-archive file paths, one for each pass, so a
    resumed run can skip videos it already fully processed - even ones
    that turned out to have no subtitles at all.

    The auto-caption pass's archive is also keyed by fallback_langs:
    pass 1 (manual subtitles, always --sub-langs all) is
    language-independent, but pass 2 depends on which fallback
    language was requested, so re-running with a different language
    must not be skipped as "already done"."""
    key = hashlib.md5(url.encode("utf-8")).hexdigest()
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    manual = os.path.join(ARCHIVE_DIR, f"{key}_manual.txt")
    auto = os.path.join(ARCHIVE_DIR, f"{key}_auto_{fallback_langs}.txt")
    return manual, auto


def vtt_to_text(vtt_path):
    """Strip a .vtt subtitle file down to plain, continuous words.

    YouTube's auto-captions scroll two lines at a time, re-showing the
    previous line as context before a new one appears below it - so the
    raw file repeats most lines. This keeps only genuinely new lines
    and drops all timing/formatting markup.
    """
    with open(vtt_path, "r", encoding="utf-8", errors="ignore") as f:
        raw_lines = f.read().splitlines()

    lines = []
    for raw in raw_lines:
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("WEBVTT") or stripped.startswith("Kind:") \
                or stripped.startswith("Language:"):
            continue
        if "-->" in stripped or stripped.isdigit():
            continue
        cleaned = TAG_RE.sub("", stripped).strip()
        if cleaned:
            lines.append(cleaned)

    words = []
    last_line = None
    for line in lines:
        if line == last_line:
            continue
        words.append(line)
        last_line = line

    return re.sub(r"\s+", " ", " ".join(words)).strip()


def convert_vtt_files(root_folder):
    """Replace every .vtt under root_folder with a plain-text .txt
    (same name, just the words). Returns how many were converted."""
    converted = 0
    for dirpath, _, filenames in os.walk(root_folder):
        for name in filenames:
            if not name.endswith(".vtt"):
                continue
            vtt_path = os.path.join(dirpath, name)
            txt_path = vtt_path[: -len(".vtt")] + ".txt"
            try:
                if not os.path.exists(txt_path):
                    text = vtt_to_text(vtt_path)
                    with open(txt_path, "w", encoding="utf-8") as f:
                        f.write(text + "\n")
                    converted += 1
                os.remove(vtt_path)
            except OSError:
                pass
    return converted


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
        consecutive_offline = 0
        while process.poll() is None:
            if stop_event is not None and stop_event.is_set():
                interrupted["reason"] = "stopped"
                process.terminate()
                return
            if not is_online():
                consecutive_offline += 1
                if consecutive_offline >= 2:
                    interrupted["reason"] = "offline"
                    process.terminate()
                    return
            else:
                consecutive_offline = 0
            time.sleep(poll_interval)

    watcher = threading.Thread(target=watchdog, daemon=True)
    watcher.start()

    for line in process.stdout:
        log(line.rstrip())

    process.stdout.close()

    try:
        returncode = process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        returncode = process.wait()

    watcher.join(timeout=1)

    if interrupted["reason"]:
        return "interrupted", interrupted["reason"]
    return "ok", returncode


def run_resumable(cmd, log, stop_event=None, run_fn=_run_interruptible,
                  max_offline_wait=None):
    """Run cmd, restarting it whenever connectivity drops and returns.
    Returns the exit code, None if stopped, or "timeout" if
    max_offline_wait seconds passed without a connection."""
    while True:
        status, result = run_fn(cmd, log, stop_event)
        if status == "ok":
            return result
        if result == "stopped":
            return None
        log("=== Connection lost - waiting to reconnect... ===")
        offline_since = time.time()
        while True:
            if stop_event is not None and stop_event.is_set():
                return None
            if is_online():
                log("=== Back online, resuming... ===")
                break
            if max_offline_wait is not None and (
                time.time() - offline_since
            ) > max_offline_wait:
                log(
                    "=== Gave up waiting for connectivity after "
                    f"{max_offline_wait}s ==="
                )
                return "timeout"
            time.sleep(5)


def download_playlist(url, fallback_langs, log, stop_event=None,
                       run_fn=_run_interruptible, max_offline_wait=None,
                       output_dir=None, extra_args=()):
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

    try:
        target = output_dir or OUTPUT_DIR
        os.makedirs(target, exist_ok=True)
        if output_dir:
            # One explicitly requested item: save straight into output_dir
            # and always fetch, so no download archive.
            location = ["-P", output_dir, "-o", "%(title).150B.%(ext)s"]
            manual_extra = auto_extra = location
        else:
            location = ["-o", os.path.join(
                # A single video has no playlist, so no subfolder for it.
                OUTPUT_DIR, "%(playlist_title|)s/%(title)s.%(ext)s")]
            manual_archive, auto_archive = _archive_paths(url, fallback_langs)
            manual_extra = ["--force-write-archive",
                            "--download-archive", manual_archive, *location]
            auto_extra = ["--force-write-archive",
                          "--download-archive", auto_archive, *location]

        def run_pass(cmd, description):
            log(description)
            return run_resumable(cmd, log, stop_event, run_fn, max_offline_wait)

        # Pass 1: real subtitles in every language actually uploaded.
        # "all" is safe here since manual-subtitle counts per video are small.
        manual_cmd = [
            yt_dlp,
            "--sub-langs", "all",
            "--write-subs",
            "--skip-download",
            *manual_extra,
            *extra_args,
            "--",
            url,
        ]
        returncode = run_pass(manual_cmd, "=== Fetching real subtitles ===")
        if returncode is None:
            return "stopped", 1, 0
        if returncode == "timeout":
            return "error", 1, 0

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
            *auto_extra,
            *extra_args,
            "--",
            url,
        ]
        auto_returncode = run_pass(
            auto_cmd,
            f"=== Fetching auto-generated captions as fallback ({fallback_langs}) ===",
        )
        if auto_returncode is None:
            return "stopped", 1, 0
        if auto_returncode == "timeout":
            return "error", 1, 0

        log("=== Converting to plain text ===")
        converted = convert_vtt_files(target)
        log(f"Converted {converted} file(s) to plain .txt")

        return "done", (returncode or auto_returncode), converted
    except Exception as exc:
        log(f"Error: {exc}")
        return "error", 1, 0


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
