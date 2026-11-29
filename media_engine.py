#!/usr/bin/env python3
"""Analyze links and download video, audio or subtitles with yt-dlp."""

import json
import os
import re
import shutil
import subprocess
from urllib.parse import parse_qs, urlparse

import subtitle_engine

BROWSERS = ("chrome", "safari", "firefox", "brave", "edge")
CONTAINERS = ("mp4", "mkv")
AUDIO_FORMATS = ("mp3", "m4a")
YOUTUBE_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com")
SUBTITLE_WRITTEN_RE = re.compile(
    r"(?:Writing video subtitles to: (?P<path>.+)"
    r"|Video subtitle .+ is already present"
    r"|has already been recorded in the archive)")
PLAYLIST_ITEM_RE = re.compile(r"Downloading item (\d+) of (\d+)")

# yt-dlp errors that signing in (browser cookies) can plausibly fix.
LOGIN_RE = re.compile(
    r"private|sign in|log ?in|members[- ]only|confirm your age|--cookies"
    r"|playlist does not exist",
    re.IGNORECASE,
)


def valid_url(url):
    if not isinstance(url, str):
        return False
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def needs_login(error_text):
    return bool(LOGIN_RE.search(error_text or ""))


def cookie_args(browser):
    return ["--cookies-from-browser", browser] if browser in BROWSERS else []


def safe_folder(name):
    """Turn a title from the internet into a single, harmless folder name."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", str(name or ""))
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name.encode("utf-8")[:150].decode("utf-8", "ignore").strip(" .")


def base_cmd():
    yt_dlp = subtitle_engine.find_yt_dlp()
    if not yt_dlp:
        raise RuntimeError("yt-dlp not found")
    cmd = [yt_dlp, "--ignore-config"]
    # YouTube needs a JavaScript runtime; yt-dlp only enables deno by default.
    if shutil.which("node"):
        cmd += ["--js-runtimes", "node"]
    return cmd


def _mix_args(url):
    """"Mix" playlists are endless; the pasted video is what was meant."""
    query = parse_qs(urlparse(url).query)
    if "v" in query and query.get("list", [""])[0].startswith("RD"):
        return ["--no-playlist"]
    return []


def _last_error(text):
    errors = [l for l in text.splitlines() if l.startswith("ERROR")]
    if errors:
        return errors[-1].replace("ERROR: ", "", 1)
    lines = [l for l in text.strip().splitlines() if l.strip()]
    return lines[-1] if lines else "yt-dlp failed"


def _dump(url, browser=None, always_cookies=False, run=subprocess.run):
    """`yt-dlp -J` for url. Browser cookies are only used when the
    anonymous attempt fails for a login reason (or always_cookies)."""
    def attempt(extra):
        return run(
            [*base_cmd(), "-J", "--flat-playlist", "--no-warnings", *extra,
             "--", url],
            capture_output=True, text=True, timeout=180,
        )

    extra = _mix_args(url)
    if always_cookies:
        extra += cookie_args(browser)

    result = attempt(extra)
    if (result.returncode != 0 and not always_cookies and cookie_args(browser)
            and needs_login(result.stderr)):
        result = attempt(extra + cookie_args(browser))
    if result.returncode != 0:
        raise RuntimeError(_last_error(result.stderr))
    return json.loads(result.stdout)


def _thumbnail(info):
    thumbs = [t.get("url") for t in info.get("thumbnails") or []]
    url = info.get("thumbnail") or (thumbs[-1] if thumbs else None)
    return url if url and valid_url(url) else None


def _codec_rank(fmt):
    codec = str(fmt.get("vcodec", ""))
    if codec.startswith(("avc", "h264")):
        return 2
    return 1 if codec.startswith(("vp9", "vp09")) else 0


def quality_options(info):
    """One entry per available resolution (the shorter side, so vertical
    videos read the same as horizontal ones), largest first."""
    duration = info.get("duration")

    def size(fmt):
        exact = fmt.get("filesize") or fmt.get("filesize_approx")
        if exact:
            return int(exact)
        if fmt.get("tbr") and duration:
            return int(fmt["tbr"] * 1000 / 8 * duration)
        return None

    formats = [f for f in info.get("formats") or [] if f.get("ext") != "mhtml"]
    audio = [f for f in formats
             if f.get("vcodec") == "none" and f.get("acodec") != "none"]
    # Mirror the download's sort order, so the size shown is the size fetched.
    best_audio = max(audio, key=lambda f: (
        str(f.get("acodec", "")).startswith(("mp4a", "aac")),
        f.get("abr") or f.get("tbr") or 0), default=None)
    audio_size = size(best_audio) if best_audio else None

    by_res = {}
    for fmt in formats:
        if fmt.get("vcodec") == "none":
            continue
        dims = [d for d in (fmt.get("width"), fmt.get("height")) if d]
        if not dims or min(dims) < 100:
            continue
        by_res.setdefault(min(dims), []).append(fmt)

    options = []
    for res, group in sorted(by_res.items(), reverse=True):
        top_fps = max((f.get("fps") or 0) for f in group)
        fastest = [f for f in group if (f.get("fps") or 0) == top_fps]
        pick = max(fastest, key=lambda f: (
            _codec_rank(f), f.get("protocol") == "https", f.get("tbr") or 0))
        total = size(pick)
        if total and pick.get("acodec") == "none" and audio_size:
            total += audio_size
        options.append({
            "res": res,
            "fps": round(top_fps) or None,
            "size": total,
            "portrait": (pick.get("height") or 0) > (pick.get("width") or 0),
        })
    return options, audio_size


def summarize(info, url):
    """Reduce yt-dlp's JSON to what the interface shows."""
    if info.get("_type") in ("playlist", "multi_video"):
        entries = []
        for index, entry in enumerate(info.get("entries") or [], start=1):
            if not entry:
                continue
            is_link = entry.get("_type") in ("url", "url_transparent")
            entry_url = entry.get("url") if is_link else None
            item = {
                "url": entry_url if valid_url(entry_url) else url,
                # Several videos behind one page (e.g. a multi-video post)
                # can only be picked by their position.
                "playlist_item": None if valid_url(entry_url) else index,
                "title": entry.get("title") or entry_url or f"#{index}",
                "duration": entry.get("duration"),
                "thumbnail": _thumbnail(entry),
            }
            entries.append(item)
        return {
            "kind": "playlist",
            "url": url,
            "title": info.get("title") or url,
            "uploader": info.get("uploader") or info.get("channel"),
            "source": info.get("extractor_key"),
            "entries": entries,
        }

    qualities, audio_size = quality_options(info)
    subs = set(info.get("subtitles") or {}) - {"live_chat"}
    return {
        "kind": "video",
        "url": url,
        "title": info.get("title") or url,
        "uploader": info.get("uploader") or info.get("channel"),
        "source": info.get("extractor_key"),
        "duration": info.get("duration"),
        "thumbnail": _thumbnail(info),
        "qualities": qualities,
        "audio_size": audio_size,
        "subtitles": sorted(subs),
    }


