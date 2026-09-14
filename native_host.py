#!/usr/bin/env python3
"""Chrome native messaging host for the Playlist Subtitle Downloader
extension. Speaks Chrome's length-prefixed JSON protocol over
stdin/stdout and runs the shared download pipeline."""

import json
import struct
import sys

from subtitle_engine import download_playlist


def send_message(message):
    encoded = json.dumps(message).encode("utf-8")
    sys.stdout.buffer.write(struct.pack("<I", len(encoded)))
    sys.stdout.buffer.write(encoded)
    sys.stdout.buffer.flush()


def read_message():
    raw_length = sys.stdin.buffer.read(4)
    if len(raw_length) == 0:
        return None
    length = struct.unpack("<I", raw_length)[0]
    data = sys.stdin.buffer.read(length)
    return json.loads(data.decode("utf-8"))


def handle_download(message):
    url = (message.get("url") or "").strip()
    fallback_langs = (message.get("fallback_langs") or "en").strip() or "en"

    if not url:
        send_message({"type": "error", "text": "No URL provided."})
        send_message({"type": "done", "returncode": 1, "converted": 0})
        return

    def log(line):
        try:
            send_message({"type": "log", "text": line})
        except (BrokenPipeError, OSError):
            pass  # extension went away; let the download keep running

    _status, returncode, converted = download_playlist(
        url, fallback_langs, log, max_offline_wait=600
    )

    try:
        send_message(
            {"type": "done", "returncode": returncode, "converted": converted}
        )
    except (BrokenPipeError, OSError):
        pass


def main():
    while True:
        message = read_message()
        if message is None:
            break
        if message.get("action") == "download":
            handle_download(message)


if __name__ == "__main__":
    main()
