import json
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import media_engine


def item(**changes):
    base = {"url": "https://example.com/v", "type": "video", "quality": 1080,
            "container": "mp4", "audio_format": "mp3", "sub_lang": "en",
            "folder": "", "playlist_item": None}
    return {**base, **changes}


class TestInputs(unittest.TestCase):
    def test_only_web_links_are_accepted(self):
        self.assertTrue(media_engine.valid_url("https://x.com/a/status/1"))
        for bad in ("--exec=rm", "file:///etc/passwd", "hello", "", None):
            self.assertFalse(media_engine.valid_url(bad), bad)

    def test_folder_names_cannot_escape(self):
        self.assertNotIn("/", media_engine.safe_folder("../../etc"))
        self.assertEqual(media_engine.safe_folder(".."), "")
        self.assertEqual(media_engine.safe_folder("دروس: بايثون"), "دروس بايثون")

    def test_channel_links(self):
        expected = "https://www.youtube.com/@me/playlists"
        for text in ("@me", "https://www.youtube.com/@me/videos",
                     "youtube.com/@me/", expected):
            self.assertTrue(
                media_engine.channel_playlists_url(text).endswith("/@me/playlists"))
        for bad in ("https://evil.com/@me", "https://youtube.com/", ""):
            with self.assertRaises(ValueError):
                media_engine.channel_playlists_url(bad)


class TestAnalyze(unittest.TestCase):
    def test_qualities_use_short_side_and_add_audio_size(self):
        info = {"duration": 10, "formats": [
            {"vcodec": "none", "acodec": "mp4a", "filesize": 100, "abr": 128},
            {"vcodec": "avc1", "acodec": "none", "width": 1080, "height": 1920,
             "filesize": 1000, "fps": 30, "tbr": 5},
            {"vcodec": "vp9", "acodec": "none", "width": 1080, "height": 1920,
             "filesize": 800, "fps": 30, "tbr": 9},
            {"vcodec": "avc1", "acodec": "mp4a", "width": 640, "height": 360,
             "tbr": 8},
            {"ext": "mhtml", "width": 320, "height": 180},
        ]}
        options, audio = media_engine.quality_options(info)
        self.assertEqual([o["res"] for o in options], [1080, 360])
        self.assertEqual(options[0]["size"], 1100)
        self.assertTrue(options[0]["portrait"])
        self.assertEqual(options[1]["size"], 10000)
        self.assertEqual(audio, 100)

    def test_playlist_entries_and_multi_video_posts(self):
        result = media_engine.summarize({"_type": "playlist", "title": "P", "entries": [
            {"_type": "url", "url": "https://youtu.be/a", "title": "A"},
            {"title": "clip", "url": "https://cdn/expiring.mp4", "formats": []},
        ]}, "https://x.com/post")
        first, second = result["entries"]
        self.assertEqual((first["url"], first["playlist_item"]), ("https://youtu.be/a", None))
        self.assertEqual((second["url"], second["playlist_item"]), ("https://x.com/post", 2))

    def _run(self, *results):
        return Mock(side_effect=[
            Mock(returncode=code, stdout=out, stderr=err) for code, out, err in results])

    def test_cookies_only_after_login_error(self):
        run = self._run((1, "", "ERROR: Private video. Sign in"),
                        (0, json.dumps({"title": "t"}), ""))
        media_engine.analyze("https://youtu.be/a", "chrome", run=run)
        first, second = (call.args[0] for call in run.call_args_list)
        self.assertNotIn("--cookies-from-browser", first)
        self.assertIn("--cookies-from-browser", second)

    def test_no_cookie_retry_for_other_errors(self):
        run = self._run((1, "", "ERROR: HTTP Error 404"))
        with self.assertRaisesRegex(RuntimeError, "404"):
            media_engine.analyze("https://youtu.be/a", "chrome", run=run)
        self.assertEqual(run.call_count, 1)


