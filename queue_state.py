#!/usr/bin/env python3
"""Queue persistence: a small list of playlist URLs with per-item status,
saved to disk so a queue survives the app being stopped or quit."""

import json
import os
import threading
import time
import uuid

APP_DIR = os.path.dirname(os.path.abspath(__file__))
# The installed app points this outside its bundle, which gets replaced on rebuild.
STATE_DIR = os.environ.get("TANZEEL_STATE_DIR") or os.path.join(APP_DIR, "state")
QUEUE_STATE_PATH = os.path.join(STATE_DIR, "queue.json")

_save_lock = threading.Lock()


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
    tmp_path = f"{state_path}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    with _save_lock:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(queue, f, indent=2)
        os.replace(tmp_path, state_path)


def has_unfinished(queue):
    return any(item["status"] in ("pending", "running") for item in queue["items"])