def analyze(url, browser=None, run=subprocess.run):
    if not valid_url(url):
        raise ValueError("not a link")
    url = url.strip()
    return summarize(_dump(url, browser, run=run), url)


def channel_playlists_url(text):
    """Accept "@handle" or any channel link; return its playlists tab."""
    text = (text or "").strip()
    if text.startswith("@"):
        text = f"https://www.youtube.com/{text}"
    elif text.startswith(("youtube.com", "www.youtube.com")):
        text = f"https://{text}"
    parsed = urlparse(text)
    path = re.sub(r"/(featured|videos|shorts|streams|playlists)?$", "",
                  parsed.path.rstrip("/"))
    if (parsed.scheme not in ("http", "https")
            or parsed.netloc not in YOUTUBE_HOSTS or not path):
        raise ValueError("not a YouTube channel link")
    return f"https://www.youtube.com{path}/playlists"


def library(channel, browser=None, run=subprocess.run):
    """The user's playlists: public ones from the channel link, plus
    (with a signed-in browser) private ones, Watch Later and Liked."""
    sources = []
    if cookie_args(browser):
        sources.append(("https://www.youtube.com/feed/playlists", True))
    if channel and channel.strip():
        sources.append((channel_playlists_url(channel), False))
    if not sources:
        raise ValueError("add a channel link or choose a browser")

    playlists, errors, seen = [], [], set()
    if cookie_args(browser):
        for key, title in (("WL", "Watch later"), ("LL", "Liked videos")):
            playlists.append({
                "url": f"https://www.youtube.com/playlist?list={key}",
                "title": title, "thumbnail": None, "special": key,
            })
            seen.add(key)

    for url, signed_in in sources:
        try:
            info = _dump(url, browser, always_cookies=signed_in, run=run)
        except (RuntimeError, subprocess.TimeoutExpired, ValueError) as exc:
            errors.append(str(exc))
            continue
        for entry in info.get("entries") or []:
            link = (entry or {}).get("url")
            if not valid_url(link):
                continue
            key = parse_qs(urlparse(link).query).get("list", [link])[0]
            if key in seen:
                continue
            seen.add(key)
            playlists.append({
                "url": link,
                "title": entry.get("title") or link,
                "thumbnail": _thumbnail(entry),
                "special": None,
            })
    return {"playlists": playlists, "errors": errors}


def download_cmd(item, folder):
    """The yt-dlp command (without cookies) for a video or audio item."""
    if item["type"] == "audio":
        options = ["-x", "--audio-format", item["audio_format"],
                   "--audio-quality", "0"]
        name = "%(title).120B [%(id).40B].%(ext)s"
    else:
        res = f"res:{item['quality']}" if item["quality"] else "res"
        options = ["-S", f"{res},fps,vcodec:h264,acodec:m4a",
                   "--merge-output-format", item["container"],
                   "--remux-video", item["container"]]
        # The resolution suffix is omitted when the site does not report one.
        name = "%(title).120B [%(id).40B]%(resolution& {}|)s.%(ext)s"
    which = (["-I", str(item["playlist_item"])] if item["playlist_item"]
             else ["--no-playlist"])
    if item.get("by_playlist"):
        # A link added without looking inside may be a whole playlist: give it
        # its own folder. The template is absolute so that an empty playlist
        # name (a single video) cannot turn it into a path from "/".
        name = os.path.join(folder.replace("%", "%%"), "%(playlist_title|)s", name)
    return [
        *base_cmd(), *options, *which,
        "--newline", "--progress",
        "--progress-template", "download:@P %(progress)j",
        "--print", "before_dl:@M %(.{title,playlist_title,thumbnail,playlist_index,n_entries})j",
        "--print", "after_move:@F %(filepath)s", "--no-simulate",
        "-P", folder, "-o", name,
        "--", item["url"],
    ]