class TestDownload(unittest.TestCase):
    def setUp(self):
        patcher = patch("subtitle_engine.find_yt_dlp", return_value="yt-dlp")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_video_and_audio_commands(self):
        video = media_engine.download_cmd(item(), "/d")
        self.assertIn("res:1080,fps,vcodec:h264,acodec:m4a", video)
        self.assertEqual(video[-2:], ["--", "https://example.com/v"])
        best = media_engine.download_cmd(item(quality=None), "/d")
        self.assertIn("res,fps,vcodec:h264,acodec:m4a", best)
        audio = media_engine.download_cmd(item(type="audio", playlist_item=3), "/d")
        self.assertIn("-x", audio)
        self.assertEqual(audio[audio.index("-I") + 1], "3")

    def test_progress_and_final_path(self):
        def run_fn(cmd, log, stop_event):
            log('@P {"downloaded_bytes": 50, "total_bytes": 200, "speed": 5, "eta": 3}')
            log(f"@F {self.tmp.name}/file.mp4")
            return "ok", 0

        seen = []
        result = media_engine.run_job(
            item(), self.tmp.name, None, threading.Event(), seen.append, run_fn=run_fn)
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["path"], f"{self.tmp.name}/file.mp4")
        self.assertEqual(seen[0]["percent"], 25)

    def test_login_failure_retries_with_cookies_before_separator(self):
        commands = []

        def run_fn(cmd, log, stop_event):
            commands.append(cmd)
            if len(commands) == 1:
                log("ERROR: Private video")
                return "ok", 1
            return "ok", 0

        result = media_engine.run_job(
            item(), self.tmp.name, "safari", threading.Event(), Mock(), run_fn=run_fn)
        self.assertEqual(result["status"], "done")
        self.assertLess(commands[1].index("--cookies-from-browser"), commands[1].index("--"))

    def test_stopped_and_failed(self):
        stop = media_engine.run_job(
            item(), self.tmp.name, None, threading.Event(), Mock(),
            run_fn=lambda *a: ("interrupted", "stopped"))
        self.assertEqual(stop["status"], "stopped")

        def fail(cmd, log, stop_event):
            log("ERROR: Unsupported URL")
            return "ok", 1

        failed = media_engine.run_job(
            item(), self.tmp.name, None, threading.Event(), Mock(), run_fn=fail)
        self.assertEqual((failed["status"], failed["error"]), ("error", "Unsupported URL"))

    def test_subtitles_stay_in_their_own_folder(self):
        stray = os.path.join(self.tmp.name, "mine.vtt")
        open(stray, "w").close()
        commands = []

        def run_fn(cmd, log, stop_event):
            commands.append(cmd)
            return "ok", 0

        result = media_engine.run_job(
            item(type="subs"), self.tmp.name, None, threading.Event(), Mock(),
            run_fn=run_fn)
        self.assertEqual(result["status"], "done")
        self.assertEqual(result["note"], "no_subtitles")
        self.assertTrue(os.path.exists(stray))
        self.assertNotIn("--download-archive", commands[0])
        self.assertEqual(commands[0][-2], "--")

    def _transcript(self, lines, converted=0, **changes):
        calls = []

        def fake_download(url, lang, log, stop_event, **kwargs):
            calls.append(kwargs)
            for line in lines:
                log(line)
            return "done", 0, converted

        progress = []
        with patch("subtitle_engine.download_playlist", side_effect=fake_download):
            result = media_engine.run_job(
                item(**{"type": "transcript", **changes}), self.tmp.name, None,
                threading.Event(), progress.append)
        return result, calls, progress

    def test_transcript_takes_whole_playlist_into_original_folder(self):
        result, calls, progress = self._transcript([
            "[download] Downloading item 3 of 4",
            "[info] Writing video subtitles to: /s/My list/a.en.vtt",
        ], converted=1)
        self.assertIsNone(calls[0]["output_dir"])
        self.assertNotIn("--no-playlist", calls[0]["extra_args"])
        self.assertEqual(progress, [{"percent": 50, "item": 3, "total": 4}])
        self.assertEqual((result["path"], result["note"]), ("/s/My list", None))

    def test_mix_link_stays_one_video(self):
        _, calls, _ = self._transcript(
            [], url="https://www.youtube.com/watch?v=a&list=RDa")
        self.assertIn("--no-playlist", calls[0]["extra_args"])

    def test_existing_transcript_is_not_reported_as_missing(self):
        for line in ("[info] Writing video subtitles to: /s/a.en.vtt",
                     "[download] A has already been recorded in the archive"):
            self.assertEqual(self._transcript([line])[0]["note"], "nothing_new", line)
        self.assertEqual(self._transcript(
            ["[info] There are no subtitles for the requested languages"]
        )[0]["note"], "no_subtitles")

    def test_bare_links_get_a_playlist_folder_without_escaping(self):
        command = media_engine.download_cmd(item(by_playlist=True), "/d/100%")
        template = command[command.index("-o") + 1]
        self.assertTrue(template.startswith("/d/100%%/%(playlist_title|)s/"))
        plain = media_engine.download_cmd(item(), "/d")
        self.assertNotIn("playlist_title", plain[plain.index("-o") + 1])

    def test_records_files_inside_the_folder_and_names_the_item(self):
        inside = os.path.join(self.tmp.name, "a.mp4")

        def run_fn(cmd, log, stop_event):
            log('@M {"title": "One", "playlist_title": "Set", "playlist_index": 2, "n_entries": 3}')
            log('@P {"downloaded_bytes": 1, "total_bytes": 2}')
            log(f"@F {inside}")
            log("@F /etc/hosts")
            log(f"@F {self.tmp.name}/../escape.mp4")
            return "ok", 0

        seen = []
        result = media_engine.run_job(
            item(), self.tmp.name, None, threading.Event(), seen.append, run_fn=run_fn)
        self.assertEqual((result["files"], result["path"]), ([inside], inside))
        self.assertEqual(seen[0]["meta"]["title"], "Set")
        self.assertEqual((seen[1]["item"], seen[1]["total"], seen[1]["percent"]), (2, 3, 50))


if __name__ == "__main__":
    unittest.main()
