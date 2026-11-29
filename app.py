#!/usr/bin/env python3
"""Tanzeel: the desktop window, its queue, and the bridge the interface calls."""

import copy
import json
import os
import subprocess
import sys
import threading

APP_NAME = "Tanzeel"
HERE = os.path.dirname(os.path.abspath(__file__))

import media_engine
import queue_state
import subtitle_engine

DEFAULT_SETTINGS = {
    "dest": os.path.expanduser("~/Downloads/Videos"),
    "theme": "auto",
    "lang": "ar",
    "channel": "",
    "browser": "",
    "sub_lang": "en",
}
ALLOWED = {
    "theme": ("auto", "light", "dark"),
    "lang": ("ar", "en"),
    "browser": ("", *media_engine.BROWSERS),
}
SUB_LANGS = ("en", "ar", "es", "fr", "de", "pt", "hi", "ja", "ko", "ru", "tr",
             "zh-Hans")


def notify(message):
    # Passed as arguments so titles can never be read as AppleScript.
    subprocess.run(
        ["osascript", "-e", "on run argv",
         "-e", "display notification (item 1 of argv) with title (item 2 of argv)",
         "-e", "end run", message, APP_NAME],
        capture_output=True,
    )


def clean_item(raw, sub_lang):
    """Validate one item sent by the interface; None if unusable."""
    url = str(raw.get("url") or "").strip()
    if not media_engine.valid_url(url):
        return None
    kind = raw.get("type")
    quality = raw.get("quality")
    position = raw.get("playlist_item")
    thumbnail = raw.get("thumbnail")
    item = queue_state.new_queue_item(url)
    item.update(
        title=str(raw.get("title") or url)[:300],
        thumbnail=thumbnail if media_engine.valid_url(thumbnail) else None,
        type=kind if kind in ("video", "audio", "subs", "transcript")
        else "video",
        quality=quality if type(quality) is int and quality > 0 else None,
        container=raw.get("container")
        if raw.get("container") in media_engine.CONTAINERS else "mp4",
        audio_format=raw.get("audio_format")
        if raw.get("audio_format") in media_engine.AUDIO_FORMATS else "mp3",
        sub_lang=raw.get("sub_lang")
        if raw.get("sub_lang") in SUB_LANGS else sub_lang,
        folder=media_engine.safe_folder(raw.get("folder")),
        playlist_item=position if type(position) is int and position > 0 else None,
        progress=None,
        path=None,
        note=None,
    )
    return item


