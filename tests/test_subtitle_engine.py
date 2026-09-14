import os
import subprocess
import sys
import tempfile
import threading
import time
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

    def test_online_when_first_host_fails_but_second_succeeds(self):
        calls = []

        def fake_create_connection(addr, timeout=None):
            calls.append(addr)
            if addr[0] == "8.8.8.8":
                raise OSError("blocked")
            mock_sock = unittest.mock.Mock()
            return mock_sock

        with patch(
            "subtitle_engine.socket.create_connection",
            side_effect=fake_create_connection,
        ):
            self.assertTrue(subtitle_engine.is_online())
        self.assertEqual(calls, [("8.8.8.8", 53), ("1.1.1.1", 53)])


class TestArchivePaths(unittest.TestCase):
    def test_same_url_gives_same_paths(self):
        a1, b1 = subtitle_engine._archive_paths("https://example.com/p1", "en")
        a2, b2 = subtitle_engine._archive_paths("https://example.com/p1", "en")
        self.assertEqual(a1, a2)
        self.assertEqual(b1, b2)

    def test_different_urls_give_different_paths(self):
        a1, _ = subtitle_engine._archive_paths("https://example.com/p1", "en")
        a2, _ = subtitle_engine._archive_paths("https://example.com/p2", "en")
        self.assertNotEqual(a1, a2)

    def test_manual_and_auto_paths_differ(self):
        manual, auto = subtitle_engine._archive_paths("https://example.com/p1", "en")
        self.assertNotEqual(manual, auto)
        self.assertTrue(manual.endswith("_manual.txt"))
        self.assertTrue("_auto_" in auto)

    def test_different_fallback_lang_gives_different_auto_path_same_manual(self):
        manual_en, auto_en = subtitle_engine._archive_paths(
            "https://example.com/p1", "en"
        )
        manual_ar, auto_ar = subtitle_engine._archive_paths(
            "https://example.com/p1", "ar"
        )
        self.assertEqual(manual_en, manual_ar)
        self.assertNotEqual(auto_en, auto_ar)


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
        # Two consecutive False checks are required before the watchdog
        # treats the connection as actually down (a single failed probe
        # should not be enough - see test below).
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

    def test_single_transient_offline_check_does_not_terminate(self):
        # One False followed by True (and True forever after) should NOT
        # trigger termination - the process should complete normally.
        # Sleep briefly so the watchdog gets at least a couple of polls
        # in before the process exits on its own.
        cmd = [sys.executable, "-c", "import time; time.sleep(0.2)"]
        results = iter([False, True])

        def fake_is_online():
            try:
                return next(results)
            except StopIteration:
                return True

        with patch("subtitle_engine.is_online", side_effect=fake_is_online):
            status, result = subtitle_engine._run_interruptible(
                cmd, lambda line: None, stop_event=None, poll_interval=0.05
            )

        self.assertEqual(status, "ok")
        self.assertEqual(result, 0)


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

    def test_both_passes_include_force_write_archive(self):
        calls = []

        def fake_run(cmd, log, stop_event):
            calls.append(cmd)
            return "ok", 0

        with patch("subtitle_engine.convert_vtt_files", return_value=3):
            status, returncode, converted = subtitle_engine.download_playlist(
                "https://example.com/p1", "en", lambda line: None, run_fn=fake_run
            )

        self.assertEqual(len(calls), 2)
        self.assertIn("--force-write-archive", calls[0])
        self.assertIn("--force-write-archive", calls[1])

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

    def test_max_offline_wait_gives_up_and_returns_error(self):
        # run_fn always reports offline; is_online always False; the
        # fake clock advances well past max_offline_wait on each check
        # so the wait loop gives up quickly instead of hanging.
        def fake_run(cmd, log, stop_event):
            return "interrupted", "offline"

        fake_clock = {"now": 0.0}

        def fake_time():
            fake_clock["now"] += 100
            return fake_clock["now"]

        with patch("subtitle_engine.is_online", return_value=False), \
                patch("subtitle_engine.time.sleep", return_value=None), \
                patch("subtitle_engine.time.time", side_effect=fake_time):
            status, returncode, converted = subtitle_engine.download_playlist(
                "https://example.com/p1", "en", lambda line: None,
                run_fn=fake_run, max_offline_wait=10,
            )

        self.assertEqual((status, returncode, converted), ("error", 1, 0))

    def test_exception_in_pipeline_returns_error(self):
        def fake_run(cmd, log, stop_event):
            return "ok", 0

        with patch("subtitle_engine.convert_vtt_files", side_effect=RuntimeError("boom")):
            status, returncode, converted = subtitle_engine.download_playlist(
                "https://example.com/p1", "en", lambda line: None, run_fn=fake_run
            )

        self.assertEqual(status, "error")
        self.assertEqual(returncode, 1)
        self.assertEqual(converted, 0)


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


if __name__ == "__main__":
    unittest.main()
