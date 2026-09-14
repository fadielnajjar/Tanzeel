# Multi-playlist queue, language dropdown, and network-resilient resume

## Scope

This covers the **desktop GUI app** (`subtitle_downloader.py`). The Chrome
extension is out of scope for this iteration, but the queue/resume/archive
logic lives in `subtitle_engine.py` (the module both the app and the
extension's native host already share), so the extension can gain the same
capabilities later without rework.

## Goals

1. Queue multiple playlists and process them one at a time.
2. Pick the auto-caption fallback language from a dropdown instead of typing it.
3. Manually stop a run and resume it later.
4. Automatically pause on internet loss, without corrupting or re-downloading
   anything, and automatically resume once connectivity returns.
5. Survive quitting the app entirely — reopening offers to resume an
   unfinished queue.

## Non-goals

- Parallel/concurrent playlist downloads (stays strictly sequential, matching
  today's behavior and avoiding extra YouTube rate-limit risk).
- Editing/reordering the queue after items are added (can be a later
  improvement; for now, items process in the order added).
- Extending these features to the Chrome extension (see Scope above).

## Resume mechanism

yt-dlp's `--download-archive FILE` flag records the ID of every video it
finishes processing and instantly skips any ID already in that file on a
later invocation — even videos that legitimately have zero subtitles (so a
resume never re-spends a request re-checking them). yt-dlp only writes a
video's ID to the archive *after* that video's subtitle extraction fully
completes, so a process killed mid-video never leaves a false "done" entry.

This means resuming a partially-completed pass is simply **re-running the
exact same yt-dlp command** — no manual index/position tracking required,
and no risk of missing or duplicating a video.

Each playlist gets two archive files, one per pass (manual subs / auto-sub
fallback), since a video should be independently tracked for each:

```
state/archives/<md5(playlist_url)>_manual.txt
state/archives/<md5(playlist_url)>_auto.txt
```

Keyed by a hash of the URL (not the playlist title) so the path is known
before yt-dlp resolves anything, and titles with odd characters can't cause
collisions.

## Data model

`state/queue.json`, saved after every status change:

```json
{
  "fallback_lang": "en",
  "queue_status": "idle | running | stopped | paused_offline",
  "current_index": 0,
  "items": [
    {
      "id": "8f3a1c2e",
      "url": "https://www.youtube.com/playlist?list=...",
      "status": "pending | running | done | error",
      "title": null,
      "error": null,
      "added_at": "2026-09-14T20:41:00",
      "finished_at": null
    }
  ]
}
```

`state/` lives inside the app folder (`~/Applications/PlaylistSubtitles/state/`),
separate from the downloaded subtitles in `~/Downloads/Subtitles/`.

## Engine changes (`subtitle_engine.py`)

- `is_online()` — a cheap connectivity probe (opens a socket to a reliable
  host with a short timeout).
- `_run_one` becomes connectivity- and stop-aware: while the yt-dlp
  subprocess runs, a background check polls `is_online()` every few seconds.
  If it goes offline, or a `stop_event` is set, the subprocess is terminated
  cleanly (`SIGTERM`, then `SIGKILL` after a grace period) and the call
  returns a distinct `"interrupted"` result (reason: `offline` or
  `stopped`) rather than being treated as a hard failure.
- A new `run_queue(items, fallback_lang, log, stop_event, on_item_update)`
  orchestrates the whole queue: for each item, run both passes (each with
  its own `--download-archive` path) plus the existing VTT→text conversion,
  update/persist item status as it goes, and move to the next item. On an
  `"offline"` interruption it waits (checking `is_online()` every few
  seconds, logging "Connection lost — waiting to reconnect...") and then
  re-invokes the same pass — which, thanks to the archive file, fast-skips
  everything already done and continues exactly where it stopped. This
  offline wait is handled entirely internally: `queue_status` shows
  `"paused_offline"` for the UI's benefit, but no user action is needed for
  it to continue. The wait loop also watches `stop_event`, so clicking Stop
  during an offline pause still works immediately. On a `"stopped"`
  interruption (user-initiated, including one raised during an offline
  pause) the run saves state and returns right away, ready to be resumed
  later via the same function.
- `download_playlist` (today's single-playlist entry point) stays as a thin
  wrapper for backward compatibility, used internally by `run_queue`.

## UI changes (`subtitle_downloader.py`)

- The single-line URL `Entry` becomes a multi-line `Text` box with an
  "Add to Queue" button — paste one playlist URL per line, blank lines and
  exact duplicates of already-queued URLs are ignored.
- A queue list (`ttk.Treeview` or a simple `Listbox`) below it shows each
  playlist's URL/title and live status (Queued / Downloading / Done /
  Error), updated as `run_queue`'s `on_item_update` callback fires.
- The free-text fallback-language `Entry` becomes a `ttk.Combobox` populated
  with a fixed list of common languages (English, Arabic, Spanish, French,
  German, Portuguese, Hindi, Japanese, Korean, Russian, Turkish, Chinese),
  defaulting to English. Stores the underlying language code, same as today.
- Buttons: **Start Queue**, **Stop**, **Resume** — Stop is enabled while
  running *or* while paused offline (sets `stop_event` either way); Resume
  is enabled only while `queue_status == "stopped"` (a user-initiated stop)
  and re-invokes `run_queue` from `current_index`. `"paused_offline"` never
  needs manual Resume — it clears on its own once connectivity returns.
- On launch, if `state/queue.json` exists with any item not `done`, show a
  dialog: "Resume previous queue of N playlist(s)?" with Resume/Discard.
- The log box stays as-is but each line is prefixed with the current
  playlist's position, e.g. `[2/5] Writing Scenes: ...`, so multi-playlist
  output stays legible.

## Error handling

- A playlist that fails outright (bad URL, deleted/private playlist) is
  marked `"error"` with the message shown in its row; the queue moves on to
  the next item rather than stalling.
- Because `--download-archive` only records a video after it's fully
  processed, an interrupted video is naturally retried on resume — it can
  never be half-recorded or corrupt the "done" bookkeeping.

## Testing

- Real short (2-3 video) test playlist: start a run, kill the app mid-pass,
  relaunch, accept the resume prompt, confirm it continues without
  re-fetching already-completed videos or skipping any.
- Toggle Wi-Fi off/on during a real download to confirm it pauses cleanly
  and auto-resumes.
- Queue of 2-3 playlists including one deliberately bad URL, to confirm
  per-item error handling doesn't stop the rest of the queue.