def parse_progress(line):
    """Return {percent, speed, eta} for a progress line, else None."""
    if not line.startswith("@P "):
        return None
    try:
        data = json.loads(line[3:])
    except ValueError:
        return None
    done = data.get("downloaded_bytes")
    total = data.get("total_bytes") or data.get("total_bytes_estimate")
    percent = min(100.0, done * 100 / total) if done is not None and total else None
    return {"percent": percent, "speed": data.get("speed"),
            "eta": data.get("eta")}


def parse_meta(line):
    """Read the "@M" line printed before each video. Returns (meta, position):
    what to call the item, and where it is within a playlist."""
    try:
        data = json.loads(line[3:])
    except ValueError:
        return None, {}
    thumbnail = data.get("thumbnail")
    meta = {"title": data.get("playlist_title") or data.get("title"),
            "thumbnail": thumbnail if valid_url(thumbnail) else None}
    total = data.get("n_entries") or 0
    position = ({"item": data.get("playlist_index"), "total": total}
                if total > 1 else {})
    return meta, position


def _inside(path, folder):
    return os.path.realpath(path).startswith(
        os.path.join(os.path.realpath(folder), ""))


def run_job(item, dest, browser, stop_event, on_progress,
            run_fn=subtitle_engine._run_interruptible):
    """Download one queue item into dest. Returns a dict with status
    ("done" | "stopped" | "error"), error, path, note and the video or audio
    files that were saved."""
    kind = item["type"]
    folder = os.path.join(dest, item["folder"]) if item["folder"] else dest
    if kind == "subs":
        folder = os.path.join(dest, "Subtitles", item["folder"] or "")
    elif kind == "transcript":
        # Whole links, saved per playlist where the original app put them.
        folder = subtitle_engine.OUTPUT_DIR
    result = {"status": "error", "error": None, "path": folder, "note": None,
              "files": []}
    subtitles = {"converted": 0, "seen": False}
    position = {}

    def attempt(extra):
        errors = []

        def log(line):
            progress = parse_progress(line)
            written = SUBTITLE_WRITTEN_RE.search(line)
            counter = kind == "transcript" and PLAYLIST_ITEM_RE.search(line)
            if written:
                subtitles["seen"] = True
                if kind == "transcript" and written["path"]:
                    result["path"] = os.path.dirname(written["path"])
            if progress:
                on_progress({**progress, **position})
            elif counter:
                number, total = int(counter[1]), int(counter[2])
                on_progress({"percent": (number - 1) * 100 / total,
                             "item": number, "total": total})
            elif line.startswith("@M "):
                meta, where = parse_meta(line)
                position.clear()
                position.update(where)
                if meta:
                    on_progress({"meta": meta})
            elif line.startswith("@F "):
                path = line[3:]
                # These files can later be moved to the Trash, so only ones
                # inside the download folder are remembered.
                if _inside(path, dest):
                    result["path"] = path
                    if path not in result["files"]:
                        result["files"].append(path)
            elif line.startswith(("ERROR", "Error:")):
                errors.append(line)

        if kind in ("subs", "transcript"):
            if kind == "transcript":
                picked, output_dir = _mix_args(item["url"]), None
            else:
                picked = (["-I", str(item["playlist_item"])]
                          if item["playlist_item"] else ["--no-playlist"])
                output_dir = folder
            status, code, converted = subtitle_engine.download_playlist(
                item["url"], item["sub_lang"], log, stop_event, run_fn=run_fn,
                output_dir=output_dir,
                extra_args=[*base_cmd()[1:], *picked, *extra],
            )
            subtitles["converted"] += converted
            return (None if status == "stopped" else
                    1 if status == "error" else code), errors

        os.makedirs(folder, exist_ok=True)
        cmd = download_cmd(item, folder)
        cmd[-2:-2] = extra
        return subtitle_engine.run_resumable(
            cmd, log, stop_event, run_fn), errors

    code, errors = attempt([])
    if (code not in (0, None) and cookie_args(browser)
            and needs_login("\n".join(errors))):
        code, errors = attempt(cookie_args(browser))

    if code is None:
        result["status"] = "stopped"
    elif code == 0:
        result["status"] = "done"
        if kind in ("subs", "transcript") and not subtitles["converted"]:
            result["note"] = ("nothing_new" if subtitles["seen"]
                              else "no_subtitles")
    else:
        result["error"] = _last_error("\n".join(errors))
    return result
