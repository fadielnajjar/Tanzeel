import os
import subprocess
import sys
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


if __name__ == "__main__":
    unittest.main()