class Api:
    """Every public method here is callable from the interface.
    Attributes start with "_" so pywebview does not expose them."""

    def __init__(self, state_dir=queue_state.STATE_DIR, run_job=media_engine.run_job):
        self._queue_path = os.path.join(state_dir, "app_queue.json")
        self._settings_path = os.path.join(state_dir, "settings.json")
        self._run_job = run_job
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._worker = None
        self._running = False
        self._window = None
        self._version = None

        self._queue = queue_state.load_queue(self._queue_path)
        for item in self._queue["items"]:
            if item["status"] == "running":
                item["status"] = "pending"
        self._settings = dict(DEFAULT_SETTINGS)
        if os.path.exists(self._settings_path):
            with open(self._settings_path, encoding="utf-8") as f:
                self._settings.update(json.load(f))

    # -- state ---------------------------------------------------------

    def _save(self):
        queue_state.save_queue(self._queue_path, self._queue)

    def get_state(self):
        with self._lock:
            return {
                "items": copy.deepcopy(self._queue["items"]),
                "running": self._running,
                "stopping": self._running and self._stop.is_set(),
                "settings": dict(self._settings),
            }

    def set_settings(self, changes):
        with self._lock:
            for key, value in (changes or {}).items():
                if key in ALLOWED and value in ALLOWED[key]:
                    self._settings[key] = value
                elif key == "channel":
                    self._settings[key] = str(value)[:300]
                elif key == "sub_lang" and value in SUB_LANGS:
                    self._settings[key] = value
            queue_state.save_queue(self._settings_path, self._settings)
            return dict(self._settings)

    # -- looking things up ---------------------------------------------

    def analyze(self, url):
        try:
            data = media_engine.analyze(url, self._settings["browser"])
            return {"ok": True, "data": data}
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "timeout"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def library(self):
        try:
            data = media_engine.library(
                self._settings["channel"], self._settings["browser"])
            return {"ok": True, "data": data}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # -- queue ---------------------------------------------------------

    def add(self, raw_items):
        with self._lock:
            added = [item for raw in raw_items or []
                     if (item := clean_item(raw, self._settings["sub_lang"]))]
            self._queue["items"].extend(added)
            self._save()
        self.start()
        return len(added)

    def start(self):
        with self._lock:
            if self._running or not any(
                    i["status"] == "pending" for i in self._queue["items"]):
                return
            self._stop.clear()
            self._running = True
            self._worker = threading.Thread(target=self._work, daemon=True)
            self._worker.start()

    def stop(self):
        self._stop.set()

    def remove(self, item_id):
        with self._lock:
            self._queue["items"] = [
                i for i in self._queue["items"]
                if i["id"] != item_id or i["status"] == "running"]
            self._save()

    def clear_done(self):
        with self._lock:
            self._queue["items"] = [
                i for i in self._queue["items"] if i["status"] != "done"]
            self._save()

    def retry(self, item_id):
        with self._lock:
            for item in self._queue["items"]:
                if item["id"] == item_id and item["status"] == "error":
                    item.update(status="pending", error=None)
            self._save()
        self.start()

    def _work(self):
        finished = 0
        while True:
            with self._lock:
                item = None if self._stop.is_set() else next(
                    (i for i in self._queue["items"] if i["status"] == "pending"),
                    None)
                if item is None:
                    self._running = False
                    break
                item.update(status="running", error=None, note=None, progress=None)
                self._save()
                settings = dict(self._settings)

            def on_progress(progress, item=item):
                with self._lock:
                    item["progress"] = progress

            try:
                result = self._run_job(
                    item, settings["dest"], settings["browser"], self._stop,
                    on_progress)
            except Exception as exc:
                result = {"status": "error", "error": str(exc),
                          "path": None, "note": None}

            with self._lock:
                stopped = result["status"] == "stopped"
                item.update(
                    status="pending" if stopped else result["status"],
                    error=result["error"], path=result["path"],
                    note=result["note"], progress=None)
                self._save()
                finished += result["status"] == "done"

        if finished and not self._stop.is_set():
            notify(f"اكتمل تحميل {finished}" if self._settings["lang"] == "ar"
                   else f"{finished} download(s) finished")

    def _shutdown(self):
        self._stop.set()
        if self._worker is not None:
            self._worker.join(timeout=8)

    # -- system --------------------------------------------------------

    def paste(self):
        return subprocess.run(
            ["pbpaste"], capture_output=True, text=True,
            env={**os.environ, "LANG": "en_US.UTF-8"},
        ).stdout.strip()

    def choose_folder(self):
        import webview
        picked = self._window.create_file_dialog(
            webview.FileDialog.FOLDER, directory=self._settings["dest"])
        if picked:
            with self._lock:
                self._settings["dest"] = picked[0]
                queue_state.save_queue(self._settings_path, self._settings)
        return self._settings["dest"]

    def open_folder(self):
        os.makedirs(self._settings["dest"], exist_ok=True)
        subprocess.run(["open", self._settings["dest"]])

    def reveal(self, item_id):
        # Takes an id, not a path, so the interface cannot open arbitrary files.
        with self._lock:
            path = next((i["path"] for i in self._queue["items"]
                         if i["id"] == item_id), None)
        if path and os.path.isfile(path):
            subprocess.run(["open", "-R", path])
        elif path and os.path.isdir(path):
            subprocess.run(["open", path])
        else:
            self.open_folder()

    def engine_version(self):
        if self._version is None:
            yt_dlp = subtitle_engine.find_yt_dlp()
            if yt_dlp:
                self._version = subprocess.run(
                    [yt_dlp, "--version"], capture_output=True, text=True
                ).stdout.strip()
        return self._version

    def update_engine(self):
        if self._running:
            return {"ok": False, "error": "busy"}
        if sys.prefix == sys.base_prefix:
            return {"ok": False, "error": "not running from the app environment"}
        try:
            result = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-U",
                 "yt-dlp[default,curl-cffi]"],
                capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "timeout"}
        if result.returncode != 0:
            return {"ok": False, "error": result.stderr.strip()[-300:]}
        self._version = None
        return {"ok": True, "version": self.engine_version()}


def setup_path():
    """Apps opened from Finder get a bare PATH. Our own yt-dlp comes first,
    then Homebrew for ffmpeg and node."""
    os.environ["PATH"] = os.pathsep.join([
        os.path.dirname(sys.executable), os.environ.get("PATH", ""),
        "/opt/homebrew/bin", "/usr/local/bin",
    ])


def brand_process():
    """Show our name and icon in the Dock instead of Python's."""
    try:
        from AppKit import NSApplication, NSImage
        from Foundation import NSBundle
    except ImportError:
        return
    NSBundle.mainBundle().infoDictionary()["CFBundleName"] = APP_NAME
    icon = os.path.join(HERE, "icon.icns")
    if os.path.exists(icon):
        NSApplication.sharedApplication().setApplicationIconImage_(
            NSImage.alloc().initWithContentsOfFile_(icon))


def main():
    import webview

    setup_path()
    brand_process()
    api = Api()
    window = webview.create_window(
        APP_NAME, os.path.join(HERE, "ui", "index.html"), js_api=api,
        width=1080, height=760, min_size=(760, 560), text_select=True)
    api._window = window
    window.events.closing += api._shutdown
    webview.start()
    api._shutdown()


if __name__ == "__main__":
    main()
